"""Reads config/references.json: the one list of every dataset and document TerraPulse cites."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / "config" / "references.json"


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(PATH.read_text(encoding="utf-8"))


def entry(source_id: str) -> dict:
    """A dataset or literature entry by id; a missing id is a configuration error."""
    data = load()
    found = data["datasets"].get(source_id) or data["literature"].get(source_id)
    if found is None:
        raise KeyError(f"references.json has no source '{source_id}'")
    return found


def name(source_id: str) -> str:
    return entry(source_id)["name"]


def url(source_id: str) -> str | None:
    return entry(source_id).get("url")


def module_sources(module: str) -> list[dict]:
    """Sources a dashboard module lists, as {id, name, url} in the order references.json gives them."""
    return [{"id": source_id, "name": name(source_id), "url": url(source_id)}
            for source_id in load()["module_sources"][module]]


def find(name_or_id: str) -> tuple[str, dict] | None:
    """(id, entry) for an id, name or alias as other modules report it; None when references.json lacks it."""
    data = load()
    for group in ("datasets", "literature"):
        for source_id, item in data[group].items():
            if name_or_id in (source_id, item.get("name"), *item.get("aliases", [])):
                return source_id, item
    return None
