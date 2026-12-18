"""Tests for design_planner.spatial_placement.

Two properties carry the weight:

1. A placement is a PROPOSAL. Nothing here may report that an arrangement is
   valid; whether parts fit is decided by measuring posed geometry downstream.
2. The same placement must reach both consumers identically.
   ``assembly_export`` and ``assemblability`` take different shapes for the same
   information, and emitting them from separate code is how one part ends up
   placed two different ways in a single run.
"""

from __future__ import annotations

import json
import math

import pytest
from pydantic import ValidationError

from design_planner.spatial_placement import (
    PartPlacement,
    PlacementUnavailable,
    Rotation,
    SpatialPlacement,
    axis_aligned_overlap_mm3,
    build_placement_prompt,
    place_parts,
)


def _placement(
    key: str = "desk-leg",
    translation: tuple[float, float, float] = (0.0, 0.0, 0.0),
    basis: str = "derived",
    derivation: str = "leg height 715, so the top sits at z = 715",
    rotation: dict | None = None,
) -> dict:
    payload = {
        "part_key": key,
        "part_name": key.replace("-", " ").title(),
        "translation_mm": list(translation),
        "datum": "part_min_corner",
        "basis": basis,
        "derivation": derivation,
    }
    if rotation is not None:
        payload["rotation"] = rotation
    return payload


# ---- basis integrity ----------------------------------------------------


def test_a_derived_placement_must_show_its_arithmetic():
    with pytest.raises(ValidationError):
        PartPlacement.model_validate(
            _placement(derivation="positioned above the legs")
        )


def test_an_assumed_placement_needs_only_a_reason():
    placement = PartPlacement.model_validate(
        _placement(basis="assumed", derivation="the brief does not say which end")
    )
    assert placement.basis == "assumed"


def test_an_unknown_basis_is_rejected():
    with pytest.raises(ValidationError):
        PartPlacement.model_validate(_placement(basis="probably"))


def test_part_keys_are_lowercase_hyphen_identifiers():
    with pytest.raises(ValidationError):
        PartPlacement.model_validate(_placement(key="Desk_Leg"))


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), 1e9])
def test_translations_must_be_finite_and_bounded(bad):
    with pytest.raises(ValidationError):
        PartPlacement.model_validate(_placement(translation=(bad, 0.0, 0.0)))


def test_the_datum_is_explicit_and_closed():
    """"At z = 715" is ambiguous without it, which is how a half-thickness
    error enters a datum chain unnoticed."""

    payload = _placement()
    payload["datum"] = "somewhere_on_the_part"
    with pytest.raises(ValidationError):
        PartPlacement.model_validate(payload)


# ---- rotation -----------------------------------------------------------


def test_a_zero_length_rotation_axis_is_rejected():
    with pytest.raises(ValidationError):
        Rotation.model_validate({"axis": [0.0, 0.0, 0.0], "angle_deg": 90.0})


def test_a_rotation_axis_is_normalised():
    rotation = Rotation.model_validate({"axis": [0.0, 0.0, 5.0], "angle_deg": 90.0})
    assert rotation.axis == [0.0, 0.0, 1.0]


def test_a_quaternion_is_unit_length_for_any_angle():
    for angle in (0.0, 37.0, 90.0, 180.0, -145.0):
        rotation = Rotation.model_validate({"axis": [1.0, 1.0, 0.0], "angle_deg": angle})
        w, x, y, z = rotation.as_quaternion()
        assert math.isclose(math.sqrt(w * w + x * x + y * y + z * z), 1.0, abs_tol=1e-9)


# ---- both consumer protocols from one source ----------------------------


def test_an_unrotated_placement_exports_an_identity_quaternion():
    placement = PartPlacement.model_validate(_placement(translation=(10.0, 20.0, 715.0)))
    pose = placement.to_export_pose()
    assert pose["translation_mm"] == [10.0, 20.0, 715.0]
    assert pose["rotation_quat"] == [1.0, 0.0, 0.0, 0.0]


def test_the_exported_quaternion_satisfies_the_consumer_tolerance():
    """assembly_export rejects a quaternion more than 1e-6 off unit.

    Floating-point trig will not land exactly on unit length, so the pose is
    renormalised before it leaves.
    """

    placement = PartPlacement.model_validate(
        _placement(rotation={"axis": [0.3, 0.5, 0.81], "angle_deg": 137.0})
    )
    quaternion = placement.to_export_pose()["rotation_quat"]
    norm = math.sqrt(sum(component * component for component in quaternion))
    assert abs(norm - 1.0) <= 1e-6


def test_the_assemblability_pose_uses_a_rotations_list():
    placement = PartPlacement.model_validate(
        _placement(
            translation=(1.0, 2.0, 3.0),
            rotation={"axis": [0.0, 1.0, 0.0], "angle_deg": 90.0, "origin_mm": [5.0, 0.0, 0.0]},
        )
    )
    pose = placement.to_assemblability_pose()
    assert pose["translation_mm"] == [1.0, 2.0, 3.0]
    assert pose["rotations"] == [
        {"axis": [0.0, 1.0, 0.0], "angle_deg": 90.0, "origin_mm": [5.0, 0.0, 0.0]}
    ]


