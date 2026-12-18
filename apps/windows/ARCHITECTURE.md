# Lattice Windows desktop architecture

Status: implementation contract for the internal Windows 11 x64 application.

## Product boundary

The executable is an all-Rust `eframe` application. It is a client of the
existing Python/CadQuery HTTP API; it does not implement a second CAD authority
or store provider credentials. A repository-local backend may be started only
for the exact supported loopback endpoint. An already-running backend is
external and must survive application shutdown.

The packaged SwiftUI Studio is the behavioral reference. The direct AppKit
Rust shell is useful implementation evidence, but is not the parity authority.
The Windows project format is deliberately distinct from `.latticeproject`:
`lattice.windows-project/v1` JSON files use the `.latticewin` suffix. An import
boundary may read a proven portable subset later; Windows never writes a macOS
package it cannot preserve.

## Dependency decision

The repository's Rust baseline is 1.88. `eframe`, `egui`, and `egui-wgpu` are
pinned to 0.33.3 and `wgpu` to 27.0.1 because that is the newest mutually
compatible line with Rust 1.88. Newer 0.34/0.35 releases require Rust 1.92.
`raw-window-handle` remains on 0.6.2. Production rendering uses egui-wgpu's
supported `CallbackTrait` paint callback; the application owns the eframe
surface, input, DPI, repaint requests, and callback scheduling. The current
callback captures its renderer state directly and requires no host resource
insertion. The viewport crate owns scene/controller and GPU resources and
records into the caller-owned render pass.

`apps/windows` is a self-contained Cargo workspace with its own lockfile. This
prevents integration work from racing the viewport producer's macOS workspace
lockfile.

## Runtime and ownership

```text
eframe UI thread
  AppState + pure reducer
  native dialog intents
  fixture or production StageHost
       |
       | bounded Command / Event channels
       v
dedicated Tokio runtime thread
  BackendManager -> external endpoint OR app-owned child tree
  LatticeClient / RunCoordinator
  assistant SSE and verified artifact transfers
  history and independent run-resource requests
       |
       v
Python/CadQuery API (authoritative run and history state)
```

No HTTP, hashing, file read/write, process I/O, or STL preparation runs during
an egui paint pass. Background results include the workspace, request,
submission, run, generation, transfer, and selection generation identities
needed by the reducer. A completion may populate an immutable cache, but it can
change visible state only when all identities still match.

Startup is health/list only and cannot submit a generation. The only classic
generation POST intents are explicit Create, exact Retry, and explicit typed
refinement. Assistant Send starts an explicit assistant turn. Stop Watching is
local and does not imply server cancellation; assistant Stop uses the actual
assistant cancellation endpoint and retains `server may continue` when the
terminal result is uncertain.

On Windows, an app-owned backend tree must be placed in a Job Object before it
can execute application code, with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`; close
or explicit termination must reap only that tree. Structured arguments are
passed without a shell. The app never enables `LATTICE_DEV_UNCONTAINED`.

### Known backend portability prerequisite

At this baseline the repository-local Python API is not yet natively bootable
on Windows: imported history and persistence modules depend on POSIX `fcntl`,
and worker containment uses POSIX process groups. The Rust client therefore
supports an external configured backend and keeps local startup diagnostics
truthful. Native repository-local startup is not claimed until those Python
modules gain an approved cross-platform locking/process contract. A WSL or
Docker escape hatch is intentionally not used because a Windows Job Object
cannot truthfully prove ownership of the Linux/container descendants.

## State model

- `WorkspaceId` changes every time a project window opens; `ProjectId` persists.
- `RequestId`, `SubmissionId`, `RunId`, `GenerationId`, `ConversationId`,
  `TurnId`, `TransferId`, and `SelectionGeneration` are distinct newtypes.
- Network/resource state is `Idle | Loading(identity) | Ready(value) |
  Unavailable(reason) | Failed(sanitized error)` and remains independent per
  parts, checks, report, artifacts, package, history, and viewport.
- Terminal presentation does not collapse truth: Passed, Finished without pass,
  Needs attention, Partial, Refused, Failed, Timeout, Unsupported, and No model
  remain distinguishable.
- Authored history and derived evidence are separate. Compare/preview/restore
  must preserve object format, conflicts, invalidation, and
  `requires_regeneration`; no UI invents merge publication or remote hosting.

## Persistence and files

Project and preference input is size-bounded, decoded off the UI thread, and
validated before publication. Writes use a sibling temporary file, flush, and
atomic replacement. The manifest stores no tokens or provider keys. It stores
useful paths only when the person selected them, plus project/run/version,
selection, pane widths/visibility, Forge draft and transcript, safe attachment
metadata, camera/wireframe, and saved artifact references.

Local STL import is a bounded transaction: prepare the complete replacement,
verify it, then publish one new local version. Malformed, oversized, failed, or
stale input leaves the prior valid scene intact. Remote transfers preserve exact
bytes and are never described as digest-verified unless an authoritative digest
was actually checked.

## UI structure

The single useful window has a resizable Design Map on the left, CAD Stage in
the center, Evidence on the right, and persistent Forge/chat at the bottom.
Narrow layouts may hide a pane adaptively but must keep named keyboard/button
access. Every enabled action dispatches a real typed runtime or local-platform
intent. The Stage exposes named camera/wireframe/fit controls and a structured
text summary for accessibility and no-GPU fixtures.

Fixture mode has a permanent, high-contrast `FIXTURE DATA - NOT BACKEND` banner
and cannot silently fall back from a failed production connection. It is used
for deterministic layout and interaction tests on macOS; it is not Windows or
GPU proof.

## Validation layers

1. Pure reducer, identity/staleness, truth mapping, validation, and persistence
   unit tests.
2. Provider-free localhost API fixture covering zero-POST launch, explicit
   generation, assistant events/uploads, retries/refinement, independent
   resource failures, history, transfers, and external-backend survival.
3. Deterministic egui fixture interaction/snapshot checks and offline STL.
4. Format, warnings-denied Clippy, all targets/tests, shared `lattice-core`
   contracts, `git diff --check`, and repository Ruff.
5. Native Windows CI including release build, Job Object descendant test,
   package-content check, and `lattice-windows-dev-x64` artifact upload.
6. Manual cofounder Windows 11 display, GPU, dialogs, reveal, shutdown, and
   accessibility smoke test.
