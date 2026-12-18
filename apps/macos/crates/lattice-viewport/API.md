# `lattice-viewport` integration API

This crate owns Lattice's bounded STL admission, portable CAD scene/controller, surface-free wgpu
renderer, optional egui-wgpu adapter, and native Metal/MetalKit compatibility view. It does not
create a window, toolbar, file picker, network client, application surface, or frame submission.
The native Metal deployment target is macOS 26 or newer; the wgpu path targets Windows 11 x64 with
DX12 preferred and Vulkan available as a truthfully reported fallback.

The existing macOS compatibility surface remains:

```rust,ignore
pub const MAX_PREPARED_MESH_EXPANDED_BYTES: usize;
pub const MAX_MESH_DISPLAY_NAME_BYTES: usize = 256;
pub const MAX_ASCII_STL_LINE_BYTES: usize = 4_096;
pub const MIN_VIEWPORT_PIXELS_PER_POINT: f32 = 1.0 / 64.0;
pub const MAX_VIEWPORT_PIXELS_PER_POINT: f32 = 64.0;
pub struct PreparedMesh { /* CPU-only admitted geometry; Send */ }
pub struct ViewportController { /* main-thread native state */ }

#[repr(C)]
pub struct CameraState {
    pub version: u32,
    pub yaw_radians: f32,
    pub pitch_radians: f32,
    pub target_x: f32,
    pub target_y: f32,
    pub target_z: f32,
    pub distance: f32,
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct MeshId(pub u64);

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub enum StandardView { Isometric, Front, Top, Right }

impl ViewportController {
    pub fn new(mtm: objc2::MainThreadMarker) -> Result<Self, ViewportError>;
    pub fn native_view(&self) -> &objc2_app_kit::NSView;
    pub fn load_stl(&self, name: &str, bytes: &[u8]) -> Result<MeshId, ViewportError>;
    pub fn insert_prepared_mesh(&self, mesh: PreparedMesh) -> Result<MeshId, ViewportError>;
    pub fn remove(&self, id: MeshId) -> bool;
    pub fn clear(&self);
    pub fn fit_all(&self);
    pub fn set_standard_view(&self, view: StandardView);
    pub fn set_wireframe(&self, enabled: bool);
    pub fn orbit_by(&self, delta_x_points: f32, delta_y_points: f32);
    pub fn pan_by(&self, delta_x_points: f32, delta_y_points: f32);
    pub fn zoom_by(&self, logarithmic_delta: f32);
    pub fn camera_state(&self) -> CameraState;
    pub fn set_camera_state(&self, state: CameraState) -> bool;
    pub fn select_mesh(&self, id: Option<MeshId>, focus: bool) -> bool;
    pub fn set_camera_changed_callback(&self, callback: Option<CameraChangedCallback>);
    pub fn set_selection_changed_callback(&self, callback: Option<SelectionChangedCallback>);
    pub fn clear_callbacks(&self);
    pub fn request_redraw(&self);
}

pub fn prepare_stl(name: impl Into<String>, bytes: &[u8]) -> Result<PreparedMesh, ViewportError>;
```

The portable scene/render surface adds:

