"""Generate the canonical cross-language universal engineering JSON Schema."""

from __future__ import annotations

import json
from pathlib import Path

from design_state import UniversalProjectState


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    target = root / "contracts" / "universal-engineering.v1.schema.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(UniversalProjectState.model_json_schema(), indent=2, sort_keys=True)
        + "\n",
        encoding="utf-8",
    )
    print(target)


if __name__ == "__main__":
    main()
