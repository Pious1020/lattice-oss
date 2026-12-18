"""Fail-closed canonical contract for approved reference STEP geometry.

Reference geometry is bound to the existing input-artifact entity and target
frame.  The STEP path and any declared bounding box are deliberately not
engineering proof: downstream code must resolve and hash the registered input
bytes, then measure the imported solid under the explicit named datum and pose.
"""

from __future__ import annotations

import pytest
from design_state import Component, GeometryRef, ReferenceDatum, parse_entity
from pydantic import ValidationError


STEP_SHA256 = "4e3da1c219782c92044c6fb4b1608e0e5e98cdb8170fe4f75b84561b5c1e2aa8"


def approved_step_ref(**updates: object) -> GeometryRef:
    values: dict[str, object] = {
        "kind": "step_ref",
        "input_artifact": "inp-pcb-reference-step",
        "sha256": STEP_SHA256,
        "source_datum": {"id": "dat-step-origin", "kind": "step_origin"},
        "target_frame": "frm-pcb-assembly-datum",
        "target_interface": "ifc-pcb-mount-datum",
        "translation_mm": (0.0, 0.0, 0.0),
        "rotation_quat_wxyz": (1.0, 0.0, 0.0, 0.0),
        "units": "mm",
        "coordinate_convention": "right-handed-z-up",
        "approval": "user_approved",
    }
    values.update(updates)
    return GeometryRef.model_validate(values)


BINDING_FIELDS = [
    "input_artifact",
    "sha256",
    "source_datum",
    "target_frame",
    "target_interface",
    "translation_mm",
    "rotation_quat_wxyz",
    "units",
    "coordinate_convention",
    "approval",
]


def test_step_reference_requires_an_approved_hash_bound_input_and_pose():
    geometry = approved_step_ref()

    assert geometry.kind == "step_ref"
    assert geometry.input_artifact == "inp-pcb-reference-step"
    assert geometry.sha256 == STEP_SHA256
    assert geometry.source_datum == ReferenceDatum()
    assert geometry.target_frame == "frm-pcb-assembly-datum"
    assert geometry.target_interface == "ifc-pcb-mount-datum"
    assert geometry.translation_mm == (0.0, 0.0, 0.0)
    assert geometry.rotation_quat_wxyz == (1.0, 0.0, 0.0, 0.0)
    assert geometry.units == "mm"
    assert geometry.coordinate_convention == "right-handed-z-up"
    assert geometry.approval == "user_approved"
    assert geometry.path is None
    assert geometry.bbox_mm is None


def test_step_reference_accepts_a_catalog_approved_fixture():
    geometry = approved_step_ref(approval="catalog_approved")

    assert geometry.approval == "catalog_approved"


@pytest.mark.parametrize("field", BINDING_FIELDS)
def test_step_reference_rejects_each_missing_binding_field(field: str):
    values = {
        "kind": "step_ref",
        "input_artifact": "inp-pcb-reference-step",
        "sha256": STEP_SHA256,
        "source_datum": {"id": "dat-step-origin", "kind": "step_origin"},
        "target_frame": "frm-pcb-assembly-datum",
        "target_interface": "ifc-pcb-mount-datum",
        "translation_mm": (0.0, 0.0, 0.0),
        "rotation_quat_wxyz": (1.0, 0.0, 0.0, 0.0),
        "units": "mm",
        "coordinate_convention": "right-handed-z-up",
        "approval": "user_approved",
    }
    del values[field]

    with pytest.raises(ValidationError):
        GeometryRef.model_validate(values)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("input_artifact", "art-pcb-reference-step"),
        ("input_artifact", "inp_PCB"),
        ("target_frame", ""),
        ("target_frame", "world"),
        ("target_frame", "xf-pcb-assembly-datum"),
        ("target_interface", ""),
        ("target_interface", "frm-pcb-assembly-datum"),
        ("source_datum", "pcb-top-center"),
        ("source_datum", {"id": "dat-invented", "kind": "step_origin"}),
        ("source_datum", {"id": "dat-step-origin", "kind": "named_plane"}),
    ],
)
def test_step_reference_rejects_invalid_dependency_ids(field: str, value: str):
    with pytest.raises(ValidationError):
        approved_step_ref(**{field: value})


@pytest.mark.parametrize(
    "sha256",
    [
        "a" * 63,
        "a" * 65,
        "g" * 64,
        STEP_SHA256.upper(),
    ],
)
def test_step_reference_requires_a_full_lowercase_sha256(sha256: str):
    with pytest.raises(ValidationError):
        approved_step_ref(sha256=sha256)


