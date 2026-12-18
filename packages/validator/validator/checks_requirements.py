"""Requirement coverage and assumption validation checks."""

from __future__ import annotations

from typing import Iterable, Mapping

from design_state import Entity, Requirement, Assumption, ValidationResult


def _get_entities_list(entities: Iterable[Entity] | Mapping[str, Entity]) -> list[Entity]:
    """Helper to handle entities as list, dict, or general iterable/mapping."""
    if isinstance(entities, Mapping):
        return list(entities.values())
    return list(entities)


def chk_requirement_coverage(
    entities: Iterable[Entity] | Mapping[str, Entity],
    results_so_far: list[ValidationResult],
    state_version: str | None = None,
) -> list[ValidationResult]:
    """Every active Requirement with verified_by check names must be backed by
    PASSING targeted evidence.

    A Requirement is covered only if at least one of its verified_by checks
    produced a result whose status is "pass". A check that ran but FAILED does
    NOT count as coverage — otherwise a failed wall/interface check would still
    mark its requirement satisfied (advisor: coverage counted check-name presence,
    not passing evidence). The covering result ids are recorded as evidence and
    the state_version is stamped so coverage is traceable to a specific state.

    If covered: passing ValidationResult carrying evidence.
    If NOT covered:
      - verifiable requirement (unverifiable=False): hard fail.
      - unverifiable requirement (unverifiable=True): soft warn.
    """
    out: list[ValidationResult] = []

    # Extract all Requirement entities
    requirements: list[Requirement] = []
    for ent in _get_entities_list(entities):
        if isinstance(ent, Requirement):
            requirements.append(ent)
        elif getattr(ent, "type", None) == "requirement" and isinstance(ent, Requirement):
            requirements.append(ent)

    for req in requirements:
        if req.status != "active":
            continue
        if not req.verified_by:
            continue

        evidence = []
        covered_by_checks = set()
        for c in req.verified_by:
            for res in results_so_far:
                if res.check == c and res.status == "pass":
                    if not req.applies_to:
                        evidence.append(
                            {
                                "kind": "validation_result",
                                "check": c,
                                "result_id": res.id,
                                "matched_target": None,
                            }
                        )
                        covered_by_checks.add(c)
                    else:
                        matched_val = None
                        for val in res.target.values():
                            if val in req.applies_to:
                                matched_val = val
                                break
                        if matched_val is not None:
                            evidence.append(
                                {
                                    "kind": "validation_result",
                                    "check": c,
                                    "result_id": res.id,
                                    "matched_target": matched_val,
                                }
                            )
                            covered_by_checks.add(c)

        covered_by = [c for c in req.verified_by if c in covered_by_checks]
        has_covered = len(covered_by) > 0

        if has_covered:
            out.append(
                ValidationResult(
                    id="vr-pending",
                    check="chk-requirement-coverage",
                    severity="soft" if req.unverifiable else "hard",
                    status="pass",
                    target={"requirement": req.id},
                    state_version=state_version,
                    evidence=evidence,
                    measured={
                        "verified_by": req.verified_by,
                        "covered_by": covered_by,
                    },
                    message=f"Requirement {req.id} verified by passing {', '.join(covered_by)}",
                )
            )
        else:
            if req.unverifiable:
                out.append(
                    ValidationResult(
                        id="vr-pending",
                        check="chk-requirement-coverage",
                        severity="soft",
                        status="warn",
                        target={"requirement": req.id},
                        state_version=state_version,
                        measured={
                            "verified_by": req.verified_by,
                            "covered_by": [],
                        },
                        message=f"Requirement {req.id} is unverifiable but has verified_by checks configured: {req.verified_by}",
                    )
                )
            else:
                out.append(
                    ValidationResult(
                        id="vr-pending",
                        check="chk-requirement-coverage",
                        severity="hard",
                        status="fail",
                        target={"requirement": req.id},
                        state_version=state_version,
                        measured={
                            "verified_by": req.verified_by,
                            "covered_by": [],
                        },
                        message=f"Requirement {req.id} has no PASSING validation results for verified_by checks: {req.verified_by}",
                        suggested_fix=f"Make one of these checks pass: {req.verified_by}",
                    )
                )

    return out


def chk_assumptions_confirmed(
    entities: Iterable[Entity] | Mapping[str, Entity],
) -> list[ValidationResult]:
    """Soft warn listing unconfirmed Assumptions.

    For every Assumption in entities:
      - If status is 'unconfirmed': returns soft warning (severity=soft, status=warn).
      - If status is 'confirmed': returns passing result (severity=soft, status=pass).
      - If status is 'rejected': returns status='skip' or pass.
    """
    out: list[ValidationResult] = []

    # Extract all Assumption entities
    assumptions: list[Assumption] = []
    for ent in _get_entities_list(entities):
        if isinstance(ent, Assumption):
            assumptions.append(ent)
        elif getattr(ent, "type", None) == "assumption" and isinstance(ent, Assumption):
            assumptions.append(ent)

    for ass in assumptions:
        if ass.status == "unconfirmed":
            out.append(
                ValidationResult(
                    id="vr-pending",
                    check="chk-assumptions-confirmed",
                    severity="soft",
                    status="warn",
                    target={"assumption": ass.id},
                    measured={"status": ass.status},
                    message=f"Assumption {ass.id} is unconfirmed: '{ass.text}'",
                )
            )
        elif ass.status == "confirmed":
            out.append(
                ValidationResult(
                    id="vr-pending",
                    check="chk-assumptions-confirmed",
                    severity="soft",
                    status="pass",
                    target={"assumption": ass.id},
                    measured={"status": ass.status},
                    message=f"Assumption {ass.id} is confirmed: '{ass.text}'",
                )
            )
        elif ass.status == "rejected":
            out.append(
                ValidationResult(
                    id="vr-pending",
                    check="chk-assumptions-confirmed",
                    severity="soft",
                    status="skip",
                    target={"assumption": ass.id},
                    measured={"status": ass.status},
                    message=f"Assumption {ass.id} is rejected: '{ass.text}'",
                )
            )

    return out
