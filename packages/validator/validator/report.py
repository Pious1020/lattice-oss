"""Validation report generators (Markdown and JSON formats)."""

from __future__ import annotations

from typing import Any
from design_state import ValidationResult
from validator.suite import summarize, hard_failures as get_hard_failures


def _severity_rank(r: ValidationResult) -> int:
    """Helper to rank severity for sorting.

    Order: hard failures first, then soft warns, then passes, then skips/others.
    """
    if r.status == "fail":
        return 0
    elif r.status in {"execution_error", "unsupported", "unavailable"}:
        return 0
    elif r.status == "warn":
        return 1
    elif r.status == "pass":
        return 2
    elif r.status == "skip":
        return 3
    elif r.status in {"not_evaluated", "not_applicable"}:
        return 3
    return 4


def _stable_sort(results: list[ValidationResult]) -> list[ValidationResult]:
    """Sort results deterministically by (severity rank, check, id)."""
    return sorted(
        results,
        key=lambda r: (
            _severity_rank(r),
            r.check or "",
            r.id or "",
        ),
    )


def results_to_markdown(results: list[ValidationResult], title: str = "Validation Report") -> str:
    """Generate a Markdown representation of validation results.

    Includes a counts summary line and a table with the columns:
    check | target | status | message | suggested_fix.
    Sorted by severity rank (hard failures first, then soft warns, then passes),
    then check name, then result ID.
    """
    counts = summarize(results)
    summary_line = (
        f"Summary: {counts['fail']} fail, {counts['warn']} warn, "
        f"{counts['pass']} pass, {counts['skip']} skip"
    )
    extended = [
        f"{counts[status]} {status}"
        for status in (
            "not_evaluated",
            "not_applicable",
            "unsupported",
            "unavailable",
            "execution_error",
        )
        if counts.get(status, 0)
    ]
    if extended:
        summary_line = f"{summary_line}, {', '.join(extended)}"

    sorted_results = _stable_sort(results)

    lines = [
        f"# {title}",
        "",
        summary_line,
        "",
        "| check | target | status | message | suggested_fix |",
        "|---|---|---|---|---|",
    ]

    for r in sorted_results:
        if r.target:
            target_str = ", ".join(f"{k}: {v}" for k, v in sorted(r.target.items()))
        else:
            target_str = ""

        status_str = r.status or ""
        message_str = r.message or ""
        suggested_fix_str = r.suggested_fix or ""

        # Escape pipe characters to keep markdown tables valid
        check_esc = r.check.replace("|", "\\|") if r.check else ""
        target_esc = target_str.replace("|", "\\|")
        status_esc = status_str.replace("|", "\\|")
        message_esc = message_str.replace("|", "\\|")
        suggested_fix_esc = suggested_fix_str.replace("|", "\\|")

        lines.append(
            f"| {check_esc} | {target_esc} | {status_esc} | {message_esc} | {suggested_fix_esc} |"
        )

    return "\n".join(lines) + "\n"


def results_to_json(results: list[ValidationResult]) -> dict[str, Any]:
    """Serialize validation results to a dict structure with deterministic ordering.

    Output format:
    {
        "summary": counts,
        "hard_failures": [full dumps of hard failures],
        "results": [full dumps of all results]
    }
    """
    sorted_results = _stable_sort(results)
    results_dumps = [r.model_dump(mode="json") for r in sorted_results]

    hf_sorted = _stable_sort(get_hard_failures(results))
    hf_dumps = [r.model_dump(mode="json") for r in hf_sorted]

    return {
        "summary": summarize(results),
        "hard_failures": hf_dumps,
        "results": results_dumps,
    }


def failures_only(results: list[ValidationResult]) -> list[ValidationResult]:
    """Helper to return only validation results that have a fail status."""
    return [r for r in results if r.status == "fail"]
