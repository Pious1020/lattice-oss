"""Versioned, immutable schemas for hash-bound engineering measurements."""

from __future__ import annotations

import hashlib
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, TypeVar

from .canonical import FrozenJsonObject, canonical_json_bytes, digest_sha256, freeze_json, to_primitive

SCHEMA_VERSION = "geometry-evidence/v1"
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/+-]*$")
_VERSION = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
_GOAL2_EVIDENCE_ID = re.compile(r"^evd-[a-z0-9]+(?:-[a-z0-9]+)*$")
_EnumT = TypeVar("_EnumT", bound=Enum)


class EvidenceValidationError(ValueError):
    """Raised when an evidence record would overstate or corrupt proof."""


class EvidenceStatus(str, Enum):
    PASS = "pass"
    FAIL = "fail"
    NOT_EVALUATED = "not_evaluated"
    ERROR = "error"


class Applicability(str, Enum):
    APPLICABLE = "applicable"
    NOT_APPLICABLE = "not_applicable"
    UNKNOWN = "unknown"


class MethodKind(str, Enum):
    EXACT_GEOMETRY = "exact_geometry"
    SAMPLED_GEOMETRY = "sampled_geometry"
    PHYSICAL_INSPECTION = "physical_inspection"
    DERIVED = "derived"


class ObservationKind(str, Enum):
    MEASURED = "measured"
    DERIVED_FROM_MEASUREMENTS = "derived_from_measurements"
    DECLARED_PARAMETER = "declared_parameter"
    MISSING = "missing"


class ProvenanceKind(str, Enum):
    CAD_MEASUREMENT = "cad_measurement"
    PHYSICAL_INSPECTION = "physical_inspection"
    DERIVED_MEASUREMENT = "derived_measurement"
    DECLARED_PARAMETER = "declared_parameter"
    MISSING = "missing"


class ExpectedOperator(str, Enum):
    EQUALS = "equals"
    AT_LEAST = "at_least"
    AT_MOST = "at_most"
    BETWEEN = "between"
    TRUE = "true"
    CUSTOM = "custom"


class TopologyKind(str, Enum):
    ASSEMBLY = "assembly"
    SOLID = "solid"
    SHELL = "shell"
    FACE = "face"
    EDGE = "edge"
    VERTEX = "vertex"
    REGION = "region"


class CoverageKind(str, Enum):
    EXACT = "exact"
    SAMPLED = "sampled"
    INSPECTION = "inspection"
    NONE = "none"


class UncertaintyKind(str, Enum):
    EXACT = "exact"
    BOUNDED = "bounded"
    STATISTICAL = "statistical"
    UNKNOWN = "unknown"


def _enum(value: _EnumT | str, enum_type: type[_EnumT], field_name: str) -> _EnumT:
    try:
        return value if isinstance(value, enum_type) else enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(item.value for item in enum_type)
        raise EvidenceValidationError(f"{field_name} must be one of: {allowed}") from exc


def _text(value: object, field_name: str, *, identifier: bool = False) -> str:
    if not isinstance(value, str) or not value.strip() or value != value.strip():
        raise EvidenceValidationError(f"{field_name} must be a non-empty trimmed string")
    if any(ord(character) < 32 for character in value):
        raise EvidenceValidationError(f"{field_name} must not contain control characters")
    if identifier and not _IDENTIFIER.fullmatch(value):
        raise EvidenceValidationError(f"{field_name} is not a canonical identifier")
    return value


