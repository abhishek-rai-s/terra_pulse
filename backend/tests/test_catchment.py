import json

import numpy as np
import pytest
import rasterio
from affine import Affine
from pyproj import Transformer
from rasterio.features import rasterize
from shapely import transform as transform_geometry
from shapely.geometry import box, mapping, shape

from terrapulse.catchment import (cached_catchment, contributing_cell_counts, contributing_cells,
                                 corridor_cells, delineate_catchment, largest_catchment)


def test_hierarchical_contributing_cells_exclude_unjoined_and_shared_junctions():
    # Two tributaries join at 24, another joins at 38, and 5 -> 12 is separate.
    downstream = np.full((8, 7), -1, dtype=np.int64)
    links = [(8, 16), (16, 24), (10, 17), (17, 24), (24, 31),
             (31, 38), (26, 32), (32, 38), (38, 45), (45, 52), (5, 12)]
    for source, target in links:
        downstream.flat[source] = target
    valid = np.zeros_like(downstream, dtype=bool)
    valid.flat[[8, 16, 10, 17, 24, 31, 38, 26, 32, 45, 52, 5, 12]] = True

    def selected(path):
        return contributing_cells(downstream, valid, np.array(path))

    tributary = selected([8, 16])
    larger = selected([24, 31])
    main = selected([38, 45, 52])
    assert set(np.flatnonzero(tributary)) == {8, 16}
    assert set(np.flatnonzero(larger)) == {8, 16, 10, 17, 24, 31}
    assert set(np.flatnonzero(main)) == {8, 16, 10, 17, 24, 31, 38, 26, 32, 45, 52}
    assert np.all(~tributary | larger) and np.all(~larger | main)
    assert int(main.sum()) == len(set(np.flatnonzero(main)))
    np.testing.assert_array_equal(corridor_cells(downstream, valid, 8, 24), [8, 16, 24])
    counts = contributing_cell_counts(downstream, valid)
    for cell in np.flatnonzero(valid):
        assert counts.flat[cell] == int(selected([cell]).sum())


def test_traversal_rejects_bad_targets_and_cycles():
    downstream = np.array([[1, 0, -1]])
    valid = np.ones_like(downstream, dtype=bool)
    with pytest.raises(ValueError, match="cycle"):
        contributing_cells(downstream, valid, np.array([0]))
    with pytest.raises(ValueError, match="cycle"):
        contributing_cell_counts(downstream, valid)
    with pytest.raises(ValueError, match="valid"):
        contributing_cells(downstream, valid, np.array([3]))
    with pytest.raises(ValueError, match="non-adjacent"):
        contributing_cells(np.array([[2, -1, -1]]), valid, np.array([2]))


