# Local API runtime

The supported launcher is the `lattice-api` console entry point. It reads one
immutable configuration, binds the validated address, starts exactly one API
worker, and disables proxy-derived client metadata:

```sh
uv run --project apps/api lattice-api
```

Direct `uvicorn api.main:app --host ...` commands are unsupported deployment
paths. As defense in depth, a token-free configuration rejects requests whose
accepted socket reports a literal non-loopback address, even when `Host` or
forwarding headers claim loopback. The file-backed job and assistant stores are
single-host services, not distributed databases; do not configure multiple
Uvicorn workers over one index. Synchronous execution is available only through
an in-process test capability; setting the legacy test environment switch does
not enable it in the deployed runtime.

## Exposure and authentication

The default listener is `127.0.0.1:8000`. It is token-free so the native app can
connect without secret provisioning. The authorization decision uses only the
configured bind address. `Host`, `Forwarded`, `X-Forwarded-For`, and
`X-Real-IP` never establish locality.

| Variable | Default | Purpose |
| --- | --- | --- |
| `LATTICE_API_BIND_HOST` | `127.0.0.1` | Listener address |
| `LATTICE_API_BIND_PORT` | `8000` | Listener port |
| `LATTICE_API_BEARER_TOKEN` | unset | Strong bearer token; required for every non-loopback bind |
| `LATTICE_API_CORS_ORIGINS` | unset | Comma-separated exact HTTP(S) origins |

`LATTICE_API_HOST` and `LATTICE_API_PORT` remain compatibility aliases. A
conflicting canonical and compatibility value fails startup. Setting a bearer
token on loopback intentionally enables authentication there too.

For explicit network exposure, provision a random token through the service
environment and then set the bind address. Never put the token in source,
command history, URLs, logs, or native-app artifacts. A reverse proxy may add
TLS, but it does not replace API bearer authentication and forwarding headers
remain untrusted. CORS is disabled unless exact origins are configured; wildcard
credentialed origins are rejected. A browser preflight is answered without a
bearer token only when its single `Origin` and requested method exactly match
the configured policy. Header-count, byte, and duplicate-authorization bounds
still apply to preflights.

Every endpoint shares this policy, including SSE, downloads, autofill,
assistant turns, attachment uploads, and research. Mutable, sensitive, and
name-addressed responses use `Cache-Control: no-store`; this includes legacy
artifact, input, package, report, and scene URLs. Only
`/runs/{run_id}/artifacts/{name}/sha256/{content_hash}` is immutable: the hash
is part of the URL and must match the exact pinned bytes before the response
receives a private one-year immutable policy and SHA-256 ETag. The API reads
and hashes the exact pinned bytes it serves, never reopens a verified pathname,
and rejects immutable responses larger than 64 MiB. Unexpected endpoint
exceptions are rendered as generic no-store errors. Public records and
assistant events reject filesystem-path tokens and do not contain local paths,
worker ownership fields, attachment storage paths, or secrets.

## Capacity and shutdown

Admission is process-wide. Run creation, iteration, assistant turns, autofill,
research, and attachment validation share the same active capacity and rate
limits. New run work also uses a bounded per-client fair pending queue.
Coordinator-owned operations do not jump a queued or recovering run. Stable
overload responses use HTTP 429 or 503 with `Retry-After`; health and status
reads do not enter the work queue.

| Variable | Default |
| --- | ---: |
| `LATTICE_API_MAX_ACTIVE_WORK` | `4` |
| `LATTICE_API_MAX_PENDING_WORK` | `32` |
| `LATTICE_API_GLOBAL_BUCKET_CAPACITY` | `64` |
| `LATTICE_API_GLOBAL_BUCKET_REFILL_PER_SECOND` | `8` |
| `LATTICE_API_PER_CLIENT_BUCKET_CAPACITY` | `8` |
| `LATTICE_API_PER_CLIENT_BUCKET_REFILL_PER_SECOND` | `2` |
| `LATTICE_API_SHUTDOWN_DEADLINE_SECONDS` | `30` |
| `LATTICE_API_SHUTDOWN_COOPERATIVE_GRACE_SECONDS` | `5` |

Shutdown closes admission, cancels queued work, requests cooperative
cancellation, fences every active worker epoch, and terminates registered
managed descendants before releasing the run-index lock. The child bootstrap
registers supported CPython `fork`, `Popen`, and `posix_spawn` descendants over
a close-on-exec ownership channel before combining those identities with
process-group and process-snapshot discovery. A registration or discovery
failure is a shutdown-verification failure and quarantines the lock. Managed
targets must not bypass that bootstrap with raw native process syscalls;
untrusted CAD remains the responsibility of the cad-runner containment
boundary. Store fencing and injected assistant cancellation cannot extend the
configured process deadline.
Interrupted durable runs and assistant turns are truthfully reconciled on the
next start. Recovery occupies only active slots and receives bounded priority
without starving normal per-client round-robin work or building an unbounded
recovery queue. If cleanup cannot
prove every publisher quiescent, the process lock is quarantined until process
exit instead of allowing a second in-process runtime to start over unsafe work.
Durable run IDs are exact printable values of at most 256 UTF-8 bytes; neither
the store nor recovery scheduler trims or otherwise normalizes them. A failed
retention-child supervisor also quarantines the process lock because that child
may still mutate the same index or run tree.

## Assistant and research integration

The versioned assistant surface is rooted at `/assistant`:

