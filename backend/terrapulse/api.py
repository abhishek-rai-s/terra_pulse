from __future__ import annotations
import asyncio
import datetime as dt, json, logging, math, os, re, sqlite3, threading, time
import hashlib
import io
from collections import OrderedDict
from pathlib import Path
from typing import Literal, NoReturn, TypedDict
from fastapi import FastAPI, HTTPException, UploadFile, File, Query, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
import numpy as np
from shapely import transform as transform_geometry
from shapely.geometry import mapping, shape
from shapely.geometry import box as geometry_box
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from . import __version__
from . import aoi_io
from . import references
from .groundwater import GroundwaterCancelled, GroundwaterService
from .boundary_tiles import BoundaryTilesNotBuiltError, active_manifest, archive_path
from .climatology import OpenMeteoClimateService, OpenMeteoService, SOIL_MOISTURE_VARIABLES
from .climate_config import OpenMeteoConfig
from .analysis import ANALYSIS_SELECTIONS, AnalysisService, AnalysisError, HAVE, prepare, normalize_aoi, render_layer, layer_catalog, supported_aoi
from .cli import setup_logging
from .db import DB, hash_json
from .public_access import PublicAccessMiddleware, public_mode_enabled
from .dates import last_complete_label, months_between
from .runtime import analysis_runtime
from .run_logging import RunLogger, collect_timings, timed_operation
from .settings import Settings, load

log = logging.getLogger("terrapulse.api")
_GEOCODE_LOCK = threading.Lock()
_GEOCODE_CACHE: OrderedDict[str, list[dict]] = OrderedDict()
_GEOCODE_LAST_REQUEST = 0.0


def geocode_places(query: str, bounds: tuple[float, float, float, float]) -> list[dict]:
    global _GEOCODE_LAST_REQUEST
    query = " ".join(query.split())
    normalized = query.casefold()
    with _GEOCODE_LOCK:
        if normalized in _GEOCODE_CACHE:
            _GEOCODE_CACHE.move_to_end(normalized)
            return _GEOCODE_CACHE[normalized]
        wait = 1.0 - (time.monotonic() - _GEOCODE_LAST_REQUEST)
        if wait > 0:
            time.sleep(wait)
        params = urlencode({"q": query, "format": "jsonv2", "limit": 5, "addressdetails": 0})
        request = Request(
            f"https://nominatim.openstreetmap.org/search?{params}",
            headers={"User-Agent": f"TerraPulse/{__version__} (local vegetation analysis application)", "Accept": "application/json"},
        )
        try:
            with urlopen(request, timeout=10) as response:
                raw = json.loads(response.read())
        except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
            log.warning("Geocoding provider request failed: %s", type(exc).__name__)
            raise HTTPException(502, {"code": "geocoder_unavailable", "message": "Location search is temporarily unavailable. Please try again."}) from exc
        finally:
            _GEOCODE_LAST_REQUEST = time.monotonic()

        w, s, e, n = bounds
        results = []
        for item in raw:
            try:
                lat, lon = float(item["lat"]), float(item["lon"])
                name = str(item["display_name"])
            except (KeyError, TypeError, ValueError):
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            results.append({"name": name, "lat": lat, "lon": lon, "inside_region": w <= lon <= e and s <= lat <= n})
        _GEOCODE_CACHE[normalized] = results
        if len(_GEOCODE_CACHE) > 256:
            _GEOCODE_CACHE.popitem(last=False)
        return results

class GeomIn(BaseModel): geometry: dict
class AnalysisIn(BaseModel): geometry: dict; start_year: int; end_year: int; product: str = "vegetation"
class AnalysisBatchIn(AnalysisIn):
    client_started_at: dt.datetime | None = None
    aoi_area_km2: float | None = Field(default=None, ge=0)
    selected_analyses: list[Literal["area_profile", "terrain", "vegetation", "water", "groundwater"]] = Field(
        default_factory=lambda: list(ANALYSIS_SELECTIONS), min_length=1
    )

    @field_validator("selected_analyses")
    @classmethod
    def unique_analyses(cls, value):
        if len(value) != len(set(value)):
            raise ValueError("Analyses must not be duplicated")
        return value
class RunDisplayIn(BaseModel):
    displayed_at: dt.datetime
    response_received_at: dt.datetime
    click_to_display_seconds: float = Field(ge=0)
    frontend_render_seconds: float = Field(ge=0)
class RunResponseIn(BaseModel):
    received_at: dt.datetime
class TerrainThresholdIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
class RunoffRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
class CatchmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    feature_id: str = Field(min_length=1, max_length=128)
class ClimateIn(BaseModel):
    geometry: dict
    start_date: str
    end_date: str
    selected_month: str | None = None
    run_id: str | None = Field(default=None, pattern=r"^RUN_\d{8}_\d{3,}$")
class GroundwaterIn(BaseModel):
    geometry: dict
    start_year: int = Field(ge=2017, le=2100)
    end_year: int = Field(ge=2017, le=2100)
    run_id: str | None = Field(default=None, pattern=r"^RUN_\d{8}_\d{3,}$")
    prepare_aoi_dem: bool = False
class GroundwaterQueryIn(BaseModel):
    geometry: dict

class ReportIn(BaseModel):
    batch_id: str = Field(min_length=1, max_length=80)
    chart_width: int | None = Field(default=None, ge=120, le=3000)
    site_name: str | None = None

class DownloadIn(BaseModel):
    items: dict[str, list[str]]
    analyses: dict[str, str | None] = {}
    geometry: dict | None = None
    start_date: str | None = None
    end_date: str | None = None

class LulcAvailability(TypedDict):
    checked: dt.datetime | None
    year: int | None
    error: str | None

def err(http_status, code, msg, **extra) -> NoReturn: raise HTTPException(http_status, {"code": code, "message": msg, **extra})

REPORT_PDF_CACHE_SIZE = 20  # rendered report PDFs kept in <data_dir>/reports; older ones are re-rendered on request

