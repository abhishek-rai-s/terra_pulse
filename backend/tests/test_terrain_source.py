from pathlib import Path

import numpy as np
import pytest
import rasterio
from affine import Affine
from pyproj import CRS, Transformer
from rasterio.transform import from_origin

from terrapulse.grid import build_grid
from terrapulse.terrain_source import Gem15Catalog, Gem15Item, TerrainCellStore, TerrainSourceError, window_for_cell
from helpers import make_settings


@pytest.fixture
def gem15_source(tmp_path):
    settings = make_settings(tmp_path)
    grid = build_grid(settings)
    to_grid = Transformer.from_crs(4326, grid.crs, always_xy=True)
    x, y = to_grid.transform(*settings.region.center_lonlat)
    x_index, y_index = grid.cell_indices(x, y)
    cell_id = grid.cell_id(x_index, y_index)

    source_crs = CRS.from_epsg(32643)
    to_source = Transformer.from_crs(grid.crs, source_crs, always_xy=True)
    source_x, source_y = to_source.transform(x, y)
    transform = from_origin(source_x - 10_000, source_y + 10_000, 15, 15)
    height = width = 1400
    values = (np.arange(height, dtype=np.float32)[:, None] * 1000
              + np.arange(width, dtype=np.float32)[None, :])
    raster_path = tmp_path / "source.tif"
    with rasterio.open(
        raster_path, "w", driver="GTiff", width=width, height=height, count=1,
        dtype="float32", crs=source_crs, transform=transform, nodata=np.nan,
    ) as dataset:
        dataset.write(values, 1)

    document = {
        "id": "gem-15_test",
        "bbox": [75, 27, 76, 28],
        "properties": {"datetime": "2026-09-29T14:17:40Z"},
        "assets": {
            "dtm": {
                "href": str(raster_path),
                "proj:epsg": 32643,
                "proj:shape": [height, width],
                "proj:transform": list(transform)[:6],
                "raster:bands": [{
                    "name": "dtm", "data_type": "float32", "nodata": "nan",
                    "spatial_resolution": 15.0,
                }],
            },
        },
    }
    item = Gem15Item.from_stac("https://example.test/gem-15_test.json", document)
    return settings, grid, item, cell_id, values


def test_stac_item_requires_the_native_dtm_band(gem15_source):
    _, _, item, _, _ = gem15_source
    assert item.crs.to_epsg() == 32643
    assert item.resolution == 15
    assert item.transform.a == 15 and item.transform.e == -15

    invalid = {
        "id": "bad",
        "bbox": [75, 27, 76, 28],
        "properties": {"datetime": "2026-09-29T14:17:40Z"},
        "assets": {"dtm": {
            "href": "https://example.test/not-dtm.tif",
            "proj:epsg": 32643,
            "proj:shape": [10, 10],
            "proj:transform": [15, 0, 0, 0, -15, 150],
            "raster:bands": [{
                "name": "dsm", "data_type": "float32", "nodata": "nan",
                "spatial_resolution": 15,
            }],
        }},
    }
    with pytest.raises(TerrainSourceError, match="float32 dtm"):
        Gem15Item.from_stac("https://example.test/bad.json", invalid)


