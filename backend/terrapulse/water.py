"""Dynamic World monthly source metrics and in-memory water products."""
from __future__ import annotations

import numpy as np

WATER_COLLECTION = "GOOGLE/DYNAMICWORLD/V1"
SOURCE_PROCESSING_VERSION = "dynamic_world_monthly_metrics_v1"
PROBABILITY_NODATA = -9999.0
COUNT_NODATA = 65535
CLASS_WATER, CLASS_NONWATER, CLASS_NODATA = 1, 0, 255
WATER_VARS = {
    "water_probability": ("float32", PROBABILITY_NODATA),
    "water_frequency": ("uint16", COUNT_NODATA),
    "valid_count": ("uint16", COUNT_NODATA),
}
SEASON_MONTHS = {"WN": (1, 2), "SM": (3, 4, 5), "MO": (6, 7, 8, 9), "PM": (10, 11, 12)}
WATER_COLORS = {
    0: (224, 242, 254, 255),
    1: (186, 230, 253, 255),
    2: (125, 211, 252, 255),
    3: (2, 132, 199, 255),
    4: (7, 89, 133, 255),
}


def water_thresholds(settings):
    config = getattr(settings, "water", None)
    return {
        "probability": float(getattr(config, "prob_threshold", 0.40)),
        "frequency": float(getattr(config, "freq_threshold", 0.50)),
        "min_monthly_observations": int(getattr(config, "min_monthly_observations", 2)),
        "min_seasonal_valid_months": int(getattr(config, "min_seasonal_valid_months", 1)),
        "min_annual_valid_seasons": int(getattr(config, "min_annual_valid_seasons", 3)),
    }


def _valid_counts(values):
    array = np.asarray(values)
    return (array != COUNT_NODATA) & (array > 0)


def classify_monthly(probability, frequency, valid_count, thresholds):
    """Return 1 water, 0 non-water, or 255 when monthly coverage is insufficient."""
    probability = np.asarray(probability, dtype=np.float32)
    frequency = np.asarray(frequency)
    valid_count = np.asarray(valid_count)
    if probability.shape != frequency.shape or probability.shape != valid_count.shape:
        raise ValueError("monthly water metrics must have matching shapes")
    observed = _valid_counts(valid_count) & (probability != PROBABILITY_NODATA) & (frequency != COUNT_NODATA)
    enough_observations = observed & (valid_count >= thresholds["min_monthly_observations"])
    result = np.full(probability.shape, CLASS_NODATA, dtype=np.uint8)
    result[enough_observations] = CLASS_NONWATER
    ratio = np.zeros(probability.shape, dtype=np.float32)
    np.divide(frequency, valid_count, out=ratio, where=enough_observations)
    water = (enough_observations
             & (probability >= thresholds["probability"])
             & (ratio >= thresholds["frequency"]))
    result[water] = CLASS_WATER
    return result


def classify_seasonal(probability, frequency, valid_count, valid_month_count, thresholds):
    probability = np.asarray(probability, dtype=np.float32)
    frequency = np.asarray(frequency, dtype=np.uint32)
    valid_count = np.asarray(valid_count, dtype=np.uint32)
    valid_month_count = np.asarray(valid_month_count)
    if not (probability.shape == frequency.shape == valid_count.shape == valid_month_count.shape):
        raise ValueError("seasonal water metrics must have matching shapes")
    valid = ((valid_month_count >= thresholds["min_seasonal_valid_months"])
             & (probability != PROBABILITY_NODATA) & (valid_count > 0))
    result = np.full(probability.shape, CLASS_NODATA, dtype=np.uint8)
    result[valid] = CLASS_NONWATER
    ratio = np.zeros(probability.shape, dtype=np.float64)
    np.divide(frequency, valid_count, out=ratio, where=valid)
    result[valid & (probability >= thresholds["probability"])
           & (ratio >= thresholds["frequency"])] = CLASS_WATER
    return result


