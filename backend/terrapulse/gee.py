"""Earth Engine provider that returns validated monthly cell-window GeoTIFF products."""
from __future__ import annotations

import datetime as dt
import io
import json
import os
import sys
import tempfile
import threading
import urllib.request
import zipfile
from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np
import rasterio
from pyproj import CRS

from .core import NODATA_I16
from .run_logging import timed_operation
from .water import (
    COUNT_NODATA,
    PROBABILITY_NODATA,
    WATER_COLLECTION,
    WATER_VARS,
)


class GEEError(RuntimeError):
    pass


_lock = threading.Lock()
_initialized_project = None
_profile_sink = ContextVar("gee_profile_sink", default=None)


@contextmanager
def collect_profiles(sink):
    token = _profile_sink.set(sink)
    try:
        yield
    finally:
        _profile_sink.reset(token)


def _profile_call(ee, operation, call):
    sink = _profile_sink.get()
    if sink is None:
        return call()
    output = io.StringIO()
    try:
        profiler = ee.profilePrinting(destination=output)
        profiler.__enter__()
    except (AttributeError, ee.EEException, OSError) as exc:
        sink({"operation": operation, "profile": "", "error": str(exc)})
        return call()
    try:
        result = call()
    except BaseException:
        try:
            profiler.__exit__(*sys.exc_info())
        except (ee.EEException, OSError) as exc:
            sink({"operation": operation, "profile": output.getvalue(), "error": str(exc)})
        else:
            sink({"operation": operation, "profile": output.getvalue(), "error": "Earth Engine request failed."})
        raise
    try:
        profiler.__exit__(None, None, None)
    except (ee.EEException, OSError) as exc:
        sink({"operation": operation, "profile": output.getvalue(), "error": str(exc)})
    else:
        sink({"operation": operation, "profile": output.getvalue(), "error": None})
    return result


def _ee(S):
    global _initialized_project
    project = getattr(S.data_source, "gee_project_id", "") or os.getenv("GEE_PROJECT_ID")
    if not project:
        raise GEEError("Set GEE_PROJECT_ID in .env (or data_source.gee_project_id in config/settings.toml) for the GEE provider")
    with _lock:
        if _initialized_project != project:
            try:
                import ee
                key_file = os.getenv("GOOGLE_APPLICATION_CREDENTIALS")
                if key_file:
                    with open(key_file, encoding="utf8") as stream:
                        email = json.load(stream).get("client_email")
                    if not email:
                        raise GEEError("Service-account JSON has no client_email")
                    credentials = ee.ServiceAccountCredentials(email, key_file)
                    ee.Initialize(credentials, project=project)
                else:
                    ee.Initialize(project=project)
                _initialized_project = project
            except Exception as exc:
                raise GEEError(f"Could not initialize Earth Engine for project '{project}': {exc}") from exc
    import ee
    return ee


def initialize_earth_engine(S):
    """Initialize Earth Engine through the provider's existing credential path."""
    return _ee(S)


class GEEScene:
    def __init__(self, scene_id, acquired, image_id):
        self.id, self.datetime, self.image_id = scene_id, acquired, image_id
        # Keep the shared scene catalogue compatible with the existing API schema.
        self.red, self.nir, self.scl = "B4", "B8", "SCL"
        self.baseline = "COPERNICUS/S2_SR_HARMONIZED"


class DynamicWorldScene:
    def __init__(self, asset_id, acquired):
        self.id = asset_id
        self.image_id = asset_id
        self.datetime = acquired
        self.red = self.nir = self.scl = ""
        self.baseline = WATER_COLLECTION


def discover_gee(S, bbox, start: dt.date, end: dt.date):
    """Discover filtered source scenes for a month and cell/AOI bounds."""
    ee = _ee(S)
    try:
        w, s, e, n = bbox
        collection = (ee.ImageCollection(S.data_source.gee_collection)
            .filterBounds(ee.Geometry.Rectangle([w, s, e, n], geodesic=False))
            .filterDate(start.isoformat(), (end + dt.timedelta(days=1)).isoformat())
            .filter(ee.Filter.lt("CLOUDY_PIXEL_PERCENTAGE", float(S.data_source.max_cloud_percent)))
            .sort("system:time_start"))
        ids = _profile_call(ee, f"{start:%Y-%m} scene IDs", collection.aggregate_array("system:index").getInfo)
        acquired_times = _profile_call(ee, f"{start:%Y-%m} acquisition times", collection.aggregate_array("system:time_start").getInfo)
        if len(ids) != len(acquired_times):
            raise GEEError("Earth Engine returned mismatched scene IDs and acquisition times")
        scenes = []
        for image_id, acquired_ms in zip(ids, acquired_times):
            acquired = dt.datetime.fromtimestamp(acquired_ms / 1000, dt.timezone.utc)
            scenes.append(GEEScene(str(image_id), acquired, str(image_id)))
        scenes.sort(key=lambda scene: (scene.datetime, scene.id))
        return scenes, []
    except Exception as exc:
        if isinstance(exc, GEEError):
            raise
        raise GEEError(f"Earth Engine scene discovery failed: {exc}") from exc


