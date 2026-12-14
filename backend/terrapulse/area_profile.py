"""Annual land-cover area summaries and first-to-last transitions."""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
from pyproj import Transformer
from shapely.geometry import Point, shape

from . import __version__
from .db import hash_json
from .grid import build_cell_grid
from .lulc_source import GEE_COLLECTION, INTERNAL_VALUES, LULCProvider, SOURCE_VALUES
from .run_logging import timed_operation
from .render import to_png_mercator

CLASS_NAMES = {
    1: "Water",
    2: "Trees",
    3: "Flooded Vegetation",
    4: "Crops",
    5: "Built Area",
    6: "Bare Ground",
    7: "Snow/Ice",
    8: "Clouds",
    9: "Rangeland",
}
CLASS_COLORS = {
    1: "#1a5bab",
    2: "#358221",
    3: "#87d19e",
    4: "#ffdb5c",
    5: "#ed022a",
    6: "#ede9e4",
    7: "#f2faff",
    8: "#c8c8c8",
    9: "#c6ad8d",
}
UNCLASSIFIED = 255
UNCLASSIFIED_COLOR = "#a1a1aa"
SOURCE_COLLECTION = GEE_COLLECTION
PROCESSING_VERSION = "lulc-area-profile-v5"
TRANSITION_VERSION = "classified-either-endpoint-v1"


class AreaProfileError(ValueError):
    pass


class OutsideAreaError(AreaProfileError):
    pass


def product_hash(S) -> str:
    return hash_json({
        "collection": SOURCE_COLLECTION,
        "source_values": SOURCE_VALUES,
        "class_values": INTERNAL_VALUES,
        "processing_version": PROCESSING_VERSION,
        "grid_version": S.grid.version,
        "crs": S.grid.crs,
        "pixel_size": S.grid.pixel_size,
        "cell_size_m": S.grid.cell_size_m,
    })


def year_product_hash(S, year) -> str:
    """Cache key per source year; independent of Earth Engine so cached cells never need discovery."""
    return hash_json({"product": product_hash(S), "year": int(year)})


def year_cache_state(S, db, grid, cells, year, cache_key) -> str:
    """'available' when every cell is cached with data, 'empty' when cached without data, else 'missing'."""
    rows = [db.get_cell_product(S.grid.version, grid.cell_id(ix, iy), f"{int(year):04d}-01", cache_key)
            for ix, iy, _grid, _mask in cells]
    if not rows or not all(row and Path(row["storage_path"]).is_file() for row in rows):
        return "missing"
    return "available" if any((row["valid_pixels"] or 0) > 0 for row in rows) else "empty"


def discover_year(provider, aoi, year):
    return [item for item in provider.search(tuple(aoi.bounds), int(year)) if item.geometry.intersects(aoi)]


def _cache_path(S, cache_key: str, cell_id: str, year: int) -> Path:
    return S.data_dir / "store" / "area_profile" / S.grid.version / cache_key / cell_id / f"{year}.npy"


def _read_or_fetch_cell(S, db, provider, cache_key, cell_id, year, cell_grid, items):
    cache_row = db.get_cell_product(S.grid.version, cell_id, f"{year:04d}-01", cache_key)
    if cache_row:
        path = Path(cache_row["storage_path"])
        if path.is_file():
            values = np.load(path, allow_pickle=False)
            if values.shape != (cell_grid.height, cell_grid.width) or values.dtype != np.uint8:
                raise AreaProfileError(f"Cached LULC cell {cell_id} for {year} has an invalid raster shape.")
            return values

    if not items:
        raise AreaProfileError(f"Land-cover cell {cell_id} for {year} is not cached and no source items were discovered.")
    values = provider.read_cell(items, cell_grid)
    if values.shape != (cell_grid.height, cell_grid.width):
        raise AreaProfileError(f"LULC source returned an invalid raster shape for cell {cell_id}.")
    path = _cache_path(S, cache_key, cell_id, year)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    try:
        with timed_operation("Cache write", "Cache"):
            with temporary.open("wb") as stream:
                np.save(stream, values, allow_pickle=False)
            os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()
    valid_pixels = int(np.count_nonzero(values != UNCLASSIFIED))
    db.put_cell_product(
        S.grid.version, cell_id, f"{year:04d}-01", cache_key,
        "valid" if valid_pixels == values.size else "partial" if valid_pixels else "all_invalid",
        path, int(values.size), valid_pixels, [item.item_id for item in items], [], 0,
        product="area_profile",
    )
    return values