def test_catalog_resolves_item_urls_from_stac_links(gem15_source, monkeypatch):
    _, _, item, _, _ = gem15_source
    root_url = "https://example.test/catalog.json"
    collection_url = "https://example.test/gem-15/collection.json"
    group_url = "https://example.test/gem-15/p20_p70/catalog.json"
    item_url = "https://example.test/gem-15/p20_p70/w75s27/w75s27.json"
    documents = {
        root_url: {"links": [{"rel": "child", "href": "./gem-15/collection.json"}]},
        collection_url: {"links": [{"rel": "child", "title": "p20_p70", "href": "./p20_p70/catalog.json"}]},
        group_url: {"links": [{"rel": "item", "title": "w75s27", "href": "./w75s27/w75s27.json"}]},
        item_url: {
            "id": item.item_id,
            "bbox": [75, 27, 76, 28],
            "properties": {"datetime": "2026-09-29T14:17:40Z"},
            "assets": {"dtm": {
                "href": item.asset_href,
                "proj:epsg": item.crs.to_epsg(),
                "proj:shape": [item.height, item.width],
                "proj:transform": list(item.transform)[:6],
                "raster:bands": [{
                    "name": "dtm", "data_type": "float32", "nodata": "nan",
                    "spatial_resolution": 15.0,
                }],
            }},
        },
    }
    catalog = Gem15Catalog(root_url)
    monkeypatch.setattr(catalog, "_document", lambda url: documents[url])

    found = catalog.items_for_bounds((75.2, 27.1, 75.8, 27.9))
    assert [resolved.item_id for resolved in found] == [item.item_id]
    assert found[0].item_url == item_url


def test_cell_windows_preserve_native_pixels_and_neighbor_context(gem15_source):
    settings, grid, item, cell_id, _ = gem15_source
    version, x_text, y_text = cell_id.rsplit("_", 2)
    x_index, y_index = int(x_text), int(y_text)
    west = window_for_cell(item, grid, cell_id)
    east_id = grid.cell_id(x_index + 1, y_index)
    east = window_for_cell(item, grid, east_id)

    assert version == grid.version
    assert west.width > 0 and west.height > 0
    assert east.col_off <= west.col_off + west.width
    assert east.row_off <= west.row_off + west.height
    for window in (west, east):
        source_transform = item.transform @ Affine.translation(window.col_off, window.row_off)
        assert source_transform.a == 15 and source_transform.e == -15
        assert window.width < 100 and window.height < 100

    west_tile = TerrainCellStore(Path(settings.data_dir), grid).read_cell(item, cell_id)
    east_tile = TerrainCellStore(Path(settings.data_dir), grid).read_cell(item, east_id)
    col_start = max(int(west.col_off), int(east.col_off))
    col_end = min(int(west.col_off + west.width), int(east.col_off + east.width))
    row_start = max(int(west.row_off), int(east.row_off))
    row_end = min(int(west.row_off + west.height), int(east.row_off + east.height))
    assert col_start < col_end and row_start < row_end
    west_overlap = west_tile.values[
        row_start - int(west.row_off):row_end - int(west.row_off),
        col_start - int(west.col_off):col_end - int(west.col_off),
    ]
    east_overlap = east_tile.values[
        row_start - int(east.row_off):row_end - int(east.row_off),
        col_start - int(east.col_off):col_end - int(east.col_off),
    ]
    np.testing.assert_array_equal(west_overlap, east_overlap)


def test_cell_source_window_is_cached_and_reused(gem15_source, monkeypatch):
    _, grid, item, cell_id, _ = gem15_source
    store = TerrainCellStore(Path(gem15_source[0].data_dir), grid)
    first = store.read_cell(item, cell_id)
    assert not first.cache_hit
    assert first.values.shape[0] < 100 and first.values.shape[1] < 100
    with rasterio.open(store.cell_path(item, cell_id)) as cached:
        tags = cached.tags()
    assert tags["vertical_datum"] == "EGM96 (EPSG:5773)"
    assert tags["license"] == "CC-BY-4.0"
    assert tags["attribution"] == "This dataset is produced by Google"

    import terrapulse.terrain_source as terrain_source
    monkeypatch.setattr(
        terrain_source, "_asset_path",
        lambda _href: pytest.fail("a cached cell must not reopen the remote source"),
    )
    second = store.read_cell(item, cell_id)
    assert second.cache_hit
    assert second.transform == first.transform
    np.testing.assert_array_equal(second.values.filled(np.nan), first.values.filled(np.nan))


