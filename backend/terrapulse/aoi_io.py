"""AOI parsing/validation. All inputs end as WGS84 Polygon/MultiPolygon GeoJSON geometry."""
from __future__ import annotations
import io, json, zipfile, xml.etree.ElementTree as ET
from shapely.geometry import shape, Polygon
from shapely.ops import unary_union
from pyproj import CRS, Transformer
import shapely

class AOIError(ValueError): pass
ALLOWED_ZIP = {".shp", ".shx", ".dbf", ".prj", ".cpg"}


def from_geojson_bytes(b: bytes):
    try: o = json.loads(b)
    except Exception: raise AOIError("File is not valid JSON/GeoJSON")
    geoms = []
    def walk(x):
        t = x.get("type")
        if t == "FeatureCollection": [walk(f) for f in x.get("features", [])]
        elif t == "Feature": walk(x.get("geometry") or {})
        elif t in ("Polygon", "MultiPolygon"): geoms.append(shape(x))
        elif t == "GeometryCollection": [walk(g) for g in x.get("geometries", [])]
    walk(o)
    if o.get("crs") and "4326" not in json.dumps(o["crs"]) and "CRS84" not in json.dumps(o["crs"]):
        raise AOIError("GeoJSON must be in WGS84 (EPSG:4326)")
    return _union(geoms)

def from_kml_bytes(b: bytes):
    try: root = ET.fromstring(b)
    except ET.ParseError: raise AOIError("File is not valid KML")
    ln = lambda e: e.tag.rsplit("}", 1)[-1]
    def child(el, name): return next((c for c in el if ln(c) == name), None)
    def ring(el):
        co = next((e for e in el.iter() if ln(e) == "coordinates"), None)
        if co is None: raise AOIError("KML polygon has no coordinates")
        txt = (co.text or "").split()
        pts = [tuple(float(v) for v in t.split(",")[:2]) for t in txt]
        return pts
    geoms = []
    for pm in (e for e in root.iter() if ln(e) == "Polygon"):
        ob = child(pm, "outerBoundaryIs")
        if ob is None: continue
        holes = [ring(h) for h in pm if ln(h) == "innerBoundaryIs"]
        geoms.append(Polygon(ring(ob), holes))
    return _union(geoms)

def from_shapefile_zip(b: bytes, max_unzipped=20_000_000):
    import shapefile
    try: z = zipfile.ZipFile(io.BytesIO(b))
    except zipfile.BadZipFile: raise AOIError("Not a valid zip file")
    files = {}
    total = 0
    for i in z.infolist():
        name = i.filename
        if name.startswith("/") or ".." in name.replace("\\", "/").split("/") or "\\" in name.split("/")[0] and ".." in name:
            raise AOIError("Zip contains unsafe paths")
        ext = "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if ext in ALLOWED_ZIP:
            total += i.file_size
            if total > max_unzipped: raise AOIError("Zip too large when extracted")
            files[ext] = z.read(i)
    missing = [e for e in (".shp", ".shx", ".dbf") if e not in files]
    if missing: raise AOIError(f"Shapefile zip is missing required component(s): {', '.join(missing)}")
    try: r = shapefile.Reader(shp=io.BytesIO(files[".shp"]), shx=io.BytesIO(files[".shx"]), dbf=io.BytesIO(files[".dbf"]))
    except Exception: raise AOIError("Shapefile could not be read (corrupt?)")
    geoms = [shape(s.__geo_interface__) for s in r.shapes() if s.shapeType in (5, 15, 25, 3 + 2)]
    geoms = [g for g in geoms if g.geom_type in ("Polygon", "MultiPolygon")]
    g = _union(geoms, validate=False)
    if ".prj" in files:
        try: crs = CRS.from_wkt(files[".prj"].decode("utf8", "ignore"))
        except Exception: raise AOIError("Could not interpret .prj coordinate system")
        if crs != CRS.from_epsg(4326):
            t = Transformer.from_crs(crs, 4326, always_xy=True)
            import numpy as np
            g = shapely.transform(g, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))
    else:
        b_ = g.bounds
        if not (-180 <= b_[0] and b_[2] <= 180 and -90 <= b_[1] and b_[3] <= 90):
            raise AOIError("Shapefile has no .prj and coordinates are not lon/lat; add the .prj file")
    return _validate(g)

def _union(geoms, validate=True):
    if not geoms: raise AOIError("No polygon geometry found in the file")
    g = unary_union(geoms)
    return _validate(g) if validate else g

def _validate(g):
    if g.is_empty: raise AOIError("Geometry is empty")
    if not g.is_valid:
        raise AOIError("Polygon is invalid (self-intersecting or malformed). Redraw or repair it.")
    if g.geom_type not in ("Polygon", "MultiPolygon"): raise AOIError("AOI must be a polygon")
    w, s, e, n = g.bounds
    if not (-180 <= w and e <= 180 and -90 <= s and n <= 90): raise AOIError("Coordinates outside lon/lat range; is this WGS84?")
    return g

