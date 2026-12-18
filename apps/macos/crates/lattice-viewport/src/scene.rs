use std::collections::VecDeque;
use std::sync::atomic::{AtomicU64, Ordering};

use glam::{Vec2, Vec3};
use thiserror::Error;

use crate::camera::Camera;
use crate::mesh::{Bounds, GpuVertex};
use crate::{
    CameraState, MAX_PREPARED_MESH_EXPANDED_BYTES, MeshId, PreparedMesh, StandardView,
    ViewportError,
};

/// Maximum number of independently addressable meshes retained by one scene.
pub const MAX_SCENE_MESHES: usize = 1_024;
/// Maximum expanded CPU geometry retained by one scene (512 MiB).
pub const MAX_SCENE_EXPANDED_BYTES: usize = 512 * 1024 * 1024;
/// Maximum number of queued scene events. Older events are counted and discarded.
pub const MAX_PENDING_SCENE_EVENTS: usize = 256;
/// Maximum number of events returned by one drain operation.
pub const MAX_SCENE_EVENT_DRAIN: usize = 128;
/// Hard byte bound for [`SceneController::text_projection`].
pub const MAX_SCENE_TEXT_BYTES: usize = 4_096;

const DEFAULT_WIDTH_POINTS: f32 = 640.0;
const DEFAULT_HEIGHT_POINTS: f32 = 480.0;
const MAX_VIEWPORT_EXTENT_POINTS: f32 = 1_000_000.0;
pub const MIN_VIEWPORT_PIXELS_PER_POINT: f32 = 1.0 / 64.0;
pub const MAX_VIEWPORT_PIXELS_PER_POINT: f32 = 64.0;
const PROJECTED_NAME_CHARACTERS: usize = 96;
const SELECTED_COLOR: [f32; 4] = [1.0, 0.72, 0.18, 1.0];
static NEXT_CONTROLLER_ID: AtomicU64 = AtomicU64::new(1);

/// Validation failures specific to renderer-independent scene state.
#[derive(Debug, Error)]
pub enum SceneError {
    #[error(transparent)]
    Viewport(#[from] ViewportError),
    #[error("a scene would contain {actual} meshes; the limit is {maximum}")]
    TooManyMeshes { actual: usize, maximum: usize },
    #[error("a scene would retain {actual} expanded geometry bytes; the limit is {maximum} bytes")]
    ExpandedBytesExceeded { actual: usize, maximum: usize },
    #[error(
        "invalid logical viewport metrics ({width_points} x {height_points} points at {pixels_per_point} pixels per point)"
    )]
    InvalidViewportMetrics {
        width_points: f32,
        height_points: f32,
        pixels_per_point: f32,
    },
    #[error("the explicit replacement camera state is invalid for the replacement scene")]
    InvalidCameraState,
    #[error("scene geometry cannot be represented by finite camera and render matrices")]
    UnrenderableGeometry,
    #[error("replacement tokens are exhausted")]
    ReplacementTokenExhausted,
}

/// Logical viewport dimensions plus display-density metadata.
///
/// Pointer APIs consume logical points. `pixels_per_point` is retained for render-target sizing
/// and never changes the logical camera interaction scale.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct ViewportMetrics {
    width_points: f32,
    height_points: f32,
    pixels_per_point: f32,
}

impl ViewportMetrics {
    pub fn new(
        width_points: f32,
        height_points: f32,
        pixels_per_point: f32,
    ) -> Result<Self, SceneError> {
        let valid = width_points.is_finite()
            && height_points.is_finite()
            && pixels_per_point.is_finite()
            && (0.0..=MAX_VIEWPORT_EXTENT_POINTS).contains(&width_points)
            && (0.0..=MAX_VIEWPORT_EXTENT_POINTS).contains(&height_points)
            && (MIN_VIEWPORT_PIXELS_PER_POINT..=MAX_VIEWPORT_PIXELS_PER_POINT)
                .contains(&pixels_per_point);
        if !valid {
            return Err(SceneError::InvalidViewportMetrics {
                width_points,
                height_points,
                pixels_per_point,
            });
        }
        Ok(Self {
            width_points,
            height_points,
            pixels_per_point,
        })
    }

    #[must_use]
    pub fn width_points(self) -> f32 {
        self.width_points
    }

    #[must_use]
    pub fn height_points(self) -> f32 {
        self.height_points
    }

    #[must_use]
    pub fn pixels_per_point(self) -> f32 {
        self.pixels_per_point
    }

    /// Rounded physical render-target size. A minimized logical extent remains zero.
    #[must_use]
    pub fn physical_size_pixels(self) -> (u32, u32) {
        (
            (self.width_points * self.pixels_per_point).round() as u32,
            (self.height_points * self.pixels_per_point).round() as u32,
        )
    }
}

impl Default for ViewportMetrics {
    fn default() -> Self {
        Self {
            width_points: DEFAULT_WIDTH_POINTS,
            height_points: DEFAULT_HEIGHT_POINTS,
            pixels_per_point: 1.0,
        }
    }
}

/// Coordinate origin used to interpret a logical pointer position.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PointOrigin {
    /// `(0, 0)` is the upper-left corner, as in egui pointer coordinates.
    TopLeft,
    /// `(0, 0)` is the lower-left corner, as in the existing native viewport.
    BottomLeft,
}

