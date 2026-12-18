"""Deterministic manufacturing inference and declared-evidence evaluation."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

from design_state.manufacturing import (
    DECLARED_FROM_BRIEF_METHOD,
    DECLARED_MATERIAL_PROCESS_SCOPE,
    PROCESS_MANUFACTURABILITY_SCOPE,
    PROCESS_MIN_WALL_MM,
    DeclarationProvenance,
    ManufacturingDeclaration,
    ManufacturingEvidenceAssertion,
    ManufacturingEvidenceReport,
    ManufacturingProcess,
)

ProcessInferenceStatus = Literal["explicit", "ambiguous", "unspecified"]


@dataclass(frozen=True, slots=True)
class ManufacturingProcessInference:
    process: ManufacturingProcess
    status: ProcessInferenceStatus
    evidence: tuple[str, ...] = ()

    @property
    def message(self) -> str:
        if self.status == "explicit":
            return f"Manufacturing process inferred as {self.process} from explicit brief language."
        if self.status == "ambiguous":
            return "The brief names more than one manufacturing process."
        return "The brief does not state a manufacturing process."


_PROCESS_PATTERNS: tuple[tuple[ManufacturingProcess, tuple[re.Pattern[str], ...]], ...] = (
    (
        "FDM",
        (
            re.compile(r"\bfdm\b", re.IGNORECASE),
            re.compile(r"\bfused[ -]deposition(?:[ -]model(?:ing|ling))?\b", re.IGNORECASE),
            re.compile(
                r"\bfilament(?:[ -]based)?[ -](?:3d[ -])?print(?:ed|ing)?\b",
                re.IGNORECASE,
            ),
        ),
    ),
    (
        "SLA",
        (
            re.compile(r"\bsla\b", re.IGNORECASE),
            re.compile(r"\bstereolithograph(?:y|ic)\b", re.IGNORECASE),
            re.compile(r"\bresin[ -](?:3d[ -])?print(?:ed|ing)?\b", re.IGNORECASE),
        ),
    ),
    (
        "CNC",
        (
            re.compile(r"\bcnc\b", re.IGNORECASE),
            re.compile(r"\bmachin(?:e|ed|ing)\b", re.IGNORECASE),
            re.compile(r"\bmill(?:ed|ing)?\b", re.IGNORECASE),
            re.compile(r"\bturn(?:ed|ing)\b", re.IGNORECASE),
            re.compile(r"\blathe[ -](?:cut|machined|turned)\b", re.IGNORECASE),
        ),
    ),
    (
        "sheet",
        (
            re.compile(r"\bsheet[ -]metal\b", re.IGNORECASE),
            re.compile(r"\blaser[ -]cut\s+(?:and\s+)?bent\b", re.IGNORECASE),
            re.compile(r"\bpress[ -]brake\b", re.IGNORECASE),
        ),
    ),
    (
        "injection_molded",
        (
            re.compile(r"\binjection[ -]mold(?:ed|ing)?\b", re.IGNORECASE),
            re.compile(r"\binjection[ -]mould(?:ed|ing)?\b", re.IGNORECASE),
        ),
    ),
    (
        "none",
        (
            re.compile(r"\bno manufacturing process\b", re.IGNORECASE),
            re.compile(r"\bconcept geometry only\b", re.IGNORECASE),
        ),
    ),
)

_DECLARATION_VALUE = r"[a-z0-9][a-z0-9 +./()_%'\-]{0,79}?"
_DECLARATION_TERMINATOR = r"(?=\s*(?:[,;.\n]|$|\b(?:and|for|having|using|with)\b))"
_MATERIAL_DECLARATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        rf"\bmaterial\s*(?::|=|\bis\b|\bshall\s+be\b|\bspecified\s+as\b)\s*"
        rf"(?P<value>{_DECLARATION_VALUE}){_DECLARATION_TERMINATOR}",
        re.IGNORECASE,
    ),
    re.compile(
        # turned and milled were absent, and they are the two most common processes in the
        # retained fleet: every shaft, bushing, collar and spacer states one of them.
        # Measured 2026-08-05, 22 unbound material assertions had the material present in
        # their hash-bound source_text and a declaration carrying process only.
        rf"\b(?:made|machined|manufactured|printed|formed|turned|milled|cut|ground"
        rf"|fabricated|extruded|moulded|molded|welded)\s+"
        rf"(?:from|of|in|using)\s+(?P<value>{_DECLARATION_VALUE})"
        rf"{_DECLARATION_TERMINATOR}",
        re.IGNORECASE,
    ),
    re.compile(
        rf"\b(?:make|machine|manufacture|print|form)\b[^.;\n]{{0,80}}?\b"
        rf"(?:from|out\s+of|using)\s+(?P<value>{_DECLARATION_VALUE})"
        rf"{_DECLARATION_TERMINATOR}",
        re.IGNORECASE,
    ),
    re.compile(
        # A PREPOSITION IS NEVER A MATERIAL.
        #
        # This takes whatever token follows the process word, and "cast from aluminium"
        # made that token `from`, so the parser produced material_family='from'. An
        # invented material is worse than a missing one: a missing material refuses, while
        # `material:from` would bind as verified against a hash-bound declaration.
        #
        # The pattern stays, because these process words genuinely name materials --
        # "cast iron", "cast aluminium", "billet aluminium". Only the prepositions are
        # excluded, so a following "from"/"of"/"out" falls through to the verb pattern
        # above, which knows how to read the material after it.
        r"\b(?:forg(?:ed|ing)|cast(?:ing)?|billet)\s+"
        r"(?!(?:from|of|in|out|using|to|with)\b)"
        r"(?P<value>[a-z0-9][a-z0-9+./()_%'\-]{0,79})(?=\s+[a-z0-9])",
        re.IGNORECASE,
    ),
)
_SOURCE_FORM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("forged", re.compile(r"\bforg(?:ed|ing)\b", re.IGNORECASE)),
    ("cast", re.compile(r"\bcast(?:ing)?\b", re.IGNORECASE)),
    ("billet", re.compile(r"\bbillet\b", re.IGNORECASE)),
)
# An alloy designation, with its temper when one is stated.
#
# The temper used to be mandatory here, and that quietly decided whether a material
# could be verified at all. The family is isolated by removing this match from the
# declared value, so a designation the pattern could not see was never removed and
# the family was never isolated. Measured 2026-08-01 by running the real parser:
#
#     "material: 6061-T6 aluminium"   -> alloy 6061, temper T6, family 'aluminium'
#     "material: 4140 steel"          -> no match,             family '4140 steel'
#     "material: 304 stainless steel" -> no match,             family '304 stainless steel'
#
# One declaration raises both a full-value claim and a bare family claim, and claims
# bind by exact slug equality, so the first case satisfied `material:aluminium` and
# `material:6061-t6-aluminium` while the others satisfied only their full value and
# left `material:steel` unbindable. On a live bench that was the whole difference
# between a furniture run reaching 6/6 verification passes and a gearbox run reaching
# 1 pass against 5 failures, all five carrying `material:steel not_attempted`.
#
# Three through five digits, because designations include 304, 4140, and 52100. This
# pattern is only ever applied to the declared material value, never to the brief, so a
# bare number here is an alloy designation rather than a dimension. The boundary after
# the designation prevents 52100 from being silently truncated to 5210.
#
# The temper group stays, and stays captured when present -- it is a real field on
# ManufacturingDeclaration and is offered as a binding candidate. Only its being
# REQUIRED was wrong.
_ALLOY_DESIGNATION = re.compile(
    r"\b(?P<alloy>[1-9][0-9]{2,4})\b(?:[- ](?P<temper>T[0-9]+)\b)?",
    re.IGNORECASE,
)


def infer_manufacturing_process(brief: str) -> ManufacturingProcessInference:
    """Infer only an explicitly named process; never infer from object or material."""

    if not isinstance(brief, str) or not brief.strip() or "\x00" in brief:
        return ManufacturingProcessInference("unknown", "unspecified")

    matches: dict[ManufacturingProcess, list[str]] = {}
    for process, patterns in _PROCESS_PATTERNS:
        evidence = {
            match.group(0).strip() for pattern in patterns for match in pattern.finditer(brief)
        }
        if evidence:
            matches[process] = sorted(evidence, key=lambda item: (item.casefold(), item))

    if not matches:
        return ManufacturingProcessInference("unknown", "unspecified")
    if len(matches) > 1:
        evidence = tuple(
            f"{process}: {term}" for process in sorted(matches) for term in matches[process]
        )
        return ManufacturingProcessInference("unknown", "ambiguous", evidence)

    process = next(iter(matches))
    return ManufacturingProcessInference(process, "explicit", tuple(matches[process]))


def _extract_declaration(
    brief: str,
    *,
    declared_by: str,
    declared_material: str | None = None,
    structured_declaration_kind: str | None = None,
) -> tuple[ManufacturingDeclaration | None, DeclarationProvenance | None]:
    if not isinstance(brief, str) or not brief.strip() or "\x00" in brief:
        return None, None
    if not isinstance(declared_by, str) or not declared_by.strip():
        raise ValueError("declared manufacturing evidence requires a declarer")
    if declared_material is not None and (
        not isinstance(declared_material, str)
        or not declared_material.strip()
        or "\x00" in declared_material
    ):
        raise ValueError("structured material declaration must be non-empty and valid")

    matched: list[tuple[int, str]] = []
    candidate_material_matches = (
        ()
        if declared_material is not None or structured_declaration_kind is not None
        else tuple(
            match
            for pattern in _MATERIAL_DECLARATION_PATTERNS
            for match in pattern.finditer(brief)
        )
    )
    material_matches = tuple(
        match
        for match in candidate_material_matches
        if not any(
            other is not match
            and other.start() <= match.start()
            and other.end() >= match.end()
            for other in candidate_material_matches
        )
    )
    material_family: str | None = None
    material_match: re.Match[str] | None = None
    if declared_material is not None:
        # The typed planner has already identified this value as the material
        # declaration. Parse its alloy and family fields directly; reparsing the
        # wording would make a model's choice depend on an accidental sentence form.
        material_family = " ".join(declared_material.split())
        matched.append((0, material_family))
    elif len(material_matches) == 1:
        material_match = material_matches[0]
        material_family = " ".join(material_match.group("value").split())
        matched.append((material_match.start(), material_match.group(0).strip()))

    source_form: str | None = None
    for form, pattern in _SOURCE_FORM_PATTERNS:
        form_matches = tuple(pattern.finditer(brief))
        if not form_matches:
            continue
        if source_form is not None and source_form != form:
            return None, None
        source_form = form
        matched.extend((item.start(), item.group(0)) for item in form_matches)

    alloy: str | None = None
    temper: str | None = None
    if material_family is not None:
        # The value exactly AS DECLARED, recorded before the qualifiers are stripped
        # off below.
        #
        # WHY THIS EXISTS
        # A claim binds to a declaration by exact slug equality against the parsed
        # fields and the matched text. Measured 2026-08-01 on a real bench brief
        # declaring "material: 6061-T6 aluminium", every candidate missed the claim
        # `6061-t6-aluminium`:
        #
        #     material_family 'aluminium'                -> aluminium
        #     alloy '6061'                               -> 6061
        #     temper 'T6'                                -> t6
        #     matched 'material: 6061-T6 aluminium'      -> material-6061-t6-aluminium
        #
        # The last one misses by the declaration keyword alone. The declared value
        # itself was computed here and then narrowed to the family at the bottom of
        # this block, so the one string that answers the claim was the one string
        # never carried. Every graded material -- 6061-T6 aluminium, 304 stainless
        # steel, 4140 steel -- was therefore unable to satisfy its own declaration,
        # which is what held publication at zero after the split-clause defect was
        # fixed.
        #
        # This narrows nothing and loosens nothing: matching stays exact slug
        # equality, so a brief declaring 6061-T6 aluminium still cannot satisfy a
        # claim for 7075-T6 aluminium. It only stops the keyword from hiding the
        # value the brief actually stated.
        material_value_start = (
            material_match.start("value") if material_match is not None else 0
        )
        matched.append((material_value_start, material_family))
        alloy_match = _ALLOY_DESIGNATION.search(material_family)
        if alloy_match is not None:
            alloy = alloy_match.group("alloy")
            # Present only when the declaration stated one. A missing temper is an
            # absent fact, not an empty one, so it stays None rather than becoming "".
            matched_temper = alloy_match.group("temper")
            temper = matched_temper.upper() if matched_temper else None
            matched.append((material_value_start, alloy_match.group(0)))

        material_without_qualifiers = material_family
        if source_form is not None:
            source_pattern = next(
                pattern for form, pattern in _SOURCE_FORM_PATTERNS if form == source_form
            )
            material_without_qualifiers = source_pattern.sub(
                "", material_without_qualifiers, count=1
            )
        if alloy_match is not None:
            material_without_qualifiers = _ALLOY_DESIGNATION.sub(
                "", material_without_qualifiers, count=1
            )
        material_without_qualifiers = " ".join(material_without_qualifiers.split())
        if material_without_qualifiers:
            material_family = material_without_qualifiers

    process_inference = infer_manufacturing_process(brief)
    process = process_inference.process if process_inference.status == "explicit" else "unknown"
    for term in process_inference.evidence:
        match = re.search(re.escape(term), brief, re.IGNORECASE)
        matched.append((match.start() if match is not None else len(brief), term))

    if material_family is None and source_form is None and process == "unknown":
        return None, None
    declaration = ManufacturingDeclaration(
        material_family=material_family,
        alloy=alloy,
        temper=temper,
        source_form=source_form,
        process=process,
    )
    exact_matches = tuple(
        text
        for _, text in sorted(
            set(matched),
            key=lambda item: (item[0], item[1].casefold(), item[1]),
        )
    )
    provenance = DeclarationProvenance(
        declared_by=declared_by,
        source_text=brief,
        matched_text=exact_matches,
    )
    return declaration, provenance


def _consistency_problem(
    declaration: ManufacturingDeclaration,
    derived_process: ManufacturingProcess,
) -> str | None:
    if derived_process == "unknown":
        return None
    if declaration.process != "unknown" and declaration.process != derived_process:
        return (
            f"brief declares process {declaration.process}, but the derived process is "
            f"{derived_process}"
        )
    if declaration.source_form == "forged" and derived_process in {
        "FDM",
        "SLA",
        "sheet",
        "injection_molded",
    }:
        return f"declared forged stock contradicts derived process {derived_process}"
    return None


def evaluate_declared_manufacturing_evidence(
    brief: str,
    *,
    declared_by: str,
    derived_process: ManufacturingProcess,
    observed_min_wall_mm: float | None = None,
    declared_material: str | None = None,
    structured_declaration_kind: str | None = None,
) -> ManufacturingEvidenceReport:
    """Capture declarations, check process consistency, and preserve scope separation.

    ``declared_material`` is the typed planner's validated host fact. When present it
    is authoritative for the material fields; the brief remains the context for an
    independently stated process and is not reclassified for material wording.
    ``structured_declaration_kind`` suppresses prose material capture for a typed
    process or treatment declaration, so a non-material value cannot acquire a second
    material claim from the surrounding brief.
    """

    declaration, provenance = _extract_declaration(
        brief,
        declared_by=declared_by,
        declared_material=declared_material,
        structured_declaration_kind=structured_declaration_kind,
    )
    assertions: list[ManufacturingEvidenceAssertion] = []
    if declaration is None or declaration.material_family is None:
        assertions.append(
            ManufacturingEvidenceAssertion(
                assertion_id="material_declaration",
                status="not_attempted",
                evidence_scope=DECLARED_MATERIAL_PROCESS_SCOPE,
                method_class=DECLARED_FROM_BRIEF_METHOD,
                message=(
                    "Material declaration capture was not attempted because the brief does not "
                    "contain exactly one bounded explicit declaration; missing quantity: material."
                ),
                details={"declared_by": declared_by, "missing_quantity": "material"},
            )
        )
    else:
        assert provenance is not None
        assertions.append(
            ManufacturingEvidenceAssertion(
                assertion_id="material_declaration",
                status="verified_correct",
                evidence_scope=DECLARED_MATERIAL_PROCESS_SCOPE,
                method_class=DECLARED_FROM_BRIEF_METHOD,
                message=(
                    "The material declaration was captured from the brief; this verifies "
                    "the declaration exists, not the physical material."
                ),
                details={
                    "alloy": declaration.alloy,
                    "declared_by": provenance.declared_by,
                    "material_family": declaration.material_family,
                    "source_form": declaration.source_form,
                    "source_sha256": provenance.source_sha256,
                    "temper": declaration.temper,
                },
            )
        )

    if declaration is None or (
        declaration.process == "unknown" and declaration.source_form is None
    ):
        assertions.append(
            ManufacturingEvidenceAssertion(
                assertion_id="process_declaration",
                status="not_verifiable",
                evidence_scope=DECLARED_MATERIAL_PROCESS_SCOPE,
                method_class=DECLARED_FROM_BRIEF_METHOD,
                message="The brief contains no explicit manufacturing-process declaration.",
            )
        )
    else:
        assert provenance is not None
        assertions.append(
            ManufacturingEvidenceAssertion(
                assertion_id="process_declaration",
                status="verified_correct",
                evidence_scope=DECLARED_MATERIAL_PROCESS_SCOPE,
                method_class=DECLARED_FROM_BRIEF_METHOD,
                message=(
                    "The process declaration was captured from the brief; this verifies "
                    "the declaration exists, not that manufacturing occurred."
                ),
                details={
                    "declared_process": declaration.process,
                    "source_form": declaration.source_form,
                    "source_sha256": provenance.source_sha256,
                },
            )
        )

    consistency_problem = (
        None if declaration is None else _consistency_problem(declaration, derived_process)
    )
    if declaration is None or derived_process == "unknown":
        consistency_status = "not_verifiable"
        consistency_message = (
            "Material/process consistency requires both a declaration and a derived process."
        )
    elif consistency_problem is not None:
        consistency_status = "verified_wrong"
        consistency_message = consistency_problem
    else:
        consistency_status = "verified_correct"
        consistency_message = (
            "The declared material/process is consistent with the derived manufacturing process."
        )
    assertions.append(
        ManufacturingEvidenceAssertion(
            assertion_id="material_process_consistency",
            status=consistency_status,
            evidence_scope=DECLARED_MATERIAL_PROCESS_SCOPE,
            method_class="checked_declaration_against_derived_process",
            message=consistency_message,
            details={"derived_process": derived_process},
        )
    )

    process_for_wall = (
        declaration.process
        if declaration is not None and declaration.process != "unknown"
        else derived_process
    )
    threshold = PROCESS_MIN_WALL_MM.get(process_for_wall)
    if declaration is None or derived_process == "unknown":
        wall_status = "not_verifiable"
        wall_message = (
            "Minimum-wall evaluation requires a manufacturing declaration and derived process."
        )
    elif consistency_problem is not None:
        wall_status = "not_attempted"
        wall_message = "Minimum-wall evaluation was not run against a contradictory process."
    elif threshold is None:
        wall_status = "not_verifiable"
        wall_message = f"No governed minimum-wall baseline exists for process {process_for_wall}."
    elif observed_min_wall_mm is None:
        wall_status = "not_attempted"
        wall_message = "No measured minimum wall was supplied for process evaluation."
    else:
        if (
            isinstance(observed_min_wall_mm, bool)
            or not isinstance(observed_min_wall_mm, (int, float))
            or not math.isfinite(float(observed_min_wall_mm))
            or float(observed_min_wall_mm) < 0.0
        ):
            raise ValueError("observed minimum wall must be a finite non-negative number")
        wall_status = (
            "verified_correct" if float(observed_min_wall_mm) >= threshold else "verified_wrong"
        )
        wall_message = (
            f"Measured minimum wall {float(observed_min_wall_mm):g} mm evaluated against "
            f"the declared-process baseline {threshold:g} mm for {process_for_wall}."
        )
    assertions.append(
        ManufacturingEvidenceAssertion(
            assertion_id="process_minimum_wall",
            status=wall_status,
            evidence_scope=PROCESS_MANUFACTURABILITY_SCOPE,
            method_class="measured_wall_against_declared_process_baseline",
            message=wall_message,
            details={
                "derived_process": derived_process,
                "observed_min_wall_mm": observed_min_wall_mm,
                "process": process_for_wall,
                "required_min_wall_mm": threshold,
            },
        )
    )
    return ManufacturingEvidenceReport(
        declaration=declaration,
        provenance=provenance,
        assertions=tuple(assertions),
    )


__all__ = [
    "ManufacturingProcess",
    "ManufacturingProcessInference",
    "ProcessInferenceStatus",
    "evaluate_declared_manufacturing_evidence",
    "infer_manufacturing_process",
]
