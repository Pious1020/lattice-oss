use crate::wgpu_renderer::{
    RenderCamera, RenderMeshState, RenderMeshUpload, WgpuRenderer, WgpuViewportError,
};
use crate::{
    AdapterDiagnostics, CameraState, DeviceHealth, EventDrain, MAX_SCENE_EXPANDED_BYTES,
    MAX_SCENE_MESHES, MeshId, PhysicalViewport, PointOrigin, PreparedMesh, RayHit,
    RenderTargetSpec, ReplacementCameraPolicy, ReplacementOutcome, ReplacementToken,
    SceneController, SceneError, SceneMeshView, StandardView, ViewportMetrics, WgpuFrameStatus,
    WgpuRenderTarget,
};

/// Result of handing a prepared replacement batch to the next renderer preparation.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum ReplacementQueueOutcome {
    Queued,
    /// A newer unprepared batch is already queued; the older/equal token was ignored.
    Stale,
    /// The candidate was rejected without replacing previously queued work.
    TooManyMeshes {
        actual: usize,
        maximum: usize,
    },
    /// The candidate was rejected without replacing previously queued work.
    ExpandedBytesExceeded {
        actual: usize,
        maximum: usize,
    },
}

/// Outcome of synchronizing CPU scene state and GPU resources before a draw.
#[derive(Debug)]
pub struct WgpuPrepareOutcome {
    pub frame: WgpuFrameStatus,
    /// A replacement-specific validation/staging failure preserves and renders the prior scene.
    pub replacement: Option<Result<ReplacementOutcome, WgpuViewportError>>,
}

struct PendingReplacement {
    token: ReplacementToken,
    meshes: Vec<PreparedMesh>,
    camera_policy: ReplacementCameraPolicy,
}

/// Reusable surface-free CAD viewport for wgpu hosts.
///
/// The application prepares STL off-thread, queues one whole-scene replacement, and calls
/// [`Self::prepare`] before drawing. The viewport owns CPU scene truth and GPU resources, but it
/// never owns a surface, acquires/presents a frame, submits a command buffer, or installs a
/// device-global callback.
pub struct WgpuViewport {
    device: wgpu::Device,
    queue: wgpu::Queue,
    scene: SceneController,
    renderer: WgpuRenderer,
    pending_replacement: Option<PendingReplacement>,
}

impl std::fmt::Debug for WgpuViewport {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("WgpuViewport")
            .field("scene", &self.scene)
            .field("target", &self.renderer.target_spec())
            .field("diagnostics", self.renderer.diagnostics())
            .field(
                "pending_replacement",
                &self
                    .pending_replacement
                    .as_ref()
                    .map(|pending| pending.token),
            )
            .finish_non_exhaustive()
    }
}

impl WgpuViewport {
    /// Creates pipelines and retains clones of the caller's device and queue.
    ///
    /// Before calling this, the application must install exactly one shared uncaptured-error
    /// handler and one device-lost callback using the supplied [`DeviceHealth`]. The viewport does
    /// not install or replace device-global callbacks, and all later render targets and encoders
    /// must come from this same device.
    pub fn new(
        adapter: &wgpu::Adapter,
        device: &wgpu::Device,
        queue: &wgpu::Queue,
        target: RenderTargetSpec,
        health: DeviceHealth,
    ) -> Result<Self, WgpuViewportError> {
        Ok(Self {
            device: device.clone(),
            queue: queue.clone(),
            scene: SceneController::new(),
            renderer: WgpuRenderer::new(adapter, device, target, health)?,
            pending_replacement: None,
        })
    }

    #[must_use]
    pub fn controller(&self) -> &SceneController {
        &self.scene
    }

    #[must_use]
    pub fn diagnostics(&self) -> &AdapterDiagnostics {
        self.renderer.diagnostics()
    }

    #[must_use]
    pub fn target_spec(&self) -> RenderTargetSpec {
        self.renderer.target_spec()
    }

    /// Issues a newer scene generation before off-thread STL preparation begins.
    pub fn begin_replacement(&mut self) -> Result<ReplacementToken, SceneError> {
        self.scene.begin_replacement()
    }

