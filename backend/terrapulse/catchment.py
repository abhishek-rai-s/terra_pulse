"""Cell-based contributing areas for the existing D8 corridor network."""
from __future__ import annotations

import json
import logging
from collections import deque
from functools import lru_cache
from pathlib import Path

import numpy as np
import rasterio
from pyproj import Transformer
from rasterio.features import geometry_mask, rasterize, shapes
from rasterio.warp import Resampling, reproject
from shapely import transform as transform_geometry, union_all
from shapely.geometry import LineString, mapping, shape

log = logging.getLogger("terrapulse.catchment")


def corridor_cells(downstream, valid, start, end):
    """Reconstruct a corridor using its saved start and end D8 cell indices."""
    if downstream.ndim != 2 or downstream.shape != valid.shape:
        raise ValueError("D8 grid and valid mask have incompatible dimensions")
    flat, mask = downstream.ravel(), valid.ravel()
    if not (0 <= start < flat.size and 0 <= end < flat.size and mask[start] and mask[end]):
        raise ValueError("Corridor references an invalid D8 cell")
    cells, seen = [], set()
    current = start
    width = downstream.shape[1]
    while True:
        if current in seen:
            raise ValueError("D8 corridor contains a cycle")
        seen.add(current)
        cells.append(current)
        if current == end:
            return np.asarray(cells, dtype=np.int64)
        target = int(flat[current])
        if target < 0 or target >= flat.size or not mask[target]:
            raise ValueError("Corridor leaves the valid D8 grid before its endpoint")
        row, col = divmod(current, width)
        next_row, next_col = divmod(target, width)
        if max(abs(row - next_row), abs(col - next_col)) != 1:
            raise ValueError("D8 corridor contains a non-adjacent downstream cell")
        current = target


def contributing_cells(downstream, valid, targets):
    """Return the union of cells draining to any target, without double counting."""
    if downstream.ndim != 2 or downstream.shape != valid.shape:
        raise ValueError("D8 grid and valid mask have incompatible dimensions")
    flat, mask = downstream.ravel(), valid.ravel()
    seeds = np.asarray(targets)
    if seeds.ndim != 1 or not np.issubdtype(seeds.dtype, np.integer) or not seeds.size:
        raise ValueError("Catchment requires valid corridor target cells")
    if np.any(seeds < 0) or np.any(seeds >= flat.size) or not np.all(mask[seeds]):
        raise ValueError("Catchment target is not a valid D8 cell")

    height, width = downstream.shape
    sources = np.flatnonzero(mask & (flat >= 0))
    if np.any(flat[mask] < -1) or np.any(flat[sources] >= flat.size):
        raise ValueError("D8 grid contains an invalid downstream index")
    rows, cols = np.divmod(sources, width)
    target_rows, target_cols = np.divmod(flat[sources], width)
    if np.any(np.maximum(abs(rows - target_rows), abs(cols - target_cols)) != 1):
        raise ValueError("D8 grid contains a non-adjacent downstream cell")
    selected = np.zeros(flat.size, dtype=bool)
    selected[seeds] = True
    stack = list(np.unique(seeds))
    while stack:
        cell = int(stack.pop())
        row, col = divmod(cell, width)
        for nr in range(max(0, row - 1), min(height, row + 2)):
            for nc in range(max(0, col - 1), min(width, col + 2)):
                neighbor = nr * width + nc
                if neighbor != cell and mask[neighbor] and flat[neighbor] == cell and not selected[neighbor]:
                    selected[neighbor] = True
                    stack.append(neighbor)

    cells = np.flatnonzero(selected)
    next_cells = flat[cells]
    internal = (next_cells >= 0) & (next_cells < flat.size)
    internal[internal] &= selected[next_cells[internal]]
    incoming = np.bincount(next_cells[internal], minlength=flat.size)
    queue = deque(cells[incoming[cells] == 0].tolist())
    processed = 0
    while queue:
        cell = queue.popleft()
        processed += 1
        target = int(flat[cell])
        if 0 <= target < flat.size and selected[target]:
            incoming[target] -= 1
            if incoming[target] == 0:
                queue.append(target)
    if processed != len(cells):
        raise ValueError("D8 catchment network contains a cycle")
    return selected.reshape(downstream.shape)