@pytest.mark.parametrize("approval", [None, "agent_assumed", "derived", "approved"])
def test_step_reference_rejects_unapproved_provenance(
    approval: str | None,
):
    with pytest.raises(ValidationError):
        approved_step_ref(approval=approval)


@pytest.mark.parametrize("translation", [(0.1, 0.0, 0.0), (0.0, -5.0, 0.0), (0.0, 0.0, 2.0)])
def test_step_reference_accepts_finite_nonidentity_translation(translation):
    assert approved_step_ref(translation_mm=translation).translation_mm == translation


@pytest.mark.parametrize(
    "translation",
    [(float("inf"), 0.0, 0.0), (float("nan"), 0.0, 0.0), (1_000_001.0, 0.0, 0.0)],
)
def test_step_reference_rejects_nonfinite_or_unbounded_translation(translation):
    with pytest.raises(ValidationError):
        approved_step_ref(translation_mm=translation)


@pytest.mark.parametrize(
    "translation",
    [("0", 0.0, 0.0), (True, 0.0, 0.0), (0.0, 0.0)],
)
def test_step_reference_rejects_coerced_or_malformed_translation(translation):
    with pytest.raises(ValidationError):
        approved_step_ref(translation_mm=translation)


@pytest.mark.parametrize(
    "quaternion",
    [(2.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 0.0), (0.7, 0.7, 0.7, 0.7)],
)
def test_step_reference_requires_a_unit_quaternion(quaternion):
    with pytest.raises(ValidationError):
        approved_step_ref(rotation_quat_wxyz=quaternion)


@pytest.mark.parametrize(
    "quaternion",
    [("1", 0.0, 0.0, 0.0), (True, 0.0, 0.0, 0.0), (1.0, 0.0, 0.0)],
)
def test_step_reference_rejects_coerced_or_malformed_quaternion(quaternion):
    with pytest.raises(ValidationError):
        approved_step_ref(rotation_quat_wxyz=quaternion)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("units", "in"),
        ("units", "cm"),
        ("coordinate_convention", "left-handed-z-up"),
        ("coordinate_convention", "y-up"),
    ],
)
def test_step_reference_pins_units_and_convention(field: str, value: str):
    with pytest.raises(ValidationError):
        approved_step_ref(**{field: value})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("path", "../../unregistered/customer-board.step"),
        ("path", "inputs/customer-board.step"),
        ("bbox_mm", (100.0, 80.0, 1.6)),
    ],
)
def test_step_reference_forbids_path_and_declared_bbox_as_proof(
    field: str,
    value: object,
):
    with pytest.raises(ValidationError):
        approved_step_ref(**{field: value})


@pytest.mark.parametrize("kind", ["none", "generated"])
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("input_artifact", "inp-pcb-reference-step"),
        ("sha256", STEP_SHA256),
        ("source_datum", {"id": "dat-step-origin", "kind": "step_origin"}),
        ("target_frame", "frm-pcb-assembly-datum"),
        ("target_interface", "ifc-pcb-mount-datum"),
        ("translation_mm", (0.0, 0.0, 0.0)),
        ("rotation_quat_wxyz", (1.0, 0.0, 0.0, 0.0)),
        ("units", "mm"),
        ("coordinate_convention", "right-handed-z-up"),
        ("approval", "user_approved"),
    ],
)
def test_non_step_geometry_rejects_reference_only_fields(
    kind: str,
    field: str,
    value: object,
):
    with pytest.raises(ValidationError):
        GeometryRef.model_validate({"kind": kind, field: value})


def test_component_dependencies_include_reference_input_and_target_frame():
    component = Component(
        id="cmp-pcb-reference",
        name="Approved PCB body",
        kind="reference",
        geometry=approved_step_ref(),
        interfaces=["ifc-pcb-usb-c", "ifc-pcb-mounts"],
        frame="frm-pcb-component",
    )

    assert component.depends_on() == [
        "ifc-pcb-usb-c",
        "ifc-pcb-mounts",
        "frm-pcb-component",
        "inp-pcb-reference-step",
        "frm-pcb-assembly-datum",
        "ifc-pcb-mount-datum",
    ]


def test_approved_step_reference_serialization_round_trips_without_losing_bindings():
    geometry = approved_step_ref()
    assert GeometryRef.model_validate(geometry.model_dump()) == geometry

    component = Component(
        id="cmp-pcb-reference",
        name="Approved PCB body",
        kind="reference",
        geometry=geometry,
        interfaces=["ifc-pcb-usb-c"],
        frame="frm-pcb-component",
    )
    assert parse_entity(component.model_dump(mode="json")) == component


def test_reference_geometry_rejects_unknown_schema_fields():
    with pytest.raises(ValidationError):
        approved_step_ref(unverified_datum_label="pcb-top-center")