def _number(value: object, field_name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise EvidenceValidationError(f"{field_name} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise EvidenceValidationError(f"{field_name} must be a finite number")
    if minimum is not None and result < minimum:
        raise EvidenceValidationError(f"{field_name} must be at least {minimum}")
    return 0.0 if result == 0.0 else result


def _optional_number(
    value: object | None, field_name: str, *, minimum: float | None = None
) -> float | None:
    return None if value is None else _number(value, field_name, minimum=minimum)


def _sha256(value: object, field_name: str) -> str:
    if not isinstance(value, str):
        raise EvidenceValidationError(f"{field_name} must be a SHA-256 string")
    normalized = value.lower()
    if len(normalized) != 64 or any(character not in "0123456789abcdef" for character in normalized):
        raise EvidenceValidationError(f"{field_name} must be 64 hexadecimal characters")
    return normalized


def normalize_timestamp(value: object, field_name: str = "recorded_at") -> str:
    """Validate an RFC 3339 timestamp and normalize it to UTC."""

    text = _text(value, field_name)
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise EvidenceValidationError(f"{field_name} must be an RFC 3339 timestamp") from exc
    if parsed.tzinfo is None:
        raise EvidenceValidationError(f"{field_name} must include a UTC offset")
    normalized = parsed.astimezone(timezone.utc).isoformat()
    return normalized.replace("+00:00", "Z")


@dataclass(frozen=True, slots=True)
class ArtifactIdentity:
    artifact_id: str
    sha256: str
    kind: str
    byte_size: int | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "artifact_id", _text(self.artifact_id, "artifact_id", identifier=True))
        object.__setattr__(self, "sha256", _sha256(self.sha256, "artifact.sha256"))
        object.__setattr__(self, "kind", _text(self.kind, "artifact.kind", identifier=True))
        if self.byte_size is not None:
            if isinstance(self.byte_size, bool) or not isinstance(self.byte_size, int):
                raise EvidenceValidationError("artifact.byte_size must be an integer")
            if self.byte_size < 0:
                raise EvidenceValidationError("artifact.byte_size must not be negative")

    @classmethod
    def from_bytes(cls, *, artifact_id: str, kind: str, content: bytes) -> ArtifactIdentity:
        if not isinstance(content, bytes):
            raise TypeError("content must be bytes")
        return cls(
            artifact_id=artifact_id,
            sha256=hashlib.sha256(content).hexdigest(),
            kind=kind,
            byte_size=len(content),
        )


@dataclass(frozen=True, slots=True)
class SubjectRef:
    generation_id: str
    entity_id: str
    state_version: str | None = None
    run_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "generation_id", _text(self.generation_id, "generation_id", identifier=True)
        )
        object.__setattr__(self, "entity_id", _text(self.entity_id, "entity_id", identifier=True))
        if self.state_version is not None:
            object.__setattr__(
                self, "state_version", _text(self.state_version, "state_version", identifier=True)
            )
        if self.run_id is not None:
            object.__setattr__(self, "run_id", _text(self.run_id, "run_id", identifier=True))


@dataclass(frozen=True, slots=True)
class MeasurementMethod:
    method_id: str
    version: str
    kind: MethodKind | str
    deterministic: bool
    implementation_sha256: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "method_id", _text(self.method_id, "method_id", identifier=True))
        version = _text(self.version, "method.version")
        if not _VERSION.fullmatch(version):
            raise EvidenceValidationError("method.version is not a canonical version")
        object.__setattr__(self, "version", version)
        object.__setattr__(self, "kind", _enum(self.kind, MethodKind, "method.kind"))
        if not isinstance(self.deterministic, bool):
            raise EvidenceValidationError("method.deterministic must be boolean")
        if self.implementation_sha256 is not None:
            object.__setattr__(
                self,
                "implementation_sha256",
                _sha256(self.implementation_sha256, "method.implementation_sha256"),
            )


@dataclass(frozen=True, slots=True)
class ExpectedCondition:
    operator: ExpectedOperator | str
    units: str
    value: object | None = None
    minimum: float | None = None
    maximum: float | None = None
    description: str = ""

    def __post_init__(self) -> None:
        operator = _enum(self.operator, ExpectedOperator, "expected.operator")
        object.__setattr__(self, "operator", operator)
        object.__setattr__(self, "units", _text(self.units, "expected.units", identifier=True))
        object.__setattr__(self, "value", freeze_json(self.value))
        object.__setattr__(
            self, "minimum", _optional_number(self.minimum, "expected.minimum")
        )
        object.__setattr__(
            self, "maximum", _optional_number(self.maximum, "expected.maximum")
        )
        if self.description:
            object.__setattr__(self, "description", _text(self.description, "expected.description"))

        if operator is ExpectedOperator.EQUALS:
            if self.value is None or self.minimum is not None or self.maximum is not None:
                raise EvidenceValidationError("equals requires value and forbids minimum/maximum")
        elif operator is ExpectedOperator.AT_LEAST:
            if self.minimum is None or self.value is not None or self.maximum is not None:
                raise EvidenceValidationError("at_least requires only minimum")
        elif operator is ExpectedOperator.AT_MOST:
            if self.maximum is None or self.value is not None or self.minimum is not None:
                raise EvidenceValidationError("at_most requires only maximum")
        elif operator is ExpectedOperator.BETWEEN:
            if self.minimum is None or self.maximum is None or self.value is not None:
                raise EvidenceValidationError("between requires minimum and maximum")
            if self.minimum > self.maximum:
                raise EvidenceValidationError("expected minimum must not exceed maximum")
        elif operator is ExpectedOperator.TRUE:
            if self.value is not None or self.minimum is not None or self.maximum is not None:
                raise EvidenceValidationError("true forbids value/minimum/maximum")
        elif not self.description:
            raise EvidenceValidationError("custom expected conditions require a description")