def test_cell_source_retries_transient_raster_io_error(gem15_source, monkeypatch):
    settings, grid, item, cell_id, _ = gem15_source
    import terrapulse.terrain_source as terrain_source

    original_open = rasterio.open
    attempts = 0

    def flaky_open(path, *args, **kwargs):
        nonlocal attempts
        if path == item.asset_href:
            attempts += 1
            if attempts == 1:
                raise rasterio.errors.RasterioIOError("temporary range request failure")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(terrain_source.rasterio, "open", flaky_open)
    monkeypatch.setattr(terrain_source.time, "sleep", lambda _delay: None)
    tile = TerrainCellStore(Path(settings.data_dir), grid).read_cell(item, cell_id)

    assert not tile.cache_hit
    assert attempts == 2


def test_cell_source_error_includes_item_and_underlying_raster_message(gem15_source, monkeypatch, tmp_path):
    settings, grid, item, cell_id, _ = gem15_source
    import terrapulse.terrain_source as terrain_source

    original_open = rasterio.open
    attempts = 0

    def failing_open(path, *args, **kwargs):
        nonlocal attempts
        if path == item.asset_href:
            attempts += 1
            raise rasterio.errors.RasterioIOError("remote object returned 503")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(terrain_source.rasterio, "open", failing_open)
    monkeypatch.setattr(terrain_source.time, "sleep", lambda _delay: None)
    store = TerrainCellStore(tmp_path / "retry-cache", grid)

    with pytest.raises(TerrainSourceError, match="remote object returned 503") as error:
        store.read_cell(item, cell_id)

    assert attempts == 3
    assert item.item_id in str(error.value)
    assert cell_id in str(error.value)


def test_terrain_aoi_orchestrates_context_cells_and_products(gem15_source, monkeypatch):
    from dataclasses import replace
    settings, grid, item, _cell_id, _values = gem15_source
    from shapely.geometry import box
    from terrapulse.terrain import fetch_terrain_windows, process_terrain_aoi
    from terrapulse.terrain_source import TerrainCellStore, TerrainWindow

    longitude, latitude = settings.region.center_lonlat
    geometry = box(longitude - 0.002, latitude - 0.002, longitude + 0.002, latitude + 0.002)
    item = replace(item, bounds=(longitude - 1, latitude - 1, longitude + 1, latitude + 1))
    monkeypatch.setattr(
        "terrapulse.terrain_source.Gem15Catalog.items_for_bounds",
        lambda _catalog, _bounds: [item],
    )

    def read_cell(_store, source_item, cell_id):
        window = window_for_cell(source_item, grid, cell_id)
        transform = source_item.transform @ Affine.translation(window.col_off, window.row_off)
        rows, cols = np.mgrid[:int(window.height), :int(window.width)]
        values = (100 + (rows + int(window.row_off)) * 0.01
                  + (cols + int(window.col_off)) * 0.01).astype(np.float32)
        return TerrainWindow(
            cell_id, source_item.item_id,
            np.ma.array(values, mask=np.zeros(values.shape, dtype=bool)),
            source_item.crs, transform, False,
        )

    monkeypatch.setattr(TerrainCellStore, "read_cell", read_cell)
    with monkeypatch.context() as context:
        context.setattr("terrapulse.terrain.derive_terrain_products",
                        lambda *_args: pytest.fail("DEM preparation must not calculate terrain derivatives"))
        terrain_grid, windows, items = fetch_terrain_windows(geometry, grid, settings.data_dir)
        assert windows and items == [item]
        assert terrain_grid.aoi_mask.any()
    progress = []
    products = process_terrain_aoi(
        geometry, grid, settings.data_dir,
        lambda done, total, label: progress.append((done, total, label)),
    )

    assert products["summary"]["valid_aoi_pct"] == 100
    assert products["metadata"]["source_items"] == [{"id": item.item_id, "updated": item.updated}]
    assert products["contours"]["type"] == "FeatureCollection"
    assert progress and progress[-1][0] == progress[-1][1]
