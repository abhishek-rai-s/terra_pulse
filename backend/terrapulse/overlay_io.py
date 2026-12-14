"""Display-only vector overlays (points, lines, polygons) from GeoJSON, KML/KMZ or zipped shapefiles.

Unlike AOI parsing, overlays keep every geometry type and its attributes, are not unioned and are
not limited to the analysis region or AOI size limits. Everything is returned as a WGS84
GeoJSON FeatureCollection for the map to draw.
"""
from __future__ import annotations
import datetime as dt, decimal, io, json, math, zipfile, xml.etree.ElementTree as ET
import numpy as np
import shapely
from shapely.geometry import shape, mapping, Point, LineString, Polygon, GeometryCollection
from pyproj import CRS, Transformer

from .aoi_io import AOIError, ALLOWED_ZIP

MAX_UPLOAD_MB = 50
MAX_UNZIPPED = 250_000_000
MAX_FEATURES = 100_000
SIMPLIFY_ABOVE_VERTICES = 400_000
MAX_VERTICES = 5_000_000
GEOMETRY_KINDS = {"Point": "point", "MultiPoint": "point", "LineString": "line", "MultiLineString": "line",
                  "Polygon": "polygon", "MultiPolygon": "polygon"}


class OverlayError(AOIError): pass


def parse_overlay(filename: str, data: bytes) -> dict:
    name = (filename or "").lower()
    if name.endswith((".geojson", ".json")): features = _from_geojson(data)
    elif name.endswith(".kml"): features = _from_kml(data)
    elif name.endswith(".kmz"): features = _from_kml(_read_kmz(data))
    elif name.endswith(".zip"): features = _from_shapefile_zip(data)
    else: raise OverlayError("unsupported")
    return _finish(features, filename)


# ---------------------------------------------------------------- formats
def _from_geojson(b: bytes):
    try: o = json.loads(b)
    except Exception: raise OverlayError("File is not valid JSON/GeoJSON")
    if not isinstance(o, dict): raise OverlayError("File is not a GeoJSON object")
    crs = o.get("crs")
    if crs and "4326" not in json.dumps(crs) and "CRS84" not in json.dumps(crs):
        raise OverlayError("GeoJSON must be in WGS84 (EPSG:4326)")
    out = []
    def geom_of(g):
        try: return shape(g) if g else None
        except Exception: raise OverlayError("GeoJSON contains a malformed geometry")
    t = o.get("type")
    if t == "FeatureCollection":
        for f in o.get("features") or []:
            if isinstance(f, dict): out.append((geom_of(f.get("geometry")), f.get("properties") or {}))
    elif t == "Feature": out.append((geom_of(o.get("geometry")), o.get("properties") or {}))
    elif t in GEOMETRY_KINDS or t == "GeometryCollection": out.append((geom_of(o), {}))
    else: raise OverlayError("File is not a GeoJSON Feature, FeatureCollection or geometry")
    return out


def _read_kmz(b: bytes) -> bytes:
    try: z = zipfile.ZipFile(io.BytesIO(b))
    except zipfile.BadZipFile: raise OverlayError("Not a valid KMZ file")
    kmls = [i for i in z.infolist() if i.filename.lower().endswith(".kml")]
    if not kmls: raise OverlayError("KMZ contains no .kml document")
    doc = next((i for i in kmls if i.filename.lower().endswith("doc.kml")), kmls[0])
    if doc.file_size > MAX_UNZIPPED: raise OverlayError("KMZ too large when extracted")
    return z.read(doc)


def _from_kml(b: bytes):
    try: root = ET.fromstring(b)
    except ET.ParseError: raise OverlayError("File is not valid KML")
    ln = lambda e: e.tag.rsplit("}", 1)[-1]
    def coords(el):
        co = next((e for e in el.iter() if ln(e) == "coordinates"), None)
        if co is None: return []
        pts = []
        for token in (co.text or "").split():
            parts = token.split(",")
            if len(parts) >= 2:
                try: pts.append((float(parts[0]), float(parts[1])))
                except ValueError: raise OverlayError("KML has non-numeric coordinates")
        return pts
    def ring(el, boundary):
        b_ = next((c for c in el if ln(c) == boundary), None)
        return coords(b_) if b_ is not None else []
    def geoms(el):
        kind = ln(el)
        if kind == "Point":
            p = coords(el); return [Point(p[0])] if p else []
        if kind in ("LineString", "LinearRing"):
            p = coords(el); return [LineString(p)] if len(p) >= 2 else []
        if kind == "Polygon":
            outer = ring(el, "outerBoundaryIs")
            holes = [coords(h) for h in el if ln(h) == "innerBoundaryIs"]
            return [Polygon(outer, [h for h in holes if len(h) >= 4])] if len(outer) >= 4 else []
        if kind == "MultiGeometry":
            return [g for c in el for g in geoms(c)]
        return []
    out = []
    for pm in (e for e in root.iter() if ln(e) == "Placemark"):
        props = {}
        for c in pm:
            if ln(c) in ("name", "description") and (c.text or "").strip(): props[ln(c)] = c.text.strip()
        for d in (e for e in pm.iter() if ln(e) in ("Data", "SimpleData")):
            key = d.get("name")
            value = d.text if ln(d) == "SimpleData" else next((v.text for v in d if ln(v) == "value"), None)
            if key: props[key] = (value or "").strip()
        parts = [g for c in pm for g in geoms(c)]
        if parts: out.append((parts[0] if len(parts) == 1 else GeometryCollection(parts), props))
    if not out: raise OverlayError("No points, lines or polygons found in the KML")
    return out


