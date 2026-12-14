"""GEM-15 raster assembly and terrain derivative production."""
from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np
import rasterio
from pyproj import CRS, Transformer
from rasterio.features import geometry_mask
from rasterio.transform import from_origin
from rasterio.warp import reproject, Resampling
from shapely import transform as transform_geometry
from shapely.geometry import mapping

from .terrain_processing import (
    area_weighted_histogram,
    area_weighted_statistics,
    class_area_statistics,
    contour_lines,
    d8_flow_accumulation,
    horn_slope,
    median_mad_thresholds,
    priority_flood,
    slope_classes,
    topographic_wetness,
    twi_classes,
)


@dataclass(frozen=True)
class TerrainGrid:
    crs: CRS
    transform: rasterio.Affine
    width: int
    height: int
    aoi_mask: np.ndarray
    geometry: object


def build_processing_grid(
    geometry,
    resolution: float = 15.0,
    context_m: float = 3000.0,
    source_crs: CRS | None = None,
    source_transform: rasterio.Affine | None = None,
) -> TerrainGrid:
    """Create a native-resolution projected grid with extra hydrology context."""
    if geometry.is_empty or geometry.geom_type not in ("Polygon", "MultiPolygon"):
        raise ValueError("Terrain processing requires a non-empty polygon AOI")
    if not math.isfinite(resolution) or resolution <= 0 or not math.isfinite(context_m) or context_m < 0:
        raise ValueError("Terrain grid resolution or context is invalid")

    lon, lat = geometry.representative_point().coords[0]
    zone = int(math.floor((lon + 180) / 6)) + 1
    if not -80 <= lat <= 84 or not 1 <= zone <= 60:
        raise ValueError("GEM-15 terrain processing currently requires an AOI in the UTM latitude range")
    crs = CRS.from_user_input(source_crs) if source_crs is not None else CRS.from_epsg(
        (32600 if lat >= 0 else 32700) + zone
    )
    if not crs.is_projected:
        raise ValueError("Terrain processing requires a projected source CRS")
    if source_transform is not None and (
        not math.isclose(abs(source_transform.a), resolution)
        or not math.isclose(abs(source_transform.e), resolution)
        or not math.isclose(source_transform.b, 0)
        or not math.isclose(source_transform.d, 0)
    ):
        raise ValueError("Terrain grid resolution must match a north-up source grid")
    forward = Transformer.from_crs(4326, crs, always_xy=True)
    projected = transform_geometry(geometry, lambda coordinates: np.column_stack(
        forward.transform(coordinates[:, 0], coordinates[:, 1])
    ))
    min_x, min_y, max_x, max_y = projected.bounds
    if source_transform is None:
        left = math.floor((min_x - context_m) / resolution) * resolution
        bottom = math.floor((min_y - context_m) / resolution) * resolution
        right = math.ceil((max_x + context_m) / resolution) * resolution
        top = math.ceil((max_y + context_m) / resolution) * resolution
    else:
        origin_x, origin_y = source_transform.c, source_transform.f
        col0 = math.floor((min_x - context_m - origin_x) / resolution)
        col1 = math.ceil((max_x + context_m - origin_x) / resolution)
        row0 = math.floor((origin_y - max_y - context_m) / resolution)
        row1 = math.ceil((origin_y - min_y + context_m) / resolution)
        left, right = origin_x + col0 * resolution, origin_x + col1 * resolution
        top, bottom = origin_y - row0 * resolution, origin_y - row1 * resolution
    width = int(round((right - left) / resolution))
    height = int(round((top - bottom) / resolution))
    transform = from_origin(left, top, resolution, resolution)
    aoi_mask = geometry_mask([mapping(projected)], (height, width), transform, invert=True)
    return TerrainGrid(crs, transform, width, height, aoi_mask, projected)


