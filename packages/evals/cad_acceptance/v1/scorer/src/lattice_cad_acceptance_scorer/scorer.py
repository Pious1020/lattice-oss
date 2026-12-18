"""Top-level request validation and deterministic score construction."""

from __future__ import annotations

import math
from typing import Any

from .artifacts import ArtifactStore
from .protocol import (
    ScorerError,
    bounded_text,
    read_control_file,
    require_exact_keys,
    require_object,
    require_sha256,
    require_string,
    strict_json_loads,
)
from .relations import evaluate_expression

REQUEST_SCHEMA = "cad-acceptance-score-request.v1"
SUBMISSION_SCHEMA = "cad-acceptance-submission.v1"
ORACLE_SCHEMA = "cad-acceptance-oracle.v1"
RESULT_SCHEMA = "cad-acceptance-score-result.v1"
MAX_CHECKS = 512


def score_request(request: Any) -> dict[str, Any]:
    request_obj = require_object(request, source="request")
    require_exact_keys(
        request_obj,
        {
            "artifact_root",
            "generation_id",
            "oracle_path",
            "oracle_sha256",
            "request_sha256",
            "run_id",
            "schema_version",
            "submission_path",
            "submission_sha256",
        },
        source="request",
    )
    if request_obj["schema_version"] != REQUEST_SCHEMA:
        raise ScorerError("unsupported_schema", "request schema_version is unsupported")
    run_id = require_string(request_obj["run_id"], field="run_id")
    generation_id = require_string(request_obj["generation_id"], field="generation_id")
    request_sha256 = require_sha256(request_obj["request_sha256"], field="request_sha256")
    submission_sha256 = require_sha256(
        request_obj["submission_sha256"], field="submission_sha256"
    )
    oracle_sha256 = require_sha256(request_obj["oracle_sha256"], field="oracle_sha256")
    submission_path = require_string(
        request_obj["submission_path"], field="submission_path", max_length=4096
    )
    oracle_path = require_string(request_obj["oracle_path"], field="oracle_path", max_length=4096)
    artifact_root = require_string(
        request_obj["artifact_root"], field="artifact_root", max_length=4096
    )
    submission_data = read_control_file(
        submission_path,
        expected_sha256=submission_sha256,
        source="submission",
    )
    oracle_data = read_control_file(
        oracle_path, expected_sha256=oracle_sha256, source="oracle"
    )
    submission = require_object(
        strict_json_loads(submission_data, source="submission"), source="submission"
    )
    oracle = require_object(strict_json_loads(oracle_data, source="oracle"), source="oracle")
    _validate_submission(
        submission,
        run_id=run_id,
        generation_id=generation_id,
        request_sha256=request_sha256,
    )
    checks, oracle_id = _validate_oracle(oracle)
    results: list[dict[str, Any]] = []
    with ArtifactStore(
        artifact_root,
        submission["artifacts"],
        run_id=run_id,
        generation_id=generation_id,
        request_sha256=request_sha256,
    ) as artifacts:
        # Hash and identity verification is unconditional, even for unreferenced evidence.
        artifacts.verify_all()
        for check in checks:
            results.append(_score_check(check, artifacts))
    hard_results = [item for item in results if item["hard"]]
    passed = all(item["outcome"] == "pass" for item in hard_results)
    return {
        "schema_version": RESULT_SCHEMA,
        "status": "scored",
        "outcome": "pass" if passed else "fail",
        "run_id": run_id,
        "generation_id": generation_id,
        "request_sha256": request_sha256,
        "submission_sha256": submission_sha256,
        "oracle_sha256": oracle_sha256,
        "oracle_id": oracle_id,
        "checks": results,
        "summary": {
            "hard_passed": sum(item["outcome"] == "pass" for item in hard_results),
            "hard_total": len(hard_results),
            "soft_passed": sum(
                item["outcome"] == "pass" for item in results if not item["hard"]
            ),
            "soft_total": sum(not item["hard"] for item in results),
        },
    }


def error_result(error: ScorerError) -> dict[str, Any]:
    return {
        "schema_version": RESULT_SCHEMA,
        "status": "error",
        "outcome": "error",
        "error": {"code": error.code, "message": bounded_text(error.public_message)},
    }


def internal_error_result() -> dict[str, Any]:
    return {
        "schema_version": RESULT_SCHEMA,
        "status": "error",
        "outcome": "error",
        "error": {
            "code": "internal_scorer_error",
            "message": "independent scorer failed without exposing implementation details",
        },
    }


def _validate_submission(
    value: dict[str, Any], *, run_id: str, generation_id: str, request_sha256: str
) -> None:
    # Claims are carried for audit only and are deliberately never read by scoring logic.
    require_exact_keys(
        value,
        {"artifacts", "claims", "generation_id", "request_sha256", "run_id", "schema_version"},
        source="submission",
    )
    if value["schema_version"] != SUBMISSION_SCHEMA:
        raise ScorerError("unsupported_schema", "submission schema_version is unsupported")
    submission_run_id = require_string(value["run_id"], field="submission.run_id")
    submission_generation_id = require_string(
        value["generation_id"], field="submission.generation_id"
    )
    submission_request_sha256 = require_sha256(
        value["request_sha256"], field="submission.request_sha256"
    )
    if (
        submission_run_id != run_id
        or submission_generation_id != generation_id
        or submission_request_sha256 != request_sha256
    ):
        raise ScorerError("stale_submission_binding", "submission identity does not match request")
    if not isinstance(value["claims"], dict):
        raise ScorerError("invalid_schema", "submission claims must be an object")


