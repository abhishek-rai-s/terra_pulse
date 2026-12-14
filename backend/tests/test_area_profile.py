import numpy as np
import pytest
import datetime as dt
import json
from types import SimpleNamespace
from fastapi.testclient import TestClient
from shapely.geometry import mapping, box, shape

from helpers import make_settings
from terrapulse.api import create_app
from terrapulse.area_profile import (
    CLASS_COLORS,
    CLASS_NAMES,
    UNCLASSIFIED,
    _area_by_class,
    _transition_areas,
)
from terrapulse.lulc_source import GEE_COLLECTION, LULCItem, LULCProvider, LULCSourceError, SOURCE_VALUES
from terrapulse.run_logging import collect_timings, timed_operation


def test_stable_nine_class_schema_names_and_colors():
    assert list(CLASS_NAMES.values()) == [
        "Water", "Trees", "Flooded Vegetation", "Crops", "Built Area",
        "Bare Ground", "Snow/Ice", "Clouds", "Rangeland",
    ]
    assert CLASS_COLORS[1] == "#1a5bab"
    assert CLASS_COLORS[9] == "#c6ad8d"


@pytest.mark.parametrize("year", [2020, 2024, 2025])
def test_all_years_discover_and_read_earth_engine(monkeypatch, year):
    calls = []
    class Collection:
        def filterBounds(self, bounds):
            calls.append(bounds)
            return self
        def filterDate(self, start, end):
            calls.append((start, end))
            return self
        def getInfo(self):
            return {"features": [{"id": f"{GEE_COLLECTION}/{year}", "properties": {
                "system:footprint": mapping(box(76, 20, 77, 21))}}]}
    ee = SimpleNamespace(EEException=RuntimeError,
        Geometry=SimpleNamespace(Rectangle=lambda bounds, geodesic: bounds),
        ImageCollection=lambda name: calls.append(name) or Collection())
    monkeypatch.setattr("terrapulse.gee.initialize_earth_engine", lambda _settings: ee)
    provider = LULCProvider(settings=object())
    timings = []
    with collect_timings(timings.append):
        items = provider.search((76, 20, 77, 21), year)
    assert [(timing["process"], timing["status"]) for timing in timings] == [("LULC annual discovery", "Completed")]
    assert calls[0] == GEE_COLLECTION
    assert calls[2] == (f"{year}-01-01", f"{year + 1}-01-01")
    grid = SimpleNamespace(height=1, width=2, bounds_lonlat=(76, 20, 77, 21))
    monkeypatch.setattr(provider, "_read_gee", lambda item, _grid: np.array([[4, 0]], dtype=np.uint8))
    assert provider.read_cell(items, grid).tolist() == [[3, 255]]
    with pytest.raises(LULCSourceError, match="invalid Earth Engine identifier"):
        provider.read_cell([LULCItem("old", "https://example.com/old.tif", box(76, 20, 77, 21), SOURCE_VALUES)], grid)


def test_area_summary_reports_unclassified_pixels_separately():
    values = np.array([[1, 2, UNCLASSIFIED]], dtype=np.uint8)
    summary = _area_by_class(values, np.ones(values.shape, dtype=bool), np.array([0.01]))
    assert summary["total_area_km2"] == 0.03
    assert summary["mapped_area_km2"] == 0.02
    assert summary["unclassified_area_km2"] == 0.01
    assert summary["classes"][0]["share_of_aoi_percent"] == 100 / 3


def test_transitions_include_one_sided_data_and_exclude_neither_and_outside_aoi():
    start = np.array([[1, 2, UNCLASSIFIED, 1, UNCLASSIFIED, 2],
                      [UNCLASSIFIED, 1, 1, 1, 1, 1]], dtype=np.uint8)
    end = np.array([[1, 1, 2, UNCLASSIFIED, UNCLASSIFIED, UNCLASSIFIED],
                    [2, UNCLASSIFIED, 1, 1, 1, 1]], dtype=np.uint8)
    mask = np.array([[True, True, True, True, True, False],
                     [True, True, False, False, False, False]])
    matrix = _transition_areas(start, end, mask, np.array([0.01, 0.02]))
    assert matrix[0, 0] == 0.01
    assert matrix[1, 0] == 0.01
    assert matrix[9, 1] == pytest.approx(0.03)
    assert matrix[0, 9] == pytest.approx(0.03)
    assert matrix[9, 9] == 0
    assert matrix.sum() == pytest.approx(0.08)
    start[0, 0] = 12
    with pytest.raises(ValueError, match="invalid class code"):
        _transition_areas(start, end, mask, np.array([0.01, 0.02]))


