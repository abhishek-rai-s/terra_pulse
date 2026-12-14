"""Versioned PMTiles manifest and archive paths for administrative boundaries."""
from __future__ import annotations

import json
import re
from pathlib import Path


VERSION_PATTERN = re.compile(r"india-admin-[0-9a-f]{16}\Z")
LAYER_ID_PATTERN = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z")


class BoundaryTilesNotBuiltError(FileNotFoundError):
    pass


def archive_directory(data_dir: Path) -> Path:
    return Path(data_dir) / "boundaries" / "tiles"


def active_manifest(data_dir: Path) -> dict:
    manifest_path = Path(data_dir) / "boundaries" / "manifest.json"
    if not manifest_path.is_file():
        raise BoundaryTilesNotBuiltError(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise ValueError("The active administrative-boundary manifest has an invalid version")
    if manifest.get("archive") != f"{version}.pmtiles":
        raise ValueError("The active administrative-boundary manifest has an invalid archive name")
    archive_path(data_dir, version)
    layers = manifest.get("layers")
    if not isinstance(layers, list) or not layers:
        raise ValueError("The active administrative-boundary manifest has no layers")
    seen = set()
    for layer in layers:
        if not isinstance(layer, dict):
            raise ValueError("The active administrative-boundary manifest contains an invalid layer")
        layer_id = layer.get("id")
        if (not isinstance(layer_id, str) or not LAYER_ID_PATTERN.fullmatch(layer_id)
                or layer_id in seen):
            raise ValueError("The active administrative-boundary manifest contains an invalid layer ID")
        seen.add(layer_id)
        if (type(layer.get("min_zoom")) is not int or type(layer.get("max_zoom")) is not int
                or not 0 <= layer["min_zoom"] <= layer["max_zoom"] <= 22):
            raise ValueError(f"The active administrative-boundary manifest has invalid zooms for {layer_id}")
        if (not isinstance(layer.get("fields"), list)
                or not all(isinstance(field, str) for field in layer["fields"])
                or not isinstance(layer.get("key_fields"), list)
                or not all(isinstance(field, str) for field in layer["key_fields"])):
            raise ValueError(f"The active administrative-boundary manifest has invalid fields for {layer_id}")
    return {**manifest, "url": f"/api/boundaries/tiles/{version}.pmtiles"}


def archive_path(data_dir: Path, version: str) -> Path:
    if not VERSION_PATTERN.fullmatch(version):
        raise FileNotFoundError(version)
    directory = archive_directory(data_dir).resolve()
    path = (directory / f"{version}.pmtiles").resolve()
    if path.parent != directory or not path.is_file():
        raise FileNotFoundError(path)
    return path
