"""Strict structured scoring for CAD reliability archetype contracts."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping, Sequence
from functools import lru_cache
from pathlib import Path
from typing import Any


REPORT_CONTRACT_VERSION = "lattice.cad-verification/2"
_ID = re.compile(r"^[a-z][a-z0-9-]{2,63}$")
_ASSERTION_ID = re.compile(r"^[a-z][a-z0-9_]{1,63}$")
_DIRECT_ASSERTION_CHECK_KINDS = frozenset({"overall_envelope"})
_BRACKET_EXPECTED_SCOPE_BY_ASSERTION = {
    "base_geometry": "base",
    "flange_geometry": "flange",
    "base_hole_pattern": "base_holes",
    "flange_hole_pattern": "flange_holes",
}
_VERIFIED_CHECK_STATUSES = frozenset({"pass", "verified_correct"})
_VERIFIED_ASSERTION_STATUS = "verified_correct"
_ACKNOWLEDGED_GAPS_CONTRACT_VERSION = "lattice.cad-reliability-acknowledged-gaps/1"
_ACKNOWLEDGED_GAPS_PATH = Path(__file__).with_name("cad_reliability_acknowledged_gaps.v1.json")
_ASSERTION_LEDGER_ALIASES = {
    # The immutable benchmark names the design datum; the verification ledger
    # names the actual casing-containment claim so it cannot imply that an absent
    # impeller was measured.
    "impeller_envelope_diameter": "casing_accommodates_impeller_envelope",
}


def _json_expectation(value: object) -> bool:
    if value is None or isinstance(value, (str, bool)):
        return True
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return math.isfinite(float(value))
    if isinstance(value, list):
        return bool(value) and len(value) <= 32 and all(_json_expectation(item) for item in value)
    return False


def validate_check_contract(raw: object, *, brief_id: str) -> dict[str, Any]:
    required = {
        "id",
        "claim",
        "check_kind",
        "scoreability",
        "expected",
        "units",
        "tolerance",
        "required_assertion_ids",
        "unscoreable_reason",
    }
    if not isinstance(raw, dict) or set(raw) != required:
        raise ValueError(f"brief {brief_id} has an invalid structured check schema")
    check_id = raw["id"]
    check_kind = raw["check_kind"]
    claim = raw["claim"]
    if (
        not isinstance(check_id, str)
        or _ID.fullmatch(check_id) is None
        or not isinstance(check_kind, str)
        or _ID.fullmatch(check_kind.replace("_", "-")) is None
        or not isinstance(claim, str)
        or not claim.strip()
        or len(claim) > 512
    ):
        raise ValueError(f"brief {brief_id} has invalid structured check identity")
    scoreability = raw["scoreability"]
    if scoreability not in {"scoreable", "unscoreable"}:
        raise ValueError(f"brief {brief_id} has invalid scoreability")
    expected = raw["expected"]
    units = raw["units"]
    if (
        not isinstance(expected, dict)
        or not expected
        or len(expected) > 32
        or any(
            not isinstance(key, str)
            or _ASSERTION_ID.fullmatch(key) is None
            or not _json_expectation(item)
            for key, item in expected.items()
        )
        or not isinstance(units, dict)
        or set(units) != set(expected)
        or any(not isinstance(unit, str) or not unit for unit in units.values())
    ):
        raise ValueError(f"brief {brief_id} has invalid expected values or units")
    tolerance = raw["tolerance"]
    if (
        not isinstance(tolerance, dict)
        or set(tolerance) != {"kind", "source", "values"}
        or tolerance["kind"] not in {"absolute", "exact", "unscoreable"}
        or tolerance["source"] not in {"test_author", "not_applicable"}
        or not isinstance(tolerance["values"], dict)
        or any(
            not isinstance(key, str)
            or _ASSERTION_ID.fullmatch(key) is None
            or isinstance(item, bool)
            or not isinstance(item, (int, float))
            or not math.isfinite(float(item))
            or float(item) < 0.0
            for key, item in tolerance["values"].items()
        )
    ):
        raise ValueError(f"brief {brief_id} has invalid tolerance declaration")
    assertion_ids = raw["required_assertion_ids"]
    if (
        not isinstance(assertion_ids, list)
        or not assertion_ids
        or len(set(assertion_ids)) != len(assertion_ids)
        or any(
            not isinstance(assertion_id, str) or _ASSERTION_ID.fullmatch(assertion_id) is None
            for assertion_id in assertion_ids
        )
    ):
        raise ValueError(f"brief {brief_id} has invalid required assertion IDs")
    reason = raw["unscoreable_reason"]
    if scoreability == "scoreable":
        invalid_tolerance = (
            tolerance["kind"] == "unscoreable"
            or tolerance["source"] != "test_author"
            or tolerance["kind"] == "exact"
            and bool(tolerance["values"])
            or tolerance["kind"] == "absolute"
            and not tolerance["values"]
        )
        if reason is not None or invalid_tolerance:
            raise ValueError(f"brief {brief_id} scoreable check is marked unscoreable")
    elif (
        not isinstance(reason, str)
        or not reason.strip()
        or tolerance
        != {
            "kind": "unscoreable",
            "source": "not_applicable",
            "values": {},
        }
    ):
        raise ValueError(f"brief {brief_id} unscoreable check lacks a reason")
    return dict(raw)


@lru_cache(maxsize=1)
def _acknowledged_gap_contracts() -> Mapping[str, tuple[Mapping[str, Any], ...]]:
    raw = json.loads(_ACKNOWLEDGED_GAPS_PATH.read_text(encoding="utf-8"))
    if (
        not isinstance(raw, dict)
        or set(raw) != {"briefs", "contract_version"}
        or raw.get("contract_version") != _ACKNOWLEDGED_GAPS_CONTRACT_VERSION
        or not isinstance(raw.get("briefs"), dict)
    ):
        raise ValueError("acknowledged requirement-gap contract is invalid")
    result: dict[str, tuple[Mapping[str, Any], ...]] = {}
    seen_ids: set[str] = set()
    for brief_id, contracts in raw["briefs"].items():
        if (
            not isinstance(brief_id, str)
            or _ID.fullmatch(brief_id) is None
            or not isinstance(contracts, list)
            or not contracts
        ):
            raise ValueError("acknowledged requirement-gap brief entry is invalid")
        validated = tuple(
            validate_check_contract(contract, brief_id=brief_id) for contract in contracts
        )
        check_ids = {str(contract["id"]) for contract in validated}
        if len(check_ids) != len(validated) or seen_ids & check_ids:
            raise ValueError("acknowledged requirement-gap contract IDs must be unique")
        seen_ids.update(check_ids)
        result[brief_id] = validated
    return result


def _values_match(observed: object, expected: object, tolerance: float = 0.0) -> bool:
    if isinstance(expected, bool) or expected is None or isinstance(expected, str):
        return observed == expected
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        return (
            isinstance(observed, (int, float))
            and not isinstance(observed, bool)
            and math.isfinite(float(observed))
            and abs(float(observed) - float(expected)) <= tolerance
        )
    if isinstance(expected, list):
        return (
            isinstance(observed, list)
            and len(observed) == len(expected)
            and all(
                _values_match(item, target, tolerance)
                for item, target in zip(observed, expected, strict=True)
            )
        )
    return False


def _bound_expected_values(
    contract: Mapping[str, Any],
    check_expected: Mapping[str, Any],
) -> Mapping[str, Any]:
    if contract["check_kind"] != "orthogonal_bracket_metrology":
        return check_expected
    assertion_ids = contract["required_assertion_ids"]
    if not isinstance(assertion_ids, list) or len(assertion_ids) != 1:
        return {}
    scope = _BRACKET_EXPECTED_SCOPE_BY_ASSERTION.get(assertion_ids[0])
    scoped = check_expected.get(scope) if scope is not None else None
    if not isinstance(scoped, Mapping):
        return {}
    tolerance_values = contract["tolerance"]["values"]
    return {
        **scoped,
        **{key: check_expected[key] for key in tolerance_values if key in check_expected},
    }


def _score_check_contract(
    contract: Mapping[str, Any],
    measured_checks: Sequence[Mapping[str, Any]],
    required_check_ids: frozenset[str],
) -> dict[str, Any]:
    result = {
        "id": contract["id"],
        "claim": contract["claim"],
        "check_kind": contract["check_kind"],
        "required_assertion_ids": list(contract["required_assertion_ids"]),
        "status": "not_covered",
        "reason_code": "unscoreable_contract",
        "message": contract["unscoreable_reason"],
    }
    if contract["scoreability"] == "unscoreable":
        return result
    supplemental_gap = contract["check_kind"] == "acknowledged_requirement_gaps"
    if contract["check_kind"] not in required_check_ids and not supplemental_gap:
        result.update(
            reason_code="check_not_required",
            message=f"verification report did not require {contract['check_kind']!r}",
        )
        return result

    matches = [
        check for check in measured_checks if check.get("check_id") == contract["check_kind"]
    ]
    if not matches:
        result.update(
            reason_code="missing_check",
            message=f"verification report has no {contract['check_kind']!r} measured check",
        )
        return result
    if len(matches) != 1:
        result.update(
            status="failed",
            reason_code="duplicate_check",
            message=f"verification report has {len(matches)} matching measured checks",
        )
        return result
    check = matches[0]
    check_expected = check.get("expected")
    if not isinstance(check_expected, Mapping):
        result.update(
            status="failed",
            reason_code="missing_expected_binding",
            message="measured check has no request-bound expected values",
        )
        return result
    expected_bindings = {
        **contract["expected"],
        **contract["tolerance"]["values"],
    }
    bound_expected = _bound_expected_values(contract, check_expected)
    mismatches = [
        key
        for key, expected in expected_bindings.items()
        if key not in bound_expected or not _values_match(bound_expected.get(key), expected)
    ]
    if mismatches:
        result.update(
            status="failed",
            reason_code="expected_binding_mismatch",
            message="measured check does not bind expected values: "
            + ", ".join(sorted(mismatches)),
        )
        return result
    check_verified = check.get("status") in _VERIFIED_CHECK_STATUSES
    if not check_verified and contract["check_kind"] in _DIRECT_ASSERTION_CHECK_KINDS:
        result.update(
            status="failed",
            reason_code="check_not_verified",
            message=f"measured check status is {check.get('status')!r}",
        )
        return result

    actual = check.get("actual")
    if not isinstance(actual, Mapping):
        result.update(
            status="failed",
            reason_code="missing_actual",
            message="measured check has no actual values",
        )
        return result
    assertion_ids = contract["required_assertion_ids"]
    if contract["check_kind"] in _DIRECT_ASSERTION_CHECK_KINDS:
        missing = [assertion_id for assertion_id in assertion_ids if assertion_id not in actual]
        if missing:
            result.update(
                reason_code="missing_assertion",
                message="direct measured values are absent: " + ", ".join(missing),
            )
            return result
        tolerance = float(contract["tolerance"]["values"].get("tolerance_mm", 0.0))
        wrong = [
            assertion_id
            for assertion_id in assertion_ids
            if assertion_id not in contract["expected"]
            or not _values_match(
                actual[assertion_id],
                contract["expected"][assertion_id],
                tolerance,
            )
        ]
        if wrong:
            result.update(
                status="failed",
                reason_code="measured_value_mismatch",
                message="direct measured values are wrong: " + ", ".join(wrong),
            )
            return result
    else:
        assertions = actual.get("assertions")
        if not isinstance(assertions, Mapping):
            result.update(
                reason_code="missing_assertions",
                message="measured check has no typed assertions",
            )
            return result
        resolved_assertion_ids = [
            _ASSERTION_LEDGER_ALIASES.get(assertion_id, assertion_id)
            for assertion_id in assertion_ids
        ]
        missing = [
            assertion_id
            for assertion_id, resolved_id in zip(
                assertion_ids,
                resolved_assertion_ids,
                strict=True,
            )
            if resolved_id not in assertions
        ]
        if missing:
            result.update(
                reason_code="missing_assertion",
                message="typed assertions are absent: " + ", ".join(missing),
            )
            return result
        wrong = [
            assertion_id
            for assertion_id, resolved_id in zip(
                assertion_ids,
                resolved_assertion_ids,
                strict=True,
            )
            if not isinstance(assertions[resolved_id], Mapping)
            or assertions[resolved_id].get("status") != _VERIFIED_ASSERTION_STATUS
        ]
        if wrong:
            result.update(
                status="failed",
                reason_code="assertion_not_verified",
                message="typed assertions are not verified correct: " + ", ".join(wrong),
            )
            return result

    result.update(
        status="passed",
        reason_code="verified",
        message="all required assertions pass",
    )
    return result


def score_structured_checks(
    brief: Mapping[str, Any],
    verification_report: object,
) -> dict[str, Any]:
    base_contracts = brief.get("checks")
    if not isinstance(base_contracts, list) or not base_contracts:
        return {
            "passed": False,
            "status": "not_covered",
            "reason_code": "missing_structured_contracts",
            "checks": [],
            "summary": {"total": 0, "passed": 0, "failed": 0, "not_covered": 0},
        }
    brief_id = brief.get("id")
    supplemental = (
        _acknowledged_gap_contracts().get(brief_id, ()) if isinstance(brief_id, str) else ()
    )
    contracts = [*base_contracts, *supplemental]
    if not isinstance(verification_report, Mapping):
        checks = [
            {
                "id": contract["id"],
                "claim": contract["claim"],
                "check_kind": contract["check_kind"],
                "required_assertion_ids": list(contract["required_assertion_ids"]),
                "status": "not_covered",
                "reason_code": "missing_verification_report",
                "message": "turn emitted no immutable verification report",
            }
            for contract in contracts
        ]
    elif verification_report.get("contract_version") != REPORT_CONTRACT_VERSION:
        checks = [
            {
                "id": contract["id"],
                "claim": contract["claim"],
                "check_kind": contract["check_kind"],
                "required_assertion_ids": list(contract["required_assertion_ids"]),
                "status": "failed",
                "reason_code": "unsupported_report_contract",
                "message": (
                    "verification report contract is "
                    f"{verification_report.get('contract_version')!r}"
                ),
            }
            for contract in contracts
        ]
    else:
        raw_measured_checks = verification_report.get("measured_checks")
        measured_checks = (
            [check for check in raw_measured_checks if isinstance(check, Mapping)]
            if isinstance(raw_measured_checks, list)
            else []
        )
        raw_required_check_ids = verification_report.get("required_check_ids")
        required_check_ids = (
            frozenset(check_id for check_id in raw_required_check_ids if isinstance(check_id, str))
            if isinstance(raw_required_check_ids, list)
            else frozenset()
        )
        checks = [
            _score_check_contract(contract, measured_checks, required_check_ids)
            for contract in contracts
        ]
    summary = {
        "total": len(checks),
        "passed": sum(check["status"] == "passed" for check in checks),
        "failed": sum(check["status"] == "failed" for check in checks),
        "not_covered": sum(check["status"] == "not_covered" for check in checks),
    }
    passed = bool(checks) and summary["passed"] == summary["total"]
    return {
        "passed": passed,
        "status": ("pass" if passed else "not_covered" if summary["failed"] == 0 else "fail"),
        "reason_code": ("all_contracts_verified" if passed else "structured_checks_incomplete"),
        "checks": checks,
        "summary": summary,
    }