def test_profile_reports_one_sided_flows_without_changing_class_matrix(tmp_path, monkeypatch):
    from terrapulse.area_profile import compute_area_profile
    settings = make_settings(tmp_path)
    geometry = mapping(box(*settings.bounds_lonlat))
    aoi = shape(geometry)
    provider = SimpleNamespace(search=lambda _bounds, year: [
        LULCItem(str(year), "", aoi, SOURCE_VALUES)])
    store = SimpleNamespace(request_cells=lambda _geometry: [object()])
    ctx = SimpleNamespace(mask=np.ones((1, 5), dtype=bool), row_area=np.array([0.01]),
                          area_km2=0.05, clipped=False)
    rasters = {
        2020: np.array([[1, 2, UNCLASSIFIED, 1, UNCLASSIFIED]], dtype=np.uint8),
        2021: np.array([[1, 1, 2, UNCLASSIFIED, UNCLASSIFIED]], dtype=np.uint8),
    }
    monkeypatch.setattr("terrapulse.area_profile._assemble_year",
                        lambda _s, _g, _d, _p, _key, year, *_args: rasters[year])
    monkeypatch.setattr("terrapulse.boundaries.intersecting_admin_names", lambda *_: ({}, []))
    monkeypatch.setattr("terrapulse.area_profile.year_cache_state", lambda *_args: "missing")
    result = compute_area_profile(settings, None, None, store, provider, geometry, 2020, 2021, ctx)
    transitions = result["transitions"]
    assert {(f["source"], f["target"], f["area_km2"]) for f in transitions["flows"]} == {
        (1, 1, 0.01), (2, 1, 0.01), (UNCLASSIFIED, 2, 0.01), (1, UNCLASSIFIED, 0.01)}
    assert transitions["one_sided_area_km2"] == 0.02
    assert transitions["mapped_pixel_pairs"] == 2
    assert len(transitions["matrix_km2"]) == len(transitions["matrix_km2"][0]) == 9
    assert transitions["flow_matrix_km2"][9][9] == 0


def test_no_data_selection_is_visible_only_inside_aoi(tmp_path, monkeypatch):
    from terrapulse.area_profile import render_area_profile
    settings = make_settings(tmp_path)
    geometry = mapping(box(*settings.bounds_lonlat))
    aoi = shape(geometry)
    provider = SimpleNamespace(search=lambda _bounds, year: [
        LULCItem(str(year), "", aoi, SOURCE_VALUES)])
    store = SimpleNamespace(request_cells=lambda _geometry: [object()])
    ctx = SimpleNamespace(mask=np.array([[True, True, False]]), transform=None)
    monkeypatch.setattr("terrapulse.analysis.prepare", lambda *_args: ctx)
    monkeypatch.setattr("terrapulse.area_profile.year_cache_state", lambda *_args: "missing")
    monkeypatch.setattr("terrapulse.area_profile._assemble_year",
                        lambda *_args: np.array([[1, UNCLASSIFIED, UNCLASSIFIED]], dtype=np.uint8))
    images = []
    monkeypatch.setattr("terrapulse.area_profile.to_png_mercator",
                        lambda rgba, *_args: (images.append(rgba.copy()) or b"png", []))
    row = {"geometry": json.dumps(geometry)}
    render_area_profile(settings, SimpleNamespace(crs="EPSG:7755"), None, store, provider, row, 2020)
    _, _, legend = render_area_profile(settings, SimpleNamespace(crs="EPSG:7755"), None,
                                       store, provider, row, 2020, UNCLASSIFIED)
    assert images[0][0, 1, 3] == 0
    assert images[1][0, 0, 3] == 32
    assert images[1][0, 1].tolist() == [161, 161, 170, 255]
    assert images[1][0, 2, 3] == 0
    assert legend["items"][-1]["color"] == "#a1a1aa"


