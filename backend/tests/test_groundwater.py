import json
import hashlib
import ssl
import datetime as dt
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest
from shapely.geometry import box

from terrapulse.groundwater import GroundwaterService, load_wris_mappings


ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("valid_count", [1, 11])
def test_refresh_fetches_only_new_complete_month_and_applies_cached_profile(tmp_path, monkeypatch, valid_count):
    from terrapulse import groundwater

    class Today(dt.date):
        @classmethod
        def today(cls):
            return cls(2023, 11, 1)

    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(groundwater.dt, "date", Today)
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    station_id = hashlib.sha1(b"cgwb|S1").hexdigest()[:20]
    with service.connect() as db:
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,agency,latitude,longitude)
                      VALUES(?,?,?,?,?)""", (station_id, "S1", "CGWB", 23.25, 77.4))
        db.execute("""INSERT INTO groundwater_monthly VALUES(?,?,?,?,?,?,?,?)""",
                   (station_id, "2023-09", 4, None, 1, "qc_approved", "low", "HGZ"))
        db.execute("""INSERT INTO groundwater_qc_profiles VALUES(?,?,?,?,?,?,?,?)""",
                   (station_id, 100, 5, 1, 2, 8, "historical", "previous"))
        db.execute("""INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)""",
                   ("State", "District", "CGWB", "2020-01-01", "2023-09-30", "complete", "previous"))
    calls = []
    def api_rows(state, district, agency, start, end):
        calls.append((state, district, agency, start, end))
        return [{"stationCode": "S1", "datatypeCode": "HGZ", "dataValue": value,
                 "latitude": 23.25, "longitude": 77.4, "dataTime": f"2023-10-{day:02d}"}
                for day, value in enumerate([5] * valid_count + [30], 1)]

    monkeypatch.setattr(service, "_api_rows", api_rows)
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2020, 2023)["failed_requests"] == 0
    assert calls == [("State", "District", "CGWB", "2023-10-01", "2023-10-31")]
    with service.connect() as db:
        monthly = [tuple(row) for row in db.execute(
            "SELECT month,groundwater_mbgl,valid_observation_count FROM groundwater_monthly ORDER BY month")]
        profile = tuple(db.execute("SELECT sample_count,mean_value,std_value,lower_3sigma,upper_3sigma FROM groundwater_qc_profiles").fetchone())
        audit = db.execute("SELECT COUNT(*) FROM groundwater_qc_audit WHERE rule='THREE_SIGMA'").fetchone()[0]
    assert monthly == [("2023-09", 4, 1), ("2023-10", 5, valid_count)]
    assert profile == (100, 5, 1, 2, 8)
    assert audit == 1
    assert service.refresh(geom, 2020, 2023)["failed_requests"] == 0
    assert len(calls) == 1


def test_refresh_fetches_only_gaps_in_completed_coverage(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    with service.connect() as db:
        db.executemany("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)", [
            ("State", "District", "CGWB", "2023-01-01", "2023-03-31", "complete", "previous"),
            ("State", "District", "CGWB", "2023-06-01", "2023-09-30", "complete", "previous"),
            ("State", "District", "CGWB", "2023-04-01", "2023-12-31", "failed: error", "previous"),
        ])
    calls = []
    monkeypatch.setattr(service, "_api_rows", lambda state, district, agency, start, end:
                        calls.append((start, end)) or [])
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    assert calls == [("2023-04-01", "2023-05-31"), ("2023-10-01", "2023-12-31")]
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    assert len(calls) == 2


def test_refresh_failed_gap_keeps_cached_data_and_retries_gaps(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    with service.connect() as db:
        db.executemany("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)", [
            ("State", "District", "CGWB", "2023-01-01", "2023-03-31", "complete", "previous"),
            ("State", "District", "CGWB", "2023-06-01", "2023-09-30", "complete", "previous"),
        ])
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude)
                      VALUES('cached','S1',23.25,77.4)""")
        db.execute("""INSERT INTO groundwater_monthly VALUES('cached','2023-03',4,NULL,1,'qc_approved','low','HGZ')""")
    calls = []
    def api_rows(state, district, agency, start, end):
        calls.append((start, end))
        if start == "2023-10-01":
            raise RuntimeError("request failed")
        return []

    monkeypatch.setattr(service, "_api_rows", api_rows)
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 1
    with service.connect() as db:
        complete = db.execute("SELECT COUNT(*) FROM groundwater_coverage WHERE status='complete'").fetchone()[0]
        cached = db.execute("SELECT groundwater_mbgl FROM groundwater_monthly").fetchone()[0]
    assert complete == 2
    assert cached == 4
    monkeypatch.setattr(service, "_api_rows", lambda state, district, agency, start, end:
                        calls.append((start, end)) or [])
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    assert calls == [("2023-04-01", "2023-05-31"), ("2023-10-01", "2023-12-31")] * 2