/// Why a singular selection changed, allowing hosts to suppress programmatic feedback loops.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum SelectionOrigin {
    Pointer,
    Programmatic,
    SceneMutation,
}

/// A bounded, renderer-independent state notification.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum SceneEvent {
    SceneChanged,
    MeshVisibilityChanged {
        id: MeshId,
        visible: bool,
    },
    SelectionChanged {
        selected: Option<MeshId>,
        origin: SelectionOrigin,
    },
    CameraChanged(CameraState),
    WireframeChanged(bool),
    ViewportChanged(ViewportMetrics),
}

/// One bounded event-drain result.
#[derive(Debug)]
pub struct EventDrain {
    events: Vec<SceneEvent>,
    discarded_before_drain: u64,
}

impl EventDrain {
    #[must_use]
    pub fn events(&self) -> &[SceneEvent] {
        &self.events
    }

    #[must_use]
    pub fn discarded_before_drain(&self) -> u64 {
        self.discarded_before_drain
    }

    #[must_use]
    pub fn into_events(self) -> Vec<SceneEvent> {
        self.events
    }
}

/// Exact nearest-triangle ray hit.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct RayHit {
    id: MeshId,
    triangle_index: usize,
    distance: f32,
    position: Vec3,
}

impl RayHit {
    #[must_use]
    pub fn mesh_id(self) -> MeshId {
        self.id
    }

    #[must_use]
    pub fn triangle_index(self) -> usize {
        self.triangle_index
    }

    #[must_use]
    pub fn distance(self) -> f32 {
        self.distance
    }

    #[must_use]
    pub fn position(self) -> [f32; 3] {
        self.position.to_array()
    }
}

/// Controller-scoped monotonic nonzero generation authorizing one replacement attempt.
#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct ReplacementToken {
    controller_id: u64,
    generation: u64,
}

impl ReplacementToken {
    #[must_use]
    pub fn get(self) -> u64 {
        self.generation
    }
}

/// Camera behavior applied atomically with a prepared scene replacement.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum ReplacementCameraPolicy {
    /// Preserve the complete current camera, including fit and clipping metadata.
    PreserveExact,
    /// Fit the camera to the replacement's visible bounds.
    Fit,
    /// Validate and install the supplied public pose against replacement bounds.
    Explicit(CameraState),
}

/// Result of committing a fully staged replacement.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ReplacementOutcome {
    Applied,
    Stale,
}

#[derive(Debug)]
struct SceneMesh {
    id: MeshId,
    prepared: PreparedMesh,
    visible: bool,
    base_color: [f32; 4],
}

impl SceneMesh {
    fn new(id: MeshId, prepared: PreparedMesh) -> Self {
        Self {
            id,
            base_color: readable_mesh_color(id),
            prepared,
            visible: true,
        }
    }

    fn expanded_byte_count(&self) -> usize {
        self.prepared.expanded_byte_count()
    }
}

/// Borrowed scene metadata used by render backends and structured UI.
#[derive(Clone, Copy)]
pub struct SceneMeshView<'a> {
    mesh: &'a SceneMesh,
    selected: bool,
}

impl std::fmt::Debug for SceneMeshView<'_> {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("SceneMeshView")
            .field("id", &self.id())
            .field("display_name", &self.display_name())
            .field("visible", &self.visible())
            .field("selected", &self.selected())
            .finish_non_exhaustive()
    }
}

impl<'a> SceneMeshView<'a> {
    #[must_use]
    pub fn id(self) -> MeshId {
        self.mesh.id
    }

    #[must_use]
    pub fn display_name(self) -> &'a str {
        self.mesh.prepared.display_name()
    }

    #[must_use]
    pub fn triangle_count(self) -> usize {
        self.mesh.prepared.triangle_count()
    }

    #[must_use]
    pub fn expanded_byte_count(self) -> usize {
        self.mesh.expanded_byte_count()
    }

    #[must_use]
    pub fn visible(self) -> bool {
        self.mesh.visible
    }

    #[must_use]
    pub fn selected(self) -> bool {
        self.selected
    }

    #[must_use]
    pub fn base_color(self) -> [f32; 4] {
        self.mesh.base_color
    }

    #[must_use]
    pub fn display_color(self) -> [f32; 4] {
        if self.selected {
            SELECTED_COLOR
        } else {
            self.mesh.base_color
        }
    }

    #[must_use]
    pub fn bounds(self) -> ([f32; 3], [f32; 3]) {
        let bounds = self.mesh.prepared.parsed().bounds;
        (bounds.min.to_array(), bounds.max.to_array())
    }

    pub(crate) fn prepared(self) -> &'a PreparedMesh {
        &self.mesh.prepared
    }
}

/// Validated CPU replacement plan. Backends may upload every [`Self::meshes`] entry before
/// committing, so GPU allocation failure cannot partially mutate CPU scene state.
#[derive(Debug)]
pub struct ReplacementPlan {
    token: ReplacementToken,
    meshes: Vec<SceneMesh>,
    expanded_bytes: usize,
    visible_bounds: Option<Bounds>,
    replacement_camera: Option<Camera>,
}

impl ReplacementPlan {
    #[must_use]
    pub fn token(&self) -> ReplacementToken {
        self.token
    }

    #[must_use]
    pub fn mesh_count(&self) -> usize {
        self.meshes.len()
    }

