"""Loads and validates config/settings.toml (the single source of fixed variables)."""
from __future__ import annotations
import copy, hashlib, json, math, re, tomllib
import os
from pathlib import Path
from types import SimpleNamespace
from pyproj import CRS

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "config" / "settings.toml"
# Environment variables (or .env entries) that override [paths] in settings.toml
PATH_ENV = {"DATA_DIR": "data_dir", "CACHE_DIR": "cache_dir", "RUN_LOGS_DIR": "run_logs_dir"}
TMP_MAX_AGE_SECONDS = 6 * 3600   # leftovers in <data_dir>/tmp older than this are removed at startup

DEFAULT_AGRI_SEASONS = {"kharif": [6, 7, 8, 9, 10], "rabi": [11, 12, 1, 2], "zaid": [3, 4, 5]}

class SettingsError(ValueError): pass

def _ns(x):
    if isinstance(x, dict): return SimpleNamespace(**{k: _ns(v) for k, v in x.items()})
    return x

def _merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict): _merge(a[k], v)
        else: a[k] = v
    return a

def region_bounds_lonlat(region: dict):
    if region.get("bounds_lonlat"): return tuple(float(x) for x in region["bounds_lonlat"])
    lon, lat = region["center_lonlat"]; half = region["size_km"] / 2
    dlat = half / 111.32; dlon = half / (111.32 * math.cos(math.radians(lat)))
    return (lon - dlon, lat - dlat, lon + dlon, lat + dlat)

