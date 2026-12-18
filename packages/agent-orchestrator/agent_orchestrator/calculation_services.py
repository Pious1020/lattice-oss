"""Versioned, unit-aware first-principles calculation services.

The services in this module are deliberately small and explicit.  A calculation
receipt is engineering evidence about one bounded method; it is not a claim that
all analyses in the same discipline are available.  Every successful receipt
binds the original quantities, canonical SI values, equations, applicability,
uncertainty propagation, a distinct built-in computational cross-check, and the
exact service version.  Those cross-checks share the service's model assumptions;
they are not external, human, or physical validation.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal, localcontext
from typing import Any, Literal, Self

from design_state import normalize_quantity
from engineering_math import (
    ElasticModulus,
    Force,
    Length,
    LineLoad,
    SecondMomentOfArea,
    ShearModulus,
    StatisticalTerm,
    Torque,
    WorstCaseTerm,
    cantilever_tip_point_load,
    cantilever_uniform_load,
    circular_section,
    rectangular_section,
    rss_stack,
    simply_supported_center_point_load,
    simply_supported_uniform_load,
    solid_round_shaft_torsion,
    worst_case_stack,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CALCULATION_CONTRACT_ID = "lattice.engineering-calculation-receipt"
CALCULATION_CONTRACT_VERSION = "1.1.0"
CALCULATION_REGISTRY_VERSION = "1.3.0"


def _canonical_json(value: object) -> bytes:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json", exclude_none=False)
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical_json(value)).hexdigest()


def _finite(value: float, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be finite")
    return result


def _close(actual: float, expected: float, *, relative: float = 1e-9) -> bool:
    scale = max(abs(actual), abs(expected), 1.0)
    return abs(actual - expected) <= relative * scale


class CalculationInput(BaseModel):
    """One source quantity, preserving both the user's units and canonical SI."""

    model_config = ConfigDict(extra="allow", frozen=True)

    input_id: str
    value: float
    units: str
    source_id: str
    original_text: str | None = None
    quantity_kind: Literal[
        "scalar",
        "absolute_temperature",
        "temperature_difference",
    ] = "scalar"
    uncertainty: float = Field(default=0.0, ge=0.0)
    uncertainty_units: str | None = None
    significant_figures: int = Field(default=6, ge=1, le=15)
    canonical_value: float = 0.0
    canonical_uncertainty: float = 0.0
    dimensions: dict[str, int] = Field(default_factory=dict)

    @field_validator("input_id", "units", "source_id")
    @classmethod
    def _identity_is_present(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("calculation input identity, units, and source are required")
        return value

    @model_validator(mode="after")
    def _canonicalize(self) -> Self:
        value = normalize_quantity(_finite(self.value, field=self.input_id), self.units)
        if self.quantity_kind in {
            "absolute_temperature",
            "temperature_difference",
        } and value.dimensions != {"temperature": 1}:
            raise ValueError(
                f"{self.input_id} declares temperature semantics with non-temperature units"
            )
        if self.quantity_kind == "temperature_difference":
            origin = normalize_quantity(0.0, self.units)
            value = value.model_copy(update={"value": value.value - origin.value})
        uncertainty_units = self.uncertainty_units or self.units
        zero = normalize_quantity(0.0, uncertainty_units)
        high = normalize_quantity(
            _finite(self.uncertainty, field=f"{self.input_id}.uncertainty"),
            uncertainty_units,
        )
        if zero.dimensions != value.dimensions or high.dimensions != value.dimensions:
            raise ValueError(f"{self.input_id} uncertainty has incompatible units")
        object.__setattr__(self, "canonical_value", value.value)
        object.__setattr__(
            self,
            "canonical_uncertainty",
            abs(high.value - zero.value),
        )
        object.__setattr__(self, "dimensions", value.dimensions)
        return self


class CalculationOutput(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    output_id: str
    value_si: float
    dimensions: dict[str, int]
    display_units: str
    uncertainty_si: float = Field(default=0.0, ge=0.0)
    significant_figures: int = Field(default=6, ge=1, le=15)

    @field_validator("value_si", "uncertainty_si")
    @classmethod
    def _numbers_are_finite(cls, value: float) -> float:
        return _finite(value, field="calculation output")


class IndependentCheck(BaseModel):
    """One built-in computational cross-check, with its actual provenance."""

    model_config = ConfigDict(extra="allow", frozen=True)

    check_id: str
    method: str
    oracle_kind: str
    provenance: str
    expected: float
    observed: float
    tolerance: float = Field(ge=0.0)
    passed: bool
    limitation: str | None = None

    @field_validator("check_id", "method", "oracle_kind", "provenance")
    @classmethod
    def _identity_is_present(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("check identity, method, kind, and provenance are required")
        return value

    @field_validator("expected", "observed", "tolerance")
    @classmethod
    def _finite_check_values(cls, value: float) -> float:
        return _finite(value, field="independent check")


class CalculationReceipt(BaseModel):
    """Immutable, content-bound record for one calculation execution."""

    model_config = ConfigDict(extra="allow", frozen=True)

    contract_id: str = CALCULATION_CONTRACT_ID
    contract_version: str = CALCULATION_CONTRACT_VERSION
    receipt_id: str
    service_id: str
    service_version: str
    method: str
    equations: list[str]
    applicability: list[str]
    inputs: list[CalculationInput]
    assumptions: list[str] = Field(default_factory=list)
    data_source_ids: list[str] = Field(default_factory=list)
    outputs: list[CalculationOutput]
    independent_checks: list[IndependentCheck]
    limitations: list[str] = Field(default_factory=list)
    precision_policy: str
    result_state: str
    tool_id: str
    tool_version: str
    input_hash: str
    output_hash: str
    receipt_hash: str = ""

    @model_validator(mode="after")
    def _truth_and_hash(self) -> Self:
        if self.contract_id != CALCULATION_CONTRACT_ID:
            raise ValueError("calculation receipt contract ID is incompatible")
        if self.contract_version.split(".", 1)[0] != "1":
            raise ValueError("calculation receipt contract major version is incompatible")
        if not self.inputs or not self.outputs:
            raise ValueError("calculation receipts require inputs and outputs")
        if not self.independent_checks:
            raise ValueError("calculation receipts require a computational cross-check")
        if self.result_state == "passed_deterministic" and not all(
            check.passed for check in self.independent_checks
        ):
            raise ValueError("a passing calculation requires every independent check")
        expected_input_hash = _sha256(
            [item.model_dump(mode="json") for item in self.inputs]
        )
        expected_output_hash = _sha256(
            [item.model_dump(mode="json") for item in self.outputs]
        )
        if self.input_hash != expected_input_hash or self.output_hash != expected_output_hash:
            raise ValueError("calculation input/output hash binding is stale")
        expected_receipt_hash = _sha256(
            self.model_dump(mode="json", exclude={"receipt_hash"})
        )
        if self.receipt_hash and self.receipt_hash != expected_receipt_hash:
            raise ValueError("calculation receipt hash binding is stale")
        object.__setattr__(self, "receipt_hash", expected_receipt_hash)
        return self


class AnalysisRequirementDispatch(BaseModel):
    """Fail-closed dispatch outcome for one generated analysis requirement."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    requirement_id: str
    status: Literal[
        "verified_correct",
        "verified_wrong",
        "not_attempted",
        "not_verifiable",
    ]
    service_id: str | None = None
    evidence_type: str | None = None
    method: str | None = None
    input_labels: list[dict[str, Any]] = Field(default_factory=list)
    output_labels: list[dict[str, Any]] = Field(default_factory=list)
    receipt: CalculationReceipt | None = None
    limitation: str | None = None

    @model_validator(mode="after")
    def _evidence_is_labelled(self) -> Self:
        if not self.requirement_id.strip():
            raise ValueError("analysis dispatch requires a requirement identity")
        verified = self.status in {"verified_correct", "verified_wrong"}
        if verified:
            if (
                self.receipt is None
                or self.service_id != self.receipt.service_id
                or self.evidence_type != "unit_bound_calculation_receipt"
                or self.method != self.receipt.method
                or not self.input_labels
                or not self.output_labels
            ):
                raise ValueError("verified analysis dispatch requires labelled receipt evidence")
            expected_inputs = [
                {
                    "input_id": item.input_id,
                    "units": item.units,
                    "source_id": item.source_id,
                    "original_text": item.original_text,
                    "dimensions": item.dimensions,
                }
                for item in self.receipt.inputs
            ]
            expected_outputs = [
                {
                    "output_id": item.output_id,
                    "display_units": item.display_units,
                    "dimensions": item.dimensions,
                }
                for item in self.receipt.outputs
            ]
            if self.input_labels != expected_inputs or self.output_labels != expected_outputs:
                raise ValueError("analysis evidence labels contradict the calculation receipt")
        elif self.receipt is not None or self.evidence_type is not None:
            raise ValueError("unserved analysis requirements cannot carry passing evidence")
        return self


class CalculationServiceDefinition(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    service_id: str
    version: str
    domain: str
    method: str
    equations: list[str]
    required_inputs: dict[str, dict[str, int]]
    required_quantity_kinds: dict[
        str,
        Literal["scalar", "absolute_temperature", "temperature_difference"],
    ] = Field(default_factory=dict)
    outputs: dict[str, dict[str, int]]
    applicability: list[str]
    limitations: list[str]
    independent_check_methods: list[str]


class GovernedAnalysisCapability(BaseModel):
    """Truthful availability/applicability entry for a calculation or adapter family."""

    model_config = ConfigDict(extra="allow", frozen=True)

    capability_id: str
    domain: str
    state: str
    implemented_service_ids: list[str] = Field(default_factory=list)
    governed_adapter: str | None = None
    applicability: list[str] = Field(default_factory=list)
    demonstrated_scope: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    required_external_evidence: list[str] = Field(default_factory=list)


@dataclass(frozen=True, slots=True)
class _Service:
    definition: CalculationServiceDefinition
    calculate: Callable[[Mapping[str, float]], Mapping[str, float]]
    check: Callable[
        [Mapping[str, float], Mapping[str, float]],
        Iterable[IndependentCheck],
    ]


_ANALYSIS_SERVICE_PATTERNS = (
    (
        "mechanics.section_rectangular_second_moment",
        re.compile(r"\brectangular (?:section )?second moment of area\b", re.I),
    ),
    (
        "mechanics.section_solid_circle_second_moment",
        re.compile(r"\b(?:solid )?circular (?:section )?second moment of area\b", re.I),
    ),
    (
        "mechanics.beam_simply_supported_center_point",
        re.compile(r"\bsimply[- ]supported\b.*\b(?:center|midspan)\b.*\bpoint load\b", re.I),
    ),
    (
        "mechanics.beam_simply_supported_uniform",
        re.compile(r"\bsimply[- ]supported\b.*\b(?:uniform|distributed) load\b", re.I),
    ),
    (
        "mechanics.beam_cantilever_tip_point",
        re.compile(r"\bcantilever\b.*\b(?:tip|free[- ]end)\b.*\bpoint load\b", re.I),
    ),
    (
        "mechanics.beam_cantilever_uniform",
        re.compile(r"\bcantilever\b.*\b(?:uniform|distributed) load\b", re.I),
    ),
    (
        "mechanics.cantilever_rectangular",
        re.compile(r"\brectangular\b.*\bcantilever\b|\bcantilever\b.*\brectangular\b", re.I),
    ),
    (
        "mechanics.solid_round_shaft_torsion",
        re.compile(
            r"\b(?:solid round|solid circular|round solid|circular solid)\b.*"
            r"\b(?:shaft|torsion|twist|torque)\b|\bshaft\b.*\b(?:torsion|twist)\b",
            re.I,
        ),
    ),
    (
        "thermal.linear_expansion",
        re.compile(r"\b(?:linear )?thermal expansion\b|\blength change\b.*\btemperature\b", re.I),
    ),
    (
        "fluids.darcy_weisbach",
        re.compile(r"\bDarcy[- ]Weisbach\b|\bpipe pressure (?:drop|loss)\b", re.I),
    ),
    (
        "tolerance.worst_case_three_term",
        re.compile(r"\bworst[- ]case\b.*\btolerance (?:stack|analysis)\b", re.I),
    ),
    (
        "tolerance.rss_three_term",
        re.compile(r"\b(?:RSS|root[- ]sum[- ]square)\b.*\btolerance\b", re.I),
    ),
    (
        "reliability.series_three_component",
        re.compile(r"\bthree[- ]component\b.*\bseries reliability\b", re.I),
    ),
    (
        "statics.force_moment_balance",
        re.compile(r"\bforce and moment balance\b|\bstatic equilibrium\b", re.I),
    ),
)


class CalculationServiceRegistry:
    """Deterministic registry of executable calculations and governed gaps."""

    def __init__(
        self,
        services: Iterable[_Service],
        *,
        capabilities: Iterable[GovernedAnalysisCapability] = (),
    ) -> None:
        records = tuple(sorted(services, key=lambda item: item.definition.service_id))
        if not records:
            raise ValueError("calculation registry requires at least one service")
        identifiers = [item.definition.service_id for item in records]
        if len(identifiers) != len(set(identifiers)):
            raise ValueError("calculation service IDs must be unique")
        self._services = {item.definition.service_id: item for item in records}
        capability_records = tuple(
            sorted(capabilities, key=lambda item: item.capability_id)
        )
        if len({item.capability_id for item in capability_records}) != len(
            capability_records
        ):
            raise ValueError("governed analysis capability IDs must be unique")
        self.capabilities = capability_records
        self.fingerprint = _sha256(
            {
                "registry_version": CALCULATION_REGISTRY_VERSION,
                "services": [
                    item.definition.model_dump(mode="json") for item in records
                ],
                "capabilities": [
                    item.model_dump(mode="json") for item in capability_records
                ],
            }
        )

    @property
    def definitions(self) -> tuple[CalculationServiceDefinition, ...]:
        return tuple(
            item.definition
            for item in sorted(
                self._services.values(),
                key=lambda record: record.definition.service_id,
            )
        )

    def definition(self, service_id: str) -> CalculationServiceDefinition:
        try:
            return self._services[service_id].definition
        except KeyError as exc:
            raise KeyError(f"calculation capability {service_id!r} is unavailable") from exc

    def run(
        self,
        service_id: str,
        inputs: Mapping[str, CalculationInput | Mapping[str, Any]],
        *,
        assumptions: Iterable[str] = (),
        receipt_id: str | None = None,
    ) -> CalculationReceipt:
        try:
            service = self._services[service_id]
        except KeyError as exc:
            raise KeyError(f"calculation capability {service_id!r} is unavailable") from exc
        if not isinstance(inputs, Mapping):
            raise TypeError("calculation inputs must be a mapping")
        if set(inputs) != set(service.definition.required_inputs):
            missing = sorted(set(service.definition.required_inputs) - set(inputs))
            extra = sorted(set(inputs) - set(service.definition.required_inputs))
            raise ValueError(f"calculation inputs mismatch; missing={missing}, extra={extra}")
        parsed: dict[str, CalculationInput] = {}
        for name in sorted(inputs):
            raw = inputs[name]
            value = (
                raw
                if isinstance(raw, CalculationInput)
                else CalculationInput.model_validate({"input_id": name, **raw})
            )
            if value.input_id != name:
                raise ValueError(f"input mapping key {name!r} does not match input_id")
            expected_dimensions = service.definition.required_inputs[name]
            if value.dimensions != expected_dimensions:
                raise ValueError(
                    f"{service_id}.{name} dimensions mismatch: "
                    f"expected={expected_dimensions}, actual={value.dimensions}"
                )
            expected_kind = service.definition.required_quantity_kinds.get(
                name,
                "scalar",
            )
            if value.quantity_kind != expected_kind:
                raise ValueError(
                    f"{service_id}.{name} quantity kind mismatch: "
                    f"expected={expected_kind}, actual={value.quantity_kind}"
                )
            parsed[name] = value
        canonical = {name: item.canonical_value for name, item in parsed.items()}
        raw_outputs = {
            key: _finite(value, field=f"{service_id}.{key}")
            for key, value in service.calculate(canonical).items()
        }
        if set(raw_outputs) != set(service.definition.outputs):
            raise ValueError("calculation handler returned an incompatible output set")
        uncertainties = self._propagate_uncertainty(service, canonical, parsed)
        precision = min(item.significant_figures for item in parsed.values())
        outputs = [
            CalculationOutput(
                output_id=name,
                value_si=raw_outputs[name],
                dimensions=service.definition.outputs[name],
                display_units=_canonical_unit(service.definition.outputs[name]),
                uncertainty_si=uncertainties[name],
                significant_figures=precision,
            )
            for name in sorted(raw_outputs)
        ]
        checks = tuple(service.check(canonical, raw_outputs))
        if not checks:
            raise ValueError("calculation service did not execute a computational cross-check")
        input_records = [parsed[name] for name in sorted(parsed)]
        input_hash = _sha256(
            [item.model_dump(mode="json") for item in input_records]
        )
        output_hash = _sha256(
            [item.model_dump(mode="json") for item in outputs]
        )
        actual_receipt_id = receipt_id or f"calculation-{_sha256([service_id, input_hash])[:24]}"
        return CalculationReceipt(
            receipt_id=actual_receipt_id,
            service_id=service_id,
            service_version=service.definition.version,
            method=service.definition.method,
            equations=service.definition.equations,
            applicability=service.definition.applicability,
            inputs=input_records,
            assumptions=list(assumptions),
            data_source_ids=sorted({item.source_id for item in input_records}),
            outputs=outputs,
            independent_checks=list(checks),
            limitations=service.definition.limitations,
            precision_policy=f"minimum input significant figures ({precision})",
            result_state=(
                "passed_deterministic"
                if all(check.passed for check in checks)
                else "failed"
            ),
            tool_id=f"calculation.{service_id}",
            tool_version=service.definition.version,
            input_hash=input_hash,
            output_hash=output_hash,
        )

    def dispatch_requirement(
        self,
        requirement_id: str,
        wording: str,
        inputs: Mapping[str, CalculationInput | Mapping[str, Any]],
        *,
        assumptions: Iterable[str] = (),
    ) -> AnalysisRequirementDispatch:
        """Dispatch an explicitly labelled analysis requirement without guessing units."""

        if not isinstance(requirement_id, str) or not requirement_id.strip():
            raise ValueError("analysis dispatch requires a requirement identity")
        if not isinstance(wording, str) or not wording.strip():
            raise ValueError("analysis dispatch requires non-empty requirement wording")
        if not isinstance(inputs, Mapping):
            return AnalysisRequirementDispatch(
                requirement_id=requirement_id,
                status="not_attempted",
                limitation="analysis inputs are not a labelled mapping",
            )

        matched = tuple(
            service_id
            for service_id, pattern in _ANALYSIS_SERVICE_PATTERNS
            if service_id in self._services and pattern.search(wording) is not None
        )
        if not matched:
            return AnalysisRequirementDispatch(
                requirement_id=requirement_id,
                status="not_verifiable",
                limitation="no installed unit-bound service matches the analysis requirement",
            )
        exact = tuple(
            service_id
            for service_id in matched
            if set(inputs) == set(self._services[service_id].definition.required_inputs)
        )
        if len(exact) != 1:
            limitation = (
                "analysis requirement matches multiple services"
                if len(exact) > 1
                else (
                    "analysis inputs do not provide the exact labels required by "
                    + ", ".join(matched)
                )
            )
            return AnalysisRequirementDispatch(
                requirement_id=requirement_id,
                status="not_verifiable" if len(exact) > 1 else "not_attempted",
                limitation=limitation,
            )

        service_id = exact[0]
        try:
            receipt = self.run(
                service_id,
                inputs,
                assumptions=(f"requirement_id={requirement_id}", *assumptions),
                receipt_id=f"analysis-{requirement_id}-{service_id}",
            )
        except (TypeError, ValueError) as exc:
            return AnalysisRequirementDispatch(
                requirement_id=requirement_id,
                status="not_attempted",
                service_id=service_id,
                limitation=f"unit-bound calculation inputs are invalid: {exc}",
            )
        return AnalysisRequirementDispatch(
            requirement_id=requirement_id,
            status=(
                "verified_correct"
                if receipt.result_state == "passed_deterministic"
                else "verified_wrong"
            ),
            service_id=service_id,
            evidence_type="unit_bound_calculation_receipt",
            method=receipt.method,
            input_labels=[
                {
                    "input_id": item.input_id,
                    "units": item.units,
                    "source_id": item.source_id,
                    "original_text": item.original_text,
                    "dimensions": item.dimensions,
                }
                for item in receipt.inputs
            ],
            output_labels=[
                {
                    "output_id": item.output_id,
                    "display_units": item.display_units,
                    "dimensions": item.dimensions,
                }
                for item in receipt.outputs
            ],
            receipt=receipt,
        )

    @staticmethod
    def _propagate_uncertainty(
        service: _Service,
        canonical: Mapping[str, float],
        parsed: Mapping[str, CalculationInput],
    ) -> dict[str, float]:
        nominal = dict(service.calculate(canonical))
        variances = {name: 0.0 for name in nominal}
        for input_name, input_record in parsed.items():
            uncertainty = input_record.canonical_uncertainty
            if uncertainty == 0.0:
                continue
            center = canonical[input_name]
            step = max(uncertainty, abs(center) * 1e-8, 1e-12)
            low_values = dict(canonical)
            high_values = dict(canonical)
            low_values[input_name] = center - step
            high_values[input_name] = center + step
            try:
                low = service.calculate(low_values)
                high = service.calculate(high_values)
            except (ValueError, ZeroDivisionError, OverflowError) as exc:
                raise ValueError(
                    f"uncertainty for {input_name!r} leaves the service applicability"
                ) from exc
            for output_name in nominal:
                derivative = (
                    high[output_name] - low[output_name]
                ) / (2.0 * step)
                derivative = _finite(
                    derivative,
                    field=f"{service.definition.service_id}.{output_name}.sensitivity",
                )
                variances[output_name] += (derivative * uncertainty) ** 2
        return {name: math.sqrt(value) for name, value in variances.items()}


def _canonical_unit(dimensions: Mapping[str, int]) -> str:
    known = {
        (): "1",
        (("angle", 1),): "rad",
        (("length", 1),): "m",
        (("mass", 1),): "kg",
        (("temperature", -1),): "1/K",
        (("temperature", 1),): "K",
        (("time", 1),): "s",
        (("length", 1), ("time", -1)): "m/s",
        (("length", -3), ("mass", 1)): "kg/m^3",
        (("length", 1), ("mass", 1), ("time", -2)): "N",
        (("length", 2), ("mass", 1), ("time", -2)): "N*m",
        (("length", -1), ("mass", 1), ("time", -2)): "Pa",
    }
    key = tuple(sorted((name, value) for name, value in dimensions.items() if value))
    if key in known:
        return known[key]
    base = {
        "length": "m",
        "mass": "kg",
        "time": "s",
        "temperature": "K",
        "angle": "rad",
        "current": "A",
    }
    numerator: list[str] = []
    denominator: list[str] = []
    for name, exponent in sorted(dimensions.items()):
        token = base.get(name, name)
        target = numerator if exponent > 0 else denominator
        magnitude = abs(exponent)
        target.append(token if magnitude == 1 else f"{token}^{magnitude}")
    if not numerator:
        numerator.append("1")
    if not denominator:
        return "*".join(numerator)
    denominator_text = "*".join(denominator)
    if len(denominator) > 1:
        denominator_text = f"({denominator_text})"
    return f"{'*'.join(numerator)}/{denominator_text}"


_DIMENSIONLESS: dict[str, int] = {}
_LENGTH = {"length": 1}
_FORCE = {"length": 1, "mass": 1, "time": -2}
_MOMENT = {"length": 2, "mass": 1, "time": -2}
_LINE_LOAD = {"mass": 1, "time": -2}
_SECOND_MOMENT = {"length": 4}
_ANGLE = {"angle": 1}
_PRESSURE = {"length": -1, "mass": 1, "time": -2}
_DENSITY = {"length": -3, "mass": 1}
_VELOCITY = {"length": 1, "time": -1}
_INV_TEMPERATURE = {"temperature": -1}
_TEMPERATURE = {"temperature": 1}
_STANDARD_GRAVITY = 9.80665
_BUILTIN_CHECK_PROVENANCE = (
    "Built-in provider-free checker authored with this service; "
    "not independently authored and not external or physical validation."
)
_SHARED_MODEL_LIMITATION = (
    "Checks computational consistency under the same declared model assumptions; "
    "it does not validate those assumptions or physical behavior."
)


def _check(
    check_id: str,
    method: str,
    expected: float,
    observed: float,
    *,
    tolerance: float = 1e-9,
    oracle_kind: str,
    provenance: str = _BUILTIN_CHECK_PROVENANCE,
    limitation: str | None = _SHARED_MODEL_LIMITATION,
) -> IndependentCheck:
    absolute_tolerance = tolerance * max(abs(expected), abs(observed), 1.0)
    return IndependentCheck(
        check_id=check_id,
        method=method,
        oracle_kind=oracle_kind,
        provenance=provenance,
        expected=expected,
        observed=observed,
        tolerance=absolute_tolerance,
        passed=abs(expected - observed) <= absolute_tolerance,
        limitation=limitation,
    )


def _force_moment(values: Mapping[str, float]) -> Mapping[str, float]:
    return {
        "net_force": values["force_a"] + values["force_b"],
        "net_moment": (
            values["force_a"] * values["arm_a"]
            + values["force_b"] * values["arm_b"]
        ),
    }


def _force_moment_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
) -> Iterable[IndependentCheck]:
    with localcontext() as context:
        context.prec = 50
        zero = Decimal(0)
        # Treat each scalar input as a planar force vector F=(0, Fy) applied at
        # r=(rx, 0).  Reducing the generic wrenches computes ΣF and Σ(r×F)
        # without reusing the service's binary-float scalar algebra.
        wrenches = (
            (
                Decimal(str(values["arm_a"])),
                zero,
                zero,
                Decimal(str(values["force_a"])),
            ),
            (
                Decimal(str(values["arm_b"])),
                zero,
                zero,
                Decimal(str(values["force_b"])),
            ),
        )
        resultant_force_y = sum((force_y for _, _, _, force_y in wrenches), zero)
        datum_moment_z = sum(
            (
                position_x * force_y - position_y * force_x
                for position_x, position_y, force_x, force_y in wrenches
            ),
            zero,
        )
    return (
        _check(
            "force-sum",
            "50-digit Decimal planar-wrench reduction for resultant force",
            float(resultant_force_y),
            outputs["net_force"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "moment-sum",
            "50-digit Decimal planar-wrench reduction using the r cross F determinant",
            float(datum_moment_z),
            outputs["net_moment"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _rectangular_section(values: Mapping[str, float]) -> Mapping[str, float]:
    result = rectangular_section(
        width=Length(values["width"], "m"),
        depth=Length(values["depth"], "m"),
    )
    return {"second_moment": result.second_moment.metres_to_fourth}


def _rectangular_section_check(
    values: Mapping[str, float], outputs: Mapping[str, float]
) -> Iterable[IndependentCheck]:
    expected = values["width"] * values["depth"] ** 3 / 12.0
    return (
        _check(
            "rectangle-second-moment",
            "b*h^3/12 centroidal rectangle formula",
            expected,
            outputs["second_moment"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _circular_section(values: Mapping[str, float]) -> Mapping[str, float]:
    result = circular_section(diameter=Length(values["diameter"], "m"))
    return {"second_moment": result.second_moment.metres_to_fourth}


def _circular_section_check(
    values: Mapping[str, float], outputs: Mapping[str, float]
) -> Iterable[IndependentCheck]:
    expected = math.pi * values["diameter"] ** 4 / 64.0
    return (
        _check(
            "circle-second-moment",
            "pi*d^4/64 centroidal solid-circle formula",
            expected,
            outputs["second_moment"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _beam_point_result(
    values: Mapping[str, float],
    *,
    cantilever: bool,
) -> Mapping[str, float]:
    calculation = (
        cantilever_tip_point_load if cantilever else simply_supported_center_point_load
    )
    result = calculation(
        span=Length(values["span"], "m"),
        load=Force(values["load"], "N"),
        elastic_modulus=ElasticModulus(values["elastic_modulus"], "Pa"),
        second_moment=SecondMomentOfArea(values["second_moment"], "m^4"),
    )
    return {
        "left_reaction": result.left_reaction.newtons,
        "right_reaction": (
            0.0 if result.right_reaction is None else result.right_reaction.newtons
        ),
        "maximum_moment": result.maximum_moment.newton_metres,
        "maximum_deflection": result.maximum_deflection.metres,
    }


def _beam_uniform_result(
    values: Mapping[str, float],
    *,
    cantilever: bool,
) -> Mapping[str, float]:
    calculation = cantilever_uniform_load if cantilever else simply_supported_uniform_load
    result = calculation(
        span=Length(values["span"], "m"),
        load=LineLoad(values["line_load"], "N/m"),
        elastic_modulus=ElasticModulus(values["elastic_modulus"], "Pa"),
        second_moment=SecondMomentOfArea(values["second_moment"], "m^4"),
    )
    return {
        "left_reaction": result.left_reaction.newtons,
        "right_reaction": (
            0.0 if result.right_reaction is None else result.right_reaction.newtons
        ),
        "maximum_moment": result.maximum_moment.newton_metres,
        "maximum_deflection": result.maximum_deflection.metres,
    }


def _beam_simply_supported_point(values: Mapping[str, float]) -> Mapping[str, float]:
    return _beam_point_result(values, cantilever=False)


def _beam_cantilever_point(values: Mapping[str, float]) -> Mapping[str, float]:
    return _beam_point_result(values, cantilever=True)


def _beam_simply_supported_uniform(values: Mapping[str, float]) -> Mapping[str, float]:
    return _beam_uniform_result(values, cantilever=False)


def _beam_cantilever_uniform(values: Mapping[str, float]) -> Mapping[str, float]:
    return _beam_uniform_result(values, cantilever=True)


def _beam_point_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
    *,
    cantilever: bool,
) -> Iterable[IndependentCheck]:
    force = values["load"]
    span = values["span"]
    modulus = values["elastic_modulus"]
    inertia = values["second_moment"]
    left = force if cantilever else force / 2.0
    right = 0.0 if cantilever else force / 2.0
    moment = force * span if cantilever else force * span / 4.0
    deflection = (
        force * span**3 / (3.0 * modulus * inertia)
        if cantilever
        else force * span**3 / (48.0 * modulus * inertia)
    )
    return (
        _check(
            "beam-left-reaction",
            "closed-form support reaction",
            left,
            outputs["left_reaction"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "beam-right-reaction",
            "closed-form support reaction",
            right,
            outputs["right_reaction"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "beam-maximum-moment",
            "closed-form support-case bending moment",
            moment,
            outputs["maximum_moment"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "beam-maximum-deflection",
            "closed-form Euler-Bernoulli deflection",
            deflection,
            outputs["maximum_deflection"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _beam_simply_supported_point_check(
    values: Mapping[str, float], outputs: Mapping[str, float]
) -> Iterable[IndependentCheck]:
    return _beam_point_check(values, outputs, cantilever=False)


def _beam_cantilever_point_check(
    values: Mapping[str, float], outputs: Mapping[str, float]
) -> Iterable[IndependentCheck]:
    return _beam_point_check(values, outputs, cantilever=True)


def _beam_uniform_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
    *,
    cantilever: bool,
) -> Iterable[IndependentCheck]:
    span = values["span"]
    line_load = values["line_load"]
    total = line_load * span
    modulus = values["elastic_modulus"]
    inertia = values["second_moment"]
    left = total if cantilever else total / 2.0
    right = 0.0 if cantilever else total / 2.0
    moment = line_load * span**2 / 2.0 if cantilever else line_load * span**2 / 8.0
    deflection = (
        line_load * span**4 / (8.0 * modulus * inertia)
        if cantilever
        else 5.0 * line_load * span**4 / (384.0 * modulus * inertia)
    )
    return (
        _check(
            "beam-left-reaction",
            "closed-form support reaction",
            left,
            outputs["left_reaction"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "beam-right-reaction",
            "closed-form support reaction",
            right,
            outputs["right_reaction"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "beam-maximum-moment",
            "closed-form uniform-load bending moment",
            moment,
            outputs["maximum_moment"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "beam-maximum-deflection",
            "closed-form Euler-Bernoulli deflection",
            deflection,
            outputs["maximum_deflection"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _beam_simply_supported_uniform_check(
    values: Mapping[str, float], outputs: Mapping[str, float]
) -> Iterable[IndependentCheck]:
    return _beam_uniform_check(values, outputs, cantilever=False)


def _beam_cantilever_uniform_check(
    values: Mapping[str, float], outputs: Mapping[str, float]
) -> Iterable[IndependentCheck]:
    return _beam_uniform_check(values, outputs, cantilever=True)


def _cantilever(values: Mapping[str, float]) -> Mapping[str, float]:
    section = rectangular_section(
        width=Length(values["width"], "m"),
        depth=Length(values["thickness"], "m"),
    )
    result = cantilever_tip_point_load(
        span=Length(values["length"], "m"),
        load=Force(values["force"], "N"),
        elastic_modulus=ElasticModulus(values["elastic_modulus"], "Pa"),
        second_moment=section.second_moment,
    )
    stress = (
        result.maximum_moment.newton_metres
        * (values["thickness"] / 2.0)
        / section.second_moment.metres_to_fourth
    )
    return {
        "root_bending_stress": stress,
        "tip_deflection": result.maximum_deflection.metres,
    }


def _cantilever_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
) -> Iterable[IndependentCheck]:
    inertia = values["width"] * values["thickness"] ** 3 / 12.0
    root_moment = values["force"] * values["length"]
    section_modulus = inertia / (values["thickness"] / 2.0)
    stress = root_moment / section_modulus

    # Castigliano's theorem gives dU/dF = ∫ M(x)*(dM/dF)/(E*I) dx.
    # Two-point Gauss-Legendre quadrature is exact for this quadratic integrand
    # and follows a different numerical path than the service's closed form.
    half_span = values["length"] / 2.0
    gauss_offset = half_span / math.sqrt(3.0)
    energy_gradient_terms: list[float] = []
    for station in (half_span - gauss_offset, half_span + gauss_offset):
        lever = values["length"] - station
        bending_moment = values["force"] * lever
        moment_gradient = lever
        energy_gradient_terms.append(
            bending_moment
            * moment_gradient
            / (values["elastic_modulus"] * inertia)
        )
    deflection = half_span * math.fsum(energy_gradient_terms)
    return (
        _check(
            "section-stress",
            "M*c/I section-property formulation",
            stress,
            outputs["root_bending_stress"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "energy-deflection",
            "Castigliano strain-energy derivative by two-point Gauss quadrature",
            deflection,
            outputs["tip_deflection"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _solid_round_torsion(values: Mapping[str, float]) -> Mapping[str, float]:
    result = solid_round_shaft_torsion(
        diameter=Length(values["diameter"], "m"),
        length=Length(values["length"], "m"),
        torque=Torque(values["torque"], "N*m"),
        shear_modulus=ShearModulus(values["shear_modulus"], "Pa"),
    )
    return {
        "polar_moment": result.polar_moment.metres_to_fourth,
        "maximum_shear_stress": result.maximum_shear_stress.pascals,
        "angle_of_twist": result.angle_of_twist.radians,
    }


def _solid_round_torsion_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
) -> Iterable[IndependentCheck]:
    diameter = values["diameter"]
    polar_moment = math.pi * diameter**4 / 32.0
    stress = values["torque"] * (diameter / 2.0) / polar_moment
    twist = (
        values["torque"]
        * values["length"]
        / (values["shear_modulus"] * polar_moment)
    )
    return (
        _check(
            "torsion-polar-moment",
            "closed-form solid-circle polar moment",
            polar_moment,
            outputs["polar_moment"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "torsion-surface-stress",
            "tau=T*r/J surface stress",
            stress,
            outputs["maximum_shear_stress"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "torsion-angle",
            "theta=T*L/(G*J) Saint-Venant twist",
            twist,
            outputs["angle_of_twist"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _thermal_expansion(values: Mapping[str, float]) -> Mapping[str, float]:
    if values["length"] <= 0.0:
        raise ValueError("reference length must be positive")
    return {
        "length_change": (
            values["length"]
            * values["thermal_expansion_coefficient"]
            * values["temperature_change"]
        )
    }


def _thermal_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
) -> Iterable[IndependentCheck]:
    with localcontext() as context:
        context.prec = 50
        reference_start = Decimal(0)
        reference_end = Decimal(str(values["length"]))
        thermal_strain = Decimal(
            str(values["thermal_expansion_coefficient"])
        ) * Decimal(str(values["temperature_change"]))
        stretch_ratio = Decimal(1) + thermal_strain
        displaced_start = reference_start * stretch_ratio
        displaced_end = reference_end * stretch_ratio
        reference_span = reference_end - reference_start
        displaced_span = displaced_end - displaced_start
        expected = float(displaced_span - reference_span)
    return (
        _check(
            "thermal-strain",
            "50-digit Decimal endpoint displacement under thermal stretch ratio",
            expected,
            outputs["length_change"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _darcy(values: Mapping[str, float]) -> Mapping[str, float]:
    if min(
        values["friction_factor"],
        values["pipe_length"],
        values["hydraulic_diameter"],
        values["density"],
    ) <= 0.0:
        raise ValueError("Darcy-Weisbach positive inputs are required")
    if values["reynolds_number"] <= 0.0:
        raise ValueError("Reynolds number must be positive")
    if values["velocity"] < 0.0:
        raise ValueError("Darcy-Weisbach service requires non-negative mean speed")
    return {
        "pressure_drop": (
            values["friction_factor"]
            * (values["pipe_length"] / values["hydraulic_diameter"])
            * values["density"]
            * values["velocity"] ** 2
            / 2.0
        )
    }


def _darcy_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
) -> Iterable[IndependentCheck]:
    head_loss = (
        values["friction_factor"]
        * (values["pipe_length"] / values["hydraulic_diameter"])
        * values["velocity"] ** 2
        / (2.0 * _STANDARD_GRAVITY)
    )
    expected = values["density"] * _STANDARD_GRAVITY * head_loss
    checks = [
        _check(
            "head-loss-form",
            "Darcy head loss followed by hydrostatic pressure conversion",
            expected,
            outputs["pressure_drop"],
            oracle_kind="built_in_differential_formulation",
        )
    ]
    if values["reynolds_number"] < 2300.0:
        laminar_friction = 64.0 / values["reynolds_number"]
        checks.append(
            _check(
                "laminar-friction",
                "laminar invariant f=64/Re",
                laminar_friction,
                values["friction_factor"],
                tolerance=1e-6,
                oracle_kind="input_applicability_invariant",
                limitation=(
                    "Applicable only to fully developed laminar circular-pipe flow; "
                    "this checks a declared input, not the pressure-drop output, and "
                    "is not external or physical validation."
                ),
            )
        )
    return tuple(checks)


def _worst_case_three_term(values: Mapping[str, float]) -> Mapping[str, float]:
    result = worst_case_stack(
        tuple(
            WorstCaseTerm(
                nominal=Length(values[f"nominal_{suffix}"], "m"),
                bilateral_tolerance=Length(values[f"tolerance_{suffix}"], "m"),
            )
            for suffix in "abc"
        )
    )
    return {
        "stack_nominal": result.nominal.metres,
        "stack_bilateral_tolerance": result.bilateral_tolerance.metres,
        "stack_minimum": result.minimum.metres,
        "stack_maximum": result.maximum.metres,
    }


def _worst_case_three_term_check(
    values: Mapping[str, float], outputs: Mapping[str, float]
) -> Iterable[IndependentCheck]:
    nominal = math.fsum(values[f"nominal_{suffix}"] for suffix in "abc")
    tolerance = math.fsum(values[f"tolerance_{suffix}"] for suffix in "abc")
    return (
        _check(
            "worst-case-nominal",
            "math.fsum nominal chain",
            nominal,
            outputs["stack_nominal"],
            oracle_kind="standard_library_differential",
        ),
        _check(
            "worst-case-tolerance",
            "math.fsum adverse bilateral magnitudes",
            tolerance,
            outputs["stack_bilateral_tolerance"],
            oracle_kind="standard_library_differential",
        ),
        _check(
            "worst-case-minimum",
            "nominal minus adverse tolerance",
            nominal - tolerance,
            outputs["stack_minimum"],
            oracle_kind="built_in_differential_formulation",
        ),
        _check(
            "worst-case-maximum",
            "nominal plus adverse tolerance",
            nominal + tolerance,
            outputs["stack_maximum"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _rss(values: Mapping[str, float]) -> Mapping[str, float]:
    result = rss_stack(
        tuple(
            StatisticalTerm(
                nominal=Length(0.0, "m"),
                standard_deviation=Length(values[f"tolerance_{suffix}"], "m"),
            )
            for suffix in "abc"
        )
    )
    return {"stack_uncertainty": result.standard_deviation.metres}


def _rss_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
) -> Iterable[IndependentCheck]:
    euclidean_norm = math.hypot(
        values["tolerance_a"],
        values["tolerance_b"],
        values["tolerance_c"],
    )
    return (
        _check(
            "variance-sum",
            "math.hypot scaled Euclidean-norm implementation",
            euclidean_norm,
            outputs["stack_uncertainty"],
            oracle_kind="standard_library_differential",
        ),
    )


def _series_reliability(values: Mapping[str, float]) -> Mapping[str, float]:
    reliabilities = (
        values["reliability_a"],
        values["reliability_b"],
        values["reliability_c"],
    )
    if any(not 0.0 <= value <= 1.0 for value in reliabilities):
        raise ValueError("component reliability must be within [0, 1]")
    return {"system_reliability": math.prod(reliabilities)}


def _series_reliability_check(
    values: Mapping[str, float],
    outputs: Mapping[str, float],
) -> Iterable[IndependentCheck]:
    reliabilities = (
        values["reliability_a"],
        values["reliability_b"],
        values["reliability_c"],
    )
    expected = (
        0.0
        if any(value == 0.0 for value in reliabilities)
        else math.exp(math.fsum(math.log(value) for value in reliabilities))
    )
    return (
        _check(
            "log-domain-series",
            "explicit zero guard, otherwise exp(fsum(log(R_i)))",
            expected,
            outputs["system_reliability"],
            oracle_kind="built_in_differential_formulation",
        ),
    )


def _definition(
    service_id: str,
    *,
    version: str = "1.0.0",
    domain: str,
    method: str,
    equations: list[str],
    required_inputs: dict[str, dict[str, int]],
    required_quantity_kinds: dict[
        str,
        Literal["scalar", "absolute_temperature", "temperature_difference"],
    ]
    | None = None,
    outputs: dict[str, dict[str, int]],
    applicability: list[str],
    limitations: list[str],
    checks: list[str],
) -> CalculationServiceDefinition:
    return CalculationServiceDefinition(
        service_id=service_id,
        version=version,
        domain=domain,
        method=method,
        equations=equations,
        required_inputs=required_inputs,
        required_quantity_kinds=required_quantity_kinds or {},
        outputs=outputs,
        applicability=applicability,
        limitations=limitations,
        independent_check_methods=checks,
    )


def default_calculation_registry() -> CalculationServiceRegistry:
    """Return the provider-free foundation plus truthful governed gaps."""

    services = (
        _Service(
            _definition(
                "statics.force_moment_balance",
                version="1.1.0",
                domain="statics",
                method="signed collinear force and planar datum-moment balance",
                equations=["F_net = F_a + F_b", "M_net = F_a*r_a + F_b*r_b"],
                required_inputs={
                    "force_a": _FORCE,
                    "force_b": _FORCE,
                    "arm_a": _LENGTH,
                    "arm_b": _LENGTH,
                },
                outputs={"net_force": _FORCE, "net_moment": _MOMENT},
                applicability=[
                    "collinear signed forces",
                    "planar scalar moment about one declared datum",
                ],
                limitations=[
                    "Not a general three-dimensional free-body-diagram solver.",
                ],
                checks=["50-digit Decimal generic planar-wrench reduction"],
            ),
            _force_moment,
            _force_moment_check,
        ),
        _Service(
            _definition(
                "mechanics.section_rectangular_second_moment",
                domain="mechanics_of_materials",
                method="engineering_math centroidal rectangular-section second moment",
                equations=["I = b*h^3/12"],
                required_inputs={"width": _LENGTH, "depth": _LENGTH},
                outputs={"second_moment": _SECOND_MOMENT},
                applicability=[
                    "complete homogeneous rectangular section",
                    "centroidal bending axis parallel to width",
                ],
                limitations=["Does not describe arbitrary, hollow, or rotated sections."],
                checks=["closed-form rectangle second moment"],
            ),
            _rectangular_section,
            _rectangular_section_check,
        ),
        _Service(
            _definition(
                "mechanics.section_solid_circle_second_moment",
                domain="mechanics_of_materials",
                method="engineering_math centroidal solid-circle second moment",
                equations=["I = pi*d^4/64"],
                required_inputs={"diameter": _LENGTH},
                outputs={"second_moment": _SECOND_MOMENT},
                applicability=[
                    "complete homogeneous solid circular section",
                    "centroidal bending axis",
                ],
                limitations=["Does not describe tubes, keyways, or noncircular sections."],
                checks=["closed-form solid-circle second moment"],
            ),
            _circular_section,
            _circular_section_check,
        ),
        _Service(
            _definition(
                "mechanics.beam_simply_supported_center_point",
                domain="mechanics_of_materials",
                method="engineering_math Euler-Bernoulli simply-supported center point load",
                equations=[
                    "R_left = R_right = F/2",
                    "M_max = F*L/4",
                    "delta_max = F*L^3/(48*E*I)",
                ],
                required_inputs={
                    "span": _LENGTH,
                    "load": _FORCE,
                    "elastic_modulus": _PRESSURE,
                    "second_moment": _SECOND_MOMENT,
                },
                outputs={
                    "left_reaction": _FORCE,
                    "right_reaction": _FORCE,
                    "maximum_moment": _MOMENT,
                    "maximum_deflection": _LENGTH,
                },
                applicability=[
                    "simply supported prismatic Euler-Bernoulli beam",
                    "point load at exact midspan",
                    "small-deflection linear elasticity",
                ],
                limitations=[
                    "Shear deformation, plasticity, local effects, and stress concentrations are excluded."
                ],
                checks=["closed-form reactions, moment, and deflection"],
            ),
            _beam_simply_supported_point,
            _beam_simply_supported_point_check,
        ),
        _Service(
            _definition(
                "mechanics.beam_simply_supported_uniform",
                domain="mechanics_of_materials",
                method="engineering_math Euler-Bernoulli simply-supported full-span uniform load",
                equations=[
                    "R_left = R_right = w*L/2",
                    "M_max = w*L^2/8",
                    "delta_max = 5*w*L^4/(384*E*I)",
                ],
                required_inputs={
                    "span": _LENGTH,
                    "line_load": _LINE_LOAD,
                    "elastic_modulus": _PRESSURE,
                    "second_moment": _SECOND_MOMENT,
                },
                outputs={
                    "left_reaction": _FORCE,
                    "right_reaction": _FORCE,
                    "maximum_moment": _MOMENT,
                    "maximum_deflection": _LENGTH,
                },
                applicability=[
                    "simply supported prismatic Euler-Bernoulli beam",
                    "uniform load over the complete span",
                    "small-deflection linear elasticity",
                ],
                limitations=[
                    "Shear deformation, plasticity, local effects, and stress concentrations are excluded."
                ],
                checks=["closed-form reactions, moment, and deflection"],
            ),
            _beam_simply_supported_uniform,
            _beam_simply_supported_uniform_check,
        ),
        _Service(
            _definition(
                "mechanics.beam_cantilever_tip_point",
                domain="mechanics_of_materials",
                method="engineering_math Euler-Bernoulli cantilever tip point load",
                equations=[
                    "R_fixed = F",
                    "M_max = F*L",
                    "delta_max = F*L^3/(3*E*I)",
                ],
                required_inputs={
                    "span": _LENGTH,
                    "load": _FORCE,
                    "elastic_modulus": _PRESSURE,
                    "second_moment": _SECOND_MOMENT,
                },
                outputs={
                    "left_reaction": _FORCE,
                    "right_reaction": _FORCE,
                    "maximum_moment": _MOMENT,
                    "maximum_deflection": _LENGTH,
                },
                applicability=[
                    "fixed-free prismatic Euler-Bernoulli beam",
                    "point load at the free end",
                    "small-deflection linear elasticity",
                ],
                limitations=[
                    "Shear deformation, plasticity, local effects, and stress concentrations are excluded."
                ],
                checks=["closed-form reaction, moment, and deflection"],
            ),
            _beam_cantilever_point,
            _beam_cantilever_point_check,
        ),
        _Service(
            _definition(
                "mechanics.beam_cantilever_uniform",
                domain="mechanics_of_materials",
                method="engineering_math Euler-Bernoulli cantilever full-span uniform load",
                equations=[
                    "R_fixed = w*L",
                    "M_max = w*L^2/2",
                    "delta_max = w*L^4/(8*E*I)",
                ],
                required_inputs={
                    "span": _LENGTH,
                    "line_load": _LINE_LOAD,
                    "elastic_modulus": _PRESSURE,
                    "second_moment": _SECOND_MOMENT,
                },
                outputs={
                    "left_reaction": _FORCE,
                    "right_reaction": _FORCE,
                    "maximum_moment": _MOMENT,
                    "maximum_deflection": _LENGTH,
                },
                applicability=[
                    "fixed-free prismatic Euler-Bernoulli beam",
                    "uniform load over the complete span",
                    "small-deflection linear elasticity",
                ],
                limitations=[
                    "Shear deformation, plasticity, local effects, and stress concentrations are excluded."
                ],
                checks=["closed-form reaction, moment, and deflection"],
            ),
            _beam_cantilever_uniform,
            _beam_cantilever_uniform_check,
        ),
        _Service(
            _definition(
                "mechanics.solid_round_shaft_torsion",
                domain="mechanics_of_materials",
                method="engineering_math linear-elastic Saint-Venant solid-round-shaft torsion",
                equations=[
                    "J = pi*d^4/32",
                    "tau_max = T*(d/2)/J",
                    "theta = T*L/(G*J)",
                ],
                required_inputs={
                    "diameter": _LENGTH,
                    "length": _LENGTH,
                    "torque": _MOMENT,
                    "shear_modulus": _PRESSURE,
                },
                outputs={
                    "polar_moment": _SECOND_MOMENT,
                    "maximum_shear_stress": _PRESSURE,
                    "angle_of_twist": _ANGLE,
                },
                applicability=[
                    "homogeneous solid circular shaft",
                    "constant static torque and section",
                    "small linear-elastic twist",
                ],
                limitations=[
                    "Keyways, shoulders, warping restraint, concentrations, fatigue, and plasticity are excluded."
                ],
                checks=["closed-form J, surface stress, and angle of twist"],
            ),
            _solid_round_torsion,
            _solid_round_torsion_check,
        ),
        _Service(
            _definition(
                "mechanics.cantilever_rectangular",
                version="1.2.0",
                domain="mechanics_of_materials",
                method=(
                    "engineering_math rectangular section plus Euler-Bernoulli "
                    "cantilever tip point load"
                ),
                equations=[
                    "sigma_root = 6*F*L/(b*h^2)",
                    "delta_tip = 4*F*L^3/(E*b*h^3)",
                ],
                required_inputs={
                    "force": _FORCE,
                    "length": _LENGTH,
                    "width": _LENGTH,
                    "thickness": _LENGTH,
                    "elastic_modulus": _PRESSURE,
                },
                outputs={
                    "root_bending_stress": _PRESSURE,
                    "tip_deflection": _LENGTH,
                },
                applicability=[
                    "small deflection",
                    "linear elastic isotropic material",
                    "prismatic rectangular section",
                    "end point load",
                ],
                limitations=[
                    "Shear deformation, stress concentrations, plasticity, fatigue, "
                    "and local attachment effects are excluded.",
                ],
                checks=[
                    "M*c/I section-property stress",
                    "Gauss-integrated Castigliano strain-energy deflection",
                ],
            ),
            _cantilever,
            _cantilever_check,
        ),
        _Service(
            _definition(
                "thermal.linear_expansion",
                version="2.1.0",
                domain="heat_transfer_and_thermomechanics",
                method="unconstrained isotropic linear thermal expansion",
                equations=["delta_L = L*alpha*delta_T"],
                required_inputs={
                    "length": _LENGTH,
                    "thermal_expansion_coefficient": _INV_TEMPERATURE,
                    "temperature_change": _TEMPERATURE,
                },
                required_quantity_kinds={
                    "temperature_change": "temperature_difference",
                },
                outputs={"length_change": _LENGTH},
                applicability=[
                    "uniform temperature change",
                    "constant coefficient over the temperature interval",
                    "unconstrained expansion",
                ],
                limitations=[
                    "Does not calculate thermal gradients, restraint stress, creep, or phase change.",
                ],
                checks=["Decimal endpoint-displacement thermal-stretch formulation"],
            ),
            _thermal_expansion,
            _thermal_check,
        ),
        _Service(
            _definition(
                "fluids.darcy_weisbach",
                version="1.1.0",
                domain="fluid_mechanics",
                method="Darcy-Weisbach fully developed circular-pipe pressure loss",
                equations=["delta_p = f*(L/D_h)*(rho*v^2/2)"],
                required_inputs={
                    "friction_factor": _DIMENSIONLESS,
                    "pipe_length": _LENGTH,
                    "hydraulic_diameter": _LENGTH,
                    "density": _DENSITY,
                    "velocity": _VELOCITY,
                    "reynolds_number": _DIMENSIONLESS,
                },
                outputs={"pressure_drop": _PRESSURE},
                applicability=[
                    "single-phase straight circular-pipe internal flow",
                    "declared Darcy friction factor",
                    "fully developed mean velocity representation",
                ],
                limitations=[
                    "Noncircular ducts, fittings, entrance effects, compressibility, cavitation, "
                    "and two-phase flow require additional models.",
                ],
                checks=[
                    "Darcy head loss followed by pressure conversion",
                    "laminar f=64/Re input applicability invariant",
                ],
            ),
            _darcy,
            _darcy_check,
        ),
        _Service(
            _definition(
                "tolerance.worst_case_three_term",
                domain="dimensional_tolerancing",
                method="engineering_math one-dimensional three-term worst-case stack",
                equations=[
                    "N_stack = N_a + N_b + N_c",
                    "T_stack = T_a + T_b + T_c",
                    "stack_min,max = N_stack -,+ T_stack",
                ],
                required_inputs={
                    "nominal_a": _LENGTH,
                    "nominal_b": _LENGTH,
                    "nominal_c": _LENGTH,
                    "tolerance_a": _LENGTH,
                    "tolerance_b": _LENGTH,
                    "tolerance_c": _LENGTH,
                },
                outputs={
                    "stack_nominal": _LENGTH,
                    "stack_bilateral_tolerance": _LENGTH,
                    "stack_minimum": _LENGTH,
                    "stack_maximum": _LENGTH,
                },
                applicability=[
                    "one-dimensional linear three-term stack",
                    "positive directions and symmetric bilateral tolerances",
                    "simultaneous adverse limits",
                ],
                limitations=[
                    "Direction reversal, covariance, form error, thermal effects, and process distributions are excluded."
                ],
                checks=["math.fsum nominal and adverse tolerance reconstruction"],
            ),
            _worst_case_three_term,
            _worst_case_three_term_check,
        ),
        _Service(
            _definition(
                "tolerance.rss_three_term",
                version="1.2.0",
                domain="dimensional_tolerancing",
                method=(
                    "engineering_math independent zero-mean three-term "
                    "root-sum-square tolerance stack"
                ),
                equations=["T_rss = sqrt(T_a^2 + T_b^2 + T_c^2)"],
                required_inputs={
                    "tolerance_a": _LENGTH,
                    "tolerance_b": _LENGTH,
                    "tolerance_c": _LENGTH,
                },
                outputs={"stack_uncertainty": _LENGTH},
                applicability=[
                    "three independent zero-mean contributors",
                    "input tolerances share an equivalent statistical interpretation",
                ],
                limitations=[
                    "Bias, covariance, datum shift, non-normal tails, and nonlinear geometry "
                    "are excluded.",
                ],
                checks=["math.hypot scaled Euclidean norm"],
            ),
            _rss,
            _rss_check,
        ),
        _Service(
            _definition(
                "reliability.series_three_component",
                version="1.1.0",
                domain="reliability",
                method="independent three-component series reliability",
                equations=["R_system = R_a*R_b*R_c"],
                required_inputs={
                    "reliability_a": _DIMENSIONLESS,
                    "reliability_b": _DIMENSIONLESS,
                    "reliability_c": _DIMENSIONLESS,
                },
                outputs={"system_reliability": _DIMENSIONLESS},
                applicability=[
                    "statistically independent component success events",
                    "series success requires all three components",
                    "common mission interval",
                ],
                limitations=[
                    "Common-cause, latent, repairable, standby, and time-varying failure modes "
                    "are excluded.",
                ],
                checks=["log-domain series reliability with explicit zero handling"],
            ),
            _series_reliability,
            _series_reliability_check,
        ),
    )
    installed = {
        definition.service_id
        for service in services
        for definition in (service.definition,)
    }
    capabilities = (
        GovernedAnalysisCapability(
            capability_id="analysis.first_principles_foundation",
            domain="multidomain_calculations",
            state="installed",
            implemented_service_ids=sorted(installed),
            applicability=[
                "bounded equations with explicit SI dimensional contracts",
            ],
            demonstrated_scope=[
                "fourteen provider-free analytical services with distinct built-in "
                "computational cross-checks",
            ],
            limitations=[
                "This foundation does not establish competence outside each declared applicability.",
            ],
        ),
        GovernedAnalysisCapability(
            capability_id="analysis.structural_external",
            domain="static_nonlinear_buckling_modal_fatigue",
            state="capability_gated",
            governed_adapter="engineering_workspaces.static_stress",
            applicability=["static stress is available only when the admitted Gmsh/CalculiX backend passes its probe"],
            limitations=[
                "Nonlinear, buckling, modal, fatigue, fracture, creep, and composite solvers "
                "remain unavailable unless separately installed and validated.",
            ],
            required_external_evidence=[
                "solver identity and version",
                "mesh quality and convergence",
                "boundary conditions and reaction balance",
                "independent reduced-order check",
            ],
        ),
        GovernedAnalysisCapability(
            capability_id="analysis.dynamics_motion",
            domain="rigid_body_multibody_vibration_rotordynamics_impact",
            state="unavailable",
            limitations=["No generally validated dynamics solver is installed."],
            required_external_evidence=[
                "solver provenance",
                "time-step or eigen convergence",
                "energy/momentum balance",
                "benchmark correlation",
            ],
        ),
        GovernedAnalysisCapability(
            capability_id="analysis.thermal_fluid_external",
            domain="thermal_cfd_compressible_aerodynamics_lubrication",
            state="unavailable",
            limitations=["No generally validated CFD or coupled thermal-fluid solver is installed."],
            required_external_evidence=[
                "governing equations and turbulence/material models",
                "mesh and iterative convergence",
                "mass/energy balance",
                "independent control-volume check",
            ],
        ),
        GovernedAnalysisCapability(
            capability_id="analysis.materials_and_tribology",
            domain="materials_compatibility_fatigue_wear_corrosion",
            state="unavailable",
            limitations=[
                "No universal sourced allowables or wear/corrosion-life database is installed.",
            ],
            required_external_evidence=[
                "authoritative material condition and allowable source",
                "environment and duty cycle",
                "applicability and uncertainty",
            ],
        ),
        GovernedAnalysisCapability(
            capability_id="analysis.uncertainty_optimization",
            domain="monte_carlo_doe_optimization_bayesian_statistics",
            state="unavailable",
            limitations=[
                "The RSS service is narrow; general stochastic and optimization workflows "
                "require a separately validated capability.",
            ],
        ),
        GovernedAnalysisCapability(
            capability_id="analysis.safety_reliability_business",
            domain="hazards_fmea_fault_tree_life_cost_schedule_trade_studies",
            state="unavailable",
            limitations=[
                "The series-reliability service is narrow and cannot replace hazard review, "
                "FMEA, life data, supplier quotes, or human safety authority.",
            ],
        ),
    )
    return CalculationServiceRegistry(services, capabilities=capabilities)


__all__ = [
    "CALCULATION_CONTRACT_ID",
    "CALCULATION_CONTRACT_VERSION",
    "CALCULATION_REGISTRY_VERSION",
    "AnalysisRequirementDispatch",
    "CalculationInput",
    "CalculationOutput",
    "CalculationReceipt",
    "CalculationServiceDefinition",
    "CalculationServiceRegistry",
    "GovernedAnalysisCapability",
    "default_calculation_registry",
]
