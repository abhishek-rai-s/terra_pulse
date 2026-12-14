import datetime as dt
import io
import zipfile
from types import SimpleNamespace
import numpy as np
import pytest
import rasterio
from shapely.geometry import box, mapping
from fastapi.testclient import TestClient

from terrapulse.gee import GEEError, validate_dynamic_world_geotiff
from terrapulse.grid import build_cell_grid
from terrapulse.water import (
    CLASS_NODATA,
    COUNT_NODATA,
    PROBABILITY_NODATA,
    SEASON_MONTHS,
    WATER_VARS,
    aggregate_season,
    annual_intensity,
    classify_monthly,
    water_class_layer,
    water_intensity_layer,
    water_thresholds,
)
from terrapulse.api import create_app
from helpers import make_settings


THRESHOLDS = {
    "probability": 0.40,
    "frequency": 0.50,
    "min_monthly_observations": 2,
    "min_seasonal_valid_months": 2,
    "min_annual_valid_seasons": 3,
}


def test_monthly_water_classification_thresholds_and_nodata():
    probability = np.array([[0.40, 0.39, 0.80, 0.80, 0.80, PROBABILITY_NODATA, 0.80]], np.float32)
    frequency = np.array([[5, 5, 4, 0, 1, COUNT_NODATA, 0]], np.uint16)
    count = np.array([[10, 10, 10, 10, 1, COUNT_NODATA, 0]], np.uint16)

    classes = classify_monthly(probability, frequency, count, THRESHOLDS)

    assert classes.tolist() == [[1, 0, 0, 0, CLASS_NODATA, CLASS_NODATA, CLASS_NODATA]]


def test_season_month_groups_and_metrics_ignore_missing_months():
    assert SEASON_MONTHS == {"WN": (1, 2), "SM": (3, 4, 5), "MO": (6, 7, 8, 9), "PM": (10, 11, 12)}
    first = {
        "water_probability": np.array([[0.20]], np.float32),
        "water_frequency": np.array([[0]], np.uint16),
        "valid_count": np.array([[2]], np.uint16),
    }
    second = {
        "water_probability": np.array([[0.80]], np.float32),
        "water_frequency": np.array([[3]], np.uint16),
        "valid_count": np.array([[4]], np.uint16),
    }
    missing = {
        "water_probability": np.array([[PROBABILITY_NODATA]], np.float32),
        "water_frequency": np.array([[COUNT_NODATA]], np.uint16),
        "valid_count": np.array([[COUNT_NODATA]], np.uint16),
    }

    result = aggregate_season([first, second, missing], THRESHOLDS)

    assert result["water_probability"][0, 0] == pytest.approx(0.5)
    assert result["water_frequency"][0, 0] == 3
    assert result["valid_count"][0, 0] == 6
    assert result["valid_month_count"][0, 0] == 2
    assert result["water_class"][0, 0] == 1
    assert aggregate_season([first], THRESHOLDS)["water_class"][0, 0] == CLASS_NODATA


def test_annual_intensity_counts_only_valid_season_classifications():
    seasons = [
        np.array([[0, 1, 1, 1, 1, 255]], np.uint8),
        np.array([[0, 0, 1, 1, 1, 255]], np.uint8),
        np.array([[0, 0, 0, 1, 1, 255]], np.uint8),
        np.array([[0, 0, 0, 0, 1, 255]], np.uint8),
    ]

    intensity, valid_seasons = annual_intensity(seasons, min_valid_seasons=3)

    assert intensity.tolist() == [[0, 1, 2, 3, 4, 255]]
    assert valid_seasons.tolist() == [[4, 4, 4, 4, 4, 0]]
    limited = [
        seasons[0], seasons[1],
        np.array([[255, 255, 0, 0, 0, 255]], np.uint8),
        np.array([[255, 255, 255, 0, 0, 255]], np.uint8),
    ]
    limited_result, limited_count = annual_intensity(limited, min_valid_seasons=3)
    assert limited_count[0, :3].tolist() == [2, 2, 3]
    assert limited_result[0, :3].tolist() == [255, 255, 2]


def test_water_map_layers_leave_nonwater_and_nodata_transparent():
    classes = np.array([[0, 1, CLASS_NODATA]], np.uint8)
    class_rgba, _ = water_class_layer(classes, "classified")
    assert class_rgba[0, :, 3].tolist() == [0, 255, 0]
    assert class_rgba[0, 1, :3].tolist() == [2, 132, 199]

    intensity = np.array([[0, 1, 4, CLASS_NODATA]], np.uint8)
    intensity_rgba, _ = water_intensity_layer(intensity, "annual")
    assert intensity_rgba[0, :, 3].tolist() == [0, 255, 255, 0]
    assert intensity_rgba[0, 1, :3].tolist() == [186, 230, 253]
    assert intensity_rgba[0, 2, :3].tolist() == [7, 89, 133]


