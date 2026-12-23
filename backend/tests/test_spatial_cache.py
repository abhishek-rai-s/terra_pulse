import datetime as dt
import shutil
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import zarr
from fastapi.testclient import TestClient
from pyproj import Transformer
from shapely.geometry import box, mapping

from terrapulse.core import from_i16
from terrapulse.db import DB
from terrapulse.grid import build_grid
from terrapulse.api import create_app
from terrapulse.spatial_cache import CellRasterStore
from helpers import make_settings, make_scene, read_month


def test_compatible_cached_group_is_indexed_for_analysis_reads(tmp_path):
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    cache = CellRasterStore(S, db, grid, discover_fn=lambda *_args: pytest.fail("cache hit must not discover scenes"))
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003))
    ix, iy, _, _ = cache.request_cells(geometry)[0]
    cell_id = grid.cell_id(ix, iy)
    arrays = {
        "max_ndvi": np.full((100, 100), 7500, np.int16),
        "min_ndvi": np.full((100, 100), 1000, np.int16),
        "n_valid": np.full((100, 100), 2, np.uint8),
        "n_above": np.full((100, 100), 1, np.uint8),
    }
    coverage = np.ones((100, 100), dtype=bool)
    cache.write_cell(cell_id, "2020-01", arrays, coverage, {
        "status": "valid", "covered_pixels": 10000, "valid_pixels": 10000,
    })

    old_hash = "compatible-old-hash"
    old_path = cache.root.parent / old_hash / cell_id / "2020" / "01.zarr"
    old_path.parent.mkdir(parents=True)
    zarr.open_group(str(cache.cell_path(cell_id, "2020-01")), mode="a", zarr_format=2).attrs["product_hash"] = old_hash
    shutil.move(str(cache.cell_path(cell_id, "2020-01")), str(old_path))

    assert db.list_cell_products(S.store_hash) == []
    assert cache.index_compatible_cache(geometry, ["2020-01"]) == 1
    products = db.list_cell_products(S.store_hash)
    assert len(products) == 1
    assert Path(products[0]["storage_path"]).is_dir()

    with db.tx() as connection:
        connection.execute("DELETE FROM cell_products")
        connection.execute("DELETE FROM spatial_cells")
    assert cache.ensure_request(geometry, ["2020-01"])["2020-01"] == "valid"
    products = db.list_cell_products(S.store_hash)
    assert len(products) == 1
    assert products[0]["cell_id"] == cell_id and products[0]["covered_pixels"] == 10000
    assert Path(products[0]["storage_path"]).is_dir()

    window = grid.window_for_bounds(grid.to_grid(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003)).bounds)
    merged = cache.read_all("2020-01", window)
    assert np.all(merged["max_ndvi"] == 7500)

def test_complete_cache_hit_uses_bulk_index_without_scanning_other_versions(tmp_path, monkeypatch):
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    cache = CellRasterStore(S, db, grid, discover_fn=lambda *_args: pytest.fail("cache hit must not discover scenes"))
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003))
    cells = cache.request_cells(geometry)
    arrays = {
        "max_ndvi": np.full((100, 100), 7500, np.int16),
        "min_ndvi": np.full((100, 100), 1000, np.int16),
        "n_valid": np.full((100, 100), 2, np.uint8),
        "n_above": np.full((100, 100), 1, np.uint8),
    }
    coverage = np.ones((100, 100), dtype=bool)
    for ix, iy, _, _ in cells:
        cell_id = grid.cell_id(ix, iy)
        cache.write_cell(cell_id, "2020-01", arrays, coverage, {
            "status": "valid", "covered_pixels": 10000, "valid_pixels": 10000,
        })
        db.put_cell_product(S.grid.version, cell_id, "2020-01", S.store_hash, "valid",
                            cache.cell_path(cell_id, "2020-01"), 10000, 10000, [], [], 0.1)

    monkeypatch.setattr(db, "get_cell_product", lambda *_args: pytest.fail("cache check must use a bulk index query"))
    monkeypatch.setattr(Path, "iterdir", lambda *_args: pytest.fail("a direct cache hit must not scan other versions"))
    assert cache.ensure_request(geometry, ["2020-01"]) == {"2020-01": "valid"}


