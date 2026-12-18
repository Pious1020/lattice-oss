"""Production engine-verification socket and fail-closed release projection."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from assembly_graph import (
    AssemblyReleaseLedger,
    Pose,
    VerdictStatus,
    VerifiedMatingSet,
    engine_release_ledger,
    verify_mating_set_binding,
    verify_mating_set_for_motion,
)
from design_planner import AssemblyPose


_ASSEMBLABILITY_EVIDENCE_REQUIREMENTS: tuple[tuple[str, str], ...] = (
    (
        "install_members",
        "body-level install member IDs bound to artifact solid identities",
    ),
    ("final_body_poses", "final body poses"),
    ("prerequisites_and_order", "prerequisites and order"),
    ("path_candidates", "linear or rotational path candidates"),
    ("allowed_final_contacts", "allowed final contacts"),
    ("capture_relations", "capture relations"),
)
ASSEMBLABILITY_DECLARATION_MISSING_REASON = (
    "assemblability declaration absent: "
    + "; ".join(description for _key, description in _ASSEMBLABILITY_EVIDENCE_REQUIREMENTS)
)


@dataclass(frozen=True, slots=True)
class EnginePartArtifact:
    role: str
    component_id: str
    step_path: Path
    artifact_sha256: str

    def __post_init__(self) -> None:
        if not self.role or not self.component_id:
            raise ValueError("engine part artifact role and component id must not be empty")
        if not self.step_path.is_absolute():
            raise ValueError("engine part STEP path must be absolute")
        if len(self.artifact_sha256) != 64 or any(
            value not in "0123456789abcdef" for value in self.artifact_sha256
        ):
            raise ValueError("engine part artifact SHA-256 is invalid")


@dataclass(frozen=True, slots=True)
class EngineVerificationRequest:
    assembly_id: str
    parts: tuple[EnginePartArtifact, ...]
    valve_train_present: bool
    crankcase_present: bool
    assembly_pose_plan: tuple[AssemblyPose, ...] = ()
    resolved_component_poses: Mapping[str, Pose] = field(default_factory=dict)
    minimum_deck_clearance_mm: float | None = None

    def __post_init__(self) -> None:
        if not self.assembly_id:
            raise ValueError("engine verification assembly id must not be empty")
        components = [item.component_id for item in self.parts]
        if len(components) != len(set(components)):
            raise ValueError("engine verification component ids must be unique")
        if any(not isinstance(item, AssemblyPose) for item in self.assembly_pose_plan):
            raise ValueError("assembly pose plan must contain AssemblyPose values")
        if any(
            not component_id or not isinstance(pose, Pose)
            for component_id, pose in self.resolved_component_poses.items()
        ):
            raise ValueError("resolved component poses must map non-empty IDs to Pose values")
        if self.minimum_deck_clearance_mm is not None and self.minimum_deck_clearance_mm < 0.0:
            raise ValueError("minimum deck clearance requirement must be non-negative")
        object.__setattr__(self, "assembly_pose_plan", tuple(self.assembly_pose_plan))
        object.__setattr__(
            self,
            "resolved_component_poses",
            dict(sorted(self.resolved_component_poses.items())),
        )

    @property
    def artifact_sha256(self) -> Mapping[str, str]:
        return {item.component_id: item.artifact_sha256 for item in self.parts}


@dataclass(frozen=True, slots=True)
class EngineVerificationOutcome:
    """Four-way results from consumers of one exact ``VerifiedMatingSet``."""

    mating_status: VerdictStatus | str | None
    mating_reason: str | None
    mobility_status: VerdictStatus | str | None
    mobility_reason: str | None
    motion_status: VerdictStatus | str | None
    motion_reason: str | None
    valve_overlap_status: VerdictStatus | str | None = None
    valve_overlap_reason: str | None = None
    assemblability_status: VerdictStatus | str | None = None
    assemblability_reason: str | None = None
    assemblability_evidence: Mapping[str, Any] = field(default_factory=dict)
    functional_dof: int | None = None
    mating_set: VerifiedMatingSet | Mapping[str, Any] | None = None
    mating_set_sha256: str | None = None
    motion_obstruction_roles: tuple[str, ...] = ()
    details: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for field_name in (
            "mating_status",
            "mobility_status",
            "motion_status",
            "valve_overlap_status",
            "assemblability_status",
        ):
            value = getattr(self, field_name)
            if value is not None:
                object.__setattr__(self, field_name, VerdictStatus(value))
        if self.functional_dof is not None and (
            isinstance(self.functional_dof, bool)
            or not isinstance(self.functional_dof, int)
            or self.functional_dof < 0
        ):
            raise ValueError("functional mobility must be a non-negative integer")
        if len(self.motion_obstruction_roles) != len(set(self.motion_obstruction_roles)):
            raise ValueError("motion obstruction roles must be unique")
        object.__setattr__(self, "assemblability_evidence", dict(self.assemblability_evidence))

    def release_ledger(self, request: EngineVerificationRequest) -> AssemblyReleaseLedger:
        mating_status = self.mating_status
        mating_reason = self.mating_reason
        mobility_status = self.mobility_status
        mobility_reason = self.mobility_reason
        motion_status = self.motion_status
        motion_reason = self.motion_reason
        manifest_sha256 = _manifest_sha256(self.mating_set)

        if self.mating_set is None:
            if mating_status is not VerdictStatus.VERIFIED_WRONG:
                mating_status = VerdictStatus.NOT_VERIFIABLE
                mating_reason = "production verifier supplied no VerifiedMatingSet manifest"
        elif manifest_sha256 is None or manifest_sha256 != self.mating_set_sha256:
            mating_status = VerdictStatus.NOT_VERIFIABLE
            mating_reason = "production mating manifest identity is absent or stale"
        else:
            binding = verify_mating_set_binding(
                self.mating_set,
                expected_artifact_sha256=request.artifact_sha256,
            )
            if binding.status is not VerdictStatus.VERIFIED_CORRECT:
                mating_status = binding.status
                mating_reason = binding.reason

        if mating_status is not VerdictStatus.VERIFIED_CORRECT:
            if mobility_status in {
                VerdictStatus.VERIFIED_CORRECT,
                VerdictStatus.VERIFIED_WRONG,
            }:
                mobility_status = VerdictStatus.NOT_VERIFIABLE
                mobility_reason = "mobility result is not bound to verified current mating"
            if motion_status in {
                VerdictStatus.VERIFIED_CORRECT,
                VerdictStatus.VERIFIED_WRONG,
            }:
                motion_status = VerdictStatus.NOT_VERIFIABLE
                motion_reason = "motion result is not bound to verified current mating"
        else:
            if mobility_status is VerdictStatus.VERIFIED_CORRECT:
                if self.functional_dof is None:
                    mobility_status = VerdictStatus.NOT_VERIFIABLE
                    mobility_reason = "mobility verifier did not report functional DOF"
                elif self.functional_dof != 1:
                    mobility_status = VerdictStatus.VERIFIED_WRONG
                    mobility_reason = (
                        f"functional mobility is {self.functional_dof} DOF, required exactly 1"
                    )
            if motion_status is VerdictStatus.VERIFIED_CORRECT:
                required_obstructions = {"cylinder_liner"}
                if request.crankcase_present:
                    required_obstructions.add("crankcase")
                omitted = sorted(required_obstructions - set(self.motion_obstruction_roles))
                if omitted:
                    motion_status = VerdictStatus.NOT_VERIFIABLE
                    motion_reason = (
                        "full-cycle sweep omitted required obstruction solids: "
                        + ", ".join(omitted)
                    )
                elif request.minimum_deck_clearance_mm is None:
                    motion_status = VerdictStatus.NOT_VERIFIABLE
                    motion_reason = (
                        "host-owned minimum deck-clearance requirement was not supplied"
                    )
                else:
                    motion_prerequisite = verify_mating_set_for_motion(
                        self.mating_set,
                        expected_artifact_sha256=request.artifact_sha256,
                    )
                    if motion_prerequisite.status is not VerdictStatus.VERIFIED_CORRECT:
                        motion_status = motion_prerequisite.status
                        motion_reason = motion_prerequisite.reason

        assemblability_status = self.assemblability_status
        assemblability_reason = self.assemblability_reason
        if assemblability_status in {
            VerdictStatus.VERIFIED_CORRECT,
            VerdictStatus.VERIFIED_WRONG,
        }:
            missing_assemblability_evidence = _missing_assemblability_evidence(
                request,
                self.assemblability_evidence,
            )
            if missing_assemblability_evidence:
                assemblability_status = VerdictStatus.NOT_VERIFIABLE
                assemblability_reason = _assemblability_evidence_unavailable_reason(
                    missing_assemblability_evidence
                )
        elif assemblability_status is None or (
            assemblability_status is VerdictStatus.NOT_VERIFIABLE
            and not assemblability_reason
        ):
            assemblability_status = VerdictStatus.NOT_VERIFIABLE
            assemblability_reason = _assemblability_evidence_unavailable_reason(
                _missing_assemblability_evidence(request, self.assemblability_evidence)
            )

        return engine_release_ledger(
            assembly_id=request.assembly_id,
            mating_status=mating_status,
            mating_reason=mating_reason,
            assemblability_status=assemblability_status,
            assemblability_reason=assemblability_reason,
            mobility_status=mobility_status,
            mobility_reason=mobility_reason,
            motion_status=motion_status,
            motion_reason=motion_reason,
            valve_train_present=request.valve_train_present,
            valve_overlap_status=self.valve_overlap_status,
            valve_overlap_reason=self.valve_overlap_reason,
        )


EngineVerificationRunner = Callable[[EngineVerificationRequest], EngineVerificationOutcome]


def _missing_assemblability_evidence(
    request: EngineVerificationRequest,
    evidence: Mapping[str, Any],
) -> tuple[str, ...]:
    missing = [
        *(("assembly pose plan",) if not request.assembly_pose_plan else ()),
        *(
            ("resolved final component poses",)
            if not request.resolved_component_poses
            else ()
        ),
        *(
            description
            for key, description in _ASSEMBLABILITY_EVIDENCE_REQUIREMENTS
            if not evidence.get(key)
        ),
    ]
    return tuple(missing)


def _assemblability_evidence_unavailable_reason(missing: tuple[str, ...]) -> str:
    if not missing:
        return "assemblability evidence unavailable: verifier supplied no verdict"
    return "assemblability evidence unavailable: " + "; ".join(missing)


def unavailable_engine_verification(
    request: EngineVerificationRequest,
) -> EngineVerificationOutcome:
    """Default live behavior: required assembly checks were not wired, so block."""

    return EngineVerificationOutcome(
        mating_status=VerdictStatus.NOT_ATTEMPTED,
        mating_reason="production Phase C mating verification was not attempted",
        mobility_status=VerdictStatus.NOT_ATTEMPTED,
        mobility_reason="production mobility verification was not attempted",
        motion_status=VerdictStatus.NOT_ATTEMPTED,
        motion_reason="production 720-degree motion verification was not attempted",
        valve_overlap_status=(
            VerdictStatus.NOT_ATTEMPTED if request.valve_train_present else None
        ),
        valve_overlap_reason=(
            "production valve-overlap verification was not attempted"
            if request.valve_train_present
            else None
        ),
        assemblability_status=VerdictStatus.NOT_VERIFIABLE,
        assemblability_reason=_assemblability_evidence_unavailable_reason(
            _missing_assemblability_evidence(request, {})
        ),
    )


def _manifest_sha256(
    manifest: VerifiedMatingSet | Mapping[str, Any] | None,
) -> str | None:
    if isinstance(manifest, VerifiedMatingSet):
        return manifest.canonical_sha256
    if isinstance(manifest, Mapping):
        value = manifest.get("canonical_sha256")
        return value if isinstance(value, str) else None
    return None


__all__ = [
    "ASSEMBLABILITY_DECLARATION_MISSING_REASON",
    "EnginePartArtifact",
    "EngineVerificationOutcome",
    "EngineVerificationRequest",
    "EngineVerificationRunner",
    "unavailable_engine_verification",
]
