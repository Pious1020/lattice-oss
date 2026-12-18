"""Component-height north star through the real API/controller/CAD boundary.

The declared component height is canonical evidence, but the available lid
plane must come from the executed enclosure-base bounding box.  These tests
therefore cover a passing parent, an exact-parent unsafe edit, and an intake
with explicitly missing height evidence without replacing geometry with a
declared enclosure-height comparison.
"""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from io import BytesIO
from pathlib import Path

os.environ["LATTICE_API_SYNC"] = "1"

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from api import main  # noqa: E402
from api.jobs import JobStore  # noqa: E402
from design_state import (  # noqa: E402
    Artifact,
    Component,
    ComponentHeightEvidence,
    Interface,
    Requirement,
    StateStore,
    UserIteration,
    ValidationResult,
)


CHECK = "chk-component-height-envelope"
REQUIREMENT_ID = "req-component-height"
COMPONENT_ID = "cmp-pcb"
INTERFACE_ID = "ifc-pcb-height-envelope"
BASE_COMPONENT_ID = "cmp-enc-base"

COMPONENT_HEIGHT_MM = 6.0
MINIMUM_CLEARANCE_MM = 2.0
MOUNTING_DATUM_Z_MM = 2.0 + 5.0 + 1.6
EXECUTED_LID_PLANE_Z_MM = 20.0
ACTUAL_CLEARANCE_MM = (
    EXECUTED_LID_PLANE_Z_MM - MOUNTING_DATUM_Z_MM - COMPONENT_HEIGHT_MM
)

BRIEF = {
    "text": "Electronics enclosure with explicit PCB component-height evidence",
    "params": {
        "pcb_x_mm": 60.0,
        "pcb_y_mm": 40.0,
        "pcb_thickness_mm": 1.6,
        "pcb_hole_pitch_x_mm": 50.0,
        "pcb_hole_pitch_y_mm": 32.0,
        "floor_thickness_mm": 2.0,
        "wall_thickness_mm": 2.0,
        "enclosure_height_mm": EXECUTED_LID_PLANE_Z_MM,
        "inner_clearance_mm": 12.0,
        "standoff_height_mm": 5.0,
        "standoff_od_mm": 7.0,
        "lid_thickness_mm": 2.0,
        "corner_inset_mm": 12.0,
        "fillet_mm": 3.0,
        "component_height_mm": COMPONENT_HEIGHT_MM,
        "component_height_provenance": "user",
        "component_min_clearance_mm": MINIMUM_CLEARANCE_MM,
    },
}