    #[must_use]
    pub fn expanded_byte_count(&self) -> usize {
        self.expanded_bytes
    }

    /// IDs reserved for this plan. Once returned by successful planning, these IDs are never
    /// reused even when the plan is abandoned, staged unsuccessfully, or committed stale.
    pub fn planned_ids(&self) -> impl ExactSizeIterator<Item = MeshId> + '_ {
        self.meshes.iter().map(|mesh| mesh.id)
    }

    #[must_use]
    pub fn visible_bounds(&self) -> Option<([f32; 3], [f32; 3])> {
        self.visible_bounds
            .map(|bounds| (bounds.min.to_array(), bounds.max.to_array()))
    }

    pub(crate) fn meshes(&self) -> impl ExactSizeIterator<Item = SceneMeshView<'_>> {
        self.meshes.iter().map(|mesh| SceneMeshView {
            mesh,
            selected: false,
        })
    }
}

/// Pure scene and interaction state shared by native and portable renderers.
///
/// This type intentionally contains no GPU handles, callbacks, `Rc`, or interior mutability. It is
/// therefore both `Send` and `Sync`; callers still provide their own synchronization when sharing
/// a mutable controller. Events and textual projection are explicitly bounded.
pub struct SceneController {
    controller_id: u64,
    meshes: Vec<SceneMesh>,
    next_mesh_id: u64,
    expanded_bytes: usize,
    selected: Option<MeshId>,
    camera: Camera,
    metrics: ViewportMetrics,
    wireframe: bool,
    redraw_requested: bool,
    events: VecDeque<SceneEvent>,
    discarded_events: u64,
    last_replacement_generation: u64,
    active_replacement: Option<ReplacementToken>,
}

impl std::fmt::Debug for SceneController {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("SceneController")
            .field("mesh_count", &self.meshes.len())
            .field("expanded_bytes", &self.expanded_bytes)
            .field("selected", &self.selected)
            .field("camera", &self.camera.state())
            .field("metrics", &self.metrics)
            .field("wireframe", &self.wireframe)
            .field("redraw_requested", &self.redraw_requested)
            .field("pending_event_count", &self.events.len())
            .field("discarded_events", &self.discarded_events)
            .field("active_replacement", &self.active_replacement)
            .finish()
    }
}

impl Default for SceneController {
    fn default() -> Self {
        Self::new()
    }
}

