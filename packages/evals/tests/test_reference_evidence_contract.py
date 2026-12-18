"""Regression tests for hash-bound legacy reference evidence."""

from __future__ import annotations

import copy
import hashlib

import pytest

from evals.benchmarks import BENCHMARKS, ReferenceEvidenceContract
from evals.run import _persisted_validation_results, _reference_evidence_record


def _camera_contract():
    camera = next(item for item in BENCHMARKS if item.id == "cam-01-picam-rail")
    return camera.required_reference_evidence[0]


def test_reference_contract_provenance_is_canonical_and_deeply_detached():
    source = {
        "source": "catalog.fixture",
        "nested": {"dimensions_mm": [38.0, 38.0, 1.6]},
    }
    contract = ReferenceEvidenceContract(
        component_id="cmp-reference",
        interface_id="ifc-reference",
        input_artifact_id="inp-reference",
        input_path="inputs/reference.step",
        provenance=source,
        probe_ids=("probe-0",),
    )
    source["nested"]["dimensions_mm"][0] = 999.0
    first = contract.to_dict()
    first["provenance"]["nested"]["dimensions_mm"][1] = 888.0
    exposed = contract.provenance
    exposed["nested"]["dimensions_mm"][2] = 777.0

    assert contract.to_dict()["provenance"] == {
        "nested": {"dimensions_mm": [38.0, 38.0, 1.6]},
        "source": "catalog.fixture",
    }


def _reference_fixture(tmp_path):
    from design_state import (
        Component,
        GeometryRef,
        InputArtifact,
        Interface,
        ReferenceDatum,
        ValidationResult,
    )

    contract = _camera_contract()
    source_bytes = b"camera-reference-step"
    source_sha256 = hashlib.sha256(source_bytes).hexdigest()
    posed_sha256 = hashlib.sha256(b"posed-camera-reference-step").hexdigest()
    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    (tmp_path / contract.input_path).write_bytes(source_bytes)

    component = Component(
        id=contract.component_id,
        name="camera reference",
        kind="reference",
        frame="frm-picam",
        source={"library": "lattice-std", "key": "rpi-hq-cam-v1"},
        geometry=GeometryRef(
            kind="step_ref",
            input_artifact=contract.input_artifact_id,
            sha256=source_sha256,
            source_datum=ReferenceDatum(),
            target_frame="frm-picam",
            target_interface=contract.interface_id,
            translation_mm=(0.0, 0.0, 0.0),
            rotation_quat_wxyz=(1.0, 0.0, 0.0, 0.0),
            units="mm",
            coordinate_convention="right-handed-z-up",
            approval="catalog_approved",
        ),
        interfaces=[contract.interface_id],
    )
    interface = Interface(
        id=contract.interface_id,
        component=component.id,
        kind="hole_pattern",
        frame=component.frame,
        stable_key="rpi-hq-cam-v1/mount-holes",
        spec={
            "pattern": "rect",
            "nx": 2,
            "ny": 2,
            "dx_mm": 30.0,
            "dy_mm": 30.0,
            "hole_dia_mm": 2.7,
            "body_thickness_mm": 1.6,
        },
    )
    input_artifact = InputArtifact(
        id=contract.input_artifact_id,
        kind="reference_step",
        path=contract.input_path,
        sha256=source_sha256,
        provenance=contract.to_dict()["provenance"],
    )
    probe_results = [
        {
            "id": probe_id,
            "matched": True,
            "expected_diameter_mm": 2.7,
            "actual": {
                "artifact_sha256": posed_sha256,
                "diameter_mm": 2.7,
                "through": True,
                "openness": {
                    "negative_axis_end": "open",
                    "positive_axis_end": "open",
                },
            },
        }
        for probe_id in contract.probe_ids
    ]
    measured_holes = [copy.deepcopy(item["actual"]) for item in probe_results]
    facts_artifact_id = "art-camera-reference-facts"
    step_artifact_id = "art-camera-reference-step"
    artifacts = [
        {
            "id": facts_artifact_id,
            "kind": "facts",
            "sha256": hashlib.sha256(b"facts").hexdigest(),
        },
        {
            "id": step_artifact_id,
            "kind": "step",
            "sha256": posed_sha256,
        },
    ]
    evidence = [
        {
            "kind": "artifact",
            "artifact": facts_artifact_id,
            "artifact_kind": "facts",
            "sha256": artifacts[0]["sha256"],
            "run": "run-camera",
            "producer": "controller",
            "generation": "ver-0001",
        },
        {
            "kind": "artifact",
            "artifact": step_artifact_id,
            "artifact_kind": "step",
            "sha256": posed_sha256,
            "run": "run-camera",
            "producer": "controller.reference",
            "generation": "ver-0001",
        },
    ]
    facts = [
        {
            "artifact": facts_artifact_id,
            "sha256": artifacts[0]["sha256"],
            "payload": {
                "kind": "reference_step_geometry",
                "artifact_id": input_artifact.id,
                "source_sha256": source_sha256,
                "target_frame_id": component.frame,
                "reference_scope": "mounting_interface_only",
                "solid_count": 1,
                "is_valid": True,
                "posed_export": {
                    "sha256": posed_sha256,
                    "source_sha256": source_sha256,
                    "target_frame_id": component.frame,
                    "reimport_verified": True,
                },
                "measured_geometry": {
                    "status": "ok",
                    "facts": {
                        "kind": "verified_step_measurements",
                        "source_sha256": posed_sha256,
                        "measurement_method_version": "occ-step-measurement/v2",
                        "hole_probe_results": probe_results,
                    },
                },
            },
        }
    ]
    results = [
        ValidationResult(
            id="vr-reference",
            check="chk-reference-geometry",
            severity="hard",
            target={"component": component.id},
            status="pass",
            measured={
                "input_sha256": source_sha256,
                "artifact_id": input_artifact.id,
                "source_sha256": source_sha256,
                "reference_scope": "mounting_interface_only",
            },
            run="run-camera",
            evidence=copy.deepcopy(evidence),
        ),
        ValidationResult(
            id="vr-hole-dia",
            check="chk-hole-dia",
            severity="hard",
            target={"interface": interface.id},
            status="pass",
            measured={
                "artifact_sha256": posed_sha256,
                "expected_count": 4,
                "measured_holes": measured_holes,
            },
            run="run-camera",
            evidence=copy.deepcopy(evidence),
        ),
        ValidationResult(
            id="vr-camera-interference-scope",
            check="chk-interference-not-evaluable",
            severity="soft",
            target={"component": component.id},
            status="warn",
            measured={
                "reference_scope": "mounting_interface_only",
            },
            run="run-camera",
            evidence=copy.deepcopy(evidence),
        ),
    ]
    return {
        "contract": contract,
        "entities": [component, interface, input_artifact],
        "results": results,
        "artifacts": artifacts,
        "facts": facts,
        "run_dir": tmp_path,
    }


