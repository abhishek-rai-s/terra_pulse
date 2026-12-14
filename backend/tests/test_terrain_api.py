import io
import json
import zipfile

import numpy as np
import pytest
import rasterio
from fastapi.testclient import TestClient
from PIL import Image
from pyproj import CRS, Transformer
from rasterio.features import rasterize
from shapely import transform as transform_geometry
from shapely.geometry import box, mapping, shape

from terrapulse.analysis import normalize_aoi, supported_aoi
from terrapulse.api import create_app
from terrapulse.db import hash_json
from terrapulse.terrain import build_processing_grid
from terrapulse.terrain_processing import twi_classes
from terrapulse.render import elevation_histogram_colors, terrain_layer_preview
from helpers import make_settings


def test_terrain_analysis_uses_durable_worker_and_persists_results(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)
    geometry = mapping(box(*settings.bounds_lonlat))
    grid = build_processing_grid(shape(geometry), context_m=3000)
    rows, cols = np.mgrid[:grid.height, :grid.width]
    downstream = rows * grid.width + cols + 1
    downstream[:, -1] = -1
    contributing = np.where(grid.aoi_mask, 0.1, 0.01).astype(np.float32)
    contributing[0, 0] = np.nan
    fake_products = {
        "grid": grid,
        "rasters": {
            "elevation_m": np.full((grid.height, grid.width), 125.0, dtype=np.float32),
            "slope_degrees": np.full((grid.height, grid.width), 3.0, dtype=np.float32),
            "contributing_area_km2": contributing,
            "twi": (2 + 10 * cols / max(1, grid.width - 1)).astype(np.float32),
            "twi_class": np.zeros((grid.height, grid.width), dtype=np.int8),
            "downstream_index": downstream.astype(np.int64),
        },
        "summary": {"valid_aoi_pct": 100.0, "contour_interval_m": 2.0, "twi_thresholds": {"multiplier": 2.0}},
        "contours": {"type": "FeatureCollection", "features": []},
        "metadata": {
            "vertical_datum": "EGM96 (EPSG:5773)",
            "attribution": "This dataset is produced by Google",
            "license": "CC-BY-4.0",
        },
    }

    def fake_process(_geometry, _national_grid, _data_dir, progress):
        progress(1, 1, "test-source")
        return fake_products

    monkeypatch.setattr("terrapulse.terrain.process_terrain_aoi", fake_process)
    normalized, _, _ = normalize_aoi(geometry)
    old_geometry = mapping(supported_aoi(settings, app.state.svc.grid, normalized))
    old_signature = hash_json({"dataset": "GEM-15-v1", "grid_version": settings.grid.version,
                               "resolution_m": 15, "context_m": 3000, "processing": "terrain-core-v5"})
    old_hash = hash_json({"product": "terrain", "geometry": hash_json(old_geometry), "signature": old_signature})
    old_id = app.state.db.create_analysis("oldterrain", old_hash, old_geometry, list(shape(old_geometry).bounds),
                                         0, 0, old_signature, "terrain")
    app.state.db.update_analysis(old_id, status="completed")
    old_dir = settings.analyses_dir / old_id
    old_dir.mkdir(parents=True)
    (old_dir / "result.json").write_text(json.dumps({"product": "terrain", "summary": {}}))
    submitted = client.post("/api/terrain/analyses", json={"geometry": geometry})

    assert submitted.status_code == 202, submitted.text
    aid = submitted.json()["id"]
    assert aid != old_id and submitted.json()["reused"] is False
    assert app.state.db.job(aid)["status"] == "queued"
    assert app.state.db.get_analysis(aid)["product"] == "terrain"
    assert app.state.svc.run_one(job_id=aid)

    response = client.get(f"/api/terrain/analyses/{aid}")
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["product"] == "terrain"
    assert result["summary"]["valid_aoi_pct"] == 100
    assert result["summary"]["contour_interval_m"] == 2.0
    assert client.get(f"/api/terrain/analyses/{old_id}").json()["result"]["summary"] == {}
    missing_grid = client.post(f"/api/terrain/analyses/{old_id}/runoff", json={})
    assert missing_grid.status_code == 409
    assert missing_grid.json()["detail"]["code"] == "missing_flow_grid"
    assert result["source"]["vertical_datum"] == "EGM96 (EPSG:5773)"
    assert app.state.db.get_analysis(aid)["status"] == "completed"
    assert response.json()["progress"]["label"] == "test-source"
    layers = client.get(f"/api/terrain/analyses/{aid}/layers")
    assert layers.status_code == 200 and len(layers.json()["layers"]) == 6
    preview = client.get(f"/api/terrain/analyses/{aid}/preview", params={"layer": "elevation_m"})
    assert preview.status_code == 200 and preview.content[:4] == b"\x89PNG"
    assert preview.headers["x-legend"] and preview.headers["x-bounds"]
    (south, west), (north, east) = json.loads(preview.headers["x-bounds"])
    min_lon, min_lat, max_lon, max_lat = settings.bounds_lonlat
    assert abs(west - min_lon) < 0.001
    assert abs(east - max_lon) < 0.001
    assert abs(south - min_lat) < 0.001
    assert abs(north - max_lat) < 0.001
    assert east - west < 0.03 and north - south < 0.03
    assert client.get(f"/api/terrain/analyses/{aid}/preview", params={"layer": "nope"}).status_code == 404
    thresholds = client.post(f"/api/terrain/analyses/{aid}/thresholds", json={})
    assert thresholds.status_code == 200
    updated = thresholds.json()["summary"]["twi_thresholds"]
    assert updated["method"] == "median_mad_fixed_v2"
    assert updated["thresholds"] == [updated["median"] - updated["robust_sd"],
                                      updated["median"],
                                      updated["median"] + updated["robust_sd"]]
    with rasterio.open(settings.analyses_dir / aid / result["rasters"]["twi"]) as dataset:
        twi = dataset.read(1)
    with rasterio.open(settings.analyses_dir / aid / result["rasters"]["twi_class"]) as dataset:
        np.testing.assert_array_equal(dataset.read(1), twi_classes(twi, updated["thresholds"]))
    assert client.post(f"/api/terrain/analyses/{aid}/thresholds", json={"mad_multiplier": 3}).status_code == 422
    submitted_runoff = client.post(f"/api/terrain/analyses/{aid}/runoff", json={})
    assert submitted_runoff.status_code == 202
    runoff_job = submitted_runoff.json()["job_id"]
    runoff_url = f"/api/terrain/analyses/{aid}/runoff/{runoff_job}"
    assert client.get(runoff_url).json()["status"] == "queued"
    assert app.state.svc.run_one(job_id=runoff_job)
    runoff = client.get(runoff_url).json()
    assert runoff["status"] == "completed"
    assert runoff["result"]["features"]
    assert runoff["result"]["confluences"] == []
    assert runoff["result"]["threshold_km2"] == float(np.percentile(contributing[np.isfinite(contributing)], 90))
    assert runoff["result"]["threshold_km2"] != float(np.percentile(contributing[grid.aoi_mask], 90))
    assert runoff["result"]["threshold_method"] == "context_p90_v1"
    distribution = runoff["result"]["contributing_area_distribution"]
    assert distribution["count"] == int(np.isfinite(contributing).sum())
    assert sum(bin["count"] for bin in distribution["bins"]) == distribution["count"]
    assert distribution["p90"] == runoff["result"]["threshold_km2"]
    assert distribution["binning"] == "log_v1"
    length_distribution = runoff["result"]["corridor_length_distribution"]
    assert length_distribution["binning"] == "log_length_v1"
    assert length_distribution["length_basis"] == "aoi_length_km"
    assert length_distribution["corridor_count"] == len(runoff["result"]["features"])
    assert length_distribution["min_catchment_area_km2"] == pytest.approx(
        min(feature["properties"]["contributing_area_km2"] for feature in runoff["result"]["features"]))
    assert length_distribution["max_catchment_area_km2"] == pytest.approx(
        max(feature["properties"]["contributing_area_km2"] for feature in runoff["result"]["features"]))
    assert sum(item["corridor_count"] for item in length_distribution["bins"]) == length_distribution["corridor_count"]
    bins = distribution["bins"]
    if len(bins) > 1:
        edges = np.geomspace(distribution["min"], distribution["max"], len(bins) + 1)
        np.testing.assert_allclose([bin["start"] for bin in bins] + [bins[-1]["end"]], edges)
        expected, _ = np.histogram(contributing[np.isfinite(contributing)], bins=edges)
        np.testing.assert_array_equal([bin["count"] for bin in bins], expected)
    assert "corridor_path_distribution" not in runoff["result"]
    assert "p90_path_network" not in runoff["result"]
    feature = runoff["result"]["features"][0]
    catchment_url = f"/api/terrain/analyses/{aid}/runoff/{runoff_job}/catchment"
    catchment_response = client.post(catchment_url, json={"feature_id": feature["properties"]["id"]})
    assert catchment_response.status_code == 200, catchment_response.text
    catchment = catchment_response.json()
    outlet = feature["properties"]["downstream_index"]
    assert catchment["properties"]["downstream_index"] == outlet
    assert catchment["properties"]["feature_id"] == feature["properties"]["id"]
    project = Transformer.from_crs(4326, grid.crs, always_xy=True)
    projected_catchment = transform_geometry(shape(catchment["geometry"]),
        lambda coords: np.column_stack(project.transform(coords[:, 0], coords[:, 1])))
    mask = rasterize([projected_catchment], out_shape=grid.aoi_mask.shape, transform=grid.transform).astype(bool)
    assert catchment["properties"]["area_km2"] == pytest.approx(int(mask.sum()) * 0.000225)
    assert catchment["properties"]["aoi_area_km2"] == pytest.approx(
        int(np.count_nonzero(mask & grid.aoi_mask)) * 0.000225)
    assert catchment["properties"]["aoi_share_pct"] == pytest.approx(
        100 * np.count_nonzero(mask & grid.aoi_mask) / grid.aoi_mask.sum())
    assert catchment["properties"]["mean_elevation_m"] == 125
    assert catchment["properties"]["mean_slope_degrees"] == 3
    assert client.post(catchment_url, json={"feature_id": feature["properties"]["id"]}).json() == catchment
    largest = client.post(f"{catchment_url}/largest")
    assert largest.status_code == 200, largest.text
    assert largest.json()["properties"]["area_km2"] >= catchment["properties"]["area_km2"]
    assert client.post(f"/api/terrain/analyses/{aid}/runoff/missing/catchment/largest").status_code == 404
    assert shape(catchment["geometry"]).difference(shape(geometry)).area > 0
    assert client.post(catchment_url, json={"feature_id": "not-a-segment"}).status_code == 422
    assert client.post(f"/api/terrain/analyses/{aid}/runoff/missing/catchment",
                       json={"feature_id": feature["properties"]["id"]}).status_code == 404
    assert client.post(f"/api/terrain/analyses/{aid}/runoff", json={}).json()["job_id"] == runoff_job
    assert client.get(f"/api/terrain/analyses/{aid}/runoff/{runoff_job}").json()["status"] == "completed"
    assert client.post(f"/api/terrain/analyses/{aid}/runoff", json={"threshold_km2": 0.25}).status_code == 422
    metadata = json.loads((settings.analyses_dir / aid / "metadata.json").read_text())
    assert metadata["summary"]["twi_thresholds"]["method"] == "median_mad_fixed_v2"
    assert metadata["summary"]["contour_interval_m"] == 2.0
    with rasterio.open(settings.analyses_dir / aid / result["rasters"]["elevation_m"]) as dataset:
        assert dataset.crs == CRS.from_epsg(32643)
        assert np.all(dataset.read(1) == 125)
        assert dataset.tags()["attribution"] == "This dataset is produced by Google"
    assert metadata["source"]["license"] == "CC-BY-4.0"

    reused = client.post("/api/terrain/analyses", json={"geometry": geometry})
    assert reused.status_code == 202
    assert reused.json() == {"id": aid, "reused": True}
    assert client.post(f"/api/analyses/{aid}/export").status_code == 202
    assert app.state.svc.run_one(job_id=f"{aid}-x")
    assert client.get(f"/api/analyses/{aid}").json()["export"]["status"] == "ready"
    archive = client.get(f"/api/analyses/{aid}/download/zip")
    assert archive.status_code == 200
    with zipfile.ZipFile(io.BytesIO(archive.content)) as zipped:
        assert f"terrapulse_{aid}/contours.geojson" in zipped.namelist()


