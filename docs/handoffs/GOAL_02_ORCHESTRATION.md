# Goal 02 handoff: universal engineering decision spine

## Status

`GOAL 02 COMPLETE`

Goal 2 is complete in its owned paths. The implementation provides a
transport-neutral, capability-driven engineering turn coordinator; canonical
state and migrations; generalized clarification; verified selective
regeneration; structured DFM/DFA evaluation; durable progress/recovery; seven
independent evidence tiers; and immutable human release decisions.

The integration sentinel remains Goal 3. Metadata compatibility with the
concurrent tool goals is proven here; end-to-end installed-provider execution
through Goal 8 must be proven by Goal 3 and must not bypass Goal 8's runtime.

Baseline when this goal started:

```text
1d228d47ae4851f3d64f2b59573fceba6d5547b0
```

## Owned paths delivered

- `packages/design-state/**`
- `packages/agent-orchestrator/**`
- `packages/generation-loop/**`
- `packages/design-intent/**`
- `packages/dfma/**`
- `docs/engineering/orchestration/**`
- `docs/handoffs/GOAL_02_ORCHESTRATION.md`

No application, root manifest, lockfile, model-router, planner, validator,
CAD-runner, or tool-runtime file was changed by Goal 2. Existing and concurrent
work outside the owned paths was preserved.

## Delivered contracts

### Canonical engineering state

Schema version 2 adds family-neutral conversations, turns, attachments,
requirements, assumptions, questions and answer revisions, components,
features, interfaces, plans, calls, dependency edges, artifacts, measurements,
validation evidence, approvals, waivers, capability states, and generation
records. Older records migrate on read without manufacturing evidence.

Generation snapshots are immutable/hash-bound. Published records retain
ancestry, rerun/reuse provenance, source and interface hashes, tool versions,
validation policy, and current evidence bindings.

### Generalized clarification

Clarification schemas cover hinge, shaft/hub, bracket, enclosure, adapter,
ergonomic shell, fastener, load case, and CAM examples without making those
families the supported-design boundary. Questions record materiality,
provenance, units/options, affected entities/tools, generation, and immutable
answer revisions.

Guided mode blocks material unknowns. Autopilot may use only explicitly safe,
reversible advisory defaults and records them as unconfirmed assumptions.
Advanced mode accepts explicit settings but still rejects contradictions and
unsafe values. Material clarification stops model and tool spend.

### Planning and execution

`AssistantCoordinator` persists intake before planning, exposes start/cancel/
replay/resume/answer operations, discovers a capability-specific bounded tool
set, obtains typed DAG plans only through `model_router.Router`, and executes
only Goal 8 `ToolRuntime` registrations. Planning is limited to eight calls;
repair is bounded; research is hidden unless explicitly enabled.

The coordinator rejects unknown/hidden calls, registry drift, host paths,
malformed or stale runtime results, artifact hash/generation mismatches,
unsupported evidence, and validation references to stale entities. A late
non-cooperative tool result cannot publish after cancellation wins the shared
publication boundary.

### Discovery/provider boundary

The entry-point group is exactly `lattice.cad_tools.v1`. Descriptors are strict,
versioned, deterministically sorted and fingerprinted, structurally validate
their schemas, and carry risk, containment, capability, artifact, evidence,
timeout, cancellation, approval, and retry metadata. Automatic discovery is
restricted by an exact host-owned entry-point allowlist.

- Goal 6's aggregate provider metadata is admitted through a conservative
  compatibility adapter. Its direct execution envelope is not Goal 8's.
- Goal 7's per-tool descriptor/handler entries can supply metadata, but Goal 3
  must register/adapt every handler into Goal 8.
- Goal 8 native descriptors adapt conservatively; absent artifact/evidence
  declarations remain absent rather than being invented.

Goal 3 must make the Goal 2 discovery registry and Goal 8 execution registry
describe the same tool/version/schema set, return the active turn generation
for the whole call lifetime, and obtain approved tool IDs only from a trusted
host boundary.

### Evidence and capability truth

The persisted statuses are `pass`, `fail`, `warning`, `not_applicable`,
`not_evaluated`, `unsupported`, `unavailable`, and `execution_error`. Missing
evidence never passes. Tool success, a file, a declared dimension, model text,
or fallback execution cannot manufacture evidence.

Seven tiers are derived independently for the current immutable generation:
executable geometry, geometry measured, assembly checked, simulation
performed, manufacturing plan generated, physically validated, and human
released. Advancement requires current artifact/measurement/validation/
reference hashes appropriate to that tier.

### Verified partial regeneration

