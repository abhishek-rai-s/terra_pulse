"""Glue between the API and landscape_water.py for report section 7.2.

api.py needs two things (see the integration notes):
  1. before build_report(...):   landscape_water = landscape_water_for_report(...)
                                 and pass landscape_water=landscape_water to build_report
  2. a preview route:            GET /api/reports/{batch_id}/landscape-water/preview?layer=...
                                 that returns landscape_water_preview(...) like other preview PNGs
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .landscape_water import cached_landscape_water, cropped_transform, display_scale, landscape_water_rgba

log = logging.getLogger("terrapulse.report")

LAYERS = ("wet", "slope", "soil", "combined", "candidates")


def _raster(base: Path, value: Any) -> str | None:
    if isinstance(value, dict):
        value = value.get("path") or value.get("file")
    if not isinstance(value, str) or not value:
        return None
    path = Path(value)
    path = path if path.is_absolute() else base / path
    return str(path) if path.exists() else None


def landscape_water_inputs(*, analyses_dir: Path, analyses: dict, results: dict, geometry: dict,
                           soil_features: list[dict] | None, runoff: dict | None,
                           landcover: dict | None = None) -> dict | None:
    """Collect the arguments for compute_landscape_water, or None if a required layer is missing."""
    terrain = (analyses or {}).get("terrain") or {}
    terrain_result = (results or {}).get("terrain") or {}
    if not terrain.get("id") or not soil_features:
        return None
    base = Path(analyses_dir) / str(terrain["id"])
    rasters = terrain_result.get("rasters") or {}
    slope, twi = _raster(base, rasters.get("slope_degrees")), _raster(base, rasters.get("twi_class"))
    if not slope or not twi:
        return None
    return {
        "slope_degrees_path": slope,
        "twi_class_path": twi,
        "soil_features": soil_features,
        "aoi_geometry": geometry,
        "landcover": landcover,
        "runoff_features": (runoff or {}).get("features") or None,
    }


def landscape_water_for_report(*, batch_id: str, **kwargs) -> dict | None:
    """Summary for build_report(landscape_water=...). Never raises: returns None when it cannot run."""
    try:
        args = landscape_water_inputs(**kwargs)
        if args is None:
            return None
        summary = dict(cached_landscape_water(**args)["summary"])
        summary["preview_url"] = f"/api/reports/{batch_id}/landscape-water/preview"
        return summary
    except Exception as exc:  # the report must still build
        log.warning("Landscape water skipped for the report: %s", exc)
        return None


def _trim_png(png: bytes, bounds: list) -> tuple[bytes, list]:
    """Cut fully transparent margins from a Web Mercator PNG; returns the PNG and its new bounds."""
    import io
    import math
    from PIL import Image
    image = Image.open(io.BytesIO(png)).convert("RGBA")
    box = image.getchannel("A").getbbox()
    if not box:
        return png, bounds
    width, height = image.size
    (south, west), (north, east) = bounds

    def merc_y(lat: float) -> float:
        return math.log(math.tan(math.pi / 4 + math.radians(lat) / 2))

    def lat_of(y: float) -> float:
        return math.degrees(2 * math.atan(math.exp(y)) - math.pi / 2)

    top, bottom = merc_y(north), merc_y(south)
    left, upper, right, lower = box
    new_bounds = [
        [lat_of(top + (bottom - top) * lower / height), west + (east - west) * left / width],
        [lat_of(top + (bottom - top) * upper / height), west + (east - west) * right / width],
    ]
    out = io.BytesIO()
    image.crop(box).save(out, format="PNG", optimize=True)
    return out.getvalue(), new_bounds


def landscape_water_preview(layer: str, trim: bool = False, marks: bool = True, **kwargs) -> tuple[bytes, list, dict]:
    """(png bytes, bounds, legend) for one layer, warped like every other preview layer.

    trim=True removes any transparent margin for the small thumbnails in step 1.
    marks=False leaves the AOI outline and numbered spots out of the PNG; the report draws them as
    vectors on top, so they stay sharp at any zoom or print size.
    """
    from .render import to_png_mercator

    if layer not in LAYERS:
        raise ValueError(f"Unknown layer '{layer}'")
    args = landscape_water_inputs(**kwargs)
    if args is None:
        raise ValueError("Terrain rasters or soil polygons are not available for this batch.")
    result = cached_landscape_water(**args)
    # Draw at display resolution (~1600 px on the long side). A fixed small factor gave a ~200 px image
    # for small AOIs: the browser then stretched it, and the nearest-neighbour Mercator warp doubled or
    # dropped pixel rows, so the anti-aliased AOI outline came out thick and stair-stepped.
    upscale = display_scale(result)
    rgba, legend = landscape_water_rgba(result, layer, upscale=upscale, marks=marks)
    png, bounds = to_png_mercator(rgba, result["grid"]["crs"], cropped_transform(result, upscale))
    if trim:
        png, bounds = _trim_png(png, bounds)
    return png, bounds, legend


def legend_header(legend: dict) -> str:
    return json.dumps(legend, ensure_ascii=True)