"""Test fixtures for sparse GEE processing. Synthetic scenes are never real imagery."""
import datetime as dt
from types import SimpleNamespace

import numpy as np

from terrapulse.settings import load

def make_settings(tmp_path, **ov):
    base = {"paths": {"data_dir": str(tmp_path / "data")}, "cache": {"mode": "sparse"},
            "region": {"center_lonlat": [74.28, 23.84], "size_km": 2},
            "grid": {"pixel_size": 10}, "data_source": {"provider": "gee", "gee_project_id": "test-project", "start_year": 2020},
            "processing": {"read_retries": 0},
            "climatology": {"request_timeout_seconds": 60}}
    for k, v in ov.items(): base.setdefault(k, {}).update(v)
    return load(overrides=base).ensure_dirs()

def make_scene(tmp, name, S, red_dn, nir_dn, scl, date, half=False, cloud=5.0):
    red = red_dn * 1e-4 - 0.1
    nir = nir_dn * 1e-4 - 0.1
    denominator = nir + red
    value = (nir - red) / denominator if denominator else np.nan
    return SimpleNamespace(
        id=name, datetime=dt.datetime(date.year, date.month, date.day, 5, 30),
        cloud=cloud, red="B4", nir="B8", scl=scl, baseline="COPERNICUS/S2_SR_HARMONIZED",
        ndvi=value, half=half,
    )

def discover_from(scenes):
    def f(bbox, start, end): return [s for s in scenes if start <= s.datetime.date() <= end], []
    return f

def read_month(scenes, grid, valid_classes, retries=0):
    values = [scene.ndvi for scene in scenes if scene.scl in valid_classes and np.isfinite(scene.ndvi)]
    shape = (grid.height, grid.width)
    if not values:
        nodata = np.full(shape, -32768, np.int16)
        zeros = np.zeros(shape, np.uint8)
        return {"max_ndvi": nodata, "min_ndvi": nodata.copy(), "n_valid": zeros, "n_above": zeros.copy()}, [
            {"id": scene.id, "status": "all_invalid"} for scene in scenes
        ]
    max_value, min_value = max(values), min(values)
    return {
        "max_ndvi": np.full(shape, round(max_value * 10000), np.int16),
        "min_ndvi": np.full(shape, round(min_value * 10000), np.int16),
        "n_valid": np.full(shape, len(values), np.uint8),
        "n_above": np.full(shape, sum(value > 0.4 for value in values), np.uint8),
    }, [{"id": scene.id, "status": "ok"} for scene in scenes]

# DN pairs giving NDVI: red=2000,nir=4000 -> 0.5 ; red 5000,nir 6000 -> 0.0909 ; red 2000, nir 8000 -> 0.75 ; red 2500 nir 7500 -> 0.6
GREEN_SEQ = [(5000, 6000), (2000, 8000), (2500, 7500)]       # NDVI ~0.09, 0.75, 0.60  -> max .75 amp .66 two obs>0.4 => vegetation
def veg_month(tmp, S, prefix, year, month):
    return [make_scene(tmp, f"{prefix}{i}", S, r, n, 4, dt.date(year, month, 1 + 5 * i)) for i, (r, n) in enumerate(GREEN_SEQ)]
