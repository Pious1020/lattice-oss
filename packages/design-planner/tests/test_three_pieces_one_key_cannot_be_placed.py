"""Three pieces sharing one key cost a 17-part assembly its placement.

Measured 2026-08-07 on the unseen Geneva indexer, run 20260807-004534, the first Geneva run
on the default gated path. The parts half of the goal is met in that run:

    17 parts, 17/17 geometry verified, 12/17 PUBLISHED

and then:

    placement unavailable: spatial placement failed after 2 attempts: placement must cover
    every part exactly once; missing=['cover-mounting-socket-head-cap-screw']
    unexpected=['cover-mounting-socket-head-cap-screw-02',
    'cover-mounting-socket-head-cap-screw-03', 'cover-mounting-socket-head-cap-screw-04']

Three of the twelve published parts carry the identical key
`cover-mounting-socket-head-cap-screw`. `place_parts` builds its coverage set as
`expected = {part["key"] for part in parts}` (spatial_placement.py:668), so three pieces
collapse to one expected entry, while the model -- correctly sensing it must give three
bodies three different poses -- emits three distinguishable keys. Coverage can then never
match: one missing, three unexpected, every attempt, forever.

`make_assembly.py` builds `parts_payload` as one entry per PIECE and then reads the result
back through `by_key = {item.key: item for item in placed}`, which collapses the same three
pieces a second time. So even a placement that satisfied coverage could not have been
applied to more than one of them.

THE MODEL'S INSTINCT WAS RIGHT AND IS THE FIX. Suffix repeated keys deterministically, at
the boundary, so each piece carries its own placement key and the pose maps back to the
piece it was computed for. A body that cannot be told apart from another cannot hold a pose,
which is the same defect `_distinct_part_keys` already reports for interference pairs -- and
for the same reason, the repetition is surfaced rather than silently deduplicated.
"""

from __future__ import annotations

import make_assembly


class _Piece:
    def __init__(self, key: str) -> None:
        self.key = key


def test_repeated_keys_become_distinct_placement_keys():
    """The defect: three pieces, one key, coverage unsatisfiable forever."""

    keys = make_assembly._placement_keys(
        [
            _Piece("shaft"),
            _Piece("cover-mounting-socket-head-cap-screw"),
            _Piece("cover-mounting-socket-head-cap-screw"),
            _Piece("cover-mounting-socket-head-cap-screw"),
        ]
    )

    assert len(set(keys)) == len(keys), keys


def test_a_unique_key_is_left_exactly_alone():
    """Renaming a key that was already unique would break every downstream record."""

    keys = make_assembly._placement_keys([_Piece("shaft"), _Piece("hub")])

    assert keys == ["shaft", "hub"]


def test_the_first_piece_keeps_the_original_key():
    """The suffix marks the copies, so one piece stays addressable by its own name."""

    keys = make_assembly._placement_keys(
        [_Piece("screw"), _Piece("screw"), _Piece("screw")]
    )

    assert keys[0] == "screw"


def test_the_suffix_matches_what_the_model_already_produced():
    """The model emitted -02, -03, -04 unprompted. Matching it keeps records comparable."""

    keys = make_assembly._placement_keys([_Piece("screw")] * 3)

    assert keys == ["screw", "screw-02", "screw-03"]


def test_one_key_per_piece_in_order():
    """The result is positional: `parts_payload` and the reverse map both index by it."""

    pieces = [_Piece("a"), _Piece("b"), _Piece("a"), _Piece("b"), _Piece("a")]

    assert make_assembly._placement_keys(pieces) == [
        "a",
        "b",
        "a-02",
        "b-02",
        "a-03",
    ]


def test_an_empty_assembly_is_not_an_error():
    """This runs while assembling a verdict; raising would cost the record it protects."""

    assert make_assembly._placement_keys([]) == []
