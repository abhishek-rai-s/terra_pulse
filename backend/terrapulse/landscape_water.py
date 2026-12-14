"""Where water collects, and which water-harvesting structures fit (report section 7.2).

Three layers on the 15 m terrain grid are combined:
  * wetness  - TWI class (0 low, 1 moderate, 2 high, 3 very high; -1 no data)
  * slope    - slope in degrees, classed in percent (level <3 %, gentle 3-8 %, sloping >=8 %)
  * soil     - texture polygons burned onto the grid and mapped to a water-holding scale
               (percolation: fast = 'drains', moderate = 'medium', slow = 'holds'; rocky-shallow ground is flagged separately).
  Report wording: drain = surface runoff, percolate = towards groundwater, holds water = at the surface,
  holds moisture = in the soil. The internal keys keep their short names.

Outputs
  * a JSON summary for the report (areas, candidate zones, story spots, colours)
  * RGBA layers on the terrain grid for the preview endpoint ("wet", "slope", "soil",
    "combined", "candidates"); the API warps them with render.to_png_mercator like other layers.

All thresholds live in WATER_SITING so they can be tuned in one place. The candidate zones are
screening rules from watershed practice, not engineering site selection.
"""
from __future__ import annotations

import json
import math
import re
from functools import lru_cache
from typing import Any

import numpy as np

WATER_SITING: dict[str, Any] = {
    "slope_breaks_pct": (3.0, 8.0),          # level < 3 % <= gentle < 8 % <= sloping
    "moist_twi_classes": (2,),                # "high" TWI
    "wet_twi_classes": (3,),                  # "very high" TWI
    "storage": {"max_slope_pct": 3.0},        # very wet + level + slow percolation (clay holds water at the surface)
    "recharge": {"max_slope_pct": 5.0},       # moist or wet + near level + fast or moderate percolation
    "check": {"min_slope_pct": 1.0, "max_slope_pct": 15.0, "min_upstream_km2": 0.25},
    "min_combination_share_pct": 0.5,         # smaller colour combinations go to "other" in the table
    "min_spot_cells": 12,                     # a story spot needs a patch at least this big
}

# Soil texture / type names -> water-holding class. First match wins; edit to suit local surveys.
SOIL_WATER_HOLDING: list[tuple[str, str]] = [
    (r"rock|lithic|non.?soil|stony|gravel|shallow", "rocky"),
    (r"coarse|sand", "drains"),
    (r"fine|clay|black|vertisol|cotton", "holds"),
    (r"medium|loam|silt", "medium"),
]
SOIL_LEVEL = {"drains": 0.2, "medium": 0.5, "holds": 1.0}

CANDIDATE_COLORS = {"recharge": (0, 150, 205), "storage": (34, 139, 80), "check": (205, 60, 40)}
EXCLUDED_COLORS = {"water": (158, 199, 230), "built": (189, 189, 189)}
NO_DATA_COLOR = (225, 228, 226)


# Designed corner colours for (wet, slope, soil) at full strength. Every other level is blended between
# these in OKLab, so the map, the triangle and the key always agree and each mix has a clear name:
# blue + yellow = green, pink + yellow = orange, blue + pink = violet, all three = plum.
CORNERS = {
    (0, 0, 0): "#f9f7f1",  # dry, flat, fast percolation
    (1, 0, 0): "#3f9fdc",  # wet                       blue
    (0, 1, 0): "#e9609f",  # sloping                   pink
    (0, 0, 1): "#f6dc8c",  # slow percolation (clay)   yellow (light: it is the backdrop over most areas)
    (1, 0, 1): "#3a9d6c",  # wet + clay                green
    (0, 1, 1): "#ef8a45",  # sloping + clay            orange
    (1, 1, 0): "#8a63c9",  # wet + sloping             violet
    (1, 1, 1): "#7a4a82",  # all three                 plum
}


def _srgb_to_oklab(rgb: np.ndarray) -> np.ndarray:
    c = np.where(rgb <= 0.04045, rgb / 12.92, ((rgb + 0.055) / 1.055) ** 2.4)
    m1 = np.array([[0.4122214708, 0.5363325363, 0.0514459929],
                   [0.2119034982, 0.6806995451, 0.1073969566],
                   [0.0883024619, 0.2817188376, 0.6299787005]])
    lms = np.cbrt(c @ m1.T)
    m2 = np.array([[0.2104542553, 0.7936177850, -0.0040720468],
                   [1.9779984951, -2.4285922050, 0.4505937099],
                   [0.0259040371, 0.7827717662, -0.8086757660]])
    return lms @ m2.T


