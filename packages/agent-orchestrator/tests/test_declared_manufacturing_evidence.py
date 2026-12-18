from __future__ import annotations

import pytest

from agent_orchestrator.manufacturing import evaluate_declared_manufacturing_evidence
from design_state.manufacturing import (
    DECLARED_FROM_BRIEF_METHOD,
    DECLARED_MATERIAL_PROCESS_SCOPE,
    PROCESS_MANUFACTURABILITY_SCOPE,
)


def _assertion(report, assertion_id: str):
    return next(item for item in report.assertions if item.assertion_id == assertion_id)


def test_material_and_process_are_declared_with_exact_brief_provenance() -> None:
    brief = "Create a piston machined from forged aluminium 2618-T61."

    report = evaluate_declared_manufacturing_evidence(
        brief,
        declared_by="user:acceptance-brief",
        derived_process="CNC",
        observed_min_wall_mm=1.2,
    )
    serialized = report.to_dict()

    assert serialized["declaration"] == {
        "alloy": "2618",
        "material_family": "aluminium",
        "process": "CNC",
        "source_form": "forged",
        "temper": "T61",
    }
    assert serialized["provenance"]["declared_by"] == "user:acceptance-brief"
    assert serialized["provenance"]["source_text"] == brief
    assert serialized["provenance"]["source_sha256"]
    assert set(serialized["counts_by_scope"]) == {
        DECLARED_MATERIAL_PROCESS_SCOPE,
        PROCESS_MANUFACTURABILITY_SCOPE,
    }
    assert serialized["counts_by_scope"][DECLARED_MATERIAL_PROCESS_SCOPE] == {
        "verified_wrong": 0,
        "not_attempted": 0,
        "not_verifiable": 0,
        "verified_correct": 3,
    }
    declaration = _assertion(report, "material_declaration")
    assert declaration.status == "verified_correct"
    assert declaration.method_class == DECLARED_FROM_BRIEF_METHOD
    assert "not the physical material" in declaration.message
    assert "measur" not in declaration.method_class
    assert "nominal_closure" not in serialized


def test_never_seen_explicit_material_produces_valid_declared_evidence() -> None:
    brief = (
        "FDM-print an FRC robot gearbox bracket; "
        "material: Zylon-Ceramic lattice composite."
    )

    report = evaluate_declared_manufacturing_evidence(
        brief,
        declared_by="user:frc-gearbox-brief",
        derived_process="FDM",
        observed_min_wall_mm=2.4,
    )
    serialized = report.to_dict()

    assert serialized["declaration"] == {
        "alloy": None,
        "material_family": "Zylon-Ceramic lattice composite",
        "process": "FDM",
        "source_form": None,
        "temper": None,
    }
    material = _assertion(report, "material_declaration")
    assert material.status == "verified_correct"
    assert material.method_class == DECLARED_FROM_BRIEF_METHOD
    assert material.details["material_family"] == "Zylon-Ceramic lattice composite"
    assert "not the physical material" in material.message
    assert "material: Zylon-Ceramic lattice composite" in report.provenance.matched_text


def test_multiple_material_declarations_fail_closed() -> None:
    report = evaluate_declared_manufacturing_evidence(
        "FDM bracket; material: first composite; material: second composite.",
        declared_by="user:ambiguous-material-brief",
        derived_process="FDM",
    )

    material = _assertion(report, "material_declaration")
    assert material.status == "not_attempted"
    assert material.details["missing_quantity"] == "material"
    assert report.declaration is not None
    assert report.declaration.material_family is None


@pytest.mark.parametrize("value", ["x" * 81, "valid<script>"])
def test_material_declaration_value_must_be_bounded_and_sane(value: str) -> None:
    report = evaluate_declared_manufacturing_evidence(
        f"FDM bracket; material: {value}.",
        declared_by="user:invalid-material-brief",
        derived_process="FDM",
    )

    material = _assertion(report, "material_declaration")
    assert material.status == "not_attempted"
    assert material.details["missing_quantity"] == "material"


