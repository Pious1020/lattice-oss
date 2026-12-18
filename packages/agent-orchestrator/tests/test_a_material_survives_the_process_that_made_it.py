"""A brief that says how the part was made must still say what it is made of.

Measured across every retained `part_ir.json` after tonight's binder work: 76 material
assertions remain unbound, and the second-largest class is 22 assertions where the material IS
present in the hash-bound `source_text` -- for example "turned from 6061-T6 aluminium" -- while
the emitted declaration carried `process=CNC` with `material_family`, `alloy` and `temper` all
null. The binder refused correctly. The material was lost before it ever reached the binder.

Probing the real extractor shows why:

    "a block machined from 6061-T6 aluminium"    family='aluminium'
    "an end cap turned from 6061-T6 aluminium"   family=None
    "a plate milled from mild steel"             family=None
    "a bushing turned from bronze"               family=None
    "a bracket cast from aluminium"              family='from'

The process-verb list is `made|machined|manufactured|printed|formed`. `turned` and `milled` are
absent, and they are the two most common processes in the retained fleet -- every shaft,
bushing, collar and spacer tonight was "turned from" or "milled from".

THE SECOND DEFECT IS WORSE THAN THE FIRST
-----------------------------------------
`"cast from aluminium"` yields `family='from'`. The forged/cast/billet pattern takes whatever
token follows the process word, and here that token is a preposition. An invented material is
not a missing material: it is a claim about a substance that does not exist, and it would bind
`material:from` as verified against a hash-bound declaration.

That pattern exists for a real reason and must keep working: "cast iron" and "cast aluminium"
are materials whose name includes the process word, and "billet aluminium" states a source
form. Chesterton's fence -- the fix excludes prepositions, not the pattern.
"""

from __future__ import annotations

import pytest

pytest.importorskip("cadquery")

from agent_orchestrator.manufacturing import _extract_declaration  # noqa: E402


def _family(brief: str) -> str | None:
    declaration, _provenance = _extract_declaration(brief, declared_by="requirement:test")
    return None if declaration is None else declaration.material_family


@pytest.mark.parametrize(
    ("brief", "family"),
    [
        ("an end cap turned from 6061-T6 aluminium", "aluminium"),
        ("a plate milled from mild steel", "mild steel"),
        ("a bushing turned from bronze", "bronze"),
        ("a shaft turned from 304 stainless steel", "stainless steel"),
        ("a block machined from 6061-T6 aluminium", "aluminium"),
    ],
)
def test_the_common_processes_do_not_lose_the_material(brief: str, family: str) -> None:
    """turned and milled are the two most common processes in the retained fleet."""

    assert _family(brief) == family, f"{brief!r} gave {_family(brief)!r}"


def test_a_preposition_is_never_a_material() -> None:
    """THE INVENTED-FACT GUARD, and it matters more than the parametrized cases.

    A missing material is a refusal. An invented one is a false claim bound to a hash.
    """

    assert _family("a bracket cast from aluminium") != "from", (
        "the material was read as the preposition 'from', which would bind material:from as "
        "verified against a hash-bound declaration"
    )
    assert _family("a housing forged from steel") != "from"
    assert _family("a plate cut from billet") != "from"


def test_a_process_word_that_names_a_material_still_works() -> None:
    """CHESTERTON. The forged/cast/billet pattern exists because these name materials."""

    assert _family("a housing cast iron body") == "iron"
    assert _family("a bracket billet aluminium plate") == "aluminium"


def test_a_brief_with_no_material_still_declares_none() -> None:
    """NARROWNESS. Widening the verbs must not invent a material nobody stated."""

    assert _family("a plate 80 x 60 x 10 mm with four 6 mm holes") is None
    assert _family("a part turned to a 20 mm diameter") is None
