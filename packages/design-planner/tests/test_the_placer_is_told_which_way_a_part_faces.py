"""The placer is NOT given mating axes, because giving them measured worse.

Kept as the record of a measured negative, since the idea is an obvious one to have
again and the evidence against it is three runs deep.

THE IDEA. V8 run 7 ended with four interfering pairs after interference feedback had
removed 98.7% of the overlaps, and every survivor was a wrist pin driven through a
connecting rod:

    connecting rod   bore axis [0,1,0]  centre [0,0,140]  dia 25.0
    wrist pin        cylinder axis [0,0,1]

perpendicular in their own frames. A bounding box cannot say which way a part faces, so
the placer was told the measured axes and given a rule -- two parts sharing a joint must
end with their mating axes parallel and centres coincident.

WHAT HAPPENED, one row per run:

    run 7   no features                 placement succeeded, 4 overlaps, verdict produced
    run 8   features + instruction      "placement must not position a part twice"
                                        195 pieces, 192 verified, NO verdict
    run 9   + the duplicate fix         "placement must cover every part exactly once;
                                        missing=['camshaft-journal-cap-10', ...]"
                                        207 pieces, 203 verified, NO verdict

Two consecutive placement failures after the enrichment, zero in the two runs before it.
The failures differ -- a repeat, then omissions -- which is what a harder generation task
looks like rather than one specific bug. Each part line grew by a clause and the response
had to stay exact over 207 parts.

So the enrichment was reverted. The prediction it was built on ("if the axes work, those
four pairs go") was never answered, because neither run reached interference.

WHAT SURVIVES, and why it is not machinery without a caller. The measured axes still flow
from the kernel into every part record -- `_mating_feature_projection` in generated_cad,
`_mating_features_fact` in generation_loop, both verified on live parts: a cylinder block
carrying its eight 92 mm bores, a liner carrying the matching 92 mm bore, a crankshaft
carrying galleries on [0, 0.7071, -0.7071] which is the 90 degree cross-plane phasing.
That data was always for `solve_assembly`, which DERIVES a pose by chaining transforms
through a mate graph rather than asking a model to propose one. Feeding it to a proposer
was the interim attempt, and it is the part that measured worse.
"""

from __future__ import annotations

import pytest

from design_planner.spatial_placement import build_placement_prompt

ROD = {
    "key": "rod-1",
    "name": "Forged Steel Connecting Rod 1",
    "size": [60.0, 22.0, 185.0],
    "mating_features": [
        {"kind": "bore", "axis": [0.0, 1.0, 0.0], "center_mm": [0.0, 0.0, 140.0], "diameter_mm": 25.0},
    ],
}
PLAIN = {"key": "plate", "name": "Cover Plate", "size": [100.0, 60.0, 3.0]}


def test_the_prompt_does_not_carry_mating_features():
    """Reverted on evidence: two runs, two placement failures, no verdict from either."""

    prompt = build_placement_prompt("an engine", [ROD], [])

    assert "mates on" not in prompt
    assert "140" not in prompt


def test_a_part_line_is_still_key_name_and_size():
    """The shape that produced a verdict in runs 6 and 7."""

    prompt = build_placement_prompt("an engine", [ROD, PLAIN], [])

    assert "rod-1 — Forged Steel Connecting Rod 1 — 60 x 22 x 185 mm" in prompt
    assert "plate — Cover Plate — 100 x 60 x 3 mm" in prompt


def test_a_part_carrying_features_is_accepted_without_rendering_them():
    """Callers still pass them, because the payload is shared with other consumers.

    `make_assembly` puts `mating_features` in the placement payload and the parts
    themselves carry it. An unknown key must be ignored rather than raise, or reverting
    the prompt would have broken the caller instead.
    """

    prompt = build_placement_prompt("an engine", [ROD], [])

    assert "rod-1" in prompt


@pytest.mark.parametrize(
    "bad",
    [
        {"key": "x", "name": "X", "size": [1.0, 1.0, 1.0], "mating_features": "not a list"},
        {"key": "y", "name": "Y", "size": [1.0, 1.0, 1.0], "mating_features": [{}]},
    ],
)
def test_a_malformed_feature_list_still_cannot_break_placement(bad):
    """Placement failing costs the whole assembly, measured three times tonight."""

    assert bad["key"] in build_placement_prompt("an assembly", [bad], [])