def test_declared_material_contradicting_derived_process_is_verified_wrong() -> None:
    report = evaluate_declared_manufacturing_evidence(
        "Create a piston machined from forged aluminium.",
        declared_by="user:contradiction-fixture",
        derived_process="FDM",
        observed_min_wall_mm=2.0,
    )

    consistency = _assertion(report, "material_process_consistency")
    assert consistency.status == "verified_wrong"
    assert "declares process CNC" in consistency.message
    assert report.status_by_scope[DECLARED_MATERIAL_PROCESS_SCOPE] == "verified_wrong"
    wall = _assertion(report, "process_minimum_wall")
    assert wall.status == "not_attempted"
    assert "contradictory process" in wall.message


def test_absent_material_declaration_is_not_attempted_and_names_quantity() -> None:
    report = evaluate_declared_manufacturing_evidence(
        "Create a piston with three ring grooves.",
        declared_by="user:geometry-only-brief",
        derived_process="CNC",
        observed_min_wall_mm=2.0,
    )

    assert report.declaration is None
    assert report.provenance is None
    material = _assertion(report, "material_declaration")
    assert material.status == "not_attempted"
    assert material.details["missing_quantity"] == "material"
    assert "missing quantity: material" in material.message
    assert _assertion(report, "process_declaration").status == "not_verifiable"
    assert _assertion(report, "material_process_consistency").status == "not_verifiable"
    assert report.status_by_scope[DECLARED_MATERIAL_PROCESS_SCOPE] == "not_attempted"


def test_minimum_wall_runs_against_the_declared_cnc_process() -> None:
    report = evaluate_declared_manufacturing_evidence(
        "Machine the piston from forged aluminium.",
        declared_by="user:thin-wall-fixture",
        derived_process="CNC",
        observed_min_wall_mm=0.8,
    )

    wall = _assertion(report, "process_minimum_wall")
    assert wall.status == "verified_wrong"
    assert wall.evidence_scope == PROCESS_MANUFACTURABILITY_SCOPE
    assert wall.details["process"] == "CNC"
    assert wall.details["required_min_wall_mm"] == 1.0
    assert wall.details["observed_min_wall_mm"] == 0.8
    assert report.status_by_scope[PROCESS_MANUFACTURABILITY_SCOPE] == "verified_wrong"


def test_declared_evidence_contract_rejects_measured_method_laundering() -> None:
    from design_state.manufacturing import ManufacturingEvidenceAssertion

    with pytest.raises(ValueError, match="cannot use a measured method"):
        ManufacturingEvidenceAssertion(
            assertion_id="material_declaration",
            status="verified_correct",
            evidence_scope=DECLARED_MATERIAL_PROCESS_SCOPE,
            method_class="measured_material_from_geometry",
            message="invalid",
        )

    with pytest.raises(ValueError, match="unsupported manufacturing evidence verdict"):
        ManufacturingEvidenceAssertion(
            assertion_id="material_declaration",
            status="pass",  # type: ignore[arg-type]
            evidence_scope=DECLARED_MATERIAL_PROCESS_SCOPE,
            method_class=DECLARED_FROM_BRIEF_METHOD,
            message="legacy vocabulary must fail closed",
        )


# ---------------------------------------------------------------------------
# A graded material has to be able to satisfy its own declaration.
#
# A semantic property claim binds by exact slug equality against the parsed
# declaration fields and the matched text. Measured 2026-08-01 on a real bench
# brief declaring "material: 6061-T6 aluminium", every candidate missed the claim
# `6061-t6-aluminium`:
#
#     material_family 'aluminium'           -> aluminium
#     alloy '6061'                          -> 6061
#     temper 'T6'                           -> t6
#     matched 'material: 6061-T6 aluminium' -> material-6061-t6-aluminium
#
# The last misses by the declaration keyword alone. The declared value itself was
# computed and then narrowed to the family, so the one string that answers the claim
# was never carried. Every graded material in the bench suite is affected, and the
# result was `material:6061-t6-aluminium = not_attempted` blocking publication even
# after the split-clause defect was fixed.
# ---------------------------------------------------------------------------


