# lattice-core integration API

`lattice-core` is the pure-Rust network and process layer shared by the native
desktop applications. It has no AppKit, Metal, Objective-C, HTML, JavaScript,
WebView, or runtime mock implementation. Its public values are owned and
`Send`.

## HTTP client

Construct `LatticeClient` with an HTTP or HTTPS base URL. URLs containing
credentials, a query, or a fragment are rejected. `ClientConfig` bounds connect
and request timeouts and all response bodies. Defaults are 16 MiB for JSON and
reports and 512 MiB for STL/ZIP and other artifact bytes.

Public request methods:

- `health()` and `list_runs()`
- `create_general_run(text, params, input_artifacts)`
- `create_template_run(family, text, params, input_artifacts)`
- `status(run_id)` and `run(run_id)`
- `parts(run_id)`, `artifacts(run_id)`, `checks(run_id)`, and `report(run_id)`
- `artifact_bytes(run_id, name)` and `package_bytes(run_id)`
- `artifact_bytes_by_sha256(run_id, name, sha256)` and
  `immutable_artifact_bytes(run_id, descriptor)`
- `edit_targets(run_id)` and `iterate(run_id, parent_generation, edits)`
- `iterate_on_history_branch(run_id, parent_generation, branch, edits)`
- `history_overview(run_id)` and `history_log(identity, branch, limit)`
- `create_history_branch(identity, name, from_commit)` and
  `history_commit(identity, commit)`
- `compare_history(identity, base, head)` and
  `preview_history_merge(identity, ours, theirs)`
- `restore_history(identity, commit, branch)`

The selector-aware variants `compare_history_selectors` and
`preview_history_merge_selectors` use the closed `HistorySelector` type and
always transmit `base_kind`/`head_kind` or `ours_kind`/`theirs_kind`. Commit
selectors are full lowercase SHA-1/SHA-256 object IDs; branch selectors use the
canonical bounded branch grammar. Restore sends a deterministic
`Idempotency-Key` header so a replay cannot create a second restore.

Remote history is exposed through typed methods for listing/configuring/removing
remotes, branch status, and durable fetch/publish/push/pull operations. Operation
starts return `RemoteOperationAcceptance`, carrying the operation plus the
server's `Idempotent-Replay` result and `Location` when present. Durable
operation listings are bounded to 256 records; remote configurations to 16;
remote branch status and tracking-ref lists to 1,024; and aggregate operation
branch changes to 2,048. Every history call after overview takes the exact
`HistoryRepositoryIdentity`, so run, project, and object format are bound before
the response crosses the client boundary.

Remote responses use closed serde enums for transport, authentication,
capability, branch state, operation action/state, public error code, and sync
outcome. `RemoteOperationRequest` is the typed, idempotency-key-free projection
recorded with an operation, while action-specific start request types retain the
outgoing idempotency key. `RemoteSyncStamp` closes the operation action and
outcome and carries the bounded operation ID, timestamp, and branch count.
Unknown enum spellings, incomplete or extended public operation requests, and
extended sync stamps fail decoding instead of crossing the core boundary. Their
serde spellings remain the API's existing lowercase/snake-case or documented
hyphenated strings, so bridge JSON is unchanged.

General submission always sends this shape to `POST /runs`:

```json
{
  "brief": {
    "text": "the person's brief",
    "params": {},
    "input_artifacts": []
  }
}
```

It deliberately omits `product_family`, `example`, and fault-injection fields.
Only an explicit `TemplateFamily::ElectronicsEnclosure` or
`TemplateFamily::AdapterPlate` adds the corresponding canonical product family.
The client never replaces a brief with an example.

`RunStatusResponse` and `RunRecord` retain server state and terminal truth:
`running`, `recovering`, `finished`, `error`, `passed`, `tier`, `assumptions`,
`partial`, planner `parts`, `refusal`, parent/generation fields, checkpoint and
resume fields, and the structured `error`. Unknown future fields survive in
`extra`; unknown future status strings survive in `RunStatus`.