def test_refresh_rolls_back_partial_processing_on_out_of_range_data(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    station_id = hashlib.sha1(b"cgwb|S1").hexdigest()[:20]
    with service.connect() as db:
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,station_name,latitude,longitude)
                      VALUES(?,?,?,?,?)""", (station_id, "S1", "Cached", 23.25, 77.4))
        db.execute("""INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)""",
                   ("State", "District", "CGWB", "2023-01-01", "2023-09-30", "complete", "previous"))
    rows = [{"stationCode": "S1", "stationName": "Changed", "datatypeCode": "HGZ",
             "dataValue": 5, "latitude": 23.25, "longitude": 77.4, "dataTime": date}
            for date in ("2023-10-01", "2023-09-01")]
    monkeypatch.setattr(service, "_api_rows", lambda *_args: rows)
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    result = service.refresh(geom, 2023, 2023)
    with service.connect() as db:
        name = db.execute("SELECT station_name FROM groundwater_stations WHERE station_id=?", (station_id,)).fetchone()[0]
        failed = db.execute("SELECT status FROM groundwater_coverage WHERE status LIKE 'failed:%'").fetchone()[0]
    assert result["failed_requests"] == 1
    assert result["observations_updated"] == 0
    assert name == "Cached"
    assert "outside the requested date ranges" in failed


def test_refresh_checks_coverage_independently_for_each_agency(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [
        ("Madhya Pradesh", "Bhopal", "Madhya Pradesh", "Bhopal")])
    with service.connect() as db:
        db.executemany("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)", [
            ("Madhya Pradesh", "Bhopal", "CGWB", "2023-01-01", "2023-09-30", "complete", "previous"),
            ("Madhya Pradesh", "Bhopal", "Madhya Pradesh GW", "2023-01-01", "2023-12-31", "complete", "previous"),
        ])
    calls = []
    monkeypatch.setattr(service, "_api_rows", lambda state, district, agency, start, end:
                        calls.append((agency, start, end)) or [])
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    assert calls == [("CGWB", "2023-10-01", "2023-12-31")]


def test_refresh_keeps_previously_excluded_station_excluded(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    station_id = hashlib.sha1(b"cgwb|S1").hexdigest()[:20]
    with service.connect() as db:
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude,station_status,exclusion_reason)
                      VALUES(?,?,?,?,?,?)""", (station_id, "S1", 23.25, 77.4, "excluded", "wellDepth=1 project rule"))
    monkeypatch.setattr(service, "_api_rows", lambda *_args: [{
        "stationCode": "S1", "datatypeCode": "HGZ", "dataValue": 5, "wellDepth": 100,
        "latitude": 23.25, "longitude": 77.4, "dataTime": "2023-10-01",
    }])
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    with service.connect() as db:
        status = tuple(db.execute("SELECT station_status,exclusion_reason FROM groundwater_stations").fetchone())
        count = db.execute("SELECT COUNT(*) FROM groundwater_monthly").fetchone()[0]
    assert status == ("excluded", "wellDepth=1 project rule")
    assert count == 0