    /// Queues admitted CPU meshes for all-or-nothing GPU staging in the next [`Self::prepare`].
    ///
    /// Collection stops as soon as the public scene count or expanded-byte limit would be
    /// exceeded. A rejected or stale iterator leaves both the live scene and any prior pending
    /// replacement untouched.
    pub fn queue_replacement(
        &mut self,
        token: ReplacementToken,
        meshes: impl IntoIterator<Item = PreparedMesh>,
        camera_policy: ReplacementCameraPolicy,
    ) -> ReplacementQueueOutcome {
        if !self.scene.is_current_replacement(token)
            || self
                .pending_replacement
                .as_ref()
                .is_some_and(|pending| token <= pending.token)
        {
            return ReplacementQueueOutcome::Stale;
        }
        let meshes = match collect_bounded_replacement(meshes) {
            Ok(meshes) => meshes,
            Err(outcome) => return outcome,
        };
        self.pending_replacement = Some(PendingReplacement {
            token,
            meshes,
            camera_policy,
        });
        self.scene.request_redraw();
        ReplacementQueueOutcome::Queued
    }

    /// Stages a pending replacement, synchronizes lightweight mesh state, and writes frame
    /// uniforms. On any error before commit, the prior CPU/GPU scene remains live.
    pub fn prepare(
        &mut self,
        metrics: ViewportMetrics,
        physical_viewport: PhysicalViewport,
    ) -> Result<WgpuPrepareOutcome, WgpuViewportError> {
        validate_matching_metrics(metrics, physical_viewport)?;
        let preflight = self.renderer.preflight_frame(physical_viewport)?;
        if preflight == WgpuFrameStatus::SuspendedZeroSize {
            return Ok(WgpuPrepareOutcome {
                frame: self.renderer.suspend_frame(),
                replacement: None,
            });
        }
        self.scene.set_viewport_metrics(
            metrics.width_points(),
            metrics.height_points(),
            metrics.pixels_per_point(),
        )?;

        let replacement = match self
            .pending_replacement
            .take()
            .map(|pending| self.prepare_pending_replacement(pending, physical_viewport))
        {
            Some(Err(error)) if error.prevents_rendering_prior_scene() => {
                // Re-run the operation on a re-created device or terminate according to the
                // explicit error. Retrying a dead/OOM device in the frame loop is not recovery.
                return Err(error);
            }
            other => other,
        };

        if matches!(replacement, Some(Ok(ReplacementOutcome::Applied))) {
            // Candidate frame state was validated and written before the infallible CPU/GPU swaps,
            // so no fallible operation remains that could hide an Applied transaction result.
            return Ok(WgpuPrepareOutcome {
                frame: WgpuFrameStatus::Ready,
                replacement,
            });
        }

        let wireframe = self.scene.wireframe();
        for mesh in self.scene.meshes() {
            self.renderer.update_mesh_state(
                &self.queue,
                mesh.id(),
                RenderMeshState {
                    color: mesh.base_color(),
                    selected: mesh.selected(),
                    wireframe,
                    visible: mesh.visible(),
                },
            )?;
        }
        let (view_projection, eye_position) = self.scene.render_camera();
        let frame = self.renderer.prepare_frame(
            &self.queue,
            RenderCamera {
                view_projection,
                eye_position,
            },
            physical_viewport,
        )?;
        Ok(WgpuPrepareOutcome { frame, replacement })
    }

    fn prepare_pending_replacement(
        &mut self,
        pending: PendingReplacement,
        physical_viewport: PhysicalViewport,
    ) -> Result<ReplacementOutcome, WgpuViewportError> {
        // Stale generations must never allocate GPU resources: an obsolete batch cannot turn an
        // otherwise recoverable stale result into an allocation failure.
        if !self.scene.is_current_replacement(pending.token) {
            return Ok(ReplacementOutcome::Stale);
        }
        let plan =
            self.scene
                .plan_replacement(pending.token, pending.meshes, pending.camera_policy)?;
        let wireframe = self.scene.wireframe();
        let (view_projection, eye_position) = self.scene.render_camera_for_plan(&plan)?;
        let staged = self.renderer.stage_scene(
            &self.device,
            plan.meshes().map(|mesh| RenderMeshUpload {
                id: mesh.id(),
                mesh: mesh.prepared(),
                state: RenderMeshState {
                    color: mesh.base_color(),
                    selected: false,
                    wireframe,
                    visible: mesh.visible(),
                },
            }),
        )?;
        self.renderer.prepare_frame(
            &self.queue,
            RenderCamera {
                view_projection,
                eye_position,
            },
            physical_viewport,
        )?;
        let outcome = self.scene.commit_replacement(plan);
        if outcome == ReplacementOutcome::Applied {
            // GPU staging and frame preparation are already complete; both commits are infallible
            // ownership swaps and therefore the Applied result cannot be obscured by a later error.
            self.renderer.commit_scene(staged);
        }
        Ok(outcome)
    }

