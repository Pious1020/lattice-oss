"""A rotated part must still be bounded by the pre-check.

WHY THIS FILE EXISTS
The overlap pre-check's contract is one-sided and only one half is load-bearing: boxes
that do NOT overlap must bound solids that cannot touch. It ignored rotation, so a
rotated part was tested against its UNROTATED local box -- a box that does not contain
the solid once the solid is turned. A box that does not contain its own solid cannot
bound anything, and the guarantee fails.

Measured on `bench-69-20260802-201634`, after the min-corner fix landed:

    gearbox     18 real collisions, 18 flagged, 0 false negatives
    quadcopter   4 real collisions,  2 flagged, 2 FALSE NEGATIVES

Gearbox is close to axis-aligned. The quadcopter has four arms at ninety degrees to one
another, which is exactly the case an unrotated box gets wrong. The min-corner fix was
necessary and, on its own, not sufficient.

The two missed pairs were
`('node-281757a3a83a1667', 'node-c4c080ee0ce1a082')` and
`('node-93fc4b0c92486a33', 'node-e2f23c0236a716c3')`.

A conservative world-space box for a rotated local box is standard: the transformed
half-extents are `|R| h`, the absolute-valued rotation matrix applied to the half-extents.
That is never smaller than the true extent, so it can over-report and never under-report,
which is the direction this contract requires.

The verdict now also records the pose actually applied to each part. This defect could
not be diagnosed from any retained run because `assembly.json` recorded no rotations at
all -- the same "the input was never written down" hole as the planned-interface list,
one stage further on.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from make_assembly import PartOutcome, verify_assembly  # noqa: E402

_STEP = Path(__file__).resolve().parent / "fixtures" / "refused_battery_tray_plate.step"

# Two long bars. Unrotated, each is 100 long on x and 20 wide on y.
#
#   A sits at the origin, occupying x [0,100], y [0,20], z [0,20].
#   B is turned ninety degrees about z, so it really occupies x [40,60], y [-40,60].
#     Turned, it runs straight through A. Untured, its box is x [40,140], y [-40,-20],
#     which clears A entirely -- so ignoring the rotation reports a clean pair.
_SIZE = (100.0, 20.0, 20.0)
_MIN = (0.0, 0.0, 0.0)


class _PlacementModel:
    structured_output_version = 1

    def __init__(self, placements: list[dict[str, Any]]) -> None:
        self._placements = placements

    def complete_structured(
        self, prompt: str, schema: Any, max_tokens: int = 32_768
    ) -> str:
        return json.dumps(
            {
                "placements": self._placements,
                "assembly_order": [p["part_key"] for p in self._placements],
            }
        )


def _placement(key: str, translation: list[float], rotation: Any = None) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "part_key": key,
        "part_name": key.replace("-", " ").title(),
        "translation_mm": translation,
        "datum": "part_min_corner",
        "basis": "stated",
        "derivation": "placed by the test at a known minimum corner",
    }
    if rotation is not None:
        entry["rotation"] = rotation
    return entry


def _outcome(key: str) -> PartOutcome:
    outcome = PartOutcome(key=key, name=key.replace("-", " ").title(), brief="brief")
    outcome.geometry_verified = True
    outcome.bbox_mm = _SIZE
    outcome.bbox_min_mm = _MIN
    outcome.step_path = str(_STEP)
    outcome.refused_artifact = str(_STEP)
    return outcome


def _verdict(placements: list[dict[str, Any]]) -> dict[str, Any]:
    return verify_assembly(
        "two bars",
        [_outcome(p["part_key"]) for p in placements],
        [],
        model=_PlacementModel(placements),
    )


_QUARTER_TURN_ABOUT_Z = {"axis": [0.0, 0.0, 1.0], "angle_deg": 90.0}


def test_an_unrotated_pair_that_clears_is_still_reported_clear() -> None:
    """The control. Without the rotation these two bars genuinely do not meet."""

    verdict = _verdict(
        [
            _placement("bar-a", [0.0, 0.0, 0.0]),
            _placement("bar-b", [40.0, -40.0, 0.0]),
        ]
    )

    assert not (verdict.get("proposed_overlaps") or []), verdict["proposed_overlaps"]


def test_a_rotated_part_that_sweeps_through_another_is_flagged() -> None:
    """The reproduction. The same translation, turned ninety degrees, now intersects.

    Ignoring the rotation tests a box the solid has left, and reports the pair clear --
    the one answer this contract forbids.
    """

    verdict = _verdict(
        [
            _placement("bar-a", [0.0, 0.0, 0.0]),
            _placement("bar-b", [40.0, -40.0, 0.0], _QUARTER_TURN_ABOUT_Z),
        ]
    )

    overlaps = verdict.get("proposed_overlaps") or []
    assert overlaps, verdict.get("assembly_verification_reason")
    assert {(item["a"], item["b"]) for item in overlaps} == {("bar-a", "bar-b")}


def test_a_rotated_part_far_away_is_not_flagged() -> None:
    """So the fix cannot be "a rotation means flag it".

    The conservative box is allowed to be larger than the solid, but not so large that
    every rotated part collides with everything.
    """

    verdict = _verdict(
        [
            _placement("bar-a", [0.0, 0.0, 0.0]),
            _placement("bar-b", [500.0, 500.0, 0.0], _QUARTER_TURN_ABOUT_Z),
        ]
    )

    assert not (verdict.get("proposed_overlaps") or []), verdict["proposed_overlaps"]


def test_the_applied_pose_is_recorded_on_the_verdict() -> None:
    """Record what was applied, so the next paradox is diagnosable from the artifact.

    Neither translation nor rotation appeared anywhere in `assembly.json`, which is why
    the two missed quadcopter pairs could not be explained without a new run.
    """

    verdict = _verdict(
        [
            _placement("bar-a", [0.0, 0.0, 0.0]),
            _placement("bar-b", [40.0, -40.0, 0.0], _QUARTER_TURN_ABOUT_Z),
        ]
    )

    poses = verdict.get("applied_poses")
    assert poses, sorted(verdict)
    assert set(poses) == {"bar-a", "bar-b"}
    assert poses["bar-b"]["rotation_quat"] != [1.0, 0.0, 0.0, 0.0]
    assert len(poses["bar-b"]["rotation_quat"]) == 4
    assert len(poses["bar-a"]["translation_mm"]) == 3
