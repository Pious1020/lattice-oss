from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


_SHA256 = re.compile(r"[0-9a-f]{64}")


class NodeStatus(StrEnum):
    BUILT_AND_VERIFIED = "BUILT_AND_VERIFIED"
    NEEDS_INPUT = "NEEDS_INPUT"
    REFUSED_UNVERIFIABLE = "REFUSED_UNVERIFIABLE"
    DECOMPOSED = "DECOMPOSED"


@dataclass(frozen=True, slots=True)
class VerificationClaim:
    claim_id: str
    expected_value: float | int
    unit: str
    tolerance: float = 0.0

    def __post_init__(self) -> None:
        if not self.claim_id.strip():
            raise ValueError("verification claim_id must be non-empty")
        if (
            isinstance(self.expected_value, bool)
            or not isinstance(self.expected_value, (int, float))
            or not math.isfinite(self.expected_value)
        ):
            raise TypeError("verification expected_value must be a finite number")
        if (
            isinstance(self.tolerance, bool)
            or not isinstance(self.tolerance, (int, float))
            or not math.isfinite(self.tolerance)
            or self.tolerance < 0
        ):
            raise ValueError("verification tolerance must be a finite non-negative number")
        if not self.unit.strip():
            raise ValueError("verification claim unit must be non-empty")


@dataclass(frozen=True, slots=True)
class ClaimMeasurement:
    verification_id: str
    claim_id: str
    observed_value: float | int
    unit: str
    method: str

    def __post_init__(self) -> None:
        if not self.verification_id.strip():
            raise ValueError("measurement verification_id must be non-empty")
        if not self.claim_id.strip():
            raise ValueError("measurement claim_id must be non-empty")
        if (
            isinstance(self.observed_value, bool)
            or not isinstance(self.observed_value, (int, float))
            or not math.isfinite(self.observed_value)
        ):
            raise TypeError("measurement observed_value must be a finite number")
        if not self.unit.strip() or not self.method.strip():
            raise ValueError("measurement unit and method must be non-empty")


@dataclass(frozen=True, slots=True)
class StepVerificationEvidence:
    step_artifact_id: str
    step_sha256: str
    measurements: tuple[ClaimMeasurement, ...]

    def __post_init__(self) -> None:
        if not self.step_artifact_id.strip():
            raise ValueError("STEP artifact id must be non-empty")
        if _SHA256.fullmatch(self.step_sha256) is None:
            raise ValueError("STEP sha256 must be 64 lowercase hexadecimal characters")
        object.__setattr__(self, "measurements", tuple(self.measurements))
        if not self.measurements:
            raise ValueError("verified STEP evidence must contain claim measurements")
        claim_ids = [item.claim_id for item in self.measurements]
        if len(claim_ids) != len(set(claim_ids)):
            raise ValueError("verified STEP evidence cannot repeat a claim measurement")

    @property
    def verification_ids(self) -> tuple[str, ...]:
        return tuple(item.verification_id for item in self.measurements)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_artifact_id": self.step_artifact_id,
            "step_sha256": self.step_sha256,
            "measurements": [
                {
                    "verification_id": item.verification_id,
                    "claim_id": item.claim_id,
                    "observed_value": item.observed_value,
                    "unit": item.unit,
                    "method": item.method,
                }
                for item in self.measurements
            ],
        }


