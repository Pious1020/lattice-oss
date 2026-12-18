"""Fail-closed production release ledger for declared mechanisms."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .verdicts import VerdictStatus, aggregate_status

MECHANISM_DECLARATION_CHECK_ID = "chk-mechanism-declaration"


@dataclass(frozen=True, slots=True)
class MechanismRequirement:
    """A verification obligation declared by the mechanism author."""

    check_id: str
    description: str

    def __post_init__(self) -> None:
        if not self.check_id or not self.description:
            raise ValueError("mechanism requirement check id and description must not be empty")


@dataclass(frozen=True, slots=True)
class DeclaredMechanism:
    """Mechanism-specific release obligations, independent of machine family."""

    mechanism_id: str
    required_checks: tuple[MechanismRequirement, ...]

    def __post_init__(self) -> None:
        if not self.mechanism_id:
            raise ValueError("declared mechanism id must not be empty")
        check_ids = [requirement.check_id for requirement in self.required_checks]
        if len(check_ids) != len(set(check_ids)):
            raise ValueError("declared mechanism check ids must be unique")


@dataclass(frozen=True, slots=True)
class MechanismCheckOutcome:
    """One verifier result supplied for a declared mechanism requirement."""

    status: VerdictStatus | str | None
    reason: str | None = None

    def __post_init__(self) -> None:
        if self.status is not None:
            object.__setattr__(self, "status", VerdictStatus(self.status))


@dataclass(frozen=True, slots=True)
class RequiredReleaseCheck:
    check_id: str
    status: VerdictStatus | str
    reason: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", VerdictStatus(self.status))
        if not self.check_id or not self.reason:
            raise ValueError("release check id and reason must not be empty")


@dataclass(frozen=True, slots=True)
class AssemblyReleaseLedger:
    assembly_id: str
    required_checks: tuple[RequiredReleaseCheck, ...]

    def __post_init__(self) -> None:
        if not self.assembly_id:
            raise ValueError("release assembly id must not be empty")
        ids = [item.check_id for item in self.required_checks]
        if not ids or len(ids) != len(set(ids)):
            raise ValueError("release check ids must be unique and non-empty")

    @property
    def status(self) -> VerdictStatus:
        return aggregate_status(item.status for item in self.required_checks)

    @property
    def passed(self) -> bool:
        return self.status is VerdictStatus.VERIFIED_CORRECT and all(
            item.status is VerdictStatus.VERIFIED_CORRECT for item in self.required_checks
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "assembly_id": self.assembly_id,
            "status": self.status.value,
            "passed": self.passed,
            "required_checks": [
                {
                    "check_id": item.check_id,
                    "status": item.status.value,
                    "reason": item.reason,
                }
                for item in self.required_checks
            ],
        }


def _required_check(
    requirement: MechanismRequirement,
    outcome: MechanismCheckOutcome | None,
) -> RequiredReleaseCheck:
    if outcome is None or outcome.status is None:
        return RequiredReleaseCheck(
            requirement.check_id,
            VerdictStatus.NOT_ATTEMPTED,
            outcome.reason
            if outcome is not None and outcome.reason
            else f"{requirement.description} verification was not attempted",
        )
    return RequiredReleaseCheck(
        requirement.check_id,
        outcome.status,
        outcome.reason
        or f"{requirement.description} verification is {outcome.status.value}",
    )


def _missing_declaration_ledger(
    assembly_id: str,
    reason: str,
) -> AssemblyReleaseLedger:
    return AssemblyReleaseLedger(
        assembly_id=assembly_id,
        required_checks=(
            RequiredReleaseCheck(
                MECHANISM_DECLARATION_CHECK_ID,
                VerdictStatus.NOT_VERIFIABLE,
                reason,
            ),
        ),
    )


def mechanism_release_ledger(
    *,
    assembly_id: str,
    mechanism: DeclaredMechanism | None,
    outcomes: Mapping[str, MechanismCheckOutcome],
) -> AssemblyReleaseLedger:
    """Build the release ledger from the mechanism's declared obligations.

    No machine family or verifier category is inferred here: each requirement is
    required exactly when the declaration lists it.  Missing or empty
    declarations receive an explicit failing check rather than an empty ledger.
    """

    if mechanism is None:
        return _missing_declaration_ledger(
            assembly_id,
            "mechanism declaration is missing",
        )
    if not mechanism.required_checks:
        return _missing_declaration_ledger(
            assembly_id,
            f"mechanism declaration {mechanism.mechanism_id!r} declares no required checks",
        )
    return AssemblyReleaseLedger(
        assembly_id=assembly_id,
        required_checks=tuple(
            _required_check(requirement, outcomes.get(requirement.check_id))
            for requirement in mechanism.required_checks
        ),
    )


# Compatibility identifiers retained while callers migrate to declared mechanisms.
ENGINE_MATING_CHECK_ID = "chk-engine-phase-c-mating"
ENGINE_ASSEMBLABILITY_CHECK_ID = "chk-engine-assemblability"
ENGINE_MOBILITY_CHECK_ID = "chk-engine-mobility"
ENGINE_FULL_CYCLE_MOTION_CHECK_ID = "chk-engine-full-cycle-motion"
ENGINE_VALVE_OVERLAP_CHECK_ID = "chk-engine-valve-overlap"


def engine_release_ledger(
    *,
    assembly_id: str,
    mating_status: VerdictStatus | str | None,
    mating_reason: str | None,
    assemblability_status: VerdictStatus | str | None,
    assemblability_reason: str | None,
    mobility_status: VerdictStatus | str | None,
    mobility_reason: str | None,
    motion_status: VerdictStatus | str | None,
    motion_reason: str | None,
    valve_train_present: bool,
    valve_overlap_status: VerdictStatus | str | None = None,
    valve_overlap_reason: str | None = None,
) -> AssemblyReleaseLedger:
    """Compatibility wrapper for the former engine-specific release API.

    New callers must declare their own mechanism requirements and call
    :func:`mechanism_release_ledger`; this wrapper exists only while existing
    engine orchestration migrates.
    """

    requirements = (
        MechanismRequirement(ENGINE_MATING_CHECK_ID, "mating"),
        MechanismRequirement(ENGINE_ASSEMBLABILITY_CHECK_ID, "assemblability"),
        MechanismRequirement(ENGINE_MOBILITY_CHECK_ID, "mobility"),
        MechanismRequirement(ENGINE_FULL_CYCLE_MOTION_CHECK_ID, "full-cycle motion"),
        *(
            (MechanismRequirement(ENGINE_VALVE_OVERLAP_CHECK_ID, "valve overlap"),)
            if valve_train_present
            else ()
        ),
    )
    return mechanism_release_ledger(
        assembly_id=assembly_id,
        mechanism=DeclaredMechanism(
            mechanism_id="legacy-engine-release",
            required_checks=requirements,
        ),
        outcomes={
            ENGINE_MATING_CHECK_ID: MechanismCheckOutcome(mating_status, mating_reason),
            ENGINE_ASSEMBLABILITY_CHECK_ID: MechanismCheckOutcome(
                assemblability_status,
                assemblability_reason,
            ),
            ENGINE_MOBILITY_CHECK_ID: MechanismCheckOutcome(mobility_status, mobility_reason),
            ENGINE_FULL_CYCLE_MOTION_CHECK_ID: MechanismCheckOutcome(
                motion_status,
                motion_reason,
            ),
            ENGINE_VALVE_OVERLAP_CHECK_ID: MechanismCheckOutcome(
                valve_overlap_status,
                valve_overlap_reason,
            ),
        },
    )


__all__ = [
    "AssemblyReleaseLedger",
    "DeclaredMechanism",
    "ENGINE_ASSEMBLABILITY_CHECK_ID",
    "ENGINE_FULL_CYCLE_MOTION_CHECK_ID",
    "ENGINE_MATING_CHECK_ID",
    "ENGINE_MOBILITY_CHECK_ID",
    "ENGINE_VALVE_OVERLAP_CHECK_ID",
    "MECHANISM_DECLARATION_CHECK_ID",
    "MechanismCheckOutcome",
    "MechanismRequirement",
    "RequiredReleaseCheck",
    "engine_release_ledger",
    "mechanism_release_ledger",
]
