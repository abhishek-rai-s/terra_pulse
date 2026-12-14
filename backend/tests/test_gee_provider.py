import datetime as dt
import io
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest
import rasterio
from rasterio.transform import Affine
from shapely.geometry import box, mapping

from terrapulse.db import DB
from terrapulse.grid import build_grid
from terrapulse.settings import load
from terrapulse.spatial_cache import CellRasterStore
from helpers import make_settings


def test_initialize_eecu_tracking_sets_default_workload_tag(monkeypatch):
    from terrapulse.eecu import initialize_eecu_tracking

    calls = []
    ee = SimpleNamespace(
        data=SimpleNamespace(setDefaultWorkloadTag=lambda tag: calls.append(tag))
    )
    monkeypatch.setattr("terrapulse.gee.initialize_earth_engine", lambda _settings: ee)
    settings = SimpleNamespace(
        data_source=SimpleNamespace(gee_project_id="test-project")
    )
    project = initialize_eecu_tracking(
        settings,
        "terrapulse-20261125-abc123",
    )
    assert project == "test-project"
    assert calls == ["terrapulse-20261125-abc123"]


def test_discovery_captures_profiles_for_each_request(monkeypatch):
    from terrapulse import gee

    @contextmanager
    def profile_printing(destination):
        yield
        destination.write(" EECU·s PeakMem Count Description\n 0.123 1k 1 Test\n")

    class Collection:
        def filterBounds(self, _value): return self
        def filterDate(self, *_values): return self
        def sort(self, _value): return self
        def aggregate_array(self, key):
            return SimpleNamespace(getInfo=lambda: ["asset"] if key == "system:id" else [0])

    ee = SimpleNamespace(
        EEException=RuntimeError, profilePrinting=profile_printing,
        ImageCollection=lambda _collection: Collection(),
        Geometry=SimpleNamespace(Rectangle=lambda *_args, **_kwargs: None),
    )
    monkeypatch.setattr(gee, "_ee", lambda _settings: ee)
    captured = []
    with gee.collect_profiles(captured.append):
        scenes, _ = gee.discover_dynamic_world(None, (0, 0, 1, 1), dt.date(2020, 1, 1), dt.date(2020, 1, 31))
    assert len(scenes) == 1
    assert [item["operation"] for item in captured] == ["2020-01 scene IDs", "2020-01 acquisition times"]
    assert all("0.123" in item["profile"] and item["error"] is None for item in captured)


def test_profiler_failure_does_not_hide_request_result_or_request_error():
    from terrapulse.gee import _profile_call, collect_profiles

    @contextmanager
    def failing_profiler(destination):
        yield
        raise RuntimeError("profile retrieval failed")

    ee = SimpleNamespace(EEException=RuntimeError, profilePrinting=failing_profiler)
    captured = []
    with collect_profiles(captured.append):
        assert _profile_call(ee, "success", lambda: 42) == 42
        with pytest.raises(ValueError, match="request failed"):
            _profile_call(ee, "failure", lambda: (_ for _ in ()).throw(ValueError("request failed")))
    assert "profile retrieval failed" in captured[0]["error"]
    assert captured[1]["error"] == "Earth Engine request failed."


def test_raster_download_is_timed_separately(tmp_path, monkeypatch):
    from terrapulse import gee
    from terrapulse.run_logging import collect_timings

    settings = make_settings(tmp_path)
    scene = SimpleNamespace(id="scene", datetime=dt.datetime(2020, 1, 10))
    grid = SimpleNamespace(transform=Affine.identity(), crs="EPSG:4326", width=1, height=1)
    monkeypatch.setattr(gee, "_ee", lambda _settings: object())
    monkeypatch.setattr(gee, "_monthly_image", lambda *_args: SimpleNamespace(getDownloadURL=lambda _params: "test"))
    monkeypatch.setattr(gee.urllib.request, "urlopen", lambda *_args, **_kwargs: io.BytesIO(b"raster"))
    monkeypatch.setattr(gee, "validate_monthly_geotiff", lambda *_args: {
        "max_ndvi": np.ones((1, 1), dtype=np.int16), "min_ndvi": np.ones((1, 1), dtype=np.int16),
        "n_valid": np.ones((1, 1), dtype=np.uint8), "n_above": np.ones((1, 1), dtype=np.uint8),
    })
    timings = []
    with collect_timings(timings.append):
        gee.read_month_gee(settings, [scene], grid, ())
    assert [(item["process"], item["status"]) for item in timings] == [("Raster download", "Completed")]
    assert timings[0]["duration_seconds"] >= 0


def test_gee_provider_is_selected_without_touching_live_credentials(monkeypatch, tmp_path):
    monkeypatch.setenv("GEE_PROJECT_ID", "test-project")
    calls = []
    def fake_discover(settings, bbox, start, end):
        calls.append((bbox, start, end))
        return ["scene"], []

    from terrapulse import gee
    monkeypatch.setattr(gee, "discover_gee", fake_discover)
    settings = make_settings(tmp_path)
    cache = CellRasterStore(settings, DB(settings.db_path), build_grid(settings))
    result = cache.discover((70, 20, 71, 21), dt.date(2024, 1, 1), dt.date(2024, 1, 31))
    assert result == (["scene"], [])
    assert calls and calls[0][0] == (70, 20, 71, 21)


def test_gee_collection_is_part_of_sparse_product_hash():
    settings = load(overrides={"data_source": {"gee_project_id": "test-project"}})
    other_collection = load(overrides={"data_source": {
        "gee_project_id": "test-project", "gee_collection": "COPERNICUS/S2_SR"
    }})
    assert settings.store_hash != other_collection.store_hash


