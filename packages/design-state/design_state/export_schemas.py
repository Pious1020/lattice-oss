"""Export JSON Schemas for all entities to lattice_ops/SCHEMA_DRAFTS/ (ADR-005).

Usage: uv run python -m design_state.export_schemas [out_dir]
"""

import json
import sys
from pathlib import Path

from .models import ENTITY_TYPES


def export(out_dir: str | Path) -> list[Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, cls in ENTITY_TYPES.items():
        p = out / f"{name}.schema.json"
        p.write_text(json.dumps(cls.model_json_schema(), indent=2) + "\n")
        written.append(p)
    return written


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "lattice_ops/SCHEMA_DRAFTS"
    for p in export(target):
        print(p)
