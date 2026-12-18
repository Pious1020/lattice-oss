"""USB-C enclosure north-star: canonical intent -> measured geometry -> iteration.

This deliberately crosses the real API/controller/CAD boundary.  The required
USB-C plug envelope is independent of the editable cutout geometry so an
undersized opening cannot validate itself merely by shrinking its own probe.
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
    DirtyNode,
    Interface,
    PartSpec,
    Requirement,
    StateStore,
    UserIteration,
    ValidationResult,
)


USB_C_INTERFACE_ID = "ifc-base-usb-c-port"
USB_C_REQUIREMENT_ID = "req-usb-c-access"
USB_C_NOMINAL_WIDTH_MM = 9.6
USB_C_NOMINAL_HEIGHT_MM = 3.8
USB_C_CLEARANCE_MM = 0.5
USB_C_REQUIRED_WIDTH_MM = USB_C_NOMINAL_WIDTH_MM + 2 * USB_C_CLEARANCE_MM
USB_C_REQUIRED_HEIGHT_MM = USB_C_NOMINAL_HEIGHT_MM + 2 * USB_C_CLEARANCE_MM

BRIEF = {
    "text": "Electronics enclosure with an accessible USB-C connector on the right wall",
    "params": {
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
        # Connector identity, location, and safety clearance are canonical
        # brief facts.  Nominal USB-C dimensions come from the supported
        # connector contract rather than an arbitrary user width override.
        "connector_type": "usb_c",
        "connector_wall": "+x",
        "connector_center_u_mm": 0.0,
        "connector_center_z_mm": 8.0,
        "connector_clearance_mm": USB_C_CLEARANCE_MM,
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


def _base_attempt(run_id: str, run: dict, entities: list) -> tuple[dict, str, dict]:
    scripts = [
        entity
        for entity in entities
        if isinstance(entity, Artifact)
        and entity.run == f"run-{run_id}"
        and entity.kind == "script"
        and "cmp-enc-base" in Path(entity.path).parts
        and not entity.stale
    ]
    assert len(scripts) == 1
    script_path = Path(run["run_dir"]) / scripts[0].path
    ir_path = script_path.with_name("part_ir.json")
    facts_path = script_path.with_name("facts.json")
    assert script_path.is_file() and ir_path.is_file() and facts_path.is_file()
    return (
        json.loads(ir_path.read_text(encoding="utf-8")),
        script_path.read_text(encoding="utf-8"),
        json.loads(facts_path.read_text(encoding="utf-8")),
    )


def _cutout_probe(facts: dict) -> dict:
    probes = [
        probe
        for probe in facts.get("hole_probes", [])
        if probe.get("kind") == "cutout_open"
    ]
    assert len(probes) == 1
    return probes[0]


def _assert_current_outputs(
    client: TestClient,
    run_id: str,
    run: dict,
    entities: list,
) -> dict[str, bytes]:
    listing = client.get(f"/runs/{run_id}/artifacts")
    assert listing.status_code == 200, listing.text
    assert listing.json()["generation"] == run["generation"]
    assert {"bom.csv", "scene.json", "package.zip"} <= set(listing.json()["artifacts"])

    responses = {
        "bom.csv": client.get(f"/runs/{run_id}/artifacts/bom.csv"),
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

    assert responses["scene.json"].json()["nodes"]
    assert responses["bom.csv"].content
    assert zipfile.is_zipfile(BytesIO(responses["package.zip"].content))
    return {name: response.content for name, response in responses.items()}


def _assert_usb_c_geometry_evidence(
    run_id: str,
    run: dict,
    entities: list,
    *,
    expected_width_mm: float,
) -> None:
    ir, script, facts = _base_attempt(run_id, run, entities)
    cutouts = [feature for feature in ir["features"] if feature["kind"] == "cutout"]
    assert len(cutouts) == 1
    cutout = cutouts[0]
    assert cutout["provenance"]["interface"] == USB_C_INTERFACE_ID
    assert cutout["wall"] == "+x"
    assert cutout["center_u_mm"] == pytest.approx(0.0)
    assert cutout["center_z_mm"] == pytest.approx(8.0)
    assert cutout["width_mm"] == pytest.approx(expected_width_mm)
    assert cutout["height_mm"] == pytest.approx(USB_C_REQUIRED_HEIGHT_MM)

    # The generated CadQuery cuts a real wall box; executed evidence below is
    # what proves it worked rather than this source-text assertion alone.
    assert "part = part.cut(" in script
    assert f".box(6, {expected_width_mm:g}, {USB_C_REQUIRED_HEIGHT_MM:g})" in script

    probe = _cutout_probe(facts)
    assert probe["wall"] == "+x"
    assert probe["required_width_mm"] == pytest.approx(USB_C_REQUIRED_WIDTH_MM)
    assert probe["required_height_mm"] == pytest.approx(USB_C_REQUIRED_HEIGHT_MM)
    assert probe["probe_volume_mm3"] > 0
    assert probe["intersection_mm3"] == pytest.approx(0.0, abs=1e-6)
    assert probe["clear"] is True

    validations = [
        entity
        for entity in entities
        if isinstance(entity, ValidationResult)
        and entity.check == "chk-postconditions"
        and entity.target.get("interface") == USB_C_INTERFACE_ID
        and entity.measured.get("kind") == "cutout_open"
    ]
    assert len(validations) == 1
    validation = validations[0]
    assert validation.severity == "hard"
    assert validation.status == "pass"
    assert validation.measured["probe_results"][0]["probe_volume_mm3"] > 0
    assert validation.measured["probe_results"][0]["clear"] is True


def test_usb_c_enclosure_parent_child_and_undersized_geometry(api):
    create = api.post("/runs", json={"brief": BRIEF})
    assert create.status_code == 202, create.text
    parent_id = create.json()["run_id"]
    parent = _with_private_run_dir(
        parent_id, api.get(f"/runs/{parent_id}").json()
    )
    assert parent["status"] == "finished"
    assert parent["passed"] is True
    assert parent["generation"]

    parent_state, parent_entities = _restore(parent)
    requirement = _one(parent_entities, Requirement, USB_C_REQUIREMENT_ID)
    interface = _one(parent_entities, Interface, USB_C_INTERFACE_ID)
    base_spec = _one(parent_entities, PartSpec, "spec-enc-base")

    assert requirement.source == "user"
    assert requirement.status == "active"
    assert requirement.applies_to == [USB_C_INTERFACE_ID]
    assert "chk-postconditions" in requirement.verified_by
    assert interface.component == "cmp-enc-base"
    assert interface.kind == "connector_keepout"
    assert interface.stable_key == "spec-enc-base/usb-c-port"
    assert interface.spec["connector"]["standard"] == "USB-C"
    assert interface.spec["connector"]["library_key"] == "usb_c"
    assert interface.spec["plug_envelope"]["width_mm"] == pytest.approx(
        USB_C_NOMINAL_WIDTH_MM
    )
    assert interface.spec["plug_envelope"]["height_mm"] == pytest.approx(
        USB_C_NOMINAL_HEIGHT_MM
    )
    assert interface.spec["required_opening"]["width_mm"] == pytest.approx(
        USB_C_REQUIRED_WIDTH_MM
    )
    assert interface.spec["required_opening"]["height_mm"] == pytest.approx(
        USB_C_REQUIRED_HEIGHT_MM
    )
    assert interface.spec["required_opening"]["clearance_per_side_mm"] == pytest.approx(
        USB_C_CLEARANCE_MM
    )
    assert interface.spec["cutout"]["wall"] == "+x"
    assert interface.spec["cutout"]["center_u_mm"] == pytest.approx(0.0)
    assert interface.spec["cutout"]["center_z_mm"] == pytest.approx(8.0)
    assert interface.spec["cutout"]["width_mm"] == pytest.approx(USB_C_REQUIRED_WIDTH_MM)
    assert interface.spec["cutout"]["height_mm"] == pytest.approx(USB_C_REQUIRED_HEIGHT_MM)
    assert USB_C_INTERFACE_ID in base_spec.must_satisfy_interfaces

    _assert_usb_c_geometry_evidence(
        parent_id,
        parent,
        parent_entities,
        expected_width_mm=USB_C_REQUIRED_WIDTH_MM,
    )
    parent_outputs = _assert_current_outputs(api, parent_id, parent, parent_entities)
    parent_generation_dir = parent_state.root / "generations" / parent["generation"]
    parent_before = _tree_digest(parent_generation_dir)

    # A structured edit selects the exact immutable parent generation and
    # enlarges only the actual cutout; the independent required envelope stays
    # fixed and the real downstream pipeline regenerates child-owned outputs.
    enlarged_width = USB_C_REQUIRED_WIDTH_MM + 1.0
    iterate = api.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {
                    "entity": USB_C_INTERFACE_ID,
                    "field": "spec.cutout.width_mm",
                    "new": enlarged_width,
                }
            ],
        },
    )
    assert iterate.status_code == 202, iterate.text
    child_id = iterate.json()["run_id"]
    child = _with_private_run_dir(child_id, api.get(f"/runs/{child_id}").json())
    assert child["status"] == "finished", child.get("error")
    assert child["passed"] is True
    assert child["parent"] == parent_id
    assert child["parent_generation"] == parent["generation"]
    assert child["generation"] and child["generation"] != parent["generation"]
    assert child["classification"] == "interface_affecting"
    assert USB_C_INTERFACE_ID in child["dirty"]
    assert "spec-enc-base" in child["reran_parts"]
    assert set(child["invalidated_artifacts"]) == {
        "cad",
        "validation",
        "bom",
        "scene",
        "package",
    }

    _child_state, child_entities = _restore(child)
    child_interface = _one(child_entities, Interface, USB_C_INTERFACE_ID)
    assert child_interface.spec["cutout"]["width_mm"] == pytest.approx(enlarged_width)
    assert child_interface.spec["required_opening"]["width_mm"] == pytest.approx(
        USB_C_REQUIRED_WIDTH_MM
    )
    iterations = [entity for entity in child_entities if isinstance(entity, UserIteration)]
    assert len(iterations) == 1
    assert iterations[0].parent_run == parent_id
    assert iterations[0].parent_generation == parent["generation"]
    assert iterations[0].resulting_version == child["generation"]
    dirty = [entity for entity in child_entities if isinstance(entity, DirtyNode)]
    assert dirty
    assert all(entity.status == "resolved" for entity in dirty)
    assert {"cad", "validation", "bom", "scene", "package"} <= {
        invalidated for entity in dirty for invalidated in entity.invalidates
    }

    _assert_usb_c_geometry_evidence(
        child_id,
        child,
        child_entities,
        expected_width_mm=enlarged_width,
    )
    child_outputs = _assert_current_outputs(api, child_id, child, child_entities)
    assert child_outputs["package.zip"] != parent_outputs["package.zip"]
    assert Path(child["run_dir"]).resolve() != Path(parent["run_dir"]).resolve()

    # The selected parent generation remains byte-for-byte immutable and its
    # result routes continue to resolve parent-owned artifacts.
    assert _tree_digest(parent_generation_dir) == parent_before
    restored_parent_interface = _one(
        parent_state.restore_generation(parent["generation"]),
        Interface,
        USB_C_INTERFACE_ID,
    )
    assert restored_parent_interface.spec["cutout"]["width_mm"] == pytest.approx(
        USB_C_REQUIRED_WIDTH_MM
    )
    assert _assert_current_outputs(api, parent_id, parent, parent_entities) == parent_outputs

    # An actual opening narrower than the immutable required USB-C envelope
    # must hard-fail against a positive-volume geometry window.  This proves
    # validation is not comparing the cutout declaration with itself.
    undersized_width = USB_C_NOMINAL_WIDTH_MM - 0.6
    undersized = api.post(
        f"/runs/{parent_id}/iterate",
        json={
            "parent_generation": parent["generation"],
            "edits": [
                {
                    "entity": USB_C_INTERFACE_ID,
                    "field": "spec.cutout.width_mm",
                    "new": undersized_width,
                }
            ],
        },
    )
    assert undersized.status_code == 202, undersized.text
    bad_id = undersized.json()["run_id"]
    bad = _with_private_run_dir(bad_id, api.get(f"/runs/{bad_id}").json())
    assert bad["status"] == "finished"
    assert bad["passed"] is False
    assert any(failure["check"] == "chk-postconditions" for failure in bad["failures"])

    bad_state = StateStore(Path(bad["run_dir"]) / "state")
    hard_failures = [
        entity
        for entity in bad_state.by_type("validation_result")
        if isinstance(entity, ValidationResult)
        and entity.check == "chk-postconditions"
        and entity.severity == "hard"
        and entity.status == "fail"
        and entity.target.get("interface") == USB_C_INTERFACE_ID
        and entity.measured.get("kind") == "cutout_open"
    ]
    assert hard_failures
    failure = hard_failures[-1]
    probe = failure.measured["probe_results"][0]
    assert probe["required_width_mm"] == pytest.approx(USB_C_REQUIRED_WIDTH_MM)
    assert probe["required_height_mm"] == pytest.approx(USB_C_REQUIRED_HEIGHT_MM)
    assert probe["probe_volume_mm3"] > 0
    assert probe["intersection_mm3"] > 0
    assert probe["clear"] is False
    assert failure.suggested_fix
    assert (
        "increase" in failure.suggested_fix.lower()
        or "realign" in failure.suggested_fix.lower()
    )

    # A failed sibling cannot mutate or retarget either the exact parent or the
    # successful child outputs.
    assert _tree_digest(parent_generation_dir) == parent_before
    assert _assert_current_outputs(api, parent_id, parent, parent_entities) == parent_outputs
    assert _assert_current_outputs(api, child_id, child, child_entities) == child_outputs


def test_usb_c_unsafe_wall_edits_fail_closed_without_mutating_parent(api):
    """Exact-parent edits outside the wall/floor/rim can never pass in empty space."""
    create = api.post("/runs", json={"brief": BRIEF})
    assert create.status_code == 202, create.text
    parent_id = create.json()["run_id"]
    parent = _with_private_run_dir(
        parent_id, api.get(f"/runs/{parent_id}").json()
    )
    assert parent["status"] == "finished" and parent["passed"] is True

    parent_state, parent_entities = _restore(parent)
    parent_generation_dir = parent_state.root / "generations" / parent["generation"]
    parent_before = _tree_digest(parent_generation_dir)
    parent_interface = _one(parent_entities, Interface, USB_C_INTERFACE_ID)
    parent_width = parent_interface.spec["cutout"]["width_mm"]
    wall_ref = parent_interface.spec["wall_ref"]
    unsafe_width = (
        wall_ref["size_y_mm"] - 2 * wall_ref["wall_mm"] + 0.1
    )

    unsafe_edits = [
        ("spec.cutout.center_u_mm", 40.0, "wall bound"),
        ("spec.cutout.center_z_mm", 1.0, "enclosure floor"),
        ("spec.cutout.center_z_mm", 20.0, "top rim"),
        ("spec.cutout.width_mm", unsafe_width, "minimum material margin"),
    ]
    for field, value, message_fragment in unsafe_edits:
        response = api.post(
            f"/runs/{parent_id}/iterate",
            json={
                "parent_generation": parent["generation"],
                "edits": [
                    {
                        "entity": USB_C_INTERFACE_ID,
                        "field": field,
                        "new": value,
                    }
                ],
            },
        )
        assert response.status_code == 202, response.text
        child_id = response.json()["run_id"]
        child = _with_private_run_dir(
            child_id, api.get(f"/runs/{child_id}").json()
        )
        assert child["status"] == "finished", child.get("error")
        assert child["passed"] is False, {
            "field": field,
            "new": value,
            "failures": child.get("failures"),
        }

        child_state = StateStore(Path(child["run_dir"]) / "state")
        failures = [
            entity
            for entity in child_state.by_type("validation_result")
            if isinstance(entity, ValidationResult)
            and entity.check == "chk-postconditions"
            and entity.status == "fail"
            and entity.target.get("interface") == USB_C_INTERFACE_ID
            and entity.measured.get("kind") == "cutout_open"
        ]
        assert failures
        probe = failures[-1].measured["probe_results"][0]
        assert probe["clear"] is False
        assert probe["within_wall_bounds"] is False
        assert probe["error_code"] == "cutout_out_of_wall_bounds"
        assert message_fragment in probe["error"]

    assert _tree_digest(parent_generation_dir) == parent_before
    restored_parent = _one(
        parent_state.restore_generation(parent["generation"]),
        Interface,
        USB_C_INTERFACE_ID,
    )
    assert restored_parent.spec["cutout"]["width_mm"] == pytest.approx(parent_width)
