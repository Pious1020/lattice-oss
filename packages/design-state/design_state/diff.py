"""State diffing utility for Lattice design-state entities.

Provides field-level recursive comparison between two lists of Entity models.
"""

from typing import Any
from design_state.models import Entity

class _Missing:
    def __repr__(self) -> str:
        return "<MISSING>"

MISSING = _Missing()


def format_path(segments: list[str | int]) -> str:
    """Format path segments as a dotted path string, with list indices formatted as [i]."""
    parts = []
    for seg in segments:
        if isinstance(seg, int):
            parts.append(f"[{seg}]")
        else:
            if parts:
                parts.append(f".{seg}")
            else:
                parts.append(seg)
    return "".join(parts)


def recursive_compare(
    val_a: Any,
    val_b: Any,
    path_segments: list[str | int],
    changes: list[dict[str, Any]]
) -> None:
    """Recursively compare two values and record differences into the changes list."""
    if val_a is MISSING and val_b is MISSING:
        return

    # If one of them is missing, it's a difference
    if val_a is MISSING or val_b is MISSING:
        changes.append({
            "path": format_path(path_segments),
            "old": None if val_a is MISSING else val_a,
            "new": None if val_b is MISSING else val_b,
        })
        return

    # Type mismatch check (bool is a subclass of int, so we use type() to distinguish)
    if type(val_a) is not type(val_b):
        changes.append({
            "path": format_path(path_segments),
            "old": val_a,
            "new": val_b,
        })
        return

    # Dictionary comparison
    if isinstance(val_a, dict):
        keys = sorted(set(val_a.keys()) | set(val_b.keys()))
        for k in keys:
            item_a = val_a.get(k, MISSING)
            item_b = val_b.get(k, MISSING)
            recursive_compare(item_a, item_b, path_segments + [k], changes)
        return

    # List comparison
    if isinstance(val_a, list):
        len_a = len(val_a)
        len_b = len(val_b)
        for i in range(max(len_a, len_b)):
            item_a = val_a[i] if i < len_a else MISSING
            item_b = val_b[i] if i < len_b else MISSING
            recursive_compare(item_a, item_b, path_segments + [i], changes)
        return

    # Primitive comparison
    if val_a != val_b:
        changes.append({
            "path": format_path(path_segments),
            "old": val_a,
            "new": val_b,
        })


def diff_states(a: list[Entity], b: list[Entity]) -> dict[str, Any]:
    """Diff two states (lists of Entities).

    Returns a dict with:
        "added": sorted list of entity IDs present in b but not a.
        "removed": sorted list of entity IDs present in a but not b.
        "changed": list of dicts with {"id": <id>, "fields": [{"path": <path>, "old": <old>, "new": <new>}]}
                   representing entities present in both but with different field values.
                   The changes are sorted by entity ID, and individual field changes are sorted by path.
    """
    a_by_id = {entity.id: entity for entity in a}
    b_by_id = {entity.id: entity for entity in b}

    added = sorted([eid for eid in b_by_id if eid not in a_by_id])
    removed = sorted([eid for eid in a_by_id if eid not in b_by_id])

    changed = []
    common_ids = sorted(list(set(a_by_id.keys()) & set(b_by_id.keys())))

    for eid in common_ids:
        dump_a = a_by_id[eid].model_dump(mode="json")
        dump_b = b_by_id[eid].model_dump(mode="json")

        field_changes: list[dict[str, Any]] = []
        keys = sorted(set(dump_a.keys()) | set(dump_b.keys()))
        for k in keys:
            item_a = dump_a.get(k, MISSING)
            item_b = dump_b.get(k, MISSING)
            recursive_compare(item_a, item_b, [k], field_changes)

        if field_changes:
            field_changes.sort(key=lambda x: x["path"])
            changed.append({
                "id": eid,
                "fields": field_changes
            })

    changed.sort(key=lambda x: x["id"])

    return {
        "added": added,
        "removed": removed,
        "changed": changed,
    }


def diff_summary(diff: dict[str, Any]) -> str:
    """Generate a one-line human-readable summary of the diff."""
    added = diff.get("added", [])
    removed = diff.get("removed", [])
    changed = diff.get("changed", [])

    parts = []
    if added:
        if len(added) <= 3:
            parts.append(f"Added {len(added)} ({', '.join(added)})")
        else:
            parts.append(f"Added {len(added)}")
    if removed:
        if len(removed) <= 3:
            parts.append(f"Removed {len(removed)} ({', '.join(removed)})")
        else:
            parts.append(f"Removed {len(removed)}")
    if changed:
        changed_ids = [c["id"] for c in changed]
        if len(changed_ids) <= 3:
            parts.append(f"Changed {len(changed_ids)} ({', '.join(changed_ids)})")
        else:
            parts.append(f"Changed {len(changed_ids)}")

    if not parts:
        return "No changes"

    return ", ".join(parts)