def aggregate_season(monthly_metrics, thresholds):
    """Aggregate monthly source arrays equally by month; missing months remain missing."""
    if not monthly_metrics:
        raise ValueError("a season requires at least one calendar month")
    shape = np.asarray(monthly_metrics[0]["valid_count"]).shape
    probability_sum = np.zeros(shape, dtype=np.float64)
    frequency_sum = np.zeros(shape, dtype=np.uint32)
    count_sum = np.zeros(shape, dtype=np.uint32)
    valid_month_count = np.zeros(shape, dtype=np.uint8)
    for metrics in monthly_metrics:
        probability = np.asarray(metrics["water_probability"], dtype=np.float32)
        frequency = np.asarray(metrics["water_frequency"])
        count = np.asarray(metrics["valid_count"])
        if probability.shape != shape or frequency.shape != shape or count.shape != shape:
            raise ValueError("monthly water metrics must have matching shapes")
        valid = (_valid_counts(count) & (probability != PROBABILITY_NODATA)
                 & (frequency != COUNT_NODATA))
        probability_sum += np.where(valid, probability, 0)
        frequency_sum += np.where(valid, frequency, 0).astype(np.uint32)
        count_sum += np.where(valid, count, 0).astype(np.uint32)
        valid_month_count += valid

    probability = np.full(shape, PROBABILITY_NODATA, dtype=np.float32)
    frequency = np.zeros(shape, dtype=np.uint32)
    valid_count = np.zeros(shape, dtype=np.uint32)
    observed = valid_month_count > 0
    probability[observed] = (probability_sum[observed] / valid_month_count[observed]).astype(np.float32)
    frequency[observed] = frequency_sum[observed]
    valid_count[observed] = count_sum[observed]
    classified = classify_seasonal(probability, frequency, valid_count, valid_month_count, thresholds)
    return {
        "water_probability": probability,
        "water_frequency": frequency,
        "valid_count": valid_count,
        "valid_month_count": valid_month_count,
        "water_class": classified,
    }


def annual_intensity(season_classes, min_valid_seasons=3):
    """Count water-classified seasons only when enough seasons have valid coverage."""
    if len(season_classes) != 4:
        raise ValueError("annual water intensity requires exactly four seasonal classifications")
    shape = np.asarray(season_classes[0]).shape
    valid_seasons = np.zeros(shape, dtype=np.uint8)
    water_seasons = np.zeros(shape, dtype=np.uint8)
    for classes in season_classes:
        classes = np.asarray(classes)
        if classes.shape != shape:
            raise ValueError("seasonal water classifications must have matching shapes")
        valid = classes != CLASS_NODATA
        valid_seasons += valid
        water_seasons += classes == CLASS_WATER
    result = np.full(shape, CLASS_NODATA, dtype=np.uint8)
    enough = valid_seasons >= min_valid_seasons
    result[enough] = water_seasons[enough]
    return result, valid_seasons


def weighted_area_km2(pixels, mask, row_area):
    selected = np.asarray(pixels, dtype=bool) & np.asarray(mask, dtype=bool)
    return float(selected.sum(axis=1, dtype=np.float64) @ np.asarray(row_area, dtype=np.float64))


def area_summary(classification, mask, row_area):
    classification = np.asarray(classification)
    mask = np.asarray(mask, dtype=bool)
    valid = mask & (classification != CLASS_NODATA)
    water = valid & (classification == CLASS_WATER)
    water_area = weighted_area_km2(water, mask, row_area)
    valid_area = weighted_area_km2(valid, mask, row_area)
    return {
        "water_km2": round(water_area, 4),
        "water_pct": round(100 * water_area / valid_area, 2) if valid_area else None,
        "valid_pixels": int(valid.sum()),
        "nodata_pixels": int((mask & ~valid).sum()),
        "valid_area_km2": round(valid_area, 4),
    }


def intensity_distribution(intensity, mask, row_area):
    intensity = np.asarray(intensity)
    return {
        f"intensity_{level}_km2": round(
            weighted_area_km2(intensity == level, mask, row_area), 4
        )
        for level in range(5)
    } | {
        "no_data_km2": round(weighted_area_km2(intensity == CLASS_NODATA, mask, row_area), 4)
    }