```rust,ignore
pub struct SceneController { /* Send + Sync, no GPU/UI handles */ }
pub struct ViewportMetrics { /* logical points + pixels per point */ }
pub enum PointOrigin { TopLeft, BottomLeft }
pub enum SelectionOrigin { Pointer, Programmatic, SceneMutation }
pub enum SceneEvent { /* bounded scene/visibility/selection/camera/wireframe/viewport events */ }
pub struct ReplacementToken { /* private controller identity + monotonic generation */ }
pub enum ReplacementCameraPolicy { PreserveExact, Fit, Explicit(CameraState) }
pub enum ReplacementOutcome { Applied, Stale }
pub struct ReplacementPlan { /* complete validated CPU plan */ }

pub struct DeviceHealth { /* host-fed shared device state */ }
pub struct AdapterDiagnostics {
    pub backend: GraphicsBackend,
    pub device_class: GraphicsDeviceClass,
    pub vendor_id: u32,
    pub device_id: u32,
    pub label: Option<String>,
}
pub enum GraphicsBackend { DirectX12, Vulkan, Metal, OpenGl, BrowserWebGpu, Noop }
pub enum GraphicsDeviceClass { Discrete, Integrated, Virtual, Cpu, Other }
pub enum DeviceHealthStatus { Healthy, Destroyed, Validation, Internal, Lost, OutOfMemory }
pub struct RenderTargetSpec {
    pub color_format: wgpu::TextureFormat,
    pub depth_format: wgpu::TextureFormat,
    pub sample_count: u32,
}
pub struct PhysicalViewport { /* private, validated physical extent + DPI */ }
pub struct WgpuRenderTarget<'a> { /* caller-owned color/resolve/depth textures */ }
pub struct WgpuViewport { /* Send + Sync, owns scene + GPU resources, no Surface */ }

pub enum GraphicsRecovery {
    SuspendZeroSize,
    RetryLater,
    ReconfigureSurface,
    RebuildGraphics,
    FatalOutOfMemory,
}

pub fn classify_surface_error(
    error: &wgpu::SurfaceError,
    repeated: u8,
) -> GraphicsRecovery;

pub enum ReplacementQueueOutcome {
    Queued,
    Stale,
    TooManyMeshes { actual: usize, maximum: usize },
    ExpandedBytesExceeded { actual: usize, maximum: usize },
}

pub struct WgpuPrepareOutcome {
    pub frame: WgpuFrameStatus,
    pub replacement: Option<Result<ReplacementOutcome, WgpuViewportError>>,
}

impl DeviceHealth {
    pub fn status(&self) -> DeviceHealthStatus;
    pub fn report_device_lost(&self, reason: wgpu::DeviceLostReason);
    pub fn report_out_of_memory(&self);
    pub fn report_uncaptured_error(&self, error: &wgpu::Error);
    pub fn uncaptured_error_handler(
        &self,
        notify_host: impl Fn() + Send + Sync + 'static,
    ) -> std::sync::Arc<dyn wgpu::UncapturedErrorHandler>;
    pub fn device_lost_callback(
        &self,
        notify_host: impl Fn() + Send + Sync + 'static,
    ) -> Box<dyn Fn(wgpu::DeviceLostReason, String) + Send + 'static>;
}

impl DeviceHealthStatus {
    pub const fn recovery(self) -> Option<GraphicsRecovery>;
}

impl ReplacementToken {
    pub fn get(self) -> u64; // generation only; not a cross-controller identity
}

impl ViewportMetrics {
    pub fn new(
        width_points: f32,
        height_points: f32,
        pixels_per_point: f32,
    ) -> Result<Self, SceneError>;
    pub fn width_points(self) -> f32;
    pub fn height_points(self) -> f32;
    pub fn pixels_per_point(self) -> f32;
}

impl RenderTargetSpec {
    pub const fn eframe(color_format: wgpu::TextureFormat) -> Self;
}

impl PhysicalViewport {
    pub fn new(
        width: u32,
        height: u32,
        pixels_per_point: f32,
    ) -> Result<Self, ViewportSizeError>;
    pub const fn width(self) -> u32;
    pub const fn height(self) -> u32;
    pub const fn pixels_per_point(self) -> f32;
    pub const fn is_suspended(self) -> bool;
    pub fn logical_size_points(self) -> [f32; 2];
}

impl<'a> WgpuRenderTarget<'a> {
    pub const fn new(
        color: &'a wgpu::Texture,
        resolve: Option<&'a wgpu::Texture>,
        depth: &'a wgpu::Texture,
        viewport: PhysicalViewport,
        spec: RenderTargetSpec,
    ) -> Self;
    pub const fn viewport(&self) -> PhysicalViewport;
    pub const fn spec(&self) -> RenderTargetSpec;
}

impl WgpuViewport {
    pub fn new(
        adapter: &wgpu::Adapter,
        device: &wgpu::Device,
        queue: &wgpu::Queue,
        target: RenderTargetSpec,
        health: DeviceHealth,
    ) -> Result<Self, WgpuViewportError>;
    pub fn diagnostics(&self) -> &AdapterDiagnostics;
    pub fn target_spec(&self) -> RenderTargetSpec;
    pub fn begin_replacement(&mut self) -> Result<ReplacementToken, SceneError>;
    pub fn queue_replacement(
        &mut self,
        token: ReplacementToken,
        meshes: impl IntoIterator<Item = PreparedMesh>,
        camera_policy: ReplacementCameraPolicy,
    ) -> ReplacementQueueOutcome;
    pub fn prepare(
        &mut self,
        metrics: ViewportMetrics,
        physical_viewport: PhysicalViewport,
    ) -> Result<WgpuPrepareOutcome, WgpuViewportError>;
    pub fn paint_into_pass(
        &self,
        pass: &mut wgpu::RenderPass<'_>,
    ) -> Result<WgpuFrameStatus, WgpuViewportError>;
    pub fn render_to_view(
        &self,
        encoder: &mut wgpu::CommandEncoder,
        target: WgpuRenderTarget<'_>,
    ) -> Result<WgpuFrameStatus, WgpuViewportError>;
    // Camera, fit/views, selection/raycast, visibility, wireframe, redraw, events, and text truth
    // delegate to the same SceneController contract.
}

#[cfg(feature = "egui")]
pub struct EguiWgpuViewport { /* cloneable Arc/Mutex callback host */ }

#[cfg(feature = "egui")]
impl EguiWgpuViewport {
    pub fn new(viewport: WgpuViewport) -> Self;
    pub fn with_viewport<R>(&self, read: impl FnOnce(&WgpuViewport) -> R) -> R;
    pub fn with_viewport_mut<R>(&self, mutate: impl FnOnce(&mut WgpuViewport) -> R) -> R;
    pub fn paint_callback(&self, rect: egui::Rect) -> egui::PaintCallback;
    pub fn take_prepare_result(
        &self,
    ) -> Option<Result<WgpuPrepareOutcome, WgpuViewportError>>;
    pub fn take_paint_error(&self) -> Option<WgpuViewportError>;
}
```

