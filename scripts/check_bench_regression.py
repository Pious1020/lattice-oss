#!/usr/bin/env python3
"""Reject bench gates that ignore collapsed published or geometry rates.

The old bench gate only checked that the benchmark process exited zero.  A run
could therefore publish zero parts (making ``published_rate`` null), omit requests,
leave a stale report, or suffer a rate collapse while still passing the gate. This
checker validates report freshness, request coverage, assembly verdicts, and both
measured rates against explicit baselines.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any, Optional

_SCHEMA = "lattice.assembly-bench/1"
_RUN_MARKER_SCHEMA = "lattice.assembly-bench-run/1"


def _run_marker_path(report_path: Path) -> Path:
    return report_path.with_suffix(".run.json")


class _ArgumentParser(argparse.ArgumentParser):
    """Include the required WHY marker for argparse failures too."""

    def error(self, message: str) -> None:
        if not message.startswith("WHY:"):
            message = "WHY: " + message
        super().error(message)


class BenchReportError(ValueError):
    """Raised when a report or baseline cannot supply a valid rate."""


def _read_json(path_text: str, label: str) -> dict[str, Any]:
    try:
        payload = json.loads(Path(path_text).read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BenchReportError(f"cannot read {label} JSON {path_text!r}: {exc}") from exc
    if not isinstance(payload, dict):
        raise BenchReportError(f"{label} JSON must contain an object")
    return payload


def _read_report(path_text: str) -> dict[str, Any]:
    report_path = Path(path_text)
    report = _read_json(path_text, "bench report")
    if report.get("schema_version") != _SCHEMA:
        raise BenchReportError(
            f"bench report schema_version must be {_SCHEMA!r}, got {report.get('schema_version')!r}"
        )
    run_id = report.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        raise BenchReportError("bench report run_id is missing or invalid")
    marker_path = _run_marker_path(report_path)
    try:
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BenchReportError(
            f"cannot prove bench report freshness; run marker {marker_path!s} is unreadable: {exc}"
        ) from exc
    if not isinstance(marker, dict):
        raise BenchReportError(f"bench run marker {marker_path!s} must contain an object")
    if marker.get("schema_version") != _RUN_MARKER_SCHEMA:
        raise BenchReportError(
            f"bench run marker schema_version must be {_RUN_MARKER_SCHEMA!r}, "
            f"got {marker.get('schema_version')!r}"
        )
    if marker.get("status") != "completed":
        raise BenchReportError(
            f"cannot prove bench report freshness; run marker status is {marker.get('status')!r}"
        )
    if marker.get("run_id") != run_id:
        raise BenchReportError("bench report run_id does not match the latest run marker")
    try:
        report_sha256 = hashlib.sha256(report_path.read_bytes()).hexdigest()
    except OSError as exc:
        raise BenchReportError(
            f"cannot prove bench report freshness; cannot hash {report_path!s}: {exc}"
        ) from exc
    if marker.get("report_sha256") != report_sha256:
        raise BenchReportError("bench report hash does not match the latest run marker")
    return report


def _assembly_verdict_reasons(report: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    results = report.get("results")
    if not isinstance(results, list):
        raise BenchReportError("bench report results must be a list")
    for item in results:
        if not isinstance(item, dict) or item.get("status") != "measured":
            continue
        verdict = item.get("assembly_verification")
        if verdict == "verified_correct":
            continue
        parts = item.get("part_nodes")
        if verdict == "not_attempted" and isinstance(parts, int) and parts >= 2:
            reasons.append(
                f"assembly {item.get('name', '<unnamed>')} verdict not_attempted "
                f"with {parts} parts"
            )
        else:
            reasons.append(
                f"assembly {item.get('name', '<unnamed>')} verdict {verdict!r} "
                "is not verified_correct"
            )
    return reasons



def _coverage_reasons(report: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    not_attempted = report.get("requests_not_attempted")
    if not isinstance(not_attempted, int) or isinstance(not_attempted, bool):
        raise BenchReportError("bench report requests_not_attempted must be an integer")
    if not_attempted != 0:
        reasons.append(f"requests_not_attempted {not_attempted} != 0")
    expected = report.get("requests_expected")
    results = report.get("results")
    if not isinstance(expected, list) or any(not isinstance(name, str) for name in expected):
        raise BenchReportError("bench report requests_expected must be a list of names")
    if not isinstance(results, list):
        raise BenchReportError("bench report results must be a list")
    actual = [item.get("name") for item in results if isinstance(item, dict)]
    if set(actual) != set(expected) or len(actual) != len(expected):
        reasons.append(
            f"bench request coverage mismatch: expected {expected!r}, got {actual!r}"
        )
    return reasons


def _rate(payload: dict[str, Any], key: str, label: str) -> float:
    if key not in payload or payload[key] is None:
        raise BenchReportError(f"{label} is missing or null: {key}")
    value = payload[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise BenchReportError(f"{label} {key} must be a finite number, got {value!r}")
    result = float(value)
    if not math.isfinite(result):
        raise BenchReportError(f"{label} {key} must be finite, got {value!r}")
    return result


def _explicit_rate(value: Optional[str], key: str) -> float:
    if value is None:
        raise BenchReportError(f"explicit baseline is missing: --baseline-{key}")
    try:
        result = float(value)
    except ValueError as exc:
        raise BenchReportError(f"baseline {key} must be a number, got {value!r}") from exc
    if not math.isfinite(result):
        raise BenchReportError(f"baseline {key} must be finite, got {value!r}")
    return result


def _regression_reasons(
    published: float, geometry: float, baseline_published: float, baseline_geometry: float
) -> list[str]:
    reasons: list[str] = []
    if published < baseline_published:
        reasons.append(
            f"published_rate {published:g} < baseline_published {baseline_published:g}"
        )
    if geometry < baseline_geometry:
        reasons.append(f"geometry_rate {geometry:g} < baseline_geometry {baseline_geometry:g}")
    return reasons


def _compare(
    published: float,
    geometry: float,
    baseline_published: float,
    baseline_geometry: float,
    gate_reasons: list[str] | None = None,
) -> int:
    print(
        f"published_rate={published:g} baseline_published={baseline_published:g} "
        f"geometry_rate={geometry:g} baseline_geometry={baseline_geometry:g}"
    )
    regressions = _regression_reasons(published, geometry, baseline_published, baseline_geometry)
    regressions.extend(gate_reasons or ())
    if regressions:
        print("WHY: bench regression: " + "; ".join(regressions), file=sys.stderr)
        return 1
    print("bench regression check: PASS (both rates meet baseline)")
    return 0


def _self_test() -> int:
    assertions = 0

    def assert_equal(actual: object, expected: object) -> None:
        nonlocal assertions
        assertions += 1
        assert actual == expected, f"expected {expected!r}, got {actual!r}"

    valid = {
        "schema_version": _SCHEMA,
        "published_rate": 0.8,
        "geometry_rate": 0.9,
    }
    assert_equal(_rate(valid, "published_rate", "bench report"), 0.8)
    assert_equal(_rate(valid, "geometry_rate", "bench report"), 0.9)
    assert_equal(_regression_reasons(0.8, 0.9, 0.7, 0.9), [])
    assert_equal(
        _regression_reasons(0.69, 0.9, 0.7, 0.9),
        ["published_rate 0.69 < baseline_published 0.7"],
    )
    assert_equal(
        _regression_reasons(0.8, 0.89, 0.7, 0.9),
        ["geometry_rate 0.89 < baseline_geometry 0.9"],
    )
    assert_equal(
        _regression_reasons(0.69, 0.89, 0.7, 0.9),
        [
            "published_rate 0.69 < baseline_published 0.7",
            "geometry_rate 0.89 < baseline_geometry 0.9",
        ],
    )
    for key in ("published_rate", "geometry_rate"):
        missing = dict(valid)
        missing.pop(key)
        try:
            _rate(missing, key, "bench report")
        except BenchReportError:
            assertions += 1
        else:
            raise AssertionError(f"missing {key} must be rejected")
        null = dict(valid)
        null[key] = None
        try:
            _rate(null, key, "bench report")
        except BenchReportError:
            assertions += 1
        else:
            raise AssertionError(f"null {key} must be rejected")

    # Zero attempted parts produces null published_rate; it must not pass.
    zero_parts = dict(valid)
    zero_parts["published_rate"] = None
    try:
        _rate(zero_parts, "published_rate", "bench report")
    except BenchReportError:
        assertions += 1
    else:
        raise AssertionError("null published_rate from zero parts must be rejected")

    print(f"self-test: PASS ({assertions} assertions)")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument("report", nargs="?", help="assembly-bench report JSON")
    parser.add_argument("baseline_json", nargs="?", help="baseline report JSON")
    parser.add_argument(
        "--baseline-json",
        "--baseline",
        dest="baseline_json_flag",
        help="baseline report JSON (alternative to the second positional argument)",
    )
    parser.add_argument("--baseline-published", help="explicit published-rate baseline")
    parser.add_argument("--baseline-geometry", help="explicit geometry-rate baseline")
    parser.add_argument("--self-test", action="store_true", help="run checker assertions and exit")
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.self_test:
        try:
            return _self_test()
        except AssertionError as exc:
            print(f"WHY: self-test failed: {exc}", file=sys.stderr)
            return 1

    if args.report is None:
        parser.error("WHY: bench report JSON is required")
    if args.baseline_json is not None and args.baseline_json_flag is not None:
        parser.error("WHY: baseline JSON was supplied twice")
    baseline_json = args.baseline_json_flag or args.baseline_json
    explicit_any = args.baseline_published is not None or args.baseline_geometry is not None
    if baseline_json is not None and explicit_any:
        parser.error("WHY: choose baseline JSON or explicit rate flags, not both")
    if baseline_json is None and not explicit_any:
        parser.error(
            "WHY: provide a baseline JSON path or both --baseline-published and --baseline-geometry"
        )
    if explicit_any and (
        args.baseline_published is None or args.baseline_geometry is None
    ):
        parser.error("WHY: both explicit baseline rates are required")

    try:
        report = _read_report(args.report)
        published = _rate(report, "published_rate", "bench report")
        geometry = _rate(report, "geometry_rate", "bench report")
        gate_reasons = _coverage_reasons(report) + _assembly_verdict_reasons(report)
        if baseline_json is not None:
            baseline = _read_json(baseline_json, "baseline")
            # Baseline reports produced by the bench carry the same schema.  A
            # small rates-only baseline remains valid for reproducible checks.
            if "schema_version" in baseline and baseline["schema_version"] != _SCHEMA:
                raise BenchReportError(
                    f"baseline schema_version must be {_SCHEMA!r}, got {baseline['schema_version']!r}"
                )
            baseline_published = _rate(baseline, "published_rate", "baseline")
            baseline_geometry = _rate(baseline, "geometry_rate", "baseline")
        else:
            baseline_published = _explicit_rate(args.baseline_published, "published")
            baseline_geometry = _explicit_rate(args.baseline_geometry, "geometry")
    except BenchReportError as exc:
        print(f"WHY: {exc}", file=sys.stderr)
        return 2

    return _compare(
        published,
        geometry,
        baseline_published,
        baseline_geometry,
        gate_reasons,
    )


if __name__ == "__main__":
    raise SystemExit(main())
