"""Generate the canonical Scope Closure Ledger JSON Schema."""

from __future__ import annotations

import json
from pathlib import Path

from design_state import ScopeClosureLedger


def main() -> None:
    repository_root = Path(__file__).resolve().parents[1]
    target = repository_root / "contracts" / "scope-closure-ledger.v1.schema.json"
    rendered = json.dumps(
        ScopeClosureLedger.model_json_schema(),
        indent=2,
        sort_keys=True,
    )
    target.write_text(rendered + "\n", encoding="utf-8")
    print(target.relative_to(repository_root))


if __name__ == "__main__":
    main()