@pytest.mark.parametrize("fails", [False, True])
def test_batch_worker_records_lulc_timings_even_on_failure(tmp_path, monkeypatch, fails):
    from terrapulse.analysis import AnalysisError
    settings = make_settings(tmp_path)
    app = create_app(settings, today=dt.date(2022, 1, 1))
    service, db, logger = app.state.svc, app.state.db, app.state.run_logger
    logger.root = tmp_path
    service.run_logger = logger
    geometry = mapping(box(*settings.bounds_lonlat))
    run_id = logger.create(geometry, 2020, 2020, {})
    parent = logger.start_processing(run_id)
    stage = logger.start_stage(run_id, "Site Profile processing", "GEE / Local",
                               module="area_profile", parent_id=parent)
    service._active_run_id = run_id
    service._active_batch_stage_id = stage
    aid = "profile-timing"
    db.create_analysis(aid, aid, geometry, list(settings.bounds_lonlat), 2020, 2020, "test", "area_profile")

    def compute(_settings, _grid, _db, _store, _provider, _geometry, _start, _end, _ctx, progress):
        progress("lulc_discovery", 1, 1, "Discovering")
        with timed_operation("LULC annual discovery", "GEE"):
            pass
        if fails:
            raise LULCSourceError("Discovery failed")
        return {"aoi": {}, "years": [2020], "source": {}, "software": {}, "classes": []}

    monkeypatch.setattr("terrapulse.area_profile.compute_area_profile", compute)
    if fails:
        with pytest.raises(AnalysisError, match="Discovery failed"):
            service._run(aid)
    else:
        service._run(aid)
    report = logger._path(run_id).read_text(encoding="utf-8")
    assert "LULC annual discovery requests | 1" in report
    assert "| area_profile |" in report
    assert "No Earth Engine computation was executed" not in report


