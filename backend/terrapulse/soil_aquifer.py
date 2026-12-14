import hashlib
import json
import logging
import os
import pickle
from functools import lru_cache
from pathlib import Path

import pyogrio
import shapely
import pandas as pd
from shapely import make_valid
from shapely.geometry import mapping
from shapely.ops import transform, unary_union
from shapely.validation import explain_validity
from pyproj import CRS, Transformer

from . import references


CONFIG_PATH = Path(__file__).resolve().parents[1] / "config" / "soil_aquifer_classification.json"
ROOT = Path(__file__).resolve().parents[2]
REPAIR_CACHE_VERSION = 1
log = logging.getLogger(__name__)
SQM_TO_KM2 = 1e-6
SQM_TO_HECTARES = 1e-4
PROFILE_VERSION = "soil-aquifer-major-v2"
SOIL_TYPE_PROFILE_VERSION = "soil-type-aesr-v2"


@lru_cache(maxsize=1)
def load_classification():
    return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def _repair_cache_dir() -> Path:
    """<cache_dir>/soil_aquifer: CACHE_DIR or [paths] cache_dir, default data/cache/soil_aquifer."""
    from .settings import SettingsError, load
    try:
        return load().cache_dir / "soil_aquifer"
    except (SettingsError, OSError) as exc:
        log.warning("Using the default soil/aquifer cache folder (settings unavailable: %s)", exc)
        return ROOT / "data" / "cache" / "soil_aquifer"


def load_source(dataset):
    """Read the raw national layer. Not memoised: only the builders below call it, and their repaired or
    projected results are what stay cached, so keeping the raw frame too would hold a third copy in memory."""
    config = load_classification()
    settings = config["source"][dataset]
    path = Path(__file__).resolve().parents[2] / settings["path"]
    frame = pyogrio.read_dataframe(str(path), layer=settings["layer"])
    frame = frame[~frame.geometry.isna()].copy()
    return frame, settings


def _repair_cache_path(dataset, kind, extra=None):
    """Disk-cache file for repaired geometries; its name changes whenever the source file or its settings change."""
    settings = load_classification()["source"][dataset]
    stat = (ROOT / settings["path"]).stat()
    key = json.dumps([REPAIR_CACHE_VERSION, kind, settings, extra, stat.st_size, stat.st_mtime_ns,
                      shapely.__version__, shapely.geos_version], sort_keys=True, default=str)
    return _repair_cache_dir() / f"{dataset}-{kind}-{hashlib.sha256(key.encode()).hexdigest()[:16]}.pkl"


