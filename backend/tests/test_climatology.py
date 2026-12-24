import sqlite3
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from shapely.geometry import box, mapping

from terrapulse.climate_config import OpenMeteoConfig
from terrapulse.climatology import DAILY_VARIABLES, SOIL_MOISTURE_VARIABLES, OpenMeteoClimateService, OpenMeteoService
from terrapulse.api import create_app
from helpers import make_settings


def service(tmp_path):
    return OpenMeteoService(tmp_path / "climate.sqlite", tmp_path, (67, 5, 99, 37),
                            OpenMeteoConfig(max_locations_per_request=20))


def fake_weather(cells, start, end, values=None):
    dates = []
    cursor = start
    while cursor <= end:
        dates.append(cursor.isoformat())
        cursor += timedelta(days=1)
    result = []
    for index, cell in enumerate(cells):
        data = values or {
            "precipitation_sum": [1.0 + day for day in range(len(dates))],
            "temperature_2m_mean": [10.0 + day for day in range(len(dates))],
            "temperature_2m_max": [15.0 + day for day in range(len(dates))],
            "temperature_2m_min": [5.0 + day for day in range(len(dates))],
            "soil_moisture_0_to_7cm_mean": [0.10 + day * 0.01 for day in range(len(dates))],
            "soil_moisture_7_to_28cm_mean": [0.20 + day * 0.01 for day in range(len(dates))],
            "soil_moisture_28_to_100cm_mean": [0.30 + day * 0.01 for day in range(len(dates))],
            "soil_moisture_0_to_100cm_mean": [0.25 + day * 0.01 for day in range(len(dates))],
        }
        result.append({"latitude": cell["latitude"], "longitude": cell["longitude"],
                       "elevation": 100, "timezone": "Asia/Kolkata",
                       "daily": {"time": dates, **data}})
    return result


def test_daily_values_aggregate_to_month_and_cache_is_reused(tmp_path, monkeypatch):
    climate = service(tmp_path)
    calls = []
    monkeypatch.setattr(climate, "_latest_date", lambda: date(2025, 1, 31))
    monkeypatch.setattr(climate, "_request", lambda cells, start, end: calls.append((start, end, len(cells))) or fake_weather(cells, start, end))
    geom = mapping(box(77.18, 28.48, 77.32, 28.60))

    result = climate.query(geom, "2025-01-01", "2025-01-02", "2025-01")
    month = result["monthly"][0]
    assert month["precipitation_mm"] == pytest.approx(3.0)
    assert month["temperature_c"] == pytest.approx(10.5)
    assert month["temperature_max_c"] == pytest.approx(15.5)
    assert month["temperature_min_c"] == pytest.approx(5.5)
    assert month["precipitation_coverage_pct"] == pytest.approx(100)
    assert month["is_partial"] is True
    assert len(result["spatial_distribution"]["features"]) > 0
    assert result["source"]["dataset"] == "era5"

    full_month = climate.query(geom, "2025-01-01", "2025-01-31", "2025-01")
    assert full_month["monthly"][0]["precipitation_mm"] == pytest.approx(sum(range(1, 32)))
    assert full_month["monthly"][0]["temperature_c"] == pytest.approx(25.0)
    assert len(calls) == 1


def test_daily_retention_keeps_recent_days_and_serves_old_months_from_summaries(tmp_path, monkeypatch):
    climate = OpenMeteoService(tmp_path / "climate.sqlite", tmp_path, (67, 5, 99, 37),
                               OpenMeteoConfig(daily_retention_months=3))
    calls = []
    monkeypatch.setattr(climate, "_latest_date", lambda: date(2025, 6, 30))
    monkeypatch.setattr(climate, "_request", lambda cells, start, end: calls.append((start, end)) or fake_weather(cells, start, end))
    geom = mapping(box(77.18, 28.48, 77.32, 28.60))

    def daily_days():
        with sqlite3.connect(tmp_path / "climate.sqlite") as db:
            return db.execute("SELECT MIN(observed_on), MAX(observed_on) FROM openmeteo_daily").fetchone()

    first = climate.query(geom, "2025-01-01", "2025-06-30")
    assert calls == [(date(2025, 1, 1), date(2025, 6, 30))]
    assert daily_days() == ("2025-04-01", "2025-06-30")   # Jan–Mar pruned, Apr–Jun kept

    calls.clear()
    again = climate.query(geom, "2025-01-01", "2025-06-30")
    assert calls == []                                    # pruned months come from their monthly summaries
    assert again["monthly"] == first["monthly"]

    old_only = climate.query(geom, "2025-02-01", "2025-02-28")
    assert calls == []
    assert old_only["monthly"][0]["precipitation_mm"] == first["monthly"][1]["precipitation_mm"]
    assert old_only["summary"]["latest_data"] == "2025-02-28"

    part = climate.query(geom, "2025-01-10", "2025-01-20")
    assert calls == [(date(2025, 1, 1), date(2025, 1, 31))]   # a part-month needs its days back
    assert part["monthly"][0]["precipitation_mm"] == pytest.approx(sum(range(10, 21)))
    assert climate.query(geom, "2025-01-01", "2025-06-30")["monthly"] == first["monthly"]


