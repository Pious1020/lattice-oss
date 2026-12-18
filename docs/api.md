# Lattice HTTP API

This is the current local HTTP contract. It distinguishes request acceptance,
terminal completion, geometry, checks, artifacts, and release evidence. An HTTP
202 or a `finished` run is not by itself a geometry or release success.

The native macOS app is the primary client. The browser companion is served at
`/` after all API routes and uses the same API.

## Runtime and exposure

The default bind is literal loopback `127.0.0.1:8000`. Literal loopback may be
token-free. A non-loopback bind fails closed without a strong bearer token;
request `Host` or forwarding headers never change that decision.

| Setting | Default | Meaning |
|---|---:|---|
| `LATTICE_API_BIND_HOST` (alias `LATTICE_API_HOST`) | `127.0.0.1` | Configured bind address |
| `LATTICE_API_BIND_PORT` (alias `LATTICE_API_PORT`) | `8000` | Bind port |
| `LATTICE_API_BEARER_TOKEN` | unset | Required for non-loopback exposure |
| `LATTICE_API_CORS_ORIGINS` | empty | Comma-separated exact origin allowlist |
| `LATTICE_API_SYNC` | unset | Set to `1` only for synchronous test/debug runs |
| `LATTICE_RUNS_INDEX` | `runs/index.json` | Durable job index path |
| `LATTICE_RUNS_DIR` | repository run location | Common run-root override |
| `LATTICE_API_MAX_ACTIVE_WORK` | `4` | Global active-work bound |
| `LATTICE_API_MAX_PENDING_WORK` | `32` | Global pending-work bound |
| `LATTICE_API_GLOBAL_BUCKET_CAPACITY` | `64` | Global admission bucket capacity |
| `LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND` | `8` | Global refill rate |
| `LATTICE_API_PER_CLIENT_BUCKET_CAPACITY` | `8` | Per-client bucket capacity |
| `LATTICE_API_PER_CLIENT_BUCKET_REFILL_PER_SECOND` | `2` | Per-client refill rate |
| `LATTICE_API_MAX_CLIENT_BUCKETS` (alias `LATTICE_API_CLIENT_BUCKET_MAX_ENTRIES`) | `4096` | Bounded client-bucket registry |
| `LATTICE_API_SHUTDOWN_DEADLINE_SECONDS` | `30` | Whole worker-shutdown deadline |
| `LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS` | `5` | Cooperative cancellation window |
| `LATTICE_API_STORE_MAX_BYTES` | `67108864` | Durable store byte bound |
| `LATTICE_API_STORE_MAX_RECORDS` | `10000` | Durable record-count bound |
| `LATTICE_API_STORE_MAX_RECORD_BYTES` | `262144` | Per-record byte bound |
| `LATTICE_API_STORE_MAX_DEPTH` | `16` | JSON nesting bound |
| `LATTICE_API_STORE_MAX_NODES` | `4096` | JSON node bound |
| `LATTICE_API_STORE_MAX_KEY_BYTES` | `256` | JSON key bound |
| `LATTICE_API_STORE_MAX_STRING_BYTES` | `65536` | JSON string bound |
| `LATTICE_API_STORE_MAX_LIST_LIMIT` | `1000` | Maximum records returned by one list operation |
| `LATTICE_API_RETENTION_ENABLED` | `false` | Enable retention mutation |
| `LATTICE_API_RETENTION_DRY_RUN` | `true` | Report retention candidates only |
| `LATTICE_API_RETENTION_MAX_AGE_DAYS` | `30` | Terminal-run age policy |
| `LATTICE_API_RETENTION_MAX_TERMINAL_RUNS` | `1000` | Terminal-run count policy |
| `LATTICE_API_RETENTION_MAX_BYTES` | `10737418240` | Retained-byte policy |
| `LATTICE_RELEASE_ACTOR_TRUST_JSON` | unset | Bounded server-owned trust registry for authenticated release actors |
| `LATTICE_COMPETENCY_ACTOR_TRUST_JSON` | unset | Bounded server-owned trust registry for authenticated competency assessors |
| `LATTICE_COMPETENCY_RUBRIC_TRUST_JSON` | unset | Bounded server-owned registry of accepted competency rubric hashes |

Sensitive mutable responses use `Cache-Control: no-store`. Immutable,
hash-addressed bytes may use a private immutable policy with a SHA-256 ETag.
Error payloads are bounded and do not include filesystem paths or secrets.

