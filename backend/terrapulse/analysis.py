"""An analysis = pure, local computation on the downloaded store for a user-chosen AOI and year range. No network access."""
from __future__ import annotations
import csv, datetime as dt, io, json, logging, os, shutil, time, uuid, zipfile
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
import numpy as np, rasterio
from rasterio import features
from rasterio.enums import Resampling
from shapely.geometry import shape, mapping, box
from shapely import set_precision
from pyproj import Geod
from . import __version__
from .core import classify, from_i16, CLASS_VEG, CLASS_NODATA
from .db import hash_json
from .dates import current_label
from .render import ANNUAL_CATEGORY_ITEMS, annual_category_layer, class_layer, to_png_mercator
from .run_logging import RunLogger

log = logging.getLogger("terrapulse.analysis")
HAVE = ("valid", "partial", "all_invalid")           # months whose arrays hold data
VALID_DATA = ("valid", "partial")
class AnalysisError(ValueError): pass
class JobCancelled(RuntimeError): pass

def normalize_aoi(geometry: dict):
    try: g = shape(geometry)
    except Exception: raise AnalysisError("Could not read the area geometry")
    if g.is_empty or not g.is_valid: raise AnalysisError("The area is empty or invalid (e.g. its outline crosses itself). Redraw it.")
    if g.geom_type not in ("Polygon", "MultiPolygon"): raise AnalysisError("The area must be a polygon")
    g = set_precision(g, 1e-6); return mapping(g), hash_json(mapping(g)), list(g.bounds)

@dataclass
class Ctx:
    window: tuple; transform: object; mask: np.ndarray; row_area: np.ndarray; area_km2: float; clipped: bool; crs: str

    def wsum(self, a, where=None):
        m = self.mask if where is None else (self.mask & where)
        return float(a.sum(axis=1, dtype=np.float64, where=m) @ self.row_area)

def prepare(S, grid, geometry) -> Ctx:
    inter = supported_aoi(S, grid, geometry)
    gg = grid.to_grid(inter)
    r0, r1, c0, c1 = grid.window_for_bounds(gg.bounds); tr = grid.window_transform(r0, c0)
    mask = features.geometry_mask([mapping(gg)], (r1 - r0, c1 - c0), tr, invert=True)
    if not mask.any(): mask = features.geometry_mask([mapping(gg)], (r1 - r0, c1 - c0), tr, invert=True, all_touched=True)
    row_area = grid.row_area_km2(r0, r1, c0, c1); raster_area = float(mask.sum(axis=1) @ row_area)
    area = abs(Geod(ellps="WGS84").geometry_area_perimeter(inter)[0]) / 1e6
    if area > S.limits.max_aoi_km2: raise AnalysisError(f"The area is {area:,.0f} km2; the limit is {S.limits.max_aoi_km2:,} km2")
    original = shape(geometry)
    clipped = inter.area < original.area * (1 - 1e-6)
    return Ctx((r0, r1, c0, c1), tr, mask, row_area, raster_area, clipped, grid.crs)

def supported_aoi(S, grid, geometry):
    from .boundaries import load_india_geometry
    g = shape(geometry); india = load_india_geometry(S.boundary_path)
    inter = g.intersection(india).intersection(box(*grid.bounds_lonlat))
    if inter.is_empty or inter.area == 0: raise AnalysisError("The selected area is outside the downloaded region.")
    polys = [p for p in getattr(inter, "geoms", [inter]) if p.geom_type in ("Polygon", "MultiPolygon")]
    from shapely.ops import unary_union; inter = unary_union(polys)
    return inter

def season_of(S, month):
    for name, ms in S.seasons.items():
        if month in ms: return name
    return None

def year_months(year, today=None):
    last = current_label(today); return [f"{year}-{m:02d}" for m in range(1, 13) if f"{year}-{m:02d}" <= last]

def month_arrays(store, th, label, ctx):
    d = store.read_all(label, ctx.window); mx, mn = from_i16(d["max_ndvi"]), from_i16(d["min_ndvi"])
    cls, _ = classify(mx, mn, d["n_valid"], d["n_above"], th)
    return cls, mx, mn, d["n_valid"], d["n_above"]


def missing_data_reason(statuses, warnings=None, no_aoi_observations=False):
    if no_aoi_observations and any(status in ("valid", "partial") for status in statuses):
        return "Imagery was processed, but no valid observations intersected the selected area."
    if "failed" in statuses:
        reasons = []
        for warning in warnings or []:
            if warning.get("reason") and warning["reason"] not in reasons:
                reasons.append(warning["reason"])
        return "; ".join(reasons[:2]) or "Imagery retrieval or processing failed."
    if statuses and all(status == "no_imagery" for status in statuses):
        return "No imagery was published for this period."
    if statuses and all(status in ("no_imagery", "all_invalid") for status in statuses):
        return "No usable imagery: scenes were absent or all observations were cloud/quality masked."
    if statuses and all(status == "not_downloaded" for status in statuses):
        return "Imagery has not been processed for this period."
    if "not_downloaded" in statuses:
        return "Some imagery for this period has not been processed."
    return "No valid imagery observations are available for this period."


def new_season_acc(shape):
    return {"max_ndvi": np.full(shape, np.nan, np.float32), "min_ndvi": np.full(shape, np.nan, np.float32),
            "n_valid": np.zeros(shape, np.uint16), "n_above": np.zeros(shape, np.uint16),
            "vegetation_months": np.zeros(shape, np.uint8), "valid_months": np.zeros(shape, np.uint8)}


def add_season_month(acc, cls, mx, mn, n_valid, n_above):
    np.fmax(acc["max_ndvi"], mx, out=acc["max_ndvi"])
    np.fmin(acc["min_ndvi"], mn, out=acc["min_ndvi"])
    acc["n_valid"] += n_valid
    acc["n_above"] += n_above
    acc["vegetation_months"] += cls == CLASS_VEG
    acc["valid_months"] += cls != CLASS_NODATA


def season_class(acc, th):
    cls, _ = classify(acc["max_ndvi"], acc["min_ndvi"], acc["n_valid"], acc["n_above"], th)
    return cls


def season_arrays(store, th, labels, statuses, shape, ctx):
    acc = new_season_acc(shape)
    for label in labels:
        if statuses.get(label) in HAVE:
            cls, mx, mn, n_valid, n_above = month_arrays(store, th, label, ctx)
            add_season_month(acc, cls, mx, mn, n_valid, n_above)
    return acc


def annual_category_map(season_accs, th):
    accs = list(season_accs.values())
    if not accs: raise AnalysisError("No seasons are configured")
    shape = accs[0]["valid_months"].shape
    known = np.zeros(shape, np.uint8)
    vegetation = np.zeros(shape, np.uint8)
    for acc in accs:
        cls = season_class(acc, th)
        observed = cls != CLASS_NODATA
        known += observed
        vegetation += cls == CLASS_VEG
    categories = np.full(shape, CLASS_NODATA, np.uint8)
    categories[known > 0] = vegetation[known > 0]
    return categories


def annual_categories_from_store(S, store, th, year, statuses, shape, ctx, today=None):
    months = set(year_months(int(year), today))
    return annual_category_map({
        name: season_arrays(
            store, th, [f"{year}-{month:02d}" for month in season_months if f"{year}-{month:02d}" in months],
            statuses, shape, ctx,
        )
        for name, season_months in S.seasons.items()
    }, th)


ANNUAL_CATEGORIES_DIR = "annual_categories"


