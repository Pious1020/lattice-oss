from __future__ import annotations

import hashlib
from pathlib import Path

import cadquery as cq
import pytest
from agent_orchestrator import cad_verification
from agent_orchestrator.construction_replay import (
    construction_record_bytes,
    create_construction_record,
)

from assembly_composer import (
    assess_single_cylinder_engine_bom,
    default_single_cylinder_engine_bom,
    engine_motion_step_paths,
)


_GENERATED_OCCURRENCES = (
    ("crankcase", "crankcase", "crankcase"),
    ("cylinder_liner", "cylinder_liner", "cylinder_liner"),
    ("cylinder_head", "cylinder_head", "cylinder_head"),
    ("piston", "piston", "piston"),
    ("rod", "connecting_rod", "connecting_rod"),
    ("wrist_pin", "wrist_pin", "wrist_pin"),
    ("crank", "crankshaft_throw", "crankshaft_throw"),
    ("main_bearing_cap_1", "bearing_cap", "main_bearing_cap"),
    ("main_bearing_cap_2", "bearing_cap", "main_bearing_cap"),
    ("intake_camshaft_lobe", "intake_camshaft_lobe", "intake_camshaft_lobe"),
    ("exhaust_camshaft_lobe", "exhaust_camshaft_lobe", "exhaust_camshaft_lobe"),
    ("crank_timing_gear", "crank_timing_gear", "crank_timing_gear"),
    ("cam_timing_gear", "cam_timing_gear", "cam_timing_gear"),
)


def _export_definition(root: Path, part_id: str, size: float) -> tuple[Path, str, int]:
    path = root / "definitions" / f"{part_id}-{size:g}.step"
    path.parent.mkdir(parents=True, exist_ok=True)
    cq.exporters.export(cq.Workplane("XY").box(size, size, size).val(), str(path))
    payload = path.read_bytes()
    return path.resolve(), hashlib.sha256(payload).hexdigest(), len(payload)


def _body(
    root: Path,
    *,
    body_id: str,
    part_id: str,
    semantic_role: str,
    definition: tuple[Path, str, int],
    x_mm: float,
) -> dict[str, object]:
    step_path, step_sha256, step_size = definition
    record_path = root / "records" / f"{body_id}.json"
    record_path.parent.mkdir(parents=True, exist_ok=True)
    record = create_construction_record(
        source="import cadquery as cq\ndef build(params):\n    return cq.Workplane('XY').box(1, 1, 1)\n",
        parameters={"body_id": body_id, "part_id": part_id},
        artifact_sha256=step_sha256,
        artifact_size_bytes=step_size,
    )
    record_path.write_bytes(construction_record_bytes(record))
    return {
        "body_id": body_id,
        "construction_record_path": str(record_path.resolve()),
        "construction_record_sha256": hashlib.sha256(record_path.read_bytes()).hexdigest(),
        "part_id": part_id,
        "pose": {
            "translation_mm": [x_mm, 0.0, 0.0],
            "quaternion_wxyz": [1.0, 0.0, 0.0, 0.0],
        },
        "semantic_role": semantic_role,
        "step_path": str(step_path),
        "step_sha256": step_sha256,
        "step_size_bytes": step_size,
    }


def _assembly(root: Path) -> dict[str, object]:
    definitions = {
        part_id: _export_definition(root, part_id, 2.0 + index * 0.1)
        for index, part_id in enumerate(
            (
                "crankcase",
                "cylinder_liner",
                "cylinder_head",
                "piston",
                "connecting_rod",
                "wrist_pin",
                "crankshaft_throw",
                "bearing_cap",
                "intake_camshaft_lobe",
                "exhaust_camshaft_lobe",
                "crank_timing_gear",
                "cam_timing_gear",
            )
        )
    }
    bodies = [
        _body(
            root,
            body_id=body_id,
            part_id=part_id,
            semantic_role=semantic_role,
            definition=definitions[part_id],
            x_mm=index * 10.0,
        )
        for index, (body_id, part_id, semantic_role) in enumerate(_GENERATED_OCCURRENCES)
    ]
    assembly_id = "single-cylinder-engine"
    return {
        "assembly_id": assembly_id,
        "assembly_sha256": cad_verification.assembly_artifact_sha256(assembly_id, bodies),
        "bodies": bodies,
        "contract_version": cad_verification.ASSEMBLY_ARTIFACT_CONTRACT_VERSION,
    }


def test_default_engine_bom_has_exact_physical_denominator_and_legacy_motion_ids() -> None:
    requirements = default_single_cylinder_engine_bom()

    assert sum(item.quantity for item in requirements) == 19
    assert len(requirements) == 14
    assert {item.part_id: item.quantity for item in requirements} == {
        "crankcase": 1,
        "cylinder_liner": 1,
        "cylinder_head": 1,
        "piston": 1,
        "connecting_rod": 1,
        "wrist_pin": 1,
        "crankshaft_throw": 1,
        "bearing_cap": 2,
        "intake_camshaft_lobe": 1,
        "exhaust_camshaft_lobe": 1,
        "crank_timing_gear": 1,
        "cam_timing_gear": 1,
        "main_bearing": 2,
        "head_bolt": 4,
    }
    instance_ids = {instance_id for item in requirements for instance_id in item.instance_ids}
    assert {"piston", "rod", "crank"}.issubset(instance_ids)


