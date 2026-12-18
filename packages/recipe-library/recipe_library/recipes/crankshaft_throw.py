"""Host-validated parametric generator for a single crankshaft throw."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Mapping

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


CRANKSHAFT_THROW_RECIPE_SOURCE = '''import cadquery as cq


def build(params):
    counterweight_offset = params["counterweight_offset_mm"]
    counterweight_radius = params["counterweight_diameter_mm"] / 2.0
    main_journal_length = params["main_journal_length_mm"]
    main_radius = params["main_journal_diameter_mm"] / 2.0
    radial_wall = params["minimum_web_radial_wall_mm"]
    rod_journal_length = params["rod_journal_length_mm"]
    rod_radius = params["rod_journal_diameter_mm"] / 2.0
    throw_offset = params["throw_offset_mm"]
    web_thickness = params["web_thickness_mm"]

    main_web_radius = main_radius + radial_wall
    rod_boss_radius = rod_radius + radial_wall
    bridge_width = min(main_web_radius * 2.0, rod_boss_radius * 2.0)
    left_web_z = main_journal_length
    rod_z = left_web_z + web_thickness
    right_web_z = rod_z + rod_journal_length
    right_main_z = right_web_z + web_thickness

    left_main = (
        cq.Workplane("XY")
        .circle(main_radius)
        .extrude(main_journal_length)
    )
    left_web = (
        cq.Workplane("XY", origin=(0.0, 0.0, left_web_z))
        .circle(main_web_radius)
        .extrude(web_thickness)
    )
    left_rod_boss = (
        cq.Workplane("XY", origin=(throw_offset, 0.0, left_web_z))
        .circle(rod_boss_radius)
        .extrude(web_thickness)
    )
    left_bridge = (
        cq.Workplane("XY", origin=(throw_offset / 2.0, 0.0, left_web_z))
        .rect(throw_offset + main_web_radius, bridge_width)
        .extrude(web_thickness)
    )
    left_counterweight = (
        cq.Workplane("XY", origin=(-counterweight_offset, 0.0, left_web_z))
        .circle(counterweight_radius)
        .extrude(web_thickness)
    )
    left_web = (
        left_web
        .union(left_rod_boss)
        .union(left_bridge)
        .union(left_counterweight)
    )

    rod_journal = (
        cq.Workplane("XY", origin=(throw_offset, 0.0, rod_z))
        .circle(rod_radius)
        .extrude(rod_journal_length)
    )
    right_web = (
        cq.Workplane("XY", origin=(0.0, 0.0, right_web_z))
        .circle(main_web_radius)
        .extrude(web_thickness)
    )
    right_rod_boss = (
        cq.Workplane("XY", origin=(throw_offset, 0.0, right_web_z))
        .circle(rod_boss_radius)
        .extrude(web_thickness)
    )
    right_bridge = (
        cq.Workplane("XY", origin=(throw_offset / 2.0, 0.0, right_web_z))
        .rect(throw_offset + main_web_radius, bridge_width)
        .extrude(web_thickness)
    )
    right_counterweight = (
        cq.Workplane("XY", origin=(-counterweight_offset, 0.0, right_web_z))
        .circle(counterweight_radius)
        .extrude(web_thickness)
    )
    right_web = (
        right_web
        .union(right_rod_boss)
        .union(right_bridge)
        .union(right_counterweight)
    )
    right_main = (
        cq.Workplane("XY", origin=(0.0, 0.0, right_main_z))
        .circle(main_radius)
        .extrude(main_journal_length)
    )
    return (
        left_main
        .union(left_web)
        .union(rod_journal)
        .union(right_web)
        .union(right_main)
    )
'''


class DeclaredRelationalDefault(FrozenModel):
    """Reviewable relation used only when a brief omits a recipe parameter."""

    parameter: str
    relation: str
    rationale: str
    basis: Literal["geometric_relation", "rule_of_thumb"]
    formula: Literal[
        "counterweight_diameter",
        "counterweight_offset",
        "minimum_web_radial_wall",
        "web_thickness",
    ]
    dependencies: tuple[str, ...]
    minimum: float
    maximum: float
    unit: Literal["mm"] = "mm"

    @model_validator(mode="after")
    def validate_contract(self) -> DeclaredRelationalDefault:
        if self.minimum > self.maximum:
            raise ValueError("declared-default minimum exceeds maximum")
        if not self.dependencies or len(self.dependencies) != len(set(self.dependencies)):
            raise ValueError("declared-default dependencies must be unique and non-empty")
        return self

    def evaluate(self, values: Mapping[str, Any]) -> float:
        """Evaluate and clamp the declared relation against its documented bounds."""

        if self.formula == "minimum_web_radial_wall":
            base = min(
                float(values["main_journal_diameter_mm"]),
                float(values["rod_journal_diameter_mm"]),
            ) * 0.10
        elif self.formula == "counterweight_diameter":
            main_radius = float(values["main_journal_diameter_mm"]) / 2.0
            rod_radius = float(values["rod_journal_diameter_mm"]) / 2.0
            wall = float(values["minimum_web_radial_wall_mm"])
            base = 2.0 * max(rod_radius + wall, (main_radius + wall) * 1.05)
        elif self.formula == "counterweight_offset":
            main_radius = float(values["main_journal_diameter_mm"]) / 2.0
            wall = float(values["minimum_web_radial_wall_mm"])
            counterweight_radius = float(values["counterweight_diameter_mm"]) / 2.0
            base = main_radius + 3.5 * wall - counterweight_radius
        else:
            wall = float(values["minimum_web_radial_wall_mm"])
            bearing_length = min(
                float(values["main_journal_length_mm"]),
                float(values["rod_journal_length_mm"]),
            )
            base = max(wall, bearing_length * 0.60)
        return min(max(base, self.minimum), self.maximum)


class CrankshaftThrowRecipeRecord(RecipeRecord):
    """Recipe record extended with executable, serialized default provenance."""

    declared_defaults: tuple[DeclaredRelationalDefault, ...]

    @model_validator(mode="after")
    def validate_declared_defaults(self) -> CrankshaftThrowRecipeRecord:
        specs = {spec.key: spec for spec in self.parameters}
        keys = tuple(rule.parameter for rule in self.declared_defaults)
        if keys != tuple(sorted(keys)) or len(keys) != len(set(keys)):
            raise ValueError("declared defaults must have unique keys in sorted order")
        for rule in self.declared_defaults:
            if rule.parameter not in specs:
                raise ValueError("declared default names an unknown recipe parameter")
            if any(dependency not in specs for dependency in rule.dependencies):
                raise ValueError("declared default dependency is not a recipe parameter")
            if rule.parameter in rule.dependencies:
                raise ValueError("declared default cannot depend on itself")
            spec = specs[rule.parameter]
            if (float(spec.minimum), float(spec.maximum)) != (
                rule.minimum,
                rule.maximum,
            ):
                raise ValueError("declared-default bounds disagree with parameter bounds")
        return self

    def resolve_declared_defaults(self, values: Mapping[str, Any]) -> dict[str, Any]:
        """Fill omitted internals while preserving every explicitly supplied value."""

        resolved = dict(values)
        pending = list(self.declared_defaults)
        while pending:
            deferred: list[DeclaredRelationalDefault] = []
            made_progress = False
            for rule in pending:
                if rule.parameter in resolved:
                    made_progress = True
                    continue
                if any(dependency not in resolved for dependency in rule.dependencies):
                    deferred.append(rule)
                    continue
                resolved[rule.parameter] = rule.evaluate(resolved)
                made_progress = True
            if not made_progress:
                missing = sorted(
                    {
                        dependency
                        for rule in deferred
                        for dependency in rule.dependencies
                        if dependency not in resolved
                    }
                )
                raise ValueError(
                    f"crankshaft-throw declared defaults require source parameters: {missing!r}"
                )
            pending = deferred
        return resolved


CRANKSHAFT_THROW_DECLARED_DEFAULTS = (
    DeclaredRelationalDefault(
        parameter="counterweight_diameter_mm",
        relation=(
            "clamp(2 * max(0.5 * rod_journal_diameter_mm + "
            "minimum_web_radial_wall_mm, 1.05 * (0.5 * "
            "main_journal_diameter_mm + minimum_web_radial_wall_mm)), "
            "30.0 mm, 180.0 mm)"
        ),
        rationale=(
            "Uses a slightly enlarged main-web envelope or the supported rod-boss "
            "envelope, whichever is larger, as a generic counterweight starting size. "
            "It is a packaging rule of thumb, not a mass-balance derivation."
        ),
        basis="rule_of_thumb",
        formula="counterweight_diameter",
        dependencies=(
            "main_journal_diameter_mm",
            "minimum_web_radial_wall_mm",
            "rod_journal_diameter_mm",
        ),
        minimum=30.0,
        maximum=180.0,
    ),
    DeclaredRelationalDefault(
        parameter="counterweight_offset_mm",
        relation=(
            "clamp(0.5 * main_journal_diameter_mm + 3.5 * "
            "minimum_web_radial_wall_mm - 0.5 * counterweight_diameter_mm, "
            "5.0 mm, 80.0 mm)"
        ),
        rationale=(
            "Positions the generic counterweight so it projects beyond and still overlaps "
            "the web under this recipe's checks. The 3.5-wall placement is a rule of "
            "thumb, not a balance or stress solution."
        ),
        basis="rule_of_thumb",
        formula="counterweight_offset",
        dependencies=(
            "counterweight_diameter_mm",
            "main_journal_diameter_mm",
            "minimum_web_radial_wall_mm",
        ),
        minimum=5.0,
        maximum=80.0,
    ),
    DeclaredRelationalDefault(
        parameter="minimum_web_radial_wall_mm",
        relation=(
            "clamp(0.10 * min(main_journal_diameter_mm, "
            "rod_journal_diameter_mm), 2.0 mm, 20.0 mm)"
        ),
        rationale=(
            "Uses ten percent of the smaller journal diameter as a preliminary web and "
            "boss wall. It is a recipe rule of thumb, not a strength or fatigue derivation."
        ),
        basis="rule_of_thumb",
        formula="minimum_web_radial_wall",
        dependencies=("main_journal_diameter_mm", "rod_journal_diameter_mm"),
        minimum=2.0,
        maximum=20.0,
    ),
    DeclaredRelationalDefault(
        parameter="web_thickness_mm",
        relation=(
            "clamp(max(minimum_web_radial_wall_mm, 0.60 * "
            "min(main_journal_length_mm, rod_journal_length_mm)), 5.0 mm, 50.0 mm)"
        ),
        rationale=(
            "Uses sixty percent of the shorter journal length while retaining at least "
            "the resolved radial wall. This is a robust proportioning rule of thumb, "
            "not an axial stress derivation."
        ),
        basis="rule_of_thumb",
        formula="web_thickness",
        dependencies=(
            "main_journal_length_mm",
            "minimum_web_radial_wall_mm",
            "rod_journal_length_mm",
        ),
        minimum=5.0,
        maximum=50.0,
    ),
)


class CrankshaftThrowParameters(FrozenModel):
    """Crank throw dimensions with host-side journal, web, and balance contracts."""

    counterweight_diameter_mm: float = Field(ge=30.0, le=180.0)
    counterweight_offset_mm: float = Field(ge=5.0, le=80.0)
    main_journal_diameter_mm: float = Field(ge=15.0, le=100.0)
    main_journal_length_mm: float = Field(ge=8.0, le=80.0)
    minimum_web_radial_wall_mm: float = Field(ge=2.0, le=20.0)
    rod_journal_diameter_mm: float = Field(ge=12.0, le=90.0)
    rod_journal_length_mm: float = Field(ge=8.0, le=80.0)
    throw_offset_mm: float = Field(ge=5.0, le=75.0)
    web_thickness_mm: float = Field(ge=5.0, le=50.0)

    @model_validator(mode="after")
    def validate_geometry_relations(self) -> CrankshaftThrowParameters:
        main_radius = self.main_journal_diameter_mm / 2.0
        rod_radius = self.rod_journal_diameter_mm / 2.0
        radial_wall = self.minimum_web_radial_wall_mm
        main_web_radius = main_radius + radial_wall
        rod_boss_radius = rod_radius + radial_wall
        counterweight_radius = self.counterweight_diameter_mm / 2.0

        if self.web_thickness_mm < radial_wall:
            raise ValueError("web axial thickness is below its minimum radial wall")
        if self.web_thickness_mm > min(
            self.main_journal_length_mm * 2.0,
            self.rod_journal_length_mm * 2.0,
        ):
            raise ValueError("web thickness is disproportionate to both journal bearings")
        if self.throw_offset_mm + rod_boss_radius <= main_web_radius:
            raise ValueError("rod-journal boss is swallowed by the main web; throw is ambiguous")
        if self.throw_offset_mm > main_web_radius + rod_boss_radius - radial_wall:
            raise ValueError("rod-journal boss cannot overlap the connecting web by its minimum wall")
        if self.counterweight_offset_mm >= main_web_radius + counterweight_radius - radial_wall:
            raise ValueError("counterweight does not overlap the web by its minimum radial wall")
        if self.counterweight_offset_mm + counterweight_radius <= main_web_radius + radial_wall:
            raise ValueError("counterweight does not project beyond the main-journal web")
        if self.counterweight_diameter_mm < self.rod_journal_diameter_mm + 2.0 * radial_wall:
            raise ValueError("counterweight is smaller than the supported rod-journal boss")
        return self

    def runner_parameters(self) -> dict[str, float]:
        return self.model_dump(mode="python")


@dataclass(frozen=True, slots=True)
class ParameterizedCrankshaftThrowRecipe:
    """Immutable recipe record paired with validated crank-throw parameters."""

    record: RecipeRecord
    parameters: CrankshaftThrowParameters

    @property
    def source(self) -> str:
        return self.record.source.text

    def runner_parameters(self) -> dict[str, float]:
        return self.parameters.runner_parameters()


def _number_parameter(key: str, minimum: float, maximum: float) -> ParameterSpec:
    return ParameterSpec(
        key=key,
        kind="number",
        required=True,
        unit="mm",
        minimum=minimum,
        maximum=maximum,
    )


def crankshaft_throw_recipe_record() -> CrankshaftThrowRecipeRecord:
    """Return the deterministic quarantined single-throw generator record."""

    return CrankshaftThrowRecipeRecord(
        recipe_id="rcp-lattice-crankshaft-throw-v1",
        display_name="Parametric twin-web crankshaft throw",
        compatibility=CompatibilitySignature(
            part_family="crankshaft_throw",
            interface_kinds=("main_bearing", "rod_bearing"),
            features=("counterweight", "main_journals", "offset_rod_journal", "twin_webs"),
            processes=("subtractive",),
        ),
        declared_defaults=CRANKSHAFT_THROW_DECLARED_DEFAULTS,
        parameters=(
            _number_parameter("counterweight_diameter_mm", 30.0, 180.0),
            _number_parameter("counterweight_offset_mm", 5.0, 80.0),
            _number_parameter("main_journal_diameter_mm", 15.0, 100.0),
            _number_parameter("main_journal_length_mm", 8.0, 80.0),
            _number_parameter("minimum_web_radial_wall_mm", 2.0, 20.0),
            _number_parameter("rod_journal_diameter_mm", 12.0, 90.0),
            _number_parameter("rod_journal_length_mm", 8.0, 80.0),
            _number_parameter("throw_offset_mm", 5.0, 75.0),
            _number_parameter("web_thickness_mm", 5.0, 50.0),
        ),
        expected_outputs=(
            ExpectedOutput(kind="geometry_facts"),
            ExpectedOutput(kind="step"),
            ExpectedOutput(kind="stl"),
        ),
        source=make_source(CRANKSHAFT_THROW_RECIPE_SOURCE),
        license=LicenseDecision(
            license_id="LicenseRef-Proprietary",
            approval_status="approved",
            redistribution="allowed",
            decision_record="lattice-local-purpose-built-recipe-v1",
            decided_by="recipe-library",
        ),
        provenance=Provenance(
            origin="local_hand_authored",
            source_ref="phase-b3-reciprocating-engine-crankshaft-throw",
            author="lattice-recipe-library",
            created_at_utc="2026-07-28T00:00:00Z",
        ),
        admission_status="quarantined",
        validation_history=(),
    )


def parameterize_crankshaft_throw(
    values: Mapping[str, Any],
) -> ParameterizedCrankshaftThrowRecipe:
    """Validate a complete crank-throw selection before any CAD execution."""

    if not isinstance(values, Mapping):
        raise ValueError("crankshaft-throw parameters must be a mapping")
    try:
        copied = dict(values)
    except (TypeError, ValueError) as exc:
        raise ValueError("crankshaft-throw parameters could not be copied") from exc
    record = crankshaft_throw_recipe_record()
    resolved = record.resolve_declared_defaults(copied)
    independently_validated = record.validate_parameters(resolved)
    parameters = CrankshaftThrowParameters.model_validate(independently_validated)
    return ParameterizedCrankshaftThrowRecipe(record=record, parameters=parameters)


__all__ = [
    "CRANKSHAFT_THROW_DECLARED_DEFAULTS",
    "CRANKSHAFT_THROW_RECIPE_SOURCE",
    "CrankshaftThrowParameters",
    "CrankshaftThrowRecipeRecord",
    "DeclaredRelationalDefault",
    "ParameterizedCrankshaftThrowRecipe",
    "crankshaft_throw_recipe_record",
    "parameterize_crankshaft_throw",
]