def _validate_oracle(value: dict[str, Any]) -> tuple[list[dict[str, Any]], str]:
    require_exact_keys(value, {"checks", "oracle_id", "schema_version"}, source="oracle")
    if value["schema_version"] != ORACLE_SCHEMA:
        raise ScorerError("unsupported_schema", "oracle schema_version is unsupported")
    oracle_id = require_string(value["oracle_id"], field="oracle_id")
    checks = value["checks"]
    if not isinstance(checks, list) or not checks or len(checks) > MAX_CHECKS:
        raise ScorerError("invalid_oracle", "oracle checks must be a non-empty bounded array")
    seen: set[str] = set()
    required = {"check_id", "expect", "expression", "failure_code", "hard"}
    for index, check_value in enumerate(checks):
        check = require_object(check_value, source=f"checks[{index}]")
        require_exact_keys(check, required, source=f"checks[{index}]")
        check_id = require_string(check["check_id"], field=f"checks[{index}].check_id")
        if check_id in seen:
            raise ScorerError("invalid_oracle", f"duplicate check ID {check_id!r}")
        seen.add(check_id)
        require_string(check["failure_code"], field=f"checks[{index}].failure_code")
        if not isinstance(check["hard"], bool):
            raise ScorerError("invalid_oracle", f"checks[{index}].hard must be boolean")
    return checks, oracle_id


def _score_check(check: dict[str, Any], artifacts: ArtifactStore) -> dict[str, Any]:
    check_id = check["check_id"]
    try:
        observed = evaluate_expression(check["expression"], artifacts)
        passed, expectation = _matches_expectation(observed, check["expect"])
        return {
            "check_id": check_id,
            "failure_code": None if passed else check["failure_code"],
            "hard": check["hard"],
            "outcome": "pass" if passed else "fail",
            "observed": _bounded_observed(observed),
            "expectation": expectation,
            "diagnostic": None if passed else "independent evidence did not satisfy oracle",
        }
    except ScorerError as exc:
        return {
            "check_id": check_id,
            "failure_code": check["failure_code"],
            "hard": check["hard"],
            "outcome": "error",
            "observed": None,
            "expectation": _bounded_observed(check["expect"]),
            "diagnostic": f"{exc.code}: {bounded_text(exc.public_message)}",
        }


def _matches_expectation(observed: Any, value: Any) -> tuple[bool, dict[str, Any]]:
    if not isinstance(value, dict) or "operator" not in value:
        raise ScorerError("invalid_oracle", "expectation must have an operator")
    operator = value["operator"]
    if operator == "true" and set(value) == {"operator"}:
        return observed is True, {"operator": "true"}
    if operator == "false" and set(value) == {"operator"}:
        return observed is False, {"operator": "false"}
    if operator == "equals" and set(value) == {"operator", "value"}:
        return observed == value["value"], _bounded_observed(value)
    if operator == "contains" and set(value) == {"operator", "value"}:
        if not isinstance(observed, (list, tuple, dict, str)):
            raise ScorerError("oracle_type", "contains expectation requires a collection")
        return value["value"] in observed, _bounded_observed(value)
    if operator == "approx" and set(value) == {
        "abs_tolerance",
        "operator",
        "rel_tolerance",
        "value",
    }:
        actual = _finite_number(observed, "observed")
        target = _finite_number(value["value"], "expectation value")
        absolute = _finite_number(value["abs_tolerance"], "absolute tolerance")
        relative = _finite_number(value["rel_tolerance"], "relative tolerance")
        if absolute < 0 or relative < 0 or absolute > 1.0e12 or relative > 1:
            raise ScorerError("invalid_oracle", "approximation tolerance is outside bounds")
        return math.isclose(actual, target, abs_tol=absolute, rel_tol=relative), {
            "operator": "approx",
            "value": target,
            "abs_tolerance": absolute,
            "rel_tolerance": relative,
        }
    if operator == "range" and set(value) == {"maximum", "minimum", "operator"}:
        actual = _finite_number(observed, "observed")
        minimum = _finite_number(value["minimum"], "minimum")
        maximum = _finite_number(value["maximum"], "maximum")
        if minimum > maximum:
            raise ScorerError("invalid_oracle", "range minimum exceeds maximum")
        return minimum <= actual <= maximum, {
            "operator": "range",
            "minimum": minimum,
            "maximum": maximum,
        }
    raise ScorerError("invalid_oracle", f"unsupported or malformed expectation {operator!r}")


def _finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScorerError("oracle_type", f"{field} must be numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ScorerError("oracle_math", f"{field} must be finite")
    return result


def _bounded_observed(value: Any, *, depth: int = 0) -> Any:
    if depth > 8:
        return "<nested value omitted>"
    if isinstance(value, str):
        return bounded_text(value, 160)
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    if isinstance(value, (list, tuple)):
        return [_bounded_observed(item, depth=depth + 1) for item in value[:32]]
    if isinstance(value, dict):
        return {
            bounded_text(key, 80): _bounded_observed(item, depth=depth + 1)
            for key, item in list(sorted(value.items()))[:32]
        }
    return bounded_text(type(value).__name__)
