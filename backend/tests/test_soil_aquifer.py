from shapely.geometry import box


def test_soil_types_union_matching_polygons_and_exclude_conflicting_overlap(monkeypatch):
    from terrapulse import soil_aquifer

    aoi = box(0, 0, 1000, 1000)
    records = [
        ({"soil_type": "Mixed Red and Black Soils"}, box(0, 0, 600, 1000)),
        ({"soil_type": "Mixed Red and Black Soils"}, box(200, 0, 500, 1000)),
        ({"soil_type": "Red and Yellow Soils"}, box(400, 0, 800, 1000)),
        ({"soil_type": None}, box(800, 0, 900, 1000)),
    ]
    monkeypatch.setattr(soil_aquifer, "_projected_intersections",
                        lambda _aoi, dataset: (aoi, records, []) if dataset == "ae_subregion" else None)
    profile = soil_aquifer.analyze_soil_type(aoi)
    assert [(category["name"], category["percentage_of_aoi"]) for category in profile["categories"]] == [
        ("Mixed Red and Black Soils", 40), ("Red and Yellow Soils", 20)]
    assert profile["categories"][0]["color"] != profile["categories"][1]["color"]
    assert profile["ambiguous_overlap"]["percentage_of_aoi"] == 20
    assert profile["null_or_missing"]["percentage_of_aoi"] == 10
    assert profile["unmapped"]["percentage_of_aoi"] == 10


def test_unrecognized_soil_type_is_reported(monkeypatch):
    import pytest
    from terrapulse import soil_aquifer

    aoi = box(0, 0, 1, 1)
    monkeypatch.setattr(soil_aquifer, "_projected_intersections",
                        lambda *_: (aoi, [({"soil_type": "New source category"}, aoi)], []))
    with pytest.raises(ValueError, match="No soil type colour configured"):
        soil_aquifer.analyze_soil_type(aoi)


def test_soil_profile_reconciles_categories_and_unmapped(monkeypatch):
    from terrapulse import soil_aquifer

    monkeypatch.setattr(soil_aquifer, "_transformer", lambda *_: lambda lon, lat: (lon, lat))
    monkeypatch.setattr(soil_aquifer, "load_projected_source", lambda dataset: (
        [
            ({
                "DN": 1,
                "Soil_Texture": "Fine Texture",
                "Description": "Loamy clay ,Clay",
            }, box(0, 0, 0.6, 1)),
            ({
                "DN": 3,
                "Soil_Texture": "Coarse Texture",
                "Description": "Loamy sand, sand",
            }, box(0.6, 0, 1, 1)),
        ],
        [],
    ))

    result = soil_aquifer.analyze_soil(box(0, 0, 1, 1))

    assert result["total_area_sq_km"] == 1e-6
    assert result["mapped_area_sq_km"] == 1e-6
    assert result["unmapped_area_sq_km"] == 0
    assert round(sum(item["area_sq_km"] for item in result["categories"]), 6) == 1e-6


def test_aquifer_profile_preserves_principal_and_major_hierarchy(monkeypatch):
    from terrapulse import soil_aquifer

    monkeypatch.setattr(soil_aquifer, "_transformer", lambda *_: lambda lon, lat: (lon, lat))
    monkeypatch.setattr(soil_aquifer, "load_projected_source", lambda dataset: (
        [
            ({
                "Aquifer": "Alluvium",
                "Sub_Aquifer": "Older Alluvium (Silt/Sand/Gravel/Lithomargic clay)",
            }, box(0, 0, 0.4, 1)),
            ({
                "Aquifer": "Alluvium",
                "Sub_Aquifer": "Younger Alluvium (Clay/Silt/Sand/ Calcareous concr",
            }, box(0.4, 0, 0.7, 1)),
            ({
                "Aquifer": "Unclassified",
                "Sub_Aquifer": "Unclassified",
            }, box(0.7, 0, 1, 1)),
        ],
        [],
    ))

    result = soil_aquifer.analyze_aquifer(box(0, 0, 1, 1))

    alluvium = next(item for item in result["principal_aquifers"] if item["name"] == "Alluvium")
    assert [item["name"] for item in alluvium["major_aquifers"]] == [
        "Older Alluvium (Silt/Sand/Gravel/Lithomargic clay)",
        "Younger Alluvium (Clay/Silt/Sand/ Calcareous concr",
    ]
    assert "Unclassified" not in [item["name"] for item in result["principal_aquifers"]]
    assert "unclassified" in result


