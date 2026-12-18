"""Refusals must name the claim they are about, and must be about a real gap.

Two of the three refusals measured on 2026-07-29 against parts whose geometry
verified correct are covered here, and each test asserts BOTH halves: that a part
with no evidence is still refused, and that a part whose evidence exists is not
refused for lacking it.

  A. `manufacturing declarations are absent, contradictory, or require evidence
     beyond declared material/process provenance` -- raised on a part whose only
     manufacturing-scoped requirement was a wall thickness a measurement PROVED.
  B. `candidate must declare at least one requirement rule` -- the constructor's
     error, reached because the path that enumerates the reasons was skipped.

The third, a requirement nominating `hole_pattern.hole_diameter_mm` on a part with
one bore, is a nomination defect rather than a gate defect and is covered in
`test_nominated_measurement_gate.py` and design-planner's
`test_typed_requirements.py`.
"""

from __future__ import annotations

from agent_orchestrator.generated_cad import (
    CheckStatus,
    GeneratedCadExecutor,
    _declares_material_or_process,
    _refuses_before_publication,
)


class _Record:
    def __init__(
        self,
        requirement_id,
        wording,
        threshold=None,
        *,
        declared=None,
        declared_kind=None,
    ):
        self.id = requirement_id
        self.original_wording = wording
        self.acceptance_threshold = threshold
        self.mandatory = True
        self.quantity_references = []
        self.verification_method = (
            "typed requirement measurement" if threshold else None
        )
        self.declared = declared
        self.declared_kind = declared_kind


class _Spec:
    def __init__(self, requirements):
        self.requirements = requirements
        self.parameters = []
        self.verification_criteria = []


class _State:
    def __init__(self, requirements):
        self.spec = _Spec(requirements)


class _Request:
    def __init__(self, brief):
        self.brief = brief


class _Candidate:
    def __init__(self, measured_facts):
        self.measured_facts = measured_facts
        self.project_runtime = None


_WALL_THICKNESS = {
    "kind": "feature_dimension",
    "measurement": "minimum_wall_thickness",
    "path": "scalar_measurements.minimum_wall_thickness_mm",
    "unit": "mm",
    "value": 1.8,
    "tolerance_mm": 0.05,
}
_SOLID_COUNT = {
    "kind": "solid_count",
    "measurement": "solid_count",
    "path": "solid_count",
    "unit": "count",
    "value": 1,
    "tolerance_mm": 0.0,
}
_FACTS = {
    "solid_count": 1,
    "scalar_measurements": {"minimum_wall_thickness_mm": 1.8},
}


def _checks(brief, records, facts=_FACTS, coverage_incomplete=False):
    checks, limitations, verifications, _coverage, _coverage_classes, _proven = (
        GeneratedCadExecutor._publication_checks(
            _Request(brief),
            _Candidate(facts),
            canonical_state=_State(records),
            verification_report=None,
            verification_coverage_incomplete=coverage_incomplete,
        )
    )
    return checks, limitations, verifications


def _manufacturing_limitations(limitations):
    return [
        item
        for item in limitations
        if "manufactur" in item or "material" in item or "process" in item
    ]


# --- A. the manufacturing declaration cohort ---------------------------------


def test_a_measured_wall_thickness_is_not_judged_as_a_manufacturing_declaration():
    """The refusal that started this: geometry proven, manufacturing "absent".

    `wall thickness` is in the manufacturing pattern, so the requirement lands in
    the manufacturing cohort. Its evidence is a MEASUREMENT, which the declared
    material/process contract can never accept -- so the part was refused for
    lacking a declaration nobody made, while its stronger evidence sat unused.
    """

    checks, limitations, _verifications = _checks(
        "a shell with a wall thickness of 1.8 mm",
        [_Record("r-wall", "The shell shall have a wall thickness of 1.8 mm.", _WALL_THICKNESS)],
    )
    # NOT_REQUIRED, not PASS: no material or process was declared, so there is
    # nothing to assert as verified. PASS here would be a claim about nothing.
    assert checks["manufacturing"] is CheckStatus.NOT_REQUIRED
    assert _manufacturing_limitations(limitations) == []