def test_dynamic_world_geotiff_validation_preserves_nodata_and_dtypes(tmp_path):
    S = make_settings(tmp_path)
    grid = build_cell_grid(S, 0, 0)
    path = tmp_path / "water.tif"
    probability = np.full((grid.height, grid.width), 0.35, np.float32)
    frequency = np.zeros((grid.height, grid.width), np.float32)
    count = np.full((grid.height, grid.width), 3, np.float32)
    probability[0, 0] = PROBABILITY_NODATA
    frequency[0, 0] = count[0, 0] = COUNT_NODATA
    profile = {
        "driver": "GTiff", "height": grid.height, "width": grid.width, "count": 3,
        "dtype": "float32", "crs": grid.crs, "transform": grid.transform,
    }
    with rasterio.open(path, "w", **profile) as output:
        for index, (name, values) in enumerate((
            ("water_probability", probability),
            ("water_frequency", frequency),
            ("valid_count", count),
        ), 1):
            output.write(values, index)
            output.set_band_description(index, name)

    result = validate_dynamic_world_geotiff(path, grid, month_days=31)
    assert result["water_probability"].dtype == np.float32
    assert result["water_frequency"].dtype == np.uint16
    assert result["valid_count"].dtype == np.uint16
    assert result["water_frequency"][0, 0] == COUNT_NODATA
    assert result["water_frequency"][1, 1] == 0

    frequency[1, 1] = 4
    with rasterio.open(path, "r+") as output:
        output.write(frequency, 2)
    with pytest.raises(GEEError, match="exceeds valid observation count"):
        validate_dynamic_world_geotiff(path, grid, month_days=31)


def test_water_month_progress_spans_all_requested_years(tmp_path, monkeypatch):
    from terrapulse.water import compute_water
    settings = make_settings(tmp_path)
    context = SimpleNamespace(mask=np.ones((1, 1), dtype=bool), row_area=np.ones(1),
                              area_km2=1.0, clipped=False)
    monkeypatch.setattr("terrapulse.analysis.prepare", lambda *_args: context)
    progress = []
    compute_water(settings, None, None, None, 2020, 2021,
                  lambda stage, done, total, label: progress.append((stage, done, total, label)),
                  today=dt.date(2022, 1, 1), statuses={"2020-01": "no_imagery"})
    assert [item[1] for item in progress] == list(range(1, 25))
    assert {item[2] for item in progress} == {24}


def test_classification_threshold_changes_do_not_invalidate_source_cache(tmp_path):
    S = make_settings(tmp_path)
    source_hash = S.water_store_hash
    S.water.prob_threshold = 0.6
    S.water.freq_threshold = 0.8
    assert S.water_store_hash == source_hash


@pytest.mark.parametrize("product", ["vegetation", "water"])
def test_analysis_reuses_old_no_imagery_but_retries_recent_months(tmp_path, product):
    S = make_settings(tmp_path)
    app = create_app(S, today=dt.date(2021, 1, 15))
    service = app.state.svc
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - 0.00025, lat - 0.00025, lon + 0.00025, lat + 0.00025))
    store = service.water_store if product == "water" else service.store
    analysis_id, reused = service.submit(geometry, 2020, 2020, product=product)
    assert not reused

    cells = store.request_cells(geometry)
    full_cell_pixels = int((S.grid.cell_size_m / S.grid.pixel_size) ** 2)
    for ix, iy, _, _ in cells:
        cell_id = service.grid.cell_id(ix, iy)
        for month in range(1, 13):
            service.db.put_cell_product(
                S.grid.version, cell_id, f"2020-{month:02d}", store.product_hash,
                "no_imagery" if month == 9 else "valid", "unused",
                full_cell_pixels, 0, [], [], 0, product=product,
            )

    signature = store.analysis_signature(geometry, [
        f"2020-{month:02d}" for month in range(1, 13)
    ])
    service.db.update_analysis(analysis_id, status="completed", signature=signature)
    result_path = S.analyses_dir / analysis_id / "result.json"
    result_path.parent.mkdir(parents=True, exist_ok=True)
    result_path.write_text("{}")

    reused_id, reused = service.submit(geometry, 2020, 2020, product=product)
    assert reused and reused_id == analysis_id

    if product == "water":
        availability = TestClient(app).post("/api/water/cache", json={
            "geometry": geometry, "start_year": 2020, "end_year": 2020,
        })
        assert availability.status_code == 200
        assert availability.json()["missing_cell_months"] == []

    for ix, iy, _, _ in cells:
        cell_id = service.grid.cell_id(ix, iy)
        service.db.put_cell_product(
            S.grid.version, cell_id, "2020-10", store.product_hash,
            "no_imagery", "unused", full_cell_pixels, 0, [], [], 0, product=product,
        )
    signature = store.analysis_signature(geometry, [f"2020-{month:02d}" for month in range(1, 13)])
    service.db.update_analysis(analysis_id, signature=signature)
    if product == "water":
        availability = TestClient(app).post("/api/water/cache", json={
            "geometry": geometry, "start_year": 2020, "end_year": 2020,
        })
        assert {item["month"] for item in availability.json()["unavailable_cell_months"]} == {"2020-10"}

    retried_id, reused = service.submit(geometry, 2020, 2020, product=product)

    assert not reused
    assert retried_id != analysis_id