class Settings:
    paths: SimpleNamespace
    cache: SimpleNamespace
    region: SimpleNamespace
    data_source: SimpleNamespace
    grid: SimpleNamespace
    ndvi: SimpleNamespace
    classification: SimpleNamespace
    processing: SimpleNamespace
    limits: SimpleNamespace
    export: SimpleNamespace
    server: SimpleNamespace
    water: SimpleNamespace
    map: SimpleNamespace

    def __init__(self, raw: dict, root: Path = ROOT):
        self.raw, self.root = raw, root
        for k, v in raw.items(): setattr(self, k, _ns(v) if isinstance(v, dict) else v)
        self.seasons = {k: list(v) for k, v in raw["seasons"].items()}
        # Kharif, Rabi, Zaid in that order; the agricultural year starts in the first month of the first season.
        self.agri_seasons = {k: list(v) for k, v in (raw.get("agri_seasons") or DEFAULT_AGRI_SEASONS).items()}
        self.basemaps = list(raw["basemaps"])
        self.bounds_lonlat = region_bounds_lonlat(raw["region"])
        self.processing_bounds_lonlat = self.bounds_lonlat
        self.india_geometry = None
        self.india_bounds_lonlat: tuple[float, float, float, float] | None = None
        self._validate()

    def _validate(self):
        def need(cond, msg):
            if not cond: raise SettingsError("settings.toml: " + msg)
        try: CRS.from_user_input(self.grid.crs)
        except Exception: raise SettingsError(f"settings.toml: grid.crs '{self.grid.crs}' is not a valid CRS")
        need(self.grid.pixel_size > 0, "grid.pixel_size must be > 0")
        need(self.data_source.provider == "gee", "data_source.provider must be gee")
        need(bool(getattr(self.data_source, "gee_project_id", "") or os.getenv("GEE_PROJECT_ID")),
             "GEE provider requires GEE_PROJECT_ID (in .env or the environment) or data_source.gee_project_id")
        need(self.cache.mode == "sparse", "cache.mode must be sparse")
        need(self.grid.crs == "EPSG:7755", "grid.crs must be EPSG:7755 for the India processing grid")
        need(len(self.grid.origin_m) == 2 and all(math.isfinite(float(v)) for v in self.grid.origin_m), "grid.origin_m must contain two finite metre coordinates")
        need(re.fullmatch(r"india_epsg7755_10m_v\d+", self.grid.version) is not None,
             "grid.version must use the india_epsg7755_10m_vN format; bump N for incompatible grid changes")
        need(float(self.grid.pixel_size) == 10 and float(self.grid.cell_size_m) == 1000, "India grid uses 10 m pixels and fixed 1000 m cells")
        need(bool(self.region.boundary_file), "region.boundary_file must identify the India support GeoPackage")
        need(self.boundary_path.is_file(), f"region.boundary_file does not exist: {self.region.boundary_file}")
        w, s, e, n = self.bounds_lonlat
        need(-180 <= w < e <= 180 and -90 <= s < n <= 90, "region bounds are not a valid W,S,E,N lon/lat box")
        need(self.data_source.start_year >= 2017, "data_source.start_year must be >= 2017 (Sentinel-2 L2A coverage)")
        water = self.water
        need(water.start_year >= 2017, "water.start_year must be >= 2017")
        need(0 <= water.prob_threshold <= 1, "water.prob_threshold must be within [0, 1]")
        need(0 <= water.freq_threshold <= 1, "water.freq_threshold must be within [0, 1]")
        need(water.min_monthly_observations >= 1, "water.min_monthly_observations must be >= 1")
        need(1 <= water.min_seasonal_valid_months <= 4, "water.min_seasonal_valid_months must be between 1 and 4")
        need(water.min_annual_valid_seasons in (1, 2, 3, 4), "water.min_annual_valid_seasons must be between 1 and 4")
        need(0 < self.data_source.max_cloud_percent <= 100, "data_source.max_cloud_percent must be in (0,100]")
        need(self.data_source.valid_scl_classes and all(0 <= c <= 11 for c in self.data_source.valid_scl_classes), "data_source.valid_scl_classes must be SCL codes 0-11")
        c = self.classification
        from .core import RULES
        need(getattr(c, "rule", "max_count") in RULES, f"classification.rule must be one of {', '.join(RULES)}")
        need(all(isinstance(getattr(c, k), (int, float)) for k in ("max_ndvi_threshold", "amplitude_threshold", "min_ndvi_threshold")), "classification thresholds must be numbers")
        need(int(c.min_high_ndvi_observations) >= 1, "classification.min_high_ndvi_observations must be >= 1")
        used = [m for ms in self.seasons.values() for m in ms]
        need(all(1 <= m <= 12 for m in used) and len(used) == len(set(used)), "seasons: months must be 1-12 and appear in at most one season")
        agri = [m for ms in self.agri_seasons.values() for m in ms]
        need(list(self.agri_seasons) == ["kharif", "rabi", "zaid"], "agri_seasons must list kharif, rabi and zaid, in that order")
        need(all(ms for ms in self.agri_seasons.values()) and all(isinstance(m, int) and 1 <= m <= 12 for m in agri)
             and len(agri) == len(set(agri)), "agri_seasons: months must be 1-12 and appear in at most one season")
        need(self.processing.chunk_size >= 64, "processing.chunk_size must be >= 64")
        need(self.limits.max_aoi_km2 > 0, "limits.max_aoi_km2 must be > 0")
        ids = [b["id"] for b in self.basemaps]
        need(ids and self.map.default_basemap in ids, "map.default_basemap must match a [[basemaps]] id")
        zooms = {b["id"]: b.get("max_zoom") for b in self.basemaps}
        for b in self.basemaps:
            fb = b.get("zoom_fallback")
            if fb is not None:
                need(fb in ids and fb != b["id"] and zooms[fb] > b["max_zoom"],
                     f"basemaps.{b['id']}.zoom_fallback must name another [[basemaps]] id with a higher max_zoom")

    # ---- paths
    @property
    def data_dir(self) -> Path:   # [paths] data_dir, or the DATA_DIR environment variable
        p = Path(self.paths.data_dir); return p if p.is_absolute() else (self.root / p)
    @property
    def db_path(self): return self.data_dir / "database" / "terrapulse.sqlite"
    @property
    def database(self):
        """Where analyses, jobs and caches are indexed: DATABASE_URL (PostgreSQL) if set, else the SQLite file."""
        from .dbconn import database_target
        return database_target(self.db_path)
    @property
    def worker_wake_path(self):
        """Touched when a job is queued so an idle worker starts it at once (see worker.py)."""
        return self.data_dir / "database" / "worker.wake"
    @property
    def boundary_path(self):
        p = Path(self.region.boundary_file); return p if p.is_absolute() else self.root / p

    def load_india_boundary(self):
        if self.india_geometry is None:
            from .boundaries import load_india_geometry
            self.india_geometry = load_india_geometry(self.boundary_path)
            west, south, east, north = self.india_geometry.bounds
            self.india_bounds_lonlat = (west, south, east, north)
        return self.india_geometry
    def _path_setting(self, key: str, default: Path) -> Path:
        value = getattr(self.paths, key, None)
        if not value: return default
        p = Path(value); return p if p.is_absolute() else (self.root / p)
    @property
    def cache_dir(self) -> Path:
        """Rebuildable caches (e.g. repaired soil/aquifer polygons). Default <data_dir>/cache."""
        return self._path_setting("cache_dir", self.data_dir / "cache")
    @property
    def tmp_dir(self) -> Path:
        """Short-lived staging files (GEE downloads, download ZIPs). Swept at startup."""
        return self.data_dir / "tmp"
    @property
    def run_logs_dir(self) -> Path:
        """Per-run markdown reports. Default <project>/run_logs."""
        return self._path_setting("run_logs_dir", self.root / "run_logs")
    def sweep_tmp(self, max_age_seconds: float = TMP_MAX_AGE_SECONDS) -> int:
        """Delete files in tmp_dir older than max_age_seconds (leftovers of killed processes). Returns the count."""
        import shutil, time
        cutoff, removed = time.time() - max_age_seconds, 0
        if not self.tmp_dir.is_dir(): return 0
        for entry in self.tmp_dir.iterdir():
            try:
                if entry.stat().st_mtime >= cutoff: continue
                shutil.rmtree(entry) if entry.is_dir() else entry.unlink()
                removed += 1
            except OSError:
                pass
        return removed
    @property
    def analyses_dir(self): return self.data_dir / "analyses"
    @property
    def logs_dir(self): return self.data_dir / "logs"
    def ensure_dirs(self):
        for d in ("database", "store", "analyses", "logs"): (self.data_dir / d).mkdir(parents=True, exist_ok=True)
        return self

    @property
    def store_hash(self) -> str:
        """Identifies everything that determines the stored pixel values. start_year only sets the time axis (checked separately)."""
        ds = {k: v for k, v in self.raw["data_source"].items() if k != "start_year"}
        # The Earth Engine project selects billing/auth context, not pixel values.
        ds.pop("gee_project_id", None)
        ds["processing_version"] = "gee_monthly_metrics_v1"
        boundary_stat = self.boundary_path.stat()
        processing = self.raw["processing"]
        blob = {"grid": self.raw["grid"],
                "bounds": "india_boundary",
                "boundary": {"path": str(self.boundary_path.resolve()), "size": boundary_stat.st_size, "mtime_ns": boundary_stat.st_mtime_ns},
                "data_source": ds, "ndvi": self.raw["ndvi"],
                "processing": {"partial_coverage_below": processing["partial_coverage_below"]}}
        return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()[:16]

    @property
    def water_store_hash(self) -> str:
        """Version monthly Dynamic World source metrics independently of classification thresholds."""
        from .water import SOURCE_PROCESSING_VERSION, WATER_COLLECTION

        boundary_stat = self.boundary_path.stat()
        blob = {
            "grid": self.raw["grid"],
            "bounds": "india_boundary",
            "boundary": {
                "path": str(self.boundary_path.resolve()),
                "size": boundary_stat.st_size,
                "mtime_ns": boundary_stat.st_mtime_ns,
            },
            "source": {
                "provider": "gee",
                "collection": WATER_COLLECTION,
                "processing_version": SOURCE_PROCESSING_VERSION,
            },
        }
        return hashlib.sha256(json.dumps(blob, sort_keys=True).encode()).hexdigest()[:16]

    def thresholds(self, saved: dict | None = None):
        """Classification thresholds: current settings, or `saved` (a saved analysis's settings.classification).
        A saved classification without a rule predates the rule setting and used the amplitude rule."""
        from .core import LEGACY_RULE, Thresholds
        if saved is None:
            c = self.classification; rule = str(getattr(c, "rule", "max_count"))
        else:
            c = SimpleNamespace(**{**vars(self.classification), **saved}); rule = str(saved.get("rule", LEGACY_RULE))
        return Thresholds(c.max_ndvi_threshold, c.amplitude_threshold, c.min_ndvi_threshold, int(c.min_high_ndvi_observations),
                          self.ndvi.high_ndvi_threshold, bool(c.require_min_ndvi), rule)

    def public(self) -> dict:
        self.load_india_boundary()
        from .boundaries import load_india_display_geometry
        from shapely.geometry import mapping
        display_boundary = load_india_display_geometry(self.data_dir, self.boundary_path)
        if self.india_bounds_lonlat is None:
            raise RuntimeError("India boundary bounds were not initialized")
        w, s, e, n = self.india_bounds_lonlat; pf = self.region.map_padding_fraction; dx, dy = (e - w) * pf, (n - s) * pf
        return {"crs": self.grid.crs, "pixel_size": self.grid.pixel_size, "grid_version": self.grid.version, "grid_origin_m": list(self.grid.origin_m), "region_bounds": [w, s, e, n],
                "india_boundary": mapping(display_boundary.simplify(0.01, preserve_topology=True)),
                "nav_bounds": [max(-180, w - dx), max(-85, s - dy), min(180, e + dx), min(85, n + dy)],
                "basemaps": self.basemaps, "default_basemap": self.map.default_basemap,
                "classification": self.raw["classification"], "seasons": self.seasons, "agri_seasons": self.agri_seasons, "max_aoi_km2": self.limits.max_aoi_km2,
                "start_year": self.data_source.start_year, "water_start_year": self.water.start_year,
                "max_cloud_percent": self.data_source.max_cloud_percent,
                "source": {"provider": "gee", "collection": self.data_source.gee_collection}}

