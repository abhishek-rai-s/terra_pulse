"""Drainage lines derived from persisted D8 flow and contributing-area grids."""
from __future__ import annotations

import json
import math
import os
from collections import deque
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.features import geometry_mask
from shapely import transform as transform_geometry
from shapely.geometry import LineString, Point, mapping


def upstream_cells(downstream, valid, outlet, check_cancel=lambda: None):
    """Find all valid cells draining to the outlet, including the outlet."""
    if downstream.ndim != 2 or downstream.shape != valid.shape:
        raise ValueError("Runoff grids have incompatible dimensions")
    height, width = downstream.shape
    target, mask = downstream.ravel(), valid.ravel()
    if not isinstance(outlet, (int, np.integer)) or isinstance(outlet, (bool, np.bool_)) or not 0 <= outlet < target.size or not mask[outlet]:
        raise ValueError("Catchment outlet is not a valid grid cell")
    selected = np.zeros(target.size, dtype=bool)
    stack = [int(outlet)]
    visited = 0
    while stack:
        cell = stack.pop()
        if selected[cell]:
            raise ValueError("D8 catchment network contains a cycle")
        selected[cell] = True
        row, col = divmod(cell, width)
        for dr in (-1, 0, 1):
            for dc in (-1, 0, 1):
                if not (dr or dc):
                    continue
                nr, nc = row + dr, col + dc
                if 0 <= nr < height and 0 <= nc < width:
                    neighbor = nr * width + nc
                    if mask[neighbor] and target[neighbor] == cell:
                        stack.append(neighbor)
        visited += 1
        if visited % 4096 == 0:
            check_cancel()
    check_cancel()
    return selected.reshape(downstream.shape)