def water_layer_image(settings, store, ctx, layer, statuses):
    """Render a derived water layer without persisting any classified product."""
    from .render import to_png_mercator
    thresholds = water_thresholds(settings)
    kind, _, period = layer.partition(":")
    shape = ctx.mask.shape

    def monthly(label):
        if statuses.get(label) not in ("valid", "partial", "all_invalid"):
            raise ValueError(f"No data for {label}")
        return store.read_all(label, ctx.window)

    def seasonal(year, season):
        months = [f"{year}-{month:02d}" for month in SEASON_MONTHS[season]]
        arrays = [monthly(label) for label in months if statuses.get(label) in ("valid", "partial", "all_invalid")]
        return aggregate_season(arrays, thresholds)

    if kind in ("class", "probability", "frequency", "valid_count"):
        metrics = monthly(period)
        if kind == "class":
            values = classify_monthly(
                metrics["water_probability"], metrics["water_frequency"],
                metrics["valid_count"], thresholds,
            )
            rgba, legend = water_class_layer(values, f"Monthly water classification · {period}")
        elif kind == "probability":
            rgba, legend = water_probability_layer(metrics["water_probability"], f"Water probability · {period}")
        elif kind == "frequency":
            values = metrics["water_frequency"].astype(np.float32)
            values[metrics["water_frequency"] == COUNT_NODATA] = np.nan
            rgba, legend = water_frequency_layer(values, f"Water-labelled observations · {period}")
        else:
            values = metrics["valid_count"].astype(np.float32)
            values[metrics["valid_count"] == COUNT_NODATA] = np.nan
            rgba, legend = water_frequency_layer(values, f"Valid observations · {period}", unit="observations")
    elif kind in ("season", "season_probability", "season_frequency", "season_valid_count"):
        year, season = period.split("-", 1)
        if season not in SEASON_MONTHS:
            raise ValueError(f"Unknown season '{season}'")
        result = seasonal(year, season)
        if kind == "season":
            rgba, legend = water_class_layer(result["water_class"], f"Seasonal water classification · {period}")
        elif kind == "season_probability":
            rgba, legend = water_probability_layer(result["water_probability"], f"Seasonal water probability · {period}")
        elif kind == "season_frequency":
            values = result["water_frequency"].astype(np.float32)
            values[result["valid_month_count"] == 0] = np.nan
            rgba, legend = water_frequency_layer(values, f"Seasonal water-labelled observations · {period}", unit="observations")
        else:
            values = result["valid_count"].astype(np.float32)
            values[result["valid_month_count"] == 0] = np.nan
            rgba, legend = water_frequency_layer(values, f"Seasonal valid observations · {period}", unit="observations")
    elif kind == "annual":
        year = int(period)
        seasonal_results = []
        for season in SEASON_MONTHS:
            metrics = [monthly(f"{year}-{month:02d}") for month in SEASON_MONTHS[season]
                       if statuses.get(f"{year}-{month:02d}") in ("valid", "partial", "all_invalid")]
            if metrics:
                seasonal_results.append(aggregate_season(metrics, thresholds)["water_class"])
            else:
                seasonal_results.append(np.full(shape, CLASS_NODATA, dtype=np.uint8))
        intensity, _ = annual_intensity(seasonal_results, thresholds["min_annual_valid_seasons"])
        rgba, legend = water_intensity_layer(intensity, f"Annual water intensity · {year}")
    else:
        raise ValueError(f"Unknown water layer '{layer}'")

    rgba[~ctx.mask] = 0
    png, bounds = to_png_mercator(rgba, ctx.crs, ctx.transform)
    return png, bounds, legend


def water_class_layer(classes, title):
    rgba = np.zeros(np.asarray(classes).shape + (4,), dtype=np.uint8)
    rgba[np.asarray(classes) == CLASS_WATER] = (2, 132, 199, 255)
    return rgba, {
        "title": title,
        "type": "classes",
        "items": [{"label": "Surface water", "color": "#208ec1"}],
       
    }


def water_probability_layer(values, title):
    from .render import hexc, ramp
    colors = [(0.0, (239, 244, 241)), (0.4, (142, 204, 224)), (1.0, (8, 62, 120))]
    rgba = ramp(np.nan_to_num(values, nan=0.0), colors)
    rgba[~np.isfinite(values) | (np.asarray(values) == PROBABILITY_NODATA)] = 0
    return rgba, {
        "title": title, "type": "ramp", "min": 0, "max": 1, "unit": "water probability",
        "stops": [[value, hexc(color)] for value, color in colors],
    }


def water_frequency_layer(values, title, unit="water-labelled observations"):
    from .render import hexc, ramp
    finite = np.isfinite(values)
    maximum = max(1.0, float(np.max(values[finite])) if finite.any() else 1.0)
    colors = [(0.0, (239, 244, 241)), (0.5, (87, 177, 218)), (1.0, (8, 62, 120))]
    rgba = ramp(np.clip(np.nan_to_num(values) / maximum, 0, 1), colors)
    rgba[~finite] = 0
    return rgba, {
        "title": title, "type": "ramp", "min": 0, "max": maximum, "unit": unit,
        "stops": [[value * maximum, hexc(color)] for value, color in colors],
    }


