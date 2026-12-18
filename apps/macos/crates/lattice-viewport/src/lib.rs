//! Portable STL scene and wgpu viewport for Lattice, with a native MetalKit compatibility backend.
//!
//! Geometry admission, scene truth, and camera math stay GPU-independent. The AppKit-facing
//! controller remains available on macOS while Windows and offscreen hosts use the surface-free
//! wgpu renderer.

mod camera;
#[cfg(feature = "egui")]
mod egui_wgpu;
mod error;
mod mesh;
mod scene;
mod wgpu_renderer;
mod wgpu_support;
mod wgpu_viewport;

#[cfg(target_os = "macos")]
mod renderer;

pub use camera::{CAMERA_STATE_VERSION, CameraState};
#[cfg(feature = "egui")]
pub use egui_wgpu::EguiWgpuViewport;
pub use error::ViewportError;
pub use mesh::{
    MAX_ASCII_STL_LINE_BYTES, MAX_MESH_DISPLAY_NAME_BYTES, MAX_PREPARED_MESH_EXPANDED_BYTES,
    MAX_STL_BYTES, PreparedMesh, prepare_stl,
};
pub use scene::{
    EventDrain, MAX_PENDING_SCENE_EVENTS, MAX_SCENE_EVENT_DRAIN, MAX_SCENE_EXPANDED_BYTES,
    MAX_SCENE_MESHES, MAX_SCENE_TEXT_BYTES, MAX_VIEWPORT_PIXELS_PER_POINT,
    MIN_VIEWPORT_PIXELS_PER_POINT, PointOrigin, RayHit, ReplacementCameraPolicy,
    ReplacementOutcome, ReplacementPlan, ReplacementToken, SceneController, SceneError, SceneEvent,
    SceneMeshView, SelectionOrigin, ViewportMetrics,
};
pub use wgpu_renderer::{WgpuFrameStatus, WgpuRenderTarget, WgpuViewportError};
pub use wgpu_support::{
    AdapterDiagnostics, DeviceHealth, DeviceHealthStatus, GraphicsBackend, GraphicsDeviceClass,
    GraphicsRecovery, PhysicalViewport, RenderTargetSpec, ViewportSizeError, WireframeStrategy,
    classify_surface_error,
};
pub use wgpu_viewport::{ReplacementQueueOutcome, WgpuPrepareOutcome, WgpuViewport};

/// Stable identifier assigned to a loaded mesh.
#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct MeshId(pub u64);

/// Canonical views for Lattice's right-handed, Z-up CAD coordinate system.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub enum StandardView {
    Isometric,
    Front,
    Top,
    Right,
}

#[cfg(target_os = "macos")]
pub use renderer::{CameraChangedCallback, SelectionChangedCallback, ViewportController};
