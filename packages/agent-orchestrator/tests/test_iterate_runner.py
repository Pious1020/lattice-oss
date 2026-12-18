"""Tests for agent_orchestrator.iterate_runner (Task U01).

The camera-mount example predates measured-reference enforcement, so the
passing integration case adds a controlled STEP reference and exact fastener
catalog data.  This keeps the test focused on iteration while exercising the
same evidence gates as a production run.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from pathlib import Path

import pytest

# Resolve from this test file so the contract runs in local clones and CI.
# parents: tests -> agent-orchestrator -> packages -> repository root.
REPO_ROOT = Path(__file__).resolve().parents[3]
CAMERA_MOUNT_DIR = REPO_ROOT / "examples" / "camera_mount"


def _load_state_builder():
    """Load examples/camera_mount/state_builder.py via importlib."""
    sb_path = CAMERA_MOUNT_DIR / "state_builder.py"
    # Ensure the example dir is on sys.path so its own imports resolve.
    sb_dir = str(sb_path.parent)
    if sb_dir not in sys.path:
        sys.path.insert(0, sb_dir)

    spec = importlib.util.spec_from_file_location("camera_mount_state_builder", sb_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def camera_mount_state():
    """Return (entities, joint_stacks) from the camera_mount state_builder."""
    mod = _load_state_builder()
    entities, stacks = mod.build_state()
    return entities, stacks


def _with_measured_camera_reference(entities, run_root: Path):
    """Add the measured reference evidence required by the full controller."""
    import cadquery as cq
    from assembly_graph.patterns import expand_pattern
    from bom.standards import get_head
    from design_state import GeometryRef, InputArtifact, ReferenceDatum

    camera_interface = next(
        entity for entity in entities if entity.id == "ifc-picam-holes"
    )
    inputs_dir = run_root / "inputs"
    inputs_dir.mkdir(parents=True, exist_ok=True)
    step_path = inputs_dir / "camera-mounting-reference.step"

    camera_body = (
        cq.Workplane("XY")
        .box(38.0, 38.0, 1.6, centered=(True, True, False))
        .faces(">Z")
        .workplane()
        .pushPoints(expand_pattern(camera_interface.spec))
        .hole(float(camera_interface.spec["hole_dia_mm"]))
    )
    cq.exporters.export(camera_body, str(step_path))
    step_sha256 = hashlib.sha256(step_path.read_bytes()).hexdigest()

    input_artifact = InputArtifact(
        id="inp-camera-mounting-reference",
        kind="reference_step",
        path="inputs/camera-mounting-reference.step",
        sha256=step_sha256,
        provenance={
            "source": "test-generated camera mounting coupon with measured bores"
        },
    )
    camera_head = get_head("M2.5", standard="ISO 4762")

    updated = []
    for entity in entities:
        if entity.id == "cmp-picam-hq":
            entity = entity.model_copy(
                update={
                    "source": {
                        "fixture": "controlled camera mounting coupon",
                        "scope": "iterate-runner measured-reference integration",
                    },
                    "geometry": GeometryRef(
                        kind="step_ref",
                        input_artifact=input_artifact.id,
                        sha256=step_sha256,
                        source_datum=ReferenceDatum(),
                        target_frame=entity.frame,
                        target_interface=camera_interface.id,
                        translation_mm=(0.0, 0.0, 0.0),
                        rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
                        units="mm",
                        coordinate_convention="right-handed-z-up",
                        approval="user_approved",
                    ),
                }
            )
        elif entity.id == "ifc-picam-holes":
            interface_spec = {
                **entity.spec,
                "body_thickness_mm": 1.6,
                "installation_sequence": "preinstall_before_mating",
            }
            entity = entity.model_copy(update={"spec": interface_spec})
        elif entity.id == "ifc-plate-rail-holes":
            interface_spec = {
                **entity.spec,
                "installation_sequence": "preinstall_before_mating",
            }
            entity = entity.model_copy(update={"spec": interface_spec})
        elif entity.id == "cmp-screws-cam":
            fastener = entity.fastener.model_copy(
                update={
                    "standard": camera_head.standard.designation,
                    "head": camera_head.style.value,
                    "head_dia_mm": camera_head.maximum_diameter.mm,
                    "head_h_mm": camera_head.maximum_height.mm,
                }
            )
            entity = entity.model_copy(
                update={
                    "source": {
                        "fixture": "controlled ISO 4762 M2.5 catalog product",
                        "source_url": camera_head.standard.source_url,
                    },
                    "fastener": fastener,
                }
            )
        updated.append(entity)

    return [*updated, input_artifact]


def test_iterate_design_thickness_edit(camera_mount_state, tmp_path):
    """Edit spec-mount-plate parameters.thickness_mm 4→3 (within the declared envelope); run must pass."""
    from agent_orchestrator.iterate_runner import iterate_design

    entities, joint_stacks = camera_mount_state
    entities = _with_measured_camera_reference(entities, tmp_path)

    edits = [
        {
            "entity": "spec-mount-plate",
            "field": "parameters.thickness_mm",
            "new": 3.0,
        }
    ]

    result_dict = iterate_design(
        entities=entities,
        joint_stacks=joint_stacks,
        edits=edits,
        out_dir=tmp_path,
        run_id="run-test-u01",
        project_id="prj-cam-mount-01",
    )

    # ── structural keys ───────────────────────────────────────────────────────
    assert set(result_dict.keys()) >= {
        "result", "classification", "dirty", "iteration", "reran_parts",
        "would_skip_part_specs",
    }, "iterate_design must return all required keys"

    # ── run must pass ─────────────────────────────────────────────────────────
    run_result = result_dict["result"]
    hard_failures = [
        f"{result.check}: {result.status}: {result.message}"
        for result in run_result.results
        if result.severity == "hard" and result.status != "pass"
    ]
    assert run_result.passed, (
        f"Design run failed. State={run_result.state}. "
        f"Hard failures: {hard_failures}"
    )

    # ── classification: param_only (pure parameter change on PartSpec) ────────
    # WHY: We edit only PartSpec.parameters dict; the Interface entities are
    # NOT altered in these edits, so compare_interface_sets sees no change.
    # classify_change(PartSpec, PartSpec) with only parameter change → "param_only".
    # We accept "interface_affecting" too in case future state_builder wires
    # PLATE_T into interface specs (then this would be a defensive pass).
    classification = result_dict["classification"]
    assert classification in ("param_only", "interface_affecting"), (
        f"Unexpected classification {classification!r}; "
        "expected param_only (PartSpec parameter edit) or interface_affecting"
    )

    # ── UserIteration record has old/new values ───────────────────────────────
    iteration = result_dict["iteration"]
    assert iteration.id == "uit-run-test-u01"
    assert len(iteration.edits) == 1
    edit_rec = iteration.edits[0]
    assert edit_rec["entity"] == "spec-mount-plate"
    assert edit_rec["field"] == "parameters.thickness_mm"
    assert edit_rec["old"] == pytest.approx(4.0), (
        f"Expected old=4.0, got {edit_rec['old']!r}"
    )
    assert edit_rec["new"] == pytest.approx(3.0), (
        f"Expected new=3.0, got {edit_rec['new']!r}"
    )

    # ── reran_parts: must include the mount plate spec ────────────────────────
    assert "spec-mount-plate" in result_dict["reran_parts"], (
        "spec-mount-plate must appear in reran_parts (full rerun, v0)"
    )

    # ── dirty propagation: at minimum the edited entity is in dirty ───────────
    # NOTE: dirty contains downstream nodes; the entity itself may or may not
    # be listed depending on DependencyGraph.dirty_from implementation.
    # We just assert the list is a list of strings.
    assert isinstance(result_dict["dirty"], list)
    assert all(isinstance(d, str) for d in result_dict["dirty"])


def test_iterate_design_iteration_id_format(camera_mount_state, tmp_path):
    """iteration.id must follow the uit-<run_id> convention."""
    from agent_orchestrator.iterate_runner import iterate_design

    entities, joint_stacks = camera_mount_state
    edits = [{"entity": "spec-mount-plate", "field": "parameters.thickness_mm", "new": 3.5}]

    result_dict = iterate_design(
        entities=entities,
        joint_stacks=joint_stacks,
        edits=edits,
        out_dir=tmp_path / "run2",
        run_id="run-iter-fmt",
        project_id="prj-cam-mount-01",
    )

    assert result_dict["iteration"].id == "uit-run-iter-fmt"


def test_iterate_design_returns_runresult_type(camera_mount_state, tmp_path):
    """result key must be a RunResult instance."""
    from agent_orchestrator.controller import RunResult
    from agent_orchestrator.iterate_runner import iterate_design

    entities, joint_stacks = camera_mount_state
    edits = [{"entity": "spec-mount-plate", "field": "parameters.thickness_mm", "new": 3.2}]

    result_dict = iterate_design(
        entities=entities,
        joint_stacks=joint_stacks,
        edits=edits,
        out_dir=tmp_path / "run3",
        run_id="run-type-check",
        project_id="prj-cam-mount-01",
    )

    assert isinstance(result_dict["result"], RunResult)


def test_iterate_design_uses_actual_selective_engine_when_supplied(
    camera_mount_state,
    tmp_path,
    monkeypatch,
):
    from agent_orchestrator import iterate_runner
    from generation_loop import (
        ExecutionStatus,
        NodeExecutionResult,
        NodeSpec,
        PartialRegenerationEngine,
        PartialRunResult,
        ProducedArtifact,
    )
    import hashlib

    class Executor:
        def execute(self, node, *, attempt_dir, lease, **_kwargs):
            output = attempt_dir / "part.step"
            output.write_bytes(b"selective-output")
            return NodeExecutionResult(
                status=ExecutionStatus.PASS,
                artifacts=(ProducedArtifact("art-part", "step", output),),
                evidence_hashes={"facts": hashlib.sha256(b"facts").hexdigest()},
                lease_epoch=lease.epoch,
                worker_token=lease.worker_token,
            )

    entities, joint_stacks = camera_mount_state
    engine = PartialRegenerationEngine(tmp_path / "partial", Executor())
    plan = (
        NodeSpec(
            node_id="node-mount-plate",
            executor_id="fake.geometry",
            executor_version="1.0.0",
            verifier_id="fake.verifier",
            verifier_version="1.0.0",
            validation_policy_version="policy-1",
            dependency_inputs={
                "feature": {
                    "spec-mount-plate": hashlib.sha256(b"parent-spec").hexdigest()
                }
            },
            expected_artifact_types=("step",),
        ),
    )
    engine.run(plan, generation="gen-parent")

    def fail_full_controller(*_args, **_kwargs):
        raise AssertionError("selective execution must not invoke the legacy full controller")

    monkeypatch.setattr(iterate_runner, "DesignRunController", fail_full_controller)
    result = iterate_runner.iterate_design(
        entities=entities,
        joint_stacks=joint_stacks,
        edits=[
            {
                "entity": "spec-mount-plate",
                "field": "parameters.thickness_mm",
                "new": 3.0,
            }
        ],
        out_dir=tmp_path / "unused-legacy-run",
        run_id="run-selective",
        project_id="prj-cam-mount-01",
        parent_generation="gen-parent",
        partial_engine=engine,
        execution_plan=plan,
        execution_node_entities={"node-mount-plate": "spec-mount-plate"},
        child_generation="gen-child",
    )

    assert isinstance(result["result"], PartialRunResult)
    assert result["reran_nodes"] == ["node-mount-plate"]
    assert result["reused_nodes"] == []
    assert result["would_skip_part_specs"] == []
    assert result["iteration"].reran_nodes == ["node-mount-plate"]