def _oklab_to_srgb(lab: np.ndarray) -> np.ndarray:
    m2i = np.array([[1.0, 0.3963377774, 0.2158037573],
                    [1.0, -0.1055613458, -0.0638541728],
                    [1.0, -0.0894841775, -1.2914855480]])
    lms = (lab @ m2i.T) ** 3
    m1i = np.array([[4.0767416621, -3.3077115913, 0.2309699292],
                    [-1.2684380046, 2.6097574011, -0.3413193965],
                    [-0.0041960863, -0.7034186147, 1.7076147010]])
    c = np.clip(lms @ m1i.T, 0, 1)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * c ** (1 / 2.4) - 0.055)


_CORNER_LAB = {k: _srgb_to_oklab(np.array([int(v[i:i + 2], 16) for i in (1, 3, 5)]) / 255) for k, v in CORNERS.items()}


def mix(wet: Any, slope: Any, soil: Any) -> np.ndarray:
    """Colour for 0-1 levels of wetness, slope and slow percolation (arrays or scalars) -> RGB 0-1.

    Trilinear blend of the designed CORNERS in OKLab: half levels give lighter tints of the same hue.
    """
    w, s_, k = (np.asarray(v, dtype=float)[..., None] for v in (wet, slope, soil))
    lab = 0
    for (a, b, c), corner in _CORNER_LAB.items():
        weight = (w if a else 1 - w) * (s_ if b else 1 - s_) * (k if c else 1 - k)
        lab = lab + weight * corner
    return _oklab_to_srgb(lab)


def hex_color(wet: float, slope: float, soil: float) -> str:
    r, g, b = (np.round(mix(wet, slope, soil) * 255)).astype(int).tolist()
    return f"#{r:02x}{g:02x}{b:02x}"


# Plain-language key used by the report (key -> (wet, slope, soil) levels)
PALETTE = {
    "flat_clay": (0, 0, 1), "clay_hollow": (1, 0, 1), "loam_hollow": (1, 0, 0.5),
    "clay_slope": (0, 1, 1), "loam_slope": (0, 1, 0.2), "runoff_line": (1, 1, 0.2),
    "all_three": (1, 1, 1),
    "wet_0": (0, 0, 0), "wet_1": (0.5, 0, 0), "wet_2": (1, 0, 0),
    "slope_0": (0, 0, 0), "slope_1": (0, 0.5, 0), "slope_2": (0, 1, 0),
    "soil_0": (0, 0, 0.2), "soil_1": (0, 0, 0.5), "soil_2": (0, 0, 1),
}


def soil_class(name: str) -> str | None:
    lower = str(name or "").lower()
    for pattern, cls in SOIL_WATER_HOLDING:
        if re.search(pattern, lower):
            return cls
    return None


SOIL_NAME_KEYS = ("name", "texture", "soil_texture", "TEXTURE", "class", "label", "class_name", "soil_type", "SOIL_TYPE")


def _soil_name(props: dict) -> tuple[str, str | None]:
    """Texture name and water-holding class from a soil polygon's properties (any common key)."""
    for key in (*SOIL_NAME_KEYS, *props.keys()):
        value = props.get(key)
        if isinstance(value, str) and value.strip():
            cls = soil_class(value)
            if cls:
                return value.strip(), cls
    return "", None


def _direction(dy: float, dx: float) -> str:
    """Compass phrase for an offset in grid rows (down = south) and columns (right = east)."""
    if math.hypot(dx, dy) < 0.12:
        return "near the centre of the area"
    angle = (math.degrees(math.atan2(-dy, dx)) + 360) % 360
    names = ["east", "north-east", "north", "north-west", "west", "south-west", "south", "south-east"]
    return f"in the {names[int(((angle + 22.5) % 360) // 45)]} of the area"