## Core endpoints

### GET /health

Returns `{"status":"ok","service":"lattice-api"}`.

### GET /examples

Lists deterministic repository examples that contain a `state_builder.py`.

### POST /autofill

Extracts bounded parameters for `adapter_plate` or
`electronics_enclosure`.

```json
{
  "product_family": "electronics_enclosure",
  "text": "Board size is 85 by 56 mm",
  "input_artifacts": []
}
```

Each optional input artifact has `filename`, `kind`, `content_base64`,
optional `content_type`, and `provenance`. Intake validates count, filename,
suffix/MIME/signature, base64/decoded/aggregate size, hash/provenance, parser
output, secret-like content, and output schema before use.

PDF parsing uses the code constants `AUTOFILL_PDF_TIMEOUT_SECONDS = 15` and
`AUTOFILL_PDF_CPU_SECONDS = 5`. Deterministic mappings still pass the same
intake and secret guard. Other extraction may use optional live generation,
whose active credential is `ZAI_API_KEY`.

### POST /runs

Creates a run and returns HTTP 202 with a `run_id`.

Deterministic example request:

```json
{"example":"camera_mount","inject_break":false}
```

Brief/assistant-style submission:

```json
{
  "brief": {
    "product_family": "adapter_plate",
    "text": "Adapt a 40 mm pattern to a 60 mm pattern",
    "params": {},
    "input_artifacts": [],
    "reference_geometry": []
  }
}
```

Exactly one of `example` or `brief` is required. Omitting or using a
noncanonical `product_family` selects the general advisory/mockup path.
`adapter_plate` and `electronics_enclosure` are the current canonical
identifiers.

### GET /runs

Lists durable run projections. Optional query parameters are `status` and a
bounded `limit`.

### GET /runs/{run_id}

Returns the full durable run record. Important fields include `status`,
`state`, `passed`, `partial`, `tier`, `assumptions`, `parts`,
`refusal`, `error`, parent/generation identifiers, and recovery/checkpoint
metadata. Consumers must not reduce this object to a single finished boolean.
When history has been attempted, the public projection can also contain
`history_status`, `history_branch`, `history_commit`, `history_object_format`,
and `history_error_code`. A `recorded` status binds the complete branch/commit/
format tuple; `conflict` and `unavailable` must not be displayed as recorded
attribution.

### GET /runs/{run_id}/status

Returns the lightweight status projection. Recovery is exposed here through
fields such as `recovery_reason`, `recovery_generation`, resume metadata,
and parent/generation identity. Recovery is automatic durable
startup/checkpoint behavior; there is no separate recovery POST.
The same optional design-history projection fields are present here so polling
clients can learn the terminal history result without loading the full run.

### GET /runs/{run_id}/universal

Returns the exact canonical `UniversalProjectState` from the run's verified,
pinned immutable generation. The response exposes structured requirements,
program, workspace, execution, evidence, and publication state without treating
unsupported checks as passed. It never substitutes a mutable project head. A
run without one uniquely matching project/revision/state hash returns a bounded
not-found or conflict response.

### POST /runs/{run_id}/universal/lifecycle

Synchronously attempts one exact-parent lifecycle checkpoint transition. The
body binds the expected immutable generation, project revision, state hash,
stage, command ID, stage-specific outputs/evidence, and bounded engineering
rationale. Criterion evaluations and remediation records must satisfy their
host-authenticated, exact-content contracts; caller assertions do not grant
completion, physical evidence, or release authority. The route applies a
256 KiB byte limit before JSON parsing.

On success the server commits a new immutable generation before moving the run
pointer. Replaying the same command ID and exact content returns the retained
response; different content, an evicted command ID, or a stale generation,
revision, or state hash fails with `409`. The replay ledger retains the latest
16 command responses. The first privileged host evaluator registry is
atomically pinned per run in an owner-only mode-`0600` store, then reloaded
across fresh API processes. The separately durable run record anchors the
store's exact bytes and filesystem identity. Deployment supplies initial trust
only through bounded `LATTICE_LIFECYCLE_EVALUATOR_KEYS_JSON`; caller input
cannot supply it. An unanchored preseed, mismatched replacement, hard link,
leaf or ancestor symlink, malformed store, or unsafe permission fails closed.

### Verified release authority

The release surface is rooted at
`/runs/{run_id}/universal/release`:

- `GET /status` returns the exact reviewed baseline, effective gate decisions,
  release authority state, immutable authorization/withdrawal origins, and the
  recoverable run-index projection.
- `GET /review` adds the effective and superseded decision receipts.
- `GET /final-signing-context` returns the canonical payload that authorized
  humans must sign.
- `GET /preflight` proves whether all technical and human decision bindings
  permit authorization.
- `POST /decision`, `/authorize`, and `/withdraw` submit authenticated receipts
  or apply the resulting immutable authority transition.

Every mutating body binds `expected_generation`, `expected_revision_id`, and
`expected_state_hash`; stale baselines fail with `409`. The three POST routes
apply a 256 KiB limit before JSON parsing. Caller-provided identities, roles,
or signatures never become trusted by assertion. Release actor keys and
revocations come from the bounded, versioned
`LATTICE_RELEASE_ACTOR_TRUST_JSON` server registry, while the lifecycle
evaluator registry remains a separate trust domain.

`ApprovalGateService` and its immutable audit generations are authority. The
job index is only a public cache: status reads compare-and-swap the complete
projection back to the exact audit and repair interrupted writes. The
`authorization_origin` and `withdrawal_origin` fields expose the exact
generation, parent, normalized SHA-256 state hash, and creation time. A
withdrawn response never presents the prior authorization as active, though
both origins remain available for audit.

### Verified competency authority

The competency surface is rooted at
`/runs/{run_id}/universal/competency`:

- `GET /status?subject_id=...` returns one subject's separate advisory and
  verified competency views, active awards, full withdrawal history, exact
  origins, and projection health.
- `GET /status` without a subject performs bounded discovery from verified
  award audits only; unauthenticated advisory subjects are not enumerated.
- `POST /preflight` returns the canonical level-3 or level-4 award payload,
  authentication payload hash, required scopes, and assessor identities.
- `POST /award` and `/withdraw` publish authenticated immutable records and
  return their exact audit origins.

Every POST body uses the same exact generation/revision/state-hash baseline and
256 KiB pre-parse limit as release authority. Open program assessments remain
advisory and can contribute only through level 2; level-3 and level-4 claims
require verified `CompetencyAwardService` records. Level 4 additionally
requires the service's independent-assessor evidence contract. Withdrawing an
award immediately removes its verified level while preserving the award,
withdrawal, and both origins in history.

Assessor keys/revocations and accepted rubric hashes are independent,
bounded, version-`1.0.0` server registries supplied through
`LATTICE_COMPETENCY_ACTOR_TRUST_JSON` and
`LATTICE_COMPETENCY_RUBRIC_TRUST_JSON`. Conflicting injected and environment
registries fail closed. The run-index competency fields are a one-subject
recoverable projection, never authority; an explicit subject status read
repairs them from the exact immutable audit with a process-safe
compare-and-swap.

### GET /runs/{run_id}/events

Replays the run's currently persisted `events.jsonl` as
`text/event-stream`, emits a close event, and ends. This endpoint does not live
tail. Poll `GET /runs/{run_id}/status` for live completion.

## Inputs and editability

### GET /runs/{run_id}/inputs

Lists verified input artifacts for the pinned finished generation.

### GET /runs/{run_id}/inputs/{name}

Returns one verified input by safe basename after registered hash/provenance
checks.

### GET /runs/{run_id}/edit-targets

Returns discoverable editable scalar targets. This does not change the
iteration contract.

### POST /runs/{run_id}/iterate

Creates a child generation and returns HTTP 202.

```json
{
  "parent_generation": "generation-id",
  "history_branch": "mounting/right",
  "edits": [
    {"entity":"entity-id","field":"dimensions.width","new":45.0}
  ]
}
```

The selected parent must be finished/recoverable. Once that run has verified
Git history, an optional `parent_generation` must be the exact terminal
generation bound by its recorded commit; an older unrecorded generation is
rejected before a child is created. `history_branch` is optional. When it is
present, its current tip must still equal the selected parent's recorded
commit. Without it, iteration advances the parent's branch when that tip is
still current; if the tip has moved, Lattice creates a named
`iteration/<child-run-id>` branch at the parent before recording the child.
Invalid edits or an explicitly selected stale branch also fail before child
admission.

## Git-native design history

