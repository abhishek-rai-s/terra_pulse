"""Numerical terrain products on a single projected raster grid."""
from __future__ import annotations

from collections import deque
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import heapq
import math

import numpy as np
from affine import Affine
from shapely.geometry import LineString
from shapely.ops import linemerge, unary_union


class TerrainProcessingError(RuntimeError):
    pass


def horn_slope(elevation: np.ndarray, valid: np.ndarray, pixel_size: float) -> np.ndarray:
    if elevation.shape != valid.shape or elevation.ndim != 2 or pixel_size <= 0:
        raise ValueError("elevation, valid mask, and pixel size are incompatible")
    slope = np.full(elevation.shape, np.nan, dtype=np.float32)
    if min(elevation.shape) < 3:
        return slope

    valid = valid & np.isfinite(elevation)
    z = elevation.astype(np.float64, copy=False)
    center_valid = valid[1:-1, 1:-1]
    neighborhood_valid = (
        valid[:-2, :-2] & valid[:-2, 1:-1] & valid[:-2, 2:]
        & valid[1:-1, :-2] & valid[1:-1, 1:-1] & valid[1:-1, 2:]
        & valid[2:, :-2] & valid[2:, 1:-1] & valid[2:, 2:]
    )
    usable = center_valid & neighborhood_valid
    dz_dx = (
        z[:-2, 2:] + 2 * z[1:-1, 2:] + z[2:, 2:]
        - z[:-2, :-2] - 2 * z[1:-1, :-2] - z[2:, :-2]
    ) / (8 * pixel_size)
    dz_dy = (
        z[2:, :-2] + 2 * z[2:, 1:-1] + z[2:, 2:]
        - z[:-2, :-2] - 2 * z[:-2, 1:-1] - z[:-2, 2:]
    ) / (8 * pixel_size)
    interior = np.degrees(np.arctan(np.hypot(dz_dx, dz_dy)))
    target = slope[1:-1, 1:-1]
    target[usable] = interior[usable]
    return slope


def hillshade(elevation: np.ndarray, valid: np.ndarray, pixel_size: float) -> np.ndarray:
    """Return visual illumination from a northwest light at 45 degrees altitude."""
    if elevation.shape != valid.shape or elevation.ndim != 2 or not math.isfinite(pixel_size) or pixel_size <= 0:
        raise ValueError("elevation, valid mask, and pixel size are incompatible")
    output = np.full(elevation.shape, np.nan, dtype=np.float32)
    if min(elevation.shape) < 3:
        return output
    valid = valid & np.isfinite(elevation)
    z = elevation.astype(np.float64, copy=False)
    usable = (
        valid[:-2, :-2] & valid[:-2, 1:-1] & valid[:-2, 2:]
        & valid[1:-1, :-2] & valid[1:-1, 1:-1] & valid[1:-1, 2:]
        & valid[2:, :-2] & valid[2:, 1:-1] & valid[2:, 2:]
    )
    east = (z[:-2, 2:] + 2 * z[1:-1, 2:] + z[2:, 2:]
            - z[:-2, :-2] - 2 * z[1:-1, :-2] - z[2:, :-2]) / (8 * pixel_size)
    north = -(z[2:, :-2] + 2 * z[2:, 1:-1] + z[2:, 2:]
              - z[:-2, :-2] - 2 * z[:-2, 1:-1] - z[:-2, 2:]) / (8 * pixel_size)
    azimuth = math.radians(315)
    altitude = math.radians(45)
    light = (math.sin(altitude) - math.cos(altitude) *
             (east * math.sin(azimuth) + north * math.cos(azimuth))) / np.sqrt(1 + east**2 + north**2)
    output[1:-1, 1:-1][usable] = np.clip(light[usable], 0, 1)
    return output


