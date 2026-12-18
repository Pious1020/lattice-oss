"""Where a joint can be derived, the derived pose wins over the proposed one.

Every pose in this pipeline is proposed by a model and then measured for collisions. The
loop works -- interference feedback removed 346 overlaps to 26 in one pass, and 300 to 4 in
another -- and then it stops. Run 7 converged with four wrist pins driven through four
connecting rods and a third attempt bought nothing, because the correction they need is
"align these two axes", a constraint rather than a nudge.

Derivation was proven on retained geometry: eight cylinder liners into eight block bores,
8 of 8 distinct, no model call, arithmetic checked. The placement model has never arranged
those correctly in nine runs.

`solve_mate` places B from A's pose alone, so this needs no connected mate tree -- which
matters, because a run declares 8 to 17 joints across 31 designs and the graph is a forest.
Each derived joint is applied against whatever pose the model gave A.

THE OVERRIDE IS NARROW ON PURPOSE. Only a part whose joint could be identified by measured
diameters is moved; every other part keeps the proposed pose and the interference sweep
still measures all of them. A derived pose carries authority, so a joint that cannot be
identified is left alone rather than guessed.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from make_assembly import _apply_derived_mates  # noqa: E402

BLOCK = {
    "key": "cmp-block",
    "mating_features": [
        {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [-150.0, -100.0, -105.0], "diameter_mm": 92.0},
    ],
}
LINER = {
    "key": "cmp-liner",
    "mating_features": [
        {"kind": "bore", "axis": [0.0, 0.0, 1.0], "center_mm": [0.0, 0.0, 75.0], "diameter_mm": 92.0},
    ],
}
PLATE = {"key": "cmp-plate", "mating_features": []}

PROPOSED = {
    "cmp-block": {"translation_mm": [0.0, 0.0, 0.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
    "cmp-liner": {"translation_mm": [999.0, 999.0, 999.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
    "cmp-plate": {"translation_mm": [5.0, 6.0, 7.0], "rotation_quat": [1.0, 0.0, 0.0, 0.0]},
}
JOINTS = [{"a": "cmp-block", "b": "cmp-liner", "relationship": "press_fit"}]


def test_the_joined_part_is_moved_off_the_guess():
    """The proposal put the liner at (999, 999, 999). The bore is nowhere near there."""

    poses, derived, _skipped = _apply_derived_mates(dict(PROPOSED), [BLOCK, LINER, PLATE], JOINTS)

    assert "cmp-liner" in derived
    assert poses["cmp-liner"]["translation_mm"] != [999.0, 999.0, 999.0]


def test_the_derived_pose_puts_the_feature_on_its_mate():
    """The measurement that matters, checked by arithmetic rather than accepted.

    Proven by hand on run-9 geometry: the liner's interface origin rotated by the derived
    quaternion, plus the derived translation, lands exactly on the block's bore centre.
    """

    poses, _derived, _skipped = _apply_derived_mates(dict(PROPOSED), [BLOCK, LINER], JOINTS)

    import math

    t = poses["cmp-liner"]["translation_mm"]
    w, x, y, z = poses["cmp-liner"]["rotation_quat"]
    o = LINER["mating_features"][0]["center_mm"]
    # rotate o by the quaternion
    def rot(v):
        vx, vy, vz = v
        return [
            (1 - 2 * (y * y + z * z)) * vx + 2 * (x * y - w * z) * vy + 2 * (x * z + w * y) * vz,
            2 * (x * y + w * z) * vx + (1 - 2 * (x * x + z * z)) * vy + 2 * (y * z - w * x) * vz,
            2 * (x * z - w * y) * vx + 2 * (y * z + w * x) * vy + (1 - 2 * (x * x + y * y)) * vz,
        ]
    landed = [a + b for a, b in zip(rot(o), t)]
    target = BLOCK["mating_features"][0]["center_mm"]
    for got, want in zip(landed, target):
        assert math.isclose(got, want, abs_tol=1e-6), f"landed {landed}, bore at {target}"


def test_an_unjoined_part_keeps_the_proposed_pose():
    """The override is narrow. A plate with no derivable joint is the placer's business."""

    poses, derived, _skipped = _apply_derived_mates(dict(PROPOSED), [BLOCK, LINER, PLATE], JOINTS)

    assert "cmp-plate" not in derived
    assert poses["cmp-plate"]["translation_mm"] == [5.0, 6.0, 7.0]


def test_a_joint_whose_anchor_was_never_placed_is_skipped():
    """B is derived FROM A. Without A's pose there is nothing to derive against."""

    partial = {k: v for k, v in PROPOSED.items() if k != "cmp-block"}

    poses, derived, _skipped = _apply_derived_mates(partial, [BLOCK, LINER], JOINTS)

    assert derived == []
    assert poses["cmp-liner"]["translation_mm"] == [999.0, 999.0, 999.0]


def test_nothing_derivable_leaves_every_pose_untouched():
    """No joints, or none identifiable, must be a no-op rather than a disturbance."""

    poses, derived, _skipped = _apply_derived_mates(dict(PROPOSED), [BLOCK, LINER, PLATE], [])

    assert derived == []
    assert poses == PROPOSED


@pytest.mark.parametrize(
    "joints",
    [[{"a": "cmp-block"}], [{"a": "cmp-block", "b": "cmp-missing"}], ["not a mapping"]],
)
def test_a_malformed_joint_cannot_disturb_the_placement(joints):
    """This runs after a completed placement; raising would discard every verified part."""

    poses, derived, _skipped = _apply_derived_mates(dict(PROPOSED), [BLOCK, LINER], joints)

    assert derived == []
    assert poses == PROPOSED