Both response types also carry the optional design-history projection fields,
including project, branch, commit, object format, authored-state SHA-256,
regeneration state, and error code. A `recorded` projection crosses the client
boundary only with a complete branch/commit/object-format tuple. SHA-1 commits
must be 40 lowercase hexadecimal characters, SHA-256 commits must be 64, and a
recorded terminal projection may not claim that regeneration is still needed.
Status projections may instead report `conflict` or `unavailable` without a
commit.

The history routes return dedicated owned types: `HistoryOverview`,
`HistoryLogResponse`, `HistoryBranch`, `HistoryCommitDetails`,
`HistoryComparison`, `HistoryMergePreview`, and `HistoryRestoreResponse`.
Nested semantic diffs, stable-ID conflicts, artifact/input pointers, and
measurement changes are typed while unknown future response fields remain in
`extra`. Every call validates the URL run, requested or echoed branch, full
object IDs, consistent OID lengths, authored hashes, and endpoint-specific
echoes before returning. Overview additionally requires the active branch tip
to equal the active commit. Merge preview and restore must both echo
`requires_regeneration: true`; restore also keeps the URL `context_run`,
commit-derived `source_run`, source commit, project, object format, and new
branch distinct. The fresh run may not alias either historical run.

Branch names use the API's canonical grammar: one to four lowercase
alphanumeric/hyphen components, each at most 63 characters. History log limits
are locally bounded to `1..=200`. Invalid input is rejected before an HTTP
request.

`status(run_id)` and `run(run_id)` require the response record's `id` to equal
the requested run before returning it to any coordinator, bridge, or details
consumer. A mismatch is a typed `RunIdMismatch`; history fields from that
payload never cross the client boundary.

Run IDs and artifact basenames are validated before URL construction. Every
dynamic component is appended as a URL path segment, so it is percent-encoded
instead of interpreted as a path. Artifact names must be one basename and may
not contain a slash, backslash, NUL, `.` or `..`.

`ClientError` distinguishes:

- `NotFound` for HTTP 404
- `Conflict` for HTTP 409
- `Rejected` for other 4xx responses, including 422 validation errors
- `Server` for 5xx responses
- `Timeout`, separately from other `Transport` failures
- `Decode` from malformed JSON, non-UTF-8 report content, inconsistent response
  identities, or a hash-addressed byte mismatch
- `ResponseTooLarge` from a configured response limit
- local base-URL, run-ID, artifact-name, history-branch, OID, hash, and log-limit
  validation failures

HTTP errors retain FastAPI's structured `detail` envelope. Runtime responses
that use a top-level `error` object are normalized into the same `detail`
projection while remaining available in `extra`; `ApiErrorEnvelope::code()` and
`message()` expose the common stable fields.

`ArtifactList` types the server's `immutable_assets` descriptors. Descriptor
names, hashes, and canonical URLs are bound to the requested run and listed
artifact. Hash-addressed downloads remain subject to the configured artifact
body limit and are SHA-256 checked again in the Rust client before their bytes
are returned. Mutable-name `artifact_bytes` retains its existing exact-byte
behavior.

`GET /runs/{id}/events` is intentionally absent from the live coordination API.
That endpoint replays the current event file and closes; it does not tail a live
run. Status polling is authoritative.

## Assistant client

The assistant transport is independent from `/runs` and remains on HTTP
protocol version 1. `assistant_capabilities_typed()` projects only the bounded
`assistant`, `research`, `attachments`, and `limits` surfaces from
`GET /assistant/capabilities`; provider metadata and unknown backend fields do
not cross the client boundary. Backend health is not assistant readiness.

`assistant_start_turn()` validates the request and returns the server-owned turn
projection after a 202 admission. `assistant_events()` uses the exact
`{turn_id}:{sequence:08}` replay cursor and `Last-Event-ID` contract.
`assistant_cancel_turn()` requests cancellation without inventing a terminal
outcome. `assistant_resume_clarification()` validates the turn,
`clarification_id`, answer, assistant protocol, and idempotency key before
posting to `/assistant/turns/{turn_id}/clarifications`.

Assistant attachments are uploaded only on explicit submission and are bounded
before allocation. The response must echo the content hash, size, media type,
and safe display filename. Renderable assistant artifact downloads are bound to
the exact turn, artifact ID, generation, byte count, and SHA-256 before bytes
are returned. Ordinary text turns carry no implicit `/runs` or Git-history
identity; consumers may create a version only from an explicit run binding or a
verified renderable artifact.

