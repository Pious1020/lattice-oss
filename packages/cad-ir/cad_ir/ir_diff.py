"""IR Difference calculation and summarization."""

from typing import Any
from cad_ir.model import PartIR


def diff_ir(a: PartIR, b: PartIR) -> dict[str, Any]:
    """Compare two PartIR designs using their canonical forms.

    Returns a diff dictionary containing added, removed, and changed features,
    as well as changed metadata.
    """
    a_can = a.canonical()
    b_can = b.canonical()

    a_features = {f.id: f for f in a_can.features}
    b_features = {f.id: f for f in b_can.features}

    # Features added in b
    added_features = [f.id for f in b_can.features if f.id not in a_features]

    # Features removed in b
    removed_features = [f.id for f in a_can.features if f.id not in b_features]

    # Features changed between a and b
    changed_features = []
    # Loop over common features in canonical b order
    for f_b in b_can.features:
        fid = f_b.id
        if fid in a_features:
            f_a = a_features[fid]
            a_dict = f_a.model_dump()
            b_dict = f_b.model_dump()

            fields_diff = {}
            for k in b_dict:
                if k == "id":
                    continue
                if a_dict.get(k) != b_dict[k]:
                    fields_diff[k] = {
                        "old": a_dict.get(k),
                        "new": b_dict[k],
                    }

            if fields_diff:
                changed_features.append({
                    "id": fid,
                    "fields": fields_diff,
                })

    # Compare metadata (excluding features)
    a_meta = a_can.model_dump(exclude={"features"})
    b_meta = b_can.model_dump(exclude={"features"})

    meta_changed = {}
    for k in b_meta:
        if a_meta.get(k) != b_meta[k]:
            meta_changed[k] = {
                "old": a_meta.get(k),
                "new": b_meta[k],
            }

    return {
        "added_features": added_features,
        "removed_features": removed_features,
        "changed_features": changed_features,
        "meta_changed": meta_changed,
    }


def summarize_ir_diff(diff: dict[str, Any]) -> str:
    """Summarize an IR diff into a single line description."""
    parts = []

    added = diff.get("added_features", [])
    if added:
        parts.append(f"added: {', '.join(added)}")

    removed = diff.get("removed_features", [])
    if removed:
        parts.append(f"removed: {', '.join(removed)}")

    changed = diff.get("changed_features", [])
    if changed:
        changed_desc = []
        for chg in changed:
            fid = chg["id"]
            fields = chg["fields"]
            field_names = sorted(list(fields.keys()))
            changed_desc.append(f"{fid} ({', '.join(field_names)})")
        parts.append(f"changed: {', '.join(changed_desc)}")

    meta = diff.get("meta_changed", {})
    if meta:
        meta_keys = sorted(list(meta.keys()))
        parts.append(f"meta: {', '.join(meta_keys)}")

    if not parts:
        return ""
    return "; ".join(parts)
