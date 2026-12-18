"""Tolerance stackup analysis along mate chains."""

from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
import math
from typing import Any

from design_state import Interface, Mate
from bom.fasteners import clearance_hole, THREADS

from .provenance import EvidenceScope
from .verdicts import AssemblyVerdict, VerdictStatus


def mate_tolerance(mate: Mate, interfaces: dict[str, Interface]) -> float:
    """Calculate the worst-case tolerance contribution of a single mate.

    Defaults by kind:
    - plane_on_plane: 0.05
    - hole_pattern_align: clearance slop (hole dia - screw dia)/2 if a
      "screw_thread" param names a thread via bom clearance_hole else 0.1
    - rail_grip: 0.2
    - fixed_offset: 0.0
    """
    if mate.kind == "plane_on_plane":
        return 0.05
    elif mate.kind == "hole_pattern_align":
        screw_thread = mate.params.get("screw_thread")
        if screw_thread and str(screw_thread) in THREADS:
            thread_name = str(screw_thread)
            hole_dia = clearance_hole(thread_name)
            screw_dia = THREADS[thread_name][0]
            return (hole_dia - screw_dia) / 2.0
        return 0.1
    elif mate.kind == "rail_grip":
        return 0.2
    elif mate.kind == "fixed_offset":
        return 0.0

    return 0.0


def chain_stackup(mates_chain: list[Mate], interfaces: dict[str, Interface]) -> dict[str, Any]:
    """Calculate the tolerance stackup along a chain of mates.

    Sums the tolerances linearly.
    Alternatively, Root Sum Square (RSS) can be used for statistical
    tolerance analysis by taking the square root of the sum of squares.
    """
    total = 0.0
    per_mate = []

    for mate in mates_chain:
        tol = mate_tolerance(mate, interfaces)
        total += tol
        per_mate.append(tol)

    return {
        "total_mm": total,
        "per_mate": per_mate,
        "worst_axis_note": "linear sum of worst-case tolerance along chain",
    }


def find_chain(mates: list[Mate], from_component: str, to_component: str) -> list[Mate]:
    """Return ordered mate list connecting from_component to to_component via the placement tree (BFS)."""
    if from_component == to_component:
        return []

    adj = {}
    for m in mates:
        adj.setdefault(m.a.component, []).append((m.b.component, m))
        adj.setdefault(m.b.component, []).append((m.a.component, m))

    queue = deque([(from_component, [])])
    visited = {from_component}

    while queue:
        curr, path = queue.popleft()

        if curr == to_component:
            return path

        for nxt, m in adj.get(curr, []):
            if nxt not in visited:
                visited.add(nxt)
                queue.append((nxt, path + [m]))

    raise ValueError(f"Unreachable pair: no chain found from {from_component} to {to_component}")


@dataclass(frozen=True, slots=True)
class ToleranceInterval:
    """Closed worst-case interval in millimetres."""

    lower_mm: float
    upper_mm: float

    def __post_init__(self) -> None:
        if not math.isfinite(self.lower_mm) or not math.isfinite(self.upper_mm):
            raise ValueError("tolerance interval bounds must be finite")
        if self.lower_mm > self.upper_mm:
            raise ValueError("tolerance interval lower bound must not exceed upper bound")

    def __add__(self, other: "ToleranceInterval") -> "ToleranceInterval":
        return ToleranceInterval(
            self.lower_mm + other.lower_mm,
            self.upper_mm + other.upper_mm,
        )

    def scaled(self, coefficient: float) -> "ToleranceInterval":
        if not math.isfinite(coefficient):
            raise ValueError("tolerance coefficient must be finite")
        values = (self.lower_mm * coefficient, self.upper_mm * coefficient)
        return ToleranceInterval(min(values), max(values))

    def contained_by(self, requirement: "ToleranceInterval", tolerance_mm: float = 1e-12) -> bool:
        return (
            self.lower_mm >= requirement.lower_mm - tolerance_mm
            and self.upper_mm <= requirement.upper_mm + tolerance_mm
        )


@dataclass(frozen=True, slots=True)
class ToleranceTerm:
    id: str
    component_id: str
    interval: ToleranceInterval
    coefficient: float = 1.0

    def __post_init__(self) -> None:
        if not self.id or not self.component_id:
            raise ValueError("tolerance term id and component id must not be empty")
        if not math.isfinite(self.coefficient) or self.coefficient == 0.0:
            raise ValueError("tolerance term coefficient must be finite and non-zero")


@dataclass(frozen=True, slots=True)
class ToleranceChain:
    id: str
    from_component: str
    to_component: str
    terms: tuple[ToleranceTerm, ...]
    allowed: ToleranceInterval
    location_mm: tuple[float, float, float] | None = None

    def __post_init__(self) -> None:
        if not self.id or not self.from_component or not self.to_component:
            raise ValueError("tolerance chain ids must not be empty")
        if self.from_component == self.to_component:
            raise ValueError("tolerance chain endpoints must be different")
        if not self.terms:
            raise ValueError("tolerance chain requires at least one declared term")
        ids = [term.id for term in self.terms]
        if len(ids) != len(set(ids)):
            raise ValueError("tolerance chain term ids must be unique")


def interval_stackup(chain: ToleranceChain) -> ToleranceInterval:
    """Worst-case interval arithmetic over every signed term in a declared chain."""

    result = ToleranceInterval(0.0, 0.0)
    for term in chain.terms:
        result = result + term.interval.scaled(term.coefficient)
    return result


def verify_tolerance_chain(chain: ToleranceChain) -> AssemblyVerdict:
    observed = interval_stackup(chain)
    correct = observed.contained_by(chain.allowed)
    status = VerdictStatus.VERIFIED_CORRECT if correct else VerdictStatus.VERIFIED_WRONG
    reason = (
        "worst-case interval is inside the declared assembly tolerance"
        if correct
        else (
            f"worst-case interval [{observed.lower_mm:.6g}, {observed.upper_mm:.6g}] mm "
            f"exceeds allowed [{chain.allowed.lower_mm:.6g}, {chain.allowed.upper_mm:.6g}] mm"
        )
    )
    return AssemblyVerdict(
        check_id=f"tolerance-stackup:{chain.id}",
        category="tolerance_stackup",
        status=status,
        reason=reason,
        pair=(chain.from_component, chain.to_component),
        location_mm=chain.location_mm,
        observed={
            "worst_case_interval_mm": [observed.lower_mm, observed.upper_mm],
            "allowed_interval_mm": [chain.allowed.lower_mm, chain.allowed.upper_mm],
            "terms": [
                {
                    "id": term.id,
                    "component_id": term.component_id,
                    "interval_mm": [term.interval.lower_mm, term.interval.upper_mm],
                    "coefficient": term.coefficient,
                }
                for term in chain.terms
            ],
        },
        method_class="calculated_from_declared_tolerances",
        evidence_scope=EvidenceScope.DECLARED_TOLERANCE,
    )


def verify_tolerance_chains(chains: Sequence[ToleranceChain]) -> tuple[AssemblyVerdict, ...]:
    return tuple(
        verify_tolerance_chain(chain) for chain in sorted(chains, key=lambda item: item.id)
    )


__all__ = [
    "ToleranceChain",
    "ToleranceInterval",
    "ToleranceTerm",
    "chain_stackup",
    "find_chain",
    "interval_stackup",
    "mate_tolerance",
    "verify_tolerance_chain",
    "verify_tolerance_chains",
]