def test_existing_sqlite_weather_cache_migrates_without_losing_climate_values(tmp_path):
    db_path = tmp_path / "legacy-climate.sqlite"
    with sqlite3.connect(db_path) as db:
        db.executescript("""
            CREATE TABLE openmeteo_points (
                cell_id TEXT PRIMARY KEY, latitude REAL NOT NULL, longitude REAL NOT NULL,
                returned_latitude REAL, returned_longitude REAL, elevation_m REAL,
                timezone TEXT, model TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE openmeteo_daily (
                cell_id TEXT NOT NULL, observed_on TEXT NOT NULL,
                precipitation_mm REAL, temperature_mean_c REAL,
                temperature_max_c REAL, temperature_min_c REAL,
                quality_status TEXT NOT NULL DEFAULT 'valid',
                PRIMARY KEY(cell_id, observed_on)
            );
            CREATE TABLE openmeteo_monthly (
                cell_id TEXT NOT NULL, month TEXT NOT NULL,
                precipitation_mm REAL, temperature_mean_c REAL,
                temperature_max_c REAL, temperature_min_c REAL,
                precipitation_days INTEGER NOT NULL, temperature_days INTEGER NOT NULL,
                valid_days INTEGER NOT NULL, processing_version TEXT NOT NULL,
                PRIMARY KEY(cell_id, month)
            );
            INSERT INTO openmeteo_points VALUES
                ('era5_land:28.5000:77.2000', 28.5, 77.2, 28.5, 77.2, 100, 'Asia/Kolkata', 'era5_land', '2025-01-03');
            INSERT INTO openmeteo_daily VALUES
                ('era5_land:28.5000:77.2000', '2025-01-01', 1, 10, 15, 5, 'valid');
            INSERT INTO openmeteo_monthly VALUES
                ('era5_land:28.5000:77.2000', '2025-01', 1, 10, 15, 5, 1, 1, 1, 'ERA5-Land reanalysis');
        """)

    OpenMeteoService(db_path, tmp_path, (67, 5, 99, 37), OpenMeteoConfig(), model="era5_land")
    with sqlite3.connect(db_path) as db:
        daily_columns = {row[1] for row in db.execute("PRAGMA table_info(openmeteo_daily)")}
        monthly_columns = {row[1] for row in db.execute("PRAGMA table_info(openmeteo_monthly)")}
        daily = db.execute(
            "SELECT temperature_mean_c,soil_moisture_0_7cm,soil_moisture_fetched "
            "FROM openmeteo_daily WHERE observed_on='2025-01-01'").fetchone()
        monthly = db.execute(
            "SELECT temperature_mean_c,soil_moisture_processed "
            "FROM openmeteo_monthly WHERE month='2025-01'").fetchone()
    assert {"soil_moisture_0_7cm", "soil_moisture_fetched"} <= daily_columns
    assert {"soil_moisture_0_100cm", "soil_moisture_processed"} <= monthly_columns
    assert daily == (10, None, 0)
    assert monthly == (10, 0)


def test_missing_data_is_not_zero_and_unavailable_archive_dates_are_reported(tmp_path, monkeypatch):
    climate = service(tmp_path)
    monkeypatch.setattr(climate, "_latest_date", lambda: date(2025, 1, 1))
    def one_day(cells, start, end):
        return fake_weather(cells, start, end, {name: [None] for name in DAILY_VARIABLES})
    monkeypatch.setattr(climate, "_request", one_day)
    result = climate.query(mapping(box(77.18, 28.48, 77.32, 28.60)), "2025-01-01", "2025-01-02", "2025-01")
    assert result["monthly"][0]["precipitation_mm"] is None
    assert result["monthly"][0]["temperature_c"] is None
    assert result["summary"]["aoi_grid_coverage_pct"] == 0
    assert result["summary"]["unavailable_period"] == {"start_date": "2025-01-02", "end_date": "2025-01-02"}