def test_camera_reference_contract_accepts_exact_hash_bound_measurements(tmp_path):
    fixture = _reference_fixture(tmp_path)

    record = _reference_evidence_record(**fixture)

    assert record["component_id"] == "cmp-picam-hq"
    assert record["interface_id"] == "ifc-picam-holes"
    assert record["input_artifact_id"] == "inp-rpi-hq-camera-mount-v1"
    assert record["matched_probe_ids"] == [
        f"ifc-picam-holes-{index}" for index in range(4)
    ]
    assert record["measurement_method_version"] == "occ-step-measurement/v2"
    assert record["reference_scope"] == "mounting_interface_only"


def test_camera_reference_contract_rejects_unmatched_probe(tmp_path):
    fixture = _reference_fixture(tmp_path)
    fixture["facts"][0]["payload"]["measured_geometry"]["facts"][
        "hole_probe_results"
    ][0]["matched"] = False

    with pytest.raises(AssertionError, match="matched measured through-hole"):
        _reference_evidence_record(**fixture)


def test_camera_reference_contract_rejects_source_byte_tamper(tmp_path):
    fixture = _reference_fixture(tmp_path)
    (tmp_path / fixture["contract"].input_path).write_bytes(b"tampered-step")

    with pytest.raises(AssertionError, match="bytes do not match its SHA-256"):
        _reference_evidence_record(**fixture)


def test_camera_reference_contract_rejects_catalog_provenance_tamper(tmp_path):
    fixture = _reference_fixture(tmp_path)
    input_artifact = fixture["entities"][2]
    fixture["entities"][2] = input_artifact.model_copy(
        update={
            "provenance": {
                **input_artifact.provenance,
                "catalog_key": "forged-camera",
            }
        }
    )

    with pytest.raises(AssertionError, match="authenticated catalog binding"):
        _reference_evidence_record(**fixture)


def test_camera_reference_contract_rejects_nonpassing_hole_validation(tmp_path):
    fixture = _reference_fixture(tmp_path)
    fixture["results"][1] = fixture["results"][1].model_copy(
        update={"status": "not_evaluated"}
    )

    with pytest.raises(AssertionError, match="measured-hole.*interference boundaries"):
        _reference_evidence_record(**fixture)


def test_camera_reference_contract_rejects_full_component_interference_claim(
    tmp_path,
):
    from design_state import ValidationResult

    fixture = _reference_fixture(tmp_path)
    fixture["results"].append(
        ValidationResult(
            id="vr-forged-camera-interference",
            check="chk-interference",
            severity="hard",
            target={
                "component_a": "cmp-picam-hq",
                "component_b": "cmp-mount-plate",
            },
            status="pass",
            measured={"interference_volume_mm3": 0.0},
            run="run-camera",
        )
    )

    with pytest.raises(AssertionError, match="measured-hole.*interference boundaries"):
        _reference_evidence_record(**fixture)


def test_post_commit_live_validation_mutation_is_rejected():
    from design_state import DesignRun, ValidationResult

    persisted = ValidationResult(
        id="vr-persisted",
        check="chk-reference-geometry",
        severity="hard",
        target={"component": "cmp-picam-hq"},
        status="pass",
        run="run-camera",
    )
    run = DesignRun(
        id="run-camera",
        project="prj-camera",
        validation_results=[persisted.id],
    )
    mutated_live = persisted.model_copy(
        update={
            "status": "not_evaluated",
            "message": "mutated after generation publication",
        }
    )

    with pytest.raises(
        AssertionError,
        match="differs from the immutable final generation",
    ):
        _persisted_validation_results([run, persisted], run, [mutated_live])
