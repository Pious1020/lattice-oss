# Universal mechanical engineer validation

Status: provider-free software-contract evidence for an experimental bounded
engineering operating system. This document does not claim general mechanical
engineering competence, live-model quality, external-solver verification,
physical validation, manufacturing acceptance, regulatory approval, or release.

## Baseline and ancestry

The implementation branch is `pious/universal-mechanical-engineer`. It starts
from:

```text
58fff451134c963b65cbfae120be0810d2f86bb9
```

That commit is the head of
`origin/pious/universal-code-cad-workbench` and draft PR 71. It is the newest
inspected direct descendant containing both prerequisite lines:

```text
origin/main e87a0e8539f25d340cd36f1278676cd5272d8721
  -> generated CAD 31335d0d3222b0541940a158b7283b66458e13bd
  -> universal agent aa4a21ec259da54378b3500eaf0c20e728c9f9e5
  -> code-first workbench 58fff451134c963b65cbfae120be0810d2f86bb9
```

The baseline is therefore an explicit unreviewed stacked integration input, not
silently represented as `origin/main`. The status manifest binds the final
runtime commit and `status_tool.py check` verifies that documentation-only
descendants contain no later runtime change.

The frozen status-relevant runtime anchor for this delivery is:

```text
801545f3f51ead99272dadadf59b781097cf404f
```

## Evidence classes

| Class | Evidence in this change | What it does not prove |
| --- | --- | --- |
| Implemented contract | Canonical open state, 15-stage lifecycle, calculation and acquisition services, immutable API, native projections | Correct engineering decisions for arbitrary products |
| Provider-free demonstration | Deterministic planner fallback, calculations, failed/repaired capability, restart/resume, compositional benchmark | Live provider quality, external solver availability, physical reality |
| Live demonstration | None added | Provider accuracy, latency, availability, or cost |
| External-solver evidence | None added | FEA/CFD convergence, correlation, or model validity |
| Physical/downstream evidence | None added | Fit, strength, safety, manufacturing, inspection, supplier, regulatory, or laboratory acceptance |
| Release authority | None added | Human final release; embedded records and caller flags are non-authoritative |

## Implemented bounded system

The checked-in runtime provides:

- a versioned `EngineeringProgram` plus competency, requirement, analysis,
  product-definition, claim/evidence, capability, and notebook graphs;
- stable IDs, immutable revisions, selective invalidation, current evidence
  carry-forward, and lossless open fields;
- 15 ordered lifecycle checkpoints with exact-parent commands, stage-qualified
  current record hashes, authenticated criterion evaluations, durable
  remediation obligations and mappings, never-before-bound remediation record
  IDs, type-aware current-record fingerprints, host-authenticated completion
  seals, and five truthful outcomes;
- release readiness tied to the exact verified StateStore generation and
  `ApprovalGateService`, with every completed prerelease criterion receipt
  reconstructed and reauthenticated and no caller approval Boolean;
- six narrow unit-safe calculation services with applicability, uncertainty,
  alternate checks, provenance, and hashes;
- a bounded declarative capability-acquisition lane with retained failures,
  host-root-signed frozen oracle evidence, atomic project installation,
  restart revalidation, resumption, and controlled cross-project reuse;
- exact pinned universal generations on all primary intake paths, verified
  reads, exact-parent lifecycle mutation, and a bounded idempotent replay
  ledger, plus an atomically pinned mode-`0600` evaluator registry that survives
  a fresh process; and
- typed, capped native projections while preserving the complete sanitized
  universal JSON.

The complete normative coverage and counterexamples are in
`universal-mechanical-coverage.md`. No competency receives level 3 or 4 from
this change.

## Provider-free sample

Run:

```bash
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run --no-sync python \
  examples/universal-engineering-programs/provider_free_demo.py
```

One retained run produced:

- rectangular cantilever root stress:
  `333333333.3333334 Pa`, uncertainty `4498192.685780662 Pa`;
- tip deflection: `0.008695652173913044 m`, uncertainty
  `0.00015812014950739131 m`;
- passing section-property and energy/curvature alternate formulations;
- deterministic calculation receipt
  `fad400de9eb4b0319546def574faf7002fe5ed0e303e0d85359e5b1561488b4b`;
- a retained failing `force * area` candidate;
- a host-root-signed accepted `force / area` declarative package;
- restart/reload state `resuming`;
- held-out imperial-case stress `13789514.586336723 Pa`; and
- 15 lifecycle checkpoints and 22 current competency gaps.

Package/candidate hashes depend on the temporary project store and are not
treated as stable product identifiers. The sample intentionally leaves the
`need` checkpoint active with zero completed stages because it supplies no
host-authenticated semantic criterion evaluator. It performs no network,
provider, external-solver, generated-code, physical, supplier, regulator, or
release action.

## Compositional benchmark

The repository-readable development-held-out corpus is generated from 13
engineering factor axes, not product-family nouns:

- 14 frozen cases;
- 13 required metamorphic relations;
- 11 scored competency dimensions;
- manifest SHA-256
  `d5ea46ea05218a3000d3046eee64f615a304e79cf1f3939e9082243e3061efe3`;
  and
- individually pinned oracle files opened by the scorer only after candidate
  finalization.

The scorecard preserves `pass`, `fail`, `unsupported`, and `not_evaluated` for
each competency and has no global “engineer score.” Because candidate evidence
groups are descriptive strings rather than externally authenticated evidence,
the provider-free scorer hard-caps demonstrated level at 2. A counterexample
with many fabricated independence labels over one shared source/artifact
remains level 2.

This corpus checks software truth and metamorphic behavior. It is not a
representative physical mechanism, molded product, machine, aircraft
subsystem, MBD package, or correlated solver/test program, and it does not
satisfy the mission's future level-3/4 evaluation requirements.

## Native fixture

The native screenshot is:

`apps/macos/proof/ume-engineering-program/native-engineering-program-fixture.png`

Visual inspection confirmed that the deterministic fixture renders bounded
need, lifecycle, work-package, evidence, competency, capability/acquisition,
risk, configuration, release, invalidation, and notebook projections without
layout clipping in the captured state. Both the UI and proof README label it as
a fixture. Its displayed “released” example value tests projection fidelity; it
is not a backend release decision or evidence that the fixture itself is
release-ready.

## Independent security and truth review

Adversarial review found and the implementation corrected:

- Celsius/Fahrenheit offset use for temperature differences;
- uncertainty intervals that crossed a service applicability boundary;
- dimensionally compatible but noncanonical acquired output units/scales;
- caller-created capability admission and cross-store receipts;
- caller-fabricated independent-oracle attestations;
- altered acceptance cases under otherwise valid attestations;
- static outputs reused to falsely advance all lifecycle stages;
- partial checkpoints that could never be retried;
- partial retries that erased unresolved work without new resolution evidence;
- caller-added unsigned obligation-resolution mappings;
- carried-forward copies of an already-bound evidence ID presented as new
  remediation;
- caller-self-certified exit-criterion semantics;
- manually completed prerelease statuses without authenticated criterion
  receipts;
- authenticated old receipts reused after their evaluated record changed;
- blank/stripped persisted evaluation, result, or evaluated-parent bindings;
- cleared unresolved obligations and forged final checkpoint status;
- evaluator authority lost across a fresh API process;
- preseeded, replaced, hard-linked, or ancestor-symlinked evaluator stores;
- lifecycle request bodies parsed without a route-specific byte ceiling;
- raw caller IDs promoted as physical evidence;
- vacuous release with no mandatory requirement/claim coverage;
- partial prerelease checkpoints incorrectly counted as release-satisfied;
- embedded/caller release authority substituted for the external approval
  service; and
- unauthenticated benchmark evidence labels awarding level 3 or 4.

The final lifecycle/capability contracts use host-pinned trust roots,
exact-content signatures, immutable parent bindings, and negative tests for
caller roots, tampering, stale records, missing evidence, disappeared
obligations, unsigned resolution maps, carried-record replay, status-only
completion, altered or incomplete persisted receipts, stale semantic records,
cleared obligations, trust-store replacement/symlinks, and command replay.

## Validation record

Provider and model keys were removed for provider-free commands. Every Python
command in the table used this exact shell prefix:
`env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY -u GEMINI_API_KEY
-u GOOGLE_API_KEY -u GROQ_API_KEY -u MISTRAL_API_KEY -u
LATTICE_LIFECYCLE_EVALUATOR_KEYS_JSON`. The table shows the command following
that shared prefix. The final gate set and exact results are recorded here and
in the generated product proof report. The retained platform results include:

| Command | Result |
| --- | --- |
| `uv run pytest -q -o addopts='' packages/agent-orchestrator/tests` | 1,130 passed, 44 dependency deprecation/future warnings in 1,094.00s |
| `uv run pytest -q -o addopts='' packages/agent-orchestrator/tests/test_engineering_lifecycle.py packages/agent-orchestrator/tests/test_calculation_services.py packages/agent-orchestrator/tests/test_capability_acquisition.py packages/agent-orchestrator/tests/test_provider_free_demo.py` | 41 passed |
| `uv run --package lattice-api pytest -q -o addopts='' apps/api/tests/test_universal_lifecycle_api.py apps/api/tests/test_universal_reconciliation.py apps/api/tests/test_api.py apps/api/tests/test_api_v3.py::test_brief_run_success apps/api/tests/test_checkpoint_recovery.py::test_lifespan_reconciles_terminal_generation_without_rerunning` | 15 passed, 1 Starlette deprecation warning |
| `uv run pytest -q -o addopts='' packages/design-state/tests` | 449 passed |
| `uv run pytest -q -o addopts='' packages/design-planner/tests` | 54 passed |
| `uv run pytest -q -o addopts='' packages/common/tests/test_product_status.py packages/common/tests/test_product_claim_hygiene.py` | 16 passed in 80.54s |
| `python3 docs/status/status_tool.py check` | product status and proof report are current |
| `uv run --package lattice-api pytest -q -o addopts='' --confcutdir=packages/evals/tests packages/evals/tests` | 153 passed in 258.76s |
| `cargo test -p lattice-core --no-fail-fast` in `apps/macos` | passed (73 tests) |
| `cargo test -p lattice-swift-bridge --test assistant_vertical_smoke --no-fail-fast` in `apps/macos` | 1 passed |
| `cargo fmt --all -- --check` in `apps/macos` | passed |
| `apps/macos/scripts/test-swift.sh` | passed, including state fixtures and linked Metal viewport smoke |
| `node --check apps/web/app.js apps/web/hero.js` | passed |

