# Rust bridge handoff

## Build and integration locations

- Rust crate: `apps/macos/crates/lattice-swift-bridge`
- Authoritative C header: `apps/macos/crates/lattice-swift-bridge/include/lattice_swift_bridge.h`
- Command/event schema: `apps/macos/crates/lattice-swift-bridge/PROTOCOL.md`
- Two-phase viewport contract: `apps/macos/crates/lattice-viewport/API.md`
- C ABI version: `1`; current bridge command protocol: `3`; assistant HTTP
  protocol: `1`

ABI v1 now also exposes the complete native interaction/restoration surface
required by the Swift studio without changing the ABI or protocol version:

- fixed-step `lattice_viewport_orbit_by`, `lattice_viewport_pan_by`, and
  `lattice_viewport_zoom_by` commands;
- the 28-byte, versioned `LatticeCameraState` POD plus get/set and
  camera-changed callback APIs;
- mesh selection plus a selection-changed callback, with mesh ID `0` meaning
  cleared selection; and
- an explicit redraw request.

Camera restoration validates a copied candidate, including finite eye/view/
projection matrices, before committing it. Canonical Top state preserves exact
Z-up semantics on round-trip. Non-destroying FFI viewport calls use shared
borrows plus main-thread interior mutability so camera and selection callbacks
may safely reenter query/idempotent selection APIs. Swift must clear callbacks
before destruction and suppress feedback from its own programmatic selection
commands.

Build with no model key in the process environment:

```sh
env -u ZAI_API_KEY cargo build --manifest-path apps/macos/Cargo.toml \
  -p lattice-swift-bridge --release
```

The output is `apps/macos/target/release/liblattice_swift_bridge.dylib`.
The crate also builds as an `rlib` for its Rust smoke helpers; Swift links only
the dylib and imports the checked-in header.
The dylib's verified `LC_ID_DYLIB` is
`@rpath/liblattice_swift_bridge.dylib`. The package script embeds it in the app
bundle and retains an app runpath that resolves that location (normally
`@executable_path/../Frameworks`), sign the embedded dylib before signing the
outer app, and verify both the dylib ID and the app executable's load command
with `otool -D` / `otool -L`.

For a distributable build, remap local source roots in addition to stripping
debug information, for example by adding
`RUSTFLAGS="--remap-path-prefix=${HOME}=/build/home"` to the release command.
Packaging must verify that `strings` on the embedded dylib contains no local
home-directory path before signing.

## Swift ownership and threading rules

- Treat every opaque handle as unique ownership. Destroy each non-null runtime,
  transfer, prepared mesh, or viewport exactly once. Null destroy/free calls are
  accepted where the header says so; a dangling or double-destroyed pointer is
  invalid.
- Error strings and drained event arrays are Rust-owned allocations. Copy them
  if needed and release them with `lattice_string_free`. Version and capability
  strings are static process-lifetime borrows and must not be freed.
- Input C strings and byte buffers are borrowed only for the call. The bridge
  copies admitted data before retaining it.
- `LatticeByteTransfer` owns stable bytes until destroy. Swift must copy or
  consume `data` before destroying the transfer. A taken handle continues to
  count against its runtime's transfer count and aggregate-byte limits until
  destroy; promptly destroy it after copying.
- `lattice_viewport_insert_prepared_mesh` consumes every non-null prepared mesh
  at entry on both success and failure. Never reuse or destroy it afterward.
- Runtime calls may originate from different Swift concurrency domains, but
  Swift must serialize runtime destruction against every other call.
- Create, query, mutate, insert/remove, and destroy `LatticeViewport` only on the
  AppKit main thread. The returned native view is an unretained borrowed real
  `NSView`/`MTKView`; keep the Rust viewport alive for at least as long as the
  hosted view. Never make the viewport wrapper `Sendable`.
