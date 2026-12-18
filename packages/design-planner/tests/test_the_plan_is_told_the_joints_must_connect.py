"""A mechanism described as several unconnected groups cannot be placed from its geometry.

Measured 2026-08-06 on the unseen Geneva indexer, run 10 -- the first run where every part
carried a declared joint:

    parts 17, declared pairs 14
    connected components: 7   sizes [11, 1, 1, 1, 1, 1, 1]

Every part was joined to something and the graph still fell into seven pieces. A Geneva
indexer is ONE mechanism: the crank drives the pin, the pin drives the star wheel, the star
wheel turns the output shaft, the locking disc holds it between steps, and every bearing,
key and fastener ties into that chain. Seven groups is not a description of it.

WHY IT DECIDES WHAT CAN BE PLACED. A pose is derived by chaining from an anchor, so
derivation reaches exactly one component at a time and every other component needs its own
anchor from the model. Six extra guesses is six chances to put a part through another, and 24
of that run's 27 overlaps were on pairs never planned to touch.

`e7a437c83` asked for coverage -- every part in some interface -- and got it. Coverage is not
connection. The stronger property is the one a mechanism actually has: follow the joints from
any part and you reach every other part.

STATED AS A CHECK THE WRITER CAN RUN, like the coverage rule before it: start anywhere, walk
the interfaces, see whether you reach everything. That is checkable while writing, needs no
geometry, and is the same quantity the host measures on the verdict.

NO SEMANTICS, NO HARDCODING: it names no part family and describes a property of the graph.
A test asserts no family word appears in the rule.
"""

from __future__ import annotations

import pathlib

from design_planner import universal_prompt


def _prompt_text() -> str:
    return pathlib.Path(universal_prompt.__file__).read_text()


def test_the_connection_rule_is_stated():
    """Coverage was asked for and delivered. Connection is the property that was missing."""

    text = " ".join(_prompt_text().split()).casefold()

    assert "reach every other part" in text or "connected" in text, (
        "the plan is never told its joints must form one connected mechanism"
    )


def test_the_check_is_one_the_writer_can_run():
    """A rule the model cannot self-check is a rule it cannot comply with."""

    text = " ".join(_prompt_text().split()).casefold()

    assert "follow" in text or "walk" in text


def test_the_coverage_rule_survives():
    """Connection is added to coverage, not swapped for it."""

    text = " ".join(_prompt_text().split())

    assert "Add an interface node for each pair of parts" in text
    assert "every part node" in text


def test_no_part_family_is_named():
    """NO semantics, NO hardcoding: a graph property, not a list of things."""

    text = " ".join(_prompt_text().split()).casefold()
    start = text.index("reach every other part") if "reach every other part" in text else 0
    clause = text[max(0, start - 300) : start + 300]

    for word in ("fastener", "bearing", "circlip", "washer", "bolt"):
        assert word not in clause, f"the rule names a part family: {word}"
