"""The fixed regional grid every stored month lives on (CRS and pixel size come from settings)."""
from __future__ import annotations
import math
from dataclasses import dataclass
import numpy as np, shapely
from pyproj import CRS, Transformer, Proj
from rasterio.transform import Affine, from_origin

R_AUTHALIC = 6371007.181   # metres: sphere with the same surface area as the WGS84 ellipsoid
GRID_VERSION = "india_epsg7755_10m_v1"

class GridError(ValueError): pass

@dataclass(frozen=True)
class RegionGrid:
    crs: str; transform: Affine; width: int; height: int; pixel_size: float; geographic: bool; bounds_lonlat: tuple
    version: str = GRID_VERSION; origin_m: tuple = (4000000.0, 4000000.0); cell_size_m: float = 1000.0

    @property
    def bounds(self):   # W,S,E,N in grid CRS
        t = self.transform; return (t.c, t.f + t.e * self.height, t.c + t.a * self.width, t.f)

    @property
    def grid_version(self): return self.version

    @property
    def grid_origin(self): return self.origin_m

    def cell_id(self, x_index: int, y_index: int) -> str:
        return f"{self.version}_{x_index}_{y_index}"

    def cell_indices(self, x: float, y: float, cell_size: float | None = None):
        cell_size = cell_size or self.cell_size_m
        ox, oy = self.grid_origin
        return math.floor((x - ox) / cell_size), math.floor((y - oy) / cell_size)

    def to_grid(self, geom):
        """lon/lat shapely geometry -> grid CRS."""
        if self.crs.upper() == "EPSG:4326": return geom
        tr = Transformer.from_crs(4326, self.crs, always_xy=True)
        return shapely.transform(geom, lambda c: np.column_stack(tr.transform(c[:, 0], c[:, 1])))

    def window_for_bounds(self, b):
        """Pixel window (r0,r1,c0,c1) covering grid-CRS bounds, clipped to the grid (at least 1 px)."""
        x0, y1 = self.transform.c, self.transform.f; res = self.pixel_size
        c0 = max(0, math.floor((b[0] - x0) / res + 1e-9)); c1 = min(self.width, math.ceil((b[2] - x0) / res - 1e-9))
        r0 = max(0, math.floor((y1 - b[3]) / res + 1e-9)); r1 = min(self.height, math.ceil((y1 - b[1]) / res - 1e-9))
        if c1 <= c0 or r1 <= r0: raise GridError("area does not overlap the grid")
        return r0, r1, c0, c1

    def window_transform(self, r0, c0): return self.transform * Affine.translation(c0, r0)

    def row_area_km2(self, r0, r1, c0=None, c1=None):
        """Approximate ground area per pixel by correcting projected area for local map scale."""
        if not self.geographic:
            ys = self.transform.f + self.transform.e * (np.arange(r0, r1) + .5)
            c0 = 0 if c0 is None else c0; c1 = self.width if c1 is None else c1
            xs = np.full(ys.shape, self.transform.c + self.transform.a * (c0 + c1) / 2)
            back = Transformer.from_crs(self.crs, 4326, always_xy=True)
            lon, lat = back.transform(xs, ys)
            factors = Proj(self.crs).get_factors(lon, lat)
            return self.pixel_size ** 2 / (np.asarray(factors.meridional_scale) * np.asarray(factors.parallel_scale)) / 1e6
        top = self.transform.f + self.transform.e * np.arange(r0, r1); bot = top + self.transform.e
        return R_AUTHALIC ** 2 * math.radians(self.pixel_size) * np.abs(np.sin(np.radians(top)) - np.sin(np.radians(bot))) / 1e6


def build_grid(S, bounds_lonlat=None, enforce_limit=True, projected_bounds=None) -> RegionGrid:
    crs = CRS.from_user_input(S.grid.crs); res = float(S.grid.pixel_size)
    bounds_lonlat = tuple(bounds_lonlat or S.processing_bounds_lonlat)
    w, s, e, n = bounds_lonlat
    if projected_bounds is not None:
        xs, ys = [projected_bounds[0], projected_bounds[2]], [projected_bounds[1], projected_bounds[3]]
    elif S.grid.crs.upper() == "EPSG:4326": xs, ys = [w, e], [s, n]
    else:
        tr = Transformer.from_crs(4326, crs, always_xy=True); pts = [tr.transform(x, y) for x in (w, e) for y in (s, n)]
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    ox, oy = map(float, S.grid.origin_m)
    x0 = ox + math.floor((min(xs) - ox) / res + 1e-9) * res; x1 = ox + math.ceil((max(xs) - ox) / res - 1e-9) * res
    y0 = oy + math.floor((min(ys) - oy) / res + 1e-9) * res; y1 = oy + math.ceil((max(ys) - oy) / res - 1e-9) * res
    W, H = round((x1 - x0) / res), round((y1 - y0) / res)
    if enforce_limit and W * H > S.limits.max_region_pixels:
        raise GridError(f"region is {W}x{H} = {W*H:,} px, above limits.max_region_pixels ({S.limits.max_region_pixels:,}). Use a larger pixel_size or smaller size_km.")
    return RegionGrid(S.grid.crs, from_origin(x0, y1, res, res), W, H, res, crs.is_geographic, bounds_lonlat,
                      str(S.grid.version), tuple(S.grid.origin_m), float(S.grid.cell_size_m))


def build_national_grid(S) -> RegionGrid:
    """Index the supported India domain without allocating its raster pixels."""
    from .boundaries import load_india_geometry
    boundary = load_india_geometry(S.boundary_path)
    # Densify the geographic envelope edges before transforming. Four corners
    # alone can understate extrema under a curved projection.
    w, s, e, n = boundary.bounds
    if S.grid.crs.upper() == "EPSG:4326":
        projected = (w, s, e, n)
    else:
        tr = Transformer.from_crs(4326, S.grid.crs, always_xy=True)
        projected = tr.transform_bounds(w, s, e, n, densify_pts=1000)
    grid = build_grid(S, boundary.bounds, enforce_limit=False, projected_bounds=projected)
    return RegionGrid(grid.crs, grid.transform, grid.width, grid.height, grid.pixel_size, grid.geographic,
                      tuple(boundary.bounds), grid.version, grid.origin_m, grid.cell_size_m)


def build_cell_grid(S, x_index: int, y_index: int) -> RegionGrid:
    """Canonical 100 x 100 raster window for a versioned 1 km cell."""
    from rasterio.transform import from_origin
    from pyproj import Transformer
    ox, oy = map(float, S.grid.origin_m); size = float(S.grid.cell_size_m); res = float(S.grid.pixel_size)
    if size % res: raise GridError("cell_size_m must be an integer multiple of pixel_size")
    x0, y0 = ox + x_index * size, oy + y_index * size
    width = height = int(size / res)
    transform = from_origin(x0, y0 + size, res, res)
    inv = Transformer.from_crs(S.grid.crs, 4326, always_xy=True)
    corners = [inv.transform(x, y) for x, y in ((x0, y0), (x0 + size, y0), (x0 + size, y0 + size), (x0, y0 + size))]
    bounds = (min(p[0] for p in corners), min(p[1] for p in corners), max(p[0] for p in corners), max(p[1] for p in corners))
    return RegionGrid(S.grid.crs, transform, width, height, res, False, bounds,
                      str(S.grid.version), tuple(S.grid.origin_m), size)
