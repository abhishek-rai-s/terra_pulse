import io, json, zipfile, pytest, shapefile
from pyproj import CRS, Transformer
from terrapulse import overlay_io
from terrapulse.overlay_io import OverlayError


def fc(*features):
    return json.dumps({"type": "FeatureCollection", "features": list(features)}).encode()


def feature(geometry, **props):
    return {"type": "Feature", "properties": props, "geometry": geometry}


def test_geojson_keeps_every_geometry_type_and_properties():
    big = {"type": "Polygon", "coordinates": [[[60, 5], [100, 5], [100, 40], [60, 40], [60, 5]]]}  # far larger than any AOI
    data = fc(feature({"type": "Point", "coordinates": [77.1, 28.6]}, name="well", depth=12.5),
              feature({"type": "LineString", "coordinates": [[77, 28], [78, 29]]}, name="canal"),
              feature(big, name="basin"), feature(None, name="empty"))
    result = overlay_io.parse_overlay("Wells & canals.geojson", data)
    assert result["name"] == "Wells & canals"
    assert result["feature_count"] == 3
    assert result["geometry_types"] == ["line", "point", "polygon"]
    assert result["bounds"] == [60, 5, 100, 40]
    assert not result["simplified"]
    props = [f["properties"] for f in result["data"]["features"]]
    assert props[0] == {"name": "well", "depth": 12.5}


def test_kml_placemarks_with_extended_data_and_multigeometry():
    kml = b"""<kml xmlns="http://www.opengis.net/kml/2.2"><Document>
      <Placemark><name>Village</name><ExtendedData><Data name="pop"><value>420</value></Data></ExtendedData>
        <Point><coordinates>74.2,23.8,0</coordinates></Point></Placemark>
      <Placemark><name>Road</name><MultiGeometry>
        <LineString><coordinates>74.2,23.8 74.3,23.9</coordinates></LineString>
        <Point><coordinates>74.3,23.9</coordinates></Point></MultiGeometry></Placemark>
    </Document></kml>"""
    result = overlay_io.parse_overlay("a.kml", kml)
    assert result["feature_count"] == 2 and result["geometry_types"] == ["line", "point"]
    assert result["data"]["features"][0]["properties"] == {"name": "Village", "pop": "420"}
    assert result["data"]["features"][1]["geometry"]["type"] == "GeometryCollection"
    kmz = io.BytesIO()
    with zipfile.ZipFile(kmz, "w") as z: z.writestr("doc.kml", kml)
    assert overlay_io.parse_overlay("a.kmz", kmz.getvalue())["feature_count"] == 2


def shp_zip(utm=False):
    buf = {k: io.BytesIO() for k in ("shp", "shx", "dbf")}
    w = shapefile.Writer(**buf, shapeType=shapefile.POLYLINE); w.field("name", "C")
    line = [(74.2, 23.8), (74.3, 23.9)]
    if utm: t = Transformer.from_crs(4326, 32643, always_xy=True); line = [t.transform(x, y) for x, y in line]
    w.line([line]); w.record("stream"); w.close(); z = io.BytesIO()
    with zipfile.ZipFile(z, "w") as zf:
        for k, v in buf.items(): zf.writestr(f"a.{k}", v.getvalue())
        zf.writestr("a.prj", CRS.from_epsg(32643 if utm else 4326).to_wkt())
    return z.getvalue()


@pytest.mark.parametrize("utm", [False, True])
def test_shapefile_lines_are_reprojected_with_attributes(utm):
    result = overlay_io.parse_overlay("streams.zip", shp_zip(utm))
    assert result["geometry_types"] == ["line"]
    assert result["data"]["features"][0]["properties"] == {"name": "stream"}
    assert result["bounds"] == pytest.approx([74.2, 23.8, 74.3, 23.9], abs=1e-6)


def test_dense_geometry_is_simplified_for_display(monkeypatch):
    monkeypatch.setattr(overlay_io, "SIMPLIFY_ABOVE_VERTICES", 100)
    line = [[74 + i / 1000, 23 + (i % 2) * 1e-7] for i in range(500)]
    result = overlay_io.parse_overlay("a.geojson", fc(feature({"type": "LineString", "coordinates": line})))
    assert result["simplified"]
    assert len(result["data"]["features"][0]["geometry"]["coordinates"]) < 500


@pytest.mark.parametrize("data,message", [
    (b"{nope", "valid JSON"), (fc(), "No points"), (b'{"type":"Topology"}', "not a GeoJSON"),
    (fc(feature({"type": "Point", "coordinates": [500000, 2600000]})), "outside lon/lat"),
])
def test_rejects_bad_files(data, message):
    with pytest.raises(OverlayError, match=message): overlay_io.parse_overlay("a.geojson", data)