`PartialRegenerationEngine` computes a true downstream dirty closure across
feature, interface, assembly, evidence, policy, and tool-version inputs.
Selective reuse requires complete spec/input/upstream/source/reference/tool/
verifier/policy/evidence/artifact proof. Unproven work reruns.

Reused bytes are copied, not hardlinked, and rehashed around atomic
publication. Lease epochs, worker tokens, fingerprints, attempt directories,
and resumable manifests prevent stale workers or interrupted attempts from
publishing. Assembly, cross-part validation, BOM, scene, and package work can
participate in the same typed DAG.

### DFM/DFA

`packages/dfma` evaluates the material/geometry/tolerance/process/volume/cost
interaction, tolerance stacks, standardization, minimum part count, assembly
simplification, handling, mistake-proofing, serviceability, automation
suitability, and process capability. Findings declare whether they are
deterministic, measurement-backed, heuristic, or require human/process
evidence.

Rules carry concise page-level paraphrases from the supplied 15-page IELM 317
notes and the owner requirements without storing the source document or a
personal path. Missing inputs return `not_evaluated`. The theoretical minimum
part count uses only the three separation questions. Manual assembly efficiency
is calculated only from positive, evidence-referenced handling and insertion
times; no empirical time or threshold is fabricated.

### Approval and release

`ApprovalGateService` records immutable human decisions bound to one verified
generation and canonical state hash. Exact replay is idempotent. A changed
decision requires explicit supersession. Design, manufacturing, supplier, and
physical approvals must all be active before final release can be approved.

Named waivers remain visible but never rewrite evidence, satisfy another gate,
replace physical validation, or authorize release. Legacy in-memory pending
approval helpers remain compatibility APIs only and are not release authority.

## Recovery and observability

Each turn has an fsync'd, hash-chained JSONL event journal with stable cursors.
Only a torn final record may be repaired; complete corruption fails closed.
Restart resumes persisted plans, verifies already-complete calls, and reruns
incomplete/unproven calls. If terminal state committed before its event, resume
publishes a recovery event without rerunning the plan.

Detailed contracts live in:

- `docs/engineering/orchestration/UNIVERSAL_DECISION_SPINE.md`
- `docs/engineering/orchestration/TOOL_PROVIDER_CONTRACT.md`
- `docs/engineering/orchestration/RECOVERY_AND_RELEASE.md`

## Verification

The committed snapshot was exported to a disposable archive because the shared
checkout contained concurrent, uncommitted work in out-of-scope CAD-runner and
validator paths. The fresh archive environment was given the repository's
existing `apps/api` workspace package and its locked FastAPI/httpx test
dependencies so three pre-existing vertical orchestrator tests could collect;
the acceptance commands themselves were then run unchanged. No repository
manifest or lockfile was edited.

Exact lint gate:

```text
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  LATTICE_MODEL_GOVERNANCE_DIR=/tmp/lattice-goal-02-governance \
  uv run ruff check \
  packages/design-state packages/agent-orchestrator \
  packages/generation-loop packages/design-intent packages/dfma
```

Result: exit 0, `All checks passed!`

Exact test gate:

```text
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  LATTICE_MODEL_GOVERNANCE_DIR=/tmp/lattice-goal-02-governance \
  uv run pytest -q \
  packages/design-state packages/agent-orchestrator \
  packages/generation-loop packages/design-intent packages/dfma
```

Result: exit 0, 888 tests collected, progress reached 100%. One third-party
Starlette deprecation warning reported that its FastAPI test-client shim still
uses httpx; it did not affect the gate.

Additional focused proof included approval persistence/replay/supersession,
coordinator planning/cancellation/recovery, event-chain corruption handling,
capability derivation, strict provider discovery, state migration/integrity,
partial regeneration, and direct admission of all 21 Goal 6 descriptors.

No live model calls were made; model-provider keys were unset for acceptance.

## Goal 2 commits

```text
b1c27dd feat(state): model universal engineering turns
e847170 feat(intake): add generalized clarification
e38d4f0 feat(iteration): perform verified partial regeneration
a5c9492 feat(dfma): add cited manufacturing rules
24464e6 feat(approval): persist formal release decisions
9875766 feat(orchestrator): execute capability-driven tool plans
3e73247 test(dfma): avoid cross-package collection collision
```

The commit containing this handoff is the final Goal 2 documentation marker.

## Rollback

Use ordinary revert commits, newest Goal 2 commit to oldest, including the
handoff marker, rather than resetting the shared branch. Published engineering
data remains append-only/versioned; runtime rollback selects an earlier
verified generation or regenerates from its parent and never mutates a
published generation in place.

## Final marker

`GOAL 02 COMPLETE`