def test_on_demand_cell_month_cache_fills_touched_cells_for_later_aoi_reuse(tmp_path):
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    discover_calls = []

    def discover(bbox, start, end):
        discover_calls.append((bbox, start, end))
        return [SimpleNamespace(id=f"scene-{len(discover_calls)}", datetime=dt.datetime(2020, 1, 10),
                                red="B4", nir="B8", scl="SCL", baseline="test")], []

    cache = CellRasterStore(S, db, grid, discover_fn=discover)

    def fake_read_month(scenes, subgrid, *_args):
        value = 5000 if scenes[0].id == "scene-1" else 8000
        return {"max_ndvi": np.full((subgrid.height, subgrid.width), value, np.int16),
                "min_ndvi": np.full((subgrid.height, subgrid.width), 1000, np.int16),
                "n_valid": np.full((subgrid.height, subgrid.width), 2, np.uint8),
                "n_above": np.full((subgrid.height, subgrid.width), 1, np.uint8)}, [{"id": scenes[0].id, "status": "ok"}]
    cache.read_month = fake_read_month
    lon, lat = S.region.center_lonlat
    initial = mapping(box(lon - .0007, lat - .0007, lon + .0002, lat + .0007))
    expanded = mapping(box(lon - .0007, lat - .0007, lon + .0014, lat + .0007))

    assert cache.ensure_request(initial, ["2020-01"])["2020-01"] == "valid"
    assert cache.ensure_request(initial, ["2020-01"])["2020-01"] == "valid"
    assert len(discover_calls) == 1  # an identical request reads the cache without a catalogue query

    assert cache.ensure_request(expanded, ["2020-01"])["2020-01"] == "valid"
    assert len(discover_calls) == 1

    win = grid.window_for_bounds(grid.to_grid(box(lon - .0007, lat - .0007, lon + .0014, lat + .0007)).bounds)
    merged = cache.read_all("2020-01", win)
    ndvi = from_i16(merged["max_ndvi"])
    left = ndvi[:, :ndvi.shape[1] // 2]
    right = ndvi[:, ndvi.shape[1] // 2:]
    assert np.nanmedian(left) == pytest.approx(.5, abs=1e-3)
    assert np.nanmedian(right) == pytest.approx(.5, abs=1e-3)
    cell = cache.request_cells(expanded)[0]
    _, coverage = cache.read_cell(grid.cell_id(cell[0], cell[1]), "2020-01")
    assert coverage.all()


@pytest.mark.parametrize("product", ["vegetation", "water"])
def test_no_imagery_retries_only_recent_completed_months(tmp_path, product):
    from terrapulse.run_logging import collect_timings
    S = make_settings(tmp_path)
    grid = build_grid(S)
    db = DB(S.db_path)
    calls = []

    def discover(_bbox, start, _end):
        calls.append(start.strftime("%Y-%m"))
        return [], []

    cache = CellRasterStore(S, db, grid, discover_fn=discover, product=product)
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - .0003, lat - .0003, lon + .0003, lat + .0003))
    labels = ["2020-09", "2020-10", "2020-11", "2020-12"]
    today = dt.date(2021, 1, 15)
    timings = []
    with collect_timings(timings.append):
        assert set(cache.ensure_request(geometry, labels, today=today).values()) == {"no_imagery"}
    assert len(timings) == len(cache.request_cells(geometry)) * len(labels)
    assert all(item["process"] == "Cache write" and item["status"] == "Completed" for item in timings)
    calls.clear()
    with db.tx() as connection:
        connection.execute("DELETE FROM cell_products WHERE month = ?", ("2020-12",))

    assert set(cache.ensure_request(geometry, labels, today=today).values()) == {"no_imagery"}
    assert calls == ["2020-10", "2020-11", "2020-12"]

    calls.clear()
    cache.ensure_request(geometry, ["2020-08"], today=today)
    assert calls == ["2020-08"]

    scene = SimpleNamespace(
        id="new-scene", datetime=dt.datetime(2020, 10, 10),
        red="B4", nir="B8", scl="SCL", baseline="test",
    )
    cache.discover = lambda *_args: ([scene], [])
    cache.read_month = lambda _scenes, subgrid, *_args: (
        {name: np.ones((subgrid.height, subgrid.width), dtype=dtype)
         for name, (dtype, _fill) in cache.vars.items()},
        [{"id": scene.id, "status": "ok"}],
    )
    assert cache.ensure_request(geometry, ["2020-10"], today=today) == {"2020-10": "valid"}
    cache.discover = lambda *_args: pytest.fail("valid cached imagery must not be rechecked")
    assert cache.ensure_request(geometry, ["2020-10"], today=today) == {"2020-10": "valid"}