def _assemble_year(S, grid, db, provider, cache_key, year, cells, ctx, items, progress=None):
    r0, r1, c0, c1 = ctx.window
    result = np.full(ctx.mask.shape, UNCLASSIFIED, dtype=np.uint8)
    columns = np.arange(c0, c1)
    rows = np.arange(r0, r1)
    x_centres = grid.transform.c + grid.transform.a * (columns + 0.5)
    y_centres = grid.transform.f + grid.transform.e * (rows + 0.5)
    ox, oy = S.grid.origin_m
    size, resolution = float(S.grid.cell_size_m), float(S.grid.pixel_size)
    cell_x = np.floor((x_centres - ox) / size).astype(int)
    cell_y = np.floor((y_centres - oy) / size).astype(int)
    for cell_index, (ix, iy, cell_grid, _mask) in enumerate(cells, start=1):
        if progress:
            progress("lulc_cells", cell_index, len(cells), f"{year} · cell {cell_index}/{len(cells)}")
        cell_id = grid.cell_id(ix, iy)
        tile = _read_or_fetch_cell(S, db, provider, cache_key, cell_id, year, cell_grid, items)
        row_positions = np.flatnonzero(cell_y == iy)
        col_positions = np.flatnonzero(cell_x == ix)
        if not len(row_positions) or not len(col_positions):
            continue
        local_cols = np.floor((x_centres[col_positions] - (ox + ix * size)) / resolution).astype(int)
        local_rows = np.floor(((oy + (iy + 1) * size) - y_centres[row_positions]) / resolution).astype(int)
        result[np.ix_(row_positions, col_positions)] = tile[np.ix_(local_rows, local_cols)]
    return result


def _area_by_class(values, mask, row_area):
    class_areas = {}
    class_pixels = {}
    for code in CLASS_NAMES:
        selected = mask & (values == code)
        class_pixels[code] = int(selected.sum())
        class_areas[code] = float(selected.sum(axis=1, dtype=np.float64) @ row_area)
    unclassified = mask & (values == UNCLASSIFIED)
    unclassified_pixels = int(unclassified.sum())
    unclassified_area = float(unclassified.sum(axis=1, dtype=np.float64) @ row_area)
    total_area = float(mask.sum(axis=1, dtype=np.float64) @ row_area)
    mapped_area = sum(class_areas.values())
    classes = [{
        "code": code,
        "name": CLASS_NAMES[code],
        "color": CLASS_COLORS[code],
        "pixel_count": class_pixels[code],
        "area_km2": class_areas[code],
        "share_of_aoi_percent": 100 * class_areas[code] / total_area if total_area else 0,
        "share_of_mapped_percent": 100 * class_areas[code] / mapped_area if mapped_area else 0,
    } for code in CLASS_NAMES]
    return {
        "classes": classes,
        "total_area_km2": total_area,
        "mapped_area_km2": mapped_area,
        "unclassified_area_km2": unclassified_area,
        "unclassified_pixel_count": unclassified_pixels,
        "mapped_pixel_count": sum(class_pixels.values()),
    }


def _transition_areas(start, end, mask, row_area):
    known_codes = (*CLASS_NAMES, UNCLASSIFIED)
    if np.any(mask & (~np.isin(start, known_codes) | ~np.isin(end, known_codes))):
        raise AreaProfileError("The land-cover raster contains an invalid class code.")
    valid = mask & ((start != UNCLASSIFIED) | (end != UNCLASSIFIED))
    matrix = np.zeros((10, 10), dtype=np.float64)
    for row in range(start.shape[0]):
        paired = valid[row]
        if paired.any():
            source = np.where(start[row, paired] == UNCLASSIFIED, 9, start[row, paired].astype(np.int64) - 1)
            target = np.where(end[row, paired] == UNCLASSIFIED, 9, end[row, paired].astype(np.int64) - 1)
            codes = source * 10 + target
            matrix += np.bincount(codes, minlength=100).reshape(10, 10) * row_area[row]
    return matrix


