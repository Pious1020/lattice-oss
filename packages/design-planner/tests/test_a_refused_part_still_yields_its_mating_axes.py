"""A refused part keeps its geometry and loses its mating axes. Placement then guesses.

Measured 2026-08-06 on the unseen Geneva indexer run:

    poses_derived_from_mates: None
    part_ir.json on disk:     2 of 14 measured parts
    assembly_verification:    verified_wrong -- 9 of 16 pairs share solid volume

`derive_mates` never fired, so every pose was proposed by the model and none derived from
measured geometry -- exactly the condition that function exists to remove.

WHY. `make_assembly` lifts `mating_features` from the part_ir MANIFEST, and a manifest is
written only when a part publishes its artifact batch. A refused part instead gets a
`refused-<slug>/` directory holding its STEP and STL and nothing else:

    base-mounting-bolt-1/          part_ir.json, .step, .stl, script.py
    refused-geneva-star-wheel/     .step, .stl          <- no manifest
    refused-driver-crank/          .step, .stl
    refused-locking-disc/          .step, .stl          (8 of them)

Eight of the ten built parts were refused, so eight sets of measured bore axes never reached
the placer.

AND THE DATA IS ON DISK THE WHOLE TIME. The refused part's retained `cad-result.json` carries
`facts.measured_geometry.facts.holes`, verified by reading one: the bronze sleeve bearing
records its single 15 mm journal bore there. The kernel measured the axis; nothing carried it
across.

This is the same shape as `_measured_bbox`, which exists two functions above for exactly this
reason -- "a part refused publication may still have had its envelope measured, and dropping
that number would leave the record unable to show the geometry was right". The envelope was
rescued from the refusal path. The axes were not.
"""

from __future__ import annotations

import pytest

from design_planner.mate_derivation import DIAMETER_TOLERANCE_MM, derive_mates

# The shape a retained cad-result.json actually has, read from
# .work-bronze-sleeve-bearing-1 on the Geneva run rather than assumed.
RETAINED = {
    "status": "ok",
    "facts": {
        "bbox_mm": [26.0, 26.0, 18.0],
        "solid_count": 1,
        "measured_geometry": {
            "facts": {
                "hole_count": 1,
                "holes": [
                    {
                        "axis": [0.0, 0.0, 1.0],
                        "center_mm": [0.0, 0.0, 9.0],
                        "diameter_mm": 15.0,
                        "face_index": 3,
                    }
                ],
            }
        },
    },
}

SHAFT = {
    "key": "driven-shaft",
    "mating_features": [
        {"kind": "cylinder", "axis": [0.0, 0.0, 1.0], "center_mm": [0.0, 0.0, 0.0], "diameter_mm": 15.0}
    ],
}


def _bearing(features):
    return {"key": "bronze-sleeve-bearing-1", "mating_features": list(features)}


def test_the_axes_are_recoverable_from_a_refused_part():
    """The defect: 8 of 10 built parts had these and none of them travelled."""

    from make_assembly import measured_mating_features

    features = measured_mating_features(RETAINED)

    assert features, "a refused part's measured bore axes did not survive"
    assert features[0]["diameter_mm"] == 15.0
    assert features[0]["axis"] == [0.0, 0.0, 1.0]


def test_no_kernel_index_travels_with_them():
    """`face_index` is only meaningful inside the session that produced it."""

    from make_assembly import measured_mating_features

    for feature in measured_mating_features(RETAINED):
        assert "face_index" not in feature


def test_the_recovered_axes_actually_drive_a_mate():
    """The whole point. Recovering them is worth nothing if derive_mates still cannot fire."""

    from make_assembly import measured_mating_features

    bearing = _bearing(measured_mating_features(RETAINED))
    mates = derive_mates([bearing, SHAFT], [{"a": bearing["key"], "b": SHAFT["key"]}])

    assert mates, "the bearing bore and the shaft did not resolve to a mate"
    assert mates[0].a_feature["diameter_mm"] == pytest.approx(15.0, abs=DIAMETER_TOLERANCE_MM)


def test_a_part_with_no_holes_yields_nothing():
    """Silence for a solid pin, which is correct and must not become an empty claim."""

    from make_assembly import measured_mating_features

    assert measured_mating_features({"facts": {"measured_geometry": {"facts": {"holes": []}}}}) == []


@pytest.mark.parametrize(
    "bad",
    [
        {},
        {"facts": None},
        {"facts": {"measured_geometry": "not a mapping"}},
        {"facts": {"measured_geometry": {"facts": {"holes": "not a list"}}}},
        {"facts": {"measured_geometry": {"facts": {"holes": [{"axis": [1.0, 2.0]}]}}}},
    ],
)
def test_a_malformed_record_never_raises(bad):
    """This runs on the REFUSAL path, where raising would lose the part twice."""

    from make_assembly import measured_mating_features

    assert measured_mating_features(bad) == []


def test_the_projection_is_bounded():
    """A 64-bolt flange must not put 64 records into every refused part's outcome."""

    from make_assembly import measured_mating_features

    many = {
        "facts": {
            "measured_geometry": {
                "facts": {
                    "holes": [
                        {"axis": [0.0, 0.0, 1.0], "center_mm": [float(i), 0.0, 0.0], "diameter_mm": 6.0}
                        for i in range(200)
                    ]
                }
            }
        }
    }

    features = measured_mating_features(many)

    assert 0 < len(features) < 200
