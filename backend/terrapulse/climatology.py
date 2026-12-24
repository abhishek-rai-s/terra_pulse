"""Open-Meteo historical daily data, AOI grid sampling, and monthly climatology."""
from __future__ import annotations

import calendar
from contextlib import contextmanager
import json
import logging
import math
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from pyproj import Transformer
from shapely.geometry import Polygon, shape
from shapely.ops import transform as transform_geometry

from .climate_config import OpenMeteoConfig
from . import references
from .dbconn import connect, is_postgres

log = logging.getLogger(__name__)

_OPEN_METEO = references.entry("open_meteo")
SOURCE_NAME = _OPEN_METEO["name"]
SOURCE_URL = _OPEN_METEO["url"]
ATTRIBUTION = _OPEN_METEO["attribution"]
ATTRIBUTION_URL = _OPEN_METEO["attribution_url"]
MODEL_RESOLUTION_DEGREES = 0.25
MODEL_RESOLUTION_KM = 25
MODEL_VERSION = "ERA5 reanalysis"
MODEL_SPECS = {"era5": (0.25, 25, "ERA5 reanalysis"), "era5_land": (0.1, 11, "ERA5-Land reanalysis")}
DAILY_VARIABLES = (
    "precipitation_sum", "temperature_2m_mean", "temperature_2m_max", "temperature_2m_min",
)
SOIL_MOISTURE_VARIABLES = (
    "soil_moisture_0_to_7cm_mean",
    "soil_moisture_7_to_28cm_mean",
    "soil_moisture_28_to_100cm_mean",
    "soil_moisture_0_to_100cm_mean",
)
DAILY_FIELDS = {
    "precipitation_sum": "precipitation_mm",
    "temperature_2m_mean": "temperature_mean_c",
    "temperature_2m_max": "temperature_max_c",
    "temperature_2m_min": "temperature_min_c",
    "soil_moisture_0_to_7cm_mean": "soil_moisture_0_7cm",
    "soil_moisture_7_to_28cm_mean": "soil_moisture_7_28cm",
    "soil_moisture_28_to_100cm_mean": "soil_moisture_28_100cm",
    "soil_moisture_0_to_100cm_mean": "soil_moisture_0_100cm",
}
SOIL_MONTHLY_FIELDS = {
    variable: (field, f"{field}_days")
    for variable, field in DAILY_FIELDS.items()
    if variable in SOIL_MOISTURE_VARIABLES
}
_AREA_TRANSFORM = Transformer.from_crs("EPSG:4326", "EPSG:6933", always_xy=True).transform


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_float(value):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else None
    except (TypeError, ValueError):
        return None


def _variable_unit(variable: str) -> str:
    if variable == "precipitation_sum":
        return "mm/day"
    if variable.startswith("soil_moisture_"):
        return "m³/m³"
    return "°C"


def _month_periods(start: date, end: date):
    cursor = date(start.year, start.month, 1)
    while cursor <= end:
        yield cursor.strftime("%Y-%m")
        cursor = date(cursor.year + (cursor.month == 12), 1 if cursor.month == 12 else cursor.month + 1, 1)