`WgpuViewport` retains clones of the supplied device and queue so its own resources and writes use
those handles. Wgpu exposes no public device identity for adapters, encoders, or texture views, so
the caller must supply the adapter that created the device/queue and must use that same device for
every later encoder and `WgpuRenderTarget` texture. The library creates whole-texture default views
and checks actual backing format, dimension, extent, mip/layer count, attachment usage, sample count,
resolve presence, and DPI metadata, but cannot prove device identity.

Each graphics-device generation needs a fresh `DeviceHealth`. Never reset/reuse the old handle:
late callbacks from the retired device could otherwise poison the new generation. Before
`WgpuViewport::new`, install the callbacks from the fresh health handle exactly once on that shared
device. Each callback must also wake the application event loop; merely changing the atomic health
state is insufficient for a demand-driven, idle eframe app:

```rust,ignore
let health = DeviceHealth::default();
let host_health = health.clone(); // retain for recovery/Testing-page status
let repaint = egui_context.clone();
render_state
    .device
    .on_uncaptured_error(health.uncaptured_error_handler(move || repaint.request_repaint()));
let repaint = egui_context.clone();
render_state
    .device
    .set_device_lost_callback(health.device_lost_callback(move || repaint.request_repaint()));

let viewport = WgpuViewport::new(
    &render_state.adapter,
    &render_state.device,
    &render_state.queue,
    RenderTargetSpec::eframe(render_state.target_format),
    health,
)?;
let stage = EguiWgpuViewport::new(viewport);
```

The host must not leave a wgpu error scope active or concurrently push/pop scopes while calling
viewport construction, preparation, or paint methods. Wgpu's error-scope stack is global across
device clones; an external scope could capture a viewport OOM/validation event before the shared
health callback sees it. Serialize such custom GPU work outside viewport calls.

