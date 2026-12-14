"""India-WRIS groundwater observations cached in TerraPulse's SQLite database."""
from __future__ import annotations

import datetime as dt
import hashlib
import http.client
import json
import logging
import math
import sqlite3
import ssl
import time
from collections import defaultdict
from contextlib import closing
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pyogrio
from pyproj import CRS, Transformer
import rasterio
from shapely import transform as shapely_transform
from shapely.geometry import Point, shape
from . import references
from .dates import month_bounds, months_between
from .terrain_source import Gem15Catalog, TerrainCellStore, GEM15_VERTICAL_DATUM

API_URL = "https://indiawris.gov.in/Dataset/Ground%20Water%20Level"
API_PAGE_SIZE = 1000
API_FALLBACK_PAGE_SIZE = 250
AGENCIES = {
    "andhra pradesh": ["APWRIMS", "Andhra Pradesh GW"], "bihar": ["Bihar GW"],
    "chhattisgarh": ["Chhattisgarh GW"], "delhi": ["Delhi SW GW"], "goa": ["Goa"],
    "gujarat": ["Gujarat SW GW"], "haryana": ["Haryana GW", "Irrigation & Water Resources Department, Haryana"],
    "himachal pradesh": ["Himachal Pradesh"], "jharkhand": ["Jharkhand GW"], "karnataka": ["Karnataka GW"],
    "kerala": ["Kerala Ground Water"], "madhya pradesh": ["Madhya Pradesh GW"], "maharashtra": ["Maharashtra GW"],
    "manipur": ["Manipur"], "meghalaya": ["Meghalaya"], "mizoram": ["Mizoram"], "nagaland": ["Nagaland"],
    "odisha": ["Odisha GW"], "puducherry": ["Puducherry"], "punjab": ["Punjab GW"], "rajasthan": ["Rajasthan GW"],
    "tamil nadu": ["Tamil Nadu SW GW"], "telangana": ["Telangana GW"], "tripura": ["Tripura"],
    "uttar pradesh": ["UPGW"], "uttarakhand": ["Uttarakhand"], "west bengal": ["DWRID, Govt. of West Bengal"],
}

GROUNDWATER_PROCESSING_VERSION = "groundwater-amsl-paired-v1"
GROUNDWATER_SEASONS = ((1, 2), (3, 4, 5), (6, 7, 8, 9), (10, 11, 12))
log = logging.getLogger(__name__)


def _idw_rows(rows):
    primary = [row for row in rows if row["distance_km"] <= 5]
    chosen = primary if len(primary) >= 3 else rows
    radius = 5 if len(primary) >= 3 else 10 if chosen else None
    exact = [row for row in chosen if row["distance_km"] < 1e-6]
    return exact[:1] if exact else chosen, radius


def _idw_value(rows, field):
    if not rows:
        return None
    distances = np.array([row["distance_km"] for row in rows], dtype=float)
    values = np.array([row[field] for row in rows], dtype=float)
    exact = np.where(distances < 1e-6)[0]
    return float(values[exact[0]]) if len(exact) else float(np.average(values, weights=1 / np.maximum(distances, .001)**2))


def _groundwater_change(monthly):
    year_seasons = defaultdict(lambda: defaultdict(list))
    for row in monthly:
        value = row["groundwater_elevation_idw"]
        if value is None or not math.isfinite(value):
            continue
        year, month = (int(value) for value in row["month"].split("-"))
        for index, season in enumerate(GROUNDWATER_SEASONS):
            if month in season:
                year_seasons[year][index].append(value)
    years = sorted(year_seasons)
    complete = [year for year in years if len(year_seasons[year]) == len(GROUNDWATER_SEASONS)]
    if not years or not complete or complete[-1] <= years[0]:
        return None
    baseline, current = years[0], complete[-1]
    common = sorted(year_seasons[baseline].keys() & year_seasons[current].keys())
    base = float(np.mean([np.mean(year_seasons[baseline][index]) for index in common]))
    recent = float(np.mean([np.mean(year_seasons[current][index]) for index in common]))
    return {"baseline_year": baseline, "current_year": current, "baseline_m": base,
            "current_m": recent, "change_m": recent - base, "matched_seasons": len(common)}


class WrisPageOverlapError(ValueError):
    pass


class GroundwaterCancelled(Exception):
    pass