def extract_runoff(downstream, area, valid, transform, crs, aoi, threshold_km2, check_cancel=lambda: None):
    """Join qualifying links into non-overlapping longest-branch corridors."""
    if downstream.ndim != 2 or downstream.shape != area.shape or area.shape != valid.shape:
        raise ValueError("Runoff grids have incompatible dimensions")
    if not math.isfinite(threshold_km2) or threshold_km2 <= 0:
        raise ValueError("Runoff threshold must be finite and greater than zero")
    width = area.shape[1]
    size = area.size
    target = downstream.ravel()
    qualified = (valid & np.isfinite(area) & (area >= threshold_km2)).ravel()
    sources = np.flatnonzero(qualified & (target >= 0))
    if np.any(target[sources] >= size):
        raise ValueError("D8 grid contains an invalid downstream index")
    sources = sources[qualified[target[sources]]]
    source_rows, source_cols = np.divmod(sources, width)
    target_rows, target_cols = np.divmod(target[sources], width)
    if np.any(np.maximum(abs(source_rows - target_rows), abs(source_cols - target_cols)) != 1):
        raise ValueError("D8 grid contains a non-adjacent downstream cell")
    incoming = np.bincount(target[sources], minlength=size)
    largest_inflow = np.zeros(size, dtype=np.float64)
    np.maximum.at(largest_inflow, target[sources], area.ravel()[sources])
    outgoing = np.zeros(size, dtype=bool)
    outgoing[sources] = True
    starts = sources[incoming[sources] != 1]
    project = Transformer.from_crs(4326, crs, always_xy=True)
    inverse = Transformer.from_crs(crs, 4326, always_xy=True)
    projected_aoi = transform_geometry(
        aoi, lambda coords: np.column_stack(project.transform(coords[:, 0], coords[:, 1]))
    )
    segments = {}
    traversed = 0
    for number, start in enumerate(starts):
        if number % 256 == 0:
            check_cancel()
        indices = [int(start)]
        current = int(start)
        while outgoing[current]:
            current = int(target[current])
            indices.append(current)
            traversed += 1
            if traversed % 4096 == 0:
                check_cancel()
            if traversed > len(sources):
                raise ValueError("D8 runoff network contains a cycle")
            if incoming[current] != 1:
                break
        if len(indices) < 2:
            continue
        points = [transform @ (index % width + 0.5, index // width + 0.5) for index in indices]
        line = LineString(points)
        clipped = line.intersection(projected_aoi)
        parts = [clipped] if clipped.geom_type == "LineString" else [
            part for part in getattr(clipped, "geoms", ()) if part.geom_type == "LineString" and part.length > 0
        ]
        parts = [part for part in parts if part.length > 0]
        last_index = None
        if parts:
            for position in range(len(indices) - 2, -1, -1):
                if LineString(points[position:position + 2]).intersection(projected_aoi).length > 0:
                    last_index = indices[position + 1]
                    break
        segments[int(start)] = (current, sum(part.length for part in parts), last_index, indices)
    if traversed != len(sources):
        raise ValueError("D8 runoff network contains a cycle")
    remaining = incoming.copy()
    longest = np.zeros(size, dtype=np.float64)
    best_incoming = np.full(size, -1, dtype=np.int64)
    queue = deque(int(start) for start in starts if incoming[start] == 0)
    best_length, best_outlet = 0.0, None
    processed = 0
    while queue:
        start = queue.popleft()
        current, inside_length, last_index, _indices = segments[start]
        distance = longest[start] + inside_length
        if last_index is not None and distance > best_length:
            best_length, best_outlet = distance, last_index
        if best_incoming[current] < 0 or distance > longest[current]:
            longest[current] = distance
            best_incoming[current] = start
        remaining[current] -= 1
        if remaining[current] == 0 and outgoing[current]:
            queue.append(current)
        processed += 1
        if processed % 4096 == 0:
            check_cancel()
    if processed != len(segments):
        raise ValueError("D8 runoff network contains a cycle")

    features = []
    for number, start in enumerate(starts[incoming[starts] == 0]):
        if number % 256 == 0:
            check_cancel()
        segment_start = int(start)
        indices = []
        while True:
            current, _length, _last_index, segment_indices = segments[segment_start]
            indices.extend(segment_indices if not indices else segment_indices[1:])
            if not outgoing[current] or best_incoming[current] != segment_start:
                break
            segment_start = current
        points = [transform @ (index % width + 0.5, index // width + 0.5) for index in indices]
        line = LineString(points)
        clipped = line.intersection(projected_aoi)
        parts = [clipped] if clipped.geom_type == "LineString" else [
            part for part in getattr(clipped, "geoms", ()) if part.geom_type == "LineString"
        ]
        parts = [part for part in parts if part.length > 0]
        if not parts:
            continue
        if len(features) >= 100000:
            raise ValueError("Runoff network is too dense to display; choose a smaller AOI")
        geographic = [transform_geometry(
            part, lambda coords: np.column_stack(inverse.transform(coords[:, 0], coords[:, 1]))
        ) for part in parts]
        geometry = mapping(geographic[0]) if len(geographic) == 1 else {
            "type": "MultiLineString", "coordinates": [mapping(part)["coordinates"] for part in geographic],
        }
        features.append({
            "type": "Feature", "geometry": geometry,
            "properties": {
                "id": f"{int(start)}-{current}",
                "downstream_index": current,
                "contributing_area_km2": float(area.ravel()[current]),
                "length_km": line.length / 1000,
                "aoi_length_km": sum(part.length for part in parts) / 1000,
            },
        })

    confluences = []
    merge_nodes = np.flatnonzero(incoming >= 2)
    for number, node in enumerate(merge_nodes):
        if number % 4096 == 0:
            check_cancel()
        row, col = divmod(int(node), width)
        x, y = transform * (col + 0.5, row + 0.5)
        if not projected_aoi.covers(Point(x, y)):
            continue
        longitude, latitude = inverse.transform(x, y)
        confluences.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [longitude, latitude]},
            "properties": {
                "downstream_index": int(node),
                "downstream_value": float(area.ravel()[node]),
                "significance": float(largest_inflow[node]),
                "inflowing_cells": int(incoming[node]),
            },
        })

    longest_corridor = None
    if best_outlet is not None:
        aoi_mask = geometry_mask([mapping(projected_aoi)], area.shape, transform, invert=True).ravel()
        upstream = upstream_cells(downstream, valid, best_outlet, check_cancel).ravel()
        aoi_cells = int(np.count_nonzero(upstream & aoi_mask))
        pixel_area = abs(transform.a * transform.e - transform.b * transform.d)
        longest_corridor = {
            "aoi_length_km": float(best_length / 1000),
            "upstream_aoi_area_km2": aoi_cells * pixel_area / 1e6,
        }
    check_cancel()
    return {
        "type": "FeatureCollection",
        "features": features,
        "confluences": confluences,
        "corridor_length_distribution": corridor_length_distribution(features),
        "threshold_km2": threshold_km2,
        "qualified_cells": int(qualified.sum()),
        "longest_corridor": longest_corridor,
        "network_method": "longest_branch_aoi_v1",
    }


def corridor_length_distribution(features):
    corridors = []
    for feature in features:
        properties = feature.get("properties", {})
        length = properties.get("aoi_length_km")
        area = properties.get("contributing_area_km2")
        if isinstance(length, (int, float)) and math.isfinite(length) and length > 0:
            corridors.append((float(length), float(area) if isinstance(area, (int, float)) and
                              math.isfinite(area) and area > 0 else None))
    if not corridors:
        return {
            "binning": "log_length_v1",
            "length_basis": "aoi_length_km",
            "corridor_count": 0,
            "min_length_km": None,
            "max_length_km": None,
            "min_catchment_area_km2": None,
            "max_catchment_area_km2": None,
            "bins": [],
        }

    minimum = min(length for length, _area in corridors)
    maximum = max(length for length, _area in corridors)
    area_values = [area for _length, area in corridors if area is not None]
    if minimum == maximum:
        bins = [(minimum, maximum, corridors)]
    else:
        bin_count = min(12, max(4, math.ceil(math.sqrt(len(corridors)))))
        log_minimum, log_maximum = math.log(minimum), math.log(maximum)
        bins = []
        for index in range(bin_count):
            start = math.exp(log_minimum + (log_maximum - log_minimum) * index / bin_count)
            end = maximum if index == bin_count - 1 else math.exp(
                log_minimum + (log_maximum - log_minimum) * (index + 1) / bin_count
            )
            bins.append((start, end, []))
        for corridor in corridors:
            index = min(bin_count - 1, int((math.log(corridor[0]) - log_minimum) /
                                           (log_maximum - log_minimum) * bin_count))
            bins[index][2].append(corridor)

    result_bins = []
    for index, (start, end, items) in enumerate(bins):
        bin_areas = sorted(area for _length, area in items if area is not None)
        middle = len(bin_areas) // 2
        median_area = None if not bin_areas else bin_areas[middle] if len(bin_areas) % 2 else (bin_areas[middle - 1] + bin_areas[middle]) / 2
        result_bins.append({
            "index": index,
            "start_km": start,
            "end_km": end,
            "center_km": math.sqrt(start * end),
            "corridor_count": len(items),
            "median_catchment_area_km2": median_area,
        })
    return {
        "binning": "log_length_v1",
        "length_basis": "aoi_length_km",
        "corridor_count": len(corridors),
        "min_length_km": minimum,
        "max_length_km": maximum,
        "min_catchment_area_km2": min(area_values) if area_values else None,
        "max_catchment_area_km2": max(area_values) if area_values else None,
        "bins": result_bins,
    }


def contributing_area_distribution(values, include_value=None):
    minimum, maximum = float(np.min(values)), float(np.max(values))
    q1, median, q3, p90 = np.percentile(values, [25, 50, 75, 90])
    axis_min = min(minimum, include_value) if include_value is not None else minimum
    axis_max = max(maximum, include_value) if include_value is not None else maximum
    if axis_min == axis_max:
        bins = [{"start": minimum, "end": maximum, "count": int(values.size)}]
    else:
        edges = np.geomspace(axis_min, axis_max, 25)
        edges[0], edges[-1] = axis_min, axis_max
        counts, _ = np.histogram(values, bins=edges)
        bins = [{"start": float(edges[i]), "end": float(edges[i + 1]), "count": int(count)}
                for i, count in enumerate(counts)]
    return {
        "binning": "log_v1", "min": axis_min, "max": axis_max, "count": int(values.size),
        "mean": float(np.mean(values, dtype=np.float64)),
        "q1": float(q1), "median": float(median), "q3": float(q3), "p90": float(p90),
        "bins": bins,
    }


def build_runoff(output_dir, geometry, threshold_km2, job_id, check_cancel=lambda: None):
    output_dir = Path(output_dir)
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))
    rasters = result.get("rasters", {})
    if "downstream_index" not in rasters or "contributing_area_km2" not in rasters:
        raise ValueError("Saved D8 grids are unavailable; rerun the terrain analysis")
    with rasterio.open(output_dir / rasters["downstream_index"]) as flow, \
            rasterio.open(output_dir / rasters["contributing_area_km2"]) as contributing:
        if (flow.shape != contributing.shape or flow.transform != contributing.transform
                or flow.crs != contributing.crs or flow.crs is None or not flow.crs.is_projected):
            raise ValueError("Saved D8 and contributing-area grids are not aligned in a projected CRS")
        downstream = flow.read(1)
        area = contributing.read(1)
        valid = (contributing.read_masks(1) > 0) & np.isfinite(area)
        threshold_method = "explicit"
        distribution = None
        if threshold_km2 is None:
            values = area[valid]
            if not values.size or np.any(values <= 0):
                raise ValueError("Contributing-area grid has no valid positive values")
            check_cancel()
            distribution = contributing_area_distribution(values)
            threshold_km2 = distribution["p90"]
            threshold_method = "context_p90_v1"
        result = extract_runoff(downstream, area, valid, flow.transform, flow.crs,
                                geometry, threshold_km2, check_cancel)
        result["threshold_method"] = threshold_method
        if distribution is not None:
            result["contributing_area_distribution"] = distribution
    directory = output_dir / "runoff"
    directory.mkdir(exist_ok=True)
    path = directory / f"{job_id}.geojson"
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
        check_cancel()
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