impl SceneController {
    #[must_use]
    pub fn new() -> Self {
        let metrics = ViewportMetrics::default();
        let mut camera = Camera::default();
        let _accepted = camera.set_viewport_size(metrics.width_points, metrics.height_points);
        Self {
            controller_id: NEXT_CONTROLLER_ID
                .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |value| {
                    value.checked_add(1)
                })
                .expect("scene-controller identity space exhausted"),
            meshes: Vec::new(),
            next_mesh_id: 1,
            expanded_bytes: 0,
            selected: None,
            camera,
            metrics,
            wireframe: false,
            redraw_requested: true,
            events: VecDeque::with_capacity(MAX_PENDING_SCENE_EVENTS),
            discarded_events: 0,
            last_replacement_generation: 0,
            active_replacement: None,
        }
    }

    #[must_use]
    pub fn metrics(&self) -> ViewportMetrics {
        self.metrics
    }

    /// Updates logical dimensions and DPI metadata. Zero dimensions represent a minimized target.
    pub fn set_viewport_metrics(
        &mut self,
        width_points: f32,
        height_points: f32,
        pixels_per_point: f32,
    ) -> Result<bool, SceneError> {
        let metrics = ViewportMetrics::new(width_points, height_points, pixels_per_point)?;
        if metrics == self.metrics {
            return Ok(false);
        }
        let mut camera = self.camera;
        let before_camera = self.camera.state();
        if width_points > 0.0
            && height_points > 0.0
            && !camera.set_viewport_size(width_points, height_points)
        {
            return Err(SceneError::UnrenderableGeometry);
        }
        self.metrics = metrics;
        self.camera = camera;
        self.push_event(SceneEvent::ViewportChanged(metrics));
        if self.camera.state() != before_camera {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
        }
        self.redraw_requested = true;
        Ok(true)
    }

    #[must_use]
    pub fn mesh_count(&self) -> usize {
        self.meshes.len()
    }

    #[must_use]
    pub fn expanded_byte_count(&self) -> usize {
        self.expanded_bytes
    }

    pub fn meshes(&self) -> impl ExactSizeIterator<Item = SceneMeshView<'_>> {
        let selected = self.selected;
        self.meshes.iter().map(move |mesh| SceneMeshView {
            mesh,
            selected: selected == Some(mesh.id),
        })
    }

    #[must_use]
    pub fn mesh(&self, id: MeshId) -> Option<SceneMeshView<'_>> {
        self.meshes
            .iter()
            .find(|mesh| mesh.id == id)
            .map(|mesh| SceneMeshView {
                mesh,
                selected: self.selected == Some(id),
            })
    }

    #[must_use]
    pub fn visible_bounds(&self) -> Option<([f32; 3], [f32; 3])> {
        self.visible_bounds_internal()
            .map(|bounds| (bounds.min.to_array(), bounds.max.to_array()))
    }

    pub(crate) fn visible_bounds_internal(&self) -> Option<Bounds> {
        combined_visible_bounds(&self.meshes)
    }

    /// Camera values needed to populate backend draw uniforms.
    pub(crate) fn render_camera(&self) -> (glam::Mat4, Vec3) {
        (self.camera.view_projection(), self.camera.eye_position())
    }

    /// Camera values that would become live if `plan` commits, without mutating scene truth.
    pub(crate) fn render_camera_for_plan(
        &self,
        plan: &ReplacementPlan,
    ) -> Result<(glam::Mat4, Vec3), SceneError> {
        let camera = self.replacement_camera_for_current_metrics(plan)?;
        let camera = camera.unwrap_or(self.camera);
        Ok((camera.view_projection(), camera.eye_position()))
    }

    /// Inserts one admitted mesh, assigns a never-reused ID, and fits all visible geometry.
    pub fn insert_prepared_mesh(&mut self, prepared: PreparedMesh) -> Result<MeshId, SceneError> {
        let new_count = self
            .meshes
            .len()
            .checked_add(1)
            .ok_or(SceneError::TooManyMeshes {
                actual: usize::MAX,
                maximum: MAX_SCENE_MESHES,
            })?;
        ensure_mesh_count(new_count)?;
        let mesh_bytes = prepared.expanded_byte_count();
        ensure_prepared_size(mesh_bytes)?;
        let expanded_bytes = self.expanded_bytes.checked_add(mesh_bytes).ok_or(
            SceneError::ExpandedBytesExceeded {
                actual: usize::MAX,
                maximum: MAX_SCENE_EXPANDED_BYTES,
            },
        )?;
        ensure_expanded_bytes(expanded_bytes)?;
        let id = MeshId(self.next_mesh_id);
        let next_mesh_id = self
            .next_mesh_id
            .checked_add(1)
            .ok_or(ViewportError::MeshIdExhausted)?;
        let next_bounds = self
            .visible_bounds_internal()
            .map_or(prepared.parsed().bounds, |bounds| {
                bounds.union(prepared.parsed().bounds)
            });
        let mut camera = self.camera;
        if !camera.fit(Some(next_bounds)) {
            return Err(SceneError::UnrenderableGeometry);
        }

        let before_camera = self.camera.state();
        self.meshes.push(SceneMesh::new(id, prepared));
        self.expanded_bytes = expanded_bytes;
        self.next_mesh_id = next_mesh_id;
        self.camera = camera;
        self.push_event(SceneEvent::SceneChanged);
        if self.camera.state() != before_camera {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
        }
        self.redraw_requested = true;
        Ok(id)
    }

    /// Removes one mesh. IDs remain consumed and are never reused.
    pub fn remove_mesh(&mut self, id: MeshId) -> bool {
        let Some(index) = self.meshes.iter().position(|mesh| mesh.id == id) else {
            return false;
        };
        let before_camera = self.camera.state();
        let before_selection = self.selected;
        let removed = self.meshes.remove(index);
        self.expanded_bytes -= removed.expanded_byte_count();
        if self.selected == Some(id) {
            self.selected = None;
        }
        self.camera.fit(self.visible_bounds_internal());
        self.push_event(SceneEvent::SceneChanged);
        if self.selected != before_selection {
            self.push_event(SceneEvent::SelectionChanged {
                selected: self.selected,
                origin: SelectionOrigin::SceneMutation,
            });
        }
        if self.camera.state() != before_camera {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
        }
        self.redraw_requested = true;
        true
    }

    /// Clears loaded meshes while preserving monotonic ID allocation.
    pub fn clear(&mut self) {
        if self.meshes.is_empty() {
            return;
        }
        let before_camera = self.camera.state();
        let before_selection = self.selected;
        self.meshes.clear();
        self.expanded_bytes = 0;
        self.selected = None;
        self.camera.fit(None);
        self.push_event(SceneEvent::SceneChanged);
        if self.selected != before_selection {
            self.push_event(SceneEvent::SelectionChanged {
                selected: None,
                origin: SelectionOrigin::SceneMutation,
            });
        }
        if self.camera.state() != before_camera {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
        }
        self.redraw_requested = true;
    }

    /// Changes draw and picking visibility. Hiding the selected mesh clears selection once.
    pub fn set_mesh_visible(&mut self, id: MeshId, visible: bool) -> bool {
        let Some(mesh) = self.meshes.iter_mut().find(|mesh| mesh.id == id) else {
            return false;
        };
        if mesh.visible == visible {
            return true;
        }
        mesh.visible = visible;
        let selection_cleared = !visible && self.selected == Some(id);
        if selection_cleared {
            self.selected = None;
        }
        self.push_event(SceneEvent::MeshVisibilityChanged { id, visible });
        if selection_cleared {
            self.push_event(SceneEvent::SelectionChanged {
                selected: None,
                origin: SelectionOrigin::SceneMutation,
            });
        }
        self.redraw_requested = true;
        true
    }

    #[must_use]
    pub fn selected_mesh(&self) -> Option<MeshId> {
        self.selected
    }

    /// Selects at most one visible mesh. Repeating a selection emits no duplicate event.
    pub fn select_mesh(&mut self, id: Option<MeshId>, focus: bool) -> bool {
        self.select_mesh_with_origin(id, focus, SelectionOrigin::Programmatic)
    }

    fn select_mesh_with_origin(
        &mut self,
        id: Option<MeshId>,
        focus: bool,
        origin: SelectionOrigin,
    ) -> bool {
        let focus_metrics = match id {
            Some(id) => {
                let Some(mesh) = self
                    .meshes
                    .iter()
                    .find(|mesh| mesh.id == id && mesh.visible)
                else {
                    return false;
                };
                Some((
                    mesh.prepared.parsed().centroid,
                    mesh.prepared.parsed().radius,
                ))
            }
            None => None,
        };
        let before_selection = self.selected;
        let before_camera = self.camera.state();
        self.selected = id;
        if focus {
            if let Some((center, radius)) = focus_metrics {
                self.camera.focus(center, radius);
            }
        }
        let selection_changed = self.selected != before_selection;
        let camera_changed = self.camera.state() != before_camera;
        if selection_changed || camera_changed {
            if selection_changed {
                self.push_event(SceneEvent::SelectionChanged {
                    selected: self.selected,
                    origin,
                });
            }
            if camera_changed {
                self.push_event(SceneEvent::CameraChanged(self.camera.state()));
            }
            self.redraw_requested = true;
        }
        true
    }

    /// Returns the nearest exact visible-triangle hit for a logical pointer position.
    #[must_use]
    pub fn raycast(&self, point: [f32; 2], origin: PointOrigin) -> Option<RayHit> {
        let (ray_origin, ray_direction) = self.ray_for_point(point, origin)?;
        self.raycast_ray(ray_origin, ray_direction)
    }

    /// Selects the exact hit mesh, or clears selection on empty space.
    pub fn select_at(&mut self, point: [f32; 2], origin: PointOrigin) -> Option<RayHit> {
        let hit = self.raycast(point, origin);
        let _accepted = self.select_mesh_with_origin(
            hit.map(RayHit::mesh_id),
            hit.is_some(),
            SelectionOrigin::Pointer,
        );
        hit
    }

    /// Fits all visible meshes, or restores the empty-scene fit.
    pub fn fit_all(&mut self) {
        let before = self.camera.state();
        self.camera.fit(self.visible_bounds_internal());
        if self.camera.state() != before {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
        }
        self.redraw_requested = true;
    }

    pub fn set_standard_view(&mut self, view: StandardView) {
        let before = self.camera.state();
        self.camera.set_standard_view(view);
        if self.camera.state() != before {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
            self.redraw_requested = true;
        }
    }

    pub fn orbit_by(&mut self, delta_x_points: f32, delta_y_points: f32) -> bool {
        let changed = self.camera.orbit(Vec2::new(delta_x_points, delta_y_points));
        self.finish_camera_interaction(changed);
        changed
    }

    pub fn pan_by(&mut self, delta_x_points: f32, delta_y_points: f32) -> bool {
        let changed = self.camera.pan(Vec2::new(delta_x_points, delta_y_points));
        self.finish_camera_interaction(changed);
        changed
    }

    pub fn zoom_by(&mut self, logarithmic_delta: f32) -> bool {
        let changed = self.camera.zoom(logarithmic_delta);
        self.finish_camera_interaction(changed);
        changed
    }

    #[must_use]
    pub fn camera_state(&self) -> CameraState {
        self.camera.state()
    }

    /// Restores a validated pose. Accepted idempotent restores do not emit an event.
    pub fn set_camera_state(&mut self, state: CameraState) -> bool {
        let before = self.camera.state();
        if !self.camera.set_state(state) {
            return false;
        }
        let changed = self.camera.state() != before;
        self.finish_camera_interaction(changed);
        true
    }

    #[must_use]
    pub fn wireframe(&self) -> bool {
        self.wireframe
    }

    pub fn set_wireframe(&mut self, enabled: bool) -> bool {
        if self.wireframe == enabled {
            return false;
        }
        self.wireframe = enabled;
        self.push_event(SceneEvent::WireframeChanged(enabled));
        self.redraw_requested = true;
        true
    }

    #[must_use]
    pub fn needs_redraw(&self) -> bool {
        self.redraw_requested
    }

    pub fn request_redraw(&mut self) {
        self.redraw_requested = true;
    }

    /// Consumes the current redraw intent.
    pub fn take_redraw_request(&mut self) -> bool {
        std::mem::take(&mut self.redraw_requested)
    }

    /// Drains at most `MAX_SCENE_EVENT_DRAIN`, regardless of the caller-provided limit.
    pub fn drain_events(&mut self, maximum: usize) -> EventDrain {
        let count = maximum.min(MAX_SCENE_EVENT_DRAIN).min(self.events.len());
        let events = self.events.drain(..count).collect();
        EventDrain {
            events,
            discarded_before_drain: std::mem::take(&mut self.discarded_events),
        }
    }

    /// Starts a replacement generation and makes all older generations stale.
    pub fn begin_replacement(&mut self) -> Result<ReplacementToken, SceneError> {
        let generation = self
            .last_replacement_generation
            .checked_add(1)
            .ok_or(SceneError::ReplacementTokenExhausted)?;
        let token = ReplacementToken {
            controller_id: self.controller_id,
            generation,
        };
        self.last_replacement_generation = generation;
        self.active_replacement = Some(token);
        Ok(token)
    }

    /// Lets an in-crate backend skip CPU planning and GPU staging for work already known stale.
    /// Public callers may still plan a stale token deliberately; any IDs such a returned plan
    /// exposes retain the same permanent-reservation contract.
    pub(crate) fn is_current_replacement(&self, token: ReplacementToken) -> bool {
        self.active_replacement == Some(token)
    }

    /// Validates and reserves never-reused IDs for a complete replacement without changing
    /// visible scene truth. Every ID exposed by a returned plan remains consumed even if the plan
    /// is dropped, becomes stale, or fails during backend staging.
    pub fn plan_replacement(
        &mut self,
        token: ReplacementToken,
        prepared_meshes: impl IntoIterator<Item = PreparedMesh>,
        camera_policy: ReplacementCameraPolicy,
    ) -> Result<ReplacementPlan, SceneError> {
        let mut meshes = Vec::new();
        let mut expanded_bytes = 0_usize;
        let mut next_mesh_id = self.next_mesh_id;
        for prepared in prepared_meshes {
            let new_count = meshes
                .len()
                .checked_add(1)
                .ok_or(SceneError::TooManyMeshes {
                    actual: usize::MAX,
                    maximum: MAX_SCENE_MESHES,
                })?;
            ensure_mesh_count(new_count)?;
            let mesh_bytes = prepared.expanded_byte_count();
            ensure_prepared_size(mesh_bytes)?;
            expanded_bytes = expanded_bytes.checked_add(mesh_bytes).ok_or(
                SceneError::ExpandedBytesExceeded {
                    actual: usize::MAX,
                    maximum: MAX_SCENE_EXPANDED_BYTES,
                },
            )?;
            ensure_expanded_bytes(expanded_bytes)?;
            let id = MeshId(next_mesh_id);
            next_mesh_id = next_mesh_id
                .checked_add(1)
                .ok_or(ViewportError::MeshIdExhausted)?;
            meshes.push(SceneMesh::new(id, prepared));
        }
        let visible_bounds = combined_visible_bounds(&meshes);
        let mut fitted_camera = self.camera;
        if !fitted_camera.fit(visible_bounds) {
            return Err(SceneError::UnrenderableGeometry);
        }
        let replacement_camera = match camera_policy {
            ReplacementCameraPolicy::PreserveExact => None,
            ReplacementCameraPolicy::Fit => Some(fitted_camera),
            ReplacementCameraPolicy::Explicit(state) => {
                let mut camera = fitted_camera;
                if !camera.set_state(state) {
                    return Err(SceneError::InvalidCameraState);
                }
                Some(camera)
            }
        };
        // Reservation is the only controller mutation made by successful planning. Deferring it
        // until all validation completes means failed plans consume nothing, while no ID that a
        // caller can observe through `planned_ids` can ever be allocated again.
        self.next_mesh_id = next_mesh_id;
        Ok(ReplacementPlan {
            token,
            meshes,
            expanded_bytes,
            visible_bounds,
            replacement_camera,
        })
    }

    /// Atomically commits a validated CPU plan, or leaves every scene field unchanged if stale.
    pub fn commit_replacement(&mut self, plan: ReplacementPlan) -> ReplacementOutcome {
        if self.active_replacement != Some(plan.token) {
            return ReplacementOutcome::Stale;
        }
        // A public caller may resize after planning but before commit. Fit and explicit cameras
        // carry private aspect/viewport state, so replay the same transactional resize that would
        // have occurred had the camera already been live. Never install projection metadata that
        // disagrees with the controller's current public metrics.
        let replacement_camera = match self.replacement_camera_for_current_metrics(&plan) {
            Ok(camera) => camera,
            Err(_) => return ReplacementOutcome::Stale,
        };
        let before_selection = self.selected;
        let before_camera = self.camera.state();
        self.meshes = plan.meshes;
        self.expanded_bytes = plan.expanded_bytes;
        self.selected = None;
        if let Some(camera) = replacement_camera {
            self.camera = camera;
        }
        self.active_replacement = None;
        self.push_event(SceneEvent::SceneChanged);
        if self.selected != before_selection {
            self.push_event(SceneEvent::SelectionChanged {
                selected: None,
                origin: SelectionOrigin::SceneMutation,
            });
        }
        if self.camera.state() != before_camera {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
        }
        self.redraw_requested = true;
        ReplacementOutcome::Applied
    }

    fn replacement_camera_for_current_metrics(
        &self,
        plan: &ReplacementPlan,
    ) -> Result<Option<Camera>, SceneError> {
        let Some(mut camera) = plan.replacement_camera else {
            return Ok(None);
        };
        if self.metrics.width_points > 0.0
            && self.metrics.height_points > 0.0
            && !camera.set_viewport_size(self.metrics.width_points, self.metrics.height_points)
        {
            return Err(SceneError::UnrenderableGeometry);
        }
        Ok(Some(camera))
    }

    /// Concise deterministic accessibility/evidence projection with a hard UTF-8 byte bound.
    #[must_use]
    pub fn text_projection(&self) -> String {
        let visible_count = self.meshes.iter().filter(|mesh| mesh.visible).count();
        let selected = self
            .selected
            .map_or_else(|| "none".to_owned(), |id| id.0.to_string());
        let camera = self.camera.state();
        let mut output = format!(
            "Lattice scene: {} meshes ({} visible), {} triangles, selected {}, wireframe {}\nCamera: yaw {:.3}, pitch {:.3}, target [{:.3}, {:.3}, {:.3}], distance {:.3}\n",
            self.meshes.len(),
            visible_count,
            self.meshes
                .iter()
                .map(|mesh| mesh.prepared.triangle_count())
                .sum::<usize>(),
            selected,
            self.wireframe,
            camera.yaw_radians,
            camera.pitch_radians,
            camera.target_x,
            camera.target_y,
            camera.target_z,
            camera.distance,
        );
        if let Some(bounds) = self.visible_bounds_internal() {
            output.push_str(&format!(
                "Visible bounds: [{:.3}, {:.3}, {:.3}] to [{:.3}, {:.3}, {:.3}]\n",
                bounds.min.x, bounds.min.y, bounds.min.z, bounds.max.x, bounds.max.y, bounds.max.z,
            ));
        } else {
            output.push_str("Visible bounds: none\n");
        }

        let mut projected = 0_usize;
        for mesh in &self.meshes {
            let label = projected_label(mesh.prepared.display_name());
            let line = format!(
                "- #{} {}{}: {} triangles, {} bytes, {}\n",
                mesh.id.0,
                if mesh.visible { "visible" } else { "hidden" },
                if self.selected == Some(mesh.id) {
                    ", selected"
                } else {
                    ""
                },
                mesh.prepared.triangle_count(),
                mesh.expanded_byte_count(),
                label,
            );
            let reserve = 48;
            if output.len() + line.len() + reserve > MAX_SCENE_TEXT_BYTES {
                break;
            }
            output.push_str(&line);
            projected += 1;
        }
        if projected < self.meshes.len() {
            let omitted = self.meshes.len() - projected;
            let marker = format!("- ... {omitted} additional meshes omitted\n");
            if output.len() + marker.len() <= MAX_SCENE_TEXT_BYTES {
                output.push_str(&marker);
            }
        }
        debug_assert!(output.len() <= MAX_SCENE_TEXT_BYTES);
        output
    }

    fn ray_for_point(&self, point: [f32; 2], origin: PointOrigin) -> Option<(Vec3, Vec3)> {
        let point = Vec2::from_array(point);
        if !point.is_finite()
            || self.metrics.width_points <= 0.0
            || self.metrics.height_points <= 0.0
            || !(0.0..=self.metrics.width_points).contains(&point.x)
            || !(0.0..=self.metrics.height_points).contains(&point.y)
        {
            return None;
        }
        let bottom_left_y = match origin {
            PointOrigin::TopLeft => self.metrics.height_points - point.y,
            PointOrigin::BottomLeft => point.y,
        };
        self.camera
            .ray_from_view_point(Vec2::new(point.x, bottom_left_y))
    }

    fn raycast_ray(&self, origin: Vec3, direction: Vec3) -> Option<RayHit> {
        let mut nearest: Option<RayHit> = None;
        for mesh in self.meshes.iter().filter(|mesh| mesh.visible) {
            let parsed = mesh.prepared.parsed();
            if ray_bounds_distance(parsed.bounds, origin, direction).is_none() {
                continue;
            }
            for (triangle_index, vertices) in parsed.vertices.chunks_exact(3).enumerate() {
                let first = position(vertices[0]);
                let second = position(vertices[1]);
                let third = position(vertices[2]);
                let Some(distance) = triangle_ray_distance(origin, direction, first, second, third)
                else {
                    continue;
                };
                let replace = nearest
                    .as_ref()
                    .is_none_or(|hit| distance.total_cmp(&hit.distance).is_lt());
                if replace {
                    nearest = Some(RayHit {
                        id: mesh.id,
                        triangle_index,
                        distance,
                        position: origin + direction * distance,
                    });
                }
            }
        }
        nearest
    }

    fn finish_camera_interaction(&mut self, changed: bool) {
        if changed {
            self.push_event(SceneEvent::CameraChanged(self.camera.state()));
            self.redraw_requested = true;
        }
    }

    fn push_event(&mut self, event: SceneEvent) {
        if self.events.len() == MAX_PENDING_SCENE_EVENTS {
            self.events.pop_front();
            self.discarded_events = self.discarded_events.saturating_add(1);
        }
        self.events.push_back(event);
    }
}