On graphics rebuild, remove old queued paint callbacks, drop the old viewport/render state, create a
fresh adapter/device/queue and fresh health handle, install the new callbacks, then create a new
viewport. A new viewport starts with an empty CPU/GPU scene and a new token scope: requeue the app's
current or prior-valid artifact batch under a fresh token, invalidate old `MeshId`/selection mappings,
and discard every in-flight job carrying an old viewport token.

## Portable scene and transactional replacement

`SceneController` owns deterministic ascending display order, monotonic nonzero mesh IDs, singular
selection, per-mesh visibility, camera/wireframe state, accurate closest-triangle picking, bounded
events, demand redraw intent, and a bounded textual scene projection. Pointer positions are logical
points and explicitly declare top-left (egui) or bottom-left (AppKit) origin. Physical size and DPI
remain separate, so high-DPI rendering does not scale pointer gestures twice.
Pixels-per-point is constrained to the finite range `[1/64, 64]`, and logical/physical agreement is
checked in pixel space with tolerance for one rounded edge pixel.

Call `begin_replacement` before off-thread preparation. After every input has passed the existing
`prepare_stl` path, queue the whole batch. `prepare` validates the CPU plan, assigns provisional
never-reused IDs, validates device limits, and creates every GPU resource while the prior scene is
still live. Only then do infallible CPU/GPU ownership swaps commit the batch. A newer token makes an
older plan `Stale`. Invalid camera policy, bounds/limit rejection, or nonfatal staging failure leaves
the exact prior scene, selection, camera, and GPU resources intact and prepares that prior scene for
drawing. `PreserveExact` also preserves camera gestures made while off-thread work was in flight.
Tokens are scoped to one controller generation, so an off-thread result from a retired viewport is
always stale even when both generations happen to expose the same numeric `token.get()` value.
Successful replacement installs all-new monotonic IDs, clears selection, preserves wireframe, and
emits scene/selection/camera events in that order as applicable; the host must remap app identities.

## Wgpu and egui ownership

The application owns the window, `wgpu::Surface`, configuration, frame acquisition/presentation,
command submission, event loop, repaint scheduling, and device-global lost/uncaptured-error hooks.
`WgpuViewport` only creates buffers, bind groups, shaders, and pipelines and records draws into a
caller pass/target. Zero extent returns `SuspendedZeroSize` without configuring a surface or
mutating scene/camera or consuming queued replacement work on a healthy device. Device-health
failure reporting takes precedence even while minimized.

Enable crate feature `egui` for `EguiWgpuViewport`. Construct it from eframe's adapter/device/queue,
use `NativeOptions.depth_buffer = 24` and `multisampling = 0`, and add exactly one
`paint_callback(rect)` for the Stage per visible frame. The callback's `prepare` performs pending
uploads and uniform writes; `paint` records only into egui's already-open viewport/scissor-clipped
pass. `take_prepare_result` reports frame preparation and the nested replacement result;
`take_paint_error` separately reports a later recording failure so it cannot erase an already
applied transaction. Drain both, consume redraw intent, and call `Context::request_repaint`; the
viewport never self-polls while idle, so the device callbacks above must also request a repaint.

Runtime wireframe is barycentric WGSL over the admitted expanded triangle vertices. It does not
request `POLYGON_MODE_LINE` or any other optional device feature. The same shader provides a neutral
procedural XY grid, lit depth-tested geometry, deterministic distinct colors, and a strong selected
tint/edge. The exact included shader is parsed and validated by Naga in tests.

Safe adapter diagnostics include only actual backend, coarse device class, numeric vendor/device
IDs, and a bounded sanitized label. Driver/driver-info strings, environment variables, handles, and
paths are never serialized. Surface errors map through `classify_surface_error`; OOM stops retries,
while timeout/outdated/first-loss actions remain explicit and bounded.

`ViewportController` is deliberately main-thread-only. Construct it with a
`MainThreadMarker`, retain it for at least as long as its view is installed, and call every method
from AppKit's main thread. It is neither `Send` nor `Sync`. Its private `MTKView` subclass exists
only to receive native pointer and trackpad events; rendering remains in an `MTKViewDelegate`.
The checked-in `.metal` source is embedded in the Rust binary and compiled through Metal's native
`newLibraryWithSource` API. This fixed-source path is deterministic and does not require a runtime
file lookup or the optional Xcode Metal command-line component. The clear color resolves AppKit's
semantic window background for the view's current light or dark appearance.

