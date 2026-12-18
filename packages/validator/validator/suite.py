"""Suite runner: executes check functions, assigns result IDs, summarizes."""

from __future__ import annotations

from design_state import ValidationResult

from .checks import (
    ASSEMBLY_SUITE,
    PER_PART_SUITE,
    RELEASE_SUITE,
    CheckContext,
    CheckDefinition,
)

SUITES: dict[str, list[CheckDefinition]] = {
    "per_part": PER_PART_SUITE,
    "assembly": ASSEMBLY_SUITE,
    "release": RELEASE_SUITE,
}


def run_suite(name: str, ctx: CheckContext, run_id: str | None = None,
              start_index: int = 0) -> list[ValidationResult]:
    results: list[ValidationResult] = []
    n = start_index
    for definition in SUITES[name]:
        for r in definition.function(ctx):
            if r.check != definition.check_id:
                raise ValueError(
                    f"validator {definition.check_id} emitted result for {r.check}"
                )
            results.append(
                r.model_copy(
                    update={
                        "id": f"vr-{n:04d}",
                        "run": run_id,
                        "requires_geometry_evidence": (
                            definition.requires_geometry_evidence
                        ),
                    }
                )
            )
            n += 1
    return results


def requires_geometry_evidence(check_id: str) -> bool:
    """Return the typed evidence contract for a registered suite check."""

    definitions = [
        definition
        for suite in SUITES.values()
        for definition in suite
        if definition.check_id == check_id
    ]
    if not definitions:
        raise KeyError(f"unknown validator check {check_id!r}")
    requirements = {definition.requires_geometry_evidence for definition in definitions}
    if len(requirements) != 1:
        raise RuntimeError(f"conflicting geometry-evidence contract for {check_id!r}")
    return requirements.pop()


def hard_failures(results: list[ValidationResult]) -> list[ValidationResult]:
    blocking = {"fail", "execution_error", "unsupported", "unavailable"}
    return [
        result
        for result in results
        if result.severity == "hard" and result.status in blocking
    ]


def summarize(results: list[ValidationResult]) -> dict[str, int]:
    out = {"pass": 0, "fail": 0, "warn": 0, "skip": 0}
    for result in results:
        status = "warn" if result.status == "warning" else result.status
        out.setdefault(status, 0)
        out[status] += 1
    return out
