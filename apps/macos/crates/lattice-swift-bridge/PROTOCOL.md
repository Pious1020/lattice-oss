# Lattice Swift bridge protocol v1

Bridge protocol v4 adds a read-only `release_authority` resource to terminal
run-detail events. ABI remains v1. Versions 1–3 omit this field completely and
therefore make no native authority claim.

The C ABI accepts and returns UTF-8 JSON only for immutable command/event
metadata. Artifact, package, STL, and attachment bytes use opaque transfer
handles and are never JSON or base64 at this boundary. Unknown object fields
are ignored. Missing or unsupported `version` values fail with an owned error
and, when correlation fields can be recovered, a `protocol_error` event.
Backend response extensions are mapped into explicit allowlisted event DTOs;
unknown backend fields are discarded rather than reflected to Swift. Known
structured values are recursively scrubbed for credential/log-shaped keys and
sensitive marker text before serialization.

Every command has this envelope:

```json
{"version":1,"workspace_id":"workspace-uuid","request_id":"request-uuid","type":"refresh_runs","payload":{}}
```

Every event echoes the same `version`, `workspace_id`, and `request_id` and has
the same externally tagged `type`/`payload` shape. `request_id` correlates one
local command. `submission_id` is separate, must be unique within an open
workspace, and prevents a create/retry/iterate POST from being accepted twice.
Late results retain their original request ID and cannot impersonate a newer
selection or resource request.

A syntactically valid command that cannot be accepted (for example a duplicate
ID, an in-flight submission conflict, a missing staged transfer, or a bounded
queue/workspace limit) returns a synchronous owned ABI error and, whenever its
terminal reservation can be made, also emits a correlated `command_error` with
the local `submission_id` when one exists. Valid submit/iterate admission
failures include the sanitized draft; retry admission failures include the
archived immutable create draft when the referenced archive exists.

## Commands

- `launch {}`: health-check/connect/start a permitted repo-local backend, then
  refresh runs. It never submits.
- `refresh_runs {}`.
- `watch_run {"run_id":"..."}`: reconnect with GET polling and no POST.
- `stop_watching {"run_id":"..."}`: cancel local polling only.
- `submit`: one explicit create submission:

  ```json
  {
    "submission_id":"local-uuid",
    "brief":"Design a bracket",
    "params":{},
    "starting_point":{"kind":"template","family":"electronics_enclosure"},
    "attachments":[
      {"transfer_id":7,"filename":"requirements.txt","kind":"requirements","provenance":{}}
    ]
  }
  ```

  `starting_point` is optional. The other template family is `adapter_plate`.
  Omitting it maps to the real general submission. Attachment IDs must have
  been staged in this runtime and not yet taken or discarded, names must match
  their staged names, and acceptance consumes them. Version 1 matches the
  server limits: at most eight attachments, 5 MiB each, and 20 MiB total.
- `retry {"submission_id":"new-local-uuid","original_submission_id":"latest-terminal-id"}`:
  explicitly repeats the bridge-archived immutable create input. No changed
  brief, parameters, starting point, or bytes can enter a retry.
- `load_run_details {"run_id":"..."}`.
- `download_artifact {"run_id":"...","name":"part.stl","purpose":"view"}`;
  purpose is `view` or `save`.
- `download_package {"run_id":"..."}`.
- `load_edit_targets {"run_id":"..."}`.
- `iterate`: one explicit child POST pinned to its parent and generation:

  ```json
  {
    "submission_id":"local-child-uuid",
    "parent_run_id":"run-1",
    "parent_generation":"ver-2",
    "history_branch":"iteration/review",
    "edits":[
      {"entity":"ps-base","field":"parameters.thickness_mm","value":{"kind":"number","value":2.5}}
    ]
  }
  ```

  `history_branch` is optional. When present, the bridge selects that exact
  validated local history branch for the child; when absent, the existing
  parent/default-branch behavior is preserved. Scalar value kinds are
  `boolean`, `number`, and `string`. Numbers must be finite. A 409 produces
  `stale_generation` with `reload_edit_targets:true` and preserves the optional
  branch in the returned draft; the POST is never automatically retried.
