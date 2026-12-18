"""A material claim must bind to a declaration that actually states it.

Measured 2026-08-05 across every retained `part_ir.json`:

    material assertion outcomes   verified_correct 401   not_attempted 110   (21.5% unbound)

    of the 110 unbound, 96 occurred in runs that DID carry verified-correct
    declared_material_process assertions. Only 14 had none at all.

So in 96 cases a valid, hash-bound declaration existed and the claim still did not bind. The
most frequent unbound keys show why:

    material:steel                 37
    material:6061-t6-aluminium     18
    material:aluminium             15
    material:stainless              9
    material:8620-alloy-steel       6

`derive_acknowledged_gap_requirements` slugs phrases out of the BRIEF, so one phrase such as
"8620 alloy steel" yields the keys `8620-alloy-steel`, `alloy` and `steel`. The declaration
carries NORMALISED structured fields -- `material_family`, `alloy`, `temper`. The two were
compared with exact slug equality in `_semantic_value_matches`, so they agreed only when the
brief happened to name the family exactly and in the same word order.

Observed live on three runs of ONE unchanged brief, "machined from 6061-T6 aluminium":

    cap3   declaration material_family "aluminium"        material:aluminium verified_correct
    cap4   declaration material_family "aluminium alloy"  material:aluminium not_attempted
    clamp  declaration material_family "aluminum alloy"   material:aluminium not_attempted

Whether a correct part credits its own material was a coin flip on the model's normalisation.

THE RULE
--------
A claim binds when every token of the claim is covered by the tokens the declaration itself
carries. This is subset, not intersection, and the asymmetry is the point:

    claim "steel"           declaration "stainless steel"   BINDS -- stainless steel is steel
    claim "stainless steel" declaration "steel"             DOES NOT -- plain steel is not
                                                            evidence of stainless
    claim "aluminium"       declaration "aluminium alloy"   BINDS
    claim "aluminium"       declaration "8620 alloy steel"  DOES NOT

No synonym table, no spelling equivalence, no prose classifier: the claim's tokens are
compared against the declaration's own tokens. The host still never decides what a material
IS. It only checks whether the transported declaration mentions what the claim asserts.

This deliberately does NOT make "aluminum" match "aluminium". That is an orthographic variant
and equating them needs a vocabulary decision this change does not make; the corpus evidence
above shows the dominant cause is compound phrases, not spelling.
"""

from __future__ import annotations

import hashlib

import pytest

pytest.importorskip("cadquery")

from agent_orchestrator.cad_verification import (
    DECLARED_MANUFACTURING_EVIDENCE_KEY,
    _DECLARED_MANUFACTURING_EVIDENCE_SCHEMA,
    _declaration_evidence_for_semantic_assertion,
    _semantic_value_matches,
)
from design_state.manufacturing import (
    DECLARED_FROM_BRIEF_METHOD,
    DECLARED_MATERIAL_PROCESS_SCOPE,
)


def test_a_compound_brief_phrase_binds_to_its_structured_declaration() -> None:
    """`material:8620-alloy-steel` against a declaration carrying those very tokens."""

    assert _semantic_value_matches("8620 alloy steel", "8620 alloy steel")
    assert _semantic_value_matches("alloy", "8620 alloy steel"), (
        "the claim 'alloy' is not bound by a declaration that says '8620 alloy steel'"
    )
    assert _semantic_value_matches("steel", "8620 alloy steel"), (
        "the claim 'steel' is not bound by a declaration that says '8620 alloy steel'"
    )


def test_the_live_coin_flip_binds_either_way() -> None:
    """The same brief produced all three of these declarations on three runs."""

    for declared in ("aluminium", "aluminium alloy"):
        assert _semantic_value_matches("aluminium", declared), (
            f"claim 'aluminium' did not bind to declaration {declared!r}, so whether a correct "
            "part credits its own material depends on how the model normalised the phrase"
        )


def test_stainless_steel_satisfies_a_steel_claim_but_not_the_reverse() -> None:
    """THE ASYMMETRY GUARD, and it is the reason this is a subset test.

    Binding a narrower claim to a broader declaration would credit a property nobody declared,
    which is a false green in the one place the system exists to prevent one.
    """

    assert _semantic_value_matches("steel", "stainless steel")
    assert not _semantic_value_matches("stainless steel", "steel"), (
        "a plain steel declaration was accepted as evidence for a stainless steel claim"
    )


def test_an_unrelated_material_never_binds() -> None:
    """The check that makes the whole thing worth having."""

    assert not _semantic_value_matches("aluminium", "8620 alloy steel")
    assert not _semantic_value_matches("steel", "aluminium alloy")
    assert not _semantic_value_matches("titanium", "aluminium")