@dataclass(frozen=True, slots=True)
class ObservedValue:
    value: object | None
    units: str
    kind: ObservationKind | str = ObservationKind.MEASURED

    def __post_init__(self) -> None:
        kind = _enum(self.kind, ObservationKind, "observed.kind")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "units", _text(self.units, "observed.units", identifier=True))
        object.__setattr__(self, "value", freeze_json(self.value))
        if kind is ObservationKind.MISSING and self.value is not None:
            raise EvidenceValidationError("a missing observation cannot contain a value")
        if kind is not ObservationKind.MISSING and self.value is None:
            raise EvidenceValidationError("a non-missing observation requires a value")


@dataclass(frozen=True, slots=True)
class Tolerance:
    absolute: float = 0.0
    relative_fraction: float = 0.0
    units: str = "1"

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "absolute", _number(self.absolute, "tolerance.absolute", minimum=0.0)
        )
        object.__setattr__(
            self,
            "relative_fraction",
            _number(self.relative_fraction, "tolerance.relative_fraction", minimum=0.0),
        )
        object.__setattr__(self, "units", _text(self.units, "tolerance.units", identifier=True))


@dataclass(frozen=True, slots=True)
class TopologyReference:
    kind: TopologyKind | str
    topology_id: str
    persistent_name: str | None = None
    path: tuple[str, ...] = ()
    transform_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", _enum(self.kind, TopologyKind, "topology.kind"))
        object.__setattr__(
            self, "topology_id", _text(self.topology_id, "topology_id", identifier=True)
        )
        if self.persistent_name is not None:
            object.__setattr__(
                self,
                "persistent_name",
                _text(self.persistent_name, "topology.persistent_name", identifier=True),
            )
        object.__setattr__(
            self,
            "path",
            tuple(_text(item, "topology.path item", identifier=True) for item in self.path),
        )
        if self.transform_id is not None:
            object.__setattr__(
                self,
                "transform_id",
                _text(self.transform_id, "topology.transform_id", identifier=True),
            )


@dataclass(frozen=True, slots=True)
class Coverage:
    kind: CoverageKind | str
    fraction: float
    required_fraction: float = 1.0
    sample_count: int = 0
    population_count: int | None = None
    resolution: str | None = None

    def __post_init__(self) -> None:
        kind = _enum(self.kind, CoverageKind, "coverage.kind")
        object.__setattr__(self, "kind", kind)
        fraction = _number(self.fraction, "coverage.fraction", minimum=0.0)
        required = _number(self.required_fraction, "coverage.required_fraction", minimum=0.0)
        if fraction > 1.0 or required > 1.0:
            raise EvidenceValidationError("coverage fractions must not exceed 1")
        object.__setattr__(self, "fraction", fraction)
        object.__setattr__(self, "required_fraction", required)
        if isinstance(self.sample_count, bool) or not isinstance(self.sample_count, int):
            raise EvidenceValidationError("coverage.sample_count must be an integer")
        if self.sample_count < 0:
            raise EvidenceValidationError("coverage.sample_count must not be negative")
        if self.population_count is not None:
            if isinstance(self.population_count, bool) or not isinstance(self.population_count, int):
                raise EvidenceValidationError("coverage.population_count must be an integer")
            if self.population_count < 0 or self.sample_count > self.population_count:
                raise EvidenceValidationError("coverage sample count exceeds its population")
        if self.resolution is not None:
            object.__setattr__(
                self, "resolution", _text(self.resolution, "coverage.resolution")
            )
        if kind is CoverageKind.NONE and (fraction != 0.0 or self.sample_count != 0):
            raise EvidenceValidationError("coverage kind none requires zero coverage and samples")
        if kind is CoverageKind.EXACT and fraction != 1.0:
            raise EvidenceValidationError("exact coverage requires fraction=1")
        if kind is not CoverageKind.NONE and self.sample_count < 1:
            raise EvidenceValidationError("evaluated coverage requires at least one sample")

    @property
    def adequate(self) -> bool:
        return (
            self.kind is not CoverageKind.NONE
            and self.sample_count > 0
            and self.fraction >= self.required_fraction
        )