def water_intensity_layer(values, title):
    rgba = np.zeros(np.asarray(values).shape + (4,), dtype=np.uint8)
    for value, color in WATER_COLORS.items():
        if value > 0:
            rgba[np.asarray(values) == value] = color
    return rgba, {
        "title": title,
        "type": "classes",
        "items": [
            {"label": "Single season", "color": "#c6dbef"},
            {"label": "Double seasons", "color": "#6baed6"},
            {"label": "Triple seasons", "color": "#2171b5"},
            {"label": "All Year", "color": "#08306b"},
        ],
    }


def water_layer_catalog(result):
    months = [row["month"] for row in result["monthly"] if row["status"] in ("valid", "partial")]
    years = sorted({int(month[:4]) for month in months})
    return {
        "months": months,
        "years": years,
        "seasons": [f"{year}-{season}" for year in years for season in SEASON_MONTHS],
        "water": True,
    }


def _metric_means(metrics, key, valid):
    values = np.asarray(metrics[key])
    selected = valid & np.isfinite(values)
    if key == "water_probability":
        selected &= values != PROBABILITY_NODATA
    elif np.asarray(metrics["valid_count"]).dtype == np.uint16:
        selected &= values != COUNT_NODATA
    return float(values[selected].mean()) if selected.any() else None