def load_wris_mappings(mapping_path):
    try:
        with open(mapping_path, encoding="utf-8-sig") as source:
            mapping = json.load(source)
    except FileNotFoundError:
        mapping = {"state_aliases": {}, "district_aliases": []}
    if not isinstance(mapping, dict) or not isinstance(mapping.get("state_aliases"), dict) or not isinstance(mapping.get("district_aliases"), list):
        raise ValueError("WRIS mapping must contain state_aliases object and district_aliases list")
    state_aliases = {}
    for key, value in mapping["state_aliases"].items():
        boundary_name, api_name = str(key).strip(), str(value).strip()
        if not boundary_name or not api_name:
            raise ValueError("WRIS state aliases need non-empty boundary and API names")
        state_aliases[boundary_name.casefold()] = api_name
    district_aliases = {}
    for item in mapping["district_aliases"]:
        if not isinstance(item, dict) or not all(key in item for key in ("boundary_state", "boundary_district", "api_districts")):
            raise ValueError("Each WRIS district mapping needs boundary_state, boundary_district, and api_districts")
        names = item["api_districts"]
        if not isinstance(names, list) or not names or any(not str(name).strip() for name in names):
            raise ValueError("api_districts mappings must be non-empty lists of names")
        key = (str(item["boundary_state"]).strip().casefold(), str(item["boundary_district"]).strip().casefold())
        if key in district_aliases:
            raise ValueError(f"Duplicate WRIS district mapping: {key[0]} / {key[1]}")
        district_aliases[key] = [str(name).strip() for name in names]
    return state_aliases, district_aliases


def _uncovered_ranges(db, state, district, agency, start, end):
    cursor = dt.date.fromisoformat(start)
    last_day = dt.date.fromisoformat(end)
    if cursor > last_day:
        return []
    covered = db.execute(
        """SELECT start_date, end_date FROM groundwater_coverage
           WHERE state=? AND district=? AND agency=? AND status='complete'
             AND start_date<=? AND end_date>=? ORDER BY start_date, end_date""",
        (state, district, agency, end, start),
    )
    missing = []
    for row in covered:
        covered_start = dt.date.fromisoformat(row["start_date"])
        covered_end = dt.date.fromisoformat(row["end_date"])
        if covered_start > cursor:
            missing.append((cursor.isoformat(), (covered_start - dt.timedelta(days=1)).isoformat()))
        cursor = max(cursor, covered_end + dt.timedelta(days=1))
        if cursor > last_day:
            break
    if cursor <= last_day:
        missing.append((cursor.isoformat(), last_day.isoformat()))
    return missing