def test_major_aquifer_interpretation_falls_back_to_principal(monkeypatch):
    from terrapulse import soil_aquifer

    records = [
        ({"Aquifer": "Alluvium", "Sub_Aquifer": "Older Alluvium"}, box(0, 0, 500, 1000)),
        ({"Aquifer": "Alluvium", "Sub_Aquifer": "Unlisted subtype"}, box(500, 0, 1000, 1000)),
    ]
    monkeypatch.setattr(soil_aquifer, "_transformer", lambda *_: lambda lon, lat: (lon, lat))
    monkeypatch.setattr(soil_aquifer, "load_projected_source", lambda _dataset: (records, []))
    principal = soil_aquifer.analyze_aquifer(box(0, 0, 1000, 1000))["principal_aquifers"][0]
    major = {item["name"]: item["interpretation"] for item in principal["major_aquifers"]}
    assert major["Unlisted subtype"] == principal["interpretation"]
    assert major["Older Alluvium"] == soil_aquifer.load_classification()["aquifer"]["major_interpretations"]["Older Alluvium"]


def test_major_aquifer_map_and_chart_exclude_conflicting_overlap(monkeypatch):
    from shapely.geometry import shape
    from terrapulse import soil_aquifer

    records = [
        ({"Aquifer": "Alluvium", "Sub_Aquifer": "Older"}, box(0, 0, 600, 1000)),
        ({"Aquifer": "Alluvium", "Sub_Aquifer": "Younger"}, box(400, 0, 800, 1000)),
    ]
    monkeypatch.setattr(soil_aquifer, "_transformer", lambda *_: lambda lon, lat: (lon, lat))
    monkeypatch.setattr(soil_aquifer, "load_projected_source", lambda _dataset: (records, []))
    monkeypatch.setattr(soil_aquifer, "load_repaired_source",
                        lambda _dataset: (records, [], {"crs": "EPSG:4326"}))
    aoi = box(0, 0, 1000, 1000)
    profile = soil_aquifer.analyze_aquifer(aoi)
    major = profile["principal_aquifers"][0]["major_aquifers"]
    assert [item["percentage_of_aoi"] for item in major] == [40, 20]
    assert major[0]["shade"] != major[1]["shade"]
    assert profile["major_ambiguous_overlap"]["percentage_of_aoi"] == 20
    assert profile["unmapped"]["percentage_of_aoi"] == 20

    vector = soil_aquifer.vector_profile(aoi, "aquifer", "major")
    areas = {item["properties"]["name"]: shape(item["geometry"]).area / aoi.area * 100
             for item in vector["features"]}
    assert areas == {"Older": 40, "Younger": 20, "Ambiguous Overlap": 20, "Unmapped Area": 20}
    assert all(item["properties"]["principal_name"] == "Alluvium"
               for item in vector["features"] if item["properties"]["name"] in ("Older", "Younger"))


def test_vector_shapefiles_export_polygon_classes(tmp_path, monkeypatch):
    import io
    import json
    import shapefile
    import zipfile
    from terrapulse.downloads import _vector_shapefile

    def vector(_geometry, dataset, view):
        assert view == ("major" if dataset == "aquifer" else "principal")
        return {"features": [{"geometry": box(1, 2, 3, 4).__geo_interface__,
                              "properties": {"name": "Older" if dataset == "aquifer" else "Fine Texture",
                                             "principal_name": "Alluvium" if dataset == "aquifer" else None,
                                             "source_value": 1 if dataset == "soil" else None}}]}
    monkeypatch.setattr("terrapulse.soil_aquifer.vector_profile", vector)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for dataset in ("soil", "aquifer"):
            _vector_shapefile(archive, {"geometry": json.dumps(box(1, 2, 3, 4).__geo_interface__)}, dataset, tmp_path)
    with zipfile.ZipFile(buffer) as archive:
        for dataset in ("soil", "aquifer"):
            base = f"{dataset}/shapefile/{dataset}_classes"
            reader = shapefile.Reader(shp=io.BytesIO(archive.read(base + ".shp")),
                                      shx=io.BytesIO(archive.read(base + ".shx")),
                                      dbf=io.BytesIO(archive.read(base + ".dbf")))
            assert reader.shapeType == shapefile.POLYGON
            assert reader.record(0).as_dict()["name"] == ("Older" if dataset == "aquifer" else "Fine Texture")
            assert base + ".prj" in archive.namelist() and base + ".cpg" in archive.namelist()