Python packages are run as separate package test directories. A monolithic
`uv run pytest -q` still cannot collect this repository because one pair of
same-basename test modules collides:

- design-state/planner `test_engineering_program.py`.

(The cad-ir/engineering-workspaces `test_repair.py` collision was resolved by
renaming `packages/engineering-workspaces/tests/test_repair.py` to
`test_repair_state_machine.py`, since the CI `cad-integration` lane collects
both packages' tests in a single pytest invocation and needs the basenames
to be unique.)

`--import-mode=importlib` avoids the remaining collision but breaks the
packages that intentionally import local test helpers in
engineering-workspaces, recipe-library, and research-tools. Separate package
invocations exercise the same suites without changing repository test
topology.

During the parallel package pass, one valid CadQuery recipe exceeded its fixed
five-second wall deadline while multiple CAD suites saturated the host. The
failure was retained; the complete recipe-library package passed immediately
when rerun in isolation. The product-status tests also failed before the
runtime anchor/API route inventory was refreshed, as designed, and pass only
after the final anchor is generated.

After the final refresh, one common-suite run observed Git's temporary
same-timestamp stat-cache state in the existing CRLF attribute-normalization
fixture (`15 passed, 1 failed`). The exact isolated test passed immediately,
and the complete two-file status/hygiene suite then passed `16/16` without a
source change.

One earlier full agent-package run was intentionally interrupted at `499
passed` after independent review found a new stale-receipt release defect in
that superseded runtime. The defect was fixed before the complete final
`1,130/1,130` run above.

## Known limitations and future proof

- The deterministic planner is an offline fallback; no live planning breadth
  or quality is asserted.
- Iteration intake does not yet inherit/branch the parent universal project.
- A trusted lifecycle evaluator registry requires privileged host injection on
  its first use for each run, supported through bounded
  `LATTICE_LIFECYCLE_EVALUATOR_KEYS_JSON`. The pinned and durably bound registry
  then survives process restarts; public requests cannot provision or rotate
  it. A crash after first file publication but before durable anchoring requires
  the same privileged registry to re-anchor it.
- The six formulas and one acquired axial-stress formula cover only their
  declared models.
- External structural, nonlinear, dynamics, fatigue, thermal/CFD, materials,
  tribology, optimization, broad safety/reliability, and business services are
  absent or capability-gated.
- No standards pack supplies jurisdictional interpretation or specialist
  authority.
- Generated CAD and kernel inspection are digital artifacts, not physical
  verification.
- No laboratory, CMM/scan, supplier, manufacturing, regulatory, or field
  evidence was authenticated.
- No production release is possible from the provider-free demo.
- The benchmark is repository-readable and development-held-out, not secret or
  independently administered.
- The screenshot is a deterministic projection fixture, not a recorded live
  engineering session.

Level 3 requires representative real engineering artifacts with independent
evidence. Level 4 additionally requires independent validation of review,
method-establishment, and teaching performance. Neither level is awarded here.

## Rollout, recovery, and rollback

Rollout is additive and experimental. Preserve the feature's default-off
boundaries for recipes/generated work, keep provider and solver adapters
capability-gated, and enable universal lifecycle consumers only when they can
retain exact generation/revision/state identity and evaluator trust roots.

Recovery verifies the pinned immutable generation and manifest, selects one
exact project/revision/state hash, and accepts a crash-orphan generation only
when it is a verified direct descendant of the durable pointer. Otherwise,
restore the pinned generation and replay the exact idempotent command. Package
reload revalidates candidate, acceptance-case, check, oracle signature,
admission, and installed-package hashes. Lifecycle recovery loads the
first-writer evaluator registry from its owner-only store and rejects altered
permissions, hard links, leaf or ancestor symlinks, malformed content, a
conflicting injected registry, or a content/filesystem identity that differs
from the durable run binding.

Rollback reverts the universal runtime commits in reverse order while retaining
schema-v3 documents and immutable generations. Older readers may ignore the
additive `engineering_program`, but must not rewrite it into a legacy
product-family record. A runtime rollback may route new intake through the
legacy API while preserving universal documents for a compatible future
reader.