def compute_water(settings, grid, store, geometry, y0, y1, progress=lambda *args: None,
                  today=None, statuses=None):
    """Calculate all requested water maps and summaries from cached monthly metrics."""
    from .analysis import AnalysisError, prepare, year_months

    thresholds = water_thresholds(settings)
    ctx = prepare(settings, grid, geometry)
    statuses = statuses or {}
    all_months = [label for year in range(y0, y1 + 1) for label in year_months(year, today)]
    if not any(statuses.get(label) in ("valid", "partial", "all_invalid", "no_imagery") for label in all_months):
        raise AnalysisError("No processed Dynamic World data is available for these years.")

    monthly_rows, seasonal_rows, annual_rows = [], [], []
    month_index = 0
    for year in range(y0, y1 + 1):
        metrics_by_month = {}
        year_labels = [label for label in all_months if label.startswith(f"{year}-")]
        for label in year_labels:
            month_index += 1
            progress("months", month_index, len(all_months), label)
            status = statuses.get(label, "not_downloaded")
            metrics = None
            if status in ("valid", "partial", "all_invalid"):
                metrics = store.read_all(label, ctx.window)
                metrics_by_month[label] = metrics
            if metrics is not None:
                classes = classify_monthly(metrics["water_probability"], metrics["water_frequency"],
                                           metrics["valid_count"], thresholds)
                summary = area_summary(classes, ctx.mask, ctx.row_area)
                valid_pixels = (metrics["valid_count"] != COUNT_NODATA) & (metrics["valid_count"] > 0)
                observed_pixels = int((valid_pixels & ctx.mask).sum())
                water_probability_mean = _metric_means(metrics, "water_probability", valid_pixels)
                water_frequency_mean = _metric_means(metrics, "water_frequency", valid_pixels)
                valid_count_mean = _metric_means(metrics, "valid_count", valid_pixels)
                observed_pct = 100 * observed_pixels / max(1, int(ctx.mask.sum()))
                monthly_rows.append({
                    "month": label, "status": status,
                    "water_km2": summary["water_km2"] if summary["valid_pixels"] else None,
                    "water_pct": summary["water_pct"], "observed_pct": round(observed_pct, 2),
                    "valid_pixels": summary["valid_pixels"], "nodata_pixels": summary["nodata_pixels"],
                    "observed_pixels": observed_pixels,
                    "mean_water_probability": water_probability_mean,
                    "mean_water_frequency": water_frequency_mean,
                    "mean_valid_count": valid_count_mean,
                })
            else:
                monthly_rows.append({
                    "month": label, "status": status, "water_km2": None, "water_pct": None,
                    "observed_pct": 0.0, "valid_pixels": 0, "nodata_pixels": int(ctx.mask.sum()),
                    "observed_pixels": 0,
                    "mean_water_probability": None, "mean_water_frequency": None, "mean_valid_count": None,
                })

        seasonal_results = {}
        for season, months in SEASON_MONTHS.items():
            selected = [metrics_by_month[f"{year}-{month:02d}"] for month in months
                        if f"{year}-{month:02d}" in metrics_by_month]
            result = aggregate_season(selected, thresholds) if selected else None
            seasonal_results[season] = result
            if result is None:
                seasonal_rows.append({
                    "year": year, "season": season, "water_km2": None, "water_pct": None,
                    "mean_water_probability": None, "water_frequency": None,
                    "valid_observation_count": None, "valid_month_count": 0,
                    "valid_month_coverage_pct": 0.0,
                    "valid_pixels": 0, "nodata_pixels": int(ctx.mask.sum()),
                })
                continue
            summary = area_summary(result["water_class"], ctx.mask, ctx.row_area)
            valid = result["water_class"] != CLASS_NODATA
            valid_area_pixels = valid & ctx.mask
            observed_month_pixels = (result["valid_month_count"] > 0) & ctx.mask
            seasonal_rows.append({
                "year": year, "season": season,
                "water_km2": summary["water_km2"] if summary["valid_pixels"] else None,
                "water_pct": summary["water_pct"],
                "mean_water_probability": _metric_means(result, "water_probability", valid_area_pixels),
                "water_frequency": _metric_means(result, "water_frequency", valid_area_pixels),
                "valid_observation_count": _metric_means(result, "valid_count", valid_area_pixels),
                "valid_month_count": float(result["valid_month_count"][observed_month_pixels].mean()) if observed_month_pixels.any() else 0,
                "valid_month_coverage_pct": round(100 * observed_month_pixels.sum() / max(1, int(ctx.mask.sum())), 2),
                "valid_pixels": summary["valid_pixels"], "nodata_pixels": summary["nodata_pixels"],
            })

        classes = [
            seasonal_results.get(season, {}).get("water_class")
            if seasonal_results.get(season) is not None
            else np.full(ctx.mask.shape, CLASS_NODATA, dtype=np.uint8)
            for season in SEASON_MONTHS
        ]
        intensity, valid_seasons = annual_intensity(classes, thresholds["min_annual_valid_seasons"])
        distribution = intensity_distribution(intensity, ctx.mask, ctx.row_area)
        annual_valid_pixels = int(((intensity != CLASS_NODATA) & ctx.mask).sum())
        annual_water_area = sum(distribution[f"intensity_{level}_km2"] for level in range(1, 5))
        annual_rows.append({
            "year": year,
            "water_km2": round(annual_water_area, 4) if annual_valid_pixels else None,
            "valid_seasons_mean": float(valid_seasons[ctx.mask].mean()) if ctx.mask.any() else 0,
            "coverage_pct": round(100 * int(((valid_seasons >= thresholds["min_annual_valid_seasons"]) & ctx.mask).sum())
                                  / max(1, int(ctx.mask.sum())), 2),
            "valid_pixels": annual_valid_pixels,
            "nodata_pixels": int(((intensity == CLASS_NODATA) & ctx.mask).sum()),
            **distribution,
        })

    return {
        "aoi": {"area_km2": round(ctx.area_km2, 3), "clipped_to_region": ctx.clipped,
                "pixels": int(ctx.mask.sum())},
        "years": [y0, y1], "monthly": monthly_rows, "seasonal": seasonal_rows, "annual": annual_rows,
        "coverage": {
            "months_expected": len(all_months),
            "months_with_data": sum(row["status"] in ("valid", "partial") for row in monthly_rows),
            "months_not_downloaded": [row["month"] for row in monthly_rows if row["status"] == "not_downloaded"],
        },
        "water": {"thresholds": thresholds, "source_collection": WATER_COLLECTION,
                  "source_processing_version": SOURCE_PROCESSING_VERSION},
    }, ctx


def water_export_path(settings, row):
    analysis_id = row["id"]
    return settings.analyses_dir / analysis_id / (
        f"terrapulse_water_{analysis_id}_{row['start_year']}-{row['end_year']}_classes.zip"
    )