def priority_flood(elevation: np.ndarray, valid: np.ndarray, epsilon: float = 1e-4) -> np.ndarray:
    """Fill depressions to adjacent outlets; preserve NoData as a barrier."""
    if elevation.shape != valid.shape or elevation.ndim != 2 or epsilon <= 0:
        raise ValueError("elevation, valid mask, and epsilon are incompatible")
    height, width = elevation.shape
    valid = valid & np.isfinite(elevation)
    if not valid.any():
        raise TerrainProcessingError("No valid terrain cells are available for conditioning")
    filled = elevation.astype(np.float64, copy=True)
    visited = np.zeros(valid.shape, dtype=bool)
    heap: list[tuple[float, int, int]] = []

    for row, col in zip(*np.nonzero(valid)):
        if row == 0 or col == 0 or row == height - 1 or col == width - 1:
            is_outlet = True
        else:
            is_outlet = not (
                valid[row - 1, col - 1] and valid[row - 1, col] and valid[row - 1, col + 1]
                and valid[row, col - 1] and valid[row, col + 1]
                and valid[row + 1, col - 1] and valid[row + 1, col] and valid[row + 1, col + 1]
            )
        if is_outlet:
            visited[row, col] = True
            heapq.heappush(heap, (filled[row, col], int(row), int(col)))

    while heap:
        level, row, col = heapq.heappop(heap)
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if dr == 0 and dc == 0:
                    continue
                nr, nc = row + dr, col + dc
                if nr < 0 or nc < 0 or nr >= height or nc >= width or visited[nr, nc] or not valid[nr, nc]:
                    continue
                visited[nr, nc] = True
                filled[nr, nc] = max(filled[nr, nc], level + epsilon)
                heapq.heappush(heap, (filled[nr, nc], nr, nc))

    if not np.array_equal(visited, valid):
        raise TerrainProcessingError("Hydrological conditioning could not reach every valid terrain cell")
    filled[~valid] = np.nan
    return filled.astype(np.float32)


def d8_flow_accumulation(
    conditioned: np.ndarray,
    valid: np.ndarray,
    pixel_width: float,
    pixel_height: float,
) -> tuple[np.ndarray, np.ndarray]:
    """Return downstream flat indices and contributing cell counts, including self."""
    if conditioned.shape != valid.shape or conditioned.ndim != 2:
        raise ValueError("conditioned raster and valid mask are incompatible")
    if pixel_width <= 0 or pixel_height <= 0:
        raise ValueError("pixel dimensions must be positive")

    height, width = conditioned.shape
    valid = valid & np.isfinite(conditioned)
    downstream = np.full(conditioned.size, -1, dtype=np.int64)
    indegree = np.zeros(conditioned.size, dtype=np.int32)
    flat = conditioned.ravel()
    mask = valid.ravel()
    distances = {
        (dr, dc): math.hypot(dr * pixel_height, dc * pixel_width)
        for dr in (-1, 0, 1) for dc in (-1, 0, 1) if dr or dc
    }

    for row, col in zip(*np.nonzero(valid)):
        source = row * width + col
        best_drop = 0.0
        target = -1
        for (dr, dc), distance in distances.items():
            nr, nc = row + dr, col + dc
            if nr < 0 or nc < 0 or nr >= height or nc >= width or not valid[nr, nc]:
                continue
            neighbor = nr * width + nc
            drop = (flat[source] - flat[neighbor]) / distance
            if drop > best_drop:
                best_drop, target = drop, neighbor
        downstream[source] = target
        if target >= 0:
            indegree[target] += 1

    accumulation = np.zeros(conditioned.size, dtype=np.int64)
    accumulation[mask] = 1
    queue = deque(np.flatnonzero(mask & (indegree == 0)).tolist())
    processed = 0
    while queue:
        source = queue.popleft()
        processed += 1
        target = downstream[source]
        if target >= 0:
            accumulation[target] += accumulation[source]
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(int(target))
    if processed != int(mask.sum()):
        raise TerrainProcessingError("D8 flow network contains a cycle")

    return downstream.reshape(conditioned.shape), accumulation.reshape(conditioned.shape)