def _disk_cached(dataset, kind, build, extra=None):
    """Validating and repairing the national polygons takes tens of seconds, but depends only on the source file."""
    try:
        path = _repair_cache_path(dataset, kind, extra)
    except (OSError, KeyError) as exc:
        log.warning("Repair cache unavailable for %s: %s", dataset, exc)
        return build()
    if path.is_file():
        try:
            with path.open("rb") as handle:
                return pickle.load(handle)
        except Exception as exc:  # corrupt or incompatible cache: rebuild it
            log.warning("Ignoring unreadable repair cache %s: %s", path.name, exc)
    value = build()
    temporary = path.with_name(f"{path.stem}.{os.getpid()}.partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        for old in path.parent.glob(f"{dataset}-{kind}-*.pkl"):
            old.unlink(missing_ok=True)
        with temporary.open("wb") as handle:
            pickle.dump(value, handle, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(temporary, path)
    except OSError as exc:
        log.warning("Could not save repair cache %s: %s", path.name, exc)
    finally:
        temporary.unlink(missing_ok=True)  # no-op after a successful replace
    return value


def warm_sources(datasets=("soil", "aquifer")):
    """Load (and disk-cache) the repaired sources so the first report or profile request does not pay for it."""
    for dataset in datasets:
        try:
            load_repaired_source(dataset)
        except Exception as exc:
            log.warning("Could not pre-load %s polygons: %s", dataset, exc)


@lru_cache(maxsize=3)
def load_projected_source(dataset):
    analysis_crs = load_classification()["source"]["analysis_crs"]
    return _disk_cached(dataset, "projected", lambda: _build_projected_source(dataset, analysis_crs), analysis_crs)


def _build_projected_source(dataset, analysis_crs):
    frame, settings = load_source(dataset)
    to_analysis = _transformer(settings["crs"], analysis_crs)
    projected = []
    repair_notes = []
    for index, row in frame.iterrows():
        geometry = row.geometry
        if not geometry.is_valid:
            reason = explain_validity(geometry)
            geometry = make_valid(geometry)
            repair_notes.append({"feature": int(index), "reason": reason})
        geometry = transform(to_analysis, geometry)
        if not geometry.is_valid:
            geometry = make_valid(geometry)
        projected.append((row, geometry))
    return projected, repair_notes


@lru_cache(maxsize=2)
def load_repaired_source(dataset):
    return _disk_cached(dataset, "repaired", lambda: _build_repaired_source(dataset))


def _build_repaired_source(dataset):
    frame, settings = load_source(dataset)
    repaired = []
    repair_notes = []
    for index, row in frame.iterrows():
        geometry = row.geometry
        if not geometry.is_valid:
            reason = explain_validity(geometry)
            geometry = make_valid(geometry)
            repair_notes.append({"feature": int(index), "reason": reason})
        repaired.append((row, geometry))
    return repaired, repair_notes, settings


def _transformer(from_crs, to_crs):
    return Transformer.from_crs(CRS.from_user_input(from_crs), CRS.from_user_input(to_crs),
                                always_xy=True).transform


def _projected_intersections(aoi, dataset):
    analysis_crs = load_classification()["source"]["analysis_crs"]
    aoi_projected = transform(_transformer("EPSG:4326", analysis_crs), aoi)
    projected, repair_notes = load_projected_source(dataset)
    intersections = []
    for row, geometry in projected:
        if not aoi_projected.intersects(geometry):
            continue
        intersection = aoi_projected.intersection(geometry)
        if not intersection.is_empty and intersection.area > 0:
            intersections.append((row, intersection))
    return aoi_projected, intersections, repair_notes


def _area_stats(area_sqm, total_sqm):
    area_km2 = area_sqm * SQM_TO_KM2
    return {
        "area_sq_km": round(area_km2, 6),
        "area_hectares": round(area_sqm * SQM_TO_HECTARES, 3),
        "percentage_of_aoi": round(100 * area_sqm / total_sqm, 6) if total_sqm else 0.0,
    }


def _union(items):
    valid = [item for item in items if item is not None and not item.is_empty]
    return unary_union(valid) if valid else None


def _shade(base_color, index, count):
    base = tuple(int(base_color[offset:offset + 2], 16) for offset in (1, 3, 5))
    if count <= 1:
        return base_color
    progress = index / (count - 1)
    target = (255, 255, 255) if index % 2 == 0 else (24, 24, 27)
    weight = 0.18 + 0.42 * progress
    if target == (24, 24, 27):
        weight = 0.12 + 0.30 * progress
    shaded = tuple(round(channel * (1 - weight) + destination * weight)
                   for channel, destination in zip(base, target))
    return "#{:02x}{:02x}{:02x}".format(*shaded)


def _ambiguous_overlap(records, label):
    groups = {}
    for row, geometry in records:
        value = row.get(label)
        key = str(value) if value is not None else None
        groups.setdefault(key, []).append(geometry)
    overlaps = []
    keys = list(groups)
    for index, first_key in enumerate(keys):
        first_union = _union(groups[first_key])
        if first_union is None:
            continue
        for second_key in keys[index + 1:]:
            if first_key == second_key:
                continue
            second_union = _union(groups[second_key])
            if second_union is not None:
                overlap = first_union.intersection(second_union)
                if not overlap.is_empty and overlap.area > 0:
                    overlaps.append(overlap)
    return _union(overlaps)


def analyze_soil(aoi):
    config = load_classification()
    aoi_projected, records, repair_notes = _projected_intersections(aoi, "soil")
    total_sqm = aoi_projected.area
    mapped_union = _union([geometry for _, geometry in records])
    mapped_sqm = mapped_union.area if mapped_union is not None else 0.0
    unmapped_sqm = max(total_sqm - mapped_sqm, 0.0)

    groups = {}
    for row, geometry in records:
        raw_value = row.get("DN")
        key = None if raw_value is None else str(int(raw_value))
        groups.setdefault(key, []).append(geometry)

    ambiguous = _ambiguous_overlap(records, "DN")
    categories = []
    for raw_key, category in config["soil"]["categories"].items():
        geometries = groups.get(raw_key, [])
        category_union = _union(geometries)
        exclusive = category_union
        if exclusive is not None and ambiguous is not None:
            exclusive = exclusive.difference(ambiguous)
            if exclusive.is_empty:
                exclusive = None
        area_sqm = exclusive.area if exclusive is not None else 0.0
        source_types = sorted({
            str(row["Description"]).strip()
            for row, _ in records
            if row.get("DN") is not None and str(int(row["DN"])) == raw_key
            and row.get("Description") is not None
        })
        categories.append({
            "source_value": int(raw_key),
            "name": category["name"],
            "color": category["color"],
            "detailed_soil_types": source_types or category.get("detailed_types", []),
            "source_description": next((
                str(row["Description"]).strip() for row, _ in records
                if row.get("DN") is not None and str(int(row["DN"])) == raw_key
                and row.get("Description") is not None
            ), ""),
            "interpretation": category["interpretation"],
            "sources": references.module_sources("soil"),
            **_area_stats(area_sqm, total_sqm),
        })

    null_union = _union(groups.get(None, []))
    null_sqm = null_union.area if null_union is not None else 0.0
    if ambiguous is not None:
        null_sqm = null_union.difference(ambiguous).area if null_union is not None else 0.0

    return {
        "total_area_sq_km": round(total_sqm * SQM_TO_KM2, 6),
        "mapped_area_sq_km": round(mapped_sqm * SQM_TO_KM2, 6),
        "unmapped_area_sq_km": round(unmapped_sqm * SQM_TO_KM2, 6),
        "categories": categories,
        "data_not_available": next(({
            "area_sq_km": item["area_sq_km"],
            "percentage_of_aoi": item["percentage_of_aoi"],
            "color": item["color"],
        } for item in categories if item["source_value"] == 0), {"area_sq_km": 0.0, "percentage_of_aoi": 0.0,
                                                                  "color": config["soil"]["categories"]["0"]["color"]}),
        "null_or_missing": {
            "area_sq_km": round(null_sqm * SQM_TO_KM2, 6),
            "percentage_of_aoi": round(100 * null_sqm / total_sqm, 6) if total_sqm else 0.0,
            "color": config["soil"]["null"]["color"],
        },
        "unmapped": {
            "area_sq_km": round(unmapped_sqm * SQM_TO_KM2, 6),
            "percentage_of_aoi": round(100 * unmapped_sqm / total_sqm, 6) if total_sqm else 0.0,
            "color": config["soil"]["unmapped"]["color"],
        },
        "ambiguous_overlap": _area_stats(
            ambiguous.area if ambiguous is not None else 0.0,
            total_sqm,
        ) | {"color": "#a855f7", "name": "Ambiguous Overlap"},
        "source": {
            "dataset": "INDIA_SOIL_TEXTURE.gpkg",
            "crs": config["source"]["soil"]["crs"],
            "analysis_crs": config["source"]["analysis_crs"],
            "category_field": "DN",
            "label_field": "Soil_Texture",
            "detail_field": "Description",
            "repair_notes": repair_notes,
        },
    }


def analyze_aquifer(aoi):
    config = load_classification()
    aoi_projected, records, repair_notes = _projected_intersections(aoi, "aquifer")
    total_sqm = aoi_projected.area
    mapped_union = _union([geometry for _, geometry in records])
    mapped_sqm = mapped_union.area if mapped_union is not None else 0.0
    unmapped_sqm = max(total_sqm - mapped_sqm, 0.0)

    principal_groups = {}
    subtype_groups = {}
    for row, geometry in records:
        principal = row.get("Aquifer")
        principal_key = str(principal).strip() if principal is not None else None
        subtype = row.get("Sub_Aquifer")
        subtype_key = str(subtype).strip() if subtype is not None else None
        principal_groups.setdefault(principal_key, []).append(geometry)
        if principal_key is not None:
            subtype_groups.setdefault((principal_key, subtype_key), []).append(geometry)

    principal_ambiguous = _ambiguous_overlap(records, "Aquifer")
    major_ambiguous = _ambiguous_overlap([
        ({"class": (row.get("Aquifer"), row.get("Sub_Aquifer"))}, geometry)
        for row, geometry in records
    ], "class")
    principals = []
    for name, principal_config in config["aquifer"]["principals"].items():
        if name == "Unclassified":
            continue
        geometries = principal_groups.get(name, [])
        union = _union(geometries)
        exclusive = union
        if exclusive is not None and principal_ambiguous is not None:
            exclusive = exclusive.difference(principal_ambiguous)
            if exclusive.is_empty:
                exclusive = None
        principal_sqm = exclusive.area if exclusive is not None else 0.0
        major = []
        for (parent, subtype), subtype_geometries in subtype_groups.items():
            if parent != name:
                continue
            subtype_union = _union(subtype_geometries)
            if subtype_union is None:
                continue
            if major_ambiguous is not None:
                subtype_union = subtype_union.difference(major_ambiguous)
            subtype_sqm = subtype_union.area
            if subtype_sqm <= 0:
                continue
            base_source = next((
                str(row["Sub_Aquifer"]).strip() for row, geometry in records
                if str(row.get("Aquifer")).strip() == name
                and str(row.get("Sub_Aquifer")).strip() == subtype
            ), subtype or "Subtype not specified")
            interpretation = next((
                value for key, value in config["aquifer"]["major_interpretations"].items()
                if key in base_source
            ), "") or principal_config["interpretation"]
            major.append({
                "name": base_source,
                "shade": "#60a5fa",
                "source_description": base_source,
                "interpretation": interpretation,
                "sources": references.module_sources("aquifer"),
                **_area_stats(subtype_sqm, total_sqm),
            })
        major.sort(key=lambda item: item["name"])
        for index, item in enumerate(major):
            item["shade"] = _shade(principal_config["color"], index, len(major))
        principals.append({
            "name": name,
            "color": principal_config["color"],
            "source_description": name,
            "interpretation": principal_config["interpretation"],
            "sources": references.module_sources("aquifer"),
            **_area_stats(principal_sqm, total_sqm),
            "major_aquifers": major,
        })

    unclassified_union = _union(principal_groups.get("Unclassified", []))
    unclassified_sqm = unclassified_union.area if unclassified_union is not None else 0.0
    if unclassified_union is not None and principal_ambiguous is not None:
        unclassified_sqm = unclassified_union.difference(principal_ambiguous).area
    null_union = _union(principal_groups.get(None, []))
    null_sqm = null_union.area if null_union is not None else 0.0
    if null_union is not None and principal_ambiguous is not None:
        null_sqm = null_union.difference(principal_ambiguous).area

    return {
        "total_area_sq_km": round(total_sqm * SQM_TO_KM2, 6),
        "mapped_area_sq_km": round(mapped_sqm * SQM_TO_KM2, 6),
        "unmapped_area_sq_km": round(unmapped_sqm * SQM_TO_KM2, 6),
        "principal_aquifers": [item for item in principals if item["area_sq_km"] > 0],
        "unclassified": {
            "area_sq_km": round(unclassified_sqm * SQM_TO_KM2, 6),
            "percentage_of_aoi": round(100 * unclassified_sqm / total_sqm, 6) if total_sqm else 0.0,
            "color": config["aquifer"]["unclassified"]["color"],
        },
        "null_or_missing": {
            "area_sq_km": round(null_sqm * SQM_TO_KM2, 6),
            "percentage_of_aoi": round(100 * null_sqm / total_sqm, 6) if total_sqm else 0.0,
            "color": config["aquifer"]["null"]["color"],
        },
        "unmapped": {
            "area_sq_km": round(unmapped_sqm * SQM_TO_KM2, 6),
            "percentage_of_aoi": round(100 * unmapped_sqm / total_sqm, 6) if total_sqm else 0.0,
            "color": config["aquifer"]["unmapped"]["color"],
        },
        "ambiguous_overlap": _area_stats(
            principal_ambiguous.area if principal_ambiguous is not None else 0.0,
            total_sqm,
        ) | {"color": "#a855f7", "name": "Ambiguous Overlap"},
        "major_ambiguous_overlap": _area_stats(
            major_ambiguous.area if major_ambiguous is not None else 0.0,
            total_sqm,
        ) | {"color": "#a855f7", "name": "Ambiguous Overlap"},
        "source": {
            "dataset": "INDIA_AQUIFER.gpkg",
            "crs": config["source"]["aquifer"]["crs"],
            "analysis_crs": config["source"]["analysis_crs"],
            "principal_field": "Aquifer",
            "major_field": "Sub_Aquifer",
            "repair_notes": repair_notes,
        },
    }


def analyze_soil_type(aoi):
    aoi_projected, records, repair_notes = _projected_intersections(aoi, "ae_subregion")
    total_sqm = aoi_projected.area
    groups = {}
    normalized = []
    for row, geometry in records:
        raw_name = row.get("soil_type")
        name = None if pd.isna(raw_name) or not str(raw_name).strip() else str(raw_name).strip()
        groups.setdefault(name, []).append(geometry)
        normalized.append(({"name": name}, geometry))
    ambiguous = _ambiguous_overlap(normalized, "name")
    covered = _union([geometry for _, geometry in records])
    config = load_classification()
    colors = config["soil_types"]
    categories = []
    for name, geometries in groups.items():
        if name is None:
            continue
        if name not in colors:
            raise ValueError(f"No soil type colour configured for {name!r}")
        merged = _union(geometries)
        if merged is None:
            continue
        if ambiguous is not None:
            merged = merged.difference(ambiguous)
        if merged.is_empty or merged.area <= 0:
            continue
        categories.append((merged.area, {
            "name": name,
            "color": colors[name],
            "interpretation": config["soil_type_interpretations"].get(name, ""),
            **_area_stats(merged.area, total_sqm),
        }))
    categories.sort(key=lambda item: (-item[0], item[1]["name"]))
    missing = _union(groups.get(None, []))
    if missing is not None and ambiguous is not None:
        missing = missing.difference(ambiguous)
    return {
        "categories": [category for _, category in categories],
        "unmapped": _area_stats(max(total_sqm - (covered.area if covered is not None else 0), 0), total_sqm) | {"color": "#f3f4f6"},
        "null_or_missing": _area_stats(missing.area if missing is not None else 0, total_sqm) | {"color": "#d1d5db"},
        "ambiguous_overlap": _area_stats(ambiguous.area if ambiguous is not None else 0, total_sqm) | {"color": "#a855f7"},
        "source": {"dataset": "INDIA_AESR.gpkg", "provider": "ICAR",
                   "category_field": "soil_type",
                   "analysis_crs": load_classification()["source"]["analysis_crs"],
                   "repair_notes": repair_notes},
    }


def vector_profile(aoi, dataset, view="principal"):
    config = load_classification()
    repaired, repair_notes, settings = load_repaired_source(dataset)
    source_crs = settings["crs"]
    to_source = _transformer("EPSG:4326", source_crs)
    to_wgs84 = _transformer(source_crs, "EPSG:4326")
    source_aoi = transform(to_source, aoi)
    features = []
    major_names = {}
    if dataset == "aquifer":
        for row, _geometry in repaired:
            principal = str(row.get("Aquifer")).strip() if row.get("Aquifer") is not None else None
            subtype = str(row.get("Sub_Aquifer")).strip() if row.get("Sub_Aquifer") is not None else None
            if principal is not None:
                major_names.setdefault(principal, set())
                if subtype is not None:
                    major_names[principal].add(subtype)
    intersections = []
    for row, geometry in repaired:
        if not source_aoi.intersects(geometry):
            continue
        intersection = source_aoi.intersection(geometry)
        if intersection.is_empty or intersection.area <= 0:
            continue
        intersections.append((row, intersection))
    label = "DN" if dataset == "soil" else "Aquifer"
    if dataset == "aquifer" and view == "major":
        overlap_records = [({"class": (row.get("Aquifer"), row.get("Sub_Aquifer"))}, geometry)
                           for row, geometry in intersections]
        ambiguous = _ambiguous_overlap(overlap_records, "class")
    else:
        ambiguous = _ambiguous_overlap(intersections, label)
    covered = _union([geometry for _, geometry in intersections])
    for row, intersection in intersections:
        if ambiguous is not None:
            intersection = intersection.difference(ambiguous)
            if intersection.is_empty:
                continue
        intersection = transform(to_wgs84, intersection)
        if intersection.is_empty:
            continue
        if dataset == "soil":
            raw = row.get("DN")
            key = None if raw is None else str(int(raw))
            category = config["soil"]["categories"].get(key, config["soil"]["null"])
            properties = {
                "name": category.get("name", config["soil"]["null"]["name"]),
                "color": category.get("color", config["soil"]["null"]["color"]),
                "source_value": None if raw is None else int(raw),
                "detailed_soil_types": str(row.get("Description") or "").strip(),
            }
        else:
            principal = str(row.get("Aquifer")).strip() if row.get("Aquifer") is not None else None
            subtype = str(row.get("Sub_Aquifer")).strip() if row.get("Sub_Aquifer") is not None else None
            principal_config = config["aquifer"]["principals"].get(
                principal, config["aquifer"]["null"])
            properties = {
                "name": principal or config["aquifer"]["null"]["name"],
                "principal_name": principal,
                "color": principal_config.get("color", config["aquifer"]["null"]["color"]),
                "major_name": subtype,
                "major_color": principal_config.get("color", config["aquifer"]["null"]["color"]),
            }
            if view == "major" and principal in config["aquifer"]["principals"]:
                names = sorted(major_names.get(principal, set()))
                shade_index = names.index(subtype) if subtype in names else 0
                shade = _shade(principal_config["color"], shade_index, max(len(names), 1))
                properties["major_color"] = shade
                properties["color"] = shade
                properties["name"] = subtype or "Subtype not specified"
        features.append({
            "type": "Feature",
            "properties": properties,
            "geometry": mapping(intersection),
        })
    for geometry, category in (
        (ambiguous, {"name": "Ambiguous Overlap", "color": "#a855f7"}),
        (source_aoi.difference(covered) if covered is not None else source_aoi, config[dataset]["unmapped"]),
    ):
        if geometry is not None and not geometry.is_empty and geometry.area > 0:
            features.append({"type": "Feature", "properties": dict(category), "geometry": mapping(transform(to_wgs84, geometry))})
    return {
        "type": "FeatureCollection",
        "features": features,
        "repair_notes": repair_notes,
    }