- `POST /assistant/turns`
- `GET /assistant/turns/{turn_id}`
- `GET /assistant/turns/{turn_id}/events`
- `POST /assistant/turns/{turn_id}/cancel`
- `POST /assistant/search`
- `POST /assistant/read`
- `GET /assistant/capabilities`
- `POST /assistant/attachments`

`GET .../events` replays stable event IDs and then tails until a terminal event.
Clients reconnect with `Last-Event-ID` or the bounded `after` cursor.

Protocol-v1 turn requests contain `protocol_version`, `idempotency_key`, a
workspace or project identifier, `conversation_id`, `message`, `mode`, bounded
content-addressed attachment references, `allow_web_search`, optional explicit
engineering settings, and explicit parent generation/version fields. The event
vocabulary is `accepted`, `clarification_required`, `planning`, `tool_started`,
`tool_progress`, `tool_finished`, `search_started`, `search_result`, `citation`,
`generation_started`, `artifact_ready`, `validation`, `completed`, `canceled`,
and `failed`. Every event has a stable event ID, turn ID, sequence, creation
time, and bounded public data.

Protocol v1 requires both ancestry keys to be present. Root turns send
`parent_generation: null` and `parent_version: null`; descendant turns send both
bounded identifiers. Admission rate buckets use a trusted server-side principal
(an opaque direct-ASGI-peer hash by default), never caller-selected workspace or
project identifiers and never forwarding headers.

The API owns transport, validation, admission, and persistence only. It accepts
an `AssistantCoordinator` through `configure_assistant_services`; the transport
contract is `launch_turn(CoordinatorTurn, emit)` plus bounded `cancel_turn`.
Goal 3's adapter translates the synchronous Goal 2 coordinator into that
contract, binds the durable Goal 2 turn ID before spend, and waits for
cancellation quiescence. When `ZAI_API_KEY` exists, the API retains a lazy
production factory for this adapter; no model, tool, or provider call occurs at
module import. Missing-key operation remains import-safe and returns bounded
capability-unavailable responses.

The composed production registry contains the exact governed tool IDs 1–45.
`LATTICE_TOOL_RUNTIME_DIR` optionally selects its content-addressed artifact
root and defaults to `~/.lattice/tool-runtime`. Registration is not backend
availability: individual tools still reject execution unless their required
host capability or service is configured.

Goal 3 also adapts Goal 8's synchronous governed search client into the hardened
async gateway. Search is lazily available with `ZAI_API_KEY`; citations remain
separate from explicitly untrusted retrieved content, and HTML hidden in text
or decoded JSON never reaches the native app. URL reading is intentionally not
wired. Each read hop would need to return extracted text plus the actual
connected peer IP, allowing the gateway to match it to prevalidated public DNS
answers and revalidate every redirect. A single final or DNS-inferred address
cannot vouch for an unobserved connection chain.
If the provider follows redirects itself, it must return an ordered URL and
connected-peer attestation for every fetched hop. A single final peer address
cannot vouch for an unobserved redirect chain.

Attachments are content-addressed and deduplicated. Filenames are display
metadata only, and extracted text is JSON-framed inside collision-safe untrusted
delimiters. Accepted types are bounded by the existing secured document and CAD
parsers plus explicit STL, image, and project-package validation. Raw local
storage paths never cross the coordinator or HTTP seams. Generic ZIP files are
untrusted archives. A `.latticeproject` byte upload is recognized as a project
package only when it is a bounded ZIP whose root manifest contains exactly the
small, strictly typed identity/timestamp subset this API can validate. Richer
safe packages remain `untrusted_archive`; Goal 9 must define a shared schema and
deterministic ZIP serialization for its Finder-visible directory package before
claiming native round-trip support. The native UI should currently offer only
the API's common-image set (PNG and JPEG), not HEIC.

## Retention and rollback

Automatic retention is disabled by default and remains a dry run unless both
of these are explicitly set:

```sh
LATTICE_API_RETENTION_ENABLED=1
LATTICE_API_RETENTION_DRY_RUN=0
```

Age, terminal-count, and byte ceilings are configured with
`LATTICE_API_RETENTION_MAX_AGE_DAYS`,
`LATTICE_API_RETENTION_MAX_TERMINAL_RUNS`, and
`LATTICE_API_RETENTION_MAX_BYTES`. Planning protects active/recovering work,
pinned lineage, approvals, children, and referenced artifacts. Deletion uses
resolved-root checks, refuses symlink and hardlink ambiguity, and writes an
append-only ID/hash ledger without personal content.

Enabled retention runs in a separate supervised process using only the
remaining shutdown budget. A timeout terminates and reaps that process; the
hash-bound planned/deleting/deleted ledger and tombstone identity make the next
enabled pass resumable. Recursive removal uses no-follow, descriptor-relative
walks and verifies the pinned tombstone identity before metadata or ledger
completion. Byte-pressure planning counts safely inspectable protected terminal
trees, and every fresh or resumed deletion transition re-reads record-local and
cross-record protections before continuing. Platforms without an atomic
inode-conditional directory removal fail closed on detectable identity
ambiguity. Disabled retention returns before root discovery or store
construction and never scans or deletes owner data.

To roll back a source deployment, stop the launcher, create a normal revert of
the relevant API commit, and restart the same console entry point. Do not delete
the run index or run directories: the prior version can reopen terminal work,
and the worker epoch fence prevents stale writers from publishing after restart.