def _prune_pdf_cache(directory: Path, keep: int) -> None:
    """Keep only the `keep` most recently written PDFs (each key is unique per batch, width and site name)."""
    try:
        pdfs = sorted(directory.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for stale in pdfs[keep:]:
        stale.unlink(missing_ok=True)

def _filename_part(text: str | None, limit: int = 80) -> str:
    """Make free text safe as part of a download file name: drop path/shell-unsafe characters, hyphenate spaces.
    Letters of any script (including Devanagari vowel signs) are kept."""
    cleaned = re.sub(r'[\\/:*?"<>|&%#;,\x00-\x1f]+', " ", text or "")
    return re.sub(r"\s+", "-", cleaned.strip())[:limit].strip("-.")

def create_app(S: Settings | None = None, today: dt.date | None = None) -> FastAPI:
    S = S or load(); S.ensure_dirs(); setup_logging(S)
    env_file = S.root / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, separator, value = line.strip().partition("=")
            if separator and key.strip() in ("OPEN_METEO_API_KEY", "OPEN_METEO_API_BASE_URL"):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    db = DB(S.db_path)
    grid, store, _ = analysis_runtime(S, db)
    india_bounds = S.india_bounds_lonlat
    if india_bounds is None:
        raise RuntimeError("India boundary bounds were not initialized")
    svc = AnalysisService(S, db, grid, store, today)
    run_logger = RunLogger(S.root, S.run_logs_dir)
    climatology = None
    climate_config = S.raw.get("climatology", {})
    try:
        provider_config = OpenMeteoConfig.from_settings(climate_config)
        climate_bounds = india_bounds
        precipitation = OpenMeteoService(S.db_path, S.data_dir, climate_bounds, provider_config,
            S.limits.max_aoi_km2, model=provider_config.precipitation_model,
            variables=("precipitation_sum",), grid_spacing_degrees=provider_config.precipitation_grid_spacing_degrees)
        temperature = OpenMeteoService(S.db_path, S.data_dir, climate_bounds, provider_config,
            S.limits.max_aoi_km2, model=provider_config.temperature_model,
            variables=("temperature_2m_mean", "temperature_2m_max", "temperature_2m_min",
                       *SOIL_MOISTURE_VARIABLES),
            grid_spacing_degrees=provider_config.temperature_grid_spacing_degrees)
        climatology = OpenMeteoClimateService(precipitation, temperature, seasons=S.seasons)
    except (OSError, ValueError, sqlite3.Error) as exc:
        log.exception("Could not initialize Open-Meteo climatology module: %s", exc)
    app = FastAPI(title="TerraPulse", version=__version__, docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(CORSMiddleware, allow_origins=list(S.server.origins), allow_methods=["GET", "POST"], allow_headers=["*"], expose_headers=["X-Bounds", "X-Legend"])
    if public_mode_enabled():
        app.add_middleware(PublicAccessMiddleware)
    app.state.S, app.state.db, app.state.svc, app.state.climatology = S, db, svc, climatology
    groundwater = GroundwaterService(S.db_path, S.root / "data" / "Shapefiles" / "INDIA_DISTRICTS.gpkg",
                                    S.root / "config" / "wris_administrative_mapping.json", S.data_dir, grid)
    app.state.groundwater = groundwater
    groundwater_progress: dict[str, dict[str, int]] = {}
    groundwater_progress_lock = threading.Lock()
    app.state.run_logger = run_logger
    report_cache: dict[str, tuple[float, dict]] = {}
    report_cache_lock = threading.RLock()
    report_pdf_lock = asyncio.Lock()
    latest_lulc_status: LulcAvailability = {"checked": None, "year": None, "error": None}

    def need_store():
        if not svc: err(503, "no_data", "The analysis store is unavailable")
    def analysis_or_404(aid):
        r = db.get_analysis(aid)
        if not r: err(404, "not_found", "No such analysis")
        return r

    def store_status():
        cell_products = db.list_cell_products(S.store_hash)
        statuses = {}
        for product in cell_products:
            statuses.setdefault(product["month"], set()).add(product["status"])
        last = last_complete_label(today)
        expected = months_between(f"{S.data_source.start_year}-01", last)
        available_months = [month for month in expected
                            if month in statuses and statuses[month] & set(HAVE + ("no_imagery",))]
        by_year = {}
        for month in expected: by_year.setdefault(int(month[:4]), {"done": 0, "expected": 0})["expected"] += 1
        for month in available_months: by_year[int(month[:4])]["done"] += 1
        jobs = db.list_jobs()
        active_job = next((job for job in reversed(jobs) if job["status"] == "running"), None)
        active = {"kind": active_job["kind"], "done": 0, "total": 0} if active_job else None
        if active is not None and active_job and active_job["kind"] == "analysis":
            analysis = db.get_analysis(active_job["id"])
            if analysis:
                active["product"] = analysis["product"]
        latest_job = jobs[-1] if jobs else None
        processed = max((product["processed_at"] for product in cell_products), default=None)
        failed_months = sorted(month for month, states in statuses.items() if "failed" in states)
        return {"ready": svc is not None, "mode": "sparse",
                "cached_cells": len({r["cell_id"] for r in cell_products}), "cached_cell_months": len(cell_products),
                "problem": None, "months_done": len(available_months), "months_expected": len(expected), "by_year": by_year,
                "years_available": sorted({int(m[:4]) for m in available_months}), "last_processed_at": processed,
                "latest_month": max(available_months, default=None), "active_run": active,
                "last_run": ({"kind": latest_job["kind"], "status": latest_job["status"],
                              "finished": latest_job["updated"]} if latest_job else None),
                "last_update": None, "failed_months": failed_months}

    @app.get("/api/health")
    def health():
        try: db.q("SELECT 1"); ok = True
        except Exception: ok = False
        return {"status": "ok" if ok else "degraded", "version": __version__, "database": ok, "store": svc is not None}

    @app.get("/api/health/gee")
    def gee_healthcheck():
        try:
            from .gee import gee_health
            return gee_health(S)
        except Exception as exc:
            log.warning("GEE health check failed: %s", exc)
            err(503, "gee_unavailable", str(exc))

    @app.get("/api/config")
    def config(): return {**S.public(), "version": __version__, "store": store_status(), "selective_analysis": True}

    @app.get("/api/store/status")
    def status(): return store_status()

    @app.get("/api/coverage")
    def vegetation_coverage(
        west: float = Query(ge=-180, le=180),
        south: float = Query(ge=-90, le=90),
        east: float = Query(ge=-180, le=180),
        north: float = Query(ge=-90, le=90),
    ):
        """Return cached cells, including completed district-level groundwater requests."""
        if west >= east or south >= north:
            err(422, "invalid_bounds", "Map bounds must have west < east and south < north")
        from pyproj import Transformer
        from rasterio.features import rasterize
        from rasterio.transform import from_origin
        import math
        bounds = Transformer.from_crs(4326, S.grid.crs, always_xy=True).transform_bounds(
            west, south, east, north, densify_pts=21)
        ox, oy = S.grid.origin_m; size = float(S.grid.cell_size_m)
        min_x = math.floor((bounds[0] - ox) / size); max_x = math.floor((bounds[2] - ox) / size)
        min_y = math.floor((bounds[1] - oy) / size); max_y = math.floor((bounds[3] - oy) / size)
        products = ("vegetation", "water", "area_profile")
        per_product = {}
        for product in products:
            for row in db.cell_coverage_years(S.grid.version, product=product):
                try:
                    ix, iy = (int(v) for v in row["cell_id"].removeprefix(S.grid.version + "_").split("_", 1))
                except (ValueError, AttributeError):
                    continue
                per_product.setdefault((ix, iy), {}).setdefault(product, []).append((int(row["year"]), int(row["months"])))
        by_cell = {}
        for key, found in per_product.items():
            by_cell[key] = {
                "entries": [e for product in products for e in found.get(product, [])],
                "per_product": {product: sorted({int(year) for year, _ in found.get(product, [])}) for product in products},
                "avg_years": sum(len(found.get(product, [])) for product in products) / 4,
            }
        forward = Transformer.from_crs(4326, S.grid.crs, always_xy=True)
        districts = [
            (transform_geometry(geometry, lambda coords: np.column_stack(forward.transform(coords[:, 0], coords[:, 1]))), months)
            for geometry, months in groundwater.coverage_districts((-180, -90, 180, 90))
        ]
        inverse = Transformer.from_crs(S.grid.crs, 4326, always_xy=True)
        features = []
        view_span_m = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
        visible_cells = {key: value for key, value in by_cell.items()
                         if min_x <= key[0] <= max_x and min_y <= key[1] <= max_y}
        aggregated = len(visible_cells) > 4000 or view_span_m > 250_000
        # Pick a block size that remains visible at the current extent, even
        # when only a few isolated cells are cached.
        target_block_m = min(100_000, max(1_000, view_span_m / 100))
        factor = max(1, math.ceil(target_block_m / size)) if aggregated else 1
        while True:
            bins = {}
            for (ix, iy), entry in by_cell.items():
                bx, by = ix // factor, iy // factor
                if bx * factor <= max_x and (bx + 1) * factor - 1 >= min_x and by * factor <= max_y and (by + 1) * factor - 1 >= min_y:
                    bins.setdefault((bx, by), {"cells": [], "districts": []})["cells"].append(((ix, iy), entry))
            if len(bins) > 4000:
                aggregated = True
                factor *= 2
                continue
            for geometry, district_months in districts:
                gx0, gy0, gx1, gy1 = geometry.bounds
                first_x = max(min_x // factor, math.floor((gx0 - ox) / (size * factor)))
                last_x = min(max_x // factor, math.floor((gx1 - ox) / (size * factor)))
                first_y = max(min_y // factor, math.floor((gy0 - oy) / (size * factor)))
                last_y = min(max_y // factor, math.floor((gy1 - oy) / (size * factor)))
                for (bx, by), contents in bins.items():
                    if first_x <= bx <= last_x and first_y <= by <= last_y:
                        x0, y0 = ox + bx * factor * size, oy + by * factor * size
                        if geometry.intersects(geometry_box(x0, y0, x0 + factor * size, y0 + factor * size)):
                            contents["districts"].append((geometry, district_months))
            break
        bit_counts = np.array([int(value).bit_count() for value in range(4096)], dtype=np.uint8)
        for (ix, iy), contents in bins.items():
            width = factor * size
            x0, y0 = ox + ix * width, oy + iy * width
            occupancy = np.zeros((factor, factor), dtype=bool)
            cell_entries = []
            for (cx, cy), entry in contents["cells"]:
                occupancy[(iy + 1) * factor - 1 - cy, cx - ix * factor] = True
                cell_entries.append(entry)
            groundwater_months = {}
            for geometry, district_months in contents["districts"]:
                mask = rasterize([(geometry, 1)], out_shape=occupancy.shape,
                                 transform=from_origin(x0, y0 + width, size, size),
                                 fill=0, all_touched=True, dtype="uint8").astype(bool) & occupancy
                for month in district_months:
                    year, number = (int(value) for value in month.split("-"))
                    year_mask = groundwater_months.setdefault(year, np.zeros(occupancy.shape, dtype=np.uint16))
                    year_mask[mask] |= 1 << (number - 1)
            gw_counts = np.zeros(occupancy.shape, dtype=np.uint16)
            months = 0
            for year_mask in groundwater_months.values():
                gw_counts += year_mask != 0
                months += int(bit_counts[year_mask].sum())
            if not occupancy.any():
                continue
            covered_cells = int(occupancy.sum())
            total_cells = factor * factor
            months += sum(count for cell in cell_entries for _, count in cell["entries"])
            groundwater_years = sorted(year for year, mask in groundwater_months.items() if mask.any())
            years = sorted({year for cell in cell_entries for year, _ in cell["entries"]} | set(groundwater_years))
            per_product = {
                product: sorted({year for cell in cell_entries for year in cell["per_product"].get(product, [])})
                for product in products
            }
            average = (sum(cell["avg_years"] for cell in cell_entries) + float(gw_counts.sum()) / 4) / covered_cells
            year_count = round(average) if aggregated else round(average, 1)
            cell_id = f"aggregate_{factor}km_{ix}_{iy}" if aggregated else f"{S.grid.version}_{ix}_{iy}"
            rows, cols = np.nonzero(occupancy)
            cell_positions = [(ix * factor + int(col), (iy + 1) * factor - 1 - int(row)) for row, col in zip(rows, cols)]
            polygon = geometry_box(x0, y0, x0 + width, y0 + width)
            polygon = transform_geometry(polygon, lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1])))
            corners = np.asarray([(ox + (cx + dx) * size, oy + (cy + dy) * size)
                                  for cx, cy in cell_positions for dx, dy in ((0, 0), (0, 1), (1, 0), (1, 1))])
            lons, lats = inverse.transform(corners[:, 0], corners[:, 1])
            cached_bounds = [float(np.min(lons)), float(np.min(lats)), float(np.max(lons)), float(np.max(lats))]
            features.append({"type": "Feature", "geometry": mapping(polygon), "properties": {
                "cell_id": cell_id, "year_count": year_count, "years": years,
                "vegetation_years": per_product["vegetation"],
                "water_years": per_product["water"],
                "lulc_years": per_product["area_profile"],
                "groundwater_years": groundwater_years,
                "months": months, "aggregated": aggregated,
                "covered_cells": covered_cells, "total_cells": total_cells,
                "coverage_pct": round(covered_cells / total_cells * 100, 2),
                "cached_bounds": cached_bounds,
            }})
        years = sorted({year for feature in features for year in feature["properties"]["years"]})
        message = (f"Showing the share of cached cells at this zoom level." if aggregated else
                   None if features else "No cached data in this map view yet.")
        return {"type": "FeatureCollection", "features": features, "years": years, "message": message,
                "aggregated": aggregated, "resolution_km": factor if aggregated else 1}

    @app.get("/api/datasets")
    def datasets():
        from .terrain_source import (
            GEM15_ATTRIBUTION,
            GEM15_LICENSE,
            GEM15_STAC_ROOT,
            GEM15_VERTICAL_DATUM,
        )

        collection = S.data_source.gee_collection
        display_name = ("Sentinel-2 L2A" if collection == "COPERNICUS/S2_SR_HARMONIZED"
                        else collection.replace("-", " ").replace("_", " ").title())
        def acquired_at(value):
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=dt.timezone.utc) if parsed.tzinfo is None else parsed
        acquired = db.q("SELECT acquired FROM scene_log")
        latest = max((acquired_at(row["acquired"]) for row in acquired), default=None)
        water_products = db.list_cell_products(svc.water_store.product_hash) if svc else []
        latest_water_month = max(
            (row["month"] for row in water_products if row["status"] in HAVE and (row["valid_pixels"] or 0) > 0),
            default=None,
        )
        from .area_profile import SOURCE_COLLECTION
        from .lulc_source import LULCProvider, LULCSourceError
        lulc_latest = db.q(
            "SELECT MAX(month) AS month FROM cell_products "
            "WHERE product='area_profile' AND COALESCE(valid_pixels,0)>0 "
            "AND EXISTS (SELECT 1 FROM json_each(scene_ids) WHERE value LIKE ?)",
            (SOURCE_COLLECTION + "/%",)
        ) if svc else []
        latest_lulc_year = lulc_latest[0]["month"][:4] if lulc_latest and lulc_latest[0]["month"] else None
        checked = latest_lulc_status["checked"]
        if checked is None or (dt.datetime.now(dt.timezone.utc) - checked).total_seconds() >= 3600:
            try:
                latest_lulc_status.update(year=LULCProvider(settings=S).latest_reference_year(), error=None)
            except LULCSourceError as exc:
                log.warning("Could not determine latest land-cover availability: %s", exc)
                latest_lulc_status.update(year=None, error=str(exc))
            latest_lulc_status["checked"] = dt.datetime.now(dt.timezone.utc)
        available_lulc_year = latest_lulc_status["year"]
        climate_status = climatology.status() if climatology else {}
        groundwater_month = db.q("SELECT MAX(month) AS month FROM groundwater_monthly")[0]["month"]
        return {"datasets": [{
            "id": "google-gem-15-v1",
            "name": "Google GEM-15 elevation model (15 m)",
            "latest_data": None,
            "latest_data_label": "Static model (v1)",
            "category": "static",
            "used_for": "Terrain: elevation, slope, aspect, contours and hillshade",
            "url": references.url("gem15"),
            "source": {
                "label": "GEM-15 STAC catalog",
                "url": GEM15_STAC_ROOT,
                "attribution": GEM15_ATTRIBUTION,
                "license": GEM15_LICENSE,
                "resolution_m": 15,
                "vertical_datum": GEM15_VERTICAL_DATUM,
            },
        }, {
            "id": collection,
            "name": display_name,
            "latest_data": latest.date().isoformat() if latest else None,
            "category": "near_realtime",
            "used_for": "Vegetation: Monthly NDVI-based area under Vegetation",
            "url": references.url("sentinel2"),
        }, {
            "id": "GOOGLE/DYNAMICWORLD/V1",
            "name": "Dynamic World V1 Water Metrics",
            "latest_data": f"{latest_water_month}-01" if latest_water_month else None,
            "category": "near_realtime",
            "used_for": "Surface water: Monthly Surface Water extent",
            "url": references.url("dynamic_world"),
        }, {
            "id": SOURCE_COLLECTION,
            "name": "Esri annual land cover (10 m)",
            "latest_data": f"{available_lulc_year}-01-01" if available_lulc_year else None,
            "latest_data_label": "Availability unknown" if latest_lulc_status["error"] else "Unknown",
            "category": "static",
            "used_for": "Site Profile: Annual Land Cover",
            "source": {
                "label": "Google Earth Engine Esri annual land-cover collection",
                "url": references.url("esri_lulc"),
                "resolution_m": 10,
                "license": "See the Earth Engine collection for license and attribution.",
                "version_note": f"Latest cached year: {latest_lulc_year or 'none'}.",
            },
        }, {
            "id": "open-meteo-era5-precipitation",
            "name": "ERA5 precipitation (Open-Meteo)",
            "latest_data": climate_status.get("sources", {}).get("precipitation", {}).get("available_through"),
            "category": "near_realtime",
            "used_for": "Climatology: Rainfall",
            "url": references.url("open_meteo"),
        }, {
            "id": "open-meteo-era5-land-temperature",
            "name": "ERA5-Land temperature (Open-Meteo)",
            "latest_data": climate_status.get("sources", {}).get("temperature", {}).get("available_through"),
            "category": "near_realtime",
            "used_for": "Climatology: Temperature",
            "url": references.url("open_meteo"),
        }, {
            "id": "open-meteo-era5-land-soil-moisture",
            "name": "ERA5-Land soil moisture (Open-Meteo)",
            "latest_data": climate_status.get("sources", {}).get("soil_moisture", {}).get("available_through"),
            "category": "near_realtime",
            "used_for": "Climatology: Soil Moisture",
            "url": references.url("open_meteo"),
        }, {
            "id": "india-wris-groundwater",
            "name": "India-WRIS Ground Water Level",
            "latest_data": None,
            "latest_data_label": f"Latest cached month: {groundwater_month}" if groundwater_month else "No cached observations",
            "category": "near_realtime",
            "used_for": "Groundwater: station and AOI monthly water levels",
            "url": references.url("india_wris_groundwater"),
        }, {
            "id": "india-soil-texture",
            "name": "India soil type and texture map",
            "latest_data": None,
            "latest_data_label": "Static dataset",
            "category": "static",
            "used_for": "Site Profile: Soil type and texture classes and Area share",
            "url": references.url("india_wris"),
        }, {
            "id": "india-aquifer",
            "name": "India principal and major aquifers",
            "latest_data": None,
            "latest_data_label": "Static dataset",
            "category": "static",
            "used_for": "Site Profile: Aquifer types and Area share",
            "url": references.url("india_wris"),
        }]}

    @app.get("/api/climatology/status")
    def climatology_status():
        if climatology is None:
            err(503, "climatology_unavailable", "Open-Meteo climatology could not be initialized")
        status = climatology.status()
        return status

    @app.post("/api/climatology/open-meteo")
    @app.post("/api/climatology/rainfall")
    def climate_analysis(body: ClimateIn):
        if climatology is None:
            err(503, "climatology_unavailable", "Open-Meteo climatology could not be initialized")
        if body.run_id and not run_logger.exists(body.run_id):
            err(404, "run_not_found", "Run report not found")
        timings = []
        try:
            if body.run_id:
                with collect_timings(timings.append), timed_operation("Climatology query", "Network / Local"):
                    return climatology.query(body.geometry, body.start_date, body.end_date, body.selected_month)
            return climatology.query(body.geometry, body.start_date, body.end_date, body.selected_month)
        except ValueError as exc:
            err(422, "invalid_climate_request", str(exc))
        except sqlite3.Error as exc:
            log.exception("Open-Meteo AOI query failed: %s", exc)
            err(503, "climate_query_failed", "Could not query Open-Meteo data")
        except Exception as exc:
            log.exception("Open-Meteo AOI processing failed: %s", exc)
            err(503, "climate_processing_failed", "Could not retrieve or process Open-Meteo climate data. Check backend logs and API access.")
        finally:
            if body.run_id and timings:
                run_logger.record_timed_stages(body.run_id, "climatology", "Open-Meteo", timings)

    @app.get("/api/geocode")
    def geocode(q: str = Query(min_length=2, max_length=120)):
        query = " ".join(q.split())
        if len(query) < 2:
            err(422, "invalid_query", "Enter at least 2 characters to search")
        return {"results": geocode_places(query, india_bounds)}

    @app.get("/api/boundaries/tiles/manifest")
    def boundary_tiles_manifest(response: Response):
        try:
            manifest = active_manifest(S.data_dir)
        except BoundaryTilesNotBuiltError:
            err(404, "boundary_tiles_not_built", "Optimized administrative boundary tiles have not been generated.")
        except FileNotFoundError as exc:
            log.error("Administrative boundary archive unavailable: %s", exc)
            err(503, "boundary_tiles_unavailable", "The active administrative boundary archive is missing or unavailable.")
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            log.error("Administrative boundary manifest unavailable: %s", exc)
            err(503, "boundary_tiles_unavailable", "The administrative boundary manifest is invalid or unavailable.")
        response.headers["Cache-Control"] = "no-cache"
        return manifest

    @app.get("/api/boundaries/tiles/{version}.pmtiles")
    def boundary_tiles_archive(version: str):
        try:
            path = archive_path(S.data_dir, version)
        except FileNotFoundError:
            err(404, "boundary_tiles_not_found", "No administrative boundary archive exists for this version.")
        return FileResponse(path, media_type="application/vnd.pmtiles",
                            headers={"Cache-Control": "public, max-age=31536000, immutable"})

    # ---------------------------------------------------------------- AOI
    @app.post("/api/aoi/validate")
    def aoi_validate(body: GeomIn):
        try:
            geom, _, bbox = normalize_aoi(body.geometry); ctx = prepare(S, grid, geom)
        except AnalysisError as e: err(422, "invalid_aoi", str(e))
        return {"valid": True, "geometry": geom, "bbox": bbox, "area_km2": round(ctx.area_km2, 2), "clipped_to_region": ctx.clipped}

    @app.post("/api/aoi/upload")
    async def aoi_upload(file: UploadFile = File(...)):
        limit = int(S.limits.max_upload_mb * 1_000_000); data = await file.read(limit + 1)
        if len(data) > limit: err(413, "file_too_large", f"Upload limit is {S.limits.max_upload_mb} MB")
        name = (file.filename or "").lower()
        try:
            if name.endswith((".geojson", ".json")): g = aoi_io.from_geojson_bytes(data)
            elif name.endswith(".kml"): g = aoi_io.from_kml_bytes(data)
            elif name.endswith(".zip"): g = aoi_io.from_shapefile_zip(data)
            else: err(415, "unsupported_file", "Supported: .geojson/.json, .kml, .zip (shapefile)")
        except aoi_io.AOIError as e: err(422, "invalid_aoi", str(e))
        return aoi_validate(GeomIn(geometry=mapping(g)))

    @app.post("/api/overlays/upload")
    async def overlay_upload(file: UploadFile = File(...)):
        """Display-only vector layer: any geometry type, attributes kept, no AOI/region limits."""
        from . import overlay_io
        limit = int(overlay_io.MAX_UPLOAD_MB * 1_000_000); data = await file.read(limit + 1)
        if len(data) > limit: err(413, "file_too_large", f"Overlay upload limit is {overlay_io.MAX_UPLOAD_MB} MB")
        name = file.filename or ""
        if not name.lower().endswith((".geojson", ".json", ".kml", ".kmz", ".zip")):
            err(415, "unsupported_file", "Supported: .geojson/.json, .kml, .kmz, .zip (shapefile)")
        try: return overlay_io.parse_overlay(name, data)
        except overlay_io.AOIError as e: err(422, "invalid_overlay", str(e))

    # ---------------------------------------------------------------- analyses
    def submit_analysis(body: AnalysisIn, product: str):
        need_store()
        try: aid, reused = svc.submit(body.geometry, body.start_year, body.end_year, product)
        except AnalysisError as e: err(422, "invalid_request", str(e))
        return {"id": aid, "reused": reused}

    @app.post("/api/analyses", status_code=202)
    def create_analysis(body: AnalysisIn):
        return submit_analysis(body, body.product)

    @app.post("/api/analysis-batches", status_code=202)
    def create_analysis_batch(body: AnalysisBatchIn):
        need_store()
        from .eecu import generate_workload_tag
        from .lulc_source import GEE_COLLECTION
        configuration = {
            "Selected analyses": ", ".join(body.selected_analyses),
            "Processing sequence": "Site profile → terrain → runoff → vegetation → surface water (selected stages only)",
            "Earth Engine collection": S.data_source.gee_collection,
            "LULC Earth Engine collection": GEE_COLLECTION,
            "Grid": f"{S.grid.crs}, {S.grid.pixel_size:g} m pixels, {S.grid.cell_size_m:g} m cells",
            "Vegetation settings": json.dumps({
                "max_cloud_percent": S.data_source.max_cloud_percent,
                "valid_scl_classes": list(S.data_source.valid_scl_classes),
                "thresholds": S.raw["classification"],
            }, sort_keys=True),
            "Surface-water settings": json.dumps(S.raw["water"], sort_keys=True),
        }
        run_id = run_logger.create(
            body.geometry,
            body.start_year,
            body.end_year,
            configuration,
            client_started_at=body.client_started_at,
            aoi_area_km2=body.aoi_area_km2,
            workload_tag=generate_workload_tag(),
            gee_project_id=S.data_source.gee_project_id or os.getenv("GEE_PROJECT_ID"),
        )
        validation_stage = run_logger.start_stage(run_id, "AOI validation", "Local")
        try:
            from .boundaries import intersecting_admin_names
            normalized, _, _ = normalize_aoi(body.geometry)
            geometry = shape(normalized)
            point = geometry.centroid
            names, warnings = intersecting_admin_names(S.data_dir, geometry)
            run_logger.record_aoi_location(run_id, point.y, point.x, names)
            for warning in warnings:
                log.warning("Run %s: %s", run_id, warning)
                run_logger.add_error(run_id, warning, category="Boundary lookup")
            batch_id = svc.submit_batch(body.geometry, body.start_year, body.end_year, run_id, body.selected_analyses)
        except AnalysisError as exc:
            run_logger.finish_stage(run_id, validation_stage, "Failed", str(exc))
            run_logger.finish_run(run_id, "Failed", str(exc))
            err(422, "invalid_request", str(exc))
        except Exception:
            log.exception("Could not queue analysis batch %s", run_id)
            run_logger.finish_stage(
                run_id, validation_stage, "Failed", "Unexpected error while queueing the analysis."
            )
            run_logger.finish_run(run_id, "Failed", "Unexpected error while queueing the analysis.")
            raise
        try:
            run_logger.finish_stage(run_id, validation_stage)
        except OSError:
            log.exception("Could not finish validation stage for queued batch %s (run %s)", batch_id, run_id)
        return {"id": batch_id, "run_id": run_id}

    @app.post("/api/run-logs/{run_id}/displayed")
    def record_run_display(run_id: str, body: RunDisplayIn):
        if not run_logger.exists(run_id):
            err(404, "not_found", "No such run performance report")
        run_logger.record_displayed(
            run_id,
            body.displayed_at,
            body.click_to_display_seconds,
            response_received_at=body.response_received_at,
            frontend_render_seconds=body.frontend_render_seconds,
        )
        return {"run_id": run_id, "display_recorded": True}

    @app.post("/api/run-logs/{run_id}/response-received")
    def record_run_response(run_id: str, body: RunResponseIn):
        if not run_logger.exists(run_id):
            err(404, "not_found", "No such run performance report")
        run_logger.record_response_received(run_id, body.received_at)
        return {"run_id": run_id, "response_recorded": True}

    @app.get("/api/analysis-batches/{batch_id}")
    def analysis_batch(batch_id: str):
        batch = db.analysis_batch(batch_id)
        if not batch:
            err(404, "not_found", "No such analysis batch")
        return {key: batch[key] for key in ("id", "run_id", "status", "step", "sequence_version", "terrain_id", "runoff_id",
                                            "vegetation_id", "water_id", "area_profile_id", "last_error")} | {
            "errors": json.loads(batch["errors"]), "selected_analyses": json.loads(batch["selected_analyses"])
        }

    @app.post("/api/reports/site-name")
    def get_report_site_name(body: GeomIn):
        from .boundaries import report_site_name
        try:
            normalized, _, _ = normalize_aoi(body.geometry)
        except AnalysisError as e:
            err(422, "invalid_aoi", str(e))
        return report_site_name(S.data_dir, shape(normalized))

    @app.post("/api/reports/map-context")
    def get_report_map_context(body: GeomIn):
        from .boundaries import report_map_context
        try:
            normalized, _, _ = normalize_aoi(body.geometry)
        except AnalysisError as e:
            err(422, "invalid_aoi", str(e))
        return report_map_context(S.data_dir, shape(normalized))

    @app.get("/api/area-profiles/{area_id}/slope-landcover")
    def report_slope_landcover(area_id: str, terrain_id: str = Query(min_length=1), year: int = Query(ge=2017, le=2100)):
        area_row = analysis_or_404(area_id)
        terrain_row = analysis_or_404(terrain_id)
        if area_row.get("product") != "area_profile" or terrain_row.get("product") != "terrain":
            err(422, "invalid_analysis", "Slope-by-land-cover needs a Site Profile and a terrain analysis.")
        if area_row["status"] != "completed" or terrain_row["status"] != "completed":
            err(409, "analysis_not_ready", "Both analyses must be complete before calculating slope by land cover.")
        try:
            area_geometry = json.loads(area_row["geometry"])
            terrain_geometry = json.loads(terrain_row["geometry"])
            if not shape(area_geometry).equals(shape(terrain_geometry)):
                err(409, "report_aoi_mismatch", "The Site Profile and terrain results belong to different AOIs.")
            area_result_path = S.analyses_dir / area_id / "result.json"
            terrain_result_path = S.analyses_dir / terrain_id / "result.json"
            area_result = json.loads(area_result_path.read_text(encoding="utf-8"))
            terrain_result = json.loads(terrain_result_path.read_text(encoding="utf-8"))
            from .area_profile import SOURCE_COLLECTION, _assemble_year, year_cache_state, year_product_hash
            from .lulc_source import LULCProvider
            from .report import SLOPE_LAND_COVER_CLASSES, slope_landcover_area_matrix
            if area_result.get("source", {}).get("collection") != SOURCE_COLLECTION:
                err(409, "report_source_changed", "The saved land-cover source is no longer compatible; rerun the Site Profile.")
            if year not in area_result.get("years", []):
                err(404, "year_not_found", f"No land-cover raster is saved for {year}.")
            cache_key = area_result.get("cache_keys", {}).get(str(year))
            if cache_key != year_product_hash(S, year):
                err(409, "report_source_changed", "The saved land-cover cache key does not match the current source.")
            ctx = prepare(S, grid, area_geometry)
            cells = svc.water_store.request_cells(area_geometry)
            if year_cache_state(S, db, grid, cells, year, cache_key) != "available":
                err(409, "report_landcover_cache_missing", f"Cached land-cover pixels for {year} are incomplete.")
            cover = _assemble_year(
                S, grid, db, LULCProvider(settings=S), cache_key, year, cells, ctx, [],
            )
            slope_relative_path = terrain_result.get("rasters", {}).get("slope_degrees")
            if not slope_relative_path:
                err(404, "slope_raster_missing", "The saved terrain result has no slope raster.")
            slope_path = (S.analyses_dir / terrain_id / slope_relative_path).resolve()
            if not slope_path.is_relative_to((S.analyses_dir / terrain_id).resolve()):
                err(404, "slope_raster_missing", "The saved terrain slope raster path is invalid.")

            import rasterio
            from rasterio.enums import Resampling
            from rasterio.warp import reproject

            matrix = np.zeros((9, len(SLOPE_LAND_COVER_CLASSES)), dtype=np.float64)
            pixels = np.zeros(matrix.shape, dtype=np.int64)
            slope_weighted_sum = 0.0
            slope_weighted_area = 0.0
            slope_min = float("inf")
            slope_max = float("-inf")
            r0, r1, c0, c1 = ctx.window
            with rasterio.open(slope_path) as source:
                for block_start in range(0, r1 - r0, 256):
                    block_end = min(block_start + 256, r1 - r0)
                    block_shape = (block_end - block_start, c1 - c0)
                    slope_degrees = np.full(block_shape, np.nan, dtype=np.float32)
                    reproject(
                        source=rasterio.band(source, 1),
                        destination=slope_degrees,
                        src_transform=source.transform,
                        src_crs=source.crs,
                        src_nodata=source.nodata,
                        dst_transform=grid.window_transform(r0 + block_start, c0),
                        dst_crs=grid.crs,
                        dst_nodata=np.nan,
                        resampling=Resampling.bilinear,
                        init_dest_nodata=True,
                    )
                    slope_percent = np.tan(np.deg2rad(slope_degrees.astype(np.float64))) * 100
                    block_rows = slice(block_start, block_end)
                    valid = ctx.mask[block_rows] & (cover[block_rows] != 255)
                    valid &= np.isfinite(slope_percent) & (slope_percent >= 0)
                    if valid.any():
                        valid_values = slope_percent[valid]
                        slope_min = min(slope_min, float(valid_values.min()))
                        slope_max = max(slope_max, float(valid_values.max()))
                        row_areas = grid.row_area_km2(r0 + block_start, r0 + block_end, c0, c1)
                        weights = row_areas[:, None]
                        slope_weighted_sum += float(np.sum(np.where(valid, slope_percent, 0) * weights))
                        slope_weighted_area += float(np.sum(valid * weights))
                    area, count = slope_landcover_area_matrix(
                        cover[block_rows], slope_percent, valid,
                        row_areas if valid.any() else grid.row_area_km2(r0 + block_start, r0 + block_end, c0, c1),
                    )
                    matrix += area
                    pixels += count
            catalog = {int(item["code"]): item for item in area_result.get("classes", [])}
            land_cover = []
            for code in range(1, 10):
                total = float(matrix[code - 1].sum())
                if total <= 0:
                    continue
                entry = catalog.get(code, {"code": code, "name": f"Class {code}"})
                land_cover.append({
                    "code": code,
                    "name": entry["name"],
                    "area_km2": total,
                    "pixels": int(pixels[code - 1].sum()),
                    "slope_classes": [{
                        "class": label,
                        "area_km2": float(matrix[code - 1, index]),
                        "percent_of_land_cover": float(matrix[code - 1, index] / total * 100),
                        "pixels": int(pixels[code - 1, index]),
                    } for index, label in enumerate(SLOPE_LAND_COVER_CLASSES)],
                })
            return {
                "year": year,
                "method": "Bilinear slope sampling at land-cover pixel centres; slope converted from degrees to percent; local ground-area correction applied.",
                "slope_classes": list(SLOPE_LAND_COVER_CLASSES),
                "land_cover": land_cover,
                "sampled_area_km2": float(matrix.sum()),
                "valid_pixels": int(pixels.sum()),
                "slope_percent": {
                    "min": slope_min if math.isfinite(slope_min) else None,
                    "max": slope_max if math.isfinite(slope_max) else None,
                    "mean": slope_weighted_sum / slope_weighted_area if slope_weighted_area else None,
                },
                "note": "The land-cover grid is 10 m and the terrain model is 15 m. Results describe modelled slope sampled onto mapped land-cover pixels.",
            }
        except HTTPException:
            raise
        except (AnalysisError, OSError, ValueError, KeyError) as exc:
            log.exception("Could not calculate slope by land cover for Site Profile %s and terrain %s", area_id, terrain_id)
            err(500, "slope_landcover_failed", str(exc))

    def report_soil_features(analyses: dict, geometry: dict) -> list[dict]:
        """Soil texture polygons for the AOI, as served by /vector-profile/soil (empty list if unavailable)."""
        profile = analyses.get("area_profile") or {}
        if profile.get("status") != "completed":
            return []
        try:
            from .soil_aquifer import vector_profile
            collection = vector_profile(shape(geometry), "soil", "principal")
        except Exception as exc:
            log.warning("Soil polygons unavailable for report section 7.2: %s", exc)
            return []
        return (collection or {}).get("features") or []

    def report_landcover(analyses: dict, results: dict, geometry: dict, end_year: int) -> dict | None:
        """Site Profile land cover for report section 7.2, loaded in memory only when 7.2 is (re)computed.

        Uses the latest Site Profile year up to the end of the report period, rebuilt from cached pixels
        exactly like /slope-landcover. Returns None (7.2 then runs without exclusions) when unavailable.
        """
        profile, result = analyses.get("area_profile") or {}, results.get("area_profile") or {}
        if profile.get("status") != "completed" or not result:
            return None
        try:
            from .area_profile import SOURCE_COLLECTION, _assemble_year, year_cache_state, year_product_hash
            from .lulc_source import LULCProvider
            if result.get("source", {}).get("collection") != SOURCE_COLLECTION:
                return None
            years = sorted(int(y) for y in result.get("years", []))
            years = [y for y in years if y <= int(end_year)] or years
            if not years:
                return None
            year = years[-1]
            cache_key = result.get("cache_keys", {}).get(str(year))
            if not cache_key or cache_key != year_product_hash(S, year):
                return None
            names = {int(item["code"]): str(item.get("name", "")).lower() for item in result.get("classes", [])}
            water = [code for code, name in names.items() if "water" in name and "flood" not in name]
            built = [code for code, name in names.items() if "built" in name or "urban" in name]
            if not water and not built:
                return None
        except Exception as exc:
            log.warning("Land cover unavailable for report section 7.2: %s", exc)
            return None

        def load():
            try:
                ctx = prepare(S, grid, geometry)
                cells = svc.water_store.request_cells(geometry)
                if year_cache_state(S, db, grid, cells, year, cache_key) != "available":
                    log.warning("Land cover for %s is not fully cached; 7.2 runs without exclusions", year)
                    return None, None, None, None
                cover = _assemble_year(S, grid, db, LULCProvider(settings=S), cache_key, year, cells, ctx, [])
                r0, _, c0, _ = ctx.window
                cover = np.where(ctx.mask, cover, 255).astype("uint8")
                return cover, grid.window_transform(r0, c0), grid.crs, 255
            except Exception as exc:
                log.warning("Land cover could not be assembled for report section 7.2: %s", exc)
                return None, None, None, None

        return {"key": f"{profile.get('id')}:{year}:{cache_key}", "year": year,
                "water": water, "built": built, "load": load}

    def crop_intensity_dir(vegetation_id: str, area_id: str) -> Path:
        """Annual crop-intensity rasters sit next to the vegetation analysis, one folder per land-cover run."""
        return S.analyses_dir / vegetation_id / "crop_intensity" / area_id

    def crop_intensity_for_batch(batch, analyses: dict, results: dict) -> dict | None:
        """Crop intensity for report section 5.2 (cached on disk), or None when vegetation or land cover is missing.

        Never raises: the report must still build without it.
        """
        veg_row, area_row = analyses.get("vegetation") or {}, analyses.get("area_profile") or {}
        veg_result, area_result = results.get("vegetation"), results.get("area_profile")
        if (not svc or veg_row.get("status") != "completed" or area_row.get("status") != "completed"
                or not veg_result or not area_result):
            return None
        try:
            from .analysis import (annual_categories_from_store, load_annual_categories, save_annual_categories,
                                   write_tif)
            from .area_profile import SOURCE_COLLECTION, _assemble_year, year_cache_state, year_product_hash
            from .crop_intensity import (CROP_INTENSITY_VERSION, NOT_CROPLAND, compute_crop_intensity,
                                         crops_class_code)
            from .lulc_source import LULCProvider
            if area_result.get("source", {}).get("collection") != SOURCE_COLLECTION:
                return None
            crops_code = crops_class_code(area_result.get("classes") or None)
            lulc_years = sorted(int(y) for y in area_result.get("years", []))
            veg_years = sorted(int(row["year"]) for row in veg_result.get("annual", []) if row.get("year") is not None)
            cache_keys = {year: area_result.get("cache_keys", {}).get(str(year)) for year in lulc_years}
            if not lulc_years or not veg_years or any(key != year_product_hash(S, year) for year, key in cache_keys.items()):
                return None
            out = crop_intensity_dir(veg_row["id"], area_row["id"])
            summary_path = out / "crop_intensity.json"
            key = hash_json({"version": CROP_INTENSITY_VERSION, "vegetation": veg_row["id"], "area": area_row["id"],
                             "veg_years": veg_years, "lulc": cache_keys, "crops": crops_code,
                             "finished": [veg_row.get("finished"), area_row.get("finished")]})
            preview_url = f"/api/reports/{batch['id']}/crop-intensity/preview"
            if summary_path.is_file():
                try:
                    cached = json.loads(summary_path.read_text(encoding="utf-8"))
                    if cached.get("key") == key:
                        return {**cached, "preview_url": preview_url}
                except (OSError, json.JSONDecodeError):
                    pass

            geometry = json.loads(veg_row["geometry"])
            ctx = prepare(S, grid, geometry)
            cells = svc.water_store.request_cells(geometry)
            land_cover = {}
            for year in lulc_years:
                if year_cache_state(S, db, grid, cells, year, cache_keys[year]) != "available":
                    log.warning("Land cover for %s is not fully cached; crop intensity skipped", year)
                    return None
                land_cover[year] = _assemble_year(S, grid, db, LULCProvider(settings=S), cache_keys[year], year, cells, ctx, [])
            statuses = {month["month"]: month["status"] for month in veg_result.get("monthly", [])}
            th = S.thresholds()
            # the vegetation analysis saves each year's season-count map; older analyses rebuild it once from
            # the monthly store (slow: every month of every year is re-read) and save it for next time
            vegetation = {}
            for year in veg_years:
                categories = load_annual_categories(S, veg_row["id"], year, ctx.mask.shape)
                if categories is None:
                    categories = annual_categories_from_store(S, store, th, year, statuses, ctx.mask.shape, ctx, today)
                    try:
                        save_annual_categories(S, veg_row["id"], year, categories)
                    except OSError as exc:
                        log.warning("Annual vegetation categories for %s could not be saved: %s", year, exc)
                vegetation[year] = categories
            crops_km2 = {int(row["year"]): float(item["area_km2"])
                         for row in area_result.get("annual", []) for item in row.get("classes", [])
                         if int(item.get("code", -1)) == crops_code}
            (out / "rasters").mkdir(parents=True, exist_ok=True)

            def write(year, mask_year, array):
                write_tif(out / "rasters" / f"crop_intensity_{year}.tif", array, ctx, 255,
                          f"Crop intensity {year} (land-cover mask {mask_year}): 0-4 vegetated seasons on Crops cells, "
                          f"{NOT_CROPLAND} not cropland, 255 no data")

            result = compute_crop_intensity(vegetation, land_cover, crops_code, ctx.mask, ctx.row_area,
                                            lulc_crops_km2=crops_km2, write_raster=write, log=log.warning)
            result["key"] = key
            result["vegetation_id"], result["area_profile_id"] = veg_row["id"], area_row["id"]
            temporary = summary_path.with_suffix(".partial")
            temporary.write_text(json.dumps(result), encoding="utf-8")
            os.replace(temporary, summary_path)
            return {**result, "preview_url": preview_url}
        except Exception as exc:
            log.warning("Crop intensity skipped for report batch %s: %s", batch.get("id"), exc)
            return None

    @app.get("/api/reports/{batch_id}/crop-intensity/preview")
    def report_crop_intensity_preview(batch_id: str, year: int = Query(ge=2000, le=2100)):
        batch = db.analysis_batch(batch_id)
        if not batch:
            err(404, "report_batch_not_found", "No such analysis batch")
        if not batch["vegetation_id"] or not batch["area_profile_id"]:
            err(404, "layer_not_found", "Crop intensity needs vegetation and land-cover results.")
        path = crop_intensity_dir(batch["vegetation_id"], batch["area_profile_id"]) / "rasters" / f"crop_intensity_{year}.tif"
        if not path.is_file():
            err(404, "layer_not_found", f"No crop-intensity raster is saved for {year}; build the report first.")
        import rasterio
        from .crop_intensity import crop_intensity_layer
        from .render import to_png_mercator
        try:
            with rasterio.open(path) as source:
                categories, crs, transform = source.read(1), source.crs, source.transform
            rgba, legend = crop_intensity_layer(categories)
            png, bounds = to_png_mercator(rgba, crs, transform)
        except (OSError, ValueError) as exc:
            err(404, "layer_not_found", str(exc))
        return Response(png, media_type="image/png", headers={
            "X-Bounds": json.dumps(bounds), "X-Legend": json.dumps(legend), "Cache-Control": "private, max-age=120",
        })

    def landscape_water_for_batch(batch, geometry, analyses, results, runoff_result):
        """Summary for report section 7.2, or None when terrain rasters or soil polygons are missing."""
        from .report_landscape_water import landscape_water_for_report
        return landscape_water_for_report(
            batch_id=batch["id"], analyses_dir=S.analyses_dir,
            analyses=analyses, results=results, geometry=geometry,
            soil_features=report_soil_features(analyses, geometry),
            runoff=runoff_result,
            landcover=report_landcover(analyses, results, geometry, batch["end_year"]),
        )

    @app.get("/api/reports/{batch_id}/landscape-water/preview")
    def report_landscape_water_preview(batch_id: str, layer: str, trim: bool = False, marks: bool = True):
        batch = db.analysis_batch(batch_id)
        if not batch:
            err(404, "report_batch_not_found", "No such analysis batch")
        geometry = json.loads(batch["geometry"])
        analyses, results = {}, {}
        for module, field in (("area_profile", "area_profile_id"), ("terrain", "terrain_id")):
            row = db.get_analysis(batch[field]) if batch[field] else None
            analyses[module] = row or {}
            result_path = S.analyses_dir / row["id"] / "result.json" if row else None
            if row and row["status"] == "completed" and result_path.is_file():
                results[module] = json.loads(result_path.read_text(encoding="utf-8"))
        runoff_result = None
        if batch["runoff_id"] and batch["terrain_id"]:
            runoff_path = S.analyses_dir / batch["terrain_id"] / "runoff" / f"{batch['runoff_id']}.geojson"
            if runoff_path.is_file():
                try:
                    runoff_result = json.loads(runoff_path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    runoff_result = None
        from .report_landscape_water import landscape_water_preview, legend_header
        try:
            png, bounds, legend = landscape_water_preview(
                layer, trim=trim, marks=marks, analyses_dir=S.analyses_dir, analyses=analyses, results=results, geometry=geometry,
                soil_features=report_soil_features(analyses, geometry), runoff=runoff_result,
                landcover=report_landcover(analyses, results, geometry, batch["end_year"]),
            )
        except (OSError, ValueError, KeyError) as exc:
            err(404, "layer_not_found", str(exc))
        return Response(png, media_type="image/png", headers={
            "X-Bounds": json.dumps(bounds),
            "X-Legend": legend_header(legend),
            "Cache-Control": "private, max-age=120",
        })

    # Which step a report build is on, per batch, so the report page can show progress while it waits.
    report_progress: dict[str, dict] = {}
    report_progress_lock = threading.Lock()
    REPORT_STEPS = 6

    @app.get("/api/reports/{batch_id}/progress")
    def report_build_progress(batch_id: str):
        with report_progress_lock:
            current = report_progress.get(batch_id)
        if not current:
            return {"active": False}
        return {"active": True, "step": current["step"], "total": REPORT_STEPS, "label": current["label"],
                "elapsed_s": round(time.monotonic() - current["started"], 1)}

    @app.post("/api/reports")
    def assemble_report(body: ReportIn):
        token = object()
        started = time.monotonic()

        def step(index: int, label: str):
            with report_progress_lock:
                report_progress[body.batch_id] = {"token": token, "step": index, "label": label, "started": started}

        try:
            return _assemble_report(body, step)
        finally:
            with report_progress_lock:
                if report_progress.get(body.batch_id, {}).get("token") is token:
                    report_progress.pop(body.batch_id, None)

    def _assemble_report(body: ReportIn, step):
        step(1, "Reading saved analysis results")
        batch = db.analysis_batch(body.batch_id)
        if not batch:
            err(404, "report_batch_not_found", "No such analysis batch")
        geometry = json.loads(batch["geometry"])
        selected = json.loads(batch["selected_analyses"])
        id_fields = {"area_profile": "area_profile_id", "terrain": "terrain_id",
                     "vegetation": "vegetation_id", "water": "water_id"}
        analyses, results, signatures = {}, {}, []
        from .report import REPORT_SCHEMA_VERSION, REPORT_TEMPLATE_VERSION, build_report
          
        for module, field in id_fields.items():
            analysis_id = batch[field]
            row = db.get_analysis(analysis_id) if analysis_id else None
            if row:
                try:
                    if not shape(json.loads(row["geometry"])).equals(shape(geometry)):
                        err(409, "report_aoi_mismatch", f"The saved {module} result belongs to another AOI")
                except (KeyError, TypeError, ValueError):
                    err(409, "report_aoi_mismatch", f"The saved {module} AOI could not be verified")
            analyses[module] = row or {"id": analysis_id, "status": None}
            signatures.append((module, analysis_id, (row or {}).get("status"), (row or {}).get("finished")))
            result = None
            if row and row["status"] == "completed":
                result_path = S.analyses_dir / row["id"] / "result.json"
                if result_path.is_file():
                    try:
                        result = json.loads(result_path.read_text(encoding="utf-8"))
                        metadata_path = result_path.with_name("metadata.json")
                        if metadata_path.is_file():
                            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                            result["_metadata"] = {key: metadata.get(key) for key in (
                                "analysis", "software", "definitions", "class_schema", "source", "store"
                            ) if key in metadata}
                            settings_snapshot = metadata.get("settings") or {}
                            for key in ("classification", "ndvi", "water", "seasons"):
                                if key in settings_snapshot:
                                    result["_metadata"][key] = settings_snapshot[key]
                            if not result.get("source"):
                                store = metadata.get("store") or {}
                                attrs = store.get("attrs") or {}
                                collection = attrs.get("source_collection")
                                if collection:
                                    result["source"] = {
                                        "dataset": collection,
                                        "provider": "Google Earth Engine",
                                        "product": row.get("product"),
                                        "product_hash": attrs.get("product_hash"),
                                        "grid_version": store.get("grid_version"),
                                        "resolution_m": store.get("pixel_size"),
                                        "software": metadata.get("software"),
                                    }
                        stat = result_path.stat()
                        metadata_stat = metadata_path.stat() if metadata_path.is_file() else None
                        signatures.append((module, row["id"], stat.st_mtime_ns, stat.st_size,
                                           metadata_stat.st_mtime_ns if metadata_stat else None,
                                           metadata_stat.st_size if metadata_stat else None))
                    except (OSError, json.JSONDecodeError):
                        result = None
            results[module] = result

        runoff_result = None
        runoff_id = batch["runoff_id"]
        if runoff_id and batch["terrain_id"]:
            runoff_job = db.runoff_job(runoff_id)
            runoff_path = S.analyses_dir / batch["terrain_id"] / "runoff" / f"{runoff_id}.geojson"
            if runoff_job and runoff_job["status"] == "completed" and runoff_path.is_file():
                try:
                    runoff_result = json.loads(runoff_path.read_text(encoding="utf-8"))
                    stat = runoff_path.stat()
                    signatures.append(("runoff", runoff_id, stat.st_mtime_ns, stat.st_size))
                except (OSError, json.JSONDecodeError):
                    runoff_result = None

        try:
            climate_revision = db.q("SELECT COUNT(*) AS n, MAX(month) AS latest FROM openmeteo_monthly")[0]
            climate_versions = db.q("SELECT dataset_id,dataset_version,retrieved_at FROM openmeteo_metadata ORDER BY dataset_id")
        except sqlite3.Error:
            climate_revision, climate_versions = {"n": 0, "latest": None}, []
        try:
            groundwater_revision = db.q("SELECT COUNT(*) AS n, MAX(month) AS latest FROM groundwater_monthly")[0]
            qc_revision = db.q("SELECT COALESCE(MAX(id),0) AS latest FROM groundwater_qc_audit")[0]["latest"]
            groundwater_versions = db.q("SELECT key,value FROM groundwater_metadata ORDER BY key")
        except sqlite3.Error:
            groundwater_revision, qc_revision, groundwater_versions = {"n": 0, "latest": None}, 0, []
        key_payload = {
            "aoi": geometry, "period": [batch["start_year"], batch["end_year"]],
            "batch": [batch["id"], batch["status"], batch["step"]], "modules": signatures,
            "versions": [__version__, REPORT_SCHEMA_VERSION, REPORT_TEMPLATE_VERSION],
            "climate": dict(climate_revision), "groundwater": dict(groundwater_revision),
            "climate_versions": [dict(row) for row in climate_versions],
            "groundwater_qc": qc_revision,
            "groundwater_versions": [dict(row) for row in groundwater_versions],
        }
        cache_key = hashlib.sha256(json.dumps(key_payload, sort_keys=True, default=str).encode()).hexdigest()
        monotonic_now = time.monotonic()
        with report_cache_lock:
            cached = report_cache.get(cache_key)
            if cached and monotonic_now - cached[0] < 120:
                cached[1]["cache"]["hit"] = True
                return cached[1]

        step(2, "Summarising rainfall, temperature and soil moisture")
        climate = None
        climate_error = None
        if climatology is not None:
            try:
                climate = climatology.query(geometry, f"{batch['start_year']}-01-01",
                                            f"{batch['end_year']}-12-31")
            except Exception as exc:
                log.warning("Report climate query failed for batch %s: %s", batch["id"], type(exc).__name__)
                climate_error = "Climate data could not be assembled for this AOI and period."
        else:
            climate_error = "The climate service is unavailable."

        step(3, "Compiling groundwater station records")
        groundwater_result = None
        groundwater_error = None
        if "groundwater" in selected:
            try:
                groundwater_result = groundwater.result(
                    geometry, batch["start_year"], batch["end_year"], include_audit=True)
            except Exception as exc:
                log.warning("Report groundwater query failed for batch %s: %s", batch["id"], type(exc).__name__)
                groundwater_error = "Groundwater station data could not be assembled."

        report_batch = {**batch, "selected_analyses": selected}

        step(4, "Assessing landscape water potential (slope, wetness, soil)")
        landscape_water = landscape_water_for_batch(batch, geometry, analyses, results, runoff_result)
        step(5, "Estimating crop intensity")
        crop_intensity = crop_intensity_for_batch(batch, analyses, results)

        step(6, "Composing report chapters")
        report = build_report(batch=report_batch, analyses=analyses, results=results,
                              geometry=geometry, climate=climate, groundwater=groundwater_result,
                              runoff=runoff_result,
                              climate_error=climate_error, groundwater_error=groundwater_error,
                              landscape_water=landscape_water, crop_intensity=crop_intensity)
        report["cache"] = {"key": cache_key, "hit": False}
        with report_cache_lock:
            report_cache[cache_key] = (monotonic_now, report)
            if len(report_cache) > 32:
                oldest = min(report_cache, key=lambda item: report_cache[item][0])
                report_cache.pop(oldest, None)
        return report

    @app.post("/api/reports/operator-log")
    def export_operator_log(body: ReportIn):
        report = assemble_report(body)
        log_payload = {
            "report_id": report["report_id"],
            "generated_at": report["generated_at"],
            "data_quality": report["data_quality"],
            "findings": report["findings"],
            "modules": {
                name: {
                    "status": module["status"],
                    "disposition": module["disposition"],
                    "placement": module["placement"],
                    "confidence": module["confidence"],
                    "data_quality_notes": module["data_quality_notes"],
                }
                for name, module in report["modules"].items()
            },
        }
        payload = json.dumps(log_payload, indent=2, ensure_ascii=False).encode("utf-8")
        return Response(
            content=payload,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="TerraPulse_operator_log_{body.batch_id}.json"'},
        )

    @app.post("/api/reports/pdf")
    async def export_report_pdf(body: ReportIn):
        report = assemble_report(body)
        cache_key = report.get("cache", {}).get("key")
        if not cache_key:
            err(500, "report_cache_key_missing", "The report could not be prepared for PDF export.")
        from .report import PDF_TEMPLATE_VERSION
        pdf_cache_key = hashlib.sha256(json.dumps(
            [cache_key, "pdf", PDF_TEMPLATE_VERSION, body.chart_width or 600, body.site_name],
            ensure_ascii=False,
        ).encode()).hexdigest()
        export_dir = S.data_dir / "reports"
        export_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = export_dir / f"{pdf_cache_key}.pdf"
        aoi_hash = hashlib.sha256(json.dumps(report.get("aoi", {}).get("geometry"), sort_keys=True).encode()).hexdigest()[:8]
        try:
            date_slug = dt.date.fromisoformat(str(report.get("generated_at", ""))[:10]).isoformat()
        except ValueError:
            date_slug = dt.date.today().isoformat()
        filename = f"TerraPulse_{_filename_part(body.site_name) or f'AOI-{aoi_hash}'}_{date_slug}.pdf"
        if not pdf_path.is_file():
            async with report_pdf_lock:
                if not pdf_path.is_file():
                    try:
                        from playwright.async_api import Error as PlaywrightError, async_playwright
                    except ImportError:
                        err(503, "pdf_renderer_unavailable",
                            "PDF export needs Playwright and Chromium. In PowerShell, install backend requirements with `.venv\\Scripts\\python.exe -m pip install -r backend\\requirements.txt`, set PLAYWRIGHT_BROWSERS_PATH to the project's `.venv\\playwright-browsers`, install Chromium with `.venv\\Scripts\\python.exe -m playwright install chromium`, then start the backend in that same session. Browser print remains available.")
                    if S.server.serve_frontend:
                        frontend_base = f"http://127.0.0.1:{S.server.port}"
                    else:
                        frontend_base = "http://127.0.0.1:5173"
                    frontend_base = os.getenv("TERRAPULSE_PRINT_FRONTEND_URL", frontend_base).rstrip("/")
                    params = {"batch_id": body.batch_id}
                    if body.chart_width is not None:
                        params["chart_width"] = str(body.chart_width)
                    if body.site_name:
                        params["site_name"] = body.site_name
                    print_url = f"{frontend_base}/report/print?{urlencode(params)}"
                    try:
                        async with async_playwright() as playwright:
                            from .report import local_playwright_chromium
                            local_executable = local_playwright_chromium(playwright.chromium.executable_path)
                            browser = await playwright.chromium.launch(executable_path=local_executable)
                            try:
                                page = await browser.new_page(device_scale_factor=2)
                                await page.goto(print_url, wait_until="networkidle", timeout=60000)
                                await page.wait_for_function(
                                    "window.__TERRAPULSE_REPORT_READY__ === true || window.__TERRAPULSE_REPORT_ERROR__",
                                    timeout=120000,
                                )
                                render_error = await page.evaluate("window.__TERRAPULSE_REPORT_ERROR__ || null")
                                if render_error:
                                    raise RuntimeError(str(render_error))
                                await page.evaluate("() => document.fonts.ready.then(() => true)")
                                generated_date = str(report.get("generated_at", ""))[:10]
                                
                                header_template = (
                                                                    f"<div style='width:100%;padding:0 18mm;color:#66717a;font:8px Arial,sans-serif;display:flex;justify-content:space-between'>"
                                                                    f"<span>TerraPulse · A satellite lens on environmental change</span>"
                                                                    f"<span>Sattva · Delivering High Impact</span></div>"
                                                                )
                                
                                footer_template = (
                                    f"<div style='width:100%;padding:0 18mm;color:#66717a;font:8px Arial,sans-serif;display:flex;justify-content:space-between'>"
                                    f"<span>{generated_date}</span>"
                                    "<span><span class='pageNumber'></span> / <span class='totalPages'></span></span></div>"
                                )
                                await page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                                await page.emulate_media(media="print")
                                await page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
                                first_pass = await page.pdf(
                                    format="A4", print_background=True, prefer_css_page_size=True,
                                    display_header_footer=True, header_template=header_template, footer_template=footer_template,
                                    tagged=True, outline=True,
                                )
                                try:
                                    from pypdf import PdfReader
                                    reader = PdfReader(io.BytesIO(first_pass))
                                    from .report import chapter_page_numbers
                                    toc_ids = await page.eval_on_selector_all(
                                        "[data-toc-page]", "(entries) => entries.map(entry => entry.dataset.tocPage)"
                                    )
                                    page_numbers = chapter_page_numbers(
                                        (pdf_page.extract_text() for pdf_page in reader.pages), toc_ids
                                    )
                                    await page.evaluate("""(numbers) => {
                                      for (const entry of document.querySelectorAll('[data-toc-page]')) {
                                        entry.textContent = numbers[entry.dataset.tocPage] ?? '—';
                                      }
                                    }""", page_numbers)
                                    final_pdf = await page.pdf(
                                        format="A4", print_background=True, prefer_css_page_size=True,
                                        display_header_footer=True, header_template=header_template, footer_template=footer_template,
                                        tagged=True, outline=True,
                                    )
                                except ImportError:
                                    log.exception("pypdf is required to add page references to the report contents")
                                    raise RuntimeError("Install backend requirements to enable numbered report contents.")
                                pdf_path.write_bytes(final_pdf)
                                _prune_pdf_cache(export_dir, keep=REPORT_PDF_CACHE_SIZE)
                            finally:
                                await browser.close()
                    except Exception as exc:
                        pdf_path.unlink(missing_ok=True)
                        log.exception("Could not render report PDF for batch %s", body.batch_id)
                        if isinstance(exc, PlaywrightError) and "Executable doesn't exist" in str(exc):
                            err(503, "pdf_browser_unavailable",
                                "Chromium is not installed in the configured Playwright browser location. Install it with `.venv\\Scripts\\python.exe -m playwright install chromium` or set PLAYWRIGHT_BROWSERS_PATH to the installed browser directory, then restart the backend.")
                        err(502, "pdf_render_failed",
                            "PDF rendering failed. Use the report's browser print fallback or retry after checking the Chromium setup.")
        return FileResponse(pdf_path, filename=filename, media_type="application/pdf",
                            headers={"Cache-Control": "private, max-age=0"})

    @app.post("/api/water/analyses", status_code=202)
    def create_water_analysis(body: AnalysisIn):
        return submit_analysis(body, "water")

    @app.get("/api/groundwater/refresh/{run_id}/progress")
    def groundwater_refresh_progress(run_id: str):
        if not run_logger.exists(run_id):
            err(404, "not_found", "No such run performance report")
        with groundwater_progress_lock:
            return groundwater_progress.get(run_id)

    @app.post("/api/groundwater/refresh")
    def refresh_groundwater(body: GroundwaterIn):
        if body.start_year > body.end_year:
            err(422, "invalid_request", "The start year is after the end year")
        if body.run_id and not run_logger.exists(body.run_id):
            err(404, "not_found", "No such run performance report")
        def check_cancelled():
            if body.run_id and db.groundwater_cancelled(body.run_id):
                raise GroundwaterCancelled("Cancelled by the user.")
        def report_progress(done: int, total: int, pages: int):
            if body.run_id:
                with groundwater_progress_lock:
                    groundwater_progress[body.run_id] = {"done": done, "total": total, "pages": pages}
        timings = []
        try:
            with collect_timings(timings.append), timed_operation("Groundwater refresh", "API / Local"):
                check_cancelled()
                geometry, _, _ = normalize_aoi(body.geometry)
                if body.prepare_aoi_dem:
                    from .terrain import fetch_terrain_windows
                    fetch_terrain_windows(shape(geometry), grid, S.data_dir,
                                          progress=lambda *_: check_cancelled())
                check_cancelled()
                result = groundwater.refresh(geometry, body.start_year, body.end_year, check_cancelled,
                                             report_progress if body.run_id else None)
                result["elevation_sampling"] = groundwater.sample_dem(geometry, check_cancelled)
                check_cancelled()
                response = result | {"result": groundwater.result(geometry)}
        except GroundwaterCancelled:
            if body.run_id:
                run_logger.record_groundwater_refresh(body.run_id, timings[0], cancelled=True)
            err(409, "groundwater_cancelled", "Groundwater refresh was cancelled.")
        except Exception as exc:
            log.exception("Groundwater refresh failed")
            if body.run_id:
                run_logger.record_groundwater_refresh(body.run_id, timings[0], error=str(exc))
            err(502, "groundwater_unavailable", f"Groundwater data could not be refreshed: {exc}")
        finally:
            if body.run_id:
                with groundwater_progress_lock:
                    groundwater_progress.pop(body.run_id, None)
        if body.run_id:
            run_logger.record_groundwater_refresh(body.run_id, timings[0], result=result)
        return response

    @app.post("/api/analysis-batches/{batch_id}/cancel")
    def cancel_analysis_batch(batch_id: str):
        batch = db.analysis_batch(batch_id)
        if not batch:
            err(404, "not_found", "No such analysis batch.")
        if batch["run_id"]:
            db.cancel_groundwater(batch["run_id"])
        outcome = db.cancel_job(batch_id)
        if outcome == "cancelled" and batch["run_id"]:
            run_logger.finish_run(batch["run_id"], "Cancelled", "Cancelled by the user.")
        return {"status": outcome}

    @app.post("/api/groundwater/query")
    def query_groundwater(body: GroundwaterQueryIn):
        try:
            geometry, _, _ = normalize_aoi(body.geometry)
            return groundwater.result(geometry)
        except Exception as exc:
            err(422, "invalid_request", str(exc))

    @app.post("/api/area-profiles", status_code=202)
    def create_area_profile(body: AnalysisIn):
        need_store()
        try:
            aid, reused = svc.submit_area_profile(body.geometry, body.start_year, body.end_year)
        except AnalysisError as exc:
            err(422, "invalid_request", str(exc))
        return {"id": aid, "reused": reused}

    @app.post("/api/terrain/analyses", status_code=202)
    def create_terrain_analysis(body: GeomIn):
        need_store()
        try:
            aid, reused = svc.submit_terrain(body.geometry)
        except AnalysisError as exc:
            err(422, "invalid_request", str(exc))
        return {"id": aid, "reused": reused}

    @app.post("/api/water/cache")
    def water_cache_availability(body: AnalysisIn):
        need_store()
        if body.start_year < S.water.start_year or body.end_year > (today or dt.date.today()).year:
            err(422, "invalid_request", "Water cache request years are outside supported dates")
        if body.start_year > body.end_year:
            err(422, "invalid_request", "The start year is after the end year")
        from .spatial_cache import SpatialCacheError
        try:
            geometry, _, _ = normalize_aoi(body.geometry)
            prepare(S, grid, geometry)
            geometry = mapping(supported_aoi(S, grid, geometry))
            from .spatial_cache import labels_for_years
            from .dates import retry_no_imagery
            labels = labels_for_years(body.start_year, body.end_year, today)
            cells = svc.water_store.request_cells(geometry)
            cell_ids = sorted({grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
            products = db.cell_product_versions(
                S.grid.version, cell_ids, labels[0], labels[-1], svc.water_store.product_hash
            ) if labels else []
        except (AnalysisError, ValueError, SpatialCacheError) as exc:
            err(422, "invalid_request", str(exc))
        indexed = {(item["cell_id"], item["month"]): item for item in products}
        total = len(cell_ids) * len(labels)
        missing = []
        unavailable = []
        for cell_id in cell_ids:
            for month in labels:
                item = indexed.get((cell_id, month))
                complete = bool(
                    item
                    and int(item["covered_pixels"] or 0) >= int((S.grid.cell_size_m / S.grid.pixel_size) ** 2)
                    and (
                        item["status"] in ("valid", "partial", "all_invalid")
                        or (item["status"] == "no_imagery" and not retry_no_imagery(month, today))
                    )
                )
                if not complete:
                    missing.append({"cell_id": cell_id, "month": month})
                    if item and item["status"] == "no_imagery":
                        unavailable.append({"cell_id": cell_id, "month": month})
        return {
            "grid_version": S.grid.version,
            "source_collection": "GOOGLE/DYNAMICWORLD/V1",
            "source_processing_version": "dynamic_world_monthly_metrics_v1",
            "requested_months": labels,
            "requested_cells": len(cell_ids),
            "requested_cell_months": total,
            "complete_cell_months": total - len(missing),
            "missing_cell_months": missing,
            "unavailable_cell_months": unavailable,
        }

    @app.post("/api/jobs/cancel-all")
    def cancel_all_jobs():
        """Cancel queued work and request cancellation for running jobs."""
        counts = db.cancel_all_jobs()
        cancelled_batches = db.q(
            "SELECT b.run_id FROM analysis_batches b "
            "JOIN processing_jobs j ON j.id=b.id "
            "WHERE j.status='cancelled' AND b.run_id IS NOT NULL"
        )
        for batch in cancelled_batches:
            run_logger.finish_run(batch["run_id"], "Cancelled", "Cancelled by the user.")
        return counts

    def public(r):
        fields = ["id", "status", "stage", "error", "created", "finished", "product"]
        if r.get("product") != "terrain":
            fields.extend(("start_year", "end_year"))
        out = {k: r[k] for k in fields}
        out["progress"] = json.loads(r["progress"]) if r["progress"] else None
        out["export"] = {"status": r["export_status"], "progress": json.loads(r["export_progress"]) if r["export_progress"] else None, "error": r["export_error"]}
        if r.get("product") == "water" and r["export_status"] == "ready":
            from .water import water_export_path
            if not water_export_path(S, r).is_file():
                out["export"] = {"status": None, "progress": None, "error": None}
        out["aoi"] = json.loads(r["geometry"]); out["bbox"] = json.loads(r["bbox"]); return out

    @app.get("/api/analyses")
    def analyses(limit: int = 20): return [public(r) for r in db.q("SELECT * FROM analyses ORDER BY rowid DESC LIMIT ?", (min(limit, 100),))]

    @app.get("/api/analyses/{aid}")
    def analysis(aid: str):
        r = analysis_or_404(aid); out = public(r)
        f = S.analyses_dir / aid / "result.json"
        if r["status"] == "completed" and f.exists(): out["result"] = json.loads(f.read_text())
        return out

    @app.get("/api/area-profiles/{aid}")
    def area_profile_analysis(aid: str):
        row = analysis_or_404(aid)
        if row.get("product") != "area_profile":
            err(404, "not_found", "No such site profile")
        out = public(row)
        result_path = S.analyses_dir / aid / "result.json"
        if row["status"] == "completed" and result_path.exists():
            out["result"] = json.loads(result_path.read_text())
        return out

    @app.get("/api/area-profiles/{aid}/vector-profile/{dataset}")
    def area_profile_vector_profile(aid: str, dataset: str, view: str = "principal"):
        row = analysis_or_404(aid)
        if row.get("product") != "area_profile":
            err(404, "not_found", "No such site profile")
        if row["status"] != "completed":
            err(409, "not_ready", "The site profile results are not ready")
        if dataset not in ("soil", "aquifer"):
            err(422, "invalid_dataset", "The vector profile dataset must be soil or aquifer.")
        if dataset == "aquifer" and view not in ("principal", "major"):
            err(422, "invalid_view", "The aquifer view must be principal or major.")
        try:
            from shapely.geometry import shape
            from .soil_aquifer import vector_profile
            return vector_profile(shape(json.loads(row["geometry"])), dataset, view)
        except (AnalysisError, OSError, ValueError) as exc:
            err(500, "vector_profile_failed", str(exc))

    @app.get("/api/area-profiles/{aid}/preview")
    def area_profile_preview(
        aid: str, year: int = Query(ge=2017, le=2100),
        class_code: int | None = Query(default=None, ge=1, le=255),
    ):
        row = analysis_or_404(aid)
        if row.get("product") != "area_profile":
            err(404, "not_found", "No such site profile")
        result_path = S.analyses_dir / aid / "result.json"
        if row["status"] != "completed" or not result_path.exists():
            err(409, "not_ready", "The site profile results are not ready")
        result = json.loads(result_path.read_text())
        if class_code is not None and class_code not in (*range(1, 10), 255):
            err(422, "invalid_class", "The land-cover class code is invalid.")
        from .area_profile import SOURCE_COLLECTION
        if result.get("source", {}).get("collection") != SOURCE_COLLECTION:
            err(409, "source_changed", "This Site Profile uses an older land-cover source. Run the analysis again.")
        if year not in result.get("years", []):
            err(404, "year_not_found", f"No LULC data is available for {year} in this site profile.")
        from .area_profile import AreaProfileError, render_area_profile
        from .lulc_source import LULCProvider, LULCSourceError
        try:
            png, bounds, legend = render_area_profile(
                S, grid, db, svc.water_store, LULCProvider(settings=S), row, year, class_code,
                result.get("cache_keys", {}).get(str(year))
            )
        except (AreaProfileError, LULCSourceError, AnalysisError, OSError, ValueError) as exc:
            log.exception("Could not render area profile %s for %s", aid, year)
            err(500, "preview_failed", str(exc))
        return Response(png, media_type="image/png", headers={
            "X-Bounds": json.dumps(bounds),
            "X-Legend": json.dumps(legend),
            "Cache-Control": "private, max-age=120",
        })

    @app.get("/api/area-profiles/{aid}/class-at-point")
    def area_profile_class_at_point(
        aid: str, year: int = Query(ge=2017, le=2100),
        lon: float = Query(ge=-180, le=180), lat: float = Query(ge=-90, le=90),
    ):
        row = analysis_or_404(aid)
        if row.get("product") != "area_profile":
            err(404, "not_found", "No such site profile")
        result_path = S.analyses_dir / aid / "result.json"
        if row["status"] != "completed" or not result_path.exists():
            err(409, "not_ready", "The site profile results are not ready")
        result = json.loads(result_path.read_text())
        from .area_profile import SOURCE_COLLECTION
        if result.get("source", {}).get("collection") != SOURCE_COLLECTION:
            err(409, "source_changed", "This Site Profile uses an older land-cover source. Run the analysis again.")
        if year not in result.get("years", []):
            err(404, "year_not_found", f"No LULC data is available for {year} in this site profile.")
        from .area_profile import AreaProfileError, OutsideAreaError, class_at_point
        try:
            cache_key = result.get("cache_keys", {}).get(str(year))
            if not cache_key:
                err(409, "missing_cache_key", "The saved Site Profile cache metadata is incomplete.")
            response = class_at_point(S, grid, db, row, year, lon, lat, cache_key)
        except OutsideAreaError as exc:
            err(422, "outside_aoi", str(exc))
        except AreaProfileError as exc:
            err(422, "invalid_point", str(exc))
        return response

    @app.get("/api/terrain/analyses/{aid}")
    def terrain_analysis(aid: str):
        row = analysis_or_404(aid)
        if row.get("product") != "terrain":
            err(404, "not_found", "No such terrain analysis")
        out = public(row)
        result_path = S.analyses_dir / aid / "result.json"
        if row["status"] == "completed" and result_path.exists():
            out["result"] = json.loads(result_path.read_text())
        return out

    @app.get("/api/terrain/analyses/{aid}/layers")
    def terrain_layers(aid: str):
        row = analysis_or_404(aid)
        if row.get("product") != "terrain":
            err(404, "not_found", "No such terrain analysis")
        result_path = S.analyses_dir / aid / "result.json"
        if row["status"] != "completed" or not result_path.exists():
            err(409, "not_ready", "The terrain results are not ready")
        from .render import terrain_layer_catalog
        return terrain_layer_catalog()

    @app.get("/api/terrain/analyses/{aid}/preview")
    def terrain_preview(aid: str, layer: str):
        row = analysis_or_404(aid)
        if row.get("product") != "terrain":
            err(404, "not_found", "No such terrain analysis")
        result_path = S.analyses_dir / aid / "result.json"
        if row["status"] != "completed" or not result_path.exists():
            err(409, "not_ready", "The terrain results are not ready")
        result = json.loads(result_path.read_text())
        relative_path = result.get("rasters", {}).get("elevation_m" if layer == "hillshade" else layer)
        if not relative_path:
            err(404, "layer_not_found", f"Unknown terrain layer '{layer}'")
        try:
            from .render import terrain_layer_preview
            png, bounds, legend = terrain_layer_preview(
                S.analyses_dir / aid / relative_path,
                layer,
                json.loads(row["geometry"]),
            )
            if layer == "elevation_m":
                from .render import elevation_histogram_colors
                if legend is None:
                    raise ValueError("Elevation preview is missing its legend")
                legend["histogram_colors"] = elevation_histogram_colors(
                    (result.get("summary") or {}).get("elevation_histogram"), legend
                )
        except (OSError, ValueError) as exc:
            err(404, "layer_not_found", str(exc))
        return Response(
            png, media_type="image/png",
            headers={
                "X-Bounds": json.dumps(bounds),
                "X-Legend": json.dumps(legend),
                "Cache-Control": "private, max-age=120",
            },
        )

    @app.post("/api/terrain/analyses/{aid}/thresholds")
    def terrain_thresholds(aid: str, body: TerrainThresholdIn):
        row = analysis_or_404(aid)
        if row.get("product") != "terrain":
            err(404, "not_found", "No such terrain analysis")
        if row["status"] != "completed":
            err(409, "not_ready", "The terrain results are not ready")
        result_path = S.analyses_dir / aid / "result.json"
        if not result_path.exists():
            err(409, "not_ready", "The terrain results are not ready")
        from .terrain_processing import TerrainProcessingError
        try:
            from .terrain import update_terrain_thresholds
            summary = update_terrain_thresholds(
                S.analyses_dir / aid,
                shape(json.loads(row["geometry"])),
            )
        except (OSError, ValueError, KeyError, TerrainProcessingError) as exc:
            err(422, "invalid_threshold", str(exc))
        return {"summary": summary}

    @app.post("/api/terrain/analyses/{aid}/runoff", status_code=202)
    def start_runoff(aid: str, body: RunoffRequest):
        row = analysis_or_404(aid)
        if row.get("product") != "terrain":
            err(404, "not_found", "No such terrain analysis")
        output = S.analyses_dir / aid
        result_path = output / "result.json"
        if row["status"] != "completed" or not result_path.is_file():
            err(409, "not_ready", "The terrain results are not ready")
        try:
            job_id = svc.enqueue_terrain_runoff(aid)
        except (KeyError, OSError) as exc:
            raise HTTPException(409, {"code": "missing_flow_grid",
                                      "message": "Saved D8 grids are unavailable; rerun the terrain analysis"}) from exc
        return {"job_id": job_id}

    @app.get("/api/terrain/analyses/{aid}/runoff/{job_id}")
    def runoff_status(aid: str, job_id: str):
        row = analysis_or_404(aid)
        job = db.runoff_job(job_id)
        if row.get("product") != "terrain" or not job or job["analysis_id"] != aid:
            err(404, "not_found", "No such runoff job")
        response = {"status": job["status"], "error": job["last_error"]}
        if job["status"] == "completed":
            result_path = S.analyses_dir / aid / "runoff" / f"{job_id}.geojson"
            if not result_path.is_file():
                err(409, "missing_result", "Runoff result is missing; retry extraction")
            response["result"] = json.loads(result_path.read_text(encoding="utf-8"))
        return response

    def catchment_source(aid: str, job_id: str):
        row = analysis_or_404(aid)
        job = db.runoff_job(job_id)
        if row is None or row.get("product") != "terrain" or not job or job["analysis_id"] != aid:
            raise HTTPException(404, {"code": "not_found", "message": "No such runoff job"})
        if job["status"] != "completed":
            err(409, "not_ready", "The runoff result is not ready")
        output = S.analyses_dir / aid
        path = output / "runoff" / f"{job_id}.geojson"
        if not path.is_file():
            err(409, "missing_result", "Runoff result is missing; retry extraction")
        return row, output, path

    @app.post("/api/terrain/analyses/{aid}/runoff/{job_id}/catchment")
    def runoff_catchment(aid: str, job_id: str, body: CatchmentRequest):
        row, output, path = catchment_source(aid, job_id)
        try:
            from .catchment import cached_catchment
            return cached_catchment(output, path, body.feature_id, row["geometry"])
        except (OSError, ValueError, KeyError) as exc:
            log.warning("Catchment delineation failed for analysis %s corridor %s: %s", aid, body.feature_id, exc)
            err(422, "catchment_error", str(exc))

    @app.post("/api/terrain/analyses/{aid}/runoff/{job_id}/catchment/largest")
    def runoff_largest_catchment(aid: str, job_id: str):
        row, output, path = catchment_source(aid, job_id)
        try:
            from .catchment import cached_largest_catchment
            return cached_largest_catchment(output, path, row["geometry"])
        except (OSError, ValueError, KeyError) as exc:
            log.warning("Largest catchment delineation failed for analysis %s: %s", aid, exc)
            err(422, "catchment_error", str(exc))

    def ctx_of(r): return prepare(S, grid, json.loads(r["geometry"]))

    @app.get("/api/analyses/{aid}/layers")
    def layers(aid: str):
        need_store(); r = analysis_or_404(aid)
        if r.get("product") == "terrain":
            err(501, "not_implemented", "Terrain map previews are not available yet")
        result_path = S.analyses_dir / aid / "result.json"
        if not result_path.exists(): err(409, "not_ready", "The analysis results are not ready")
        result = json.loads(result_path.read_text())
        if r.get("product", "vegetation") == "water":
            from .water import water_layer_catalog
            return water_layer_catalog(result)
        return layer_catalog(S, result, today)

    @app.get("/api/analyses/{aid}/preview")
    def preview(aid: str, layer: str):
        need_store(); r = analysis_or_404(aid)
        if r.get("product") == "terrain":
            err(501, "not_implemented", "Terrain map previews are not available yet")
        result_path = S.analyses_dir / aid / "result.json"
        if not result_path.exists(): err(409, "not_ready", "The analysis results are not ready")
        statuses = {month["month"]: month["status"] for month in json.loads(result_path.read_text())["monthly"]}
        try:
            if r.get("product", "vegetation") == "water":
                from .water import water_layer_image
                png, b, lg = water_layer_image(S, svc.water_store, ctx_of(r), layer, statuses)
            else:
                png, b, lg = render_layer(S, store, ctx_of(r), layer, statuses, today)
        except (AnalysisError, KeyError, ValueError) as e: err(404, "layer_not_found", str(e))
        return Response(png, media_type="image/png", headers={"X-Bounds": json.dumps(b), "X-Legend": json.dumps(lg), "Cache-Control": "private, max-age=120"})

    @app.post("/api/analyses/{aid}/export", status_code=202)
    def start_export(aid: str):
        need_store(); analysis_or_404(aid)
        try: svc.export(aid)
        except AnalysisError as e: err(409, "not_ready", str(e))
        return {"started": True}

    @app.post("/api/downloads")
    def download_bundle(body: DownloadIn):
        from starlette.background import BackgroundTask
        from .downloads import DATASETS, DownloadNotReady, build_bundle
        selections = {}
        for dataset, formats in body.items.items():
            if dataset not in DATASETS:
                err(422, "invalid_dataset", f"Unknown dataset '{dataset}'")
            chosen = [item for item in dict.fromkeys(formats) if item in DATASETS[dataset]]
            if chosen:
                selections[dataset] = chosen
        if not selections:
            err(422, "nothing_selected", "Choose at least one dataset and format to download.")
        if "climatology" in selections and not (body.geometry and body.start_date and body.end_date):
            err(422, "invalid_request", "Climatology downloads need an area and date range.")
        if "groundwater" in selections and not body.geometry:
            err(422, "invalid_request", "Groundwater downloads need an area.")
        from .lulc_source import LULCProvider
        try:
            download_geometry = body.geometry
            if "groundwater" in selections and download_geometry is not None:
                download_geometry = normalize_aoi(download_geometry)[0]
            path = build_bundle(
                S, grid, db, svc, climatology, lambda: LULCProvider(settings=S), selections, body.analyses,
                {"geometry": download_geometry, "start_date": body.start_date, "end_date": body.end_date}, groundwater)
        except DownloadNotReady as exc:
            err(409, "not_ready", str(exc), dataset=exc.dataset)
        except (AnalysisError, ValueError) as exc:
            err(422, "download_failed", str(exc))
        except (OSError, sqlite3.Error) as exc:
            log.exception("Download bundle failed: %s", exc)
            err(500, "download_failed", "Could not build the download bundle.")
        return FileResponse(path, filename="terrapulse_download.zip", media_type="application/zip",
                            background=BackgroundTask(lambda: path.unlink(missing_ok=True)))

    @app.get("/api/analyses/{aid}/download/{what}")
    def download(aid: str, what: str):
        r = analysis_or_404(aid); d = S.analyses_dir / aid
        if what == "zip":
            if r.get("product") == "water":
                from .water import water_export_path
                path = water_export_path(S, r)
                zs = [path] if path.is_file() else []
            else:
                zs = sorted(d.glob("terrapulse_*.zip"))
            if r["export_status"] != "ready" or not zs: err(409, "not_ready", "The ZIP has not been prepared yet")
            return FileResponse(zs[-1], filename=zs[-1].name, media_type="application/zip")
        if what == "monthly.csv":
            if r.get("product") == "terrain":
                err(404, "unknown_download", what)
            f = d / "result.json"
            if not f.exists(): err(409, "not_ready", "No results yet")
            from .analysis import csv_text
            return Response(csv_text(json.loads(f.read_text())["monthly"]), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="terrapulse_{aid}_monthly.csv"'})
        err(404, "unknown_download", what)

    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if S.server.serve_frontend and (dist / "index.html").is_file():
        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            f = (dist / path).resolve()
            if path and dist.resolve() in f.parents and f.is_file(): return FileResponse(f)
            if path.startswith("api/"): raise HTTPException(404, {"code": "not_found", "message": "No such endpoint"})
            return FileResponse(dist / "index.html")
    return app

def app_factory(): return create_app()