def test_hillshade_preview_uses_saved_elevation_without_changing_results(tmp_path):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)
    geometry = mapping(box(*settings.bounds_lonlat))
    grid = build_processing_grid(shape(geometry), context_m=300)
    rows, cols = np.mgrid[:grid.height, :grid.width]
    elevation = (rows + cols).astype(np.float32)
    aoi_rows, aoi_cols = np.nonzero(grid.aoi_mask)
    elevation[aoi_rows[len(aoi_rows) // 2], aoi_cols[len(aoi_cols) // 2]] = np.nan
    aid = app.state.db.create_analysis("savedterrain", "saved-hash", geometry,
                                       list(shape(geometry).bounds), 0, 0, "old", "terrain")
    app.state.db.update_analysis(aid, status="completed")
    directory = settings.analyses_dir / aid
    directory.mkdir(parents=True)
    raster = directory / "elevation_m.tif"
    with rasterio.open(raster, "w", driver="GTiff", width=grid.width, height=grid.height,
                       count=1, dtype="float32", crs=grid.crs, transform=grid.transform, nodata=np.nan) as dataset:
        dataset.write(elevation, 1)
    result_path = directory / "result.json"
    result_path.write_text(json.dumps({"rasters": {"elevation_m": raster.name},
                                       "summary": {"mean": 5, "elevation_histogram": [
                                           {"center": 25}, {"center": 250}, {"center": None}]}}))
    original_raster, original_result = raster.read_bytes(), result_path.read_bytes()

    assert "hillshade" in [layer["id"] for layer in client.get(f"/api/terrain/analyses/{aid}/layers").json()["layers"]]
    response = client.get(f"/api/terrain/analyses/{aid}/preview", params={"layer": "hillshade"})
    assert response.status_code == 200, response.text
    image = np.array(Image.open(io.BytesIO(response.content)))
    assert (image[..., 3] == 0).any() and (image[..., 3] == 255).any()
    np.testing.assert_array_equal(image[..., 0], image[..., 1])
    np.testing.assert_array_equal(image[..., 1], image[..., 2])
    assert json.loads(response.headers["x-legend"]) is None
    elevation_response = client.get(f"/api/terrain/analyses/{aid}/preview", params={"layer": "elevation_m"})
    assert elevation_response.status_code == 200
    legend = json.loads(elevation_response.headers["x-legend"])
    valid_aoi = grid.aoi_mask & np.isfinite(elevation)
    assert legend["min"] == float(np.percentile(elevation[valid_aoi], 2))
    assert legend["max"] == float(np.percentile(elevation[valid_aoi], 98))
    assert legend["histogram_colors"] == elevation_histogram_colors(
        [{"center": 25}, {"center": 250}, {"center": None}], legend)
    assert legend["histogram_colors"][2] is None
    assert raster.read_bytes() == original_raster and result_path.read_bytes() == original_result


def test_elevation_preview_and_histogram_use_aoi_stretched_colors(tmp_path, monkeypatch):
    values = np.array([[-20, 0, 50, 9000], [176, 250, 500, 595],
                       [np.nan, 2000, 4000, 1000]], dtype=np.float32)
    path = tmp_path / "elevation.tif"
    with rasterio.open(path, "w", driver="GTiff", width=4, height=3, count=1, dtype="float32",
                       crs="EPSG:4326", transform=rasterio.transform.from_origin(0, 3, 1, 1),
                       nodata=np.nan) as dataset:
        dataset.write(values, 1)
    monkeypatch.setattr("terrapulse.render.to_png_mercator", lambda rgba, *_args: (rgba, None))

    image, _, legend = terrain_layer_preview(path, "elevation_m", mapping(box(0, 1, 4, 2)))
    assert (legend["min"], legend["max"]) == pytest.approx(np.percentile(values[1], [2, 98]))
    assert [stop[1] for stop in legend["stops"]] == ["#355c3a", "#b8c878", "#d9c99d", "#8c6747"]
    colors = elevation_histogram_colors([{"center": float(value)} for value in values[1]], legend)
    assert colors == ["#%02x%02x%02x" % tuple(pixel[:3]) for pixel in image[0]]

    full, _, full_legend = terrain_layer_preview(path, "elevation_m", mapping(box(0, 0, 4, 3)))
    assert (full_legend["min"], full_legend["max"]) == pytest.approx(
        np.percentile(values[np.isfinite(values)], [2, 98]))
    assert full[2, 0].tolist() == [0, 0, 0, 0]
    assert full[0, 0].tolist() == [53, 92, 58, 255]
    assert full[0, 3].tolist() == [140, 103, 71, 255]
    assert colors[1] != "#%02x%02x%02x" % tuple(full[1, 1, :3])
    assert elevation_histogram_colors([{"center": 250}], full_legend)[0] == \
        "#%02x%02x%02x" % tuple(full[1, 1, :3])
    assert elevation_histogram_colors([], legend) == []
    flat_image, _, flat_legend = terrain_layer_preview(path, "elevation_m", mapping(box(0, 1, 1, 2)))
    assert flat_legend["min"] == flat_legend["max"] == 176
    assert elevation_histogram_colors([{"center": 176}, {"center": None}], flat_legend) == [
        "#%02x%02x%02x" % tuple(flat_image[0, 0, :3]), None]
    with pytest.raises(ValueError, match="contains no valid AOI pixels"):
        terrain_layer_preview(path, "elevation_m", mapping(box(0, 0, 1, 1)))


def test_failed_terrain_analysis_can_be_resubmitted(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    app = create_app(settings)
    client = TestClient(app)
    geometry = mapping(box(*settings.bounds_lonlat))

    def fail_read(*_args, **_kwargs):
        from terrapulse.terrain_source import TerrainSourceError
        raise TerrainSourceError("temporary COG read failure")

    monkeypatch.setattr("terrapulse.terrain.process_terrain_aoi", fail_read)
    first = client.post("/api/terrain/analyses", json={"geometry": geometry})
    assert first.status_code == 202
    first_id = first.json()["id"]
    assert app.state.svc.run_one(job_id=first_id)
    assert client.get(f"/api/terrain/analyses/{first_id}").json()["status"] == "failed"

    retried = client.post("/api/terrain/analyses", json={"geometry": geometry})
    assert retried.status_code == 202
    assert retried.json()["id"] != first_id
    assert retried.json()["reused"] is False