def assemble_dtm(windows, grid: TerrainGrid) -> tuple[np.ndarray, np.ndarray]:
    """Warp source-aligned windows to the AOI's 15 m UTM grid, preserving valid source pixels."""
    elevation = np.full((grid.height, grid.width), np.nan, dtype=np.float32)
    for window in windows:
        source = window.values.filled(np.nan).astype(np.float32, copy=False)
        warped = np.full(elevation.shape, np.nan, dtype=np.float32)
        reproject(
            source=source,
            destination=warped,
            src_transform=window.transform,
            src_crs=window.crs,
            src_nodata=np.nan,
            dst_transform=grid.transform,
            dst_crs=grid.crs,
            dst_nodata=np.nan,
            resampling=Resampling.bilinear,
            init_dest_nodata=True,
        )
        fill = ~np.isfinite(elevation) & np.isfinite(warped)
        elevation[fill] = warped[fill]
    valid = np.isfinite(elevation)
    if not valid.any():
        raise ValueError("GEM-15 source windows contain no valid elevation pixels for this AOI")
    if not np.any(valid & grid.aoi_mask):
        raise ValueError("GEM-15 source windows do not cover the selected AOI")
    return elevation, valid


def contour_interval_for_relief(relief: float) -> float | None:
    if not math.isfinite(relief) or relief < 0:
        raise ValueError("Terrain relief must be finite and non-negative")
    if relief == 0:
        return None
    target = relief / 10
    exponent = math.floor(math.log10(target))
    scale = 10.0 ** exponent
    multiplier = min((1, 2, 5, 10), key=lambda value: abs(value * scale - target))
    return max(1.0, float(f"{multiplier * scale:.1g}"))


def derive_terrain_products(
    elevation: np.ndarray,
    valid: np.ndarray,
    grid: TerrainGrid,
    resolution: float = 15.0,
    contour_interval_m: float | None = None,
) -> dict:
    """Calculate terrain rasters and AOI area summaries from an assembled DTM."""
    if elevation.shape != valid.shape or elevation.shape != grid.aoi_mask.shape:
        raise ValueError("Terrain arrays do not match the processing grid")
    if not np.any(valid & grid.aoi_mask & np.isfinite(elevation)):
        raise ValueError("No valid elevation pixels intersect the selected AOI")

    slope = horn_slope(elevation, valid, resolution)
    conditioned = priority_flood(elevation, valid)
    downstream, accumulation = d8_flow_accumulation(conditioned, valid, resolution, resolution)
    twi = topographic_wetness(accumulation, slope, valid, resolution)
    cell_area = resolution * resolution
    row_area = np.full(elevation.shape[0], cell_area, dtype=np.float64)
    elevation_stats = area_weighted_statistics(elevation, grid.aoi_mask & valid, row_area)
    minimum, maximum = elevation_stats["min"], elevation_stats["max"]
    if contour_interval_m is None:
        contour_interval_m = contour_interval_for_relief(maximum - minimum)
    elif not math.isfinite(contour_interval_m) or contour_interval_m <= 0:
        raise ValueError("contour input or interval is invalid")
    else:
        contour_interval_m = max(1.0, contour_interval_m)
    twi_thresholds = median_mad_thresholds(twi[grid.aoi_mask])
    twi_classified = twi_classes(twi, twi_thresholds["thresholds"])
    slope_classified = slope_classes(slope)
    labels = ["Low", "Moderate", "High", "Very high"]

    return {
        "rasters": {
            "elevation_m": elevation,
            "slope_degrees": slope,
            "contributing_area_km2": np.where(
                valid, accumulation.astype(np.float32) * cell_area / 1e6, np.nan
            ),
            "twi": twi,
            "twi_class": twi_classified,
            "conditioned_elevation_m": conditioned,
            "downstream_index": downstream,
        },
        "summary": {
            "elevation": elevation_stats,
            "contour_interval_m": contour_interval_m,
            "elevation_histogram": area_weighted_histogram(elevation, grid.aoi_mask, row_area),
            "slope": area_weighted_statistics(slope, grid.aoi_mask, row_area),
            "contributing_area": area_weighted_statistics(
                np.where(valid, accumulation.astype(np.float32) * cell_area / 1e6, np.nan),
                grid.aoi_mask,
                row_area,
            ),
            "twi": area_weighted_statistics(twi, grid.aoi_mask, row_area),
            "twi_histogram": area_weighted_histogram(twi, grid.aoi_mask, row_area),
            "twi_thresholds": twi_thresholds,
            "slope_classes": class_area_statistics(
                slope_classified, grid.aoi_mask, row_area,
                ["0-1%", "1-3%", "3-8%", "8-15%", "15-30%", ">30%"],
            ),
            "twi_classes": class_area_statistics(twi_classified, grid.aoi_mask, row_area, labels),
            "valid_aoi_pixels": int((valid & grid.aoi_mask).sum()),
            "aoi_pixels": int(grid.aoi_mask.sum()),
            "valid_aoi_pct": float((valid & grid.aoi_mask).sum() / grid.aoi_mask.sum() * 100),
        },
        "contours": contour_lines(elevation, valid, grid.transform, contour_interval_m,
                                  level_range=(minimum, maximum)) if contour_interval_m is not None else [],
    }


