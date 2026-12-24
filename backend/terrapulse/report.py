"""Report-only assembly from persisted TerraPulse analysis results.

This module deliberately does not change any analytical product. It gives the
web report a stable, traceable shape and leaves unvalidated inference rules off.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
import math
import statistics
from pathlib import Path
import re
import sys
from typing import Any

import numpy as np


REPORT_SCHEMA_VERSION = "6"
REPORT_TEMPLATE_VERSION = "14"
PDF_TEMPLATE_VERSION = "44"  # 44: print-sized cover art and logo, simplified locator boundaries
MODULES = ("area_profile", "terrain", "vegetation", "water", "groundwater", "climate")

EDITORIAL_TOLERANCES = {
    "coverage_percentage_points": 20,
    "minimum_matched_seasons": 4,
    "minimum_matched_wells": 3,
    "minimum_land_cover_change_pct": 2.0,
    "minimum_valid_observation_share": 50.0,
    # Cross-indicator associations (Chapter 7.3)
    "minimum_matched_months": 24,          # cloud-screened months for the rainfall-vegetation test
    "minimum_matched_years": 6,            # years for the interannual monsoon -> post-monsoon test
    "coupling_clear_rho": 0.5,             # Spearman rho treated as a clear association
    "coupling_weak_rho": 0.3,              # Spearman rho treated as a partial association
    "minimum_water_months": 18,            # cloud-screened months with surface-water area for monthly tests
    "minimum_cycle_years": 2,              # years per calendar month for the water-cycle climatology
    # Confidence of the key findings: high / moderate / low (see _rule_findings).
    # Tuned for TerraPulse's ~10-year assessment window: a 10-year request normally has 9 complete
    # calendar years (the current year is unfinished), so "high" means an essentially complete window.
    "confidence_climate_years": {"high": 9, "moderate": 6},             # complete years of reanalysis
    "confidence_valid_month_share": {"high": 85.0, "moderate": 70.0},   # % of months with >=50% clear sky
    "confidence_valid_months": {"high": 96, "moderate": 48},            # such months (8 / 4 years' worth)
    "confidence_well_km": {"high": 1.0, "moderate": 5.0, "low": 10.0},  # distance of the nearest well
    "confidence_well_years": {"high": 8, "moderate": 5, "low": 3},      # years of readings at that well
    "confidence_lulc_stable_maps": 5,                                    # annual maps needed for a "high" LUC-01
    "confidence_relief_m": {"high": 50.0, "moderate": 20.0},            # relief behind the slope classes
    "confidence_lulc_change_pct": {"high": 6.0, "moderate": 3.0},       # net change as % of the area
    "confidence_lulc_dominant_pct": {"high": 50.0, "moderate": 30.0},   # share of the largest class
}

CONFIDENCE_ORDER = {"high": 3, "moderate": 2, "low": 1, "n/a": 0}


AREA_M2_BELOW_KM2 = 0.5


def area_text(value_km2: float, signed: bool = False) -> str:
    """Area with a unit shift (matches the report frontend): m² below AREA_M2_BELOW_KM2, km² above."""
    value = float(value_km2)
    if value == 0: return "0 km²"
    sign = "+" if signed and value > 0 else ""
    if abs(value) < AREA_M2_BELOW_KM2:
        m2 = value * 1_000_000
        if abs(m2) < 1: return f"{'-' if value < 0 else sign}<1 m²"
        m2 = round(m2, -1) if abs(m2) >= 1000 else round(m2)
        return f"{sign}{m2:,.0f} m²"
    return f"{sign}{value:,.2f} km²"


def _tier(value: float | None, limits: dict) -> str:
    """high / moderate / low for a 'bigger is better' quantity against {'high': x, 'moderate': y}."""
    if value is None:
        return "low"
    if value >= limits["high"]:
        return "high"
    return "moderate" if value >= limits["moderate"] else "low"


def _min_tier(*tiers: str) -> str:
    return min(tiers, key=lambda tier: CONFIDENCE_ORDER.get(tier, 0))


def confidence_rules() -> list[dict]:
    """Plain-language confidence rules for the report annex, built from EDITORIAL_TOLERANCES so they never drift."""
    t = EDITORIAL_TOLERANCES
    cy, share, months = t["confidence_climate_years"], t["confidence_valid_month_share"], t["confidence_valid_months"]
    km, yrs, relief = t["confidence_well_km"], t["confidence_well_years"], t["confidence_relief_m"]
    dom, chg, cov = t["confidence_lulc_dominant_pct"], t["confidence_lulc_change_pct"], t["minimum_valid_observation_share"]
    return [
        {"rules": "CLM-01 to CLM-04", "finding": "Rainfall, wettest month, rainfall variability, temperature",
         "basis": "Complete calendar years of reanalysis record",
         "top": f"≥{cy['high']} years", "moderate": f"{cy['moderate']}–{cy['high'] - 1} years", "low": f"<{cy['moderate']} years"},
        {"rules": "LUC-01", "finding": "Dominant land cover",
         "basis": "Share of the largest class and whether it is the largest in every annual map",
         "top": f"≥{dom['high']:.0f}% and largest in every map (≥{t['confidence_lulc_stable_maps']} maps)",
         "moderate": f"≥{dom['moderate']:.0f}%", "low": f"<{dom['moderate']:.0f}%"},
        {"rules": "LUC-02", "finding": "Land-cover change",
         "basis": "Net change in a class between the first and last map, as a share of the area",
         "top": f"≥{chg['high']:.0f}%", "moderate": f"{chg['moderate']:.0f}–{chg['high']:.0f}%",
         "low": f"{t['minimum_land_cover_change_pct']:.0f}–{chg['moderate']:.0f}% (smaller changes are not reported)"},
        {"rules": "VEG-01, WAT-01", "finding": "Seasonal green cover, surface water",
         "basis": f"Months with ≥{cov:.0f}% clear-sky coverage: share of all months and number",
         "top": f"≥{share['high']:.0f}% and ≥{months['high']} months", "moderate": f"≥{share['moderate']:.0f}% and ≥{months['moderate']} months",
         "low": "Below the moderate limits"},
        {"rules": "CRP-01", "finding": "Cropping intensity",
         "basis": "Lower of the VEG-01 and LUC-01 ratings, since it combines both inputs",
         "top": "VEG-01 and LUC-01 both at the top rating", "moderate": "The lower of the two is Moderate",
         "low": "The lower of the two is Low"},
        {"rules": "GWR-01", "finding": "Groundwater",
         "basis": "Distance of the nearest quality-approved well and years of readings there",
         "top": f"≤{km['high']:.0f} km and ≥{yrs['high']} years", "moderate": f"≤{km['moderate']:.0f} km and ≥{yrs['moderate']} years",
         "low": f"≤{km['low']:.0f} km and ≥{yrs['low']} years; otherwise N/a (regional context only)"},
        {"rules": "TER-01", "finding": "Share of gentle terrain",
         "basis": "Relief (highest minus lowest point) compared with the terrain model's height error",
         "top": f"≥{relief['high']:.0f} m", "moderate": f"{relief['moderate']:.0f}–{relief['high']:.0f} m", "low": f"<{relief['moderate']:.0f} m"},
    ]

ELEMENT_REGISTER = {
    "C1": "E", "C2": "E", "C3": "M", "C4": "E", "C6": "E", "C7": "R", "C8": "R",
    "A2": "E", "A3": "M", "A4": "T", "A6": "E", "A9": "M", "A13": "R",
    "T4": "S", "T6": "E", "T7": "E", "T9": "S", "T11": "T", "T12": "E", "T13": "T",
    "L2": "R", "L4": "E", "L5": "E", "L7": "R", "L8": "S",
    "W3": "S", "W5": "R",
    "V2": "S", "V3": "T", "V5": "E", "V6": "S", "V7": "R",
    "S1": "S", "S2": "T", "S3": "E", "S4": "S", "S5": "R",
    "G1": "M", "G2": "E", "G4": "E", "G5": "T", "G7": "T", "G9": "T",
}


def local_playwright_chromium(default_executable: str) -> str | None:
    """Use the matching venv browser when Playwright has no explicit browser path.

    Prefers the headless shell (`playwright install --only-shell chromium`, about 290 MB), which is what
    Playwright itself launches headless and renders the same PDF; falls back to a full Chromium of the
    same revision for older setups.
    """
    if "PLAYWRIGHT_BROWSERS_PATH" in os.environ:
        return None
    executable = Path(default_executable)
    revision = next((parent for parent in executable.parents if re.fullmatch(r"chromium-\d+", parent.name)), None)
    if revision is None:
        return None
    browsers = Path(sys.prefix) / "playwright-browsers"
    shell_dir = browsers / revision.name.replace("chromium-", "chromium_headless_shell-")
    shell = next((p for p in sorted(shell_dir.glob("*/chrome-headless-shell*"))
                  if p.name in ("chrome-headless-shell", "chrome-headless-shell.exe") and p.is_file()), None)
    if shell:
        return str(shell)
    local = browsers / executable.relative_to(revision.parent)
    return str(local) if local.is_file() else None


CHAPTER_MARKERS = {
    "executive": "EXECUTIVE SUMMARY",
    **{f"ch-{number}": f"CHAPTER {number}" for number in range(1, 9)},
    "annex": "ANNEXES",
}


def chapter_page_numbers(page_texts, required_ids=None):
    numbers = {}
    for page_number, text in enumerate(page_texts, start=1):
        lines = {line.strip().casefold() for line in (text or "").splitlines()}
        for chapter_id, marker in CHAPTER_MARKERS.items():
            if chapter_id == "executive" and "contents" in lines:
                continue
            if chapter_id not in numbers and marker.casefold() in lines:
                numbers[chapter_id] = page_number
    missing = set(CHAPTER_MARKERS if required_ids is None else required_ids) - set(numbers)
    if missing:
        raise ValueError("Could not locate report chapter pages: " + ", ".join(sorted(missing)))
    return numbers


SLOPE_LAND_COVER_CLASSES = (
    "0–1%", "1–3%", "3–8%", "8–15%", "15–30%", ">30%",
)


def slope_landcover_area_matrix(land_cover, slope_percent, valid_mask, row_area_km2):
    """Area-weight a slope-by-land-cover cross-tab for one raster window."""
    land_cover = np.asarray(land_cover)
    slope_percent = np.asarray(slope_percent)
    valid_mask = np.asarray(valid_mask, dtype=bool)
    row_area_km2 = np.asarray(row_area_km2, dtype=np.float64)
    if land_cover.ndim != 2 or slope_percent.shape != land_cover.shape or valid_mask.shape != land_cover.shape:
        raise ValueError("Land-cover, slope and validity arrays must have matching 2D shapes.")
    if row_area_km2.shape != (land_cover.shape[0],) or not np.isfinite(row_area_km2).all() or np.any(row_area_km2 <= 0):
        raise ValueError("Row ground areas must be finite, positive and match the raster height.")

    valid = valid_mask & np.isfinite(slope_percent) & (slope_percent >= 0)
    thresholds = (1, 3, 8, 15, 30)
    areas = np.zeros((9, len(SLOPE_LAND_COVER_CLASSES)), dtype=np.float64)
    pixels = np.zeros(areas.shape, dtype=np.int64)
    for code in range(1, 10):
        land_mask = valid & (land_cover == code)
        if not land_mask.any():
            continue
        pixels_by_slope = [
            land_mask & (slope_percent < thresholds[0]),
            *(land_mask & (slope_percent >= lower) & (slope_percent < upper)
              for lower, upper in zip(thresholds[:-1], thresholds[1:])),
            land_mask & (slope_percent >= thresholds[-1]),
        ]
        for index, selected in enumerate(pixels_by_slope):
            pixels[code - 1, index] = int(selected.sum())
            areas[code - 1, index] = float(selected.sum(axis=1, dtype=np.int64) @ row_area_km2)
    return areas, pixels


def _state(status: str | None, result: dict | None, selected: bool = True) -> str:
    if not selected:
        return "not_selected"
    if status in ("queued", "running"):
        return "pending"
    if status in ("failed", "interrupted", "cancelled"):
        return "failed"
    if status == "completed":
        return "completed" if result is not None else "incomplete"
    return "not_assessed"


def _metric(value: Any, unit: str | None, source: str, method: str,
            period: Any = None, coverage: Any = None) -> dict:
    return {"value": value, "unit": unit, "source": source, "method": method,
            "period": period, "spatial_coverage": coverage}


def _module(name: str, status: str, analysis_id: str | None = None,
            source: dict | None = None, metrics: dict | None = None,
            coverage: dict | None = None, reason: str | None = None) -> dict:
    return {"status": status, "analysis_id": analysis_id, "source": source or {},
            "metrics": metrics or {}, "coverage": coverage or {}, "reason": reason}


def _pick_source(result: dict, meta: dict | None = None) -> dict:
    return result.get("source") or (meta or {}).get("source") or {}


def _area_metrics(result: dict) -> dict:
    aoi = result.get("aoi") or {}
    annual = result.get("annual") or []
    years = result.get("years") or []
    transitions = result.get("transitions") or {}
    return {
        "aoi_area": _metric(aoi.get("area_km2"), "km²", "area_profile.result.json",
                            "AOI area from the saved area-profile result", years,
                            {"mapped_area_km2": aoi.get("area_km2")}),
        "annual_land_cover": _metric(annual, "km² and % of AOI", "area_profile.result.json",
                                      "Saved annual class-area summaries", years,
                                      {"mapped_years": years}),
        "land_cover_transitions": _metric(transitions, "km²", "area_profile.result.json",
                                           "Saved first-to-last classified-pixel transitions",
                                           result.get("transition_years"),
                                           {"mapped_pixel_pairs": transitions.get("mapped_pixel_pairs")}),
        "soil_profile": _metric(result.get("soil_profile"), "km² and % of AOI",
                                 "area_profile.result.json", "Polygon intersection area summary", years),
        "aquifer_profile": _metric(result.get("aquifer_profile"), "km² and % of AOI",
                                    "area_profile.result.json", "Polygon intersection area summary", years),
    }


def _series_metrics(result: dict, kind: str) -> dict:
    value_key = "vegetation_km2" if kind == "vegetation" else "water_km2"
    monthly = result.get("monthly") or []
    seasonal = result.get("seasonal") or []
    annual = result.get("annual") or []
    coverage = result.get("coverage") or {}
    return {
        "monthly_area": _metric(monthly, "km²", f"{kind}.result.json",
                                 "Saved monthly AOI area series", result.get("years"), coverage),
        "seasonal_area": _metric(seasonal, "km²", f"{kind}.result.json",
                                  "Saved seasonal AOI area series", result.get("years"), coverage),
        "annual_summary": _metric(annual, "km²", f"{kind}.result.json",
                                  "Saved annual AOI classification summary", result.get("years"), coverage),
        "available_months": _metric(sum(row.get(value_key) is not None for row in monthly), "months",
                                     f"{kind}.result.json", "Count of rows with an available area value",
                                     result.get("years"), coverage),
    }


def _terrain_metrics(result: dict, runoff: dict | None = None) -> dict:
    summary = result.get("summary") or {}
    source = result.get("source") or {}
    return {
        "summary": _metric(summary, None, "terrain.result.json",
                           "Saved terrain summary statistics and relative classes", None,
                           {"valid_aoi_pct": summary.get("valid_aoi_pct"),
                            "aoi_pixels": summary.get("aoi_pixels"),
                            "valid_aoi_pixels": summary.get("valid_aoi_pixels")}),
        "rasters": _metric(result.get("rasters") or {}, None, "terrain.result.json",
                           "References to saved GeoTIFF products; no report-time raster recomputation",
                           None, {"crs": source.get("crs"), "resolution_m": source.get("resolution_m"),
                                  "context_m": source.get("context_m")}),
        "runoff_network": _metric(runoff, "potential corridor features", "saved runoff GeoJSON",
                                   "Saved D8 potential runoff corridors; no report-time raster recomputation",
                                   None, {"processing_context_m": source.get("context_m")}) if runoff else
                          _metric(None, "potential corridor features", "saved runoff GeoJSON",
                                   "Not available for this batch"),
    }


def _groundwater_metrics(result: dict, geometry: dict, start_year: int, end_year: int) -> tuple[dict, dict]:
    from shapely.geometry import Point, shape

    aoi = shape(geometry)
    stations = result.get("stations") or []
    valid = [row for row in stations if row.get("station_status") == "active"
             and row.get("qc_status") == "qc_approved"
             and row.get("groundwater_mbgl") is not None]
    for row in stations:
        try:
            row["inside_aoi"] = bool(aoi.covers(Point(row["longitude"], row["latitude"])))
        except (KeyError, TypeError, ValueError):
            row["inside_aoi"] = False
    inside_stations = [row for row in stations if row.get("inside_aoi")]
    regional_stations = [row for row in stations if not row.get("inside_aoi")]
    regional = [row for row in valid if not row.get("inside_aoi")]
    monthly: dict[str, list[float]] = {}
    for row in regional:
        monthly.setdefault(row["month"], []).append(float(row["groundwater_mbgl"]))
    monthly_means = [{"month": month, "mean_depth_m_bgl": sum(values) / len(values),
                      "stations_used": len(values)} for month, values in sorted(monthly.items())]
    output = {
        "stations": stations,
        "monthly_regional_depth": monthly_means,
        "valid_station_months": len(valid),
        "station_count": len({row.get("station_id") for row in stations}),
        "inside_aoi_station_count": len({row.get("station_id") for row in inside_stations}),
        "regional_station_count": len({row.get("station_id") for row in regional_stations}),
        "regional_stations_with_valid_records": len({row.get("station_id") for row in regional}),
    }
    return output, {
        "regional_depth": _metric(monthly_means, "m bgl", "groundwater SQLite station records",
                                  "Arithmetic mean of QC-approved regional station depths per month; depth remains below ground",
                                  [start_year, end_year],
                                  {"stations": output["regional_station_count"], "inside_aoi_stations": output["inside_aoi_station_count"]}),
        "station_count": _metric(output["station_count"], "stations", "groundwater SQLite station records",
                                 "Distinct stations returned within the service query radius", [start_year, end_year]),
    }


def _references(results: dict[str, dict | None], climate: dict | None,
                groundwater: dict | None) -> list[dict]:
    from . import references

    found: dict[tuple[str, str | None], dict] = {}

    def add(value: Any) -> None:
        if isinstance(value, dict):
            name = value.get("name") or value.get("provider") or value.get("dataset")
            url = value.get("url")
            if not (isinstance(name, str) and name.strip()):
                return
            # a source listed in references.json is keyed by its id there, so one dataset reported
            # under different names (or with and without a link) is listed once, with its canonical name and link
            known = references.find(value["id"] if isinstance(value.get("id"), str) else name.strip())
            if known:
                source_id, item = known
                found[(source_id, None)] = {"id": source_id, "name": item["name"],
                                            "url": item.get("url") or (url if isinstance(url, str) else None)}
            else:
                found[(name.strip(), url if isinstance(url, str) else None)] = {
                    "name": name.strip(), "url": url if isinstance(url, str) else None}

    def visit_sources(value: Any) -> None:
        if isinstance(value, dict):
            sources = value.get("sources")
            if isinstance(sources, list):
                for source in sources:
                    add(source)
            for key in ("soil_profile", "aquifer_profile", "soil_type_profile"):
                if key in value:
                    visit_sources(value[key])
            for key in ("categories", "principal_aquifers", "major_aquifers"):
                items = value.get(key)
                if isinstance(items, list):
                    for item in items:
                        visit_sources(item)

    for result in results.values():
        if result:
            add(result.get("source") or {})
            visit_sources(result)
    for source in ((climate or {}).get("sources") or {}).values():
        add(source)
    add((groundwater or {}).get("source") or {})
    # every dataset credited under a report figure is listed: credits carry the module whose figures use them,
    # and map credits (boundaries, basemaps) appear in every report
    present = {name for name, result in results.items() if result} | {"maps"}
    present |= {"climate"} if climate else set()
    present |= {"groundwater"} if groundwater else set()
    for credit in references.load()["report_credits"].values():
        if credit["module"] in present:
            add({"id": credit["source"], "name": references.name(credit["source"]), "url": references.url(credit["source"])})
    return sorted(found.values(), key=lambda ref: (ref["name"].casefold(), ref["url"] or ""))


def _finding(rule_id: str, evidence_type: str, confidence: str, observation: str,
             interpretation: str, implication: str, decision_relevance: str,
             indicator: str, method: str, confidence_reason: str = "") -> dict:
    return {
        "rule_id": rule_id,
        "evidence_type": evidence_type,
        "confidence": confidence,
        "confidence_reason": confidence_reason,
        "indicator": indicator,
        "method": method,
        "observation": observation,
        "interpretation": interpretation,
        "implication": implication,
        "decision_relevance": decision_relevance,
    }


def _monthly_quality(rows: list[dict], key: str, ok_status: tuple) -> tuple[int, int]:
    """(months with a value and >=50% clear-sky coverage, months in the record)."""
    min_cov = EDITORIAL_TOLERANCES["minimum_valid_observation_share"]
    total = len(rows)
    valid = sum(1 for row in rows
                if row.get("status") in ok_status and _finite(row.get(key))
                and (not _finite(row.get("observed_pct")) or float(row["observed_pct"]) >= min_cov))
    return valid, total


def _satellite_confidence(rows: list[dict], key: str, ok_status: tuple, product: str) -> tuple[str, str]:
    """Both the share and the number of clear-sky months must reach a tier."""
    t = EDITORIAL_TOLERANCES
    valid, total = _monthly_quality(rows, key, ok_status)
    if not total:
        return "low", f"{product}; monthly coverage could not be checked."
    share = 100 * valid / total
    tier = _min_tier(_tier(share, t["confidence_valid_month_share"]), _tier(valid, t["confidence_valid_months"]))
    need = {"low": f" (moderate needs ≥{t['confidence_valid_month_share']['moderate']:.0f}% and "
                   f"≥{t['confidence_valid_months']['moderate']} months)",
            "moderate": f" (the top rating needs ≥{t['confidence_valid_month_share']['high']:.0f}% and "
                        f"≥{t['confidence_valid_months']['high']} months)",
            "high": ""}[tier]
    return tier, (f"{product}; {valid} of {total} months ({share:.0f}%) had ≥{t['minimum_valid_observation_share']:.0f}% "
                  f"clear-sky coverage{need}.")


def crop_intensity_finding(crop_intensity: dict | None, findings: list[dict],
                           crop_seasons: dict | None = None) -> dict | None:
    """CRP-01: share of cropland cropped in two or more seasons; rated the lower of VEG-01 and LUC-01.

    Uses the agricultural seasons (Kharif, Rabi, Zaid) when available, else the calendar seasons."""
    agri = (crop_seasons or {}).get("summary") or {}
    use_agri = bool(agri.get("has_cropland")) and agri.get("multi_season_pct") is not None
    summary = agri if use_agri else (crop_intensity or {}).get("summary") or {}
    if not summary.get("has_cropland") or summary.get("multi_season_pct") is None:
        return None
    by_rule = {finding["rule_id"]: finding for finding in findings}
    inputs = [by_rule[rule] for rule in ("VEG-01", "LUC-01") if rule in by_rule]
    if inputs:
        limiting = min(inputs, key=lambda finding: CONFIDENCE_ORDER.get(finding["confidence"], 0))
        confidence = limiting["confidence"]
        reason = (f"Combines VEG-01 and LUC-01; rated by the lower, {limiting['rule_id']}: "
                  f"{limiting.get('confidence_reason') or 'reason unavailable.'}")
    else:
        confidence, reason = "low", "Combines vegetation and land-cover inputs whose ratings are unavailable."
    year, mask_year = summary.get("map_year"), summary.get("map_mask_year")
    mask_note = f" ({mask_year} land-cover mask)" if summary.get("map_mask_fallback") else ""
    if use_agri:
        dominant = summary.get("dominant") or {}
        common = (f" {dominant['label']} was the most common pattern ({dominant['pct']:.0f}% of cropland)."
                  if dominant.get("pct") is not None else "")
        return _finding(
            "CRP-01", "observed_rule_based", confidence,
            f"{summary['multi_season_pct']:.0f}% of cropland ({area_text(summary['multi_season_km2'])}) was green in two or "
            f"more crop seasons (Kharif, Rabi, Zaid) in agricultural year {summary.get('map_label')}{mask_note}.{common}",
            "Cropland green in more than one crop season suggests double or triple cropping, or long-duration crops; "
            "NDVI seasons are not confirmed crop cycles.",
            "Rabi and Zaid cropping, after the monsoon, mark where crops draw on irrigation or stored soil moisture.",
            "Confirm with field crop calendars and irrigation sources before targeting.",
            "Crop intensity", "Kharif / Rabi / Zaid NDVI seasons of each agricultural year masked to the land-cover Crops class",
            reason,
        )
    return _finding(
        "CRP-01", "observed_rule_based", confidence,
        f"{summary['multi_season_pct']:.0f}% of cropland ({area_text(summary['multi_season_km2'])}) was green in two or "
        f"more seasons in {year}{mask_note}.",
        "Repeated green seasons on cropland suggest more than one crop cycle or long-duration crops; NDVI seasons are "
        "not confirmed crop cycles.",
        "Multi-season cropland marks where water demand runs beyond the monsoon.",
        "Confirm with field crop calendars and irrigation sources before targeting.",
        "Crop intensity", "Seasonal NDVI persistence (0-4 seasons) masked to the land-cover Crops class",
        reason,
    )


def _rule_findings(*, climate: dict | None, groundwater_data: dict,
                   area_result: dict, vegetation: dict, water: dict,
                   terrain_result: dict, groundwater: dict | None,
                   flags: list[dict]) -> list[dict]:
    findings: list[dict] = []
    climate = climate or {}
    summary = climate.get("summary") or {}
    annual_rain = [row for row in (climate.get("annual") or [])
                   if isinstance(row.get("precipitation_total_mm"), (int, float))]
    annual_rain = annual_rain[-10:] if len(annual_rain) >= 10 else annual_rain
    t = EDITORIAL_TOLERANCES
    climate_years = len([row for row in (climate.get("annual") or [])
                         if isinstance(row.get("precipitation_total_mm"), (int, float))])
    climate_limits = t["confidence_climate_years"]
    climate_conf = _tier(climate_years, climate_limits)
    climate_reason = (f"Reanalysis estimate on a coarse grid, not a gauge; {climate_years} complete year"
                      f"{'s' if climate_years != 1 else ''} of record"
                      + {"high": ".", "moderate": f" (the top rating needs ≥{climate_limits['high']}).",
                         "low": f" (moderate needs ≥{climate_limits['moderate']})."}[climate_conf])

    mean_rain = summary.get("annual_mean_mm")
    if isinstance(mean_rain, (int, float)):
        findings.append(_finding(
            "CLM-01", "reanalysis", climate_conf,
            f"Mean annual rainfall is {mean_rain:.1f} mm across the complete-year period.",
            "This describes the gridded rainfall series and is not a gauge measurement.",
            "It provides context for seasonal storage and water planning.",
            "Use the result as a planning indicator and validate locally.",
            "Mean annual rainfall", "Average of complete annual rainfall totals", climate_reason,
        ))

    wettest_month = summary.get("wettest_month")
    wettest_mm = summary.get("wettest_month_mm")
    if wettest_month and isinstance(wettest_mm, (int, float)) and mean_rain:
        share = 100 * wettest_mm / mean_rain
        findings.append(_finding(
            "CLM-02", "reanalysis", climate_conf,
            f"Rainfall is concentrated: {wettest_month} supplies about {share:.1f}% of the annual mean.",
            "This pattern may indicate seasonal reliance on a limited rainfall period.",
            "Seasonal capture and storage may warrant assessment.",
            "Consider seasonal timing in planning, with field validation.",
            "Wettest month rainfall share", "Wettest calendar month divided by mean annual rainfall", climate_reason,
        ))

    if len(annual_rain) >= 2:
        totals = [float(row["precipitation_total_mm"]) for row in annual_rain]
        mean = statistics.fmean(totals)
        cv = 100 * statistics.pstdev(totals) / mean if mean else 0
        # variability needs the same record length as the other climate findings
        variability_limits = t["confidence_climate_years"]
        confidence = _tier(len(totals), variability_limits)
        variability = "variable" if cv >= 20 else "stable"
        findings.append(_finding(
            "CLM-03", "reanalysis", confidence,
            f"Annual Rainfall {variability} (coefficient of variation {cv:.1f}%).",
            "The period shows interannual differences; this is not a trend claim.",
            "Variable totals may affect seasonal planning.",
            "Consider annual variability in sensitivity checks; do not infer a trend.",
            "Interannual rainfall variability", "Coefficient of variation of complete annual totals",
            f"Variability from {len(totals)} annual totals"
            + {"high": ".", "moderate": f"; the top rating needs ≥{variability_limits['high']} years.",
               "low": f"; fewer than {variability_limits['moderate']} years make the spread unstable."}[confidence],
        ))

    temperature_mean = summary.get("annual_mean_temperature_c")
    warmest = summary.get("warmest_month")
    coldest = summary.get("coldest_month")
    warmest_value = summary.get("warmest_month_c")
    coldest_value = summary.get("coldest_month_c")
    if isinstance(temperature_mean, (int, float)) and warmest and coldest:
        findings.append(_finding(
            "CLM-04", "reanalysis", climate_conf,
            f"The annual mean temperature is {temperature_mean:.1f} °C; {warmest} is warmest "
            f"({warmest_value:.1f} °C) and {coldest} is coldest ({coldest_value:.1f} °C).",
            "These are descriptive calendar-period patterns.",
            "Temperature context may inform crop and heat planning.",
            "Use for general resilience planning and avoid endpoint warming claims.",
            "Temperature annual mean and monthly extrema",
            "Complete-year annual mean and calendar-month climatology", climate_reason,
        ))

    last_area = (area_result.get("annual") or [])[-1:] 
    if last_area:
        row = last_area[0]
        classes = sorted((item for item in (row.get("classes") or [])
                          if isinstance(item.get("area_km2"), (int, float))),
                         key=lambda item: float(item["area_km2"]), reverse=True)
        if classes:
            largest = classes[0]
            largest_share = float(largest.get("share_of_aoi_percent") or 0)
            maps = [r for r in (area_result.get("annual") or []) if r.get("classes")]
            same_largest = sum(1 for r in maps
                               if max(r["classes"], key=lambda item: float(item.get("area_km2") or 0)).get("code") == largest.get("code"))
            luc1 = _tier(largest_share, t["confidence_lulc_dominant_pct"])
            stable = len(maps) >= t["confidence_lulc_stable_maps"] and same_largest == len(maps)
            if luc1 == "high" and not stable:
                luc1 = "moderate"
            luc1_reason = (f"Observed 10 m land-cover map; the largest class covers {largest_share:.0f}% of the area and is "
                           f"the largest in {same_largest} of {len(maps)} annual map{'s' if len(maps) != 1 else ''}"
                           + {"high": ".",
                              "moderate": (f" (the top rating needs ≥{t['confidence_lulc_dominant_pct']['high']:.0f}% and the same "
                                           f"largest class in every year, ≥{t['confidence_lulc_stable_maps']} annual maps)."),
                              "low": (f"; below {t['confidence_lulc_dominant_pct']['moderate']:.0f}% no class clearly "
                                      "dominates.")}[luc1])
            findings.append(_finding(
                "LUC-01", "observed", luc1,
                f"{largest['name']} covers {area_text(largest['area_km2'])} "
                f"({largest.get('share_of_aoi_percent', 0):.1f}% of the AOI) in {row['year']}.",
                "The mapped annual product identifies the largest represented class.",
                "It provides a baseline for land and ecosystem planning.",
                "Verify locally before assigning programme interventions.",
                "Largest land-cover class", "Saved first/last-year annual LULC class area",
                luc1_reason,
            ))

    annual = area_result.get("annual") or []
    if len(annual) >= 2:
        first, last = annual[0], annual[-1]
        first_classes = {item.get("code"): item for item in (first.get("classes") or [])
                         if item.get("code") is not None}
        for item in (last.get("classes") or []):
            code = item.get("code")
            before = first_classes.get(code)
            if before is None:
                continue
            change = float(item.get("area_km2") or 0) - float(before.get("area_km2") or 0)
            aoi_area = float(area_result.get("aoi", {}).get("area_km2") or 0)
            share = 100 * abs(change) / aoi_area if aoi_area else 0
            minimum = t["minimum_land_cover_change_pct"]
            if share >= minimum:
                change_limits = t["confidence_lulc_change_pct"]
                luc2 = _tier(share, change_limits)
                findings.append(_finding(
                    "LUC-02", "observed", luc2,
                    f"{item['name']} changed by {area_text(change, signed=True)} between {first['year']} and {last['year']}.",
                    "The net class change is above the report minimum and may be spatially concentrated.",
                    "It may warrant land-use review in the affected location.",
                    "Assess spatial distribution before intervention.",
                    f"Net change: {item['name']}",
                    "Difference in saved annual class area from first to last complete year",
                    f"Net change of {share:.1f}% of the area between two single-year maps"
                    + {"high": ".",
                       "moderate": f" (the top rating needs ≥{change_limits['high']:.0f}%).",
                       "low": (f"; below {change_limits['moderate']:.0f}% it is close to the level of year-to-year "
                               "classification differences.")}[luc2],
                ))

    vegetation_seasonal = vegetation.get("seasonal") or []
    usable_vegetation = [row for row in vegetation_seasonal
                         if isinstance(row.get("vegetation_km2"), (int, float))]
    if usable_vegetation:
        veg_conf, veg_reason = _satellite_confidence(vegetation.get("monthly") or [], "vegetation_km2",
                                                     (None, "valid"), "NDVI-rule classification")
        mean_area = statistics.fmean(float(row["vegetation_km2"]) for row in usable_vegetation)
        max_row = max(usable_vegetation, key=lambda row: float(row["vegetation_km2"]))
        findings.append(_finding(
            "VEG-01", "rule_based", veg_conf,
            f"Mean seasonal vegetation area is {area_text(mean_area)}; the maximum is "
            f"{max_row['year']} {max_row['season']}.",
            "Vegetation area is relatively higher in the more extensively classified season.",
            "Seasonal patterns may indicate likely cropping periods.",
            "Confirm with land-cover and field evidence.",
            "Seasonal vegetation area", "Mean and maximum of saved seasonal NDVI-rule vegetation area", veg_reason,
        ))

    water_seasonal = water.get("seasonal") or []
    usable_water = [row for row in water_seasonal
                    if isinstance(row.get("water_km2"), (int, float))]
    if usable_water:
        wat_conf, wat_reason = _satellite_confidence(water.get("monthly") or [], "water_km2",
                                                     ("valid", "partial"), "Dynamic World water classification")
        mean_area = statistics.fmean(float(row["water_km2"]) for row in usable_water)
        wettest = max(usable_water, key=lambda row: float(row["water_km2"]))
        driest = min(usable_water, key=lambda row: float(row["water_km2"]))
        findings.append(_finding(
            "WAT-01", "rule_based", wat_conf,
            f"Mean seasonal surface-water area is {area_text(mean_area)}; "
            f"{wettest['year']} {wettest['season']} is highest and "
            f"{driest['year']} {driest['season']} is lowest.",
            "The pattern describes classified water area, not a field-observed surface extent.",
            "Seasonal persistence may inform water-resource review.",
            "Cross-check the Dynamic World product and land-cover water class.",
            "Seasonal surface-water area", "Mean, maximum and minimum of saved seasonal water area", wat_reason,
        ))

    regional_count = groundwater_data.get("regional_station_count", 0)
    if regional_count:
        stations = [row for row in (groundwater or {}).get("stations", [])
                    if row.get("qc_status") == "qc_approved" and isinstance(row.get("distance_km"), (int, float))]
        distances = [float(row["distance_km"]) for row in stations]
        if distances:
            nearest = min(stations, key=lambda row: float(row["distance_km"]))
            nearest_years = len({str(row.get("month", ""))[:4] for row in stations
                                 if row.get("station_id") == nearest.get("station_id")
                                 and isinstance(row.get("groundwater_mbgl"), (int, float))})
            km, yrs = t["confidence_well_km"], t["confidence_well_years"]
            distance = float(nearest["distance_km"])
            gw_conf = next((tier for tier in ("high", "moderate", "low")
                            if distance <= km[tier] and nearest_years >= yrs[tier]), "n/a")
            gw_reason = (f"Nearest well is {distance:.1f} km away with {nearest_years} year"
                         f"{'s' if nearest_years != 1 else ''} of readings"
                         + {"high": "; close and long enough to represent the area.",
                            "moderate": f"; a good local indicator (the top rating needs ≤{km['high']:.0f} km and ≥{yrs['high']} years).",
                            "low": f"; a rough local indicator (moderate needs ≤{km['moderate']:.0f} km and ≥{yrs['moderate']} years).",
                            "n/a": (f"; regional context only (a local rating needs ≤{km['low']:.0f} km and "
                                    f"≥{yrs['low']} years).")}[gw_conf])
            findings.append(_finding(
                "GWR-01", "regional", gw_conf,
                f"{regional_count} groundwater wells are regional, with stations "
                f"{min(distances):.1f}–{max(distances):.1f} km from the AOI.",
                "These observations do not establish AOI-level groundwater conditions.",
                "They provide only regional context.",
                "Assess local wells before making groundwater interventions.",
                "Regional groundwater monitoring coverage",
                "Distinct QC-approved stations outside the AOI", gw_reason,
            ))

    terrain_summary = terrain_result.get("summary") or {}
    slope_classes = terrain_summary.get("slope_classes") or []
    if slope_classes:
        def upper_bound(label: str) -> float | None:
            numbers = re.findall(r"\d+(?:\.\d+)?", label)
            return float(numbers[-1]) if numbers and not label.strip().startswith(">") else None
        # gentle = classes whose upper bound is 3% or less ("0-1", "1-3"); "15-30" is not gentle
        gentle = sum(float(row.get("area_km2") or 0) for row in slope_classes
                     if (bound := upper_bound(str(row.get("class", "")))) is not None and bound <= 3)
        mapped = sum(float(row.get("area_km2") or 0) for row in slope_classes)
        if mapped:
            share = 100 * gentle / mapped
            elevation = terrain_summary.get("elevation") or {}
            relief = (float(elevation["max"]) - float(elevation["min"])
                      if _finite(elevation.get("max")) and _finite(elevation.get("min")) else None)
            relief_limits = t["confidence_relief_m"]
            ter_conf = _tier(relief, relief_limits) if relief is not None else "moderate"
            ter_reason = ("15 m terrain model, not field-measured gradients"
                          + ("." if relief is None else {
                              "high": f"; {relief:.0f} m of relief, well above the model's height error.",
                              "moderate": f"; {relief:.0f} m of relief (the top rating needs ≥{relief_limits['high']:.0f} m).",
                              "low": f"; with only {relief:.0f} m of relief, slope classes sit close to the model's height error.",
                          }[ter_conf]))
            findings.append(_finding(
                "TER-01", "terrain_model", ter_conf,
                f"About {share:.1f}% of the mapped terrain area has gentle slope classes below 3%.",
                "Slope values describe the terrain model, not field-measured gradients.",
                "Gentle terrain may support particular land and water practices, but is not determinative.",
                "Validate slope-sensitive locations in the field.",
                "Mapped gentle-slope share", "Sum of saved low-slope class areas divided by mapped area", ter_reason,
            ))
    return findings


# ---------------------------------------------------------------------------
# Cross-indicator associations (Chapter 7.3)
#
# Rainfall and soil moisture are single reanalysis series for the whole AOI
# (grid ~11-25 km) and groundwater comes from regional wells, so none of them
# varies within the AOI. Every association is therefore tested over time:
#   * monthly series (rainfall, soil moisture, surface-water area, green cover),
#     cloud-screened so that cloud gaps are not read as loss of water or cover;
#   * year-to-year values (monsoon rainfall, pre/post-monsoon well levels,
#     post-monsoon water area), using the same regional mean well-depth series
#     that Chapter 6 shows.
# The water-cycle timing figure compares the calendar-month cycle of all of them.
# Wording deliberately avoids terms blocked by validate_report_language().
# ---------------------------------------------------------------------------

def _month_index(value: Any) -> int | None:
    match = re.fullmatch(r"(\d{4})-(\d{2})", str(value or "")[:7])
    if not match:
        return None
    year, month = int(match.group(1)), int(match.group(2))
    return year * 12 + month - 1 if 1 <= month <= 12 else None


def _finite(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _ranks(values: np.ndarray) -> np.ndarray:
    """Average ranks (ties share the mean rank)."""
    order = np.argsort(values, kind="mergesort")
    ranks = np.empty(len(values), dtype=np.float64)
    ordered = values[order]
    start = 0
    while start < len(values):
        stop = start
        while stop + 1 < len(values) and ordered[stop + 1] == ordered[start]:
            stop += 1
        ranks[order[start:stop + 1]] = (start + stop) / 2 + 1
        start = stop + 1
    return ranks


def spearman_rho(x: list[float], y: list[float]) -> float | None:
    a, b = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    if len(a) < 3 or len(a) != len(b) or np.ptp(a) == 0 or np.ptp(b) == 0:
        return None
    return float(np.corrcoef(_ranks(a), _ranks(b))[0, 1])


def rainfall_vegetation_coupling(climate_monthly: list[dict], vegetation_monthly: list[dict], *,
                                 min_coverage: float, window: int = 3, max_lag: int = 2) -> dict:
    """Temporal association between AOI rainfall and AOI green-cover area.

    Uses only saved monthly series. Vegetation months that are cloud-affected
    (status not valid, or observed_pct below min_coverage) are excluded so that
    cloud gaps are not read as loss of green cover.
    """
    rain: dict[int, float] = {}
    for row in climate_monthly or []:
        index, value = _month_index(row.get("month")), row.get("precipitation_mm")
        if index is not None and _finite(value):
            rain[index] = float(value)

    vegetation: dict[int, float] = {}
    excluded = 0
    for row in vegetation_monthly or []:
        index, value, coverage = _month_index(row.get("month")), row.get("vegetation_km2"), row.get("observed_pct")
        if index is None or not _finite(value):
            continue
        if row.get("status") not in (None, "valid") or (_finite(coverage) and float(coverage) < min_coverage):
            excluded += 1
            continue
        vegetation[index] = float(value)

    def trailing_rain(index: int) -> float | None:
        values = [rain.get(index - offset) for offset in range(window)]
        return sum(values) if all(v is not None for v in values) else None  # type: ignore[arg-type]

    lags = []
    for lag in range(max_lag + 1):
        pairs = [(trailing_rain(index - lag), value) for index, value in sorted(vegetation.items())]
        pairs = [(r, v) for r, v in pairs if r is not None]
        lags.append({"lag_months": lag, "n": len(pairs),
                     "rho": spearman_rho([p[0] for p in pairs], [p[1] for p in pairs])})
    scored = [row for row in lags if row["rho"] is not None]
    best = max(scored, key=lambda row: row["rho"]) if scored else None

    # Interannual: monsoon (Jun-Sep) rainfall total vs following post-monsoon (Oct-Dec) mean green cover.
    yearly = []
    for year in sorted({index // 12 for index in vegetation}):
        monsoon = [rain.get(year * 12 + month - 1) for month in (6, 7, 8, 9)]
        post = [vegetation[year * 12 + month - 1] for month in (10, 11, 12) if (year * 12 + month - 1) in vegetation]
        if all(v is not None for v in monsoon) and post:
            yearly.append({"year": year, "monsoon_rain_mm": sum(monsoon), "post_monsoon_vegetation_km2": sum(post) / len(post)})
    interannual_rho = spearman_rho([r["monsoon_rain_mm"] for r in yearly],
                                   [r["post_monsoon_vegetation_km2"] for r in yearly]) if len(yearly) >= 3 else None

    return {
        "window_months": window,
        "lags": lags,
        "best_lag_months": best["lag_months"] if best else None,
        "rho": best["rho"] if best else None,
        "n_months": best["n"] if best else max((row["n"] for row in lags), default=0),
        "excluded_months": excluded,
        "monsoon_months_retained": sum(1 for index in vegetation if index % 12 + 1 in (6, 7, 8, 9)),
        "interannual": {"n_years": len(yearly), "rho": interannual_rho, "years": yearly},
        "min_coverage_pct": min_coverage,
    }


# ---- shared series helpers -------------------------------------------------

# layers 0-2 are the ERA5-Land depth layers; index 3 is the 0-100 cm root-zone column (water-cycle chart only)
SOIL_LAYER_PATTERNS = (r"(^|_)0_7(cm)?(_|$)", r"(^|_)7_28(cm)?(_|$)", r"(^|_)28_100(cm)?(_|$)", r"(^|_)0_100(cm)?(_|$)")
SOIL_LAYER_LABELS = ("0–7 cm", "7–28 cm", "28–100 cm", "0–100 cm")
MONTH_NAMES = ("January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December")
MONSOON_MONTHS = (6, 7, 8, 9)
PRE_MONSOON_WELL_MONTHS = (4, 5, 6)       # CGWB pre-monsoon round is in May
POST_MONSOON_WELL_MONTHS = (10, 11, 12)   # CGWB post-monsoon round is in November


def _soil_layer_value(row: dict, layer: int) -> float | None:
    """Soil moisture for depth layer 0/1/2 in a monthly row, tolerant of the climate service's key names."""
    for key, value in (row or {}).items():
        normalised = re.sub(r"[^a-z0-9]+", "_", str(key).lower()).replace("_to_", "_")
        if (re.search(r"soil|moist|^sm_|_sm_|surface|middle|deep", normalised)
                and re.search(SOIL_LAYER_PATTERNS[layer], normalised) and _finite(value)):
            return float(value)
    return None


