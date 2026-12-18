"""Host-validated generator for a deep-groove ball-bearing assembly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping

from pydantic import Field, model_validator

from ..schema import (
    CompatibilitySignature,
    ExpectedOutput,
    FrozenModel,
    LicenseDecision,
    ParameterSpec,
    Provenance,
    RecipeRecord,
    make_source,
)


BALL_BEARING_RECIPE_SOURCE = """import cadquery as cq
import math


def build(params):
    bore_radius = params["bore_diameter_mm"] / 2.0
    outer_radius = params["outer_diameter_mm"] / 2.0
    width = params["width_mm"]
    ball_radius = params["ball_diameter_mm"] / 2.0
    ball_count = params["ball_count"]
    pitch_radius = (bore_radius + outer_radius) / 2.0
    radial_clearance = 0.1

    inner_ring = (
        cq.Workplane("XY")
        .circle(pitch_radius - ball_radius - radial_clearance)
        .circle(bore_radius)
        .extrude(width)
    )
    outer_ring = (
        cq.Workplane("XY")
        .circle(outer_radius)
        .circle(pitch_radius + ball_radius + radial_clearance)
        .extrude(width)
    )
    bearing = inner_ring.union(outer_ring)
    for index in range(ball_count):
        angle = 2.0 * math.pi * index / ball_count
        ball = (
            cq.Workplane(
                "XY",
                origin=(pitch_radius * math.cos(angle), pitch_radius * math.sin(angle), width / 2.0),
            )
            .sphere(ball_radius)
        )
        bearing = bearing.union(ball)
    return bearing
"""


class BallBearingParameters(FrozenModel):
    """ISO-style bearing-envelope dimensions and its visible rolling elements."""

    ball_count: int = Field(ge=6, le=32)
    ball_diameter_mm: float = Field(ge=2.0, le=25.0)
    bore_diameter_mm: float = Field(ge=6.0, le=120.0)
    outer_diameter_mm: float = Field(ge=16.0, le=240.0)
    width_mm: float = Field(ge=4.0, le=60.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> BallBearingParameters:
        radial_build = (self.outer_diameter_mm - self.bore_diameter_mm) / 2.0
        pitch_diameter = (self.outer_diameter_mm + self.bore_diameter_mm) / 2.0
        if radial_build < self.ball_diameter_mm * 2.0:
            raise ValueError("bearing radial build cannot contain both raceways and balls")
        if self.width_mm < self.ball_diameter_mm * 1.05:
            raise ValueError("bearing width does not contain the ball diameter")
        if self.ball_count * self.ball_diameter_mm * 1.05 >= 3.141592653589793 * pitch_diameter:
            raise ValueError("rolling elements overlap around the bearing pitch circle")
        return self

    def runner_parameters(self) -> dict[str, float | int]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedBallBearingRecipe:
    record: RecipeRecord
    parameters: BallBearingParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float | int]:
        return self.parameters.runner_parameters()


def _number_parameter(key: str, minimum: float, maximum: float) -> ParameterSpec:
    return ParameterSpec(
        key=key, kind="number", required=True, unit="mm", minimum=minimum, maximum=maximum
    )


def ball_bearing_recipe_record() -> RecipeRecord:
    """Return the quarantined deep-groove ball-bearing assembly record."""

    return RecipeRecord(
        recipe_id="rcp-lattice-deep-groove-ball-bearing-v1",
        display_name="Parametric deep-groove ball bearing with rolling elements",
        compatibility=CompatibilitySignature(
            part_family="ball_bearing",
            interface_kinds=("housing_bore", "shaft_journal"),
            features=("inner_race", "outer_race", "rolling_balls"),
            processes=("purchased",),
        ),
        parameters=(
            ParameterSpec(key="ball_count", kind="integer", required=True, minimum=6, maximum=32),
            _number_parameter("ball_diameter_mm", 2.0, 25.0),
            _number_parameter("bore_diameter_mm", 6.0, 120.0),
            _number_parameter("outer_diameter_mm", 16.0, 240.0),
            _number_parameter("width_mm", 4.0, 60.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(BALL_BEARING_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-engine-deep-groove-ball-bearing",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_ball_bearing(values: Mapping[str, Any]) -> ParameterizedBallBearingRecipe:
    """Validate a complete ball-bearing selection before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("ball-bearing parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("ball-bearing parameters could not be copied") from exc
    record = ball_bearing_recipe_record()
    parameters = BallBearingParameters.model_validate(record.validate_parameters(copied))
    return ParameterizedBallBearingRecipe(record=record, parameters=parameters)


__all__ = [
    "BALL_BEARING_RECIPE_SOURCE",
    "BallBearingParameters",
    "ParameterizedBallBearingRecipe",
    "ball_bearing_recipe_record",
    "parameterize_ball_bearing",
]
