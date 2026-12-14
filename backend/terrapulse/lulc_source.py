"""Earth Engine access to the Esri annual LULC maps."""
from __future__ import annotations

from dataclasses import dataclass
import datetime as dt
from urllib.error import URLError
from urllib.request import urlopen

import numpy as np
import rasterio
from rasterio.io import MemoryFile
from shapely.geometry import box, shape

from .run_logging import timed_operation


SOURCE_VALUES = (1, 2, 4, 5, 7, 8, 9, 10, 11)
INTERNAL_VALUES = tuple(range(1, 10))
YEAR_RANGE = range(2017, 2027)
GEE_COLLECTION = "projects/sat-io/open-datasets/landcover/ESRI_Global-LULC_10m_TS"


class LULCSourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class LULCItem:
    item_id: str
    asset_href: str
    geometry: object
    source_values: tuple[int, ...]


class LULCProvider:
    """Discover Earth Engine images and read aligned 1 km cell windows."""

    def __init__(self, timeout_seconds: float = 45, settings=None):
        self.timeout_seconds = timeout_seconds
        self.settings = settings

    def latest_reference_year(self) -> int:
        from .gee import GEEError, initialize_earth_engine
        try:
            ee = initialize_earth_engine(self.settings)
        except GEEError as exc:
            raise LULCSourceError(f"Could not initialize Earth Engine for land cover: {exc}") from exc
        try:
            timestamp = ee.ImageCollection(GEE_COLLECTION).aggregate_max("system:time_start").getInfo()
            if timestamp is None:
                raise LULCSourceError("The Earth Engine land-cover collection has no dated images.")
            return dt.datetime.fromtimestamp(timestamp / 1000, dt.timezone.utc).year
        except (ee.EEException, OSError, TypeError, ValueError, OverflowError) as exc:
            raise LULCSourceError(f"Could not check the latest Earth Engine land-cover year: {exc}") from exc

    def search(self, bounds: tuple[float, float, float, float], year: int) -> list[LULCItem]:
        from .gee import GEEError, initialize_earth_engine
        if self.settings is None:
            raise LULCSourceError("Earth Engine settings are required to discover LULC items.")
        try:
            ee = initialize_earth_engine(self.settings)
        except GEEError as exc:
            raise LULCSourceError(f"Could not initialize Earth Engine for land cover: {exc}") from exc
        try:
            collection = (ee.ImageCollection(GEE_COLLECTION)
                          .filterBounds(ee.Geometry.Rectangle(list(bounds), geodesic=False))
                          .filterDate(f"{year}-01-01", f"{year + 1}-01-01"))
            with timed_operation("LULC annual discovery", "GEE"):
                features = collection.getInfo()["features"]
            items = []
            for feature in features:
                footprint = feature["properties"]["system:footprint"]
                if footprint["type"] == "LinearRing":
                    footprint = {"type": "Polygon", "coordinates": [footprint["coordinates"]]}
                geometry = shape(footprint)
                item_id = feature["id"]
                if not item_id.startswith(GEE_COLLECTION + "/") or geometry.is_empty or not geometry.is_valid:
                    raise LULCSourceError("An Earth Engine LULC item has invalid geometry or identifier.")
                items.append(LULCItem(item_id, "gee:" + item_id, geometry, SOURCE_VALUES))
            return items
        except (KeyError, TypeError, ValueError, ee.EEException) as exc:
            raise LULCSourceError(f"Could not discover {year} land cover in Earth Engine: {exc}") from exc


    def read_cell(self, items: list[LULCItem], grid) -> np.ndarray:
        output = np.full((grid.height, grid.width), 255, dtype=np.uint8)
        cell_geometry = box(*grid.bounds_lonlat)
        for item in items:
            if not item.geometry.intersects(cell_geometry):
                continue
            if not item.item_id.startswith(GEE_COLLECTION + "/") or item.asset_href != "gee:" + item.item_id:
                raise LULCSourceError("An annual LULC item has an invalid Earth Engine identifier.")
            raw = self._read_gee(item, grid)
            unexpected = ~np.isin(raw, (*SOURCE_VALUES, 0, 255))
            if unexpected.any():
                values = np.unique(raw[unexpected]).tolist()
                raise LULCSourceError(
                    f"LULC item {item.item_id} contains unexpected class values: {values[:8]}."
                )
            valid = np.isin(raw, SOURCE_VALUES)
            mapped = np.full(raw.shape, 255, dtype=np.uint8)
            for source, internal in zip(SOURCE_VALUES, INTERNAL_VALUES):
                mapped[raw == source] = internal
            output[valid] = mapped[valid]
        return output

    def _read_gee(self, item, grid):
        from .gee import GEEError, initialize_earth_engine
        if self.settings is None:
            raise LULCSourceError("Earth Engine settings are required to read this LULC item.")
        try:
            ee = initialize_earth_engine(self.settings)
        except GEEError as exc:
            raise LULCSourceError(f"Could not initialize Earth Engine for land cover: {exc}") from exc
        try:
            image = ee.Image(item.item_id).select("b1").unmask(0, False).toUint8()
            t = grid.transform
            with timed_operation("LULC raster URL creation", "GEE"):
                url = image.getDownloadURL({
                    "crs": grid.crs,
                    "crs_transform": [t.a, t.b, t.c, t.d, t.e, t.f],
                    "dimensions": [grid.width, grid.height],
                    "format": "GEO_TIFF",
                })
            with timed_operation("Raster download", "Network"):
                with urlopen(url, timeout=self.timeout_seconds) as response:
                    payload = response.read()
            with MemoryFile(payload) as memory:
                with memory.open() as raster:
                    if (raster.count != 1 or raster.width != grid.width or raster.height != grid.height
                            or raster.crs != rasterio.crs.CRS.from_user_input(grid.crs)
                            or not np.allclose(tuple(raster.transform), tuple(grid.transform), rtol=0, atol=1e-7)):
                        raise LULCSourceError("Earth Engine returned an incorrectly aligned LULC raster.")
                    return raster.read(1)
        except (GEEError, ee.EEException, URLError, OSError, rasterio.errors.RasterioError) as exc:
            raise LULCSourceError(f"Could not read Earth Engine LULC item {item.item_id}: {exc}") from exc