@pytest.fixture
def api(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs" / "index.json")
    monkeypatch.setattr(main, "STORE", store)
    monkeypatch.setenv("LATTICE_API_SYNC", "1")
    with TestClient(main.app) as client:
        yield client


def _tree_digest(path: Path) -> str:
    digest = hashlib.sha256()
    for file in sorted(candidate for candidate in path.rglob("*") if candidate.is_file()):
        digest.update(file.relative_to(path).as_posix().encode())
        digest.update(file.read_bytes())
    return digest.hexdigest()


def _with_private_run_dir(run_id: str, public: dict) -> dict:
    record = main.STORE.get(run_id)
    assert record is not None
    return {**public, "run_dir": record["run_dir"]}


def _restore(run: dict) -> tuple[StateStore, list]:
    state = StateStore(Path(run["run_dir"]) / "state")
    return state, state.restore_generation(run["generation"])


def _one(entities: list, entity_type: type, entity_id: str):
    matches = [
        entity
        for entity in entities
        if isinstance(entity, entity_type) and entity.id == entity_id
    ]
    assert len(matches) == 1, (
        f"expected one {entity_type.__name__} {entity_id}, got {len(matches)}"
    )
    return matches[0]


def _height_result(entities: list, *, status: str) -> ValidationResult:
    matches = [
        entity
        for entity in entities
        if isinstance(entity, ValidationResult)
        and entity.check == CHECK
        and entity.status == status
        and entity.target.get("interface") == INTERFACE_ID
        and entity.target.get("component") == COMPONENT_ID
    ]
    assert len(matches) == 1, f"expected one {status} component-height result, got {matches}"
    return matches[0]


def _base_facts(run_id: str, run: dict, entities: list) -> dict:
    scripts = [
        entity
        for entity in entities
        if isinstance(entity, Artifact)
        and entity.run == f"run-{run_id}"
        and entity.kind == "script"
        and BASE_COMPONENT_ID in Path(entity.path).parts
        and not entity.stale
    ]
    assert len(scripts) == 1
    facts_path = (Path(run["run_dir"]) / scripts[0].path).with_name("facts.json")
    assert facts_path.is_file()
    return json.loads(facts_path.read_text(encoding="utf-8"))


def _assert_success_outputs(
    client: TestClient,
    run_id: str,
    run: dict,
    entities: list,
) -> dict[str, bytes]:
    listing = client.get(f"/runs/{run_id}/artifacts")
    assert listing.status_code == 200, listing.text
    assert listing.json()["generation"] == run["generation"]
    assert {"bom.csv", "report.md", "scene.json", "package.zip"} <= set(
        listing.json()["artifacts"]
    )

    responses = {
        "report.md": client.get(f"/runs/{run_id}/report"),
        "scene.json": client.get(f"/runs/{run_id}/scene"),
        "package.zip": client.get(f"/runs/{run_id}/package"),
    }
    for name, response in responses.items():
        assert response.status_code == 200, f"{name}: {response.text}"
        matches = [
            entity
            for entity in entities
            if isinstance(entity, Artifact)
            and entity.run == f"run-{run_id}"
            and Path(entity.path).name == name
            and not entity.stale
        ]
        assert len(matches) == 1
        owned_path = Path(run["run_dir"]) / matches[0].path
        assert response.content == owned_path.read_bytes()

    report = responses["report.md"].text
    assert CHECK in report
    assert f"leaves {ACTUAL_CLEARANCE_MM:g} mm" in report
    assert INTERFACE_ID in report

    package_bytes = responses["package.zip"].content
    assert zipfile.is_zipfile(BytesIO(package_bytes))

    return {name: response.content for name, response in responses.items()}


def _assert_height_exposed_in_scene_and_package(outputs: dict[str, bytes]) -> None:
    package_bytes = outputs["package.zip"]
    with zipfile.ZipFile(BytesIO(package_bytes)) as package:
        text_members = [
            name
            for name in package.namelist()
            if Path(name).suffix.lower() in {".json", ".md", ".txt"}
        ]
        packaged_text = "\n".join(
            package.read(name).decode("utf-8", errors="replace") for name in text_members
        )
    assert CHECK in packaged_text
    assert INTERFACE_ID in packaged_text

    scene = json.loads(outputs["scene.json"])
    serialized_scene = json.dumps(scene, sort_keys=True)
    assert CHECK in serialized_scene
    assert "actual_clearance_mm" in serialized_scene
    assert INTERFACE_ID in serialized_scene


def _assert_checks_linkage(
    client: TestClient,
    run_id: str,
    run: dict,
    *,
    status: str,
) -> dict:
    response = client.get(f"/runs/{run_id}/checks")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["generation"] == run["generation"]
    requirement = next(
        item for item in body["requirements"] if item["id"] == REQUIREMENT_ID
    )
    assert requirement["status"] == status
    assert requirement["verified_by"] == [CHECK]
    assert requirement["applies_to"] == [INTERFACE_ID]
    evidence = [
        item
        for item in requirement["evidence"]
        if item["check"] == CHECK
        and item["target"].get("interface") == INTERFACE_ID
    ]
    assert len(evidence) == 1
    assert evidence[0]["status"] == status
    assert evidence[0]["severity"] == "hard"
    assert evidence[0]["measured"]["kind"] == "component_height_clearance"
    return evidence[0]


def test_component_height_parent_and_exact_parent_unsafe_child(api):
    create = api.post("/runs", json={"brief": BRIEF})
    assert create.status_code == 202, create.text
    parent_id = create.json()["run_id"]
    parent = _with_private_run_dir(
        parent_id, api.get(f"/runs/{parent_id}").json()
    )
    assert parent["status"] == "finished", parent.get("error")
    assert parent["passed"] is True
    assert parent["generation"]

    parent_state, parent_entities = _restore(parent)
    requirement = _one(parent_entities, Requirement, REQUIREMENT_ID)
    component = _one(parent_entities, Component, COMPONENT_ID)
    interface = _one(parent_entities, Interface, INTERFACE_ID)

    assert requirement.source == "user"
    assert requirement.status == "active"
    assert requirement.verified_by == [CHECK]
    assert requirement.applies_to == [INTERFACE_ID]
    assert requirement.params["minimum_clearance_mm"] == pytest.approx(
        MINIMUM_CLEARANCE_MM
    )
    assert requirement.params["evidence_component"] == COMPONENT_ID
    assert requirement.params["provenance"]["kind"] == "brief_parameters"

    evidence = component.height_evidence
    assert isinstance(evidence, ComponentHeightEvidence)
    assert evidence.height_mm == pytest.approx(COMPONENT_HEIGHT_MM)
    assert evidence.provenance == "user"
    assert evidence.datum == "pcb_top"
    assert evidence.source == {
        "kind": "brief_parameter",
        "brief": f"brf-{parent_id}",
        "parameter": "component_height_mm",
        "provenance_parameter": "component_height_provenance",
    }

    assert interface.component == COMPONENT_ID
    assert interface.kind == "clearance_envelope"
    assert interface.stable_key.endswith("/height-envelope")
    assert interface.spec["requirement"] == REQUIREMENT_ID
    assert interface.spec["evidence_component"] == COMPONENT_ID
    assert interface.spec["height_evidence_field"] == "height_evidence"
    assert interface.spec["height_datum"] == "pcb_top"
    assert interface.spec["mounting_datum_z_mm"] == pytest.approx(
        MOUNTING_DATUM_Z_MM
    )
    assert interface.spec["minimum_clearance_mm"] == pytest.approx(
        MINIMUM_CLEARANCE_MM
    )
    assert interface.spec["lid_reference"]["component"] == BASE_COMPONENT_ID
    assert interface.spec["lid_reference"]["interface"] == "ifc-base-rim"
    assert interface.spec["source"]["kind"] == "brief_parameters"

    validation = _height_result(parent_entities, status="pass")
    assert validation.severity == "hard"
    assert validation.run == f"run-{parent_id}"
    assert validation.target["lid_reference_component"] == BASE_COMPONENT_ID
    assert validation.target["height_evidence_component"] == COMPONENT_ID
    measured = validation.measured
    assert measured["kind"] == "component_height_clearance"
    assert measured["producer"] == "validator.chk_component_height_envelope"
    assert measured["basis"] == "executed_lid_bbox_and_component_height_evidence"
    assert measured["component_height_mm"] == pytest.approx(COMPONENT_HEIGHT_MM)
    assert measured["height_provenance"] == "user"
    assert measured["height_source"] == evidence.source
    assert measured["height_datum"] == "pcb_top"
    assert measured["mounting_datum_z_mm"] == pytest.approx(MOUNTING_DATUM_Z_MM)
    assert measured["component_top_z_mm"] == pytest.approx(
        MOUNTING_DATUM_Z_MM + COMPONENT_HEIGHT_MM
    )
    assert measured["measured_lid_plane_z_mm"] == pytest.approx(
        EXECUTED_LID_PLANE_Z_MM
    )
    assert measured["actual_clearance_mm"] == pytest.approx(ACTUAL_CLEARANCE_MM)
    assert measured["required_clearance_mm"] == pytest.approx(MINIMUM_CLEARANCE_MM)
    assert measured["tolerance_mm"] == pytest.approx(0.0)

    # Tie the claimed lid plane directly to the real CadQuery runner's base
    # facts rather than trusting either the brief or interface declaration.
    base_facts = _base_facts(parent_id, parent, parent_entities)
    assert base_facts["bbox_mm"]["max"][2] == pytest.approx(
        measured["measured_lid_plane_z_mm"]
    )

    parent_check = _assert_checks_linkage(
        api, parent_id, parent, status="pass"
    )
    assert parent_check["id"] == validation.id
    assert parent_check["measured"]["actual_clearance_mm"] == pytest.approx(
        ACTUAL_CLEARANCE_MM
    )
    parent_outputs = _assert_success_outputs(
        api, parent_id, parent, parent_entities
    )
    parent_generation_dir = parent_state.root / "generations" / parent["generation"]
    parent_before = _tree_digest(parent_generation_dir)

    # Edit the canonical nested height evidence on the exact immutable parent.
    # A height of 12 mm rises above the executed lid plane from this mounting
    # datum, so it must produce a hard, actionable child-owned failure.
    unsafe_height_mm = 12.0
    iterate = api.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {
                    "entity": COMPONENT_ID,
                    "field": "height_evidence.height_mm",
                    "new": unsafe_height_mm,
                }
            ],
        },
    )
    assert iterate.status_code == 202, iterate.text
    child_id = iterate.json()["run_id"]
    child = _with_private_run_dir(child_id, api.get(f"/runs/{child_id}").json())
    assert child["status"] == "finished", child.get("error")
    assert child["passed"] is False
    assert child["parent"] == parent_id
    assert child["parent_generation"] == parent["generation"]
    assert child["generation"]
    assert Path(child["run_dir"]).resolve() != Path(parent["run_dir"]).resolve()
    assert any(failure["check"] == CHECK for failure in child["failures"])

    _child_state, child_entities = _restore(child)
    child_component = _one(child_entities, Component, COMPONENT_ID)
    assert child_component.height_evidence.height_mm == pytest.approx(unsafe_height_mm)
    child_iterations = [
        entity for entity in child_entities if isinstance(entity, UserIteration)
    ]
    assert len(child_iterations) == 1
    assert child_iterations[0].parent_run == parent_id
    assert child_iterations[0].parent_generation == parent["generation"]
    assert child_iterations[0].resulting_version == child["generation"]

    failure = _height_result(child_entities, status="fail")
    assert failure.severity == "hard"
    assert failure.run == f"run-{child_id}"
    assert failure.measured["component_height_mm"] == pytest.approx(unsafe_height_mm)
    assert failure.measured["measured_lid_plane_z_mm"] == pytest.approx(
        EXECUTED_LID_PLANE_Z_MM
    )
    assert failure.measured["actual_clearance_mm"] < MINIMUM_CLEARANCE_MM
    assert "below the required" in failure.message
    assert "Increase the enclosure height" in failure.message
    assert failure.suggested_fix
    assert "shorter component" in failure.suggested_fix

    child_check = _assert_checks_linkage(api, child_id, child, status="fail")
    assert child_check["id"] == failure.id
    assert child_check["message"] == failure.message

    child_artifacts = api.get(f"/runs/{child_id}/artifacts")
    assert child_artifacts.status_code == 200, child_artifacts.text
    assert child_artifacts.json()["generation"] == child["generation"]
    assert "report.md" in child_artifacts.json()["artifacts"]
    assert "scene.json" not in child_artifacts.json()["artifacts"]
    assert "package.zip" not in child_artifacts.json()["artifacts"]
    child_report = api.get(f"/runs/{child_id}/report")
    assert child_report.status_code == 200, child_report.text
    assert CHECK in child_report.text
    assert "below the required" in child_report.text
    assert api.get(f"/runs/{child_id}/scene").status_code == 404
    assert api.get(f"/runs/{child_id}/package").status_code == 404

    current_child_artifacts = [
        entity
        for entity in child_entities
        if isinstance(entity, Artifact) and not entity.stale
    ]
    assert current_child_artifacts
    assert all(entity.run == f"run-{child_id}" for entity in current_child_artifacts)

    # Failed iteration never mutates the exact parent generation or retargets
    # parent output routes to the child's state.
    assert _tree_digest(parent_generation_dir) == parent_before
    restored_parent = _one(
        parent_state.restore_generation(parent["generation"]), Component, COMPONENT_ID
    )
    assert restored_parent.height_evidence.height_mm == pytest.approx(
        COMPONENT_HEIGHT_MM
    )
    assert _assert_success_outputs(
        api, parent_id, parent, parent_entities
    ) == parent_outputs
    _assert_height_exposed_in_scene_and_package(parent_outputs)