// Compile-time trait checking documents the truthful thread-safety contract above.
#[allow(dead_code)]
fn assert_scene_controller_is_send_and_sync() {
    fn assert_traits<T: Send + Sync>() {}
    assert_traits::<SceneController>();
}

fn ensure_mesh_count(actual: usize) -> Result<(), SceneError> {
    if actual > MAX_SCENE_MESHES {
        return Err(SceneError::TooManyMeshes {
            actual,
            maximum: MAX_SCENE_MESHES,
        });
    }
    Ok(())
}

fn ensure_prepared_size(actual: usize) -> Result<(), SceneError> {
    if actual > MAX_PREPARED_MESH_EXPANDED_BYTES {
        return Err(SceneError::ExpandedBytesExceeded {
            actual,
            maximum: MAX_PREPARED_MESH_EXPANDED_BYTES,
        });
    }
    Ok(())
}

fn ensure_expanded_bytes(actual: usize) -> Result<(), SceneError> {
    if actual > MAX_SCENE_EXPANDED_BYTES {
        return Err(SceneError::ExpandedBytesExceeded {
            actual,
            maximum: MAX_SCENE_EXPANDED_BYTES,
        });
    }
    Ok(())
}

fn combined_visible_bounds(meshes: &[SceneMesh]) -> Option<Bounds> {
    meshes
        .iter()
        .filter(|mesh| mesh.visible)
        .map(|mesh| mesh.prepared.parsed().bounds)
        .reduce(Bounds::union)
}

