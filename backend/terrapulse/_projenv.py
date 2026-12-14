"""Neutralise foreign PROJ/GDAL data directories.

Installing PostgreSQL/PostGIS, QGIS, OSGeo4W etc. on Windows often sets a global PROJ_LIB / PROJ_DATA / GDAL_DATA
pointing at *their* (usually older) data. rasterio and pyproj wheels bundle matching data, but those variables
override it, causing "CRSError: The EPSG code is unknown" for every EPSG lookup.
We drop such variables from THIS process only (never from the machine) unless they point inside a Python
environment (site-packages), where wheel-bundled data lives. Must run before the first CRS lookup."""
import os, sys

VARS = ("PROJ_LIB", "PROJ_DATA", "GDAL_DATA")

def sanitize(environ=None, quiet=False):
    env = os.environ if environ is None else environ
    removed = {}
    for k in VARS:
        v = env.get(k)
        if v and "site-packages" not in v.replace("\\", "/").lower():
            removed[k] = v; del env[k]
    if removed and not quiet:
        print("TerraPulse: ignoring external " + ", ".join(f"{k}={v}" for k, v in removed.items()) +
              " (using the data bundled with rasterio/pyproj instead).", file=sys.stderr)
    return removed