def test_an_unrotated_assemblability_pose_omits_rotations():
    pose = PartPlacement.model_validate(_placement()).to_assemblability_pose()
    assert "rotations" not in pose


def test_both_protocols_describe_the_same_placement():
    placement = PartPlacement.model_validate(
        _placement(
            translation=(4.0, 5.0, 6.0),
            rotation={"axis": [0.0, 0.0, 1.0], "angle_deg": 180.0},
        )
    )
    export = placement.to_export_pose()
    assemblability = placement.to_assemblability_pose()
    assert export["translation_mm"] == assemblability["translation_mm"]
    # 180 degrees about Z is w=0, z=1 as a quaternion.
    assert math.isclose(export["rotation_quat"][0], 0.0, abs_tol=1e-9)
    assert math.isclose(export["rotation_quat"][3], 1.0, abs_tol=1e-9)
    assert assemblability["rotations"][0]["angle_deg"] == 180.0


# ---- assembly-level invariants -----------------------------------------


def test_a_part_is_not_placed_twice():
    """The invariant holds; the mechanism changed on 2026-08-06.

    This asserted that a duplicate RAISES. Measured on V8 run 8: 195 pieces authored,
    192 with verified geometry, and the run measured nothing because one key repeated --
    "spatial placement failed after 2 attempts ... placement must not position a part
    twice". Third run tonight discarded whole by one malformed element in a placement
    response.

    What this test is for is unchanged: a part appears exactly once in the placement that
    reaches the assembly. It now gets there by keeping the first pose and recording the
    repeat, rather than by throwing away every other part's verified position.
    """

    placement = SpatialPlacement.model_validate(
        {"placements": [_placement(), _placement()]}
    )

    assert len(placement.placements) == 1
    assert placement.dropped_duplicate_entries == [placement.placements[0].part_key]


def test_initially_installed_must_name_placed_parts():
    with pytest.raises(ValidationError):
        SpatialPlacement.model_validate(
            {"placements": [_placement()], "initially_installed": ["not-a-part"]}
        )


def test_assembly_order_must_name_placed_parts_without_repeats():
    with pytest.raises(ValidationError):
        SpatialPlacement.model_validate(
            {"placements": [_placement()], "assembly_order": ["desk-leg", "desk-leg"]}
        )


def test_assumed_placements_are_reported():
    placement = SpatialPlacement.model_validate(
        {
            "placements": [
                _placement(key="base", basis="stated", derivation="at the origin"),
                _placement(key="lid", basis="assumed", derivation="orientation unstated"),
            ]
        }
    )
    assert placement.assumed_placements() == ("lid",)


def test_poses_are_keyed_by_part_for_both_consumers():
    placement = SpatialPlacement.model_validate(
        {"placements": [_placement(key="base"), _placement(key="lid")]}
    )
    assert set(placement.export_poses()) == {"base", "lid"}
    assert set(placement.assemblability_poses()) == {"base", "lid"}


# ---- overlap pre-check --------------------------------------------------


def test_disjoint_boxes_report_no_overlap():
    assert axis_aligned_overlap_mm3((0, 0, 0), (10, 10, 10), (20, 0, 0), (10, 10, 10)) == 0.0


def test_touching_boxes_report_no_overlap():
    """Butted parts are the normal case and must not read as interference."""

    assert axis_aligned_overlap_mm3((0, 0, 0), (10, 10, 10), (10, 0, 0), (10, 10, 10)) == 0.0


def test_interpenetrating_boxes_report_their_overlap_volume():
    assert axis_aligned_overlap_mm3((0, 0, 0), (10, 10, 10), (5, 0, 0), (10, 10, 10)) == 500.0


def test_the_overlap_check_is_only_a_pre_check():
    """It treats every part as its bounding box and ignores rotation.

    So it can say "these boxes definitely overlap" and never "these parts
    definitely do not collide". A real L-bracket pair can share a bounding-box
    volume while touching nowhere, which is why this cannot gate an assembly.
    """

    # Two L-shapes nested corner to corner: bounding boxes overlap heavily, and
    # the actual solids need not. The function reports the box overlap, which is
    # exactly why it is not authoritative.
    assert axis_aligned_overlap_mm3((0, 0, 0), (10, 10, 10), (0, 0, 0), (10, 10, 10)) == 1000.0


# ---- driver -------------------------------------------------------------


class _StructuredModel:
    structured_output_version = 1

    def __init__(self, payloads: list[str]) -> None:
        self.payloads = payloads
        self.prompts: list[str] = []

    def complete_structured(self, prompt, schema, max_tokens=32_768):  # noqa: ARG002
        self.prompts.append(prompt)
        return self.payloads.pop(0), 1, 1