def test_a_solid_count_measurement_is_not_a_manufacturing_declaration():
    brief = (
        "Solid count equals 1. Material: aluminium. "
        "Manufacturing process: CNC machining."
    )
    checks, limitations, _verifications = _checks(
        brief,
        [
            _Record("r-solid", brief, _SOLID_COUNT),
            _Record(
                "r-material",
                "Material: aluminium. Manufacturing process: CNC machining.",
                declared="aluminium",
                declared_kind="material",
            ),
            _Record(
                "r-process",
                "Manufacturing process: CNC machining.",
                declared="CNC machining",
                declared_kind="process",
            ),
        ],
    )

    assert checks["manufacturing"] is CheckStatus.PASS
    assert not any("r-solid" in item for item in limitations), limitations


def test_a_real_material_declaration_still_has_to_be_supported():
    checks, limitations, _verifications = _checks(
        "machined from forged 4340 steel",
        [_Record("r-mat", "The part shall be machined from forged 4340 steel.")],
    )
    assert checks["manufacturing"] is CheckStatus.PASS
    assert _manufacturing_limitations(limitations) == []


def test_an_unsupportable_declaration_still_blocks_and_now_names_the_requirement():
    checks, limitations, _verifications = _checks(
        "manufactured from steel-backed aluminium-tin bearing alloy",
        [
            _Record(
                "r-alloy",
                "The shell shall be manufactured from steel-backed "
                "aluminium-tin bearing alloy.",
            )
        ],
    )
    assert checks["manufacturing"] is CheckStatus.UNSUPPORTED
    named = [item for item in limitations if "r-alloy" in item]
    assert any(
        item.startswith("manufacturing declarations are absent") for item in named
    ), named


def test_a_declaration_the_requirements_dropped_blocks_and_says_it_was_dropped():
    """The brief claims a process and no requirement carries it.

    Silently passing would publish a part whose stated process nobody recorded,
    let alone proved. The old message said "absent, contradictory, or require
    evidence beyond..." and left a reader to guess which; this one says the claim
    never reached a requirement.
    """

    checks, limitations, _verifications = _checks(
        "machined from forged 4340 steel",
        [_Record("r-len", "The part shall have an overall length of 420 mm.")],
    )
    assert checks["manufacturing"] is CheckStatus.UNSUPPORTED
    assert any(
        "no mandatory requirement records" in item for item in limitations
    ), limitations


def test_a_declaration_alongside_a_measured_dimension_is_still_held_to_its_contract():
    """Excluding measurement-proven requirements must not excuse the others."""

    checks, limitations, _verifications = _checks(
        "manufactured from bearing alloy, with a wall thickness of 1.8 mm",
        [
            _Record(
                "r-alloy",
                "The shell shall be manufactured from steel-backed "
                "aluminium-tin bearing alloy.",
            ),
            _Record(
                "r-wall",
                "The shell shall have a wall thickness of 1.8 mm.",
                _WALL_THICKNESS,
            ),
        ],
    )
    assert checks["manufacturing"] is CheckStatus.UNSUPPORTED
    assert any("r-alloy" in item for item in limitations), limitations
    # The measured requirement is not named as a manufacturing failure: it did not
    # fail, and it was never a declaration.
    assert not any(
        "r-wall" in item and item.startswith("manufacturing declarations")
        for item in limitations
    ), limitations


def test_an_unobserved_declaration_is_still_downgraded_rather_than_refused():
    """§64: a coverage gap stays visible and uncredited; the part publishes.

    Every non-PASS manufacturing outcome has always been softened by an incomplete
    coverage report, including the case where no requirement records the brief's
    claim. Naming a new gap must not quietly turn one of those into a refusal.
    """

    for brief, records in (
        # No requirement records the brief's process claim.
        ("machined from forged 4340 steel",
         [_Record("r-len", "The part shall have an overall length of 420 mm.")]),
        # A declaration exists and cannot be supported.
        ("manufactured from steel-backed aluminium-tin bearing alloy",
         [_Record("r-alloy", "The shell shall be manufactured from bearing alloy.")]),
    ):
        checks, limitations, _verifications = _checks(
            brief, records, coverage_incomplete=True
        )
        assert checks["manufacturing"] is not CheckStatus.UNSUPPORTED, brief
        assert any(
            "visible but uncredited" in item for item in limitations
        ), (brief, limitations)


def test_matching_the_manufacturing_pattern_is_not_declaring_a_material():
    """The predicate the exclusion rests on, tested on its own.

    If this ever answered True for pure geometry, no part with a wall thickness
    could publish. If it answered False for a real declaration, a process claim
    would leave unproven. Both directions matter.
    """

    assert not _declares_material_or_process(
        _Record("r", "The shell shall have a wall thickness of 1.8 mm.")
    )
    assert _declares_material_or_process(
        _Record("r", "The part shall be machined from forged 4340 steel.")
    )