def test_component_height_missing_evidence_fails_through_api_checks(api):
    missing_brief = {
        "text": "Enclosure requesting component clearance without component height",
        "params": {
            **BRIEF["params"],
            "component_height_mm": None,
        },
    }
    missing_brief["params"].pop("component_height_provenance")

    create = api.post("/runs", json={"brief": missing_brief})
    assert create.status_code == 202, create.text
    run_id = create.json()["run_id"]
    run = _with_private_run_dir(run_id, api.get(f"/runs/{run_id}").json())
    assert run["status"] == "finished", run.get("error")
    assert run["passed"] is False
    assert run["generation"]
    assert any(failure["check"] == CHECK for failure in run["failures"])

    _state, entities = _restore(run)
    component = _one(entities, Component, COMPONENT_ID)
    interface = _one(entities, Interface, INTERFACE_ID)
    evidence = component.height_evidence
    assert isinstance(evidence, ComponentHeightEvidence)
    assert evidence.height_mm is None
    assert evidence.provenance == "missing"
    assert evidence.source == {
        "kind": "missing_brief_parameter",
        "brief": f"brf-{run_id}",
        "parameter": "component_height_mm",
    }
    assert evidence.datum == "pcb_top"
    assert interface.spec["evidence_component"] == COMPONENT_ID
    assert interface.spec["minimum_clearance_mm"] == pytest.approx(
        MINIMUM_CLEARANCE_MM
    )

    failure = _height_result(entities, status="fail")
    assert failure.severity == "hard"
    assert failure.run == f"run-{run_id}"
    assert failure.measured["kind"] == "component_height_clearance"
    assert failure.measured["producer"] == "validator.chk_component_height_envelope"
    assert failure.measured["basis"] == "executed_lid_bbox_and_component_height_evidence"
    assert "invalid height_mm evidence" in failure.message
    assert "finite height greater than zero" in failure.message
    assert failure.suggested_fix

    projected = _assert_checks_linkage(api, run_id, run, status="fail")
    assert projected["id"] == failure.id
    assert projected["message"] == failure.message

    listing = api.get(f"/runs/{run_id}/artifacts")
    assert listing.status_code == 200, listing.text
    assert listing.json()["generation"] == run["generation"]
    assert "report.md" in listing.json()["artifacts"]
    assert "scene.json" not in listing.json()["artifacts"]
    assert "package.zip" not in listing.json()["artifacts"]
    report = api.get(f"/runs/{run_id}/report")
    assert report.status_code == 200, report.text
    assert CHECK in report.text
    assert "invalid height_mm evidence" in report.text
    assert api.get(f"/runs/{run_id}/scene").status_code == 404
    assert api.get(f"/runs/{run_id}/package").status_code == 404