def _monthly_image(ee, S, scenes, valid_classes):
    """Construct the observation-level metrics while preserving same-day mosaics."""
    per_day: dict[str, list] = {}
    for scene in scenes:
        per_day.setdefault(scene.datetime.date().isoformat(), []).append(scene)
    daily_images = []
    for day, day_scenes in sorted(per_day.items()):
        valid_ndvi_images = []
        ordered_scenes = sorted(day_scenes, key=lambda item: (item.datetime, item.id))
        for order, scene in enumerate(ordered_scenes):
            image = ee.Image(f"{S.data_source.gee_collection}/{scene.image_id}")
            scl = image.select("SCL")
            valid = scl.remap(list(valid_classes), [1] * len(valid_classes), 0).eq(1)
            red = image.select("B4").toFloat()
            nir = image.select("B8").toFloat()
            denominator = nir.add(red)
            raw_ndvi = nir.subtract(red).divide(denominator)
            value = (raw_ndvi
                .updateMask(valid)
                .updateMask(denominator.abs().gt(1e-6))
                .updateMask(raw_ndvi.gte(-1).And(raw_ndvi.lte(1)))
                .rename("ndvi"))
            # mosaic() gives priority to the final image, so sort descending
            # by source order to implement deterministic first-valid mosaicking.
            valid_ndvi_images.append(value.set("system:index", scene.id).set("tp_order", order))
        daily = (ee.ImageCollection.fromImages(valid_ndvi_images)
            .sort("tp_order", False).mosaic().rename("ndvi"))
        millis = int(dt.datetime.fromisoformat(day).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
        daily_images.append(daily.set("system:time_start", millis))

    daily_collection = ee.ImageCollection.fromImages(daily_images)
    ndvi_daily = daily_collection.select("ndvi")
    scale = 10000
    max_ndvi = ndvi_daily.max().multiply(scale).round().toInt32().unmask(NODATA_I16, False).rename("max_ndvi")
    min_ndvi = ndvi_daily.min().multiply(scale).round().toInt32().unmask(NODATA_I16, False).rename("min_ndvi")
    valid_count = ndvi_daily.count().toInt32().unmask(0, False).rename("n_valid")
    threshold = float(S.ndvi.high_ndvi_threshold)
    high_count = (ndvi_daily.map(lambda image: image.gt(threshold).unmask(0, False))
        .sum().toInt32().unmask(0, False).rename("n_above"))
    return ee.Image.cat([max_ndvi, min_ndvi, valid_count, high_count])


def validate_monthly_geotiff(path, grid, month_days):
    """Validate the staged four-band aligned integer product, then cast to cache dtypes."""
    try:
        with rasterio.open(path) as src:
            if src.count != 4:
                raise GEEError(f"Expected 4 monthly bands, received {src.count}")
            expected_bands = ("max_ndvi", "min_ndvi", "n_valid", "n_above")
            if any(description is not None for description in src.descriptions) and tuple(src.descriptions) != expected_bands:
                raise GEEError(f"Unexpected monthly band ordering/names: {src.descriptions}")
            if src.width != grid.width or src.height != grid.height:
                raise GEEError(f"Expected {grid.width}x{grid.height}, received {src.width}x{src.height}")
            if src.crs is None or CRS.from_user_input(src.crs) != CRS.from_user_input(grid.crs):
                raise GEEError(f"Expected CRS {grid.crs}, received {src.crs}")
            if not np.allclose(tuple(src.transform), tuple(grid.transform), rtol=0, atol=1e-7):
                raise GEEError(f"Returned GeoTIFF transform does not match the requested grid window: {src.transform}")
            if any(dtype not in ("int32", "uint32", "float32", "float64") for dtype in src.dtypes):
                raise GEEError(f"Unexpected monthly band data types: {src.dtypes}")
            raw = src.read()
        if not np.isfinite(raw).all() or not np.equal(raw, np.rint(raw)).all():
            raise GEEError("Monthly raster contains non-finite or non-integer encoded values")
        maximum, minimum, valid, high = raw
        if np.any((valid < 0) | (valid > month_days)):
            raise GEEError("Valid-observation count is outside the calendar-month range")
        if np.any((high < 0) | (high > valid)):
            raise GEEError("High-NDVI count exceeds the valid-observation count")
        has_data = valid > 0
        ndvi_valid = has_data & (maximum != NODATA_I16) & (minimum != NODATA_I16)
        if np.any(has_data != ndvi_valid):
            raise GEEError("NDVI nodata values do not agree with valid-observation counts")
        if np.any((maximum[has_data] < -10000) | (maximum[has_data] > 10000) |
                  (minimum[has_data] < -10000) | (minimum[has_data] > 10000)):
            raise GEEError("Scaled NDVI values must be within [-10000, 10000]")
        if np.any(maximum[has_data] < minimum[has_data]):
            raise GEEError("Monthly maximum NDVI is below monthly minimum NDVI")
        if np.any((maximum < -32768) | (maximum > 32767) |
                  (minimum < -32768) | (minimum > 32767) | (valid > 255) | (high > 255)):
            raise GEEError("Monthly values exceed the cache integer encoding")
        return {
            "max_ndvi": maximum.astype(np.int16),
            "min_ndvi": minimum.astype(np.int16),
            "n_valid": valid.astype(np.uint8),
            "n_above": high.astype(np.uint8),
        }
    except GEEError:
        raise
    except Exception as exc:
        raise GEEError(f"Could not validate Earth Engine monthly GeoTIFF: {exc}") from exc


def read_month_gee(S, scenes, grid, valid_classes, retries=0):
    """Calculate four monthly products in GEE and stage one small aligned GeoTIFF locally."""
    if not scenes:
        raise GEEError("Cannot calculate a monthly product without source scenes")
    ee = _ee(S)
    month = scenes[0].datetime.strftime("%Y-%m")
    if any(scene.datetime.strftime("%Y-%m") != month for scene in scenes):
        raise GEEError("A monthly GEE request cannot mix acquisition months")
    try:
        image = _monthly_image(ee, S, scenes, valid_classes)
        t = grid.transform
        params = {
            "name": f"terrapulse_{month.replace('-', '')}_monthly_metrics",
            "bands": ["max_ndvi", "min_ndvi", "n_valid", "n_above"],
            "crs": grid.crs,
            "crs_transform": [t.a, t.b, t.c, t.d, t.e, t.f],
            "dimensions": [grid.width, grid.height],
            "format": "GEO_TIFF",
        }
        url = _profile_call(ee, f"{month} raster URL creation", lambda: image.getDownloadURL(params))
        with timed_operation("Raster download", "Network"):
            last_error = None
            for attempt in range(max(1, int(retries) + 1)):
                try:
                    with urllib.request.urlopen(url, timeout=120) as response:
                        payload = response.read()
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt + 1 >= max(1, int(retries) + 1):
                        raise
            if last_error and not payload:
                raise last_error
        if payload[:2] == b"PK":
            import io
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                tif_name = next((name for name in archive.namelist() if name.lower().endswith((".tif", ".tiff"))), None)
                if tif_name is None:
                    raise GEEError("Earth Engine ZIP response contains no GeoTIFF")
                payload = archive.read(tif_name)
        staging = S.tmp_dir
        staging.mkdir(parents=True, exist_ok=True)
        stage_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="gee-month-", suffix=".tif", dir=staging, delete=False) as stream:
                stage_path = stream.name
                stream.write(payload)
            year, month_number = map(int, month.split("-"))
            next_month = dt.date(year + (month_number == 12), month_number % 12 + 1, 1)
            month_days = (next_month - dt.timedelta(days=1)).day
            arrays = validate_monthly_geotiff(stage_path, grid, month_days)
        finally:
            if stage_path:
                try:
                    os.unlink(stage_path)
                except FileNotFoundError:
                    pass
        valid_fraction = float(np.count_nonzero(arrays["n_valid"]) / arrays["n_valid"].size)
        entries = [{"id": scene.id, "date": scene.datetime.date().isoformat(),
                    "status": "ok" if valid_fraction else "all_invalid",
                    "footprint": 1.0, "valid_fraction": round(valid_fraction, 4), "provider": "gee"}
                   for scene in scenes]
        return arrays, entries
    except GEEError:
        raise
    except Exception as exc:
        raise GEEError(f"Earth Engine monthly metric request failed for {month}: {exc}") from exc


