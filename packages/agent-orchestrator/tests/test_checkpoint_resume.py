"""Contract tests for immutable, part-boundary controller checkpoints.

The helpers deliberately replace CAD execution with tiny byte artifacts so these
tests isolate checkpoint ownership and recovery semantics.  The resume path must
still prove those bytes against the canonical immutable generation before it may
skip any completed work.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import agent_orchestrator.controller as controller_module
from agent_orchestrator.controller import DesignRunController, RunState
from agent_orchestrator.enclosure_intake import (
    materialize_catalog_pcb_reference,
    plan_enclosure_state,
)
from design_state import (
    Artifact,
    Attempt,
    Component,
    DesignRun,
    DesignBrief,
    InputArtifact,
    PartSpec,
    StateStore,
    ValidationResult,
)


class SimulatedInterruption(BaseException):
    """Model a process disappearing after a durable callback returns control."""


def _checkpoint_field(checkpoint, name: str):
    if isinstance(checkpoint, dict):
        return checkpoint[name]
    return getattr(checkpoint, name)


def _entities() -> list[Component | PartSpec]:
    components = [
        Component(id="cmp-resume-a", name="resume part A", kind="generated"),
        Component(id="cmp-resume-b", name="resume part B", kind="generated"),
    ]
    specs = [
        PartSpec(
            id="spec-resume-a",
            component="cmp-resume-a",
            description="first checkpoint part",
            must_satisfy_interfaces=[],
            process="FDM",
        ),
        PartSpec(
            id="spec-resume-b",
            component="cmp-resume-b",
            description="second checkpoint part",
            must_satisfy_interfaces=[],
            process="FDM",
        ),
    ]
    return [*components, *specs]


@pytest.fixture
def checkpoint_harness(monkeypatch: pytest.MonkeyPatch):
    """Keep the controller shell real while making geometry execution tiny."""

    part_calls: list[str] = []

    monkeypatch.setattr(
        controller_module,
        "solve_assembly",
        lambda mates, interfaces, root_component: {
            component_id: SimpleNamespace(
                t=(0.0, 0.0, 0.0), q=(1.0, 0.0, 0.0, 0.0)
            )
            for component_id in ("cmp-resume-a", "cmp-resume-b")
        },
    )
    monkeypatch.setattr(controller_module, "run_suite", lambda *args, **kwargs: [])
    monkeypatch.setattr(controller_module, "hard_failures", lambda results: [])
    monkeypatch.setattr(
        controller_module, "build_part_ir", lambda spec, interfaces: spec.id
    )
    monkeypatch.setattr(controller_module, "ir_hash", lambda value: f"ir:{value}")
    monkeypatch.setattr(controller_module, "part_ir_from_json", lambda value: value["ir"])
    monkeypatch.setattr(controller_module, "derive_postconditions", lambda value: [])
    monkeypatch.setattr(
        DesignRunController,
        "_root_component",
        lambda self: "cmp-resume-a",
    )
    monkeypatch.setattr(
        DesignRunController,
        "_compute_interference",
        lambda self, facts_by_part, poses: ([], None),
    )
    monkeypatch.setattr(
        DesignRunController,
        "_finalize",
        lambda self, results, poses, report_only=False: None,
    )

    def fake_build_package(self, evidence_generation: str) -> Path:
        path = self.rundir.artifacts / "package.zip"
        path.write_bytes(f"package:{evidence_generation}".encode())
        self._register_artifact("package_zip", path, "controller")
        return path

    monkeypatch.setattr(DesignRunController, "_build_package", fake_build_package)

    import bom.graph_bom
    import validator.checks_envelope
    import validator.checks_fasteners
    import validator.checks_requirements

    monkeypatch.setattr(
        validator.checks_envelope,
        "chk_component_height_envelope",
        lambda *args, **kwargs: [],
    )
    monkeypatch.setattr(bom.graph_bom, "build_bom_from_state", lambda entities: [])
    monkeypatch.setattr(
        validator.checks_fasteners, "chk_bom_vs_used", lambda context, items: []
    )
    monkeypatch.setattr(
        validator.checks_requirements,
        "chk_requirement_coverage",
        lambda entities, results, state_version: [],
    )

    def fake_part_loop(self: DesignRunController, spec: PartSpec):
        part_calls.append(spec.id)
        attempt_index = self.rundir.next_attempt_index(spec.component)
        attempt_id = (
            f"att-{self.run.id.removeprefix('run-')}-"
            f"{spec.component.removeprefix('cmp-')}-{attempt_index}"
        )
        attempt_dir = self.rundir.attempt(spec.component, attempt_index)
        step_path = attempt_dir / "part.step"
        step_path.write_bytes(f"STEP evidence for {spec.id}\n".encode())
        script_path = attempt_dir / "script.py"
        script_path.write_text(f"# generated for {spec.id}\n", encoding="utf-8")
        ir_path = attempt_dir / "part_ir.json"
        ir_path.write_text(json.dumps({"ir": spec.id}), encoding="utf-8")
        postconditions_path = attempt_dir / "postconditions.json"
        postconditions_path.write_text("[]", encoding="utf-8")
        facts = {
            "component": spec.component,
            "exports": {"step": str(step_path.resolve())},
            "solid_count": 1,
        }
        facts_path = attempt_dir / "facts.json"
        facts_path.write_text(json.dumps(facts, sort_keys=True), encoding="utf-8")

        attempt = Attempt(
            id=attempt_id,
            run=self.run.id,
            part_spec=spec.id,
            index=attempt_index,
            ir_hash=f"ir:{spec.id}",
            cad_status="ok",
            hard_failures=[],
        )
        self.store.save(attempt)
        ir_artifact = self._register_artifact("part_ir", ir_path, attempt_id)
        postconditions_artifact = self._register_artifact(
            "postconditions", postconditions_path, attempt_id
        )
        script_artifact = self._register_artifact("script", script_path, attempt_id)
        facts_artifact = self._register_artifact("facts", facts_path, attempt_id)
        step_artifact = self._register_artifact("step", step_path, attempt_id)
        attempt = attempt.model_copy(
            update={
                "ir_artifact": ir_artifact.id,
                "postconditions_artifact": postconditions_artifact.id,
                "script_artifact": script_artifact.id,
                "facts_artifact": facts_artifact.id,
                "geometry_artifacts": [step_artifact.id],
            }
        )
        self.store.save(attempt)

        evidence = [
            self._artifact_evidence(facts_artifact),
            self._artifact_evidence(step_artifact),
        ]
        result = ValidationResult(
            id=f"vr-{self._vr_index:04d}",
            check="chk-cad-exec",
            severity="hard",
            target={"component": spec.component},
            status="pass",
            measured={"status": "ok"},
            run=self.run.id,
        )
        self._vr_index += 1
        result = self._bind_geometry_results(
            [result], producer=attempt_id, evidence=evidence
        )[0]
        self.store.save(result)
        self._component_evidence[spec.component] = evidence
        return True, [result], facts

    monkeypatch.setattr(DesignRunController, "_part_loop", fake_part_loop)
    return part_calls


def _interrupted_after_first_part(
    tmp_path: Path, part_calls: list[str]
) -> tuple[Path, str, list]:
    run_dir = tmp_path / "run-checkpoint-resume"
    checkpoints = []

    def stop_after_first_part(checkpoint) -> None:
        checkpoints.append(checkpoint)
        if _checkpoint_field(checkpoint, "completed_part_specs") == ["spec-resume-a"]:
            raise SimulatedInterruption

    controller = DesignRunController(
        run_id="run-checkpoint-resume",
        project_id="prj-checkpoint-resume",
        entities=_entities(),
        out_dir=run_dir,
        checkpoint_callback=stop_after_first_part,
    )
    with pytest.raises(SimulatedInterruption):
        controller.execute()

    assert part_calls == ["spec-resume-a"]
    assert len(checkpoints) == 2
    assert _checkpoint_field(checkpoints[0], "completed_part_specs") == []
    assert _checkpoint_field(checkpoints[1], "completed_part_specs") == [
        "spec-resume-a"
    ]
    input_generation = _checkpoint_field(checkpoints[0], "generation")
    part_generation = _checkpoint_field(checkpoints[1], "generation")
    assert input_generation != part_generation

    # A callback never grants authority by itself: its checkpoint must also be
    # embedded in the exact immutable generation it names.
    store = StateStore(run_dir / "state")
    snapshot = store.restore_generation(part_generation)
    run = next(entity for entity in snapshot if isinstance(entity, DesignRun))
    assert _checkpoint_field(run.checkpoint, "generation") == part_generation
    assert _checkpoint_field(run.checkpoint, "completed_part_specs") == [
        "spec-resume-a"
    ]

    attempts = [entity for entity in snapshot if isinstance(entity, Attempt)]
    assert len(attempts) == 1
    attempt = attempts[0]
    artifacts = {
        entity.id: entity for entity in snapshot if isinstance(entity, Artifact)
    }
    evidence_artifacts = [
        artifacts[attempt.facts_artifact],
        *[artifacts[artifact_id] for artifact_id in attempt.geometry_artifacts],
    ]
    intent_artifacts = [
        artifacts[attempt.ir_artifact],
        artifacts[attempt.postconditions_artifact],
    ]
    assert {artifact.kind for artifact in evidence_artifacts} == {"facts", "step"}
    assert {artifact.kind for artifact in intent_artifacts} == {
        "part_ir",
        "postconditions",
    }
    for artifact in [*intent_artifacts, *evidence_artifacts]:
        artifact_path = run_dir / artifact.path
        assert artifact.run == run.id
        assert artifact.producer == attempt.id
        assert artifact.stale is False
        assert artifact.sha256 == hashlib.sha256(
            artifact_path.read_bytes()
        ).hexdigest()

    return run_dir, part_generation, checkpoints


def test_resume_restores_exact_checkpoint_and_skips_completed_part(
    tmp_path: Path, checkpoint_harness: list[str]
):
    part_calls = checkpoint_harness
    run_dir, generation, _ = _interrupted_after_first_part(tmp_path, part_calls)

    # Simulate writes made after the immutable checkpoint but before the process
    # disappeared. Recovery must use the named snapshot, not this mutable tail.
    store = StateStore(run_dir / "state")
    store.save(
        ValidationResult(
            id="vr-tail",
            check="chk-uncommitted-tail",
            severity="hard",
            status="pass",
            run="run-checkpoint-resume",
        )
    )
    second_spec = store.load("spec-resume-b")
    store.save(second_spec.model_copy(update={"description": "UNCOMMITTED TAIL"}))

    part_calls.clear()
    resumed_checkpoints = []
    resumed = DesignRunController.resume_from_checkpoint(
        run_dir,
        generation,
        checkpoint_callback=resumed_checkpoints.append,
    )
    result = resumed.execute()

    assert result.state == RunState.PACKAGED
    assert result.run.result == "success"
    assert part_calls == ["spec-resume-b"]
    assert _checkpoint_field(
        resumed_checkpoints[-1], "completed_part_specs"
    ) == ["spec-resume-a", "spec-resume-b"]

    recovered = StateStore(run_dir / "state")
    assert not recovered.exists("vr-tail")
    assert recovered.load("spec-resume-b").description == "second checkpoint part"


def test_resume_avoids_surviving_partial_attempt_directory(
    tmp_path: Path, checkpoint_harness: list[str]
):
    part_calls = checkpoint_harness
    run_dir, generation, _ = _interrupted_after_first_part(tmp_path, part_calls)
    partial = run_dir / "attempts" / "cmp-resume-b" / "attempt-1"
    partial.mkdir(parents=True)
    (partial / "partial.txt").write_text("uncommitted", encoding="utf-8")

    part_calls.clear()
    result = DesignRunController.resume_from_checkpoint(run_dir, generation).execute()

    assert result.state == RunState.PACKAGED
    assert part_calls == ["spec-resume-b"]
    state = StateStore(run_dir / "state")
    attempts = [
        entity
        for entity in state.restore_generation(result.run.final_version)
        if isinstance(entity, Attempt) and entity.part_spec == "spec-resume-b"
    ]
    assert [attempt.index for attempt in attempts] == [2]
    assert (partial / "partial.txt").read_text(encoding="utf-8") == "uncommitted"
    assert (run_dir / "attempts" / "cmp-resume-b" / "attempt-2" / "part.step").is_file()


@pytest.mark.parametrize("artifact_kind", ["facts", "step"])
def test_resume_fails_closed_when_checkpoint_evidence_bytes_are_tampered(
    tmp_path: Path,
    checkpoint_harness: list[str],
    artifact_kind: str,
):
    part_calls = checkpoint_harness
    run_dir, generation, _ = _interrupted_after_first_part(tmp_path, part_calls)
    snapshot = StateStore(run_dir / "state").restore_generation(generation)
    artifact = next(
        entity
        for entity in snapshot
        if isinstance(entity, Artifact) and entity.kind == artifact_kind
    )
    path = run_dir / artifact.path
    if artifact_kind == "facts":
        path.write_text('{"tampered": true}', encoding="utf-8")
    else:
        path.write_bytes(b"tampered STEP bytes\n")

    part_calls.clear()
    with pytest.raises(
        (ValueError, RuntimeError),
        match=r"(?i)(hash|tamper|evidence|mismatch)",
    ):
        DesignRunController.resume_from_checkpoint(run_dir, generation)

    # Verification happens before a skipped part is trusted or new work starts.
    assert part_calls == []


def test_resume_fails_closed_when_input_artifact_bytes_are_tampered(
    tmp_path: Path, checkpoint_harness: list[str]
):
    run_dir = tmp_path / "run-input-checkpoint"
    input_path = run_dir / "inputs" / "board.csv"
    input_path.parent.mkdir(parents=True)
    input_path.write_bytes(b"x_mm,y_mm\n10,20\n")
    input_entity = InputArtifact(
        id="inp-checkpoint-board",
        kind="board_outline",
        path="inputs/board.csv",
        sha256=hashlib.sha256(input_path.read_bytes()).hexdigest(),
        provenance={"source": "user", "filename": "board.csv"},
    )
    checkpoints = []

    def interrupt(checkpoint) -> None:
        checkpoints.append(checkpoint)
        if checkpoint.completed_part_specs == ["spec-resume-a"]:
            raise SimulatedInterruption

    with pytest.raises(SimulatedInterruption):
        DesignRunController(
            run_id="run-input-checkpoint",
            project_id="prj-input-checkpoint",
            entities=[*_entities(), input_entity],
            out_dir=run_dir,
            checkpoint_callback=interrupt,
        ).execute()
    input_path.write_bytes(b"tampered\n")
    checkpoint_harness.clear()

    with pytest.raises(ValueError, match=r"(?i)input hash mismatch"):
        DesignRunController.resume_from_checkpoint(
            run_dir, checkpoints[-1].generation
        )
    assert checkpoint_harness == []


def test_checkpoint_input_cannot_relabel_a_run_output(
    tmp_path: Path, checkpoint_harness: list[str]
):
    run_dir = tmp_path / "run-input-relabel"
    output = run_dir / "artifacts" / "facts.json"
    output.parent.mkdir(parents=True)
    output.write_bytes(b'{"measured": true}')
    # Model a legacy/tampered persisted entity that bypassed current canonical
    # intake validation. Recovery must still reject its escaped output path.
    relabeled = InputArtifact.model_construct(
        id="inp-relabeled-output",
        kind="reference",
        path="inputs/../artifacts/facts.json",
        sha256=hashlib.sha256(output.read_bytes()).hexdigest(),
        provenance={"source": "user"},
    )
    controller = DesignRunController(
        run_id="run-input-relabel",
        project_id="prj-input-relabel",
        entities=[*_entities(), relabeled],
        out_dir=run_dir,
    )

    with pytest.raises(ValueError, match=r"canonical inputs/<name>"):
        controller._verify_checkpoint_inputs(controller.entities)


def test_nonlexical_part_order_survives_generation_restore(
    tmp_path: Path, checkpoint_harness: list[str]
):
    entities = _entities()
    components = [entity for entity in entities if isinstance(entity, Component)]
    specs = [entity for entity in entities if isinstance(entity, PartSpec)]
    run_dir = tmp_path / "run-nonlexical-order"
    checkpoints = []

    def interrupt(checkpoint) -> None:
        checkpoints.append(checkpoint)
        if checkpoint.completed_part_specs == ["spec-resume-b"]:
            raise SimulatedInterruption

    with pytest.raises(SimulatedInterruption):
        DesignRunController(
            run_id="run-nonlexical-order",
            project_id="prj-nonlexical-order",
            entities=[*components, specs[1], specs[0]],
            out_dir=run_dir,
            checkpoint_callback=interrupt,
        ).execute()
    assert checkpoint_harness == ["spec-resume-b"]

    checkpoint_harness.clear()
    result = DesignRunController.resume_from_checkpoint(
        run_dir, checkpoints[-1].generation
    ).execute()

    assert result.state == RunState.PACKAGED
    assert checkpoint_harness == ["spec-resume-a"]


def test_discarded_failed_attempt_ids_do_not_collide_after_resume(
    tmp_path: Path, checkpoint_harness: list[str], monkeypatch: pytest.MonkeyPatch
):
    original_part_loop = DesignRunController._part_loop
    injected = False

    def part_loop_with_discarded_failure(self, spec):
        nonlocal injected
        if not injected:
            injected = True
            discarded = ValidationResult(
                id=f"vr-{self._vr_index:04d}",
                check="chk-discarded-repair-attempt",
                severity="hard",
                status="fail",
                run=self.run.id,
                producer="att-discarded",
            )
            self._vr_index += 1
            self.store.save(discarded)
        return original_part_loop(self, spec)

    monkeypatch.setattr(DesignRunController, "_part_loop", part_loop_with_discarded_failure)
    run_dir = tmp_path / "run-repair-id-resume"
    checkpoints = []

    def interrupt(checkpoint) -> None:
        checkpoints.append(checkpoint)
        if checkpoint.completed_part_specs == ["spec-resume-a"]:
            raise SimulatedInterruption

    with pytest.raises(SimulatedInterruption):
        DesignRunController(
            run_id="run-repair-id-resume",
            project_id="prj-repair-id-resume",
            entities=_entities(),
            out_dir=run_dir,
            checkpoint_callback=interrupt,
        ).execute()
    assert checkpoints[-1].next_validation_index == 2

    result = DesignRunController.resume_from_checkpoint(
        run_dir, checkpoints[-1].generation
    ).execute()
    final_ids = result.run.validation_results

    assert len(final_ids) == len(set(final_ids))
    assert "vr-0000" not in final_ids
    assert {"vr-0001", "vr-0002"}.issubset(final_ids)


def test_real_cad_enclosure_resumes_without_rerunning_passing_base(tmp_path: Path):
    brief = DesignBrief(
        id="brf-real-resume",
        project="prj-real-resume",
        text="Electronics enclosure for a 60 by 40 mm PCB",
        params={
            "pcb_x_mm": 60.0,
            "pcb_y_mm": 40.0,
            "pcb_thickness_mm": 1.6,
            "pcb_hole_pitch_x_mm": 50.0,
            "pcb_hole_pitch_y_mm": 32.0,
            "floor_thickness_mm": 2.0,
            "wall_thickness_mm": 2.0,
            "enclosure_height_mm": 20.0,
            "inner_clearance_mm": 12.0,
            "standoff_height_mm": 5.0,
            "standoff_od_mm": 7.0,
            "lid_thickness_mm": 2.0,
            "corner_inset_mm": 12.0,
            "fillet_mm": 3.0,
        },
    )
    run_dir = tmp_path / "real-cad-resume"
    entities, stacks = plan_enclosure_state(
        brief,
        reference_components={"cmp-pcb"},
    )
    entities.append(
        materialize_catalog_pcb_reference(
            entities,
            run_dir,
            artifact_id="inp-checkpoint-resume-catalog-pcb",
        )
    )
    checkpoints = []

    def interrupt(checkpoint) -> None:
        checkpoints.append(checkpoint)
        if len(checkpoint.completed_part_specs) == 1:
            raise SimulatedInterruption

    with pytest.raises(SimulatedInterruption):
        DesignRunController(
            run_id="run-real-cad-resume",
            project_id=brief.project,
            entities=[*entities, brief],
            out_dir=run_dir,
            joint_stacks=stacks,
            checkpoint_callback=interrupt,
        ).execute()
    checkpoint = checkpoints[-1]
    checkpoint_entities = StateStore(run_dir / "state").verify_generation(
        checkpoint.generation
    )
    passing_attempt = next(
        entity
        for entity in checkpoint_entities
        if isinstance(entity, Attempt)
        and entity.id in checkpoint.completed_attempts.values()
    )
    checkpoint_artifacts = {
        entity.id: entity.sha256
        for entity in checkpoint_entities
        if isinstance(entity, Artifact)
        and entity.producer == passing_attempt.id
        and entity.kind in {"script", "facts", "step", "stl"}
    }

    result = DesignRunController.resume_from_checkpoint(
        run_dir, checkpoint.generation
    ).execute()

    assert result.state == RunState.PACKAGED
    assert len(result.run.validation_results) == len(set(result.run.validation_results))
    final_entities = StateStore(run_dir / "state").verify_generation(
        result.run.final_version
    )
    final_attempt = next(
        entity
        for entity in final_entities
        if isinstance(entity, Attempt) and entity.id == passing_attempt.id
    )
    final_artifacts = {
        entity.id: entity.sha256
        for entity in final_entities
        if isinstance(entity, Artifact)
        and entity.producer == final_attempt.id
        and entity.kind in {"script", "facts", "step", "stl"}
    }
    assert final_attempt.checkpoint_generation == passing_attempt.checkpoint_generation
    assert final_artifacts == checkpoint_artifacts
    assert len(list((run_dir / "attempts" / "cmp-enc-base").glob("attempt-*"))) == 1
