"""A part described as hollow must measure hollow, not merely look it.

Measured 2026-08-06. A V8 engine block published with

    bounding box 520 x 460 x 420 mm      bounding_box_fill_ratio 0.748

against the geometric description "rectangular block hollow". Three quarters of
its own bounding box is solid material. A real engine block runs near 0.3 --
water jacket, crankcase void, lifter valley. What was built is a brick with the
cylinder bores drilled through it, and it published, because every claim the gate
knew how to check did pass: the envelope matched exactly and the bores were
countable.

The word `hollow` was already an obligation, but a VISUAL one. Each word of
`geometric_description` becomes a feature that vision confirms from a render, and
a prose classifier looking at a drilled brick will agree that it is hollow.

This is not a new failure. `dimensional_allocation.py:101-106` records a rotor
blade that published with `convex_hull_fill_ratio = 1.0000` -- a perfect convex
blob -- "because nothing in its description implied a curved surface, so no
requirement asked for one". The ratio was measured, written into a comment, and
never turned into an obligation. The measurement exists; nothing compares it.

The constraint travels as a structured host constraint rather than as a brief
clause, which `dimensional_allocation.py:830-854` records as measured harmful:
a numeric clause written into the host's own claim source dropped publication
from 6/7 to 4/10, because the host wrote a number it could not then settle.
"""

from __future__ import annotations

import pytest

from design_planner.dimensional_allocation import (
    GEOMETRY_VOCABULARY,
    AllocatedDimension,
    AllocatedPart,
    allocation_provenance,
)


def _axis(name: str, value: float) -> AllocatedDimension:
    return AllocatedDimension(
        axis=name,
        value_mm=value,
        basis="stated",
        derivation=f"{name} stated as {value:g} mm",
    )


def _provenance(description: str, size: tuple[float, float, float]) -> dict:
    part = AllocatedPart(
        part_key="subject",
        part_name="Subject",
        dimensions=[_axis(a, v) for a, v in zip("xyz", size)],
        geometric_description=description,
        manufacturing_process="machined",
        manufacturing_process_basis="stated",
        manufacturing_process_derivation="stated in the brief",
        material="aluminium",
        material_basis="stated",
        material_derivation="stated in the brief",
    )
    return allocation_provenance(part)


@pytest.fixture
def hollow_part_provenance() -> dict:
    """The measured engine block: described hollow, built as a drilled brick."""

    return _provenance("rectangular block hollow", (520.0, 460.0, 420.0))


@pytest.fixture
def solid_part_provenance() -> dict:
    return _provenance("cylindrical shaft flat faces", (180.0, 20.0, 20.0))


def _fill_constraints(provenance: dict) -> list[dict]:
    return [
        item
        for item in provenance.get("host_constraints", ())
        if item.get("measurement") == "bounding_box_fill_ratio"
    ]


def test_a_hollow_description_carries_a_measured_fill_bound(hollow_part_provenance):
    """`hollow` stops being a word vision agrees with and becomes a number."""

    constraints = _fill_constraints(hollow_part_provenance)

    assert len(constraints) == 1
    constraint = constraints[0]
    assert constraint["comparison"] == "at_most"
    assert 0.0 < constraint["value"] < 1.0
    # A policy default may gate publication; an assumption may not.
    assert constraint["basis"] == "policy_default"
    # The bound has to say where it came from, like every other host constraint.
    assert constraint["derivation"]


def test_the_bound_refuses_the_measured_engine_block(hollow_part_provenance):
    """0.748 was the real measurement. The bound exists to reject exactly it."""

    constraint = _fill_constraints(hollow_part_provenance)[0]

    assert constraint["value"] < 0.748, (
        "the bound must reject the drilled brick that prompted it"
    )
    # And must not reject a genuine thin-wall sleeve: the cylinder liner from the
    # same run measured 0.093, which is what a 98 mm OD, 92 mm ID, 150 mm tube
    # computes to exactly.
    assert constraint["value"] > 0.093


def test_a_solid_part_carries_no_fill_bound(solid_part_provenance):
    """Silence for a part that never claimed to be hollow.

    A solid shaft filling its bounding box is correct, and asking it to be mostly
    void would refuse a right part. The obligation follows the claim.
    """

    assert _fill_constraints(solid_part_provenance) == []


def test_the_hollow_terms_are_geometry_vocabulary_not_product_nouns():
    """The rule is a physical relationship, so its trigger words must be too."""

    from design_planner.dimensional_allocation import _HOLLOW_TERMS

    assert _HOLLOW_TERMS
    assert _HOLLOW_TERMS <= GEOMETRY_VOCABULARY


@pytest.fixture
def hex_part_provenance() -> dict:
    """The measured main cap bolt: described hex, built as a smooth cylinder."""

    return _provenance("cylindrical shaft hex flanged pin", (16.0, 16.0, 110.0))


def _face_constraints(provenance: dict) -> list[dict]:
    return [
        item
        for item in provenance.get("host_constraints", ())
        if item.get("measurement") == "planar_face_count"
    ]


def test_a_hex_description_carries_a_measured_flat_count(hex_part_provenance):
    """`hex` stops being a word vision agrees with and becomes a face count.

    Measured 2026-08-06: a main cap bolt described "cylindrical shaft hex flanged
    pin" was built at fill 0.785, which is exactly pi/4 -- a plain cylinder
    inscribed in a square box. No head, no flats, no thread. Vision confirmed
    `hex` from a render of a smooth rod.

    A hexagonal cross-section contributes six flat side faces. That is a
    geometric minimum, true of any part in any family, so it is a physical
    relationship rather than a claim about bolts.
    """

    constraints = _face_constraints(hex_part_provenance)

    assert len(constraints) == 1
    constraint = constraints[0]
    assert constraint["comparison"] == "at_least"
    assert constraint["value"] == 6
    assert constraint["basis"] == "policy_default"
    assert constraint["derivation"]


def test_a_part_that_never_claimed_hex_carries_no_face_count(solid_part_provenance):
    """The obligation follows the claim, never the part."""

    assert _face_constraints(solid_part_provenance) == []