def test_combined_products_use_era5_for_rain_and_era5_land_for_temperature(tmp_path, monkeypatch):
    config = OpenMeteoConfig()
    rainfall = OpenMeteoService(tmp_path / "climate.sqlite", tmp_path, (67, 5, 99, 37), config,
        model="era5", variables=("precipitation_sum",), grid_spacing_degrees=0.25)
    temperature = OpenMeteoService(tmp_path / "climate.sqlite", tmp_path, (67, 5, 99, 37), config,
        model="era5_land",
        variables=("temperature_2m_mean", "temperature_2m_max", "temperature_2m_min", *SOIL_MOISTURE_VARIABLES),
        grid_spacing_degrees=0.1)
    monkeypatch.setattr(rainfall, "_latest_date", lambda: date(2025, 1, 31))
    monkeypatch.setattr(temperature, "_latest_date", lambda: date(2025, 1, 31))
    monkeypatch.setattr(rainfall, "_request", lambda cells, start, end: fake_weather(cells, start, end))
    monkeypatch.setattr(temperature, "_request", lambda cells, start, end: fake_weather(cells, start, end))

    result = OpenMeteoClimateService(rainfall, temperature, seasons={
        "WN": [1, 2], "SM": [3, 4, 5], "MO": [6, 7, 8, 9], "PM": [10, 11, 12],
    }).query(
        mapping(box(77.18, 28.48, 77.32, 28.60)), "2025-01-01", "2025-01-31", "2025-01")
    assert result["sources"]["precipitation"]["dataset"] == "era5"
    assert result["sources"]["precipitation"]["resolution_km"] == 25
    assert result["sources"]["temperature"]["dataset"] == "era5_land"
    assert result["sources"]["temperature"]["resolution_km"] == 11
    assert result["monthly"][0]["precipitation_mm"] == pytest.approx(sum(range(1, 32)))
    assert result["monthly"][0]["temperature_c"] == pytest.approx(25.0)
    assert result["monthly_climatology"][0]["observations"] == [sum(range(1, 32))]
    assert len(result["temperature_climatology"]) == 1
    assert result["temperature_climatology"][0]["observations"] == [25.0]
    assert result["temperature_climatology"][0]["q1_c"] == pytest.approx(25.0)
    assert result["temperature_climatology"][0]["median_c"] == pytest.approx(25.0)
    assert result["temperature_climatology"][0]["q3_c"] == pytest.approx(25.0)
    assert result["spatial_distribution"]["temperature"]["features"]
    assert result["monthly"][0]["soil_moisture_0_7cm_mean"] == pytest.approx(0.25)
    assert result["soil_moisture"]["summary"]["profile_average"] == pytest.approx(0.4)
    assert result["soil_moisture"]["seasonal"][0]["season"] == "WN"
    assert result["soil_moisture"]["monthly_distributions"]["soil_moisture_0_7cm"][0]["samples"] == 1


def test_soil_moisture_enriches_existing_temperature_cache_without_erasing_it(tmp_path, monkeypatch):
    config = OpenMeteoConfig(max_locations_per_request=20)
    geometry = mapping(box(77.18, 28.48, 77.32, 28.60))
    legacy = OpenMeteoService(tmp_path / "soil.sqlite", tmp_path, (67, 5, 99, 37), config,
        model="era5_land", variables=("temperature_2m_mean", "temperature_2m_max", "temperature_2m_min"),
        grid_spacing_degrees=0.1)
    monkeypatch.setattr(legacy, "_latest_date", lambda: date(2025, 1, 2))
    monkeypatch.setattr(legacy, "_request", lambda cells, start, end: fake_weather(cells, start, end))
    legacy.query(geometry, "2025-01-01", "2025-01-02")

    soil = OpenMeteoService(tmp_path / "soil.sqlite", tmp_path, (67, 5, 99, 37), config,
        model="era5_land",
        variables=("temperature_2m_mean", "temperature_2m_max", "temperature_2m_min", *SOIL_MOISTURE_VARIABLES),
        grid_spacing_degrees=0.1)
    calls = []
    monkeypatch.setattr(soil, "_latest_date", lambda: date(2025, 1, 2))
    monkeypatch.setattr(soil, "_request", lambda cells, start, end: calls.append((start, end)) or fake_weather(cells, start, end))
    result = soil.query(geometry, "2025-01-01", "2025-01-02")

    assert len(calls) == 1
    assert result["monthly"][0]["temperature_c"] == pytest.approx(10.5)
    assert result["monthly"][0]["soil_moisture_0_100cm_mean"] == pytest.approx(0.255)
    with soil._connect() as db:
        rows = db.execute("SELECT soil_moisture_fetched FROM openmeteo_daily").fetchall()
    assert rows and all(row[0] == 1 for row in rows)