@dataclass(frozen=True, slots=True)
class Uncertainty:
    kind: UncertaintyKind | str
    units: str
    absolute: float | None = None
    relative_fraction: float | None = None
    confidence: float | None = None
    basis: str = ""

    def __post_init__(self) -> None:
        kind = _enum(self.kind, UncertaintyKind, "uncertainty.kind")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "units", _text(self.units, "uncertainty.units", identifier=True))
        object.__setattr__(
            self,
            "absolute",
            _optional_number(self.absolute, "uncertainty.absolute", minimum=0.0),
        )
        object.__setattr__(
            self,
            "relative_fraction",
            _optional_number(
                self.relative_fraction, "uncertainty.relative_fraction", minimum=0.0
            ),
        )
        object.__setattr__(
            self, "confidence", _optional_number(self.confidence, "uncertainty.confidence")
        )
        if self.confidence is not None and not 0.0 < self.confidence <= 1.0:
            raise EvidenceValidationError("uncertainty.confidence must be in (0, 1]")
        if self.basis:
            object.__setattr__(self, "basis", _text(self.basis, "uncertainty.basis"))
        if kind is UncertaintyKind.EXACT:
            if (self.absolute not in (None, 0.0)) or (
                self.relative_fraction not in (None, 0.0)
            ):
                raise EvidenceValidationError("exact uncertainty cannot be nonzero")
        elif kind is UncertaintyKind.UNKNOWN:
            if self.absolute is not None or self.relative_fraction is not None:
                raise EvidenceValidationError("unknown uncertainty cannot claim a bound")
        elif self.absolute is None and self.relative_fraction is None:
            raise EvidenceValidationError("bounded/statistical uncertainty requires a bound")

    @property
    def known(self) -> bool:
        return self.kind is not UncertaintyKind.UNKNOWN

    def bound_for(self, observed: float) -> float:
        if not self.known:
            raise EvidenceValidationError("unknown uncertainty has no numerical bound")
        return (self.absolute or 0.0) + abs(observed) * (self.relative_fraction or 0.0)


@dataclass(frozen=True, slots=True)
class Provenance:
    kind: ProvenanceKind | str
    producer: str
    source_id: str | None = None
    source_artifact: ArtifactIdentity | None = None
    recorded_at: str | None = None
    metadata: FrozenJsonObject | dict[str, object] = field(default_factory=FrozenJsonObject)

    def __post_init__(self) -> None:
        kind = _enum(self.kind, ProvenanceKind, "provenance.kind")
        object.__setattr__(self, "kind", kind)
        object.__setattr__(
            self, "producer", _text(self.producer, "provenance.producer", identifier=True)
        )
        if self.source_id is not None:
            object.__setattr__(
                self, "source_id", _text(self.source_id, "provenance.source_id", identifier=True)
            )
        if self.source_artifact is not None and not isinstance(
            self.source_artifact, ArtifactIdentity
        ):
            raise EvidenceValidationError("provenance.source_artifact is malformed")
        if self.recorded_at is not None:
            object.__setattr__(self, "recorded_at", normalize_timestamp(self.recorded_at))
        metadata = self.metadata
        if not isinstance(metadata, FrozenJsonObject):
            if not isinstance(metadata, dict):
                raise EvidenceValidationError("provenance.metadata must be an object")
            metadata = FrozenJsonObject(metadata)
        object.__setattr__(self, "metadata", metadata)
        if kind is ProvenanceKind.PHYSICAL_INSPECTION:
            if self.source_artifact is None or self.recorded_at is None or self.source_id is None:
                raise EvidenceValidationError(
                    "physical inspection provenance requires source id, artifact, and timestamp"
                )


