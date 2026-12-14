"""Windowed access to GEM-15 DTM COGs using TerraPulse's existing cell IDs."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time
from urllib.error import URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from . import _projenv
_projenv.sanitize()

import numpy as np
import rasterio
from affine import Affine
from pyproj import CRS, Transformer
from pyproj.exceptions import CRSError
from rasterio.errors import RasterioError
from rasterio.windows import Window, from_bounds

GEM15_DATASET = "GEM-15"
GEM15_VERSION = "v1"
GEM15_LICENSE = "CC-BY-4.0"
GEM15_ATTRIBUTION = "This dataset is produced by Google"
GEM15_VERTICAL_DATUM = "EGM96 (EPSG:5773)"
GEM15_STAC_ROOT = "https://storage.googleapis.com/climate-and-sustainability/gem-15/stac/catalog.json"


class TerrainSourceError(RuntimeError):
    pass


@dataclass(frozen=True)
class Gem15Item:
    item_id: str
    item_url: str
    asset_href: str
    crs: CRS
    height: int
    width: int
    transform: Affine
    resolution: float
    updated: str
    bounds: tuple[float, float, float, float]

    @classmethod
    def from_stac(cls, item_url: str, document: dict) -> "Gem15Item":
        try:
            asset = document["assets"]["dtm"]
            properties = document["properties"]
            epsg = asset["proj:epsg"]
            height, width = asset["proj:shape"]
            transform = Affine(*asset["proj:transform"])
            band = asset["raster:bands"][0]
            item_id = document["id"]
            asset_href = asset["href"]
            resolution = float(band["spatial_resolution"])
            updated = str(asset.get("created") or properties.get("updated") or properties["datetime"])
            bounds = tuple(float(value) for value in document["bbox"])
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise TerrainSourceError("GEM-15 STAC item is missing required DTM metadata") from exc

        if not isinstance(item_id, str) or not item_id:
            raise TerrainSourceError("GEM-15 STAC item has no valid item ID")
        if not isinstance(asset_href, str) or not asset_href:
            raise TerrainSourceError("GEM-15 STAC item has no DTM asset URL")
        if band.get("name") != "dtm" or band.get("data_type") != "float32":
            raise TerrainSourceError("GEM-15 DTM must be a float32 dtm band")
        if band.get("nodata") != "nan" or not math.isclose(resolution, 15.0):
            raise TerrainSourceError("GEM-15 DTM metadata does not match the expected 15 m NaN-nodata grid")
        if not isinstance(height, int) or not isinstance(width, int) or height <= 0 or width <= 0:
            raise TerrainSourceError("GEM-15 DTM has invalid raster dimensions")
        if len(bounds) != 4 or bounds[0] >= bounds[2] or bounds[1] >= bounds[3]:
            raise TerrainSourceError("GEM-15 DTM item has an invalid geographic bounding box")

        try:
            epsg_code = int(epsg)
            source_crs = CRS.from_epsg(epsg_code)
        except (CRSError, TypeError, ValueError) as exc:
            raise TerrainSourceError("GEM-15 DTM has an invalid projected CRS") from exc
        if not source_crs.is_projected or not (32601 <= epsg_code <= 32660 or 32701 <= epsg_code <= 32760):
            raise TerrainSourceError("GEM-15 DTM must use a local UTM projection")
        if (transform.a <= 0 or transform.e >= 0 or not math.isclose(transform.b, 0)
                or not math.isclose(transform.d, 0) or not math.isclose(transform.a, resolution)
                or not math.isclose(abs(transform.e), resolution)):
            raise TerrainSourceError("GEM-15 DTM has an unsupported affine transform")

        return cls(item_id, item_url, asset_href, source_crs, height, width,
                   transform, resolution, updated, bounds)

    @property
    def cache_key(self) -> str:
        identity = {
            "item_id": self.item_id,
            "asset_href": self.asset_href,
            "crs": self.crs.to_string(),
            "shape": [self.height, self.width],
            "transform": list(self.transform)[:6],
            "updated": self.updated,
            "bounds": self.bounds,
        }
        return hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]


@dataclass(frozen=True)
class TerrainWindow:
    cell_id: str
    source_item_id: str
    values: np.ma.MaskedArray
    crs: CRS
    transform: Affine
    cache_hit: bool


def _fetch_stac_json(url: str, timeout_seconds: float) -> dict:
    request = Request(url, headers={"Accept": "application/geo+json, application/json"})
    try:
        with urlopen(request, timeout=timeout_seconds) as response:
            document = json.loads(response.read())
    except (URLError, TimeoutError, OSError, json.JSONDecodeError) as exc:
        raise TerrainSourceError(f"Could not read GEM-15 STAC JSON: {url}") from exc
    if not isinstance(document, dict):
        raise TerrainSourceError(f"GEM-15 STAC response is not a JSON object: {url}")
    return document


class Gem15Catalog:
    """Resolve intersecting GEM-15 item URLs through the published static STAC links."""

    def __init__(self, root_url: str = GEM15_STAC_ROOT, timeout_seconds: float = 30):
        self.root_url = root_url
        self.timeout_seconds = timeout_seconds
        self._documents: dict[str, dict] = {}

    def _document(self, url: str) -> dict:
        if url not in self._documents:
            self._documents[url] = _fetch_stac_json(url, self.timeout_seconds)
        return self._documents[url]

    def items_for_bounds(self, bounds: tuple[float, float, float, float]) -> list[Gem15Item]:
        west, south, east, north = bounds
        if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
            raise TerrainSourceError("AOI bounds are invalid for GEM-15 STAC lookup")
        if west < 0 or south < 0:
            raise TerrainSourceError("This GEM-15 catalog lookup currently supports TerraPulse's India region")

        root = self._document(self.root_url)
        collection_link = next(
            (link for link in root.get("links", []) if link.get("rel") == "child"
             and link.get("href", "").endswith("/collection.json")),
            None,
        )
        if collection_link is None:
            raise TerrainSourceError("GEM-15 STAC root has no collection link")
        collection_url = urljoin(self.root_url, collection_link["href"])
        collection = self._document(collection_url)
        group_links = {
            link.get("title"): link
            for link in collection.get("links", [])
            if link.get("rel") == "child" and link.get("title")
        }

        tile_xs = range(math.floor(west), math.floor(math.nextafter(east, -math.inf)) + 1)
        tile_ys = range(math.floor(south), math.floor(math.nextafter(north, -math.inf)) + 1)
        group_ids = {
            f"{_signed_grid_id(y)}_{_signed_grid_id(x)}"
            for x in range(math.floor(west / 10) * 10, math.floor(math.nextafter(east, -math.inf) / 10) * 10 + 1, 10)
            for y in range(math.floor(south / 10) * 10, math.floor(math.nextafter(north, -math.inf) / 10) * 10 + 1, 10)
        }
        items_by_id = {}
        for group_id in sorted(group_ids):
            link = group_links.get(group_id)
            if link is None:
                continue
            group_url = urljoin(collection_url, link["href"])
            group = self._document(group_url)
            item_links = {
                item_link.get("title"): item_link
                for item_link in group.get("links", [])
                if item_link.get("rel") == "item" and item_link.get("title")
            }
            for y in tile_ys:
                for x in tile_xs:
                    item_id = f"w{x}s{y}"
                    item_link = item_links.get(item_id)
                    if item_link is None:
                        continue
                    item_url = urljoin(group_url, item_link["href"])
                    item = Gem15Item.from_stac(item_url, self._document(item_url))
                    if _bounds_intersect(item.bounds, bounds):
                        items_by_id[item.item_id] = item
        if not items_by_id:
            raise TerrainSourceError("The GEM-15 STAC catalog has no DTM item for this AOI and context")
        return sorted(items_by_id.values(), key=lambda item: item.item_id)


def _signed_grid_id(value: int) -> str:
    return f"{'p' if value >= 0 else 'm'}{abs(value)}"


def _bounds_intersect(left: tuple[float, float, float, float],
                      right: tuple[float, float, float, float]) -> bool:
    return left[0] <= right[2] and left[2] >= right[0] and left[1] <= right[3] and left[3] >= right[1]


def window_for_cell(item: Gem15Item, grid, cell_id: str, halo_pixels: int = 2) -> Window:
    if halo_pixels < 0:
        raise ValueError("halo_pixels must be non-negative")
    try:
        version, x_text, y_text = cell_id.rsplit("_", 2)
        x_index, y_index = int(x_text), int(y_text)
    except (ValueError, AttributeError) as exc:
        raise TerrainSourceError(f"Invalid spatial cache cell ID: {cell_id}") from exc
    if version != grid.version or grid.cell_id(x_index, y_index) != cell_id:
        raise TerrainSourceError(f"Cell ID does not belong to grid version {grid.version}")

    origin_x, origin_y = map(float, grid.origin_m)
    cell_size = float(grid.cell_size_m)
    left = origin_x + x_index * cell_size
    bottom = origin_y + y_index * cell_size
    right, top = left + cell_size, bottom + cell_size
    try:
        bounds = Transformer.from_crs(grid.crs, item.crs, always_xy=True).transform_bounds(
            left, bottom, right, top, densify_pts=21
        )
        floating = from_bounds(*bounds, transform=item.transform)
    except (ValueError, TypeError) as exc:
        raise TerrainSourceError(f"Could not project cache cell {cell_id} to the GEM-15 source grid") from exc

    col_start = max(0, math.floor(floating.col_off) - halo_pixels)
    row_start = max(0, math.floor(floating.row_off) - halo_pixels)
    col_end = min(item.width, math.ceil(floating.col_off + floating.width) + halo_pixels)
    row_end = min(item.height, math.ceil(floating.row_off + floating.height) + halo_pixels)
    if col_start >= col_end or row_start >= row_end:
        raise TerrainSourceError(f"GEM-15 item {item.item_id} does not cover cache cell {cell_id}")
    return Window(col_start, row_start, col_end - col_start, row_end - row_start)


def _asset_path(href: str) -> str:
    if href.startswith("https://"):
        return "/vsicurl/" + href
    if href.startswith("http://"):
        raise TerrainSourceError("GEM-15 COGs must use HTTPS")
    return href


def _validate_dataset(dataset, item: Gem15Item) -> None:
    if (dataset.crs != item.crs or dataset.width != item.width or dataset.height != item.height
            or dataset.count != 1 or dataset.dtypes != ("float32",)
            or not np.allclose(tuple(dataset.transform)[:6], tuple(item.transform)[:6], rtol=0, atol=1e-8)
            or not math.isclose(abs(dataset.transform.a), item.resolution, abs_tol=1e-8)
            or not math.isclose(abs(dataset.transform.e), item.resolution, abs_tol=1e-8)
            or dataset.nodata is None or not math.isnan(dataset.nodata)):
        raise TerrainSourceError(f"GEM-15 COG metadata does not match STAC item {item.item_id}")


class TerrainCellStore:
    """Cache source-aligned DTM windows under the existing 1 km cell IDs."""

    def __init__(self, root: Path, grid):
        self.root = Path(root) / "store" / "terrain" / grid.version
        self.grid = grid

    def cell_path(self, item: Gem15Item, cell_id: str, halo_pixels: int = 2) -> Path:
        window_for_cell(item, self.grid, cell_id)
        if halo_pixels < 0:
            raise ValueError("halo_pixels must be non-negative")
        return self.root / item.cache_key / cell_id / f"halo-{halo_pixels}" / "dtm.tif"

    def read_cell(self, item: Gem15Item, cell_id: str, halo_pixels: int = 2) -> TerrainWindow:
        window = window_for_cell(item, self.grid, cell_id, halo_pixels)
        path = self.cell_path(item, cell_id, halo_pixels)
        if path.exists():
            return self._read_cached(item, cell_id, path, window)

        for attempt in range(3):
            try:
                with rasterio.open(_asset_path(item.asset_href)) as source:
                    _validate_dataset(source, item)
                    values = source.read(1, window=window, masked=True)
                    transform = source.window_transform(window)
                break
            except RasterioError as exc:
                if attempt == 2:
                    raise TerrainSourceError(
                        f"Could not read GEM-15 DTM window for {cell_id} "
                        f"from item {item.item_id}: {exc}"
                    ) from exc
                time.sleep(0.5 * (2 ** attempt))

        path.parent.mkdir(parents=True, exist_ok=True)
        stage_name = None
        try:
            with tempfile.NamedTemporaryFile(
                prefix="dtm-", suffix=".tif", dir=path.parent, delete=False
            ) as stage:
                stage_name = stage.name
            with rasterio.open(
                stage_name, "w", driver="GTiff", width=values.shape[1], height=values.shape[0],
                count=1, dtype="float32", crs=item.crs, transform=transform, nodata=np.nan,
                compress="DEFLATE",
            ) as output:
                output.write(values.filled(np.nan).astype(np.float32), 1)
                output.update_tags(
                    dataset=GEM15_DATASET,
                    dataset_version=GEM15_VERSION,
                    license=GEM15_LICENSE,
                    attribution=GEM15_ATTRIBUTION,
                    vertical_datum=GEM15_VERTICAL_DATUM,
                    source_key=item.cache_key,
                    source_item_id=item.item_id,
                    source_asset=item.asset_href,
                    source_crs=item.crs.to_string(),
                    source_transform=json.dumps(list(item.transform)[:6]),
                    source_resolution_m=str(item.resolution),
                    source_units="m",
                    source_nodata="nan",
                    source_updated=item.updated,
                    cell_id=cell_id,
                    halo_pixels=str(halo_pixels),
                )
            os.replace(stage_name, path)
        except (OSError, RasterioError) as exc:
            raise TerrainSourceError(f"Could not cache GEM-15 DTM window for {cell_id}") from exc
        finally:
            if stage_name and os.path.exists(stage_name):
                os.unlink(stage_name)

        return TerrainWindow(cell_id, item.item_id, values, item.crs, transform, False)

    def _read_cached(self, item: Gem15Item, cell_id: str, path: Path, expected: Window) -> TerrainWindow:
        try:
            with rasterio.open(path) as cached:
                tags = cached.tags()
                if (tags.get("source_key") != item.cache_key or tags.get("source_item_id") != item.item_id
                        or tags.get("cell_id") != cell_id
                        or tags.get("vertical_datum") != GEM15_VERTICAL_DATUM
                        or tags.get("license") != GEM15_LICENSE
                        or tags.get("attribution") != GEM15_ATTRIBUTION
                        or cached.crs != item.crs
                        or cached.count != 1 or cached.dtypes != ("float32",)
                        or cached.nodata is None or not math.isnan(cached.nodata)
                        or cached.width != int(expected.width) or cached.height != int(expected.height)
                        or not np.allclose(
                            tuple(cached.transform)[:6],
                            tuple(item.transform @ Affine.translation(expected.col_off, expected.row_off))[:6],
                            rtol=0, atol=1e-8,
                        )):
                    raise TerrainSourceError(f"Cached GEM-15 DTM window is incompatible for {cell_id}")
                values = cached.read(1, masked=True)
                return TerrainWindow(cell_id, item.item_id, values, item.crs, cached.transform, True)
        except RasterioError as exc:
            raise TerrainSourceError(f"Cached GEM-15 DTM window is corrupt for {cell_id}") from exc