def gee_health(S):
    ee = _ee(S)
    try:
        ee.Number(1).getInfo()
        return {"configured": True, "available": True,
                "project": S.data_source.gee_project_id or os.getenv("GEE_PROJECT_ID")}
    except Exception as exc:
        raise GEEError(f"Earth Engine health check failed: {exc}") from exc


def discover_dynamic_world(S, bbox, start: dt.date, end: dt.date):
    """Discover Dynamic World images covering one cell-month; no cloud filter is needed."""
    ee = _ee(S)
    try:
        w, s, e, n = bbox
        collection = (ee.ImageCollection(WATER_COLLECTION)
            .filterBounds(ee.Geometry.Rectangle([w, s, e, n], geodesic=False))
            .filterDate(start.isoformat(), (end + dt.timedelta(days=1)).isoformat())
            .sort("system:time_start")
            .sort("system:id"))
        asset_ids = _profile_call(ee, f"{start:%Y-%m} scene IDs", collection.aggregate_array("system:id").getInfo)
        acquired_times = _profile_call(ee, f"{start:%Y-%m} acquisition times", collection.aggregate_array("system:time_start").getInfo)
        if len(asset_ids) != len(acquired_times):
            raise GEEError("Earth Engine returned mismatched Dynamic World IDs and acquisition times")
        scenes = [
            DynamicWorldScene(
                str(asset_id),
                dt.datetime.fromtimestamp(acquired_ms / 1000, dt.timezone.utc),
            )
            for asset_id, acquired_ms in zip(asset_ids, acquired_times)
        ]
        return sorted(scenes, key=lambda scene: (scene.datetime, scene.id)), []
    except Exception as exc:
        if isinstance(exc, GEEError):
            raise
        raise GEEError(f"Dynamic World scene discovery failed: {exc}") from exc


