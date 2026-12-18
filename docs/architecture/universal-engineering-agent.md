# Universal mechanical engineering agent

Status: contract v1, schema version 3, provider-free engineering-program,
lifecycle, calculation, capability-acquisition, and native projection slices.
External solvers, laboratories, suppliers, regulators, and human release
authority remain capability/evidence gates.

## Integration baseline

This work starts at
`58fff451134c963b65cbfae120be0810d2f86bb9`
(`origin/pious/universal-code-cad-workbench`), the newest coherent descendant
containing both requested prerequisite lines:

```text
origin/main
e87a0e8539f25d340cd36f1278676cd5272d8721
  └─ experimental generated CAD
     31335d0d3222b0541940a158b7283b66458e13bd
       └─ universal engineering agent
          aa4a21ec259da54378b3500eaf0c20e728c9f9e5
            └─ universal code-first CAD workbench
               58fff451134c963b65cbfae120be0810d2f86bb9
```

The selected tip is authoritative for integration because it is the direct
descendant of the universal-agent tip and adds the complete code-first
workbench series. It is also the head of draft PR 71, so it is explicitly
treated as an unreviewed integration input, not silently represented as
`origin/main` or released product truth.

## System boundary

```mermaid
flowchart LR
  N["Native Swift UI"] --> B["Rust bridge and LatticeClient"]
  B --> A["Lightweight API bootstrap"]
  A --> U["Universal planner"]
  U --> P["EngineeringProgram"]
  P --> S["UniversalDesignSpec"]
  P --> G["DesignGraph"]
  P --> L["15-stage lifecycle engine"]
  L --> R["Research and source facts"]
  L --> C["Unit-safe calculation services"]
  L --> X["Executable CAD and product definition"]
  L --> I["Inspection, test, repair"]
  L --> V["Claim/evidence and release readiness"]
  L --> Q["Capability acquisition and reusable catalog"]
  Q --> L
  S --> D["Immutable StateStore generation"]
  G --> D
  P --> D
  D --> B
```

The Python `UniversalProjectState` model is authoritative. Its generated JSON
Schema lives at `contracts/universal-engineering.v1.schema.json`. Rust and Swift
validate the contract identity and compatible major version while retaining the
complete JSON tree. They do not independently redefine the engineering schema,
so unknown fields survive round trips.

## Canonical EngineeringProgram

Every newly planned universal project embeds a versioned
`lattice.engineering-program@1.0.0`. Legacy sealed documents may omit it so
their bytes and hashes remain compatible. The program owns durable records and
ID views rather than duplicating canonical requirements, tasks, or product
nodes:

| Contract | Durable responsibility |
| --- | --- |
| `EngineeringProgram` | Need, stakeholders, ConOps, boundary, environments, configurations, budgets, risks, decisions, dependency-aware work packages, release boundaries, and authority records |
| `CompetencyGraph` | Task proficiency requirements, demonstrated assessments, limitations, independent evidence for levels 3–4, and exact gaps |
| `RequirementGraph` | Stable references to singular requirements and their allocated graph nodes |
| `AnalysisGraph` | Stable references to analysis tasks/nodes and claims |
| `ProductDefinitionGraph` | Systems/parts/interfaces/parameters/artifacts/configurations by canonical ID |
| `ClaimEvidenceGraph` | Closed truth state, requirement/task dependencies, evidence bindings, applicability fingerprints, freshness, and limitations |
| `CapabilityRegistry` | Version, provenance, tests, demonstrated applicability, security posture, acquisition mode, and limits |
| `EngineeringNotebook` | Concise assumptions, equations, alternatives, decisions, failures, repairs, limitations, usage, and resumable actions |

All records are open and frozen. Unknown fields and future competency kinds
round-trip. Stable IDs are globally checked; all references resolve; propagating
dependency links are acyclic. The checked-in universal JSON Schema is generated
from the Python authority.

The machine-readable competency taxonomy is
`contracts/mechanical-engineering-competencies.v1.json`. It contains 37
executable-method competency definitions covering all 38 declared normative
areas. Allocation consumes stage, method, expected-output, and risk signals;
product-family nouns do not admit or deny work. A level 3 or 4 assessment cannot
be recorded without independent evidence.

## Explicit operating lifecycle

`UniversalLifecycleEngine` advances one immutable revision through all 15
ordered checkpoints:

1. need;
2. stakeholder requirements;
3. concept of operations;
4. system requirements;
5. architecture definition;
6. concept design;
7. preliminary design;
8. detailed design;
9. analysis and simulation;
10. prototype realization;
11. verification;
12. validation;
13. production release;
14. operation and sustainment;
15. retirement and disposal.