- Run `lattice_stl_prepare` off-main. Move the CPU-only prepared handle to the
  main actor for insertion. For version replacement, insert the complete new
  set first, remove newly inserted IDs on any failure, and remove the prior set
  only after every new insertion succeeds.

## Limits and lifecycle behavior

- Command channel: 128; accepted queued/running commands: 8; open workspaces:
  256; request IDs per open workspace: 4096; submission IDs: 2048.
- Event queue defaults: 2048 events and 64 MiB. Intermediate status coalesces by
  identity under pressure; accepted terminal/error slots are reserved and are
  not silently dropped.
- Transfers default to 64 objects, 256 MiB each, and 512 MiB aggregate. Staging
  validates capacity before copying. Binary downloads use the same response
  bound and only one binary response body is buffered at a time.
- Submission attachments: eight, 5 MiB each, 20 MiB per submission; active
  attachment snapshots: 512 MiB; repeat-identical retry archives: 128 MiB LRU.
- Prepared STL handles: 16 process-wide and 512 MiB aggregate expanded vertex
  storage. Preparation reserves the worst-case item size before parsing and
  releases its adjusted reservation on destroy or every insertion result.
- `lattice_runtime_shutdown(timeout_ms)` bypasses the command queue. Its timeout
  covers state ownership, worker completion, task abort/drain, app-owned backend
  termination/reap, and cleanup. A timeout/error leaves the handle valid for a
  later shutdown or destroy. Destroy sends the independent shutdown signal and
  uses a finite 2000 ms fallback before detaching; it cannot wait forever.
- Launch connects to a healthy existing backend without owning it. Shutdown
  never terminates that external process. If launch starts the permitted local
  backend, the runtime owns its process group and shutdown terminates and reaps
  it; termination failure is returned rather than masked.
- Stop Watching and workspace close cancel local work only. Events explicitly
  state that an already accepted server run may continue; no server cancellation
  is invented. Stop Watching retains that submission's exactly-once gate; a
  matching `watch_run` releases it only after authoritative terminal status and
  echoes `submission_id` plus `retry_available`. Transport/polling errors do not
  unlock a possibly running server submission.
- Assistant cancellation uses the dedicated server endpoint. A transport or
  server failure emits `assistant_cancel_uncertain`, retains the turn and replay
  cursor, and never claims the server stopped. Pre-admission start failures carry
  the exact submission ID so another draft cannot be restored or terminated.
- `close_workspace` performs authoritative epoch/watch/ledger/transfer cleanup
  even when the presentation event queue is saturated. Emitting
  `workspace_closed` remains best-effort under pressure; cleanup itself never
  depends on an event slot.

## Local fixture results

All fixtures are localhost-only and run with `ZAI_API_KEY` removed.

- The assistant vertical smoke drives the exported FFI bridge against a bounded
  loopback server. It proves bridge-v3 capability discovery with assistant HTTP
  v1, one accepted turn, exact submission/turn correlation, and ordered
  accepted/planning/tool-progress/completed SSE frames without provider access.

- The primary deterministic HTTP fixture records zero POSTs for runtime create,
  launch, refresh, watch reconnect, and Stop Watching; exactly one `POST /runs`
  for the explicit create; and exactly one `POST /runs/run-1/iterate` for the
  explicit child refinement (two POSTs total). It covers accepted/running/
  terminal truth, independent projection failure, one real artifact transfer,
  one real package transfer, and an external backend that remains healthy after
  runtime shutdown.
- The stopped-submission fixture records one create POST, stops local polling,
  proves a second create is rejected with its sanitized draft and no POST, then
  reconnects to the matching run and observes the terminal event release the
  gate with the original submission ID and retry state.
- A separate out-of-order resource test completes old/new details, artifact,
  package, and edit-target requests in reversed order and proves every result
  retains its original workspace/request identity.
- The retry fixture records exactly two byte-identical create POST bodies: the
  original explicit submission and one explicit repeat-identical retry. A stale
  retry reference emits a correlated `command_error` and adds no POST.