def _transported(source_text: str, declaration: dict) -> dict:
    """One hash-bound declaration document, shaped like the retained artifacts.

    Copied from the structure of a real `part_ir.json` rather than invented, so this exercises
    the contract the binder actually validates: schema, records, declaration, provenance whose
    source_sha256 is the digest of source_text, and a backing assertion carrying the right
    evidence scope and method class.
    """

    return {
        DECLARED_MANUFACTURING_EVIDENCE_KEY: {
            "schema": _DECLARED_MANUFACTURING_EVIDENCE_SCHEMA,
            "records": [
                {
                    "declaration": declaration,
                    "provenance": {
                        "declared_by": "requirement:requirement-test",
                        "source_kind": "brief",
                        "source_text": source_text,
                        "source_sha256": hashlib.sha256(
                            source_text.encode("utf-8")
                        ).hexdigest(),
                        "matched_text": [],
                        "backing_assertion_id": "material_declaration",
                    },
                    "assertions": [
                        {
                            "assertion_id": "material_declaration",
                            "status": "verified_correct",
                            "evidence_scope": DECLARED_MATERIAL_PROCESS_SCOPE,
                            "method_class": DECLARED_FROM_BRIEF_METHOD,
                            "message": "captured from the brief",
                            "details": {
                                **declaration,
                                "declared_by": "requirement:requirement-test",
                                "source_sha256": hashlib.sha256(
                                    source_text.encode("utf-8")
                                ).hexdigest(),
                            },
                        }
                    ],
                }
            ],
        }
    }


def test_a_claim_spread_across_several_declaration_fields_binds() -> None:
    """`material:6061-t6-aluminium` is 18 of the 110 unbound assertions.

    Its tokens live in three separate structured fields -- material_family "aluminium", alloy
    "6061", temper "T6" -- and the binder compares candidates ONE AT A TIME, so no single field
    carries them all.

    This drives `_declaration_evidence_for_semantic_assertion` rather than the token helper. An
    earlier version of this test called the helper directly and PASSED with the joint candidate
    removed from the binder entirely -- the change was inert and the test could not see it.
    """

    brief = "a bracket machined from 6061-T6 aluminium"
    actual = _transported(
        brief,
        {
            "material_family": "aluminium",
            "alloy": "6061",
            "temper": "T6",
            "source_form": None,
            "process": "CNC",
        },
    )
    status, evidence = _declaration_evidence_for_semantic_assertion(
        "material:6061-t6-aluminium", actual
    )
    assert status == "verified_correct", (
        "a claim naming the alloy, temper and family did not bind to a declaration carrying "
        f"exactly those three values; got {status} because {evidence.get('reason')!r}"
    )


def test_an_unrelated_claim_does_not_bind_to_the_joined_declaration() -> None:
    """Joining the fields must not turn the declaration into a wildcard."""

    brief = "a bracket machined from 6061-T6 aluminium"
    actual = _transported(
        brief,
        {"material_family": "aluminium", "alloy": "6061", "temper": "T6"},
    )
    status, _evidence = _declaration_evidence_for_semantic_assertion(
        "material:titanium", actual
    )
    assert status == "not_attempted", (
        f"an unrelated material bound to the joined declaration text; got {status}"
    )


def test_one_element_spelled_two_ways_is_one_material() -> None:
    """Measured three separate times on live runs of briefs saying "aluminium".

    The model normalised material_family to "aluminium", then "aluminium alloy", then
    "aluminum alloy", and most recently a cable clamp declared

        {"alloy": "6061", "material_family": "aluminum", "temper": "T6", "process": "CNC"}
        matched_text ["6061-T6", "6061-T6 aluminum", "machined"]

    against a claim keyed `material:aluminium` from the brief's own spelling. The declaration
    states the claim; it spells it the American way.

    This is ORTHOGRAPHY, not semantics. "aluminium" and "aluminum" are two spellings of one
    element name, so equating them decides no engineering fact -- unlike, say, treating
    "steel" and "stainless steel" as the same, which the asymmetry guard above forbids. The
    pair is added because it was measured, not because a synonym table seemed useful; anything
    further should be added the same way, on evidence.
    """

    assert _semantic_value_matches("aluminium", "6061-T6 aluminum")
    assert _semantic_value_matches("aluminum", "6061-T6 aluminium")
    assert _semantic_value_matches("aluminium", "aluminum alloy")
    assert not _semantic_value_matches("aluminium", "8620 alloy steel"), (
        "normalising spelling must not make unrelated materials match"
    )


def test_the_clamp_declaration_binds_end_to_end() -> None:
    """Drives the binder with the exact declaration the failing run produced."""

    brief = "a cable clamp machined from 6061-T6 aluminium"
    actual = _transported(
        brief,
        {
            "alloy": "6061",
            "material_family": "aluminum",
            "process": "CNC",
            "source_form": None,
            "temper": "T6",
        },
    )
    status, evidence = _declaration_evidence_for_semantic_assertion(
        "material:aluminium", actual
    )
    assert status == "verified_correct", (
        "the part declared 6061-T6 aluminum and claimed aluminium, and the two did not bind; "
        f"got {status} because {evidence.get('reason')!r}"
    )


def test_a_non_string_or_empty_candidate_never_binds() -> None:
    """Unchanged from the original contract; pinned so the rewrite cannot loosen it."""

    assert not _semantic_value_matches("aluminium", None)
    assert not _semantic_value_matches("aluminium", "")
    assert not _semantic_value_matches("aluminium", "   ")
    assert not _semantic_value_matches("aluminium", 6061)


def test_an_empty_claim_does_not_bind_to_everything() -> None:
    """A subset test has one classic failure mode: the empty set is a subset of anything.

    Without this, a claim that slugs to nothing would be credited by every declaration.
    """

    assert not _semantic_value_matches("", "aluminium alloy")
    assert not _semantic_value_matches("   ", "aluminium alloy")
    assert not _semantic_value_matches("-", "aluminium alloy")
