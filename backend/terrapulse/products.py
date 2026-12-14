"""Names, storage dtypes, and nodata values for sparse monthly products."""
from .core import NODATA_I16

VARS = {
    "max_ndvi": ("int16", NODATA_I16),
    "min_ndvi": ("int16", NODATA_I16),
    "n_valid": ("uint8", 0),
    "n_above": ("uint8", 0),
}
