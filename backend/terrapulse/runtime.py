"""Sparse national analysis runtime for API and worker processes."""
from .grid import build_national_grid
from .spatial_cache import CellRasterStore


def analysis_runtime(settings, db):
    settings.load_india_boundary()
    grid = build_national_grid(settings)
    return grid, CellRasterStore(settings, db, grid), "sparse"