def test_refresh_reports_groups_and_completed_api_pages(tmp_path, monkeypatch):
    from terrapulse import groundwater

    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [
        ("State", "Cached", "State", "Cached"), ("State", "New", "State", "New")])
    monkeypatch.setattr(groundwater, "urlopen", lambda *_args, **_kwargs: BytesIO(b"[]"))
    with service.connect() as db:
        db.execute("INSERT INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                   ("State", "Cached", "CGWB", "2020-01-01", "2020-12-31", "complete", "previous"))
    events = []
    result = service.refresh(box(77.39, 23.24, 77.41, 23.26).__geo_interface__, 2020, 2020,
                             progress=lambda *event: events.append(event))
    assert result["failed_requests"] == 0
    assert events == [(0, 2, 0), (1, 2, 0), (1, 2, 1), (2, 2, 1)]


def test_wris_pagination_retries_interrupted_page(monkeypatch):
    from terrapulse import groundwater

    calls = []
    def open_page(request, timeout):
        query = parse_qs(urlparse(request.full_url).query)
        page = int(query["page"][0])
        size = int(query["size"][0])
        calls.append((page, size))
        if (page, size) == (1, 1000) or (page, size) == (4, 250) and calls.count((4, 250)) == 1:
            raise ssl.SSLError("interrupted transfer")
        rows = [{"id": n} for n in range(1000)] if size == 1000 else (
            [{"id": n} for n in range(1000, 1250)] if page == 4 else [{"id": 1250}]
        )
        return BytesIO(json.dumps(rows).encode())

    monkeypatch.setattr(groundwater, "urlopen", open_page)
    monkeypatch.setattr(groundwater.time, "sleep", lambda _: None)
    rows = list(GroundwaterService._api_rows("State", "District", "Agency", "2020-01-01", "2020-12-31"))
    assert [row["id"] for row in rows] == list(range(1251))
    assert calls == [(0, 1000), (1, 1000), (4, 250), (4, 250), (5, 250)]


def test_wris_cancellation_stops_before_requesting_next_page(monkeypatch):
    from terrapulse import groundwater

    calls = []
    def open_page(request, timeout):
        calls.append(int(parse_qs(urlparse(request.full_url).query)["page"][0]))
        return BytesIO(json.dumps([{"id": n} for n in range(1000)]).encode())

    def check_cancelled():
        if calls:
            raise groundwater.GroundwaterCancelled()

    monkeypatch.setattr(groundwater, "urlopen", open_page)
    with pytest.raises(groundwater.GroundwaterCancelled):
        list(GroundwaterService._api_rows("State", "District", "Agency", "2020-01-01", "2020-12-31", check_cancelled))
    assert calls == [0]


@pytest.mark.parametrize("response", [
    {"message": "error"},
    {"statusCode": 500, "message": "No data found for the given criteria.", "data": [{"id": 1}]},
    [None],
])
def test_wris_rejects_malformed_response(monkeypatch, response):
    from terrapulse import groundwater

    monkeypatch.setattr(groundwater, "urlopen", lambda *_args, **_kwargs: BytesIO(json.dumps(response).encode()))
    with pytest.raises(ValueError, match="Unexpected India-WRIS response on page 0"):
        list(GroundwaterService._api_rows("State", "District", "Agency", "2020-01-01", "2020-12-31"))


def test_wris_retries_overlapping_pages_and_rejects_persistent_overlap(monkeypatch):
    from terrapulse import groundwater

    calls = []
    def open_page(request, timeout):
        page = int(parse_qs(urlparse(request.full_url).query)["page"][0])
        calls.append(page)
        rows = [{"id": n} for n in range(1000)] if page == 0 else [{"id": 999}]
        return BytesIO(json.dumps(rows).encode())

    monkeypatch.setattr(groundwater, "urlopen", open_page)
    monkeypatch.setattr(groundwater.time, "sleep", lambda _: None)
    with pytest.raises(ValueError, match="overlaps earlier pages"):
        list(GroundwaterService._api_rows("State", "District", "Agency", "2020-01-01", "2020-01-01"))
    assert calls == [0, 1, 1, 1]


def test_wris_splits_overlapping_date_range_without_leaking_partial_results(monkeypatch):
    from terrapulse import groundwater

    calls = []
    def open_page(request, timeout):
        query = parse_qs(urlparse(request.full_url).query)
        start, end = query["startdate"][0], query["enddate"][0]
        page = int(query["page"][0])
        calls.append((start, end, page))
        if (start, end) == ("2020-01-01", "2020-01-02"):
            rows = [{"id": n} for n in range(1000)] if page == 0 else [{"id": 999}]
        else:
            rows = [{"date": start}]
        return BytesIO(json.dumps(rows).encode())

    monkeypatch.setattr(groundwater, "urlopen", open_page)
    monkeypatch.setattr(groundwater.time, "sleep", lambda _: None)
    rows = list(GroundwaterService._api_rows("State", "District", "Agency", "2020-01-01", "2020-01-02"))
    assert rows == [{"date": "2020-01-01"}, {"date": "2020-01-02"}]
    assert calls[-2:] == [("2020-01-01", "2020-01-01", 0), ("2020-01-02", "2020-01-02", 0)]


@pytest.mark.parametrize("full_page_first", [False, True])
def test_wris_accepts_explicit_no_data_response(monkeypatch, full_page_first):
    from terrapulse import groundwater

    def open_page(request, timeout):
        page = int(parse_qs(urlparse(request.full_url).query)["page"][0])
        response = ([{"id": n} for n in range(1000)] if full_page_first and page == 0 else
                    {"statusCode": 500, "message": "No data found for the given criteria.", "data": []})
        return BytesIO(json.dumps(response).encode())

    monkeypatch.setattr(groundwater, "urlopen", open_page)
    rows = list(GroundwaterService._api_rows("State", "District", "Agency", "2020-01-01", "2020-01-01"))
    assert len(rows) == (1000 if full_page_first else 0)


def test_wris_split_failure_preserves_cached_data_and_incomplete_coverage(tmp_path, monkeypatch):
    from terrapulse import groundwater

    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])

    def window(_state, _district, _agency, start, end):
        if start != end:
            raise groundwater.WrisPageOverlapError("overlapping pages")
        raise RuntimeError("single-day request failed")

    monkeypatch.setattr(GroundwaterService, "_api_rows_window", staticmethod(window))
    with service.connect() as db:
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude)
                      VALUES('cached','S1',23.25,77.4)""")
        db.execute("""INSERT INTO groundwater_monthly VALUES('cached','2019-01',4,NULL,1,'qc_approved','low','HGZ')""")
    result = service.refresh(box(77.39, 23.24, 77.41, 23.26).__geo_interface__, 2023, 2023)
    with service.connect() as db:
        coverage = db.execute("SELECT status FROM groundwater_coverage").fetchone()[0]
        cached = db.execute("SELECT groundwater_mbgl FROM groundwater_monthly").fetchone()[0]
    assert result["failed_requests"] == 1
    assert coverage == "failed: single-day request failed"
    assert cached == 4


def test_wris_failed_page_does_not_mark_coverage_complete(tmp_path, monkeypatch):
    from terrapulse import groundwater

    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    monkeypatch.setattr(groundwater.time, "sleep", lambda _: None)
    def open_page(request, timeout):
        page = int(parse_qs(urlparse(request.full_url).query)["page"][0])
        if page == 0:
            return BytesIO(json.dumps([{}] * 1000).encode())
        raise ssl.SSLError("interrupted transfer")

    monkeypatch.setattr(groundwater, "urlopen", open_page)
    result = service.refresh(box(77.39, 23.24, 77.41, 23.26).__geo_interface__, 2023, 2023)
    with service.connect() as db:
        coverage = db.execute("SELECT status FROM groundwater_coverage").fetchone()[0]
        stations = db.execute("SELECT COUNT(*) FROM groundwater_stations").fetchone()[0]
    assert result["failed_requests"] == 1
    assert coverage.startswith("failed: ")
    assert stations == 0


def test_repository_wris_mapping_contains_manual_narmadapuram_alias():
    states, districts = load_wris_mappings(ROOT / "config" / "wris_administrative_mapping.json")
    assert states == {}
    assert districts[("madhya pradesh", "narmadapuram")] == ["Hoshangabad"]


def test_wris_mapping_accepts_state_aliases_and_multiple_district_names(tmp_path):
    path = tmp_path / "mapping.json"
    path.write_text(json.dumps({
        "state_aliases": {"Boundary State": "API State"},
        "district_aliases": [{"boundary_state": "Boundary State", "boundary_district": "New Name",
                              "api_districts": ["Old Name", "Alternate Name"]}],
    }), encoding="utf-8")
    states, districts = load_wris_mappings(path)
    assert states["boundary state"] == "API State"
    assert districts[("boundary state", "new name")] == ["Old Name", "Alternate Name"]


def test_wris_mapping_rejects_duplicate_district_aliases(tmp_path):
    path = tmp_path / "mapping.json"
    entry = {"boundary_state": "State", "boundary_district": "District", "api_districts": ["Old"]}
    path.write_text(json.dumps({"state_aliases": {}, "district_aliases": [entry, entry]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Duplicate WRIS district mapping"):
        load_wris_mappings(path)


def test_cached_depths_use_available_station_elevations_after_refresh(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    station_id = hashlib.sha1(b"cgwb|S1").hexdigest()[:20]
    with service.connect() as db:
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,station_name,agency,latitude,longitude,dem_elevation_m,elevation_status,dem_vertical_datum)
                      VALUES(?,?,?,?,?,?,?,?,?)""", (station_id, "S1", "Station", "CGWB", 23.25, 77.4, 100, "valid", "EGM96"))
        db.execute("""INSERT INTO groundwater_monthly VALUES(?,?,?,?,?,?,?,?)""",
                   (station_id, "2019-01", 4, None, 1, "qc_approved", "low", "HGZ"))

    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    historical = service.result(geom)
    assert historical["monthly"][0]["groundwater_elevation_idw"] == pytest.approx(96)
    assert historical["stations"][0]["groundwater_elevation_m"] == pytest.approx(96)

    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    monkeypatch.setattr(service, "_api_rows", lambda *_args: [{
        "stationCode": "S1", "stationName": "Station", "datatypeCode": "HGZ",
        "dataValue": 7, "latitude": 23.25, "longitude": 77.4, "dataTime": "2023-01-15",
    }])
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    with service.connect() as db:
        stored = db.execute("SELECT groundwater_elevation_m FROM groundwater_monthly WHERE month='2023-01'").fetchone()[0]
    assert stored == pytest.approx(93)
    assert service.result(geom)["monthly"][-1]["groundwater_elevation_idw"] == pytest.approx(93)