def build_water_export(settings, db, store, grid, analysis_id, progress=lambda *args: None, today=None):
    """Write requested derived water rasters to the normal downloadable bundle."""
    import json
    import os
    import shutil
    import zipfile
    from .analysis import AnalysisError, csv_text, prepare, write_tif, year_months

    row = db.get_analysis(analysis_id)
    if not row or row.get("status") != "completed":
        raise AnalysisError("Run the water analysis first")
    output = settings.analyses_dir / analysis_id
    result = json.loads((output / "result.json").read_text())
    context = prepare(settings, grid, json.loads(row["geometry"]))
    status_by_month = {item["month"]: item["status"] for item in result["monthly"]}
    work = output / "bundle"
    if work.exists():
        shutil.rmtree(work)
    raster_dir = work / "rasters"
    raster_dir.mkdir(parents=True)
    (work / "monthly.csv").write_text(csv_text(result["monthly"]), encoding="utf-8")
    (work / "seasonal.csv").write_text(csv_text(result["seasonal"]), encoding="utf-8")
    (work / "annual.csv").write_text(csv_text(result["annual"]), encoding="utf-8")
    metadata_file = output / "metadata.json"
    if metadata_file.exists():
        (work / "metadata.json").write_text(metadata_file.read_text(encoding="utf-8"), encoding="utf-8")
    (work / "aoi.geojson").write_text(json.dumps({
        "type": "Feature", "properties": {"analysis": analysis_id},
        "geometry": json.loads(row["geometry"]),
    }), encoding="utf-8")

    years = range(row["start_year"], row["end_year"] + 1)
    months = [month for year in years for month in year_months(year, today)]
    jobs = [("month", month) for month in months if status_by_month.get(month) in ("valid", "partial")]
    jobs += [("season", f"{year}-{season}") for year in range(row["start_year"], row["end_year"] + 1)
             for season in SEASON_MONTHS]
    jobs += [("annual", str(year)) for year in range(row["start_year"], row["end_year"] + 1)]
    thresholds = water_thresholds(settings)
    month_cache = {}

    def cached(month):
        if month not in month_cache:
            month_cache[month] = store.read_all(month, context.window)
        return month_cache[month]

    for index, (kind, period) in enumerate(jobs, 1):
        progress(index, len(jobs), f"{kind} {period}")
        if kind == "month":
            metrics = cached(period)
            classes = classify_monthly(metrics["water_probability"], metrics["water_frequency"],
                                       metrics["valid_count"], thresholds)
            write_tif(raster_dir / f"water_class_{period}.tif",
                      np.where(context.mask, classes, CLASS_NODATA).astype(np.uint8),
                      context, CLASS_NODATA, f"0 non-water, 1 water, 255 no data ({period})")
            continue
        year, season = period.split("-", 1) if kind == "season" else (period, None)
        if kind == "season":
            monthly = [cached(f"{year}-{month:02d}") for month in SEASON_MONTHS[season]
                       if status_by_month.get(f"{year}-{month:02d}") in ("valid", "partial", "all_invalid")]
            if not monthly:
                continue
            metrics = aggregate_season(monthly, thresholds)
            stem = f"{year}_{season}"
            classes = metrics["water_class"]
            write_tif(raster_dir / f"seasonal_water_class_{stem}.tif",
                      np.where(context.mask, classes, CLASS_NODATA).astype(np.uint8),
                      context, CLASS_NODATA, f"seasonal water classification ({period})")
            continue

        seasonal_classes = []
        for season in SEASON_MONTHS:
            selected = [cached(f"{year}-{month:02d}") for month in SEASON_MONTHS[season]
                        if status_by_month.get(f"{year}-{month:02d}") in ("valid", "partial", "all_invalid")]
            seasonal_classes.append(
                aggregate_season(selected, thresholds)["water_class"]
                if selected else np.full(context.mask.shape, CLASS_NODATA, dtype=np.uint8)
            )
        intensity, _ = annual_intensity(seasonal_classes, thresholds["min_annual_valid_seasons"])
        write_tif(raster_dir / f"annual_water_intensity_{year}.tif",
                  np.where(context.mask, intensity, CLASS_NODATA).astype(np.uint8),
                  context, CLASS_NODATA, f"0-4 valid seasonal water detections, 255 no data ({year})")

    zip_path = water_export_path(settings, row)
    temporary = zip_path.with_suffix(".partial")
    with zipfile.ZipFile(temporary, "w") as archive:
        for path in sorted(work.rglob("*")):
            if path.is_file():
                archive.write(
                    path, f"terrapulse_{analysis_id}/{path.relative_to(work).as_posix()}",
                    compress_type=zipfile.ZIP_STORED if path.suffix == ".tif" else zipfile.ZIP_DEFLATED,
                )
    os.replace(temporary, zip_path)
    shutil.rmtree(work, ignore_errors=True)
    return zip_path