def load(path: Path | None = None, overrides: dict | None = None) -> Settings:
    path = Path(path or DEFAULT_PATH)
    if not path.is_file(): raise SettingsError(f"settings file not found: {path}")
    # Load provider selectors and DATABASE_URL from the local dotenv file. Google credential
    # material remains managed by ADC or GOOGLE_APPLICATION_CREDENTIALS.
    env_path = path.resolve().parents[1] / ".env"
    if env_path.is_file():
        for line in env_path.read_text(encoding="utf8").splitlines():
            key, sep, value = line.strip().partition("=")
            if sep and key.strip() in ("GEE_PROJECT_ID", "GOOGLE_APPLICATION_CREDENTIALS", "DATABASE_URL", *PATH_ENV):
                os.environ.setdefault(key.strip(), value.strip().strip("\"'"))
    try: raw = tomllib.loads(path.read_text(encoding="utf8"))
    except tomllib.TOMLDecodeError as e: raise SettingsError(f"settings.toml has a syntax error: {e}")
    # Deployment overrides for where TerraPulse writes. An explicit `overrides` path still wins (tests use it).
    explicit = (overrides or {}).get("paths") or {}
    for env_name, key in PATH_ENV.items():
        if os.getenv(env_name) and key not in explicit:
            raw.setdefault("paths", {})[key] = os.environ[env_name]
    if overrides: _merge(raw, copy.deepcopy(overrides))
    missing = [k for k in ("paths", "region", "grid", "cache", "data_source", "ndvi", "classification", "seasons", "processing", "limits", "export", "server", "map", "basemaps") if k not in raw]
    if missing: raise SettingsError("settings.toml is missing section(s): " + ", ".join(missing))
    return Settings(raw)
