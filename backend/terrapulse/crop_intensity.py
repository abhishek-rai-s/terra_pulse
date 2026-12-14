"""Crop intensity: annual vegetation persistence (0-4 vegetated seasons) kept only on cropland.

For every vegetation year Y the land-cover map of the same year is used as the crop mask; years after
the last land-cover map reuse the latest map (e.g. 2026 vegetation uses the 2025 mask). Only the
land-cover class named "Crops" counts as cropland: flooded vegetation, trees, rangeland and the other
classes are excluded.

Both rasters are on the shared TerraPulse processing grid (10 m). Land cover is placed on that grid by
sampling the source class at each grid-cell centre (nearest neighbour, see area_profile._assemble_year),
so class values are never interpolated.

Cell values of a crop-intensity raster:
    0-4           number of seasons classified as vegetated (cropland cells only)
    NOT_CROPLAND  not mapped as Crops in the mask year: not drawn on the map and not charted
    CLASS_NODATA  cropland with no known season (counts as "No data", like the vegetation chart),
                  and every cell outside the area of interest
"""
from __future__ import annotations

from typing import Callable, Iterable, Mapping

import numpy as np

from .core import CLASS_NODATA
from .render import ANNUAL_CATEGORY_ITEMS

CROP_INTENSITY_VERSION = "crop-intensity-v1"
NOT_CROPLAND = 254
CROPS_CLASS_NAME = "crops"
NO_DATA_KEY = "no_data_km2"
CLASS_KEYS = [item["key"] for item in ANNUAL_CATEGORY_ITEMS]
# Relative difference between charted cropland and the land-cover Crops area that is logged.
AREA_CHECK_TOLERANCE = 0.01


def crops_class_code(classes: Iterable[Mapping] | Mapping[int, str] | None = None) -> int:
    """The land-cover code of the Crops class, read from a class list/lookup (never hard-coded)."""
    if classes is None:
        from .area_profile import CLASS_NAMES
        classes = CLASS_NAMES
    if isinstance(classes, Mapping):
        pairs = [(code, name) for code, name in classes.items()]
    else:
        pairs = [(item.get("code"), item.get("name")) for item in classes]
    for code, name in pairs:
        if str(name or "").strip().casefold() == CROPS_CLASS_NAME and code is not None:
            return int(code)
    raise ValueError("The land-cover classes have no 'Crops' class.")


def mask_year_for(year: int, lulc_years: Iterable[int]) -> int | None:
    """The land-cover year used as the crop mask for vegetation year `year`: the latest map not after it."""
    eligible = [int(y) for y in lulc_years if int(y) <= int(year)]
    return max(eligible) if eligible else None


def crop_intensity_array(vegetation: np.ndarray, land_cover: np.ndarray, crops_code: int,
                         mask: np.ndarray | None = None) -> np.ndarray:
    """Vegetation persistence where land cover is Crops, NOT_CROPLAND elsewhere, CLASS_NODATA outside `mask`."""
    if vegetation.shape != land_cover.shape:
        raise ValueError(f"Vegetation {vegetation.shape} and land-cover {land_cover.shape} grids differ.")
    crops = land_cover == crops_code
    out = np.where(crops, vegetation, NOT_CROPLAND).astype(np.uint8)
    if mask is not None:
        out[~mask] = CLASS_NODATA
    return out


