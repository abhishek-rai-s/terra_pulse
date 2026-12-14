import json

import numpy as np
import rasterio
from affine import Affine
from pyproj import CRS, Transformer
from shapely import transform as transform_geometry
from shapely.geometry import box

from terrapulse.terrain import (
    TerrainGrid, assemble_dtm, build_processing_grid, contour_interval_for_relief, derive_terrain_products,
    update_terrain_thresholds,
)
from terrapulse.terrain_source import TerrainWindow


def test_saved_wetness_reclassification_updates_raster_summary_and_metadata(tmp_path):
    rasters = tmp_path / "rasters"
    rasters.mkdir()
    transform = Affine(15, 0, 500000, 0, -15, 3000000)
    twi = np.array([[0, 1, 2], [3, 4, np.nan]], dtype=np.float32)
    for name, values, nodata in [
        ("twi.tif", twi, np.nan),
        ("twi_class.tif", np.full(twi.shape, -1, dtype=np.int8), -1),
    ]:
        with rasterio.open(rasters / name, "w", driver="GTiff", width=3, height=2, count=1,
                           dtype=values.dtype, crs="EPSG:32643", transform=transform, nodata=nodata) as dataset:
            dataset.write(values, 1)
    old_summary = {"twi_thresholds": {"method": "median_mad_fixed_v1"}}
    (tmp_path / "result.json").write_text(json.dumps({"summary": old_summary}), encoding="utf-8")
    (tmp_path / "metadata.json").write_text(json.dumps({"summary": old_summary}), encoding="utf-8")
    inverse = Transformer.from_crs(32643, 4326, always_xy=True)
    aoi = transform_geometry(box(499990, 2999960, 500055, 3000010),
        lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))

    summary = update_terrain_thresholds(tmp_path, aoi)

    assert summary["twi_thresholds"]["method"] == "median_mad_fixed_v2"
    np.testing.assert_allclose(summary["twi_thresholds"]["thresholds"], [2 - 1.4826, 2, 2 + 1.4826])
    with rasterio.open(rasters / "twi_class.tif") as dataset:
        np.testing.assert_array_equal(dataset.read(1), [[0, 1, 2], [2, 3, -1]])
        assert dataset.tags()["classification_method"] == "median_mad_fixed_v2"
    assert [item["area_km2"] for item in summary["twi_classes"]] == [0.000225, 0.000225, 0.00045, 0.000225]
    assert json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))["summary"] == summary
    assert json.loads((tmp_path / "metadata.json").read_text(encoding="utf-8"))["summary"] == summary


def test_native_window_assembly_and_terrain_products():
    aoi = box(75.0, 27.0, 75.01, 27.01)
    grid = build_processing_grid(aoi, resolution=15, context_m=30)
    rows, cols = np.mgrid[:grid.height, :grid.width]
    source_values = (100 + cols + 2 * rows).astype(np.float32)
    source = TerrainWindow(
        "cell",
        "gem-15_test",
        np.ma.array(source_values, mask=np.zeros(source_values.shape, dtype=bool)),
        grid.crs,
        grid.transform,
        False,
    )

    elevation, valid = assemble_dtm([source], grid)
    products = derive_terrain_products(elevation, valid, grid, resolution=15, contour_interval_m=20)

    assert grid.crs == CRS.from_epsg(32643)
    assert valid.all()
    np.testing.assert_array_equal(elevation, source_values)
    assert products["summary"]["valid_aoi_pct"] == 100
    assert products["summary"]["elevation"]["count"] == int(grid.aoi_mask.sum())
    assert np.isclose(
        sum(item["area_km2"] for item in products["summary"]["elevation_histogram"]),
        products["summary"]["elevation"]["area_km2"],
    )
    assert np.isclose(
        sum(item["area_km2"] for item in products["summary"]["twi_histogram"]),
        products["summary"]["twi"]["area_km2"],
    )
    assert products["summary"]["twi_thresholds"]["method"] == "median_mad_fixed_v2"
    assert products["rasters"]["contributing_area_km2"].shape == elevation.shape
    assert all(level % 20 == 0 for level, _line in products["contours"])
    assert products["summary"]["contour_interval_m"] == 20


def test_dynamic_contour_interval_uses_only_aoi_relief_and_bounds_levels():
    mask = np.zeros((7, 7), dtype=bool)
    mask[2:5, 2:5] = True
    elevation = np.full((7, 7), 100000, dtype=np.float32)
    elevation[2:5, 2:5] = np.tile([102, 103, 104], (3, 1))
    grid = TerrainGrid(CRS.from_epsg(32643), Affine(15, 0, 0, 0, -15, 105),
                       7, 7, mask, box(30, 30, 75, 75))

    products = derive_terrain_products(elevation, np.ones_like(mask), grid)
    levels = {level for level, _ in products["contours"]}

    assert products["summary"]["contour_interval_m"] == 1
    assert levels
    assert levels <= {102.0, 103.0, 104.0}
    assert 103.0 in levels


def test_dynamic_contour_interval_rounds_and_handles_flat_terrain():
    assert contour_interval_for_relief(100) == 10
    assert contour_interval_for_relief(4) == 1
    assert contour_interval_for_relief(0.01) == 1
    assert contour_interval_for_relief(340) == 20
    assert contour_interval_for_relief(0) is None

    mask = np.ones((3, 3), dtype=bool)
    grid = TerrainGrid(CRS.from_epsg(32643), Affine(15, 0, 0, 0, -15, 45),
                       3, 3, mask, box(0, 0, 45, 45))
    products = derive_terrain_products(np.full((3, 3), 100, dtype=np.float32), mask, grid)
    assert products["summary"]["contour_interval_m"] is None
    assert products["contours"] == []


def test_explicit_contour_interval_respects_minimum():
    mask = np.ones((3, 3), dtype=bool)
    grid = TerrainGrid(CRS.from_epsg(32643), Affine(15, 0, 0, 0, -15, 45),
                       3, 3, mask, box(0, 0, 45, 45))
    elevation = np.tile([100.0, 101.0, 102.0], (3, 1))
    products = derive_terrain_products(elevation, mask, grid, contour_interval_m=0.2)
    assert products["summary"]["contour_interval_m"] == 1
    assert all(level % 1 == 0 for level, _ in products["contours"])


def test_processing_grid_can_retain_native_source_pixel_alignment():
    source_crs = CRS.from_epsg(32643)
    source_transform = Affine(15, 0, 500003, 0, -15, 4000007)
    to_geographic = Transformer.from_crs(source_crs, 4326, always_xy=True)
    corners = [
        to_geographic.transform(x, y)
        for x, y in ((500033, 3999947), (500093, 3999947), (500093, 3999887), (500033, 3999887))
    ]
    from shapely.geometry import Polygon

    grid = build_processing_grid(Polygon(corners), source_crs=source_crs, source_transform=source_transform, context_m=30)

    assert (grid.transform.c - source_transform.c) % 15 == 0
    assert (source_transform.f - grid.transform.f) % 15 == 0