def test_sparse_api_accepts_a_request_outside_the_legacy_region_without_prefetch(tmp_path):
    S = make_settings(tmp_path)
    app = create_app(S)
    client = TestClient(app)
    geometry = mapping(box(79.995, 19.995, 80.005, 20.005))
    validated = client.post("/api/aoi/validate", json={"geometry": geometry})
    assert validated.status_code == 200, validated.text
    config = client.get("/api/config").json()
    assert config["crs"] == "EPSG:7755" and config["grid_version"] == "india_epsg7755_10m_v1"
    assert config["store"]["mode"] == "sparse" and config["store"]["cached_cells"] == 0
    response = client.post("/api/analyses", json={"geometry": geometry, "start_year": 2020, "end_year": 2020})
    assert response.status_code == 202, response.text
    job = app.state.db.job(response.json()["id"])
    assert job["status"] == "queued" and job["kind"] == "analysis"


def test_coverage_api_reports_distinct_available_years_per_cell(tmp_path):
    S = make_settings(tmp_path)
    app = create_app(S)
    grid = app.state.svc.grid
    lonlat = box(79.999, 19.999, 80.001, 20.001)
    projected = grid.to_grid(lonlat)
    ix, iy = grid.cell_indices((projected.bounds[0] + projected.bounds[2]) / 2,
                               (projected.bounds[1] + projected.bounds[3]) / 2)
    cell_id = grid.cell_id(ix, iy)
    db = app.state.db
    for month, status, valid in (("2020-01", "valid", 500), ("2020-02", "valid", 500),
                                 ("2021-06", "partial", 100), ("2022-01", "no_imagery", 0)):
        db.put_cell_product(S.grid.version, cell_id, month, S.store_hash, status,
                            "unused.zarr", 1000, valid, [], [], 0.1)
    db.put_cell_product(S.grid.version, cell_id, "2020-03", "water-hash", "valid",
                        "unused.zarr", 1000, 500, [], [], 0.1, product="water")
    response = TestClient(app).get("/api/coverage", params={"west": 79.99, "south": 19.99,
                               "east": 80.01, "north": 20.01})
    assert response.status_code == 200, response.text
    feature = next(item for item in response.json()["features"] if item["properties"]["cell_id"] == cell_id)
    # Three cached product-years averaged across all four products.
    assert feature["properties"]["year_count"] == 0.8
    assert feature["properties"]["vegetation_years"] == [2020, 2021]
    assert feature["properties"]["water_years"] == [2020]
    assert feature["properties"]["lulc_years"] == []
    assert feature["properties"]["groundwater_years"] == []
    assert feature["properties"]["years"] == [2020, 2021]
    assert feature["properties"]["months"] == 4
    bounds = feature["properties"]["cached_bounds"]
    coords = feature["geometry"]["coordinates"][0]
    assert bounds == pytest.approx([min(p[0] for p in coords), min(p[1] for p in coords),
                                    max(p[0] for p in coords), max(p[1] for p in coords)])