def annual_categories_path(S, analysis_id: str, year: int) -> Path:
    """Saved 0-4 vegetated-season map for one year of a vegetation analysis (reused by crop intensity)."""
    return S.analyses_dir / analysis_id / ANNUAL_CATEGORIES_DIR / f"{int(year)}.npy"


def save_annual_categories(S, analysis_id: str, year: int, categories: np.ndarray) -> None:
    path = annual_categories_path(S, analysis_id, year)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.stem}.partial.npy")
    np.save(temporary, np.ascontiguousarray(categories, dtype=np.uint8), allow_pickle=False)
    os.replace(temporary, path)


def load_annual_categories(S, analysis_id: str, year: int, shape) -> np.ndarray | None:
    """The saved map, or None when it is missing or does not match the AOI raster window."""
    path = annual_categories_path(S, analysis_id, year)
    try:
        values = np.load(path, allow_pickle=False)
    except (OSError, ValueError):
        return None
    return values if values.shape == tuple(shape) and values.dtype == np.uint8 else None


def compute(S, grid, store, geometry, y0, y1, progress=lambda *a: None, today=None, statuses=None,
            on_annual_categories=None):
    th, ctx = S.thresholds(), prepare(S, grid, geometry)
    months_db = {label: {"month": label, "status": status, "warnings": "[]"}
                 for label, status in (statuses or {}).items()}
    all_months = [m for y in range(y0, y1 + 1) for m in year_months(y, today)]; total = len(all_months); n = 0
    if not any(months_db.get(m, {}).get("status") in HAVE + ("no_imagery",) for m in all_months):
        raise AnalysisError("No processed imagery is available for these years. Choose a period with completed months or retry when the data source is available.")
    monthly, seasonal, annual = [], [], []; px_total = ctx.wsum(np.ones(ctx.mask.shape, np.uint8))
    for year in range(y0, y1 + 1):
        shp = ctx.mask.shape; a_veg = np.zeros(shp, np.uint8); a_val = np.zeros(shp, np.uint8)
        s_acc = {k: {**new_season_acc(shp), "expected": 0} for k in S.seasons}
        for label in year_months(year, today):
            n += 1; progress("months", n, total, label); st = months_db.get(label); status = st["status"] if st else "not_downloaded"
            acc = s_acc.get(season_of(S, int(label[5:])))
            if acc is not None: acc["expected"] += 1
            warnings = json.loads(st["warnings"]) if st and st.get("warnings") else []
            row = {"month": label, "status": status, "vegetation_km2": None, "observed_pct": 0.0, "mean_valid_obs": None}
            if status in HAVE:
                cls, mx, mn, nv, nh = month_arrays(store, th, label, ctx); obs = cls != CLASS_NODATA
                row["observed_pct"] = round(100 * ctx.wsum(obs.astype(np.uint8)) / px_total, 2)
                if obs[ctx.mask].any():
                    row["vegetation_km2"] = round(ctx.wsum(cls == CLASS_VEG), 4)
                    row["mean_valid_obs"] = round(ctx.wsum(nv, obs) / ctx.wsum(obs.astype(np.uint8), obs), 2)
                a_val += obs; a_veg += (cls == CLASS_VEG)
                if acc is not None:
                    add_season_month(acc, cls, mx, mn, nv, nh)
            if row["vegetation_km2"] is None:
                row["status_reason"] = missing_data_reason([status], warnings, no_aoi_observations=status in HAVE)
            monthly.append(row)
        obs_a = a_val > 0; n_obs = ctx.wsum(obs_a.astype(np.uint8), obs_a)
        annual.append({"year": year, "vegetation_months_mean": round(ctx.wsum(a_veg, obs_a) / n_obs, 2) if n_obs else None,
                       "valid_months_mean": round(ctx.wsum(a_val, obs_a) / n_obs, 2) if n_obs else None,
                       "observed_pct": round(100 * n_obs / px_total, 2), "months_available": sum(1 for r in monthly if r["month"].startswith(str(year)) and r["status"] in HAVE)})
        annual_categories = annual_category_map(s_acc, th)
        if on_annual_categories is not None:
            on_annual_categories(year, annual_categories)
        annual_known = annual_categories != CLASS_NODATA
        n_known = ctx.wsum(annual_known.astype(np.uint8), annual_known)
        if not n_known:
            year_rows = [month for month in monthly if month["month"].startswith(f"{year}-")]
            annual[-1]["status_reason"] = missing_data_reason([month["status"] for month in year_rows])
        category_areas = {item["key"]: round(ctx.wsum((annual_categories == item["value"]).astype(np.uint8)), 4)
                          for item in ANNUAL_CATEGORY_ITEMS}
        category_areas["no_data_km2"] = round(ctx.wsum((annual_categories == CLASS_NODATA).astype(np.uint8)), 4)
        annual[-1].update(category_areas)
        annual[-1]["vegetation_seasons_mean"] = round(ctx.wsum(annual_categories, annual_known) / n_known, 2) if n_known else None
        for name, acc in s_acc.items():
            exp = acc["expected"]
            if exp == 0: continue
            valid_months = acc["valid_months"]; vegetation_months = acc["vegetation_months"]
            obs_s = valid_months > 0; n_s = ctx.wsum(obs_s.astype(np.uint8), obs_s)
            row = {"year": year, "season": name, "vegetation_km2": None, "vegetation_share": None, "completeness_pct": 0.0}
            if n_s:
                cls = season_class(acc, th)
                row["vegetation_km2"] = round(ctx.wsum((cls == CLASS_VEG).astype(np.uint8)), 4)
                row["vegetation_share"] = round(ctx.wsum(vegetation_months, obs_s) / ctx.wsum(valid_months, obs_s), 4)
                row["completeness_pct"] = round(100 * ctx.wsum(valid_months) / (exp * px_total), 1)
            else:
                season_months = S.seasons[name]
                season_rows = [month for month in monthly if month["month"].startswith(f"{year}-")
                               and int(month["month"][5:]) in season_months]
                row["status_reason"] = missing_data_reason(
                    [month["status"] for month in season_rows],
                    no_aoi_observations=any(month["status"] in HAVE for month in season_rows),
                )
            seasonal.append(row)
    return {"aoi": {"area_km2": round(ctx.area_km2, 3), "clipped_to_region": ctx.clipped, "pixels": int(ctx.mask.sum())},
            "years": [y0, y1], "monthly": monthly, "seasonal": seasonal, "annual": annual,
            "coverage": {"months_expected": total, "months_with_data": sum(1 for r in monthly if r["status"] in HAVE), "months_not_downloaded": [r["month"] for r in monthly if r["status"] == "not_downloaded"]}}, ctx


