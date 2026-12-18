"""Load the frozen machine-readable CAD-domain contracts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

CONTRACT_ROOT = Path(__file__).resolve().parent / "contract_data"
OPERATION_MANIFEST = CONTRACT_ROOT / "cad-domain-operation-manifest-v1.json"
SCHEMA_BUNDLE = CONTRACT_ROOT / "cad-domain-schemas-v1.json"


def load_operation_manifest() -> dict[str, Any]:
    return json.loads(OPERATION_MANIFEST.read_text(encoding="utf-8"))


def load_schema_bundle() -> dict[str, Any]:
    return json.loads(SCHEMA_BUNDLE.read_text(encoding="utf-8"))


__all__ = [
    "CONTRACT_ROOT",
    "OPERATION_MANIFEST",
    "SCHEMA_BUNDLE",
    "load_operation_manifest",
    "load_schema_bundle",
]
