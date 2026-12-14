import json

import numpy as np
import pytest
import rasterio
from affine import Affine
from pyproj import Transformer
from rasterio.features import rasterize
from shapely import transform as transform_geometry
from shapely.geometry import MultiPolygon, box, shape

from terrapulse.terrain_processing import (
    area_weighted_histogram,
    area_weighted_statistics,
    class_area_statistics,
    contour_lines,
    d8_flow_accumulation,
    hillshade,
    horn_slope,
    median_mad_thresholds,
    priority_flood,
    slope_classes,
    topographic_wetness,
    twi_classes,
)
from terrapulse.runoff import (
    build_runoff,
    contributing_area_distribution,
    corridor_length_distribution,
    extract_runoff,
    upstream_cells,
)
from terrapulse.catchment import delineate_catchment


def test_runoff_distribution_uses_log_bins_and_preserves_counts():
    values = np.array([1.0, 10.0, 100.0, 1000.0, 10000.0])
    distribution = contributing_area_distribution(values)
    bins = distribution["bins"]
    assert distribution["binning"] == "log_v1"
    edges = np.geomspace(1, 10000, 25)
    np.testing.assert_allclose([bin["start"] for bin in bins] + [bins[-1]["end"]], edges)
    expected, _ = np.histogram(values, bins=edges)
    np.testing.assert_array_equal([bin["count"] for bin in bins], expected)
    assert distribution["p90"] == pytest.approx(np.percentile(values, 90))
    assert distribution["median"] == 100


def test_corridor_length_distribution_uses_map_lengths_and_log_bins():
    features = [{"properties": {"aoi_length_km": length, "length_km": length * 10,
                                "contributing_area_km2": area}}
                for length, area in [(1, 1), (10, 10), (100, 100), (1000, 1000)]]

    distribution = corridor_length_distribution(features)

    assert distribution["binning"] == "log_length_v1"
    assert distribution["length_basis"] == "aoi_length_km"
    assert distribution["corridor_count"] == 4
    assert distribution["min_catchment_area_km2"] == 1
    assert distribution["max_catchment_area_km2"] == 1000
    bins = distribution["bins"]
    assert [item["corridor_count"] for item in bins] == [1, 1, 1, 1]
    np.testing.assert_allclose([item["start_km"] for item in bins] + [bins[-1]["end_km"]],
                               np.geomspace(1, 1000, 5))
    assert [item["median_catchment_area_km2"] for item in bins] == [1, 10, 100, 1000]
    assert corridor_length_distribution([])["bins"] == []


def test_horn_slope_recovers_a_planar_gradient_and_masks_edges():
    rows, cols = np.mgrid[:7, :7]
    elevation = (2 * cols + 3 * rows).astype(np.float32)
    valid = np.ones(elevation.shape, dtype=bool)

    slope = horn_slope(elevation, valid, 1)

    np.testing.assert_allclose(slope[2:-2, 2:-2], np.degrees(np.arctan(np.sqrt(13))), rtol=1e-6)
    assert np.isnan(slope[0, :]).all()
    assert np.isnan(slope[:, -1]).all()


def test_hillshade_illumination_and_nodata():
    rows, cols = np.mgrid[:7, :7]
    valid = np.ones((7, 7), dtype=bool)
    flat = hillshade(np.zeros((7, 7)), valid, 1)
    facing_sun = hillshade(cols + rows, valid, 1)
    facing_away = hillshade(-cols - rows, valid, 1)

    assert flat[3, 3] == pytest.approx(2 ** -0.5)
    assert facing_sun[3, 3] > flat[3, 3] > facing_away[3, 3]
    valid[3, 3] = False
    shaded = hillshade(cols + rows, valid, 1)
    assert np.isnan(shaded[2:5, 2:5]).all()
    assert np.isnan(shaded[0, :]).all()
    assert np.isfinite(shaded[1, 1])


def test_priority_flood_fills_depression_and_d8_conserves_cells():
    elevation = np.full((7, 7), 10, dtype=np.float32)
    elevation[3, 3] = 0
    valid = np.ones(elevation.shape, dtype=bool)

    conditioned = priority_flood(elevation, valid)
    downstream, accumulation = d8_flow_accumulation(conditioned, valid, 15, 15)

    assert conditioned[3, 3] > 10
    assert downstream.shape == elevation.shape
    assert accumulation.max() > 1
    assert int(accumulation.ravel()[downstream.ravel() < 0].sum()) == int(valid.sum())


