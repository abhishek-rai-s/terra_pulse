"""Selective ZIP bundles of TerraPulse datasets for one AOI."""
from __future__ import annotations

import json
import tempfile
import zipfile
from pathlib import Path

import numpy as np
import shapefile
from pyproj import CRS, Transformer
from rasterio import features
from shapely.geometry import shape
from shapely.ops import transform

from .analysis import AnalysisError, csv_text, prepare, write_tif

DATASETS = {
    "vegetation": ("csv", "raster"),
    "water": ("csv", "raster"),
    "lulc": ("csv", "raster"),
    "soil": ("csv", "raster", "shapefile"),
    "aquifer": ("csv", "raster", "shapefile"),
    "climatology": ("csv",),
    "groundwater": ("csv", "shapefile"),
}


class DownloadNotReady(AnalysisError):
    def __init__(self, message, dataset):
        super().__init__(message)
        self.dataset = dataset


def _flat(rows):
    return [{key: (json.dumps(value) if isinstance(value, (list, dict)) else value) for key, value in row.items()}
            for row in rows]


def _add_csv(archive, name, rows):
    text = csv_text(_flat(rows))
    if text:
        archive.writestr(name, text)
        return True
    return False


def _result(S, row, dataset):
    if not row or row["status"] != "completed":
        raise DownloadNotReady(f"The {dataset} analysis has not been run for this area.", dataset)
    path = S.analyses_dir / row["id"] / "result.json"
    if not path.is_file():
        raise DownloadNotReady(f"The {dataset} results are missing; run the analysis again.", dataset)
    return json.loads(path.read_text(encoding="utf-8"))


def _export_zip(S, row):
    if row.get("product") == "water":
        from .water import water_export_path
        path = water_export_path(S, row)
        candidates = [path] if path.is_file() else []
    else:
        candidates = sorted((S.analyses_dir / row["id"]).glob("terrapulse_*.zip"))
    return candidates[-1] if row["export_status"] == "ready" and candidates else None


def _add_export_rasters(archive, S, row, dataset):
    source = _export_zip(S, row)
    if source is None:
        raise DownloadNotReady(f"The {dataset} rasters are not prepared yet.", dataset)
    with zipfile.ZipFile(source) as bundle:
        for info in bundle.infolist():
            parts = info.filename.split("/")
            if info.is_dir() or "rasters" not in parts[:-1]:
                continue
            archive.writestr(f"{dataset}/rasters/{parts[-1]}", bundle.read(info), compress_type=zipfile.ZIP_STORED)


def _lulc_csv(archive, result):
    names = {item["code"]: item["name"] for item in result["classes"]}
    names[255] = "Unclassified / No data"
    annual = [{"year": year["year"], "class_code": item["code"], "class_name": item["name"],
               "pixel_count": item["pixel_count"], "area_km2": item["area_km2"],
               "share_of_aoi_percent": item["share_of_aoi_percent"],
               "share_of_mapped_percent": item["share_of_mapped_percent"]}
              for year in result["annual"] for item in year["classes"]]
    _add_csv(archive, "lulc/lulc_annual_class_area.csv", annual)
    _add_csv(archive, "lulc/lulc_change_summary.csv", [
        {key: value for key, value in item.items() if key != "color"} for item in result["comparison"]])
    flows = [{"from_year": result["transition_years"][0], "to_year": result["transition_years"][1],
              "from_class": names.get(flow["source"]), "to_class": names.get(flow["target"]),
              "area_km2": flow["area_km2"]} for flow in result["transitions"]["flows"]]
    _add_csv(archive, "lulc/lulc_transitions.csv", flows)


def _lulc_rasters(archive, S, grid, db, cell_store, provider, row, result, work):
    from .area_profile import (AreaProfileError, _assemble_year, discover_year, year_cache_state,
                               year_product_hash)
    geometry = json.loads(row["geometry"])
    ctx = prepare(S, grid, geometry)
    aoi = shape(geometry)
    cells = cell_store.request_cells(geometry)
    for year in result["years"]:
        key = year_product_hash(S, year)
        expected = result.get("cache_keys", {}).get(str(year))
        if expected and expected != key:
            raise AreaProfileError("The land-cover source has changed since this analysis. Run the analysis again.")
        items = discover_year(provider, aoi, year) if year_cache_state(S, db, grid, cells, year, key) == "missing" else []
        values = _assemble_year(S, grid, db, provider, key, int(year), cells, ctx, items)
        values = np.where(ctx.mask, values, 255).astype(np.uint8)
        path = work / f"lulc_class_{year}.tif"
        write_tif(path, values, ctx, 255, f"Land-cover class codes {year} (255 = no data / unclassified)")
        archive.write(path, f"lulc/rasters/lulc_class_{year}.tif", compress_type=zipfile.ZIP_STORED)


