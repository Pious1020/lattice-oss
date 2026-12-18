#!/usr/bin/env python3
"""Measure the hard CAD reliability scoreboard from product artifacts only.

The historical 16/31 scoreboard was the 31 primary checks in the six hard
archetypes named by ``cad_reliability_acknowledged_gaps.v1.json``.  That gap
file adds six immutable checks (seven assertions), and the shipped structured
scorer therefore has a current hard-tier denominator of 37.  This command
reports both figures: the full 37-contract benchmark is the current headline;
the 31-contract historical core is retained for an honest comparison.

An assertion counts as measured only when this command invokes the shipped
``ArtifactMeasurementRunner`` on a supplied production artifact model.  Unit
test fixtures, synthetic models, precomputed check results, and an artifact
under a test/fixture path are rejected as production evidence.

A production manifest is not a claimed verdict. It must retain the product
artifact model and verification report, with SHA-256 bindings for the brief,
requirement set and report. The scoreboard re-runs the product measurement
runner against the retained STEP/STL/record files, which independently
recomputes their hashes before producing the assertion statuses. A stale,
hand-written, or mismatched record therefore cannot improve the count.

No secret, signature, or third-party dependency is required to rerun the
scoreboard. Content binding plus independent recomputation is the primary
integrity defence.

Use ``--artifact-manifest`` for every retained product artifact. With no
arguments the command discovers ``*.production-artifact.json`` below
``artifacts/cad-reliability``. Its headline is *retained independently
verifiable coverage*, not a claim that no historical measurement was ever run.
It reports zero rather than inferring coverage from checker tests or unretained
reports.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

if __package__:
    from .measure_cad_reliability import load_briefs
else:
    from measure_cad_reliability import load_briefs

# The acknowledged-gap file is the immutable declaration of the six hard
# archetypes.  Do not replace this derivation with a hand-maintained list.
if __package__:
    from .cad_reliability_contracts import _acknowledged_gap_contracts
else:
    from cad_reliability_contracts import _acknowledged_gap_contracts


_STATUS_ORDER = (
    "verified_correct",
    "verified_wrong",
    "not_verifiable",
    "not_attempted",
)
_MEASURED_STATUSES = frozenset({"verified_correct", "verified_wrong"})
_FIXTURE_SOURCE = (
    "fixture/synthetic only: "
    "packages/agent-orchestrator/tests/test_hard_part_typed_metrology.py"
)
_MANIFEST_VERSION = "lattice.cad-reliability-production-artifact/1"


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _sha256(value: object) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _brief_sha256(brief: str) -> str:
    return hashlib.sha256(brief.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class AssertionResult:
    archetype_id: str
    contract_id: str
    assertion_id: str
    scope: str
    status: str
    evidence: str


@dataclass(frozen=True)
class CandidateArtifact:
    path: Path
    model: Mapping[str, Any]


def _paths() -> tuple[Path, Path, Path]:
    scripts = Path(__file__).resolve().parent
    root = scripts.parent
    return (
        root,
        scripts / "cad_reliability_archetypes.v2.json",
        scripts / "cad_reliability_acknowledged_gaps.v1.json",
    )


def _hard_inventory() -> tuple[dict[str, Mapping[str, Any]], dict[str, tuple[Mapping[str, Any], ...]]]:
    """Return primary 31-check inventory plus immutable gap contracts."""

    _root, briefs_path, _gaps_path = _paths()
    briefs = {brief["id"]: brief for brief in load_briefs(briefs_path)}
    gaps = _acknowledged_gap_contracts()
    if not gaps:
        raise ValueError("immutable acknowledged-gap inventory is empty")
    missing = sorted(set(gaps) - set(briefs))
    if missing:
        raise ValueError("gap inventory refers to missing briefs: " + ", ".join(missing))
    # The old scoreboard's denominator is exactly the base checks here, rather
    # than base + gap checks.  Keep its derivation explicit and auditable.
    hard = {brief_id: briefs[brief_id] for brief_id in sorted(gaps)}
    return hard, {brief_id: tuple(gaps[brief_id]) for brief_id in sorted(gaps)}


def _fixture_evidence(archetype_id: str) -> str:
    gap_sources = {
        "turbocharger-compressor-wheel",
        "helical-planetary-gearset",
        "inline-four-crankshaft",
        "radial-pump-volute",
    }
    if archetype_id in gap_sources:
        return (
            f"{_FIXTURE_SOURCE}; acknowledged-gap fixture capability also in "
            "packages/agent-orchestrator/tests/test_remaining_gap_brep_metrology.py"
        )
    return _FIXTURE_SOURCE


def _discover_manifests(root: Path) -> list[Path]:
    evidence_root = root / "artifacts" / "cad-reliability"
    if not evidence_root.is_dir():
        return []
    return sorted(evidence_root.rglob("*.production-artifact.json"))


def _model_paths(model: Mapping[str, Any]) -> Iterable[str]:
    for key in (
        "step_path",
        "stl_path",
        "construction_record_path",
        "construction_witness_path",
    ):
        value = model.get(key)
        if isinstance(value, str):
            yield value


def _load_candidate(path: Path) -> CandidateArtifact:
    """Load a hash-bound, authenticated production artifact; reject fixtures."""

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot load {path}: {exc}") from exc
    if not isinstance(raw, Mapping):
        raise ValueError(f"{path}: manifest must be an object")
    required = {
        "schema_version",
        "provenance",
        "artifact_model",
        "brief_sha256",
        "requirement_set_sha256",
        "verification_report",
        "verification_report_sha256",
    }
    if set(raw) != required:
        raise ValueError(f"{path}: manifest fields do not match the production evidence schema")
    provenance = raw["provenance"]
    model = raw["artifact_model"]
    report = raw["verification_report"]
    if not isinstance(provenance, Mapping) or not isinstance(model, Mapping) or not isinstance(report, Mapping):
        raise ValueError(f"{path}: provenance, artifact_model, and verification_report must be objects")
    if raw["schema_version"] != _MANIFEST_VERSION:
        raise ValueError(f"{path}: unsupported production evidence schema")
    if (
        provenance.get("origin") != "production"
        or provenance.get("pipeline") != "GeneratedCadExecutor"
        or provenance.get("runner") != "ArtifactMeasurementRunner"
    ):
        raise ValueError(f"{path}: not a GeneratedCadExecutor ArtifactMeasurementRunner record")
    brief = model.get("original_brief")
    checks = model.get("verification_checks")
    if not isinstance(brief, str) or not isinstance(checks, list):
        raise ValueError(f"{path}: artifact model lacks a bound brief or requirement set")
    if raw["brief_sha256"] != _brief_sha256(brief):
        raise ValueError(f"{path}: brief SHA-256 does not bind artifact_model.original_brief")
    if raw["requirement_set_sha256"] != _sha256(checks):
        raise ValueError(f"{path}: requirement-set SHA-256 does not bind verification_checks")
    if raw["verification_report_sha256"] != _sha256(report):
        raise ValueError(f"{path}: report SHA-256 does not bind verification_report")
    if report.get("contract_version") != "lattice.cad-verification/2":
        raise ValueError(f"{path}: verification report has no current immutable report contract")
    recorded_ids = report.get("required_check_ids")
    if not isinstance(recorded_ids, list) or not all(isinstance(item, str) for item in recorded_ids):
        raise ValueError(f"{path}: verification report lacks required_check_ids")
    model_ids = [
        item.get("check_id")
        for item in checks
        if isinstance(item, Mapping) and isinstance(item.get("check_id"), str)
    ]
    if len(model_ids) != len(checks) or not set(recorded_ids) <= set(model_ids):
        raise ValueError(f"{path}: report required checks are not bound to artifact_model requirements")
    forbidden = ("/tests/", "/test/", "/fixtures/", "pytest-")
    values = (str(path), *tuple(_model_paths(model)))
    if any(marker in value.replace("\\", "/").casefold() for value in values for marker in forbidden):
        raise ValueError(f"{path}: fixture/test paths cannot establish production coverage")
    return CandidateArtifact(path=path.resolve(), model=model)


def _merge_product_checks(
    model: Mapping[str, Any],
    brief: Mapping[str, Any],
    supplemental: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Bind immutable benchmark expectations before calling the product runner."""

    merged = dict(model)
    combined = [*brief["checks"], *supplemental]
    by_kind: dict[str, dict[str, Any]] = {}
    for contract in combined:
        kind = str(contract["check_kind"])
        target = by_kind.setdefault(kind, {})
        target.update(contract["expected"])
        target.update(contract["tolerance"]["values"])
    merged["verification_checks"] = [
        {
            "check_id": kind,
            "expected": expected,
            "kind": kind,
            "parameters": {},
        }
        for kind, expected in sorted(by_kind.items())
    ]
    merged["original_brief"] = brief["brief"]
    return merged