## Coordinates and views

Lattice uses a right-handed CAD convention: +X is right, +Y is back, and +Z is up. The portable wgpu
construction grid is the fixed world XY plane at Z=0; the native Metal compatibility renderer keeps
its existing below-bounds ground grid. Front looks from -Y toward +Y, Right looks from +X toward -X,
Top looks from +Z toward -Z with +Y at the top of the view, and Isometric looks from the
`(1, -1, 1)` octant.

## Native input

- Primary drag: orbit around the focus point.
- Secondary drag, middle drag, or Option-primary drag: pan.
- Scroll wheel or trackpad scroll: zoom.
- Trackpad pinch: zoom.
- Primary click without a drag: select the nearest intersected mesh and focus it.

Distance, pitch, and projection planes are clamped to avoid singular matrices. The view is idle
and redraws on demand except while a drag is active, when MetalKit runs at its preferred smooth
rate. Loading, removal, resize, camera, selection, and wireframe changes all request a redraw.
Programmatic orbit and pan inputs are point deltas; zoom is logarithmic. Nonfinite input is ignored
and finite input is bounded before camera math. Camera state version 1 contains only the stable pose;
restoration validates all fields, normalizes yaw, clamps pitch and distance, and preserves the
viewport-owned fit/projection data. Validation constructs a candidate camera and rejects it
atomically when its eye, view, or projection would be degenerate or nonfinite. The exact Top
orientation is inferred from its canonical yaw/pitch pair, so ABI-v1 state round-trips without a
layout change.

Camera and selection callbacks execute synchronously on the main thread only after mutable scene
borrows have ended, so a callback may read or update the viewport. It must not destroy the source
viewport before returning. Selection callbacks use `None` for clear. Foreign bridges must clear
callbacks before releasing callback contexts; controller destruction also clears both callbacks.
Controller operations take shared references and keep mutation behind main-thread `RefCell` state,
so the bridge never holds an aliased Rust `&mut` across a foreign callback.

## App integration

```rust,ignore
let mtm = objc2::MainThreadMarker::new().expect("AppKit must run on the main thread");
let mut viewport = lattice_viewport::ViewportController::new(mtm)?;
split_view.addArrangedSubview(viewport.native_view());

let first = viewport.load_stl("base.stl", &base_bytes)?;
let _lid = viewport.load_stl("lid.stl", &lid_bytes)?;
viewport.fit_all();

// Later, when a run or artifact disappears:
viewport.remove(first);
```

`load_stl` accepts ASCII and binary STL bytes. It rejects an empty or greater-than-256-byte UTF-8
display name (`DisplayNameTooLong`), empty/oversized input, nonfinite coordinates, unreasonable
complexity, and degenerate-only geometry with `ViewportError`. A missing Metal device is reported as
`ViewportError::MetalUnavailable`; there is no browser or screenshot fallback.

Admission streams triangles directly into the existing expanded GPU layout and stops after the
triangle bound, avoiding an unbounded intermediate indexed mesh. ASCII source lines are capped at
4,096 bytes, and parser diagnostics are mapped to bounded categories rather than retaining source
tokens or machine-specific text. Public `Debug` output is likewise summary-only and never includes
raw display paths or expanded vertices.

Production callers should use the two-phase API: call `prepare_stl` on a background worker, move
the resulting CPU-only `PreparedMesh` to the main actor, and pass it to
`insert_prepared_mesh`. Preparation performs the same decode, admission limits, and deterministic
normal generation as `load_stl` without creating AppKit or Metal state. Insertion consumes the
prepared mesh on both success and failure. `load_stl` remains as the synchronous compatibility
wrapper for existing callers and small tests.
`PreparedMesh::expanded_byte_count()` reports retained expanded vertex bytes;
the Swift bridge uses it with a worst-case pre-reservation to enforce its
process-wide prepared-handle count and aggregate-memory limits.
