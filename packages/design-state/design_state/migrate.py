from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from design_state.models import Entity, parse_entity
from design_state.schema import CURRENT_SCHEMA_VERSION



def _migrate_0_to_1(data: dict[str, Any]) -> dict[str, Any]:
    """Migration from schema version 0 to 1.

    Injects "schema_version": 1, identity otherwise.
    """
    res = dict(data)
    res["schema_version"] = 1
    return res


def _migrate_1_to_2(data: dict[str, Any]) -> dict[str, Any]:
    """Persist universal schema versioning without inventing new evidence.

    Old ``Version`` records used a byte-layout-dependent state hash.  Preserve
    that provenance explicitly; new versions use canonical JSON hashing.
    """

    res = dict(data)
    if res.get("type") == "version":
        res.setdefault("state_hash_algorithm", "legacy-file-v1")
    res["schema_version"] = 2
    return res


def _migrate_2_to_3(data: dict[str, Any]) -> dict[str, Any]:
    """Generalize legacy family metadata without discarding its provenance."""

    res = dict(data)
    if res.get("type") == "design_brief":
        family = res.get("product_family")
        legacy = dict(res.get("legacy_metadata") or {})
        if family is not None:
            legacy.setdefault("product_family", family)
            legacy.setdefault("migration", "schema-v2-family-metadata")
        res["legacy_metadata"] = legacy
    res["schema_version"] = 3
    return res


MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    0: _migrate_0_to_1,
    1: _migrate_1_to_2,
    2: _migrate_2_to_3,
}


def migrate_entity(data: dict[str, Any]) -> dict[str, Any]:
    """Reads data.get("schema_version", 0), applies migration chain, and stamps current version."""
    res = dict(data)
    version = res.get("schema_version", 0)

    if isinstance(version, bool) or not isinstance(version, int):
        raise ValueError(f"Invalid schema_version type: {type(version)}")

    if version > CURRENT_SCHEMA_VERSION:
        raise ValueError(f"Unknown future schema version: {version}")

    current_version = version
    while current_version < CURRENT_SCHEMA_VERSION:
        if current_version not in MIGRATIONS:
            raise ValueError(f"No migration path from schema version {current_version}")
        migration_fn = MIGRATIONS[current_version]
        res = migration_fn(res)

        new_version = res.get("schema_version", 0)
        if new_version <= current_version:
            res["schema_version"] = current_version + 1
            new_version = current_version + 1
        current_version = new_version

    res["schema_version"] = CURRENT_SCHEMA_VERSION
    return res


def load_with_migration(path: str | Path) -> Entity:
    """Loads a JSON entity file, migrates it, and parses it into an Entity."""
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    migrated_data = migrate_entity(data)
    return parse_entity(migrated_data)