def _largest_patch(mask: np.ndarray, min_cells: int) -> tuple[int, int, int] | None:
    from scipy import ndimage as ndi
    labels, count = ndi.label(mask)
    if not count:
        return None
    sizes = ndi.sum(mask, labels, range(1, count + 1))
    best = int(np.argmax(sizes)) + 1
    if sizes[best - 1] < min_cells:
        return None
    rows, cols = np.nonzero(labels == best)
    i = int(np.argmin((rows - rows.mean()) ** 2 + (cols - cols.mean()) ** 2))  # a cell inside the patch
    return int(rows[i]), int(cols[i]), int(sizes[best - 1])


def compute_landscape_water(*, slope_degrees_path: str, twi_class_path: str, soil_features: list[dict],
                            aoi_geometry: dict, landcover: dict | None = None,
                            runoff_features: list[dict] | None = None) -> dict:
    """Build all layers on the slope raster grid.

    soil_features: GeoJSON features (lon/lat) with a texture name in properties["name"].
    landcover: optional, used to exclude existing water bodies and built-up land from candidate zones:
               {"water": [codes], "built": [codes], "year": int, and either
                "path": GeoTIFF, or "load": callable returning (array, transform, crs, nodata) in memory}.
    runoff_features: optional GeoJSON LineString/MultiLineString runoff corridors (lon/lat) with an
               upstream-area property in km² (upstream_area_km2 / upstream_km2 / area_km2 / catchment_km2).
    Returns {"grid": {...}, "layers": {...arrays...}, "summary": {...JSON-safe...}}.
    """
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask, rasterize
    from rasterio.warp import reproject, transform_geom
    from scipy import ndimage as ndi

    t = WATER_SITING
    with rasterio.open(slope_degrees_path) as ds:
        slope_deg = ds.read(1, masked=True).filled(np.nan).astype("float64")
        transform, crs, shape = ds.transform, ds.crs, (ds.height, ds.width)
    with rasterio.open(twi_class_path) as ds:
        twi = np.full(shape, -1, dtype="int16")
        reproject(rasterio.band(ds, 1), twi, dst_transform=transform, dst_crs=crs,
                  resampling=Resampling.nearest, dst_nodata=-1)

    def to_grid(geometry: dict) -> dict:
        return transform_geom("EPSG:4326", crs, geometry)

    aoi_grid_geometry = to_grid(aoi_geometry)
    aoi = ~geometry_mask([aoi_grid_geometry], out_shape=shape, transform=transform, all_touched=False)

    # soil -> water-holding level; -1 rocky, nan unmapped
    soil_codes = {"drains": 1, "medium": 2, "holds": 3, "rocky": 4}
    shapes, soil_names = [], {}
    for feature in soil_features or []:
        name, cls = _soil_name(feature.get("properties") or {})
        if cls and feature.get("geometry"):
            shapes.append((to_grid(feature["geometry"]), soil_codes[cls]))
            soil_names.setdefault(name, cls)
    soil_code = rasterize(shapes, out_shape=shape, transform=transform, fill=0, dtype="uint8") if shapes else np.zeros(shape, "uint8")
    soil = np.full(shape, np.nan)
    for cls, code in soil_codes.items():
        if cls in SOIL_LEVEL:
            soil[soil_code == code] = SOIL_LEVEL[cls]
    rocky = soil_code == soil_codes["rocky"]

    slope_pct = np.tan(np.radians(slope_deg)) * 100
    lo, hi = t["slope_breaks_pct"]
    slope = np.where(slope_pct < lo, 0.0, np.where(slope_pct < hi, 0.5, 1.0))
    wet = np.where(np.isin(twi, t["wet_twi_classes"]), 1.0, np.where(np.isin(twi, t["moist_twi_classes"]), 0.5, 0.0))

    terrain_ok = aoi & np.isfinite(slope_pct) & (twi >= 0)
    valid = terrain_ok & (np.isfinite(soil) | rocky)

    # exclusions from land cover
    water = np.zeros(shape, bool)
    built = np.zeros(shape, bool)
    has_landcover = False
    if landcover and (landcover.get("path") or landcover.get("load")):
        lc = np.zeros(shape, dtype="int32")
        if landcover.get("load"):
            array, src_transform, src_crs, nodata = landcover["load"]()
            if array is not None:
                reproject(np.asarray(array).astype("int32"), lc, src_transform=src_transform, src_crs=src_crs,
                          src_nodata=nodata, dst_transform=transform, dst_crs=crs,
                          resampling=Resampling.mode, dst_nodata=0)
                has_landcover = True
        else:
            with rasterio.open(landcover["path"]) as ds:
                reproject(rasterio.band(ds, 1), lc, dst_transform=transform, dst_crs=crs,
                          resampling=Resampling.mode, dst_nodata=0)
            has_landcover = True
        if has_landcover:
            water = aoi & np.isin(lc, landcover.get("water", []))
            built = aoi & np.isin(lc, landcover.get("built", []))

    # runoff corridors: all, and the main ones (large upstream area)
    corridors = np.zeros(shape, bool)
    main = np.zeros(shape, bool)
    if runoff_features:
        keys = ("upstream_area_km2", "upstream_km2", "area_km2", "catchment_km2")
        all_lines, main_lines = [], []
        for feature in runoff_features:
            geometry = feature.get("geometry")
            if not geometry or geometry.get("type") not in ("LineString", "MultiLineString"):
                continue
            g = to_grid(geometry)
            all_lines.append((g, 1))
            props = feature.get("properties") or {}
            area = next((float(props[k]) for k in keys if isinstance(props.get(k), (int, float))), None)
            if area is None or area >= t["check"]["min_upstream_km2"]:
                main_lines.append((g, 1))
        if all_lines:
            corridors = rasterize(all_lines, out_shape=shape, transform=transform, fill=0, dtype="uint8").astype(bool) & aoi
        if main_lines:
            main = rasterize(main_lines, out_shape=shape, transform=transform, fill=0, dtype="uint8").astype(bool) & aoi

    usable = valid & ~water & ~built
    soil_v = np.nan_to_num(soil, nan=-1)
    storage = usable & (wet == 1.0) & (slope_pct < t["storage"]["max_slope_pct"]) & (soil_v == SOIL_LEVEL["holds"])
    recharge = usable & (wet >= 0.5) & (slope_pct < t["recharge"]["max_slope_pct"]) & np.isin(soil_v, [SOIL_LEVEL["drains"], SOIL_LEVEL["medium"]])
    check = usable & main & (slope_pct >= t["check"]["min_slope_pct"]) & (slope_pct < t["check"]["max_slope_pct"])

    # pixel areas (projected CRS in metres expected for the terrain grid)
    cell_km2 = abs(transform.a * transform.e) / 1e6
    cell_m = math.sqrt(abs(transform.a * transform.e))
    if crs and crs.is_geographic:  # fall back to latitude-dependent cell size
        lat = transform.f + transform.e * (np.arange(shape[0]) + 0.5)
        row_km2 = (abs(transform.a) * 111.32 * np.cos(np.radians(lat))) * (abs(transform.e) * 110.57)
        area_of = lambda m: float((m.sum(axis=1) * row_km2).sum())
        cell_m = math.sqrt(float(row_km2.mean())) * 1000
    else:
        area_of = lambda m: float(m.sum() * cell_km2)
    aoi_km2 = area_of(aoi)

    def km2(mask: np.ndarray) -> float:
        return round(area_of(mask), 3)

    def share(mask: np.ndarray) -> float:
        return round(100 * area_of(mask) / aoi_km2, 1) if aoi_km2 else 0.0

    # length of check reaches: skeleton cells x cell size
    try:
        from skimage.morphology import skeletonize
        check_km = float(skeletonize(check).sum()) * cell_m / 1000
    except ImportError:  # thin lines are ~1-2 cells wide
        check_km = float(check.sum()) * cell_m / 1000 / 1.5

    # colour combinations
    combos = []
    other = 0.0
    for wv in (0.0, 0.5, 1.0):
        for sv in (0.0, 0.5, 1.0):
            for yv in (0.2, 0.5, 1.0):
                mask = valid & ~rocky & (wet == wv) & (slope == sv) & (soil_v == yv)
                if not mask.any():
                    continue
                area = km2(mask)
                if 100 * area / max(aoi_km2, 1e-9) < t["min_combination_share_pct"]:
                    other += area
                    continue
                combos.append({"wet": wv, "slope": sv, "soil": yv, "area_km2": area, "share_pct": share(mask),
                               "color": hex_color(wv, sv, yv)})
    combos.sort(key=lambda row: -row["area_km2"])

    rows_c, cols_c = np.nonzero(aoi)
    centre = (rows_c.mean(), cols_c.mean()) if rows_c.size else (shape[0] / 2, shape[1] / 2)
    span = max(np.ptp(rows_c) if rows_c.size else 1, np.ptp(cols_c) if cols_c.size else 1, 1)

    # story spots: 1 recharge-type ground, 2 storage-type hollows, 3 clay slopes (runoff source)
    spot_masks = [
        ("recharge", valid & (wet >= 0.5) & np.isin(soil_v, [0.2, 0.5])),
        ("storage", valid & (wet == 1.0) & (soil_v == 1.0) & (slope == 0.0)),
        ("runoff_source", valid & (slope >= 0.5) & (wet == 0.0)),
    ]
    spots = []
    for kind, mask in spot_masks:
        found = _largest_patch(ndi.binary_opening(mask, iterations=1), t["min_spot_cells"])
        if not found:
            continue
        row, col, cells = found
        # lon/lat of the cell centre, so the report can draw the numbered disc as a vector on its map
        from rasterio.warp import transform as warp_points
        x, y = transform * (col + 0.5, row + 0.5)
        lons, lats = warp_points(crs, "EPSG:4326", [x], [y]) if crs else ([x], [y])
        spots.append({"n": len(spots) + 1, "kind": kind, "row": row, "col": col,
                      "lon": round(float(lons[0]), 6), "lat": round(float(lats[0]), 6),
                      "patch_km2": round(cells * cell_km2, 3),
                      "where": _direction((row - centre[0]) / span, (col - centre[1]) / span)})

    def direction_of(mask: np.ndarray) -> str | None:
        r, c = np.nonzero(mask)
        return _direction((r.mean() - centre[0]) / span, (c.mean() - centre[1]) / span) if r.size else None

    summary = {
        "aoi_km2": round(aoi_km2, 3),
        "cell_m": round(cell_m, 1),
        "wetness_km2": {"dry": km2(terrain_ok & (wet == 0)), "moist": km2(terrain_ok & (wet == 0.5)), "wet": km2(terrain_ok & (wet == 1))},
        "slope_km2": {"level": km2(terrain_ok & (slope == 0)), "gentle": km2(terrain_ok & (slope == 0.5)), "sloping": km2(terrain_ok & (slope == 1))},
        "soil_km2": {cls: km2(aoi & (soil_v == lvl)) for cls, lvl in SOIL_LEVEL.items()} | {"rocky": km2(aoi & rocky)},
        "soil_classes": [{"name": n, "water_holding": c} for n, c in sorted(soil_names.items())],
        "no_data_km2": km2(aoi & ~valid),
        "excluded_km2": {"water": km2(water), "built": km2(built)},
        "combinations": combos,
        "other_combinations_km2": round(other, 3),
        "candidates": {
            "storage": {"area_km2": km2(storage), "share_pct": share(storage), "where": direction_of(storage)},
            "recharge": {"area_km2": km2(recharge), "share_pct": share(recharge), "where": direction_of(recharge)},
            "check": {"length_km": round(check_km, 1), "where": direction_of(check)},
        },
        "spots": [{k: v for k, v in s.items() if k not in ("row", "col")} for s in spots],
        "palette": {k: hex_color(*v) for k, v in PALETTE.items()},
        "candidate_colors": {k: "#%02x%02x%02x" % c for k, c in CANDIDATE_COLORS.items()},
        "thresholds": WATER_SITING,
        "has_landcover": has_landcover,
        "landcover_year": (landcover or {}).get("year") if has_landcover else None,
        "has_corridors": bool(runoff_features),
    }
    layers = {"wet": wet, "slope": slope, "soil": soil, "rocky": rocky, "valid": valid, "aoi": aoi,
              "terrain_ok": terrain_ok, "water": water, "built": built, "corridors": corridors,
              "storage": storage, "recharge": recharge, "check": check, "spots": spots}
    return {"grid": {"transform": transform, "crs": crs, "shape": shape, "aoi_geometry": aoi_grid_geometry},
            "layers": layers, "summary": summary}