Every command is bound to the exact parent revision and state hash. It produces
only one of the five mission outcomes: completed with evidence; acquire a
missing capability; minimum blocking clarification; partial progress with exact
unsupported obligations; or precise refusal. A checkpoint records concise
rationale, equations, assumptions, alternatives, outputs, evidence, resource
usage, blockers, and next stage. It never stores hidden chain-of-thought.

Stage completion is not inferred from a success-looking status. Outputs must be
qualified for the active stage, bound to their current content hashes, and not
consumed by an earlier checkpoint. Every declared exit criterion requires a
versioned evaluation bound to the exact parent revision/state, criterion,
output hashes, evidence hashes, evaluator identity, method, and result.
Unauthenticated, missing, stale, duplicated, or mismatched evaluations fail
closed. A partial checkpoint remains active; its unsupported obligations remain
durable until new content-bound resolution records explicitly close them. The
signed criterion payload includes the exact prior obligation text and the
command's obligation-to-record mapping. Resolution requires a record ID that
has never previously been bound; automatic carry-forward of the same logical
record cannot masquerade as new remediation. A separate host-authenticated
checkpoint seal binds the final status, evaluated parent, raw result/evaluation
hashes, current output/evidence semantic fingerprints, and every obligation
field. Type-aware fingerprints normalize only engine-managed revision and
carry-forward metadata, so a real content change invalidates its dependent
checkpoint while legitimate later lifecycle revisions preserve unchanged
proof.

Lifecycle-only changes advance the root revision, rebind task/workflow
revision identities, and explicitly carry unchanged evidence forward with
dependency, configuration, and applicability fingerprints. They do not
invalidate unrelated geometry or calculations. Dependency changes use the
selective invalidation closure and leave failed/prior revisions intact.

Production release is fail-closed. A mutable lifecycle transition never accepts
or grants release authority. The readiness projection can combine a technically
release-ready boundary with `ApprovalGateService` only after verifying that the
named immutable StateStore generation contains the exact project, revision, and
state hash. It also reconstructs and HMAC-reauthenticates complete criterion
receipt coverage for every completed prerelease checkpoint; a manually assigned
status, missing receipt, altered signature, or unavailable evaluator root
cannot satisfy release. Blank or stripped receipt hashes/parents, cleared
unsupported obligations, stage-ineligible records, and authenticated receipts
whose evaluated record changed also fail closed. There is no caller-supplied
approval Boolean. An embedded authority record is an engineering record, not
self-authenticating release authority. Caller-named physical evidence also
fails closed until a host verifier authenticates its source.

## Calculation services and governed analysis coverage

The provider-free calculation registry supplies versioned receipts for:

- signed collinear force and planar datum-moment balance;
- rectangular Euler–Bernoulli cantilever stress and deflection;
- unconstrained uniform linear thermal expansion;
- Darcy–Weisbach internal-flow pressure loss, including the laminar `64/Re`
  check;
- three-term independent RSS tolerance propagation; and
- independent three-component series reliability.

Inputs preserve original values, text, units, source IDs, significant figures,
and uncertainty while carrying canonical SI values and dimensions. Receipts
bind equations, applicability, assumptions, limitations, sources, propagated
uncertainty, alternate-form/limiting checks, tool version, and input/output
hashes. Absolute temperatures and temperature differences are distinct quantity
kinds: Celsius/Fahrenheit offsets apply only to absolute values, while
temperature deltas use scale alone. Uncertainty intervals must remain within
the complete declared applicability envelope; a nominal in-range value cannot
launder an out-of-range bound. Unit-equivalent cases are tested. These six
methods demonstrate only their declared scope.

The registry separately declares capability-gated or unavailable families for
external structural solvers, dynamics/motion, CFD and coupled thermal-fluid
work, materials/tribology, stochastic optimization, and broad
safety/reliability/business analysis. A missing adapter remains a durable gap;
no solver output is fabricated.

## Governed capability acquisition

The implemented executable acquisition lane is deliberately narrow and safe:
unit-aware declarative calculations evaluated by the existing bounded AST
engine. It provides versioned `CapabilityRequest`, specification, acceptance
case, validation check, failed/accepted candidate, installed package, reload,
resume, and runtime-overlay records.

Admission requires an acceptance suite, an adversarial suite, and an oracle
attestation cryptographically signed by the project store's pinned host trust
root. The HMAC covers the exact acceptance-case hash, authority claims,
independence, and freeze ordering; a caller-minted root cannot be substituted
after store creation. Each validation check retains the exact case and
attestation hashes. Failed candidates and diagnostics remain content-addressed.
Outputs must use canonical SI units, scale, and offset as well as the declared
dimensions. Accepted packages are atomically installed into a project-bound
store, and package content, checks, attestations, signatures, and admission
receipt are revalidated after process restart. A separate host-owned reusable
catalog can publish only accepted `reusable_declarative` packages and import
their exact validation evidence into another isolated project. Revoked,
changed, cross-project-substituted, symlinked, malformed, or hash-mismatched
packages fail closed.