    /// Records the prepared frame into an already-open caller render pass.
    pub fn paint_into_pass(
        &self,
        pass: &mut wgpu::RenderPass<'_>,
    ) -> Result<WgpuFrameStatus, WgpuViewportError> {
        self.renderer.paint_into_pass(pass)
    }

    /// Opens a render pass over caller-owned views and records the same draw path used by egui.
    pub fn render_to_view(
        &self,
        encoder: &mut wgpu::CommandEncoder,
        target: WgpuRenderTarget<'_>,
    ) -> Result<WgpuFrameStatus, WgpuViewportError> {
        self.renderer.render_to_view(encoder, target)
    }

    #[must_use]
    pub fn metrics(&self) -> ViewportMetrics {
        self.scene.metrics()
    }

    #[must_use]
    pub fn mesh_count(&self) -> usize {
        self.scene.mesh_count()
    }

    pub fn meshes(&self) -> impl ExactSizeIterator<Item = SceneMeshView<'_>> {
        self.scene.meshes()
    }

    #[must_use]
    pub fn selected_mesh(&self) -> Option<MeshId> {
        self.scene.selected_mesh()
    }

    pub fn set_mesh_visible(&mut self, id: MeshId, visible: bool) -> bool {
        self.scene.set_mesh_visible(id, visible)
    }

    pub fn select_mesh(&mut self, id: Option<MeshId>, focus: bool) -> bool {
        self.scene.select_mesh(id, focus)
    }

    #[must_use]
    pub fn raycast(&self, point: [f32; 2], origin: PointOrigin) -> Option<RayHit> {
        self.scene.raycast(point, origin)
    }

    pub fn select_at(&mut self, point: [f32; 2], origin: PointOrigin) -> Option<RayHit> {
        self.scene.select_at(point, origin)
    }

    pub fn fit_all(&mut self) {
        self.scene.fit_all();
    }

    pub fn set_standard_view(&mut self, view: StandardView) {
        self.scene.set_standard_view(view);
    }

    pub fn orbit_by(&mut self, delta_x_points: f32, delta_y_points: f32) -> bool {
        self.scene.orbit_by(delta_x_points, delta_y_points)
    }

    pub fn pan_by(&mut self, delta_x_points: f32, delta_y_points: f32) -> bool {
        self.scene.pan_by(delta_x_points, delta_y_points)
    }

    pub fn zoom_by(&mut self, logarithmic_delta: f32) -> bool {
        self.scene.zoom_by(logarithmic_delta)
    }

    #[must_use]
    pub fn camera_state(&self) -> CameraState {
        self.scene.camera_state()
    }

    pub fn set_camera_state(&mut self, state: CameraState) -> bool {
        self.scene.set_camera_state(state)
    }

    #[must_use]
    pub fn wireframe(&self) -> bool {
        self.scene.wireframe()
    }

    pub fn set_wireframe(&mut self, enabled: bool) -> bool {
        self.scene.set_wireframe(enabled)
    }

    #[must_use]
    pub fn needs_redraw(&self) -> bool {
        self.scene.needs_redraw()
    }

    pub fn take_redraw_request(&mut self) -> bool {
        self.scene.take_redraw_request()
    }

    pub fn drain_events(&mut self, maximum: usize) -> EventDrain {
        self.scene.drain_events(maximum)
    }

    #[must_use]
    pub fn text_projection(&self) -> String {
        self.scene.text_projection()
    }
}

fn collect_bounded_replacement(
    meshes: impl IntoIterator<Item = PreparedMesh>,
) -> Result<Vec<PreparedMesh>, ReplacementQueueOutcome> {
    collect_bounded(meshes, PreparedMesh::expanded_byte_count)
}