def evaluate_condition(
    expected: ExpectedCondition,
    observed: ObservedValue,
    tolerance: Tolerance,
    uncertainty: Uncertainty,
) -> bool | None:
    """Conservatively evaluate a built-in expected condition.

    ``None`` means the custom predicate is intentionally opaque to this package.
    Numeric comparisons account for both allowed tolerance and the full declared
    uncertainty bound, so an interval crossing the allowed boundary cannot pass.
    """

    if expected.units != observed.units:
        raise EvidenceValidationError("expected and observed units must match")
    if tolerance.absolute > 0.0 and tolerance.units != expected.units:
        raise EvidenceValidationError("absolute tolerance units must match the observation")
    if uncertainty.absolute not in (None, 0.0) and uncertainty.units != expected.units:
        raise EvidenceValidationError("absolute uncertainty units must match the observation")
    if not uncertainty.known:
        raise EvidenceValidationError("an unknown uncertainty cannot produce an evaluated result")
    if expected.operator is ExpectedOperator.CUSTOM:
        return None
    if expected.operator is ExpectedOperator.TRUE:
        return observed.value is True

    if expected.operator is ExpectedOperator.EQUALS and not (
        isinstance(expected.value, (int, float))
        and not isinstance(expected.value, bool)
        and isinstance(observed.value, (int, float))
        and not isinstance(observed.value, bool)
    ):
        return observed.value == expected.value and uncertainty.bound_for(0.0) == 0.0

    if isinstance(observed.value, bool) or not isinstance(observed.value, (int, float)):
        raise EvidenceValidationError("numeric expected condition requires a numeric observation")
    observed_number = float(observed.value)
    uncertainty_bound = uncertainty.bound_for(observed_number)

    def allowed(reference: float) -> float:
        return tolerance.absolute + abs(reference) * tolerance.relative_fraction

    if expected.operator is ExpectedOperator.EQUALS:
        expected_number = float(expected.value)  # type: ignore[arg-type]
        return abs(observed_number - expected_number) + uncertainty_bound <= allowed(
            expected_number
        )
    if expected.operator is ExpectedOperator.AT_LEAST:
        minimum = float(expected.minimum)  # type: ignore[arg-type]
        return observed_number - uncertainty_bound >= minimum - allowed(minimum)
    if expected.operator is ExpectedOperator.AT_MOST:
        maximum = float(expected.maximum)  # type: ignore[arg-type]
        return observed_number + uncertainty_bound <= maximum + allowed(maximum)
    if expected.operator is ExpectedOperator.BETWEEN:
        minimum = float(expected.minimum)  # type: ignore[arg-type]
        maximum = float(expected.maximum)  # type: ignore[arg-type]
        return (
            observed_number - uncertainty_bound >= minimum - allowed(minimum)
            and observed_number + uncertainty_bound <= maximum + allowed(maximum)
        )
    raise AssertionError(f"unhandled expected operator: {expected.operator}")


