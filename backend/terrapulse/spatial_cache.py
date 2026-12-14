"""On-demand, pixel-coverage-aware 1 km cell-month vegetation cache."""
from __future__ import annotations

import json
import math
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import zarr
from numcodecs import Blosc
from rasterio.features import geometry_mask
from shapely.geometry import box, mapping, shape

from .dates import month_bounds, retry_no_imagery
from .grid import RegionGrid, build_cell_grid
from .products import VARS as VEGETATION_VARS
from .run_logging import timed_operation
from .water import COUNT_NODATA, SOURCE_PROCESSING_VERSION, WATER_COLLECTION, WATER_VARS


class SpatialCacheError(RuntimeError):
    pass


class CellRasterStore:
    """Sparse Zarr groups, with one 100 x 100 raster per requested cell and month."""

    def __init__(self, S, db, grid, discover_fn=None, product="vegetation"):
        self.S, self.db, self.grid = S, db, grid
        if product not in ("vegetation", "water"):
            raise ValueError(f"Unknown sparse cache product '{product}'")
        self.product = product
        if product == "water":
            self.product_hash = S.water_store_hash
            self.vars = WATER_VARS
            self.source_collection = WATER_COLLECTION
            self.source_processing_version = SOURCE_PROCESSING_VERSION
            self.valid_count_name = "valid_count"
            if discover_fn is None:
                from .gee import discover_dynamic_world
                discover_fn = lambda bbox, start, end: discover_dynamic_world(S, bbox, start, end)
            from .gee import read_month_dynamic_world
            self.read_month = lambda scenes, cell_grid, _classes, retries=0: read_month_dynamic_world(
                S, scenes, cell_grid, retries
            )
        else:
            self.product_hash = S.store_hash
            self.vars = VEGETATION_VARS
            self.source_collection = S.data_source.gee_collection
            self.source_processing_version = "gee_monthly_metrics_v1"
            self.valid_count_name = "n_valid"
            if discover_fn is None:
                from .gee import discover_gee
                discover_fn = lambda bbox, start, end: discover_gee(S, bbox, start, end)
            from .gee import read_month_gee
            self.read_month = lambda scenes, cell_grid, classes, retries=0: read_month_gee(
                S, scenes, cell_grid, classes, retries
            )
        self.root = S.data_dir / "store" / product / S.grid.version / self.product_hash
        self.discover = discover_fn
        self._write_lock = threading.Lock()
        self.g = SimpleNamespace(attrs={"store_hash": self.product_hash, "crs": grid.crs,
            "grid_version": S.grid.version, "grid_origin_m": list(S.grid.origin_m),
            "cell_size_m": S.grid.cell_size_m, "pixel_size": S.grid.pixel_size,
            "storage": "sparse-cell-month", "product_hash": self.product_hash,
            "product": product, "source_collection": self.source_collection})

    def cell_path(self, cell_id, label):
        year, month = label.split("-")
        return self.root / cell_id / year / f"{month}.zarr"

    def _open_group_path(self, candidate):
        if not (candidate / ".zgroup").exists():
            return None
        try:
            group = zarr.open_group(str(candidate), mode="r", zarr_format=2)
            if group.attrs.get("product_hash") == self.product_hash or self._compatible_gee_group(group):
                return group
        except (OSError, ValueError, zarr.errors.ZarrError):
            pass
        return None

    def _open_group(self, cell_id, label, storage_path=None):
        path = self.cell_path(cell_id, label)
        candidates = []
        if storage_path:
            candidates.append(Path(storage_path))
        if path not in candidates:
            candidates.append(path)
        if path.parent.exists():
            candidates.extend(sorted(path.parent.glob(path.name + ".old-*"), reverse=True))
        for candidate in candidates:
            group = self._open_group_path(candidate)
            if group is not None:
                return group
        # GEE project IDs select the billing/auth context and do not change
        # pixels. Search other product hashes only when the direct cache misses.
        if self.root.parent.exists():
            for root in self.root.parent.iterdir():
                if not root.is_dir() or root == self.root:
                    continue
                candidate = root / cell_id / label[:4] / f"{label[5:]}.zarr"
                group = self._open_group_path(candidate)
                if group is not None:
                    return group
        return None

    def _compatible_gee_group(self, group):
        attrs = group.attrs
        compatible = (
            attrs.get("product_hash") != self.product_hash
            and attrs.get("source_provider") == "gee"
            and attrs.get("source_collection") == self.source_collection
            and attrs.get("grid_version") == self.S.grid.version
            and attrs.get("processing_version") == self.source_processing_version
            and attrs.get("band_names") == list(self.vars)
        )
        if self.product == "vegetation":
            compatible = (
                compatible
                and attrs.get("valid_scl_classes") == list(self.S.data_source.valid_scl_classes)
                and float(attrs.get("high_ndvi_threshold", -1)) == float(self.S.ndvi.high_ndvi_threshold)
            )
        return compatible

    def _index_compatible_group(self, cell_id, label, group):
        attrs = group.attrs
        old_hash = attrs.get("product_hash")
        old_row = self.db.get_cell_product(self.S.grid.version, cell_id, label, old_hash) if old_hash else None
        if old_row:
            status = old_row["status"]
            storage_path = old_row["storage_path"]
            covered_pixels = old_row["covered_pixels"]
            valid_pixels = old_row["valid_pixels"]
            scene_ids = json.loads(old_row["scene_ids"] or "[]")
            warnings = json.loads(old_row["warnings"] or "[]")
            seconds = old_row["seconds"] or 0
        else:
            status = attrs.get("status", "valid")
            storage_path = str(group.store_path.store.root)
            covered_pixels = int(attrs.get("covered_pixels", 0))
            valid_pixels = int(attrs.get("valid_pixels", 0))
            scene_ids, warnings, seconds = [], [], 0
        self.db.put_cell_product(self.S.grid.version, cell_id, label, self.product_hash,
            status, storage_path, covered_pixels, valid_pixels, scene_ids, warnings, seconds,
            product=self.product)
        return {"status": status}

    def index_compatible_cache(self, geometry, labels):
        """Index reusable compatible Zarr groups before analysis deduplication."""
        indexed = 0; cells = self.request_cells(geometry)
        cell_ids = [self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells]
        rows = self.db.cell_product_versions(
            self.S.grid.version, cell_ids, labels[0], labels[-1], self.product_hash
        ) if labels else []
        present = {(row["cell_id"], row["month"]) for row in rows}
        for label in labels:
            for ix, iy, _, _ in cells:
                cell_id = self.grid.cell_id(ix, iy)
                if (cell_id, label) in present:
                    continue
                group = self._open_group(cell_id, label)
                if group is not None:
                    self._index_compatible_group(cell_id, label, group)
                    indexed += 1
        return indexed

    def read_cell(self, cell_id, label):
        group = self._open_group(cell_id, label)
        h = int(self.S.grid.cell_size_m / self.S.grid.pixel_size)
        if group is None:
            arrays = {k: np.full((h, h), fill, dtype=np.dtype(dtype)) for k, (dtype, fill) in self.vars.items()}
            return arrays, np.zeros((h, h), dtype=bool)
        arrays = {name: np.asarray(group[name][:]) for name in self.vars}
        return arrays, np.asarray(group["coverage"][:], dtype=bool)

    def write_cell(self, cell_id, label, arrays, coverage, metadata):
        path = self.cell_path(cell_id, label)
        path.parent.mkdir(parents=True, exist_ok=True)
        stage = path.with_name(path.name + ".stage-" + uuid.uuid4().hex)
        comp = Blosc(cname="zstd", clevel=int(self.S.processing.compression_level), shuffle=Blosc.BITSHUFFLE)
        try:
            group = zarr.open_group(str(stage), mode="w", zarr_format=2)
            attrs = {"cell_id": cell_id, "grid_version": self.S.grid.version,
                "crs": self.S.grid.crs, "origin_m": list(self.S.grid.origin_m),
                "cell_size_m": self.S.grid.cell_size_m, "pixel_size": self.S.grid.pixel_size,
                "month": label, "product_hash": self.product_hash,
                "source_provider": "gee", "source_collection": self.source_collection,
                "processing_version": self.source_processing_version,
                "band_names": list(self.vars), "band_dtypes": {k: v[0] for k, v in self.vars.items()},
                "band_nodata": {k: v[1] for k, v in self.vars.items()},
                "product": self.product, **metadata}
            if self.product == "vegetation":
                attrs.update({
                    "ndvi_encoding_scale": 10000,
                    "valid_scl_classes": list(self.S.data_source.valid_scl_classes),
                    "high_ndvi_threshold": float(self.S.ndvi.high_ndvi_threshold),
                })
            group.attrs.update(attrs)
            for name in self.vars:
                group.create_array(name, data=arrays[name], chunks=(100, 100), compressors=comp)
            group.create_array("coverage", data=coverage.astype(np.uint8), chunks=(100, 100), compressors=comp)
            # The stage is a complete replacement group. Rename keeps readers from seeing a partial Zarr group.
            with self._write_lock:
                backup = path.with_name(path.name + ".old-" + uuid.uuid4().hex)
                if path.exists(): path.rename(backup)
                try: stage.rename(path)
                except BaseException:
                    if backup.exists() and not path.exists(): backup.rename(path)
                    raise
                if backup.exists():
                    import shutil
                    shutil.rmtree(backup, ignore_errors=True)
        finally:
            if stage.exists():
                import shutil
                shutil.rmtree(stage, ignore_errors=True)

    def read_all(self, label, win=None):
        if win is None: raise SpatialCacheError("Sparse reads require an explicit raster window")
        r0, r1, c0, c1 = win
        out = {name: np.full((r1-r0, c1-c0), fill, dtype=np.dtype(dtype)) for name, (dtype, fill) in self.vars.items()}
        res, cell = self.grid.pixel_size, self.grid.cell_size_m
        ox, oy = self.grid.grid_origin
        xlo = self.grid.transform.c + c0 * self.grid.transform.a
        xhi = self.grid.transform.c + c1 * self.grid.transform.a
        yhi = self.grid.transform.f + r0 * self.grid.transform.e
        ylo = self.grid.transform.f + r1 * self.grid.transform.e
        ix0, ix1 = math.floor((xlo-ox)/cell), math.floor((xhi-ox-1e-7)/cell)
        iy0, iy1 = math.floor((ylo-oy)/cell), math.floor((yhi-oy-1e-7)/cell)
        cached = self.db.cached_cells_in_window(self.S.grid.version, self.product_hash, label, ix0, ix1, iy0, iy1)
        cols = np.arange(c0, c1); rows = np.arange(r0, r1)
        xc = self.grid.transform.c + self.grid.transform.a * (cols + .5)
        yc = self.grid.transform.f + self.grid.transform.e * (rows + .5)
        ix = np.floor((xc - ox) / cell).astype(int); iy = np.floor((yc - oy) / cell).astype(int)
        for item in cached:
            cx, cy = item["cell_x"], item["cell_y"]
            group = self._open_group(item["cell_id"], label)
            if group is None: continue
            row_positions, col_positions = np.flatnonzero(iy == cy), np.flatnonzero(ix == cx)
            if not len(row_positions) or not len(col_positions): continue
            local_cols = np.floor((xc[col_positions]-(ox+cx*cell))/res).astype(int)
            local_rows = np.floor(((oy+(cy+1)*cell)-yc[row_positions])/res).astype(int)
            for name in self.vars:
                tile = np.asarray(group[name][np.ix_(local_rows, local_cols)])
                out[name][np.ix_(row_positions, col_positions)] = tile
        return out

    def request_cells(self, geometry):
        geom = shape(geometry); projected = self.grid.to_grid(geom)
        r0, r1, c0, c1 = self.grid.window_for_bounds(projected.bounds)
        cell = self.grid.cell_size_m
        ox, oy = self.grid.grid_origin
        xlo = self.grid.transform.c + c0*self.grid.transform.a
        xhi = self.grid.transform.c + c1*self.grid.transform.a
        yhi = self.grid.transform.f + r0*self.grid.transform.e
        ylo = self.grid.transform.f + r1*self.grid.transform.e
        ix0, ix1 = math.floor((xlo-ox)/cell), math.floor((xhi-ox-1e-7)/cell)
        iy0, iy1 = math.floor((ylo-oy)/cell), math.floor((yhi-oy-1e-7)/cell)
        cells = []
        for iy in range(iy0, iy1+1):
            for ix in range(ix0, ix1+1):
                cellgrid = build_cell_grid(self.S, ix, iy)
                x0, y0 = self.S.grid.origin_m[0] + ix*cell, self.S.grid.origin_m[1] + iy*cell
                cellbox = box(x0, y0, x0+cell, y0+cell)
                intersection = projected.intersection(cellbox)
                if intersection.is_empty: continue
                mask = geometry_mask([mapping(projected)], (cellgrid.height, cellgrid.width), cellgrid.transform, invert=True)
                if not mask.any():
                    mask = geometry_mask([mapping(projected)], (cellgrid.height, cellgrid.width), cellgrid.transform, invert=True, all_touched=True)
                if mask.any(): cells.append((ix, iy, cellgrid, mask))
        return cells

    def ensure_request(self, geometry, labels, progress=lambda *args: None, today=None):
        cells = self.request_cells(geometry)
        if not cells: raise SpatialCacheError("The AOI does not overlap the India grid")
        # A cell is the cache unit: populate every 10 m pixel in each cell the
        # AOI touches so later AOIs in those cells can reuse the same imagery.
        full_cell = np.ones((int(self.S.grid.cell_size_m / self.S.grid.pixel_size),) * 2, dtype=bool)
        required = len(cells) * int(full_cell.sum())
        if required * 100 / (1000*1000) > self.S.limits.max_aoi_km2 * 1.25:
            raise SpatialCacheError("The AOI intersects too many grid cells for one request")
        # Scene discovery must include the whole touched cells, not just the AOI.
        bboxes = [cellgrid.bounds_lonlat for _, _, cellgrid, _ in cells]
        bbox = (min(b[0] for b in bboxes), min(b[1] for b in bboxes),
                max(b[2] for b in bboxes), max(b[3] for b in bboxes))
        discover = self.discover
        product_rows = self.db.cell_product_versions(
            self.S.grid.version,
            [self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells],
            labels[0],
            labels[-1],
            self.product_hash,
        ) if labels else []
        products = {(row["cell_id"], row["month"]): row for row in product_rows}
        result_status = {}
        total = max(1, len(cells)*len(labels)); done = 0
        for label in labels:
            tasks = []; month_states = []
            for ix, iy, cellgrid, _aoi_mask in cells:
                requested = full_cell
                done += 1; progress("cache_check", done, total, f"{label} {self.grid.cell_id(ix, iy)}")
                cid = self.grid.cell_id(ix, iy)
                # A completed cell-month is represented in SQLite by its
                # covered-pixel count. Avoid opening and decompressing all five
                # Zarr arrays just to discover that a repeat request is a hit.
                row = products.get((cid, label))
                group = self._open_group(cid, label, row["storage_path"] if row else None) if row else None
                retry_unavailable = row and row["status"] == "no_imagery" and retry_no_imagery(label, today)
                if row and not retry_unavailable and int(row["covered_pixels"] or 0) >= full_cell.size and group is not None:
                    month_states.append(row["status"])
                    continue
                arrays, coverage = self.read_cell(cid, label)
                if row is None and np.all(coverage):
                    group = self._open_group(cid, label)
                    if group is not None:
                        row = self._index_compatible_group(cid, label, group)
                        retry_unavailable = row["status"] == "no_imagery" and retry_no_imagery(label, today)
                if retry_unavailable:
                    coverage[:] = False
                missing = requested & ~coverage
                if not missing.any():
                    month_states.append(row["status"] if row else (group.attrs.get("status", "valid") if group is not None else "valid"))
                    continue
                tasks.append((cid, cellgrid, arrays, coverage, missing))
            if tasks:
                first, last = month_bounds(label)
                progress("gee_discovery", done, total, f"{label} Earth Engine scene discovery")
                scenes, skipped = discover(bbox, first, last)
                if scenes and self.product == "vegetation":
                    self.db.log_scenes(scenes)
                for cid, cellgrid, arrays, coverage, missing in tasks:
                    status = self._process_missing(cid, label, cellgrid, arrays, coverage, missing, scenes, skipped, progress, done, total)
                    month_states.append(status)
            if any(s in ("valid", "partial") for s in month_states): result_status[label] = "valid"
            elif month_states and all(s == "no_imagery" for s in month_states): result_status[label] = "no_imagery"
            elif month_states and all(s == "all_invalid" for s in month_states): result_status[label] = "all_invalid"
            elif "failed" in month_states: result_status[label] = "failed"
            else: result_status[label] = "not_downloaded"
        return result_status

    def _process_missing(self, cell_id, label, cellgrid, arrays, coverage, missing, scenes, skipped,
                         progress=lambda *args: None, done=0, total=1):
        t0 = time.time(); prior = self.db.get_cell_product(self.S.grid.version, cell_id, label, self.product_hash)
        if not scenes:
            for name, (_, fill) in self.vars.items(): arrays[name][missing] = fill
            coverage[missing] = True
            status = "no_imagery"; warnings = [{"type":"skipped_scene", **x} for x in skipped]
            used = []
        else:
            rr, cc = np.where(missing); r0, r1 = int(rr.min()), int(rr.max())+1; c0, c1 = int(cc.min()), int(cc.max())+1
            subgrid = RegionGrid(cellgrid.crs, cellgrid.window_transform(r0, c0), c1-c0, r1-r0,
                cellgrid.pixel_size, cellgrid.geographic, cellgrid.bounds_lonlat, cellgrid.version, cellgrid.origin_m, cellgrid.cell_size_m)
            local_missing = missing[r0:r1, c0:c1]
            warnings = [{"type":"skipped_scene", **x} for x in skipped]
            progress("cache", done, total, f"{label} {cell_id} Earth Engine monthly metrics")
            valid_classes = tuple(self.S.data_source.valid_scl_classes) if self.product == "vegetation" else ()
            result, entries = self.read_month(scenes, subgrid, valid_classes,
                                              int(self.S.processing.read_retries))
            for entry in entries:
                if entry["status"] in ("failed", "all_invalid", "no_coverage"):
                    warnings.append({"type":"scene_"+entry["status"], **{k: entry[k] for k in ("id", "reason", "date", "valid_fraction") if k in entry}})
            for name in self.vars: arrays[name][r0:r1, c0:c1][local_missing] = result[name][local_missing]
            coverage[missing] = True
            used = sorted(s.id for s in scenes)
        counts = arrays[self.valid_count_name]
        if self.product == "water":
            valid_mask = coverage & (counts != COUNT_NODATA) & (counts > 0)
        else:
            valid_mask = coverage & (counts > 0)
        valid = int(np.count_nonzero(valid_mask)); fraction = valid / max(1, int(coverage.sum()))
        if scenes:
            if valid:
                threshold = float(self.S.processing.partial_coverage_below)
                status = "partial" if fraction < threshold else "valid"
            else: status = "all_invalid"
        # Publish a full cell-month group; old covered pixels are copied forward unchanged.
        meta = {
            "status": status,
            "covered_pixels": int(coverage.sum()),
            "valid_pixels": int(np.count_nonzero(valid_mask)),
        }
        if self.product == "water":
            dates = [scene.datetime.date().isoformat() for scene in scenes]
            meta.update({
                "source_date_start": min(dates) if dates else None,
                "source_date_end": max(dates) if dates else None,
                "source_image_count": len(scenes),
            })
        with timed_operation("Cache write", "Cache"):
            self.write_cell(cell_id, label, arrays, coverage, meta)
            if prior:
                used = sorted(set(json.loads(prior["scene_ids"])) | set(used))
                warnings = json.loads(prior["warnings"]) + warnings
            self.db.put_cell_product(self.S.grid.version, cell_id, label, self.product_hash, status,
                self.cell_path(cell_id, label), int(coverage.sum()), int(np.count_nonzero(valid_mask)), used,
                warnings, time.time()-t0, product=self.product)
        return status


    def analysis_signature(self, geometry, labels):
        cells = self.request_cells(geometry)
        cell_ids = sorted({self.grid.cell_id(ix, iy) for ix, iy, _, _ in cells})
        products = self.db.cell_product_versions(self.S.grid.version, cell_ids, labels[0], labels[-1], self.product_hash) if labels else []
        payload = {"product_hash": self.product_hash, "months": labels,
                   "products": [[r["cell_id"], r["month"], r["status"], r["covered_pixels"], r["processed_at"]] for r in products]}
        import hashlib
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:20]


def labels_for_years(y0, y1, today=None):
    from .dates import last_complete_label
    last = last_complete_label(today)
    return [f"{year}-{month:02d}" for year in range(y0, y1+1) for month in range(1,13)
            if f"{year}-{month:02d}" <= last]
