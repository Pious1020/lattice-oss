"""The worked examples must show shape-making, not only boxes and holes.

Measured 2026-08-06 across the whole normalized corpus -- 178 recipes, 235 files
containing CadQuery:

    Workplane 178 · extrude 138 · circle 138 · union 136 · box 90
    workplane 85 · translate 65 · rotate 48 · hole 23 · faces 23 · cut 12

    loft 0 · revolve 0 · sweep 0 · shell 0 · fillet 0 · chamfer 0
    spline 0 · parametricCurve 0 · polarArray 0 · makeHelix 0 · mirror 0 · polyline 0

Every shape-making operation is zero. 306 CadQuery methods are permitted by the source
policy and the corpus demonstrates fourteen, none of which make a curve, a cavity, a
fillet or a helix.

It is not that the corpus never had them. `Ex024_Sweep_With_Multiple_Sections.py` is in
the vendored raw tree as a real multisection sweep, and its normalized form is

    cq.Workplane("XY").circle(outer/2).circle(inner/2).extrude(height)

a plain tube. The normalizer kept the name and replaced the geometry.

Three of these reach the model on every authoring call, headed "THREE POLICY-CONFORMANT
RECIPES FROM THE NORMALIZED CORPUS" -- presented as the standard to conform to. That is
why a V8 block came out as box+hole at 0.76 fill, a valve spring as a plain rod, and a
cylinder head as a twelve-triangle box, while the freed API went unused.

The exemplars live OUTSIDE the vendored corpus on purpose. `test_corpus.py` requires the
normalized tree to rebuild reproducibly from vendored upstream input with licence and
provenance intact, and hand-authored recipes have no upstream. That fence is right, so
they sit in a sibling directory the selector also reads.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from generation_loop.prompting import select_few_shot_recipes

SHAPE_MAKING = (
    "loft", "revolve", "sweep", "shell", "fillet", "chamfer",
    "polarArray", "makeHelix", "polyline", "polygon", "cut",
)


def _brief(description: str) -> SimpleNamespace:
    return SimpleNamespace(
        title="part", description=description, category="generated_cad"
    )


def _rich_count(shots) -> int:
    return sum(
        1 for _name, src in shots if any(f".{op}(" in src for op in SHAPE_MAKING)
    )


@pytest.mark.parametrize(
    "description",
    [
        "hollow rectangular block; material: aluminium; machined; overall 450 x 500 x 400 mm.",
        "cylindrical hollow wall; material: grey cast iron; turned; overall 98 x 98 x 150 mm.",
        "hollow cylindrical skirt; material: forged aluminium; overall 92 x 92 x 55 mm.",
    ],
)
def test_a_hollow_brief_is_shown_how_to_make_a_cavity(description):
    """Every one of these built solid on a real run while the API allowed cutting."""

    assert _rich_count(select_few_shot_recipes(_brief(description))) >= 1


def test_a_spring_brief_is_shown_a_helix():
    """A valve spring was described "cylindrical round" and built as a rod, 32 times."""

    shots = select_few_shot_recipes(
        _brief("cylindrical round; material: chrome silicon spring steel; overall 28 x 28 x 45 mm.")
    )

    assert any("makeHelix" in src or ".sweep(" in src for _n, src in shots)


def test_a_hex_brief_is_shown_flats():
    """Bolts measured 0.785 fill -- exactly pi/4, a plain cylinder with no flats."""

    shots = select_few_shot_recipes(
        _brief("hexagonal cylindrical shaft; material: alloy steel; turned; overall 12 x 12 x 90 mm.")
    )

    assert any(".polygon(" in src for _n, src in shots)


def test_a_plain_plate_is_not_given_shape_making_examples():
    """The obligation follows the SHAPE, never the part.

    A flat plate needs a box and a hole, and handing it a helix would be the same defect
    in the other direction -- an example that contradicts the brief, which is exactly how
    a cylindrical ring came to be built as a rectangular block.
    """

    shots = select_few_shot_recipes(
        _brief("flat rectangular plate; material: steel; overall 100 x 60 x 3 mm.")
    )

    assert _rich_count(shots) == 0


def test_every_example_still_comes_in_threes():
    """The engine raises unless exactly three are returned."""

    for description in ("hollow rectangular block", "flat rectangular plate", "cylindrical shaft"):
        assert len(select_few_shot_recipes(_brief(description))) == 3
