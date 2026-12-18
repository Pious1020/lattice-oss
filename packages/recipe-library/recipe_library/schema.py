"""Bounded, immutable recipe records and measured validation bindings."""

from __future__ import annotations

import math
import re
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from .hashing import sha256_bytes


MAX_SOURCE_BYTES = 256 * 1024
MAX_PARAMETERS = 32
MAX_VALIDATIONS = 64
MAX_TOKEN_ITEMS = 32

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
RecipeId = Annotated[
    str,
    StringConstraints(pattern=r"^rcp-[a-z0-9]+(?:-[a-z0-9]+)*$", min_length=5, max_length=64),
]
ValidationId = Annotated[
    str,
    StringConstraints(pattern=r"^val-[a-z0-9]+(?:-[a-z0-9]+)*$", min_length=5, max_length=64),
]
GenerationId = Annotated[
    str,
    StringConstraints(pattern=r"^gen-[a-z0-9]+(?:-[a-z0-9]+)*$", min_length=5, max_length=96),
]
CanonicalToken = Annotated[
    str,
    StringConstraints(pattern=r"^[a-z][a-z0-9]*(?:[_-][a-z0-9]+)*$", max_length=64),
]
BoundedText = Annotated[str, StringConstraints(min_length=1, max_length=256)]


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def _sorted_unique(values: tuple[str, ...], field: str) -> tuple[str, ...]:
    normalized = [value.casefold() for value in values]
    if len(set(normalized)) != len(values):
        raise ValueError(f"{field} contains duplicate case-folded values")
    if tuple(sorted(values)) != values:
        raise ValueError(f"{field} must be in canonical sorted order")
    return values


class RecipeSource(FrozenModel):
    language: Literal["cadquery-python"] = "cadquery-python"
    text: str
    sha256: Sha256
    size_bytes: int = Field(ge=1, le=MAX_SOURCE_BYTES)

    @model_validator(mode="after")
    def verify_exact_bytes(self) -> RecipeSource:
        encoded = self.text.encode("utf-8")
        if len(encoded) != self.size_bytes:
            raise ValueError("source size_bytes does not match exact UTF-8 bytes")
        if sha256_bytes(encoded) != self.sha256:
            raise ValueError("source sha256 does not match exact UTF-8 bytes")
        return self


class LicenseDecision(FrozenModel):
    license_id: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    approval_status: Literal["pending", "approved", "rejected"] = "pending"
    redistribution: Literal["unknown", "allowed", "prohibited"] = "unknown"
    decision_record: Annotated[str, StringConstraints(min_length=1, max_length=256)]
    decided_by: Annotated[str, StringConstraints(min_length=1, max_length=128)] | None = None

    @model_validator(mode="after")
    def require_decider_for_final_decision(self) -> LicenseDecision:
        if self.approval_status != "pending" and self.decided_by is None:
            raise ValueError("approved or rejected licensing requires decided_by")
        return self


class Provenance(FrozenModel):
    # External dataset rows are intentionally not representable in this release.
    origin: Literal["local_hand_authored", "measured_learning"]
    source_ref: Annotated[str, StringConstraints(min_length=1, max_length=256)]
    author: Annotated[str, StringConstraints(min_length=1, max_length=128)]
    created_at_utc: Annotated[
        str,
        StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"),
    ]