def test_a_process_declared_inside_a_measured_requirement_still_blocks():
    """One requirement can carry both obligations, and only one evidence_type.

    "machined to a 1.8 mm wall thickness" states a dimension the host measures AND
    declares a process it cannot. The measurement is real and is credited on its
    own; it must not also excuse the process claim, or a declaration would be
    laundered by wording it next to a number.
    """

    checks, limitations, _verifications = _checks(
        "machined to a 1.8 mm wall thickness",
        [
            _Record(
                "r-mixed",
                "The part shall be machined to a 1.8 mm wall thickness.",
                _WALL_THICKNESS,
                declared="machined",
                declared_kind="process",
            )
        ],
    )
    assert checks["manufacturing"] is CheckStatus.UNSUPPORTED
    assert any("r-mixed" in item for item in limitations), limitations


# --- B. a candidate that would credit nothing --------------------------------


def test_no_supported_requirement_refuses_where_the_reasons_are_still_in_hand():
    """`PublicationCandidate` refuses an empty rule set whatever the status.

    So the only thing left to decide is which refusal the caller reads. Refusing
    here keeps the limitations; running on trades them for "candidate must declare
    at least one requirement rule".
    """

    assert _refuses_before_publication(
        blocking_checks=(), supported_verifications=()
    )
    # Zero mandatory requirements is the same empty rule set.
    assert _refuses_before_publication(
        blocking_checks=(), supported_verifications=[]
    )
    # A blocking check refuses even with evidence, as it always has.
    assert _refuses_before_publication(
        blocking_checks=(("manufacturing", CheckStatus.UNSUPPORTED),),
        supported_verifications=("r-wall",),
    )


def test_one_supported_requirement_and_no_blocking_check_proceeds():
    """The publishing path must stay open; this is not a stricter gate."""

    assert not _refuses_before_publication(
        blocking_checks=(), supported_verifications=("r-wall",)
    )


def test_a_part_with_no_supported_requirement_is_refused_with_its_reasons():
    """Refused either way; the question is whether the reasons survive.

    `PublicationCandidate` rejects an empty rule set with "candidate must declare
    at least one requirement rule", which names no requirement and no cause. The
    limitations assembled here are what a reader needs instead, and they only
    reach the caller if the capability-limit path is taken.
    """

    _checks_map, limitations, verifications = _checks(
        "a shell that shall withstand 500 N of bearing load",
        [_Record("r-load", "The shell shall withstand 500 N of bearing load.")],
    )
    assert not any(verification.supported for verification in verifications)
    # Every unsupported requirement contributes a named limitation, so the
    # capability-limit message is non-empty and traceable to a requirement id.
    assert any("r-load" in item for item in limitations), limitations


def test_one_supported_requirement_is_enough_to_stay_on_the_publishing_path():
    _checks_map, _limitations, verifications = _checks(
        "a shell with a wall thickness of 1.8 mm that shall withstand 500 N",
        [
            _Record("r-load", "The shell shall withstand 500 N of bearing load."),
            _Record(
                "r-wall",
                "The shell shall have a wall thickness of 1.8 mm.",
                _WALL_THICKNESS,
            ),
        ],
    )
    supported = [item.requirement_id for item in verifications if item.supported]
    assert supported == ["r-wall"]


def test_an_unnominated_manufacturing_requirement_is_not_silently_satisfied():
    """The case the declaration-scope narrowing could have dropped.

    A mandatory requirement can match the manufacturing pattern, declare no
    material or process, and nominate no measurement. It is then in neither the
    proven set nor the declaration cohort, so nothing judges it. The old code
    kept such a requirement in the declaration cohort precisely because nothing
    else would, and narrowing the cohort must not turn "nobody checked" into a
    clean manufacturing verdict.

    PASS is the outcome under test. NOT_REQUIRED asserts nothing was verified,
    which is honest. PASS asserts a declaration nobody made against a
    requirement nobody checked.
    """

    brief = "The housing shall have a wall thickness of 1.8 mm. Material: aluminium."
    checks, _limitations, _verifications = _checks(
        brief,
        [
            # Manufacturing-scoped wording, no nomination, no declaration.
            _Record("r-unjudged", "The housing shall have a wall thickness of 1.8 mm."),
        ],
    )

    assert checks.get("manufacturing") is not CheckStatus.PASS, (
        "a mandatory manufacturing-scoped requirement that nominates no "
        "measurement and declares nothing was reported as a passing "
        "manufacturing verdict; nothing judged it"
    )