def _declaration_candidates(brief: str):
    """The strings a semantic claim is allowed to bind against, as the verifier sees them."""

    from agent_orchestrator.manufacturing import _extract_declaration

    declaration, provenance = _extract_declaration(brief, declared_by="requirement:test")
    assert declaration is not None and provenance is not None
    return [
        declaration.material_family,
        declaration.alloy,
        declaration.temper,
        *provenance.matched_text,
    ]


@pytest.mark.parametrize(
    ("claim", "brief"),
    [
        ("6061-T6 aluminium", "block; material: 6061-T6 aluminium; milled."),
        ("aluminium", "block; material: 6061-T6 aluminium; milled."),
        ("304 stainless steel", "block; material: 304 stainless steel; machined."),
        ("4140 steel", "block; material: 4140 steel; machined."),
        # The family-level claim, which needs the alloy designation stripped. Before
        # the designation was recognised without a temper these two could not bind,
        # and they are the difference between a gearbox run reaching 1 verification
        # pass against 5 failures and reaching all six.
        ("steel", "shaft; material: 4140 steel; turned."),
        ("stainless steel", "ring; material: 304 stainless steel; machined."),
        ("grey cast iron", "block; material: grey cast iron; cast."),
        ("ABS", "block; material: ABS; injection molded."),
    ],
)
def test_a_declared_material_satisfies_a_claim_for_exactly_what_was_declared(
    claim: str, brief: str
) -> None:
    from agent_orchestrator.cad_verification import _semantic_value_matches

    candidates = _declaration_candidates(brief)
    assert any(_semantic_value_matches(claim, candidate) for candidate in candidates), (
        f"{claim!r} did not bind against {candidates!r}"
    )


@pytest.mark.parametrize(
    ("claim", "brief"),
    [
        # A different grade is a different material. This is the direction that must
        # never be loosened -- carrying the declared value must not become a licence
        # to match on a shared substring.
        ("7075-T6 aluminium", "block; material: 6061-T6 aluminium; milled."),
        ("316 stainless steel", "block; material: 304 stainless steel; machined."),
        # Isolating the family must not make one designation answer for another.
        ("4340 steel", "shaft; material: 4140 steel; turned."),
        ("316 stainless steel", "ring; material: 304 stainless steel; machined."),
        ("titanium", "block; material: 6061-T6 aluminium; milled."),
    ],
)
def test_a_declared_material_does_not_satisfy_a_claim_for_a_different_one(
    claim: str, brief: str
) -> None:
    from agent_orchestrator.cad_verification import _semantic_value_matches

    candidates = _declaration_candidates(brief)
    assert not any(_semantic_value_matches(claim, candidate) for candidate in candidates), (
        f"{claim!r} wrongly bound against {candidates!r}"
    )


@pytest.mark.parametrize(
    ("brief", "family", "alloy", "temper"),
    [
        ("block; material: 6061-T6 aluminium; milled.", "aluminium", "6061", "T6"),
        ("shaft; material: 4140 steel; turned.", "steel", "4140", None),
        ("ring; material: 304 stainless steel; machined.", "stainless steel", "304", None),
        ("blk; material: ABS; injection molded.", "ABS", None, None),
    ],
)
def test_the_alloy_designation_is_isolated_and_the_temper_survives(
    brief: str, family: str, alloy: str | None, temper: str | None
) -> None:
    """The family has to be separable from its designation, with or without a temper.

    A missing temper is an absent fact rather than an empty one, so it stays None. This
    pins it because the temper is a real binding candidate, and making the designation
    match without a temper is exactly the kind of change that silently drops one.
    """

    from agent_orchestrator.manufacturing import _extract_declaration

    declaration, _ = _extract_declaration(brief, declared_by="requirement:test")
    assert declaration is not None
    assert declaration.material_family == family
    assert declaration.alloy == alloy
    assert declaration.temper == temper


