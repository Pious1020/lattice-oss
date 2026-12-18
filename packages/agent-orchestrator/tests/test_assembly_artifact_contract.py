from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import cadquery as cq
import pytest

from agent_orchestrator import cad_verification as verification
from agent_orchestrator.construction_replay import (
    construction_record_bytes,
    create_construction_record,
)


ARCHETYPE_PATH = Path(__file__).parents[3] / "scripts" / "cad_reliability_archetypes.v2.json"


def _brief(brief_id: str) -> str:
    payload = json.loads(ARCHETYPE_PATH.read_text(encoding="utf-8"))
    return str(next(item for item in payload["briefs"] if item["id"] == brief_id)["brief"])


def _tooth(
    *,
    radial_length: float,
    radius: float,
    angle_deg: float,
) -> cq.Workplane:
    return (
        cq.Workplane("XY")
        .box(radial_length, 2.0, 4.0, centered=(True, True, False))
        .translate((radius, 0.0, 0.0))
        .rotate((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), angle_deg)
    )


def _external_gear(*, root_radius: float, tip_radius: float, tooth_count: int) -> cq.Shape:
    gear = cq.Workplane("XY").circle(root_radius).extrude(4.0)
    radial_length = tip_radius - root_radius + 0.6
    tooth_radius = (root_radius + tip_radius - 0.6) / 2.0
    for index in range(tooth_count):
        gear = gear.union(
            _tooth(
                radial_length=radial_length,
                radius=tooth_radius,
                angle_deg=360.0 * index / tooth_count,
            )
        )
    return gear.clean().val()


def _ring_gear() -> cq.Shape:
    ring = cq.Workplane("XY").circle(42.0).circle(27.0).extrude(4.0)
    for index in range(12):
        ring = ring.union(
            _tooth(
                radial_length=3.3,
                radius=25.65,
                angle_deg=30.0 * index,
            )
        )
    return ring.clean().val()


def _pose(*, x: float = 0.0, y: float = 0.0, angle_deg: float = 0.0) -> dict[str, object]:
    half = math.radians(angle_deg) / 2.0
    quaternion = [math.cos(half), 0.0, 0.0, math.sin(half)]
    if next(value for value in quaternion if abs(value) > 1.0e-15) < 0.0:
        quaternion = [-value for value in quaternion]
    return {
        "translation_mm": [x, y, 0.0],
        "quaternion_wxyz": quaternion,
    }


def _body(
    tmp_path: Path,
    *,
    body_id: str,
    part_id: str,
    role: str,
    shape: cq.Shape,
    pose: dict[str, object],
) -> dict[str, object]:
    step_path = tmp_path / f"{body_id}.step"
    record_path = tmp_path / f"{body_id}-construction.json"
    cq.exporters.export(shape, str(step_path))
    step = step_path.read_bytes()
    step_sha256 = hashlib.sha256(step).hexdigest()
    record = create_construction_record(
        source="import cadquery as cq\ndef build(params):\n    return cq.Workplane('XY').box(1, 1, 1)\n",
        parameters={"body_id": body_id, "part_id": part_id},
        artifact_sha256=step_sha256,
        artifact_size_bytes=len(step),
    )
    record_path.write_bytes(construction_record_bytes(record))
    record_sha256 = hashlib.sha256(record_path.read_bytes()).hexdigest()
    return {
        "body_id": body_id,
        "construction_record_path": str(record_path),
        "construction_record_sha256": record_sha256,
        "part_id": part_id,
        "pose": pose,
        "semantic_role": role,
        "step_path": str(step_path),
        "step_sha256": step_sha256,
        "step_size_bytes": len(step),
    }