def contributing_cell_counts(downstream, valid):
    """Count all valid upstream cells for each D8 cell."""
    if downstream.ndim != 2 or downstream.shape != valid.shape:
        raise ValueError("D8 grid and valid mask have incompatible dimensions")
    flat, mask = downstream.ravel(), valid.ravel()
    sources = np.flatnonzero(mask & (flat >= 0))
    if np.any(flat[mask] < -1) or np.any(flat[sources] >= flat.size):
        raise ValueError("D8 grid contains an invalid downstream index")
    rows, cols = np.divmod(sources, downstream.shape[1])
    target_rows, target_cols = np.divmod(flat[sources], downstream.shape[1])
    if np.any(np.maximum(abs(rows - target_rows), abs(cols - target_cols)) != 1):
        raise ValueError("D8 grid contains a non-adjacent downstream cell")
    sources = sources[mask[flat[sources]]]
    incoming = np.bincount(flat[sources], minlength=flat.size)
    counts = np.zeros(flat.size, dtype=np.int64)
    counts[mask] = 1
    queue = deque(np.flatnonzero(mask & (incoming == 0)).tolist())
    processed = 0
    while queue:
        cell = queue.popleft()
        processed += 1
        target = int(flat[cell])
        if target >= 0 and mask[target]:
            counts[target] += counts[cell]
            incoming[target] -= 1
            if incoming[target] == 0:
                queue.append(target)
    if processed != int(mask.sum()):
        raise ValueError("D8 catchment network contains a cycle")
    return counts.reshape(downstream.shape)


def _read_aligned(dataset, flow):
    if dataset.crs is None:
        raise ValueError("A terrain raster has no CRS")
    if dataset.shape == flow.shape and dataset.transform == flow.transform and dataset.crs == flow.crs:
        values = dataset.read(1, masked=True).astype(np.float64).filled(np.nan)
    else:
        values = np.full(flow.shape, np.nan, dtype=np.float64)
        source = dataset.read(1, masked=True).astype(np.float64).filled(np.nan)
        reproject(source=source, destination=values,
                  src_transform=dataset.transform, src_crs=dataset.crs, src_nodata=np.nan,
                  dst_transform=flow.transform, dst_crs=flow.crs, dst_nodata=np.nan,
                  resampling=Resampling.nearest)
    return values


def _clipped_edges(selected, valid, transform):
    height, width = selected.shape
    edges = []
    for row, col in zip(*np.nonzero(selected)):
        for dr, dc, a, b in (
            (-1, 0, (col, row), (col + 1, row)),
            (1, 0, (col, row + 1), (col + 1, row + 1)),
            (0, -1, (col, row), (col, row + 1)),
            (0, 1, (col + 1, row), (col + 1, row + 1)),
        ):
            nr, nc = row + dr, col + dc
            if nr < 0 or nr >= height or nc < 0 or nc >= width or not valid[nr, nc]:
                edges.append(LineString([transform @ a, transform @ b]))
    return union_all(edges) if edges else None