- `close_workspace {}`: cancel its local watches, discard its downloaded
  transfers and retry archive, and invalidate late results. Server runs may
  continue. Cleanup completes synchronously when command admission succeeds and
  never depends on event-queue capacity. `workspace_closed` is a best-effort
  presentation acknowledgement and may be absent when the event queue is full.
  Unassigned staged transfers remain the caller's responsibility to discard.
- `shutdown {}`: request the same independent runtime shutdown path exposed by
  `lattice_runtime_shutdown`.

Only one submit/retry/iterate may be in flight per workspace. Request history
is bounded to 4096 IDs and submission history to 2048 IDs per open workspace;
when a bound is reached, close and reopen the workspace. Histories never evict
an ID and thereby accidentally permit a duplicate POST.
At most 256 workspaces and eight accepted queued/running commands are retained
by one runtime. This also bounds worst-case concurrent multi-resource response
fan-out; the underlying bounded command channel holds 128 entries. Stop Watching,
workspace close, and shutdown bypass the long-lived-command cap. Closing a
workspace removes its generation entry, so repeatedly closing unique IDs does
not create an unbounded tombstone map.

## Events

Stable event types are:

- `backend_status`: `healthy`, `ownership` (`none`, `external`, or `owned`),
  `started_by_app`, and a scrubbed message.
- `runs_loaded` / `runs_error`.
- `submission_connecting`, `submission_accepted`, `submission_status`,
  `submission_transient_retry`, `submission_finished`, `submission_error`.
  Status/run records preserve optional `passed`, `partial`, `assumptions`,
  `parts`, `refusal`, structured errors, parent, and generation fields.
  They also preserve the optional `history_status`, `history_branch`,
  `history_commit`, `history_object_format`, and `history_error_code`
  projection. This is additive data on existing protocol-v1 events, not a new
  command or event family.
  The Rust client rejects a status/run response whose ID differs from the
  requested run. Swift decoding also requires all outer, status, and terminal
  run IDs present on one event to agree, and a persisted submission cannot be
  rebound to a different run. On terminal events the later full `run` record,
  rather than the preceding polled `status`, supplies the final history tuple.
  `submission_finished` also has `missing_stl` and independently tagged
  `artifacts`, `parts`, `checks`, and `report` resources (`state:ready` with
  `value`, or `state:error` with a scrubbed error).
- `stale_generation`, which preserves the typed edit draft.
- `run_watch_reconnected`, `run_watch_status`,
  `run_watch_transient_retry`, `run_watch_finished`, `run_watch_error`.
  A watch that resumes the same run retained by a stopped submission echoes
  that submission ID. Only an authoritative terminal result releases the
  exactly-once gate; terminal watch events also expose `retry_available`.
- `watching_stopped`, always with `server_may_continue:true`.
- `run_details_loaded`, whose five resources fail independently.
- `artifact_ready` / `artifact_error` and `package_ready` /
  `package_error`. Ready events contain only `transfer_id`, filename/purpose,
  and byte count; Swift explicitly takes or discards the transfer.
- `edit_targets_loaded` / `edit_targets_error`. Target `value.kind` is
  `boolean`, `number`, `string`, or `unsupported`. Array/object/null targets
  expose only their JSON type and a readable reason; their contents are never
  stringified into an editing contract. Optional units, numeric bounds, and
  scalar allowed values are retained when the server supplies them.
- `protocol_error`, `command_error`, `workspace_closed`, and
  `shutdown_requested`.

No event invents model-token streaming, typing, planner phases, percentages, or
server cancellation.

### Exact event payload shapes

The notation below is schema notation, not an additional wire format. `?` means
the key is present with a string/boolean/array value or JSON `null`, except edit
target presentation fields explicitly described as omitted. `resource<T>` is
exactly `{"state":"ready","value":T}` or
`{"state":"error","error":safe_error}`. `safe_error` is exactly
`{"category":string,"message":string}`.

