import io, json, zipfile, pytest, shapefile
from shapely.geometry import mapping, box
from pyproj import CRS, Transformer
from terrapulse import aoi_io
from terrapulse.aoi_io import AOIError

AOI = mapping(box(74.2, 23.8, 74.22, 23.82))
GJ = json.dumps({"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {}, "geometry": AOI}]}).encode()
KML = b'<kml xmlns="http://www.opengis.net/kml/2.2"><Document><Placemark><Polygon><outerBoundaryIs><LinearRing><coordinates>74.2,23.8,0 74.22,23.8,0 74.22,23.82,0 74.2,23.82,0 74.2,23.8,0</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark></Document></kml>'


def shp_zip(drop=None, prj=True, utm=False):
    buf = {k: io.BytesIO() for k in ("shp", "shx", "dbf")}; w = shapefile.Writer(**buf); w.field("n", "N")
    ring = [(74.2, 23.8), (74.22, 23.8), (74.22, 23.82), (74.2, 23.82), (74.2, 23.8)]
    if utm: t = Transformer.from_crs(4326, 32643, always_xy=True); ring = [t.transform(x, y) for x, y in ring]
    w.poly([ring[::-1]]); w.record(1); w.close(); z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        for k, v in buf.items():
            if k != drop: zf.writestr(f"a.{k}", v.getvalue())
        if prj: zf.writestr("a.prj", CRS.from_epsg(32643 if utm else 4326).to_wkt())
    return z.getvalue()

def test_all_formats_give_same_bounds():
    for g in (aoi_io.from_geojson_bytes(GJ), aoi_io.from_kml_bytes(KML), aoi_io.from_shapefile_zip(shp_zip()), aoi_io.from_shapefile_zip(shp_zip(utm=True))):
        b = g.bounds; assert b == pytest.approx((74.2, 23.8, 74.22, 23.82), abs=1e-4)

@pytest.mark.parametrize("fn,data,msg", [
    (aoi_io.from_geojson_bytes, b"{not json", "JSON"), (aoi_io.from_geojson_bytes, b'{"type":"Point","coordinates":[1,2]}', "No polygon"),
    (aoi_io.from_kml_bytes, b"<kml", "KML"), (aoi_io.from_shapefile_zip, b"nozip", "zip")])
def test_bad_inputs(fn, data, msg):
    with pytest.raises(AOIError, match=msg): fn(data)

def test_shapefile_problems():
    with pytest.raises(AOIError, match=r"\.dbf"): aoi_io.from_shapefile_zip(shp_zip(drop="dbf"))
    with pytest.raises(AOIError, match="prj"): aoi_io.from_shapefile_zip(shp_zip(prj=False, utm=True))
    z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf: zf.writestr("../evil.shp", b"x")
    with pytest.raises(AOIError, match="unsafe"): aoi_io.from_shapefile_zip(z.getvalue())

def test_self_intersecting_polygon_rejected():
    bow = json.dumps({"type": "Polygon", "coordinates": [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]}).encode()
    with pytest.raises(AOIError, match="invalid"): aoi_io.from_geojson_bytes(bow)
