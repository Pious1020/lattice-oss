"""An overlap volume says two bodies clash. It does not say how far to move either one.

Measured 2026-08-07 on the unseen Geneva indexer, run 20260807-042950: 12 parts, 12/12
geometry verified, 8/12 published, and an assembly the run correctly called wrong:

    12 of 23 measured pairs share solid volume (worst 48851.8 mm^3);
    7 planned penetration, 0 stated interference fit without measured limits,
    5 on pairs never planned to touch

Seven of the twelve are pairs DECLARED to touch. A declared contact means zero distance, not
shared volume -- a key sitting in a keyway that was actually cut does not occupy the same
space as the hub. Shared volume on a declared joint means the mating feature was not cut or
the bodies were placed through each other, and the run is right to call it wrong.

The five accidental ones arrive in identical-volume pairs -- 2138.6 twice, 1357.2 twice --
which is the signature of copies repeating their originals' offset rather than four
independent mistakes.

WHAT THE PLACER WAS TOLD, in both cases, was the volume. `_placement_feedback` lists
`a and b share N mm^3`, and the retry did not converge. A volume is a scalar with no
direction: it does not say which axis is fouled, nor by how much, so every correction is a
guess. The relief distance is arithmetic on boxes already measured -- the smallest
axis-aligned translation that separates two overlapping boxes is the smallest of their three
per-axis penetration depths -- and this repository already holds the principle that what can
be derived should be derived rather than proposed.

Reported per pair, alongside the volume rather than instead of it, and it does not say WHICH
of the two bodies should move: geometry cannot tell which one is misplaced, and asserting one
would be a guess dressed as a measurement.
"""

from __future__ import annotations

import make_assembly

POSE = {"rotation_quat": [1.0, 0.0, 0.0, 0.0]}


class _Piece:
    def __init__(self, key, bbox, bbox_min=(0.0, 0.0, 0.0)):
        self.key = key
        self.bbox_mm = bbox
        self.bbox_min_mm = bbox_min
        self.authored_from = None


def _pair_overlapping_on_x():
    """Two 100 x 50 x 50 blocks whose centres are 90 mm apart on x: 10 mm of overlap."""

    parts = [_Piece("a", (100.0, 50.0, 50.0)), _Piece("b", (100.0, 50.0, 50.0))]
    poses = {
        "a": {"translation_mm": [0.0, 0.0, 0.0], **POSE},
        "b": {"translation_mm": [90.0, 0.0, 0.0], **POSE},
    }
    colliding = [{"pair": ["a", "b"], "common_volume_mm3": 25000.0}]
    return parts, poses, colliding


def test_the_relief_distance_is_reported():
    """The defect: the retry was handed a volume, which has no direction."""

    parts, poses, colliding = _pair_overlapping_on_x()

    lines = make_assembly._overlap_relief(parts, poses, colliding)

    assert lines, lines


def test_the_smallest_axis_is_the_one_named():
    """10 mm on x, 50 on y and z. Moving 10 on x is the cheapest correction."""

    parts, poses, colliding = _pair_overlapping_on_x()

    text = " ".join(make_assembly._overlap_relief(parts, poses, colliding))

    assert "10" in text
    assert "x" in text.lower()


def test_parts_that_clear_are_not_reported():
    """Blocks 120 mm apart spanning 100 mm do not touch and must not be flagged."""

    parts, poses, _ = _pair_overlapping_on_x()
    poses["b"]["translation_mm"] = [120.0, 0.0, 0.0]

    assert make_assembly._overlap_relief(parts, poses, [{"pair": ["a", "b"]}]) == []


def test_an_unposed_part_is_skipped_not_guessed():
    """A part with no pose has no position, and inventing one would invent a defect."""

    parts, poses, colliding = _pair_overlapping_on_x()
    poses.pop("b")

    assert make_assembly._overlap_relief(parts, poses, colliding) == []


def test_it_does_not_say_which_body_should_move():
    """Geometry cannot tell which of the two is misplaced. Claiming so would be a guess."""

    parts, poses, colliding = _pair_overlapping_on_x()

    text = " ".join(make_assembly._overlap_relief(parts, poses, colliding))

    assert "a or b" in text or "either" in text.lower()


def test_no_collisions_is_not_an_error():
    """This runs while a verdict is being assembled; raising would cost the record."""

    parts, poses, _ = _pair_overlapping_on_x()

    assert make_assembly._overlap_relief(parts, poses, []) == []


def test_the_cmp_prefix_does_not_defeat_the_join():
    """The ids this is handed in production carry a prefix the part keys do not.

    Measured 2026-08-07 by running this function over a REAL retained run rather than a
    synthetic fixture. On the v8 run 20260807-025423, with 190 parts, 190 poses and 11
    genuinely overlapping pairs, it returned ZERO lines.

    `interfering_pairs[].pair` holds `["cmp-node-ebeb21523d15435e-01", "cmp-main-bearing-cap-2"]`
    while `parts[].key` holds `node-29f01ff14f5015ad` -- so every `by_key` lookup missed and
    the function was dead on the live path, having passed six unit tests and a call-site
    mutation because every one of them used matching synthetic ids.

    `_normalized_pair` exists for exactly this and its own docstring names the hazard: the
    measured ids wear a `cmp-` prefix the planned list does not, and "a join that misses
    either reports every planned overlap as accidental, which is the silent-wrong-answer
    form of this defect rather than the missing-answer form". `_contact_shortfall` uses it.
    This did not.
    """

    parts, poses, _ = _pair_overlapping_on_x()
    prefixed = [{"pair": ["cmp-a", "cmp-b"], "common_volume_mm3": 25000.0}]

    lines = make_assembly._overlap_relief(parts, poses, prefixed)

    assert lines, "the cmp- prefixed ids the runner emits found no part"
    assert "10" in " ".join(lines)