This lane does not execute arbitrary generated Python and does not grant
credentials, network access, filesystem authority, approvals, or release
authority. Existing contained `ToolPluginRegistry` and isolated repository
worktree/PR flows remain the path for code plugins or product patches.

## UniversalDesignSpec

The spec preserves the original request and separates requirements, preferences,
sourced facts, derived values, measurements, assumptions, model proposals, and
verified results. It stores:

- prompt/model/tool/schema identity and input hashes;
- mixed-unit parameters with original text, canonical SI values, bounds,
  approximation and tolerance semantics;
- frames, datums, interfaces, joints, materials/processes, loads, environments,
  failure modes, purchased components, alternatives and decisions;
- authoritative sources, source facts, conflicts and image observations;
- engineering, geometry, inspection, repair and verification tasks;
- artifact hashes, provenance, evidence and release state.

Lifecycle and truth states are closed protocol enums. Engineering nouns,
node/edge types, task types, requirement types, manufacturing processes and
future solver records are open strings. Unknown extensions are preserved.

Release state is fail-closed: mandatory requirements cannot be `verified`,
`approved`, or `released` unless every mandatory criterion has passing evidence.
Completed passing tasks also require evidence. Unsupported or unavailable work
cannot be reported as completed.

## DesignGraph and revisions

Stable node IDs address projects, systems, subsystems, assemblies, parts,
purchased components, interfaces, tasks, analyses, artifacts and future node
types. `contains` edges must be acyclic and a physical node has one containment
parent. All references must resolve.

Change propagation is explicit. A parameter edit:

1. creates a new immutable revision;
2. resolves the parameter's allocated graph node;
3. computes only downstream edges marked `propagates_change` plus explicit task
   dependencies;
4. marks affected nodes/tasks/artifacts stale and clears their evidence;
5. preserves unrelated verified state and the prior revision;
6. records the invalidation reason and affected closure.

Large projects use recursive project → system → subsystem → assembly → part
decomposition. Templates can seed this graph but never decide whether a noun is
supported.

## Planning contract

`lattice.universal-mechanical-engineering-planner@1.0.0` is the versioned lead
planner prompt. Its content hash, model provider/ID, tool contract version and
schema versions are stored on every design. The configured model-router maps the
planning tier to GLM-5.2. Output crosses a strict Pydantic boundary with unknown
fields forbidden, reference validation and one bounded repair attempt before
durable mutation.

The deterministic planner path is an offline intake fixture and provider-failure
fallback. It creates the same canonical state and leaves research, analysis and
verification pending; it does not fabricate provider evidence.

## Research and provenance

Research is a graph task, not a prose-only mode. The governed gateway supplies a
hash-bound `SourceRecord` and one or more `SourceFactRecord`s. Ingestion resumes
the same project, completes the research task with evidence, and detects
different selected values for the same field. Conflicting facts remain visible
and unselected until resolved.

Retrieved documents are untrusted data. Planner instructions explicitly reject
document prompt injection. Sources retain URL/document identity, publisher,
manufacturer, revision, retrieval time/method, MIME type, content hash,
authority rank and exact field references. Purchased-component values remain
unknown until bound to authoritative evidence or user input.

## Multimodal intake

The vision adapter accepts only bounded PNG/JPEG attachments, calls the dedicated
configured `glm-5v-turbo` route with an absolute deadline and durable budget, and
validates a strict JSON response. Each observation binds to the exact image
SHA-256, pixel dimensions, provider/model, uncertainty and occlusion. Raw bytes
are passed only to the bounded provider call; they are never placed in universal
JSON, prompts, audit records or ledger records.

An unscaled image can produce shapes, visible interfaces, labels, patterns and
relative relationships. The schema rejects exact physical-dimension claims
without scale.

## Geometry, inspection, repair and verification

The existing assembly composer and generated-CAD runtime remain the executable
geometry engine. A universal general request goes through real composition;
STEP/STL and other outputs are hash-bound back to graph nodes and geometry tasks.
Generated-code source admission, containment checks, deterministic caching and
the explicit local `LATTICE_DEV_UNCONTAINED=1` escape hatch are unchanged.

Composer inspection can establish artifact existence, topology/bounds metadata
and warnings. It is deliberately recorded as inspection, not engineering
verification. The bounded generation loop preserves failed attempts and repair
diagnostics. Strength, safety, manufacturability, interface fit and motion stay
pending/unsupported until a corresponding solver, test or review produces
criterion-specific evidence.

## Native runtime and UI