fn collect_bounded<T>(
    values: impl IntoIterator<Item = T>,
    expanded_byte_count: impl Fn(&T) -> usize,
) -> Result<Vec<T>, ReplacementQueueOutcome> {
    let iterator = values.into_iter();
    let minimum = iterator.size_hint().0;
    if minimum > MAX_SCENE_MESHES {
        return Err(ReplacementQueueOutcome::TooManyMeshes {
            actual: minimum,
            maximum: MAX_SCENE_MESHES,
        });
    }

    let mut collected = Vec::with_capacity(minimum);
    let mut expanded_bytes = 0_usize;
    for value in iterator {
        let actual = collected.len().checked_add(1).unwrap_or(usize::MAX);
        if actual > MAX_SCENE_MESHES {
            return Err(ReplacementQueueOutcome::TooManyMeshes {
                actual,
                maximum: MAX_SCENE_MESHES,
            });
        }
        let next_expanded_bytes = expanded_bytes
            .checked_add(expanded_byte_count(&value))
            .unwrap_or(usize::MAX);
        if next_expanded_bytes > MAX_SCENE_EXPANDED_BYTES {
            return Err(ReplacementQueueOutcome::ExpandedBytesExceeded {
                actual: next_expanded_bytes,
                maximum: MAX_SCENE_EXPANDED_BYTES,
            });
        }
        expanded_bytes = next_expanded_bytes;
        collected.push(value);
    }
    Ok(collected)
}

fn validate_matching_metrics(
    metrics: ViewportMetrics,
    physical: PhysicalViewport,
) -> Result<(), WgpuViewportError> {
    let ppp_delta = (metrics.pixels_per_point() - physical.pixels_per_point()).abs();
    let ppp_tolerance = f32::EPSILON
        * metrics
            .pixels_per_point()
            .abs()
            .max(physical.pixels_per_point().abs())
            .max(1.0)
        * 8.0;
    if ppp_delta > ppp_tolerance {
        return Err(WgpuViewportError::ViewportMetricsMismatch);
    }
    // Compare in pixel space to avoid division amplification. Egui rounds each physical viewport
    // edge, so the exact extent may differ by one pixel when a rectangle starts fractionally. The
    // check also applies to suspended/asymmetric zero extents.
    let expected_width = metrics.width_points() * metrics.pixels_per_point();
    let expected_height = metrics.height_points() * metrics.pixels_per_point();
    const PIXEL_TOLERANCE: f32 = 1.01;
    if (expected_width - physical.width() as f32).abs() > PIXEL_TOLERANCE
        || (expected_height - physical.height() as f32).abs() > PIXEL_TOLERANCE
    {
        return Err(WgpuViewportError::ViewportMetricsMismatch);
    }
    Ok(())
}

#[allow(dead_code)]
fn assert_wgpu_viewport_is_send_and_sync() {
    fn assert_traits<T: Send + Sync>() {}
    assert_traits::<WgpuViewport>();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matching_metrics_allow_one_rounded_pixel_but_reject_wrong_dpi() {
        let metrics = ViewportMetrics::new(100.25, 80.25, 2.0).unwrap();
        let physical = PhysicalViewport::new(201, 161, 2.0).unwrap();
        validate_matching_metrics(metrics, physical).unwrap();
        assert!(matches!(
            validate_matching_metrics(metrics, PhysicalViewport::new(201, 161, 1.5).unwrap()),
            Err(WgpuViewportError::ViewportMetricsMismatch)
        ));
        assert!(matches!(
            validate_matching_metrics(metrics, PhysicalViewport::new(0, 161, 2.0).unwrap()),
            Err(WgpuViewportError::ViewportMetricsMismatch)
        ));
        assert!(ViewportMetrics::new(1.0, 1.0, f32::from_bits(1)).is_err());
    }

    #[test]
    fn replacement_collection_stops_at_count_limit_even_for_an_infinite_iterator() {
        let pulls = std::cell::Cell::new(0_usize);
        let values = std::iter::from_fn(|| {
            pulls.set(pulls.get() + 1);
            Some(0_u8)
        });
        assert_eq!(
            collect_bounded(values, |_| 0),
            Err(ReplacementQueueOutcome::TooManyMeshes {
                actual: MAX_SCENE_MESHES + 1,
                maximum: MAX_SCENE_MESHES,
            })
        );
        assert_eq!(pulls.get(), MAX_SCENE_MESHES + 1);
    }

    #[test]
    fn replacement_collection_stops_before_retaining_over_byte_limit() {
        let first = MAX_SCENE_EXPANDED_BYTES / 2 + 1;
        assert_eq!(
            collect_bounded([first, first], |value| *value),
            Err(ReplacementQueueOutcome::ExpandedBytesExceeded {
                actual: first * 2,
                maximum: MAX_SCENE_EXPANDED_BYTES,
            })
        );
    }
}
