# Goal 01 handoff: hardened local API runtime

## Status

`GOAL 01 API SOURCE COMPLETE — GOAL 3 INTEGRATION AUTHORIZED`

All Goal 1-owned source, tests, and deployment guidance are committed. The API
boundary is complete and its focused proofs are green. The integration
sentinel may now adapt the package-side contracts and run the combined gate.

The last exact `apps/api/tests` run stopped on 15 assertions whose underlying
geometry/evidence behavior is outside `apps/api`. They are recorded below
without weakening or deleting them. Goal 3 owns the package-side repair and
the next combined gate. Until that gate is green, this marker must not be read
as a claim that the repository-wide product integration is complete.

No live model, search, or reader provider was called. Provider keys were unset
for verification. The shared checkout's unrelated dirty paths and lockfile
were preserved, and nothing was pushed.

## Delivered runtime

### Exposure and configuration

- One immutable typed `RuntimeConfig` controls listener, authentication, CORS,
  admission, store, shutdown, and retention bounds.
- The default listener is token-free loopback. A literal non-loopback bind
  fails closed without a structurally strong bearer token. Accepted socket
  metadata, not `Host` or forwarding headers, enforces token-free locality.
- Bearer comparison is constant-time; duplicate/count/byte-bounded headers and
  generic errors apply to every mounted route, including SSE and downloads.
- CORS is disabled by default and accepts only configured exact HTTP(S)
  origins. The supported launcher is the single-worker `lattice-api` entry
  point with proxy-derived client metadata disabled.
- Mutable, sensitive, and name-addressed responses are `no-store`. Only
  `/runs/{run_id}/artifacts/{name}/sha256/{content_hash}` receives immutable
  caching after the exact pinned bytes match the URL hash. Public projections
  recursively drop or scrub private paths, ownership fields, secrets, and
  unsafe dictionary keys. Unexpected endpoint or admission-cleanup failures
  return a generic `no-store` 500.

### Admission, persistence, and recovery

- A process-wide scheduler shares active and rate capacity across run work,
  iteration, autofill, assistant turns, attachments, and research. It has hard
  active/pending limits, global and trusted-principal token buckets, a bounded
  fair client queue, stable `429`/`503` envelopes, and `Retry-After`.
- Durable outstanding work survives restart. Recovery occupies normal active
  slots, has bounded progress priority, does not allocate an unbounded memory
  queue, and clears a failed injected recovery source before a later retry.
- `JobStore` reloads mutations under a cross-process lock, preserves atomic
  replace/fsync and epoch fencing, and bounds index bytes, record count, record
  bytes/depth/nodes/keys/strings, and pagination. IDs are exact printable UTF-8
  values of at most 256 bytes; store and scheduler never trim or normalize.
- The file store remains explicitly single-host and the launcher rejects
  multiple Uvicorn workers.

### Finite shutdown

- Shutdown closes admission, cancels queued work, requests cooperative
  cancellation, starts durable fences in parallel, and reserves time for
  unconditional termination, reap, identity verification, and tracker exit.
- Spawned workers cannot outlive the configured API deadline silently. Startup
  allocation, `Process.start`, readiness, and claim races remain explicit
  shutdown survivors until durably resolved; they never hold the lifecycle
  condition across resource construction or process start.
- The worker bootstrap registers supported CPython `fork`, `Popen`, and
  `posix_spawn` descendants over a fixed-frame close-on-exec channel. Parent
  tracking combines those fresh PID/start identities with process groups and
  snapshots, serializes registration I/O, and ignores only monitor-retired
  workers whose whole tree was already proven quiescent.
- A noncooperative worker, rapid fork/setsid/double-fork, stale PID identity,
  shutdown during launch, repeated shutdown, and stale publication are covered.
  Failure to prove quiescence quarantines the run-index lock. Raw native
  process syscalls outside the documented CPython bootstrap are not claimed as
  supported; untrusted CAD stays behind the cad-runner containment boundary.

### Retention

- Automatic retention is disabled by default and is still dry-run unless both
  explicit enable and destructive-mode settings are supplied.
- Planning supports age, terminal-count, and byte ceilings while protecting
  active/recovering work, lineage, approvals, children, and referenced
  artifacts. Safely inspectable protected trees still count toward byte
  pressure, and every fresh or resumed transition revalidates local and
  cross-record protections.