def _planetary_assembly(tmp_path: Path, *, center_distance_mm: float) -> dict[str, object]:
    bodies = [
        _body(
            tmp_path,
            body_id="sun-occurrence",
            part_id="sun-gear",
            role="sun",
            shape=_external_gear(root_radius=8.0, tip_radius=10.0, tooth_count=12),
            pose=_pose(),
        ),
        _body(
            tmp_path,
            body_id="ring-occurrence",
            part_id="ring-gear",
            role="ring",
            shape=_ring_gear(),
            pose=_pose(),
        ),
    ]
    for index, angle_deg in enumerate((0.0, 120.0, 240.0), start=1):
        angle = math.radians(angle_deg)
        bodies.append(
            _body(
                tmp_path,
                body_id=f"planet-occurrence-{index}",
                part_id="planet-gear",
                role="planet",
                shape=_external_gear(root_radius=5.0, tip_radius=7.0, tooth_count=8),
                pose=_pose(
                    x=center_distance_mm * math.cos(angle),
                    y=center_distance_mm * math.sin(angle),
                    angle_deg=angle_deg + 180.0,
                ),
            )
        )
    assembly_id = "planetary-mesh-assembly"
    return {
        "assembly_id": assembly_id,
        "assembly_sha256": verification.assembly_artifact_sha256(assembly_id, bodies),
        "bodies": bodies,
        "contract_version": verification.ASSEMBLY_ARTIFACT_CONTRACT_VERSION,
    }


def _evaluate(model: dict[str, object], tmp_path: Path) -> verification.MeasuredCheck:
    requirement = verification.derive_acknowledged_gap_requirements(
        _brief("helical-planetary-gearset")
    )[0]
    result = verification.AssemblyArtifactMeasurementRunner(
        workspace_root=tmp_path
    ).run(model, verification.ACKNOWLEDGED_GAP_CHECK_ID)
    return verification._evaluate_check(requirement, result)


def test_hash_bound_assembly_closes_physical_mesh_contact(tmp_path: Path) -> None:
    model = _planetary_assembly(tmp_path, center_distance_mm=17.0)

    normalized = verification.validate_assembly_artifact_model(
        model,
        workspace_root=tmp_path,
    )
    measured = _evaluate(model, tmp_path)

    assert len(normalized["bodies"]) == 5
    assert {body["body_id"] for body in normalized["bodies"]} == {
        "sun-occurrence",
        "ring-occurrence",
        "planet-occurrence-1",
        "planet-occurrence-2",
        "planet-occurrence-3",
    }
    assert measured.status == "verified_correct"
    assertions = measured.actual["assertions"]
    contact = assertions["physical_mesh_contact"]
    assert contact["status"] == "verified_correct"
    assert contact["method"] == "opencascade_hash_bound_body_boundary_contact"
    assert contact["evidence"]["body_count"] == 5
    assert len(contact["evidence"]["contact_pairs"]) == 6
    assert assertions["equal_planet_angular_spacing"]["status"] == "verified_correct"


def test_nonmeshing_hash_bound_bodies_are_verified_wrong(tmp_path: Path) -> None:
    model = _planetary_assembly(tmp_path, center_distance_mm=18.0)

    measured = _evaluate(model, tmp_path)

    assert measured.status == "verified_wrong"
    assertions = measured.actual["assertions"]
    assert assertions["physical_mesh_contact"]["status"] == "verified_wrong"
    assert assertions["equal_planet_angular_spacing"]["status"] == "verified_correct"
    assert any(
        not pair["contact_verified"]
        for pair in assertions["physical_mesh_contact"]["evidence"]["contact_pairs"]
    )


def test_assembly_identity_binds_every_body_pose_and_digest(tmp_path: Path) -> None:
    model = _planetary_assembly(tmp_path, center_distance_mm=17.0)
    tampered_pose = json.loads(json.dumps(model))
    tampered_pose["bodies"][2]["pose"]["translation_mm"][0] += 0.5

    with pytest.raises(
        verification.VerificationContractError,
        match="assembly artifact identity does not match its bodies",
    ):
        verification.validate_assembly_artifact_model(
            tampered_pose,
            workspace_root=tmp_path,
        )

    tampered_step = json.loads(json.dumps(model))
    step_path = Path(tampered_step["bodies"][0]["step_path"])
    step_path.write_bytes(step_path.read_bytes() + b"\n")
    with pytest.raises(
        verification.VerificationContractError,
        match="STEP identity does not match",
    ):
        verification.validate_assembly_artifact_model(
            tampered_step,
            workspace_root=tmp_path,
        )


