import json
import importlib.util
import sqlite3
import struct
from pathlib import Path

import geopandas as gpd
import pyogrio
import pytest
from fastapi.testclient import TestClient
from shapely import wkb
from shapely.geometry import MultiPolygon, box, mapping, shape
from pyproj import Geod

from terrapulse.api import create_app
from terrapulse.boundaries import _largest_intersecting_village, intersecting_admin_names, iter_features, report_map_context, report_site_name
from helpers import make_settings


def _feature(geometry):
    return {"type": "Feature", "properties": {}, "geometry": mapping(geometry)}


def _write_collection(directory, filename, features):
    path = directory / filename
    path.unlink(missing_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript("""
        CREATE TABLE gpkg_contents (table_name TEXT, data_type TEXT);
        CREATE TABLE gpkg_geometry_columns (table_name TEXT, column_name TEXT);
        CREATE TABLE boundaries (geom BLOB);
    """)
    connection.execute("INSERT INTO gpkg_contents VALUES ('boundaries', 'features')")
    connection.execute("INSERT INTO gpkg_geometry_columns VALUES ('boundaries', 'geom')")
    for feature in features:
        geom = shape(feature["geometry"])
        west, south, east, north = geom.bounds
        header = struct.pack("<2sBBi", b"GP", 0, 3, 4326)
        envelope = struct.pack("<4d", west, east, south, north)
        connection.execute("INSERT INTO boundaries VALUES (?)", (header + envelope + wkb.dumps(geom),))
    connection.commit()
    connection.close()


def test_iter_features_reads_geopackage_feature_table(tmp_path):
    feature = json.loads(json.dumps(_feature(box(74, 23, 75, 24))))
    _write_collection(tmp_path, "sample.gpkg", [feature])

    result = list(iter_features(tmp_path / "sample.gpkg"))
    assert len(result) == 1
    assert shape(result[0]["geometry"]).equals(shape(feature["geometry"]))


def test_admin_names_include_all_intersecting_polygons_and_exclude_bbox_only_matches(tmp_path):
    source = tmp_path / "Shapefiles"
    source.mkdir()
    layers = [
        ("INDIA_VILLAGES", "village"),
        ("INDIA_SUB_DISTRICTS", "subdistric"),
        ("INDIA_DISTRICTS", "district"),
        ("INDIA_STATES", "state_name"),
        ("INDIA_COUNTRY", "ct_name"),
    ]
    for layer, field in layers:
        frame = gpd.GeoDataFrame(
            {field: ["Alpha", "Beta", "Outside"]},
            geometry=[box(0, 0, 1, 1), box(1, 0, 2, 1), box(1.7, 0.7, 1.9, 0.9)],
            crs="EPSG:4326",
        )
        pyogrio.write_dataframe(frame, source / f"{layer}.gpkg", layer=layer, driver="GPKG")
    from shapely.geometry import Polygon
    geometry = Polygon([(0.1, 0.1), (1.9, 0.1), (0.1, 0.9)])
    names, warnings = intersecting_admin_names(tmp_path, geometry)
    assert not warnings
    assert all(value == ["Alpha", "Beta"] for value in names.values())


def test_admin_names_mark_missing_boundary_files_unavailable(tmp_path):
    names, warnings = intersecting_admin_names(tmp_path, box(0, 0, 1, 1))
    assert all(value == [] for value in names.values())
    assert len(warnings) == 5
    assert "missing" in warnings[0]


def test_report_map_padding_scales_with_the_aoi():
    from terrapulse.boundaries import report_map_padding_m
    geod = Geod(ellps="WGS84")
    small = box(75.0, 20.0, 75.003, 20.002)          # ~310 m x 220 m
    large = box(75.0, 20.0, 75.2, 20.1)              # ~21 km x 11 km
    assert report_map_padding_m(small) == pytest.approx(0.1 * geod.inv(75.0, 20.001, 75.003, 20.001)[2])
    assert report_map_padding_m(large) == pytest.approx(0.1 * geod.inv(75.0, 20.05, 75.2, 20.05)[2])
    assert report_map_padding_m(box(75.0, 20.0, 75.00001, 20.00001)) == 25.0


def test_report_map_context_pads_by_share_of_aoi_and_selects_crossing_regions(tmp_path):
    source = tmp_path / "Shapefiles"
    source.mkdir()
    layers = [
        ("INDIA_VILLAGES", "village"),
        ("INDIA_SUB_DISTRICTS", "subdistric"),
        ("INDIA_DISTRICTS", "district"),
        ("INDIA_STATES", "state_name"),
    ]
    for layer, field in layers:
        frame = gpd.GeoDataFrame(
            {field: ["West", "East", "Outside"]},
            geometry=[box(75, 20, 76, 21), box(76, 20, 77, 21), box(77, 20, 78, 21)],
            crs="EPSG:4326",
        )
        pyogrio.write_dataframe(frame, source / f"{layer}.gpkg", layer=layer, driver="GPKG")
    aoi = box(75.99, 20.49, 76.01, 20.51)
    result = report_map_context(tmp_path, aoi)
    west, south, east, north = result["bounds"]
    geod = Geod(ellps="WGS84")
    pad = 0.1 * geod.inv(75.99, 20.5, 76.01, 20.5)[2]   # AOI is ~2.1 km wide, 2.2 km tall
    pad = max(pad, 0.1 * geod.inv(75.99, 20.49, 75.99, 20.51)[2])
    assert pad == pytest.approx(221, abs=2)
    assert geod.inv(west, 20.51, 75.99, 20.51)[2] == pytest.approx(pad, abs=0.1)
    assert geod.inv(76.01, 20.51, east, 20.51)[2] == pytest.approx(pad, abs=0.1)
    assert geod.inv(75.99, south, 75.99, 20.49)[2] == pytest.approx(pad, abs=0.1)
    assert geod.inv(75.99, 20.51, 75.99, north)[2] == pytest.approx(pad, abs=0.1)
    assert not result["warnings"]
    for level in ("state", "district", "subdistrict"):
        selected = {f["properties"]["name"] for f in result["insets"][level] if f["properties"]["selected"]}
        assert selected == {"West", "East"}
    assert {f["properties"]["name"] for f in result["outlines"]["village"]} == {"West", "East"}
    assert min(shape(f["geometry"]).bounds[0] for f in result["outlines"]["village"]) < west


def test_report_map_context_reports_missing_sources(tmp_path):
    result = report_map_context(tmp_path, box(75, 20, 75.01, 20.01))
    assert all(not features for features in result["insets"].values())
    assert any("missing" in warning for warning in result["warnings"])
    assert result["largest_intersecting_village"] is None


def test_report_map_context_selects_village_by_aoi_intersection_area(tmp_path):
    source = tmp_path / "Shapefiles"
    source.mkdir()
    villages = gpd.GeoDataFrame(
        {"village": ["Large village, small overlap", "Largest overlap", "Touching only", None]},
        geometry=[box(74, 19, 75.2, 22), box(75.2, 20, 75.8, 21), box(76, 20, 77, 21), box(75, 20, 76, 21)],
        crs="EPSG:4326",
    )
    pyogrio.write_dataframe(villages, source / "INDIA_VILLAGES.gpkg", layer="INDIA_VILLAGES", driver="GPKG")
    result = report_map_context(tmp_path, box(75, 20, 76, 21))
    assert result["largest_intersecting_village"] == "Largest overlap"
    suggestion = report_site_name(tmp_path, box(75, 20, 76, 21))
    assert suggestion == {"largest_intersecting_village": "Largest overlap", "warnings": []}


def test_village_selection_uses_geodesic_not_degree_area():
    south = box(75, 20, 76, 21)
    north = box(75, 30, 76.05, 31)
    aoi = MultiPolygon([south, north])
    assert north.area > south.area
    assert _largest_intersecting_village([("North", north), ("South", south)], aoi, Geod(ellps="WGS84")) == "South"


def test_report_map_context_endpoint_validates_geometry_and_returns_warnings(tmp_path):
    client = TestClient(create_app(make_settings(tmp_path)))
    response = client.post("/api/reports/map-context", json={"geometry": mapping(box(75, 20, 75.01, 20.01))})
    assert response.status_code == 200
    assert len(response.json()["bounds"]) == 4
    assert response.json()["largest_intersecting_village"] is None
    assert response.json()["warnings"]
    invalid = client.post("/api/reports/map-context", json={"geometry": {"type": "Point", "coordinates": [75, 20]}})
    assert invalid.status_code == 422


def test_report_site_name_endpoint_reads_only_villages(tmp_path, monkeypatch):
    from terrapulse import boundaries
    queries = []
    def query(data_dir, level, bounds):
        queries.append((level, bounds))
        return [("Village", box(75, 20, 76, 21))]
    monkeypatch.setattr(boundaries, "_query_admin_boundaries", query)
    client = TestClient(create_app(make_settings(tmp_path)))
    aoi = box(75, 20, 75.01, 20.01)
    response = client.post("/api/reports/site-name", json={"geometry": mapping(aoi)})
    assert response.status_code == 200
    assert response.json() == {"largest_intersecting_village": "Village", "warnings": []}
    assert queries == [("village", aoi.bounds)]
    invalid = client.post("/api/reports/site-name", json={"geometry": {"type": "Point", "coordinates": [75, 20]}})
    assert invalid.status_code == 422


def test_report_site_name_reports_missing_villages(tmp_path):
    result = report_site_name(tmp_path, box(75, 20, 76, 21))
    assert result["largest_intersecting_village"] is None
    assert len(result["warnings"]) == 1
    assert "Village boundaries unavailable:" in result["warnings"][0]


def test_village_tiles_use_new_source_fields_and_keep_popup_name(tmp_path, monkeypatch):
    script = Path(__file__).resolve().parents[2] / "scripts" / "build_boundary_tiles.py"
    module_spec = importlib.util.spec_from_file_location("build_boundary_tiles", script)
    builder = importlib.util.module_from_spec(module_spec)
    module_spec.loader.exec_module(builder)
    spec = next(layer for layer in builder.LAYERS if layer["id"] == "villages")
    frame = gpd.GeoDataFrame(
        {"id": [101, 102], "village": ["First", "Second"], "vlcode": ["1", "1"],
         "sdcode": ["2", "2"], "dtcode": ["3", "3"], "stcode": ["4", "4"]},
        geometry=[box(74, 23, 74.01, 23.01), box(74.02, 23, 74.03, 23.01)],
        crs="EPSG:4326",
    )
    pyogrio.write_dataframe(frame, tmp_path / spec["file"], layer=spec["source_layer"], driver="GPKG")
    monkeypatch.setattr(builder, "SOURCE_DIR", tmp_path)

    class Parents:
        def lookup(self, geometries):
            return [{"subdistrict_name": "Subdistrict", "district_name": "District",
                     "state_name": "State"} for _ in geometries]

    monkeypatch.setattr(builder, "ParentLookup", Parents)
    batches = []
    monkeypatch.setattr(builder, "write_arrow", lambda reader, *args, **kwargs: batches.append(reader.read_all()))
    metadata = builder.write_layer_tiles(spec, tmp_path / "villages.pmtiles")
    rows = batches[0].to_pylist()
    assert [row["town_village_name"] for row in rows] == ["First", "Second"]
    assert [row["tp_id"] for row in rows] == ["101", "102"]
    assert [row["subdistrict_name"] for row in rows] == ["Subdistrict", "Subdistrict"]
    assert metadata["key_fields"] == ["id"]
    assert "town_village_name" in metadata["fields"]


def test_boundary_tile_manifest_and_archive_support_range_requests(tmp_path):
    settings = make_settings(tmp_path)
    boundary_dir = settings.data_dir / "boundaries"
    tile_dir = boundary_dir / "tiles"
    tile_dir.mkdir(parents=True)
    version = "india-admin-0123456789abcdef"
    archive = b"pmtiles archive bytes"
    (tile_dir / f"{version}.pmtiles").write_bytes(archive)
    (boundary_dir / "manifest.json").write_text(json.dumps({
        "version": version,
        "archive": f"{version}.pmtiles",
        "layers": [{
            "id": "states",
            "min_zoom": 4,
            "max_zoom": 9,
            "fields": ["pc11_state_id", "state_name"],
            "key_fields": ["pc11_state_id"],
        }],
    }), encoding="utf-8")
    client = TestClient(create_app(settings))

    manifest_response = client.get("/api/boundaries/tiles/manifest")
    assert manifest_response.status_code == 200
    assert manifest_response.headers["cache-control"] == "no-cache"
    assert manifest_response.json()["url"] == f"/api/boundaries/tiles/{version}.pmtiles"

    range_response = client.get(
        manifest_response.json()["url"],
        headers={"Range": "bytes=0-5"},
    )
    assert range_response.status_code == 206
    assert range_response.content == archive[:6]
    assert range_response.headers["content-range"] == f"bytes 0-5/{len(archive)}"
    assert range_response.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_boundary_tile_api_rejects_missing_or_malformed_archives(tmp_path):
    settings = make_settings(tmp_path)
    client = TestClient(create_app(settings))

    missing = client.get("/api/boundaries/tiles/manifest")
    assert missing.status_code == 404
    assert missing.json()["detail"]["code"] == "boundary_tiles_not_built"
    assert client.get("/api/boundaries/tiles/../../secret.pmtiles").status_code == 404

    boundary_dir = settings.data_dir / "boundaries"
    tile_dir = boundary_dir / "tiles"
    tile_dir.mkdir(parents=True)
    version = "india-admin-0123456789abcdef"
    (tile_dir / f"{version}.pmtiles").write_bytes(b"placeholder")
    (boundary_dir / "manifest.json").write_text(json.dumps({
        "version": version,
        "archive": f"{version}.pmtiles",
        "layers": [{"id": "../unsafe", "min_zoom": 0, "max_zoom": 2, "fields": [], "key_fields": []}],
    }), encoding="utf-8")
    malformed = client.get("/api/boundaries/tiles/manifest")
    assert malformed.status_code == 503
    assert malformed.json()["detail"]["code"] == "boundary_tiles_unavailable"

    (boundary_dir / "manifest.json").write_text(json.dumps({
        "version": version,
        "archive": f"{version}.pmtiles",
        "layers": [{
            "id": "states",
            "min_zoom": 4,
            "max_zoom": 9,
            "fields": ["pc11_state_id", "state_name"],
            "key_fields": ["pc11_state_id"],
        }],
    }), encoding="utf-8")
    (tile_dir / f"{version}.pmtiles").unlink()
    missing_archive = client.get("/api/boundaries/tiles/manifest")
    assert missing_archive.status_code == 503
    assert missing_archive.json()["detail"]["code"] == "boundary_tiles_unavailable"