# ---------------------------------------------------------------------------
# End to end, through the requirement derivation the publication gate actually uses.
#
# The earlier tests in this file stop at `_semantic_value_matches`. That is not the
# consumer. A brief can pass every one of them and still be refused, because
# `derive_acknowledged_gap_requirements` raises one obligation per known material
# word AND one for the declared value, and the gate needs every one of them
# satisfied. Asserting the matcher while the gate still fails is precisely the
# "measurement added, consumer unread" trap this project keeps rediscovering, and
# these tests exist so that cannot happen again here.
# ---------------------------------------------------------------------------


def _material_obligations_all_bind(brief: str) -> dict[str, bool]:
    """Every material obligation the gate raises, and whether the declaration pays it."""

    from agent_orchestrator.cad_verification import (
        derive_acknowledged_gap_requirements,
        _semantic_value_matches,
    )
    from agent_orchestrator.manufacturing import _extract_declaration

    declaration, provenance = _extract_declaration(brief, declared_by="requirement:test")
    assert declaration is not None and provenance is not None
    candidates = [
        declaration.material_family,
        declaration.alloy,
        declaration.temper,
        *provenance.matched_text,
    ]
    requirements = derive_acknowledged_gap_requirements(brief)
    assert requirements, "the brief raised no acknowledged-gap requirement at all"
    return {
        key: any(_semantic_value_matches(key.split(":", 1)[1], c) for c in candidates)
        for key in sorted(requirements[0].expected)
        if key.startswith("material:")
    }


@pytest.mark.parametrize(
    "brief",
    [
        # The five materials the benched cohort actually declared. A two-word family
        # used to owe obligations its own declaration could never pay: 304 stainless
        # steel raised material:stainless and material:steel separately, and neither
        # can bind when the family is the whole phrase.
        "shaft; material: 4140 steel; turned; overall 20 x 20 x 140 mm.",
        "ring; material: 304 stainless steel; machined; overall 42 x 42 x 12 mm.",
        "block; material: 6061-T6 aluminium; milled; overall 50 x 50 x 725 mm.",
        "seal; material: PTFE; machined; overall 10 x 10 x 2 mm.",
        "panel; material: particle board; milled; overall 100 x 100 x 18 mm.",
    ],
)
def test_a_declared_material_pays_every_obligation_the_gate_raises(brief: str) -> None:
    results = _material_obligations_all_bind(brief)
    assert all(results.values()), f"unpaid obligations for {brief!r}: {results}"


def test_a_material_named_outside_a_declaration_still_blocks() -> None:
    """The escape hatch stays shut, and this is the direction that must never relax.

    Dropping the bare-token obligations that a declaration already speaks for must not
    also drop the ones it does not. A material word appearing anywhere the allocator
    did not declare it is exactly the claim nothing has established, and the gate has
    to keep refusing it.
    """

    results = _material_obligations_all_bind(
        "steel bracket; material: 6061-T6 aluminium; milled; overall 50 x 50 x 20 mm."
    )

    assert results["material:6061-t6-aluminium"] is True
    assert results["material:steel"] is False
    assert not all(results.values())


# ---------------------------------------------------------------------------
# Capture uses the whole brief. Attribution does not.
#
# A part's material and process live in different clauses, so evaluating one clause
# can never hold both, and the declaration context is therefore the whole brief.
# But whether a PARTICULAR requirement declares anything is a property of its own
# wording. Conflating the two credited a requirement that declares nothing:
# a clause reading "draft angle at least 2 degrees" came back with
# material_declaration, process_declaration and material_process_consistency all
# verified_correct under declared_material_process, on the strength of a material
# stated somewhere else in the brief entirely.
#
# That was a regression introduced while fixing the per-clause defect, and it is the
# direction that matters: evidence must be about the requirement it supports.
# ---------------------------------------------------------------------------


_MIXED_BRIEF = (
    "block; 6 planar face count; draft angle at least 2 degrees; "
    "material: 6061-T6 aluminium; milled; overall 50 x 50 x 725 mm."
)