History is one separate bare Git repository per project. It is additive to the
run index and immutable `StateStore` generations, which remain execution and
recovery authority. Repositories prefer SHA-256 when the installed Git supports
it and otherwise report an honest SHA-1 fallback. A finished legacy run is
imported lazily only after its pinned generation verifies. Parent history is
recorded first, and independently imported siblings fork from that parent
instead of being serialized by import order. Import also requires one terminal
`DesignRun` whose canonical ID, project, result, and `final_version` bind the
durable API run and selected generation; a valid generation owned by another
run is never relabeled as local history.

A parentless run starts a Git root. The first root may use `main`; if that ref
already belongs to another independent root, Lattice records the new root on a
deterministic `run/<run-id>` branch rather than inventing ancestry from the
ambient tip. A child without either an admitted explicit source commit or its
parent's exact recorded commit remains `parent_history_unavailable` and never
publishes guessed lineage.

History endpoints can return:

- `400` for malformed branch names, object IDs, or query input;
- `404` for an unknown run or branch;
- `409` for stale/differently bound refs, missing or unverifiable commits,
  integrity failures, non-unique merge behavior, or unavailable restore inputs;
  and
- `503` when Git or bounded history storage is unavailable.

The full authored/derived, storage, and integrity contract is in
[Git-native design history](engineering/design-history/GIT_NATIVE_DESIGN_HISTORY.md).
Each history POST body is capped at 1 MiB before JSON parsing or endpoint state
lookup.

### GET /runs/{run_id}/history

Returns the verified project identity, active branch and commit, authored-state
SHA-256, Git object format/OID length, SHA-256 capability, generation, and all
named branch tips. A terminal projection conflict is returned as 409; other
integrity failures are also 409. Git or bounded-storage unavailability is 503
and never changes the run's terminal truth.

### GET /runs/{run_id}/history/log

Returns at most 200 verified commits from the selected `branch` query parameter;
`limit` defaults to 50. Entries retain parent IDs, operation, source generation,
canonical authored-state hash, message, and commit time.

### POST /runs/{run_id}/history/branches

Creates one named design branch at `from_commit`, or at the run's active commit
when omitted:

```json
{"name":"mounting/right","from_commit":"<full-object-id>"}
```

Creation is atomic and the source commit is fully verified before the ref is
published. Repeating creation at the same source tip returns the same branch
idempotently; an existing branch at a different tip returns 409. Ref-count
admission is serialized, and creating a new branch after the 1,024-ref project
limit returns an integrity conflict without publishing it.

### GET /runs/{run_id}/history/compare

Requires `base` and `head` branch query parameters. The response separates
authored changes, derived changes, artifact-pointer changes, and measurement/
evidence changes and includes verified tip IDs and merge bases. It does not
reduce design history to a text diff.

### POST /runs/{run_id}/history/merge-preview

Performs a bounded semantic three-way preview:

```json
{"ours":"main","theirs":"mounting/right"}
```

The branches must be distinct and have exactly one best merge base. The result
contains the base and tips, `clean`, stable-ID conflicts, merged entity IDs, a
canonical authored-state hash when clean, invalidated derived bindings, and
always `requires_regeneration: true`. This route does **not** publish a merge
commit. Different edits to one authored entity and delete/modify pairs remain
explicit conflicts; derived topology and evidence are never guessed through.

### GET /runs/{run_id}/history/commits/{commit_oid}

Verifies the exact commit, tree, manifest, entity blobs, canonical hashes,
artifact/input pointers, project, parents, and object format before returning a
bounded inspection projection. `commit_oid` must be the full lowercase object
ID for that repository's format.

### POST /runs/{run_id}/history/restore

Starts a fresh run and a new named branch from a verified commit:

```json
{"commit":"<full-object-id>","branch":"restore/known-good"}
```

The URL run is the `context_run`: it selects the verified project repository
and object format but need not be the run that originally recorded the commit.
The selected commit may be any fully verified commit in that same repository.
Its manifest and embedded terminal `DesignRun` determine `source_run` and the
source generation. If that source run is retained locally, it must bind the
exact commit, generation, project, terminal result, and input bytes. A fetched
self-contained commit without a retained source run may regenerate only at the
honest `mockup` tier; transport identity never becomes proof of local execution.