def test_amsl_idw_and_change_use_available_valid_stations(tmp_path):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    with service.connect() as db:
        db.executemany("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude,
                          dem_elevation_m,elevation_status,dem_vertical_datum) VALUES(?,?,?,?,?,?,?)""", [
            ("paired", "P", 23.25, 77.41, 100, "valid", "EGM96"),
            ("new", "N", 23.25, 77.42, 200, "valid", "EGM96"),
            ("missing", "M", 23.25, 77.43, None, "unavailable", "EGM96"),
            ("rejected", "R", 23.25, 77.44, 500, "valid", "EGM96"),
        ])
        rows = [("paired", "2020-01", 10, None, 1, "qc_approved", "low", "HGZ"),
                ("paired", "2021-01", 20, None, 1, "qc_approved", "low", "HGZ"),
                ("missing", "2020-01", 1, None, 1, "qc_approved", "low", "HGZ"),
                ("rejected", "2020-01", 1, None, 1, "rejected", "low", "HGZ")]
        rows.extend(("new", f"2021-{month:02}", 20, None, 1, "qc_approved", "low", "HGZ")
                    for month in (1, 3, 6, 10))
        db.executemany("INSERT INTO groundwater_monthly VALUES(?,?,?,?,?,?,?,?)", rows)
    geom = box(77.399, 23.249, 77.401, 23.251).__geo_interface__
    result = service.result(geom)
    january = result["monthly"][0]
    assert january["groundwater_elevation_idw"] == pytest.approx(90)
    assert january["stations_used"] == 1
    assert result["change"]["change_m"] == pytest.approx(10, abs=0.01)
    assert result["change"]["baseline_m"] == pytest.approx(90)
    assert result["change"]["matched_seasons"] == 1
    assert all("groundwater_mbgl" not in row for row in result["stations"])
    assert next(row for row in result["stations"] if row["station_id"] == "missing")["conversion_status"] == "missing_elevation"
    audit = service.result(geom, include_audit=True)
    assert next(row for row in audit["stations"] if row["station_id"] == "paired")["groundwater_mbgl"] == 10


def test_station_search_buffers_the_aoi_edge_not_the_centroid(tmp_path):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    with service.connect() as db:
        db.executemany("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude,
                          dem_elevation_m,elevation_status,dem_vertical_datum) VALUES(?,?,?,?,?,?,?)""", [
            ("inside", "I", 23.25, 77.45, 100, "valid", "EGM96"),
            ("edge", "E", 23.25, 77.53, 100, "valid", "EGM96"),   # ~3 km outside, ~13 km from centroid
            ("far", "F", 23.25, 77.62, 100, "valid", "EGM96"),    # ~12 km outside
        ])
        db.executemany("INSERT INTO groundwater_monthly VALUES(?,?,?,?,?,?,?,?)", [
            (station, "2020-01", 10, None, 1, "qc_approved", "low", "HGZ") for station in ("inside", "edge", "far")])
    result = service.result(box(77.3, 23.15, 77.5, 23.35).__geo_interface__)
    stations = {row["station_id"]: row for row in result["stations"]}
    assert set(stations) == {"inside", "edge"}
    assert stations["inside"]["distance_km"] == 0
    assert stations["edge"]["distance_km"] == pytest.approx(3.07, abs=0.1)
    assert stations["edge"]["centroid_distance_km"] > 10
    assert result["monthly"][0]["stations_used"] == 2
    assert result["monthly"][0]["selection_radius_km"] == 10