def _assertions_from_actual(
    actual: object,
    assertion_ids: Sequence[str],
) -> dict[str, str]:
    if not isinstance(actual, Mapping):
        return {assertion_id: "not_attempted" for assertion_id in assertion_ids}
    assertions = actual.get("assertions")
    if not isinstance(assertions, Mapping):
        return {assertion_id: "not_verifiable" for assertion_id in assertion_ids}
    values: dict[str, str] = {}
    for assertion_id in assertion_ids:
        record = assertions.get(assertion_id)
        raw_status = record.get("status") if isinstance(record, Mapping) else None
        values[assertion_id] = (
            str(raw_status) if raw_status in _STATUS_ORDER else "not_verifiable"
        )
    return values


def _measure_candidate(
    candidate: CandidateArtifact,
    hard: Mapping[str, Mapping[str, Any]],
    gaps: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[str, list[AssertionResult]]:
    """Invoke the product runner; return only immutable assertion verdicts."""

    from agent_orchestrator.cad_verification import CheckRequirement, _evaluate_check
    from agent_orchestrator.verification_adapters import ArtifactMeasurementRunner

    requested_brief = str(candidate.model.get("original_brief", ""))
    matching_ids = [
        brief_id for brief_id, brief in hard.items() if requested_brief == str(brief["brief"])
    ]
    if len(matching_ids) != 1:
        raise ValueError(
            f"{candidate.path}: original_brief does not exactly match one hard benchmark brief"
        )
    brief_id = matching_ids[0]
    brief = hard[brief_id]
    model = _merge_product_checks(candidate.model, brief, gaps[brief_id])
    runner = ArtifactMeasurementRunner()
    expected_by_kind: dict[str, dict[str, Any]] = {}
    for contract in [*brief["checks"], *gaps[brief_id]]:
        kind = str(contract["check_kind"])
        expected = expected_by_kind.setdefault(kind, {})
        expected.update(contract["expected"])
        expected.update(contract["tolerance"]["values"])
    # ArtifactMeasurementRunner returns observations. _evaluate_check is the
    # production ledger evaluator that turns those observations into the
    # immutable typed assertion statuses this scoreboard reports.
    by_kind: dict[str, Mapping[str, Any]] = {}
    for kind, expected in expected_by_kind.items():
        evaluated = _evaluate_check(
            CheckRequirement(check_id=kind, expected=expected, kind=kind),
            runner.run(model, kind),
        )
        by_kind[kind] = evaluated.actual

    results: list[AssertionResult] = []
    for scope, contracts in (("core", brief["checks"]), ("supplemental", gaps[brief_id])):
        for contract in contracts:
            ids = list(contract["required_assertion_ids"])
            actual = by_kind[str(contract["check_kind"])]
            statuses = _assertions_from_actual(actual, ids)
            for assertion_id in ids:
                results.append(
                    AssertionResult(
                        archetype_id=brief_id,
                        contract_id=str(contract["id"]),
                        assertion_id=assertion_id,
                        scope=scope,
                        status=statuses[assertion_id],
                        evidence=(
                            "REAL artifact via PRODUCT ArtifactMeasurementRunner: "
                            f"{candidate.path}"
                        ),
                    )
                )
    return brief_id, results


def _empty_results(
    hard: Mapping[str, Mapping[str, Any]],
    gaps: Mapping[str, Sequence[Mapping[str, Any]]],
) -> list[AssertionResult]:
    results: list[AssertionResult] = []
    for brief_id, brief in hard.items():
        for scope, contracts in (("core", brief["checks"]), ("supplemental", gaps[brief_id])):
            for contract in contracts:
                for assertion_id in contract["required_assertion_ids"]:
                    results.append(
                        AssertionResult(
                            archetype_id=brief_id,
                            contract_id=str(contract["id"]),
                            assertion_id=str(assertion_id),
                            scope=scope,
                            status="not_attempted",
                            evidence=_fixture_evidence(brief_id),
                        )
                    )
    return results


def _combine_results(
    baseline: Sequence[AssertionResult],
    measured: Sequence[AssertionResult],
) -> list[AssertionResult]:
    """A product result replaces the no-production-evidence baseline only."""

    replacement = {
        (item.archetype_id, item.contract_id, item.assertion_id, item.scope): item
        for item in measured
    }
    return [
        replacement.get(
            (item.archetype_id, item.contract_id, item.assertion_id, item.scope), item
        )
        for item in baseline
    ]


def _contract_statuses(results: Sequence[AssertionResult]) -> dict[tuple[str, str, str], str]:
    grouped: dict[tuple[str, str, str], list[str]] = {}
    for item in results:
        grouped.setdefault((item.archetype_id, item.contract_id, item.scope), []).append(item.status)
    status: dict[tuple[str, str, str], str] = {}
    for key, values in grouped.items():
        if all(value in _MEASURED_STATUSES for value in values):
            status[key] = "measured"
        elif "not_attempted" in values:
            status[key] = "not_attempted"
        else:
            status[key] = "not_verifiable"
    return status


def _render_text(
    hard: Mapping[str, Mapping[str, Any]],
    results: Sequence[AssertionResult],
    rejected: Sequence[str],
    candidate_count: int,
) -> str:
    contracts = _contract_statuses(results)
    core_contracts = [key for key in contracts if key[2] == "core"]
    core_measured = sum(contracts[key] == "measured" for key in core_contracts)
    supplemental_contracts = [key for key in contracts if key[2] == "supplemental"]
    supplemental_measured = sum(
        contracts[key] == "measured" for key in supplemental_contracts
    )
    all_contracts_measured = core_measured + supplemental_measured
    verified_archetypes = sum(
        all(item.status == "verified_correct" for item in results if item.archetype_id == brief_id)
        for brief_id in hard
    )
    supplemental_assertions = [item for item in results if item.scope == "supplemental"]
    supplemental_assertions_measured = sum(
        item.status in _MEASURED_STATUSES for item in supplemental_assertions
    )

    lines = [
        "CAD reliability retained-evidence scoreboard",
        (
            "RETAINED, INDEPENDENTLY VERIFIABLE CONTRACTS MEASURED / TOTAL "
            f"(full immutable hard benchmark): {all_contracts_measured}/{len(contracts)}"
        ),
        (
            "RETAINED, INDEPENDENTLY VERIFIABLE ARCHETYPES VERIFIED IN PRODUCTION / TOTAL: "
            f"{verified_archetypes}/{len(hard)}"
        ),
        f"ELIGIBLE RETAINED PRODUCTION MANIFESTS DISCOVERED: {candidate_count}",
        "This is an evidence-retention result, not evidence that historical measurements never occurred.",
        "Historical unretained claims are not independently remeasurable and do not contribute here.",
        (
            "HISTORICAL 31-CHECK CORE CONTRACTS MEASURED / TOTAL: "
            f"{core_measured}/{len(core_contracts)}"
        ),
        (
            "ACKNOWLEDGED-GAP CONTRACTS MEASURED / TOTAL: "
            f"{supplemental_measured}/{len(supplemental_contracts)}"
        ),
        (
            "ACKNOWLEDGED-GAP ASSERTIONS MEASURED / TOTAL: "
            f"{supplemental_assertions_measured}/{len(supplemental_assertions)}"
        ),
        "",
        "A contract is measured only when every required assertion is verified_correct or",
        "verified_wrong by this command's ArtifactMeasurementRunner call. verified_wrong",
        "is measurement evidence, but it cannot make an archetype verified in production.",
        "An archetype requires every primary and acknowledged-gap assertion to be verified_correct.",
        "",
    ]
    if rejected:
        lines.append("REJECTED NON-PRODUCTION EVIDENCE:")
        lines.extend(f"- {message}" for message in rejected)
        lines.append("")
    for brief_id in hard:
        lines.append(f"[{brief_id}]")
        for item in results:
            if item.archetype_id != brief_id:
                continue
            lines.append(
                f"  {item.scope:12} {item.contract_id:42} {item.assertion_id:36} "
                f"{item.status:16} {item.evidence}"
            )
        core = [key for key in core_contracts if key[0] == brief_id]
        lines.append(
            "  CORE CONTRACTS: "
            f"{sum(contracts[key] == 'measured' for key in core)}/{len(core)} measured"
        )
        lines.append("")
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--artifact-manifest",
        action="append",
        type=Path,
        default=[],
        help="production artifact wrapper JSON; may be repeated",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    root, _briefs_path, _gaps_path = _paths()
    hard, gaps = _hard_inventory()
    paths = [path.expanduser() for path in args.artifact_manifest]
    if not paths:
        paths = _discover_manifests(root)
    rejected: list[str] = []
    product_results: list[AssertionResult] = []
    seen_briefs: set[str] = set()
    for path in paths:
        try:
            candidate = _load_candidate(path)
            brief_id, result = _measure_candidate(candidate, hard, gaps)
            if brief_id in seen_briefs:
                raise ValueError(f"{path}: duplicate product artifact for {brief_id}")
            seen_briefs.add(brief_id)
            product_results.extend(result)
        except (OSError, ValueError) as exc:
            rejected.append(str(exc))
    results = _combine_results(_empty_results(hard, gaps), product_results)
    print(_render_text(hard, results, rejected, len(seen_briefs)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