The HTTP 202 response keeps the fresh `run_id`, `context_run`, `source_run`,
`source_commit`, project, object format, branch, and
`requires_regeneration: true` distinct. Restore never rewinds or mutates either
historical run. It restores normalized authored intent into a fresh controller
and recomputes geometry, checks, artifacts, evidence, and package output before
recording a new terminal commit. Repeating the exact completed request with the
same `Idempotency-Key` returns the original 202 projection even after its branch
exists. The named branch is not published until regeneration reaches that
verified terminal boundary, so materialization or controller failure leaves it
unused. If the historical state references input artifacts, their exact
retained backing run, generation, entity records, ordinary-file paths, hashes,
and bytes are checked before HTTP 202 and during materialization; missing bytes
return 409 rather than being substituted or silently dropped.

## Explicit remote design-history synchronization

Remote work is human-triggered and provider-neutral. Opening a project,
navigating History, selecting a branch, or restoring app state performs no
network or Git synchronization. Configured peers are unsigned transports, not
trusted collaborators. Received commits pass the complete bounded project,
object-format, canonical-tree, graph, and pointer verifier in isolated staging
before any tracking ref can move. The controlled `file` transport is the
provider-free proof seam; HTTPS and SSH operations require an explicitly
available noninteractive authentication capability.

| Method and path | Contract |
|---|---|
| `GET /runs/{run_id}/history/remotes` | List bounded redacted configurations and last-attempt/success state without contacting a peer. |
| `POST /runs/{run_id}/history/remotes/configure` | Add or replace one validated credential-free remote under an expected configuration revision. |
| `POST /runs/{run_id}/history/remotes/{remote}/remove` | Remove one exact configuration and CAS-delete only its tracking refs. |
| `GET /runs/{run_id}/history/remotes/{remote}/status` | Inspect authoritative local/tracking tips and ahead/behind/divergence without fetching. |
| `GET /runs/{run_id}/history/remotes/{remote}/branches` | List the bounded union of local and admitted tracking branches. |
| `POST /runs/{run_id}/history/remotes/{remote}/fetch` | Start an explicit staged fetch and verified tracking-ref update. |
| `POST /runs/{run_id}/history/remotes/{remote}/publish` | Initially publish one verified local branch only when the remote ref is absent. |
| `POST /runs/{run_id}/history/remotes/{remote}/push` | Start one leased, verified fast-forward push from exact expected tips. |
| `POST /runs/{run_id}/history/remotes/{remote}/pull` | Fetch, then CAS fast-forward only when the local branch is strictly behind; divergence changes no local branch. |
| `POST /runs/{run_id}/history/remotes/{remote}/create-local` | Create a local branch from one exact verified tracking tip. |
| `GET /runs/{run_id}/history/remotes/{remote}/compare` | Compare a local branch with a fetched tracking branch through verified selectors. |
| `POST /runs/{run_id}/history/remotes/{remote}/merge-preview` | Preview authored merge behavior without publishing a merge or derived evidence. |
| `GET /runs/{run_id}/history/remote-operations` | List at most 256 durable operation resources. |
| `GET /runs/{run_id}/history/remote-operations/{operation_id}` | Poll one exact durable operation and its bounded result/error. |
| `POST /runs/{run_id}/history/remote-operations/{operation_id}/cancel` | Request cancellation; read-back still reports success if a leased remote update already landed. |

Every operation-start request carries a bounded `Idempotency-Key`, expected
remote revision, and action-specific branch/tip leases. The first acceptance
returns HTTP 202 with `Idempotent-Replay: false`; an exact retained replay
returns the same operation with `Idempotent-Replay: true`. Reusing a key for a
different contract returns 409. Public errors use the closed safe taxonomy in
[provider-neutral remote synchronization](engineering/design-history/REMOTE_GIT_SYNCHRONIZATION.md);
raw Git diagnostics, paths, credentials, and unredacted URLs never cross this
boundary.

## Results and evidence projections

Each projection remains independent. A finished partial/refusal can expose a
report while geometry projections correctly return a conflict.

### GET /runs/{run_id}/artifacts

Lists registered artifacts whose bytes still match their recorded hashes.

### GET /runs/{run_id}/artifacts/{name}

Returns one safe-basename artifact with an allowed suffix after integrity
verification. This mutable-name projection remains `no-store`.

### GET /runs/{run_id}/artifacts/{name}/sha256/{content_hash}

Returns the same verified artifact with immutable cache headers only when
`content_hash` is the exact lowercase 64-character SHA-256 of the returned
bytes. A malformed or stale hash returns 404; it is never redirected to the
mutable-name projection.

### GET /runs/{run_id}/parts