def test_body_part_attribution_is_bound_to_its_construction_record(tmp_path: Path) -> None:
    model = _planetary_assembly(tmp_path, center_distance_mm=17.0)
    model["bodies"][0]["part_id"] = "different-sun-part"
    model["assembly_sha256"] = verification.assembly_artifact_sha256(
        str(model["assembly_id"]), model["bodies"]
    )

    with pytest.raises(
        verification.VerificationContractError,
        match="not attributable to its construction record",
    ):
        verification.validate_assembly_artifact_model(model, workspace_root=tmp_path)


def test_each_assembly_body_retains_single_solid_part_invariant(tmp_path: Path) -> None:
    model = _planetary_assembly(tmp_path, center_distance_mm=17.0)
    compound = cq.Compound.makeCompound(
        [
            cq.Workplane("XY").box(1.0, 1.0, 1.0).val(),
            cq.Workplane("XY").box(1.0, 1.0, 1.0).translate((3.0, 0.0, 0.0)).val(),
        ]
    )
    replacement = _body(
        tmp_path,
        body_id="sun-occurrence",
        part_id="sun-gear",
        role="sun",
        shape=compound,
        pose=_pose(),
    )
    model["bodies"][0] = replacement
    model["assembly_sha256"] = verification.assembly_artifact_sha256(
        str(model["assembly_id"]), model["bodies"]
    )

    with pytest.raises(
        verification.VerificationContractError,
        match="must be one valid solid",
    ):
        verification.validate_assembly_artifact_model(model, workspace_root=tmp_path)


def test_unique_part_ids_expose_motion_sweep_and_mating_socket(tmp_path: Path) -> None:
    model = _planetary_assembly(tmp_path, center_distance_mm=17.0)
    part_ids = (
        "piston",
        "connecting_rod",
        "crankshaft_throw",
        "cylinder_liner",
        "wrist_pin",
    )
    for body, part_id in zip(model["bodies"], part_ids, strict=True):
        body["part_id"] = part_id
        record = create_construction_record(
            source="import cadquery as cq\ndef build(params):\n    return cq.Workplane('XY').box(1, 1, 1)\n",
            parameters={"body_id": body["body_id"], "part_id": part_id},
            artifact_sha256=str(body["step_sha256"]),
            artifact_size_bytes=int(body["step_size_bytes"]),
        )
        record_path = Path(body["construction_record_path"])
        record_path.write_bytes(construction_record_bytes(record))
        body["construction_record_sha256"] = hashlib.sha256(
            record_path.read_bytes()
        ).hexdigest()
    model["assembly_sha256"] = verification.assembly_artifact_sha256(
        str(model["assembly_id"]), model["bodies"]
    )

    paths = verification.assembly_step_paths_by_part(model, workspace_root=tmp_path)

    assert set(paths) == set(part_ids)
    assert all(Path(path).is_file() for path in paths.values())


def test_repeated_part_definition_requires_body_id_addressing(tmp_path: Path) -> None:
    model = _planetary_assembly(tmp_path, center_distance_mm=17.0)

    by_body = verification.assembly_bodies_by_id(model, workspace_root=tmp_path)
    assert set(by_body) == {
        "sun-occurrence",
        "ring-occurrence",
        "planet-occurrence-1",
        "planet-occurrence-2",
        "planet-occurrence-3",
    }
    assert by_body["planet-occurrence-1"]["part_id"] == "planet-gear"
    assert by_body["planet-occurrence-2"]["part_id"] == "planet-gear"
    assert by_body["planet-occurrence-1"]["pose"] != by_body["planet-occurrence-2"]["pose"]

    with pytest.raises(
        verification.VerificationContractError,
        match="repeated part ids",
    ):
        verification.assembly_step_paths_by_part(model, workspace_root=tmp_path)
