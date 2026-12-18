from __future__ import annotations

from pathlib import Path
from typing import Any

from common import jsonio
from design_state.models import Entity, parse_entity
from design_state.store import StateStore


def export_bundle(entities: list[Entity], meta: dict | None = None) -> dict[str, Any]:
    """Export a list of entities and metadata as a bundle dictionary.

    The returned dictionary is structured as:
    {
        "lattice_bundle": 1,
        "meta": meta,
        "entities": [sorted by id, model_dump(mode='json')]
    }
    """
    sorted_entities = sorted(entities, key=lambda e: e.id)
    serialized_entities = [e.model_dump(mode="json") for e in sorted_entities]
    return {
        "lattice_bundle": 1,
        "meta": meta,
        "entities": serialized_entities,
    }


def write_bundle(
    path: str | Path, entities: list[Entity], meta: dict | None = None
) -> Path:
    """Write the entities and metadata to a file as a deterministic JSON bundle."""
    data = export_bundle(entities, meta)
    return jsonio.dump_file(path, data)


def load_bundle(path: str | Path) -> tuple[list[Entity], dict | None]:
    """Load and parse a JSON bundle from the specified file path."""
    data = jsonio.load_file(path)
    meta = data.get("meta")
    entities_data = data.get("entities", [])
    entities = [parse_entity(e) for e in entities_data]
    return sorted(entities, key=lambda e: e.id), meta


def import_into_store(store: StateStore, path: str | Path) -> None:
    """Load a bundle from the path, save all entities to the store, and commit them."""
    entities, _ = load_bundle(path)
    changed_ids = []
    for entity in entities:
        store.save(entity)
        changed_ids.append(entity.id)

    # Store commit will automatically save the Version record and write to versions.jsonl
    store.commit(message="import bundle", changed=sorted(changed_ids))
