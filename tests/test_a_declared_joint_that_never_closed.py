"""Fifteen of nineteen runs cannot judge their joints, because some never closed.

`interface_contact_verification` across every retained run:

    15  not_verifiable
         "a declared interface measured as separated, so the mate was not shown to happen
          and no intended gap is stated to judge it by"
     4  verified_correct
         "every declared interface measured as contact or as a named fit"

The classifications behind that, measured on two runs:

    v8 20260807-025423      27 planned_zero_distance_contact   109 separated
                            11 accidental_overlap                6 unplanned_zero_distance
    geneva 20260807-042950   7 planned_zero_distance_contact     4 separated
                             7 planned_penetration               5 accidental_overlap

So declared joints DO reach contact -- 27 of them in one run. What costs the verdict is the
ones that did not: in Geneva two declared pairs sit 50.00 mm apart, and one sits 3.17 mm
apart.

THIS IS THE OTHER HALF OF A PROBLEM I ONLY FIXED ONE SIDE OF. `_overlap_relief` tells the
placer how far to move two bodies APART when they interpenetrate. Nothing tells it how far to
bring two bodies TOGETHER when the plan said they touch and the measurement says they float.
A declared joint is wrong in both directions and the placer was only ever told about one.

A pair merely being "separated" is not a defect -- most pairs in any assembly are separated
and should be. It is a defect only when the plan DECLARED that pair as an interface, so the
join against the declared list is load-bearing here. `_normalized_pair` exists for exactly
that join and its own docstring records why: measured pair ids carry a `cmp-` prefix the
planned list does not, and a pair is unordered, so a join that misses either "reports every
planned overlap as accidental, which is the silent-wrong-answer form of this defect".

It reports the gap and does not invent an intended one. The verdict's own wording is that no
intended gap "is stated to judge it by"; inventing a target here would be manufacturing the
very number the verdict is honest about lacking.
"""

from __future__ import annotations

import make_assembly

DECLARED = [{"name": "hub-to-shaft", "a": "hub", "b": "shaft", "relationship": "press"}]


def _gaps(distance: float, a: str = "cmp-hub", b: str = "cmp-shaft"):
    return [
        {
            "a": a,
            "b": b,
            "minimum_distance_mm": distance,
            "common_volume_mm3": 0.0,
            "classification": "separated",
        }
    ]


def test_a_declared_joint_that_never_closed_is_reported():
    """The defect: two declared parts 50 mm apart, and the placer never heard about it."""

    lines = make_assembly._contact_shortfall(_gaps(50.0), DECLARED)

    assert lines, lines


def test_the_message_names_the_measured_gap():
    """A gap without its distance is no more actionable than a volume without an axis."""

    text = " ".join(make_assembly._contact_shortfall(_gaps(50.0), DECLARED))

    assert "50" in text


def test_a_pair_nobody_declared_is_not_reported():
    """Most pairs in any assembly are separated and should be."""

    lines = make_assembly._contact_shortfall(
        _gaps(50.0, a="cmp-piston", b="cmp-oil-pan"), DECLARED
    )

    assert lines == []


def test_a_joint_that_closed_is_not_reported():
    """27 declared joints reached contact in one run. None of them is a complaint."""

    touching = _gaps(0.0)
    touching[0]["classification"] = "planned_zero_distance_contact"

    assert make_assembly._contact_shortfall(touching, DECLARED) == []


def test_the_cmp_prefix_and_pair_order_do_not_defeat_the_join():
    """The join that misses is the silent-wrong-answer form of this defect."""

    reversed_pair = _gaps(50.0, a="cmp-shaft", b="cmp-hub")

    assert make_assembly._contact_shortfall(reversed_pair, DECLARED)


def test_no_gaps_is_not_an_error():
    """This runs while a verdict is being assembled; raising would cost the record."""

    assert make_assembly._contact_shortfall([], DECLARED) == []