```text
backend_status             {healthy:bool, ownership:string, started_by_app:bool, message:string}
runs_loaded                {runs:runs}
runs_error                 {error:safe_error}
submission_connecting      {submission_id:string}
submission_accepted        {submission_id:string, run_id:string}
submission_status          {submission_id:string, run_id:string, status:run_status}
submission_transient_retry {submission_id:string, run_id:string, attempt:u32, error:safe_error}
submission_finished        {submission_id:string, run_id:string, status:run_status, run:run,
                            artifacts:resource<artifacts>, parts:resource<parts>,
                            checks:resource<checks>, report:resource<string>,
                            missing_stl:bool, retry_available:bool}
submission_error           {submission_id:string, run_id:string?, error:safe_error,
                            draft:draft, retry_available:bool}
stale_generation           {submission_id:string, parent_run_id:string,
                            parent_generation:string, error:safe_error,
                            reload_edit_targets:bool, draft:draft}
run_watch_reconnected      {run_id:string}
run_watch_status           {run_id:string, status:run_status}
run_watch_transient_retry  {run_id:string, attempt:u32, error:safe_error}
run_watch_finished         {run_id:string, submission_id:string?, status:run_status, run:run,
                            artifacts:resource<artifacts>, parts:resource<parts>,
                            checks:resource<checks>, report:resource<string>, missing_stl:bool,
                            retry_available:bool}
watching_stopped           {run_id:string, submission_id:string?,
                            server_may_continue:bool, message:string}
run_watch_error            {run_id:string?, submission_id:string?, error:safe_error,
                            retry_available:bool}
run_details_loaded         {run_id:string, run:resource<run>, artifacts:resource<artifacts>,
                            parts:resource<parts>, checks:resource<checks>, report:resource<string>,
                            release_authority?:resource<release_authority>}
artifact_ready             {run_id:string, name:string, purpose:"view"|"save",
                            transfer_id:u64, byte_count:usize}
artifact_error             {run_id:string, name:string, purpose:"view"|"save", error:safe_error}
package_ready              {run_id:string, filename:string, purpose:"save",
                            transfer_id:u64, byte_count:usize}
package_error              {run_id:string, filename:string, purpose:"save", error:safe_error}
edit_targets_loaded        {run_id:string, generation:string, targets:[edit_target]}
edit_targets_error         {run_id:string, error:safe_error}
protocol_error             {received_version:u32?, error:safe_error}
command_error              {submission_id:string?, draft:draft?, error:safe_error}
workspace_closed           {canceled_watches:usize, discarded_transfers:usize,
                            server_runs_may_continue:bool}
shutdown_requested         {message:string}
```

## Release authority resource (protocol v4)

`release_authority` is fetched only from
`GET /runs/{run_id}/universal/release/status`; it is not read from the mutable
`engineering_program` document. Its ready value has the server contract's
exact `baseline`, `authority_status`, `authorization`, `projection`,
`authorization_origin`, and `withdrawal_origin` fields. Native decoding binds
the authorization receipt to the returned project, revision, reviewed
generation, state IDs, and normalized SHA-256 hashes; it also requires exact
authorization/withdrawal origin provenance and `projection.in_sync:true`.

Only `authority_status:"authorized"` with all of those checks may render
authorization. `withdrawn`, `reviewing`, an error resource, absent v4 field,
or malformed/mismatched JSON is blocked. The native application has no signing
key, receipt-import command, or local authority verifier.

Shared response DTOs are allowlists with these exact keys; backend extension
maps are not serialized:

```text
runs        {runs:[{id:string, example:string, status:string}]}
run_status  {id:string, status:string, state:string?, passed:bool?, error:json?,
             recovery_reason:string?, parent:string?, parent_generation:string?,
             generation:string?, checkpoint_generation:string?, checkpoint_phase:string?,
             completed_part_specs:[string]?, recovery_generation:string?, resume_count:u64?,
             resumed_from_generation:string?, tier:string?, assumptions:[json]?,
             partial:bool?, parts:json?, refusal:json?, history_status:string?,
             history_branch:string?, history_commit:string?, history_object_format:string?,
             history_error_code:string?}
run         {id:string, status:string, example:string?, product_family:string?,
             intake_kind:string?, state:string?, passed:bool?, error:json?,
             recovery_reason:string?, previous_status:string?, parent:string?,
             parent_generation:string?, generation:string?, checkpoint_generation:string?,
             checkpoint_phase:string?, completed_part_specs:[string]?,
             recovery_generation:string?, resume_count:u64?, resumed_from_generation:string?,
             tier:string?, assumptions:[json]?, partial:bool?, parts:json?, refusal:json?,
             history_status:string?, history_branch:string?, history_commit:string?,
             history_object_format:string?, history_error_code:string?}
artifacts   {generation:string, artifacts:[string]}
parts       {generation:string, parts:[{id:string, name:string, kind:string,
             disposition:string, qty:u64, material:string?, vendor:string?, mpn:string?,
             spec:string?, cad:[string]}]}
checks      {generation:string, requirements:[requirement], results:[check_result]}
requirement {id:string, kind:string, text:string, verified_by:[string], applies_to:[string],
             unverifiable:json, status:string, evidence:[check_result]}
check_result {id:string, check:string, severity:string, status:string, target:object,
              run:string?, generation:string?, producer:string?, measured:json,
              expected:json, tolerance:json, message:string?, suggested_fix:string?,
              requires_geometry_evidence:bool, evidence:[json]}
```

Backend-only history diagnostics are intentionally not reflected across this
allowlist. Expected, actual, and attempted tips, project ID, and the full
authored-state hash remain server-side unless a future command defines a
bounded product need for them.

`draft` is either
`{"kind":"create","brief":string,"params":object,"starting_point":object|null,"attachments":[{"filename":string,"kind":string,"byte_count":usize}]}`
or
`{"kind":"iterate","parent_run_id":string,"parent_generation":string,"history_branch":string?,"edits":[typed_edit]}`.
An `edit_target` always has `entity`, `component`, `label`, `field`, and tagged
`value`. `units` and `bounds` are omitted when unavailable; `allowed_values` is
omitted when empty. Its value is one of
`{"kind":"boolean","value":bool}`,
`{"kind":"number","value":number}`,
`{"kind":"string","value":string}`, or
`{"kind":"unsupported","json_type":string,"reason":string}`.

## Bounded storage and shutdown

The default event queue holds 2048 events and 64 MiB of serialized payload.
Replaceable intermediate submission/watch status for one identity is coalesced
under pressure. Capacity for accepted/terminal/error events is reserved before
a command is accepted, including a separate panic-error reservation outside the
unwind-catching command future, so those events are not silently dropped; if a
completed resource payload cannot fit, a correlated terminal `command_error`
reports the queue limit instead. Drain removes only its returned ordered events.

Outstanding transfers default to 64 objects, 256 MiB each, and 512 MiB total.
Active attachment snapshots are capped at 512 MiB; terminal retry archives are
LRU-bounded to 128 MiB across workspaces. Taking a transfer moves its lease to
the returned handle and it continues to count against that runtime's count and
aggregate-byte limits until `lattice_byte_transfer_destroy`. Discard,
attachment consumption, workspace close, canceled work, handle destruction,
and teardown dispose their respective ownership deterministically.
Staged byte length/count/aggregate capacity is checked before the bridge copies
the caller's borrowed buffer. Artifact/package HTTP response admission is
capped to the configured transfer item/aggregate bound, and only one binary
download body is buffered at a time before it enters the transfer store.
CPU-only prepared STL handles are separately process-bounded to 16 handles and
512 MiB of expanded vertex storage. Each concurrent preparation reserves the
worst-case per-STL expanded size before parsing, then shrinks its reservation to
the admitted mesh's actual vertex bytes. Destroy or insertion releases it on
every result path.

Shutdown bypasses the command queue, cancels local polling and tracked tasks,
and stops only the backend child created by this runtime. It never kills a
healthy backend it merely connected to. The exported timeout is the caller's
wait budget; destroy uses a finite 2000 ms fallback and never blocks forever.

