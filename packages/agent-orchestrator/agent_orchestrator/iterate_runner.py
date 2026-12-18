"""iterate_runner — user-iteration entry point for the Lattice design loop.

``iterate_design`` wires together:
  1. apply_user_iteration  (assembly_graph.iterate)
  2. classify_change_sets  (assembly_graph.change)
  3. verified selective execution when a capability DAG engine is supplied
  4. a conservative full DesignRunController fallback when reuse cannot be
     proven or the caller has not supplied a typed execution plan.

``would_skip_part_specs`` remains as an empty compatibility field.  Truthful
execution is reported through ``reran_nodes`` and ``reused_nodes``; the module
no longer predicts work that it did not actually skip.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from assembly_graph.change import classify_change_sets
from assembly_graph.iterate import apply_user_iteration

from agent_orchestrator.controller import DesignRunController, RunResult
from design_state.models import Entity, PartSpec, RunCheckpoint


def iterate_design(
    entities: list[Entity],
    joint_stacks: dict,
    edits: list[dict],
    out_dir: Path,
    run_id: str,
    project_id: str,
    parent_run: str | None = None,
    parent_generation: str | None = None,
    checkpoint_callback: Callable[[RunCheckpoint], None] | None = None,
    partial_engine: Any | None = None,
    execution_plan: Sequence[Any] | None = None,
    execution_node_entities: Mapping[str, str] | None = None,
    child_generation: str | None = None,
) -> dict[str, Any]:
    """Apply ``edits`` to ``entities``, re-run the design loop, and return a
    structured result dict.

    Parameters
    ----------
    entities:
        Current design-state entity list (never mutated).
    joint_stacks:
        Mapping of component-id → JointStack, forwarded to DesignRunController.
    edits:
        List of edit dicts, each with keys ``entity`` (id), ``field``
        (dotted path), and ``new`` (new value).
    out_dir:
        Root directory for the run artifacts.
    run_id:
        Stable run identifier (e.g. ``"run-xyz"``).  The iteration_id is
        derived as ``f"uit-{run_id}"``.
    project_id:
        Project entity id to pass to DesignRunController.

    Returns
    -------
    dict with keys:
        ``result``          – :class:`RunResult` from the controller.
        ``classification``  – "param_only" | "interface_affecting" | "topology"
        ``dirty``           – list of entity-ids that were marked dirty.
        ``iteration``       – UserIteration record (has .edits with old/new).
        ``reran_parts``     – list of PartSpec ids that were actually rerun.
        ``reran_nodes`` / ``reused_nodes`` – work actually executed or reused.
        ``would_skip_part_specs`` – deprecated, always empty.
    """
    iteration_id = f"uit-{run_id}"

    # ── Step 1: apply edits, get mutated entity list + dirty propagation ─────
    new_entities, dirty_nodes, record = apply_user_iteration(
        entities,
        edits,
        iteration_id=iteration_id,
    )
    record = record.model_copy(
        update={
            "triggered_run": run_id,
            "parent_run": parent_run,
            "parent_generation": parent_generation,
        }
    )

    # Classify only the parent design entities versus their edited copies.
    # Iteration/dirty records added below are evidence, not topology changes.
    classification = classify_change_sets(entities, new_entities)

    # The changed entity itself is invalidated even when it has no downstream
    # dependents (DependencyGraph.dirty_from intentionally returns downstream
    # nodes only).  Persist both the request record and dependency evidence in
    # the child generation before the conservative downstream rerun.
    dirty_ids = {node.entity for node in dirty_nodes}
    for edit in edits:
        if edit["entity"] not in dirty_ids:
            from design_state import DirtyNode

            dirty_nodes.insert(
                0,
                DirtyNode(
                    id=f"dirty-{edit['entity']}-self",
                    entity=edit["entity"],
                    reason={"changed": edit["entity"], "path": [edit["entity"]]},
                    invalidates=["cad", "validation", "bom", "scene", "package"],
                    state_version=parent_generation,
                ),
            )
            dirty_ids.add(edit["entity"])
    dirty_nodes = [
        node.model_copy(
            update={
                "id": (
                    f"dirty-{iteration_id.removeprefix('uit-')}-{index:03d}"
                ),
                "invalidates": node.invalidates
                or ["cad", "validation", "bom", "scene", "package"],
                "state_version": parent_generation,
            }
        )
        for index, node in enumerate(dirty_nodes)
    ]
    all_part_specs: list[PartSpec] = [
        entity for entity in new_entities if isinstance(entity, PartSpec)
    ]
    reran_parts = [part_spec.id for part_spec in all_part_specs]
    would_skip_part_specs: list[str] = []
    record = record.model_copy(
        update={
            "classification": classification,
            "dirty_entities": [node.entity for node in dirty_nodes],
            "dirty_nodes": [node.id for node in dirty_nodes],
            "reran_parts": reran_parts,
            "reran_nodes": reran_parts,
            "reused_nodes": [],
            "reuse_provenance": {},
            "would_skip_part_specs": would_skip_part_specs,
            "invalidated_artifact_classes": [
                "cad",
                "validation",
                "bom",
                "scene",
                "package",
            ],
        }
    )
    new_entities.extend([record, *dirty_nodes])

    if (partial_engine is None) != (execution_plan is None):
        raise ValueError("partial_engine and execution_plan must be supplied together")
    if partial_engine is not None and execution_plan is not None:
        generation = child_generation or f"gen-{run_id.removeprefix('run-')}"
        partial_result = partial_engine.run(
            execution_plan,
            generation=generation,
            parent_generation=parent_generation,
            changed_dependencies={*dirty_ids, *(edit["entity"] for edit in edits)},
        )
        node_entities = dict(execution_node_entities or {})
        reran_parts = [
            entity_id
            for node_id in partial_result.reran_nodes
            if (entity_id := node_entities.get(node_id)) is not None
            and any(part.id == entity_id for part in all_part_specs)
        ]
        reused_parts = [
            entity_id
            for node_id in partial_result.reused_nodes
            if (entity_id := node_entities.get(node_id)) is not None
            and any(part.id == entity_id for part in all_part_specs)
        ]
        reuse_provenance = {
            node_id: {
                "generation": partial_result.records[node_id].reused_from_generation,
                "artifact_hashes": [
                    artifact.sha256
                    for artifact in partial_result.records[node_id].artifacts
                ],
            }
            for node_id in partial_result.reused_nodes
        }
        record = record.model_copy(
            update={
                "reran_parts": reran_parts,
                "reran_nodes": list(partial_result.reran_nodes),
                "reused_nodes": list(partial_result.reused_nodes),
                "reuse_provenance": reuse_provenance,
                "would_skip_part_specs": [],
                "controller_generation": generation,
            }
        )
        new_entities = [
            record if entity.id == record.id else entity for entity in new_entities
        ]
        return {
            "result": partial_result,
            "classification": classification,
            "dirty": [node.entity for node in dirty_nodes],
            "iteration": record,
            "entities": new_entities,
            "reran_parts": reran_parts,
            "reused_parts": reused_parts,
            "reran_nodes": list(partial_result.reran_nodes),
            "reused_nodes": list(partial_result.reused_nodes),
            "would_skip_part_specs": [],
        }

    # No reusable parent DAG was supplied, so the safe fallback is a full run.
    ctrl = DesignRunController(
        run_id=run_id,
        project_id=project_id,
        entities=new_entities,
        out_dir=out_dir,
        joint_stacks=joint_stacks,
        checkpoint_callback=checkpoint_callback,
    )
    result: RunResult = ctrl.execute()

    return {
        "result": result,
        "classification": classification,
        "dirty": [dn.entity for dn in dirty_nodes],
        "iteration": record,
        "reran_parts": reran_parts,
        "reused_parts": [],
        "reran_nodes": reran_parts,
        "reused_nodes": [],
        "would_skip_part_specs": would_skip_part_specs,
    }
