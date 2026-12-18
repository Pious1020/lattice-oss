"""A bounded, index-free projection of the mating axes must cross containment.

Measured 2026-08-06. V8 run 7 ended with four interfering pairs after feedback removed
98.7% of overlaps, every one a wrist pin driven through a connecting rod, because the
rod's bore runs along Y and the pin along Z and the placer was told neither.

a4c461264 added `mating_features` to `generation_loop.engine`, and run 8's part records
still carried none -- along with no `hole_probes`, no `minimum_wall_mm` and no `process`,
which is how I found that block does not build the generated-CAD path's facts at all.
The generated-CAD path builds them here, through an ALLOWLIST:

    allowed = ("bounding_box_mm", "canonical_stl_sha256", ..., "cylindrical_surface_count",
               "hole_count", "is_valid", ..., "volume_mm3")

with a stated reason for what it excludes:

    "The full hole and cylindrical-surface records stay inside containment because they
     are unbounded and carry kernel indices, but dropping their COUNTS meant a verifier
     could not settle 'no holes' either way -- a measurement the kernel had already taken."

BOTH REASONS ARE REAL AND NEITHER FORBIDS THIS. A projection carrying only axis, centre
and diameter has no kernel index in it, and capping the list makes it bounded. The counts
were added for precisely the argument the axes now need: the kernel measured it and
nothing downstream could read it.

So this is the same fix the comment already made once, applied to the other half of the
same record.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import (
    _MAX_PORTABLE_MATING_FEATURES,
    _portable_verification_facts,
)

# THE REAL SHAPE, taken from a retained cad-result.json rather than assumed. The first
# version of this fixture put `holes` at the top level, which is where my implementation
# happened to look, so ten tests passed against a projection that returned nothing on live
# data. The contained result nests them under `measured_geometry.facts`.
RAW = {
    "bounding_box_mm": {"x_size": 60.0, "y_size": 22.0, "z_size": 185.0},
    "hole_count": 2,
    "cylindrical_surface_count": 2,
    "is_valid": True,
    "kind": "verified_step_measurements",
    "solid_count": 1,
    "volume_mm3": 1000.0,
    "measured_geometry": {"facts": {"holes": [
        {
            "axis": [0.0, 1.0, 0.0],
            "center_mm": [0.0, 0.0, 140.0],
            "diameter_mm": 25.0,
            "face_index": 7,
            "edge_ids": [11, 12],
        },
        {
            "axis": [0.0, 1.0, 0.0],
            "center_mm": [0.0, 0.0, 40.0],
            "diameter_mm": 55.0,
            "face_index": 3,
        },
    ]}},
}


def test_the_mating_axes_cross_the_boundary():
    """The one fact a placer needs to orient a part."""

    facts = _portable_verification_facts(RAW)

    features = facts.get("mating_features")
    assert features, "the measured mating axes did not cross the containment boundary"
    assert {f["diameter_mm"] for f in features} == {25.0, 55.0}
    small_end = next(f for f in features if f["diameter_mm"] == 25.0)
    assert small_end["axis"] == [0.0, 1.0, 0.0]
    assert small_end["center_mm"] == [0.0, 0.0, 140.0]


def test_no_kernel_index_crosses_with_them():
    """Half the boundary's reason. An index is meaningless outside containment.

    Carrying `face_index` or `edge_ids` out would leak an identifier that is only valid
    against the kernel session that produced it, and would invite a downstream reader to
    treat it as stable.
    """

    facts = _portable_verification_facts(RAW)

    for feature in facts["mating_features"]:
        assert "face_index" not in feature
        assert "edge_ids" not in feature
        assert set(feature) <= {"axis", "center_mm", "diameter_mm", "kind"}


def test_the_projection_is_bounded():
    """The other half. A 64-bolt flange must not put 64 records in every artifact.

    The bound is READ, not repeated. It was written here as a literal 8 and raised to 32 in
    the module on 2026-08-06 for an uncapped run; the number moved in one place and this
    test kept asserting the other. Two copies of one bound is this repository's most-found
    bug, and a test is not exempt from it.
    """

    many = dict(
        RAW,
        measured_geometry={"facts": {"holes": [
            {"axis": [0.0, 0.0, 1.0], "center_mm": [float(i), 0.0, 0.0], "diameter_mm": 6.0}
            for i in range(200)
        ]}},
    )

    features = _portable_verification_facts(many)["mating_features"]

    assert 0 < len(features) <= _MAX_PORTABLE_MATING_FEATURES
    assert len(features) < 200, "nothing was bounded at all"


def test_the_counts_still_cross_unchanged():
    """The census this allowlist already carried must not be disturbed."""

    facts = _portable_verification_facts(RAW)

    assert facts["hole_count"] == 2
    assert facts["cylindrical_surface_count"] == 2
    assert facts["volume_mm3"] == 1000.0


def test_a_part_with_no_holes_carries_no_feature_key():
    """Silence for a plate. An always-present key re-identifies every stored artifact.

    Content addressing is load-bearing here: adding an empty list to every record would
    change the hash of every part that has nothing to mate on.
    """

    facts = _portable_verification_facts({"volume_mm3": 5.0, "hole_count": 0})

    assert "mating_features" not in facts


@pytest.mark.parametrize(
    "holes",
    [
        "not a list",
        [{"axis": "bad", "diameter_mm": 5.0}],
        [{"diameter_mm": 5.0}],
        [{"axis": [1.0, 2.0], "diameter_mm": 5.0}],
        [{"axis": [0.0, 0.0, 1.0], "diameter_mm": "wide"}],
    ],
)
def test_a_malformed_record_is_skipped_not_raised(holes):
    """This runs on the publication path, where raising loses a built part."""

    facts = _portable_verification_facts(
        dict(RAW, measured_geometry={"facts": {"holes": holes}})
    )

    assert "mating_features" not in facts or facts["mating_features"] == []
    assert facts["volume_mm3"] == 1000.0
