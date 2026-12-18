"""Generate the exact-clause production-closure ledger from an owner brief.

The checked-in ledger deliberately begins with every clause at ``represented``.
This generator records scope; it never promotes implementation or evidence state.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from design_state import (
    ClosureEvidenceArtifact,
    ClosureEvidenceState,
    ClosurePathReferences,
    ExternalBlockerCategory,
    ExternalClosureBlocker,
    IntegrationBaseline,
    ScopeClosureClause,
    ScopeClosureLedger,
    ScopeSourceKind,
    closure_fingerprint,
)

_LIST_ITEM = re.compile(r"^(?:-\s+|\d+\.\s+)")
_SECTION_UNDERLINE = re.compile(r"^=+$")
_REPOSITORY_REMOTE = "https://github.com/Pious1020/lattice.git"

_SECTION_STATE = {
    "Preamble": ClosureEvidenceState.INDEPENDENTLY_VERIFIED,
    "Mission": ClosureEvidenceState.AUTHORITY_ACCEPTED,
    "Owner outcome contract": ClosureEvidenceState.LIVE_DEMONSTRATED,
    "Anti-paper-completion rules": ClosureEvidenceState.INDEPENDENTLY_VERIFIED,
    "Deferred scope being brought into scope": (
        ClosureEvidenceState.INDEPENDENTLY_VERIFIED
    ),
    "Workstream 1 — Stack consolidation, review, CI, and release hygiene": (
        ClosureEvidenceState.INDEPENDENTLY_VERIFIED
    ),
    "Workstream 2 — Live planning, research, vision, and code-authoring quality": (
        ClosureEvidenceState.LIVE_DEMONSTRATED
    ),
    "Workstream 3 — Universal engineering reasoning and calculations": (
        ClosureEvidenceState.INDEPENDENTLY_VERIFIED
    ),
    "Workstream 4 — External solvers, simulation V&V, and multiphysics": (
        ClosureEvidenceState.LIVE_DEMONSTRATED
    ),
    "Workstream 5 — Broad CAD, assemblies, product definition, and interoperability": (
        ClosureEvidenceState.LIVE_DEMONSTRATED
    ),
    "Workstream 6 — Genuine persistent self-modification": (
        ClosureEvidenceState.LIVE_DEMONSTRATED
    ),
    "Workstream 7 — Program inheritance, configuration, history, and collaboration": (
        ClosureEvidenceState.INDEPENDENTLY_VERIFIED
    ),
    "Workstream 8 — Production trust, secrets, signatures, and authority": (
        ClosureEvidenceState.AUTHORITY_ACCEPTED
    ),
    "Workstream 9 — Physical, metrology, laboratory, supplier, and field evidence": (
        ClosureEvidenceState.PHYSICALLY_VALIDATED
    ),
    "Workstream 10 — Manufacturing, suppliers, standards, regulation, and release": (
        ClosureEvidenceState.AUTHORITY_ACCEPTED
    ),
    "Workstream 11 — Complete native product experience": (
        ClosureEvidenceState.LIVE_DEMONSTRATED
    ),
    "Workstream 12 — Truthful billing, usage, and operational telemetry": (
        ClosureEvidenceState.LIVE_DEMONSTRATED
    ),
    "Workstream 13 — Independent evaluation and demonstrated competence": (
        ClosureEvidenceState.LIVE_DEMONSTRATED
    ),
    "Required end-to-end proof missions": ClosureEvidenceState.LIVE_DEMONSTRATED,
    "Workstream 14 — Packaging, deployment, observation, and release readiness": (
        ClosureEvidenceState.AUTHORITY_ACCEPTED
    ),
    "Non-negotiable truth and safety rules": (
        ClosureEvidenceState.INDEPENDENTLY_VERIFIED
    ),
    "Definition of done": ClosureEvidenceState.AUTHORITY_ACCEPTED,
    "Validation and delivery": ClosureEvidenceState.LIVE_DEMONSTRATED,
    "Persistence instruction": ClosureEvidenceState.INDEPENDENTLY_VERIFIED,
}

_SECTION_OWNERS = {
    "Workstream 1 — Stack consolidation, review, CI, and release hygiene": (
        "release-engineering"
    ),
    "Workstream 2 — Live planning, research, vision, and code-authoring quality": (
        "agent-runtime"
    ),
    "Workstream 3 — Universal engineering reasoning and calculations": (
        "engineering-kernel"
    ),
    "Workstream 4 — External solvers, simulation V&V, and multiphysics": (
        "solver-integration"
    ),
    "Workstream 5 — Broad CAD, assemblies, product definition, and interoperability": (
        "product-definition"
    ),
    "Workstream 6 — Genuine persistent self-modification": "capability-governance",
    "Workstream 7 — Program inheritance, configuration, history, and collaboration": (
        "program-state"
    ),
    "Workstream 8 — Production trust, secrets, signatures, and authority": (
        "trust-authority"
    ),
    "Workstream 9 — Physical, metrology, laboratory, supplier, and field evidence": (
        "physical-evidence"
    ),
    "Workstream 10 — Manufacturing, suppliers, standards, regulation, and release": (
        "manufacturing-release"
    ),
    "Workstream 11 — Complete native product experience": "native-product",
    "Workstream 12 — Truthful billing, usage, and operational telemetry": (
        "operations-finance"
    ),
    "Workstream 13 — Independent evaluation and demonstrated competence": (
        "independent-evaluation"
    ),
    "Required end-to-end proof missions": "independent-evaluation",
    "Workstream 14 — Packaging, deployment, observation, and release readiness": (
        "release-engineering"
    ),
}

_SECTION_COUNTEREXAMPLES = {
    "Workstream 1 — Stack consolidation, review, CI, and release hygiene": (
        "PRs #64/#66/#70/#71/#72 have zero submitted reviews.",
        "Ten required GitHub Actions jobs have zero runner steps because account billing "
        "or spending configuration prevented execution.",
        "The Darwin generated-CAD reset path leaves the outer profile-validation cache "
        "populated after a transient failure.",
        "PartBrief allow_no_assertions accepts coercible strings and omits the waiver "
        "from canonical provenance.",
    ),
    "Workstream 2 — Live planning, research, vision, and code-authoring quality": (
        "Schema-valid empty requirements can materialize a project with no mandatory "
        "criteria, and empty tasks can raise StopIteration outside model repair.",
        "Injected planner and vision implementations are persisted with hard-coded "
        "provider/model identities rather than invocation-bound receipts.",
        "Image inspection can bypass nested task validation: an empty response becomes "
        "COMPLETED/PASS, while a nonempty observation references unknown evidence IDs.",
    ),
    "Workstream 6 — Genuine persistent self-modification": (
        "CapabilityPackageStore does not reject symlinked ancestor directories and uses "
        "a path-based lstat/read sequence vulnerable to traversal or swap races.",
        "The demonstrated reusable acquisition surface remains a narrow declarative "
        "axial-stress formula rather than governed product-code modification.",
    ),
    "Workstream 7 — Program inheritance, configuration, history, and collaboration": (
        "Carried-forward evidence ignores the requested target revision and accepts "
        "arbitrary dependency/configuration/applicability digests.",
        "The audited baseline explicitly does not inherit a parent EngineeringProgram "
        "through controlled iteration.",
    ),
    "Workstream 8 — Production trust, secrets, signatures, and authority": (
        "APPROVED and RELEASED durable states can validate without canonical "
        "ApprovalGateService decisions.",
        "Lifecycle stages 14 and 15 are unreachable because production release always "
        "adds an approval blocker with no reconciliation transition.",
        "Evaluator-store publication can leave a crash-durable second hard link that "
        "the reader rejects.",
    ),
    "Workstream 9 — Physical, metrology, laboratory, supplier, and field evidence": (
        "A mandatory claim can select another claim's evidence binding because selected "
        "binding ownership is not checked.",
    ),
    "Workstream 11 — Complete native product experience": (
        "Python lifecycle statuses and acquired-capability availability values do not "
        "match the Rust/Swift status vocabulary used by production progress views.",
        "The native release seal can imply authority while the backend says release "
        "authority exists only in external generation-bound approvals.",
    ),
    "Workstream 13 — Independent evaluation and demonstrated competence": (
        "Competency level 3/4 records require IDs but do not authenticate independent "
        "assessors or derive gaps from evidence.",
        "Several advertised independent calculation checks repeat the implementation "
        "algebra and are not implementation-independent oracles.",
    ),
}

_SECTION_PARTIAL_IMPLEMENTATION = {
    "Anti-paper-completion rules": {
        "production_entry_points": (
            "design_state.ScopeClosureLedger.reconstruct_completion",
        ),
        "references": ClosurePathReferences(
            code=("packages/design-state/design_state/scope_closure.py",),
            schemas=("contracts/scope-closure-ledger.v1.schema.json",),
            tests=("packages/design-state/tests/test_scope_closure.py",),
            artifacts=(
                "docs/engineering/production-closure/scope-closure-ledger.v1.json",
                "docs/engineering/production-closure/evidence/"
                "local.design-state.0f1dcc64.json",
            ),
            documentation=(
                "docs/engineering/production-closure/README.md",
                "docs/engineering/production-closure/integration-map.md",
            ),
        ),
        "implementation_evidence_ids": (
            "local.design-state.0f1dcc64",
            "local.ruff.0f1dcc64",
        ),
    },
    "Workstream 1 — Stack consolidation, review, CI, and release hygiene": {
        "production_entry_points": (
            "cad_runner.containment.reset_generated_cad_probe_cache",
        ),
        "references": ClosurePathReferences(
            code=("packages/cad-runner/cad_runner/containment.py",),
            tests=("packages/cad-runner/tests/test_containment.py",),
            artifacts=(
                "docs/engineering/production-closure/evidence/"
                "local.cad-runner.0f1dcc64.json",
            ),
            documentation=(
                "docs/engineering/production-closure/integration-map.md",
            ),
        ),
        "implementation_evidence_ids": (
            "local.cad-runner.0f1dcc64",
            "local.ruff.0f1dcc64",
        ),
    },
    "Workstream 2 — Live planning, research, vision, and code-authoring quality": {
        "production_entry_points": (
            "design_planner.UniversalPlanProposal",
            "design_planner.UniversalPlanner.plan",
        ),
        "references": ClosurePathReferences(
            code=(
                "packages/design-planner/design_planner/universal_planner.py",
            ),
            tests=(
                "packages/design-planner/tests/test_universal_plan_contract.py",
            ),
            artifacts=(
                "docs/engineering/production-closure/evidence/"
                "local.design-planner.0f1dcc64.json",
            ),
        ),
        "implementation_evidence_ids": (
            "local.design-planner.0f1dcc64",
            "local.ruff.0f1dcc64",
        ),
    },
    "Workstream 9 — Physical, metrology, laboratory, supplier, and field evidence": {
        "production_entry_points": (
            "design_state.ClaimEvidenceGraph",
        ),
        "references": ClosurePathReferences(
            code=(
                "packages/design-state/design_state/engineering_program.py",
            ),
            tests=(
                "packages/design-state/tests/test_engineering_program.py",
            ),
            artifacts=(
                "docs/engineering/production-closure/evidence/"
                "local.design-state.0f1dcc64.json",
            ),
        ),
        "implementation_evidence_ids": (
            "local.design-state.0f1dcc64",
            "local.ruff.0f1dcc64",
        ),
    },
}


@dataclass(frozen=True)
class SourceBlock:
    section: str
    source_kind: ScopeSourceKind
    start_line: int
    end_line: int
    text: str


def parse_scope_blocks(lines: list[str], scope_start_line: int) -> list[SourceBlock]:
    """Parse setext sections, paragraphs, and top-level list items exactly."""

    blocks: list[SourceBlock] = []
    section = "Preamble"
    index = scope_start_line - 1
    while index < len(lines):
        if not lines[index]:
            index += 1
            continue
        if _is_section(lines, index):
            section = lines[index]
            blocks.append(
                SourceBlock(
                    section=section,
                    source_kind=ScopeSourceKind.SECTION,
                    start_line=index + 1,
                    end_line=index + 2,
                    text=f"{lines[index]}\n{lines[index + 1]}",
                )
            )
            index += 2
            continue

        start = index
        list_item = bool(_LIST_ITEM.match(lines[index]))
        index += 1
        while index < len(lines) and lines[index]:
            if _is_section(lines, index):
                break
            if _LIST_ITEM.match(lines[index]):
                break
            index += 1
        blocks.append(
            SourceBlock(
                section=section,
                source_kind=(
                    ScopeSourceKind.LIST_ITEM
                    if list_item
                    else ScopeSourceKind.PARAGRAPH
                ),
                start_line=start + 1,
                end_line=index,
                text="\n".join(lines[start:index]),
            )
        )
    return blocks


def build_ledger(
    *,
    source_path: Path,
    scope_start_line: int,
    timestamp: str,
) -> ScopeClosureLedger:
    raw_source = source_path.read_bytes()
    if b"\r" in raw_source:
        raise ValueError("owner brief must use canonical LF line endings")
    source_text = raw_source.decode("utf-8")
    lines = source_text.splitlines()
    if not 1 <= scope_start_line <= len(lines):
        raise ValueError("scope start line is outside the owner brief")

    blocks = parse_scope_blocks(lines, scope_start_line)
    expected_nonempty = {
        line_number
        for line_number in range(scope_start_line, len(lines) + 1)
        if lines[line_number - 1]
    }
    covered_nonempty = {
        line_number
        for block in blocks
        for line_number in range(block.start_line, block.end_line + 1)
    }
    if covered_nonempty != expected_nonempty:
        missing = sorted(expected_nonempty - covered_nonempty)
        unexpected = sorted(covered_nonempty - expected_nonempty)
        raise ValueError(
            f"scope parser coverage mismatch: missing={missing}, unexpected={unexpected}"
        )

    block_ids = _stable_block_ids(blocks)
    by_section: dict[str, list[int]] = defaultdict(list)
    for index, block in enumerate(blocks):
        by_section[block.section].append(index)

    section_ordinals: Counter[str] = Counter()
    clauses: list[ScopeClosureClause] = []
    for index, block in enumerate(blocks):
        section_ordinals[block.section] += 1
        dependencies: tuple[str, ...] = ()
        if block.source_kind is ScopeSourceKind.SECTION:
            dependencies = tuple(
                block_ids[child_index]
                for child_index in by_section[block.section]
                if child_index != index
            )
        counterexamples = (
            tuple(
                "Baseline 3f84b534: " + counterexample
                for counterexample in _SECTION_COUNTEREXAMPLES.get(block.section, ())
            )
            if block.source_kind is ScopeSourceKind.SECTION
            else ()
        )
        partial_implementation = (
            _SECTION_PARTIAL_IMPLEMENTATION.get(block.section, {})
            if block.source_kind is ScopeSourceKind.SECTION
            else {}
        )
        clauses.append(
            ScopeClosureClause(
                clause_id=block_ids[index],
                source_section=block.section,
                source_ordinal=section_ordinals[block.section],
                source_start_line=block.start_line,
                source_end_line=block.end_line,
                source_kind=block.source_kind,
                source_clause=block.text,
                owner=_SECTION_OWNERS.get(block.section, "production-closure"),
                dependency_clause_ids=dependencies,
                required_state=_SECTION_STATE.get(
                    block.section,
                    ClosureEvidenceState.INDEPENDENTLY_VERIFIED,
                ),
                production_entry_points=partial_implementation.get(
                    "production_entry_points",
                    (),
                ),
                references=partial_implementation.get(
                    "references",
                    ClosurePathReferences(),
                ),
                implementation_evidence_ids=partial_implementation.get(
                    "implementation_evidence_ids",
                    (),
                ),
                known_counterexamples=counterexamples,
                blocker=_external_blocker(block),
                next_action=_next_action(block, counterexamples),
            )
        )

    scope_text = "\n".join(lines[scope_start_line - 1 :])
    scope_ends_with_newline = raw_source.endswith(b"\n")
    if scope_ends_with_newline:
        scope_text += "\n"
    return ScopeClosureLedger(
        ledger_id="ledger.universal-engineering-production-closure.v1",
        mission_id="mission.universal-engineering-production-closure",
        source_document_id="owner.production-closure.2026-07-26",
        source_document_sha256=hashlib.sha256(raw_source).hexdigest(),
        source_scope_sha256=hashlib.sha256(scope_text.encode("utf-8")).hexdigest(),
        source_scope_start_line=scope_start_line,
        source_scope_end_line=len(lines),
        source_scope_ends_with_newline=scope_ends_with_newline,
        repository_remote=_REPOSITORY_REMOTE,
        created_at=timestamp,
        updated_at=timestamp,
        integration_baselines=_integration_baselines(),
        evidence_artifacts=_evidence_artifacts(),
        clauses=tuple(clauses),
    )


def _is_section(lines: list[str], index: int) -> bool:
    return (
        index + 1 < len(lines)
        and bool(lines[index])
        and bool(_SECTION_UNDERLINE.fullmatch(lines[index + 1]))
    )


def _stable_block_ids(blocks: list[SourceBlock]) -> list[str]:
    occurrences: Counter[str] = Counter()
    identifiers: list[str] = []
    for block in blocks:
        signature = closure_fingerprint(
            {
                "section": block.section,
                "source_kind": block.source_kind,
                "source_clause": block.text,
            }
        )
        occurrences[signature] += 1
        suffix = (
            ""
            if occurrences[signature] == 1
            else f".{occurrences[signature]}"
        )
        identifiers.append(f"scope.{signature[:16]}{suffix}")
    if len(identifiers) != len(set(identifiers)):
        raise ValueError("stable scope IDs collided")
    return identifiers


def _external_blocker(block: SourceBlock) -> ExternalClosureBlocker | None:
    text = block.text.lower()
    ci_blocked = (
        "restore executable remote ci" in text
        or "restore github actions execution" in text
        or "required remote ci runs and passes" in text
    )
    if not ci_blocked:
        return None
    return ExternalClosureBlocker(
        category=ExternalBlockerCategory.COMMERCIAL,
        exact_dependency=(
            "GitHub Actions jobs cannot start until failed account payment or repository "
            "spending-limit configuration is corrected."
        ),
        responsible_external_actor=(
            "repository owner or billing administrator with GitHub Actions spending authority"
        ),
        evidence_ids=(
            "github.check-run.89835663917",
            "github.check-run.89877277877",
        ),
        first_observed_at="2026-07-26T20:01:54Z",
        resumable_action=(
            "Restore account payment/spending access, rerun all ten required GitHub "
            "Actions jobs, and ingest their exact run receipts."
        ),
    )


def _next_action(
    block: SourceBlock,
    counterexamples: tuple[str, ...],
) -> str:
    state = _SECTION_STATE.get(
        block.section,
        ClosureEvidenceState.INDEPENDENTLY_VERIFIED,
    )
    if block.source_kind is ScopeSourceKind.SECTION:
        suffix = (
            " Resolve or disposition every recorded baseline counterexample with "
            "exact evidence."
            if counterexamples
            else ""
        )
        return (
            "Complete every exact dependent clause in this section, then attach an "
            f"aggregate {state.value} receipt.{suffix}"
        )
    return (
        "Map this exact clause to production entry points and attach "
        f"{state.value} evidence plus a content-bound completion receipt."
    )


def _integration_baselines() -> tuple[IntegrationBaseline, ...]:
    rows = (
        (
            64,
            "main",
            "e87a0e8539f25d340cd36f1278676cd5272d8721",
            "integration/cad-finish",
            "bb42b1d39388d73472773b53246a5de88a93203c",
            105,
        ),
        (
            66,
            "integration/cad-finish",
            "bb42b1d39388d73472773b53246a5de88a93203c",
            "pious/experimental-generated-cad",
            "31335d0d3222b0541940a158b7283b66458e13bd",
            11,
        ),
        (
            70,
            "pious/experimental-generated-cad",
            "31335d0d3222b0541940a158b7283b66458e13bd",
            "pious/universal-engineering-agent",
            "aa4a21ec259da54378b3500eaf0c20e728c9f9e5",
            7,
        ),
        (
            71,
            "pious/universal-engineering-agent",
            "aa4a21ec259da54378b3500eaf0c20e728c9f9e5",
            "pious/universal-code-cad-workbench",
            "58fff451134c963b65cbfae120be0810d2f86bb9",
            44,
        ),
        (
            72,
            "pious/universal-code-cad-workbench",
            "58fff451134c963b65cbfae120be0810d2f86bb9",
            "pious/universal-mechanical-engineer",
            "3f84b534bfe7dca772a53cbdf8d76d212ede7938",
            26,
        ),
    )
    return tuple(
        IntegrationBaseline(
            pull_request=pull_request,
            base_ref=base_ref,
            base_sha=base_sha,
            head_ref=head_ref,
            head_sha=head_sha,
            commit_count=commit_count,
            reviewed=False,
            required_checks_green=False,
            integration_disposition=(
                "retained as an exact strict-ancestor integration input; not released "
                "product truth until review and required checks complete"
            ),
        )
        for (
            pull_request,
            base_ref,
            base_sha,
            head_ref,
            head_sha,
            commit_count,
        ) in rows
    )


def _evidence_artifacts() -> tuple[ClosureEvidenceArtifact, ...]:
    baseline_failed_check_payload = {
        "annotation": (
            "The job was not started because recent account payments have failed or "
            "your spending limit needs to be increased. Please check the "
            "'Billing & plans' section in your settings"
        ),
        "check_run_id": 89835663917,
        "completed_at": "2026-07-26T20:01:52Z",
        "conclusion": "failure",
        "head_sha": "3f84b534bfe7dca772a53cbdf8d76d212ede7938",
        "runner_id": 0,
        "started_at": "2026-07-26T20:01:50Z",
        "steps": [],
    }
    closure_failed_check_payload = {
        "annotation": (
            "The job was not started because recent account payments have failed or "
            "your spending limit needs to be increased. Please check the "
            "'Billing & plans' section in your settings"
        ),
        "check_run_id": 89877277877,
        "completed_at": "2026-07-27T03:05:24Z",
        "conclusion": "failure",
        "head_sha": "3d4e810ce99aed9d65cc12b522f409b53ea63123",
        "runner_id": 0,
        "started_at": "2026-07-27T03:05:21Z",
        "steps": [],
    }
    return (
        ClosureEvidenceArtifact(
            evidence_id="github.check-run.89835663917",
            supports_state=ClosureEvidenceState.REPRESENTED,
            description=(
                "Normalized GitHub check-run metadata and exact failure annotation "
                "showing the required job never reached a runner."
            ),
            producer_actor_id="github-actions",
            created_at="2026-07-26T20:01:52Z",
            artifact_sha256=closure_fingerprint(
                baseline_failed_check_payload
            ),
            external_uri=(
                "https://github.com/Pious1020/lattice/actions/runs/"
                "30218102305/job/89835663917"
            ),
            source_commit="3f84b534bfe7dca772a53cbdf8d76d212ede7938",
            result_summary=(
                "Failure before execution: runner ID zero, no steps, one account "
                "billing/spending annotation."
            ),
        ),
        ClosureEvidenceArtifact(
            evidence_id="github.check-run.89877277877",
            supports_state=ClosureEvidenceState.REPRESENTED,
            description=(
                "Normalized GitHub check-run metadata from the production-closure "
                "branch showing the required job still never reached a runner."
            ),
            producer_actor_id="github-actions",
            created_at="2026-07-27T03:05:24Z",
            artifact_sha256=closure_fingerprint(
                closure_failed_check_payload
            ),
            external_uri=(
                "https://github.com/Pious1020/lattice/actions/runs/"
                "30233713407/job/89877277877"
            ),
            source_commit="3d4e810ce99aed9d65cc12b522f409b53ea63123",
            result_summary=(
                "Failure before execution: runner ID zero, no steps, one account "
                "billing/spending annotation; all ten required jobs failed the "
                "same way on the refreshed closure head."
            ),
        ),
        ClosureEvidenceArtifact(
            evidence_id="local.cad-runner.0f1dcc64",
            supports_state=ClosureEvidenceState.IMPLEMENTED,
            description=(
                "Retained local test receipt for generated-CAD Darwin containment "
                "cache recovery."
            ),
            producer_actor_id="codex-authoring-agent",
            created_at="2026-07-26T21:29:12Z",
            artifact_sha256=(
                "f2816101b6241361c8150f9cb537fb9e7d37c5fda9e1cdff3d3ab9028d6ea21a"
            ),
            repository_path=(
                "docs/engineering/production-closure/evidence/"
                "local.cad-runner.0f1dcc64.json"
            ),
            source_commit="0f1dcc64ee05af82ff1b9ebd9ae9485cf8894bcd",
            command=(
                "uv run --with pytest --package lattice-cad-runner pytest -q "
                "-o addopts='' --confcutdir=packages/cad-runner "
                "packages/cad-runner/tests/test_containment.py -k "
                "'darwin_generated_capability_requires_the_exact_launch_probe or "
                "generated_cad_probe_cache_reset_retries_transient_profile_failure or "
                "exact_darwin_generated_probe_uses_two_phase_budget_and_bounded_logging'"
            ),
            result_summary="3 passed, 187 deselected in 7.20s.",
        ),
        ClosureEvidenceArtifact(
            evidence_id="local.design-planner.0f1dcc64",
            supports_state=ClosureEvidenceState.IMPLEMENTED,
            description=(
                "Retained local test receipt for non-vacuous, materializable universal "
                "plan proposals and bounded fallback."
            ),
            producer_actor_id="codex-authoring-agent",
            created_at="2026-07-26T21:29:12Z",
            artifact_sha256=(
                "bf31f8bbe7227effd8f353fd4d54d590fdb4906e4b43a44be2e76e5058e2f938"
            ),
            repository_path=(
                "docs/engineering/production-closure/evidence/"
                "local.design-planner.0f1dcc64.json"
            ),
            source_commit="0f1dcc64ee05af82ff1b9ebd9ae9485cf8894bcd",
            command=(
                "uv run --package lattice-api pytest -q -o addopts='' "
                "packages/design-planner/tests"
            ),
            result_summary="66 passed in 1.36s.",
        ),
        ClosureEvidenceArtifact(
            evidence_id="local.design-state.0f1dcc64",
            supports_state=ClosureEvidenceState.IMPLEMENTED,
            description=(
                "Retained local test receipt for claim evidence ownership and the "
                "scope-closure control contract."
            ),
            producer_actor_id="codex-authoring-agent",
            created_at="2026-07-26T21:29:12Z",
            artifact_sha256=(
                "3538ac283b068545f5f233fe5b7a5d757e1ae09869c18c3128ed64c711d58c7d"
            ),
            repository_path=(
                "docs/engineering/production-closure/evidence/"
                "local.design-state.0f1dcc64.json"
            ),
            source_commit="0f1dcc64ee05af82ff1b9ebd9ae9485cf8894bcd",
            command=(
                "uv run --package lattice-api pytest -q -o addopts='' "
                "packages/design-state/tests"
            ),
            result_summary="472 passed in 207.47s (0:03:27).",
        ),
        ClosureEvidenceArtifact(
            evidence_id="local.ruff.0f1dcc64",
            supports_state=ClosureEvidenceState.IMPLEMENTED,
            description="Retained repository-wide local Ruff receipt.",
            producer_actor_id="codex-authoring-agent",
            created_at="2026-07-26T21:29:12Z",
            artifact_sha256=(
                "80b33f6aa25d98dcd49ec78bb84fd26481eca17de1aef5fe7380c111c7a8686a"
            ),
            repository_path=(
                "docs/engineering/production-closure/evidence/"
                "local.ruff.0f1dcc64.json"
            ),
            source_commit="0f1dcc64ee05af82ff1b9ebd9ae9485cf8894bcd",
            command="uv run ruff check .",
            result_summary="All checks passed.",
        ),
    )


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(
            "docs/engineering/production-closure/scope-closure-ledger.v1.json"
        ),
    )
    parser.add_argument("--scope-start-line", type=int, default=3)
    parser.add_argument(
        "--timestamp",
        default=datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z"),
    )
    return parser.parse_args()


def main() -> None:
    args = _parse_args()
    ledger = build_ledger(
        source_path=args.source,
        scope_start_line=args.scope_start_line,
        timestamp=args.timestamp,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(ledger.model_dump(mode="json"), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    decision = ledger.reconstruct_completion()
    print(
        f"{args.output}: {len(ledger.clauses)} exact clauses, "
        f"{len(decision.incomplete_clause_ids)} incomplete, "
        f"ledger {ledger.ledger_hash}"
    )


if __name__ == "__main__":
    main()
