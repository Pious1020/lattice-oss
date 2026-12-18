"""A part's measured mating axes must survive into its record.

Measured 2026-08-06 on V8 run 7. After interference feedback removed 98.7% of overlaps --
300 down to 4 -- every survivor was a wrist pin driven through a connecting rod:

    Gudgeon Wrist Pin 1 <-> Forged Steel Connecting Rod 1    3289.78 mm3
    Gudgeon Wrist Pin 2 <-> Forged Steel Connecting Rod 4    1886.21 mm3
    Gudgeon Wrist Pin 5 <-> Forged Steel Connecting Rod 5    2600.01 mm3
    Gudgeon Wrist Pin 6 <-> Forged Steel Connecting Rod 8    1580.12 mm3

The executor's own `cad-result.json` for those two parts says why:

    connecting rod   hole axis [0,1,0]  centre [0,0,140]  dia 25.0   small end
    wrist pin        cyl  axis [0,0,1]

The bore runs along Y and the pin along Z, so a pose that does not rotate the pin drives
it through the rod at ninety degrees -- which is the ~13%-of-volume partial intersection
measured, not a wholly displaced part.

THE AXES NEVER REACH ANYTHING THAT COULD USE THEM. `measured_facts` is built from
`reference_result.facts`, and `run_reference_step_facts` returns bbox, obb, volume, solids
and pose -- no `holes`, no `cylindrical_surfaces`. Timed on real STEPs it also costs 7.21 s
for a rod and 2.06 s for a pin, so re-measuring 182 parts to recover them would add 6 to 22
minutes per assembly.

Nothing needs re-measuring. The full measurement ALREADY ran and its facts are in hand as
`cad_result.facts`; two lines above this one, `minimum_wall_mm` and `hole_probes` are pulled
across from exactly there. The mating axes are simply not among them, so a measurement runs
and nobody reads the result -- this repository's named second bug class, arriving at the
placement problem.

`build_placement_prompt` is already built and tested to render these (b2e1538ce). This is
the supplier it was waiting for, and it costs no runtime at all.
"""

from __future__ import annotations

import pytest

from generation_loop.engine import _mating_features_fact

ROD_FACTS = {
    "measured_geometry": {
        "facts": {
            "holes": [
                {"axis": [0.0, 1.0, 0.0], "center_mm": [0.0, 0.0, 140.0], "diameter_mm": 25.0},
                {"axis": [0.0, 1.0, 0.0], "center_mm": [0.0, 0.0, 40.0], "diameter_mm": 55.0},
            ],
            "cylindrical_surfaces": [
                {"axis": [0.0, 1.0, 0.0], "diameter_mm": 25.0, "blind": False},
            ],
        }
    }
}


def test_a_bore_survives_with_its_axis_centre_and_diameter():
    """All three are needed: the axis to orient, the centre to seat, the diameter to choose."""

    features = _mating_features_fact(ROD_FACTS)

    assert features, "the rod's measured bores did not survive into the record"
    # Selected by diameter, not by index: the list is ordered largest-first so that
    # trimming drops bolt holes rather than a rod's big end, so position carries no
    # meaning and asserting on it would pin the sort rather than the content.
    small_end = next(f for f in features if f["diameter_mm"] == 25.0)
    assert small_end["axis"] == [0.0, 1.0, 0.0]
    assert small_end["center_mm"] == [0.0, 0.0, 140.0]
    assert small_end["kind"] == "bore"


def test_both_bores_of_a_connecting_rod_survive():
    """A rod has a 55 mm big end and a 25 mm small end, and they mate to different parts.

    Keeping only one would make the placer guess which, and guessing wrong is a
    whole-part displacement rather than a small error.
    """

    diameters = {f["diameter_mm"] for f in _mating_features_fact(ROD_FACTS)}

    assert {25.0, 55.0} <= diameters


def test_a_part_with_no_measured_feature_yields_nothing():
    """Most parts are plates and covers with nothing to mate on."""

    assert _mating_features_fact({"measured_geometry": {"facts": {}}}) == []
    assert _mating_features_fact({}) == []


@pytest.mark.parametrize(
    "facts",
    [
        {"measured_geometry": {"facts": {"holes": "not a list"}}},
        {"measured_geometry": {"facts": {"holes": [{"axis": "bad"}]}}},
        {"measured_geometry": {"facts": {"holes": [{}]}}},
        {"measured_geometry": "not a mapping"},
        {"measured_geometry": {"facts": {"holes": [{"axis": [1, 2], "diameter_mm": 5}]}}},
    ],
)
def test_a_malformed_feature_is_skipped_rather_than_raising(facts):
    """This runs inside the authoring path, where raising costs the whole part.

    A part IR that cannot be built is a part that cannot publish, and an enrichment must
    never be able to refuse the record it decorates.
    """

    assert _mating_features_fact(facts) == []


def test_the_list_is_bounded():
    """A pattern of 64 bolt holes must not put 64 entries in every part record.

    Content addressing makes every stored artifact sensitive to size, and the placer
    needs the principal features rather than an inventory.
    """

    many = {
        "measured_geometry": {
            "facts": {
                "holes": [
                    {"axis": [0.0, 0.0, 1.0], "center_mm": [float(i), 0.0, 0.0], "diameter_mm": 6.0}
                    for i in range(64)
                ]
            }
        }
    }

    features = _mating_features_fact(many)

    assert 0 < len(features) <= 8


def test_the_largest_features_are_the_ones_kept():
    """When the list is trimmed, a 6 mm bolt hole is not what a part mates on.

    Diameter is the available proxy for which feature carries the joint, and dropping the
    big end of a rod while keeping a bolt hole would make the bound actively harmful.
    """

    mixed = {
        "measured_geometry": {
            "facts": {
                "holes": [
                    {"axis": [0.0, 0.0, 1.0], "center_mm": [float(i), 0.0, 0.0], "diameter_mm": 6.0}
                    for i in range(12)
                ]
                + [{"axis": [0.0, 1.0, 0.0], "center_mm": [0.0, 0.0, 40.0], "diameter_mm": 55.0}]
            }
        }
    }

    assert 55.0 in {f["diameter_mm"] for f in _mating_features_fact(mixed)}