def _rain_series(climate: dict | None) -> dict[int, float]:
    out: dict[int, float] = {}
    for row in (climate or {}).get("monthly") or []:
        index, value = _month_index(row.get("month")), row.get("precipitation_mm")
        if index is not None and _finite(value):
            out[index] = float(value)
    return out


def _soil_series(climate: dict | None, layer: int) -> dict[int, float]:
    out: dict[int, float] = {}
    rows = list((climate or {}).get("monthly") or []) + list(((climate or {}).get("soil_moisture") or {}).get("monthly") or [])
    for row in rows:
        index = _month_index(row.get("month"))
        value = _soil_layer_value(row, layer)
        if index is not None and value is not None and index not in out:
            out[index] = value
    return out


def _screened_series(rows: list[dict], key: str, min_coverage: float,
                     ok_status: tuple = (None, "valid", "partial")) -> tuple[dict[int, float], int]:
    """Monthly satellite series with cloud-affected months removed (status or observed share)."""
    out: dict[int, float] = {}
    excluded = 0
    for row in rows or []:
        index, value, coverage = _month_index(row.get("month")), row.get(key), row.get("observed_pct")
        if index is None or not _finite(value):
            continue
        if row.get("status") not in ok_status or (_finite(coverage) and float(coverage) < min_coverage):
            excluded += 1
            continue
        out[index] = float(value)
    return out, excluded


