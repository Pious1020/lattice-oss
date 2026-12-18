"""Host-validated generator for crankshaft main journals and output shaft."""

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


CRANKSHAFT_SHAFT_RECIPE_SOURCE = """import cadquery as cq


def build(params):
    journal_radius = params["main_journal_diameter_mm"] / 2.0
    journal_length = params["main_journal_length_mm"]
    throw_radius = params["throw_interface_diameter_mm"] / 2.0
    throw_length = params["throw_interface_length_mm"]
    output_radius = params["output_stub_diameter_mm"] / 2.0
    output_length = params["output_stub_length_mm"]
    keyway_width = params["output_keyway_width_mm"]
    keyway_depth = params["output_keyway_depth_mm"]

    left_journal = cq.Workplane("XY").circle(journal_radius).extrude(journal_length)
    throw_land = (
        cq.Workplane("XY", origin=(0.0, 0.0, journal_length))
        .circle(throw_radius)
        .extrude(throw_length)
    )
    right_journal_z = journal_length + throw_length
    right_journal = (
        cq.Workplane("XY", origin=(0.0, 0.0, right_journal_z))
        .circle(journal_radius)
        .extrude(journal_length)
    )
    output_z = right_journal_z + journal_length
    output_stub = (
        cq.Workplane("XY", origin=(0.0, 0.0, output_z))
        .circle(output_radius)
        .extrude(output_length)
    )
    shaft = left_journal.union(throw_land).union(right_journal).union(output_stub)
    keyway = (
        cq.Workplane("XY", origin=(output_radius - keyway_depth, -keyway_width / 2.0, output_z))
        .rect(keyway_depth * 2.0, keyway_width)
        .extrude(output_length + 1.0)
    )
    return shaft.cut(keyway)
"""


class CrankshaftShaftParameters(FrozenModel):
    """Main-bearing and output-interface dimensions for a crankshaft shaft."""

    main_journal_diameter_mm: float = Field(ge=15.0, le=100.0)
    main_journal_length_mm: float = Field(ge=8.0, le=80.0)
    throw_interface_diameter_mm: float = Field(ge=20.0, le=140.0)
    throw_interface_length_mm: float = Field(ge=8.0, le=80.0)
    output_stub_diameter_mm: float = Field(ge=10.0, le=100.0)
    output_stub_length_mm: float = Field(ge=10.0, le=120.0)
    output_keyway_width_mm: float = Field(ge=2.0, le=20.0)
    output_keyway_depth_mm: float = Field(ge=1.0, le=12.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> CrankshaftShaftParameters:
        if self.throw_interface_diameter_mm < self.main_journal_diameter_mm:
            raise ValueError("throw interface must support the main-journal diameter")
        if self.output_stub_diameter_mm > self.main_journal_diameter_mm:
            raise ValueError("output stub cannot exceed the supported main journal")
        if self.output_keyway_width_mm >= self.output_stub_diameter_mm * 0.7:
            raise ValueError("output keyway is too wide for the output stub")
        if self.output_keyway_depth_mm >= self.output_stub_diameter_mm / 2.0:
            raise ValueError("output keyway reaches the output-stub axis")
        if self.output_stub_length_mm < self.output_keyway_width_mm:
            raise ValueError("output stub is shorter than its keyway width")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedCrankshaftShaftRecipe:
    record: RecipeRecord
    parameters: CrankshaftShaftParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float]:
        return self.parameters.runner_parameters()


def _number_parameter(key: str, minimum: float, maximum: float) -> ParameterSpec:
    return ParameterSpec(
        key=key, kind="number", required=True, unit="mm", minimum=minimum, maximum=maximum
    )


def crankshaft_shaft_recipe_record() -> RecipeRecord:
    """Return the quarantined crankshaft shaft, separate from its throw."""

    return RecipeRecord(
        recipe_id="rcp-lattice-crankshaft-shaft-v1",
        display_name="Parametric crankshaft main-journal and output shaft",
        compatibility=CompatibilitySignature(
            part_family="crankshaft_shaft",
            interface_kinds=("crank_throw", "main_bearing", "output_shaft"),
            features=("keyed_output_stub", "main_journals", "throw_interface"),
            processes=("subtractive",),
        ),
        parameters=(
            _number_parameter("main_journal_diameter_mm", 15.0, 100.0),
            _number_parameter("main_journal_length_mm", 8.0, 80.0),
            _number_parameter("output_keyway_depth_mm", 1.0, 12.0),
            _number_parameter("output_keyway_width_mm", 2.0, 20.0),
            _number_parameter("output_stub_diameter_mm", 10.0, 100.0),
            _number_parameter("output_stub_length_mm", 10.0, 120.0),
            _number_parameter("throw_interface_diameter_mm", 20.0, 140.0),
            _number_parameter("throw_interface_length_mm", 8.0, 80.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(CRANKSHAFT_SHAFT_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-engine-crankshaft-shaft",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_crankshaft_shaft(values: Mapping[str, Any]) -> ParameterizedCrankshaftShaftRecipe:
    """Validate a complete crankshaft-shaft selection before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("crankshaft-shaft parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("crankshaft-shaft parameters could not be copied") from exc
    record = crankshaft_shaft_recipe_record()
    parameters = CrankshaftShaftParameters.model_validate(record.validate_parameters(copied))
    return ParameterizedCrankshaftShaftRecipe(record=record, parameters=parameters)


__all__ = [
    "CRANKSHAFT_SHAFT_RECIPE_SOURCE",
    "CrankshaftShaftParameters",
    "ParameterizedCrankshaftShaftRecipe",
    "crankshaft_shaft_recipe_record",
    "parameterize_crankshaft_shaft",
]