def compute_area_profile(S, grid, db, cell_store, provider: LULCProvider, geometry, start_year, end_year, ctx,
                         progress=None):
    years = []
    items_by_year = {}
    cells = cell_store.request_cells(geometry)
    if not cells:
        raise AreaProfileError("The selected area does not overlap any processing cells.")
    aoi = shape(geometry)
    for year in range(int(start_year), int(end_year) + 1):
        if progress:
            progress("lulc_discovery", year - int(start_year) + 1, int(end_year) - int(start_year) + 1,
                     f"Discovering {year}")
        state = year_cache_state(S, db, grid, cells, year, year_product_hash(S, year))
        if state == "available":
            years.append(year)
            items_by_year[year] = []
        elif state == "missing":
            items = discover_year(provider, aoi, year)
            if items:
                years.append(year)
                items_by_year[year] = items
    if not years:
        raise AreaProfileError("No annual LULC maps are available for the selected period and area.")
    annual = []
    rasters = {}
    cache_keys = {}
    total_operations = len(cells) * len(years)
    completed = 0
    for year in years:
        cache_key = year_product_hash(S, year)
        cache_keys[str(year)] = cache_key
        def cell_progress(_stage, index, _total, label):
            if progress:
                progress("lulc_cells", completed + index, total_operations, label)
        with timed_operation("Cached LULC cell assembly", "Cache"):
            values = _assemble_year(
                S, grid, db, provider, cache_key, year, cells, ctx, items_by_year[year], cell_progress
            )
        rasters[year] = values
        annual.append({"year": year, **_area_by_class(values, ctx.mask, ctx.row_area)})
        completed += len(cells)
        if progress:
            progress("lulc_cells", completed, total_operations, f"Processed {year}")

    comparison = []
    first, last = annual[0], annual[-1]
    for start_class, end_class in zip(first["classes"], last["classes"]):
        change = end_class["area_km2"] - start_class["area_km2"]
        comparison.append({
            "code": start_class["code"],
            "name": start_class["name"],
            "color": start_class["color"],
            "area_start_km2": start_class["area_km2"],
            "area_end_km2": end_class["area_km2"],
            "pixels_start": start_class["pixel_count"],
            "pixels_end": end_class["pixel_count"],
            "share_start_percent": start_class["share_of_aoi_percent"],
            "share_end_percent": end_class["share_of_aoi_percent"],
            "area_change_km2": change,
            "change_percent": 100 * change / start_class["area_km2"] if start_class["area_km2"] else None,
            "share_change_percentage_points": end_class["share_of_aoi_percent"] - start_class["share_of_aoi_percent"],
        })
    has_transitions = len(years) > 1
    with timed_operation("Transition matrix", "Local"):
        transitions = (_transition_areas(rasters[years[0]], rasters[years[-1]], ctx.mask, ctx.row_area)
                       if has_transitions else np.zeros((len(CLASS_NAMES) + 1, len(CLASS_NAMES) + 1)))
    transition_codes = [*CLASS_NAMES, UNCLASSIFIED]
    flows = [{
        "source": transition_codes[source],
        "target": transition_codes[target],
        "area_km2": float(transitions[source, target]),
    } for source, target in zip(*np.nonzero(transitions))]
    from .boundaries import intersecting_admin_names
    with timed_operation("Administrative boundary lookup", "Local"):
        admin_names, admin_warnings = intersecting_admin_names(S.data_dir, aoi)
    from .soil_aquifer import analyze_aquifer, analyze_soil, analyze_soil_type, load_classification
    land_cover_interpretations = load_classification()["land_cover_interpretations"]
    with timed_operation("Soil texture analysis", "Local"):
        soil_profile = analyze_soil(aoi)
    with timed_operation("Aquifer analysis", "Local"):
        aquifer_profile = analyze_aquifer(aoi)
    with timed_operation("Soil type analysis", "Local"):
        soil_type_profile = analyze_soil_type(aoi)
    return {
        "product": "area_profile",
        "aoi": {"area_km2": float(ctx.area_km2), "pixels": int(ctx.mask.sum()), "clipped_to_region": ctx.clipped},
        "requested_years": [int(start_year), int(end_year)],
        "years": years,
        "classes": [{"code": code, "name": CLASS_NAMES[code], "color": CLASS_COLORS[code],
                     "interpretation": land_cover_interpretations.get(str(code), "")} for code in CLASS_NAMES],
        "annual": annual,
        "cache_keys": cache_keys,
        "administrative_areas": admin_names,
        "administrative_warnings": admin_warnings,
        "comparison": comparison,
        "transition_years": [years[0], years[-1]],
        "transitions": {
            "available": has_transitions,
            "matrix_km2": transitions[:9, :9].tolist(),
            "flow_class_codes": transition_codes,
            "flow_matrix_km2": transitions.tolist(),
            "flows": flows,
            "one_sided_area_km2": float(transitions[9, :9].sum() + transitions[:9, 9].sum()),
            "mapped_pixel_pairs": int(np.count_nonzero(ctx.mask & np.isin(rasters[years[0]], tuple(CLASS_NAMES)) &
                                                     np.isin(rasters[years[-1]], tuple(CLASS_NAMES))))
                                  if has_transitions else 0,
        },
        "source": {
            "collection": SOURCE_COLLECTION,
            "provider": "Esri 10 m annual LULC",
            "year_sources": {str(year): "Earth Engine reference collection" for year in years},
            "pixel_size_m": float(S.grid.pixel_size),
        },
        "soil_profile": soil_profile,
        "aquifer_profile": aquifer_profile,
        "soil_type_profile": soil_type_profile,
        "software": {"terrapulse": __version__, "processing_version": PROCESSING_VERSION,
                     "transition_version": TRANSITION_VERSION},
    }