Separates generated/printed parts from bought/vendor parts and preserves
per-part disposition and artifact facts.

### GET /runs/{run_id}/checks

Returns requirement/check evidence from the pinned generation. Measured facts
come from executed probe results, not declared parameters.

### GET /runs/{run_id}/report

Returns `report.md` as Markdown.

### GET /runs/{run_id}/scene

Returns `scene.json` for the companion viewer.

### GET /runs/{run_id}/package

Returns the registered `package.zip`. Package availability does not establish
physical fit, downstream import, supplier acceptance, load performance, or
human release.

## Assistant protocol v1

Assistant routes are independently capability-gated. Start with
`GET /assistant/capabilities`; unavailable injected capabilities return a
bounded 503 rather than a hidden fallback.

### GET /assistant/capabilities

Reports protocol version, assistant/admission/research/attachment availability,
artifact-download and clarification-resume availability, event vocabulary,
supported modes, active byte/count limits, and whether an explicit `/runs`
history binding exists. API health and assistant readiness are separate: a
healthy keyless API returns `assistant.available: false` with a bounded
`reason_code` instead of accepting a turn and falling back to mock output.

### POST /assistant/attachments

Uploads one bounded attachment body. The query must contain exactly one
`filename`. The injected upload validator determines safe media type/kind and
the response returns a content-addressed attachment reference. No validator
means unavailable.

### POST /assistant/turns

Creates an idempotent durable assistant turn.

```json
{
  "protocol_version": 1,
  "idempotency_key": "request-unique-0001",
  "workspace_id": "workspace-1",
  "conversation_id": "conversation-1",
  "message": "Create a bounded adapter plate",
  "mode": "autopilot",
  "attachments": [],
  "allow_web_search": false
}
```

With `ZAI_API_KEY`, the default API lazily composes the governed coordinator;
without it, a coordinator may still be injected explicitly for a trusted host.
No model or tool call occurs during module import. Reuse of the same idempotency
key and identical request returns a replay; conflicting reuse returns 409.
Acceptance is not completion.

### POST /assistant/turns/{turn_id}/clarifications

Resumes a turn that is durably waiting on one advertised clarification.

```json
{
  "protocol_version": 1,
  "idempotency_key": "clarification-request-0001",
  "clarification_id": "material-choice",
  "answer": "6061-T6 aluminum"
}
```

The clarification ID must have appeared in that turn's
`clarification_required` event. Identical idempotent replay returns 202;
conflicting key reuse, a stale turn state, or an unadvertised clarification
returns 409. Acceptance is recorded as `clarification_submitted` before the
coordinator continues. An unavailable resume capability returns a bounded 503
and does not discard the pending question or answer.

### GET /assistant/turns/{turn_id}

Returns the durable public turn projection and its current terminal/nonterminal
truth.

### GET /assistant/turns/{turn_id}/artifacts/{artifact_id}/sha256/{content_hash}

Downloads a renderable STEP or STL artifact owned by the exact assistant turn.
Before serving bytes, the coordinator and transport verify turn ownership,
artifact ID, requested SHA-256, generation, registered kind/media type,
declared size, actual byte count, and actual content hash. A verified response
uses private immutable caching, an exact hash ETag, and the bound generation
header. Backend filesystem paths are never accepted or returned, and reports
or other non-renderable artifact types are not downloadable through this
route. Artifact availability does not establish physical fit, manufacturing
approval, or human release.

### GET /assistant/turns/{turn_id}/events

Replays durable, turn-bound SSE events. Use either the bounded `after` query
cursor or a matching `Last-Event-ID`; conflicting/foreign cursors fail. This
is separate from run-event replay.

### POST /assistant/turns/{turn_id}/cancel

Requests assistant-turn cancellation. It does not invent a server cancellation
for a separate `POST /runs` submission.

### POST /assistant/search

Performs a capability-gated research search with protocol version, query,
bounded count, optional domain filters/recency, and request ID. Results include
bounded source/citation data. The default search adapter is installed lazily
only when `ZAI_API_KEY` is present; keyless operation is unavailable.

### POST /assistant/read

Reads one public HTTPS URL through an injected research gateway. Target
validation, redirect/DNS rechecks, response bounds, and untrusted-content
marking apply. The default Goal 3 composition intentionally leaves this
capability unavailable because the current provider does not attest the actual
connected peer for every fetch hop.

## Reliable deep research protocol v1

