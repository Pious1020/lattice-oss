"""Conservative diagnostics for controller restart state.

The API/controller checkpoint path owns actual recovery.  These helpers never
authorize skipping work: mutable events, attempt directories, filenames, and
parseable facts are not mechanical proof.  They only report whether a complete,
engine-compatible immutable generation contains a checkpoint candidate.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from common.version import ENGINE_VERSION
from design_state import Artifact, DesignRun, StateStore


def _empty(reason: str) -> dict[str, Any]:
    return {
        "completed_parts": [],
        "incomplete_parts": [],
        "last_state": None,
        "resumable": False,
        "checkpoint_candidate": False,
        "generation": None,
        "reason": reason,
    }


def analyze_run(run_dir: Path) -> dict[str, Any]:
    """Report the newest canonical boundary without granting skip authority.

    ``DesignRunController.resume_from_checkpoint`` performs the stronger live
    input/script/facts/geometry verification and exact-head restoration.  A
    diagnostic candidate therefore remains ``resumable=False`` here by design.
    """

    state_dir = Path(run_dir) / "state"
    generations_dir = state_dir / "generations"
    if not state_dir.is_dir() or not generations_dir.is_dir():
        return _empty("no immutable design-state generation exists")

    store = StateStore(state_dir)
    for generation in reversed(store.generations()):
        manifest = store.generation_manifest(generation)
        if manifest is None or manifest.get("engine_version") != ENGINE_VERSION:
            continue
        try:
            entities = store.verify_generation(generation)
        except (KeyError, ValueError) as exc:
            return _empty(f"generation integrity failed closed: {exc}")
        runs = [entity for entity in entities if isinstance(entity, DesignRun)]
        if len(runs) != 1:
            continue
        run = runs[0]
        has_package = any(
            isinstance(entity, Artifact)
            and entity.run == run.id
            and entity.kind == "package_zip"
            and not entity.stale
            for entity in entities
        )
        if run.final_version == generation and (
            run.result == "failed" or (run.result == "success" and has_package)
        ):
            return {
                **_empty("run is already terminal"),
                "last_state": "PACKAGED" if run.result == "success" else "FAILED",
                "generation": generation,
            }
        checkpoint = run.checkpoint
        if (
            run.result == "pending"
            and checkpoint is not None
            and checkpoint.generation == generation
        ):
            return {
                "completed_parts": list(checkpoint.completed_part_specs),
                "incomplete_parts": checkpoint.part_spec_order[
                    len(checkpoint.completed_part_specs) :
                ],
                "last_state": checkpoint.phase,
                "resumable": False,
                "checkpoint_candidate": True,
                "generation": generation,
                "reason": (
                    "candidate requires controller verification of live input, script, "
                    "facts, and geometry hashes"
                ),
            }
    return _empty("no compatible canonical checkpoint exists")


def plan_resume(run_dir: Path, entities: dict[str, Any]) -> dict[str, Any]:
    """Return a fail-closed plan; only the controller may authorize reuse."""

    analysis = analyze_run(run_dir)
    rerun = []
    for entity_data in entities.values():
        entity_type = (
            entity_data.get("type")
            if isinstance(entity_data, dict)
            else getattr(entity_data, "type", None)
        )
        if entity_type != "part_spec":
            continue
        spec_id = (
            entity_data.get("id")
            if isinstance(entity_data, dict)
            else getattr(entity_data, "id", None)
        )
        if spec_id:
            rerun.append(spec_id)
    return {
        "skip": [],
        "rerun": sorted(rerun),
        "reason": {
            "checkpoint_candidate": analysis["checkpoint_candidate"],
            "generation": analysis["generation"],
            "detail": analysis["reason"],
        },
    }