def _dynamic_world_monthly_image(ee, scenes):
    images = []
    for scene in scenes:
        image = ee.Image(scene.image_id)
        probability = image.select("water").toFloat()
        label = image.select("label")
        valid = probability.mask().reduce(ee.Reducer.min()).And(
            label.mask().reduce(ee.Reducer.min())
        )
        images.append(ee.Image.cat([
            probability.updateMask(valid).rename("water_probability"),
            label.eq(0).toFloat().updateMask(valid).rename("water_frequency"),
            ee.Image.constant(1).toFloat().updateMask(valid).rename("valid_count"),
        ]).set("system:time_start", scene.datetime.timestamp() * 1000))

    observations = ee.ImageCollection.fromImages(images)
    probability = observations.select("water_probability").mean().rename("water_probability")
    count = observations.select("valid_count").count()
    has_observations = count.gt(0)
    frequency = observations.select("water_frequency").sum().updateMask(has_observations)
    probability = probability.updateMask(has_observations)
    count = count.updateMask(has_observations)
    return ee.Image.cat([
        probability.unmask(float(PROBABILITY_NODATA), False).toFloat().rename("water_probability"),
        frequency.unmask(float(COUNT_NODATA), False).toFloat().rename("water_frequency"),
        count.unmask(float(COUNT_NODATA), False).toFloat().rename("valid_count"),
    ])


def validate_dynamic_world_geotiff(path, grid, month_days):
    """Validate the aligned three-band source product before cache ingestion."""
    from .water import COUNT_NODATA, PROBABILITY_NODATA

    try:
        with rasterio.open(path) as src:
            expected_bands = tuple(WATER_VARS)
            if src.count != len(expected_bands):
                raise GEEError(f"Expected {len(expected_bands)} Dynamic World bands, received {src.count}")
            if any(description is not None for description in src.descriptions) and tuple(src.descriptions) != expected_bands:
                raise GEEError(f"Unexpected Dynamic World band order/names: {src.descriptions}")
            if src.width != grid.width or src.height != grid.height:
                raise GEEError(f"Expected {grid.width}x{grid.height}, received {src.width}x{src.height}")
            if src.crs is None or CRS.from_user_input(src.crs) != CRS.from_user_input(grid.crs):
                raise GEEError(f"Expected CRS {grid.crs}, received {src.crs}")
            if not np.allclose(tuple(src.transform), tuple(grid.transform), rtol=0, atol=1e-7):
                raise GEEError(f"Dynamic World GeoTIFF is misaligned: {src.transform}")
            if any(dtype not in ("int16", "int32", "uint16", "uint32", "float32", "float64")
                   for dtype in src.dtypes):
                raise GEEError(f"Unexpected Dynamic World data types: {src.dtypes}")
            raw = src.read().astype(np.float64)
        if not np.isfinite(raw).all():
            raise GEEError("Dynamic World raster contains non-finite values")
        probability, frequency, count = raw
        prob_missing = probability == float(PROBABILITY_NODATA)
        frequency_missing = frequency == float(COUNT_NODATA)
        count_missing = count == float(COUNT_NODATA)
        if not np.array_equal(prob_missing, frequency_missing) or not np.array_equal(prob_missing, count_missing):
            raise GEEError("Dynamic World NoData masks do not agree across source metrics")
        valid = ~count_missing
        if np.any((probability[valid] < 0) | (probability[valid] > 1)):
            raise GEEError("Water probability must be within [0, 1]")
        if not np.equal(frequency[valid], np.rint(frequency[valid])).all():
            raise GEEError("Water frequency must contain integer counts")
        if not np.equal(count[valid], np.rint(count[valid])).all():
            raise GEEError("Valid observation count must contain integer counts")
        if np.any((count[valid] < 1) | (count[valid] > 65534)):
            raise GEEError("Valid observation count is outside the monthly encoding range")
        if np.any((frequency[valid] < 0) | (frequency[valid] > count[valid])):
            raise GEEError("Water frequency exceeds valid observation count")
        return {
            "water_probability": probability.astype(np.float32),
            "water_frequency": frequency.astype(np.uint16),
            "valid_count": count.astype(np.uint16),
        }
    except GEEError:
        raise
    except Exception as exc:
        raise GEEError(f"Could not validate Dynamic World monthly GeoTIFF: {exc}") from exc