def _draw_spots(rgba: np.ndarray, spots: list[dict]) -> np.ndarray:
    """Numbered navy discs with a white ring, burned in so they stay in place on any map."""
    from PIL import Image, ImageDraw, ImageFont
    height, width = rgba.shape[:2]
    radius = max(8, int(round(min(height, width) * 0.034)))
    image = Image.fromarray(rgba, "RGBA")
    draw = ImageDraw.Draw(image)
    size = int(radius * 1.3)
    font = None
    for name in ("DejaVuSans-Bold.ttf", "arialbd.ttf", "Arial Bold.ttf", "LiberationSans-Bold.ttf"):
        try:
            font = ImageFont.truetype(name, size)
            break
        except OSError:
            continue
    if font is None:
        try:
            font = ImageFont.load_default(size=size)
        except TypeError:  # Pillow < 10.1
            font = ImageFont.load_default()
    ring = max(2, radius // 5)
    for spot in spots:
        pad = radius + ring + 1  # keep the whole disc on the image, even for a spot at the AOI edge
        x = min(max(spot["col"], pad), width - pad)
        y = min(max(spot["row"], pad), height - pad)
        draw.ellipse([x - radius - ring, y - radius - ring, x + radius + ring, y + radius + ring], fill=(255, 255, 255, 255))
        draw.ellipse([x - radius, y - radius, x + radius, y + radius], fill=(23, 50, 77, 255))
        draw.text((x, y + 1), str(spot["n"]), fill=(255, 255, 255, 255), font=font, anchor="mm")
    return np.asarray(image).copy()


def aoi_window(result: dict, margin: int = 2) -> tuple[int, int, int, int]:
    """(row0, row1, col0, col1) of the AOI on the terrain grid plus a small margin.

    The terrain rasters are usually buffered beyond the AOI; cropping to this window makes every
    layer image fill its frame instead of floating in empty space.
    """
    aoi = result["layers"]["aoi"]
    rows, cols = np.nonzero(aoi)
    if rows.size == 0:
        return 0, aoi.shape[0], 0, aoi.shape[1]
    return (max(0, int(rows.min()) - margin), min(aoi.shape[0], int(rows.max()) + 1 + margin),
            max(0, int(cols.min()) - margin), min(aoi.shape[1], int(cols.max()) + 1 + margin))


def cropped_transform(result: dict, upscale: int | None = None):
    """Affine for the AOI-cropped, display-resolution image returned by landscape_water_rgba."""
    from rasterio.transform import Affine
    r0, _, c0, _ = aoi_window(result)
    return upscaled_transform(result["grid"]["transform"] * Affine.translation(c0, r0), upscale or display_scale(result))


DISPLAY_MAX_PX = 1600  # longest side of a rendered 7.2 map; the 15 m statistics are never resampled


def display_scale(result: dict) -> int:
    """Integer factor from the 15 m terrain grid to the display grid (2–8)."""
    r0, r1, c0, c1 = aoi_window(result)
    return int(min(8, max(2, round(DISPLAY_MAX_PX / max(r1 - r0, c1 - c0, 1)))))


def _smooth_labels(labels: np.ndarray, factor: int, keep_weight: tuple[int, ...] = ()) -> np.ndarray:
    """Upsample a class raster with smooth boundaries instead of square cells.

    Each class is upsampled as a soft indicator (bilinear, then a small Gaussian) and every display
    pixel takes the class with the strongest indicator. Rarer classes get a small boost so one-cell
    channels (including diagonal ones) stay continuous lines; staircase edges become smooth curves.
    No class appears where it was not mapped. Labels in keep_weight are never boosted.
    """
    from scipy import ndimage as ndi
    height, width = labels.shape
    shape = (height * factor, width * factor)
    best = np.full(shape, -1.0, dtype="float32")
    out = np.zeros(shape, dtype=labels.dtype)
    sigma = 0.35 * factor
    values, counts = np.unique(labels, return_counts=True)
    share = counts / counts.sum()
    for value, part in zip(values, share):
        weight = 1.0 if value in keep_weight else 1.0 + 0.45 * (1.0 - float(part))
        soft = ndi.zoom((labels == value).astype("float32"), factor, order=1, mode="nearest", grid_mode=True)
        soft = ndi.gaussian_filter(soft[: shape[0], : shape[1]], sigma, mode="nearest") * weight
        win = soft > best
        best[win], out[win] = soft[win], value
    return out


def _aoi_polygons_px(result: dict, factor: int, supersample: int = 1) -> list[list[list[tuple[float, float]]]]:
    """AOI polygons (each a list of rings: outer first, then holes) in display-image pixels."""
    transform = cropped_transform(result, factor)
    inverse = ~transform
    geometry = result["grid"].get("aoi_geometry") or {}
    polygons = geometry.get("coordinates", [])
    if geometry.get("type") == "Polygon":
        polygons = [polygons]
    return [[[tuple(v * supersample for v in inverse * (float(x), float(y))) for x, y, *_ in ring] for ring in polygon]
            for polygon in polygons]


def _clip_and_outline(rgba: np.ndarray, result: dict, factor: int, color: tuple[int, int, int] | None) -> np.ndarray:
    """Make pixels outside the AOI polygon transparent and draw a smooth outline on its boundary.

    color=None clips without an outline (the caller draws the outline as a vector instead).
    """
    from PIL import Image, ImageDraw
    from scipy import ndimage as ndi
    height, width = rgba.shape[:2]
    ss = 3  # supersampling for anti-aliased edges
    polygons = _aoi_polygons_px(result, factor, supersample=ss)
    if not polygons:
        return rgba
    big = (width * ss, height * ss)

    inside = Image.new("L", big, 0)
    draw = ImageDraw.Draw(inside)
    for polygon in polygons:
        draw.polygon(polygon[0], fill=255)
        for hole in polygon[1:]:
            draw.polygon(hole, fill=0)
    inside = np.asarray(inside.resize((width, height), Image.LANCZOS), dtype="float32") / 255

    # The 15 m fill stops at cell centres; extend it by up to one cell so it meets the polygon edge.
    empty = rgba[..., 3] == 0
    if empty.any() and (~empty).any():
        distance, (rows, cols) = ndi.distance_transform_edt(empty, return_indices=True)
        edge_band = ndi.distance_transform_edt(inside > 0.5) <= factor  # only along the AOI boundary
        grow = empty & (inside > 0) & (distance <= factor) & edge_band
        rgba = rgba.copy()
        rgba[grow] = rgba[rows[grow], cols[grow]]

    if color is None:
        out = rgba.astype("float32")
        out[..., 3] *= inside
        return np.clip(out, 0, 255).astype("uint8")

    line_px = max(3, round(min(height, width) * 0.0035))
    line = Image.new("L", big, 0)
    draw = ImageDraw.Draw(line)
    for polygon in polygons:
        for ring in polygon:
            draw.line(list(ring) + [ring[0]], fill=255, width=line_px * ss, joint="curve")
    line = np.asarray(line.resize((width, height), Image.LANCZOS), dtype="float32") / 255

    out = rgba.astype("float32")
    out[..., 3] *= inside
    a = line[..., None]
    out[..., :3] = out[..., :3] * (1 - a) + np.array(color, dtype="float32") * a
    out[..., 3] = np.maximum(out[..., 3], line * 255)
    return np.clip(out, 0, 255).astype("uint8")


def landscape_water_rgba(result: dict, layer: str, *, upscale: int | None = None,
                         marks: bool = True) -> tuple[np.ndarray, dict]:
    """RGBA uint8 map cropped to the AOI and drawn at display resolution, plus a legend.

    upscale: display factor over the 15 m grid (default display_scale(result)).
    marks=False leaves out the AOI outline and the numbered spots, for a viewer that draws them as
    vectors (burned-in marks go through the nearest-neighbour Mercator warp and come out jagged).
    Georeference it with cropped_transform(result, upscale).
    """
    L = result["layers"]
    aoi, valid = L["aoi"], L["valid"]
    soil = np.nan_to_num(L["soil"], nan=0.0)
    zero = np.zeros_like(L["wet"])
    rgb = np.ones(aoi.shape + (3,))
    alpha = np.zeros(aoi.shape)
    legend: dict = {"type": "classes", "title": "", "items": []}
    nodata = np.array(NO_DATA_COLOR) / 255

    if layer in ("wet", "slope", "soil"):
        levels = {"wet": (L["wet"], zero, zero), "slope": (zero, L["slope"], zero), "soil": (zero, zero, soil)}[layer]
        rgb = mix(*levels)
        rgb[aoi & ~valid] = nodata
        rgb[aoi & ~valid & L["water"]] = np.array(EXCLUDED_COLORS["water"]) / 255  # open water, if land cover is known
        alpha[aoi] = 1.0
    elif layer == "combined":
        rgb = mix(L["wet"], L["slope"], soil)
        rgb[L["rocky"]] = np.array([150, 150, 150]) / 255
        alpha[valid] = 1.0
        legend["title"] = "Wetness × slope × soil water-holding"
    elif layer == "candidates":
        rgb[:] = np.array([240, 240, 233]) / 255
        rgb[L["corridors"]] = np.array([150, 165, 185]) / 255
        rgb[L["water"]] = np.array(EXCLUDED_COLORS["water"]) / 255
        rgb[L["built"]] = np.array(EXCLUDED_COLORS["built"]) / 255
        for key in ("recharge", "storage", "check"):
            rgb[L[key]] = np.array(CANDIDATE_COLORS[key]) / 255
        alpha[valid | L["water"]] = 1.0
        legend["title"] = "Candidate zones for water-harvesting structures"
    else:
        raise ValueError(f"Unknown landscape-water layer '{layer}'")

    rgba = np.dstack([np.clip(rgb, 0, 1) * 255, alpha * 255]).astype("uint8")
    r0, r1, c0, c1 = aoi_window(result)
    rgba = rgba[r0:r1, c0:c1]
    factor = upscale or display_scale(result)

    # colour classes -> smooth upsampling -> colours (transparent pixels are one class like any other)
    rgba[rgba[..., 3] == 0] = 0
    packed = rgba.astype("uint32")
    packed = (packed[..., 0] << 24) | (packed[..., 1] << 16) | (packed[..., 2] << 8) | packed[..., 3]
    colors, labels = np.unique(packed, return_inverse=True)
    transparent = tuple(int(i) for i in np.nonzero((colors & 255) == 0)[0])
    fine = _smooth_labels(labels.reshape(packed.shape).astype("int32"), factor, keep_weight=transparent)
    fine = colors[fine]
    rgba = np.dstack([(fine >> 24) & 255, (fine >> 16) & 255, (fine >> 8) & 255, fine & 255]).astype("uint8")

    # Clip to the AOI polygon itself and draw its outline as a vector line (anti-aliased), so the
    # boundary is exact and smooth rather than following the 15 m cells.
    outline_color = (40, 50, 60) if layer in ("wet", "slope", "soil") else (255, 219, 69)
    rgba = _clip_and_outline(rgba, result, factor, outline_color if marks else None)

    spots = [{**s, "row": (s["row"] - r0) * factor + factor // 2, "col": (s["col"] - c0) * factor + factor // 2}
             for s in L["spots"]]
    if marks and layer in ("combined", "candidates") and spots:
        rgba = _draw_spots(rgba, spots)
    return rgba, legend


def upscaled_transform(transform, upscale: int = 3):
    """Affine for a grid upscaled by an integer factor (to pass with the RGBA to to_png_mercator)."""
    from rasterio.transform import Affine
    return transform * Affine.scale(1 / upscale, 1 / upscale)


_LOADERS: dict[str, object] = {}


@lru_cache(maxsize=2)   # each entry holds ~13 full-grid layers (10-100 MB); keep only the latest reports
def _cached(key: str) -> dict:
    args = json.loads(key)
    landcover = args.get("landcover")
    if landcover and landcover.get("load_key"):
        landcover["load"] = _LOADERS.pop(landcover.pop("load_key"), None)
        if landcover["load"] is None:
            args["landcover"] = None
    return compute_landscape_water(**args)


def cached_landscape_water(**kwargs) -> dict:
    """compute_landscape_water with a small in-process cache.

    Inputs must be JSON-serialisable, except landcover["load"] (an in-memory loader), which is only
    called on a cache miss; landcover["key"] must then identify the land-cover data (e.g. id, year, hash).
    """
    landcover = kwargs.get("landcover")
    if landcover and callable(landcover.get("load")):
        landcover = {k: v for k, v in landcover.items() if k != "load"}
        landcover["load_key"] = str(landcover.get("key"))
        _LOADERS[landcover["load_key"]] = kwargs["landcover"]["load"]
        kwargs = {**kwargs, "landcover": landcover}
    try:
        return _cached(json.dumps(kwargs, sort_keys=True, default=str))
    finally:
        if landcover:
            _LOADERS.pop(landcover.get("load_key"), None)