class _Requirement:
    """The smallest record the verification path reads."""

    def __init__(self, wording: str, requirement_id: str) -> None:
        self.original_wording = wording
        self.id = requirement_id
        self.mandatory = True

    def __getattr__(self, name: str):  # pragma: no cover - absent fields read as None
        return None


def test_a_requirement_that_declares_nothing_is_not_credited_with_a_declaration() -> None:
    from agent_orchestrator import generated_cad

    record = _Requirement("draft angle at least 2 degrees", "requirement-declares-nothing")

    assert generated_cad._declares_material_or_process(record) is False

    verification = generated_cad._generated_requirement_verification(
        record, declaration_context=_MIXED_BRIEF
    )

    assert verification.supported is False
    assert verification.evidence_type != "declared_material_process"


def test_a_requirement_that_does_declare_still_sees_the_whole_brief() -> None:
    """The per-clause defect must stay fixed; this is the half that had to keep working.

    The material clause alone yields no process, and the process clause alone yields no
    material, so a declaring requirement has to be evaluated against the whole brief or
    material_declaration returns to not_attempted for every part.
    """

    from agent_orchestrator import generated_cad

    record = _Requirement("material: 6061-T6 aluminium", "requirement-declares-material")

    assert generated_cad._declares_material_or_process(record) is True

    report = generated_cad._declared_manufacturing_report(
        record, declaration_context=_MIXED_BRIEF
    )
    statuses = {
        assertion["assertion_id"]: assertion["status"]
        for assertion in report["assertions"]
    }

    assert statuses["material_declaration"] == "verified_correct"
    assert statuses["process_declaration"] == "verified_correct"
    assert statuses["material_process_consistency"] == "verified_correct"


def test_typed_declaration_replaces_material_prose_at_manufacturing_seam() -> None:
    from agent_orchestrator import generated_cad

    record = _Requirement("material: 7075-T6 aluminium", "requirement-typed-material")
    record.declared = "6061-T6 aluminium"
    record.declared_kind = "material"

    report = generated_cad._declared_manufacturing_report(
        record,
        declaration_context="Create a part and mill it.",
    )
    declaration = report["declaration"]
    assert declaration["alloy"] == "6061"
    assert declaration["material_family"] == "aluminium"
    assert report["provenance"]["matched_text"]
    assert "7075" not in " ".join(report["provenance"]["matched_text"])
    assert report["counts_by_scope"][DECLARED_MATERIAL_PROCESS_SCOPE]["verified_correct"] == 3


@pytest.mark.parametrize(
    ("kind", "wording", "declared"),
    [
        ("process", "process: milled", "milled"),
        ("treatment", "treatment: anodised", "anodised"),
    ],
)
def test_nonmaterial_typed_declarations_never_become_material(
    kind: str,
    wording: str,
    declared: str,
) -> None:
    from agent_orchestrator import generated_cad

    record = _Requirement(wording, f"requirement-{kind}")
    record.declared = declared
    record.declared_kind = kind

    report = generated_cad._declared_manufacturing_report(
        record,
        declaration_context="Create a part and mill it.",
    )
    assert report["declaration"]["material_family"] is None
    material = next(
        assertion
        for assertion in report["assertions"]
        if assertion["assertion_id"] == "material_declaration"
    )
    assert material["status"] == "not_attempted"
    assert declared not in report["provenance"]["matched_text"]


def test_structured_material_declaration_is_authoritative_and_exact() -> None:
    """Typed material survives without classifying a second material from prose."""

    from agent_orchestrator.cad_verification import _semantic_value_matches
    from agent_orchestrator.manufacturing import _extract_declaration

    declaration, provenance = _extract_declaration(
        "Create a part and mill it.",
        declared_by="requirement:material",
        declared_material="6061-T6 aluminium",
    )
    assert declaration is not None and provenance is not None
    candidates = [
        declaration.material_family,
        declaration.alloy,
        declaration.temper,
        *provenance.matched_text,
    ]
    assert any(_semantic_value_matches("6061-T6 aluminium", candidate) for candidate in candidates)
    assert not any(_semantic_value_matches("7075-T6 aluminium", candidate) for candidate in candidates)