Stop Watching never marks an accepted server submission terminal. Its active
exactly-once gate and immutable retry input remain retained until a matching
`watch_run` observes `finished` or terminal `run_failed`, or until workspace
close/shutdown explicitly discards the local state. Transport, decode, polling,
and stream-end errors do not unlock a possibly still-running server submission.

## Version negotiation and assistant transport

The C ABI remains version 1. `lattice_runtime_create` pins legacy JSON to v1.
`lattice_runtime_create_with_protocol(base_url, version, ...)` is additive and
accepts negotiated versions 1, 2, or 3; mismatches are typed `protocol_error`
failures. Capabilities advertise `supported_protocol_versions:[1,2,3]` while
retaining `protocol_version:1` for compatibility.

Protocol v2 retains every v1 command and adds `assistant_start_turn`,
`assistant_cancel_turn`, and `assistant_reconnect_turn`. Payloads use Goal 1's
HTTP API protocol version 1 and bounded IDs and message. Assistant attachments
are staged through `lattice_runtime_stage_transfer_for_workspace` and supplied
to `assistant_start_turn` as
`{"transfer_id":uint64,"sha256":lowercase_hex64,"display_filename":basename,"media_type":string,"size_bytes":uint64,"kind":string}`.
The bridge consumes each workspace-owned transfer exactly once, uploads it to
`POST /assistant/attachments` only after Send, verifies the returned ID, hash,
filename, and size, and then starts the turn with Goal 1's exact attachment
references. Upload state is emitted as bounded `assistant_attachment_state`
events (`uploading`, `ready`, or `failed`) without bytes or local paths.
`assistant_start_turn` omits a client turn ID: the server-generated ID is used to
replay `/assistant/turns/{turn_id}/events`. Replay uses `Last-Event-ID` cursors
formatted as `{turn_id}:{sequence:08}`. Each bounded SSE frame is emitted as
`assistant_frame` with the allowlisted protocol-v1 envelope; stale workspace
epochs suppress frames. Cancel and reconnect call the corresponding HTTP
endpoints. `assistant_unavailable` is reserved for endpoint/capability failures
and never exposes provider logs, paths, secrets, or chain-of-thought. A start
failure also carries the originating `submission_id`, allowing Swift to restore
only the matching draft and attachment snapshot.

Protocol v3 retains every v1/v2 command and adds
`assistant_get_capabilities` and `assistant_resume_clarification` alongside the
complete typed local and remote design-history command set. The assistant HTTP
protocol remains version 1; bridge version 3 is the native command envelope and
must not be confused with the server capability version.

`assistant_get_capabilities` emits `assistant_capabilities` with separate
backend-health and typed assistant/research/attachment surfaces. A healthy API
may truthfully report `assistant.available:false`; native submission stays
disabled in that state. `assistant_turn_admitted` is the commit point for a new
transcript row and carries the submission, conversation, server turn, and
optional explicit run binding. Absence of a run binding must not create a
design-history record. `assistant_stream_state` exposes bounded reconnect,
cursor, gap, and recovery state; `assistant_cancel_uncertain` preserves the
active server association when cancellation cannot be confirmed.

Clarification frames retain the server's `clarification_id`. The resume command
sends that ID, one bounded answer, and a fresh idempotency key to
`POST /assistant/turns/{turn_id}/clarifications`. Swift commits the answer only
after the durable `clarification_submitted` frame; `resume_rejected` preserves
the pending question and answer for correction or retry.

History results are emitted only as
workspace/request/run-scoped `history_result`, `history_error`, and
`history_operation_observed` events. Durable remote-operation observation runs
off-main and is locally cancellable; closing a workspace stops observation but
does not cancel or kill the accepted server operation. Run, project, object
format, selector, operation, and terminal identities are validated before an
event crosses the bridge. Provider credentials, idempotency keys, raw remote
URLs, server diagnostics, and artifact bytes never appear in history JSON.
Restore results separately carry the URL `context_run`, commit-derived
`source_run`, `source_commit`, fresh run, project, and object format; no field
may silently relabel one identity as another.