class GroundwaterService:
    def __init__(self, db_path, boundary_path, mapping_path, data_dir, grid):
        self.db_path, self.boundary_path = str(db_path), str(boundary_path)
        self.mapping_path = str(mapping_path)
        self.terrain_cells, self.grid = TerrainCellStore(data_dir, grid), grid
        with self.connect() as db:
            db.executescript("""
              CREATE TABLE IF NOT EXISTS groundwater_stations (
                station_id TEXT PRIMARY KEY, station_code TEXT NOT NULL, station_name TEXT,
                agency TEXT, state TEXT, district TEXT, latitude REAL, longitude REAL,
                dem_elevation_m REAL, elevation_status TEXT NOT NULL DEFAULT 'not_sampled', station_status TEXT NOT NULL DEFAULT 'active', exclusion_reason TEXT);
              CREATE TABLE IF NOT EXISTS groundwater_monthly (
                station_id TEXT NOT NULL, month TEXT NOT NULL, groundwater_mbgl REAL, groundwater_elevation_m REAL,
                valid_observation_count INTEGER NOT NULL, qc_status TEXT NOT NULL,
                confidence TEXT NOT NULL, datatype_code TEXT NOT NULL,
                PRIMARY KEY(station_id,month), FOREIGN KEY(station_id) REFERENCES groundwater_stations(station_id));
              CREATE TABLE IF NOT EXISTS groundwater_coverage (
                state TEXT NOT NULL,district TEXT NOT NULL,agency TEXT NOT NULL,start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,status TEXT NOT NULL,updated_at TEXT NOT NULL,
                PRIMARY KEY(state,district,agency,start_date,end_date));
              CREATE TABLE IF NOT EXISTS groundwater_qc_profiles (
                station_id TEXT PRIMARY KEY, sample_count INTEGER NOT NULL, mean_value REAL, std_value REAL,
                lower_3sigma REAL, upper_3sigma REAL, profile_basis TEXT NOT NULL, updated_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS groundwater_qc_audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT, station_id TEXT NOT NULL, event_start TEXT,
                event_end TEXT, rule TEXT NOT NULL, category TEXT NOT NULL, affected_count INTEGER NOT NULL,
                value REAL, action TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL);
              CREATE TABLE IF NOT EXISTS groundwater_metadata (
                key TEXT PRIMARY KEY, value TEXT NOT NULL);
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(groundwater_stations)")}
            for name, kind in (("dem_source", "TEXT"), ("dem_resolution_m", "REAL"), ("dem_vertical_datum", "TEXT"),
                               ("dem_sample_method", "TEXT"), ("dem_sampled_at", "TEXT")):
                if name not in columns:
                    db.execute(f"ALTER TABLE groundwater_stations ADD COLUMN {name} {kind}")
            monthly_columns = {row[1] for row in db.execute("PRAGMA table_info(groundwater_monthly)")}
            if "groundwater_elevation_m" not in monthly_columns:
                db.execute("ALTER TABLE groundwater_monthly ADD COLUMN groundwater_elevation_m REAL")
            station_columns = {row[1] for row in db.execute("PRAGMA table_info(groundwater_stations)")}
            for name, kind in (("station_status", "TEXT NOT NULL DEFAULT 'active'"), ("exclusion_reason", "TEXT")):
                if name not in station_columns:
                    db.execute(f"ALTER TABLE groundwater_stations ADD COLUMN {name} {kind}")
            version = db.execute("SELECT value FROM groundwater_metadata WHERE key='processing_version'").fetchone()
            if version is None and all(db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None for table in (
                "groundwater_stations", "groundwater_monthly", "groundwater_coverage",
                "groundwater_qc_profiles", "groundwater_qc_audit",
            )):
                db.execute("INSERT INTO groundwater_metadata VALUES('processing_version', ?)", (GROUNDWATER_PROCESSING_VERSION,))

    def connect(self):
        db = sqlite3.connect(self.db_path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def _require_processing_version(self):
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM groundwater_metadata WHERE key='processing_version'").fetchone()
        if row is None or row["value"] != GROUNDWATER_PROCESSING_VERSION:
            raise RuntimeError("Groundwater cache is incompatible with the current processing version; back up and clear the groundwater cache before running analysis.")

    def _districts(self, geom):
        aoi = shape(geom)
        lon, lat = aoi.centroid.x, aoi.centroid.y
        local = CRS.from_proj4(f"+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs")
        project = Transformer.from_crs("EPSG:4326", local, always_xy=True).transform
        center = Point(*project(lon, lat))
        frame = pyogrio.read_dataframe(self.boundary_path, columns=["state_name", "district"],
                                       bbox=(lon-.2, lat-.2, lon+.2, lat+.2))
        frame["geometry"] = frame.geometry.map(lambda geometry: shapely_transform(
            geometry, lambda coordinates: np.column_stack(project(coordinates[:,0],coordinates[:,1]))
        ))
        boundary_units = sorted({(str(row["state_name"]).strip(), str(row["district"]).strip())
                                 for _, row in frame.iterrows() if row.geometry.distance(center) <= 10000})
        state_aliases, district_aliases = load_wris_mappings(self.mapping_path)
        api_units = []
        for state, district in boundary_units:
            api_state = state_aliases.get(state.casefold(), state)
            api_districts = district_aliases.get((state.casefold(), district.casefold()), [district])
            api_units.extend((api_state, api_district, state, district) for api_district in api_districts)
        return sorted(set(api_units))

    def coverage_districts(self, bounds):
        """Return district geometries and months completely fetched for all WRIS groups."""
        with closing(self.connect()) as db:
            rows = db.execute(
                "SELECT state, district, agency, start_date, end_date FROM groundwater_coverage "
                "WHERE status='complete' ORDER BY start_date, end_date"
            ).fetchall()
        if not rows:
            return []
        self._require_processing_version()
        intervals = defaultdict(list)
        for row in rows:
            key = tuple(str(row[name]).strip().casefold() for name in ("state", "district", "agency"))
            start, end = dt.date.fromisoformat(row["start_date"]), dt.date.fromisoformat(row["end_date"])
            group = intervals[key]
            if group and start <= group[-1][1] + dt.timedelta(days=1):
                group[-1] = (group[-1][0], max(end, group[-1][1]))
            else:
                group.append((start, end))
        covered = {}
        for key, ranges in intervals.items():
            covered[key] = {
                month for start, end in ranges
                for month in months_between(start.strftime("%Y-%m"), end.strftime("%Y-%m"))
                if start <= month_bounds(month)[0] and month_bounds(month)[1] <= end
            }
        state_aliases, district_aliases = load_wris_mappings(self.mapping_path)
        frame = pyogrio.read_dataframe(self.boundary_path, columns=["state_name", "district"], bbox=bounds)
        result = []
        for _, row in frame.iterrows():
            state, district = str(row["state_name"]).strip(), str(row["district"]).strip()
            api_state = state_aliases.get(state.casefold(), state).casefold()
            districts = district_aliases.get((state.casefold(), district.casefold()), [district])
            agencies = ["CGWB", *AGENCIES.get(state.casefold(), [])]
            groups = [covered.get((api_state, name.casefold(), agency.casefold()), set())
                      for name in districts for agency in agencies]
            months = set.intersection(*groups) if groups else set()
            if months and row.geometry is not None and not row.geometry.is_empty:
                result.append((row.geometry, months))
        return result

    @staticmethod
    def _api_rows(state, district, agency, start, end, check_cancelled=None, page_completed=None):
        try:
            args = (state, district, agency, start, end)
            rows = list(GroundwaterService._api_rows_window(*args, check_cancelled, page_completed) if page_completed
                        else GroundwaterService._api_rows_window(*args, check_cancelled) if check_cancelled
                        else GroundwaterService._api_rows_window(*args))
        except WrisPageOverlapError:
            start_day, end_day = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
            if start_day >= end_day:
                raise
            midpoint = start_day + (end_day - start_day) // 2
            yield from GroundwaterService._api_rows(state, district, agency, start, midpoint.isoformat(), check_cancelled, page_completed)
            yield from GroundwaterService._api_rows(
                state, district, agency, (midpoint + dt.timedelta(days=1)).isoformat(), end, check_cancelled, page_completed
            )
        else:
            yield from rows

    @staticmethod
    def _api_rows_window(state, district, agency, start, end, check_cancelled=None, page_completed=None):
        page = 0
        page_size = API_PAGE_SIZE
        seen = set()
        while True:
            if check_cancelled:
                check_cancelled()
            query = urlencode({"stateName": state, "districtName": district, "agencyName": agency,
                               "startdate": start, "enddate": end, "download": "true", "page": page, "size": page_size})
            request = Request(f"{API_URL}?{query}", data=b"", headers={"accept": "application/json"}, method="POST")
            use_smaller_pages = False
            for attempt in range(3):
                if check_cancelled:
                    check_cancelled()
                try:
                    with urlopen(request, timeout=90) as response:
                        batch = json.loads(response.read())
                    if page_completed:
                        page_completed()
                    if check_cancelled:
                        check_cancelled()
                    if (isinstance(batch, dict) and batch.get("statusCode") == 500
                            and batch.get("message") == "No data found for the given criteria."
                            and batch.get("data") == []):
                        return
                    if not isinstance(batch, list) or any(not isinstance(row, dict) for row in batch):
                        raise ValueError(f"Unexpected India-WRIS response on page {page}: expected a list of records")
                    fingerprints = {hashlib.sha256(json.dumps(row, sort_keys=True).encode("utf-8")).digest() for row in batch}
                    if seen.intersection(fingerprints):
                        if attempt == 2:
                            raise WrisPageOverlapError(f"India-WRIS page {page} overlaps earlier pages; response may be incomplete")
                        time.sleep(attempt + 1)
                        continue
                    break
                except HTTPError:
                    raise
                except (URLError, ssl.SSLError, TimeoutError, ConnectionError, http.client.IncompleteRead):
                    if page_size == API_PAGE_SIZE:
                        page = page * API_PAGE_SIZE // API_FALLBACK_PAGE_SIZE
                        page_size = API_FALLBACK_PAGE_SIZE
                        use_smaller_pages = True
                        break
                    if attempt == 2:
                        raise
                    time.sleep(attempt + 1)
            if use_smaller_pages:
                continue
            seen.update(fingerprints)
            yield from batch
            if len(batch) < page_size:
                return
            page += 1

    def refresh(self, geometry, start_year, end_year, check_cancelled=None, progress=None):
        self._require_processing_version()
        if check_cancelled:
            check_cancelled()
        districts = self._districts(geometry)
        start = f"{start_year}-01-01"
        last_complete_day = dt.date.today().replace(day=1) - dt.timedelta(days=1)
        end_day = min(last_complete_day, dt.date(end_year, 12, 31))
        end = end_day.isoformat()
        processed = 0
        failures = 0
        total_groups = sum(1 + len(AGENCIES.get(boundary_state.casefold(), []))
                           for _, _, boundary_state, _ in districts)
        done_groups = 0
        pages = 0
        def report():
            if progress:
                progress(done_groups, total_groups, pages)
        def page_completed():
            nonlocal pages
            pages += 1
            report()
        report()
        with self.connect() as db:
            for state, district, boundary_state, boundary_district in districts:
                for agency in ["CGWB", *AGENCIES.get(boundary_state.casefold(), [])]:
                    if check_cancelled:
                        check_cancelled()
                    missing = _uncovered_ranges(db, state, district, agency, start, end)
                    if not missing:
                        done_groups += 1
                        report()
                        continue
                    savepoint_open = False
                    processed_before = processed
                    try:
                        batch = []
                        for window_start, window_end in missing:
                            args = (state, district, agency, window_start, window_end)
                            batch.extend(self._api_rows(*args, check_cancelled, page_completed) if progress
                                         else self._api_rows(*args, check_cancelled) if check_cancelled
                                         else self._api_rows(*args))
                        if check_cancelled:
                            check_cancelled()
                        db.execute("SAVEPOINT groundwater_refresh")
                        savepoint_open = True
                        station_readings = defaultdict(list)
                        for row in batch:
                            code = str(row.get("datatypeCode", "")).strip().upper()
                            if code not in ("HGZ", "GGZ"):
                                continue
                            try:
                                signed = float(row.get("dataValue"))
                                lat, lon = float(row.get("latitude")), float(row.get("longitude"))
                                well_depth = float(row.get("wellDepth")) if row.get("wellDepth") is not None else None
                                stamp = row.get("dataTime")
                                if isinstance(stamp, dict):
                                    date = dt.date(int(stamp["year"]), int(stamp.get("monthValue", 1)), int(stamp.get("dayOfMonth", 1)))
                                else:
                                    date = dt.date.fromisoformat(str(stamp)[:10])
                            except (TypeError, ValueError, KeyError):
                                continue
                            if not any(window_start <= date.isoformat() <= window_end for window_start, window_end in missing):
                                raise ValueError(f"India-WRIS returned an observation outside the requested date ranges: {date}")
                            if not (math.isfinite(lat) and math.isfinite(lon) and 6 <= lat <= 38 and 67 <= lon <= 98):
                                continue
                            station_code = str(row.get("stationCode") or "").strip()
                            if not station_code:
                                continue
                            station_id = hashlib.sha1(f"{agency.strip().casefold()}|{station_code}".encode("utf-8")).hexdigest()[:20]
                            previous = db.execute("SELECT latitude,longitude FROM groundwater_stations WHERE station_id=?", (station_id,)).fetchone()
                            if previous is not None and (previous["latitude"] != lat or previous["longitude"] != lon):
                                db.execute("UPDATE groundwater_monthly SET groundwater_elevation_m=NULL WHERE station_id=?", (station_id,))
                            db.execute("""INSERT INTO groundwater_stations(station_id,station_code,station_name,agency,state,district,latitude,longitude)
                              VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(station_id) DO UPDATE SET station_name=excluded.station_name,
                              agency=excluded.agency,state=excluded.state,district=excluded.district,
                              dem_elevation_m=CASE WHEN latitude IS NOT excluded.latitude OR longitude IS NOT excluded.longitude THEN NULL ELSE dem_elevation_m END,
                              elevation_status=CASE WHEN latitude IS NOT excluded.latitude OR longitude IS NOT excluded.longitude THEN 'not_sampled' ELSE elevation_status END,
                              latitude=excluded.latitude,longitude=excluded.longitude""",
                              (station_id, station_code, row.get("stationName"), agency, state, district, lat, lon))
                            # Preserve datatype convention; contradictory signs are excluded.
                            valid_sign = (code == "GGZ" and signed < 0) or (code == "HGZ" and signed > 0)
                            if not math.isfinite(signed) or not valid_sign or signed == -999:
                                if math.isfinite(signed) and signed != -999 and not valid_sign:
                                    db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                      (station_id,str(date),str(date),"DATATYPE_SIGN_MISMATCH","sign_convention_mismatch",1,signed,"excluded","GGZ must be negative before conversion; HGZ must be positive.",dt.datetime.now(dt.timezone.utc).isoformat()))
                                continue
                            value = -signed if code == "GGZ" else signed
                            station_readings[station_id].append((date, value, code, well_depth))
                            processed += 1
                        invalid = defaultdict(set)
                        for station_id, readings in station_readings.items():
                            readings.sort(key=lambda record: record[0])
                            values = np.asarray([record[1] for record in readings], dtype=float)
                            station_status = db.execute(
                                "SELECT station_status FROM groundwater_stations WHERE station_id=?", (station_id,)
                            ).fetchone()[0]
                            if station_status == "excluded":
                                invalid[station_id].update(range(len(readings)))
                                continue
                            finite_depths = [record[3] for record in readings if record[3] is not None and math.isfinite(record[3])]
                            if finite_depths and math.isclose(float(np.median(finite_depths)), 1.0, abs_tol=1e-6):
                                invalid[station_id].update(range(len(readings)))
                                db.execute("UPDATE groundwater_stations SET station_status='excluded',exclusion_reason='wellDepth=1 project rule' WHERE station_id=?", (station_id,))
                                db.execute("UPDATE groundwater_monthly SET groundwater_elevation_m=NULL WHERE station_id=?", (station_id,))
                                db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                                           (station_id,str(readings[0][0]),str(readings[-1][0]),"WELL_DEPTH_1","station_exclusion",len(readings),"excluded","Project-specific wellDepth=1 rule",dt.datetime.now(dt.timezone.utc).isoformat()))
                                continue
                            db.execute("UPDATE groundwater_stations SET station_status='active',exclusion_reason=NULL WHERE station_id=?", (station_id,))
                            profile = db.execute(
                                "SELECT std_value,lower_3sigma,upper_3sigma FROM groundwater_qc_profiles WHERE station_id=?",
                                (station_id,),
                            ).fetchone()
                            if profile is not None:
                                std, lower, upper = profile["std_value"], profile["lower_3sigma"], profile["upper_3sigma"]
                                if std is None or lower is None or upper is None:
                                    raise ValueError(f"Incomplete groundwater QC profile for station {station_id}")
                            elif len(values) >= 10:
                                mean = float(values.mean())
                                std = float(values.std(ddof=1))
                                lower, upper = mean-3*std, mean+3*std
                                db.execute("INSERT OR REPLACE INTO groundwater_qc_profiles VALUES(?,?,?,?,?,?,?,?)",
                                           (station_id,len(values),mean,std,lower,upper,"station historical observations",dt.datetime.now(dt.timezone.utc).isoformat()))
                            else:
                                std = lower = upper = None
                            if lower is not None and upper is not None:
                                for index, value in enumerate(values):
                                    if value < lower or value > upper:
                                        invalid[station_id].add(index)
                                        db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                                   (station_id,str(readings[index][0]),str(readings[index][0]),"THREE_SIGMA","statistical_outlier",1,float(value),"excluded","Outside station-specific historical mean ± 3 standard deviations",dt.datetime.now(dt.timezone.utc).isoformat()))
                            run_value, run_start = None, 0
                            for index, value in enumerate(values):
                                run_start = run_start if run_value is not None and math.isclose(float(value), run_value, abs_tol=1e-9) else index
                                if run_value is not None and math.isclose(float(value), run_value, abs_tol=1e-9):
                                    if index-run_start+1 == 8:
                                        db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                                   (station_id,str(readings[run_start][0]),str(readings[index][0]),"REPEATED_VALUE_RUN","plateau_review",8,float(value),"flagged","Repeated readings are flagged for review and retained",dt.datetime.now(dt.timezone.utc).isoformat()))
                                else:
                                    run_value = float(value)
                            scale = max(float(std) if profile is not None else float(np.std(values)),1e-9)
                            for index in range(1,len(values)-1):
                                before,current,after=values[index-1:index+2]
                                if abs(current-before)>3*scale and abs(after-current)>3*scale and abs(after-before)<=scale:
                                    invalid[station_id].add(index)
                                    db.execute("INSERT INTO groundwater_qc_audit(station_id,event_start,event_end,rule,category,affected_count,value,action,reason,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                               (station_id,str(readings[index][0]),str(readings[index][0]),"JUMP_REVERSAL","sudden_jump_reversal",1,float(current),"excluded","Isolated spike followed by immediate reversal",dt.datetime.now(dt.timezone.utc).isoformat()))
                        filtered = defaultdict(list)
                        for station_id, readings in station_readings.items():
                            for index, (date, value, code, _) in enumerate(readings):
                                if index not in invalid[station_id]:
                                    filtered[(station_id,date.strftime("%Y-%m"))].append((value,code))
                                else:
                                    filtered.setdefault((station_id,date.strftime("%Y-%m")), [])
                        for station_id, readings in station_readings.items():
                            for month in {date.strftime("%Y-%m") for date, *_ in readings}:
                                db.execute("DELETE FROM groundwater_monthly WHERE station_id=? AND month=?", (station_id,month))
                        for (station_id, month), values in filtered.items():
                            if not values:
                                continue
                            mean = float(np.mean([value for value, _ in values]))
                            codes = ",".join(sorted({code for _, code in values}))
                            confidence = "low" if len(values)==1 else "moderate"
                            db.execute("""INSERT INTO groundwater_monthly(station_id,month,groundwater_mbgl,groundwater_elevation_m,valid_observation_count,qc_status,confidence,datatype_code)
                              VALUES(?,?,?,(SELECT CASE WHEN station_status='active' AND elevation_status='valid'
                                AND dem_vertical_datum IN (?, ?) THEN dem_elevation_m - ? ELSE NULL END
                                FROM groundwater_stations WHERE station_id=?),?,?,?,?)
                              ON CONFLICT(station_id,month) DO UPDATE SET groundwater_mbgl=excluded.groundwater_mbgl,
                              groundwater_elevation_m=excluded.groundwater_elevation_m,
                              valid_observation_count=excluded.valid_observation_count,qc_status=excluded.qc_status,confidence=excluded.confidence,datatype_code=excluded.datatype_code""",
                              (station_id, month, mean, GEM15_VERTICAL_DATUM, "EGM96", mean, station_id, len(values), "qc_approved", confidence, codes))
                        for window_start, window_end in missing:
                            db.execute("INSERT OR REPLACE INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                                       (state,district,agency,window_start,window_end,"complete",dt.datetime.now(dt.timezone.utc).isoformat()))
                        db.execute("RELEASE groundwater_refresh")
                        savepoint_open = False
                    except GroundwaterCancelled:
                        if savepoint_open:
                            db.execute("ROLLBACK TO groundwater_refresh")
                            db.execute("RELEASE groundwater_refresh")
                        raise
                    except Exception as exc:
                        if savepoint_open:
                            db.execute("ROLLBACK TO groundwater_refresh")
                            db.execute("RELEASE groundwater_refresh")
                        processed = processed_before
                        failures += 1
                        db.execute("INSERT OR REPLACE INTO groundwater_coverage VALUES(?,?,?,?,?,?,?)",
                                   (state,district,agency,start,end,"failed: "+str(exc)[:400],dt.datetime.now(dt.timezone.utc).isoformat()))
                    done_groups += 1
                    report()
        return {"districts": len(districts), "observations_updated": processed, "failed_requests": failures}

    def sample_dem(self, geometry=None, check_cancelled=None):
        self._require_processing_version()
        if check_cancelled:
            check_cancelled()
        with self.connect() as db:
            stations = [dict(row) for row in db.execute("SELECT * FROM groundwater_stations WHERE dem_elevation_m IS NULL")]
        if geometry is not None:
            centroid = shape(geometry).centroid
            local = CRS.from_proj4(f"+proj=aeqd +lat_0={centroid.y} +lon_0={centroid.x} +datum=WGS84 +units=m +no_defs")
            project = Transformer.from_crs("EPSG:4326", local, always_xy=True)
            x0,y0=project.transform(centroid.x,centroid.y)
            near=[]
            for station in stations:
                x,y=project.transform(station["longitude"],station["latitude"])
                if math.hypot(x-x0,y-y0)<=10000:
                    near.append(station)
            stations=near
        if not stations:
            return {"sampled": 0, "missing": 0}
        west, east = min(s["longitude"] for s in stations), max(s["longitude"] for s in stations)
        south, north = min(s["latitude"] for s in stations), max(s["latitude"] for s in stations)
        bounds = (max(67.0, west - .01), max(6.0, south - .01), min(98.0, east + .01), min(38.0, north + .01))
        items = Gem15Catalog().items_for_bounds(bounds)
        sampled = missing = 0
        for station in stations:
            if check_cancelled:
                check_cancelled()
            item = next((candidate for candidate in items if candidate.bounds[0] <= station["longitude"] <= candidate.bounds[2]
                         and candidate.bounds[1] <= station["latitude"] <= candidate.bounds[3]), None)
            try:
                if item is None:
                    raise ValueError("outside GEM-15 coverage")
                x, y = Transformer.from_crs("EPSG:4326", item.crs, always_xy=True).transform(station["longitude"], station["latitude"])
                row, col = rasterio.transform.rowcol(item.transform, x, y)
                gx, gy = Transformer.from_crs("EPSG:4326", self.grid.crs, always_xy=True).transform(station["longitude"], station["latitude"])
                ix, iy = self.grid.cell_indices(gx, gy)
                cell = self.terrain_cells.read_cell(item, self.grid.cell_id(ix, iy))
                local_row, local_col = rasterio.transform.rowcol(cell.transform, x, y)
                r0, r1 = max(0, local_row-1), min(cell.values.shape[0], local_row+2)
                c0, c1 = max(0, local_col-1), min(cell.values.shape[1], local_col+2)
                neighborhood = np.ma.asarray(cell.values[r0:r1, c0:c1]).compressed()
                neighborhood = neighborhood[np.isfinite(neighborhood)]
                elevation = float(np.median(neighborhood)) if neighborhood.size else None
                if elevation is None:
                    raise ValueError("GEM-15 NoData at station")
                status = "valid"
            except Exception as exc:
                log.warning("Could not sample elevation for groundwater station %s: %s", station["station_id"], exc)
                elevation, status = None, "unavailable"
            with self.connect() as db:
                db.execute("""UPDATE groundwater_stations SET dem_elevation_m=?,elevation_status=?,dem_source=?,
                  dem_resolution_m=?,dem_vertical_datum=?,dem_sample_method=?,dem_sampled_at=? WHERE station_id=?""",
                  (elevation,status,"GEM-15 v1 DTM",15.0,GEM15_VERTICAL_DATUM,"3x3 pixel median",
                   dt.datetime.now(dt.timezone.utc).isoformat(),station["station_id"]))
                if elevation is not None:
                    db.execute("UPDATE groundwater_monthly SET groundwater_elevation_m=CASE WHEN qc_status='qc_approved' THEN ?-groundwater_mbgl ELSE NULL END WHERE station_id=?",
                               (elevation,station["station_id"]))
                else:
                    db.execute("UPDATE groundwater_monthly SET groundwater_elevation_m=NULL WHERE station_id=?", (station["station_id"],))
            sampled += elevation is not None
            missing += elevation is None
        return {"sampled": sampled, "missing": missing}

    def result(self, geometry, start_year=None, end_year=None, include_audit=False):
        self._require_processing_version()
        aoi = shape(geometry).centroid
        lat0, lon0 = aoi.y, aoi.x
        lat_pad = 10 / 111.32
        lon_pad = min(180.0, 10 / max(111.32 * math.cos(math.radians(lat0)), 1e-6))
        rows = self.connect()
        try:
            query = """SELECT s.*,m.month,m.groundwater_mbgl,
                m.valid_observation_count,m.qc_status,m.confidence,m.datatype_code
                FROM groundwater_stations s JOIN groundwater_monthly m USING(station_id)
                WHERE s.latitude BETWEEN ? AND ? AND s.longitude BETWEEN ? AND ?"""
            params = (lat0 - lat_pad, lat0 + lat_pad, lon0 - lon_pad, lon0 + lon_pad)
            if start_year is not None and end_year is not None:
                query += " AND m.month BETWEEN ? AND ?"
                params += (f"{start_year}-01", f"{end_year}-12")
            query += " ORDER BY m.month,s.station_code"
            data = [dict(r) for r in rows.execute(query, params)]
        finally:
            rows.close()
        for r in data:
            lat, lon = math.radians(r["latitude"]), math.radians(r["longitude"])
            a, b = math.radians(lat0), math.radians(lon0)
            r["distance_km"] = 6371 * 2 * math.asin(math.sqrt(math.sin((lat-a)/2)**2 + math.cos(a)*math.cos(lat)*math.sin((lon-b)/2)**2))
            elevation, depth = r["dem_elevation_m"], r["groundwater_mbgl"]
            if r["station_status"] != "active":
                status = "station_excluded"
            elif r["qc_status"] != "qc_approved" or depth is None or not math.isfinite(depth):
                status = "invalid_observation"
            elif r["elevation_status"] != "valid" or elevation is None or not math.isfinite(elevation):
                status = "missing_elevation"
            elif r["dem_vertical_datum"] not in (GEM15_VERTICAL_DATUM, "EGM96"):
                status = "invalid_datum"
            else:
                status = "valid"
            valid = status == "valid"
            r["groundwater_elevation_m"] = elevation - depth if valid else None
            r["conversion_status"] = status
        data = [row for row in data if row["distance_km"] <= 10]
        annual_station_values = []
        for station_id in {r["station_id"] for r in data if r["distance_km"] <= 10}:
            station_rows = [r for r in data if r["station_id"] == station_id and r["distance_km"] <= 10]
            for year in sorted({int(r["month"][:4]) for r in station_rows}):
                year_rows = [r for r in station_rows if int(r["month"][:4]) == year]
                elevations = [r["groundwater_elevation_m"] for r in year_rows if r["groundwater_elevation_m"] is not None and r["qc_status"] == "qc_approved"]
                if len(elevations) >= 9:
                    first = year_rows[0]
                    annual_station_values.append({"station_id":station_id,"station_code":first["station_code"],
                      "station_name":first["station_name"],"agency":first["agency"],"latitude":first["latitude"],
                      "longitude":first["longitude"],"year":year,
                      "groundwater_elevation_m":float(np.mean(elevations)) if len(elevations)>=9 else None,
                      "valid_elevation_months":len(elevations),
                      "dem_elevation_m":first["dem_elevation_m"],"dem_vertical_datum":first["dem_vertical_datum"]})
        monthly = []
        for month in sorted({r["month"] for r in data}):
            candidates = [r for r in data if r["month"] == month and r["groundwater_elevation_m"] is not None]
            chosen, radius = _idw_rows(candidates)
            for r in chosen:
                r["selection_radius_km"] = radius
            monthly.append({"month": month, "groundwater_elevation_idw": _idw_value(chosen, "groundwater_elevation_m"),
                            "stations_used": len(chosen), "selection_radius_km": radius,
                            "confidence": "No Data" if not chosen else "Low" if len(chosen)==1 else "Moderate" if len(chosen)<3 else "High"})
        change = _groundwater_change(monthly)
        if not include_audit:
            for row in data:
                row.pop("groundwater_mbgl")
        return {"monthly": monthly, "stations": data, "annual_station_values": annual_station_values,
                "change": change, "processing_version": GROUNDWATER_PROCESSING_VERSION,
                "aoi_reference": {"latitude":lat0,"longitude":lon0},
                "source": {"id": "india_wris_groundwater", "name": references.name("india_wris_groundwater"), "url": references.url("india_wris_groundwater"),
                           "method":"HGZ retained; GGZ sign converted; datatype-specific contradictory signs excluded."}}