def test_bom_consumes_hash_bound_contract_and_reports_raw_part_coverage(tmp_path: Path) -> None:
    model = _assembly(tmp_path)

    assessment = assess_single_cylinder_engine_bom(model, workspace_root=tmp_path)

    assert dict(assessment.raw_counts) == {
        "physical_instances_total": 19,
        "hash_bound_instances": 13,
        "contract_validation_only_instances": 13,
        "production_executor_published_instances": 0,
        "abstract_instances": 6,
        "part_definitions_total": 14,
        "hash_bound_part_definitions": 12,
        "abstract_part_definitions": 2,
        "shared_part_definitions_total": 3,
        "hash_bound_shared_part_definitions": 1,
        "unexpected_contract_bodies": 0,
    }
    assert assessment.abstract_instance_ids == (
        "head_bolt_1",
        "head_bolt_2",
        "head_bolt_3",
        "head_bolt_4",
        "main_bearing_1",
        "main_bearing_2",
    )
    assert set(assessment.artifact_sha256_by_component) == {
        item[0] for item in _GENERATED_OCCURRENCES
    }
    assert {item.evidence_path.value for item in assessment.instances if item.hash_bound} == {
        "contract_validation_only"
    }
    assert {item.evidence_path.value for item in assessment.instances if not item.hash_bound} == {
        "abstract"
    }
    assert (
        assessment.artifact_sha256_by_component["main_bearing_cap_1"]
        == assessment.artifact_sha256_by_component["main_bearing_cap_2"]
    )
    assert assessment.instances_by_id["main_bearing_cap_1"].construction_record_sha256 != (
        assessment.instances_by_id["main_bearing_cap_2"].construction_record_sha256
    )
    assert assessment.fully_hash_bound is False
    assert assessment.required_crank_cycle_deg == 720.0

    items = assessment.bom_items()
    assert len(items) == 14
    assert sum(item.qty for item in items) == 19.0
    assert next(item for item in items if item.component == "head_bolt").qty == 4.0
    assert (
        "contract_validation_only"
        in next(item for item in items if item.component == "piston").notes
    )
    assert (
        "abstract/unbound" in next(item for item in items if item.component == "main_bearing").notes
    )


def test_repeated_generated_instances_must_share_one_step_artifact(tmp_path: Path) -> None:
    model = _assembly(tmp_path)
    bodies = model["bodies"]
    assert isinstance(bodies, list)
    replacement = _body(
        tmp_path,
        body_id="main_bearing_cap_2",
        part_id="bearing_cap",
        semantic_role="main_bearing_cap",
        definition=_export_definition(tmp_path, "bearing_cap-variant", 4.0),
        x_mm=80.0,
    )
    cap_index = next(
        index for index, body in enumerate(bodies) if body["body_id"] == "main_bearing_cap_2"
    )
    bodies[cap_index] = replacement
    model["assembly_sha256"] = cad_verification.assembly_artifact_sha256(
        str(model["assembly_id"]), bodies
    )

    with pytest.raises(ValueError, match="do not share one STEP artifact"):
        assess_single_cylinder_engine_bom(model, workspace_root=tmp_path)


def test_contract_body_cannot_silently_change_bom_role(tmp_path: Path) -> None:
    model = _assembly(tmp_path)
    bodies = model["bodies"]
    assert isinstance(bodies, list)
    bodies[0]["semantic_role"] = "unrelated_housing"
    model["assembly_sha256"] = cad_verification.assembly_artifact_sha256(
        str(model["assembly_id"]), bodies
    )

    with pytest.raises(ValueError, match="does not match BOM role"):
        assess_single_cylinder_engine_bom(model, workspace_root=tmp_path)


def test_motion_projection_uses_existing_exact_five_part_socket(tmp_path: Path) -> None:
    full = _assembly(tmp_path)
    bodies = full["bodies"]
    assert isinstance(bodies, list)
    motion_body_ids = {"piston", "rod", "crank", "cylinder_liner", "wrist_pin"}
    motion_bodies = [body for body in bodies if body["body_id"] in motion_body_ids]
    motion_id = "single-cylinder-engine-motion"
    motion_model = {
        "assembly_id": motion_id,
        "assembly_sha256": cad_verification.assembly_artifact_sha256(motion_id, motion_bodies),
        "bodies": motion_bodies,
        "contract_version": cad_verification.ASSEMBLY_ARTIFACT_CONTRACT_VERSION,
    }

    paths = engine_motion_step_paths(motion_model, workspace_root=tmp_path)

    assert set(paths) == {
        "piston",
        "connecting_rod",
        "crankshaft_throw",
        "cylinder_liner",
        "wrist_pin",
    }
    assert all(Path(path).is_file() for path in paths.values())