def metadata_doc(S, store, row, result):
    products = {}
    for product in store.aoi_products(json.loads(row["geometry"]), [month["month"] for month in result["monthly"]]):
        record = products.setdefault(product["month"], {"scene_ids": set(), "warnings": [], "processed_at": None})
        record["scene_ids"].update(json.loads(product["scene_ids"] or "[]"))
        record["warnings"].extend(json.loads(product["warnings"] or "[]"))
        record["processed_at"] = max(record["processed_at"] or "", product["processed_at"] or "")
    months = []
    for month in result["monthly"]:
        record = products.get(month["month"], {})
        months.append({"month": month["month"], "status": month["status"],
                       "scene_ids": sorted(record.get("scene_ids", ())),
                       "warnings": record.get("warnings", []),
                       "processed_at": record.get("processed_at")})
    return {"analysis": {"id": row["id"], "created": row["created"], "years": result["years"], "aoi": json.loads(row["geometry"]), "aoi_summary": result["aoi"]},
            "software": {"terrapulse": __version__}, "store": {"hash": S.store_hash, "crs": S.grid.crs, "pixel_size": S.grid.pixel_size, "attrs": dict(store.g.attrs)},
            "settings": S.raw, "stored_months": months,
            "definitions": {"vegetation": "Rule-based indicator (see settings.classification), not a validated land-cover class.",
                            "vegetation_km2": "Area of pixels classified as vegetation; projected EPSG:7755 pixel areas are corrected using local projection scale factors.",
                            "observed_pct": "Share of AOI area with at least one valid (cloud-free) observation in that month.",
                            "seasonal_vegetation_km2": "Area classified as vegetation by applying the monthly classification rule to the season's combined monthly metrics (highest max NDVI, summed observation counts).",
                            "vegetation_share": "Mean share of valid months classified as vegetation; descriptive statistic, separate from the seasonal vegetation classification.",
                            "vegetation_months_mean": "Mean number of monthly vegetation classifications per observed pixel.",
                            "vegetation_seasons_mean": "Mean number of seasons classified as vegetation among pixels with at least one known season.",
                            "annual_category_areas": "Area by the number of seasons classified as vegetation. Seasons without valid observations are ignored; pixels with no known season are no-data."}}


# ------------------------------------------------------------------------------------ source provenance
SOURCE_COVERAGE_FORMAT = "image-sets-v1"
_SOURCE_SET_FIELDS = ("source_image_ids", "source_date_start", "source_date_end", "source_image_count")
_SOURCE_ROW_COLUMNS = ["cell_id", "month", "status", "image_set", "processed_at"]


def pack_source_coverage(items: list[dict]) -> dict:
    """Store which source images made each cell-month without repeating them: neighbouring cells of a month
    usually share the same images, so each distinct image list (with its dates and count) is stored once in
    image_sets and each cell-month row points at it by index. unpack_source_coverage restores every item."""
    sets, index, rows = [], {}, []
    for item in items:
        key = json.dumps([item.get(field) for field in _SOURCE_SET_FIELDS], default=str)
        if key not in index:
            index[key] = len(sets)
            sets.append({field: item.get(field) for field in _SOURCE_SET_FIELDS})
        rows.append([item["cell_id"], item["month"], item["status"], index[key], item.get("processed_at")])
    return {"format": SOURCE_COVERAGE_FORMAT,
            "description": "One row per 1 km cell and month; image_set indexes image_sets, the source images "
                           "(with their date range and count) that produced that cell-month.",
            "image_sets": sets, "columns": _SOURCE_ROW_COLUMNS, "rows": rows}


def unpack_source_coverage(coverage) -> list[dict]:
    """One dict per cell-month, from a packed record or the older per-item list."""
    if isinstance(coverage, list):
        return coverage
    sets = coverage["image_sets"]
    items = []
    for row in coverage["rows"]:
        values = dict(zip(coverage["columns"], row))
        items.append({"cell_id": values["cell_id"], "month": values["month"], "status": values["status"],
                      **sets[values["image_set"]], "processed_at": values["processed_at"]})
    return items


# ---------------------------------------------------------------------------------------------- layers
def analysis_thresholds(S, analysis_id: str):
    """The thresholds a saved vegetation analysis was computed with, so its maps, exports and crop intensity
    match its saved statistics after the settings change. Current settings if the analysis has no metadata."""
    try:
        meta = json.loads((S.analyses_dir / analysis_id / "metadata.json").read_text(encoding="utf-8"))
        saved = meta["settings"]["classification"]
    except (OSError, ValueError, KeyError, TypeError):
        return S.thresholds()
    return S.thresholds(saved)


def layer_image(S, store, ctx, layer, statuses, today=None, th=None):
    th = th or S.thresholds(); kind, _, arg = layer.partition(":")
    shp = ctx.mask.shape
    def need(label):
        if statuses.get(label) not in VALID_DATA: raise AnalysisError(f"No data for {label}")
    if kind == "class": need(arg); cls, _, _, _, _ = month_arrays(store, th, arg, ctx); rgba, lg = class_layer(cls, f"Monthly Vegetation")
    elif kind in ("season", "annual"):
        if kind == "season": y, name = arg.split("-"); months = [f"{y}-{m:02d}" for m in S.seasons[name]]
        else: y = arg; months = year_months(int(arg), today)
        if kind == "season":
            acc = season_arrays(store, th, months, statuses, shp, ctx)
            if not acc["valid_months"].any(): raise AnalysisError("No valid data in this period")
            rgba, lg = class_layer(season_class(acc, th), f"Seasonal Vegetation")
        else:
            categories = annual_categories_from_store(S, store, th, y, statuses, shp, ctx, today)
            if not np.any(categories != CLASS_NODATA): raise AnalysisError("No valid data in this period")
            rgba, lg = annual_category_layer(categories, f"Vegetation Intensity")
    else: raise AnalysisError(f"unknown layer '{layer}'")
    rgba[~ctx.mask] = 0; return rgba, lg

def render_layer(S, store, ctx, layer, statuses, today=None, th=None):
    rgba, lg = layer_image(S, store, ctx, layer, statuses, today, th); png, b = to_png_mercator(rgba, ctx.crs, ctx.transform); return png, b, lg

def layer_catalog(S, result, today=None):
    st = {m["month"]: m["status"] for m in result["monthly"]}
    y0, y1 = result["years"]
    months = [m for y in range(y0, y1 + 1) for m in year_months(y, today) if st.get(m) in VALID_DATA]
    years = sorted({int(m[:4]) for m in months}); return {"months": months, "years": years, "seasons": [f"{y}-{s}" for y in years for s in S.seasons]}


# ---------------------------------------------------------------------------------------------- export
def write_tif(path, arr, ctx, nodata, desc):
    prof = dict(driver="GTiff", height=arr.shape[0], width=arr.shape[1], count=1, dtype=arr.dtype, crs=ctx.crs, transform=ctx.transform, nodata=nodata, tiled=True,
                blockxsize=256, blockysize=256, compress="DEFLATE", predictor=3 if arr.dtype.kind == "f" else 2, BIGTIFF="IF_SAFER")
    with rasterio.open(path, "w", **prof) as d:
        d.write(arr, 1); d.set_band_description(1, desc)
        if min(arr.shape) >= 512: d.build_overviews([2, 4, 8], Resampling.nearest if arr.dtype.kind != "f" else Resampling.average)

def csv_text(rows):
    if not rows: return ""
    fieldnames = list(dict.fromkeys(key for row in rows for key in row))
    b = io.StringIO(); w = csv.DictWriter(b, fieldnames=fieldnames); w.writeheader(); w.writerows(rows); return b.getvalue()