def _soil_csv(archive, profile):
    rows = [{"soil_texture": item["name"], "source_value": item["source_value"],
             "details": "; ".join(item["detailed_soil_types"]), "area_sq_km": item["area_sq_km"],
             "area_hectares": item["area_hectares"], "percentage_of_aoi": item["percentage_of_aoi"],
             "interpretation": item["interpretation"]} for item in profile["categories"] if item["area_sq_km"] > 0]
    for label, key in (("Unmapped", "unmapped"), ("Missing / null", "null_or_missing"),
                       ("Ambiguous overlap", "ambiguous_overlap")):
        entry = profile.get(key)
        if entry and entry["area_sq_km"] > 0:
            rows.append({"soil_texture": label, "area_sq_km": entry["area_sq_km"],
                         "percentage_of_aoi": entry["percentage_of_aoi"]})
    _add_csv(archive, "soil/soil_texture_area.csv", rows)


def _aquifer_csv(archive, profile):
    rows = []
    for principal in profile["principal_aquifers"]:
        for major in principal["major_aquifers"]:
            rows.append({"principal_aquifer": principal["name"], "major_aquifer": major["name"],
                         "area_sq_km": major["area_sq_km"], "area_hectares": major["area_hectares"],
                         "percentage_of_aoi": major["percentage_of_aoi"],
                         "interpretation": major["interpretation"]})
    for label, key in (("Unclassified", "unclassified"), ("Unmapped", "unmapped"),
                       ("Missing / null", "null_or_missing"), ("Ambiguous overlap", "major_ambiguous_overlap")):
        entry = profile.get(key)
        if entry and entry["area_sq_km"] > 0:
            rows.append({"principal_aquifer": label, "area_sq_km": entry["area_sq_km"],
                         "percentage_of_aoi": entry["percentage_of_aoi"]})
    _add_csv(archive, "aquifer/aquifer_area.csv", rows)


def _vector_raster(archive, S, grid, row, dataset, work):
    from .soil_aquifer import vector_profile
    geometry = json.loads(row["geometry"])
    ctx = prepare(S, grid, geometry)
    collection = vector_profile(shape(geometry), dataset, "principal")
    to_grid = Transformer.from_crs(4326, ctx.crs, always_xy=True).transform
    values = np.full(ctx.mask.shape, 255, dtype=np.uint8)
    legend = {}
    if dataset == "aquifer":
        names = sorted({feature["properties"]["name"] for feature in collection["features"]})
        legend = {name: index + 1 for index, name in enumerate(names)}
    for feature in collection["features"]:
        props = feature["properties"]
        if dataset == "soil" and props["name"] == "Unmapped Area":
            continue
        code = props.get("source_value") if dataset == "soil" and props.get("source_value") is not None \
            else 253 if dataset == "soil" and props["name"] == "Ambiguous Overlap" else legend.get(props["name"], 254)
        if dataset == "soil":
            legend[props["name"]] = code
        projected = transform(to_grid, shape(feature["geometry"]))
        burned = features.geometry_mask([projected.__geo_interface__], values.shape, ctx.transform, invert=True)
        values[burned] = code
    values = np.where(ctx.mask, values, 255).astype(np.uint8)
    path = work / f"{dataset}.tif"
    label = "Soil texture class (source DN)" if dataset == "soil" else "Principal aquifer class code"
    write_tif(path, values, ctx, 255, f"{label}; 255 = no data / unmapped")
    archive.write(path, f"{dataset}/rasters/{dataset}_classes.tif", compress_type=zipfile.ZIP_STORED)
    _add_csv(archive, f"{dataset}/rasters/{dataset}_classes_legend.csv",
             [{"raster_value": code, "class": name} for name, code in sorted(legend.items(), key=lambda i: i[1])])