def test_change_without_common_stations_uses_each_years_idw(tmp_path):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    with service.connect() as db:
        db.executemany("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude,
                          dem_elevation_m,elevation_status,dem_vertical_datum) VALUES(?,?,?,?,?,?,?)""", [
            ("old", "O", 23.25, 77.41, 100, "valid", "EGM96"),
            ("new", "N", 23.25, 77.42, 200, "valid", "EGM96"),
        ])
        rows = [("old", "2020-01", 10, None, 1, "qc_approved", "low", "HGZ")]
        rows.extend(("new", f"2021-{month:02}", 20, None, 1, "qc_approved", "low", "HGZ")
                    for month in (1, 3, 6, 10))
        db.executemany("INSERT INTO groundwater_monthly VALUES(?,?,?,?,?,?,?,?)", rows)
    result = service.result(box(77.399, 23.249, 77.401, 23.251).__geo_interface__)
    assert result["change"]["baseline_m"] == pytest.approx(90)
    assert result["change"]["current_m"] == pytest.approx(180)
    assert result["change"]["change_m"] == pytest.approx(90)


def test_amsl_idw_uses_each_station_elevation_and_ignores_invalid_datum(tmp_path):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    with service.connect() as db:
        db.executemany("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude,
                          dem_elevation_m,elevation_status,dem_vertical_datum) VALUES(?,?,?,?,?,?,?)""", [
            ("a", "A", 23.25, 77.41, 100, "valid", "EGM96"),
            ("b", "B", 23.25, 77.42, 200, "valid", "EGM96"),
            ("bad", "X", 23.25, 77.43, 500, "valid", "unknown"),
        ])
        db.executemany("INSERT INTO groundwater_monthly VALUES(?,?,?,?,?,?,?,?)", [
            ("a", "2020-01", 10, None, 1, "qc_approved", "low", "HGZ"),
            ("b", "2020-01", 20, None, 1, "qc_approved", "low", "HGZ"),
            ("bad", "2020-01", 1, None, 1, "qc_approved", "low", "HGZ"),
        ])
    geometry = box(77.399, 23.249, 77.401, 23.251).__geo_interface__
    first = service.result(geometry)
    second = service.result(geometry)
    station_values = {row["station_id"]: row for row in first["stations"]}
    assert station_values["a"]["groundwater_elevation_m"] == 90
    assert station_values["b"]["groundwater_elevation_m"] == 180
    assert station_values["bad"]["conversion_status"] == "invalid_datum"
    assert station_values["bad"]["groundwater_elevation_m"] is None
    assert 90 <= first["monthly"][0]["groundwater_elevation_idw"] <= 180
    assert first["monthly"][0]["stations_used"] == 2
    assert second["monthly"] == first["monthly"]


