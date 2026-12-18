"""A brief may state its material in more than one grammar, and 52100 is not 5210.

Measured across every retained `part_ir.json`: 110 of 511 material assertions were unbound, and
96 of those occurred in runs that DID carry verified-correct declared_material_process
assertions. The most frequent unbound keys were `material:steel` 37,
`material:6061-t6-aluminium` 18, `material:aluminium` 15, `material:stainless` 9,
`material:4140-steel` 6 and `material:52100-bearing-steel` 4.

Two separate parser limits contributed, and both are in the declaration extractor rather than
in the binder that earlier work fixed.

GRAMMAR. `_MATERIAL_DECLARATION_PATTERNS` recognised `material:`, `material =` and
`material is`, but not the two forms the corpus actually uses most:

    "Material shall be 4140 steel."
    "Material specified as 52100 bearing steel."

DESIGNATION WIDTH. `_ALLOY_DESIGNATION` matched three or four digits with no closing boundary,
so `52100` matched as `5210` and the trailing `0` was left in the family. Bearing steels are
five digits; 304 and 316 are three; 4140 and 6061 are four.

The boundary matters as much as the width. Without `\\b` after the designation a five-digit
alloy is silently truncated to a four-digit one that names a DIFFERENT material, which is worse
than not matching at all.

SCOPE, and why widening the digit run is safe. `_ALLOY_DESIGNATION` is applied only to the
extracted material value at `manufacturing.py:277` and `:295`, never to the brief. Verified by
reading both call sites. A bare number reaching it is therefore an alloy designation and not a
dimension, so admitting five digits cannot swallow a millimetre value.

This does NOT change which context a requirement is evaluated against. A declaring requirement
is still evaluated against the WHOLE brief, because a material clause alone yields no process
and a process clause alone yields no material;
`test_a_requirement_that_does_declare_still_sees_the_whole_brief` guards that and must keep
passing.
"""

from __future__ import annotations

import pytest

pytest.importorskip("cadquery")

from agent_orchestrator.manufacturing import _extract_declaration  # noqa: E402


def _declaration(brief: str):
    declaration, _provenance = _extract_declaration(brief, declared_by="requirement:test")
    return declaration


@pytest.mark.parametrize(
    ("brief", "family", "alloy"),
    [
        ("a plate. Material shall be 4140 steel.", "steel", "4140"),
        ("a race. Material specified as 52100 bearing steel.", "bearing steel", "52100"),
        ("a sleeve machined from 304 stainless steel", "stainless steel", "304"),
        ("a block machined from 6061-T6 aluminium", "aluminium", "6061"),
    ],
)
def test_a_declaration_is_read_from_the_grammar_the_brief_uses(
    brief: str, family: str, alloy: str
) -> None:
    declaration = _declaration(brief)
    assert declaration is not None, f"no declaration parsed from {brief!r}"
    assert declaration.material_family == family, (
        f"family {declaration.material_family!r} from {brief!r}"
    )
    assert declaration.alloy == alloy, f"alloy {declaration.alloy!r} from {brief!r}"


def test_a_five_digit_designation_is_not_truncated() -> None:
    """THE BOUNDARY. 5210 names a different steel from 52100, so a silent truncation is worse
    than no match: it would credit a claim about a material the part is not made of."""

    declaration = _declaration("a race. Material specified as 52100 bearing steel.")
    assert declaration is not None
    assert declaration.alloy == "52100", f"got {declaration.alloy!r}, truncated"
    assert "0" not in (declaration.material_family or "").replace("bearing steel", ""), (
        f"a digit was left stranded in the family: {declaration.material_family!r}"
    )


def test_a_temper_still_binds_when_present() -> None:
    """The temper group was already correct and must survive the width change."""

    declaration = _declaration("a block machined from 6061-T6 aluminium")
    assert declaration is not None
    assert declaration.temper == "T6"


def test_a_brief_with_no_material_declares_none() -> None:
    """NARROWNESS. Widening the grammar must not invent a material nobody stated -- an
    invented fact must not become an obligation."""

    declaration = _declaration("a plate 80 x 60 x 10 mm with four 6 mm holes")
    assert declaration is None or declaration.material_family is None, (
        f"a material was invented from a brief that states none: {declaration!r}"
    )