def test_soil_moisture_products_use_configured_seasons_and_complete_month_samples(tmp_path):
    config = OpenMeteoConfig()
    service = OpenMeteoService(tmp_path / "soil-products.sqlite", tmp_path, (67, 5, 99, 37), config)
    seasons = {"WN": [1, 2], "SM": [3, 4, 5], "MO": [6, 7, 8, 9], "PM": [10, 11, 12]}
    climate = OpenMeteoClimateService(service, service, seasons=seasons)
    monthly = []
    for month in range(1, 13):
        item = {"month": f"2024-{month:02d}", "is_partial": False,
                "precipitation_mm": 300 if month in (6, 7, 8, 9) else
                50 if month in (10, 11, 12) else 100 if month in (1, 2) else 200}
        for field in ("soil_moisture_0_7cm", "soil_moisture_7_28cm",
                      "soil_moisture_28_100cm", "soil_moisture_0_100cm"):
            item[f"{field}_mean"] = month / 100
            item[f"{field}_valid_area_days"] = month * 100
            item[f"{field}_valid_observations"] = month
            item[f"{field}_coverage_pct"] = 100
        monthly.append(item)

    result = climate._soil_moisture_products(monthly, "2024-01-01", "2024-12-31", {})
    assert result["summary"]["wettest_rainfall_season"] == "MO"
    assert result["summary"]["driest_rainfall_season"] == "PM"
    assert result["seasonal"][0]["season"] == "WN"
    assert result["monthly_distributions"]["soil_moisture_0_7cm"][0]["observations"] == [{"year": 2024, "value": 0.01}]
    assert result["summary"]["profile_average"] == pytest.approx(
        sum((month / 100) * (month * 100) for month in range(1, 13)) / sum(month * 100 for month in range(1, 13)),
        abs=0.00001)


@pytest.mark.parametrize("geometry", [mapping(box(0, 0, 0, 0)), mapping(box(10, 10, 11, 11).boundary),
                                        {"type": "Polygon", "coordinates": [[[190, 1], [191, 1], [191, 2], [190, 2], [190, 1]]]}])
def test_invalid_or_out_of_bounds_aoi_is_rejected(tmp_path, geometry):
    climate = service(tmp_path)
    with pytest.raises(ValueError, match="AOI"):
        climate.query(geometry, "2025-01-01", "2025-01-02")


def test_api_maps_provider_failures_to_service_unavailable(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    monkeypatch.setattr(OpenMeteoService, "_request", lambda *args: (_ for _ in ()).throw(RuntimeError("provider unavailable")))
    client = TestClient(create_app(settings))
    lon, lat = settings.region.center_lonlat
    response = client.post("/api/climatology/open-meteo", json={
        "geometry": mapping(box(lon - 0.005, lat - 0.005, lon + 0.005, lat + 0.005)),
        "start_date": "2020-01-01", "end_date": "2020-01-02", "selected_month": "2020-01",
    })
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "climate_processing_failed"


def test_api_records_climatology_timing_for_the_associated_run(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    app.state.run_logger.root = tmp_path / "run_logs"
    run_id = app.state.run_logger.create({"type": "Polygon"}, 2020, 2020, {})
    client = TestClient(app)
    request = {
        "geometry": mapping(box(77, 28, 77.1, 28.1)),
        "start_date": "2020-01-01", "end_date": "2020-12-31", "run_id": run_id,
    }
    monkeypatch.setattr(app.state.climatology, "query", lambda *_args: {"result": "ok"})
    assert client.post("/api/climatology/open-meteo", json=request).json() == {"result": "ok"}
    monkeypatch.setattr(app.state.climatology, "query", lambda *_args: (_ for _ in ()).throw(ValueError("invalid")))
    assert client.post("/api/climatology/open-meteo", json=request).status_code == 422
    report = app.state.run_logger._path(run_id).read_text(encoding="utf-8")
    assert "| climatology | Climatology query | 2 |" in report
    assert "| Climatology query | Independent | Network / Local | climatology / Open-Meteo |" in report
    assert "| Failed |" in report