class ParameterSpec(FrozenModel):
    key: CanonicalToken
    kind: Literal["number", "integer", "boolean", "enum"]
    required: bool = True
    unit: CanonicalToken | None = None
    minimum: float | int | None = None
    maximum: float | int | None = None
    enum_values: tuple[BoundedText, ...] = Field(default=(), max_length=32)
    default: float | int | bool | str | None = None

    @model_validator(mode="after")
    def verify_shape(self) -> ParameterSpec:
        numeric = self.kind in {"number", "integer"}
        if numeric:
            if self.minimum is None or self.maximum is None:
                raise ValueError("numeric parameters require finite minimum and maximum")
            for value in (self.minimum, self.maximum):
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ValueError("numeric bounds must be numbers, not booleans")
                if not math.isfinite(float(value)) or abs(float(value)) > 1_000_000_000:
                    raise ValueError("numeric bounds must be finite and bounded")
            if float(self.minimum) > float(self.maximum):
                raise ValueError("minimum cannot exceed maximum")
            if self.kind == "integer" and any(
                not isinstance(value, int) or isinstance(value, bool)
                for value in (self.minimum, self.maximum)
            ):
                raise ValueError("integer parameter bounds must be integers")
            if self.enum_values:
                raise ValueError("numeric parameters cannot declare enum_values")
        elif self.kind == "enum":
            if not self.enum_values:
                raise ValueError("enum parameters require enum_values")
            _sorted_unique(self.enum_values, "enum_values")
            if self.minimum is not None or self.maximum is not None or self.unit is not None:
                raise ValueError("enum parameters cannot declare bounds or unit")
        else:
            if (
                self.minimum is not None
                or self.maximum is not None
                or self.enum_values
                or self.unit is not None
            ):
                raise ValueError("boolean parameters cannot declare bounds, choices, or unit")

        if self.required and self.default is not None:
            raise ValueError("required parameters cannot declare a default")
        if not self.required and self.default is None:
            raise ValueError("optional parameters require an explicit non-null default")
        if self.default is not None:
            self.validate_value(self.default)
        return self

    def validate_value(self, value: Any) -> None:
        if self.kind == "boolean":
            if not isinstance(value, bool):
                raise ValueError(f"parameter {self.key!r} must be boolean")
            return
        if self.kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"parameter {self.key!r} must be an integer")
        elif self.kind == "number":
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"parameter {self.key!r} must be numeric")
            if not math.isfinite(float(value)):
                raise ValueError(f"parameter {self.key!r} must be finite")
        elif self.kind == "enum":
            if not isinstance(value, str) or value not in self.enum_values:
                raise ValueError(f"parameter {self.key!r} is not an admitted enum value")
            return
        assert self.minimum is not None and self.maximum is not None
        if not float(self.minimum) <= float(value) <= float(self.maximum):
            raise ValueError(f"parameter {self.key!r} is outside its admitted bounds")


class CompatibilitySignature(FrozenModel):
    part_family: CanonicalToken
    interface_kinds: tuple[CanonicalToken, ...] = Field(default=(), max_length=MAX_TOKEN_ITEMS)
    features: tuple[CanonicalToken, ...] = Field(default=(), max_length=MAX_TOKEN_ITEMS)
    processes: tuple[CanonicalToken, ...] = Field(default=(), max_length=MAX_TOKEN_ITEMS)

    @field_validator("interface_kinds", "features", "processes")
    @classmethod
    def canonical_sets(cls, value: tuple[str, ...], info) -> tuple[str, ...]:
        return _sorted_unique(value, info.field_name)


class ExpectedOutput(FrozenModel):
    kind: Literal["geometry_facts", "step", "stl"]
    required: Literal[True] = True


class ExecutionPolicy(FrozenModel):
    source_policy: Literal["untrusted_recipe"] = "untrusted_recipe"
    trust_mode: Literal["untrusted_recipe"] = "untrusted_recipe"
    requires_strong_untrusted: Literal[True] = True
    requires_split_build_import_measure: Literal[True] = True
    allow_trusted_fallback: Literal[False] = False


class MeasuredValidationRecord(FrozenModel):
    validation_id: ValidationId
    recipe_id: RecipeId
    result: Literal["PASS"] = "PASS"
    measurement_mode: Literal["geometry-derived"] = "geometry-derived"
    source_generation_id: GenerationId
    measured_at_utc: Annotated[
        str,
        StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$"),
    ]
    recipe_source_sha256: Sha256
    generation_manifest_sha256: Sha256
    exact_inputs_sha256: Sha256
    script_sha256: Sha256
    facts_sha256: Sha256
    geometry_sha256: Sha256
    evidence_sha256: Sha256
    license_sha256: Sha256
    provenance_sha256: Sha256