def topographic_wetness(
    accumulation: np.ndarray,
    slope_degrees: np.ndarray,
    valid: np.ndarray,
    cell_width: float,
    minimum_slope_degrees: float = 0.1,
) -> np.ndarray:
    if accumulation.shape != slope_degrees.shape or accumulation.shape != valid.shape:
        raise ValueError("accumulation, slope, and valid mask must have the same shape")
    if cell_width <= 0 or minimum_slope_degrees <= 0 or minimum_slope_degrees >= 90:
        raise ValueError("TWI cell width or minimum slope is invalid")
    output = np.full(accumulation.shape, np.nan, dtype=np.float32)
    usable = valid & np.isfinite(slope_degrees) & (accumulation > 0)
    beta = np.radians(np.maximum(slope_degrees[usable], minimum_slope_degrees))
    specific_area = accumulation[usable].astype(np.float64) * cell_width
    output[usable] = np.log(specific_area / np.tan(beta)).astype(np.float32)
    return output


def median_mad_thresholds(values: np.ndarray) -> dict:
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        raise TerrainProcessingError("No valid values are available for threshold calculation")
    median = float(np.median(finite))
    mad = float(np.median(np.abs(finite - median)))
    robust_sd = 1.4826 * mad
    return {
        "method": "median_mad_fixed_v2",
        "median": median,
        "mad": mad,
        "robust_sd": robust_sd,
        "scale": 1.4826,
        "thresholds": [median - robust_sd, median, median + robust_sd],
        "uniform": bool(np.all(finite == finite[0])),
    }


def twi_classes(values: np.ndarray, thresholds: list[float]) -> np.ndarray:
    if len(thresholds) != 3 or not all(math.isfinite(value) for value in thresholds):
        raise ValueError("TWI requires three finite, ordered thresholds")
    low, high, very_high = thresholds
    if not low <= high <= very_high:
        raise ValueError("TWI thresholds must be ordered")
    output = np.full(values.shape, -1, dtype=np.int8)
    valid = np.isfinite(values)
    output[valid] = np.where(
        values[valid] < low, 0,
        np.where(values[valid] < high, 1,
                 np.where(values[valid] <= very_high, 2, 3)),
    )
    return output


def slope_classes(values: np.ndarray) -> np.ndarray:
    output = np.full(values.shape, -1, dtype=np.int8)
    valid = np.isfinite(values)
    thresholds = np.degrees(np.arctan(np.array([1, 3, 8, 15, 30]) / 100))
    output[valid] = np.digitize(values[valid], thresholds[:-1], right=False) + (values[valid] > thresholds[-1])
    return output


def area_weighted_statistics(values: np.ndarray, mask: np.ndarray, row_area_m2: np.ndarray) -> dict:
    if values.shape != mask.shape or values.ndim != 2 or row_area_m2.shape != (values.shape[0],):
        raise ValueError("values, mask, and row area are incompatible")
    valid = mask & np.isfinite(values)
    if not valid.any():
        return {"count": 0, "area_km2": 0.0, "min": None, "max": None, "mean": None, "median": None}
    weights = np.broadcast_to(row_area_m2[:, None], values.shape)[valid]
    samples = values[valid].astype(np.float64)
    order = np.argsort(samples)
    sorted_values, sorted_weights = samples[order], weights[order]
    median_index = np.searchsorted(np.cumsum(sorted_weights), sorted_weights.sum() / 2, side="left")
    return {
        "count": int(valid.sum()),
        "area_km2": float(weights.sum() / 1e6),
        "min": float(samples.min()),
        "max": float(samples.max()),
        "mean": float(np.average(samples, weights=weights)),
        "median": float(sorted_values[min(median_index, len(sorted_values) - 1)]),
    }


def area_weighted_histogram(
    values: np.ndarray,
    mask: np.ndarray,
    row_area_m2: np.ndarray,
    bins: int = 20,
) -> list[dict]:
    if values.shape != mask.shape or values.ndim != 2 or row_area_m2.shape != (values.shape[0],) or bins < 1:
        raise ValueError("values, mask, row area, and bin count are incompatible")
    valid = mask & np.isfinite(values)
    if not valid.any():
        return []
    samples = values[valid].astype(np.float64)
    weights = np.broadcast_to(row_area_m2[:, None], values.shape)[valid]
    minimum, maximum = float(samples.min()), float(samples.max())
    if minimum == maximum:
        edges = np.linspace(minimum - 0.5, maximum + 0.5, bins + 1)
    else:
        edges = np.linspace(minimum, maximum, bins + 1)
    areas, _ = np.histogram(samples, bins=edges, weights=weights)
    return [
        {
            "start": float(edges[index]),
            "end": float(edges[index + 1]),
            "center": float((edges[index] + edges[index + 1]) / 2),
            "area_km2": float(areas[index] / 1e6),
        }
        for index in range(bins)
    ]


