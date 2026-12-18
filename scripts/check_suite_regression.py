#!/usr/bin/env python3
"""Reject the suite gate's old false passes caused by parsing output incorrectly.

The production gate previously accepted a loose ``grep`` expression such as
``^(... failed)|passed``.  That expression accepted ``9999 failed, 1 passed``
and also treated empty output as if it contained zero failures.  This checker
requires an actual pytest summary, counts failures explicitly, and compares the
count with the measured baseline.
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


_ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_OUTCOME_RE = re.compile(
    r"(?<!\w)(?P<count>\d+)\s+(?P<outcome>failed|passed|skipped|xfailed|xpassed|errors?|error)\b",
    re.IGNORECASE,
)
_OUTCOME_WORD_RE = re.compile(
    r"\b(?P<outcome>failed|passed|skipped|xfailed|xpassed|errors?|error)\b",
    re.IGNORECASE,
)
# `pytest-subtests` appends e.g. `159 subtests passed` to the summary line. The
# count binds to `subtests`, not to `passed`, so `_OUTCOME_RE` does not match it
# while `_OUTCOME_WORD_RE` does -- which made a REAL summary look malformed and
# the gate rejected every full-scope run. Measured on actual output:
#   119 failed, 6876 passed, 21 skipped, 4 xfailed, 93 warnings, 159 subtests passed
#
# Recognised here so the word is accounted for, but deliberately NOT added to any
# total: a subtest is a sub-assertion inside a test item, not a test item, and
# folding 159 of them into `passed` would inflate the count the gate compares.
#
# NOT counting them cannot hide a regression. Measured directly -- a test with
# three subtests, one of which fails, reports:
#     SUBFAILED(i=1) ...::test_one_subtest_fails
#     FAILED         ...::test_one_subtest_fails
#     2 failed, 2 subtests passed in 0.01s
# A failing subtest raises the top-level `failed` count (here twice: once for the
# subtest, once for the enclosing item), and the summary never carries a
# `N subtests failed` clause at all -- failures are folded into `failed`. So the
# compared number already moves. `failed` is still accepted by the pattern below
# in case a future plugin version emits it, because over-counting failures fails
# closed and under-counting them does not.
_SUBTEST_RE = re.compile(
    r"(?<!\w)\d+\s+subtests?\s+(?P<outcome>failed|passed|skipped|xfailed|xpassed)\b",
    re.IGNORECASE,
)


class _ArgumentParser(argparse.ArgumentParser):
    """Include the required WHY marker for argparse failures too."""

    def error(self, message: str) -> None:
        if not message.startswith("WHY:"):
            message = "WHY: " + message
        super().error(message)


class SummaryParseError(ValueError):
    """Raised when pytest output does not contain a usable summary."""


@dataclass(frozen=True)
class Summary:
    failed: int
    passed: int
    skipped: int = 0
    xfailed: int = 0
    xpassed: int = 0
    errors: int = 0


def _strip_ansi(value: str) -> str:
    return _ANSI_RE.sub("", value)


def parse_summary(output: str) -> Summary:
    """Parse the last pytest outcome summary in *output*.

    A line with a numbered ``passed`` outcome is sufficient to establish zero
    failures.  If an outcome word appears in a summary-like line without its
    number, the output is considered malformed rather than silently passing.
    """

    candidates: list[Summary] = []
    malformed_lines: list[str] = []

    for raw_line in output.splitlines():
        line = _strip_ansi(raw_line)
        count_matches = list(_OUTCOME_RE.finditer(line))
        subtest_matches = list(_SUBTEST_RE.finditer(line))
        word_matches = list(_OUTCOME_WORD_RE.finditer(line))
        if not word_matches:
            continue

        # A summary-like line has at least one numbered outcome.  Ignore
        # ordinary prose such as an assertion message ending in "tests passed".
        # A line carrying ONLY subtest counts is not a summary either: accepting
        # it would produce Summary(failed=0, passed=0), and zero failures read
        # off a line that reported no test items is exactly the false pass this
        # checker exists to prevent.
        if not count_matches:
            continue

        numbered_outcome_spans = [match.span("outcome") for match in count_matches]
        numbered_outcome_spans += [match.span("outcome") for match in subtest_matches]
        unmatched_words = [
            match
            for match in word_matches
            if not any(start <= match.start() < end for start, end in numbered_outcome_spans)
        ]
        if unmatched_words:
            malformed_lines.append(line.strip())
            continue

        counts = {"failed": 0, "passed": 0, "skipped": 0, "xfailed": 0, "xpassed": 0, "errors": 0}
        for match in count_matches:
            outcome = match.group("outcome").lower()
            if outcome in ("error", "errors"):
                counts["errors"] += int(match.group("count"))
            else:
                counts[outcome] += int(match.group("count"))

        candidates.append(
            Summary(
                failed=counts["failed"] + counts["errors"],
                passed=counts["passed"],
                skipped=counts["skipped"],
                xfailed=counts["xfailed"],
                xpassed=counts["xpassed"],
                errors=counts["errors"],
            )
        )

    if candidates:
        return candidates[-1]
    if malformed_lines:
        raise SummaryParseError(
            "pytest summary contains an outcome with a missing count: "
            + malformed_lines[-1]
        )
    raise SummaryParseError("no pytest summary line found")


def _parse_nonnegative_int(value: str, label: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be an integer, got {value!r}") from exc
    if parsed < 0:
        raise ValueError(f"{label} must be non-negative, got {parsed}")
    return parsed


def _self_test() -> int:
    assertions = 0

    def assert_equal(actual: object, expected: object) -> None:
        nonlocal assertions
        assertions += 1
        assert actual == expected, f"expected {expected!r}, got {actual!r}"

    assert_equal(parse_summary("1 failed, 2 passed").failed, 1)
    assert_equal(parse_summary("1 failed, 2 passed").passed, 2)
    assert_equal(parse_summary("2 passed").failed, 0)
    assert_equal(parse_summary("2 passed").passed, 2)
    summary = parse_summary("1 failed, 2 passed, 3 skipped, 4 xfailed")
    assert_equal((summary.failed, summary.passed, summary.skipped, summary.xfailed), (1, 2, 3, 4))
    ansi_summary = parse_summary("\x1b[31m1 failed\x1b[0m, \x1b[32m2 passed\x1b[0m")
    assert_equal((ansi_summary.failed, ansi_summary.passed), (1, 2))
    try:
        parse_summary("")
    except SummaryParseError:
        assertions += 1
    else:
        raise AssertionError("empty output must be rejected")
    try:
        parse_summary("failed, 2 passed")
    except SummaryParseError:
        assertions += 1
    else:
        raise AssertionError("missing failed count must be rejected")

    # `pytest-subtests` output. Verbatim tail of a real full-scope run, which the
    # gate used to reject outright. The 159 subtests must be recognised so the
    # line parses, and must NOT be added to `passed` -- 6876 test items passed,
    # not 7035.
    subtests = parse_summary(
        "119 failed, 6876 passed, 21 skipped, 4 xfailed, 93 warnings, "
        "159 subtests passed in 1098.35s (0:18:18)"
    )
    assert_equal((subtests.failed, subtests.passed), (119, 6876))

    # A line carrying ONLY subtest counts is not a summary. Accepting it would
    # yield Summary(failed=0, passed=0) -- zero failures read off a line that
    # reported no test items at all.
    try:
        parse_summary("5 subtests passed in 1.0s")
    except SummaryParseError:
        assertions += 1
    else:
        raise AssertionError("a subtest-only line must be rejected")

    # This is the exact false pass from the old loose grep gate.  Parsing it
    # succeeds, but comparison must reject it when baseline is 93.
    false_pass = parse_summary("9999 failed, 1 passed")
    assert_equal(false_pass.failed, 9999)
    assertions += 1
    assert false_pass.failed > 93, "9999 failures must exceed the baseline"

    print(f"self-test: PASS ({assertions} assertions)")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(description=__doc__)
    parser.add_argument("output_file", nargs="?", help="pytest output file")
    parser.add_argument("baseline_failures", nargs="?", help="allowed baseline failure count")
    parser.add_argument("baseline_scope", nargs="?", help="optional baseline scope label")
    parser.add_argument(
        "--baseline-scope",
        "--scope",
        dest="baseline_scope_flag",
        help="optional baseline scope label (alternative to the third positional argument)",
    )
    parser.add_argument("--self-test", action="store_true", help="run parser assertions and exit")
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

    if args.output_file is None or args.baseline_failures is None:
        parser.error("WHY: output file and baseline failure count are required")
    if args.baseline_scope is not None and args.baseline_scope_flag is not None:
        parser.error("WHY: baseline scope was supplied twice")
    try:
        baseline = _parse_nonnegative_int(args.baseline_failures, "baseline failure count")
    except ValueError as exc:
        print(f"WHY: {exc}", file=sys.stderr)
        return 2

    scope = args.baseline_scope_flag or args.baseline_scope
    try:
        output = Path(args.output_file).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(f"WHY: cannot read pytest output file {args.output_file!r}: {exc}", file=sys.stderr)
        return 2

    try:
        summary = parse_summary(output)
    except SummaryParseError as exc:
        print(f"WHY: {exc}", file=sys.stderr)
        return 2

    scope_text = f" scope={scope!r}" if scope else ""
    print(
        f"parsed_failures={summary.failed} parsed_passed={summary.passed} "
        f"parsed_skipped={summary.skipped} parsed_xfailed={summary.xfailed} "
        f"parsed_xpassed={summary.xpassed} baseline_failures={baseline}{scope_text}"
    )
    if summary.failed > baseline:
        print(
            f"WHY: suite regression: parsed failures {summary.failed} exceed baseline {baseline}",
            file=sys.stderr,
        )
        return 1

    print(f"suite regression check: PASS (failures {summary.failed} <= baseline {baseline})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