def build_export(S, db, store, grid, aid, progress=lambda *a: None, today=None):
    row = db.get_analysis(aid); out = S.analyses_dir / aid; result = json.loads((out / "result.json").read_text())
    ctx = prepare(S, grid, json.loads(row["geometry"])); th = analysis_thresholds(S, aid); y0, y1 = result["years"]
    st = {m["month"]: m["status"] for m in result["monthly"]}
    work = out / "bundle"; shutil.rmtree(work, ignore_errors=True); (work / "rasters").mkdir(parents=True)
    (work / "monthly.csv").write_text(csv_text(result["monthly"])); (work / "seasonal.csv").write_text(csv_text(result["seasonal"])); (work / "annual.csv").write_text(csv_text(result["annual"]))
    (work / "metadata.json").write_text((out / "metadata.json").read_text()); (work / "aoi.geojson").write_text(json.dumps({"type": "Feature", "properties": {"analysis": aid}, "geometry": json.loads(row["geometry"])}))
    jobs = []
    for y in range(y0, y1 + 1): jobs.append(("annual", y)); jobs += [("season", f"{y}-{s}") for s in S.seasons]
    if S.export.include_monthly_rasters: jobs += [("month", m) for y in range(y0, y1 + 1) for m in year_months(y, today) if st.get(m) in VALID_DATA]
    shp = ctx.mask.shape
    for i, (kind, arg) in enumerate(jobs, 1):
        progress(i, len(jobs), f"{kind} {arg}")
        if kind == "month":
            cls, _, _, _, _ = month_arrays(store, th, arg, ctx); cls = np.where(ctx.mask, cls, CLASS_NODATA).astype(np.uint8); write_tif(work / "rasters" / f"vegetation_class_{arg}.tif", cls, ctx, 255, f"0 non-veg, 1 veg, 255 no data ({arg})"); continue
        if kind == "season":
            months = [f"{arg.split('-')[0]}-{m:02d}" for m in S.seasons[arg.split("-")[1]]]
            acc = season_arrays(store, th, months, st, ctx.mask.shape, ctx)
            if not acc["valid_months"].any(): continue
            cls = np.where(ctx.mask, season_class(acc, th), CLASS_NODATA).astype(np.uint8)
            stem = arg.replace("-", "_")
            write_tif(work / "rasters" / f"seasonal_vegetation_class_{stem}.tif", cls, ctx, 255, f"0 non-veg, 1 veg, 255 no data ({arg})")
            share = np.where(ctx.mask & (acc["valid_months"] > 0), acc["vegetation_months"] / np.maximum(acc["valid_months"], 1), np.nan).astype(np.float32)
            write_tif(work / "rasters" / f"seasonal_vegetation_share_{stem}.tif", share, ctx, float("nan"), f"vegetation months / valid months, {arg}")
            continue
        months = year_months(int(arg), today) if kind == "annual" else [f"{arg.split('-')[0]}-{m:02d}" for m in S.seasons[arg.split('-')[1]]]
        veg = np.zeros(shp, np.uint8); val = np.zeros(shp, np.uint8)
        for m in months:
            if st.get(m) in HAVE:
                cls, _, _, _, _ = month_arrays(store, th, m, ctx)
                val += (cls != CLASS_NODATA); veg += (cls == CLASS_VEG)
        if not val.any(): continue
        if kind == "annual":
            categories = annual_categories_from_store(S, store, th, arg, st, shp, ctx, today)
            if not np.any(categories != CLASS_NODATA): continue
            write_tif(work / "rasters" / f"annual_vegetation_seasons_{arg}.tif", np.where(ctx.mask, categories, CLASS_NODATA).astype(np.uint8), ctx, 255,
                      f"0 no season, 1 single, 2 double, 3 triple, 4 all year, 255 no data ({arg})")
            write_tif(work / "rasters" / f"annual_vegetation_months_{arg}.tif", np.where(ctx.mask & (val > 0), veg.astype(np.int16), -1), ctx, -1, f"months with vegetation in {arg} (-1 = never observed)")
            write_tif(work / "rasters" / f"annual_valid_months_{arg}.tif", np.where(ctx.mask, val, 0).astype(np.uint8), ctx, 0, f"months with valid data in {arg}")
    zpath = out / f"terrapulse_{aid}_{y0}-{y1}.zip"; tmp = zpath.with_suffix(".partial")
    with zipfile.ZipFile(tmp, "w") as z:
        for p in sorted(work.rglob("*")):
            if p.is_file(): z.write(p, f"terrapulse_{aid}/{p.relative_to(work).as_posix()}", compress_type=zipfile.ZIP_STORED if p.suffix == ".tif" else zipfile.ZIP_DEFLATED)
    os.replace(tmp, zpath); shutil.rmtree(work, ignore_errors=True); return zpath


# ---------------------------------------------------------------------------------------------- service
ANALYSIS_SELECTIONS = ("area_profile", "terrain", "vegetation", "water", "groundwater")