def _corridor_targets(flow, downstream, valid, area, feature, runoff_result, projected_aoi):
    feature_id = feature["properties"]["id"]
    try:
        start, end = (int(value) for value in feature_id.split("-"))
    except (ValueError, AttributeError) as exc:
        raise ValueError("Selected corridor does not have valid D8 endpoints") from exc
    if feature["properties"]["downstream_index"] != end:
        raise ValueError("Selected corridor endpoint does not match the saved network")
    path = corridor_cells(downstream, valid, start, end)
    if len(path) < 2:
        raise ValueError("Selected corridor has no D8 links")
    width = flow.width
    points = [flow.transform @ (int(cell) % width + 0.5, int(cell) // width + 0.5) for cell in path]
    full_line = LineString(points)
    visible_line = full_line.intersection(projected_aoi)
    if visible_line.is_empty or visible_line.length <= 0:
        raise ValueError("Selected corridor has no length within the analysis AOI")
    visible = rasterize([(mapping(visible_line), 1)], out_shape=flow.shape,
                        transform=flow.transform, all_touched=True).ravel().astype(bool)
    targets = path[visible[path]]

    # A terminal confluence belongs to the receiving corridor, not the tributary.
    end_row, end_col = divmod(end, width)
    incoming = sum(
        valid[row, col] and downstream[row, col] == end
        for row in range(max(0, end_row - 1), min(flow.height, end_row + 2))
        for col in range(max(0, end_col - 1), min(flow.width, end_col + 2))
        if (row, col) != (end_row, end_col)
    )
    next_cell = int(downstream.ravel()[end])
    receiving = (0 <= next_cell < downstream.size and valid.ravel()[next_cell] and
                 area.ravel()[next_cell] >= runoff_result["threshold_km2"])
    terminal_tributary = False
    if incoming > 1 and not receiving:
        ending_here = [item for item in runoff_result["features"]
                       if item.get("properties", {}).get("downstream_index") == end]
        if len(ending_here) > 1:
            longest = max(ending_here, key=lambda item: item["properties"]["aoi_length_km"])
            terminal_tributary = longest["properties"]["id"] != feature_id
    if incoming > 1 and (receiving or terminal_tributary):
        targets = targets[targets != end]
        if not len(targets) and visible[end]:
            targets = path[-2:-1]
    if not len(targets):
        raise ValueError("No visible corridor cells remain before its shared junction")
    return end, full_line, targets


def delineate_catchment(output_dir, feature_id, runoff_result, aoi):
    matches = [feature for feature in runoff_result["features"]
               if feature.get("properties", {}).get("id") == feature_id]
    if len(matches) != 1:
        raise ValueError("Selected runoff corridor is not in this result")
    output_dir = Path(output_dir)
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))
    rasters = result.get("rasters", {})
    required = ("downstream_index", "contributing_area_km2", "elevation_m", "slope_degrees")
    if any(name not in rasters for name in required):
        raise ValueError("Saved D8 or terrain grids are unavailable; rerun the terrain analysis")
    with rasterio.open(output_dir / rasters["downstream_index"]) as flow, \
            rasterio.open(output_dir / rasters["contributing_area_km2"]) as accumulation, \
            rasterio.open(output_dir / rasters["elevation_m"]) as elevation, \
            rasterio.open(output_dir / rasters["slope_degrees"]) as slope:
        if flow.crs is None or not flow.crs.is_projected:
            raise ValueError("D8 grid requires a projected CRS")
        downstream = flow.read(1)
        area = _read_aligned(accumulation, flow)
        valid = np.isfinite(area) & (area > 0)
        forward = Transformer.from_crs(4326, flow.crs, always_xy=True)
        projected_aoi = transform_geometry(aoi, lambda coords: np.column_stack(
            forward.transform(coords[:, 0], coords[:, 1])))
        end, full_line, targets = _corridor_targets(flow, downstream, valid, area, matches[0],
                                                    runoff_result, projected_aoi)
        selected = contributing_cells(downstream, valid, targets)
        polygon = union_all([shape(geometry) for geometry, value in shapes(
            selected.astype(np.uint8), mask=selected, transform=flow.transform) if value == 1])
        if polygon.is_empty:
            raise ValueError("No contributing cells were found for the selected corridor")
        clipping = _clipped_edges(selected, valid, flow.transform)
        natural = polygon.boundary if clipping is None else polygon.boundary.difference(clipping)
        inverse = Transformer.from_crs(flow.crs, 4326, always_xy=True)

        def geographic(geometry):
            return mapping(transform_geometry(geometry, lambda coords: np.column_stack(
                inverse.transform(coords[:, 0], coords[:, 1]))))

        aoi_mask = geometry_mask([mapping(projected_aoi)], flow.shape, flow.transform, invert=True)
        cell_area = abs(flow.transform.a * flow.transform.e - flow.transform.b * flow.transform.d)
        cell_area *= flow.crs.linear_units_factor[1] ** 2 / 1e6
        aoi_count = int(np.count_nonzero(aoi_mask))
        within_count = int(np.count_nonzero(selected & aoi_mask))
        elevation_values = _read_aligned(elevation, flow)
        slope_values = _read_aligned(slope, flow)

        def mean(values):
            sample = values[selected & np.isfinite(values)]
            return float(sample.mean()) if sample.size else None

        mapped_tributaries = 0
        for feature in runoff_result["features"]:
            props = feature.get("properties", {})
            if props.get("id") == feature_id:
                continue
            try:
                other_start = int(props["id"].split("-")[0])
            except (KeyError, ValueError, AttributeError) as exc:
                raise ValueError("Saved runoff network contains an invalid corridor ID") from exc
            if 0 <= other_start < selected.size and selected.ravel()[other_start]:
                mapped_tributaries += 1
        log.info("Delineated corridor %s: %d cells, clipping=%s", feature_id, int(selected.sum()), clipping is not None)
        return {
            "type": "Feature", "geometry": geographic(polygon),
            "properties": {
                "feature_id": feature_id, "downstream_index": end,
                "area_km2": int(selected.sum()) * cell_area,
                "aoi_area_km2": within_count * cell_area,
                "aoi_share_pct": 100 * within_count / aoi_count if aoi_count else None,
                "mean_elevation_m": mean(elevation_values), "mean_slope_degrees": mean(slope_values),
                "upstream_corridors": mapped_tributaries,
                "raster_edge_clipped": clipping is not None,
                "natural_boundary": geographic(natural) if not natural.is_empty else None,
                "clipped_boundary": geographic(clipping) if clipping is not None else None,
                "full_corridor": geographic(full_line),
            },
        }