def _shift_month(day: date, months: int) -> date:
    """First day of the month ``months`` after (or, if negative, before) ``day``'s month."""
    index = day.year * 12 + day.month - 1 + months
    return date(index // 12, index % 12 + 1, 1)

def _month_bounds(period: str) -> tuple[date, date]:
    year, month = map(int, period.split("-"))
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _missing_spans(start: date, end: date, cached: set[str]):
    cursor, span_start = start, None
    while cursor <= end:
        key = cursor.isoformat()
        if key not in cached and span_start is None:
            span_start = cursor
        if key in cached and span_start is not None:
            yield span_start, cursor - timedelta(days=1)
            span_start = None
        cursor += timedelta(days=1)
    if span_start is not None:
        yield span_start, end


class OpenMeteoService:
    def __init__(self, db_path: Path, data_dir: Path, bounds: tuple[float, float, float, float], config: OpenMeteoConfig, max_aoi_km2: float = 3000, *, model: str | None = None, variables: tuple[str, ...] | None = None, grid_spacing_degrees: float | None = None):
        self.db_path = db_path if is_postgres(db_path) else Path(db_path)   # SQLite file or PostgreSQL URL
        self.data_dir = Path(data_dir)
        self.bounds = tuple(float(value) for value in bounds)
        self.config = config
        self.max_aoi_km2 = float(max_aoi_km2)
        self.model = model or config.precipitation_model
        if self.model not in MODEL_SPECS:
            raise ValueError(f"Unsupported Open-Meteo historical model: {self.model}")
        self.variables = variables or DAILY_VARIABLES
        self.grid_spacing_degrees = grid_spacing_degrees or (config.temperature_grid_spacing_degrees if self.model == "era5_land" else config.precipitation_grid_spacing_degrees)
        self.resolution_degrees, self.resolution_km, self.model_version = MODEL_SPECS[self.model]
        self.processing_version = f"{self.model_version}:monthly-v2"
        self._pruned_on: date | None = None
        self._initialize()

    @contextmanager
    def _connect(self):
        with connect(self.db_path) as db:
            if db.sqlite:
                db.execute("PRAGMA busy_timeout=30000")
            yield db

    def _initialize(self):
        with self._connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS openmeteo_points (
                    cell_id TEXT PRIMARY KEY, latitude REAL NOT NULL, longitude REAL NOT NULL,
                    returned_latitude REAL, returned_longitude REAL, elevation_m REAL,
                    timezone TEXT, model TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS openmeteo_daily (
                    cell_id TEXT NOT NULL, observed_on TEXT NOT NULL,
                    precipitation_mm REAL, temperature_mean_c REAL,
                    temperature_max_c REAL, temperature_min_c REAL,
                    soil_moisture_0_7cm REAL, soil_moisture_7_28cm REAL,
                    soil_moisture_28_100cm REAL, soil_moisture_0_100cm REAL,
                    soil_moisture_fetched INTEGER NOT NULL DEFAULT 0,
                    quality_status TEXT NOT NULL DEFAULT 'valid',
                    PRIMARY KEY(cell_id, observed_on),
                    FOREIGN KEY(cell_id) REFERENCES openmeteo_points(cell_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS openmeteo_daily_cell_date
                    ON openmeteo_daily(cell_id, observed_on);
                CREATE INDEX IF NOT EXISTS openmeteo_daily_date
                    ON openmeteo_daily(observed_on);
                CREATE TABLE IF NOT EXISTS openmeteo_monthly (
                    cell_id TEXT NOT NULL, month TEXT NOT NULL,
                    precipitation_mm REAL, temperature_mean_c REAL,
                    temperature_max_c REAL, temperature_min_c REAL,
                    precipitation_days INTEGER NOT NULL, temperature_days INTEGER NOT NULL,
                    soil_moisture_0_7cm REAL, soil_moisture_0_7cm_days INTEGER NOT NULL DEFAULT 0,
                    soil_moisture_7_28cm REAL, soil_moisture_7_28cm_days INTEGER NOT NULL DEFAULT 0,
                    soil_moisture_28_100cm REAL, soil_moisture_28_100cm_days INTEGER NOT NULL DEFAULT 0,
                    soil_moisture_0_100cm REAL, soil_moisture_0_100cm_days INTEGER NOT NULL DEFAULT 0,
                    soil_moisture_processed INTEGER NOT NULL DEFAULT 0,
                    valid_days INTEGER NOT NULL, processing_version TEXT NOT NULL,
                    PRIMARY KEY(cell_id, month),
                    FOREIGN KEY(cell_id) REFERENCES openmeteo_points(cell_id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS openmeteo_monthly_month
                    ON openmeteo_monthly(month, cell_id);
                CREATE TABLE IF NOT EXISTS openmeteo_metadata (
                    dataset_id TEXT PRIMARY KEY, dataset_name TEXT NOT NULL,
                    dataset_version TEXT NOT NULL, source TEXT NOT NULL,
                    retrieved_at TEXT NOT NULL, coverage_start TEXT NOT NULL,
                    coverage_end TEXT NOT NULL, variables_json TEXT NOT NULL,
                    units_json TEXT NOT NULL, spatial_resolution_degrees REAL NOT NULL,
                    crs TEXT NOT NULL, timezone TEXT NOT NULL
                );
            """)
            migrations = {
                "openmeteo_daily": {
                    "soil_moisture_0_7cm": "REAL",
                    "soil_moisture_7_28cm": "REAL",
                    "soil_moisture_28_100cm": "REAL",
                    "soil_moisture_0_100cm": "REAL",
                    "soil_moisture_fetched": "INTEGER NOT NULL DEFAULT 0",
                },
                "openmeteo_monthly": {
                    "soil_moisture_0_7cm": "REAL",
                    "soil_moisture_0_7cm_days": "INTEGER NOT NULL DEFAULT 0",
                    "soil_moisture_7_28cm": "REAL",
                    "soil_moisture_7_28cm_days": "INTEGER NOT NULL DEFAULT 0",
                    "soil_moisture_28_100cm": "REAL",
                    "soil_moisture_28_100cm_days": "INTEGER NOT NULL DEFAULT 0",
                    "soil_moisture_0_100cm": "REAL",
                    "soil_moisture_0_100cm_days": "INTEGER NOT NULL DEFAULT 0",
                    "soil_moisture_processed": "INTEGER NOT NULL DEFAULT 0",
                },
            }
            for table, columns in migrations.items():
                existing = db.table_columns(table)
                for column, declaration in columns.items():
                    if column not in existing:
                        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {declaration}")

    @staticmethod
    def _latest_date(today: date | None = None) -> date:
        # ERA5 is generally published with about a five-day delay; keep a small
        # additional buffer instead of treating recent, not-yet-archived dates as zero.
        return (today or date.today()) - timedelta(days=6)

    def status(self) -> dict:
        available = self._latest_date()
        with self._connect() as db:
            row = db.execute("SELECT MAX(observed_on) AS latest,COUNT(DISTINCT cell_id) AS points,COUNT(*) AS days FROM openmeteo_daily").fetchone()
        return {
            "source": SOURCE_NAME,
            "dataset": self.model,
            "dataset_version": self.model_version,
            "api_base_url": self.config.api_base_url,
            "available_through": available.isoformat(),
            "latest_data": row["latest"],
            "cached_grid_cells": row["points"],
            "cached_daily_records": row["days"],
            "variables": [{"name": variable, "unit": _variable_unit(variable)} for variable in self.variables],
            "resolution_km": self.resolution_km,
            "crs": "EPSG:4326",
            "commercial_endpoint_configured": bool(self.config.api_key),
        }

    def _cells_for_aoi(self, geom) -> list[dict]:
        min_lon, min_lat, max_lon, max_lat = geom.bounds
        step = self.grid_spacing_degrees
        lon = math.floor(min_lon / step) * step
        lat_start = math.floor(min_lat / step) * step
        lat_end = math.ceil(max_lat / step) * step
        projected_aoi = transform_geometry(_AREA_TRANSFORM, geom)
        cells = []
        while lon <= max_lon + step:
            lat = lat_start
            while lat <= lat_end + step:
                cell_lon, cell_lat = round(lon, 6), round(lat, 6)
                cell = Polygon([(cell_lon-step/2, cell_lat-step/2),
                                (cell_lon+step/2, cell_lat-step/2),
                                (cell_lon+step/2, cell_lat+step/2),
                                (cell_lon-step/2, cell_lat+step/2)])
                area = transform_geometry(_AREA_TRANSFORM, cell).intersection(projected_aoi).area
                if area > 0:
                    cells.append({"cell_id": f"{self.model}:{cell_lat:.4f}:{cell_lon:.4f}",
                                  "latitude": cell_lat, "longitude": cell_lon,
                                  "weight_m2": area, "geometry": cell.intersection(geom).__geo_interface__})
                lat += step
            lon += step
        if not cells:
            representative = geom.representative_point()
            cell_lat = round(representative.y / step) * step
            cell_lon = round(representative.x / step) * step
            cells.append({"cell_id": f"{self.model}:{cell_lat:.4f}:{cell_lon:.4f}", "latitude": cell_lat,
                          "longitude": cell_lon, "weight_m2": projected_aoi.area,
                          "geometry": representative.__geo_interface__})
        return cells

    def _request(self, cells: list[dict], start: date, end: date) -> list[dict]:
        params = {
            "latitude": ",".join(f"{cell['latitude']:.4f}" for cell in cells),
            "longitude": ",".join(f"{cell['longitude']:.4f}" for cell in cells),
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            "daily": ",".join(self.variables), "timezone": self.config.timezone,
            "temperature_unit": "celsius", "precipitation_unit": "mm",
            "timeformat": "iso8601", "cell_selection": "nearest", "models": self.model,
        }
        if self.config.api_key:
            params["apikey"] = self.config.api_key
        base = urlsplit(self.config.api_base_url)
        query = urlencode(params)
        url = urlunsplit((base.scheme, base.netloc, base.path, query, ""))
        last_error = None
        for attempt in range(3):
            try:
                request = Request(url, headers={"Accept": "application/json", "User-Agent": "TerraPulse/0.1"})
                with urlopen(request, timeout=self.config.timeout_seconds) as response:
                    payload = json.loads(response.read())
                responses = payload if isinstance(payload, list) else [payload]
                if len(responses) != len(cells):
                    raise ValueError("Open-Meteo returned a different number of locations than requested")
                return responses
            except HTTPError as exc:
                last_error = f"Open-Meteo returned HTTP {exc.code}. Check API configuration, access plan, and request limits."
                if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                    break
            except (URLError, TimeoutError, json.JSONDecodeError, ValueError) as exc:
                last_error = f"Open-Meteo request failed ({type(exc).__name__}). Check network access and API configuration."
                if attempt == 2:
                    break
            time.sleep(2 ** attempt)
        raise RuntimeError(last_error or "Open-Meteo request failed")

    def _retention_cutoff(self) -> date | None:
        """Daily rows before this day may be pruned (None: daily rows are kept forever)."""
        months = self.config.daily_retention_months
        return _shift_month(self._latest_date(), -(months - 1)) if months else None

    def _download_missing(self, cells: list[dict], start: date, end: date, daily_months: frozenset[str] = frozenset()):
        """Fetch the days in [start, end] that are not cached. With daily retention, a month older than the
        retention window that already has its monthly summary counts as cached (its days were pruned on purpose),
        unless it is in ``daily_months``: a part-month of the request, which is computed from days."""
        requests_soil = any(variable in SOIL_MOISTURE_VARIABLES for variable in self.variables)
        daily_fields = [DAILY_FIELDS[variable] for variable in self.variables]
        cutoff = self._retention_cutoff()
        summarized: set[tuple[str, str]] = set()
        if cutoff is not None and start < cutoff:
            marks = ",".join("?" for _ in cells)
            with self._connect() as db:
                summarized = {(row["cell_id"], row["month"]) for row in db.execute(
                    f"SELECT cell_id,month FROM openmeteo_monthly WHERE cell_id IN ({marks}) AND month BETWEEN ? AND ? "
                    "AND month < ? AND processing_version=? AND soil_moisture_processed=1",
                    (*[cell["cell_id"] for cell in cells], start.strftime("%Y-%m"), end.strftime("%Y-%m"),
                     cutoff.strftime("%Y-%m"), self.processing_version))
                    if row["month"] not in daily_months}
        for year in range(start.year, end.year + 1):
            year_start, year_end = max(start, date(year, 1, 1)), min(end, date(year, 12, 31))
            missing_by_span: dict[tuple[date, date], list[dict]] = {}
            with self._connect() as db:
                for cell in cells:
                    rows = db.execute(
                        "SELECT observed_on,soil_moisture_fetched FROM openmeteo_daily "
                        "WHERE cell_id=? AND observed_on BETWEEN ? AND ?",
                        (cell["cell_id"], year_start.isoformat(), year_end.isoformat()))
                    cached = {row["observed_on"] for row in rows
                              if not requests_soil or row["soil_moisture_fetched"]}
                    for period in _month_periods(year_start, year_end):
                        if (cell["cell_id"], period) in summarized:
                            first, last = _month_bounds(period)
                            cached.update((first + timedelta(days=offset)).isoformat()
                                          for offset in range((last - first).days + 1))
                    for span_start, span_end in _missing_spans(year_start, year_end, cached):
                        missing_by_span.setdefault((span_start, span_end), []).append(cell)
            for (span_start, span_end), missing_cells in sorted(missing_by_span.items()):
                for offset in range(0, len(missing_cells), self.config.max_locations_per_request):
                    batch = missing_cells[offset:offset + self.config.max_locations_per_request]
                    responses = self._request(batch, span_start, span_end)
                    with self._connect() as db:
                        all_dates = []
                        for cell, response in zip(batch, responses):
                            daily = response.get("daily")
                            if not isinstance(daily, dict) or not isinstance(daily.get("time"), list):
                                raise RuntimeError("Open-Meteo response did not include daily weather data")
                            dates = daily["time"]
                            arrays: dict[str, list] = {}
                            for variable in self.variables:
                                values = daily.get(variable)
                                if not isinstance(values, list) or len(values) != len(dates):
                                    raise RuntimeError("Open-Meteo response was missing one or more requested daily variables")
                                arrays[variable] = values
                            db.execute("INSERT INTO openmeteo_points VALUES(?,?,?,?,?,?,?,?,?) "
                                       "ON CONFLICT(cell_id) DO UPDATE SET returned_latitude=excluded.returned_latitude,"
                                       "returned_longitude=excluded.returned_longitude,elevation_m=excluded.elevation_m,"
                                       "timezone=excluded.timezone,model=excluded.model,updated_at=excluded.updated_at",
                                       (cell["cell_id"], cell["latitude"], cell["longitude"],
                                        _safe_float(response.get("latitude")), _safe_float(response.get("longitude")),
                                        _safe_float(response.get("elevation")), response.get("timezone"),
                                         self.model, _now()))
                            rows = []
                            touched_months = set()
                            for index, observed_on in enumerate(dates):
                                try:
                                    observed_date = date.fromisoformat(observed_on)
                                except (TypeError, ValueError):
                                    continue
                                all_dates.append(observed_on)
                                touched_months.add(observed_date.strftime("%Y-%m"))
                                values = [_safe_float(arrays[variable][index]) for variable in self.variables]
                                quality = "valid" if any(value is not None for value in values) else "missing"
                                rows.append((cell["cell_id"], observed_on, *values,
                                             *([1] if requests_soil else []), quality))
                            columns = ["cell_id", "observed_on", *daily_fields]
                            if requests_soil:
                                columns.append("soil_moisture_fetched")
                            columns.append("quality_status")
                            updates = [f"{field}=excluded.{field}" for field in daily_fields]
                            if requests_soil:
                                updates.append("soil_moisture_fetched=1")
                            updates.append("quality_status=excluded.quality_status")
                            placeholders = ",".join("?" for _ in columns)
                            db.executemany(
                                f"INSERT INTO openmeteo_daily ({','.join(columns)}) VALUES({placeholders}) "
                                f"ON CONFLICT(cell_id,observed_on) DO UPDATE SET {','.join(updates)}",
                                rows)
                            db.executemany("DELETE FROM openmeteo_monthly WHERE cell_id=? AND month=?",
                                           [(cell["cell_id"], month) for month in touched_months])
                        if all_dates:
                            db.execute("INSERT INTO openmeteo_metadata VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                                       "ON CONFLICT(dataset_id) DO UPDATE SET dataset_version=excluded.dataset_version,"
                                       "retrieved_at=excluded.retrieved_at,coverage_start=CASE WHEN excluded.coverage_start<openmeteo_metadata.coverage_start THEN excluded.coverage_start ELSE openmeteo_metadata.coverage_start END,"
                                       "coverage_end=CASE WHEN excluded.coverage_end>openmeteo_metadata.coverage_end THEN excluded.coverage_end ELSE openmeteo_metadata.coverage_end END,"
                                       "variables_json=excluded.variables_json,units_json=excluded.units_json",
                                       (self.model, self.model_version, self.model_version, "Open-Meteo Historical Weather API",
                                        _now(), min(all_dates), max(all_dates), json.dumps(list(self.variables)),
                                        json.dumps({variable: _variable_unit(variable) for variable in self.variables}),
                                        self.resolution_degrees, "EPSG:4326", self.config.timezone))

    def _ensure_monthly_cache(self, cells: list[dict], start: date, end: date):
        cell_ids = [cell["cell_id"] for cell in cells]
        months = list(_month_periods(start, end))
        if not cell_ids or not months:
            return
        placeholders = ",".join("?" for _ in cell_ids)
        with self._connect() as db:
            cached = {(row["cell_id"], row["month"]) for row in db.execute(
                f"SELECT cell_id,month FROM openmeteo_monthly WHERE cell_id IN ({placeholders}) "
                "AND month BETWEEN ? AND ? AND processing_version=? AND soil_moisture_processed=1",
                (*cell_ids, months[0], months[-1], self.processing_version))}
            missing = {(cell_id, month) for cell_id in cell_ids for month in months if (cell_id, month) not in cached}
            if not missing:
                return
            daily_rows = db.execute(
                f"SELECT cell_id,observed_on,precipitation_mm,temperature_mean_c,temperature_max_c,temperature_min_c,"
                "soil_moisture_0_7cm,soil_moisture_7_28cm,soil_moisture_28_100cm,soil_moisture_0_100cm "
                f"FROM openmeteo_daily WHERE cell_id IN ({placeholders}) AND observed_on BETWEEN ? AND ? "
                "ORDER BY cell_id,observed_on", (*cell_ids, start.isoformat(), end.isoformat())).fetchall()
            aggregates: dict[tuple[str, str], dict] = {}
            soil_fields = [field for field, _ in SOIL_MONTHLY_FIELDS.values()]
            for row in daily_rows:
                month = row["observed_on"][:7]
                key = (row["cell_id"], month)
                if key not in missing:
                    continue
                bucket = aggregates.setdefault(key, {
                    "rain": [], "mean": [], "max": [], "min": [],
                    "soil": {field: [] for field in soil_fields}, "days": set(),
                })
                has_value = False
                for name, field in (("rain", "precipitation_mm"), ("mean", "temperature_mean_c"),
                                    ("max", "temperature_max_c"), ("min", "temperature_min_c")):
                    if row[field] is not None:
                        bucket[name].append(row[field])
                        has_value = True
                for field in soil_fields:
                    if row[field] is not None:
                        bucket["soil"][field].append(row[field])
                        has_value = True
                if has_value:
                    bucket["days"].add(row["observed_on"])
            rows = []
            for cell_id, month in sorted(missing):
                bucket = aggregates.get((cell_id, month), {
                    "rain": [], "mean": [], "max": [], "min": [],
                    "soil": {field: [] for field in soil_fields}, "days": set(),
                })
                values = [cell_id, month,
                    sum(bucket["rain"]) if bucket["rain"] else None,
                    sum(bucket["mean"]) / len(bucket["mean"]) if bucket["mean"] else None,
                    sum(bucket["max"]) / len(bucket["max"]) if bucket["max"] else None,
                    sum(bucket["min"]) / len(bucket["min"]) if bucket["min"] else None,
                    len(bucket["rain"]), len(bucket["mean"])]
                for field, count_field in SOIL_MONTHLY_FIELDS.values():
                    samples = bucket["soil"][field]
                    values.extend((sum(samples) / len(samples) if samples else None, len(samples)))
                values.extend((1, len(bucket["days"]), self.processing_version))
                rows.append(tuple(values))
            columns = [
                "cell_id", "month", "precipitation_mm", "temperature_mean_c",
                "temperature_max_c", "temperature_min_c", "precipitation_days",
                "temperature_days",
            ]
            for field, count_field in SOIL_MONTHLY_FIELDS.values():
                columns.extend((field, count_field))
            columns.extend(("soil_moisture_processed", "valid_days", "processing_version"))
            placeholders = ",".join("?" for _ in columns)
            updates = ",".join(f"{column}=excluded.{column}" for column in columns[2:])
            db.executemany(
                f"INSERT INTO openmeteo_monthly ({','.join(columns)}) VALUES({placeholders}) "
                f"ON CONFLICT(cell_id,month) DO UPDATE SET {updates}",
                rows)

    def _prune_daily(self):
        """Delete this dataset's daily rows older than the retention window whose month is already summarised
        (at most once a day per process). Monthly summaries are never deleted."""
        cutoff = self._retention_cutoff()
        today = date.today()
        if cutoff is None or self._pruned_on == today:
            return
        with self._connect() as db:
            deleted = db.execute(
                "DELETE FROM openmeteo_daily WHERE observed_on < ? AND EXISTS (SELECT 1 FROM openmeteo_monthly m "
                "WHERE m.cell_id=openmeteo_daily.cell_id AND m.month=substr(openmeteo_daily.observed_on,1,7) "
                "AND m.processing_version=? AND m.soil_moisture_processed=1)",
                (cutoff.isoformat(), self.processing_version)).rowcount
        self._pruned_on = today
        if deleted:
            log.info("Open-Meteo %s: pruned %d daily rows before %s (monthly summaries kept)", self.model, deleted, cutoff)

    def query(self, geometry: dict, start_date: str, end_date: str, selected_month: str | None = None) -> dict:
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except (TypeError, ValueError) as exc:
            raise ValueError("Dates must use YYYY-MM-DD format") from exc
        if end < start:
            raise ValueError("End date must be on or after start date")
        if selected_month is not None:
            try:
                month_start = date.fromisoformat(f"{selected_month}-01")
            except (TypeError, ValueError) as exc:
                raise ValueError("Selected month must use YYYY-MM format") from exc
            if not (start <= month_start <= end):
                raise ValueError("Selected month must fall within the requested year range")
        geom = shape(geometry)
        if geom.is_empty or not geom.is_valid or geom.geom_type not in ("Polygon", "MultiPolygon"):
            raise ValueError("AOI must be a valid, non-empty polygon or multipolygon")
        bounds = geom.bounds
        if len(bounds) != 4 or not all(math.isfinite(value) for value in bounds):
            raise ValueError("AOI coordinates must be finite longitude/latitude values")
        if bounds[0] < -180 or bounds[2] > 180 or bounds[1] < -90 or bounds[3] > 90:
            raise ValueError("AOI coordinates must use longitude/latitude within EPSG:4326 bounds")
        area_km2 = transform_geometry(_AREA_TRANSFORM, geom).area / 1_000_000
        if area_km2 <= 0:
            raise ValueError("AOI must have a positive area")
        if area_km2 > self.max_aoi_km2:
            raise ValueError(f"AOI area {area_km2:.1f} km² exceeds the configured {self.max_aoi_km2:g} km² limit")
        cells = self._cells_for_aoi(geom)
        available_through = self._latest_date()
        effective_end = min(end, available_through)
        if start <= effective_end:
            cache_start = date(start.year, start.month, 1)
            cache_end = min(_month_bounds(end.strftime("%Y-%m"))[1], available_through)
            # Part-months at either end of the request are computed from days, so they need their days even when
            # older than the daily retention window.
            daily_months = frozenset(period for period in _month_periods(start, effective_end)
                                     if max(_month_bounds(period)[0], start) != _month_bounds(period)[0]
                                     or min(_month_bounds(period)[1], end, effective_end) != _month_bounds(period)[1])
            self._download_missing(cells, cache_start, cache_end, daily_months)
            self._ensure_monthly_cache(cells, cache_start, cache_end)
        monthly_by_cell: dict[str, dict[str, dict]] = {cell["cell_id"]: {} for cell in cells}
        if start <= effective_end:
            placeholders = ",".join("?" for _ in cells)
            with self._connect() as db:
                monthly_rows = db.execute(
                    f"SELECT cell_id,month,precipitation_mm,temperature_mean_c,temperature_max_c,temperature_min_c,"
                    f"precipitation_days,temperature_days,valid_days,"
                    f"soil_moisture_0_7cm,soil_moisture_0_7cm_days,"
                    f"soil_moisture_7_28cm,soil_moisture_7_28cm_days,"
                    f"soil_moisture_28_100cm,soil_moisture_28_100cm_days,"
                    f"soil_moisture_0_100cm,soil_moisture_0_100cm_days "
                    f"FROM openmeteo_monthly "
                    f"WHERE cell_id IN ({placeholders}) AND month BETWEEN ? AND ? AND processing_version=? "
                    "AND soil_moisture_processed=1",
                    (*[cell["cell_id"] for cell in cells], start.strftime("%Y-%m"), effective_end.strftime("%Y-%m"), self.processing_version)).fetchall()
            for row in monthly_rows:
                monthly_by_cell[row["cell_id"]][row["month"]] = {
                    "rain": [row["precipitation_mm"]] if row["precipitation_mm"] is not None else [],
                    "mean": [row["temperature_mean_c"]] if row["temperature_mean_c"] is not None else [],
                    "max": [row["temperature_max_c"]] if row["temperature_max_c"] is not None else [],
                    "min": [row["temperature_min_c"]] if row["temperature_min_c"] is not None else [],
                    "rain_days": row["precipitation_days"], "temp_days": row["temperature_days"],
                    "valid_days": row["valid_days"],
                    "soil": {
                        field: [row[field]] if row[field] is not None else []
                        for field, _ in SOIL_MONTHLY_FIELDS.values()
                    },
                    "soil_days": {
                        field: row[count_field]
                        for field, count_field in SOIL_MONTHLY_FIELDS.values()
                    },
                }
            partial_periods = []
            for period in _month_periods(start, effective_end):
                month_start, month_end = _month_bounds(period)
                requested_start, requested_end = max(month_start, start), min(month_end, end, effective_end)
                if requested_start <= requested_end and (requested_start != month_start or requested_end != month_end):
                    partial_periods.append((period, requested_start, requested_end))
            for period, requested_start, requested_end in partial_periods:
                with self._connect() as db:
                    daily_rows = db.execute(
                        f"SELECT cell_id,observed_on,precipitation_mm,temperature_mean_c,temperature_max_c,temperature_min_c,"
                        "soil_moisture_0_7cm,soil_moisture_7_28cm,soil_moisture_28_100cm,soil_moisture_0_100cm "
                        f"FROM openmeteo_daily WHERE cell_id IN ({placeholders}) AND observed_on BETWEEN ? AND ? "
                        "ORDER BY cell_id,observed_on",
                        (*[cell["cell_id"] for cell in cells], requested_start.isoformat(), requested_end.isoformat())).fetchall()
                buckets: dict[str, dict] = {}
                soil_fields = [field for field, _ in SOIL_MONTHLY_FIELDS.values()]
                for row in daily_rows:
                    bucket = buckets.setdefault(row["cell_id"], {
                        "rain": [], "mean": [], "max": [], "min": [],
                        "soil": {field: [] for field in soil_fields}, "days": set(),
                    })
                    has_value = False
                    for name, field in (("rain", "precipitation_mm"), ("mean", "temperature_mean_c"),
                                        ("max", "temperature_max_c"), ("min", "temperature_min_c")):
                        if row[field] is not None:
                            bucket[name].append(row[field])
                            has_value = True
                    for field in soil_fields:
                        if row[field] is not None:
                            bucket["soil"][field].append(row[field])
                            has_value = True
                    if has_value:
                        bucket["days"].add(row["observed_on"])
                for cell in cells:
                    bucket = buckets.get(cell["cell_id"], {
                        "rain": [], "mean": [], "max": [], "min": [],
                        "soil": {field: [] for field in soil_fields}, "days": set(),
                    })
                    monthly_by_cell[cell["cell_id"]][period] = {
                        "rain": [sum(bucket["rain"])] if bucket["rain"] else [],
                        "mean": [sum(bucket["mean"]) / len(bucket["mean"])] if bucket["mean"] else [],
                        "max": [sum(bucket["max"]) / len(bucket["max"])] if bucket["max"] else [],
                        "min": [sum(bucket["min"]) / len(bucket["min"])] if bucket["min"] else [],
                        "rain_days": len(bucket["rain"]), "temp_days": len(bucket["mean"]),
                        "valid_days": len(bucket["days"]),
                        "soil": {field: [sum(values) / len(values)] if values else []
                                 for field, values in bucket["soil"].items()},
                        "soil_days": {field: len(values) for field, values in bucket["soil"].items()},
                    }
        monthly = []
        for period in _month_periods(start, end):
            month_start, month_end = _month_bounds(period)
            requested_start = max(month_start, start)
            expected_end = min(month_end, end, effective_end)
            requested_days = max(0, (expected_end - requested_start).days + 1) if expected_end >= requested_start else 0
            month_days = calendar.monthrange(month_start.year, month_start.month)[1]
            cell_months = []
            total_area = sum(cell["weight_m2"] for cell in cells)
            rain_weight, temp_weight = 0.0, 0.0
            rain_total, temp_mean, temp_max, temp_min = 0.0, 0.0, 0.0, 0.0
            valid_rain_area_days, valid_temp_area_days = 0.0, 0.0
            soil_weighted_values = {field: 0.0 for field, _ in SOIL_MONTHLY_FIELDS.values()}
            soil_area_days = {field: 0.0 for field, _ in SOIL_MONTHLY_FIELDS.values()}
            soil_observations = {field: 0 for field, _ in SOIL_MONTHLY_FIELDS.values()}
            valid_cells = 0
            valid_days = 0
            for cell in cells:
                series = monthly_by_cell[cell["cell_id"]].get(period)
                if not series:
                    continue
                valid_days = max(valid_days, series["valid_days"])
                weight = cell["weight_m2"]
                if series["rain"]:
                    rain_total += sum(series["rain"]) * weight
                    rain_weight += weight
                    valid_rain_area_days += series["rain_days"] * weight
                if series["mean"]:
                    temp_mean += sum(series["mean"]) / len(series["mean"]) * weight
                    temp_weight += weight
                    temp_max += (sum(series["max"]) / len(series["max"]) if series["max"] else 0) * weight
                    temp_min += (sum(series["min"]) / len(series["min"]) if series["min"] else 0) * weight
                    valid_temp_area_days += series["temp_days"] * weight
                for field, _ in SOIL_MONTHLY_FIELDS.values():
                    if series["soil"][field]:
                        observations = series["soil_days"][field]
                        soil_weighted_values[field] += series["soil"][field][0] * observations * weight
                        soil_area_days[field] += observations * weight
                        soil_observations[field] += observations
                if series["rain"] or series["mean"]:
                    valid_cells += 1
                cell_months.append((cell, series))
            rain_days = max((series["rain_days"] for _, series in cell_months), default=0)
            temp_days = max((series["temp_days"] for _, series in cell_months), default=0)
            rain_coverage = min(100.0, valid_rain_area_days / max(total_area * max(requested_days, 1), 1) * 100)
            temp_coverage = min(100.0, valid_temp_area_days / max(total_area * max(requested_days, 1), 1) * 100)
            month_is_available = requested_days == month_days and expected_end == month_end
            requires_rain = "precipitation_sum" in self.variables
            requires_temperature = any(variable.startswith("temperature_2m_") for variable in self.variables)
            complete = month_is_available and (not requires_rain or rain_coverage >= 99.999) and (not requires_temperature or temp_coverage >= 99.999)
            soil_month = {}
            for variable, (field, _) in SOIL_MONTHLY_FIELDS.items():
                coverage = min(100.0, soil_area_days[field] / max(total_area * max(requested_days, 1), 1) * 100)
                response_field = DAILY_FIELDS[variable]
                soil_month[f"{response_field}_mean"] = (
                    round(soil_weighted_values[field] / soil_area_days[field], 5)
                    if soil_area_days[field] else None
                )
                soil_month[f"{response_field}_valid_area_days"] = round(soil_area_days[field], 2)
                soil_month[f"{response_field}_valid_observations"] = soil_observations[field]
                soil_month[f"{response_field}_coverage_pct"] = round(coverage, 2)
            monthly.append({
                "month": period,
                "precipitation_mm": round(rain_total / rain_weight, 2) if rain_weight else None,
                "temperature_c": round(temp_mean / temp_weight, 2) if temp_weight else None,
                "temperature_max_c": round(temp_max / temp_weight, 2) if temp_weight else None,
                "temperature_min_c": round(temp_min / temp_weight, 2) if temp_weight else None,
                "valid_days": valid_days, "days_in_month": month_days,
                "valid_precipitation_days": rain_days, "valid_temperature_days": temp_days,
                "precipitation_coverage_pct": round(rain_coverage, 2),
                "temperature_coverage_pct": round(temp_coverage, 2),
                "valid_cells": valid_cells, "intersecting_cells": len(cells),
                "is_partial": not complete,
                **soil_month,
            })
        valid_months = [item for item in monthly if not item["is_partial"]]
        annual_buckets: dict[str, list[dict]] = {}
        calendar_month_buckets: dict[int, list[float]] = {month: [] for month in range(1, 13)}
        temperature_calendar_buckets: dict[int, dict[str, list[float]]] = {
            month: {"mean": [], "max": [], "min": []} for month in range(1, 13)}
        for item in valid_months:
            annual_buckets.setdefault(item["month"][:4], []).append(item)
            month_num = int(item["month"][-2:])
            if item["precipitation_mm"] is not None:
                calendar_month_buckets[month_num].append(item["precipitation_mm"])
            for key, field in (("mean", "temperature_c"), ("max", "temperature_max_c"), ("min", "temperature_min_c")):
                if item[field] is not None:
                    temperature_calendar_buckets[month_num][key].append(item[field])
        annual = []
        for year, items in sorted(annual_buckets.items()):
            if len(items) != 12:
                continue
            annual.append({"year": int(year),
                           "precipitation_total_mm": round(sum(item["precipitation_mm"] for item in items if item["precipitation_mm"] is not None), 2)
                               if all(item["precipitation_mm"] is not None for item in items) else None,
                           "mean_2m_temperature_c": round(sum(item["temperature_c"] * item["days_in_month"] for item in items if item["temperature_c"] is not None) /
                               sum(item["days_in_month"] for item in items if item["temperature_c"] is not None), 2)
                               if all(item["temperature_c"] is not None for item in items) else None})
        monthly_climatology = []
        temperature_climatology = []
        names = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
        for month_num in range(1, 13):
            rains = calendar_month_buckets[month_num]
            if rains:
                monthly_climatology.append({"month": names[month_num-1], "month_number": month_num,
                    "rainfall_mm": round(sum(rains) / len(rains), 2), "min_mm": round(min(rains), 2),
                    "q1_mm": round(_quantile(rains, .25), 2), "median_mm": round(_quantile(rains, .5), 2),
                    "q3_mm": round(_quantile(rains, .75), 2), "max_mm": round(max(rains), 2),
                    "years": len(rains), "samples": len(rains), "observations": rains})
            temps = temperature_calendar_buckets[month_num]
            if temps["mean"]:
                temperature_climatology.append({"month": names[month_num-1], "month_number": month_num,
                    "temperature_c": round(sum(temps["mean"]) / len(temps["mean"]), 2),
                    "min_c": round(min(temps["mean"]), 2),
                    "q1_c": round(_quantile(temps["mean"], .25), 2),
                    "median_c": round(_quantile(temps["mean"], .5), 2),
                    "q3_c": round(_quantile(temps["mean"], .75), 2),
                    "max_c": round(max(temps["mean"]), 2),
                    "min_daily_c": round(sum(temps["min"]) / len(temps["min"]), 2) if temps["min"] else None,
                    "max_daily_c": round(sum(temps["max"]) / len(temps["max"]), 2) if temps["max"] else None,
                    "years": len(temps["mean"]), "observations": temps["mean"]})
        annual_precip = [item["precipitation_total_mm"] for item in annual if item["precipitation_total_mm"] is not None]
        annual_temp = [item["mean_2m_temperature_c"] for item in annual if item["mean_2m_temperature_c"] is not None]
        monthly_rain_values = [item["precipitation_mm"] for item in valid_months if item["precipitation_mm"] is not None]
        monthly_temp_values = [item["temperature_c"] for item in valid_months if item["temperature_c"] is not None]
        valid_rain_months = [item for item in monthly if item["precipitation_mm"] is not None and not item["is_partial"]]
        valid_monthly_maxima = [item for item in valid_months if item["temperature_max_c"] is not None]
        valid_monthly_minima = [item for item in valid_months if item["temperature_min_c"] is not None]
        excluded_start = max(start, available_through + timedelta(days=1)) if end > available_through else None
        unavailable = {"start_date": excluded_start.isoformat(), "end_date": end.isoformat()} if excluded_start and excluded_start <= end else None
        # Rainfall is the average of complete annual totals; temperature is the
        # daily mean across all available days in the selected date range.
        complete_years = [year for year in range(start.year, end.year + 1)
                          if start <= date(year, 1, 1) and end >= date(year, 12, 31)]
        spatial_features = []
        for cell in cells:
            cell_months = monthly_by_cell[cell["cell_id"]]
            annual_totals = []
            for year in complete_years:
                year_series = [cell_months.get(f"{year}-{month:02d}") for month in range(1, 13)]
                if all(item and item["rain"] for item in year_series):
                    annual_totals.append(sum(sum(item["rain"]) for item in year_series if item))
            mean_rows = [(item["mean"][0], item["temp_days"]) for item in cell_months.values() if item["mean"] and item["temp_days"]]
            max_rows = [(item["max"][0], item["temp_days"]) for item in cell_months.values() if item["max"] and item["temp_days"]]
            min_rows = [(item["min"][0], item["temp_days"]) for item in cell_months.values() if item["min"] and item["temp_days"]]
            def daily_average(rows):
                return sum(value * days for value, days in rows) / sum(days for _, days in rows) if rows else None
            annual_mean = sum(annual_totals) / len(annual_totals) if annual_totals else None
            mean_average = daily_average(mean_rows)
            max_average = daily_average(max_rows)
            min_average = daily_average(min_rows)
            spatial_features.append({"type": "Feature", "geometry": cell["geometry"], "properties": {
                "cell_id": cell["cell_id"], "precipitation_mm": round(annual_mean, 2) if annual_mean is not None else None,
                "temperature_mean_c": round(mean_average, 2) if mean_average is not None else None,
                "temperature_max_c": round(max_average, 2) if max_average is not None else None,
                "temperature_min_c": round(min_average, 2) if min_average is not None else None,
                "valid_years": len(annual_totals), "valid_days": sum(days for _, days in mean_rows),
                "valid_cells": int(bool(annual_totals or mean_rows or max_rows or min_rows)),
                "area_weight_m2": round(cell["weight_m2"], 2)}})
        total_cell_area = sum(cell["weight_m2"] for cell in cells)
        observed_area = sum(cell["weight_m2"] for cell in cells if any(
            any(series[key] for key in ("rain", "mean", "max", "min"))
            for series in monthly_by_cell[cell["cell_id"]].values()))
        spatial_coverage = min(100.0, observed_area / max(total_cell_area, 1) * 100)
        if start <= effective_end:
            with self._connect() as db:
                db.execute("INSERT INTO openmeteo_metadata VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                           "ON CONFLICT(dataset_id) DO UPDATE SET retrieved_at=excluded.retrieved_at,"
                           "coverage_start=CASE WHEN excluded.coverage_start<openmeteo_metadata.coverage_start THEN excluded.coverage_start ELSE openmeteo_metadata.coverage_start END,"
                           "coverage_end=CASE WHEN excluded.coverage_end>openmeteo_metadata.coverage_end THEN excluded.coverage_end ELSE openmeteo_metadata.coverage_end END,"
                           "variables_json=excluded.variables_json,units_json=excluded.units_json",
                           (self.model, self.model_version, self.model_version, "Open-Meteo Historical Weather API",
                            _now(), start.isoformat(), effective_end.isoformat(), json.dumps(list(self.variables)),
                            json.dumps({variable: _variable_unit(variable) for variable in self.variables}),
                            self.resolution_degrees, "EPSG:4326", self.config.timezone))
        with self._connect() as db:
            latest_row = db.execute("SELECT MAX(observed_on) FROM openmeteo_daily WHERE observed_on BETWEEN ? AND ?",
                                    (start.isoformat(), effective_end.isoformat())).fetchone() if start <= effective_end else (None,)
        if latest_row[0] is None:
            # The period's days may have been pruned (daily retention): its newest monthly summary says the same.
            summarized = [month for months in monthly_by_cell.values() for month, series in months.items()
                          if any(series[key] for key in ("rain", "mean", "max", "min"))]
            if summarized:
                latest_row = (min(_month_bounds(max(summarized))[1], effective_end).isoformat(),)
        self._prune_daily()
        return {
            "parameter": "climate", "unit": "mm, °C", "start_date": start.isoformat(), "end_date": end.isoformat(),
            "monthly": monthly, "annual": annual, "monthly_climatology": monthly_climatology,
            "temperature_climatology": temperature_climatology,
            "summary": {
                "annual_mean_mm": round(sum(annual_precip)/len(annual_precip), 2) if annual_precip else None,
                "monthly_mean_mm": round(sum(monthly_rain_values)/len(monthly_rain_values), 2) if monthly_rain_values else None,
                "wettest_month": max(monthly_climatology, key=lambda row: row["rainfall_mm"])["month"] if monthly_climatology else None,
                "wettest_month_mm": max((row["rainfall_mm"] for row in monthly_climatology), default=None),
                "wettest_period": max(valid_rain_months, key=lambda row: row["precipitation_mm"])["month"] if valid_rain_months else None,
                "wettest_period_mm": max((row["precipitation_mm"] for row in valid_rain_months), default=None),
                "annual_mean_temperature_c": round(sum(annual_temp)/len(annual_temp), 2) if annual_temp else None,
                "monthly_mean_temperature_c": round(sum(monthly_temp_values)/len(monthly_temp_values), 2) if monthly_temp_values else None,
                "warmest_month": max(temperature_climatology, key=lambda row: row["temperature_c"])["month"] if temperature_climatology else None,
                "warmest_month_c": max((row["temperature_c"] for row in temperature_climatology), default=None),
                "coldest_month": min(temperature_climatology, key=lambda row: row["temperature_c"])["month"] if temperature_climatology else None,
                "coldest_month_c": min((row["temperature_c"] for row in temperature_climatology), default=None),
                "highest_monthly_max_period": max(valid_monthly_maxima, key=lambda row: row["temperature_max_c"])["month"] if valid_monthly_maxima else None,
                "highest_monthly_max_c": max((row["temperature_max_c"] for row in valid_monthly_maxima), default=None),
                "lowest_monthly_min_period": min(valid_monthly_minima, key=lambda row: row["temperature_min_c"])["month"] if valid_monthly_minima else None,
                "lowest_monthly_min_c": min((row["temperature_min_c"] for row in valid_monthly_minima), default=None),
                "total_precipitation_mm": round(sum(annual_precip), 2) if annual_precip else None,
                "complete_rainfall_years": len(annual_precip),
                "valid_months": sum(1 for item in monthly if item["valid_days"]),
                "requested_months": len(monthly), "valid_cells": sum(row["properties"]["valid_cells"] for row in spatial_features),
                "intersecting_cells": len(cells), "aoi_grid_coverage_pct": round(spatial_coverage, 2),
                "missing_data_months": [item["month"] for item in monthly if item["precipitation_mm"] is None and item["temperature_c"] is None],
                "latest_data": latest_row[0],
                "available_through": available_through.isoformat(),
                "unavailable_period": unavailable,
            },
            "selected_month": selected_month,
            "spatial_distribution": {"type": "FeatureCollection", "features": spatial_features},
            "source": {"name": f"{SOURCE_NAME} · {self.model_version}",
                "dataset": self.model, "resource": SOURCE_URL, "attribution": ATTRIBUTION,
                "attribution_url": ATTRIBUTION_URL, "resolution_km": self.resolution_km,
                "crs": "EPSG:4326", "timezone": self.config.timezone,
                "sampling_spacing_degrees": self.grid_spacing_degrees,
                "methodology": ("Daily precipitation totals are summed to monthly rainfall. ERA5 grid values are weighted by exact AOI/cell overlap area; clipped source-grid cells are shown without smoothing."
                    if "precipitation_sum" in self.variables else
                    "Daily mean, maximum and minimum 2 m temperatures and soil-moisture values are averaged over valid daily observations. ERA5-Land grid values are weighted by exact AOI/cell overlap area; clipped source-grid cells are shown without smoothing.")},
        }


class OpenMeteoClimateService:
    """Combines the products without implying ERA5-Land supplies precipitation."""

    def __init__(self, precipitation: OpenMeteoService, temperature: OpenMeteoService,
                 seasons: dict[str, list[int]] | None = None):
        self.precipitation = precipitation
        self.temperature = temperature
        self.seasons = seasons or {}

    def status(self) -> dict:
        rain, temp = self.precipitation.status(), self.temperature.status()
        latests = [value for value in (rain["latest_data"], temp["latest_data"]) if value]
        return {
            "source": SOURCE_NAME,
            "available_through": min(rain["available_through"], temp["available_through"]),
            "latest_available_date": min(rain["available_through"], temp["available_through"]),
            "latest_data": max(latests) if latests else None,
            "sources": {"precipitation": rain, "temperature": temp, "soil_moisture": temp},
        }

    def _soil_moisture_products(self, monthly: list[dict], start_date: str, end_date: str,
                                source: dict) -> dict:
        names = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
        layer_fields = {
            "soil_moisture_0_7cm": "soil_moisture_0_7cm_mean",
            "soil_moisture_7_28cm": "soil_moisture_7_28cm_mean",
            "soil_moisture_28_100cm": "soil_moisture_28_100cm_mean",
            "soil_moisture_0_100cm": "soil_moisture_0_100cm_mean",
        }
        season_by_month = {month: key for key, months in self.seasons.items() for month in months}
        annual_buckets: dict[int, dict[str, list]] = {}
        seasonal_buckets: dict[tuple[int, str], dict[str, list]] = {}
        rainfall_by_season: dict[str, list[float]] = {key: [] for key in self.seasons}
        season_soil: dict[str, dict[str, list]] = {
            key: {field: [0.0, 0.0, 0] for field in layer_fields}
            for key in self.seasons
        }
        summary_values = {field: [0.0, 0.0, 0] for field in layer_fields}
        distribution_samples: dict[str, dict[int, list[dict[str, float | int]]]] = {
            field: {month: [] for month in range(1, 13)} for field in layer_fields
        }
        soil_monthly = []
        selected_start, selected_end = date.fromisoformat(start_date), date.fromisoformat(end_date)

        for item in monthly:
            year, month_number = map(int, item["month"].split("-"))
            season = season_by_month.get(month_number)
            soil_item = {
                "month": item["month"], "year": year, "month_number": month_number,
                "is_partial": item.get("is_partial", True),
            }
            annual_bucket = annual_buckets.setdefault(year, {
                field: [0.0, 0.0, 0] for field in layer_fields
            })
            seasonal_bucket = seasonal_buckets.setdefault((year, season), {
                field: [0.0, 0.0, 0] for field in layer_fields
            }) if season is not None else None
            if season is not None and item.get("precipitation_mm") is not None:
                rainfall_by_season[season].append(item["precipitation_mm"])
            for field, response_field in layer_fields.items():
                value = item.get(response_field)
                area_days = item.get(f"{field}_valid_area_days", 0) or 0
                observations = item.get(f"{field}_valid_observations", 0) or 0
                soil_item[response_field] = value
                soil_item[f"{field}_valid_area_days"] = area_days
                soil_item[f"{field}_valid_observations"] = observations
                soil_item[f"{field}_coverage_pct"] = item.get(f"{field}_coverage_pct", 0)
                if value is not None and area_days:
                    summary_values[field][0] += value * area_days
                    summary_values[field][1] += area_days
                    summary_values[field][2] += observations
                    annual_bucket[field][0] += value * area_days
                    annual_bucket[field][1] += area_days
                    annual_bucket[field][2] += observations
                    if seasonal_bucket is not None:
                        seasonal_bucket[field][0] += value * area_days
                        seasonal_bucket[field][1] += area_days
                        seasonal_bucket[field][2] += observations
                    if season is not None:
                        season_soil[season][field][0] += value * area_days
                        season_soil[season][field][1] += area_days
                        season_soil[season][field][2] += observations
                month_start, month_end = _month_bounds(item["month"])
                if (month_start >= selected_start and month_end <= selected_end
                        and not item.get("is_partial", True)
                        and item.get(f"{field}_coverage_pct", 0) >= 99.999
                        and value is not None):
                    distribution_samples[field][month_number].append({"year": year, "value": value})
            soil_monthly.append(soil_item)

        def summarize(bucket: dict[str, list], field: str) -> float | None:
            numerator, denominator, _ = bucket[field]
            return round(numerator / denominator, 5) if denominator else None

        annual = []
        for year, bucket in sorted(annual_buckets.items()):
            row: dict[str, str | int | float | None] = {"year": year}
            for field in layer_fields:
                row[field] = summarize(bucket, field)
                row[f"{field}_valid_area_days"] = round(bucket[field][1], 2)
                row[f"{field}_valid_observations"] = bucket[field][2]
            annual.append(row)
        seasonal = []
        season_order = {key: index for index, key in enumerate(self.seasons)}
        for (year, season), bucket in sorted(
                seasonal_buckets.items(), key=lambda entry: (entry[0][0], season_order.get(entry[0][1], 0))):
            if season is None:
                continue
            row: dict[str, str | int | float | None] = {"year": year, "season": season}
            for field in layer_fields:
                row[field] = summarize(bucket, field)
                row[f"{field}_valid_area_days"] = round(bucket[field][1], 2)
                row[f"{field}_valid_observations"] = bucket[field][2]
            seasonal.append(row)

        monthly_distributions = {}
        for field in layer_fields:
            rows = []
            for month_number, observations in distribution_samples[field].items():
                values = [sample["value"] for sample in observations]
                if not values:
                    continue
                rows.append({
                    "month": names[month_number - 1], "month_number": month_number,
                    "observations": observations, "mean": round(sum(values) / len(values), 5),
                    "min": round(min(values), 5), "q1": round(_quantile(values, .25), 5),
                    "median": round(_quantile(values, .5), 5),
                    "q3": round(_quantile(values, .75), 5), "max": round(max(values), 5),
                    "samples": len(values),
                })
            monthly_distributions[field] = rows

        wettest = max((key for key, values in rainfall_by_season.items() if values),
                      key=lambda key: sum(rainfall_by_season[key]) / len(rainfall_by_season[key]),
                      default=None)
        driest = min((key for key, values in rainfall_by_season.items() if values),
                     key=lambda key: sum(rainfall_by_season[key]) / len(rainfall_by_season[key]),
                     default=None)
        summary = {
            "profile_average": summarize(summary_values, "soil_moisture_0_100cm"),
            "surface_average": summarize(summary_values, "soil_moisture_0_7cm"),
            "middle_layer_average": summarize(summary_values, "soil_moisture_7_28cm"),
            "deep_average": summarize(summary_values, "soil_moisture_28_100cm"),
            "valid_observations": summary_values["soil_moisture_0_100cm"][2],
            "wettest_rainfall_season": wettest,
            "driest_rainfall_season": driest,
            "wettest_season_soil_moisture": summarize(season_soil[wettest], "soil_moisture_0_100cm") if wettest else None,
            "driest_season_soil_moisture": summarize(season_soil[driest], "soil_moisture_0_100cm") if driest else None,
        }
        return {
            "unit": "m³/m³", "monthly": soil_monthly, "annual": annual, "seasonal": seasonal,
            "monthly_distributions": monthly_distributions,
            "seasons": [{"id": key, "months": values} for key, values in self.seasons.items()],
            "summary": summary, "source": source,
            "methodology": (
                "Daily Open-Meteo soil-moisture means are area-weighted by AOI/cell overlap. "
                "The profile chart uses distinct 0–7, 7–28 and 28–100 cm layers; the 0–100 cm "
                "provider mean is used only for profile-average summaries. Monthly distribution "
                "samples are complete-year AOI monthly means, not daily observations."
            ),
        }

    def query(self, geometry: dict, start_date: str, end_date: str, selected_month: str | None = None) -> dict:
        rain = self.precipitation.query(geometry, start_date, end_date, selected_month)
        temp = self.temperature.query(geometry, start_date, end_date, selected_month)
        temp_by_month = {item["month"]: item for item in temp["monthly"]}
        monthly = []
        for rain_month in rain["monthly"]:
            temp_month = temp_by_month.get(rain_month["month"], {})
            monthly.append({**rain_month,
                "temperature_c": temp_month.get("temperature_c"),
                "temperature_max_c": temp_month.get("temperature_max_c"),
                "temperature_min_c": temp_month.get("temperature_min_c"),
                **{key: value for key, value in temp_month.items() if key.startswith("soil_moisture_")},
                "temperature_coverage_pct": temp_month.get("temperature_coverage_pct", 0),
                "valid_temperature_days": temp_month.get("valid_temperature_days", 0),
                "valid_temperature_cells": temp_month.get("valid_cells", 0),
                "valid_precipitation_cells": rain_month.get("valid_cells", 0),
                "temperature_intersecting_cells": temp_month.get("intersecting_cells", 0),
                "is_partial": rain_month["is_partial"] or temp_month.get("is_partial", True),
            })
        rain_annual = {item["year"]: item for item in rain["annual"]}
        temp_annual = {item["year"]: item for item in temp["annual"]}
        annual = [{"year": year,
                   "precipitation_total_mm": rain_annual.get(year, {}).get("precipitation_total_mm"),
                   "mean_2m_temperature_c": temp_annual.get(year, {}).get("mean_2m_temperature_c")}
                  for year in sorted(rain_annual.keys() | temp_annual.keys())]
        summary = {**rain["summary"],
            "annual_mean_temperature_c": temp["summary"]["annual_mean_temperature_c"],
            "monthly_mean_temperature_c": temp["summary"]["monthly_mean_temperature_c"],
            "warmest_month": temp["summary"]["warmest_month"],
            "warmest_month_c": temp["summary"]["warmest_month_c"],
            "coldest_month": temp["summary"]["coldest_month"],
            "coldest_month_c": temp["summary"]["coldest_month_c"],
            "highest_monthly_max_period": temp["summary"]["highest_monthly_max_period"],
            "highest_monthly_max_c": temp["summary"]["highest_monthly_max_c"],
            "lowest_monthly_min_period": temp["summary"]["lowest_monthly_min_period"],
            "lowest_monthly_min_c": temp["summary"]["lowest_monthly_min_c"],
            "temperature_grid_coverage_pct": temp["summary"]["aoi_grid_coverage_pct"],
            "precipitation_grid_coverage_pct": rain["summary"]["aoi_grid_coverage_pct"],
            "temperature_valid_cells": temp["summary"]["valid_cells"],
            "temperature_intersecting_cells": temp["summary"]["intersecting_cells"],
            "latest_data": max((value for value in (rain["summary"]["latest_data"], temp["summary"]["latest_data"]) if value), default=None),
            "available_through": min(rain["summary"]["available_through"], temp["summary"]["available_through"]),
            "latest_available_date": min(rain["summary"]["available_through"], temp["summary"]["available_through"]),
            "missing_data_months": [item["month"] for item in monthly if item["precipitation_mm"] is None and item["temperature_c"] is None],
        }
        soil_moisture = self._soil_moisture_products(
            monthly, start_date, end_date, temp["source"])
        return {
            "parameter": "climate", "unit": "mm, °C", "start_date": rain["start_date"], "end_date": rain["end_date"],
            "monthly": monthly, "annual": annual, "monthly_climatology": rain["monthly_climatology"],
            "temperature_climatology": temp["temperature_climatology"], "summary": summary,
            "soil_moisture": soil_moisture,
            "selected_month": selected_month,
            "spatial_distribution": {"precipitation": rain["spatial_distribution"], "temperature": temp["spatial_distribution"]},
            "sources": {"precipitation": rain["source"], "temperature": temp["source"],
                        "soil_moisture": temp["source"]},
        }


def _quantile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    lower, upper = math.floor(position), math.ceil(position)
    return ordered[lower] if lower == upper else ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)