class RecipeRecord(FrozenModel):
    schema_version: Literal["lattice.recipe.v1"] = "lattice.recipe.v1"
    recipe_id: RecipeId
    display_name: BoundedText
    compatibility: CompatibilitySignature
    parameters: tuple[ParameterSpec, ...] = Field(max_length=MAX_PARAMETERS)
    expected_outputs: tuple[ExpectedOutput, ...] = Field(min_length=1, max_length=3)
    declared_output_structure: dict[
        Literal["expected_solid_count"], Annotated[int, Field(ge=1, le=4_096)]
    ] | None = None
    source: RecipeSource
    license: LicenseDecision
    provenance: Provenance
    execution_policy: ExecutionPolicy = Field(default_factory=ExecutionPolicy)
    admission_status: Literal["quarantined", "admitted", "rejected"] = "quarantined"
    rejection_reasons: tuple[CanonicalToken, ...] = Field(default=(), max_length=16)
    validation_history: tuple[MeasuredValidationRecord, ...] = Field(
        default=(), max_length=MAX_VALIDATIONS
    )

    @field_validator("parameters")
    @classmethod
    def canonical_parameters(cls, value: tuple[ParameterSpec, ...]) -> tuple[ParameterSpec, ...]:
        keys = tuple(item.key for item in value)
        _sorted_unique(keys, "parameters")
        return value

    @field_validator("expected_outputs")
    @classmethod
    def canonical_outputs(cls, value: tuple[ExpectedOutput, ...]) -> tuple[ExpectedOutput, ...]:
        kinds = tuple(item.kind for item in value)
        _sorted_unique(kinds, "expected_outputs")
        if "geometry_facts" not in kinds or "step" not in kinds:
            raise ValueError("recipes must require both frozen STEP and measured geometry facts")
        return value

    @field_validator("declared_output_structure")
    @classmethod
    def exact_declared_output_structure(
        cls,
        value: dict[Literal["expected_solid_count"], int] | None,
    ) -> dict[Literal["expected_solid_count"], int] | None:
        if value is not None and set(value) != {"expected_solid_count"}:
            raise ValueError(
                "declared_output_structure must contain exactly expected_solid_count"
            )
        return value

    @field_validator("rejection_reasons")
    @classmethod
    def canonical_reasons(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _sorted_unique(value, "rejection_reasons")

    @field_validator("validation_history")
    @classmethod
    def canonical_validations(
        cls, value: tuple[MeasuredValidationRecord, ...]
    ) -> tuple[MeasuredValidationRecord, ...]:
        ids = tuple(item.validation_id for item in value)
        _sorted_unique(ids, "validation_history")
        return value

    @model_validator(mode="after")
    def verify_state(self) -> RecipeRecord:
        if any(item.recipe_id != self.recipe_id for item in self.validation_history):
            raise ValueError("validation history contains another recipe ID")
        if self.admission_status == "admitted":
            if not self.validation_history:
                raise ValueError("admitted recipes require measured PASS history")
            if self.rejection_reasons:
                raise ValueError("admitted recipes cannot retain rejection reasons")
        elif self.admission_status == "rejected":
            if not self.rejection_reasons:
                raise ValueError("rejected recipes require stable rejection reasons")
        elif self.rejection_reasons:
            raise ValueError("quarantined recipes cannot claim final rejection reasons")
        return self

    def validate_parameters(self, values: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(values, dict) or not all(isinstance(key, str) for key in values):
            raise ValueError("recipe parameters must be an object with string keys")
        specs = {spec.key: spec for spec in self.parameters}
        unknown = sorted(set(values) - set(specs))
        if unknown:
            raise ValueError(f"unknown recipe parameters: {unknown!r}")
        result: dict[str, Any] = {}
        for key, spec in specs.items():
            if key in values:
                spec.validate_value(values[key])
                result[key] = values[key]
            elif spec.required:
                raise ValueError(f"missing required recipe parameter {key!r}")
            else:
                result[key] = spec.default
        return result


def make_source(text: str) -> RecipeSource:
    encoded = text.encode("utf-8")
    return RecipeSource(text=text, sha256=sha256_bytes(encoded), size_bytes=len(encoded))


_CANONICAL_RECIPE_ID = re.compile(r"^rcp-[a-z0-9]+(?:-[a-z0-9]+)*$")


def is_canonical_recipe_id(value: str) -> bool:
    return bool(5 <= len(value) <= 64 and _CANONICAL_RECIPE_ID.fullmatch(value))
