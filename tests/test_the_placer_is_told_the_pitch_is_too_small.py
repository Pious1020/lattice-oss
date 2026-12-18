"""Eleven overlaps, one cause, and the placer was never told what it was.

Measured 2026-08-07 on the unrestricted V8 run `a-complete-v8-engine-built-to-20260807-025423`.
The assembly is `verified_wrong`, and every one of the eleven overlapping pairs was
independently recomputed from the STEP files and the recorded poses -- they match the
recorded volumes to full float precision, so these are REAL placements through each other,
not a pose-datum or rotation artifact:

    main-bearing-cap 1..5    translations X = 70, 165, 260, 355, 450   pitch 95.0 mm
                             measured bbox X span                       120.0 mm
                             overlap 25.0 x 75 x 50 = 93750 mm^3 exactly, 4 adjacent pairs

    connecting-rod 1..8      translations X = 45, 105, ... 465          pitch 60.0 mm
                             measured bbox X span                        70.0 mm
                             overlap 53072.53042038661 mm^3, 7 adjacent pairs

One cause, stated as arithmetic: instances of a single design node laid along an axis at a
fixed pitch SMALLER than that node's own measured span on the same axis. Non-adjacent
instances clear fine -- cap 1 and cap 3 sit 190 mm apart -- so only consecutive pairs
collide, which is exactly the 4-of-5 and 7-of-8 pattern observed.

WHAT THE PLACER WAS TOLD was the overlap volume and nothing else, and it failed to converge
in two attempts. A volume does not say which way to move anything. The pitch inequality does:
it names the axis, the spacing chosen, the span that spacing has to clear, and therefore the
smallest spacing that can work. That is arithmetic the model does not have to guess at, and
this repository already holds the principle that where a relation can be derived it should be
derived rather than proposed.

This does NOT decide whether the pitch is too small or the part too wide. Geometry cannot say
which the designer intended, and claiming otherwise would be a guess dressed as a
measurement. It reports the inequality and lets the placer resolve it.
"""

from __future__ import annotations

import make_assembly

POSE = {"rotation_quat": [1.0, 0.0, 0.0, 0.0]}


class _Piece:
    def __init__(self, key, authored_from=None, bbox=(120.0, 75.0, 50.0)):
        self.key = key
        self.authored_from = authored_from
        self.bbox_mm = bbox


def _caps():
    """Five main bearing caps at 95 mm pitch, each spanning 120 mm on X."""

    pieces = [_Piece("node-cap-01")] + [
        _Piece(f"main-bearing-cap-{index}", authored_from="node-cap-01")
        for index in range(2, 6)
    ]
    poses = {
        piece.key: {"translation_mm": [70.0 + 95.0 * index, 0.0, 0.0], **POSE}
        for index, piece in enumerate(pieces)
    }
    return pieces, poses


def test_the_pitch_conflict_is_reported():
    """The defect: the placer got a volume and no way to act on it."""

    pieces, poses = _caps()

    conflicts = make_assembly._pitch_conflicts(pieces, poses)

    assert conflicts, conflicts


def test_the_message_names_the_axis_the_pitch_and_the_span():
    """A volume does not say which way to move anything. These three do."""

    pieces, poses = _caps()

    text = " ".join(make_assembly._pitch_conflicts(pieces, poses))

    assert "x" in text.lower()
    assert "95" in text
    assert "120" in text


def test_instances_that_clear_are_not_reported():
    """Caps at 130 mm pitch spanning 120 mm do not touch, and must not be flagged."""

    pieces = [_Piece("node-cap-01")] + [
        _Piece(f"main-bearing-cap-{index}", authored_from="node-cap-01")
        for index in range(2, 6)
    ]
    poses = {
        piece.key: {"translation_mm": [70.0 + 130.0 * index, 0.0, 0.0], **POSE}
        for index, piece in enumerate(pieces)
    }

    assert make_assembly._pitch_conflicts(pieces, poses) == []


def test_two_different_designs_are_not_compared():
    """A rod near a cap is not a pitch error; only instances of ONE design are."""

    pieces = [_Piece("node-cap-01"), _Piece("node-rod-01")]
    poses = {
        "node-cap-01": {"translation_mm": [0.0, 0.0, 0.0], **POSE},
        "node-rod-01": {"translation_mm": [10.0, 0.0, 0.0], **POSE},
    }

    assert make_assembly._pitch_conflicts(pieces, poses) == []


def test_a_single_instance_has_no_pitch():
    """One piece cannot be mis-spaced against itself."""

    pieces = [_Piece("node-cap-01")]
    poses = {"node-cap-01": {"translation_mm": [0.0, 0.0, 0.0], **POSE}}

    assert make_assembly._pitch_conflicts(pieces, poses) == []


def test_an_unposed_piece_is_skipped_not_guessed():
    """A piece with no pose has no spacing, and assuming one would invent a defect."""

    pieces, poses = _caps()
    poses.pop("main-bearing-cap-3")

    make_assembly._pitch_conflicts(pieces, poses)