@dataclass(frozen=True, slots=True)
class MeasurementEvidence:
    evidence_id: str
    quantity: str
    artifact: ArtifactIdentity
    subject: SubjectRef
    method: MeasurementMethod
    expected: ExpectedCondition
    status: EvidenceStatus | str
    applicability: Applicability | str
    provenance: Provenance
    coverage: Coverage
    uncertainty: Uncertainty
    observed: ObservedValue | None = None
    tolerance: Tolerance = field(default_factory=Tolerance)
    topology_references: tuple[TopologyReference, ...] = ()
    message: str = ""
    error: str | None = None
    schema_version: str = field(default=SCHEMA_VERSION, init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "evidence_id", _text(self.evidence_id, "evidence_id", identifier=True)
        )
        if not _GOAL2_EVIDENCE_ID.fullmatch(self.evidence_id):
            raise EvidenceValidationError(
                "evidence_id must be a canonical lowercase 'evd-' dash slug"
            )
        object.__setattr__(self, "quantity", _text(self.quantity, "quantity", identifier=True))
        for field_name, field_type in (
            ("artifact", ArtifactIdentity),
            ("subject", SubjectRef),
            ("method", MeasurementMethod),
            ("expected", ExpectedCondition),
            ("provenance", Provenance),
            ("coverage", Coverage),
            ("uncertainty", Uncertainty),
            ("tolerance", Tolerance),
        ):
            if not isinstance(getattr(self, field_name), field_type):
                raise EvidenceValidationError(f"{field_name} is malformed")
        if self.observed is not None and not isinstance(self.observed, ObservedValue):
            raise EvidenceValidationError("observed is malformed")
        status = _enum(self.status, EvidenceStatus, "status")
        applicability = _enum(self.applicability, Applicability, "applicability")
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "applicability", applicability)
        object.__setattr__(self, "topology_references", tuple(self.topology_references))
        if any(not isinstance(item, TopologyReference) for item in self.topology_references):
            raise EvidenceValidationError("topology_references contains a malformed item")
        topology_keys = [
            (item.kind.value, item.topology_id, item.persistent_name, item.path)
            for item in self.topology_references
        ]
        if len(topology_keys) != len(set(topology_keys)):
            raise EvidenceValidationError("topology_references must be unique")
        if self.message:
            object.__setattr__(self, "message", _text(self.message, "message"))
        if self.error is not None:
            object.__setattr__(self, "error", _text(self.error, "error"))

        evaluated = status in (EvidenceStatus.PASS, EvidenceStatus.FAIL)
        if evaluated:
            if applicability is not Applicability.APPLICABLE:
                raise EvidenceValidationError("pass/fail evidence must be applicable")
            if self.observed is None or self.observed.kind not in (
                ObservationKind.MEASURED,
                ObservationKind.DERIVED_FROM_MEASUREMENTS,
            ):
                raise EvidenceValidationError(
                    "pass/fail requires a measured or measurement-derived observation"
                )
            if self.provenance.kind not in (
                ProvenanceKind.CAD_MEASUREMENT,
                ProvenanceKind.PHYSICAL_INSPECTION,
                ProvenanceKind.DERIVED_MEASUREMENT,
            ):
                raise EvidenceValidationError("declared or missing provenance cannot pass/fail")
            if status is EvidenceStatus.PASS and not self.coverage.adequate:
                raise EvidenceValidationError("inadequate coverage cannot pass")
            if status is EvidenceStatus.FAIL and self.coverage.kind is CoverageKind.NONE:
                raise EvidenceValidationError("failure requires at least one measured sample")
            if not self.uncertainty.known:
                raise EvidenceValidationError("unknown uncertainty cannot pass/fail")
            if self.artifact.byte_size == 0:
                raise EvidenceValidationError("an empty artifact cannot support pass/fail")
            if self.error is not None:
                raise EvidenceValidationError("pass/fail evidence cannot contain an error")
            computed = evaluate_condition(
                self.expected, self.observed, self.tolerance, self.uncertainty
            )
            if computed is not None and computed is not (status is EvidenceStatus.PASS):
                raise EvidenceValidationError("status contradicts expected/observed values")
        elif status is EvidenceStatus.ERROR:
            if self.error is None:
                raise EvidenceValidationError("error status requires an error message")
        elif self.error is not None:
            raise EvidenceValidationError("only error status may carry an error message")

        if applicability is Applicability.NOT_APPLICABLE and status is not EvidenceStatus.NOT_EVALUATED:
            raise EvidenceValidationError("not-applicable evidence must be not_evaluated")
        if self.observed is not None and self.observed.kind is ObservationKind.DECLARED_PARAMETER:
            if status is not EvidenceStatus.NOT_EVALUATED:
                raise EvidenceValidationError("declared parameters are never measured proof")
        if self.provenance.kind is ProvenanceKind.DECLARED_PARAMETER:
            if status is not EvidenceStatus.NOT_EVALUATED:
                raise EvidenceValidationError("declared provenance is never measured proof")
        if self.observed is None and evaluated:
            raise EvidenceValidationError("missing observation cannot pass/fail")

    def to_dict(self) -> dict[str, Any]:
        """Return the complete v1 record as ordinary JSON-compatible data."""

        value = to_primitive(self)
        if not isinstance(value, dict):
            raise AssertionError("measurement evidence did not serialize to an object")
        return value

    def canonical_bytes(self) -> bytes:
        """Return the canonical bytes whose digest identifies this exact record."""

        return canonical_json_bytes(self)

    @property
    def digest_sha256(self) -> str:
        return digest_sha256(self)
