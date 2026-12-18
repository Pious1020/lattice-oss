"""An enclosed void is a number the envelope cannot carry, like any internal feature.

Measured 2026-08-06, four consecutive V8 runs, `bounding_box_fill_ratio` of the
cylinder block:

    0.748   0.763   0.787   0.764

Stable across two authoring prompts and two models, so systematic rather than
sampled. The authoring prompt for run 5's block carries this brief verbatim:

    "description": "rectangular block flat faces; material: aluminium; machined;
                    overall 450 x 500 x 400 mm."
    "assertions": [bbox_size_x_mm 450, bbox_size_y_mm 500, bbox_size_z_mm 400]

Three bounding-box numbers. The retrieved corpus example directly beneath it is
`box(l, w, h).faces(">Z").workplane().hole(d)`, and the authored source is exactly
that: box, faces, workplane, pushPoints, hole. The model built what it was asked
for and satisfied every assertion.

ENRICHING `geometric_description` IN GENERAL IS MEASURED HARMFUL. That field is
capped at five words and names the base shape only, because every word becomes a
claim vision must confirm on a render. Recorded there: a connecting rod that
verified correct was refused on "profile", "rib", "round" and "boss" -- four gates
from one helpful sentence -- and "cylindrical shaft flat faces" was refused as "a
plain cylinder lacking the flat faces".

NARROWED 2026-08-06, after the first version of this file said the description was
simply the wrong place. That was too broad, and the measurement that corrected it is
below: `hollow` is the ONE word the host already routes to a fill bound, and the
vocabulary comment keeps it for a stated reason -- "an opening is visible, and that
is what the word describes from the outside". So it is the one modifier a render can
actually settle, which is exactly what disqualified the others.

The rule and the bound had also drifted apart: `_HOLLOW_TERMS` expects `hollow` in
the description while "name the BASE SHAPE only" tells the model not to put modifiers
there, so a model writing "rectangular block" for an enclosure was obeying and the
bound could never fire. Both ends now say the same thing.

`features` is the channel that already exists for exactly this: an internal number
carried WITH the measurement that settles it, so it becomes a threshold rather than
a word to argue about. Its own instruction says an envelope "encodes no internal
value", and the void inside a casting is such a value. Only the motivating example
was ever a bore.

This file asserts the instruction is present and coherent with the catalogue. It
CANNOT assert the allocator obeys it -- that is model behaviour and only a run
measures it. The prompt change is therefore UNMEASURED until a run reports a block
fill, and it is committed labelled that way rather than as a fix.
"""

from __future__ import annotations

import re

from design_planner.dimensional_allocation import ALLOCATION_PROMPT
from design_planner.typed_requirements import MEASUREMENTS_BY_NAME


def _flat(text: str) -> str:
    """The prompt is hard-wrapped, so a sentence spans lines. Compare on content."""

    return " ".join(text.split())


VOID_RULE = _flat(
    ALLOCATION_PROMPT.split("A part that ENCLOSES a volume")[1].split(
        "WHERE TWO PARTS MEET"
    )[0]
)


def test_the_allocator_is_told_that_an_enclosed_void_is_a_feature():
    """The instruction has to exist to be followed."""

    assert "ENCLOSES a volume" in ALLOCATION_PROMPT


def test_the_instruction_guards_against_asking_a_solid_part_to_be_empty():
    """An obligation that follows the KIND of part rather than the void is a family rule.

    The same guard is written into the host-side bound, which emits nothing for a
    part whose description never claimed to be hollow. Both ends must agree, or a
    correct solid shaft gets refused for filling its own bounding box.
    """

    assert "follows the VOID, never the kind of part" in VOID_RULE
    assert "A part that is solid states nothing here" in VOID_RULE


def test_the_instruction_names_no_product_family():
    """No semantics, no hardcoding, no product families -- the standing rule.

    A cylinder block appears as the MEASURED EVIDENCE for why the rule exists, which
    is a fact about a run. It must not appear as the rule itself: "a block must be
    hollow" is a claim about a kind of object, and the next casting would need its
    own sentence.
    """

    # The measured example is allowed to name what was measured; the RULE is not.
    rule_only = VOID_RULE.split("Measured:")[0] + VOID_RULE.split("nothing else was asked.")[-1]

    for family_noun in ("engine", "pump", "gearbox", "housing", "manifold", "block"):
        assert family_noun not in rule_only.lower(), (
            f"the rule names a product family: {family_noun!r}"
        )


def test_every_measurement_the_prompt_promises_actually_exists():
    """A prompt that names a measurement the catalogue lacks blocks the part.

    The instruction tells the allocator a feature it cannot name a measurement for
    "must NOT be stated", so the measurement it points at has to be real. This is
    the two-copies-of-one-fact guard: the prompt and the catalogue are the two
    copies, and drift between them is silent.
    """

    assert "how much of the box is material" in ALLOCATION_PROMPT
    # The measurement that phrase points at, by name, in the catalogue.
    assert "bounding_box_fill_ratio" in MEASUREMENTS_BY_NAME
    fill = MEASUREMENTS_BY_NAME["bounding_box_fill_ratio"]
    assert fill.unit != "count"


def test_the_measured_evidence_is_stated_as_a_number():
    """A rule carrying its own measurement survives a reader who doubts it."""

    section = ALLOCATION_PROMPT.split("A part that ENCLOSES a volume")[1][:400]
    assert re.search(r"\d\d%", section), "the instruction states no measured number"


def test_the_void_instruction_sits_with_the_internal_numbers_not_the_shape_words():
    """Placement is the argument. Put it near the vocabulary and it becomes a word.

    `geometric_description` is a five-word base-shape field whose every word is a
    vision gate. The void belongs with `features`, where a number settles it.
    """

    void_at = ALLOCATION_PROMPT.index("A part that ENCLOSES a volume")
    features_at = ALLOCATION_PROMPT.index("State them in `features`")
    vocabulary_at = ALLOCATION_PROMPT.index("geometric_description")

    assert features_at < void_at < vocabulary_at


# --- the description rule contradicted the host bound -------------------------


def test_hollow_is_named_as_a_base_shape_not_a_forbidden_modifier():
    """The rule and the host bound disagreed about where hollowness lives.

    `_HOLLOW_TERMS` fires on the word `hollow` appearing in `geometric_description`,
    so the host expects it there. The description rule says "name the BASE SHAPE
    only", and hollowness is not a base shape -- so a model writing "rectangular
    block" for an enclosure is OBEYING, and the host bound can never fire.

    Measured 2026-08-06 on an object the system had never seen: a weatherproof
    enclosure whose brief asked for "an internal cavity that clears the board by 5 mm
    on every side" was described "rectangular block" and built at
    bounding_box_fill_ratio 0.958 -- a solid billet. The V8 cylinder block failed the
    same way at 0.764, so this is not one object's problem.
    """

    assert "ENCLOSES a void is not the solid" in _flat(ALLOCATION_PROMPT)


def test_the_word_the_rule_names_is_the_word_the_host_routes():
    """Two copies of one fact. The prompt tells the model which word to write and
    `_HOLLOW_TERMS` decides which word gates -- so they must be the same word."""

    from design_planner.dimensional_allocation import (
        GEOMETRY_VOCABULARY,
        _HOLLOW_TERMS,
    )

    assert "hollow" in _HOLLOW_TERMS
    assert "hollow" in GEOMETRY_VOCABULARY
    assert "`hollow` names" in ALLOCATION_PROMPT
