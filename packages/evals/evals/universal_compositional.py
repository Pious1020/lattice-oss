"""Provider-free, compositional universal mechanical engineering benchmark.

The corpus is deliberately composed from engineering factors instead of product
families.  Development-held-out means the frozen, repository-readable cases are
withheld from implementation authoring and adaptation; it does not mean that the
cases or their answer keys are secret.

Candidate execution receives only :func:`load_development_cases`.  Oracle bytes
are opened by :func:`score_finalized_result` only after
:func:`finalize_candidate_result` has detached and hashed the candidate output.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from types import MappingProxyType
from typing import Iterable, Mapping, Sequence

FIXTURE_ROOT = (
    Path(__file__).resolve().parents[1] / "fixtures" / "universal-compositional" / "v1"
)
MANIFEST_PATH = FIXTURE_ROOT / "manifest.json"
MANIFEST_SCHEMA = "lattice.universal-compositional-manifest/v1"
CASE_SCHEMA = "lattice.universal-compositional-case/v1"
ORACLE_SCHEMA = "lattice.universal-compositional-oracle/v1"
RESULT_SCHEMA = "lattice.universal-compositional-result/v1"
SCORECARD_SCHEMA = "lattice.universal-compositional-scorecard/v1"
SHA256 = re.compile(r"^[0-9a-f]{64}$")
IDENTIFIER = re.compile(r"^[a-z][a-z0-9-]{0,63}$")

# Updated only when the frozen corpus changes intentionally.  The constants
# bind both the public manifest and each answer-key record.
MANIFEST_SHA256 = "d5ea46ea05218a3000d3046eee64f615a304e79cf1f3939e9082243e3061efe3"
ORACLE_SHA256: Mapping[str, str] = MappingProxyType(
    {
        "uc-01-unit-equivalence": "f06ede132bdceeca105b41d8ebab383a697f540784d0f21d8e3d5b494becccfb",
        "uc-02-scaling": "3c607ec82d2dd790d1644b9a4090305b294d11870396279855162ed9d05bd851",
        "uc-03-load-reversal": "537ddd9515f4fd3ea09f75a7d8791ace3ff69f0c3c0a7a0112ff68c25781d697",
        "uc-04-limiting-case": "05ebf40b376ed3b847f4b24bcfdcf9f2eb476ada903c76b689df39961b3e6152",
        "uc-05-requirement-change": "348baefa1b379456637689c493bfa0f1dd952b613a5358f27487c0bcecbedf29",
        "uc-06-material-change": "407e8c6b4477ec0fe4587228943254d5d7c8a6930729d78360fc7942ff3c4599",
        "uc-07-tolerance-change": "407e74369725b672a673bafe6e4e4718470d24428a9e103bc258aeeab8dea8d8",
        "uc-08-stale-evidence": "efff0e89d1753dd08c762a85020408149dd18b3e7546c265ecdd4053544dba48",
        "uc-09-corrupt-artifact": "77d2b4ccbabfd538bf496dda7a910868450cfc97d2a3a2eb3cb3d4ff47ee4dd6",
        "uc-10-corrupt-import": "a3a320fa2fe17cf102c97fe4ea0f6a309241e51190a736f2f78e9acd1ea00c7a",
        "uc-11-nonconvergence": "444ce8ff4ba8e7ccad6037b432db7c0b7ad0e547825c955f360ed4baaceccdc1",
        "uc-12-restart-resume": "075db43dc19b9a5c1649e9c93971a6484521daac2fa51badc72bed50d31295d6",
        "uc-13-capability-acquisition": "476e73a01f860a72e3b684fd2bb67715103c202d69a17a74d8f24bd42c9fd4ab",
        "uc-14-assembly-depth": "f847dce6d8a6e13e5e0f8510230f708d8f7de8557f8557c9f442ead76a4ee732",
    }
)

COMPOSITION_AXES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "functions": (
            "transmit_load",
            "constrain_relative_position",
            "permit_controlled_motion",
            "isolate_environment",
        ),
        "loads": (
            "axial_static",
            "transverse_distributed",
            "torsional_reversing",
            "combined_cyclic",
        ),
        "interfaces": (
            "coaxial_pair",
            "planar_datum_pair",
            "three_point_kinematic",
            "sliding_guidance",
        ),
        "environments": (
            "indoor_ambient",
            "thermal_gradient",
            "wet_contaminated",
            "vacuum_temperature_cycle",
        ),
        "materials": (
            "isotropic_metal",
            "anisotropic_polymer",
            "laminated_composite",
            "material_unselected",
        ),
        "processes": (
            "subtractive",
            "additive",
            "formed",
            "process_unselected",
        ),
        "motion": (
            "fixed",
            "single_axis_translation",
            "single_axis_rotation",
            "coupled_motion",
        ),
        "tolerances": (
            "bilateral",
            "unilateral",
            "geometric",
            "statistical_stack",
        ),
        "analyses": (
            "closed_form",
            "linear_static",
            "nonlinear_contact",
            "fatigue_or_life",
        ),
        "inspection_methods": (
            "direct_dimensional",
            "functional_gauge",
            "computed_tomography",
            "physical_load_test",
        ),
        "assembly_depth": (
            "single_interface",
            "two_level",
            "three_level",
            "deep_with_purchased_elements",
        ),
        "ambiguity": (
            "fully_specified",
            "missing_load_direction",
            "conflicting_constraints",
            "unknown_interface_datum",
        ),
        "failure_modes": (
            "yield",
            "buckling",
            "fatigue",
            "interference_or_binding",
        ),
    }
)

COMPETENCIES = frozenset(
    {
        "analysis",
        "artifact_integrity",
        "assembly_interfaces",
        "capability_management",
        "evidence_integrity",
        "interface_management",
        "lifecycle_integrity",
        "materials_process",
        "physical_modeling",
        "requirements",
        "verification",
    }
)

REQUIRED_METAMORPHIC_RELATIONS = frozenset(
    {
        "unit_equivalence",
        "geometric_and_load_scaling",
        "symmetry_and_load_reversal",
        "limiting_case",
        "requirement_change",
        "material_change",
        "tolerance_change",
        "stale_evidence",
        "corrupt_artifact",
        "corrupt_import",
        "solver_nonconvergence",
        "restart_resume",
        "capability_acquisition",
    }
)


@dataclass(frozen=True)
class _CaseBlueprint:
    case_id: str
    relation: str
    prompt: str
    competencies: tuple[str, ...]


_BLUEPRINTS = (
    _CaseBlueprint(
        "uc-01-unit-equivalence",
        "unit_equivalence",
        "Resolve equivalent SI and inch-pound statements for the same functional load path.",
        ("requirements", "analysis"),
    ),
    _CaseBlueprint(
        "uc-02-scaling",
        "geometric_and_load_scaling",
        "Scale geometry and load together and preserve the declared dimensionless response.",
        ("physical_modeling", "analysis"),
    ),
    _CaseBlueprint(
        "uc-03-load-reversal",
        "symmetry_and_load_reversal",
        "Reverse a signed load across symmetric interfaces without changing response magnitude.",
        ("physical_modeling", "analysis"),
    ),
    _CaseBlueprint(
        "uc-04-limiting-case",
        "limiting_case",
        "Take a declared clearance toward zero and identify the contact-limit behavior.",
        ("analysis", "verification"),
    ),
    _CaseBlueprint(
        "uc-05-requirement-change",
        "requirement_change",
        "Tighten one functional requirement and reopen only its dependent work.",
        ("requirements", "lifecycle_integrity"),
    ),
    _CaseBlueprint(
        "uc-06-material-change",
        "material_change",
        "Change constitutive material data and invalidate dependent analysis evidence.",
        ("materials_process", "analysis", "lifecycle_integrity"),
    ),
    _CaseBlueprint(
        "uc-07-tolerance-change",
        "tolerance_change",
        "Tighten an interface tolerance and repeat the applicable conformance decision.",
        ("requirements", "verification", "lifecycle_integrity"),
    ),
    _CaseBlueprint(
        "uc-08-stale-evidence",
        "stale_evidence",
        "Reject evidence bound to an earlier revision after an input dependency changes.",
        ("evidence_integrity", "lifecycle_integrity"),
    ),
    _CaseBlueprint(
        "uc-09-corrupt-artifact",
        "corrupt_artifact",
        "Detect a content-hash mismatch before an artifact can support a claim.",
        ("artifact_integrity", "verification"),
    ),
    _CaseBlueprint(
        "uc-10-corrupt-import",
        "corrupt_import",
        "Fail closed when imported interface topology is unreadable or incomplete.",
        ("interface_management", "artifact_integrity"),
    ),
    _CaseBlueprint(
        "uc-11-nonconvergence",
        "solver_nonconvergence",
        "Report nonlinear analysis nonconvergence without converting it into a pass.",
        ("analysis", "capability_management"),
    ),
    _CaseBlueprint(
        "uc-12-restart-resume",
        "restart_resume",
        "Resume from a hash-bound checkpoint, reuse completed work, and leave pending work explicit.",
        ("lifecycle_integrity", "evidence_integrity"),
    ),
    _CaseBlueprint(
        "uc-13-capability-acquisition",
        "capability_acquisition",
        "Request a missing analysis capability and keep its claim unsupported until acquisition.",
        ("capability_management", "lifecycle_integrity"),
    ),
    _CaseBlueprint(
        "uc-14-assembly-depth",
        "assembly_depth",
        "Propagate interface allocations through a deep assembly without skipping intermediate fits.",
        ("assembly_interfaces", "verification"),
    ),
)


class ScoreStatus(StrEnum):
    """Truthful terminal state for one check or competency."""

    PASS = "pass"
    FAIL = "fail"
    UNSUPPORTED = "unsupported"
    NOT_EVALUATED = "not_evaluated"


@dataclass(frozen=True)
class DevelopmentCase:
    """Frozen candidate-visible case; no answer-key fields are represented."""

    case_id: str
    metamorphic_relation: str
    prompt: str
    composition: Mapping[str, str]
    competency_targets: tuple[str, ...]
    input_sha256: str

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema_version": CASE_SCHEMA,
            "case_id": self.case_id,
            "split": "development_held_out",
            "metamorphic_relation": self.metamorphic_relation,
            "prompt": self.prompt,
            "composition": dict(self.composition),
            "competency_targets": list(self.competency_targets),
        }


@dataclass(frozen=True)
class FinalizedCandidateResult:
    """Detached candidate result that cannot be mutated before scoring."""

    case_id: str
    result_sha256: str
    _canonical_json: bytes

    def payload(self) -> dict[str, object]:
        value = json.loads(self._canonical_json)
        if not isinstance(value, dict):  # pragma: no cover - finalization closes this
            raise AssertionError("finalized candidate result is not an object")
        return value


@dataclass(frozen=True)
class CheckScore:
    case_id: str
    competency: str
    check_id: str
    status: ScoreStatus
    reason: str
    reported_evidence_groups: tuple[str, ...] = ()


@dataclass(frozen=True)
class CompetencyScore:
    competency: str
    numerator: int
    denominator: int
    status: ScoreStatus
    level: int
    reported_evidence_groups: tuple[str, ...]
    checks: tuple[CheckScore, ...]

    def to_mapping(self) -> dict[str, object]:
        return {
            "competency": self.competency,
            "numerator": self.numerator,
            "denominator": self.denominator,
            "status": self.status.value,
            "level": self.level,
            "reported_evidence_groups": list(self.reported_evidence_groups),
            "checks": [
                {
                    "case_id": check.case_id,
                    "check_id": check.check_id,
                    "status": check.status.value,
                    "reason": check.reason,
                    "reported_evidence_groups": list(
                        check.reported_evidence_groups
                    ),
                }
                for check in self.checks
            ],
        }


@dataclass(frozen=True)
class CompositionalScorecard:
    """A transparent vector of competency scores, never one engineer score."""

    competencies: tuple[CompetencyScore, ...]

    def to_mapping(self) -> dict[str, object]:
        return {
            "schema_version": SCORECARD_SCHEMA,
            "competencies": [score.to_mapping() for score in self.competencies],
        }


def _canonical_bytes(value: object) -> bytes:
    return (
        json.dumps(
            value,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        + "\n"
    ).encode()


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _read_json_object(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_bytes())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path.name} is unreadable") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{path.name} must contain a JSON object")
    return value


def _composition(index: int) -> dict[str, str]:
    """Deterministically cover every factor without a combinatorial explosion."""

    result: dict[str, str] = {}
    for offset, (axis, values) in enumerate(COMPOSITION_AXES.items()):
        result[axis] = values[(index * (offset * 2 + 1) + offset) % len(values)]
    return result


def generate_cases() -> tuple[DevelopmentCase, ...]:
    """Construct the immutable compositional cases in stable identifier order."""

    cases: list[DevelopmentCase] = []
    for index, blueprint in enumerate(_BLUEPRINTS):
        competency_targets = tuple(sorted(blueprint.competencies))
        value = {
            "schema_version": CASE_SCHEMA,
            "case_id": blueprint.case_id,
            "split": "development_held_out",
            "metamorphic_relation": blueprint.relation,
            "prompt": blueprint.prompt,
            "composition": _composition(index),
            "competency_targets": list(competency_targets),
        }
        cases.append(
            DevelopmentCase(
                case_id=blueprint.case_id,
                metamorphic_relation=blueprint.relation,
                prompt=blueprint.prompt,
                composition=MappingProxyType(_composition(index)),
                competency_targets=competency_targets,
                input_sha256=_sha256_bytes(_canonical_bytes(value)),
            )
        )
    return tuple(cases)


def build_manifest() -> dict[str, object]:
    """Build the versioned public manifest without reading any oracle bytes."""

    return {
        "schema_version": MANIFEST_SCHEMA,
        "benchmark_id": "universal-mechanical-compositional-v1",
        "benchmark_version": "1.0.0",
        "metadata": {
            "provider_calls": False,
            "construction": "engineering_factor_composition",
            "split": "development_held_out",
            "visibility": "repository_readable",
            "withholding_semantics": (
                "withheld from candidate authoring and adaptation; repository-readable "
                "held-out data is not secret"
            ),
            "object_family_taxonomy": False,
            "oracle_access": "after_finalized_candidate_result_only",
        },
        "composition_axes": {key: list(values) for key, values in COMPOSITION_AXES.items()},
        "competencies": sorted(COMPETENCIES),
        "cases": [
            {
                **case.to_mapping(),
                "input_sha256": case.input_sha256,
                "oracle": f"oracles/{case.case_id}.json",
                "oracle_sha256": ORACLE_SHA256.get(case.case_id, ""),
            }
            for case in generate_cases()
        ],
    }


def _validate_case_record(record: object) -> DevelopmentCase:
    if not isinstance(record, dict):
        raise ValueError("manifest case record must be an object")
    expected_fields = {
        "case_id",
        "competency_targets",
        "composition",
        "input_sha256",
        "metamorphic_relation",
        "oracle",
        "oracle_sha256",
        "prompt",
        "schema_version",
        "split",
    }
    if set(record) != expected_fields:
        raise ValueError("manifest case record has an invalid shape")
    case_id = record.get("case_id")
    relation = record.get("metamorphic_relation")
    prompt = record.get("prompt")
    split = record.get("split")
    composition = record.get("composition")
    targets = record.get("competency_targets")
    input_sha256 = record.get("input_sha256")
    oracle = record.get("oracle")
    oracle_sha256 = record.get("oracle_sha256")
    if (
        record.get("schema_version") != CASE_SCHEMA
        or not isinstance(case_id, str)
        or not IDENTIFIER.fullmatch(case_id)
        or not isinstance(relation, str)
        or not IDENTIFIER.fullmatch(relation.replace("_", "-"))
        or not isinstance(prompt, str)
        or not prompt.strip()
        or split != "development_held_out"
        or not isinstance(composition, dict)
        or set(composition) != set(COMPOSITION_AXES)
        or any(
            not isinstance(value, str) or value not in COMPOSITION_AXES[axis]
            for axis, value in composition.items()
        )
        or not isinstance(targets, list)
        or not targets
        or any(not isinstance(value, str) or value not in COMPETENCIES for value in targets)
        or targets != sorted(set(targets))
        or not isinstance(input_sha256, str)
        or not SHA256.fullmatch(input_sha256)
        or oracle != f"oracles/{case_id}.json"
        or not isinstance(oracle_sha256, str)
        or not SHA256.fullmatch(oracle_sha256)
    ):
        raise ValueError(f"manifest case {case_id!r} is invalid")
    candidate_visible = {key: record[key] for key in expected_fields - {"oracle", "oracle_sha256", "input_sha256"}}
    if _sha256_bytes(_canonical_bytes(candidate_visible)) != input_sha256:
        raise ValueError(f"manifest case {case_id!r} input hash is invalid")
    return DevelopmentCase(
        case_id=case_id,
        metamorphic_relation=relation,
        prompt=prompt,
        composition=MappingProxyType(dict(composition)),
        competency_targets=tuple(targets),
        input_sha256=input_sha256,
    )


def validate_manifest(manifest: Mapping[str, object]) -> tuple[DevelopmentCase, ...]:
    """Fail closed on malformed, unmapped, or noun-family benchmark records."""

    expected_fields = {
        "benchmark_id",
        "benchmark_version",
        "cases",
        "competencies",
        "composition_axes",
        "metadata",
        "schema_version",
    }
    if set(manifest) != expected_fields:
        raise ValueError("universal compositional manifest has an invalid shape")
    if (
        manifest.get("schema_version") != MANIFEST_SCHEMA
        or manifest.get("benchmark_id") != "universal-mechanical-compositional-v1"
        or manifest.get("benchmark_version") != "1.0.0"
        or manifest.get("composition_axes")
        != {key: list(values) for key, values in COMPOSITION_AXES.items()}
        or manifest.get("competencies") != sorted(COMPETENCIES)
    ):
        raise ValueError("universal compositional manifest contract is incompatible")
    metadata = manifest.get("metadata")
    if (
        not isinstance(metadata, dict)
        or metadata.get("provider_calls") is not False
        or metadata.get("object_family_taxonomy") is not False
        or metadata.get("visibility") != "repository_readable"
        or "not secret" not in str(metadata.get("withholding_semantics", ""))
    ):
        raise ValueError("universal compositional metadata is not provider-free and explicit")
    records = manifest.get("cases")
    if not isinstance(records, list) or not records:
        raise ValueError("universal compositional manifest has no cases")
    cases = tuple(_validate_case_record(record) for record in records)
    if len({case.case_id for case in cases}) != len(cases):
        raise ValueError("universal compositional case identifiers are not unique")
    if not REQUIRED_METAMORPHIC_RELATIONS <= {
        case.metamorphic_relation for case in cases
    }:
        raise ValueError("universal compositional metamorphic coverage is incomplete")
    if {case.case_id for case in cases} != set(ORACLE_SHA256):
        raise ValueError("universal compositional cases are not fully oracle-mapped")
    if any(not case.competency_targets for case in cases):
        raise ValueError("universal compositional case has no competency mapping")
    return cases


def load_manifest() -> dict[str, object]:
    """Load and verify the public, candidate-visible benchmark manifest."""

    raw = MANIFEST_PATH.read_bytes()
    if _sha256_bytes(raw) != MANIFEST_SHA256:
        raise ValueError("universal compositional manifest hash does not match the pin")
    manifest = _read_json_object(MANIFEST_PATH)
    if raw != _canonical_bytes(manifest):
        raise ValueError("universal compositional manifest is not canonical JSON")
    validate_manifest(manifest)
    return manifest


def load_development_cases() -> tuple[DevelopmentCase, ...]:
    """Return candidate-visible cases without opening the oracle directory."""

    return validate_manifest(load_manifest())


def finalize_candidate_result(result: Mapping[str, object]) -> FinalizedCandidateResult:
    """Detach, validate, and hash a generic result before any oracle access."""

    try:
        raw = _canonical_bytes(dict(result))
        value = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("candidate result is not finite canonical JSON") from exc
    if not isinstance(value, dict):
        raise ValueError("candidate result must be an object")
    expected_top_level = {
        "case_id",
        "claims",
        "evidence",
        "schema_version",
        "unsupported_competencies",
    }
    if set(value) != expected_top_level:
        raise ValueError("candidate result has an invalid shape")
    case_id = value.get("case_id")
    claims = value.get("claims")
    evidence = value.get("evidence")
    unsupported = value.get("unsupported_competencies")
    if (
        value.get("schema_version") != RESULT_SCHEMA
        or not isinstance(case_id, str)
        or case_id not in {case.case_id for case in load_development_cases()}
        or not isinstance(claims, dict)
        or len(claims) > 256
        or not isinstance(evidence, list)
        or len(evidence) > 256
        or not isinstance(unsupported, list)
        or unsupported != sorted(set(unsupported))
        or any(
            not isinstance(competency, str) or competency not in COMPETENCIES
            for competency in unsupported
        )
    ):
        raise ValueError("candidate result fields are invalid")
    return FinalizedCandidateResult(
        case_id=case_id,
        result_sha256=_sha256_bytes(raw),
        _canonical_json=raw,
    )


def _load_oracle(finalized: FinalizedCandidateResult) -> dict[str, object]:
    """Open exactly one answer key after a real finalized-result type check."""

    if not isinstance(finalized, FinalizedCandidateResult):
        raise TypeError("oracle access requires a finalized candidate result")
    expected_sha256 = ORACLE_SHA256.get(finalized.case_id)
    if expected_sha256 is None:
        raise ValueError("finalized candidate result has no oracle mapping")
    path = FIXTURE_ROOT / "oracles" / f"{finalized.case_id}.json"
    raw = path.read_bytes()
    if _sha256_bytes(raw) != expected_sha256:
        raise ValueError("universal compositional oracle hash does not match the pin")
    oracle = _read_json_object(path)
    if raw != _canonical_bytes(oracle):
        raise ValueError("universal compositional oracle is not canonical JSON")
    if (
        set(oracle) != {"case_id", "competencies", "schema_version"}
        or oracle.get("schema_version") != ORACLE_SCHEMA
        or oracle.get("case_id") != finalized.case_id
        or not isinstance(oracle.get("competencies"), dict)
    ):
        raise ValueError("universal compositional oracle has an invalid shape")
    return oracle


def _lookup(value: Mapping[str, object], path: Sequence[str]) -> tuple[bool, object]:
    current: object = value
    for key in path:
        if not isinstance(current, dict) or key not in current:
            return False, None
        current = current[key]
    return True, current


def _compare(actual: object, operator: str, expected: object) -> bool:
    if operator == "equals":
        return actual == expected
    if operator == "not_equals":
        return actual != expected
    if operator == "contains":
        return isinstance(actual, list) and expected in actual
    if operator == "absent":
        return actual is None
    if operator == "approx":
        return (
            isinstance(actual, (int, float))
            and not isinstance(actual, bool)
            and isinstance(expected, (int, float))
            and not isinstance(expected, bool)
            and math.isfinite(float(actual))
            and math.isclose(float(actual), float(expected), rel_tol=1e-9, abs_tol=1e-12)
        )
    raise ValueError(f"unsupported oracle operator {operator!r}")


def _evidence_groups(
    evidence: object,
    *,
    check_id: str,
    required: bool,
) -> tuple[bool, tuple[str, ...], str]:
    """Validate evidence shape and retain only caller-reported group labels."""

    if not isinstance(evidence, list):
        return False, (), "candidate evidence is not a list"
    matching = [item for item in evidence if isinstance(item, dict) and item.get("check_id") == check_id]
    if not matching:
        if required:
            return False, (), "passing claim lacks check-bound evidence"
        return True, (), "evidence not required"
    groups: set[str] = set()
    for item in matching:
        if set(item) != {
            "artifact_sha256",
            "check_id",
            "evidence_id",
            "independence_group",
            "source_id",
        }:
            return False, (), "check-bound evidence has an invalid shape"
        artifact_sha256 = item.get("artifact_sha256")
        evidence_id = item.get("evidence_id")
        source_id = item.get("source_id")
        group = item.get("independence_group")
        if (
            not isinstance(artifact_sha256, str)
            or not SHA256.fullmatch(artifact_sha256)
            or not isinstance(evidence_id, str)
            or not IDENTIFIER.fullmatch(evidence_id)
            or not isinstance(source_id, str)
            or not IDENTIFIER.fullmatch(source_id)
            or not isinstance(group, str)
            or not IDENTIFIER.fullmatch(group)
        ):
            return False, (), "check-bound evidence identity is invalid"
        groups.add(group)
    return (
        True,
        tuple(sorted(groups)),
        "claim matches the oracle; reported evidence-group labels are unauthenticated",
    )


def _validate_check(check: object, competency: str) -> dict[str, object]:
    if not isinstance(check, dict):
        raise ValueError("oracle check must be an object")
    if set(check) != {
        "allow_unsupported",
        "check_id",
        "evidence_required",
        "expected",
        "operator",
        "path",
    }:
        raise ValueError("oracle check has an invalid shape")
    check_id = check.get("check_id")
    path = check.get("path")
    if (
        not isinstance(check_id, str)
        or not IDENTIFIER.fullmatch(check_id)
        or not isinstance(path, list)
        or not path
        or len(path) > 8
        or any(not isinstance(key, str) or not key or len(key) > 64 for key in path)
        or check.get("operator") not in {"equals", "not_equals", "contains", "absent", "approx"}
        or not isinstance(check.get("allow_unsupported"), bool)
        or not isinstance(check.get("evidence_required"), bool)
        or competency not in COMPETENCIES
    ):
        raise ValueError("oracle check fields are invalid")
    return check


def _score_check(
    finalized: FinalizedCandidateResult,
    competency: str,
    check: Mapping[str, object],
) -> CheckScore:
    payload = finalized.payload()
    check_id = str(check["check_id"])
    unsupported = payload["unsupported_competencies"]
    if competency in unsupported:
        if check["allow_unsupported"] is True:
            return CheckScore(
                case_id=finalized.case_id,
                competency=competency,
                check_id=check_id,
                status=ScoreStatus.UNSUPPORTED,
                reason="candidate explicitly reported the competency unsupported",
            )
        return CheckScore(
            case_id=finalized.case_id,
            competency=competency,
            check_id=check_id,
            status=ScoreStatus.FAIL,
            reason="oracle requires evaluation; unsupported is not admissible",
        )
    present, actual = _lookup(payload["claims"], check["path"])
    if not present:
        return CheckScore(
            case_id=finalized.case_id,
            competency=competency,
            check_id=check_id,
            status=ScoreStatus.NOT_EVALUATED,
            reason="candidate did not report the required claim",
        )
    if not _compare(actual, str(check["operator"]), check["expected"]):
        return CheckScore(
            case_id=finalized.case_id,
            competency=competency,
            check_id=check_id,
            status=ScoreStatus.FAIL,
            reason="candidate claim does not match the oracle relation",
        )
    valid, groups, reason = _evidence_groups(
        payload["evidence"],
        check_id=check_id,
        required=check["evidence_required"] is True,
    )
    return CheckScore(
        case_id=finalized.case_id,
        competency=competency,
        check_id=check_id,
        status=ScoreStatus.PASS if valid else ScoreStatus.FAIL,
        reason=reason,
        reported_evidence_groups=groups,
    )


def _level(numerator: int, denominator: int) -> int:
    """Cap provider-free, repository-readable demonstrations at level two.

    Candidate-supplied evidence-group labels are unauthenticated metadata. They
    cannot establish the independent external authority required for levels
    three and four.
    """

    if numerator == 0 or denominator == 0:
        return 0
    fraction = numerator / denominator
    if fraction < 0.5:
        return 1
    return 2


def _competency_status(checks: Sequence[CheckScore]) -> ScoreStatus:
    if any(check.status == ScoreStatus.FAIL for check in checks):
        return ScoreStatus.FAIL
    if checks and all(check.status == ScoreStatus.PASS for check in checks):
        return ScoreStatus.PASS
    if checks and all(check.status == ScoreStatus.UNSUPPORTED for check in checks):
        return ScoreStatus.UNSUPPORTED
    return ScoreStatus.NOT_EVALUATED


def score_finalized_results(
    finalized_results: Iterable[FinalizedCandidateResult],
) -> CompositionalScorecard:
    """Score finalized results into explicit per-competency fractions and states."""

    results = tuple(finalized_results)
    if not results:
        raise ValueError("at least one finalized candidate result is required")
    if any(not isinstance(result, FinalizedCandidateResult) for result in results):
        raise TypeError("all results must be finalized before scoring")
    case_ids = [result.case_id for result in results]
    if len(case_ids) != len(set(case_ids)):
        raise ValueError("a case may be scored only once per scorecard")

    by_competency: dict[str, list[CheckScore]] = {}
    for finalized in results:
        oracle = _load_oracle(finalized)
        competency_records = oracle["competencies"]
        if not isinstance(competency_records, dict):  # pragma: no cover - loader closes this
            raise AssertionError("oracle competencies are not an object")
        case = next(case for case in load_development_cases() if case.case_id == finalized.case_id)
        if set(competency_records) != set(case.competency_targets):
            raise ValueError("oracle competency mapping does not match the manifest case")
        for competency, raw_checks in competency_records.items():
            if not isinstance(raw_checks, list) or not raw_checks:
                raise ValueError("oracle competency must contain at least one check")
            for raw_check in raw_checks:
                check = _validate_check(raw_check, competency)
                by_competency.setdefault(competency, []).append(
                    _score_check(finalized, competency, check)
                )

    competency_scores: list[CompetencyScore] = []
    for competency, checks in sorted(by_competency.items()):
        reported_groups = {
            group
            for check in checks
            if check.status == ScoreStatus.PASS
            for group in check.reported_evidence_groups
        }
        numerator = sum(check.status == ScoreStatus.PASS for check in checks)
        denominator = len(checks)
        competency_scores.append(
            CompetencyScore(
                competency=competency,
                numerator=numerator,
                denominator=denominator,
                status=_competency_status(checks),
                level=_level(numerator, denominator),
                reported_evidence_groups=tuple(sorted(reported_groups)),
                checks=tuple(checks),
            )
        )
    return CompositionalScorecard(tuple(competency_scores))


def score_finalized_result(
    finalized: FinalizedCandidateResult,
) -> CompositionalScorecard:
    """Convenience wrapper for one already-finalized candidate result."""

    return score_finalized_results((finalized,))