def test_wetness_thresholds_and_class_area_cover_valid_cells():
    slope = np.array([[0, 5], [10, 20]], dtype=np.float32)
    accumulation = np.array([[1, 2], [4, 8]], dtype=np.int64)
    valid = np.ones(slope.shape, dtype=bool)
    wetness = topographic_wetness(accumulation, slope, valid, 15)
    thresholds = median_mad_thresholds(wetness)
    classes = twi_classes(wetness, thresholds["thresholds"])
    row_area = np.array([225.0, 225.0])

    assert np.isfinite(wetness).all()
    assert thresholds["method"] == "median_mad_fixed_v2"
    assert np.isfinite(thresholds["thresholds"]).all()
    assert set(classes.ravel()) <= {0, 1, 2, 3}
    assert sum(item["percentage"] for item in class_area_statistics(
        classes, valid, row_area, ["Low", "Moderate", "High", "Very high"]
    )) == 100
    assert len(set(slope_classes(slope).ravel())) == 4
    stats = area_weighted_statistics(slope, valid, row_area)
    assert stats["count"] == 4
    assert stats["area_km2"] == 0.0009
    assert stats["mean"] == 8.75


def test_slope_percent_class_boundaries():
    edges = np.degrees(np.arctan(np.array([1., 3., 8., 15., 30.]) / 100))
    values = np.array([0., *[value for edge in edges for value in (edge - 1e-8, edge)], edges[-1] + 1e-8, np.nan])
    assert slope_classes(values).tolist() == [0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 4, 5, -1]


def test_fixed_mad_thresholds_and_class_boundaries():
    thresholds = median_mad_thresholds(np.array([0., 1., 2., 3., 4., np.nan]))
    boundaries = thresholds["thresholds"]
    assert thresholds["median"] == 2
    assert thresholds["mad"] == 1
    np.testing.assert_allclose(boundaries, [2 - 1.4826, 2, 2 + 1.4826])
    samples = np.array([np.nextafter(boundaries[0], -np.inf), boundaries[0],
                        np.nextafter(boundaries[1], -np.inf), boundaries[1],
                        boundaries[2], np.nextafter(boundaries[2], np.inf), np.nan])
    assert twi_classes(samples, boundaries).tolist() == [0, 1, 1, 2, 2, 3, -1]


def test_area_weighted_histogram_counts_only_masked_aoi_area():
    values = np.array([[0, 1], [2, 3]], dtype=np.float32)
    mask = np.array([[True, True], [True, False]])
    row_area = np.array([100.0, 200.0])

    histogram = area_weighted_histogram(values, mask, row_area, bins=2)

    assert len(histogram) == 2
    assert histogram[0]["area_km2"] == 0.0001
    assert histogram[1]["area_km2"] == 0.0003
    assert np.isclose(sum(item["area_km2"] for item in histogram), 0.0004)


def test_uniform_wetness_and_contours_handle_degenerate_inputs():
    uniform = np.full((3, 3), 4, dtype=np.float32)
    thresholds = median_mad_thresholds(uniform)
    classes = twi_classes(uniform, thresholds["thresholds"])
    assert thresholds["uniform"]
    assert np.all(classes == 2)

    elevation = np.tile(np.arange(5, dtype=np.float32), (5, 1))
    lines = contour_lines(elevation, np.ones(elevation.shape, dtype=bool), Affine(1, 0, 0, 0, -1, 5), 2)
    assert [level for level, _line in lines] == [2.0, 4.0]
    assert all(line.length > 0 for _level, line in lines)


def test_fractional_contour_levels_include_the_upper_bound_without_float_artifacts():
    elevation = np.tile(np.array([0.0, 0.1, 0.2, 0.3]), (3, 1))
    lines = contour_lines(elevation, np.ones(elevation.shape, dtype=bool), Affine(1, 0, 0, 0, -1, 3), 0.1)
    assert [level for level, _line in lines] == [0.1, 0.2, 0.3]