def class_area_statistics(classes: np.ndarray, mask: np.ndarray, row_area_m2: np.ndarray, labels: list[str]) -> list[dict]:
    if classes.shape != mask.shape or row_area_m2.shape != (classes.shape[0],):
        raise ValueError("classes, mask, and row area are incompatible")
    area = np.broadcast_to(row_area_m2[:, None], classes.shape)
    total = float(area[mask & (classes >= 0)].sum())
    output = []
    for code, label in enumerate(labels):
        selected = mask & (classes == code)
        class_area = float(area[selected].sum())
        output.append({
            "class": label,
            "area_km2": class_area / 1e6,
            "percentage": class_area / total * 100 if total else 0.0,
        })
    return output


def contour_lines(
    elevation: np.ndarray,
    valid: np.ndarray,
    transform: Affine,
    interval: float,
    max_levels: int = 5000,
    level_range: tuple[float, float] | None = None,
) -> list[tuple[float, LineString]]:
    if elevation.shape != valid.shape or elevation.ndim != 2 or not math.isfinite(interval) or interval <= 0:
        raise ValueError("contour input or interval is invalid")
    valid_values = elevation[valid & np.isfinite(elevation)]
    if valid_values.size == 0:
        return []
    if level_range is None:
        minimum, maximum = float(valid_values.min()), float(valid_values.max())
    else:
        minimum, maximum = level_range
        if not math.isfinite(minimum) or not math.isfinite(maximum) or minimum > maximum:
            raise ValueError("contour level range is invalid")
    decimal_interval = Decimal(str(interval))
    first = int((Decimal(str(minimum)) / decimal_interval).to_integral_value(rounding=ROUND_CEILING))
    last = int((Decimal(str(maximum)) / decimal_interval).to_integral_value(rounding=ROUND_FLOOR))
    if last - first + 1 > max_levels:
        raise TerrainProcessingError("Contour interval would create too many lines; increase the interval")
    levels = np.array([float(index * decimal_interval) for index in range(first, last + 1)])

    height, width = elevation.shape
    segments_by_level: dict[float, list[LineString]] = {}
    edge_pairs = ((0, 1), (1, 2), (2, 3), (3, 0))
    for row in range(height - 1):
        for col in range(width - 1):
            corners = (
                (row, col), (row, col + 1),
                (row + 1, col + 1), (row + 1, col),
            )
            if not all(valid[r, c] and np.isfinite(elevation[r, c]) for r, c in corners):
                continue
            corner_values = [float(elevation[r, c]) for r, c in corners]
            low, high = min(corner_values), max(corner_values)
            for level in levels[(levels > low) & (levels <= high)]:
                crossings = []
                for start, end in edge_pairs:
                    a, b = corner_values[start], corner_values[end]
                    if (a < level <= b) or (b < level <= a):
                        fraction = (level - a) / (b - a)
                        r0, c0 = corners[start]
                        r1, c1 = corners[end]
                        col_at = c0 + (c1 - c0) * fraction
                        row_at = r0 + (r1 - r0) * fraction
                        crossings.append(transform @ (col_at + 0.5, row_at + 0.5))
                if len(crossings) == 2:
                    segments_by_level.setdefault(float(level), []).append(LineString(crossings))
                elif len(crossings) == 4:
                    segments_by_level.setdefault(float(level), []).extend(
                        (LineString(crossings[:2]), LineString(crossings[2:]))
                    )
    contours = []
    for level, segments in segments_by_level.items():
        merged = linemerge(unary_union(segments))
        if merged.geom_type == "LineString":
            contours.append((level, merged))
        else:
            contours.extend((level, geometry) for geometry in merged.geoms if geometry.geom_type == "LineString")
    return contours