def test_missing_gee_project_has_actionable_error(monkeypatch):
    from terrapulse.gee import GEEError, _ee
    monkeypatch.delenv("GEE_PROJECT_ID", raising=False)
    settings = SimpleNamespace(data_source=SimpleNamespace(gee_project_id=""))
    try:
        _ee(settings)
    except GEEError as exc:
        assert "project_id" in str(exc)
    else:
        raise AssertionError("Expected missing-project configuration to fail")


def test_monthly_geotiff_band_order_types_alignment_and_nodata(tmp_path):
    from terrapulse.core import NODATA_I16
    from terrapulse.gee import validate_monthly_geotiff
    S = make_settings(tmp_path)
    grid = build_grid(S)
    h, w = grid.height, grid.width
    raw = np.zeros((4, h, w), dtype=np.int32)
    raw[0] = 6500
    raw[1] = 2200
    raw[2] = 3
    raw[3] = 2
    raw[0, 0, 0] = raw[1, 0, 0] = NODATA_I16
    raw[2, 0, 0] = raw[3, 0, 0] = 0
    path = tmp_path / "monthly.tif"
    with rasterio.open(path, "w", driver="GTiff", width=w, height=h, count=4, dtype="int32",
                       crs=grid.crs, transform=grid.transform) as dst:
        dst.write(raw)
    arrays = validate_monthly_geotiff(path, grid, 31)
    assert list(arrays) == ["max_ndvi", "min_ndvi", "n_valid", "n_above"]
    assert arrays["max_ndvi"].dtype == np.int16 and arrays["n_valid"].dtype == np.uint8
    assert arrays["max_ndvi"][1, 1] == 6500 and arrays["n_valid"][1, 1] == 3
    assert arrays["max_ndvi"][0, 0] == NODATA_I16 and arrays["n_valid"][0, 0] == 0


def test_monthly_geotiff_rejects_shifted_transform(tmp_path):
    from terrapulse.gee import GEEError, validate_monthly_geotiff
    S = make_settings(tmp_path)
    grid = build_grid(S)
    path = tmp_path / "shifted.tif"
    with rasterio.open(path, "w", driver="GTiff", width=grid.width, height=grid.height, count=4,
                       dtype="int32", crs=grid.crs, transform=grid.transform * Affine.translation(1, 0)) as dst:
        dst.write(np.zeros((4, grid.height, grid.width), dtype=np.int32))
    try:
        validate_monthly_geotiff(path, grid, 31)
    except GEEError as exc:
        assert "transform" in str(exc)
    else:
        raise AssertionError("Shifted monthly raster must be rejected")


def test_gee_monthly_cache_fills_and_reuses_full_cells(tmp_path, monkeypatch):
    S = load(overrides={"paths": {"data_dir": str(tmp_path / "data")},
                        "cache": {"mode": "sparse"},
                        "data_source": {"provider": "gee", "gee_project_id": "test-project"}}).ensure_dirs()
    grid = build_grid(S)
    db = DB(S.db_path)
    scene = SimpleNamespace(id="mock-s2-scene", datetime=dt.datetime(2020, 1, 10, tzinfo=dt.timezone.utc),
                            red="B4", nir="B8", scl="SCL", baseline="COPERNICUS/S2_SR_HARMONIZED")
    calls = []

    def fake_month(_settings, scenes, subgrid, valid_classes, retries):
        value = 5000 if not calls else 8000
        calls.append((subgrid.width, subgrid.height, tuple(valid_classes), retries))
        return {"max_ndvi": np.full((subgrid.height, subgrid.width), value, np.int16),
                "min_ndvi": np.full((subgrid.height, subgrid.width), 1000, np.int16),
                "n_valid": np.full((subgrid.height, subgrid.width), 2, np.uint8),
                "n_above": np.full((subgrid.height, subgrid.width), 1, np.uint8)}, [{"id": scene.id, "status": "ok"}]

    monkeypatch.setattr("terrapulse.gee.read_month_gee", fake_month)
    cache = CellRasterStore(S, db, grid, discover_fn=lambda *_args: ([scene], []))
    lon, lat = S.region.center_lonlat
    initial = mapping(box(lon - .0007, lat - .0007, lon + .0002, lat + .0007))
    expanded = mapping(box(lon - .0007, lat - .0007, lon + .0014, lat + .0007))
    assert cache.ensure_request(initial, ["2020-01"])["2020-01"] == "valid"
    first_call_count = len(calls)
    assert first_call_count >= 1
    common = {S.grid.version + f"_{ix}_{iy}" for ix, iy, _, _ in cache.request_cells(initial)}
    cell_id = next(iter(common))
    arrays, coverage = cache.read_cell(cell_id, "2020-01")
    assert coverage.all()  # the first AOI populates the whole 1 km cell
    assert cache.ensure_request(expanded, ["2020-01"])["2020-01"] == "valid"
    assert len(calls) == first_call_count  # this expanded AOI still touches only that cell
    arrays, coverage = cache.read_cell(cell_id, "2020-01")
    values = set(np.unique(arrays["max_ndvi"][coverage]).tolist())
    assert values == {5000}
    group = cache._open_group(cell_id, "2020-01")
    assert group.attrs["processing_version"] == "gee_monthly_metrics_v1"
    assert group.attrs["band_names"] == ["max_ndvi", "min_ndvi", "n_valid", "n_above"]
    calls_after_expansion = len(calls)
    cache.ensure_request(expanded, ["2020-01"])
    assert len(calls) == calls_after_expansion