The additive `/research/v1` router is independent of assistant protocol v1.
Start with `GET /research/v1/capabilities`: provider search, public-HTTPS PDF
acquisition, contained PDF parsing, OCR, external-model roles, and each mode are
reported separately. Capability discovery does not make a provider, model,
network, or parser call. A missing `ZAI_API_KEY` disables live search and model
roles without disabling durable replay; PDF modes are operational only when the
host proves the dedicated untrusted-document containment profile. The older
`POST /assistant/read` HTML-reader limitation remains unchanged.

### POST /research/v1/runs

Creates one principal-owned, request-hash-bound durable run and returns `202`.
Unknown fields and implicit permissions fail closed. For example:

```json
{
  "protocol_version": "lattice.research/v1",
  "idempotency_key": "research-request-0001",
  "workspace_id": "workspace-1",
  "mode": "deep_research",
  "question": "What does the current primary documentation establish?",
  "freshness": "current",
  "allow_web_search": true,
  "allow_external_model": true,
  "allow_attachment_content_to_external_model": false,
  "domain_filters": [],
  "known_url": null,
  "attachment": null,
  "budgets": {}
}
```

`quick_search` and `deep_research` require explicit web permission.
`document_read` additionally requires one public HTTPS `known_url`.
`local_attachment` requires canonical base64 PDF bytes plus their SHA-256,
structurally denies web access, and does not send bytes or extracted text to a
model unless both model permission fields explicitly allow it. Client budgets
may lower, but cannot raise, the versioned server ceilings. Reusing an
idempotency key with another canonical request returns `409`.

### GET /research/v1/runs/{run_id}

Returns the durable projection, prompt-suite identity and hashes, reserved/used
budget vectors, worker roles, evidence counters, terminal reason, and report
hash. Acceptance or a nonterminal state is not a successful research result.

### GET /research/v1/runs/{run_id}/events

Returns a bounded page of allowlisted public events after an integer cursor.
Internal evidence excerpts, prompts, provider bodies, parser diagnostics,
paths, credentials, and private reasoning are never replayed.

### POST /research/v1/runs/{run_id}/cancel

Requests bounded cancellation. `canceled` is published only after run-owned
work quiesces; inability to prove quiescence becomes a typed failure. A queued
run can be canceled before worker dispatch. Model-call cancellation terminates
and joins the local HTTP socket owner, but cannot prove that a provider already
accepted no work; an ambiguous call remains fully reserved/consumed rather than
inventing usage.

### POST /research/v1/runs/{run_id}/resume

Resumes only an `interrupted` non-attachment run under the exact captured prompt
suite and a new epoch. Reconnect uses projection/event replay and does not
require resume. Local attachment bytes are intentionally ephemeral, so a
process-interrupted attachment run must be resubmitted.

### GET /research/v1/runs/{run_id}/report

Returns coordinator-rendered Markdown for a terminal run with an ETag bound to
its SHA-256. Only claims admitted by the evidence ledger can appear with
citations; conflicts, gaps, partial work, and limitations remain explicit.

### GET /research/v1/runs/{run_id}/citations

Returns bounded claim/evidence bindings with exact document and extraction
hashes, physical page, page-text hash, chunk hash, normalized excerpt offsets,
excerpt hash, and parser policy. Search snippets alone are discovery metadata,
not document citations.

### GET /research/v1/runs/{run_id}/documents

Returns acquisition identity, canonical remote URL or local attachment ID,
exact byte/extraction hashes, parser identity/version/policy, page count,
retrieval time when remote, and `untrusted` trust state. Same bytes acquired
from distinct authorities remain distinct acquisitions while sharing an
artifact hash.

The complete mode, budget, trust, lifecycle, and citation contract is
[Reliable deep research protocol v1](engineering/research/RELIABLE_DEEP_RESEARCH.md).

## Error semantics

- `400`: malformed/bounded-contract failure.
- `401`: authentication required or invalid.
- `404`: unknown run, turn, input, or artifact.
- `409`: stale generation, unfinished projection, or idempotency conflict.
- `413`: bounded request/upload exceeded.
- `422`: request-model validation error.
- `429`: admission/rate limit; honor bounded retry guidance.
- `503`: required storage, coordinator, validator, research, or other
  capability is unavailable.

Timeout, refusal, unsupported scope, partial result, validation failure,
execution error, and transport error are distinct facts. Clients must surface
the structured result instead of converting any one of them into success.