def lagged_coupling(driver: dict[int, float], target: dict[int, float], *, window: int = 3,
                    max_lag: int = 2, accumulate: bool = True) -> dict:
    """Spearman ρ between a driver (trailing sum or mean over `window` months) and a target, at lags 0..max_lag."""
    def driven(index: int) -> float | None:
        values = [driver.get(index - offset) for offset in range(window)]
        if any(v is None for v in values):
            return None
        return sum(values) if accumulate else sum(values) / window  # type: ignore[arg-type]

    lags = []
    for lag in range(max_lag + 1):
        pairs = [(driven(index - lag), value) for index, value in sorted(target.items())]
        pairs = [(d, v) for d, v in pairs if d is not None]
        lags.append({"lag_months": lag, "n": len(pairs),
                     "rho": spearman_rho([p[0] for p in pairs], [p[1] for p in pairs])})
    scored = [row for row in lags if row["rho"] is not None]
    best = max(scored, key=lambda row: row["rho"]) if scored else None
    return {"window_months": window, "lags": lags,
            "best_lag_months": best["lag_months"] if best else None,
            "rho": best["rho"] if best else None,
            "n_months": best["n"] if best else max((row["n"] for row in lags), default=0)}


def _monsoon_totals(rain: dict[int, float]) -> dict[int, float]:
    out = {}
    for year in sorted({index // 12 for index in rain}):
        values = [rain.get(year * 12 + month - 1) for month in MONSOON_MONTHS]
        if all(v is not None for v in values):
            out[year] = float(sum(values))  # type: ignore[arg-type]
    return out


def theil_sen_slope(x: list[float], y: list[float]) -> float | None:
    """Median of pairwise slopes; robust to outliers and short records."""
    slopes = [(y[j] - y[i]) / (x[j] - x[i]) for i in range(len(x)) for j in range(i + 1, len(x)) if x[j] != x[i]]
    return float(np.median(slopes)) if slopes else None


def _regional_depth_series(groundwater_data: dict) -> dict[int, tuple[float, int]]:
    """Chapter 6 series: mean depth across regional QC-approved stations per month -> (depth m bgl, stations used)."""
    out: dict[int, tuple[float, int]] = {}
    for row in groundwater_data.get("monthly_regional_depth") or []:
        index, depth = _month_index(row.get("month")), row.get("mean_depth_m_bgl")
        if index is not None and _finite(depth):
            out[index] = (float(depth), int(row.get("stations_used") or 0))
    return out


def groundwater_yearly(groundwater_data: dict) -> dict:
    """Per-year values from the same regional mean depth series shown in Chapter 6.

    pre = mean of the Apr-Jun monthly values, post = mean of the Oct-Dec values (CGWB rounds: May, November).
    rise_m = pre - post (positive = water table rose). *_anomaly_m = that year's value minus the mean of the same
    round across years (positive = deeper than usual). *_stations = fewest stations behind any month used.
    """
    series = _regional_depth_series(groundwater_data)
    rounds: dict[tuple[int, str], list[tuple[float, int]]] = {}
    for index, value in series.items():
        year, month = index // 12, index % 12 + 1
        if month in PRE_MONSOON_WELL_MONTHS:
            rounds.setdefault((year, "pre"), []).append(value)
        elif month in POST_MONSOON_WELL_MONTHS:
            rounds.setdefault((year, "post"), []).append(value)
    depth = {key: float(np.mean([v for v, _ in values])) for key, values in rounds.items()}
    count = {key: min(n for _, n in values) for key, values in rounds.items()}
    round_mean = {kind: float(np.mean([v for (y, k), v in depth.items() if k == kind]))
                  for kind in ("pre", "post") if any(k == kind for _, k in depth)}
    out = []
    for year in sorted({y for y, _ in depth}):
        pre, post = depth.get((year, "pre")), depth.get((year, "post"))
        out.append({
            "year": year,
            "pre_depth_m": pre, "post_depth_m": post,
            "rise_m": pre - post if pre is not None and post is not None else None,
            "rise_stations": min(count[(year, "pre")], count[(year, "post")]) if pre is not None and post is not None else 0,
            "pre_anomaly_m": pre - round_mean["pre"] if pre is not None else None, "pre_stations": count.get((year, "pre"), 0),
            "post_anomaly_m": post - round_mean["post"] if post is not None else None, "post_stations": count.get((year, "post"), 0),
        })
    station_counts = [n for _, n in series.values()]
    return {"years": out,
            "stations": groundwater_data.get("regional_stations_with_valid_records", 0),
            "stations_used_range": [min(station_counts), max(station_counts)] if station_counts else None}


def _seasonal_water(water: dict, season: str, min_coverage: float) -> dict[int, float]:
    out = {}
    for row in water.get("seasonal") or []:
        if row.get("season") != season or not _finite(row.get("water_km2")) or not isinstance(row.get("year"), int):
            continue
        if _finite(row.get("valid_month_coverage_pct")) and float(row["valid_month_coverage_pct"]) < min_coverage:
            continue
        out[row["year"]] = float(row["water_km2"])
    return out


def _status(rho: float | None) -> str:
    t = EDITORIAL_TOLERANCES
    if rho is None:
        return "insufficient_data"
    return "established" if rho >= t["coupling_clear_rho"] else "weak" if rho >= t["coupling_weak_rho"] else "not_established"


# ---- water-cycle timing (calendar-month comparison of all water indicators) ----

def water_cycle_timing(*, climate: dict | None, water: dict, vegetation: dict, groundwater_data: dict,
                       crop_green_monthly: list[dict] | None = None) -> dict:
    """Calendar-month means of rainfall, soil moisture by depth, surface-water area, green cover and well level.

    `crop_green_monthly` (crop_intensity.monthly_crop_green) adds green cover on cropland as its own indicator.

    Satellite series are cloud-screened; a calendar month needs data from at least `minimum_cycle_years`
    years. Well level is the Chapter 6 regional mean depth relative to its period mean (positive = shallower).
    Each variable is also rescaled 0-1 over its own cycle so their timing can be compared on one axis.
    """
    t = EDITORIAL_TOLERANCES
    min_cov = t["minimum_valid_observation_share"]
    min_years = t["minimum_cycle_years"]

    def climatology(series: dict[int, float]) -> list[float | None]:
        out = []
        for month in range(12):
            values = [v for index, v in series.items() if index % 12 == month]
            out.append(float(np.mean(values)) if len(values) >= min_years else None)
        return out

    regional = _regional_depth_series(groundwater_data)
    overall = float(np.mean([v for v, _ in regional.values()])) if regional else 0.0
    well_level: dict[int, list[tuple[int, float]]] = {}
    for index, (depth, _) in regional.items():
        well_level.setdefault(index % 12, []).append((index // 12, overall - depth))
    well_cycle = [float(np.mean([v for _, v in well_level[m]]))
                  if len({y for y, _ in well_level.get(m, [])}) >= min_years else None for m in range(12)]

    water_series, _ = _screened_series(water.get("monthly") or [], "water_km2", min_cov)
    green_series, _ = _screened_series(vegetation.get("monthly") or [], "vegetation_km2", min_cov, (None, "valid"))
    crop_series, _ = _screened_series(crop_green_monthly or [], "crop_green_km2", min_cov, (None, "valid"))
    variables = [
        ("rain", "Rainfall", "mm/month", climatology(_rain_series(climate))),
        *[(f"sm{layer}", f"Soil moisture {SOIL_LAYER_LABELS[layer]}", "m³/m³", climatology(_soil_series(climate, layer)))
          for layer in range(3)],
        ("sm_root", f"Soil moisture {SOIL_LAYER_LABELS[3]}", "m³/m³", climatology(_soil_series(climate, 3))),
        ("water_km2", "Surface-water area", "km²", climatology(water_series)),
        ("green_km2", "Green cover", "km²", climatology(green_series)),
        ("crop_green_km2", "Green cover on cropland", "km²", climatology(crop_series)),
        ("well_level_m", "Well water level (regional mean)", "m", well_cycle),
    ]
    months = [{"month": MONTH_NAMES[m][:3], "month_index": m} for m in range(12)]
    summary = []
    rain_peak = None
    for key, label, unit, cycle in variables:
        present = [v for v in cycle if v is not None]
        if len(present) < 3:
            continue
        low, top = min(present), max(present)
        if top == low:          # flat series (e.g. no water detected): nothing to time
            continue
        for m in range(12):
            months[m][key] = cycle[m]
            months[m][f"{key}_n"] = None if cycle[m] is None or top == low else (cycle[m] - low) / (top - low)
        peak = int(np.nanargmax([np.nan if v is None else v for v in cycle]))
        trough = int(np.nanargmin([np.nan if v is None else v for v in cycle]))
        if key == "rain":
            rain_peak = peak
        summary.append({"key": key, "label": label, "unit": unit, "months_with_data": len(present),
                        "complete_cycle": len(present) == 12,
                        "peak_month": MONTH_NAMES[peak], "trough_month": MONTH_NAMES[trough],
                        "peak_index": peak, "trough_index": trough})
    for row in summary:
        row["lag_after_rain_peak_months"] = None if rain_peak is None else (row["peak_index"] - rain_peak) % 12
    return {"months": months, "variables": summary, "rain_peak_index": rain_peak,
            "note": (f"Calendar-month means; satellite months need ≥{min_cov:.0f}% clear-sky coverage and each month "
                     f"needs data from ≥{min_years} years. Well level is the Chapter 6 regional mean depth, shown relative to its "
                     "period mean (positive = shallower)."
                     + (" Crops-only green cover is the green area on cells mapped as Crops in that year's land cover "
                        "(years after the last map use the latest one)."
                        if any(row["key"] == "crop_green_km2" for row in summary) else ""))}


def annual_anomalies(*, climate: dict | None, water: dict, vegetation: dict, groundwater_data: dict,
                     complete_years: list[int], crop_green_monthly: list[dict] | None = None) -> dict:
    """Each indicator's yearly value compared with its own average over the years shown.

    Signs are oriented so that positive always means "more water than average" (wells: shallower).
    Rainfall and soil moisture use complete calendar years only; satellite rows need enough clear-sky data.
    """
    t = EDITORIAL_TOLERANCES
    min_cov = t["minimum_valid_observation_share"]
    complete = set(complete_years or [])

    def by_year(series: dict[int, float], *, total: bool, min_months: int) -> dict[int, float]:
        out = {}
        for year in sorted({index // 12 for index in series}):
            if complete and year not in complete:
                continue
            values = [series[year * 12 + m] for m in range(12) if year * 12 + m in series]
            if len(values) >= min_months:
                out[year] = float(sum(values)) if total else float(np.mean(values))
        return out

    rows_spec: list[tuple[str, str, str, str, dict[int, float]]] = []
    rows_spec.append(("rain", "Rainfall", "mm", "pct", by_year(_rain_series(climate), total=True, min_months=12)))
    for layer in range(3):
        rows_spec.append((f"sm{layer}", f"Soil moisture {SOIL_LAYER_LABELS[layer]}", "m³/m³", "pct",
                          by_year(_soil_series(climate, layer), total=False, min_months=12)))
    green, _ = _screened_series(vegetation.get("monthly") or [], "vegetation_km2", min_cov, (None, "valid"))
    rows_spec.append(("green_km2", "Green cover, all vegetation", "km²", "pct", by_year(green, total=False, min_months=8)))
    crop_green, _ = _screened_series(crop_green_monthly or [], "crop_green_km2", min_cov, (None, "valid"))
    rows_spec.append(("crop_green_km2", "Green cover, crops only", "km²", "pct", by_year(crop_green, total=False, min_months=8)))
    water_annual = {int(r["year"]): float(r["water_km2"]) for r in water.get("annual") or []
                    if isinstance(r.get("year"), int) and _finite(r.get("water_km2"))
                    and (not _finite(r.get("coverage_pct")) or float(r["coverage_pct"]) >= min_cov)}
    rows_spec.append(("water_km2", "Surface water", "km²", "pct", water_annual))
    gw = groundwater_yearly(groundwater_data) if groundwater_data else {"years": []}
    for kind, label in (("pre", "Well level, pre-monsoon"), ("post", "Well level, post-monsoon")):
        values = {r["year"]: -r[f"{kind}_depth_m"] for r in gw.get("years") or []
                  if r.get(f"{kind}_depth_m") is not None and r.get(f"{kind}_stations", 0) >= t["minimum_matched_wells"]}
        rows_spec.append((f"well_{kind}", label, "m", "abs", values))

    rows, years = [], set()
    for key, label, unit, mode, values in rows_spec:
        if len(values) < 3:
            continue
        mean = float(np.mean(list(values.values())))
        if mode == "pct" and abs(mean) < 1e-9:
            continue
        anomalies = {y: (100 * (v - mean) / abs(mean)) if mode == "pct" else (v - mean) for y, v in values.items()}
        ys = sorted(values)
        slope = theil_sen_slope([float(y) for y in ys], [values[y] for y in ys])
        trend = None if slope is None else (100 * slope / abs(mean) if mode == "pct" else slope)
        wettest = max(anomalies, key=lambda y: anomalies[y])
        driest = min(anomalies, key=lambda y: anomalies[y])
        rows.append({
            "key": key, "label": label, "unit": unit, "mode": mode,
            "mean": -mean if key.startswith("well_") else mean,   # wells: report mean depth (m bgl)
            "values": {str(y): (-v if key.startswith("well_") else v) for y, v in values.items()},
            "anomalies": {str(y): a for y, a in anomalies.items()},
            "trend_per_year": trend, "n_years": len(values),
            "highest_year": wettest, "lowest_year": driest,
        })
        years.update(values)
    return {"years": sorted(years), "rows": rows,
            "note": ("Each cell is that year's departure from the indicator's own average over the years shown: per cent "
                     "for rainfall, soil moisture, green cover and surface water, metres for well level. Positive (blue) "
                     "means more water than average; for wells, a shallower water table. Rainfall is the annual total and "
                     "soil moisture the annual mean, both for complete calendar years; green cover is the mean of months with "
                     "≥50% clear-sky coverage (at least 8 per year); surface water is the area wet in any season; "
                     "wells use the Chapter 6 regional mean. Trend is the Theil–Sen slope per year."
                     + (" Crops-only green cover uses each year's own land-cover Crops area, so it also changes when the "
                        "mapped cropland grows or shrinks."
                        if any(row["key"] == "crop_green_km2" for row in rows) else ""))}


# ---- association builders -----------------------------------------------

def _card(base: dict, **fields: Any) -> dict:
    return {**base, **fields}


def _rainfall_surface_water_association(climate: dict | None, water: dict) -> dict:
    t = EDITORIAL_TOLERANCES
    base = {"combination": "Rainfall × surface water",
            "evidence_type": "Reanalysis rainfall × Dynamic World water area (monthly and yearly series)",
            "spatial_reference": "Whole-AOI series; rainfall has one value for the entire AOI",
            "test": "temporal", "rule_ids": ["CLM-02", "WAT-01", "INT-03"]}
    rain = _rain_series(climate)
    water_series, excluded = _screened_series(water.get("monthly") or [], "water_km2", t["minimum_valid_observation_share"])
    coupling = lagged_coupling(rain, water_series, window=3, max_lag=3)
    monsoon = _monsoon_totals(rain)
    post = _seasonal_water(water, "PM", t["minimum_valid_observation_share"])
    dry_next = _seasonal_water(water, "SM", t["minimum_valid_observation_share"])
    pairs_post = [(monsoon[y], post[y]) for y in sorted(monsoon) if y in post]
    pairs_dry = [(monsoon[y], dry_next[y + 1]) for y in sorted(monsoon) if y + 1 in dry_next]
    inter_post = spearman_rho(*zip(*pairs_post)) if len(pairs_post) >= 3 else None
    inter_dry = spearman_rho(*zip(*pairs_dry)) if len(pairs_dry) >= 3 else None
    stats = {**coupling, "excluded_months": excluded, "interannual": {
        "post_monsoon": {"n_years": len(pairs_post), "rho": inter_post},
        "next_dry_season": {"n_years": len(pairs_dry), "rho": inter_dry}}}
    method = ("Spearman rank correlation between monthly AOI surface-water area (months with "
              f"≥{t['minimum_valid_observation_share']:.0f}% clear-sky coverage) and trailing 3-month rainfall at lags 0–3 "
              "months; year-to-year test uses Jun–Sep rainfall against Oct–Dec water area and against the following "
              "Mar–May water area. Monthly values are serially correlated, so ρ is descriptive.")
    water_values = list(water_series.values())
    if water_values and max(water_values) <= 0:
        return _card(base, status="insufficient_data", confidence="n/a",
                     what_data_show=f"No open water was detected in any of the {len(water_values)} cloud-screened months, "
                                    "so there is no water-area series to compare with rainfall.",
                     inference="Open water in the AOI is absent or too small or short-lived to register at 10 m.",
                     site_implication="Surface storage would have to be created; there is no existing open water whose "
                                      "response to rainfall can be judged from satellite data.",
                     requirement="Monsoon-season radar water detection (Sentinel-1) or a field inventory of tanks and ponds.",
                     method=method, statistics=stats)
    if coupling["rho"] is None or coupling["n_months"] < t["minimum_water_months"]:
        return _card(base, status="insufficient_data", confidence="n/a",
                     what_data_show=(f"Only {coupling['n_months']} cloud-screened months with water area are available "
                                     f"({excluded} cloud-affected months excluded), below the {t['minimum_water_months']} "
                                     "needed for the test."),
                     inference="Whether surface water follows rainfall cannot be judged from the current record.",
                     site_implication="Treat the water-area charts in Chapter 6 as descriptive only.",
                     requirement="A longer record, or radar water detection that is not blocked by monsoon cloud.",
                     method=method, statistics=stats)
    rho, lag, n = coupling["rho"], coupling["best_lag_months"], coupling["n_months"]
    status = _status(rho)
    lead = "in the same month" if lag == 0 else f"when rainfall leads by {lag} month{'s' if lag != 1 else ''}"
    shows = (f"Across {n} cloud-screened months, surface-water area rises and falls with the preceding 3-month rainfall "
             f"(Spearman ρ = {rho:.2f}, strongest {lead}); {excluded} cloud-affected months were excluded.")
    inter_bits = []
    if inter_post is not None:
        inter_bits.append(f"monsoon rainfall against post-monsoon water area gives ρ = {inter_post:.2f} over {len(pairs_post)} years")
    if inter_dry is not None:
        inter_bits.append(f"against the next pre-monsoon water area ρ = {inter_dry:.2f} over {len(pairs_dry)} years")
    if inter_bits:
        shows += " Between years, " + "; ".join(inter_bits) + "."
    inference = {
        "established": "Open water in the AOI is filled by the monsoon and drawn down through the dry season, so its extent "
                       "is set mainly by rainfall rather than by canal supply or pumping.",
        "weak": "Rainfall explains part of the rise and fall of open water; canal releases, pumping, tank management "
                "or cloud gaps in the monsoon months also shape it.",
        "not_established": "Open-water extent does not follow rainfall closely. It is more likely managed (canal-fed, "
                           "pumped or regulated tanks), or the monsoon months are too cloud-affected for the link to show.",
    }[status]
    if inter_post is not None and len(pairs_post) >= t["minimum_matched_years"]:
        if inter_post >= t["coupling_clear_rho"]:
            inference += " Wetter monsoons leave more water after the rains, so storage is sensitive to a weak monsoon."
        elif inter_post < t["coupling_weak_rho"]:
            inference += " Post-monsoon water area changes little with the size of the monsoon, which points to regulated storage."
    site = {
        "established": "Surface storage here is rain-dependent: plan dry-season supply on the post-monsoon volume of a "
                       "below-average monsoon, and prioritise desilting and catchment protection of the existing water bodies.",
        "weak": "Confirm in the field which water bodies are canal-fed or pumped before relying on them for dry-season supply.",
        "not_established": "Identify who manages the water bodies and how they are filled before planning around them; "
                           "rainfall alone does not predict how much water they will hold.",
    }[status]
    return _card(base, status=status,
                 confidence="moderate" if status != "not_established" and n >= 2 * t["minimum_water_months"] else "low",
                 what_data_show=shows, inference=inference, site_implication=site,
                 requirement=("Monsoon months are often cloud-masked, so the filling phase is under-sampled. Sentinel-1 "
                              "radar water detection would fill that gap; gauge readings at the main tank would confirm "
                              "the volume response."),
                 method=method, statistics=stats)


def _rainfall_groundwater_association(climate: dict | None, gw_years: dict) -> dict:
    t = EDITORIAL_TOLERANCES
    base = {"combination": "Rainfall × groundwater",
            "evidence_type": "Reanalysis rainfall × regional CGWB well levels (year-to-year)",
            "spatial_reference": "Whole-AOI rainfall against regional wells around the AOI",
            "test": "interannual", "rule_ids": ["CLM-02", "GWR-01", "INT-04"]}
    monsoon = _monsoon_totals(_rain_series(climate))
    years = gw_years.get("years") or []
    pairs = [(monsoon[r["year"]], r["rise_m"]) for r in years
             if r["year"] in monsoon and r["rise_m"] is not None and r["rise_stations"] >= t["minimum_matched_wells"]]
    pre = [(r["year"], r["pre_anomaly_m"]) for r in years
           if r["pre_anomaly_m"] is not None and r["pre_stations"] >= t["minimum_matched_wells"]]
    rho = spearman_rho(*zip(*pairs)) if len(pairs) >= 3 else None
    trend = theil_sen_slope([p[0] for p in pre], [p[1] for p in pre]) if len(pre) >= 3 else None
    trend_rho = spearman_rho([p[0] for p in pre], [p[1] for p in pre]) if len(pre) >= 3 else None
    rises = [p[1] for p in pairs]
    stats = {"n_years": len(pairs), "rho": rho, "pairs": [{"monsoon_rain_mm": a, "rise_m": b} for a, b in pairs],
             "pre_monsoon_trend_m_per_year": trend, "pre_monsoon_trend_rho": trend_rho, "pre_monsoon_years": len(pre),
             "median_rise_m": float(np.median(rises)) if rises else None, "stations": gw_years.get("stations", 0)}
    method = ("Uses the regional mean depth series of Chapter 6 (mean of QC-approved regional stations per month). "
              "Seasonal rise = Apr–Jun mean depth minus Oct–Dec mean depth of the same year, ranked against Jun–Sep "
              "rainfall (Spearman ρ); the long-term trend is the Theil–Sen slope of the pre-monsoon depth. "
              "Wells are regional, not inside the AOI.")
    spread = gw_years.get("stations_used_range")
    if spread and spread[1] and spread[0] < 0.7 * spread[1]:
        method += (f" The number of stations behind the mean varies from {spread[0]} to {spread[1]}, so part of the "
                   "year-to-year change can come from which wells were read.")
    if len(pairs) < t["minimum_matched_years"]:
        return _card(base, status="insufficient_data", confidence="n/a",
                     what_data_show=(f"{'No year has' if not pairs else f'Only {len(pairs)} year' + ('s have' if len(pairs) != 1 else ' has')} "
                                     "both monsoon rainfall and a pre- and post-monsoon "
                                     f"reading from at least {t['minimum_matched_wells']} wells; "
                                     f"{t['minimum_matched_years']} are needed."),
                     inference="Whether recharge follows rainfall cannot be judged from the current well record.",
                     site_implication="Treat the groundwater-level charts in Chapter 6 as descriptive only.",
                     requirement="Paired pre- and post-monsoon readings for more years, ideally from a well inside or next to the AOI.",
                     method=method, statistics=stats)
    status = _status(rho)
    median_rise = stats["median_rise_m"]
    shows = (f"Over {len(pairs)} years, the regional mean water table rises by a median of {_fmt(median_rise, 1)} m "
             f"between the pre- and post-monsoon readings, and the size of the rise ranks with monsoon rainfall at "
             f"ρ = {rho:.2f}.")
    if trend is not None:
        direction = "deepening" if trend > 0 else "rising" if trend < 0 else "stable"
        shows += (f" Pre-monsoon levels show a {direction} tendency of {_fmt(abs(trend), 2)} m per year "
                  f"(Theil–Sen, {len(pre)} years).")
    inference = {
        "established": "Aquifer recharge around the AOI is rain-driven: a good monsoon refills the wells and a weak one "
                       "leaves them lower going into the dry season.",
        "weak": "Recharge follows rainfall only in part; pumping, irrigation return flow or canal seepage also affect "
                "the seasonal rise.",
        "not_established": "The seasonal rise does not track monsoon size, which points to recharge dominated by canal "
                           "seepage or irrigation return flow, or to pumping that masks the rainfall signal.",
    }[status]
    if trend is not None and trend > 0.1 and trend_rho is not None and trend_rho >= t["coupling_weak_rho"]:
        inference += " The deepening pre-monsoon level suggests that extraction is outpacing recharge."
    site = {
        "established": "Recharge structures (percolation tanks, check dams, recharge shafts) should work with the "
                       "natural pattern; dry-season groundwater use should be planned on a below-average monsoon.",
        "weak": "Recharge measures are likely to help, but local abstraction and canal supply need mapping first.",
        "not_established": "Recharge planning should start from an audit of pumping and canal supply rather than rainfall capture.",
    }[status]
    if trend is not None and trend > 0.1:
        site += " A falling pre-monsoon level argues for demand management alongside recharge."
    return _card(base, status=status, confidence="low",
                 what_data_show=shows, inference=inference, site_implication=site,
                 requirement=("Regional wells may not represent the AOI aquifer. A monitored well inside the AOI with "
                              "pre- and post-monsoon readings would turn this into a site-specific recharge estimate."),
                 method=method, statistics=stats)


def _surface_groundwater_association(water: dict, gw_years: dict) -> dict:
    t = EDITORIAL_TOLERANCES
    base = {"combination": "Surface water × groundwater",
            "evidence_type": "Dynamic World water area × regional CGWB well levels (year-to-year)",
            "spatial_reference": "AOI water area against regional wells around the AOI",
            "test": "interannual", "rule_ids": ["WAT-01", "GWR-01", "INT-05"]}
    cov = t["minimum_valid_observation_share"]
    post, dry = _seasonal_water(water, "PM", cov), _seasonal_water(water, "SM", cov)
    years = {r["year"]: r for r in gw_years.get("years") or []}
    pairs_post = [(post[y], -years[y]["post_anomaly_m"]) for y in sorted(post)
                  if y in years and years[y]["post_anomaly_m"] is not None and years[y]["post_stations"] >= t["minimum_matched_wells"]]
    pairs_pre = [(dry[y], -years[y]["pre_anomaly_m"]) for y in sorted(dry)
                 if y in years and years[y]["pre_anomaly_m"] is not None and years[y]["pre_stations"] >= t["minimum_matched_wells"]]
    rho_post = spearman_rho(*zip(*pairs_post)) if len(pairs_post) >= 3 else None
    rho_pre = spearman_rho(*zip(*pairs_pre)) if len(pairs_pre) >= 3 else None
    stats = {"post_monsoon": {"n_years": len(pairs_post), "rho": rho_post},
             "pre_monsoon": {"n_years": len(pairs_pre), "rho": rho_pre}}
    method = ("Yearly Oct–Dec water area against the post-monsoon regional mean depth (Chapter 6 series), and Mar–May "
              "water area against the pre-monsoon depth (Spearman ρ; depth sign reversed, so positive ρ = more open water "
              "in years with shallower wells).")
    primary_rho, primary_n = (rho_post, len(pairs_post)) if len(pairs_post) >= len(pairs_pre) else (rho_pre, len(pairs_pre))
    if all(v <= 0 for v in list(post.values()) + list(dry.values())) and (post or dry):
        return _card(base, status="insufficient_data", confidence="n/a",
                     what_data_show="No open water was detected in the post-monsoon or pre-monsoon seasons, so there is "
                                    "no surface-water series to compare with well levels.",
                     inference="No link between surface storage and the aquifer can be assessed.",
                     site_implication="Any surface-water recharge strategy would rely on new structures.",
                     requirement="A field inventory of tanks and ponds, or radar water detection.",
                     method=method, statistics=stats)
    if primary_rho is None or primary_n < t["minimum_matched_years"]:
        return _card(base, status="insufficient_data", confidence="n/a",
                     what_data_show=(f"{'No year has' if not primary_n else f'Only {primary_n} year' + ('s have' if primary_n != 1 else ' has')} "
                                     "both a cloud-screened seasonal water area and readings "
                                     f"from at least {t['minimum_matched_wells']} wells; {t['minimum_matched_years']} are needed."),
                     inference="Whether surface storage and groundwater rise and fall together cannot be judged.",
                     site_implication="Treat surface water and groundwater as separate indicators for now.",
                     requirement="More years of paired records, ideally with a well beside the main water body.",
                     method=method, statistics=stats)
    status = _status(primary_rho)
    bits = []
    if rho_post is not None:
        bits.append(f"post-monsoon water area and well level give ρ = {rho_post:.2f} over {len(pairs_post)} years")
    if rho_pre is not None:
        bits.append(f"pre-monsoon water area and well level give ρ = {rho_pre:.2f} over {len(pairs_pre)} years")
    shows = "Year to year, " + "; ".join(bits) + " (positive ρ = more open water in years with shallower wells)."
    inference = {
        "established": "Surface storage and the regional aquifer move together: years with more open water are years with "
                       "shallower wells. This fits tanks that recharge the aquifer, or both responding to the same monsoon.",
        "weak": "Surface storage and well levels move together only partly; local pumping or canal supply decouples them in some years.",
        "not_established": "Open-water extent and well levels vary independently, so the water bodies are unlikely to be "
                           "a major recharge source for the wells used here, or the wells are too far away to reflect them.",
    }[status]
    site = {
        "established": "Protecting and desilting existing water bodies is likely to support groundwater as well as "
                       "surface supply; a well beside the main tank would confirm the link.",
        "weak": "Test the recharge role of the main water body with a nearby monitoring well before investing in it for recharge.",
        "not_established": "Plan surface storage and groundwater recharge as separate measures until local monitoring shows a link.",
    }[status]
    return _card(base, status=status, confidence="low", what_data_show=shows, inference=inference,
                 site_implication=site,
                 requirement=("Both series share the monsoon as a driver, so co-movement does not prove recharge from the "
                              "tanks. A well within ~500 m of the main water body, read monthly, would separate the two."),
                 method=method, statistics=stats)


def _soil_moisture_association(climate: dict | None, water: dict, vegetation: dict) -> dict:
    t = EDITORIAL_TOLERANCES
    base = {"combination": "Soil moisture × surface water and green cover",
            "evidence_type": "ERA5-Land soil moisture by depth × Dynamic World water area and NDVI green cover (monthly)",
            "spatial_reference": "Whole-AOI series; soil moisture has one value per depth for the entire AOI",
            "test": "temporal", "rule_ids": ["CLM-03", "VEG-01", "WAT-01", "INT-06"]}
    cov = t["minimum_valid_observation_share"]
    layer = next((l for l in (2, 1, 0) if len(_soil_series(climate, l)) >= 12), None)
    if layer is None:
        return _card(base, status="insufficient_data", confidence="n/a",
                     what_data_show="Monthly soil moisture by depth is not available for this AOI and period.",
                     inference="The role of stored soil water cannot be assessed.",
                     site_implication="Use rainfall timing alone for seasonal planning.",
                     requirement="Monthly soil moisture by depth from the climate service.",
                     method="Not run.", statistics={})
    soil = _soil_series(climate, layer)
    water_series, _ = _screened_series(water.get("monthly") or [], "water_km2", cov)
    green_series, _ = _screened_series(vegetation.get("monthly") or [], "vegetation_km2", cov, (None, "valid"))
    to_water = lagged_coupling(soil, water_series, window=1, max_lag=2, accumulate=False)
    to_green = lagged_coupling(soil, green_series, window=1, max_lag=2, accumulate=False)
    if max(water_series.values(), default=0) <= 0:
        to_water = {**to_water, "rho": None}
    stats = {"layer": SOIL_LAYER_LABELS[layer], "to_water": to_water, "to_green_cover": to_green}
    method = (f"Spearman rank correlation between monthly soil moisture at {SOIL_LAYER_LABELS[layer]} and cloud-screened "
              "monthly surface-water area and green-cover area, with soil moisture leading by 0–2 months.")
    scored = [(name, c) for name, c in (("surface water", to_water), ("green cover", to_green))
              if c["rho"] is not None and c["n_months"] >= t["minimum_matched_months"] // 2]
    if not scored:
        return _card(base, status="insufficient_data", confidence="n/a",
                     what_data_show="Too few cloud-screened months overlap with the soil-moisture record to test the link.",
                     inference="The role of stored soil water cannot be assessed from the current record.",
                     site_implication="Use the soil-moisture timing in the water-cycle figure as descriptive only.",
                     requirement="A longer record of cloud-screened water and green-cover months.",
                     method=method, statistics=stats)
    best_rho = max(c["rho"] for _, c in scored)
    status = _status(best_rho)
    bits = []
    for name, c in scored:
        lag = c["best_lag_months"]
        when = "in the same month" if lag == 0 else f"{lag} month{'s' if lag != 1 else ''} later"
        bits.append(f"{name} ρ = {c['rho']:.2f} ({c['n_months']} months, strongest {when})")
    shows = f"Soil moisture at {SOIL_LAYER_LABELS[layer]} ranks with " + "; ".join(bits) + "."
    green_rho = to_green["rho"] if to_green["rho"] is not None else -1
    water_rho = to_water["rho"] if to_water["rho"] is not None else -1
    inference = {
        "established": ("Stored soil water carries the monsoon into the dry season: "
                        + ("green cover persists while the deeper soil stays wet and fades as it dries"
                           if green_rho >= water_rho else "open water shrinks as the soil profile dries")
                        + ", so the length of the dry-season stress period is set by how long the profile holds moisture."),
        "weak": "Soil moisture explains part of the dry-season decline; irrigation or stored surface water keep some "
                "cover or water in place after the soil dries.",
        "not_established": "Water and green cover do not track soil moisture, which points to irrigation or managed "
                           "storage that is independent of the soil profile.",
    }[status]
    site = {
        "established": "Soil-moisture conservation (mulching, bunding, residue retention) and in-situ water harvesting "
                       "lengthen the green season directly; time rabi sowing and fodder planning to the soil-drying month "
                       "shown in the water-cycle figure.",
        "weak": "Moisture conservation is likely to help rain-fed plots; map irrigated plots separately.",
        "not_established": "Target support through the irrigation and storage system rather than soil-moisture measures.",
    }[status]
    return _card(base, status=status,
                 confidence="moderate" if status == "established" else "low",
                 what_data_show=shows, inference=inference, site_implication=site,
                 requirement=("ERA5-Land soil moisture is a ~11 km model value, not a field measurement. A few soil-moisture "
                              "probes at 30 and 90 cm in representative fields would calibrate the timing."),
                 method=method, statistics=stats)


def _fmt(value: float | None, digits: int = 2) -> str:
    return "n/a" if value is None else f"{value:.{digits}f}"


def _rainfall_vegetation_association(coupling: dict | None) -> dict:
    t = EDITORIAL_TOLERANCES
    base = {
        "combination": "Rainfall × green cover",
        "evidence_type": "Reanalysis rainfall × rule-based NDVI (monthly series)",
        "spatial_reference": "Whole-AOI series; rainfall has one value for the entire AOI",
        "test": "temporal",
        "rule_ids": ["CLM-02", "VEG-01", "INT-01"],
        "requirement": (
            "A map of where green cover depends on rainfall cannot come from rainfall data: the reanalysis grid "
            "(~11–25 km) is larger than the AOI, so every pixel receives the same rainfall. Two routes would add a "
            "spatial view: (1) correlate each pixel's monthly NDVI with this AOI rainfall series using the saved monthly "
            "NDVI rasters, which separates rain-fed pixels (strong response) from irrigated or perennial ones (weak "
            "response); or (2) obtain sub-AOI rainfall from a dense local gauge network."
        ),
    }
    if not coupling or coupling.get("rho") is None or coupling["n_months"] < t["minimum_matched_months"]:
        n = (coupling or {}).get("n_months", 0)
        return {**base, "status": "insufficient_data", "confidence": "n/a",
                "what_data_show": f"Only {n} cloud-screened months are available, below the minimum of "
                                  f"{t['minimum_matched_months']} needed to test whether green cover follows rainfall.",
                "inference": "The relationship cannot be assessed from the current record.",
                "site_implication": "Treat seasonal green-cover patterns in Chapter 5 as descriptive only.",
                "method": "Spearman rank correlation of monthly series (not run: insufficient months).",
                "statistics": coupling or {}}

    rho, lag, n = coupling["rho"], coupling["best_lag_months"], coupling["n_months"]
    status = ("established" if rho >= t["coupling_clear_rho"] else
              "weak" if rho >= t["coupling_weak_rho"] else "not_established")
    inter = coupling.get("interannual") or {}
    inter_rho, inter_n = inter.get("rho"), inter.get("n_years", 0)
    lead = "in the same month" if lag == 0 else f"when rainfall leads by {lag} month{'s' if lag != 1 else ''}"
    shows = (f"Across {n} cloud-screened months, AOI green-cover area rises and falls with the preceding "
             f"{coupling['window_months']}-month rainfall total (Spearman ρ = {rho:.2f}, strongest {lead}). "
             f"{coupling['excluded_months']} cloud-affected months were excluded; "
             f"{coupling['monsoon_months_retained']} monsoon months remain in the test.")
    if inter_rho is not None and inter_n >= t["minimum_matched_years"]:
        shows += (f" Between years, monsoon rainfall and the following post-monsoon green cover give ρ = {inter_rho:.2f} "
                  f"over {inter_n} years.")

    inference = {
        "established": "Green cover in the AOI is largely rain-fed: it expands after the monsoon and contracts as stored "
                       "soil moisture is used up. The lag is the time needed for soil moisture to build and for crops or "
                       "grasses to green up.",
        "weak": "Rainfall explains part of the green-cover cycle; irrigation, perennial vegetation or crop calendars that "
                "are out of step with rainfall also shape it.",
        "not_established": "Green cover does not follow rainfall closely. This points to irrigated or perennial vegetation, "
                           "cropping timed to stored water rather than rain, or cloud gaps that removed too many monsoon "
                           "months for the pattern to show.",
    }[status]
    if inter_rho is not None and inter_n >= t["minimum_matched_years"]:
        if inter_rho >= t["coupling_clear_rho"]:
            inference += " Wetter monsoons are followed by greener post-monsoon seasons, so a poor monsoon is likely to reduce post-monsoon cover."
        elif inter_rho < t["coupling_weak_rho"]:
            inference += " Year-to-year monsoon differences do not clearly carry through to post-monsoon cover, which suggests buffering by irrigation or storage."

    site = {
        "established": "Rain-fed crops and fodder across the AOI share the same monsoon exposure, so rainfall shortfalls "
                       "translate directly into less green cover. This does not show which fields are most rain-dependent: "
                       "use the vegetation persistence map (Chapter 5) — fields green in one season are likely rain-fed, "
                       "fields green in three or four seasons are likely irrigated or perennial.",
        "weak": "Part of the AOI behaves as rain-fed and part does not. Field verification of irrigation sources and crop "
                "calendars is needed before targeting water-harvesting or drought-response measures.",
        "not_established": "Seasonal green cover is not a reliable proxy for rainfall here. Map irrigation sources and "
                           "perennial vegetation in the field before using NDVI to target agricultural support.",
    }[status]
    return {**base, "status": status,
            "confidence": "moderate" if status != "not_established" and n >= 2 * t["minimum_matched_months"] else "low",
            "what_data_show": shows, "inference": inference, "site_implication": site,
            "method": (f"Spearman rank correlation between monthly AOI green-cover area (months with ≥{coupling['min_coverage_pct']:.0f}% "
                       f"clear-sky coverage) and trailing {coupling['window_months']}-month rainfall at lags 0–"
                       f"{len(coupling['lags']) - 1} months; interannual test uses Jun–Sep rainfall against Oct–Dec mean green cover. "
                       "Monthly values are serially correlated, so ρ is descriptive rather than a significance test."),
            "statistics": coupling}


def _integrated_assessment(findings: list[dict], *, climate: dict | None, vegetation: dict,
                           water: dict, groundwater_data: dict) -> list[dict]:
    # A card is shown whenever both modules ran; if their series are too short the card says
    # "insufficient data" rather than disappearing, so the reader sees what was attempted.
    rule_ids = {finding["rule_id"] for finding in findings}
    has_rain = bool(climate) or "CLM-02" in rule_ids
    has_veg = bool(vegetation) or "VEG-01" in rule_ids
    has_water = bool(water) or "WAT-01" in rule_ids
    has_wells = bool(_regional_depth_series(groundwater_data)) or bool(groundwater_data.get("stations"))
    gw_years = groundwater_yearly(groundwater_data) if has_wells else {"years": [], "stations": 0}
    rows: list[dict] = []
    if has_rain and has_veg:
        coupling = rainfall_vegetation_coupling(
            (climate or {}).get("monthly") or [], vegetation.get("monthly") or [],
            min_coverage=EDITORIAL_TOLERANCES["minimum_valid_observation_share"])
        rows.append(_rainfall_vegetation_association(coupling))
    if has_rain and has_water:
        rows.append(_rainfall_surface_water_association(climate, water))
    if has_rain and has_wells:
        rows.append(_rainfall_groundwater_association(climate, gw_years))
    if has_water and has_wells:
        rows.append(_surface_groundwater_association(water, gw_years))
    if any(_soil_series(climate, layer) for layer in range(3)) and (has_water or has_veg):
        rows.append(_soil_moisture_association(climate, water, vegetation))
    return rows


def _sector_priorities(findings: list[dict], groundwater_data: dict) -> list[dict]:
    by_rule = {finding["rule_id"]: finding for finding in findings}
    priorities: list[dict] = []

    if "VEG-01" in by_rule:
        priorities.append({
            "sector": "Agriculture",
            "issue_and_location": "Seasonal vegetation area across the AOI",
            "evidence": "VEG-01 · rule-based NDVI · saved seasonal period",
            "rule_ids": ["VEG-01"],
            "suggested_response": "Consider comparing cropping timing with the seasonal vegetation pattern.",
            "status": "Potential intervention requiring assessment",
            "validation": "Field verification and land-cover/cropping confirmation",
        })
    if "CLM-02" in by_rule:
        priorities.append({
            "sector": "Water resource management",
            "issue_and_location": "Concentration of rainfall in a limited calendar period",
            "evidence": "CLM-02 · reanalysis rainfall · complete-year period",
            "rule_ids": ["CLM-02"],
            "suggested_response": "Assess seasonal capture and storage capacity where rainfall concentration is relevant.",
            "status": "Potential intervention requiring assessment",
            "validation": "Local gauge data and storage feasibility assessment",
        })
    if "WAT-01" in by_rule:
        priorities.append({
            "sector": "Watershed development",
            "issue_and_location": "Seasonal surface-water area across the AOI",
            "evidence": "WAT-01 · rule-based surface-water product",
            "rule_ids": ["WAT-01"],
            "suggested_response": "Consider locating field checks in areas identified by the seasonal water pattern.",
            "status": "Potential intervention requiring assessment",
            "validation": "Field observation and land-cover water cross-check",
        })
    if "GWR-01" in by_rule and groundwater_data.get("regional_station_count", 0) > 0:
        priorities.append({
            "sector": "Groundwater management",
            "issue_and_location": "Regional groundwater monitoring outside the AOI",
            "evidence": "GWR-01 · regional India-WRIS stations",
            "rule_ids": ["GWR-01"],
            "suggested_response": "Assess local groundwater evidence before any AOI-level groundwater action.",
            "status": "Potential intervention requiring assessment",
            "validation": "Install or verify wells inside or immediately around the AOI",
        })
    if "TER-01" in by_rule:
        priorities.append({
            "sector": "Land and ecosystem management",
            "issue_and_location": "Terrain slope pattern across mapped AOI reaches",
            "evidence": "TER-01 · terrain model",
            "rule_ids": ["TER-01"],
            "suggested_response": "Consider slope-sensitive field checks for land and erosion management.",
            "status": "Potential intervention requiring assessment",
            "validation": "Field slope and erosion assessment",
        })
    return [row for row in priorities if row.get("rule_ids")]
def build_report(*, batch: dict, analyses: dict[str, dict], results: dict[str, dict | None],
                 geometry: dict, climate: dict | None, groundwater: dict | None,
                 runoff: dict | None = None,
                 climate_error: str | None = None, groundwater_error: str | None = None,
                 generated_at: str | None = None, spatial: dict | None = None,
                 landscape_water: dict | None = None, crop_intensity: dict | None = None,
                 crop_seasons: dict | None = None, crop_green_monthly: list[dict] | None = None,
                 crop_change: dict | None = None) -> dict:
    """Build a report object. `results` contains only completed saved module outputs.

    `spatial` is accepted for backward compatibility and ignored (the terrain x water overlay was removed).
    `landscape_water` is the "summary" from landscape_water.compute_landscape_water plus a
    "preview_url" for its map layers (section 7.2); omit it and the report falls back to the
    indicative slope x soil table.
    `crop_intensity` is crop_intensity.compute_crop_intensity output plus a "preview_url" (section 5.3).
    `crop_seasons` is crop_intensity.compute_agri_crop_intensity output plus a "preview_url" (section 5.3).
    `crop_green_monthly` is crop_intensity.monthly_crop_green output (water cycle, section 7.3).
    `crop_change` is crop_change.crop_change output plus "preview_url" and "rainfall" (section 5.4).
    """
    start_year, end_year = int(batch["start_year"]), int(batch["end_year"])
    selected = set(batch.get("selected_analyses") or [])
    module_data: dict[str, dict] = {}

    for key, id_field in (("area_profile", "area_profile_id"), ("terrain", "terrain_id"),
                          ("vegetation", "vegetation_id"), ("water", "water_id")):
        row = analyses.get(key) or {}
        result = results.get(key)
        status = _state(row.get("status"), result, key in selected)
        if key in selected and row.get("status") is None and batch.get("status") in ("queued", "running"):
            status = "pending"
        reason = row.get("error") if status == "failed" else None
        metrics: dict = {}
        coverage: dict = {}
        source: dict = {}
        if result:
            source = _pick_source(result)
            module_data[key] = _module(key, status, row.get("id"), source, {}, {}, reason)
            module_data[key]["data"] = result
            if key == "area_profile":
                metrics = _area_metrics(result)
                coverage = {"years": result.get("years"), "aoi": result.get("aoi")}
            elif key == "terrain":
                metrics = _terrain_metrics(result, runoff)
                coverage = metrics["summary"]["spatial_coverage"] or {}
            else:
                metrics = _series_metrics(result, key)
                coverage = result.get("coverage") or {}
        module_data[key] = _module(key, status, row.get("id"), source, metrics, coverage, reason)
        if result:
            module_data[key]["data"] = {**result, "runoff": runoff,
                                         "runoff_id": batch.get("runoff_id") if runoff else None} if key == "terrain" else result

    climate_metrics: dict = {}
    climate_source = (climate or {}).get("sources") or {}
    has_climate_values = bool(climate and any(
        row.get("precipitation_mm") is not None or row.get("temperature_c") is not None
        for row in climate.get("monthly", [])))
    climate_status = ("completed" if has_climate_values else
                      "failed" if climate_error else "not_assessed")
    if climate:
        climate_metrics = {
            "monthly": _metric(climate.get("monthly"), "mm, °C, m³/m³", "Open-Meteo cached/query response",
                                "Provider monthly AOI aggregates; area weighted by AOI/cell overlap",
                                [climate.get("start_date"), climate.get("end_date")], climate.get("summary")),
            "annual": _metric(climate.get("annual"), "mm and °C", "Open-Meteo cached/query response",
                              "Provider annual aggregates; only complete years are candidates for baseline comparisons",
                              [start_year, end_year]),
            "soil_moisture": _metric(climate.get("soil_moisture"), "m³/m³", "Open-Meteo cached/query response",
                                     "Saved climate-service soil-moisture products by depth layer",
                                     [climate.get("start_date"), climate.get("end_date")]),
        }
    module_data["climate"] = _module("climate", climate_status, source=climate_source,
                                      metrics=climate_metrics,
                                      coverage=(climate or {}).get("summary") or {},
                                      reason=climate_error or (None if has_climate_values else "No climate values are available for this AOI and period."))
    module_data["climate"]["data"] = climate or {}
    module_data["climate"]["metrics"].update({
        "rainfall_monthly_climatology": _metric((climate or {}).get("monthly_climatology"), "mm/month",
            "Open-Meteo cached/query response", "Existing calendar-month rainfall distribution", [start_year, end_year]),
        "temperature_monthly_climatology": _metric((climate or {}).get("temperature_climatology"), "°C",
            "Open-Meteo cached/query response", "Existing calendar-month temperature distribution", [start_year, end_year]),
        "spatial_distribution": _metric((climate or {}).get("spatial_distribution"), "mm and °C",
            "Open-Meteo cached/query response", "Existing intersecting climate grid-cell summaries", [start_year, end_year]),
    })

    groundwater_data: dict = {}
    groundwater_metrics: dict = {}
    gw_status = ("not_selected" if "groundwater" not in selected else
                 "completed" if groundwater and any(
                     row.get("qc_status") == "qc_approved" and row.get("groundwater_mbgl") is not None
                     for row in groundwater.get("stations", [])) else
                 "failed" if groundwater_error else "not_assessed")
    if groundwater:
        groundwater_data, groundwater_metrics = _groundwater_metrics(
            groundwater, geometry, start_year, end_year)
    groundwater_data["analysis"] = groundwater or {}
    module_data["groundwater"] = _module(
        "groundwater", gw_status, source=(groundwater or {}).get("source"),
        metrics=groundwater_metrics,
        coverage={"station_count": groundwater_data.get("station_count", 0),
                  "inside_aoi_station_count": groundwater_data.get("inside_aoi_station_count", 0),
                  "regional_station_count": groundwater_data.get("regional_station_count", 0)},
        reason=groundwater_error or ("No QC-approved groundwater depth records are available for this period."
                                     if "groundwater" in selected and gw_status == "not_assessed" else None))
    module_data["groundwater"]["data"] = groundwater_data.get("analysis", {})

    flags: list[dict] = []
    not_assessed: list[dict] = []
    for name, module in module_data.items():
        if module["status"] != "completed":
            not_assessed.append({"module": name, "status": module["status"],
                                 "reason": module["reason"] or "Required module output is unavailable."})
        module["disposition"] = "E" if name in ("area_profile", "climate", "groundwater") else "S"
        module["placement"] = "main"
        module["insights"] = []
        module["confidence"] = ("n/a" if module["status"] != "completed"
                                else "moderate")   # replaced by the weakest of its findings below, if any
        module["data_quality_notes"] = []
    if module_data["climate"]["status"] == "completed":
        flags.append({"id": "coarse_climate_grid", "severity": "note", "modules": ["climate"],
                      "message": "Climate values are reanalysis estimates from grids coarser than most local landscape features."})
    if module_data["groundwater"]["status"] == "completed" and groundwater_data.get("regional_station_count", 0):
        flags.append({"id": "regional_wells", "severity": "caution", "modules": ["groundwater"],
                      "message": "Groundwater observations are from regional stations outside the AOI; they are not AOI-level measurements."})
    if module_data["terrain"]["status"] == "completed":
        flags.append({"id": "potential_terrain_classes", "severity": "note", "modules": ["terrain"],
                      "message": "Terrain accumulation and runoff products are potential, context-dependent model outputs."})
    if module_data["vegetation"]["status"] == "completed":
        flags.append({"id": "rule_based_vegetation", "severity": "note", "modules": ["vegetation"],
                      "message": "Vegetation area is based on configured NDVI rules and is not a validated land-cover map."})
    if module_data["water"]["status"] == "completed":
        flags.append({"id": "rule_based_surface_water", "severity": "note", "modules": ["water"],
                      "message": "Surface-water area is based on Dynamic World metrics and configured classification rules."})
    for name, result in (("vegetation", results.get("vegetation")), ("water", results.get("water"))):
        rows = (result or {}).get("monthly") or []
        affected = [row for row in rows if row.get("status") not in (None, "valid")]
        if affected:
            flags.append({"id": f"{name}_coverage_gaps", "severity": "caution", "modules": [name],
                          "periods": [row.get("month") for row in affected],
                          "message": f"{len(affected)} monthly {name} records are partial, unavailable, or otherwise not fully valid."})
    area_result = results.get("area_profile") or {}
    if any((year.get("unclassified_area_km2") or 0) > 0 for year in area_result.get("annual", [])):
        flags.append({"id": "land_cover_unclassified_area", "severity": "caution", "modules": ["area_profile"],
                      "message": "One or more annual land-cover outputs include unclassified area."})
    terrain_coverage = (results.get("terrain") or {}).get("summary") or {}
    if terrain_coverage.get("aoi_pixels") and terrain_coverage.get("valid_aoi_pixels") is not None and terrain_coverage["valid_aoi_pixels"] < terrain_coverage["aoi_pixels"]:
        flags.append({"id": "terrain_nodata", "severity": "caution", "modules": ["terrain"],
                      "message": "Terrain products contain NoData within the rasterized AOI."})
    from . import references
    dem_source = ((results.get("terrain") or {}).get("source") or {}).get("dem") or {}
    composition = dem_source.get("composition") or {}
    filled = (composition.get("copernicus_pct") or 0) + (composition.get("interpolation_pct") or 0)
    if filled >= 0.05:
        flags.append({"id": "terrain_dem_filled", "severity": "note", "modules": ["terrain"],
                      "message": f"{filled:.1f}% of the AOI's elevation fills GEM-15 gaps: "
                                 f"{composition.get('copernicus_pct') or 0:.1f}% from elevation-corrected Copernicus GLO-30 (a modified delta surface "
                                 f"fill after {references.entry('grohman2006')['cite']}, with distance-aware interpolation "
                                 f"informed by {references.entry('tao2024')['cite']}) "
                                 f"(30 m detail, a surface model) and {composition.get('interpolation_pct') or 0:.1f}% "
                                 "by short-range interpolation."})
    if dem_source.get("flags"):
        flags.append({"id": "terrain_dem_review", "severity": "caution", "modules": ["terrain"],
                      "message": "Hybrid DEM quality checks flagged this area for review: "
                                 + "; ".join(dem_source["flags"]) + "."})
    if groundwater and any(row.get("qc_status") != "qc_approved" for row in groundwater.get("stations", [])):
        flags.append({"id": "groundwater_qc_exclusions", "severity": "caution", "modules": ["groundwater"],
                      "message": "Some station-month records are not QC-approved and are excluded from reported depth summaries."})

    transition_flows = (area_result.get("transitions") or {}).get("flows") or []
    persistence_flows = [row for row in transition_flows
                         if str(row.get("source")) == str(row.get("target"))]
    if persistence_flows:
        flags.append({"id": "DQ-01", "severity": "note", "modules": ["area_profile"],
                      "message": "Same-class land-cover transitions are persistence, not change."})
        for row in persistence_flows:
            row["disposition"] = "R"

    for name in ("vegetation", "water"):
        result = results.get(name) or {}
        monthly = result.get("monthly") or []
        compared = [row for row in monthly
                    if row.get("status") in (None, "valid")]
        if len(compared) < 2:
            first_share = last_share = None
        else:
            first_share = compared[0].get("observed_pct")
            last_share = compared[-1].get("observed_pct")
        if isinstance(first_share, (int, float)) and isinstance(last_share, (int, float)):
            if abs(float(first_share) - float(last_share)) > 20:
                flags.append({"id": "DQ-03", "severity": "caution", "modules": [name],
                              "message": f"{name.title()} change is withheld because endpoint coverage differs by more than 20 percentage points."})
        seasonal = result.get("seasonal") or []
        low_coverage = [row for row in seasonal
                        if isinstance(row.get("valid_share"), (int, float))
                        and float(row["valid_share"]) < EDITORIAL_TOLERANCES["minimum_valid_observation_share"]]
        if low_coverage:
            flags.append({"id": "DQ-04", "severity": "caution", "modules": [name],
                          "periods": [row.get("month") or f"{row.get('year')} {row.get('season')}"
                                      for row in low_coverage],
                          "message": f"{name.title()} seasonal statistics carry a coverage caveat below the 50% valid-observation threshold."})

    if groundwater_data.get("regional_station_count", 0) == 0 and groundwater_data.get("station_count", 0) > 0:
        flags.append({"id": "DQ-05", "severity": "note", "modules": ["groundwater"],
                      "message": "No groundwater station is inside the AOI; AOI-level groundwater findings remain regional."})

    matched_seasons = len({row.get("month") for row in (groundwater or {}).get("stations", [])
                           if row.get("qc_status") == "qc_approved" and row.get("groundwater_mbgl") is not None})
    matched_wells = len({row.get("station_id") for row in (groundwater or {}).get("stations", [])
                         if row.get("qc_status") == "qc_approved" and row.get("groundwater_mbgl") is not None})
    if matched_seasons > 0 and (matched_seasons < 4 or matched_wells < 3):
        flags.append({"id": "DQ-06", "severity": "caution", "modules": ["groundwater"],
                      "message": "Groundwater comparison is indicative because matched seasons or wells are below the configured minimum."})

    water_change = (results.get("water") or {}).get("change")
    water_classes = []
    for year_row in area_result.get("annual") or []:
        water_class = next((item for item in year_row.get("classes") or []
                            if str(item.get("name", "")).casefold() == "water"), None)
        if water_class:
            water_classes.append((year_row["year"], float(water_class.get("area_km2") or 0)))
    if isinstance(water_change, dict) and len(water_classes) >= 2:
        lc_change = water_classes[-1][1] - water_classes[0][1]
        product_change = water_change.get("change_km2")
        if isinstance(product_change, (int, float)) and (lc_change * float(product_change) < 0):
            flags.append({"id": "DQ-02", "severity": "caution", "modules": ["water", "area_profile"],
                          "message": "Surface-water change disagrees in direction with the land-cover water class; the statistic is withheld."})

    missing_sources = []
    for name, module in module_data.items():
        if module["status"] == "completed" and not module["source"]:
            missing_sources.append(name)
    if missing_sources:
        flags.append({"id": "DQ-08", "severity": "caution", "modules": missing_sources,
                      "message": "Required source metadata is empty; affected source blocks are omitted."})

    for name, result in (("vegetation", results.get("vegetation")),
                         ("water", results.get("water")),
                         ("area_profile", results.get("area_profile"))):
        if result is not None and result.get("map_unavailable"):
            flags.append({"id": "DQ-09", "severity": "caution", "modules": [name],
                          "message": "Map layer is unavailable and omitted without placeholder text."})

    for name, result in (("soil_profile", area_result.get("soil_profile")),
                         ("aquifer_profile", area_result.get("aquifer_profile")),
                         ("soil_type_profile", area_result.get("soil_type_profile"))):
        categories = (result or {}).get("categories") or []
        if len(categories) == 1:
            flags.append({"id": "DQ-10", "severity": "note", "modules": ["area_profile"],
                          "element": name,
                          "message": "A single-class composition is rendered as text instead of a figure."})

    dq11_modules: list[str] = []
    dq11_period: str | None = None
    for name, result in (("vegetation", results.get("vegetation")),
                         ("water", results.get("water"))):
        for row in (result or {}).get("monthly") or []:
            month = str(row.get("month") or "")
            if month.endswith("-12") and datetime.now(timezone.utc).year == int(month[:4]):
                if name not in dq11_modules:
                    dq11_modules.append(name)
                dq11_period = dq11_period or month
    # One DQ-11 flag covering every affected module, not one per module (P9).
    if dq11_modules:
        flags.append({"id": "DQ-11", "severity": "caution", "modules": dq11_modules,
                      "period": dq11_period,
                      "message": "Incomplete current-year December period is excluded from annual statistics."})

    grid_resolution = (climate or {}).get("resolution_km")
    aoi_area_km2 = next((module_result.get("aoi", {}).get("area_km2") for module_result in
                         (results.get("area_profile"), results.get("vegetation"), results.get("water"))
                         if module_result and module_result.get("aoi", {}).get("area_km2") is not None), None)
    if isinstance(aoi_area_km2, (int, float)) and aoi_area_km2 < 1:
        flags.append({"id": "DQ-12", "severity": "caution", "modules": ["climate"],
                      "grid_resolution_km": grid_resolution,
                      "message": "AOI is under 1 km²; climate findings carry lower confidence due to reanalysis grid scale."})

    findings = _rule_findings(
        climate=climate, groundwater_data=groundwater_data,
        area_result=area_result, vegetation=results.get("vegetation") or {},
        water=results.get("water") or {}, terrain_result=results.get("terrain") or {},
        groundwater=groundwater, flags=flags,
    )
    crop_finding = crop_intensity_finding(crop_intensity, findings, crop_seasons)
    if crop_finding:
        after = next((index for index, finding in enumerate(findings) if finding["rule_id"] == "VEG-01"), len(findings) - 1)
        findings.insert(after + 1, crop_finding)

    # V1 does not infer cross-dataset relationships until the missing specification
    # defines a minimum paired-sample rule. The inputs remain available for chapters.
    insight_catalogue = [
        {"id": "climate_vegetation", "modules": ["climate", "vegetation"], "status": "not_assessed",
         "reason": "A defensible paired-period rule is pending the Logic and Data-Flag Specification."},
        {"id": "rain_soilmoisture_vegetation", "modules": ["climate", "vegetation"], "status": "not_assessed",
         "reason": "A defensible paired-period rule is pending the Logic and Data-Flag Specification."},
        {"id": "landcover_vegetation_water", "modules": ["area_profile", "vegetation", "water"], "status": "not_assessed",
         "reason": "Cross-product comparison criteria are pending specification validation."},
        {"id": "terrain_soil_accumulation", "modules": ["terrain", "area_profile"], "status": "not_assessed",
         "reason": "Spatial overlap calculation and minimum coverage criteria are pending specification validation."},
        {"id": "aquifer_groundwater", "modules": ["area_profile", "groundwater"], "status": "not_assessed",
                  "reason": "Groundwater stations are regional unless located inside the AOI; causal interpretation is not supported."},
    ]
    aoi_area_km2 = next((module_result.get("aoi", {}).get("area_km2") for module_result in
                         (results.get("area_profile"), results.get("vegetation"), results.get("water"))
                         if module_result and module_result.get("aoi", {}).get("area_km2") is not None), None)
    for finding in findings:
        rule_id = finding["rule_id"]
        for name, module in module_data.items():
            if ((rule_id.startswith("CLM") and name == "climate")
                    or (rule_id.startswith("LUC") and name == "area_profile")
                    or (rule_id.startswith(("VEG", "CRP")) and name == "vegetation")
                    or (rule_id.startswith("WAT") and name == "water")
                    or (rule_id.startswith("GWR") and name == "groundwater")
                    or (rule_id.startswith("TER") and name == "terrain")
                    or (rule_id.startswith("SOL") and name == "area_profile")):
                module["insights"].append(finding)
    # a completed module takes the weakest confidence among its rated findings
    for module in module_data.values():
        rated = [f["confidence"] for f in module["insights"] if f["confidence"] in ("high", "moderate", "low")]
        if module["status"] == "completed" and rated:
            module["confidence"] = _min_tier(*rated)
    integrated_assessment = _integrated_assessment(
        findings, climate=climate, vegetation=results.get("vegetation") or {},
        water=results.get("water") or {}, groundwater_data=groundwater_data)
    water_cycle = water_cycle_timing(climate=climate, water=results.get("water") or {},
                                     vegetation=results.get("vegetation") or {}, groundwater_data=groundwater_data,
                                     crop_green_monthly=crop_green_monthly)
    complete_years = list(range(start_year, min(end_year, datetime.now(timezone.utc).year - 1) + 1))
    water_anomalies = annual_anomalies(climate=climate, water=results.get("water") or {},
                                       vegetation=results.get("vegetation") or {}, groundwater_data=groundwater_data,
                                       complete_years=complete_years, crop_green_monthly=crop_green_monthly)
    catalogue_ids = {
        "INT-01": ("climate_vegetation", ["climate", "vegetation"]),
        "INT-03": ("climate_surface_water", ["climate", "water"]),
        "INT-04": ("climate_groundwater", ["climate", "groundwater"]),
        "INT-05": ("surface_groundwater", ["water", "groundwater"]),
        "INT-06": ("soil_moisture_water_vegetation", ["climate", "water", "vegetation"]),
    }
    for row in integrated_assessment:
        catalogue_id, modules = catalogue_ids.get(row["rule_ids"][-1], (None, []))
        entry = next((item for item in insight_catalogue if item["id"] == catalogue_id), None)
        if entry is None and catalogue_id:
            entry = {"id": catalogue_id, "modules": modules}
            insight_catalogue.append(entry)
        if entry is not None:
            entry["status"] = row["status"]
            entry["reason"] = row["method"]
    sector_priorities = _sector_priorities(findings, groundwater_data)
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "template_version": REPORT_TEMPLATE_VERSION,
        "report_id": f"{batch['id']}:{REPORT_TEMPLATE_VERSION}",
        "generated_at": generated_at or datetime.now(timezone.utc).isoformat(),
        "aoi": {"geometry": geometry,
                "area_km2": aoi_area_km2,
                "administrative_areas": (results.get("area_profile") or {}).get("administrative_areas", []),
                "administrative_warnings": (results.get("area_profile") or {}).get("administrative_warnings", [])},
        "period": {"requested_start_year": start_year, "requested_end_year": end_year,
                   "complete_calendar_years": list(range(start_year, min(end_year, datetime.now(timezone.utc).year - 1) + 1))},
        "batch": {"id": batch["id"], "run_id": batch.get("run_id"), "status": batch.get("status"),
                  "selected_modules": sorted(selected)},
        "modules": module_data,
        "findings": findings,
        "integrated_assessment": integrated_assessment,
        "water_cycle": water_cycle,
        "confidence_rules": confidence_rules(),
        "landscape_water": landscape_water,
        "crop_intensity": crop_intensity,
        "crop_seasons": crop_seasons,
        "crop_change": crop_change,
        "water_anomalies": water_anomalies,
        "sector_priorities": sector_priorities,
        "insight_catalogue": insight_catalogue,
        "data_quality": {"flags": flags, "not_assessed": not_assessed,
                          "provisional_rules": ["Cross-dataset associations are tested over time only (INT-01, INT-03 to INT-06): rainfall, soil moisture and regional wells have no within-AOI variation. Thresholds are listed in EDITORIAL_TOLERANCES."]},
        "references": _references(results, climate, groundwater),
        "groundwater": {key: groundwater_data.get(key, 0) for key in (
            "station_count", "inside_aoi_station_count", "regional_station_count",
            "regional_stations_with_valid_records", "valid_station_months", "monthly_regional_depth",
        )},
        "cache": {"key": None, "hit": False},
            "editorial": {
                "element_register": ELEMENT_REGISTER,
                "disposition_summary": {
                    "essential": ["C1", "C2", "C4", "C6", "A2", "A6", "T6", "T7", "T12",
                                  "L4", "L5", "L8", "V5", "S3", "G2", "G4"],
                    "supporting": ["C9", "T4", "T9", "L8", "W3", "V2", "V6", "S1", "S4", "G3"],
                    "technical": ["A4", "T3", "T8", "T11", "T13", "V3", "V4", "S2", "G5", "G7", "G9"],
                    "removed": ["C7", "C8", "A13", "L2", "L7", "W5", "V7", "S5"],
                },
            },
    }