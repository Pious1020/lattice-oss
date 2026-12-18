"""The decomposition must be told that a part joined to nothing cannot be assembled.

Measured 2026-08-06 on the unseen Geneva indexer, run 9:

    20 pieces, 7 declared part-to-part pairs
    parts_without_declared_interface: 11 of 20
        base mounting fastener x3, bronze sleeve bearing, driver shaft feather key x2, ...
    assembly_verification: verified_wrong -- 27 of 37 pairs, 24 of them on pairs never
                           planned to touch

Eleven of twenty parts were joined to nothing, and they are fasteners, a bearing and keys --
parts whose entire purpose is to BE a joint. A pose is derived only where a joint is
DECLARED, so every one of those eleven kept a model proposal, and the overlaps landed exactly
there.

THE PROMPT ALREADY ASKS FOR THIS, in a form the model does not comply with:

    "Add an interface node for each pair of parts that actually touch or transmit load or
     motion."

That is a rule about PAIRS, and its failure mode is invisible from inside: a model can add
several interfaces, satisfy the sentence as it reads it, and still leave half the parts
untouched. The same requirement stated over PARTS is checkable by the writer as it works --
walk your part nodes, find any that appear in no interface -- and it is the exact quantity
the host now measures on every verdict.

NO SEMANTICS AND NO HARDCODING. This says nothing about fasteners, bearings or keys, and
names no part family. It is a property of the graph: a node with no edge. That is what makes
it safe to state as a rule rather than a list.

STATED AS ALMOST-ALWAYS, NOT ALWAYS. A spare, a shim, a loose cover or a packaged accessory
legitimately touches nothing. The host counts and reports rather than refusing, and the
prompt should ask with the same honesty -- a rule the model must sometimes break teaches it
to ignore the rule.
"""

from __future__ import annotations

from design_planner import universal_prompt


def _prompt_text() -> str:
    """Every instruction this module sends, read from the module source.

    Not a module constant: the pair sentence and the part sentence live in different
    strings, and picking one of them tested nothing about the other. A prompt IS text, so
    the file is the artifact to assert against here.
    """

    import pathlib

    return pathlib.Path(universal_prompt.__file__).read_text()


def test_the_rule_is_stated_over_parts_not_only_pairs():
    """A pair rule cannot be self-checked; a part rule can."""

    text = _prompt_text().casefold()

    assert "every part" in text and "interface" in text, (
        "the decomposition is never told that a part must appear in an interface"
    )


def test_the_consequence_is_stated():
    """A rule without its reason is one the model trades away under pressure."""

    text = _prompt_text().casefold()

    assert "assembl" in text and "no interface" in text


def test_the_existing_pair_instruction_survives():
    """The pair rule is right and specific; this adds to it rather than replacing it."""

    text = _prompt_text()

    # Whitespace-normalised: the sentence wraps mid-phrase in the source, and asserting on
    # the unwrapped form tested the line width rather than the instruction.
    assert "Add an interface node for each pair of parts" in " ".join(text.split())


def test_no_part_family_is_named_by_the_rule():
    """NO semantics, NO hardcoding. It is a graph property, not a list of things."""

    text = _prompt_text().casefold()
    start = text.index("every part")
    clause = text[start : start + 400]

    for word in ("fastener", "bearing", "key", "bolt", "washer", "circlip"):
        assert word not in clause, f"the rule names a part family: {word}"