def _area(selected: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> float:
    """Ground area in km² of the selected cells (same row-area weighting as the vegetation statistics)."""
    return float((selected & mask).sum(axis=1, dtype=np.float64) @ row_area)


def class_areas(categories: np.ndarray, mask: np.ndarray, row_area: np.ndarray) -> dict[str, float]:
    """km² per persistence class (0-4) plus no data; NOT_CROPLAND cells are not counted."""
    areas = {item["key"]: round(_area(categories == item["value"], mask, row_area), 4)
             for item in ANNUAL_CATEGORY_ITEMS}
    areas[NO_DATA_KEY] = round(_area(categories == CLASS_NODATA, mask, row_area), 4)
    return areas


def _share(part: float | None, whole: float | None) -> float | None:
    return round(100 * part / whole, 2) if part is not None and whole else None


def crop_statistics(areas: Mapping[str, float]) -> dict:
    """Cropland totals and the cropping-intensity index from the class areas of one crop raster."""
    by_value = {item["value"]: float(areas.get(item["key"]) or 0) for item in ANNUAL_CATEGORY_ITEMS}
    cropland = sum(by_value.values()) + float(areas.get(NO_DATA_KEY) or 0)
    cropped = sum(area for value, area in by_value.items() if value >= 1)
    multi = sum(area for value, area in by_value.items() if value >= 2)
    fallow = by_value.get(0, 0.0)
    gross = sum(value * area for value, area in by_value.items())
    return {
        "cropland_km2": round(cropland, 4),
        "cropped_km2": round(cropped, 4),
        "multi_season_km2": round(multi, 4),
        "multi_season_pct": _share(multi, cropland),
        "fallow_km2": round(fallow, 4),
        "fallow_pct": _share(fallow, cropland),
        "no_data_pct": _share(float(areas.get(NO_DATA_KEY) or 0), cropland),
        # gross / net vegetated cropland: 100 (all single season) to 400 (all year)
        "cropping_intensity_pct": round(100 * gross / cropped, 1) if cropped else None,
    }


def _vegetation_statistics(areas: Mapping[str, float], aoi_km2: float) -> dict:
    multi = sum(float(areas.get(item["key"]) or 0) for item in ANNUAL_CATEGORY_ITEMS if item["value"] >= 2)
    return {"multi_season_km2": round(multi, 4), "multi_season_pct": _share(multi, aoi_km2)}


def compute_crop_intensity(vegetation_by_year: Mapping[int, np.ndarray | None],
                           land_cover_by_year: Mapping[int, np.ndarray],
                           crops_code: int, mask: np.ndarray, row_area: np.ndarray, *,
                           lulc_crops_km2: Mapping[int, float] | None = None,
                           write_raster: Callable[[int, int, np.ndarray], None] | None = None,
                           log: Callable[[str], None] = lambda message: None) -> dict:
    """Per-year crop-intensity statistics for every vegetation year.

    `vegetation_by_year` maps each charted year to its 0-4/CLASS_NODATA persistence array (None for a
    year without a raster, which becomes a gap). `land_cover_by_year` maps land-cover years to class
    arrays on the same grid. `write_raster(year, mask_year, array)` is called for every crop raster.
    """
    mask = mask.astype(bool)
    aoi_km2 = _area(np.ones(mask.shape, bool), mask, row_area)
    lulc_years = sorted(int(y) for y in land_cover_by_year)
    annual = []
    for year in sorted(int(y) for y in vegetation_by_year):
        vegetation = vegetation_by_year[year]
        mask_year = mask_year_for(year, lulc_years)
        row: dict = {"year": year, "mask_year": mask_year, "mask_fallback": mask_year is not None and mask_year != year}
        if vegetation is None or mask_year is None:
            row.update({key: None for key in (*CLASS_KEYS, NO_DATA_KEY)})
            row["status_reason"] = ("No vegetation raster for this year." if vegetation is None
                                    else "No land-cover map on or before this year.")
            annual.append(row)
            continue
        crop = crop_intensity_array(vegetation, land_cover_by_year[mask_year], crops_code, mask)
        if write_raster is not None:
            write_raster(year, mask_year, crop)
        areas = class_areas(crop, mask, row_area)
        veg_areas = class_areas(np.where(mask, vegetation, CLASS_NODATA), mask, row_area)
        row.update(areas)
        row.update(crop_statistics(areas))
        row["vegetation"] = {**veg_areas, **_vegetation_statistics(veg_areas, aoi_km2)}
        reference = (lulc_crops_km2 or {}).get(mask_year)
        if reference:
            difference = row["cropland_km2"] - float(reference)
            row["lulc_crops_km2"] = round(float(reference), 4)
            if abs(difference) > AREA_CHECK_TOLERANCE * float(reference):
                log(f"Crop intensity {year}: cropland {row['cropland_km2']:.2f} km² differs from the "
                    f"{mask_year} land-cover Crops area {float(reference):.2f} km² by more than 1%.")
        annual.append(row)

    charted = [row for row in annual if row.get("cropland_km2") is not None]
    own_mask = [row for row in charted if not row["mask_fallback"]]
    summary: dict = {"crops_class": int(crops_code), "aoi_km2": round(aoi_km2, 4),
                     "has_cropland": any(row["cropland_km2"] > 0 for row in charted),
                     "fallback_years": [row["year"] for row in charted if row["mask_fallback"]],
                     "land_cover_years": lulc_years}
    if charted:
        latest = charted[-1]
        summary.update({
            "map_year": latest["year"], "map_mask_year": latest["mask_year"],
            "map_mask_fallback": latest["mask_fallback"],
            **{key: latest[key] for key in ("cropland_km2", "cropped_km2", "multi_season_km2", "multi_season_pct",
                                            "fallow_km2", "fallow_pct", "cropping_intensity_pct")},
            "vegetation_multi_season_km2": latest["vegetation"]["multi_season_km2"],
            "vegetation_multi_season_pct": latest["vegetation"]["multi_season_pct"],
            # share of all multi-season vegetation that lies on cropland
            "multi_season_on_cropland_pct": _share(latest["multi_season_km2"],
                                                   latest["vegetation"]["multi_season_km2"]),
        })
    if len(own_mask) >= 2:
        first, last = own_mask[0], own_mask[-1]
        summary["change"] = {
            "start_year": first["year"], "end_year": last["year"],
            "cropland_km2": round(last["cropland_km2"] - first["cropland_km2"], 4),
            "multi_season_km2": round(last["multi_season_km2"] - first["multi_season_km2"], 4),
        }
    return {"version": CROP_INTENSITY_VERSION, "not_cropland_value": NOT_CROPLAND,
            "no_data_value": CLASS_NODATA, "annual": annual, "summary": summary}


def crop_intensity_layer(categories: np.ndarray, title: str = "Crop Intensity"):
    """RGBA + legend: vegetation-intensity colours; NOT_CROPLAND and no data stay transparent."""
    from .render import annual_category_layer
    rgba, legend = annual_category_layer(categories, title)
    legend["items"].append({"label": "Not cropland (crop map only): basemap shown", "color": None,
                            "lineStyle": "hollow"})
    return rgba, legend