def test_placement_returns_a_validated_result():
    payload = json.dumps(
        {
            "placements": [_placement(key="base", translation=(0.0, 0.0, 0.0))],
            "initially_installed": ["base"],
            "assembly_order": [],
        }
    )
    model = _StructuredModel([payload])
    placement = place_parts(
        model, "a desk", [{"key": "base", "name": "Base", "size": (100, 100, 10)}]
    )
    assert placement.initially_installed == ["base"]


def test_placement_requires_every_part_and_names_the_gap():
    incomplete = json.dumps({"placements": [_placement(key="base")]})
    complete = json.dumps(
        {"placements": [_placement(key="base"), _placement(key="lid")]}
    )
    model = _StructuredModel([incomplete, complete])
    placement = place_parts(
        model,
        "a box",
        [
            {"key": "base", "name": "Base", "size": (100, 100, 10)},
            {"key": "lid", "name": "Lid", "size": (100, 100, 5)},
        ],
    )
    assert len(placement.placements) == 2
    assert "lid" in model.prompts[1]
    assert "missing" in model.prompts[1]


def test_placement_refuses_a_free_text_model():
    class _Plain:
        def complete(self, prompt, max_tokens=2048):  # noqa: ARG002
            return "{}", 1, 1

    with pytest.raises(PlacementUnavailable, match="schema-constrained"):
        place_parts(_Plain(), "a desk", [{"key": "p", "name": "P", "size": (1, 1, 1)}])


def test_placement_refuses_an_empty_part_list():
    with pytest.raises(PlacementUnavailable):
        place_parts(_StructuredModel([]), "a desk", [])


def test_the_prompt_states_the_datum_choice_and_lists_part_sizes():
    prompt = build_placement_prompt(
        "a desk",
        [{"key": "leg", "name": "Leg", "size": (50, 50, 715)}],
        [{"name": "top to leg", "a": "top", "b": "leg", "relationship": "fastened"}],
    )
    assert "part_min_corner" in prompt and "part_centroid" in prompt
    # The part's own size must be visible or the model cannot compute placement.
    assert "50 x 50 x 715 mm" in prompt
    assert "must not overlap" in prompt
    assert "initially_installed" in prompt and "assembly_order" in prompt


# ---------------------------------------------------------------------------
# The datum has to change the pose, or it is decoration.
#
# `datum` was validated, prompted for, and pinned as explicit and closed, and then had
# zero production readers: both pose adapters copied `translation_mm` through and every
# consumer moved the part's SOURCE ORIGIN by it. A placement meaning "put the minimum
# corner at z = 715" was applied as "move the origin to z = 715", and interference was
# then exact about a pose wrong by half the part. The field's own docstring predicted
# it: guessing the datum is how a half-thickness error enters a datum chain unnoticed.
#
# A test that only round-trips the field proves nothing, because it round-tripped
# before and was still ignored. These assert the arithmetic.
# ---------------------------------------------------------------------------


def _placed_about_its_centre() -> dict[str, object]:
    """A part modelled about its own centre, which is where the two datums differ."""

    return {
        "part_key": "front-left-leg",
        "part_name": "Front Left Leg",
        "translation_mm": [0.0, 0.0, 715.0],
        "basis": "derived",
        "derivation": "740 - 25 = 715",
    }


_LOCAL_MIN_MM = (-25.0, -25.0, -362.5)
_LOCAL_SIZE_MM = (50.0, 50.0, 725.0)


def test_the_two_datums_resolve_to_poses_that_differ_by_half_the_part() -> None:
    minimum_corner = PartPlacement.model_validate(
        {**_placed_about_its_centre(), "datum": "part_min_corner"}
    ).source_origin_translation_mm(_LOCAL_MIN_MM, _LOCAL_SIZE_MM)
    centroid = PartPlacement.model_validate(
        {**_placed_about_its_centre(), "datum": "part_centroid"}
    ).source_origin_translation_mm(_LOCAL_MIN_MM, _LOCAL_SIZE_MM)

    assert minimum_corner != centroid
    assert [round(a - b, 6) for a, b in zip(minimum_corner, centroid)] == [
        size / 2.0 for size in _LOCAL_SIZE_MM
    ]


def test_a_centroid_datum_on_a_centred_part_moves_the_origin_to_the_stated_point() -> None:
    """A part already modelled about its centre needs no correction for a centroid datum."""

    resolved = PartPlacement.model_validate(
        {**_placed_about_its_centre(), "datum": "part_centroid"}
    ).source_origin_translation_mm(_LOCAL_MIN_MM, _LOCAL_SIZE_MM)

    assert resolved == [0.0, 0.0, 715.0]


def test_a_datum_cannot_be_resolved_without_a_measured_box() -> None:
    """Fails closed. Assuming the source origin is exactly the defect being removed."""

    placement = PartPlacement.model_validate(
        {**_placed_about_its_centre(), "datum": "part_centroid"}
    )

    with pytest.raises(ValueError, match="three-axis measured bounding box"):
        placement.source_origin_translation_mm((0.0, 0.0), _LOCAL_SIZE_MM)

    with pytest.raises(ValueError, match="negative extent"):
        placement.source_origin_translation_mm(_LOCAL_MIN_MM, (50.0, -1.0, 725.0))
