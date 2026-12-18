"""Corpus-backed axial fastener and internal-thread stripping calculations."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from engineering_reference import ThreadReference, lookup_thread

from .contracts import (
    WEAK_VALIDATION_ASSUMPTION,
    FormulaReference,
    ValidationEvidence,
    require_positive,
    require_type,
)
from .units import Area, Force, Length, Stress

_FASTENAL_STRESS_AREA = FormulaReference(
    title="Mechanical Properties Per ISO 898-1 — Metric Thread Stress Areas",
    url=(
        "https://crafter.fastenal.com/static-assets/pdfs/"
        "Mechanical_Properties_of_Metric_Fasteners.pdf"
    ),
    locator="Metric Thread Stress Areas table and formula, PDF page 2",
    validation_evidence=ValidationEvidence.SOURCE_PUBLISHED_VALUE,
)
_NASA_PULLOUT = FormulaReference(
    title="NASA RP-1228 Fastener Design Manual",
    url="https://ntrs.nasa.gov/api/citations/19900009424/downloads/19900009424.pdf",
    locator="Calculating Pullout Load for Threaded Hole, printed page 21",
    validation_evidence=ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA,
)


class ThreadGeometryUnavailableError(LookupError):
    """The designation exists, but basic geometry required by a formula does not."""


@dataclass(frozen=True, slots=True)
class ThreadStressAreaResult:
    designation: str
    tensile_stress_area: Area
    pitch_diameter: Length
    external_minor_diameter: Length
    assumptions: tuple[str, ...]
    references: tuple[FormulaReference, ...]
    reference_fact_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ThreadEngagementResult:
    designation: str
    tensile_stress_area: Area
    bolt_yield_load: Force
    internal_thread_strip_load: Force
    minimum_engagement_for_bolt_yield: Length
    provided_engagement: Length
    governing_failure: Literal["bolt_yield", "internal_thread_strip", "coincident"]
    assumptions: tuple[str, ...]
    references: tuple[FormulaReference, ...]
    reference_fact_ids: tuple[str, ...]


def _fact_length_metres(reference: ThreadReference, quantity: str) -> tuple[float, str]:
    fact = reference.geometry_by_quantity.get(quantity)
    if fact is None:
        available = ", ".join(sorted(reference.geometry_by_quantity)) or "none"
        raise ThreadGeometryUnavailableError(
            f"{reference.designation!r} lacks {quantity!r} basic geometry; "
            f"available quantities: {available}. Refusing to extrapolate."
        )
    if fact.units == "mm":
        value = fact.value * 1e-3
    elif fact.units == "in":
        value = fact.value * 0.0254
    else:
        raise ThreadGeometryUnavailableError(
            f"{reference.designation!r} uses unsupported corpus unit {fact.units!r}"
        )
    return require_positive(value, quantity), fact.fact_id


def thread_tensile_stress_area(designation: str) -> ThreadStressAreaResult:
    """Calculate ISO 898 tensile stress area from exact corpus diameters.

    Uses ``A_t = pi/4 * ((d2 + d3) / 2)^2`` where ``d2`` is the basic
    pitch diameter and ``d3`` is the external-thread minor diameter.
    """

    reference = lookup_thread(designation)
    if reference.standard_system != "iso_metric":
        raise ThreadGeometryUnavailableError(
            f"{reference.designation!r} is not ISO metric; this release has no "
            "published worked example validating unified-thread stress area. "
            "Refusing to extrapolate."
        )
    pitch_diameter, pitch_fact_id = _fact_length_metres(reference, "pitch_diameter")
    minor_diameter, minor_fact_id = _fact_length_metres(
        reference,
        "external_minor_diameter",
    )
    stress_diameter = (pitch_diameter + minor_diameter) / 2.0
    area = math.pi * stress_diameter**2 / 4.0
    return ThreadStressAreaResult(
        designation=reference.designation,
        tensile_stress_area=Area.from_square_metres(area),
        pitch_diameter=Length.from_metres(pitch_diameter),
        external_minor_diameter=Length.from_metres(minor_diameter),
        assumptions=(
            "Static axial loading.",
            "ISO 898 tensile stress area represents the threaded tensile section.",
            "Corpus geometry is candidate-only and is not an automatically approved design value.",
            "No stress concentration or safety factor is applied.",
        ),
        references=(_FASTENAL_STRESS_AREA,),
        reference_fact_ids=(pitch_fact_id, minor_fact_id),
    )


def analyze_thread_engagement(
    designation: str,
    *,
    engagement: Length,
    bolt_yield_strength: Stress,
    mating_material_shear_strength: Stress,
) -> ThreadEngagementResult:
    """Compare internal-thread stripping with bolt tensile yield.

    Internal-thread pullout follows NASA RP-1228's empirical
    ``P = pi * d_m * F_s * L / 3``. Minimum engagement is that equation
    solved for ``L`` at the corpus-backed bolt tensile-yield load.
    """

    require_type(engagement, Length, "engagement")
    require_type(bolt_yield_strength, Stress, "bolt_yield_strength")
    require_type(mating_material_shear_strength, Stress, "mating_material_shear_strength")
    engagement_metres = require_positive(engagement.metres, "engagement")
    bolt_yield_pa = require_positive(bolt_yield_strength.pascals, "bolt yield strength")
    mating_shear_pa = require_positive(
        mating_material_shear_strength.pascals,
        "mating material shear strength",
    )

    area_result = thread_tensile_stress_area(designation)
    mean_diameter = area_result.pitch_diameter.metres
    bolt_yield_load = area_result.tensile_stress_area.square_metres * bolt_yield_pa
    strip_load = math.pi * mean_diameter * mating_shear_pa * engagement_metres / 3.0
    minimum_engagement = 3.0 * bolt_yield_load / (math.pi * mean_diameter * mating_shear_pa)
    if math.isclose(strip_load, bolt_yield_load, rel_tol=1e-12, abs_tol=1e-9):
        governing: Literal["bolt_yield", "internal_thread_strip", "coincident"] = "coincident"
    elif strip_load < bolt_yield_load:
        governing = "internal_thread_strip"
    else:
        governing = "bolt_yield"

    return ThreadEngagementResult(
        designation=area_result.designation,
        tensile_stress_area=area_result.tensile_stress_area,
        bolt_yield_load=Force.from_newtons(bolt_yield_load),
        internal_thread_strip_load=Force.from_newtons(strip_load),
        minimum_engagement_for_bolt_yield=Length.from_metres(minimum_engagement),
        provided_engagement=engagement,
        governing_failure=governing,
        assumptions=(
            "Linear-elastic, static, concentric axial loading until the stated material limit.",
            "All threads over the stated engagement are complete and uniformly engaged.",
            "The pitch diameter is NASA RP-1228's mean thread diameter.",
            "The NASA empirical one-third factor accounts for thread mismatch.",
            "Supplied strengths are applicable material values at service conditions.",
            "No preload interaction, fatigue, bending, stress concentration, or safety factor is applied.",
            "Corpus geometry is candidate-only and is not an automatically approved design value.",
            WEAK_VALIDATION_ASSUMPTION,
        ),
        references=(_FASTENAL_STRESS_AREA, _NASA_PULLOUT),
        reference_fact_ids=area_result.reference_fact_ids,
    )


__all__ = [
    "ThreadEngagementResult",
    "ThreadGeometryUnavailableError",
    "ThreadStressAreaResult",
    "analyze_thread_engagement",
    "thread_tensile_stress_area",
]