fn position(vertex: GpuVertex) -> Vec3 {
    Vec3::new(vertex.position[0], vertex.position[1], vertex.position[2])
}

fn ray_bounds_distance(bounds: Bounds, origin: Vec3, direction: Vec3) -> Option<f64> {
    let origin = origin.as_dvec3();
    let direction = direction.as_dvec3();
    let minimum = bounds.min.as_dvec3();
    let maximum = bounds.max.as_dvec3();
    let mut near = 0.0_f64;
    let mut far = f64::INFINITY;
    for axis in 0..3 {
        if direction[axis] == 0.0 {
            if origin[axis] < minimum[axis] || origin[axis] > maximum[axis] {
                return None;
            }
            continue;
        }
        let inverse = direction[axis].recip();
        let mut first = (minimum[axis] - origin[axis]) * inverse;
        let mut second = (maximum[axis] - origin[axis]) * inverse;
        if first > second {
            std::mem::swap(&mut first, &mut second);
        }
        near = near.max(first);
        far = far.min(second);
        if near > far {
            return None;
        }
    }
    (far >= 0.0).then_some(near.max(0.0))
}

// Two-sided Moller-Trumbore intersection. Broad-phase AABBs never determine a hit.
fn triangle_ray_distance(
    origin: Vec3,
    direction: Vec3,
    first: Vec3,
    second: Vec3,
    third: Vec3,
) -> Option<f32> {
    let origin = origin.as_dvec3();
    let direction = direction.as_dvec3();
    let first = first.as_dvec3();
    let first_edge = second.as_dvec3() - first;
    let second_edge = third.as_dvec3() - first;
    let cross = direction.cross(second_edge);
    let determinant = first_edge.dot(cross);
    let determinant_scale = first_edge.length() * second_edge.length();
    let determinant_tolerance = f64::EPSILON * determinant_scale * 32.0;
    if !determinant.is_finite() || determinant.abs() <= determinant_tolerance {
        return None;
    }
    let inverse = determinant.recip();
    let offset = origin - first;
    let u = offset.dot(cross) * inverse;
    const BARYCENTRIC_TOLERANCE: f64 = 64.0 * f64::EPSILON;
    if !(-BARYCENTRIC_TOLERANCE..=1.0 + BARYCENTRIC_TOLERANCE).contains(&u) {
        return None;
    }
    let cross = offset.cross(first_edge);
    let v = direction.dot(cross) * inverse;
    if v < -BARYCENTRIC_TOLERANCE || u + v > 1.0 + BARYCENTRIC_TOLERANCE {
        return None;
    }
    let distance = second_edge.dot(cross) * inverse;
    if !distance.is_finite() || distance < 0.0 || distance > f64::from(f32::MAX) {
        return None;
    }
    Some(distance as f32)
}