def largest_catchment(output_dir, runoff_result, aoi):
    output_dir = Path(output_dir)
    result = json.loads((output_dir / "result.json").read_text(encoding="utf-8"))
    rasters = result.get("rasters", {})
    if "downstream_index" not in rasters or "contributing_area_km2" not in rasters:
        raise ValueError("Saved D8 grids are unavailable; rerun the terrain analysis")
    features = runoff_result.get("features", [])
    if not features:
        raise ValueError("No runoff corridors are available")
    with rasterio.open(output_dir / rasters["downstream_index"]) as flow, \
            rasterio.open(output_dir / rasters["contributing_area_km2"]) as accumulation:
        if flow.crs is None or not flow.crs.is_projected:
            raise ValueError("D8 grid requires a projected CRS")
        downstream = flow.read(1)
        area = _read_aligned(accumulation, flow)
        valid = np.isfinite(area) & (area > 0)
        forward = Transformer.from_crs(4326, flow.crs, always_xy=True)
        projected_aoi = transform_geometry(aoi, lambda coords: np.column_stack(
            forward.transform(coords[:, 0], coords[:, 1])))
        counts = contributing_cell_counts(downstream, valid).ravel()
        best_id, best_count = None, -1
        for feature in features:
            _, _, targets = _corridor_targets(flow, downstream, valid, area, feature, runoff_result, projected_aoi)
            feature_id = feature["properties"]["id"]
            count = int(counts[targets[-1]])
            if count > best_count or (count == best_count and (best_id is None or feature_id < best_id)):
                best_id, best_count = feature_id, count
    return delineate_catchment(output_dir, best_id, runoff_result, aoi)


def _catchment_versions(output_dir, network_path):
    output_dir, network_path = Path(output_dir), Path(network_path)
    result_path = output_dir / "result.json"
    result = json.loads(result_path.read_text(encoding="utf-8"))
    names = ("downstream_index", "contributing_area_km2", "elevation_m", "slope_degrees")
    paths = [result_path, network_path] + [output_dir / result["rasters"][name] for name in names]
    return tuple((str(path.resolve()), path.stat().st_mtime_ns, path.stat().st_size) for path in paths)


def cached_catchment(output_dir, network_path, feature_id, aoi_json):
    versions = _catchment_versions(output_dir, network_path)
    return _cached_catchment(str(output_dir), str(network_path), feature_id, aoi_json, versions)


def cached_largest_catchment(output_dir, network_path, aoi_json):
    versions = _catchment_versions(output_dir, network_path)
    return _cached_largest_catchment(str(output_dir), str(network_path), aoi_json, versions)


@lru_cache(maxsize=32)
def _cached_largest_catchment(output_dir, network_path, aoi_json, versions):
    del versions
    network = json.loads(Path(network_path).read_text(encoding="utf-8"))
    return largest_catchment(output_dir, network, shape(json.loads(aoi_json)))


@lru_cache(maxsize=32)
def _cached_catchment(output_dir, network_path, feature_id, aoi_json, versions):
    del versions
    network = json.loads(Path(network_path).read_text(encoding="utf-8"))
    return delineate_catchment(output_dir, feature_id, network, shape(json.loads(aoi_json)))