- Deletion uses resolved-root validation, no-follow descriptor-relative walks,
  hardlink/symlink refusal, hash-bound tombstones, resumable state, and an
  append-only ID/hash ledger without personal content. The retention child is
  separately supervised; a survivor or supervisor failure quarantines the API
  process lock.

## Public assistant and research protocol

Protocol version 1 exposes:

- `POST /assistant/turns`
- `GET /assistant/turns/{turn_id}`
- `GET /assistant/turns/{turn_id}/events`
- `POST /assistant/turns/{turn_id}/cancel`
- `POST /assistant/attachments`
- `POST /assistant/search`
- `POST /assistant/read`
- `GET /assistant/capabilities`

Turn requests carry the protocol version, idempotency key, workspace/project
identity, conversation, bounded message, `autopilot` or `advanced` mode,
content-addressed attachment references, explicit web-search permission,
optional bounded engineering settings, and explicit parent generation/version
fields. Root turns send both ancestry fields as null.

SSE replay uses stable event IDs and monotonically increasing sequence numbers.
Clients resume with `Last-Event-ID` or the bounded `after` cursor. The event
vocabulary is `accepted`, `clarification_required`, `planning`,
`tool_started`, `tool_progress`, `tool_finished`, `search_started`,
`search_result`, `citation`, `generation_started`, `artifact_ready`,
`validation`, `completed`, `canceled`, and `failed`.

Attachments are bounded, hashed, content-addressed, and deduplicated. Filename
is display metadata only. Supported safe parser boundaries cover STL, STEP,
PDF, text, JSON, common images, and conservatively validated project packages.
Extracted content is collision-safely delimited as untrusted; storage paths do
not cross the coordinator or HTTP contracts.

The research boundary accepts only bounded HTTPS requests and structured
results. It revalidates public DNS and every redirect, requires connected-peer
attestation per fetched hop, enforces domain/MIME/time/result/content/byte
bounds, and returns extracted text rather than arbitrary HTML. Retrieved text
is explicitly untrusted and citations remain separate from model prose.

## Integration assumptions

### Goal 2 coordinator

The API injects a transport-neutral coordinator with
`launch_turn(CoordinatorTurn, emit)` and bounded `cancel_turn(turn_id)`.
Cancellation must return only when turn-owned publishers are quiescent. Goal
2's landed `start_turn` surface needs a Goal 3 adapter; it must not be passed
directly. Missing coordination remains import-safe and returns a truthful
bounded capability-unavailable response.

### Goal 8 research provider

The injected async provider contract is
`search(query, count, domain_filters, recency, request_id)` and
`read(url, request_id)`. Read results must attest the actual connected peer and
every provider-followed redirect hop. Goal 8's landed synchronous dictionary
provider needs a Goal 3 adapter; it must not bypass this gateway or Router
governance. Tests use deterministic fakes only.

### Goal 9 project packages

The attachment boundary recognizes a `.latticeproject` upload only when its
bounded ZIP root manifest contains the small typed identity/timestamp subset
the API can validate. Richer packages remain `untrusted_archive` until Goal 9
and Goal 3 share a deterministic schema/serializer. The current common-image
contract is PNG/JPEG and does not claim HEIC support.

### Goal 3 sentinel

Goal 3 owns the adapter layer, global measured-wall evidence from actual
geometry, the valid adapter bore layout, unmatched-probe edge reporting, the
shared hardened synchronous-test fixture, and the next exact combined gate.
Do not restore environment-only activation of synchronous execution; tests use
the injected in-process capability installed by `apps/api/tests/conftest.py`.

## Verification

Exact lint gate after the final Goal 1 source commits:

```text
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  LATTICE_MODEL_GOVERNANCE_DIR=/tmp/lattice-goal-01-governance \
  uv run ruff check apps/api
```

Result: exit 0, `All checks passed!`

Focused final proofs were green:

```text
uv run pytest -q \
  apps/api/tests/test_runtime_config.py \
  apps/api/tests/test_admission.py \
  apps/api/tests/test_jobstore_hardening.py

uv run pytest -q \
  apps/api/tests/test_worker_runtime.py \
  apps/api/tests/test_worker_shutdown.py

uv run pytest -q \
  apps/api/tests/test_assistant_transport.py \
  apps/api/tests/test_research_gateway.py \
  apps/api/tests/test_retention.py

uv run pytest -q \
  apps/api/tests/test_server.py \
  apps/api/tests/test_runtime_integration.py \
  apps/api/tests/test_attachment_integration.py \
  apps/api/tests/test_retention_lifecycle.py \
  apps/api/tests/test_autofill_security.py \
  apps/api/tests/test_checkpoint_recovery.py \
  apps/api/tests/test_cp06_input_artifacts.py \
  apps/api/tests/test_cp06_job_recovery.py \
  apps/api/tests/test_iteration_checkpoint_recovery.py \
  apps/api/tests/test_process_kill_recovery.py
```

All commands above ran with the same provider-key unsets and isolated
governance directory as the exact gate. The worker proof finished with 26
passing tests, including 16 finite-shutdown tests. One third-party Starlette
deprecation warning about its current httpx test-client shim remains.

The last exact test command was:

```text
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  LATTICE_MODEL_GOVERNANCE_DIR=/tmp/lattice-goal-01-governance \
  uv run pytest -q apps/api/tests
```

Result: exit 1 with exactly these 15 package-side integration failures; all
other collected API tests passed:

1. `apps/api/tests/test_api.py::test_full_run_roundtrip`
2. `apps/api/tests/test_api.py::test_break_run_repairs_and_finishes`
3. `apps/api/tests/test_api_v3.py::test_report_and_scene_after_run`
4. `apps/api/tests/test_api_v3.py::test_regression_full_run_roundtrip`
5. `apps/api/tests/test_api_v3.py::test_brief_run_success`
6. `apps/api/tests/test_checks_evidence.py::test_checks_endpoint_surfaces_measured_usb_c_opening`
7. `apps/api/tests/test_checks_evidence.py::test_checks_endpoint_surfaces_geometry_derived_failure_on_child`
8. `apps/api/tests/test_cp05_parent_state_iteration.py::test_api_iteration_restores_exact_parent_and_publishes_current_child`
9. `apps/api/tests/test_cp06_browser_lifecycle.py::test_canonical_brief_parent_child_browser_lifecycle`
10. `apps/api/tests/test_cp07_product_contract.py::test_cp07_complete_product_contract`
11. `apps/api/tests/test_hashed_geometry_evidence.py::test_facts_tamper_and_child_cross_resolution_fail_closed`
12. `apps/api/tests/test_reference_geometry_ingestion.py::test_approved_reference_step_is_measured_and_child_owned`
13. `apps/api/tests/test_reference_geometry_ingestion.py::test_stp_suffix_is_an_approved_reference_format`
14. `apps/api/tests/test_reference_geometry_ingestion.py::test_nonidentity_reference_pose_is_measured_and_passes[translated-clear]`
15. `apps/api/tests/test_reference_geometry_ingestion.py::test_nonidentity_reference_pose_is_measured_and_passes[rotated-clear]`

Independent audits found no principled `apps/api` repair for those assertions.
The enclosure/reference cases require global wall-thickness evidence derived
from actual geometry. The adapter example has overlapping bore patterns and
needs a valid package-side layout. Missing scene/package artifacts are
downstream consequences of those truthful validation failures. The assertions
were preserved unchanged.

## Goal 1 commits

```text
060d375 feat(api): bound admission and persistence
89ce2ce feat(api): enforce finite worker shutdown
5dd4d4e feat(api): add assistant and research transport
eb20f93 feat(api): add safe retention planning
3f2f72b feat(api): integrate hardened local runtime
e43c410 docs(api): document hardened runtime
```

The commit containing this file is the Goal 1 integration marker.

## Rollback

Use ordinary revert commits from newest Goal 1 commit to oldest. Stop the
single API launcher before reverting source, then restart through `lattice-api`.
Do not delete the job index, assistant store, run directories, or retention
ledger: durable fencing and versioned records allow the prior runtime to
reconcile them safely.

## Final marker

`GOAL 01 API SOURCE COMPLETE — GOAL 3 INTEGRATION AUTHORIZED`