class AnalysisService:
    def __init__(self, S, db, grid, store, today=None):
        self.S, self.db, self.grid, self.store, self.today = S, db, grid, store, today
        from .spatial_cache import CellRasterStore
        self.water_store = CellRasterStore(S, db, grid, product="water")
        self.futures = {}
        self.run_logger = RunLogger(S.root, S.run_logs_dir)
        self._active_run_id = None
        self._active_batch_stage_id = None
        self._active_gee_operations = 0
        self._active_gee_discoveries = 0

    def submit_batch(self, geometry, y0, y1, run_id=None, selected_analyses=None):
        if y0 > y1:
            raise AnalysisError("The start year is after the end year")
        if y1 > (self.today or dt.date.today()).year:
            raise AnalysisError("The end year is in the future")
        selected = list(ANALYSIS_SELECTIONS if selected_analyses is None else selected_analyses)
        if not selected or len(selected) != len(set(selected)) or not set(selected).issubset(ANALYSIS_SELECTIONS):
            raise AnalysisError("Select at least one valid analysis without duplicates")
        geom, _, _ = normalize_aoi(geometry)
        prepare(self.S, self.grid, geom)
        batch_id = "batch-" + uuid.uuid4().hex[:16]
        self.db.create_analysis_batch(batch_id, geom, y0, y1, run_id, selected)
        return batch_id

    def _cache_snapshot(self, product, geometry, y0, y1):
        from .spatial_cache import labels_for_years

        source_store = self.water_store if product == "water" else self.store
        labels = labels_for_years(y0, y1, self.today)
        cells = source_store.request_cells(geometry)
        cell_ids = sorted({self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
        pixels_per_cell = int((self.S.grid.cell_size_m / self.S.grid.pixel_size) ** 2)
        requested_pixels = len(cell_ids) * len(labels) * pixels_per_cell
        rows = self.db.cell_product_versions(
            self.S.grid.version,
            cell_ids,
            labels[0],
            labels[-1],
            source_store.product_hash,
        ) if cell_ids and labels else []
        cached_pixels = sum(
            min(pixels_per_cell, max(0, int(row["covered_pixels"] or 0)))
            for row in rows
        )
        covered_by_cell_month = {
            (row["cell_id"], row["month"]): max(0, int(row["covered_pixels"] or 0))
            for row in rows
        }
        requested_operations = len(cell_ids) * len(labels)
        cached_operations = sum(value > 0 for value in covered_by_cell_month.values())
        complete_operations = sum(value >= pixels_per_cell for value in covered_by_cell_month.values())
        fresh_operations = requested_operations - complete_operations
        return requested_pixels, cached_pixels, requested_operations, cached_operations, fresh_operations

    def enqueue_terrain_runoff(self, aid):
        from .runoff import MIN_AOI_SHARE, THRESHOLD_METHOD
        output = self.S.analyses_dir / aid
        result = json.loads((output / "result.json").read_text(encoding="utf-8"))
        rasters = result.get("rasters", {})
        versions = [(output / rasters[name]).stat().st_mtime_ns
                    for name in ("downstream_index", "contributing_area_km2")]
        job_id = "runoff-" + hash_json([aid, THRESHOLD_METHOD, MIN_AOI_SHARE, versions, 15])
        result_file = output / "runoff" / f"{job_id}.geojson"
        self.db.enqueue_runoff(job_id, aid, None, result_file.is_file())
        return job_id

    def _run_batch(self, batch_id, worker_id):
        from .spatial_cache import SpatialCacheError

        initial_batch = self.db.analysis_batch(batch_id)
        if not initial_batch:
            raise AnalysisError("Analysis batch is missing")
        run_id = initial_batch.get("run_id")
        selected = set(json.loads(initial_batch["selected_analyses"]))
        parent_stage_id = self.run_logger.start_processing(run_id) if run_id else None
        previous_run_id = self._active_run_id
        self._active_run_id = run_id
        if run_id and selected.intersection(("area_profile", "vegetation", "water")):
            try:
                metadata = self.run_logger.get_eecu_metadata(run_id)
                from .eecu import initialize_eecu_tracking
                initialize_eecu_tracking(self.S, metadata["workload_tag"])
            except Exception as exc:
                log.warning("Could not initialize Earth Engine workload tracking for run %s: %s", run_id, exc)
                self.run_logger.add_error(
                    run_id,
                    f"Could not initialize Earth Engine workload tagging: {exc}",
                    category="GEE monitoring",
                )
        def wait_for_job(job_id):
            while True:
                if self.db.cancellation_requested(batch_id):
                    raise JobCancelled("Cancelled from terminal.")
                job = self.db.job(job_id)
                if not job:
                    raise AnalysisError(f"Batch job {job_id} is missing")
                if job["status"] in ("completed", "failed", "cancelled"):
                    return job
                if job["status"] == "queued" and self.run_one(worker_id, job_id):
                    continue
                time.sleep(1)

        sequences = {
            1: ("terrain", "runoff", "vegetation", "water", "area_profile"),
            2: ("area_profile", "terrain", "runoff", "vegetation", "water"),
            # crop: crop intensity and monthly cropland green cover from the vegetation and land-cover results
            3: ("area_profile", "terrain", "runoff", "vegetation", "water", "crop"),
        }
        if initial_batch["sequence_version"] not in sequences:
            raise AnalysisError("Unknown analysis batch sequence version")
        steps = sequences[initial_batch["sequence_version"]]
        try:
            while True:
                batch = self.db.analysis_batch(batch_id)
                if not batch:
                    raise AnalysisError("Analysis batch is missing")
                step = batch["step"]
                if step >= len(steps):
                    break
                name = steps[step]
                if self.db.cancellation_requested(batch_id):
                    raise JobCancelled("Cancelled from terminal.")
                needs = {"vegetation", "area_profile"} if name == "crop" else {"terrain" if name == "runoff" else name}
                if not needs <= selected:
                    self.db.update_analysis_batch(batch_id, step=step + 1)
                    continue
                self.db.update_job_stage(batch_id, name)
                label = {"area_profile": "Site Profile", "crop": "Crop intensity"}.get(name, name.title())
                if name == "area_profile":
                    from .lulc_source import GEE_COLLECTION
                errors = json.loads(batch["errors"])
                stage_id = self.run_logger.start_stage(
                    run_id,
                    f"{label} processing",
                    "Local" if name in ("terrain", "runoff", "crop") else "GEE / Local",
                    module=name,
                    dataset=GEE_COLLECTION if name == "area_profile" else None,
                    parent_id=parent_stage_id,
                ) if run_id else None
                cache_before = None
                if name in ("vegetation", "water"):
                    geometry = json.loads(batch["geometry"])
                    cache_before = self._cache_snapshot(
                        name, geometry, batch["start_year"], batch["end_year"]
                    )
                self._active_batch_stage_id = stage_id
                self._active_gee_operations = 0
                self._active_gee_discoveries = 0
                step_status = "Completed"
                step_error = None
                try:
                    if name == "crop":
                        self._run_crop(batch)
                        job = {"status": "completed", "last_error": None}
                    elif name == "runoff":
                        terrain = self.db.get_analysis(batch["terrain_id"]) if batch["terrain_id"] else None
                        if not terrain or terrain["status"] != "completed":
                            raise AnalysisError("Runoff skipped because terrain did not complete")
                        job_id = batch["runoff_id"] or self.enqueue_terrain_runoff(terrain["id"])
                        if not batch["runoff_id"]:
                            self.db.update_analysis_batch(batch_id, runoff_id=job_id)
                        job = wait_for_job(job_id)
                    else:
                        key = f"{name}_id"
                        aid = batch[key]
                        if not aid:
                            geometry = json.loads(batch["geometry"])
                            if name == "terrain":
                                aid, _ = self.submit_terrain(geometry)
                            elif name == "area_profile":
                                aid, _ = self.submit_area_profile(geometry, batch["start_year"], batch["end_year"])
                            else:
                                aid, _ = self.submit(geometry, batch["start_year"], batch["end_year"], name)
                            self.db.update_analysis_batch(batch_id, **{key: aid})
                        analysis = self.db.get_analysis(aid)
                        if analysis["status"] == "completed":
                            job = {"status": "completed", "last_error": None}
                        else:
                            job = wait_for_job(aid)
                    if job["status"] != "completed":
                        raise AnalysisError(job["last_error"] or job["status"])
                except JobCancelled:
                    step_status = "Cancelled"
                    step_error = "Cancelled from terminal."
                    raise
                except (AnalysisError, SpatialCacheError, KeyError, OSError) as exc:
                    step_status = "Failed"
                    step_error = str(exc)
                    errors.append(f"{label}: {exc}")
                    if run_id:
                        self.run_logger.add_error(run_id, str(exc), category=label)
                except Exception:
                    step_status = "Failed"
                    step_error = f"Unexpected error while processing {name}."
                    log.exception("Batch %s failed while starting %s", batch_id, name)
                    errors.append(f"{label}: unexpected error (reference {batch_id}; see the log file)")
                    if run_id:
                        self.run_logger.add_error(run_id, step_error, category=label)
                finally:
                    if run_id:
                        self.run_logger.close_open_stages(
                            run_id,
                            step_status,
                            step_error,
                            exclude_ids=tuple(
                                value for value in (parent_stage_id, stage_id) if value
                            ),
                        )
                        if name in ("vegetation", "water") and cache_before is not None:
                            cache_after = self._cache_snapshot(
                                name, geometry, batch["start_year"], batch["end_year"]
                            )
                            self.run_logger.update_cache(
                                run_id,
                                name,
                                cache_before[0],
                                cache_before[1],
                                cache_after[1],
                                self._active_gee_operations,
                                self._active_gee_discoveries,
                                cache_before[2],
                                cache_before[3],
                                cache_before[4],
                            )
                        if stage_id:
                            self.run_logger.finish_stage(
                                run_id, stage_id, step_status, step_error
                            )
                    self._active_batch_stage_id = None
                self.db.update_analysis_batch(batch_id, step=step + 1, errors=errors)
            final_batch = self.db.analysis_batch(batch_id)
            final_errors = json.loads(final_batch["errors"]) if final_batch else []
            if run_id and parent_stage_id:
                self.run_logger.finish_stage(run_id, parent_stage_id, "Completed")
                parent_stage_id = None
                self.run_logger.finish_run(
                    run_id, "Completed with errors" if final_errors else "Completed", background=True
                )
        except JobCancelled as exc:
            if run_id:
                self.run_logger.close_open_stages(run_id, "Cancelled", str(exc))
                self.run_logger.finish_run(run_id, "Cancelled", str(exc), background=True)
            raise
        except Exception as exc:
            if run_id:
                self.run_logger.close_open_stages(run_id, "Failed", str(exc))
                self.run_logger.finish_run(run_id, "Failed", str(exc), background=True)
            raise
        finally:
            self._active_run_id = previous_run_id

    def _run_crop(self, batch):
        """Build and save the batch's crop results, so reports and the dashboard only read them."""
        from .crop_results import crop_results
        veg = self.db.get_analysis(batch["vegetation_id"]) if batch["vegetation_id"] else None
        area = self.db.get_analysis(batch["area_profile_id"]) if batch["area_profile_id"] else None
        if not veg or veg["status"] != "completed" or not area or area["status"] != "completed":
            # their own steps already reported why
            log.info("Batch %s: crop intensity skipped because vegetation or land cover did not complete", batch["id"])
            return
        result = crop_results(self.S, self.grid, self.db, self.store, veg["id"], area["id"], today=self.today)
        if result is None:
            log.info("Batch %s: the land cover cannot serve as a crop mask; no crop results", batch["id"])

    def submit_terrain(self, geometry):
        geom, _, _ = normalize_aoi(geometry)
        prepare(self.S, self.grid, geom)
        geom = mapping(supported_aoi(self.S, self.grid, geom))
        geometry_hash = hash_json(geom)
        from .dem_cache import DemSettings
        signature = hash_json({
            "dataset": DemSettings.from_settings(self.S).label,
            "grid_version": self.S.grid.version,
            "resolution_m": 15,
            "context_m": 3000,
            "processing": "terrain-core-v8",
        })
        analysis_hash = hash_json({
            "product": "terrain",
            "geometry": geometry_hash,
            "signature": signature,
        })
        existing = self.db.find_analysis(analysis_hash, signature)
        if existing and (
            existing["status"] in ("queued", "running")
            or (
                existing["status"] == "completed"
                and (self.S.analyses_dir / existing["id"] / "result.json").exists()
            )
        ):
            return existing["id"], True
        aid = uuid.uuid4().hex[:10]
        actual_id = self.db.create_analysis(
            aid, analysis_hash, geom, list(shape(geom).bounds), 0, 0, signature, "terrain"
        )
        self.futures[actual_id] = None
        return actual_id, actual_id != aid

    def submit_area_profile(self, geometry, y0, y1):
        if y0 > y1:
            raise AnalysisError("The start year is after the end year")
        if y0 < 2017:
            raise AnalysisError("Annual LULC data starts in 2017")
        if y1 > (self.today or dt.date.today()).year:
            raise AnalysisError("The end year is in the future")
        geom, _, _ = normalize_aoi(geometry)
        prepare(self.S, self.grid, geom)
        geom = mapping(supported_aoi(self.S, self.grid, geom))
        geometry_hash = hash_json(geom)
        from .area_profile import PROCESSING_VERSION, TRANSITION_VERSION, product_hash
        from .soil_aquifer import PROFILE_VERSION, SOIL_TYPE_PROFILE_VERSION
        signature = hash_json({
            "dataset": "earth-engine-esri-annual-lulc",
            "processing_version": PROCESSING_VERSION,
            "transition_version": TRANSITION_VERSION,
            "soil_aquifer_profile_version": PROFILE_VERSION,
            "soil_type_profile_version": SOIL_TYPE_PROFILE_VERSION,
            "cache_product_hash": product_hash(self.S),
            "years": [int(y0), int(y1)],
        })
        analysis_hash = hash_json({
            "product": "area_profile",
            "geometry": geometry_hash,
            "signature": signature,
        })
        existing = self.db.find_analysis(analysis_hash, signature)
        if existing and (
            existing["status"] in ("queued", "running")
            or (
                existing["status"] == "completed"
                and (self.S.analyses_dir / existing["id"] / "result.json").exists()
            )
        ):
            return existing["id"], True
        aid = uuid.uuid4().hex[:10]
        actual_id = self.db.create_analysis(
            aid, analysis_hash, geom, list(shape(geom).bounds), y0, y1, signature, "area_profile"
        )
        self.futures[actual_id] = None
        return actual_id, actual_id != aid

    def submit(self, geometry, y0, y1, product="vegetation"):
        S = self.S
        if product not in ("vegetation", "water"):
            raise AnalysisError("Product must be 'vegetation' or 'water'")
        if y0 > y1: raise AnalysisError("The start year is after the end year")
        first_year = S.water.start_year if product == "water" else S.data_source.start_year
        if y0 < first_year: raise AnalysisError(f"{product.title()} data starts in {first_year}")
        if y1 > (self.today or dt.date.today()).year: raise AnalysisError("The end year is in the future")
        geom, h, bbox = normalize_aoi(geometry); prepare(S, self.grid, geom)                  # validates overlap + size before queueing
        geom = mapping(supported_aoi(S, self.grid, geom))
        h = hash_json(geom); bbox = list(shape(geom).bounds)
        from .spatial_cache import labels_for_years
        labels = labels_for_years(y0, y1, self.today)
        product_store = self.water_store if product == "water" else self.store
        product_store.index_compatible_cache(geom, labels)
        sig = product_store.analysis_signature(geom, labels)
        retry_unavailable = False
        if labels:
            from .dates import retry_no_imagery
            cells = product_store.request_cells(geom)
            cell_ids = sorted({self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
            products = self.db.cell_product_versions(
                S.grid.version, cell_ids, labels[0], labels[-1], product_store.product_hash
            )
            retry_unavailable = any(
                item["status"] == "no_imagery" and retry_no_imagery(item["month"], self.today)
                for item in products
            )
            if product == "water":
                covered = {
                    (item["cell_id"], item["month"])
                    for item in products
                    if (
                        item["status"] in ("valid", "partial", "all_invalid")
                        or (item["status"] == "no_imagery" and not retry_no_imagery(item["month"], self.today))
                    )
                    and int(item["covered_pixels"] or 0) >= int(
                        (S.grid.cell_size_m / S.grid.pixel_size) ** 2
                    )
                }
                retry_unavailable = retry_unavailable or len(covered) < len(cell_ids) * len(labels)
        if product == "water":
            from .water import water_thresholds
            full = hash_json({
                "product": "water",
                "geometry": h,
                "years": [y0, y1],
                "thresholds": water_thresholds(S),
                "seasons": S.seasons,
                "annual_intensity": "season-count-v1",
            })
        else:
            full = hash_json({"g": h, "y": [y0, y1], "c": S.raw["classification"], "rule": S.thresholds().rule, "s": S.seasons, "n": S.raw["ndvi"], "annual_categories": "season-count-v2"})
        ex = self.db.find_analysis(full, sig)
        if ex and (ex["status"] != "completed" or (
            not retry_unavailable and (S.analyses_dir / ex["id"] / "result.json").exists()
        )):
            return ex["id"], True
        aid = uuid.uuid4().hex[:10]; actual_id = self.db.create_analysis(aid, full, geom, bbox, y0, y1, sig, product)
        self.futures[actual_id] = None
        return actual_id, actual_id != aid

    def _run(self, aid):
        row = self.db.get_analysis(aid); out = self.S.analyses_dir / aid
        run_id = self._active_run_id
        active_stage_id = None
        active_stage = None
        reported_at = 0.0
        report_cost = 0.0
        def prog(stage, i, n, label):
            nonlocal active_stage_id, active_stage, reported_at, report_cost
            # A large area reports tens of thousands of cell checks and each report is a cancellation read and a
            # database write, so steps of one stage are recorded at most twice a second; and, on a distant
            # database where one report takes several round trips, at most every four report-durations, so
            # reporting stays a small share of the run.
            if (stage == active_stage and stage != "cache" and i < n
                    and time.monotonic() - reported_at < max(0.5, 4 * report_cost)):
                return
            reported_at = time.monotonic()
            try:
                _report(stage, i, n, label)
            finally:
                report_cost = time.monotonic() - reported_at
        def _report(stage, i, n, label):
            nonlocal active_stage_id, active_stage
            if self.db.cancellation_requested(aid): raise JobCancelled("Cancelled from terminal.")
            if stage == "cache":
                self._active_gee_operations += 1
            elif stage == "gee_discovery":
                self._active_gee_discoveries += 1
            if stage != active_stage and not run_id:
                active_stage = stage
            elif stage != active_stage:
                if active_stage_id:
                    self.run_logger.finish_stage(run_id, active_stage_id)
                module = row.get("product", "vegetation")
                dataset = (
                    self.S.data_source.gee_collection
                    if module == "vegetation"
                    else "GOOGLE/DYNAMICWORLD/V1" if module == "water" else None
                )
                names = {
                    "cache_check": ("Cache checking", "Cache"),
                    "gee_discovery": ("Earth Engine scene discovery", "GEE"),
                    "cache": ("Monthly Earth Engine retrieval", "GEE"),
                    "months": ("Local statistical analysis", "Local"),
                    "terrain": ("Terrain acquisition and raster processing", "Local"),
                }
                process, process_type = names.get(stage, (stage.replace("_", " ").title(), "Local"))
                active_stage_id = self.run_logger.start_stage(
                    run_id,
                    process,
                    process_type,
                    module=module,
                    dataset=dataset,
                    parent_id=self._active_batch_stage_id,
                )
                active_stage = stage
            self.db.update_analysis(aid, stage=stage, progress={"done": i, "total": n, "label": label})
        out.mkdir(parents=True, exist_ok=True)
        if row.get("product") == "terrain":
            self._run_terrain(row, out, prog)
            return
        if row.get("product") == "area_profile":
            from .area_profile import AreaProfileError, compute_area_profile
            from .lulc_source import GEE_COLLECTION, LULCProvider, LULCSourceError
            from .run_logging import collect_timings

            geometry = json.loads(row["geometry"])
            ctx = prepare(self.S, self.grid, geometry)
            timings = []
            def record_timing(item):
                timings.append({**item, "parent_id": active_stage_id or self._active_batch_stage_id})
            try:
                with collect_timings(record_timing) if run_id else nullcontext():
                    result = compute_area_profile(
                        self.S, self.grid, self.db, self.water_store, LULCProvider(settings=self.S),
                        geometry, row["start_year"], row["end_year"], ctx, prog,
                    )
            except (AreaProfileError, LULCSourceError) as exc:
                raise AnalysisError(str(exc)) from exc
            finally:
                if run_id and timings:
                    self.run_logger.record_timed_stages(run_id, "area_profile", GEE_COLLECTION, timings)
            (out / "result.json").write_text(json.dumps(result))
            (out / "metadata.json").write_text(json.dumps({
                "analysis": {"id": row["id"], "created": row["created"],
                             "years": result["years"], "aoi": geometry,
                             "aoi_summary": result["aoi"]},
                "source": result["source"],
                "software": result["software"],
                "class_schema": result["classes"],
                "definitions": {
                    "unclassified": "Source no-data is shown separately; unexpected class codes are rejected.",
                    "transitions": "Pixel-wise first-to-last flows include pixels classified in either endpoint year. One-sided no-data flows are not confirmed class changes; pixels unclassified in both years are excluded.",
                    "area": "Pixel area is weighted using TerraPulse's local projected-grid ground-area correction.",
                },
            }, indent=1))
            return
        from .spatial_cache import labels_for_years
        labels = labels_for_years(row["start_year"], row["end_year"], self.today)
        source_store = self.water_store if row.get("product", "vegetation") == "water" else self.store
        if run_id:
            from .gee import collect_profiles
            from .run_logging import collect_timings
            profiles = []
            timings = []
            def record_timing(item):
                timings.append({**item, "parent_id": active_stage_id or self._active_batch_stage_id})
            try:
                with collect_profiles(profiles.append), collect_timings(record_timing):
                    statuses = source_store.ensure_request(json.loads(row["geometry"]), labels, prog, today=self.today)
            finally:
                if profiles:
                    self.run_logger.record_gee_profiles(run_id, source_store.product, source_store.source_collection, profiles)
                if timings:
                    self.run_logger.record_timed_stages(run_id, source_store.product, source_store.source_collection, timings)
        else:
            statuses = source_store.ensure_request(json.loads(row["geometry"]), labels, prog, today=self.today)
        row = self.db.get_analysis(aid)
        if row.get("product", "vegetation") == "water":
            from .water import compute_water
            result, ctx = compute_water(self.S, self.grid, source_store, json.loads(row["geometry"]),
                                        row["start_year"], row["end_year"], prog, self.today, statuses)
            coverage_items = []
            for item in source_store.aoi_products(json.loads(row["geometry"]), labels):
                group = source_store._open_group(item["cell_id"], item["month"], item["storage_path"])
                attrs = dict(group.attrs) if group is not None else {}
                coverage_items.append({
                    "cell_id": item["cell_id"], "month": item["month"], "status": item["status"],
                    "source_image_ids": json.loads(item["scene_ids"] or "[]"),
                    "source_date_start": attrs.get("source_date_start"),
                    "source_date_end": attrs.get("source_date_end"),
                    "source_image_count": attrs.get("source_image_count", 0),
                    "processed_at": item["processed_at"],
                })
            source_coverage = pack_source_coverage(coverage_items)
            metadata = {
                "analysis": {"id": row["id"], "created": row["created"],
                             "years": result["years"], "aoi": json.loads(row["geometry"]),
                             "aoi_summary": result["aoi"]},
                "software": {"terrapulse": __version__},
                "store": {"hash": source_store.product_hash, "crs": self.S.grid.crs,
                          "pixel_size": self.S.grid.pixel_size,
                          "grid_version": self.S.grid.version,
                          "attrs": dict(source_store.g.attrs),
                          "monthly_variables": ["water_probability", "water_frequency", "valid_count"],
                          "derived_products_persisted": False},
                "source_coverage": source_coverage,
                "definitions": result["water"],
            }
        else:
            shutil.rmtree(out / ANNUAL_CATEGORIES_DIR, ignore_errors=True)
            result, ctx = compute(self.S, self.grid, source_store, json.loads(row["geometry"]),
                                  row["start_year"], row["end_year"], prog, self.today, statuses,
                                  on_annual_categories=lambda year, categories: save_annual_categories(self.S, aid, year, categories))
            metadata = metadata_doc(self.S, source_store, row, result)
        response_stage_id = self.run_logger.start_stage(
            run_id,
            "Result and metadata preparation",
            "API",
            module=row.get("product", "vegetation"),
            parent_id=self._active_batch_stage_id,
        ) if run_id else None
        (out / "result.json").write_text(json.dumps(result))
        # Water metadata carries a provenance table thousands of rows long: written compactly, not indented.
        compact = row.get("product", "vegetation") == "water"
        (out / "metadata.json").write_text(json.dumps(metadata, indent=None if compact else 1, default=str,
                                                      separators=(",", ":") if compact else None))
        self.db.update_analysis(aid, signature=source_store.analysis_signature(json.loads(row["geometry"]), labels))
        if run_id and response_stage_id:
            self.run_logger.finish_stage(run_id, response_stage_id)
        if run_id and active_stage_id:
            self.run_logger.finish_stage(run_id, active_stage_id)

    def _run_terrain(self, row, out, progress):
        from .dem_cache import DemSettings
        from .terrain import process_terrain_aoi
        from .terrain_processing import TerrainProcessingError
        from .terrain_source import TerrainSourceError

        try:
            products = process_terrain_aoi(
                shape(json.loads(row["geometry"])),
                self.grid,
                self.S.data_dir,
                lambda done, total, label: progress("terrain", done, total, label),
                dem=DemSettings.from_settings(self.S),
            )
        except (TerrainSourceError, TerrainProcessingError, ValueError) as exc:
            raise AnalysisError(str(exc)) from exc

        grid = products.pop("grid")
        rasters = products.pop("rasters")
        result = {
            "product": "terrain",
            "summary": products.pop("summary"),
            "contours": products.pop("contours"),
            "source": products.pop("metadata"),
            "rasters": {},
        }
        response_stage_id = self.run_logger.start_stage(
            self._active_run_id,
            "Result and metadata preparation",
            "API",
            module="terrain",
            parent_id=self._active_batch_stage_id,
        ) if self._active_run_id else None
        raster_dir = out / "rasters"
        raster_dir.mkdir(parents=True, exist_ok=True)
        for name, array in rasters.items():
            path = raster_dir / f"{name}.tif"
            if np.issubdtype(array.dtype, np.floating):
                nodata = np.nan
                dtype = "float32"
                values = array.astype(np.float32, copy=False)
            else:
                nodata = -1
                dtype = "int64" if array.dtype.itemsize > 4 else "int8"
                values = array.astype(dtype, copy=False)
            with rasterio.open(
                path, "w", driver="GTiff", width=grid.width, height=grid.height,
                count=1, dtype=dtype, crs=grid.crs, transform=grid.transform,
                nodata=nodata, compress="DEFLATE",
            ) as dataset:
                dataset.write(values, 1)
                dataset.update_tags(
                    dataset=result["source"].get("dataset", "GEM-15"),
                    dem_version=(result["source"].get("dem") or {}).get("dem_version", ""),
                    vertical_datum=result["source"]["vertical_datum"],
                    attribution=result["source"]["attribution"],
                    license=result["source"]["license"],
                    aoi_id=row["id"],
                )
            result["rasters"][name] = f"rasters/{path.name}"

        (out / "result.json").write_text(json.dumps(result))
        (out / "metadata.json").write_text(json.dumps({
            "analysis": {"id": row["id"], "aoi": json.loads(row["geometry"])},
            "source": result["source"],
            "definitions": {
                "elevation_m": "Elevation in metres, EGM96 vertical datum: GEM-15 DTM, with its gaps filled from "
                               "elevation-corrected Copernicus GLO-30 (a modified delta surface fill after Grohman et al., "
                               "2006, with distance-aware interpolation informed by Tao et al., 2024) and short-range "
                               "interpolation (hybrid DEM).",
                "dem_source": "Source of each elevation pixel: 0 NoData, 1 GEM-15, 2 corrected Copernicus GLO-30, "
                              "3 residual interpolation.",
                "conditioned_elevation_m": "Priority-flood depression-filled copy of the elevation (Barnes et al., "
                                           "2014), used only for flow routing; the elevation itself is not modified.",
                "slope_degrees": "Horn 3x3 slope in degrees (Horn, 1981).",
                "contributing_area_km2": "D8 upstream contributing area including the cell itself (O'Callaghan and Mark, 1984).",
                "twi": "Natural logarithm of specific catchment area divided by tangent of slope (Beven and Kirkby, 1979).",
                "twi_class": "AOI-relative median/MAD classes: low, moderate, high, very high.",
            },
            "summary": result["summary"],
        }, indent=1))
        if self._active_run_id and response_stage_id:
            self.run_logger.finish_stage(self._active_run_id, response_stage_id)

    def export(self, aid):
        row = self.db.get_analysis(aid)
        if not row or row["status"] != "completed": raise AnalysisError("Run the analysis first")
        if row["export_status"] in ("running", "queued"): return
        self.db.update_analysis(aid, export_status="queued", export_error=None, export_progress={"done": 0, "total": 0, "label": "queued"})
        self.db.enqueue_job(aid + "-x", "export"); self.futures[aid + "-x"] = None

    def run_one(self, worker_id="local-test-worker", job_id=None):
        from .spatial_cache import SpatialCacheError

        job = self.db.claim_job(worker_id, job_id)
        if not job: return False
        aid = job["id"][:-2] if job["kind"] == "export" else job["id"]
        try:
            if job["kind"] == "analysis": self._run(aid)
            elif job["kind"] == "batch": self._run_batch(job["id"], worker_id)
            elif job["kind"] == "runoff":
                from .runoff import build_runoff
                request = self.db.runoff_job(job["id"])
                if not request:
                    raise AnalysisError("Runoff job parameters are missing")
                aid = request["analysis_id"]
                row = self.db.get_analysis(aid)
                if not row or row.get("status") != "completed" or row.get("product") != "terrain":
                    raise AnalysisError("Terrain results are not ready")
                def check_runoff_cancel():
                    if self.db.cancellation_requested(job["id"]):
                        raise JobCancelled("Cancelled from terminal.")
                try:
                    build_runoff(self.S.analyses_dir / aid, shape(json.loads(row["geometry"])),
                                 request["threshold_km2"], job["id"], check_runoff_cancel)
                except (ValueError, OSError) as exc:
                    raise AnalysisError(str(exc)) from exc
            elif job["kind"] == "export":
                def export_progress(i, n, label):
                    if self.db.cancellation_requested(job["id"]): raise JobCancelled("Cancelled from terminal.")
                    self.db.update_analysis(aid, export_progress={"done": i, "total": n, "label": label})
                row = self.db.get_analysis(aid)
                if row.get("product") == "terrain":
                    from .terrain import build_terrain_export
                    build_terrain_export(self.S, self.db, aid, export_progress)
                elif row.get("product", "vegetation") == "water":
                    from .water import build_water_export
                    build_water_export(self.S, self.db, self.water_store, self.grid, aid,
                                       export_progress, self.today)
                else:
                    build_export(self.S, self.db, self.store, self.grid, aid,
                        export_progress, self.today)
            else:
                raise AnalysisError(f"Unknown job kind '{job['kind']}'")
            self.db.finish_job(job["id"], True)
        except JobCancelled:
            self.db.finish_job(job["id"], False, "Cancelled from terminal.", retryable=False)
        except AnalysisError as exc:
            self.db.finish_job(job["id"], False, str(exc), retryable=False)
        except SpatialCacheError as exc:
            self.db.finish_job(job["id"], False, str(exc), retryable=False)
        except Exception:
            log.exception("%s job %s failed", job["kind"], job["id"])
            message = f"The {job['kind']} failed unexpectedly (reference {aid}; see the log file)."
            self.db.finish_job(job["id"], False, message, retry_delay=min(300, 2 ** job["attempts"]))
        return True

    def wait(self, key, timeout=120):
        deadline = __import__("time").monotonic() + timeout
        while __import__("time").monotonic() < deadline:
            row = self.db.get_analysis(key[:-2] if key.endswith("-x") else key)
            if key.endswith("-x"):
                if row and row.get("export_status") in ("ready", "failed"): return
            elif row and row["status"] in ("completed", "failed"): return
            if not self.run_one(job_id=key): __import__("time").sleep(.01)
        raise TimeoutError(f"job {key} did not finish within {timeout} seconds")