@pytest.mark.parametrize("end_year", [2020, 2021])
def test_area_profile_worker_api_and_cell_cache(tmp_path, monkeypatch, end_year):
    settings = make_settings(tmp_path)
    geometry = mapping(box(*settings.bounds_lonlat))
    aoi_shape = shape(geometry)
    reads = []

    def search(_self, _bounds, year):
        if year not in (2020, 2021):
            return []
        return [LULCItem(str(year), "", aoi_shape, SOURCE_VALUES)]

    def read_cell(_self, items, cell_grid):
        reads.append(items[0].item_id)
        values = np.full((cell_grid.height, cell_grid.width), 1 if items[0].item_id == "2020" else 2, dtype=np.uint8)
        values[0, 0] = UNCLASSIFIED
        return values

    monkeypatch.setattr(LULCProvider, "search", search)
    monkeypatch.setattr(LULCProvider, "read_cell", read_cell)
    monkeypatch.setattr("terrapulse.boundaries.intersecting_admin_names", lambda *_: (
        {"village": ["Village A"], "subdistrict": ["Sub"], "district": ["District"], "state": ["State"]}, []
    ))
    app = create_app(settings, today=dt.date(2022, 1, 1))
    client = TestClient(app)
    response = client.post("/api/area-profiles", json={
        "geometry": geometry, "start_year": 2020, "end_year": end_year,
    })
    assert response.status_code == 202, response.text
    aid = response.json()["id"]
    app.state.svc.wait(aid)

    analysis = client.get(f"/api/area-profiles/{aid}")
    assert analysis.status_code == 200
    result = analysis.json()["result"]
    assert result["years"] == list(range(2020, end_year + 1))
    assert result["soil_type_profile"]["source"]["dataset"] == "INDIA_AESR.gpkg"
    assert result["administrative_areas"]["village"] == ["Village A"]
    assert result["annual"][0]["classes"][0]["pixel_count"] > 0
    if end_year == 2020:
        assert result["transitions"]["available"] is False
        assert result["transitions"]["flows"] == []
    else:
        assert result["transitions"]["available"] is True
        assert result["transitions"]["matrix_km2"][0][1] > 0
    assert any(row["product"] == "area_profile" for row in app.state.db.list_cell_products())

    point = client.get(
        f"/api/area-profiles/{aid}/class-at-point",
        params={"year": 2020, "lon": settings.region.center_lonlat[0], "lat": settings.region.center_lonlat[1]},
    )
    assert point.status_code == 200, point.text
    assert point.json()["class_name"] == "Water"
    outside = client.get(f"/api/area-profiles/{aid}/class-at-point",
                         params={"year": 2020, "lon": 0, "lat": 0})
    assert outside.status_code == 422
    assert outside.json()["detail"]["code"] == "outside_aoi"
    from terrapulse.area_profile import AreaProfileError
    with monkeypatch.context() as patch:
        def invalid_point(*_args):
            raise AreaProfileError("Cached raster is invalid")
        patch.setattr("terrapulse.area_profile.class_at_point", invalid_point)
        invalid = client.get(f"/api/area-profiles/{aid}/class-at-point",
                             params={"year": 2020, "lon": 0, "lat": 0})
        assert invalid.status_code == 422 and invalid.json()["detail"]["code"] == "invalid_point"
    preview = client.get(f"/api/area-profiles/{aid}/preview", params={"year": end_year})
    assert preview.status_code == 200
    assert preview.headers["content-type"] == "image/png"
    labels = [item["label"] for item in json.loads(preview.headers["X-Legend"])["items"]]
    assert labels[0] == ("Water" if end_year == 2020 else "Trees")
    assert "Snow/Ice" not in labels
    assert client.get(f"/api/area-profiles/{aid}/preview",
                      params={"year": end_year, "class_code": UNCLASSIFIED}).status_code == 200
    invalid_class = client.get(f"/api/area-profiles/{aid}/preview",
                               params={"year": end_year, "class_code": 10})
    assert invalid_class.status_code == 422
    selected = client.post("/api/downloads", json={
        "items": {"lulc": ["csv", "raster"], "soil": ["csv"], "aquifer": ["csv"]},
        "analyses": {"area_profile": aid},
    })
    assert selected.status_code == 200, selected.text
    import io
    import zipfile
    with zipfile.ZipFile(io.BytesIO(selected.content)) as archive:
        names = set(archive.namelist())
    assert {"lulc/lulc_annual_class_area.csv", "lulc/rasters/lulc_class_2020.tif", "manifest.json"} <= names
    assert f"lulc/rasters/lulc_class_{end_year}.tif" in names
    assert not any(name.startswith(("vegetation/", "water/")) for name in names)
    empty = client.post("/api/downloads", json={"items": {"lulc": []}})
    assert empty.status_code == 422 and empty.json()["detail"]["code"] == "nothing_selected"
    missing = client.post("/api/downloads", json={"items": {"vegetation": ["csv"]}})
    assert missing.status_code == 409 and missing.json()["detail"]["dataset"] == "vegetation"
    if end_year == 2021:
        # A repeat run is served from the cached 1 km cells without any Earth Engine discovery.
        from terrapulse.area_profile import year_cache_state, year_product_hash
        cells = app.state.svc.water_store.request_cells(geometry)
        for year in (2020, 2021):
            assert year_cache_state(settings, app.state.db, app.state.svc.grid, cells, year,
                                    year_product_hash(settings, year)) == "available"
        assert result["transitions"]["flow_class_codes"] == [*CLASS_NAMES, UNCLASSIFIED]
        assert len(result["transitions"]["matrix_km2"]) == 9
        assert len(result["transitions"]["flow_matrix_km2"]) == 10
        previous_reads = len(reads)
        monkeypatch.setattr("terrapulse.area_profile.TRANSITION_VERSION", "test-new-transition-version")
        rerun = client.post("/api/area-profiles", json={
            "geometry": geometry, "start_year": 2020, "end_year": end_year,
        }).json()
        assert not rerun["reused"] and rerun["id"] != aid
        app.state.svc.wait(rerun["id"])
        assert client.get(f"/api/area-profiles/{rerun['id']}").json()["status"] == "completed"
        assert len(reads) == previous_reads
        monkeypatch.setattr("terrapulse.soil_aquifer.SOIL_TYPE_PROFILE_VERSION", "test-new-soil-type-version")
        soil_type_rerun = client.post("/api/area-profiles", json={
            "geometry": geometry, "start_year": 2020, "end_year": end_year,
        }).json()
        assert not soil_type_rerun["reused"] and soil_type_rerun["id"] != rerun["id"]
        app.state.svc.wait(soil_type_rerun["id"])
        soil_type_result = client.get(f"/api/area-profiles/{soil_type_rerun['id']}").json()
        assert soil_type_result["status"] == "completed"
        assert soil_type_result["result"]["soil_type_profile"]["source"]["dataset"] == "INDIA_AESR.gpkg"
        assert len(reads) == previous_reads
    result["source"]["collection"] = "old-mixed-source"
    result_path = settings.analyses_dir / aid / "result.json"
    result_path.write_text(json.dumps(result))
    for path in ("preview", "class-at-point"):
        old = client.get(f"/api/area-profiles/{aid}/{path}",
                         params={"year": 2020, "lon": 0, "lat": 0})
        assert old.status_code == 409 and old.json()["detail"]["code"] == "source_changed"
