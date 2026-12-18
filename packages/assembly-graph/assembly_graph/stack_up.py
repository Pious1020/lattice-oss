"""Derive a required span from a chain of contributions, and check the real one.

WHY THIS EXISTS
AC-06 fails with a deck clearance of -117 mm: the piston crown passes 117 mm through
the cylinder deck on every cycle. The cause is not a tolerance and not a modelling
slip. The deck plane is DECLARED -- "liner deck plane is not placed from a measured
crankcase datum chain" -- so its height is a number somebody typed rather than one
derived from the mechanism it has to clear.

A span that is asserted cannot be wrong, because nothing checks it. A span that is
DERIVED is falsifiable: the contributions are named, the arithmetic is shown, and the
measured span either agrees or it does not.

This is deliberately domain-free. A piston in a bore, a robot link through its range,
a drawer in a cabinet, a lid over a fan -- all the same question: does the moving
thing fit under the fixed thing, given everything stacked between them?
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

# Where a number came from. `measured` was taken off a real artifact; `stated` was
# given by the request; `derived` was computed from other contributions. A stack that
# is entirely `stated` proves nothing about a real part, and `worst_basis` makes that
# visible instead of letting it hide inside a total.
ContributionBasis = Literal["measured", "stated", "derived"]

_BASIS_STRENGTH: dict[ContributionBasis, int] = {
    "measured": 3,
    "derived": 2,
    "stated": 1,
}


@dataclass(frozen=True, slots=True)
class StackContribution:
    """One length that consumes part of the available span."""

    name: str
    value_mm: float
    basis: ContributionBasis
    # Where this number came from, specifically enough to re-check by hand: an
    # artifact measurement path, a requirement, or the arithmetic that produced it.
    source: str

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("stack contribution needs a name")
        if not self.source.strip():
            raise ValueError(f"{self.name}: a contribution must say where it came from")
        if not isinstance(self.value_mm, (int, float)) or isinstance(self.value_mm, bool):
            raise TypeError(f"{self.name}: contribution must be a number of millimetres")
        if not math.isfinite(self.value_mm):
            raise ValueError(f"{self.name}: contribution must be finite")


@dataclass(frozen=True, slots=True)
class StackUpResult:
    verdict: Literal["verified_correct", "verified_wrong", "not_verifiable"]
    required_span_mm: float
    measured_span_mm: float | None
    margin_mm: float | None
    worst_basis: ContributionBasis
    reason: str
    arithmetic: str

    @property
    def clears(self) -> bool:
        return self.verdict == "verified_correct"


@dataclass(frozen=True, slots=True)
class StackUp:
    """A chain of contributions plus the clearance that must remain after them."""

    name: str
    contributions: tuple[StackContribution, ...]
    required_clearance_mm: float

    def __post_init__(self) -> None:
        if not self.contributions:
            raise ValueError(f"{self.name}: a stack-up with no contributions proves nothing")
        names = [item.name for item in self.contributions]
        if len(names) != len(set(names)):
            raise ValueError(f"{self.name}: contribution names must be unique")
        if (
            isinstance(self.required_clearance_mm, bool)
            or not isinstance(self.required_clearance_mm, (int, float))
            or not math.isfinite(self.required_clearance_mm)
            or self.required_clearance_mm < 0.0
        ):
            raise ValueError(f"{self.name}: required clearance must be a finite, non-negative mm")

    @property
    def consumed_mm(self) -> float:
        return float(sum(item.value_mm for item in self.contributions))

    @property
    def required_span_mm(self) -> float:
        """Everything stacked, plus the clearance that must survive it."""

        return self.consumed_mm + float(self.required_clearance_mm)

    @property
    def worst_basis(self) -> ContributionBasis:
        """The weakest link. A stack is only as measured as its least-measured term."""

        return min(
            (item.basis for item in self.contributions),
            key=lambda basis: _BASIS_STRENGTH[basis],
        )

    def arithmetic(self) -> str:
        """The sum, written out, so a reader can check it without running anything."""

        terms = " + ".join(
            f"{item.name}={item.value_mm:g}" for item in self.contributions
        )
        return (
            f"{terms} + clearance={float(self.required_clearance_mm):g} "
            f"= {self.required_span_mm:g} mm"
        )

    def check(self, measured_span_mm: float | None) -> StackUpResult:
        """Hold the real span against the derived one.

        A missing measurement is `not_verifiable`, never a pass. That distinction is
        the whole point: the failure being fixed here is a span nobody checked.
        """

        arithmetic = self.arithmetic()
        if (
            measured_span_mm is None
            or isinstance(measured_span_mm, bool)
            or not isinstance(measured_span_mm, (int, float))
            or not math.isfinite(float(measured_span_mm))
        ):
            return StackUpResult(
                verdict="not_verifiable",
                required_span_mm=self.required_span_mm,
                measured_span_mm=None,
                margin_mm=None,
                worst_basis=self.worst_basis,
                reason=(
                    f"{self.name}: no measured span, so the stack-up cannot be "
                    "decided either way"
                ),
                arithmetic=arithmetic,
            )
        measured = float(measured_span_mm)
        margin = measured - self.required_span_mm
        if margin < 0.0:
            return StackUpResult(
                verdict="verified_wrong",
                required_span_mm=self.required_span_mm,
                measured_span_mm=measured,
                margin_mm=margin,
                worst_basis=self.worst_basis,
                reason=(
                    f"{self.name}: measured span {measured:g} mm is {abs(margin):g} mm "
                    f"short of the {self.required_span_mm:g} mm the chain requires"
                ),
                arithmetic=arithmetic,
            )
        return StackUpResult(
            verdict="verified_correct",
            required_span_mm=self.required_span_mm,
            measured_span_mm=measured,
            margin_mm=margin,
            worst_basis=self.worst_basis,
            reason=(
                f"{self.name}: measured span {measured:g} mm clears the required "
                f"{self.required_span_mm:g} mm by {margin:g} mm"
            ),
            arithmetic=arithmetic,
        )


def slider_crank_deck_stack(
    *,
    stroke_mm: float,
    rod_centres_mm: float,
    piston_compression_height_mm: float,
    required_clearance_mm: float,
    stroke_source: str,
    rod_source: str,
    compression_height_source: str,
    compression_height_basis: ContributionBasis = "measured",
) -> StackUp:
    """The deck-height chain for any slider-crank, engine or not.

    At top dead centre the wrist-pin centre stands `throw + rod_centres` above the
    crank axis, and the crown stands one compression height above the pin. The deck
    must clear that:

        deck_height = stroke/2 + rod_centres + compression_height + clearance

    The throw is DERIVED from the stroke rather than accepted separately, because two
    independent numbers that must satisfy `stroke = 2 * throw` are two chances to
    disagree, and the resulting contradiction is invisible in a total.
    """

    if not math.isfinite(stroke_mm) or stroke_mm <= 0.0:
        raise ValueError("stroke must be a positive number of millimetres")
    throw = stroke_mm / 2.0
    return StackUp(
        name="slider-crank deck height",
        contributions=(
            StackContribution(
                name="throw_radius",
                value_mm=throw,
                basis="derived",
                source=f"stroke/2 = {stroke_mm:g}/2 = {throw:g} ({stroke_source})",
            ),
            StackContribution(
                name="rod_centres",
                value_mm=float(rod_centres_mm),
                basis="stated",
                source=rod_source,
            ),
            StackContribution(
                name="piston_compression_height",
                value_mm=float(piston_compression_height_mm),
                basis=compression_height_basis,
                source=compression_height_source,
            ),
        ),
        required_clearance_mm=required_clearance_mm,
    )


def worst_basis_of(results: Sequence[StackUpResult]) -> ContributionBasis:
    """The weakest basis across several stacks, for a single honest headline."""

    if not results:
        raise ValueError("no stack-up results to summarise")
    return min(
        (result.worst_basis for result in results),
        key=lambda basis: _BASIS_STRENGTH[basis],
    )