fn readable_mesh_color(id: MeshId) -> [f32; 4] {
    // A multiplicative 64-bit permutation distributes adjacent monotonic IDs around hue space.
    // Unlike a short repeating palette, every addressable scene slot receives a distinct f32
    // color while saturation/value stay in a bounded readable band against the dark Stage.
    let mixed = id.0.wrapping_mul(0x9E37_79B9_7F4A_7C15);
    let hue = ((mixed >> 32) as u32) as f32 / 4_294_967_296.0;
    let saturation = 0.56 + (mixed as u8) as f32 / 255.0 * 0.12;
    let value = 0.86 + ((mixed >> 8) as u8) as f32 / 255.0 * 0.08;
    let hue_sector = hue * 6.0;
    let sector = hue_sector.floor() as u32;
    let fraction = hue_sector - sector as f32;
    let low = value * (1.0 - saturation);
    let falling = value * (1.0 - saturation * fraction);
    let rising = value * (1.0 - saturation * (1.0 - fraction));
    let [red, green, blue] = match sector % 6 {
        0 => [value, rising, low],
        1 => [falling, value, low],
        2 => [low, value, rising],
        3 => [low, falling, value],
        4 => [rising, low, value],
        _ => [value, low, falling],
    };
    [red, green, blue, 1.0]
}

fn projected_label(label: &str) -> String {
    let label = label
        .rsplit(['/', '\\'])
        .find(|component| !component.is_empty())
        .unwrap_or("unnamed mesh");
    let mut projected = String::new();
    for character in label.chars().take(PROJECTED_NAME_CHARACTERS) {
        projected.push(if character.is_control() {
            ' '
        } else {
            character
        });
    }
    if label.chars().count() > PROJECTED_NAME_CHARACTERS {
        projected.push('…');
    }
    projected
}

#[cfg(test)]
mod color_tests {
    use std::collections::HashSet;

    use super::*;

    #[test]
    fn every_addressable_scene_slot_has_a_distinct_readable_color() {
        let mut colors = HashSet::with_capacity(MAX_SCENE_MESHES);
        for id in 1..=MAX_SCENE_MESHES as u64 {
            let color = readable_mesh_color(MeshId(id));
            assert_eq!(color[3], 1.0);
            assert!(
                color[..3]
                    .iter()
                    .all(|channel| (0.25..=0.95).contains(channel))
            );
            assert!(colors.insert([color[0].to_bits(), color[1].to_bits(), color[2].to_bits(),]));
        }
    }
}