def render_area_profile(S, grid, db, cell_store, provider, row, year, selected_class=None, cache_key=None):
    geometry = json.loads(row["geometry"])
    from .analysis import prepare
    ctx = prepare(S, grid, geometry)
    aoi = shape(geometry)
    discovered_key = year_product_hash(S, year)
    if cache_key and cache_key != discovered_key:
        raise AreaProfileError("The land-cover source has changed since this analysis. Run the analysis again.")
    cells = cell_store.request_cells(geometry)
    state = year_cache_state(S, db, grid, cells, year, discovered_key)
    items = []
    if state == "missing":
        items = discover_year(provider, aoi, year)
        if not items:
            raise AreaProfileError(f"No annual LULC map is available for {year} in the selected area.")
    elif state == "empty":
        raise AreaProfileError(f"No annual LULC map is available for {year} in the selected area.")
    values = _assemble_year(S, grid, db, provider, discovered_key, int(year), cells, ctx, items)
    rgba = np.zeros(values.shape + (4,), dtype=np.uint8)
    for code, color in CLASS_COLORS.items():
        rgb = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
        alpha = 255 if selected_class is None or selected_class == code else 32
        rgba[values == code] = (*rgb, alpha)
    if selected_class == UNCLASSIFIED:
        rgba[values == UNCLASSIFIED] = (161, 161, 170, 255)
    rgba[~ctx.mask] = 0
    png, bounds = to_png_mercator(rgba, grid.crs, ctx.transform)
    legend = {
        "title": f"Land cover · {year}",
        "type": "classes",
        "items": [{"label": CLASS_NAMES[code], "color": CLASS_COLORS[code]} for code in CLASS_NAMES
                  if np.any(ctx.mask & (values == code))]
        + ([{"label": "Unclassified / No data", "color": UNCLASSIFIED_COLOR if selected_class == UNCLASSIFIED else None}]
           if np.any(ctx.mask & (values == UNCLASSIFIED)) else []),
    }
    return png, bounds, legend


def class_at_point(S, grid, db, row, year, lon, lat, cache_key):
    geometry = shape(json.loads(row["geometry"]))
    if not geometry.covers(Point(lon, lat)):
        raise OutsideAreaError("The clicked location is outside the selected area.")
    projected = Transformer.from_crs(4326, grid.crs, always_xy=True).transform(lon, lat)
    ix, iy = grid.cell_indices(*projected)
    cell_grid = build_cell_grid(S, ix, iy)
    cell_id = grid.cell_id(ix, iy)
    cache_row = db.get_cell_product(S.grid.version, cell_id, f"{int(year):04d}-01", cache_key)
    if not cache_row or not Path(cache_row["storage_path"]).is_file():
        raise AreaProfileError("The selected location has no cached LULC raster for this year.")
    values = np.load(cache_row["storage_path"], allow_pickle=False)
    if values.shape != (cell_grid.height, cell_grid.width) or values.dtype != np.uint8:
        raise AreaProfileError("The cached LULC raster has an invalid shape or class data type.")
    col = int((projected[0] - cell_grid.transform.c) / cell_grid.transform.a)
    r = int((projected[1] - cell_grid.transform.f) / cell_grid.transform.e)
    if not (0 <= r < values.shape[0] and 0 <= col < values.shape[1]):
        raise AreaProfileError("The selected location is outside the cached processing cell.")
    value = int(values[r, col])
    return {"year": int(year), "code": value if value != UNCLASSIFIED else None,
            "class_name": CLASS_NAMES.get(value, "Unclassified / No data"),
            "color": CLASS_COLORS.get(value)}