- The stale-generation fixture records exactly one iterate POST, returns HTTP
  409 as `stale_generation`, preserves the typed edit draft, and performs no
  automatic retry.
- The owned-backend smoke substitutes only the `uv` executable in an isolated
  child `PATH`, starts a tiny localhost `/health` + `/runs` fixture on port 8000,
  observes `ownership:"owned"` and `started_by_app:true`, then proves bounded
  shutdown reaps the child and makes port 8000 bindable again. It refuses to
  touch the port if an external process already owns it.
- The native viewport smoke prepares ASCII and binary STL off-main, rejects a
  malformed STL, hosts the real native view on the process main thread, inserts
  and removes meshes, exercises fit/all four standard views/wireframe, rolls
  back a deliberately failed replacement, and tears down cleanly.
- Error-scrubbing tests inject benign `raw_log`, `backend_log`, `environment`,
  and unknown extension values into client/coordinator/backend errors and prove
  none cross the allowlisted event boundary.

## Validation completed

```text
env -u ZAI_API_KEY cargo fmt --manifest-path apps/macos/Cargo.toml --all --check
  PASS
env -u ZAI_API_KEY cargo clippy --manifest-path apps/macos/Cargo.toml \
  -p lattice-swift-bridge --all-targets -- -D warnings
  PASS
env -u ZAI_API_KEY cargo test --manifest-path apps/macos/Cargo.toml \
  -p lattice-swift-bridge -- --nocapture
  PASS: 33 library tests, 1 owned-backend smoke, 1 native viewport smoke,
        0 doc-test failures
env -u ZAI_API_KEY cargo test --manifest-path apps/macos/Cargo.toml \
  --workspace --all-targets
  PASS: all macOS workspace unit, contract, owned-backend, and native Metal
        tests, including 20 viewport tests
env -u ZAI_API_KEY uv run ruff check .
  PASS: All checks passed
env -u ZAI_API_KEY uv run pytest -q
  PASS: 100%, exit 0. The earlier containment failures were caused by
  untracked Cargo target hardlinks, and the earlier API setup errors were
  caused by a repo-local orphaned `uvicorn api.main:app` process holding
  `runs/index.json.api-worker.lock`. After independently verifying its parent,
  child, process group, working directory, listener, and lock ownership, that
  orphan was terminated; port 8000 and the lock were clear before this run.
env -u ZAI_API_KEY uv run pytest -q \
  packages/cad-runner/tests/test_containment.py \
  -k 'darwin_strong_untrusted or darwin_public_untrusted_runner_reads_only_staged_inputs'
  PASS: 19 tests; 1 host-capability skip
```

An independent FFI/security audit found two pre-commit issues and both were
fixed before the final gates: oversized borrowed buffers are now rejected
before constructing Rust slices, and retained base URLs/display names are
bounded before allocation. The post-fix audit found no remaining source
blocker, and Rust/C header limit constants are covered by parity assertions.

No live model endpoint or other external service was contacted. No keychain or
credential source was read, `ZAI_API_KEY` was absent from relevant commands, and
the implementation does not set `LATTICE_DEV_UNCONTAINED`.

## Integration notes

- Generate no ad-hoc Swift declaration guesses; import the authoritative header.
- Decode bridge command/event protocol v3 while retaining assistant HTTP
  protocol v1, `workspace_id`, `request_id`, and the separate `submission_id`
  exactly as documented.
- Drain on a bounded UI cadence and explicitly take or discard every ready
  transfer ID. Rust never chooses a save path for Swift.
- Unknown standard-view integers are safe no-ops. Assistant streaming,
  clarification continuation, replay, and server cancellation are typed; do not
  invent progress percentages or treat uncertain cancellation as terminal.
- The bridge intentionally contains no SwiftUI layout, model-key acquisition,
  arbitrary filesystem download, or live-generation test path.