def fetch_terrain_windows(geometry, national_grid, data_dir, progress=lambda *_args: None):
    """Fetch the same GEM-15 AOI and context windows used for terrain analysis."""
    from .terrain_source import (
        Gem15Catalog,
        TerrainCellStore,
    )

    preliminary = build_processing_grid(geometry)
    inverse = Transformer.from_crs(preliminary.crs, 4326, always_xy=True)
    bounds = inverse.transform_bounds(*(
        preliminary.transform.c,
        preliminary.transform.f + preliminary.transform.e * preliminary.height,
        preliminary.transform.c + preliminary.transform.a * preliminary.width,
        preliminary.transform.f,
    ), densify_pts=21)
    catalog = Gem15Catalog()
    items = catalog.items_for_bounds(bounds)
    center = geometry.representative_point()
    item = next(
        (candidate for candidate in items
         if candidate.bounds[0] <= center.x <= candidate.bounds[2]
         and candidate.bounds[1] <= center.y <= candidate.bounds[3]),
        items[0],
    )
    grid = build_processing_grid(
        geometry, source_crs=item.crs, source_transform=item.transform
    )
    projected_bounds = (
        grid.transform.c,
        grid.transform.f + grid.transform.e * grid.height,
        grid.transform.c + grid.transform.a * grid.width,
        grid.transform.f,
    )
    final_bounds = Transformer.from_crs(grid.crs, 4326, always_xy=True).transform_bounds(
        *projected_bounds, densify_pts=21
    )
    final_items = catalog.items_for_bounds(final_bounds)
    items_by_id = {source_item.item_id: source_item for source_item in items}
    items_by_id.update({source_item.item_id: source_item for source_item in final_items})
    items = sorted(items_by_id.values(), key=lambda source_item: source_item.item_id)
    national_bounds = Transformer.from_crs(
        grid.crs, national_grid.crs, always_xy=True
    ).transform_bounds(*projected_bounds, densify_pts=21)
    origin_x, origin_y = map(float, national_grid.origin_m)
    cell_size = float(national_grid.cell_size_m)
    x0 = math.floor((national_bounds[0] - origin_x) / cell_size)
    x1 = math.floor((national_bounds[2] - origin_x) / cell_size)
    y0 = math.floor((national_bounds[1] - origin_y) / cell_size)
    y1 = math.floor((national_bounds[3] - origin_y) / cell_size)
    cells = [
        national_grid.cell_id(x_index, y_index)
        for y_index in range(y0, y1 + 1)
        for x_index in range(x0, x1 + 1)
    ]

    def intersects(left, right):
        return left[0] <= right[2] and left[2] >= right[0] and left[1] <= right[3] and left[3] >= right[1]

    store = TerrainCellStore(data_dir, national_grid)
    cell_transformer = Transformer.from_crs(national_grid.crs, 4326, always_xy=True)
    windows = []
    total = max(1, len(cells) * len(items))
    done = 0
    for cell_id in cells:
        _, x_text, y_text = cell_id.rsplit("_", 2)
        x_index, y_index = int(x_text), int(y_text)
        left = origin_x + x_index * cell_size
        bottom = origin_y + y_index * cell_size
        geographic = cell_transformer.transform_bounds(
            left, bottom, left + cell_size, bottom + cell_size, densify_pts=21
        )
        for source_item in items:
            done += 1
            progress(done, total, f"{source_item.item_id}/{cell_id}")
            if intersects(source_item.bounds, geographic):
                windows.append(store.read_cell(source_item, cell_id))
    if not windows:
        raise ValueError("GEM-15 source windows do not intersect the terrain processing grid")
    return grid, windows, items