def test_water_analysis_uses_shared_cell_cache_and_durable_analysis_job(tmp_path):
    S = make_settings(tmp_path)
    app = create_app(S, today=dt.date(2021, 1, 15))
    service = app.state.svc
    lon, lat = S.region.center_lonlat
    geometry = mapping(box(lon - 0.00025, lat - 0.00025, lon + 0.00025, lat + 0.00025))
    scenes = [
        type("Scene", (), {
            "id": f"dw-{month}", "datetime": dt.datetime(2020, month, 15, tzinfo=dt.timezone.utc),
        })()
        for month in range(1, 13)
    ]
    discover_calls = []

    def discover(_bbox, start, end):
        discover_calls.append((start, end))
        return [scene for scene in scenes if start <= scene.datetime.date() <= end], []

    def read_month(month_scenes, subgrid, _classes, _retries=0):
        shape = (subgrid.height, subgrid.width)
        return {
            "water_probability": np.full(shape, 0.8, np.float32),
            "water_frequency": np.full(shape, 2, np.uint16),
            "valid_count": np.full(shape, 2, np.uint16),
        }, [{"id": scene.id, "status": "ok"} for scene in month_scenes]

    service.water_store.discover = discover
    service.water_store.read_month = read_month
    client = TestClient(app)
    submitted = client.post("/api/water/analyses", json={
        "geometry": geometry, "start_year": 2020, "end_year": 2020,
    })
    assert submitted.status_code == 202, submitted.text
    analysis_id = submitted.json()["id"]
    service.wait(analysis_id)

    response = client.get(f"/api/analyses/{analysis_id}")
    assert response.status_code == 200
    result = response.json()["result"]
    assert response.json()["product"] == "water"
    assert all(row["water_km2"] is not None for row in result["monthly"])
    for row in result["monthly"]:
        assert row["water_km2"] == pytest.approx(result["aoi"]["area_km2"], rel=0.1)
    assert [row["intensity_4_km2"] for row in result["annual"]] == [pytest.approx(result["aoi"]["area_km2"], rel=0.1)]
    assert result["water"]["thresholds"] == water_thresholds(S)

    window = app.state.svc.water_store.request_cells(geometry)
    cell_id = app.state.svc.grid.cell_id(window[0][0], window[0][1])
    cached = app.state.svc.water_store._open_group(cell_id, "2020-01")
    assert set(cached.array_keys()) == set(WATER_VARS) | {"coverage"}
    assert "water_mask" not in cached
    assert client.get(f"/api/analyses/{analysis_id}/layers").json()["water"] is True
    for layer in ("class:2020-01", "season_probability:2020-WN", "annual:2020"):
        preview = client.get(f"/api/analyses/{analysis_id}/preview", params={"layer": layer})
        assert preview.status_code == 200, preview.text
        assert preview.headers["content-type"] == "image/png"
    availability = client.post("/api/water/cache", json={
        "geometry": geometry, "start_year": 2020, "end_year": 2020,
    })
    assert availability.status_code == 200, availability.text
    assert availability.json()["missing_cell_months"] == []
    assert len(discover_calls) == 12
    assert app.state.db.list_cell_products(service.water_store.product_hash)[0]["product"] == "water"
    assert app.state.db.cell_coverage_years(S.grid.version, product="vegetation") == []

    repeated = client.post("/api/water/analyses", json={
        "geometry": geometry, "start_year": 2020, "end_year": 2020,
    })
    assert repeated.status_code == 202
    assert repeated.json() == {"id": analysis_id, "reused": True}
    assert len(discover_calls) == 12

    old_archive = S.analyses_dir / analysis_id / f"terrapulse_water_{analysis_id}_2020-2020.zip"
    with zipfile.ZipFile(old_archive, "w") as bundle:
        bundle.writestr("rasters/water_probability_2020-01.tif", b"old")
    service.db.update_analysis(analysis_id, export_status="ready")
    assert client.get(f"/api/analyses/{analysis_id}").json()["export"]["status"] is None
    assert client.get(f"/api/analyses/{analysis_id}/download/zip").status_code == 409

    exported = client.post(f"/api/analyses/{analysis_id}/export")
    assert exported.status_code == 202, exported.text
    service.wait(f"{analysis_id}-x")
    assert client.get(f"/api/analyses/{analysis_id}").json()["export"]["status"] == "ready"
    archive = client.get(f"/api/analyses/{analysis_id}/download/zip")
    assert archive.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive.content)) as bundle:
        root = f"terrapulse_{analysis_id}/"
        names = set(bundle.namelist())
        expected = {root + filename for filename in (
            "monthly.csv", "seasonal.csv", "annual.csv", "metadata.json", "aoi.geojson",
            "rasters/annual_water_intensity_2020.tif",
        )}
        expected.update(root + f"rasters/water_class_2020-{month:02d}.tif" for month in range(1, 13))
        expected.update(root + f"rasters/seasonal_water_class_2020_{season}.tif" for season in SEASON_MONTHS)
        assert names == expected