def test_runoff_links_follow_d8_and_higher_threshold_reduces_qualified_cells():
    downstream = np.full((5, 5), -1, dtype=np.int64)
    area = np.full((5, 5), np.nan, dtype=np.float32)
    for cell, target, cells in [(1, 6, 1), (6, 12, 2), (3, 8, 1), (8, 12, 2),
                                (12, 17, 5), (17, 22, 6), (22, -1, 7)]:
        downstream.ravel()[cell] = target
        area.ravel()[cell] = cells * 0.000225
    valid = np.isfinite(area)
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    aoi = transform_geometry(box(499990, 2999910, 500090, 3000010),
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    low = extract_runoff(downstream, area, valid, transform, "EPSG:32643", aoi, 0.0002)
    high = extract_runoff(downstream, area, valid, transform, "EPSG:32643", aoi, 0.001)
    assert low["qualified_cells"] == 7
    assert high["qualified_cells"] == 3
    assert len(low["features"]) == 2
    assert len(high["features"]) == 1
    assert {feature["properties"]["downstream_index"] for feature in low["features"]} == {12, 22}
    assert all(feature["geometry"]["type"] == "LineString" for feature in low["features"])
    assert all(feature["properties"]["length_km"] > 0 for feature in low["features"])
    assert sum(feature["properties"]["length_km"] for feature in low["features"]) == pytest.approx((60 + 30 * 2**0.5) / 1000)
    assert {feature["properties"]["id"] for feature in low["features"]} == {"1-22", "3-12"}
    assert len(low["confluences"]) == 1
    confluence = low["confluences"][0]
    assert confluence["properties"]["downstream_index"] == 12
    assert confluence["properties"]["downstream_value"] == pytest.approx(5 * 0.000225)
    assert confluence["properties"]["significance"] == pytest.approx(2 * 0.000225)
    assert confluence["properties"]["inflowing_cells"] == 2


def test_crossing_d8_corridors_without_a_merge_have_no_confluence():
    downstream = np.array([[3, 2], [-1, -1]], dtype=np.int64)
    area = np.ones((2, 2), dtype=np.float32)
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    projected_aoi = box(500000, 2999970, 500030, 3000000)
    aoi = transform_geometry(projected_aoi,
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    result = extract_runoff(downstream, area, np.ones_like(area, dtype=bool),
                            transform, "EPSG:32643", aoi, 0.5)

    lines = [shape(feature["geometry"]) for feature in result["features"]]
    assert len(lines) == 2
    assert lines[0].crosses(lines[1])
    assert result["confluences"] == []


def test_joined_corridor_is_one_feature_when_it_leaves_and_reenters_aoi():
    downstream = np.array([[1, 2, 3, 4, 5, -1]])
    area = np.ones((1, 6), dtype=np.float32)
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    projected = MultiPolygon([box(500000, 2999985, 500025, 3000000),
                              box(500065, 2999985, 500090, 3000000)])
    aoi = transform_geometry(projected,
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))
    result = extract_runoff(downstream, area, np.ones_like(area, dtype=bool), transform, "EPSG:32643", aoi, 0.1)
    assert len(result["features"]) == 1
    feature = result["features"][0]
    assert feature["geometry"]["type"] == "MultiLineString"
    assert len(feature["geometry"]["coordinates"]) == 2
    assert feature["properties"]["downstream_index"] == 5
    assert feature["properties"]["length_km"] == pytest.approx(0.075)


def test_joined_corridors_choose_longest_branch_at_multiple_confluences():
    downstream = np.full((6, 6), -1, dtype=np.int64)
    for cell, target in [(0, 7), (7, 14), (2, 8), (8, 14),
                         (14, 20), (15, 20), (20, 26), (26, 32)]:
        downstream.ravel()[cell] = target
    valid = np.zeros_like(downstream, dtype=bool)
    valid.ravel()[[0, 7, 2, 8, 14, 15, 20, 26, 32]] = True
    area = np.where(valid, 1.0, np.nan)
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    aoi = transform_geometry(box(499990, 2999900, 500100, 3000010),
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    result = extract_runoff(downstream, area, valid, transform, "EPSG:32643", aoi, 0.1)
    features = {feature["properties"]["id"]: feature for feature in result["features"]}
    assert set(features) == {"0-32", "2-14", "15-20"}
    assert sum(feature["properties"]["length_km"] for feature in features.values()) == pytest.approx(
        (75 + 45 * 2**0.5) / 1000)
    assert result["longest_corridor"]["aoi_length_km"] == pytest.approx(features["0-32"]["properties"]["aoi_length_km"])


def test_runoff_rejects_cycles_in_saved_d8_grid():
    downstream = np.array([[1, 0]], dtype=np.int64)
    area = np.ones((1, 2), dtype=np.float32)
    with pytest.raises(ValueError, match="cycle"):
        extract_runoff(downstream, area, np.ones_like(area, dtype=bool),
                       Affine(15, 0, 500000, 0, -15, 3000000), "EPSG:32643",
                       box(74, 26, 76, 28), 0.25)


def test_upstream_cells_include_branches_and_respect_nodata():
    downstream = np.array([[4, 4, -1], [4, 8, 8], [-1, -1, -1]])
    valid = np.array([[True, True, True], [False, True, True], [True, True, True]])
    selected = upstream_cells(downstream, valid, 8)
    np.testing.assert_array_equal(selected, [[True, True, False], [False, True, True], [False, False, True]])
    with pytest.raises(ValueError, match="valid grid cell"):
        upstream_cells(downstream, valid, 3)
    with pytest.raises(ValueError, match="valid grid cell"):
        upstream_cells(downstream, valid, 9)
    cyclic = np.array([[1, 0]])
    with pytest.raises(ValueError, match="cycle"):
        upstream_cells(cyclic, np.ones_like(cyclic, dtype=bool), 0)


def test_catchment_polygon_matches_upstream_grid_including_diagonal_branches(tmp_path):
    downstream = np.array([[4, 4, -1], [4, 8, 8], [-1, -1, -1]], dtype=np.int64)
    area = np.ones((3, 3), dtype=np.float32)
    area[1, 0] = np.nan
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    for name, array, nodata in [("flow.tif", downstream, -1), ("area.tif", area, np.nan),
                                ("elevation.tif", area * 100, np.nan), ("slope.tif", area * 2, np.nan)]:
        with rasterio.open(tmp_path / name, "w", driver="GTiff", width=3, height=3, count=1,
                           dtype=array.dtype, crs="EPSG:32643", transform=transform, nodata=nodata) as dataset:
            dataset.write(array, 1)
    (tmp_path / "result.json").write_text(json.dumps({
        "rasters": {"downstream_index": "flow.tif", "contributing_area_km2": "area.tif",
                    "elevation_m": "elevation.tif", "slope_degrees": "slope.tif"},
    }), encoding="utf-8")
    network = {"threshold_km2": 0.1, "features": [{"properties": {"id": "0-8", "downstream_index": 8}}]}
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    aoi = transform_geometry(box(500000, 2999970, 500022.5, 3000000),
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))
    catchment = delineate_catchment(tmp_path, "0-8", network, aoi)
    forward = Transformer.from_crs(4326, 32643, always_xy=True)
    polygon = transform_geometry(shape(catchment["geometry"]),
        lambda coords: np.column_stack(forward.transform(coords[:, 0], coords[:, 1])))
    actual = rasterize([polygon], out_shape=area.shape, transform=transform)
    np.testing.assert_array_equal(actual, [[1, 1, 0], [0, 1, 0], [0, 0, 0]])
    assert catchment["properties"]["area_km2"] == pytest.approx(3 * 0.000225)
    assert catchment["properties"]["mean_elevation_m"] == 100
    assert catchment["properties"]["mean_slope_degrees"] == 2


def test_longest_runoff_path_and_upstream_area_inside_aoi():
    downstream = np.full((5, 5), -1, dtype=np.int64)
    area = np.full((5, 5), np.nan, dtype=np.float32)
    for cell, target, cells in [(1, 6, 1), (15, 10, 1), (10, 6, 2), (6, 12, 4), (3, 8, 1), (8, 12, 2),
                                (12, 17, 7), (17, 22, 8), (22, -1, 9)]:
        downstream.ravel()[cell] = target
        area.ravel()[cell] = cells * 0.000225
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    aoi = transform_geometry(box(500000, 2999940, 500075, 2999985),
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    runoff = extract_runoff(downstream, area, np.isfinite(area), transform, "EPSG:32643", aoi, 0.0004)

    assert runoff["longest_corridor"]["aoi_length_km"] == pytest.approx((30 * 2**0.5 + 15 + 7.5) / 1000)
    assert runoff["longest_corridor"]["upstream_aoi_area_km2"] == pytest.approx(6 * 0.000225)
    assert runoff["longest_corridor"]["aoi_length_km"] == pytest.approx(max(
        feature["properties"]["aoi_length_km"] for feature in runoff["features"]
    ))
    empty = extract_runoff(downstream, area, np.isfinite(area), transform, "EPSG:32643", aoi, 1)
    assert empty["longest_corridor"] is None


def test_runoff_job_persists_longest_corridor_summary(tmp_path):
    downstream = np.array([[1, 2, -1], [-1, -1, -1]], dtype=np.int64)
    area = np.array([[0.000225, 0.00045, 0.000675], [np.nan, np.nan, np.nan]], dtype=np.float32)
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    for name, values, nodata in [("flow.tif", downstream, -1), ("area.tif", area, np.nan)]:
        with rasterio.open(tmp_path / name, "w", driver="GTiff", width=3, height=2, count=1,
                           dtype=values.dtype, crs="EPSG:32643", transform=transform, nodata=nodata) as dataset:
            dataset.write(values, 1)
    (tmp_path / "result.json").write_text(json.dumps({
        "rasters": {"downstream_index": "flow.tif", "contributing_area_km2": "area.tif"},
    }), encoding="utf-8")
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    aoi = transform_geometry(box(499990, 2999960, 500055, 3000010),
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    build_runoff(tmp_path, aoi, 0.0004, "test")

    result = json.loads((tmp_path / "runoff" / "test.geojson").read_text(encoding="utf-8"))
    assert result["threshold_method"] == "explicit"
    assert result["longest_corridor"]["aoi_length_km"] == pytest.approx(0.015)
    assert result["longest_corridor"]["upstream_aoi_area_km2"] == pytest.approx(0.000675)


@pytest.mark.parametrize(
    ("values", "expected_threshold", "expected_count"),
    [
        ([[1, 2, 3, 4], [5, 6, 7, np.nan]], 6.4, 1),
        ([[1, 1, 1, 1], [1, 1, 1, np.nan]], 1, 7),
    ],
)
def test_automatic_runoff_threshold_uses_valid_context_p90(tmp_path, values, expected_threshold, expected_count):
    area = np.array(values, dtype=np.float32)
    downstream = np.full(area.shape, -1, dtype=np.int64)
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    for name, array, nodata in [("flow.tif", downstream, -1), ("area.tif", area, np.nan)]:
        with rasterio.open(tmp_path / name, "w", driver="GTiff", width=4, height=2, count=1,
                           dtype=array.dtype, crs="EPSG:32643", transform=transform, nodata=nodata) as dataset:
            dataset.write(array, 1)
    (tmp_path / "result.json").write_text(json.dumps({
        "rasters": {"downstream_index": "flow.tif", "contributing_area_km2": "area.tif"},
    }), encoding="utf-8")
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    aoi = transform_geometry(box(500000, 2999985, 500030, 3000000),
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    build_runoff(tmp_path, aoi, None, "test")

    result = json.loads((tmp_path / "runoff" / "test.geojson").read_text(encoding="utf-8"))
    assert result["threshold_km2"] == pytest.approx(expected_threshold)
    assert result["threshold_method"] == "context_p90_v1"
    assert result["qualified_cells"] == expected_count
    distribution = result["contributing_area_distribution"]
    assert distribution["binning"] == "log_v1"
    valid_values = area[np.isfinite(area)]
    assert distribution["count"] == len(valid_values)
    assert sum(bin["count"] for bin in distribution["bins"]) == len(valid_values)
    assert distribution["mean"] == pytest.approx(np.mean(valid_values, dtype=np.float64))
    for name, percentile in [("q1", 25), ("median", 50), ("q3", 75), ("p90", 90)]:
        assert distribution[name] == pytest.approx(np.percentile(valid_values, percentile))
    assert distribution["p90"] == result["threshold_km2"]
    if np.min(valid_values) == np.max(valid_values):
        assert distribution["bins"] == [{"start": 1.0, "end": 1.0, "count": 7}]
    assert "corridor_path_distribution" not in result
    assert "p90_path_network" not in result