def _climate_csv(archive, data):
    for key in ("monthly", "annual", "monthly_climatology", "temperature_climatology"):
        rows = data.get(key)
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            _add_csv(archive, f"climatology/climatology_{key}.csv", rows)
    moisture = data.get("soil_moisture") or {}
    for key, rows in moisture.items():
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            _add_csv(archive, f"climatology/soil_moisture_{key}.csv", rows)


def _write_shapefile(archive, work, dataset, name, shape_type, fields, records):
    base = work / name
    with shapefile.Writer(str(base), shapeType=shape_type, encoding="utf-8") as writer:
        for field in fields:
            writer.field(*field)
        for geometry, values in records:
            for field, value in zip(fields, values):
                if field[1] == "C" and value is not None and len(str(value).encode("utf-8")) > field[2]:
                    raise AnalysisError(f"Value for shapefile field {field[0]} exceeds {field[2]} bytes.")
            writer.shape(geometry)
            writer.record(*values)
    base.with_suffix(".prj").write_text(CRS.from_epsg(4326).to_wkt(version="WKT1_ESRI"), encoding="utf-8")
    base.with_suffix(".cpg").write_text("UTF-8", encoding="ascii")
    for extension in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
        archive.write(base.with_suffix(extension), f"{dataset}/shapefile/{name}{extension}")


def _vector_shapefile(archive, row, dataset, work):
    from .soil_aquifer import vector_profile
    collection = vector_profile(shape(json.loads(row["geometry"])), dataset, "major" if dataset == "aquifer" else "principal")
    records = []
    for feature in collection["features"]:
        props = feature["properties"]
        geom = shape(feature["geometry"])
        if geom.geom_type == "GeometryCollection":
            from shapely.ops import unary_union
            geom = unary_union([part for part in geom.geoms if part.geom_type in ("Polygon", "MultiPolygon")])
        if geom.is_empty:
            continue
        if geom.geom_type not in ("Polygon", "MultiPolygon"):
            raise AnalysisError(f"Unsupported {dataset} geometry: {geom.geom_type}")
        values = [props["name"], props.get("principal_name") or "", props.get("source_value")]
        records.append((geom.__geo_interface__, values))
    _write_shapefile(archive, work, dataset, f"{dataset}_classes", shapefile.POLYGON,
                     [("name", "C", 254), ("principal", "C", 254), ("source_val", "N", 10, 0)], records)


def _groundwater_data(groundwater, geometry):
    data = groundwater.result(geometry, include_audit=True)
    if not data["stations"]:
        raise DownloadNotReady("No cached groundwater station data is available for this area.", "groundwater")
    grouped = {}
    for row in data["stations"]:
        grouped.setdefault(row["station_id"], []).append(row)
    directory = []
    for station_id, records in grouped.items():
        records.sort(key=lambda item: item["month"])
        first = records[0]
        directory.append({
            "station_id": station_id, "station_code": first["station_code"],
            "station_name": first["station_name"] or first["station_code"], "agency": first["agency"],
            "state": first["state"], "district": first["district"],
            "latitude": first["latitude"], "longitude": first["longitude"], "distance_km": first["distance_km"],
            "first_month": records[0]["month"], "last_month": records[-1]["month"], "monthly_records": len(records),
            "dem_elevation_m": first["dem_elevation_m"], "dem_vertical_datum": first["dem_vertical_datum"],
            "elevation_status": first["elevation_status"], "station_status": first["station_status"],
        })
    return data, sorted(directory, key=lambda row: (row["station_name"], row["station_id"]))


