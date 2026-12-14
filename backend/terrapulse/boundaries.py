"""India support and display outlines read from local GeoPackage files."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Iterator

from shapely import wkb
from shapely.errors import GEOSException
from shapely.geometry import shape, mapping
from shapely.geometry import box
from shapely.geometry.polygon import orient
from shapely.ops import unary_union
from pyproj import Geod


_INDIA_GEOMETRY_CACHE = {}
_DISPLAY_GEOMETRY_CACHE = {}
_LOCATION_LAYERS = (
    ("village", "INDIA_VILLAGES.gpkg", "INDIA_VILLAGES", "village"),
    ("subdistrict", "INDIA_SUB_DISTRICTS.gpkg", "INDIA_SUB_DISTRICTS", "subdistric"),
    ("district", "INDIA_DISTRICTS.gpkg", "INDIA_DISTRICTS", "district"),
    ("state", "INDIA_STATES.gpkg", "INDIA_STATES", "state_name"),
    ("country", "INDIA_COUNTRY.gpkg", "INDIA_COUNTRY", "ct_name"),
)


class BoundaryDataError(ValueError):
    pass


def _read_geometry(blob):
    if len(blob) < 8 or blob[:2] != b"GP":
        raise ValueError("Invalid GeoPackage geometry header")
    envelope_sizes = (0, 32, 48, 48, 64, 0, 0, 0)
    return wkb.loads(blob[8 + envelope_sizes[(blob[3] >> 1) & 7]:])


def intersecting_admin_names(data_dir: Path, geometry):
    """Find names whose source polygons intersect the AOI, using GeoPackage spatial indexes."""
    names = {}
    warnings = []
    west, south, east, north = geometry.bounds
    for level, filename, table, column in _LOCATION_LAYERS:
        path = Path(data_dir) / "Shapefiles" / filename
        try:
            if not path.is_file():
                raise FileNotFoundError(f"{filename} is missing")
            with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
                metadata = connection.execute(
                    "SELECT column_name, srs_id FROM gpkg_geometry_columns WHERE table_name = ?", (table,)
                ).fetchone()
                if metadata != ("geom", 4326):
                    raise ValueError(f"{filename} must contain {table}.geom in EPSG:4326")
                sql = (
                    f'SELECT f."{column}", f."geom" FROM "{table}" f '
                    f'JOIN "rtree_{table}_geom" r ON r.id = f.fid '
                    "WHERE r.minx <= ? AND r.maxx >= ? AND r.miny <= ? AND r.maxy >= ?"
                )
                found = set()
                for name, blob in connection.execute(sql, (east, west, north, south)):
                    if name is not None and str(name).strip() and _read_geometry(blob).intersects(geometry):
                        found.add(str(name).strip())
                names[level] = sorted(found, key=str.casefold)
        except (OSError, sqlite3.Error, ValueError, TypeError, GEOSException) as exc:
            names[level] = []
            warnings.append(f"{level.title()} boundaries unavailable: {exc}")
    return names, warnings


def _largest_intersecting_village(items, geometry, geod):
    def area(overlap):
        if overlap.geom_type == "Polygon":
            return abs(geod.geometry_area_perimeter(orient(overlap, sign=1.0))[0])
        if hasattr(overlap, "geoms"):
            return sum(area(part) for part in overlap.geoms)
        return 0.0

    candidates = []
    for name, village in items:
        if name is None or not str(name).strip():
            continue
        overlap_area = area(village.intersection(geometry))
        if overlap_area > 0:
            candidates.append((overlap_area, str(name).strip()))
    return min(candidates, key=lambda item: (-item[0], item[1].casefold(), item[1]))[1] if candidates else None


def _query_admin_boundaries(data_dir, level, bounds, clip=None, clip_output=True):
    layers = {level: (filename, table, column) for level, filename, table, column in _LOCATION_LAYERS}
    filename, table, column = layers[level]
    path = Path(data_dir) / "Shapefiles" / filename
    if not path.is_file():
        raise FileNotFoundError(f"{filename} is missing")
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as connection:
        metadata = connection.execute(
            "SELECT column_name, srs_id FROM gpkg_geometry_columns WHERE table_name = ?", (table,)
        ).fetchone()
        if metadata != ("geom", 4326):
            raise ValueError(f"{filename} must contain {table}.geom in EPSG:4326")
        w, s, e, n = bounds
        sql = (f'SELECT f."{column}", f."geom" FROM "{table}" f '
               f'JOIN "rtree_{table}_geom" r ON r.id = f.fid '
               "WHERE r.minx <= ? AND r.maxx >= ? AND r.miny <= ? AND r.maxy >= ?")
        result = []
        for name, blob in connection.execute(sql, (e, w, n, s)):
            geom = _read_geometry(blob)
            if clip is not None:
                if not geom.intersects(clip):
                    continue
                if clip_output:
                    geom = geom.intersection(clip)
                    if geom.is_empty or geom.area == 0:
                        continue
            result.append((name, geom))
        return result


def report_site_name(data_dir: Path, geometry):
    """Query only AOI candidate villages, without generating map or locator geometry."""
    try:
        items = _query_admin_boundaries(data_dir, "village", geometry.bounds)
        name = _largest_intersecting_village(items, geometry, Geod(ellps="WGS84"))
        return {"largest_intersecting_village": name, "warnings": []}
    except (OSError, sqlite3.Error, ValueError, TypeError, GEOSException) as exc:
        return {"largest_intersecting_village": None, "warnings": [f"Village boundaries unavailable: {exc}"]}


REPORT_MAP_PAD_FRACTION = 0.10  # padding on each side, as a share of the AOI's longer side
REPORT_MAP_PAD_MIN_M = 25.0      # keeps a visible margin around very small AOIs


def report_map_padding_m(geometry) -> float:
    """Padding (m) added on every side of the report map frame: scales with the AOI so small sites
    are not lost in a fixed margin and large ones are not cramped."""
    west, south, east, north = geometry.bounds
    geod = Geod(ellps="WGS84")
    mid_lat = (south + north) / 2
    width_m = geod.inv(west, mid_lat, east, mid_lat)[2]
    height_m = geod.inv(west, south, west, north)[2]
    return max(REPORT_MAP_PAD_MIN_M, REPORT_MAP_PAD_FRACTION * max(width_m, height_m))


def report_map_context(data_dir: Path, geometry):
    """Return a frame padded by report_map_padding_m and geographically selected locator outlines."""
    west, south, east, north = geometry.bounds
    geod = Geod(ellps="WGS84")
    edge_lat = max((south, north), key=abs)
    pad = report_map_padding_m(geometry)
    padded = [
        geod.fwd(west, edge_lat, 270, pad)[0],
        geod.fwd(west, south, 180, pad)[1],
        geod.fwd(east, edge_lat, 90, pad)[0],
        geod.fwd(east, north, 0, pad)[1],
    ]
    frame = box(*padded)
    warnings = []

    def features(items, tolerance):
        return [{"type": "Feature", "properties": {
            "name": str(name or ""), "selected": geom.intersects(geometry),
        }, "geometry": mapping(geom.simplify(tolerance, preserve_topology=True))}
            for name, geom in items]

    outlines = {}
    largest_village = None
    for level in ("state", "district", "subdistrict", "village"):
        try:
            items = _query_admin_boundaries(data_dir, level, padded, frame, clip_output=False)
            outlines[level] = features(items, 0.00002)
            if level == "village":
                try:
                    largest_village = _largest_intersecting_village(items, geometry, geod)
                except (ValueError, TypeError, GEOSException) as exc:
                    warnings.append(f"Village overlap area unavailable: {exc}")
        except (OSError, sqlite3.Error, ValueError, TypeError, GEOSException) as exc:
            outlines[level] = []
            warnings.append(f"{level.title()} boundaries unavailable: {exc}")

    insets = {}
    parent = None
    for level in ("state", "district", "subdistrict"):
        try:
            if level != "state" and parent is None:
                raise ValueError("parent boundaries unavailable")
            bounds = (-180, -90, 180, 90) if parent is None else parent.bounds
            items = _query_admin_boundaries(data_dir, level, bounds, parent)
            selected = [geom for _, geom in items if geom.intersects(geometry)]
            insets[level] = features(items, 0.005 if level == "state" else 0.0005)
            parent = unary_union(selected) if selected else None
            if parent is None:
                warnings.append(f"No {level} boundary intersects the AOI.")
        except (OSError, sqlite3.Error, ValueError, TypeError, GEOSException) as exc:
            insets[level] = []
            parent = None
            warnings.append(f"{level.title()} locator unavailable: {exc}")
    return {"bounds": padded, "outlines": outlines, "insets": insets, "warnings": warnings,
            "largest_intersecting_village": largest_village}


def load_india_geometry(boundary_path: Path):
    """Load the authoritative national support outline from the bundled states GeoPackage."""
    path = Path(boundary_path)
    try:
        key = (str(path.resolve()), path.stat().st_mtime_ns)
        if key not in _INDIA_GEOMETRY_CACHE:
            _INDIA_GEOMETRY_CACHE.clear()
            _INDIA_GEOMETRY_CACHE[key] = unary_union([shape(f["geometry"]) for f in iter_features(path)])
        return _INDIA_GEOMETRY_CACHE[key]
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        raise BoundaryDataError(f"Could not load India support boundary from {path.name}") from exc


def load_india_display_geometry(data_dir: Path, fallback_path: Path):
    """Load the display outline, preferring the dedicated country GeoPackage."""
    path = Path(data_dir) / "Shapefiles" / "INDIA_COUNTRY.gpkg"
    if not path.is_file():
        path = Path(fallback_path)
    try:
        key = (str(path.resolve()), path.stat().st_mtime_ns)
        if key not in _DISPLAY_GEOMETRY_CACHE:
            _DISPLAY_GEOMETRY_CACHE.clear()
            _DISPLAY_GEOMETRY_CACHE[key] = unary_union([shape(f["geometry"]) for f in iter_features(path)])
        return _DISPLAY_GEOMETRY_CACHE[key]
    except (OSError, sqlite3.Error, ValueError, TypeError) as exc:
        raise BoundaryDataError(f"Could not load India display boundary from {path.name}") from exc


def iter_features(path: Path) -> Iterator[dict]:
    """Stream geometries from a GeoPackage feature table."""
    uri = f"{path.resolve().as_uri()}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as connection:
        row = connection.execute(
            "SELECT c.table_name, g.column_name FROM gpkg_contents c "
            "JOIN gpkg_geometry_columns g ON g.table_name = c.table_name "
            "WHERE c.data_type = 'features' ORDER BY c.table_name LIMIT 1"
        ).fetchone()
        if not row:
            raise ValueError("GeoPackage has no feature table")
        table, geometry_column = row
        sql = f'SELECT "{geometry_column}" FROM "{table}" WHERE "{geometry_column}" IS NOT NULL'
        for (blob,) in connection.execute(sql):
            geom = _read_geometry(blob)
            yield {"type": "Feature", "properties": {}, "geometry": mapping(geom)}