def read_month_dynamic_world(S, scenes, grid, retries=0):
    """Download only three monthly source metrics for one aligned cell window."""
    if not scenes:
        raise GEEError("Cannot calculate a Dynamic World month without source images")
    month = scenes[0].datetime.strftime("%Y-%m")
    if any(scene.datetime.strftime("%Y-%m") != month for scene in scenes):
        raise GEEError("A Dynamic World request cannot mix acquisition months")
    ee = _ee(S)
    try:
        image = _dynamic_world_monthly_image(ee, scenes)
        transform = grid.transform
        params = {
            "name": f"terrapulse_water_{month.replace('-', '')}_monthly_metrics",
            "bands": list(WATER_VARS),
            "crs": grid.crs,
            "crs_transform": [transform.a, transform.b, transform.c, transform.d, transform.e, transform.f],
            "dimensions": [grid.width, grid.height],
            "format": "GEO_TIFF",
        }
        url = _profile_call(ee, f"{month} raster URL creation", lambda: image.getDownloadURL(params))
        with timed_operation("Raster download", "Network"):
            payload = None
            last_error = None
            for attempt in range(max(1, int(retries) + 1)):
                try:
                    with urllib.request.urlopen(url, timeout=120) as response:
                        payload = response.read()
                    break
                except Exception as exc:
                    last_error = exc
                    if attempt + 1 >= max(1, int(retries) + 1):
                        raise
            if payload is None:
                raise last_error or GEEError("Earth Engine returned no Dynamic World raster")
        if payload[:2] == b"PK":
            import io
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                tif_name = next((name for name in archive.namelist()
                                 if name.lower().endswith((".tif", ".tiff"))), None)
                if tif_name is None:
                    raise GEEError("Earth Engine ZIP response contains no GeoTIFF")
                payload = archive.read(tif_name)
        staging = S.tmp_dir
        staging.mkdir(parents=True, exist_ok=True)
        stage_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="gee-water-", suffix=".tif",
                                             dir=staging, delete=False) as stream:
                stage_path = stream.name
                stream.write(payload)
            year, month_number = map(int, month.split("-"))
            next_month = dt.date(year + (month_number == 12), month_number % 12 + 1, 1)
            month_days = (next_month - dt.timedelta(days=1)).day
            arrays = validate_dynamic_world_geotiff(stage_path, grid, month_days)
        finally:
            if stage_path:
                try:
                    os.unlink(stage_path)
                except FileNotFoundError:
                    pass
        valid_fraction = float(np.count_nonzero(arrays["valid_count"] != COUNT_NODATA)
                               / arrays["valid_count"].size)
        entries = [{
            "id": scene.id,
            "date": scene.datetime.date().isoformat(),
            "status": "ok" if valid_fraction else "all_invalid",
            "footprint": 1.0,
            "valid_fraction": round(valid_fraction, 4),
            "provider": "gee",
            "source_collection": WATER_COLLECTION,
        } for scene in scenes]
        return arrays, entries
    except GEEError:
        raise
    except Exception as exc:
        raise GEEError(f"Dynamic World monthly metric request failed for {month}: {exc}") from exc