def process_terrain_aoi(geometry, national_grid, data_dir, progress=lambda *_args: None) -> dict:
    """Fetch cached GEM-15 cell windows and calculate products for a WGS84 AOI."""
    from .terrain_source import GEM15_ATTRIBUTION, GEM15_DATASET, GEM15_LICENSE, GEM15_VERSION, GEM15_VERTICAL_DATUM

    grid, windows, items = fetch_terrain_windows(geometry, national_grid, data_dir, progress)
    elevation, valid = assemble_dtm(windows, grid)
    products = derive_terrain_products(elevation, valid, grid)
    geographic_transform = Transformer.from_crs(grid.crs, 4326, always_xy=True)
    contour_features = []
    for level, line in products.pop("contours"):
        clipped = line.intersection(grid.geometry)
        if clipped.is_empty:
            continue
        geometries = list(clipped.geoms) if hasattr(clipped, "geoms") else [clipped]
        for contour in geometries:
            if contour.geom_type != "LineString" or contour.is_empty:
                continue
            geographic_line = transform_geometry(
                contour,
                lambda coordinates: np.column_stack(
                    geographic_transform.transform(coordinates[:, 0], coordinates[:, 1])
                ),
            )
            contour_features.append({
                "type": "Feature",
                "geometry": mapping(geographic_line),
                "properties": {"elevation_m": level},
            })

    products["contours"] = {
        "type": "FeatureCollection",
        "features": contour_features,
    }
    products["metadata"] = {
        "dataset": GEM15_DATASET,
        "version": GEM15_VERSION,
        "license": GEM15_LICENSE,
        "attribution": GEM15_ATTRIBUTION,
        "vertical_datum": GEM15_VERTICAL_DATUM,
        "source_items": [
            {"id": source_item.item_id, "updated": source_item.updated}
            for source_item in items
        ],
        "crs": grid.crs.to_string(),
        "resolution_m": 15,
        "context_m": 3000,
    }
    products["grid"] = grid
    return products