def test_groundwater_coverage_uses_complete_requests_for_all_mapped_groups(tmp_path, monkeypatch):
    import pandas as pd
    from terrapulse import groundwater as gw

    S = make_settings(tmp_path)
    app = create_app(S)
    service = app.state.groundwater
    monkeypatch.setitem(gw.AGENCIES, "test state", ["State agency"])
    monkeypatch.setattr(gw, "load_wris_mappings", lambda _: (
        {"test state": "WRIS state"}, {("test state", "test district"): ["Old", "New"]}
    ))
    district = box(80.001, 20.001, 80.006, 20.006)
    monkeypatch.setattr(gw.pyogrio, "read_dataframe", lambda *_args, **_kwargs: pd.DataFrame([
        {"state_name": "Test state", "district": "Test district", "geometry": district}
    ]))
    with service.connect() as db:
        for name in ("Old", "New"):
            for agency in ("CGWB", "State agency"):
                db.execute("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                           ("WRIS state", name, agency, "2020-01-01", "2020-12-31", "complete", "now"))
                db.execute("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                           ("WRIS state", name, agency, "2021-01-01", "2021-12-31",
                            "failed" if (name, agency) == ("New", "CGWB") else "complete", "now"))
                for start, end in (("2023-01-01", "2023-01-15"), ("2023-01-16", "2023-01-31")):
                    db.execute("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                               ("WRIS state", name, agency, start, end, "complete", "now"))
                db.execute("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                           ("WRIS state", name, agency, "2024-01-02", "2024-01-31", "complete", "now"))
    assert service.coverage_districts((79, 19, 81, 21))[0][1] == {
        *(f"2020-{month:02d}" for month in range(1, 13)), "2023-01"
    }
    grid = app.state.svc.grid
    transformer = Transformer.from_crs(4326, S.grid.crs, always_xy=True)
    inside = grid.cell_id(*grid.cell_indices(*transformer.transform(80.004, 20.004)))
    outside = grid.cell_id(*grid.cell_indices(*transformer.transform(79.99, 19.99)))
    for cell_id in (inside, outside):
        app.state.db.put_cell_product(S.grid.version, cell_id, "2020-03", "water-hash", "valid",
                                      "unused.zarr", 1000, 500, [], [], 0.1, product="water")
    client = TestClient(app)
    result = client.get("/api/coverage", params={"west": 79.99, "south": 19.99, "east": 80.01, "north": 20.01})
    assert result.status_code == 200, result.text
    features = result.json()["features"]
    assert features
    properties = {feature["properties"]["cell_id"]: feature["properties"] for feature in features}
    assert properties[inside]["groundwater_years"] == [2020, 2023]
    assert properties[inside]["year_count"] == 0.8
    assert properties[inside]["months"] == 14
    assert properties[outside]["groundwater_years"] == []
    assert properties[outside]["year_count"] == 0.2
    assert len(features) == 2


def test_groundwater_aggregate_counts_same_cells_as_detail(tmp_path, monkeypatch):
    S = make_settings(tmp_path)
    app = create_app(S)
    monkeypatch.setattr(app.state.groundwater, "coverage_districts", lambda _bounds: [
        (box(79.99, 19.99, 80.01, 20.01), {"2020-01", "2021-02"}),
        (box(80.005, 20.005, 80.015, 20.015), {"2021-02", "2022-03"}),
    ])
    client = TestClient(app)
    params = {"west": 79.98, "south": 19.98, "east": 80.02, "north": 20.02}
    assert client.get("/api/coverage", params=params).json()["features"] == []
    grid = app.state.svc.grid
    transformer = Transformer.from_crs(4326, S.grid.crs, always_xy=True)
    for lon, lat in ((79.995, 19.995), (80.007, 20.007), (80.019, 20.019)):
        cell_id = grid.cell_id(*grid.cell_indices(*transformer.transform(lon, lat)))
        app.state.db.put_cell_product(S.grid.version, cell_id, "2020-01", S.store_hash,
                                      "valid", "unused.zarr", 1000, 500, [], [], 0.1)
    detail = client.get("/api/coverage", params=params).json()
    aggregate = client.get("/api/coverage", params={"west": 75, "south": 18, "east": 85, "north": 24}).json()
    assert not detail["aggregated"] and aggregate["aggregated"]
    assert len(detail["features"]) == 3
    assert sum(feature["properties"]["covered_cells"] for feature in aggregate["features"]) == len(detail["features"])
    assert set(aggregate["years"]) == {2020, 2021, 2022}
    assert any(feature["properties"]["groundwater_years"] == [2020, 2021, 2022]
               for feature in detail["features"])


def test_coverage_api_aggregates_at_wide_zoom_instead_of_hiding_data(tmp_path):
    S = make_settings(tmp_path)
    app = create_app(S)
    db = app.state.db
    db.put_cell_products(S.grid.version, "2020-01", S.store_hash, [   # one batch: 4001 transactions are slow on PostgreSQL
        {"cell_id": f"{S.grid.version}_{ix}_0", "status": "valid", "storage_path": "unused.zarr",
         "covered_pixels": 10000, "valid_pixels": 10000, "scene_ids": [], "warnings": [], "seconds": 0.1}
        for ix in range(4001)])
    response = TestClient(app).get("/api/coverage", params={"west": -180, "south": -90, "east": 180, "north": 90})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["aggregated"] is True
    assert payload["features"]
    assert payload["resolution_km"] > 1
    props = payload["features"][0]["properties"]
    assert props["covered_cells"] <= props["total_cells"]
    assert 0 < props["coverage_pct"] < 100


def test_coverage_aggregate_bounds_include_all_cached_cells_in_partially_visible_bin(tmp_path):
    S = make_settings(tmp_path)
    app = create_app(S)
    grid = app.state.svc.grid
    client = TestClient(app)
    inverse = Transformer.from_crs(S.grid.crs, 4326, always_xy=True)
    forward = Transformer.from_crs(4326, S.grid.crs, always_xy=True)
    ox, oy = S.grid.origin_m
    size = float(S.grid.cell_size_m)
    for west in (75, 75.1, 75.2, 75.3):
        params = {"west": west, "south": 20, "east": 90, "north": 30}
        bounds = forward.transform_bounds(west, 20, 90, 30, densify_pts=21)
        factor = max(1, int(np.ceil(min(100_000, max(1_000, max(bounds[2]-bounds[0], bounds[3]-bounds[1]) / 100)) / size)))
        min_x = int(np.floor((bounds[0] - ox) / size))
        if factor >= 11 and 0 < min_x % factor < 10:
            break
    else:
        pytest.fail("Could not construct a partially visible aggregate")
    min_y = int(np.floor((bounds[1] - oy) / size))
    bx, by = min_x // factor, min_y // factor + 2
    cells = [(bx * factor + x, by * factor + y) for x in range(10) for y in range(10)]
    for ix, iy in cells:
        app.state.db.put_cell_product(S.grid.version, grid.cell_id(ix, iy), "2020-01", S.store_hash,
                                      "valid", "unused.zarr", 10000, 10000, [], [], 0.1)
    single = ((bx + 2) * factor, by * factor)
    app.state.db.put_cell_product(S.grid.version, grid.cell_id(*single), "2020-01", S.store_hash,
                                  "valid", "unused.zarr", 10000, 10000, [], [], 0.1)
    response = client.get("/api/coverage", params=params)
    assert response.status_code == 200, response.text
    feature = next(item for item in response.json()["features"]
                   if item["properties"]["cell_id"] == f"aggregate_{factor}km_{bx}_{by}")
    assert feature["properties"]["covered_cells"] == 100
    corners = [inverse.transform(ox + (ix + dx) * size, oy + (iy + dy) * size)
               for ix, iy in cells for dx, dy in ((0, 0), (0, 1), (1, 0), (1, 1))]
    assert feature["properties"]["cached_bounds"] == pytest.approx([
        min(p[0] for p in corners), min(p[1] for p in corners),
        max(p[0] for p in corners), max(p[1] for p in corners),
    ])
    single_feature = next(item for item in response.json()["features"]
                          if item["properties"]["cell_id"] == f"aggregate_{factor}km_{bx + 2}_{by}")
    single_corners = [inverse.transform(ox + (single[0] + dx) * size, oy + (single[1] + dy) * size)
                      for dx, dy in ((0, 0), (0, 1), (1, 0), (1, 1))]
    assert single_feature["properties"]["covered_cells"] == 1
    assert single_feature["properties"]["cached_bounds"] == pytest.approx([
        min(p[0] for p in single_corners), min(p[1] for p in single_corners),
        max(p[0] for p in single_corners), max(p[1] for p in single_corners),
    ])


def test_sparse_worker_completes_requested_area_and_persists_analysis(tmp_path, monkeypatch):
    S = make_settings(tmp_path)
    scene = make_scene(tmp_path, "synthetic-scene", S, 2000, 8000, 4, dt.date(2020, 1, 10))
    app = create_app(S, today=dt.date(2020, 2, 15))
    app.state.svc.store.discover = lambda *_args: ([scene], [])
    app.state.svc.store.read_month = read_month
    client = TestClient(app)
    geometry = mapping(box(79.9995, 19.9995, 80.0005, 20.0005))
    response = client.post("/api/analyses", json={"geometry": geometry, "start_year": 2020, "end_year": 2020})
    assert response.status_code == 202, response.text
    aid = response.json()["id"]
    assert app.state.svc.run_one(job_id=aid)
    row = app.state.db.get_analysis(aid)
    assert row["status"] == "completed", row["error"]
    assert (S.analyses_dir / aid / "result.json").exists()
    assert app.state.db.list_cell_products(S.store_hash)
