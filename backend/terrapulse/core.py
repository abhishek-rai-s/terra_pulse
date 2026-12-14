"""Pure, independently testable vegetation functions. Stored monthly layers (per pixel):
   max_ndvi int16, min_ndvi int16 (NDVI x 10000, -32768 = nodata), n_valid uint8, n_above uint8 (valid obs > high threshold)."""
from __future__ import annotations
from dataclasses import dataclass, asdict
import numpy as np

SCALE = 1e-4
NODATA_I16 = -32768
CLASS_NONVEG, CLASS_VEG, CLASS_NODATA = 0, 1, 255

@dataclass(frozen=True)
class Thresholds:
    max_ndvi: float = 0.45
    amplitude: float = 0.20
    min_ndvi: float = 0.40
    min_high_obs: int = 2
    high_ndvi: float = 0.40
    require_min_ndvi: bool = False     # optional independent rule; conflicts with the amplitude rule, hence off by default
    def as_dict(self): return asdict(self)


def ndvi(red, nir, *, scale=1e-4, offset=-0.1, red_nodata=None, nir_nodata=None):
    """NDVI from DN arrays. Reflectance = DN*scale+offset. Invalid denominator / nodata -> NaN (never 0)."""
    r = np.asarray(red, dtype=np.float32); n = np.asarray(nir, dtype=np.float32)
    bad = ~np.isfinite(r) | ~np.isfinite(n)
    if red_nodata is not None: bad |= (np.asarray(red) == red_nodata)
    if nir_nodata is not None: bad |= (np.asarray(nir) == nir_nodata)
    r = r * np.float32(scale) + np.float32(offset); n = n * np.float32(scale) + np.float32(offset)
    den = n + r; bad |= np.abs(den) < 1e-6
    out = np.full(r.shape, np.nan, dtype=np.float32); ok = ~bad
    out[ok] = (n[ok] - r[ok]) / den[ok]
    out[(out < -1) | (out > 1)] = np.nan
    return out


def from_i16(a):
    out = np.asarray(a).astype(np.float32) * np.float32(SCALE); out[np.asarray(a) == NODATA_I16] = np.nan; return out


def classify(max_v, min_v, n_valid, n_high, th: Thresholds):
    """-> (class uint8: 0 non-veg / 1 veg / 255 nodata, limited_obs uint8). Inputs: float NDVI arrays and integer counts."""
    cls = np.full(max_v.shape, CLASS_NODATA, dtype=np.uint8); limited = np.zeros(max_v.shape, dtype=np.uint8)
    multi, single = n_valid >= 2, n_valid == 1
    with np.errstate(invalid="ignore"):
        veg_multi = (max_v > th.max_ndvi) & ((max_v - min_v) > th.amplitude) & (n_high >= th.min_high_obs)
        if th.require_min_ndvi: veg_multi &= (min_v >= th.min_ndvi)
        veg_single = max_v > th.max_ndvi
    cls[n_valid >= 1] = CLASS_NONVEG
    cls[multi & veg_multi] = CLASS_VEG; cls[single & veg_single] = CLASS_VEG
    limited[single] = 1
    return cls, limited