The app-owned process launches `uv run --package lattice-api lattice-api`, the
workspace's authoritative package and console entry point. The lightweight ASGI
bootstrap serves health and a truthful loading/degraded capability document
before optional CAD, VTK, solver or provider imports finish. It then hands
requests to the fully initialized FastAPI lifespan. Startup failures produce a
bounded terminal reason instead of an indefinite connecting state.

`BackendManager` retains its existing configurable deadline, retry/backoff,
endpoint-change cancellation, external-server detection and process-tree
ownership checks. Only the exact process tree started and still owned by the app
is terminated.

Every primary intake path persists the exact `UniversalProjectState` in an
immutable StateStore generation and pins that generation on the run. `GET
/runs/{id}/universal` verifies the pinned generation and selects exactly one
matching project/revision/state hash; it never substitutes a mutable head.
Lifecycle `POST` commands bind the generation, revision, state hash, and command
ID. The synchronous result commits a new generation before advancing the run
pointer, rejects stale parents with `409`, and retains a bounded 16-command
replay ledger so restart/idempotent replay does not rerun a transition. The API
host injects the evaluator trust registry separately from the request; its
32-byte signing keys never cross the public command schema, and the default
registry is empty. Deployment can provide the bounded exact registry through
`LATTICE_LIFECYCLE_EVALUATOR_KEYS_JSON`; tests may inject the same privileged
in-process seam. On first privileged use, each run atomically pins the exact
registry in a bounded, owner-only mode-`0600` store and anchors its content and
filesystem identity in the separately durable run record. Fresh processes load
that same registry; a preseeded or unanchored store, later injected
replacement, concurrent later writer, hard link, leaf or ancestor symlink,
malformed store, or permission change fails closed. Iteration intake does not
yet branch or inherit the parent universal project; that remains an explicit
limitation.

The Rust coordinator fetches `/runs/{id}/universal` alongside artifacts, checks
and reports. The bridge preserves the document as sanitized JSON. Swift stores
it in `WorkspaceStore`. Typed bounded projections expose the current need,
hierarchy, lifecycle revision/checkpoint progress, work packages, requirement
and analysis graphs, claim/evidence freshness, stale records and invalidations,
competency gaps, installed/missing capabilities, acquisition requests,
limitations, risks, configurations, release boundaries, and recent notebook
actions. The complete sanitized JSON remains available so capped projections do
not discard source truth. The checked-in screenshot is explicitly a
deterministic fixture, not a live backend result or release proof.
`research.search` is translated from the canonical capability surface rather
than the unrelated assistant event flag.

## Legacy migration and compatibility

Schema migration v2 → v3 makes product family optional/open and preserves a
legacy family as `legacy_metadata.product_family` with migration provenance.
Unknown legacy fields survive because entity and universal contract models allow
extensions. Existing enclosure/adapter templates and measured pipelines remain
available as optional accelerators. New intake never requires their selector.

`engineering_program` is an additive optional field under universal contract
major 1, so this work does not bump global entity schema 3 or generation schema
2. New planner output always materializes it. Hashing omits the absent optional
field for old sealed documents; revision snapshots use the explicit
`universal-project-state-core-snapshot-v1` non-circular scope. New authoritative
changes use `commit_revision`, which rejects same-revision content changes and
requires a unique linear parent on the same branch.

No migration deletes source projects or artifacts. Roll back code by reverting
the universal commits in reverse order. Keep schema-v3 documents intact: older
code may ignore the new entity type, but must not rewrite it as a legacy family.
If runtime rollout must be disabled, route new work through the legacy API while
retaining universal documents for a future compatible reader.

For recovery, verify the pinned immutable universal generation and its manifest
before selecting the unique project/revision/state hash. A mutable project head
is never sufficient recovery evidence. If a crash occurs after generation
commit but before the run pointer update, adopt only a verified direct
descendant of the durable pointer; otherwise restore the pinned head and replay
the idempotent command.

## Extension points and current limits

New solvers register task/method strings, accepted inputs, evidence output and
verification criteria; no schema enum release is required. Component libraries
add purchased-component/source records rather than family classifiers.

The contract represents FEA, CFD, fatigue, tolerance stack, kinematics and
physical testing, but this change does not pretend every optional solver exists.
Live research/vision tests require configured providers. CAD import remains
limited to formats already admitted by the runtime. Mockup-tier geometry is not
release evidence.

Provider-free tests demonstrate software contracts, six bounded calculations,
declarative capability acquisition/reload/cross-project reuse, dependency-aware
cache reuse, immutable lifecycle transitions, and generated benchmark
scorecards. They do not demonstrate a generally competent mechanical engineer,
live provider quality, external-solver validation, supplier acceptance,
laboratory correlation, regulatory approval, manufacturing acceptance, or
physical product safety. Those remain explicit capability, specialist, and
evidence gaps.