def update_terrain_thresholds(output_dir, geometry) -> dict:
    """Reclassify the persisted TWI raster and refresh its AOI-relative summary."""
    import json
    import os
    from pathlib import Path

    from rasterio.features import geometry_mask

    output_dir = Path(output_dir)
    result_path = output_dir / "result.json"
    class_path = output_dir / "rasters" / "twi_class.tif"
    twi_path = output_dir / "rasters" / "twi.tif"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    with rasterio.open(twi_path) as dataset:
        twi = dataset.read(1)
        valid = dataset.read_masks(1) > 0
        valid &= np.isfinite(twi)
        projected = transform_geometry(
            geometry,
            lambda coordinates: np.column_stack(
                Transformer.from_crs(4326, dataset.crs, always_xy=True).transform(
                    coordinates[:, 0], coordinates[:, 1]
                )
            ),
        )
        aoi_mask = geometry_mask(
            [mapping(projected)], (dataset.height, dataset.width), dataset.transform, invert=True
        ) & valid
        thresholds = median_mad_thresholds(twi[aoi_mask])
        classes = twi_classes(twi, thresholds["thresholds"])
        pixel_area = abs(dataset.transform.a * dataset.transform.e)
        row_area = np.full(dataset.height, pixel_area, dtype=np.float64)

    result["summary"]["twi_thresholds"] = thresholds
    result["summary"]["twi_classes"] = class_area_statistics(
        classes, aoi_mask, row_area, ["Low", "Moderate", "High", "Very high"]
    )
    with rasterio.open(class_path, "r+") as dataset:
        dataset.write(classes.astype(np.int8), 1)
        dataset.update_tags(classification_method=thresholds["method"], mad_multiplier="", mad_scale=str(thresholds["scale"]))
    temporary = result_path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(result), encoding="utf-8")
    os.replace(temporary, result_path)
    metadata_path = output_dir / "metadata.json"
    if metadata_path.exists():
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        metadata["summary"] = result["summary"]
        metadata_temporary = metadata_path.with_suffix(".json.tmp")
        metadata_temporary.write_text(json.dumps(metadata, indent=1), encoding="utf-8")
        os.replace(metadata_temporary, metadata_path)
    return result["summary"]


def build_terrain_export(settings, db, analysis_id, progress=lambda *_args: None):
    """Package terrain GeoTIFFs, contours, AOI, results, and provenance in a ZIP."""
    import json
    import os
    import shutil
    import zipfile
    from pathlib import Path

    from .analysis import AnalysisError

    row = db.get_analysis(analysis_id)
    if not row or row.get("status") != "completed" or row.get("product") != "terrain":
        raise AnalysisError("Run the terrain analysis first")
    output = Path(settings.analyses_dir) / analysis_id
    result_path = output / "result.json"
    metadata_path = output / "metadata.json"
    if not result_path.is_file() or not metadata_path.is_file():
        raise AnalysisError("Terrain results are incomplete; retry the analysis before exporting")
    result = json.loads(result_path.read_text(encoding="utf-8"))
    bundle = output / "bundle"
    if bundle.exists():
        shutil.rmtree(bundle)
    raster_dir = bundle / "rasters"
    raster_dir.mkdir(parents=True)
    raster_paths = [output / relative for relative in result["rasters"].values()]
    files = [
        (result_path, bundle / "result.json"),
        (metadata_path, bundle / "metadata.json"),
    ]
    for index, source in enumerate(raster_paths, 1):
        progress(index, len(raster_paths) + 3, source.name)
        shutil.copy2(source, raster_dir / source.name)
    (bundle / "contours.geojson").write_text(json.dumps(result["contours"]), encoding="utf-8")
    (bundle / "aoi.geojson").write_text(json.dumps({
        "type": "Feature",
        "properties": {"analysis": analysis_id},
        "geometry": json.loads(row["geometry"]),
    }), encoding="utf-8")
    for source, destination in files:
        shutil.copy2(source, destination)
    archive = output / f"terrapulse_{analysis_id}_terrain.zip"
    temporary = archive.with_suffix(".zip.partial")
    with zipfile.ZipFile(temporary, "w") as zipped:
        for path in sorted(bundle.rglob("*")):
            if not path.is_file():
                continue
            progress(len(raster_paths) + 1, len(raster_paths) + 3, path.name)
            compression = zipfile.ZIP_STORED if path.suffix.lower() == ".tif" else zipfile.ZIP_DEFLATED
            zipped.write(path, f"terrapulse_{analysis_id}/{path.relative_to(bundle).as_posix()}", compress_type=compression)
    progress(len(raster_paths) + 3, len(raster_paths) + 3, "archive ready")
    os.replace(temporary, archive)
    shutil.rmtree(bundle)
    return archive
