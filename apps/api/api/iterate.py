"""Iteration wiring for POST /runs/{id}/iterate.

The real path restores one exact immutable parent generation.  It never loads
an example template and never substitutes empty mechanical validation inputs.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from api.jobs import JobStore


_INVALIDATED_ARTIFACT_CLASSES = ["cad", "validation", "bom", "scene", "package"]


class EditSpec:
    """Raw dict shape: {entity: str, field: str, new: Any}."""


def _update_job(store: JobStore, run_id: str, **fields: Any) -> None:
    """Use the API worker fence when iterating through the live store."""

    from api import main

    if store is main.STORE:
        main._update_job(run_id, **fields)
        return
    store.update(run_id, **fields)


def _materialize_inputs(input_entities, parent_root: Path, child_root: Path) -> None:
    """Copy provenance-pinned input bytes into a child run atomically.

    InputArtifact entities are design inputs, so they survive iteration.  Their
    bytes must survive with them; otherwise the child generation would name an
    input that only happened to exist under the parent run directory.
    """
    if not input_entities:
        return

    input_dir = child_root / "inputs"
    input_dir.mkdir(parents=True, exist_ok=True)
    parent_root = parent_root.resolve()
    child_root = child_root.resolve()

    for entity in input_entities:
        relative = Path(entity.path)
        if relative.is_absolute() or len(relative.parts) != 2 or relative.parts[0] != "inputs":
            raise ValueError(f"input artifact {entity.id!r} has unsafe persisted path")

        source = (parent_root / relative).resolve()
        target = (child_root / relative).resolve()
        try:
            source.relative_to(parent_root)
            target.relative_to(child_root)
        except ValueError as exc:
            raise ValueError(f"input artifact {entity.id!r} escapes its run directory") from exc
        if not source.is_file():
            raise ValueError(f"input artifact {entity.id!r} content is missing from parent run")

        content = source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest != entity.sha256:
            raise ValueError(
                f"input artifact {entity.id!r} content hash does not match persisted provenance"
            )

        temporary = target.with_name(f".{target.name}.tmp")
        try:
            with temporary.open("wb") as file:
                file.write(content)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)

    directory_fd = os.open(input_dir, os.O_RDONLY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def _checkpoint_projection(run_id: str, run_dir: Path, store: JobStore):
    """Project an already-committed child checkpoint into the job index."""

    def record(checkpoint) -> None:
        _update_job(
            store,
            run_id,
            status="running",
            run_dir=str(run_dir),
            checkpoint_generation=checkpoint.generation,
            checkpoint_phase=checkpoint.phase,
            completed_part_specs=list(checkpoint.completed_part_specs),
            resume_count=checkpoint.resume_count,
        )

    return record


def _iteration_projection(
    *,
    run_id: str,
    parent_id: str,
    parent_generation: str,
    generation: str,
    entities: list[Any],
    state,
) -> dict[str, Any]:
    """Validate and project one canonical, finalized child iteration."""
    from api.main import _is_public_input_artifact
    from design_state import DesignRun, DirtyNode, InputArtifact

    canonical_run_id = f"run-{run_id}"
    record = validate_iteration_identity(
        run_id=run_id,
        parent_id=parent_id,
        parent_generation=parent_generation,
        entities=entities,
    )
    if record.resulting_version != generation or not record.controller_generation:
        raise ValueError("child iteration does not name its exact resulting generation")
    manifest = state.generation_manifest(generation)
    if manifest is None or manifest.get("parent") != record.controller_generation:
        raise ValueError("child provenance is not a direct child of its controller terminal")
    if record.classification is None:
        raise ValueError("child iteration has no canonical change classification")
    if (
        len(record.dirty_nodes) != len(set(record.dirty_nodes))
        or len(record.dirty_entities) != len(set(record.dirty_entities))
        or len(record.reran_parts) != len(set(record.reran_parts))
    ):
        raise ValueError("child iteration contains duplicate canonical ownership IDs")
    if record.invalidated_artifact_classes != _INVALIDATED_ARTIFACT_CLASSES:
        raise ValueError("child iteration invalidation classes are incomplete")

    by_id = {entity.id: entity for entity in entities}
    dirty_nodes = []
    for node_id in record.dirty_nodes:
        node = by_id.get(node_id)
        if (
            not isinstance(node, DirtyNode)
            or node.status != "resolved"
            or node.state_version != generation
        ):
            raise ValueError(f"child dirty-node resolution is incomplete for {node_id}")
        dirty_nodes.append(node)
    if [node.entity for node in dirty_nodes] != record.dirty_entities:
        raise ValueError("child dirty-node ownership does not match its iteration record")

    runs = [
        entity
        for entity in entities
        if isinstance(entity, DesignRun) and entity.id == canonical_run_id
    ]
    if (
        len(runs) != 1
        or runs[0].result not in {"success", "failed"}
        or runs[0].final_version != generation
    ):
        raise ValueError("child provenance generation does not own its terminal DesignRun")

    return {
        "parent": parent_id,
        "parent_generation": parent_generation,
        "intake_kind": "iteration",
        "generation": generation,
        "dirty": list(record.dirty_entities),
        "classification": record.classification,
        "reran_parts": list(record.reran_parts),
        "invalidated_artifacts": list(record.invalidated_artifact_classes),
        "input_artifacts": [
            entity.id
            for entity in entities
            if isinstance(entity, InputArtifact) and _is_public_input_artifact(entity)
        ],
    }


def validate_iteration_identity(
    *,
    run_id: str,
    parent_id: str,
    parent_generation: str,
    entities: list[Any],
):
    """Prove JobStore lineage against the child-owned canonical request."""
    from design_state import UserIteration

    canonical_run_id = f"run-{run_id}"
    records = [
        entity
        for entity in entities
        if isinstance(entity, UserIteration)
        and entity.triggered_run == canonical_run_id
    ]
    if len(records) != 1:
        raise ValueError("child generation has no unique child-owned UserIteration")
    record = records[0]
    if record.parent_run != parent_id or record.parent_generation != parent_generation:
        raise ValueError("child iteration parent metadata does not match its canonical record")
    return record


def finalize_iteration_provenance(
    *,
    run_id: str,
    parent_id: str,
    parent_generation: str,
    run_dir: Path,
    controller_generation: str,
) -> tuple[str, list[Any], dict[str, Any]]:
    """Idempotently close child lineage after a verified controller terminal.

    The controller terminal generation is a complete product result.  This
    final child-owned commit adds only lineage and invalidation-resolution
    facts, and advances ``DesignRun.final_version`` so the pinned generation is
    once again the canonical run boundary.
    """
    from design_state import DesignRun, DirtyNode, StateStore, UserIteration

    state = StateStore(run_dir / "state")
    entities = state.verify_generation(controller_generation)
    canonical_run_id = f"run-{run_id}"
    runs = [
        entity
        for entity in entities
        if isinstance(entity, DesignRun) and entity.id == canonical_run_id
    ]
    records = [
        entity
        for entity in entities
        if isinstance(entity, UserIteration)
        and entity.triggered_run == canonical_run_id
    ]
    if len(runs) != 1 or len(records) != 1:
        raise ValueError("controller terminal lacks unique child run/iteration ownership")
    run = runs[0]
    record = records[0]

    # Recovery may select an already-finalized provenance generation.  Validate
    # it in place instead of publishing a duplicate child boundary.
    if record.resulting_version == controller_generation:
        projection = _iteration_projection(
            run_id=run_id,
            parent_id=parent_id,
            parent_generation=parent_generation,
            generation=controller_generation,
            entities=entities,
            state=state,
        )
        return controller_generation, entities, projection

    if record.resulting_version is not None or record.controller_generation is not None:
        raise ValueError("child iteration contains a partial or foreign provenance claim")
    if record.parent_run != parent_id or record.parent_generation != parent_generation:
        raise ValueError("child iteration parent metadata does not match the recovery job")
    if run.result not in {"success", "failed"} or run.final_version != controller_generation:
        raise ValueError("selected child generation is not a controller terminal boundary")

    state.restore_head(controller_generation)
    resulting_version = state.next_version_id()
    record = record.model_copy(
        update={
            "resulting_version": resulting_version,
            "controller_generation": controller_generation,
        }
    )
    run = run.model_copy(update={"final_version": resulting_version})
    by_id = {entity.id: entity for entity in entities}
    resolved_dirty = []
    for node_id in record.dirty_nodes:
        node = by_id.get(node_id)
        if not isinstance(node, DirtyNode):
            raise ValueError(f"child iteration dirty node {node_id!r} is missing")
        resolved_dirty.append(
            node.model_copy(
                update={"status": "resolved", "state_version": resulting_version}
            )
        )
    if [node.entity for node in resolved_dirty] != record.dirty_entities:
        raise ValueError("child iteration dirty-node ownership is inconsistent")

    state.save_many([record, run, *resolved_dirty])
    committed = state.commit(
        "iteration provenance complete",
        changed=[run.id, record.id, *[node.id for node in resolved_dirty]],
        author={"kind": "controller", "run": canonical_run_id},
    )
    if committed.id != resulting_version:
        raise RuntimeError("child generation sequence changed during provenance publication")
    final_entities = state.verify_generation(resulting_version)
    projection = _iteration_projection(
        run_id=run_id,
        parent_id=parent_id,
        parent_generation=parent_generation,
        generation=resulting_version,
        entities=final_entities,
        state=state,
    )
    return resulting_version, final_entities, projection


def _execute_iterate(
    run_id: str,
    parent_id: str,
    parent_generation: str,
    edits: list[dict[str, Any]],
) -> None:
    """Restore the pinned parent generation, apply edits, and publish a child."""
    from agent_orchestrator.mechanical_state import joint_stacks_from_state
    from agent_orchestrator.iterate_runner import iterate_design
    from design_state import (
        Artifact,
        Attempt,
        DesignRun,
        ExportPackage,
        InputArtifact,
        Project,
        RepairAction,
        StateStore,
        ValidationResult,
        Version,
    )

    from api import main

    store = main.STORE
    try:
        parent = store.get(parent_id)
        if parent is None or not parent.get("run_dir"):
            raise ValueError(f"parent run {parent_id!r} has no recoverable run directory")
        parent_state = StateStore(Path(parent["run_dir"]) / "state")
        try:
            restored = parent_state.verify_generation(parent_generation)
        except (KeyError, ValueError) as exc:
            raise ValueError(
                f"parent generation {parent_generation!r} failed integrity verification"
            ) from exc

        # Parent run outputs are not design inputs.  Keeping them in the child
        # could make stale artifacts appear current or collide with child ids.
        run_scoped = (Artifact, Attempt, DesignRun, ExportPackage, RepairAction, ValidationResult, Version)
        entities = [entity for entity in restored if not isinstance(entity, run_scoped)]
        project = next((entity for entity in entities if isinstance(entity, Project)), None)
        if project is None:
            raise ValueError("selected parent generation has no persisted Project entity")

        input_entities = [entity for entity in entities if isinstance(entity, InputArtifact)]
        child_root = store.path.parent / f"api-{run_id}"
        _materialize_inputs(input_entities, Path(parent["run_dir"]), child_root)

        stacks = joint_stacks_from_state(entities)
        iteration = iterate_design(
            entities=entities,
            joint_stacks=stacks,
            edits=edits,
            out_dir=child_root,
            run_id=f"run-{run_id}",
            project_id=project.id,
            parent_run=parent_id,
            parent_generation=parent_generation,
            checkpoint_callback=_checkpoint_projection(run_id, child_root, store),
        )
        result = iteration["result"]
        child_state = StateStore(result.run_dir / "state")
        controller_generation = result.run.final_version
        if not controller_generation:
            raise RuntimeError("child controller returned no exact terminal generation")
        controller_entities = child_state.verify_generation(controller_generation)

        # Verify the product result before extending it with iteration lineage.
        # ``persist=False`` prevents a crash window where the job looks finished
        # before its canonical UserIteration is complete.
        from api.main import _reconcile_terminal_generation

        _reconcile_terminal_generation(
            run_id,
            result.run_dir,
            controller_generation,
            controller_entities,
            persist=False,
        )
        generation, final_entities, iteration_fields = finalize_iteration_provenance(
            run_id=run_id,
            parent_id=parent_id,
            parent_generation=parent_generation,
            run_dir=result.run_dir,
            controller_generation=controller_generation,
        )
        _reconcile_terminal_generation(
            run_id,
            result.run_dir,
            generation,
            final_entities,
            extra_fields=iteration_fields,
        )
    except Exception as exc:
        _update_job(
            store,
            run_id,
            status="error",
            error=f"{type(exc).__name__}: {exc}",
        )
