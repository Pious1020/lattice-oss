"""Host-validated generator for a camshaft shaft apart from its lobes."""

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


CAMSHAFT_SHAFT_RECIPE_SOURCE = """import cadquery as cq


def build(params):
    journal_radius = params["bearing_journal_diameter_mm"] / 2.0
    journal_length = params["bearing_journal_length_mm"]
    land_radius = params["lobe_land_diameter_mm"] / 2.0
    land_length = params["lobe_land_length_mm"]
    drive_radius = params["drive_stub_diameter_mm"] / 2.0
    drive_length = params["drive_stub_length_mm"]
    keyway_width = params["drive_keyway_width_mm"]
    keyway_depth = params["drive_keyway_depth_mm"]

    drive_stub = cq.Workplane("XY").circle(drive_radius).extrude(drive_length)
    left_journal = (
        cq.Workplane("XY", origin=(0.0, 0.0, drive_length))
        .circle(journal_radius)
        .extrude(journal_length)
    )
    land_z = drive_length + journal_length
    lobe_land = (
        cq.Workplane("XY", origin=(0.0, 0.0, land_z))
        .circle(land_radius)
        .extrude(land_length)
    )
    right_journal = (
        cq.Workplane("XY", origin=(0.0, 0.0, land_z + land_length))
        .circle(journal_radius)
        .extrude(journal_length)
    )
    shaft = drive_stub.union(left_journal).union(lobe_land).union(right_journal)
    keyway = (
        cq.Workplane("XY", origin=(drive_radius - keyway_depth, -keyway_width / 2.0, 0.0))
        .rect(keyway_depth * 2.0, keyway_width)
        .extrude(drive_length + 1.0)
    )
    return shaft.cut(keyway)
"""


class CamshaftShaftParameters(FrozenModel):
    """Bearing journals, lobe land, and timing-drive dimensions for a camshaft."""

    bearing_journal_diameter_mm: float = Field(ge=8.0, le=60.0)
    bearing_journal_length_mm: float = Field(ge=6.0, le=60.0)
    lobe_land_diameter_mm: float = Field(ge=10.0, le=70.0)
    lobe_land_length_mm: float = Field(ge=8.0, le=80.0)
    drive_stub_diameter_mm: float = Field(ge=6.0, le=50.0)
    drive_stub_length_mm: float = Field(ge=8.0, le=80.0)
    drive_keyway_width_mm: float = Field(ge=1.5, le=12.0)
    drive_keyway_depth_mm: float = Field(ge=0.8, le=8.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> CamshaftShaftParameters:
        if self.lobe_land_diameter_mm < self.bearing_journal_diameter_mm:
            raise ValueError("lobe land must support the bearing-journal diameter")
        if self.drive_stub_diameter_mm > self.bearing_journal_diameter_mm:
            raise ValueError("timing drive stub cannot exceed the bearing journals")
        if self.drive_keyway_width_mm >= self.drive_stub_diameter_mm * 0.7:
            raise ValueError("timing-drive keyway is too wide for its stub")
        if self.drive_keyway_depth_mm >= self.drive_stub_diameter_mm / 2.0:
            raise ValueError("timing-drive keyway reaches the shaft axis")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedCamshaftShaftRecipe:
    record: RecipeRecord
    parameters: CamshaftShaftParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float]:
        return self.parameters.runner_parameters()


def _number_parameter(key: str, minimum: float, maximum: float) -> ParameterSpec:
    return ParameterSpec(
        key=key, kind="number", required=True, unit="mm", minimum=minimum, maximum=maximum
    )


def camshaft_shaft_recipe_record() -> RecipeRecord:
    """Return the quarantined camshaft shaft, not a cam lobe."""

    return RecipeRecord(
        recipe_id="rcp-lattice-camshaft-shaft-v1",
        display_name="Parametric camshaft bearing and timing-drive shaft",
        compatibility=CompatibilitySignature(
            part_family="camshaft_shaft",
            interface_kinds=("cam_bearing", "cam_lobe", "timing_drive"),
            features=("bearing_journals", "keyed_drive_stub", "lobe_land"),
            processes=("subtractive",),
        ),
        parameters=(
            _number_parameter("bearing_journal_diameter_mm", 8.0, 60.0),
            _number_parameter("bearing_journal_length_mm", 6.0, 60.0),
            _number_parameter("drive_keyway_depth_mm", 0.8, 8.0),
            _number_parameter("drive_keyway_width_mm", 1.5, 12.0),
            _number_parameter("drive_stub_diameter_mm", 6.0, 50.0),
            _number_parameter("drive_stub_length_mm", 8.0, 80.0),
            _number_parameter("lobe_land_diameter_mm", 10.0, 70.0),
            _number_parameter("lobe_land_length_mm", 8.0, 80.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(CAMSHAFT_SHAFT_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-engine-camshaft-shaft",
            author="lattice-recipe-library",
            created_at_utc="2026-07-29T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_camshaft_shaft(values: Mapping[str, Any]) -> ParameterizedCamshaftShaftRecipe:
    """Validate a complete camshaft-shaft selection before CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("camshaft-shaft parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("camshaft-shaft parameters could not be copied") from exc
    record = camshaft_shaft_recipe_record()
    parameters = CamshaftShaftParameters.model_validate(record.validate_parameters(copied))
    return ParameterizedCamshaftShaftRecipe(record=record, parameters=parameters)


__all__ = [
    "CAMSHAFT_SHAFT_RECIPE_SOURCE",
    "CamshaftShaftParameters",
    "ParameterizedCamshaftShaftRecipe",
    "camshaft_shaft_recipe_record",
    "parameterize_camshaft_shaft",
]
