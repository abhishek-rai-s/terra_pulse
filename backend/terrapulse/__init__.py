from . import _projenv
_projenv.sanitize()          # must precede any rasterio/pyproj CRS use
__version__ = "0.1.0"
ALGORITHM_VERSION = "ndvi-rules-1"
