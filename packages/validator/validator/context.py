"""Build a CheckContext from a run directory for a specific part component.

Also provides load_postconditions to retrieve the most recent attempt's postconditions.json.

Uses common.rundir.RunDir conventions:
    attempts/<part_component_id>/attempt-N/facts.json
    attempts/<part_component_id>/attempt-N/postconditions.json
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from common.rundir import RunDir
from design_state import Component, Entity, Interface, PartSpec

from .checks import CheckContext


def _last_attempt_dir(run_dir: Path, part_component_id: str) -> Path | None:
    """Return the path of the highest-numbered attempt dir, or None if none exist."""
    rd = RunDir(run_dir)
    attempts = rd.attempts_for(part_component_id)
    return attempts[-1] if attempts else None


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text())


def build_check_context(
    run_dir: Path,
    part_component_id: str,
    entities: list[Entity],
) -> CheckContext:
    """Construct a CheckContext for the given part from the last CAD attempt.

    - facts: loaded from the last attempt's facts.json; if missing, cad_status="exec_error"
    - spec: the PartSpec whose component == part_component_id
    - interfaces: all Interface entities keyed by id
    - fasteners: all Component entities with kind=="fastener"
    """
    # Index entities
    spec: PartSpec | None = None
    component: Component | None = None
    interfaces: dict[str, Interface] = {}
    fasteners: list[Component] = []

    for e in entities:
        if isinstance(e, PartSpec) and e.component == part_component_id:
            spec = e
        if isinstance(e, Component):
            if e.id == part_component_id:
                component = e
            if e.kind == "fastener":
                fasteners.append(e)
        if isinstance(e, Interface):
            interfaces[e.id] = e

    # Load facts from last attempt dir
    last_dir = _last_attempt_dir(run_dir, part_component_id)
    facts: dict[str, Any] = {}
    cad_status = "exec_error"
    cad_error: str | None = None

    if last_dir is not None:
        facts_path = last_dir / "facts.json"
        if facts_path.exists():
            try:
                facts = _load_json(facts_path)
                cad_status = facts.get("status", "ok")
                # Normalise: if facts has no "status" key, treat as ok (runner wrote it)
                if "status" not in facts:
                    cad_status = "ok"
                cad_error = facts.get("error")
            except (json.JSONDecodeError, OSError) as exc:
                cad_status = "exec_error"
                cad_error = str(exc)
    # else: no attempts at all — leave cad_status="exec_error"

    return CheckContext(
        spec=spec,
        component=component,
        interfaces=interfaces,
        facts=facts,
        cad_status=cad_status,
        cad_error=cad_error,
        fasteners=fasteners,
    )


def load_postconditions(run_dir: Path, part_component_id: str) -> list[dict[str, Any]]:
    """Load postconditions.json from the most recent attempt directory.

    Returns an empty list if no attempt directory or postconditions.json exists.
    """
    last_dir = _last_attempt_dir(run_dir, part_component_id)
    if last_dir is None:
        return []
    pc_path = last_dir / "postconditions.json"
    if not pc_path.exists():
        return []
    try:
        data = _load_json(pc_path)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []
