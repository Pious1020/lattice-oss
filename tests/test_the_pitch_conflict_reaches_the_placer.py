"""A measurement that runs and nobody reads is this repository's second-most-found bug.

`_pitch_conflicts` was added and unit-tested against the V8's own numbers, and the Geneva run
that followed printed nothing about it -- correctly, because a Geneva indexer has almost no
repeated parts and therefore no pitch conflict to report. That is an untested wiring, not a
working one, and the distinction is exactly what this file exists to remove.

The eleven overlaps it was built for, measured on
`a-complete-v8-engine-built-to-20260807-025423` and recomputed from the STEP files to full
float precision:

    main-bearing-cap 1..5   pitch 95.0 mm   span 120.0 mm   93750 mm^3 each, 4 pairs
    connecting-rod   1..8   pitch 60.0 mm   span  70.0 mm   53072.53 mm^3, 7 pairs

`_placed_and_measured` retries a placement at most twice, and before this it handed the model
only `_placement_feedback`, which lists overlap volumes. A volume does not say which way to
move anything, and the model did not converge in either attempt.

This pins that the retry actually carries the arithmetic: same design node, laid at a pitch
smaller than its own span, is named with its axis, its spacing and the span that spacing has
to clear. Verified by driving the real retry path with a stubbed verifier, so the assertion
is about the CALL SITE and not about the helper the call site is supposed to use.
"""

from __future__ import annotations

import make_assembly

POSE = {"rotation_quat": [1.0, 0.0, 0.0, 0.0]}


class _Piece:
    def __init__(self, key, authored_from=None, bbox=(120.0, 75.0, 50.0)):
        self.key = key
        self.authored_from = authored_from
        self.bbox_mm = bbox
        self.bbox_min_mm = (0.0, 0.0, 0.0)


def _caps():
    pieces = [_Piece("node-cap-01")] + [
        _Piece(f"main-bearing-cap-{index}", authored_from="node-cap-01")
        for index in range(2, 6)
    ]
    poses = {
        piece.key: {"translation_mm": [70.0 + 95.0 * index, 0.0, 0.0], **POSE}
        for index, piece in enumerate(pieces)
    }
    return pieces, poses


def _drive_retry(monkeypatch):
    """Run `_placed_and_measured`'s retry with a stub verifier, capturing the feedback."""

    pieces, poses = _caps()
    seen: list[str] = []

    def _fake_verify(request, outcomes, interfaces, model=None, feedback=""):
        if feedback:
            seen.append(feedback)
        return {
            "assembly_verification": "verified_wrong",
            "applied_poses": poses,
            "interfering_pairs": [
                {
                    "pair": ["main-bearing-cap-2", "main-bearing-cap-3"],
                    "common_volume_mm3": 93750.0,
                }
            ],
            "pair_gaps_mm": [
                {
                    "a": "cmp-node-cap-01",
                    "b": "cmp-main-bearing-cap-5",
                    "minimum_distance_mm": 42.0,
                    "common_volume_mm3": 0.0,
                    "classification": "separated",
                }
            ],
        }

    declared = [{"name": "cap-row", "a": "node-cap-01", "b": "main-bearing-cap-5"}]
    monkeypatch.setattr(make_assembly, "verify_assembly", _fake_verify)
    make_assembly._placed_and_measured("a V8 engine", pieces, declared, model=object())
    return seen


def test_the_retry_is_given_the_pitch_arithmetic(monkeypatch):
    """The defect: the model was handed a volume and asked to guess a direction."""

    seen = _drive_retry(monkeypatch)

    assert seen, "the retry ran with no feedback at all"
    assert "spans" in seen[0], seen[0]


def test_the_feedback_names_the_spacing_and_the_span(monkeypatch):
    """95 and 120 are the two numbers that make the correction derivable."""

    text = _drive_retry(monkeypatch)[0]

    assert "95" in text
    assert "120" in text


def test_the_overlap_volume_is_still_carried(monkeypatch):
    """The pitch line is added to the measured overlaps, not substituted for them."""

    text = _drive_retry(monkeypatch)[0]

    assert "93750" in text


def test_the_unclosed_joint_reaches_the_placer_too(monkeypatch):
    """All three derived facts ride the same retry, or one of them is dead weight.

    A declared joint measured 42 mm apart is the other direction of the same defect the
    relief distance covers, and 15 of 19 retained runs lose their contact verdict to it.
    """

    text = _drive_retry(monkeypatch)[0]

    assert "42 mm apart" in text, text


def test_the_relief_distance_reaches_the_placer_too(monkeypatch):
    """Both derived facts travel on the same retry, or one of them is dead weight.

    Caps 95 mm apart spanning 120 mm interpenetrate by exactly 25 mm on x, which is the
    93750 mm^3 divided by the 75 x 50 face they share.
    """

    text = _drive_retry(monkeypatch)[0]

    assert "interpenetrate by 25 mm" in text, text
