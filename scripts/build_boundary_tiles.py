#!/usr/bin/env python3
"""Build vector tiles (PMTiles) for all boundary GeoPackages in data/Shapefiles.

Re-run after changing any source file. Each layer is cached by the hash of its
source file, so only changed layers are rebuilt; the merged archive and the
active manifest are then replaced. Originals are never modified.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import hashlib
import heapq
import itertools
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile

import geopandas as gpd
import pandas as pd
import pyarrow as pa
import pyogrio
import shapely
from pmtiles.reader import MmapSource, all_tiles
from pmtiles.tile import Compression, TileType, deserialize_header, zxy_to_tileid
from pmtiles.writer import Writer
from pyogrio.raw import write_arrow


ROOT = Path(__file__).resolve().parents[1]


def _data_dir() -> Path:
    """Same resolution as the app (terrapulse.settings): DATA_DIR (environment or .env), else [paths] data_dir."""
    import tomllib
    value = os.getenv("DATA_DIR")
    env_file = ROOT / ".env"
    if not value and env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            key, sep, raw = line.strip().partition("=")
            if sep and key.strip() == "DATA_DIR":
                value = raw.strip().strip("\"'")
    if not value:
        value = tomllib.loads((ROOT / "config" / "settings.toml").read_text(encoding="utf-8"))["paths"]["data_dir"]
    path = Path(value)
    return path if path.is_absolute() else ROOT / path


SOURCE_DIR = ROOT / "data" / "Shapefiles"   # bundled source GeoPackages (inputs, not affected by DATA_DIR)
BOUNDARY_DIR = _data_dir() / "boundaries"   # where the app reads tiles (boundary_tiles.py)
TILE_DIR = BOUNDARY_DIR / "tiles"
MANIFEST_DIR = BOUNDARY_DIR / "manifests"
CACHE_DIR = BOUNDARY_DIR / "cache"
ACTIVE_MANIFEST = BOUNDARY_DIR / "manifest.json"
GENERATOR_VERSION = "1"
CHUNK_SIZE = 5000
KEEP_VERSIONS = 2

LAYERS = (
    {"id": "country", "file": "INDIA_COUNTRY.gpkg", "source_layer": "INDIA_COUNTRY",
     "fields": ("id", "ct_name"), "rename": {"ct_name": "country_name"},
     "key_fields": ("id",), "bbox": True, "min_zoom": 0, "max_zoom": 9},

    {"id": "states", "file": "INDIA_STATES.gpkg", "source_layer": "INDIA_STATES",
     "fields": ("id", "stcode", "state_name"),
     "key_fields": ("id",), "bbox": True, "min_zoom": 0, "max_zoom": 9},

    {"id": "districts", "file": "INDIA_DISTRICTS.gpkg", "source_layer": "INDIA_DISTRICTS",
     "fields": ("id", "stcode", "dtcode", "district", "state_name"),
     "rename": {"district": "district_name"},
     "key_fields": ("id",), "bbox": True, "min_zoom": 6, "max_zoom": 11},

    {"id": "subdistricts", "file": "INDIA_SUB_DISTRICTS.gpkg", "source_layer": "INDIA_SUB_DISTRICTS",
     "fields": ("id", "stcode", "dtcode", "sdcode", "subdistric", "district", "State_Name"),
     "rename": {"subdistric": "subdistrict_name", "district": "district_name", "State_Name": "state_name"},
     "key_fields": ("id",), "bbox": True, "min_zoom": 8, "max_zoom": 13},

    {"id": "villages", "file": "INDIA_VILLAGES.gpkg", "source_layer": "INDIA_VILLAGES",
     "fields": ("id", "village", "vlcode", "sdcode", "dtcode", "stcode"),
     "rename": {"village": "town_village_name"},
     "key_fields": ("id",),
     "parents": True,
     "min_zoom": 10, "max_zoom": 15},
)

# Village codes (Census 2011) do not match the sub-district codes, so parent names
# are found spatially from each village's representative point.
PARENT_SOURCE = ("INDIA_SUB_DISTRICTS.gpkg", "INDIA_SUB_DISTRICTS")
PARENT_FIELDS = {"subdistric": "subdistrict_name", "district": "district_name", "State_Name": "state_name"}


# Full polygon extent, so clients can zoom to a shape even when tiles only hold clipped pieces.
BBOX_FIELDS = ("bbox_minx", "bbox_miny", "bbox_maxx", "bbox_maxy")


class ParentLookup:
    def __init__(self) -> None:
        source = SOURCE_DIR / PARENT_SOURCE[0]
        log(f"Loading {source.name} for village parent names")
        frame = pyogrio.read_dataframe(source, layer=PARENT_SOURCE[1], columns=list(PARENT_FIELDS))
        if frame.crs is not None and frame.crs.to_epsg() != 4326:
            frame = frame.to_crs("EPSG:4326")
        geometries = shapely.make_valid(list(frame.geometry.array))
        self.tree = shapely.STRtree(geometries)
        self.names = {
            out: [json_value(v) for v in frame[col].tolist()] for col, out in PARENT_FIELDS.items()
        }

    def lookup(self, geometries: list) -> list[dict]:
        points = shapely.point_on_surface(geometries)
        match: dict[int, int] = {}
        for point_index, tree_index in zip(*self.tree.query(points, predicate="within")):
            match.setdefault(int(point_index), int(tree_index))
        missing = [i for i in range(len(points)) if i not in match]
        if missing:
            for point_index, tree_index in zip(*self.tree.query_nearest(points[missing])):
                match.setdefault(missing[int(point_index)], int(tree_index))
        return [
            {out: names[match[i]] if i in match else None for out, names in self.names.items()}
            for i in range(len(points))
        ]


class BuildError(RuntimeError):
    pass


def log(message: str) -> None:
    print(message, flush=True)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def layer_key(spec: dict, checksum: str) -> str:
    settings = json.dumps(
        {k: spec[k] for k in ("fields", "key_fields", "min_zoom", "max_zoom")}
        | {"rename": spec.get("rename", {})}
        | ({"parents": PARENT_SOURCE[0]} if spec.get("parents") else {})
        | ({"bbox": 1} if spec.get("bbox") else {}),
        sort_keys=True,
    )
    return hashlib.sha256(f"{GENERATOR_VERSION}|{settings}|{checksum}".encode()).hexdigest()[:16]


def out_name(spec: dict, name: str) -> str:
    return spec.get("rename", {}).get(name, name)


def json_value(value):
    if value is None:
        return None
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return value


def polygonal(geometry):
    if geometry is None or geometry.is_empty:
        return None
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        return geometry
    if geometry.geom_type == "GeometryCollection":
        parts = [p for p in (polygonal(g) for g in geometry.geoms) if p is not None]
        return shapely.union_all(parts) if parts else None
    return None


def write_layer_tiles(spec: dict, output: Path) -> dict:
    source = SOURCE_DIR / spec["file"]
    try:
        info = pyogrio.read_info(source, layer=spec["source_layer"])
    except Exception as exc:
        raise BuildError(f"Could not read {source.name}: {exc}") from exc
    missing = sorted(set(spec["fields"]) - set(info["fields"].tolist()))
    if missing:
        raise BuildError(f"{source.name} is missing field(s): {', '.join(missing)}")
    if not info.get("crs"):
        raise BuildError(f"{source.name} has no declared CRS")
    if info.get("geometry_type") not in ("Polygon", "MultiPolygon"):
        raise BuildError(f"{source.name} has unexpected geometry type {info.get('geometry_type')}")
    total = int(info["features"] or 0)
    if total == 0:
        raise BuildError(f"{source.name} is empty")
    log(f"Reading {source.name}: {total:,} features")

    fid_column = info.get("fid_column") or "fid"
    seen: set[str] = set()
    counts = {"read": 0, "written": 0, "repaired": 0, "skipped": 0}
    parents = ParentLookup() if spec.get("parents") else None

    def batches():
        for offset in range(0, total, CHUNK_SIZE):
            frame = pyogrio.read_dataframe(
                source, layer=spec["source_layer"], columns=list(spec["fields"]),
                where=f'"{fid_column}" > {offset} AND "{fid_column}" <= {offset + CHUNK_SIZE}',
                use_arrow=True,
            )
            counts["read"] += len(frame)
            if frame.empty:
                continue
            if frame.crs is not None and frame.crs.to_epsg() != 4326:
                frame = frame.to_crs("EPSG:4326")
            geometries = list(frame.geometry.array)
            validity = shapely.is_valid(geometries)
            rows, kept, ids = [], [], []
            for values, geometry, valid in zip(
                frame[list(spec["fields"])].itertuples(index=False, name=None), geometries, validity
            ):
                props = {k: json_value(v) for k, v in zip(spec["fields"], values)}
                key_values = [props[k] for k in spec["key_fields"]]
                if any(v is None for v in key_values):
                    raise BuildError(f"{source.name} has a null ID in {spec['key_fields']}")
                key = "|".join(str(v) for v in key_values)
                if key in seen:
                    raise BuildError(f"{source.name} has a duplicate ID: {key}")
                seen.add(key)
                if geometry is not None and not valid:
                    geometry = shapely.make_valid(geometry)
                    counts["repaired"] += 1
                geometry = polygonal(geometry)
                if geometry is None:
                    counts["skipped"] += 1
                    continue
                rows.append({out_name(spec, k): v for k, v in props.items()})
                kept.append(geometry)
                ids.append(key)
            if not kept:
                continue
            counts["written"] += len(kept)
            result = gpd.GeoDataFrame(rows, geometry=kept, crs="EPSG:4326")
            if parents is not None:
                result = result.join(pd.DataFrame(parents.lookup(kept), index=result.index))
            if spec.get("bbox"):
                for name, column in zip(BBOX_FIELDS, shapely.bounds(kept).T):
                    result[name] = [round(float(v), 5) for v in column]
            result["tp_id"] = ids
            yield from pa.table(result.to_arrow(geometry_encoding="WKB")).to_batches()
            log(f"  {spec['id']}: {min(offset + CHUNK_SIZE, total):,}/{total:,}")

    stream = batches()
    first = next(stream, None)
    if first is None:
        raise BuildError(f"{source.name} produced no polygon features")
    reader = pa.RecordBatchReader.from_batches(first.schema, itertools.chain([first], stream))
    log(f"Writing {spec['id']} tiles (zoom {spec['min_zoom']}-{spec['max_zoom']}); this can take a long time")
    try:
        write_arrow(
            reader, str(output), layer=spec["id"], driver="PMTiles",
            geometry_type="MultiPolygon", geometry_name="geometry", crs="EPSG:4326",
            MINZOOM=spec["min_zoom"], MAXZOOM=spec["max_zoom"],
            SIMPLIFICATION=2, SIMPLIFICATION_MAX_ZOOM=spec["max_zoom"] - 1,
            MAX_SIZE=1_000_000, MAX_FEATURES=500_000,
        )
    except Exception as exc:
        raise BuildError(f"Could not write {spec['id']} tiles: {exc}") from exc
    if counts["read"] != total:
        raise BuildError(f"{source.name}: read {counts['read']:,} of {total:,} features")
    if counts["repaired"]:
        log(f"  Repaired {counts['repaired']:,} invalid geometries in the generated copy")
    if counts["skipped"]:
        log(f"  Skipped {counts['skipped']:,} features without polygon geometry")
    return {
        "feature_count": counts["written"],
        "source_feature_count": total,
        "repaired_features": counts["repaired"],
        "skipped_non_polygon_features": counts["skipped"],
        "fields": [out_name(spec, f) for f in spec["fields"]] + (list(PARENT_FIELDS.values()) if parents else []) + (list(BBOX_FIELDS) if spec.get("bbox") else []) + ["tp_id"],
        "key_fields": [out_name(spec, f) for f in spec["key_fields"]],
        "min_zoom": spec["min_zoom"],
        "max_zoom": spec["max_zoom"],
    }


def layer_tiles(path: Path):
    with path.open("rb") as handle:
        get_bytes = MmapSource(handle)
        header = deserialize_header(get_bytes(0, 127))
        if not header["clustered"] or header["tile_compression"] != Compression.GZIP:
            raise BuildError(f"Unexpected PMTiles layout in {path.name}")
        for zxy, data in all_tiles(get_bytes):
            yield zxy_to_tileid(*zxy), zxy, data


def merge_archives(paths: list[Path], output: Path, layers: tuple) -> None:
    # Concatenated MVT messages with distinct layer names form one valid tile.
    merged = heapq.merge(*(layer_tiles(p) for p in paths), key=lambda item: item[0])
    count = 0
    with output.open("wb") as handle:
        writer = Writer(handle)
        for tile_id, group in itertools.groupby(merged, key=lambda item: item[0]):
            data = b"".join(gzip.decompress(item[2]) for item in group)
            writer.write_tile(tile_id, gzip.compress(data, mtime=0))
            count += 1
        if count == 0:
            raise BuildError("The combined archive contains no tiles")
        writer.finalize(
            {
                "tile_type": TileType.MVT, "tile_compression": Compression.GZIP,
                "min_lon_e7": 680000000, "min_lat_e7": 60000000,
                "max_lon_e7": 977000000, "max_lat_e7": 375000000,
                "center_zoom": 4, "center_lon_e7": 790000000, "center_lat_e7": 225000000,
            },
            {
                "name": "TerraPulse India administrative boundaries", "format": "pbf",
                "vector_layers": [
                    {"id": s["id"], "minzoom": s["min_zoom"], "maxzoom": s["max_zoom"], "fields": {}}
                    for s in layers
                ],
            },
        )
    log(f"Merged {count:,} tiles")


def verify_archive(path: Path, layers: tuple) -> None:
    try:
        with path.open("rb") as handle:
            get_bytes = MmapSource(handle)
            header = deserialize_header(get_bytes(0, 127))
            metadata = json.loads(gzip.decompress(get_bytes(header["metadata_offset"], header["metadata_length"])))
            first = next(iter(all_tiles(get_bytes)), None)
    except Exception as exc:
        raise BuildError(f"Could not verify {path.name}: {exc}") from exc
    found = {layer["id"] for layer in metadata.get("vector_layers", [])}
    if first is None or found != {s["id"] for s in layers}:
        raise BuildError(f"{path.name} failed verification (layers {sorted(found)})")
    if header["min_zoom"] > min(s["min_zoom"] for s in layers) or header["max_zoom"] < max(s["max_zoom"] for s in layers):
        raise BuildError(f"{path.name} does not cover the expected zoom range")


def atomic_json(path: Path, value: dict) -> None:
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(partial, path)


def prune(active: str) -> None:
    versions = sorted(TILE_DIR.glob("india-admin-*.pmtiles"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in versions[KEEP_VERSIONS:]:
        if old.stem != active:
            old.unlink(missing_ok=True)
            (MANIFEST_DIR / f"{old.stem}.json").unlink(missing_ok=True)
    for spec in LAYERS:
        cached = sorted(CACHE_DIR.glob(f"{spec['id']}-*.pmtiles"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in cached[1:]:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)


def cached_layer(spec: dict) -> tuple[Path, str] | None:
    """Newest cached tiles for a layer, whatever source version produced them."""
    candidates = [
        p for p in CACHE_DIR.glob(f"{spec['id']}-*.pmtiles")
        if p.with_suffix(".json").is_file()
    ]
    if not candidates:
        return None
    newest = max(candidates, key=lambda p: p.stat().st_mtime)
    return newest, newest.stem[len(spec["id"]) + 1:]


def build(selected: tuple, force: bool) -> None:
    for directory in (BOUNDARY_DIR, TILE_DIR, MANIFEST_DIR, CACHE_DIR):
        directory.mkdir(parents=True, exist_ok=True)

    plan = []
    selected_ids = {s["id"] for s in selected}
    for spec in LAYERS:
        if spec["id"] in selected_ids:
            source = SOURCE_DIR / spec["file"]
            if not source.is_file():
                raise BuildError(f"Missing source file: {source}")
            log(f"Hashing {spec['file']}")
            checksum = file_sha256(source)
            key = layer_key(spec, checksum)
            plan.append((spec, key, checksum, True))
        else:
            existing = cached_layer(spec)
            if existing is None:
                log(f"Skipping {spec['id']}: not selected and no cached tiles yet")
                continue
            log(f"Keeping existing {spec['id']} tiles (not selected)")
            plan.append((spec, existing[1], None, False))
    if not plan:
        raise BuildError("No layers to build")
    layers = tuple(item[0] for item in plan)
    version = "india-admin-" + hashlib.sha256("|".join(f"{s['id']}:{k}" for s, k, _, _ in plan).encode()).hexdigest()[:16]

    archive = TILE_DIR / f"{version}.pmtiles"
    saved = MANIFEST_DIR / f"{version}.json"
    if archive.is_file() and saved.is_file() and not force:
        verify_archive(archive, layers)
        atomic_json(ACTIVE_MANIFEST, json.loads(saved.read_text(encoding="utf-8")))
        log(f"Tiles are already up to date ({version}); nothing to rebuild")
        return

    layer_files, layer_meta, sources = [], [], []
    for spec, key, checksum, is_selected in plan:
        cached = CACHE_DIR / f"{spec['id']}-{key}.pmtiles"
        meta_file = cached.with_suffix(".json")
        if cached.is_file() and meta_file.is_file() and not (force and is_selected):
            if is_selected:
                log(f"Reusing cached {spec['id']} tiles (source unchanged)")
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        else:
            staged = cached.with_name(cached.name + ".partial")
            for leftover in CACHE_DIR.glob(staged.name + "*"):
                leftover.unlink(missing_ok=True)
            meta = write_layer_tiles(spec, staged)
            meta["source_sha256"] = checksum
            os.replace(staged, cached)
            atomic_json(meta_file, meta)
        layer_files.append(cached)
        sources.append({"file": spec["file"], "sha256": meta.get("source_sha256")})
        layer_meta.append({"id": spec["id"], **{k: v for k, v in meta.items() if k != "source_sha256"}})

    with tempfile.TemporaryDirectory(prefix="merge-", dir=BOUNDARY_DIR) as temp:
        staged_archive = Path(temp) / archive.name
        log("Combining layers")
        merge_archives(layer_files, staged_archive, layers)
        verify_archive(staged_archive, layers)
        shutil.move(str(staged_archive), archive)

    manifest = {
        "version": version,
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "generator_version": GENERATOR_VERSION,
        "archive": archive.name,
        "sources": sources,
        "layers": layer_meta,
    }
    atomic_json(saved, manifest)
    atomic_json(ACTIVE_MANIFEST, manifest)
    prune(version)
    log(f"Published {archive} ({archive.stat().st_size:,} bytes). Hard-refresh the app to use it.")


def resolve_layers(names: list[str]) -> tuple:
    if any(name.lower() == "all" for name in names):
        return LAYERS
    chosen = []
    for name in names:
        token = name.lower().removesuffix(".gpkg").removeprefix("india_").replace("_", "")
        match = next(
            (s for s in LAYERS if token in (s["id"], s["file"].lower().removesuffix(".gpkg").removeprefix("india_").replace("_", ""))),
            None,
        )
        if match is None:
            raise BuildError(f"Unknown layer '{name}'. Choose from: {', '.join(s['id'] for s in LAYERS)}, all")
        if match not in chosen:
            chosen.append(match)
    return tuple(chosen)


def main() -> int:
    ids = ", ".join(s["id"] for s in LAYERS)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("layers", nargs="*", metavar="LAYER",
                        help=f"layers to update ({ids}) or 'all'; INDIA_*.gpkg file names also work")
    parser.add_argument("--force", action="store_true", help="rebuild the selected layers even if sources are unchanged")
    args = parser.parse_args()
    if not args.layers:
        parser.print_usage()
        log(f"Name the layers to update ({ids}) or use 'all'.")
        return 2
    try:
        build(resolve_layers(args.layers), args.force)
    except (BuildError, OSError) as exc:
        log(f"ERROR: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