@dataclass(frozen=True, slots=True)
class DecompositionNode:
    node_id: str
    name: str
    status: NodeStatus
    claims: tuple[VerificationClaim, ...] = ()
    evidence: StepVerificationEvidence | None = None
    question: str | None = None
    refusal_reason: str | None = None
    decomposition_basis: str | None = None
    children: tuple[DecompositionNode, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if not self.node_id.strip() or not self.name.strip():
            raise ValueError("decomposition node id and name must be non-empty")
        object.__setattr__(self, "status", NodeStatus(self.status))
        object.__setattr__(self, "claims", tuple(self.claims))
        object.__setattr__(self, "children", tuple(self.children))
        if len({item.claim_id for item in self.claims}) != len(self.claims):
            raise ValueError("node claim ids must be unique")

        if self.status == NodeStatus.BUILT_AND_VERIFIED:
            if self.evidence is None or not self.claims:
                raise ValueError("BUILT_AND_VERIFIED requires claims and STEP evidence")
            if self.children or self.question or self.refusal_reason:
                raise ValueError("BUILT_AND_VERIFIED must be an evidenced leaf")
            measured = {item.claim_id for item in self.evidence.measurements}
            required = {item.claim_id for item in self.claims}
            if not required.issubset(measured):
                missing = ", ".join(sorted(required - measured))
                raise ValueError(f"BUILT_AND_VERIFIED evidence misses claims: {missing}")
            for claim in self.claims:
                measurement = next(
                    item for item in self.evidence.measurements if item.claim_id == claim.claim_id
                )
                if measurement.unit != claim.unit:
                    raise ValueError(
                        f"measurement unit for {claim.claim_id!r} does not match its claim"
                    )
                if abs(measurement.observed_value - claim.expected_value) > claim.tolerance:
                    raise ValueError(
                        f"measurement for {claim.claim_id!r} is outside claim tolerance"
                    )
        elif self.status == NodeStatus.NEEDS_INPUT:
            if not self.question or not self.question.strip():
                raise ValueError("NEEDS_INPUT requires a specific question")
            if self.children or self.evidence or self.refusal_reason:
                raise ValueError("NEEDS_INPUT must be an unevidenced leaf")
        elif self.status == NodeStatus.REFUSED_UNVERIFIABLE:
            if not self.refusal_reason or not self.refusal_reason.strip():
                raise ValueError("REFUSED_UNVERIFIABLE requires a precise reason")
            if self.children or self.evidence or self.question:
                raise ValueError("REFUSED_UNVERIFIABLE must be an unevidenced leaf")
        elif self.status == NodeStatus.DECOMPOSED:
            if not self.children:
                raise ValueError("DECOMPOSED requires at least one child")
            if not self.decomposition_basis or not self.decomposition_basis.strip():
                raise ValueError("DECOMPOSED requires a named decomposition basis")
            if self.evidence or self.question or self.refusal_reason:
                raise ValueError("DECOMPOSED cannot carry leaf-only fields")

    def leaves(self) -> tuple[DecompositionNode, ...]:
        if not self.children:
            return (self,)
        return tuple(leaf for child in self.children for leaf in child.leaves())

    def to_dict(self) -> dict[str, Any]:
        return {
            "node_id": self.node_id,
            "name": self.name,
            "status": self.status.value,
            "claims": [
                {
                    "claim_id": claim.claim_id,
                    "expected_value": claim.expected_value,
                    "unit": claim.unit,
                    "tolerance": claim.tolerance,
                }
                for claim in self.claims
            ],
            "evidence": self.evidence.to_dict() if self.evidence else None,
            "question": self.question,
            "refusal_reason": self.refusal_reason,
            "decomposition_basis": self.decomposition_basis,
            "children": [child.to_dict() for child in self.children],
        }


@dataclass(frozen=True, slots=True)
class DecompositionSummary:
    built_and_verified: int
    needs_input: int
    refused_unverifiable: int
    refusals: tuple[tuple[str, str], ...]

    @property
    def leaf_count(self) -> int:
        return self.built_and_verified + self.needs_input + self.refused_unverifiable

    @property
    def complete(self) -> bool:
        return self.leaf_count > 0 and self.built_and_verified == self.leaf_count

    def to_dict(self) -> dict[str, Any]:
        return {
            "built_and_verified": self.built_and_verified,
            "needs_input": self.needs_input,
            "refused_unverifiable": self.refused_unverifiable,
            "complete": self.complete,
            "refusals": [
                {"path": path, "reason": reason} for path, reason in self.refusals
            ],
        }


@dataclass(frozen=True, slots=True)
class DecompositionResult:
    brief: str
    root: DecompositionNode

    @property
    def summary(self) -> DecompositionSummary:
        counts = {status: 0 for status in NodeStatus}
        refusals: list[tuple[str, str]] = []

        def visit(node: DecompositionNode, path: tuple[str, ...]) -> None:
            current_path = (*path, node.name)
            if node.children:
                for child in node.children:
                    visit(child, current_path)
                return
            counts[node.status] += 1
            if node.status == NodeStatus.REFUSED_UNVERIFIABLE:
                refusals.append((" / ".join(current_path), node.refusal_reason or ""))

        visit(self.root, ())
        return DecompositionSummary(
            built_and_verified=counts[NodeStatus.BUILT_AND_VERIFIED],
            needs_input=counts[NodeStatus.NEEDS_INPUT],
            refused_unverifiable=counts[NodeStatus.REFUSED_UNVERIFIABLE],
            refusals=tuple(refusals),
        )

    @property
    def status(self) -> NodeStatus:
        return (
            NodeStatus.BUILT_AND_VERIFIED
            if self.summary.complete
            else NodeStatus.DECOMPOSED
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "brief": self.brief,
            "status": self.status.value,
            "summary": self.summary.to_dict(),
            "root": self.root.to_dict(),
        }

    def render(self) -> str:
        lines: list[str] = []

        def detail(node: DecompositionNode) -> str:
            if node.status == NodeStatus.NEEDS_INPUT:
                return f" — question: {node.question}"
            if node.status == NodeStatus.REFUSED_UNVERIFIABLE:
                return f" — reason: {node.refusal_reason}"
            if node.status == NodeStatus.BUILT_AND_VERIFIED and node.evidence:
                return (
                    f" — STEP {node.evidence.step_artifact_id} "
                    f"sha256:{node.evidence.step_sha256}"
                )
            if node.status == NodeStatus.DECOMPOSED:
                return f" — basis: {node.decomposition_basis}"
            return ""

        lines.append(f"[{self.root.status.value}] {self.root.name}{detail(self.root)}")

        def append_children(node: DecompositionNode, prefix: str) -> None:
            for index, child in enumerate(node.children):
                last = index == len(node.children) - 1
                connector = "└─ " if last else "├─ "
                lines.append(
                    f"{prefix}{connector}[{child.status.value}] {child.name}{detail(child)}"
                )
                append_children(child, prefix + ("   " if last else "│  "))

        append_children(self.root, "")
        summary = self.summary
        lines.append(
            "Summary: "
            f"{summary.built_and_verified} built and verified, "
            f"{summary.needs_input} awaiting input, "
            f"{summary.refused_unverifiable} refused."
        )
        if summary.refusals:
            lines.append("Refusals:")
            lines.extend(f"- {path}: {reason}" for path, reason in summary.refusals)
        return "\n".join(lines)