def test_corridor_catchments_raster_edges_stats_and_cache(tmp_path):
    downstream = np.full((8, 7), -1, dtype=np.int64)
    for source, target in [(8, 16), (16, 24), (10, 17), (17, 24), (24, 31),
                           (31, 38), (26, 32), (32, 38), (38, 45), (45, 52), (5, 12)]:
        downstream.flat[source] = target
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    rasters = {
        "downstream_index": ("flow.tif", downstream, -1, transform),
        "contributing_area_km2": ("area.tif", np.ones((8, 7), dtype=np.float32), np.nan, transform),
        "elevation_m": ("elevation.tif", np.full((8, 7), 120, dtype=np.float32), np.nan, transform),
        "slope_degrees": ("slope.tif", np.full((4, 4), 3, dtype=np.float32), np.nan,
                          Affine(30, 0, 500000, 0, -30, 3000000)),
    }
    for name, array, nodata, raster_transform in rasters.values():
        with rasterio.open(tmp_path / name, "w", driver="GTiff", width=array.shape[1], height=array.shape[0],
                           count=1, dtype=array.dtype, crs="EPSG:32643", transform=raster_transform,
                           nodata=nodata) as dataset:
            dataset.write(array, 1)
    (tmp_path / "result.json").write_text(json.dumps({
        "rasters": {key: value[0] for key, value in rasters.items()},
    }), encoding="utf-8")
    network = {"threshold_km2": 0.1, "features": [
        {"properties": {"id": "8-24", "downstream_index": 24}},
        {"properties": {"id": "10-52", "downstream_index": 52}},
        {"properties": {"id": "26-38", "downstream_index": 38}},
        {"properties": {"id": "5-12", "downstream_index": 12}},
    ]}
    network_path = tmp_path / "network.geojson"
    network_path.write_text(json.dumps(network), encoding="utf-8")
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    forward = Transformer.from_crs(4326, 32643, always_xy=True)

    def geographic(geom):
        return transform_geometry(geom, lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    aoi = geographic(box(500000, 2999880, 500105, 3000000))
    small = delineate_catchment(tmp_path, "8-24", network, aoi)
    other_small = delineate_catchment(tmp_path, "26-38", network, aoi)
    main = delineate_catchment(tmp_path, "10-52", network, aoi)
    largest = largest_catchment(tmp_path, network, aoi)
    assert largest["properties"]["feature_id"] == "10-52"
    assert largest["properties"]["area_km2"] == main["properties"]["area_km2"]
    assert small["properties"]["area_km2"] == pytest.approx(2 * 0.000225)
    assert other_small["properties"]["area_km2"] == pytest.approx(2 * 0.000225)
    assert small["properties"]["raster_edge_clipped"] is False
    assert main["properties"]["area_km2"] == pytest.approx(11 * 0.000225)
    assert main["properties"]["upstream_corridors"] == 2
    assert main["properties"]["raster_edge_clipped"] is True
    assert main["properties"]["clipped_boundary"] is not None
    assert main["properties"]["natural_boundary"] is not None
    assert main["properties"]["mean_elevation_m"] == 120
    assert main["properties"]["mean_slope_degrees"] == 3
    projected = transform_geometry(shape(main["geometry"]),
        lambda coords: np.column_stack(forward.transform(coords[:, 0], coords[:, 1])))
    actual = rasterize([projected], out_shape=downstream.shape, transform=transform)
    assert set(np.flatnonzero(actual)) == {8, 16, 10, 17, 24, 31, 38, 26, 32, 45, 52}

    narrow_aoi = geographic(box(500026, 2999957, 500044, 2999971))
    narrow = delineate_catchment(tmp_path, "8-24", network, narrow_aoi)
    assert narrow["properties"]["raster_edge_clipped"] is False
    full_line = transform_geometry(shape(narrow["properties"]["full_corridor"]),
        lambda coords: np.column_stack(forward.transform(coords[:, 0], coords[:, 1])))
    assert full_line.length > full_line.intersection(box(500026, 2999957, 500044, 2999971)).length
    upstream_aoi = geographic(box(500047, 2999957, 500058, 2999968))
    upstream = delineate_catchment(tmp_path, "10-52", network, upstream_aoi)
    assert upstream["properties"]["area_km2"] == pytest.approx(2 * 0.000225)
    assert upstream["properties"]["raster_edge_clipped"] is False
    junction_only_aoi = geographic(box(500049, 2999946, 500054, 2999951))
    junction_only = delineate_catchment(tmp_path, "8-24", network, junction_only_aoi)
    assert junction_only["properties"]["area_km2"] == pytest.approx(2 * 0.000225)

    aoi_json = json.dumps(mapping(aoi))
    assert cached_catchment(tmp_path, network_path, "10-52", aoi_json)["properties"]["mean_elevation_m"] == 120
    with rasterio.open(tmp_path / "elevation.tif", "r+") as dataset:
        dataset.write(np.full((8, 7), 140, dtype=np.float32), 1)
    assert cached_catchment(tmp_path, network_path, "10-52", aoi_json)["properties"]["mean_elevation_m"] == 140
    network["features"] = [feature for feature in network["features"] if feature["properties"]["id"] != "10-52"]
    network_path.write_text(json.dumps(network), encoding="utf-8")
    with pytest.raises(ValueError, match="not in this result"):
        cached_catchment(tmp_path, network_path, "10-52", aoi_json)

    with rasterio.open(tmp_path / "area.tif", "r+") as dataset:
        area = dataset.read(1)
        area[1, 2] = np.nan
        dataset.write(area, 1)
    nodata_edge = delineate_catchment(tmp_path, "8-24", network, aoi)
    assert nodata_edge["properties"]["raster_edge_clipped"] is True
    assert nodata_edge["properties"]["clipped_boundary"] is not None

    downstream.flat[38] = -1
    with rasterio.open(tmp_path / "flow.tif", "r+") as dataset:
        dataset.write(downstream, 1)
    terminal_network = {"threshold_km2": 0.1, "features": [
        {"properties": {"id": "10-38", "downstream_index": 38, "aoi_length_km": 0.1}},
        {"properties": {"id": "26-38", "downstream_index": 38, "aoi_length_km": 0.03}},
    ]}
    terminal_small = delineate_catchment(tmp_path, "26-38", terminal_network, aoi)
    terminal_main = delineate_catchment(tmp_path, "10-38", terminal_network, aoi)
    assert terminal_small["properties"]["area_km2"] == pytest.approx(2 * 0.000225)
    assert terminal_main["properties"]["area_km2"] == pytest.approx(9 * 0.000225)
    terminal_network["features"].reverse()
    largest_terminal = largest_catchment(tmp_path, terminal_network, aoi)
    assert largest_terminal["properties"]["feature_id"] == "10-38"
    assert largest_terminal["properties"]["area_km2"] == terminal_main["properties"]["area_km2"]
