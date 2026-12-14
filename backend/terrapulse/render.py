"""Colour ramps, legends and map-image rendering."""
from __future__ import annotations
import io
import math
import numpy as np
import rasterio
from PIL import Image
from pyproj import Transformer
from rasterio.transform import Affine, array_bounds
from rasterio.features import geometry_mask
from rasterio.warp import reproject, Resampling, calculate_default_transform, transform_geom

RAMP_NDVI = [(-.1, (166, 134, 96)), (.1, (214, 200, 160)), (.3, (200, 214, 120)), (.5, (110, 170, 80)), (.7, (40, 120, 60)), (.9, (10, 70, 40))]
RAMP_INT = [(0, (236, 232, 218)), (3, (190, 210, 140)), (6, (110, 170, 80)), (9, (40, 120, 60)), (12, (10, 70, 40))]
CLASS_COL = {0: (217, 201, 157, 255), 1: (75, 150, 94, 255)}
ANNUAL_CATEGORY_ITEMS = [
    {"value": 0, "label": "No season", "key": "no_season_km2", "color": "#d9c99d"},
    {"value": 1, "label": "Single season", "key": "single_season_km2", "color": "#c7dfa3"},
    {"value": 2, "label": "Double seasons", "key": "double_seasons_km2", "color": "#8fbd68"},
    {"value": 3, "label": "Triple seasons", "key": "triple_seasons_km2", "color": "#4b965e"},
    {"value": 4, "label": "All year", "key": "all_year_km2", "color": "#185c3a"},
]
hexc = lambda c: "#%02x%02x%02x" % c

def ramp(v, stops):
    xs = [s[0] for s in stops]; out = np.zeros(v.shape + (4,), np.uint8); out[..., 3] = 255
    for c in range(3): out[..., c] = np.interp(v, xs, [s[1][c] for s in stops])
    return out


def elevation_histogram_colors(histogram, legend):
    if not isinstance(histogram, list):
        return []
    centers = [item.get("center") if isinstance(item, dict) else None for item in histogram]
    values = [float(value) if isinstance(value, (int, float)) and math.isfinite(value) else math.nan
              for value in centers]
    lower, upper = legend["min"], legend["max"]
    if upper <= lower:
        upper = lower + 1.0
    stops = [(position, tuple(int(color[i:i + 2], 16) for i in (1, 3, 5)))
             for position, color in legend["stops"]]
    normalized = np.clip((np.nan_to_num(np.asarray(values), nan=lower) - lower) / (upper - lower), 0, 1)
    colors = ramp(normalized, stops)
    return [hexc(tuple(color[:3])) if math.isfinite(value) else None for value, color in zip(values, colors)]


def class_layer(cls, title):
    rgba = np.zeros(cls.shape + (4,), np.uint8)
    for k, c in CLASS_COL.items(): rgba[cls == k] = c
    return rgba, {"title": title, "type": "classes", "items": [{"label": "Vegetation", "color": hexc(CLASS_COL[1][:3])}, {"label": "Non-vegetation", "color": hexc(CLASS_COL[0][:3])}, {"label": "No valid data", "color": None}]}


def annual_category_layer(categories, title):
    rgba = np.zeros(categories.shape + (4,), np.uint8)
    items = []
    for item in ANNUAL_CATEGORY_ITEMS:
        color = tuple(int(item["color"][i:i + 2], 16) for i in (1, 3, 5))
        rgba[categories == item["value"]] = (*color, 255)
        items.append({"label": item["label"], "color": item["color"]})
    return rgba, {"title": title, "type": "classes", "items": items + [{"label": "No data", "color": None}]}


def to_png_mercator(rgba, crs, transform: Affine, max_side=1600):
    """Warp to EPSG:3857 so a Leaflet ImageOverlay aligns exactly -> (png bytes, [[south, west], [north, east]])."""
    H, W = rgba.shape[:2]
    dst_t, dw, dh = calculate_default_transform(crs, "EPSG:3857", W, H, *array_bounds(H, W, transform))
    s = max(dw, dh) / max_side
    if s > 1: dw, dh = int(dw / s), int(dh / s); dst_t = dst_t * Affine.scale(s, s)
    out = np.zeros((dh, dw, 4), np.uint8)
    for b in range(4): reproject(rgba[..., b], out[..., b], src_transform=transform, src_crs=crs, dst_transform=dst_t, dst_crs="EPSG:3857", resampling=Resampling.nearest)
    bx = array_bounds(dh, dw, dst_t); t = Transformer.from_crs(3857, 4326, always_xy=True)
    w, s_ = t.transform(bx[0], bx[1]); e, n = t.transform(bx[2], bx[3])
    buf = io.BytesIO(); Image.fromarray(out, "RGBA").save(buf, "PNG", optimize=True)
    return buf.getvalue(), [[s_, w], [n, e]]


