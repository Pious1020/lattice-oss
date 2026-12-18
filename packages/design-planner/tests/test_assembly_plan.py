"""Tests for design_planner.assembly_plan.

This module exists to make `cad_runner.assemblability.verify_assemblability`
reachable. It had no caller at all, because its `plan` argument asks for install
units and insertion paths that nothing in the pipeline produced.
"""

from __future__ import annotations

import pytest

from design_planner.assembly_plan import AssemblyPlanError, build_assemblability_plan
from design_planner.spatial_placement import SpatialPlacement

SIZES = {
    "top": (1400.0, 700.0, 25.0),
    "leg-a": (50.0, 50.0, 715.0),
    "leg-b": (50.0, 50.0, 715.0),
}


def _placement(
    initial: list[str] | None = None,
    order: list[str] | None = None,
) -> SpatialPlacement:
    return SpatialPlacement.model_validate(
        {
            "placements": [
                {
                    "part_key": key,
                    "part_name": key,
                    "translation_mm": [0.0, 0.0, 715.0 if key == "top" else 0.0],
                    "datum": "part_min_corner",
                    "basis": "derived",
                    "derivation": "715 mm legs, so z = 715",
                }
                for key in SIZES
            ],
            "initially_installed": initial if initial is not None else ["top"],
            "assembly_order": order if order is not None else ["leg-a", "leg-b"],
        }
    )


def test_the_plan_carries_every_key_the_verifier_requires():
    plan = build_assemblability_plan(_placement(), SIZES)
    assert set(plan) == {
        "final_poses",
        "initially_installed",
        "install_units",
        "capture_constraints",
    }
    assert set(plan["final_poses"]) == set(SIZES)


def test_units_follow_the_assembly_order_and_chain_their_dependencies():
    plan = build_assemblability_plan(_placement(order=["leg-b", "leg-a"]), SIZES)
    units = plan["install_units"]
    assert [u["part_ids"] for u in units] == [["leg-b"], ["leg-a"]]
    assert units[0]["requires"] == []
    assert units[1]["requires"] == [units[0]["id"]]


def test_an_unordered_part_is_appended_rather_than_dropped():
    """Silently omitting a part would produce a PASS for an incomplete assembly."""

    plan = build_assemblability_plan(_placement(order=["leg-a"]), SIZES)
    installed = [p for unit in plan["install_units"] for p in unit["part_ids"]]
    assert set(installed) == {"leg-a", "leg-b"}


def test_several_candidate_paths_are_offered_because_direction_is_unknown():
    """A part's approach cannot be read off its final pose.

    A leg reaching a corner could arrive from below, from outside, or straight
    down. Proposing one direction and declaring it correct would assert the answer
    the verifier exists to find.
    """

    plan = build_assemblability_plan(_placement(), SIZES)
    for unit in plan["install_units"]:
        assert len(unit["candidate_paths"]) >= 2
        ids = {path["id"] for path in unit["candidate_paths"]}
        assert len(ids) == len(unit["candidate_paths"])
        for path in unit["candidate_paths"]:
            assert path["kind"] == "linear"
            assert any(abs(v) > 0 for v in path["start_offset_mm"])


def test_declared_interfaces_become_allowed_final_contacts():
    """Parts are SUPPOSED to touch at an interface.

    Without saying so, the verifier reports intended seating as interference.
    """

    plan = build_assemblability_plan(
        _placement(), SIZES, [{"a": "top", "b": "leg-a"}]
    )
    unit = next(u for u in plan["install_units"] if u["part_ids"] == ["leg-a"])
    contacts = unit["candidate_paths"][0]["allowed_final_contacts"]
    assert {"moving_part_id": "leg-a", "obstacle_part_id": "top"} in contacts
    other = next(u for u in plan["install_units"] if u["part_ids"] == ["leg-b"])
    assert other["candidate_paths"][0]["allowed_final_contacts"] == []


def test_travel_scales_with_the_assembly_rather_than_being_fixed():
    """A fixed clearance is inside a desk and outside a bearing."""

    big = build_assemblability_plan(_placement(), SIZES)
    small = build_assemblability_plan(
        _placement(), {k: (5.0, 5.0, 5.0) for k in SIZES}
    )
    big_travel = max(abs(v) for v in big["install_units"][0]["candidate_paths"][0]["start_offset_mm"])
    small_travel = max(
        abs(v) for v in small["install_units"][0]["candidate_paths"][0]["start_offset_mm"]
    )
    assert big_travel > small_travel


def test_no_capture_constraint_is_invented():
    """A capture constraint CLAIMS a part is trapped by a bore.

    Inventing one would either fabricate a constraint the design lacks or mask a
    real escape route.
    """

    assert build_assemblability_plan(_placement(), SIZES)["capture_constraints"] == []


def test_a_placement_without_a_starting_point_is_refused():
    with pytest.raises(AssemblyPlanError, match="initially-installed"):
        build_assemblability_plan(_placement(initial=[]), SIZES)


def test_an_all_initial_placement_has_nothing_to_verify():
    with pytest.raises(AssemblyPlanError, match="no assembly to verify"):
        build_assemblability_plan(
            _placement(initial=list(SIZES), order=[]), SIZES
        )


def test_missing_sizes_are_refused_rather_than_guessed():
    with pytest.raises(AssemblyPlanError, match="travel cannot be sized"):
        build_assemblability_plan(_placement(), {})


def test_the_plan_is_accepted_by_the_real_verifier():
    """The point of the module: the contract actually matches.

    Uses real CadQuery solids so a shape-contract mismatch fails here rather than
    at run time. Asserts only that a VERDICT is produced -- whether a given
    arrangement is assemblable is a measurement, not something this test fixes.
    """

    cq = pytest.importorskip("cadquery")
    from cad_runner.assemblability import verify_assemblability

    shapes = {
        key: cq.Workplane("XY")
        .box(x, y, z, centered=(False, False, False))
        .val()
        for key, (x, y, z) in SIZES.items()
    }
    placement = SpatialPlacement.model_validate(
        {
            "placements": [
                {
                    "part_key": "top",
                    "part_name": "top",
                    "translation_mm": [0.0, 0.0, 715.0],
                    "datum": "part_min_corner",
                    "basis": "derived",
                    "derivation": "715 mm legs, so z = 715",
                },
                {
                    "part_key": "leg-a",
                    "part_name": "leg-a",
                    "translation_mm": [0.0, 0.0, 0.0],
                    "datum": "part_min_corner",
                    "basis": "assumed",
                    "derivation": "front-left corner",
                },
                {
                    "part_key": "leg-b",
                    "part_name": "leg-b",
                    "translation_mm": [1350.0, 0.0, 0.0],
                    "datum": "part_min_corner",
                    "basis": "derived",
                    "derivation": "1400 - 50 = 1350",
                },
            ],
            "initially_installed": ["top"],
            "assembly_order": ["leg-a", "leg-b"],
        }
    )
    plan = build_assemblability_plan(
        placement, SIZES, [{"a": "top", "b": "leg-a"}, {"a": "top", "b": "leg-b"}]
    )
    result = verify_assemblability(shapes, plan)
    assert result["contract_version"] == "lattice.assemblability/1"
    assert result["verdict"] in {"verified_correct", "verified_wrong", "not_verifiable"}
    assert set(result["part_ids"]) == set(SIZES)
