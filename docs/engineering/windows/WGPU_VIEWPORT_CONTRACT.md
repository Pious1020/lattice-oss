# Lattice wgpu CAD viewport contract

Status: **COMPLETE**

The producer commit is defined as the commit that changed this status to `COMPLETE`. Its exact full
SHA is published after the push in the immutable final transfer message, avoiding a self-referential
commit hash in this tracked file.

Completion evidence is bound to application branch `pious/add-windows-desktop-mvp` at
`1689275b675db6278eae05f2c6b95bd49072c4ae` and draft PR
[Pious1020/lattice#6](https://github.com/Pious1020/lattice/pull/6). Native Windows workflow
[run 29620787480](https://github.com/Pious1020/lattice/actions/runs/29620787480) / job
`88015281607` passed on GitHub-hosted `windows-2025`; its tested PR merge and package source was
`fa152d7aa829b30a5f53089d31bbddb091d0e5d8`. The immutable integration record is
`.git/lattice-windows-desktop-v1/to-viewport/20260717T235255Z-native-viewport-integration-v1.md`.
The hosted offscreen adapter was DirectX 12 with coarse device class `Cpu`, so this record is native
Windows/DX12 evidence, not a physical target-GPU claim.

The independently reviewable producer ref is `pious/add-windows-wgpu-viewport`, published through
draft PR [Pious1020/lattice#7](https://github.com/Pious1020/lattice/pull/7). Its implementation
history before this marker is `7f95f4a6853c13f28d8cff3bbc169ac9de7c1137`,
`f3688ee1da2ab47a42789dddb47b86a57692010e`, and
`cce1085ec152110a09b068eeef31ef9444e12b2a`.

## Purpose and ownership

`lattice-viewport` is the reusable CAD Stage for Lattice's all-Rust Windows application. It extends
the existing portable STL admission and camera model with a renderer-independent scene controller
and a surface-free wgpu renderer. It does not own projects, runs, chat, file dialogs, semantic
version chronology, the application event loop, or release truth.

Producer-owned paths during implementation:

- `apps/macos/crates/lattice-viewport/**`
- viewport-related dependency entries in `apps/macos/Cargo.lock`
- this contract

Effective with the producer completion commit—the commit that changed this contract from
`IN PROGRESS` to `COMPLETE`—the viewport producer stops writing
`apps/macos/crates/lattice-viewport/**`, viewport-related entries in `apps/macos/Cargo.lock`, and
this contract. Integration ownership of those paths transfers to Windows application goal/session
`019f70e3-aaf7-7ec1-9864-3da1da35aeac` on `pious/add-windows-desktop-mvp` / PR #6 for the final
combined branch. The producer may resume ownership only for a bounded fix after a concrete failure
and an explicit ownership handback.

## Frozen dependencies and platform backends

| Component | Exact version / setting | Contract |
|---|---|---|
| Rust | 1.88 | Repository MSRV; edition 2024 |
| wgpu | 27.0.1 | `default-features = false`, common `std,wgsl` |
| Windows wgpu backends | DX12 + Vulkan | Prefer a compatible DX12 adapter; report the actual selected backend; Vulkan is an honest fallback |
| macOS wgpu backend | Metal | Used for tests/offscreen reuse; native MetalKit remains the production macOS backend |
| egui-wgpu | 0.33.3 | Optional crate feature `egui`; official custom paint callback |
| egui | 0.33.3 | Exact lockstep public callback types exposed by the optional `egui` feature |
| naga | 27.0.3 | Development-only exact runtime WGSL parser/validator with `wgsl-in` |
| pollster | 0.4.0 | Development-only native adapter/test executor; not a runtime dependency |
| raw-window-handle | none direct | Surface/window lifetime remains application/eframe-owned |

The Windows host uses eframe 0.33.3, `NativeOptions.depth_buffer = 24`, and no multisampling. The
matching callback target is the eframe color format, `Depth24Plus`, and sample count 1.

## Architecture and lifecycle

```text
off-thread STL bytes
        |
        v
  prepare_stl (bounded CPU admission)
        |
        v
  SceneController ---- camera / selection / visibility / replacement token / text projection
        |
        | immutable frame and staged replacement views
        v
  WgpuViewport ---- buffers / bind groups / WGSL pipelines / error health
        |
        +---- direct caller-owned color+depth target and encoder
        |
        `---- egui-wgpu CallbackTrait (prepare uploads, paint records only)

  Application/eframe owns Surface, acquisition, submission, presentation, repaint, and device hooks.
```

The renderer never owns or constructs a `wgpu::Surface`, never uses unsafe raw handles, never
submits/presents the host frame, and never installs device-global lost/uncaptured-error callbacks.
The adapter, device, queue, later encoders, and later target textures must all belong to the same wgpu
device generation. Wgpu exposes no public handle identity, so this is a caller precondition; declared
format, dimension, extent, mip/layer count, attachment usage, sample, resolve, and DPI metadata are
validated locally; the renderer creates default whole-texture views itself.
Dropping the scene/controller, callback `Arc`, and renderer deterministically drops only owned CPU
and GPU resources. The host removes queued callbacks/resources before rebuilding eframe graphics.

## Portable scene contract

The portable scene evolves the existing `PreparedMesh`, `MeshId`, `CameraState`, and
`StandardView` contract rather than introducing a second mesh/camera truth model.

- `prepare_stl` remains the single ASCII/binary STL admission path. Existing byte, triangle,
  expanded-memory, finite-coordinate, malformed-syntax, and degenerate-geometry limits remain. A
  nonempty display label is capped at 256 UTF-8 bytes before the prepared mesh is retained. Parsing
  streams triangles and stops at the count limit before indexed-mesh amplification; ASCII source
  lines are capped at 4,096 bytes and parser error text is classified/bounded.
- Mesh IDs are nonzero, monotonic for the controller lifetime, deterministic in display order, and
  never reused. They are not persistent product/version IDs. All 1,024 addressable scene slots have
  distinct deterministic readable base colors rather than a repeating short palette.
- The right-handed coordinate convention is +X right, +Y back, +Z up. Isometric, Front, Top, and
  Right preserve the existing semantic axes and camera ABI-v1 round trip.
- Viewport metrics distinguish logical points, physical pixels, pixels-per-point, and point origin.
  Pixels-per-point is finite and bounded to `[1/64, 64]`; logical/physical matching is compared in
  pixel space with one rounded-pixel tolerance.
  On a healthy device, zero physical extent suspends rendering without mutating scene/camera or
  consuming queued work. Device-health failures still take precedence while minimized.
- Selection is singular. Hidden meshes are neither drawn nor picked. Triangle raycasting, not an
  AABB-only answer, determines the closest hit. Empty-space pointer selection deselects.
- Scene events identify user versus programmatic selection where needed for feedback suppression.
  Mutations set demand-driven redraw intent; the host requests repaint and consumes the flag.
- Text projection is deterministic, bounded, and describes only displayed renderer truth. The app
  adds semantic version/run/prior-valid disclosures and accessibility structure.

## Transactional replacement

The host prepares all STL values off-thread and supplies a controller-scoped, monotonically
increasing replacement token. A token from a retired/rebuilt viewport is always stale even if its
public numeric generation matches. The scene validates a full replacement plan without visible
mutation and assigns provisional monotonic IDs. The wgpu layer validates device limits and stages
every new vertex/uniform/bind resource while the prior scene remains live. Only after complete
staging succeeds does one commit replace CPU scene truth and GPU resources.

Queue admission returns `Queued`, `Stale`, `TooManyMeshes`, or `ExpandedBytesExceeded` without
unbounded iterator collection. Preparation returns `Applied` or `Stale`. Validation, limit,
allocation, target, or camera-policy failure leaves
the exact previous scene, selection, camera, committed token, GPU resources, and app identity
untouched. Camera policy is explicit: preserve the exact pose, fit all new visible geometry, or
apply a validated ABI-v1 pose. App version chronology and choice of a prior-valid artifact batch
remain application-owned.

Frame invariants and the candidate frame uniform are validated/written before the infallible CPU/GPU
ownership swaps. No fallible renderer operation follows an `Applied` swap, so the application cannot
receive a frame error that hides an already-committed replacement. Successful replacement installs
all-new reserved IDs, clears selection, preserves wireframe, and emits `SceneChanged`, then
conditional selection/camera events. The host remaps application identity accordingly.

## Rendering contract

- Runtime WGSL: `apps/macos/crates/lattice-viewport/src/shaders/viewport.wgsl`.
- Expanded vertices retain the existing 32-byte position/normal layout.
- A 160-byte frame uniform contains view-projection, inverse view-projection, camera position, and
  physical viewport metrics. A 32-byte per-mesh uniform contains linear color and flags.
- The background pass provides a neutral gradient and procedural world XY construction grid at Z=0
  with X/Y cues.
- Meshes use depth testing, admitted normals, bounded clipping from the existing camera, and
  two-sided rendering because arbitrary STL winding is not a safe admission assumption.
- Deterministic neutral colors remain legible against the background. Selected geometry receives a
  strong warm tint and edge treatment.
- Wireframe derives barycentrics from expanded triangle vertex indices, computes derivatives in
  uniform control flow, and discards interiors. It requires no optional device feature. Native
  `POLYGON_MODE_LINE` is not a startup requirement.
- Direct rendering and egui callbacks share the same prepared frame and draw recording path.

## Errors, surface recovery, diagnostics, and teardown

The application owns surface acquisition and applies the library's pure classification:

| Condition | Host action |
|---|---|
| zero width/height | suspend; do not configure or paint |
| first/second timeout | skip and repaint later |
| third consecutive timeout | rebuild shared graphics state or terminate |
| first outdated | reconfigure and skip |
| repeated outdated | rebuild shared graphics state or terminate |
| first lost | reconfigure and skip |
| repeated lost | rebuild shared graphics state or terminate |
| out of memory | fatal; stop retries and shut down/restart orderly |
| first other | one bounded reconfigure |
| repeated other | rebuild shared graphics state or terminate |

Device loss/uncaptured-error handlers are global to eframe's shared device. The application installs
them and feeds the viewport's shared health handle. Both callbacks must also wake/request repaint on
the host event loop so a failure cannot remain invisible while the app is idle. `Unknown` loss
invalidates the shared renderer; `Destroyed` is expected only during ordered teardown; OOM is
terminal until a new graphics state is created.

Each device generation uses a fresh `DeviceHealth`; reusing/resetting the old `Arc` is forbidden
because a late callback from the retired device could poison the replacement. The host must also
serialize custom wgpu error scopes outside viewport construction/preparation/painting. Wgpu's scope
stack is shared across device clones, so an external active scope could capture a viewport allocation
failure before the health callback observes it.

Safe diagnostics expose only actual backend, coarse device class, numeric vendor/device IDs, and an
optional bounded sanitized adapter label. Driver name/info, arbitrary debug strings, environment
variables, handles, and filesystem paths are excluded. Public `Debug` implementations are bounded
summaries and never recurse into expanded vertices or raw display-label paths.

## Frozen public seam

The complete portable API is documented in `apps/macos/crates/lattice-viewport/API.md`. The exact
Windows integration seam is:

```rust,ignore
let health = DeviceHealth::default();
let repaint = egui_context.clone();
device.on_uncaptured_error(
    health.uncaptured_error_handler(move || repaint.request_repaint()),
);
let repaint = egui_context.clone();
device.set_device_lost_callback(
    health.device_lost_callback(move || repaint.request_repaint()),
);

let viewport = WgpuViewport::new(
    &adapter,
    &device,
    &queue,
    RenderTargetSpec::eframe(target_format),
    health,
)?;
let stage = EguiWgpuViewport::new(viewport);

let token: ReplacementToken = stage.with_viewport_mut(WgpuViewport::begin_replacement)?;
let queued: ReplacementQueueOutcome = stage.with_viewport_mut(|viewport| {
    viewport.queue_replacement(token, prepared_meshes, camera_policy)
});

ui.painter().add(stage.paint_callback(stage_rect));
let prepare: Option<Result<WgpuPrepareOutcome, WgpuViewportError>> =
    stage.take_prepare_result();
let paint: Option<WgpuViewportError> = stage.take_paint_error();
```

`ReplacementQueueOutcome` is `Queued | Stale | TooManyMeshes { actual, maximum } |
ExpandedBytesExceeded { actual, maximum }`. `WgpuPrepareOutcome` contains `frame:
WgpuFrameStatus` and `replacement: Option<Result<ReplacementOutcome, WgpuViewportError>>`.
`PhysicalViewport::new(width, height, pixels_per_point)` validates direct-render metadata.
`WgpuRenderTarget::new(color_texture, resolve_texture, depth_texture, physical, spec)` accepts
caller-owned textures, not unchecked views. `WgpuViewportError::is_fatal()` means the current
graphics state must not be retried until rebuild/exit.

## Egui integration sequence

The frozen call order is:

1. Create a fresh `DeviceHealth`; install its two callback helpers with host-wakeup closures on
   eframe's shared device; retain a health clone for Testing/recovery truth.
2. Construct `WgpuViewport::new(&adapter, &device, &queue,
   RenderTargetSpec::eframe(target_format), health)` from that exact render-state generation, then
   wrap it in `EguiWgpuViewport::new`.
3. Prepare STL off-thread; call `begin_replacement`, then `queue_replacement` for the whole batch.
4. Allocate the Stage rect and map pointer input to logical points relative to its top-left origin.
5. Add exactly one `paint_callback(rect)` for that Stage each visible frame.
6. Callback `prepare` updates logical/physical metrics, stages pending resources, writes uniforms,
   and records a bounded error if necessary.
7. Callback `paint` only records the shared draw path into egui's already-open clipped render pass.
8. Drain `take_prepare_result` and `take_paint_error` separately, consume redraw intent, and update
   product truth. Never self-poll while idle.

On rebuild, discard old paint callbacks and every old-token in-flight job, drop the old viewport,
create a fresh graphics state/health/viewport, then requeue the current or prior-valid artifact batch
under a new token. The new scene is empty and its `MeshId`/selection mapping must be rebuilt.

## Validation record

| Platform | Command | Result |
|---|---|---|
| macOS baseline before refactor | `cargo test --manifest-path apps/macos/Cargo.toml -p lattice-viewport --all-targets --locked` | 21 passed, 0 failed (20 unit + native Metal construction smoke) |
| macOS dependency seam | `cargo check --manifest-path apps/macos/Cargo.toml -p lattice-viewport --all-features --locked` | passed |
| provider-free shader validation | `cargo test --manifest-path apps/macos/Cargo.toml -p lattice-viewport --test wgpu_shader` | 2 passed, 0 failed |
| macOS complete viewport gate | `cargo test --manifest-path apps/macos/Cargo.toml -p lattice-viewport --all-targets --all-features --locked` | 64 passed, 0 failed (40 unit, 19 scene, 2 shader, 1 Metal smoke, 1 offscreen Metal, 1 real egui callback) |
| macOS offscreen wgpu | same complete viewport gate plus explicit `wgpu_offscreen -- --nocapture` | 1 passed, 0 failed; Metal, integrated Apple M3 Pro; two-part fixture, resize, depth when copyable, selection, wireframe, suspended/pending, stale, target, transaction invariants |
| macOS bridge compatibility | `cargo test --manifest-path apps/macos/Cargo.toml -p lattice-swift-bridge --lib --locked` | 41 passed, 0 failed; the Rust bridge compiled unchanged and the separate native Metal construction smoke remained green |
| producer warnings-denied lint | `cargo clippy --manifest-path apps/macos/Cargo.toml -p lattice-viewport --all-targets --all-features --locked -- -D warnings` | passed |
| producer repository gates | `cargo fmt --manifest-path apps/macos/Cargo.toml --all -- --check`; provider credentials unset with `uv run ruff check .`; scoped `git diff --check` | all passed |
| Windows viewport warnings-denied lint | `cargo clippy --manifest-path apps/macos/Cargo.toml -p lattice-viewport --all-targets --all-features --locked -- -D warnings` | passed in native run `29620787480` |
| Windows complete viewport gate | `cargo test --manifest-path apps/macos/Cargo.toml --locked -p lattice-viewport --all-targets --all-features` | 58 passed, 0 failed: 35 unit, 19 scene, 2 shader, 1 offscreen, 1 real egui callback |
| Windows explicit egui callback | `cargo test --manifest-path apps/macos/Cargo.toml --locked -p lattice-viewport --all-features --test egui_callback_contract` | 1 passed, 0 failed; real callback mechanics without an eframe surface launch |
| Windows explicit offscreen wgpu | `cargo test --manifest-path apps/macos/Cargo.toml -p lattice-viewport --test wgpu_offscreen --all-features --locked -- --nocapture` | 1 passed, 0 failed; DirectX 12, CPU-class Microsoft Basic Render Driver |
| Windows application tests | `cargo test --manifest-path apps/windows/Cargo.toml --workspace --all-targets --all-features --locked` | 120 passed, 0 failed (107 library + 13 runtime contracts) |
| Windows application warnings-denied lint | `cargo clippy --manifest-path apps/windows/Cargo.toml --workspace --all-targets --all-features --locked -- -D warnings` | passed |
| Windows process-tree ownership | `cargo test --manifest-path apps/macos/Cargo.toml --locked -p lattice-core backend::tests::windows_job_is_kill_on_close_and_reaps_fast_descendant_tree -- --exact --nocapture --test-threads=1` | 1 passed, 0 failed; real descendant existence and bounded Job Object kill/reap assertions |
| Windows release app | `cargo build --manifest-path apps/windows/Cargo.toml --workspace --all-features --release --locked` | passed in 9m07s; `lattice-windows.exe` existence verified |
| Windows package | `apps/windows/scripts/package.ps1`, then `apps/windows/scripts/validate-package.ps1` | exact nine-file internal developer package validated and uploaded as artifact `8422424121`; licenses/notices matched immutable sources |

Final native run failures: **none**. The earlier zero-job workflow-validation failure was fixed by
configuring the runner-local Cargo target at step runtime, and the first executable run exposed a
libtest-prefixed Job Object handshake marker. The isolated parser fix
`1689275b675db6278eae05f2c6b95bd49072c4ae` retained the real process existence and reaping
assertions; the successful full rerun above is the completion authority.

The successful run uploaded `lattice-windows-dev-x64` as artifact
[8422424121](https://github.com/Pious1020/lattice/actions/runs/29620787480/artifacts/8422424121)
with 14-day retention, 7,338,092-byte ZIP size, and SHA-256
`6b6ef38f5a42f5e6c727213e16654413b455148436628b9a869d468a013ad58b`. Independent download
inspection found exactly the x86-64 PE executable plus `Launch-Lattice.cmd`, `VERSION.txt`,
`README.txt`, `PREREQUISITES.txt`, `TESTING.md`, `THIRD_PARTY_NOTICES.md`, `LICENSE`, and `NOTICE`.

## Deterministic complex fixture and evidence

The complex two-part smoke scene uses the committed bounded Raspberry Pi enclosure presentation
shells at `apps/web/assets/pi5-case-base.stl` and `apps/web/assets/pi5-case-lid.stl`, introduced by
commit `d8942a74f04f2d73f52d28a58f59801019fa0017`. They are used only as deterministic renderer
fixtures; their existing illustrative-render disclosure remains in force and they are not release,
fit, physical-safety, or manufacturing evidence.

The offscreen smoke writes ignored local PPM evidence to
`apps/macos/target/viewport-evidence/pi5-case-selection.ppm`. The current 512x384 selection frame
SHA-256 is `a3a08e93b808b142a3357de3500b70d4eb0f392e207f48f7d23835e3e2630753`.
The reviewable PNG is committed at `docs/engineering/windows/evidence/pi5-case-selection.png`
(SHA-256 `bc80c5d979ed9084765095ca9e13b9b4ce9780fc7a4ecb5d753f68366f765726`). Tests assert bounded
cross-driver invariants rather than either exact hash.

![Two-part Raspberry Pi enclosure fixture with the lid selected](evidence/pi5-case-selection.png)

## Known limits and remaining hardware check

- Exact pixels are intentionally not golden-tested across GPU vendors; coverage, depth, selection,
  resize, multi-part, and replacement invariants are bounded instead.
- The portable shader path does not require native polygon line support.
- No software rasterizer dependency is added to production. The hosted completion run selected the
  Windows image's DirectX 12 CPU-class Microsoft Basic Render Driver. That is authoritative for the
  native MSVC/DX12 shader, upload, callback, offscreen, transactional, app, and packaging contracts,
  but it is deliberately not described as hardware or surface-presentation evidence. macOS
  offscreen evidence used a real Metal adapter.
- Before final cofounder exercise, one manual Windows 11 x64 check remains: validate orbit/pan/zoom,
  selection, wireframe, resize/DPI, and device/surface recovery behavior on the actual target GPU and
  driver while confirming the Testing page reports the actual selected backend. Narrator/keyboard
  accessibility and ordered shutdown are part of the same application-owner post-transfer check;
  its exact checklist is `apps/windows/TESTING.md`.

## Rollback

Revert the producer commits (or remove the optional `egui` feature and wgpu module wiring) to return
to the pre-producer native Metal crate. The existing macOS `ViewportController`, bridge ABI,
admission limits, and camera state remain compatibility requirements throughout, so rollback does
not require a saved-document or bridge migration.
