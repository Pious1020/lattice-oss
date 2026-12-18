"""Euler-Bernoulli beam cases with explicit quantities and assumptions."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from .contracts import (
    WEAK_VALIDATION_ASSUMPTION,
    FormulaReference,
    ValidationEvidence,
    require_positive,
    require_type,
)
from .units import (
    ElasticModulus,
    Force,
    Length,
    LineLoad,
    Moment,
    SecondMomentOfArea,
)

_SIMPLE_BEAM_FORMULAS = FormulaReference(
    title="Deflections of simply supported beam",
    url="https://calcresource.com/statics-simple-beam-deflections.html",
    locator="center point-load and full-span uniformly distributed load case formulas",
    validation_evidence=ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA,
)
_SIMPLE_BEAM_UDL_EXAMPLE = FormulaReference(
    title="Deflections of simply supported beam — Example 2",
    url="https://calcresource.com/statics-simple-beam-deflections.html",
    locator="10 m UDL worked example with published 0.096 m and 0.035 m deflections",
    validation_evidence=ValidationEvidence.SOURCE_PUBLISHED_VALUE,
)
_CANTILEVER_BEAM = FormulaReference(
    title="Cantilever Beam Calculator",
    url="https://calcresource.com/statics-cantilever-beam.html",
    locator="tip point-load and full-span uniformly distributed load case formulas",
    validation_evidence=ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA,
)
_RECTANGLE_SECTION = FormulaReference(
    title="Deflections of simply supported beam — Example 2",
    url="https://calcresource.com/statics-simple-beam-deflections.html",
    locator="published I values for 0.50 m x 0.30 m and 0.30 m x 0.50 m rectangles",
    validation_evidence=ValidationEvidence.SOURCE_PUBLISHED_VALUE,
)
_CIRCLE_SECTION = FormulaReference(
    title="Moment of Inertia of a Circle",
    url="https://calcresource.com/moment-of-inertia-circle.html",
    locator="centroidal circle formula I = pi d^4 / 64",
    validation_evidence=ValidationEvidence.WORKED_FROM_PUBLISHED_FORMULA,
)

_BEAM_ASSUMPTIONS = (
    "Linear-elastic Euler-Bernoulli beam behavior.",
    "Small deflection and small rotation.",
    "Static loading with constant elastic modulus and section along the span.",
    "A slender beam with negligible shear deformation.",
    "Loads, reactions, maximum moment, and maximum deflection are reported as magnitudes.",
    "Ideal supports and no local stress concentration or safety factor.",
)


@dataclass(frozen=True, slots=True)
class SectionPropertyResult:
    shape: Literal["rectangle", "solid_circle"]
    second_moment: SecondMomentOfArea
    assumptions: tuple[str, ...]
    references: tuple[FormulaReference, ...]


@dataclass(frozen=True, slots=True)
class BeamResult:
    support_case: Literal["simply_supported", "cantilever"]
    load_case: Literal["center_point", "uniform_full_span", "tip_point"]
    left_reaction: Force
    right_reaction: Force | None
    maximum_moment: Moment
    maximum_deflection: Length
    assumptions: tuple[str, ...]
    references: tuple[FormulaReference, ...]


def rectangular_section(*, width: Length, depth: Length) -> SectionPropertyResult:
    require_type(width, Length, "width")
    require_type(depth, Length, "depth")
    b = require_positive(width.metres, "width")
    h = require_positive(depth.metres, "depth")
    return SectionPropertyResult(
        shape="rectangle",
        second_moment=SecondMomentOfArea.from_metres_to_fourth(b * h**3 / 12.0),
        assumptions=(
            "The requested bending axis is centroidal and parallel to the width.",
            "The section is a complete, homogeneous rectangle.",
        ),
        references=(_RECTANGLE_SECTION,),
    )


def circular_section(*, diameter: Length) -> SectionPropertyResult:
    require_type(diameter, Length, "diameter")
    d = require_positive(diameter.metres, "diameter")
    return SectionPropertyResult(
        shape="solid_circle",
        second_moment=SecondMomentOfArea.from_metres_to_fourth(math.pi * d**4 / 64.0),
        assumptions=(
            "The requested bending axis is centroidal.",
            "The section is a complete, homogeneous solid circle.",
            WEAK_VALIDATION_ASSUMPTION,
        ),
        references=(_CIRCLE_SECTION,),
    )


def _beam_inputs(
    span: Length,
    elastic_modulus: ElasticModulus,
    second_moment: SecondMomentOfArea,
) -> tuple[float, float, float]:
    require_type(span, Length, "span")
    require_type(elastic_modulus, ElasticModulus, "elastic_modulus")
    require_type(second_moment, SecondMomentOfArea, "second_moment")
    return (
        require_positive(span.metres, "span"),
        require_positive(elastic_modulus.pascals, "elastic modulus"),
        require_positive(second_moment.metres_to_fourth, "second moment of area"),
    )


def simply_supported_center_point_load(
    *,
    span: Length,
    load: Force,
    elastic_modulus: ElasticModulus,
    second_moment: SecondMomentOfArea,
) -> BeamResult:
    length, modulus, inertia = _beam_inputs(span, elastic_modulus, second_moment)
    require_type(load, Force, "load")
    force = require_positive(load.newtons, "load")
    return BeamResult(
        support_case="simply_supported",
        load_case="center_point",
        left_reaction=Force.from_newtons(force / 2.0),
        right_reaction=Force.from_newtons(force / 2.0),
        maximum_moment=Moment.from_newton_metres(force * length / 4.0),
        maximum_deflection=Length.from_metres(force * length**3 / (48.0 * modulus * inertia)),
        assumptions=_BEAM_ASSUMPTIONS
        + ("The point load acts exactly at midspan.", WEAK_VALIDATION_ASSUMPTION),
        references=(_SIMPLE_BEAM_FORMULAS,),
    )


def simply_supported_uniform_load(
    *,
    span: Length,
    load: LineLoad,
    elastic_modulus: ElasticModulus,
    second_moment: SecondMomentOfArea,
) -> BeamResult:
    length, modulus, inertia = _beam_inputs(span, elastic_modulus, second_moment)
    require_type(load, LineLoad, "load")
    line_load = require_positive(load.newtons_per_metre, "load")
    total = line_load * length
    return BeamResult(
        support_case="simply_supported",
        load_case="uniform_full_span",
        left_reaction=Force.from_newtons(total / 2.0),
        right_reaction=Force.from_newtons(total / 2.0),
        maximum_moment=Moment.from_newton_metres(line_load * length**2 / 8.0),
        maximum_deflection=Length.from_metres(
            5.0 * line_load * length**4 / (384.0 * modulus * inertia)
        ),
        assumptions=_BEAM_ASSUMPTIONS
        + ("The uniform load covers the complete span.", WEAK_VALIDATION_ASSUMPTION),
        references=(_SIMPLE_BEAM_UDL_EXAMPLE, _SIMPLE_BEAM_FORMULAS),
    )


def cantilever_tip_point_load(
    *,
    span: Length,
    load: Force,
    elastic_modulus: ElasticModulus,
    second_moment: SecondMomentOfArea,
) -> BeamResult:
    length, modulus, inertia = _beam_inputs(span, elastic_modulus, second_moment)
    require_type(load, Force, "load")
    force = require_positive(load.newtons, "load")
    return BeamResult(
        support_case="cantilever",
        load_case="tip_point",
        left_reaction=Force.from_newtons(force),
        right_reaction=None,
        maximum_moment=Moment.from_newton_metres(force * length),
        maximum_deflection=Length.from_metres(force * length**3 / (3.0 * modulus * inertia)),
        assumptions=_BEAM_ASSUMPTIONS
        + ("The point load acts at the free end.", WEAK_VALIDATION_ASSUMPTION),
        references=(_CANTILEVER_BEAM,),
    )


def cantilever_uniform_load(
    *,
    span: Length,
    load: LineLoad,
    elastic_modulus: ElasticModulus,
    second_moment: SecondMomentOfArea,
) -> BeamResult:
    length, modulus, inertia = _beam_inputs(span, elastic_modulus, second_moment)
    require_type(load, LineLoad, "load")
    line_load = require_positive(load.newtons_per_metre, "load")
    total = line_load * length
    return BeamResult(
        support_case="cantilever",
        load_case="uniform_full_span",
        left_reaction=Force.from_newtons(total),
        right_reaction=None,
        maximum_moment=Moment.from_newton_metres(line_load * length**2 / 2.0),
        maximum_deflection=Length.from_metres(line_load * length**4 / (8.0 * modulus * inertia)),
        assumptions=_BEAM_ASSUMPTIONS
        + ("The uniform load covers the complete span.", WEAK_VALIDATION_ASSUMPTION),
        references=(_CANTILEVER_BEAM,),
    )


__all__ = [
    "BeamResult",
    "SectionPropertyResult",
    "cantilever_tip_point_load",
    "cantilever_uniform_load",
    "circular_section",
    "rectangular_section",
    "simply_supported_center_point_load",
    "simply_supported_uniform_load",
]