def _groundwater_shapefile(archive, work, directory):
    fields = [("station_id", "C", 20), ("code", "C", 254), ("name", "C", 254),
              ("agency", "C", 254), ("state", "C", 254), ("district", "C", 254),
              ("latitude", "F", 18, 8), ("longitude", "F", 18, 8), ("dist_km", "F", 18, 6),
              ("first_mon", "C", 7), ("last_mon", "C", 7), ("months", "N", 10, 0),
              ("dem_m", "F", 18, 4), ("datum", "C", 80), ("elev_stat", "C", 32), ("sta_status", "C", 32)]
    keys = ("station_id", "station_code", "station_name", "agency", "state", "district",
            "latitude", "longitude", "distance_km", "first_month", "last_month", "monthly_records",
            "dem_elevation_m", "dem_vertical_datum", "elevation_status", "station_status")
    records = [({"type": "Point", "coordinates": [station["longitude"], station["latitude"]]},
                [station[key] for key in keys]) for station in directory]
    _write_shapefile(archive, work, "groundwater", "groundwater_stations", shapefile.POINT, fields, records)
    archive.writestr("groundwater/shapefile/fields.txt",
                     "WGS84 station points; elevations are metres EGM96.\n"
                     "station_id: internal station ID; code: WRIS station code; name: station name; "
                     "agency, state, district: source details; latitude, longitude: WGS84 coordinates; "
                     "dist_km: distance from AOI centroid; first_mon, last_mon: cached month range; "
                     "months: number of cached monthly records; dem_m: station DEM elevation; "
                     "datum: DEM vertical datum; elev_stat: elevation status; sta_status: station status.\n")


def build_bundle(S, grid, db, svc, climatology, provider_factory, selections, analyses, climate, groundwater):
    """Write the selected datasets to a temporary ZIP and return its path."""
    # Staged under <data_dir>/tmp (not the system temp folder) so leftovers of an interrupted request are
    # swept at the next startup (Settings.sweep_tmp); the ZIP is deleted after it has been sent.
    S.tmp_dir.mkdir(parents=True, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(prefix="terrapulse_download_", suffix=".zip", delete=False, dir=S.tmp_dir)
    handle.close()
    work = Path(tempfile.mkdtemp(prefix="terrapulse_download_", dir=S.tmp_dir))
    rows = {name: db.get_analysis(aid) if aid else None for name, aid in analyses.items()}
    try:
        with zipfile.ZipFile(handle.name, "w", zipfile.ZIP_DEFLATED) as archive:
            manifest = []
            for dataset, formats in selections.items():
                wants_csv, wants_raster, wants_shape = "csv" in formats, "raster" in formats, "shapefile" in formats
                if dataset in ("vegetation", "water"):
                    row = rows.get(dataset)
                    result = _result(S, row, dataset)
                    if wants_csv:
                        for key in ("monthly", "seasonal", "annual"):
                            _add_csv(archive, f"{dataset}/{dataset}_{key}.csv", result.get(key) or [])
                    if wants_raster:
                        _add_export_rasters(archive, S, row, dataset)
                elif dataset == "climatology":
                    if climatology is None:
                        raise AnalysisError("Climatology is unavailable.")
                    data = climatology.query(climate["geometry"], climate["start_date"], climate["end_date"], None)
                    _climate_csv(archive, data)
                elif dataset == "groundwater":
                    data, directory = _groundwater_data(groundwater, climate["geometry"])
                    if wants_csv:
                        _add_csv(archive, "groundwater/aoi_monthly.csv", data["monthly"])
                        _add_csv(archive, "groundwater/station_monthly.csv", data["stations"])
                        _add_csv(archive, "groundwater/station_directory.csv", directory)
                    if wants_shape:
                        _groundwater_shapefile(archive, work, directory)
                else:
                    row = rows.get("area_profile")
                    result = _result(S, row, dataset)
                    if dataset == "lulc":
                        if wants_csv:
                            _lulc_csv(archive, result)
                        if wants_raster:
                            _lulc_rasters(archive, S, grid, db, svc.water_store, provider_factory(), row, result, work)
                    else:
                        profile = result.get(f"{dataset}_profile")
                        if not profile:
                            raise DownloadNotReady(f"The {dataset} profile is missing; run Site Profile again.", dataset)
                        if wants_csv:
                            (_soil_csv if dataset == "soil" else _aquifer_csv)(archive, profile)
                        if wants_raster:
                            _vector_raster(archive, S, grid, row, dataset, work)
                        if wants_shape:
                            _vector_shapefile(archive, row, dataset, work)
                manifest.append({"dataset": dataset, "formats": sorted(formats)})
            archive.writestr("manifest.json", json.dumps({"datasets": manifest, "producer": "TerraPulse"}, indent=2))
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise
    finally:
        import shutil
        shutil.rmtree(work, ignore_errors=True)
    return Path(handle.name)