## Run coordinator

Creating `RunCoordinator` is inert. A POST occurs only when the app hands an
explicit `SubmissionCommand` to `submit`.

The existing `SubmissionCommand::Iterate` remains unchanged.
`IterateOnHistoryBranch` is additive and sends the same iteration body with an
explicit `history_branch`; the response must echo that branch, parent run, and
selected parent generation before polling the returned child.

Normal event order is:

```text
Connecting
Submitted { run_id }
Status { running }
Status { finished }
Finished { run, artifacts, parts, checks, report }
```

The default polling interval is one second. A POST is issued exactly once and
is never retried automatically. Transient status GET failures have a bounded,
configurable retry count and emit `TransientRetry`. A server `error` state emits
`Failed` with the actual status projection.

At `finished`, the coordinator fetches the full run and attempts the artifact,
part, check, and report projections concurrently. Each resource result stays
separate in `FinishedRun`. This is important for a finished partial/refusal:
the full run remains a finished result with its `passed`, `partial`, `parts`,
and `refusal` fields even if geometry-resource endpoints correctly return 409.

`RunHandle::cancel_polling()` cancels only local GET polling and emits
`PollingCancelled { run_id }`. It does not send a cancellation request or imply
the server stopped. `RunHandle::run_id()` retains the accepted ID so the UI can
later call `RunCoordinator::reconnect(run_id)`, which performs no POST.

## Backend lifecycle

`BackendManager::start_if_needed()` first calls the configured endpoint's
health route.

- If it is healthy, ownership becomes `External`; `stop` and drop never kill it.
- If the exact local endpoint is absent, the manager discovers a repository
  root by walking upward until both `pyproject.toml` and `apps/api/api/main.py`
  exist. It then starts this exact command from that root:

```text
uv run --extra cad uvicorn api.main:app --host 127.0.0.1 --port 8000
```

- Automatic spawning is limited to the root endpoint at
  `http://127.0.0.1:8000` (or `localhost`). Remote, HTTPS, alternate-port, and
  path-prefixed endpoints can be connected to but are never locally spawned.
- The command inherits the process environment without serializing or logging
  it. The manager never sets `ZAI_API_KEY` or `LATTICE_DEV_UNCONTAINED`.
- Stdout and stderr enter a bounded in-memory ring. Lines containing common
  secret markers are replaced, and long lines are truncated.
- Startup waits for health until a bounded deadline. Early exit or timeout
  terminates and reaps the owned child and returns recent safe diagnostics.
- `stop` is idempotent. Stop and drop kill and reap only the child this manager
  created; they use no broad process search or `pkill`.

An idle API child performs no model call. Model usage begins only when the
client sends a generation POST (`create_general_run`, `create_template_run`, or
the corresponding coordinator submission). Health checks, startup, browsing,
polling, and downloads do not submit generation work.

## App integration example

```rust,no_run
use lattice_core::{
    BackendManager, CoordinatorEvent, LatticeClient, RunCoordinator,
    SubmissionCommand,
};
use serde_json::Map;

#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let client = LatticeClient::new("http://127.0.0.1:8000")?;
    let mut backend = BackendManager::new(client.clone());
    backend.start_if_needed().await?;

    let coordinator = RunCoordinator::new(client);
    let mut handle = coordinator.submit(SubmissionCommand::General {
        text: "Design a compact cable guide".into(),
        params: Map::new(),
        input_artifacts: Vec::new(),
    });

    while let Some(event) = handle.next_event().await {
        match event {
            CoordinatorEvent::Submitted { run_id } => {
                // Persist only this nonsecret ID for reconnect.
                println!("accepted {run_id}");
            }
            CoordinatorEvent::Finished { result } => {
                // Check passed/partial/refusal before offering geometry actions.
                println!("finished: passed={:?}", result.run.passed);
                break;
            }
            CoordinatorEvent::Failed { error, .. } => return Err(error.into()),
            _ => {}
        }
    }

    backend.stop()?;
    Ok(())
}
```

The AppKit layer should run this work on its Tokio/network side and move only
the pure-data events back to the main thread.