TERRAIN_RASTER_LAYERS = {
    "elevation_m": {"label": "Elevation", "unit": "m", "colors": ["#355c3a", "#b8c878", "#d9c99d", "#8c6747"]},
    "slope_degrees": {"label": "Slope", "unit": "degrees", "colors": ["#ffffcc", "#fd8d3c", "#bd0026"]},
    "contributing_area_km2": {"label": "Contributing area", "unit": "km²", "colors": ["#f7fbff", "#6baed6", "#08306b"], "log": True},
    "twi": {"label": "Potential Water Accumulation", "unit": "TWI", "colors": ["#f7fbff", "#6baed6", "#08306b"]},
    "twi_class": {"label": "Wetness class", "classes": [
        ("Low", "#f7fbff"), ("Moderate", "#6baed6"),
        ("High", "#2171b5"), ("Very high", "#08306b"),
    ]},
    "hillshade": {"label": "Hillshade"},
}


def terrain_layer_catalog():
    return {
        "layers": [
            {"id": layer, **{key: value for key, value in metadata.items() if key != "colors" and key != "log"}}
            for layer, metadata in TERRAIN_RASTER_LAYERS.items()
        ],
        "contours": True,
    }


def terrain_layer_preview(path, layer, geometry):
    """Render a persisted terrain raster, masking and cropping it to the AOI."""
    metadata = TERRAIN_RASTER_LAYERS.get(layer)
    if metadata is None:
        raise ValueError(f"Unknown terrain layer '{layer}'")
    with rasterio.open(path) as dataset:
        values = dataset.read(1)
        valid = dataset.read_masks(1) > 0
        if np.issubdtype(values.dtype, np.floating):
            valid &= np.isfinite(values)
        elif dataset.nodata is not None:
            valid &= values != dataset.nodata
        if layer == "hillshade":
            from .terrain_processing import hillshade
            transform = dataset.transform
            if (not dataset.crs or not dataset.crs.is_projected or transform.a <= 0 or transform.e >= 0
                    or not np.isclose(transform.b, 0) or not np.isclose(transform.d, 0)
                    or not np.isclose(transform.a, -transform.e)):
                raise ValueError("Hillshade requires a north-up projected grid with square pixels")
            values = hillshade(values, valid, abs(dataset.transform.a))
            valid &= np.isfinite(values)
        aoi_geometry = transform_geom("EPSG:4326", dataset.crs, geometry)
        aoi_mask = geometry_mask(
            [aoi_geometry], values.shape, dataset.transform, invert=True
        )
        valid &= aoi_mask
        if not valid.any():
            raise ValueError(f"Terrain layer '{layer}' contains no valid AOI pixels")
        rows, cols = np.nonzero(aoi_mask)
        row_start, row_end = int(rows.min()), int(rows.max()) + 1
        col_start, col_end = int(cols.min()), int(cols.max()) + 1
        crop = np.s_[row_start:row_end, col_start:col_end]
        values = values[crop]
        valid = valid[crop]
        transform = dataset.transform * Affine.translation(col_start, row_start)

        if layer == "hillshade":
            shade = np.clip(np.nan_to_num(values) * 255, 0, 255).astype(np.uint8)
            rgba = np.stack((shade, shade, shade, np.where(valid, 255, 0).astype(np.uint8)), axis=-1)
            legend = None
        elif layer == "twi_class":
            rgba = np.zeros(values.shape + (4,), dtype=np.uint8)
            items = []
            for code, (label, color) in enumerate(metadata["classes"]):
                rgb = tuple(int(color[index:index + 2], 16) for index in (1, 3, 5))
                rgba[valid & (values == code)] = (*rgb, 255)
                items.append({"label": label, "color": color})
            legend = {"title": metadata["label"], "type": "classes", "items": items + [{"label": "No data", "color": None}]}
        else:
            display = np.log10(np.maximum(values, 0) + 1e-4) if metadata.get("log") else values
            lower, upper = np.percentile(display[valid], [2, 98])
            if not np.isfinite(lower) or not np.isfinite(upper):
                raise ValueError(f"Terrain layer '{layer}' has invalid values")
            if upper <= lower:
                upper = lower + 1.0
            if layer == "elevation_m":
                display = display.astype(np.float64)
            normalized = np.clip((display - lower) / (upper - lower), 0, 1)
            if layer == "elevation_m":
                normalized = np.where(valid, normalized, 0)
            stops = [(index / (len(metadata["colors"]) - 1), color) for index, color in enumerate(metadata["colors"])]
            rgba = ramp(normalized, [(position, tuple(int(color[i:i + 2], 16) for i in (1, 3, 5))) for position, color in stops])
            rgba[~valid] = 0
            source_values = values[valid]
            legend = {
                "title": metadata["label"],
                "type": "ramp",
                "min": float(np.percentile(source_values, 2)),
                "max": float(np.percentile(source_values, 98)),
                "unit": metadata["unit"],
                "stops": [[position, color] for position, color in stops],
            }
            if metadata.get("log"):
                legend["note"] = "Colour uses a logarithmic stretch."
        rgba[~valid] = 0
        return (*to_png_mercator(rgba, dataset.crs, transform), legend)