def _from_shapefile_zip(b: bytes):
    import shapefile
    try: z = zipfile.ZipFile(io.BytesIO(b))
    except zipfile.BadZipFile: raise OverlayError("Not a valid zip file")
    files, total = {}, 0
    for i in z.infolist():
        name = i.filename.replace("\\", "/")
        if name.startswith("/") or ".." in name.split("/"): raise OverlayError("Zip contains unsafe paths")
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in ALLOWED_ZIP and ext not in files:
            total += i.file_size
            if total > MAX_UNZIPPED: raise OverlayError("Zip too large when extracted")
            files[ext] = z.read(i)
    missing = [e for e in (".shp", ".shx", ".dbf") if e not in files]
    if missing: raise OverlayError(f"Shapefile zip is missing required component(s): {', '.join(missing)}")
    encoding = files.get(".cpg", b"utf-8").decode("ascii", "ignore").strip() or "utf-8"
    try:
        r = shapefile.Reader(shp=io.BytesIO(files[".shp"]), shx=io.BytesIO(files[".shx"]), dbf=io.BytesIO(files[".dbf"]),
                             encoding=encoding, encodingErrors="replace")
        rows = [(sr.shape, sr.record.as_dict()) for sr in r.iterShapeRecords()]
    except LookupError:
        raise OverlayError(f"Unknown shapefile text encoding '{encoding}' in .cpg")
    except Exception: raise OverlayError("Shapefile could not be read (corrupt?)")
    transform = None
    if ".prj" in files:
        try: crs = CRS.from_wkt(files[".prj"].decode("utf8", "ignore"))
        except Exception: raise OverlayError("Could not interpret .prj coordinate system")
        if not crs.equals(CRS.from_epsg(4326), ignore_axis_order=True):
            t = Transformer.from_crs(crs, 4326, always_xy=True)
            transform = lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1]))
    out = []
    for shp, props in rows:
        if shp.shapeType == shapefile.NULL: continue
        try: g = shape(shp.__geo_interface__)
        except Exception: continue
        if transform is not None: g = shapely.transform(g, transform)
        out.append((g, props))
    if transform is None and out:
        w, s, e, n = shapely.total_bounds([g for g, _ in out])
        if not (-180 <= w and e <= 180 and -90 <= s and n <= 90):
            raise OverlayError("Shapefile has no .prj and coordinates are not lon/lat; add the .prj file")
    return out


# ---------------------------------------------------------------- common
def _json_value(v):
    if v is None or isinstance(v, (bool, int, str)): return v
    if isinstance(v, float): return v if math.isfinite(v) else None
    if isinstance(v, decimal.Decimal): return float(v)
    if isinstance(v, (dt.date, dt.datetime)): return v.isoformat()
    if isinstance(v, bytes): return v.decode("utf-8", "replace")
    if isinstance(v, (list, tuple)): return [_json_value(x) for x in v]
    if isinstance(v, dict): return {str(k): _json_value(x) for k, x in v.items()}
    return str(v)


def _kinds(g):
    if g.geom_type == "GeometryCollection": return {k for part in g.geoms for k in _kinds(part)}
    return {GEOMETRY_KINDS[g.geom_type]} if g.geom_type in GEOMETRY_KINDS else set()


def _finish(features, filename):
    features = [(g, p) for g, p in features if g is not None and not g.is_empty]
    if not features: raise OverlayError("No points, lines or polygons found in the file")
    if len(features) > MAX_FEATURES:
        raise OverlayError(f"The file has {len(features):,} features; the overlay limit is {MAX_FEATURES:,}")
    geoms = [g for g, _ in features]
    w, s, e, n = (float(v) for v in shapely.total_bounds(geoms))
    if not all(math.isfinite(v) for v in (w, s, e, n)) or not (-180 <= w and e <= 180 and -90 <= s and n <= 90):
        raise OverlayError("Coordinates outside lon/lat range; is this WGS84?")
    vertices = int(shapely.get_num_coordinates(geoms).sum())
    if vertices > MAX_VERTICES:
        raise OverlayError(f"The file has {vertices:,} vertices; the overlay limit is {MAX_VERTICES:,}. Simplify it first.")
    simplified = vertices > SIMPLIFY_ABOVE_VERTICES
    if simplified:
        # Display-only: thin the geometry so the browser can draw it; tolerance grows with the extent.
        tolerance = max(e - w, n - s) / 20_000 * (vertices / SIMPLIFY_ABOVE_VERTICES)
        geoms = [g if g.geom_type in ("Point", "MultiPoint") else g.simplify(tolerance, preserve_topology=True) for g in geoms]
    kinds = set()
    out = []
    for g, (_, props) in zip(geoms, features):
        kinds |= _kinds(g)
        out.append({"type": "Feature", "properties": _json_value(dict(props)), "geometry": mapping(g)})
    stem = (filename or "Overlay").replace("\\", "/").rsplit("/", 1)[-1]
    stem = stem.rsplit(".", 1)[0] if "." in stem else stem
    return {"name": stem or "Overlay", "feature_count": len(out), "geometry_types": sorted(kinds),
            "bounds": [w, s, e, n], "simplified": simplified,
            "data": {"type": "FeatureCollection", "features": out}}
