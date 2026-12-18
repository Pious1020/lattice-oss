"""A shared family word is not coverage. The recipe says what it needs; check that.

Measured 2026-08-06. A V8 run built 0 parts of 15 attempted, 8 of them refused with
`covered_recipe_not_selected`. The flywheel is the clearest case:

    brief   "Flywheel disc with a shrunk-on ring gear and a 6-bolt crankshaft flange;
             material: grey cast iron; machined; overall 320 x 320 x 28 mm."

    recipe  rcp-lattice-engine-flywheel-v1
            compatibility.part_family = "flywheel"
            compatibility.features    = ("annular_rim", "inertia_sized_web", "keyed_hub")
            parameters                = bore_diameter_mm, hub_outer_diameter_mm,
                                        keyway_depth_mm, keyway_width_mm,
                                        required_inertia_kg_m2, ...

`_obvious_family_matches` matched on the single word "flywheel" and the host then overrode
the model's explicit `raw_authoring` proposal. But the recipe builds a KEYED-HUB,
INERTIA-SIZED flywheel, and the brief describes a ring-gear-and-bolt-flange one. Nothing in
the brief claims a keyed hub, and nothing in it supplies `required_inertia_kg_m2`. The
recipe cannot build this part. It never could.

So the refusal was not protecting a good recipe from a lazy model. It was refusing a part on
the strength of one noun, and refusing produced nothing at all -- no source, no solid, no
measurement.

WHY THIS ONLY STARTED NOW. Under the closed five-word vocabulary the same part was briefed
"circular plate", no family matched, raw authoring stood, and that run published 182 of 311.
Naming the part is what reaches this predicate. The description change is working as
designed; this predicate is what it exposed.

THE RULE. A recipe covers a brief when its family is named AND every feature it declares
itself to need is evidenced in the brief. That is "this recipe can build this part", which
is what coverage was always supposed to mean. Both existing fences stand untouched: raw
authoring still requires `no_covered_recipe`, and that reason code is now TRUE when it is
given, rather than being routed around.
"""

from __future__ import annotations

from recipe_library.selection import (
    _covering_matches,
    discover_recipes,
    route_brief_selection,
)

RECIPES = discover_recipes("recipe_library.recipes")

# The brief the ungated description actually produced, verbatim from run 16.
RING_GEAR_FLYWHEEL = (
    "Flywheel disc with a shrunk-on ring gear and a 6-bolt crankshaft flange; "
    "material: grey cast iron; machined; overall 320 x 320 x 28 mm."
)

# The same family, described as the recipe actually builds it.
KEYED_HUB_FLYWHEEL = (
    "Flywheel with an annular rim, an inertia sized web and a keyed hub; "
    "material: grey cast iron; machined; overall 320 x 320 x 28 mm."
)

RAW_PROPOSAL = (
    '{"schema_version": "lattice.recipe-selection-proposal.v1", '
    '"action": "raw_authoring", "reason_code": "no_covered_recipe"}'
)


def test_a_family_word_alone_is_not_coverage():
    """The defect: one noun cost 8 parts their geometry."""

    matches = _covering_matches(RING_GEAR_FLYWHEEL, RECIPES)

    assert not matches, (
        "a recipe needing a keyed hub and a stated inertia still claims to cover a "
        f"ring-gear flywheel: {[m.record.recipe_id for m in matches]}"
    )


def test_a_brief_that_names_the_declared_features_is_still_covered():
    """The fence must keep working where it was right.

    Without this the fix is just deletion: a brief that genuinely describes what the
    recipe builds must still be caught skipping it.
    """

    matches = _covering_matches(KEYED_HUB_FLYWHEEL, RECIPES)

    assert [m.record.recipe_id for m in matches] == ["rcp-lattice-engine-flywheel-v1"]


def test_the_uncoverable_brief_reaches_raw_authoring():
    """The whole point: the part gets built instead of refused."""

    decision = route_brief_selection(RING_GEAR_FLYWHEEL, RAW_PROPOSAL)

    assert decision.disposition == "raw_authoring"
    assert decision.reason_code == "no_covered_recipe"


def test_skipping_a_recipe_that_does_fit_is_still_refused():
    """The fence, intact, on the case it was built for."""

    decision = route_brief_selection(KEYED_HUB_FLYWHEEL, RAW_PROPOSAL)

    assert decision.disposition == "not_attempted"
    assert decision.reason_code == "covered_recipe_not_selected"


def test_malformed_output_still_fails_closed():
    """'Invalid model output never falls through to raw authoring' is unchanged."""

    decision = route_brief_selection(RING_GEAR_FLYWHEEL, "not json at all")

    assert decision.disposition == "not_attempted"
    assert decision.reason_code == "invalid_selection_output"


def test_every_recipe_declares_the_features_this_rule_reads():
    """A rule reading a field nobody populates would silently disable the fence."""

    without = [
        recipe.record.recipe_id
        for recipe in RECIPES
        if not recipe.record.compatibility.features
    ]

    assert not without, f"recipes declaring no features: {without}"