def test_old_groundwater_cache_requires_explicit_reset(tmp_path):
    path = tmp_path / "groundwater.sqlite"
    service = GroundwaterService(path, "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    with service.connect() as db:
        db.execute("INSERT INTO groundwater_stations(station_id,station_code) VALUES('old','O')")
        db.execute("DELETE FROM groundwater_metadata WHERE key='processing_version'")
    service = GroundwaterService(path, "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    with pytest.raises(RuntimeError, match="cache is incompatible"):
        service.result(box(77.399, 23.249, 77.401, 23.251).__geo_interface__)


def test_change_compares_matching_seasonal_means_and_ignores_incomplete_later_year():
    from terrapulse.groundwater import _groundwater_change

    monthly = [{"month": month, "groundwater_elevation_idw": value}
               for month, value in (("2020-01", 90), ("2020-02", 110), ("2020-03", 70),
                                    ("2021-01", 95), ("2021-02", 105), ("2021-03", 80),
                                    ("2021-04", 120), ("2021-06", 5), ("2021-10", 5),
                                    ("2022-01", 10))]
    change = _groundwater_change(monthly)
    assert change["baseline_year"] == 2020
    assert change["current_year"] == 2021
    assert change["baseline_m"] == pytest.approx(85)
    assert change["current_m"] == pytest.approx(100)
    assert change["change_m"] == pytest.approx(15)
    assert change["matched_seasons"] == 2
    assert _groundwater_change(monthly[:3]) is None
    decline = [{"month": month, "groundwater_elevation_idw": value}
               for month, value in (("2020-01", 100), ("2021-01", 90), ("2021-03", 90),
                                    ("2021-06", 90), ("2021-10", 90))]
    assert _groundwater_change(decline)["change_m"] == pytest.approx(-10)


def test_changed_station_coordinates_invalidate_derived_elevations(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    station_id = hashlib.sha1(b"cgwb|S1").hexdigest()[:20]
    with service.connect() as db:
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude,
                      dem_elevation_m,elevation_status,dem_vertical_datum) VALUES(?,?,?,?,?,?,?)""",
                   (station_id, "S1", 23.25, 77.40, 100, "valid", "EGM96"))
        db.execute("INSERT INTO groundwater_monthly VALUES(?,?,?,?,?,?,?,?)",
                   (station_id, "2020-01", 4, 96, 1, "qc_approved", "low", "HGZ"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    monkeypatch.setattr(service, "_api_rows", lambda *_args: [{
        "stationCode": "S1", "datatypeCode": "HGZ", "dataValue": 7,
        "latitude": 23.25, "longitude": 77.41, "dataTime": "2023-01-15",
    }])
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    with service.connect() as db:
        station = db.execute("SELECT dem_elevation_m,elevation_status FROM groundwater_stations WHERE station_id=?", (station_id,)).fetchone()
        historical = db.execute("SELECT groundwater_mbgl,groundwater_elevation_m FROM groundwater_monthly WHERE month='2020-01'").fetchone()
    assert tuple(station) == (None, "not_sampled")
    assert tuple(historical) == (4, None)


def test_station_that_moves_and_moves_back_in_one_batch_loses_its_dem_sample(tmp_path, monkeypatch):
    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    station_id = hashlib.sha1(b"cgwb|S1").hexdigest()[:20]
    with service.connect() as db:
        db.execute("""INSERT INTO groundwater_stations(station_id,station_code,latitude,longitude,
                      dem_elevation_m,elevation_status,dem_vertical_datum) VALUES(?,?,?,?,?,?,?)""",
                   (station_id, "S1", 23.25, 77.40, 100, "valid", "EGM96"))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    monkeypatch.setattr(service, "_api_rows", lambda *_args: [
        {"stationCode": "S1", "datatypeCode": "HGZ", "dataValue": 7, "latitude": 23.25, "longitude": lon,
         "dataTime": f"2023-01-{day:02d}"} for day, lon in ((10, 77.41), (20, 77.40))])
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    with service.connect() as db:
        station = db.execute("SELECT latitude,longitude,dem_elevation_m,elevation_status FROM groundwater_stations").fetchone()
    assert tuple(station) == (23.25, 77.40, None, "not_sampled")


def test_refresh_holds_no_connection_during_wris_requests(tmp_path, monkeypatch):
    from terrapulse import groundwater

    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    open_connections = []
    real_connect = groundwater.db_connect

    def tracked_connect(target):
        connection = real_connect(target)
        real_close = connection.close
        open_connections.append(connection)
        def close():
            if connection in open_connections:
                open_connections.remove(connection)
            real_close()
        connection.close = close
        return connection

    monkeypatch.setattr(groundwater, "db_connect", tracked_connect)
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    seen = []
    def api_rows(*_args):
        seen.append(len(open_connections))
        return [{"stationCode": "S1", "datatypeCode": "HGZ", "dataValue": 7, "latitude": 23.25,
                 "longitude": 77.40, "dataTime": "2023-01-15"}]
    monkeypatch.setattr(service, "_api_rows", api_rows)
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023) == {"districts": 1, "observations_updated": 1, "failed_requests": 0}
    assert seen == [0]
    assert open_connections == []


def test_refresh_retries_a_group_whose_connection_dropped(tmp_path, monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    from terrapulse import dbconn

    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(dbconn, "RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    monkeypatch.setattr(service, "_api_rows", lambda *_args: [
        {"stationCode": "S1", "datatypeCode": "HGZ", "dataValue": 7, "latitude": 23.25, "longitude": 77.40,
         "dataTime": "2023-01-15"}])
    real_store, attempts = service._store_group, []
    def store_group(db, *args):
        attempts.append(1)
        result = real_store(db, *args)
        if len(attempts) == 1:   # the writes were sent, then the connection dropped before the commit
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        return result
    monkeypatch.setattr(service, "_store_group", store_group)
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023) == {"districts": 1, "observations_updated": 1, "failed_requests": 0}
    assert len(attempts) == 2
    with service.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM groundwater_monthly").fetchone()[0] == 1
        assert db.execute("SELECT status FROM groundwater_coverage").fetchone()[0] == "complete"


def test_qc_audit_keeps_one_row_per_station_rule_and_day(tmp_path, monkeypatch):
    from terrapulse import groundwater

    class Today(dt.date):
        @classmethod
        def today(cls):
            return cls(2023, 11, 1)

    service = GroundwaterService(tmp_path / "groundwater.sqlite", "missing.gpkg", "missing.json",
                                 tmp_path / "data", SimpleNamespace(version="test_grid"))
    monkeypatch.setattr(groundwater.dt, "date", Today)
    monkeypatch.setattr(service, "_districts", lambda _geom: [("State", "District", "State", "District")])
    # Three readings on Oct 2 with the wrong sign (HGZ must be positive), one on Oct 3, one good reading.
    readings = [("2023-10-01", 5), ("2023-10-02T06:00", -1.5), ("2023-10-02T12:00", -2.5),
                ("2023-10-02T18:00", -3.5), ("2023-10-03", -4.0)]
    monkeypatch.setattr(service, "_api_rows", lambda *args: [
        {"stationCode": "S1", "datatypeCode": "HGZ", "dataValue": value, "latitude": 23.25, "longitude": 77.4,
         "dataTime": stamp} for stamp, value in readings])
    geom = box(77.39, 23.24, 77.41, 23.26).__geo_interface__
    assert service.refresh(geom, 2023, 2023)["failed_requests"] == 0
    with service.connect() as db:
        rows = [tuple(row) for row in db.execute(
            "SELECT event_start,event_end,affected_count,value,last_value FROM groundwater_qc_audit "
            "WHERE rule='DATATYPE_SIGN_MISMATCH' ORDER BY event_start")]
        monthly = db.execute("SELECT valid_observation_count FROM groundwater_monthly").fetchall()
    assert rows == [("2023-10-02", "2023-10-02", 3, -1.5, -3.5), ("2023-10-03", "2023-10-03", 1, -4.0, -4.0)]
    assert [row[0] for row in monthly] == [1]          # the QC decision itself is unchanged: only one reading kept


def test_legacy_qc_audit_rows_are_compacted_once(tmp_path):
    import sqlite3

    path = tmp_path / "groundwater.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("""CREATE TABLE groundwater_qc_audit (
            id INTEGER PRIMARY KEY AUTOINCREMENT, station_id TEXT NOT NULL, event_start TEXT,
            event_end TEXT, rule TEXT NOT NULL, category TEXT NOT NULL, affected_count INTEGER NOT NULL,
            value REAL, action TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL)""")
        legacy = [("S1", "2023-10-02", "2023-10-02", "DATATYPE_SIGN_MISMATCH", "sign", 1, -1.0),
                  ("S1", "2023-10-02", "2023-10-02", "DATATYPE_SIGN_MISMATCH", "sign", 1, -2.0),
                  ("S1", "2023-10-03", "2023-10-03", "DATATYPE_SIGN_MISMATCH", "sign", 1, -3.0),
                  ("S1", "2023-01-01", "2023-08-01", "REPEATED_VALUE_RUN", "plateau", 8, 4.0),
                  ("S1", "2023-01-01", "2023-08-01", "REPEATED_VALUE_RUN", "plateau", 8, 4.0)]
        db.executemany("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,"
                       "value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,'excluded','r','t')", legacy)
    service = GroundwaterService(path, "missing.gpkg", "missing.json", tmp_path / "data",
                                 SimpleNamespace(version="test_grid"))
    with service.connect() as db:
        rows = [tuple(row) for row in db.execute(
            "SELECT rule,event_start,affected_count,value,last_value FROM groundwater_qc_audit ORDER BY rule,event_start")]
    assert rows == [("DATATYPE_SIGN_MISMATCH", "2023-10-02", 2, -1.0, -2.0),
                    ("DATATYPE_SIGN_MISMATCH", "2023-10-03", 1, -3.0, -3.0),
                    ("REPEATED_VALUE_RUN", "2023-01-01", 8, 4.0, None)]
    # Opening again finds the unique key and leaves the rows alone.
    GroundwaterService(path, "missing.gpkg", "missing.json", tmp_path / "data", SimpleNamespace(version="test_grid"))
    with service.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM groundwater_qc_audit").fetchone()[0] == 3
