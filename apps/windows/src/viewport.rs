use lattice_viewport::{
    AdapterDiagnostics, CameraState, DeviceHealth, DeviceHealthStatus, EguiWgpuViewport,
    MAX_SCENE_EVENT_DRAIN, PointOrigin, PreparedMesh, RenderTargetSpec, ReplacementCameraPolicy,
    ReplacementOutcome, ReplacementQueueOutcome, StandardView, WgpuViewport,
};

use crate::ids::{RequestId, SelectionGeneration, WorkspaceId};
use crate::model::{AppState, CameraSnapshot, ConnectionState, RunNode, StageObject};

#[derive(Clone, Debug, PartialEq)]
pub enum StageCameraPolicy {
    Fit,
    Explicit(CameraSnapshot),
}

#[derive(Debug)]
pub struct StageCommit {
    pub workspace_id: WorkspaceId,
    pub selection_generation: SelectionGeneration,
    pub source_run_id: Option<String>,
    pub source_generation: Option<String>,
    pub model_name: String,
    pub objects: Vec<StageObject>,
    pub local_run: Option<RunNode>,
    pub restore_request: Option<crate::ids::RequestId>,
    pub desired_selected_object: Option<String>,
    pub activity: String,
}

#[derive(Debug)]
pub struct PreparedStageReplacement {
    pub token: lattice_viewport::ReplacementToken,
    pub meshes: Vec<PreparedMesh>,
    pub commit: StageCommit,
    pub camera_policy: StageCameraPolicy,
}

#[derive(Debug)]
pub enum StageClearAction {
    NewProject {
        base_url: String,
        fixture_mode: bool,
        connection: ConnectionState,
        watch_cancellations: Vec<(String, Option<crate::ids::RequestId>)>,
    },
    OpenProject {
        loaded: Box<AppState>,
        watch_cancellations: Vec<(String, Option<crate::ids::RequestId>)>,
    },
}

#[derive(Debug)]
pub struct StageClearCommit {
    pub project_transition: RequestId,
    pub workspace_id: WorkspaceId,
    pub selection_generation: SelectionGeneration,
    pub after_clear_camera: CameraSnapshot,
    pub after_clear_wireframe: bool,
    pub action: StageClearAction,
}

impl StageClearCommit {
    pub fn new_project(state: &AppState, project_transition: RequestId) -> Self {
        let watch_cancellations = active_watch_cancellations(state);
        Self {
            project_transition,
            workspace_id: state.workspace_id.clone(),
            selection_generation: state.selection.generation_token,
            after_clear_camera: CameraSnapshot::default(),
            after_clear_wireframe: false,
            action: StageClearAction::NewProject {
                base_url: state.base_url.clone(),
                fixture_mode: state.fixture_mode,
                connection: state.connection.clone(),
                watch_cancellations,
            },
        }
    }

    pub fn open_project(
        current: &AppState,
        loaded: Box<AppState>,
        project_transition: RequestId,
    ) -> Self {
        let watch_cancellations = active_watch_cancellations(current);
        Self {
            project_transition,
            workspace_id: current.workspace_id.clone(),
            selection_generation: current.selection.generation_token,
            after_clear_camera: loaded.stage.camera.clone(),
            after_clear_wireframe: loaded.stage.wireframe,
            action: StageClearAction::OpenProject {
                loaded,
                watch_cancellations,
            },
        }
    }
}

fn active_watch_cancellations(state: &AppState) -> Vec<(String, Option<crate::ids::RequestId>)> {
    let mut cancellations = Vec::new();
    extend_active_watch_cancellations(&mut cancellations, state);
    cancellations
}

pub(crate) fn extend_active_watch_cancellations(
    cancellations: &mut Vec<(String, Option<crate::ids::RequestId>)>,
    state: &AppState,
) {
    for (run_id, request_id) in &state.pending.run_watches {
        push_unique_watch_cancellation(cancellations, run_id.clone(), Some(request_id.clone()));
    }
    for (submission_id, request_id) in &state.pending.submissions {
        let run_id = state
            .project
            .runs
            .iter()
            .find(|run| run.submission_id.as_ref() == Some(submission_id))
            .map(|run| run.run_id.clone())
            .unwrap_or_else(|| format!("pending-{}", submission_id.as_str()));
        push_unique_watch_cancellation(cancellations, run_id, Some(request_id.clone()));
    }
    for run in state
        .project
        .runs
        .iter()
        .filter(|run| !run.local_only && run.truth.is_remotely_active())
    {
        if cancellations
            .iter()
            .any(|(run_id, _)| run_id == &run.run_id)
        {
            continue;
        }
        push_unique_watch_cancellation(cancellations, run.run_id.clone(), None);
    }
}

fn push_unique_watch_cancellation(
    cancellations: &mut Vec<(String, Option<crate::ids::RequestId>)>,
    run_id: String,
    request_id: Option<crate::ids::RequestId>,
) {
    let duplicate = match request_id.as_ref() {
        Some(request_id) => cancellations
            .iter()
            .any(|(_, existing_request_id)| existing_request_id.as_ref() == Some(request_id)),
        None => cancellations
            .iter()
            .any(|(existing_run_id, existing_request_id)| {
                existing_run_id == &run_id && existing_request_id.is_none()
            }),
    };
    if !duplicate {
        cancellations.push((run_id, request_id));
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct StageViewportSnapshot {
    pub camera: CameraSnapshot,
    pub wireframe: bool,
    pub selected_mesh_index: Option<usize>,
    pub mesh_count: usize,
    pub triangle_count: u64,
    pub projection: String,
}

#[derive(Debug)]
pub enum ViewportHostEvent {
    Applied {
        commit: StageCommit,
        snapshot: StageViewportSnapshot,
    },
    Rejected {
        commit: StageCommit,
        message: String,
    },
    Cleared(StageClearCommit),
    ClearRejected {
        commit: StageClearCommit,
        message: String,
    },
    RenderFailed(String),
}

enum PendingViewportCommit {
    Replace(Box<StageCommit>),
    Clear(StageClearCommit),
}

pub struct ViewportHost {
    viewport: EguiWgpuViewport,
    health: DeviceHealth,
    pending_commit: Option<PendingViewportCommit>,
    last_health: DeviceHealthStatus,
    fatal_error: Option<String>,
}

impl ViewportHost {
    pub fn new(context: &eframe::CreationContext<'_>) -> Result<Self, String> {
        let render_state = context
            .wgpu_render_state
            .as_ref()
            .ok_or_else(|| "eframe did not provide the required wgpu render state".to_owned())?;
        let health = DeviceHealth::default();

        let uncaptured_repaint = context.egui_ctx.clone();
        render_state.device.on_uncaptured_error(
            health.uncaptured_error_handler(move || uncaptured_repaint.request_repaint()),
        );
        let lost_repaint = context.egui_ctx.clone();
        render_state
            .device
            .set_device_lost_callback(health.device_lost_callback(move || {
                lost_repaint.request_repaint();
            }));

        let viewport = WgpuViewport::new(
            &render_state.adapter,
            &render_state.device,
            &render_state.queue,
            RenderTargetSpec::eframe(render_state.target_format),
            health.clone(),
        )
        .map_err(|error| format!("CAD viewport initialization failed: {error}"))?;

        Ok(Self {
            viewport: EguiWgpuViewport::new(viewport),
            health,
            pending_commit: None,
            last_health: DeviceHealthStatus::Healthy,
            fatal_error: None,
        })
    }

    pub fn begin_stage_preparation(
        &mut self,
    ) -> Result<lattice_viewport::ReplacementToken, String> {
        if let Some(message) = self.unavailable_message() {
            return Err(message);
        }
        if pending_clear_blocks_supersession(&self.pending_commit) {
            return Err(PENDING_CLEAR_MESSAGE.to_owned());
        }
        self.viewport
            .with_viewport_mut(lattice_viewport::WgpuViewport::begin_replacement)
            .map_err(|error| format!("Stage replacement could not begin: {error}"))
    }

    pub fn queue_replacement(
        &mut self,
        replacement: PreparedStageReplacement,
    ) -> Option<ViewportHostEvent> {
        let PreparedStageReplacement {
            token,
            meshes,
            commit,
            camera_policy,
        } = replacement;
        if let Some(message) = self.unavailable_message() {
            return Some(ViewportHostEvent::Rejected { commit, message });
        }
        if pending_clear_blocks_supersession(&self.pending_commit) {
            return Some(ViewportHostEvent::Rejected {
                commit,
                message: PENDING_CLEAR_MESSAGE.to_owned(),
            });
        }
        let policy = match camera_policy {
            StageCameraPolicy::Fit => ReplacementCameraPolicy::Fit,
            StageCameraPolicy::Explicit(snapshot) => {
                ReplacementCameraPolicy::Explicit(camera_state(snapshot))
            }
        };
        let outcome = self
            .viewport
            .with_viewport_mut(|viewport| viewport.queue_replacement(token, meshes, policy));
        match outcome {
            ReplacementQueueOutcome::Queued => install_queued_commit(
                &mut self.pending_commit,
                PendingViewportCommit::Replace(Box::new(commit)),
            ),
            ReplacementQueueOutcome::Stale => Some(ViewportHostEvent::Rejected {
                commit,
                message: "Stage replacement was superseded before GPU staging".to_owned(),
            }),
            ReplacementQueueOutcome::TooManyMeshes { actual, maximum } => {
                Some(ViewportHostEvent::Rejected {
                    commit,
                    message: format!(
                        "Stage replacement contains {actual} meshes; the limit is {maximum}"
                    ),
                })
            }
            ReplacementQueueOutcome::ExpandedBytesExceeded { actual, maximum } => {
                Some(ViewportHostEvent::Rejected {
                    commit,
                    message: format!(
                        "Stage replacement expands to {actual} bytes; the limit is {maximum}"
                    ),
                })
            }
        }
    }

    pub fn clear_scene(&mut self, commit: StageClearCommit) -> Option<ViewportHostEvent> {
        if let Some(message) = self.unavailable_message() {
            return Some(ViewportHostEvent::ClearRejected { commit, message });
        }
        if pending_clear_blocks_supersession(&self.pending_commit) {
            return Some(ViewportHostEvent::ClearRejected {
                commit,
                message: PENDING_CLEAR_MESSAGE.to_owned(),
            });
        }
        let token = match self.begin_stage_preparation() {
            Ok(token) => token,
            Err(message) => {
                return Some(ViewportHostEvent::ClearRejected { commit, message });
            }
        };
        let outcome = self.viewport.with_viewport_mut(|viewport| {
            viewport.queue_replacement(token, std::iter::empty(), ReplacementCameraPolicy::Fit)
        });
        if outcome == ReplacementQueueOutcome::Queued {
            install_queued_commit(
                &mut self.pending_commit,
                PendingViewportCommit::Clear(commit),
            )
        } else {
            Some(ViewportHostEvent::ClearRejected {
                commit,
                message: format!("Stage clear was rejected: {outcome:?}"),
            })
        }
    }

    pub fn drain_callback_results(&mut self) -> Vec<ViewportHostEvent> {
        let mut events = Vec::new();

        // Fatal health wins over a ready prepare result. Rejecting the transaction first leaves
        // any retired Applied result with no commit identity to publish.
        collect_device_health_transition(
            &mut self.last_health,
            self.health.status(),
            &mut self.pending_commit,
            &mut self.fatal_error,
            &mut events,
        );

        let prepare_result = self.viewport.take_prepare_result();
        if prepare_result.is_some() {
            // Linearize device health after taking the ready result but before consuming its
            // pending identity. A fatal callback in this interval retires Applied as unpublishable.
            collect_device_health_transition(
                &mut self.last_health,
                self.health.status(),
                &mut self.pending_commit,
                &mut self.fatal_error,
                &mut events,
            );
        }

        if let Some(result) = prepare_result {
            match result {
                Ok(outcome) => {
                    if let Some(replacement) = outcome.replacement {
                        match replacement {
                            Ok(ReplacementOutcome::Applied) => match self.pending_commit.take() {
                                Some(PendingViewportCommit::Replace(commit)) => {
                                    if let Some(selected_object) = &commit.desired_selected_object
                                        && let Some(index) = commit
                                            .objects
                                            .iter()
                                            .position(|object| &object.object_id == selected_object)
                                    {
                                        self.viewport.with_viewport_mut(|viewport| {
                                            let mesh_id =
                                                viewport.meshes().nth(index).map(|mesh| mesh.id());
                                            viewport.select_mesh(mesh_id, false);
                                        });
                                    }
                                    events.push(ViewportHostEvent::Applied {
                                        commit: *commit,
                                        snapshot: self.snapshot(),
                                    });
                                }
                                Some(PendingViewportCommit::Clear(commit)) => {
                                    self.viewport.with_viewport_mut(|viewport| {
                                        viewport.set_camera_state(camera_state(
                                            commit.after_clear_camera.clone(),
                                        ));
                                        viewport.set_wireframe(commit.after_clear_wireframe);
                                    });
                                    events.push(ViewportHostEvent::Cleared(commit));
                                }
                                None => {}
                            },
                            Ok(ReplacementOutcome::Stale) => {
                                if let Some(event) =
                                    take_stale_pending_event(&mut self.pending_commit)
                                {
                                    events.push(event);
                                }
                            }
                            Err(error) => {
                                let message =
                                    format!("Stage replacement failed during GPU staging: {error}");
                                self.latch_fatal(error.is_fatal(), &message);
                                self.reject_pending(&mut events, message);
                            }
                        }
                    }
                }
                Err(error) => {
                    let replacement_message =
                        format!("Stage replacement preparation failed: {error}");
                    self.reject_pending(&mut events, replacement_message);
                    let frame_message = format!("CAD viewport frame preparation failed: {error}");
                    self.latch_fatal(error.is_fatal(), &frame_message);
                    events.push(ViewportHostEvent::RenderFailed(frame_message));
                }
            }
        }

        // Painting happens after preparation. Keep this signal independent so a later paint
        // failure can never erase an already-published Applied replacement identity.
        if let Some(error) = self.viewport.take_paint_error() {
            let message = format!("CAD viewport paint failed: {error}");
            collect_render_failure(
                &mut self.pending_commit,
                &mut self.fatal_error,
                &mut events,
                error.is_fatal(),
                message,
            );
        }

        // Catch a device callback that raced with this drain. An unchanged status is a no-op.
        collect_device_health_transition(
            &mut self.last_health,
            self.health.status(),
            &mut self.pending_commit,
            &mut self.fatal_error,
            &mut events,
        );
        events
    }

    #[must_use]
    pub fn paint_callback(&self, rect: egui::Rect) -> Option<egui::PaintCallback> {
        self.is_usable().then(|| self.viewport.paint_callback(rect))
    }

    #[must_use]
    pub fn is_usable(&self) -> bool {
        host_is_usable(self.fatal_error.as_deref(), self.health.status())
    }

    pub fn fit_all(&self) {
        if self.is_usable() {
            self.viewport
                .with_viewport_mut(lattice_viewport::WgpuViewport::fit_all);
        }
    }

    pub fn set_standard_view(&self, view: StandardView) {
        if self.is_usable() {
            self.viewport
                .with_viewport_mut(|viewport| viewport.set_standard_view(view));
        }
    }

    pub fn set_wireframe(&self, enabled: bool) {
        if self.is_usable() {
            self.viewport
                .with_viewport_mut(|viewport| viewport.set_wireframe(enabled));
        }
    }

    #[must_use]
    pub fn wireframe(&self) -> bool {
        self.viewport
            .with_viewport(lattice_viewport::WgpuViewport::wireframe)
    }

    pub fn orbit_by(&self, delta: egui::Vec2) {
        if self.is_usable() {
            self.viewport
                .with_viewport_mut(|viewport| viewport.orbit_by(delta.x, delta.y));
        }
    }

    pub fn pan_by(&self, delta: egui::Vec2) {
        if self.is_usable() {
            self.viewport
                .with_viewport_mut(|viewport| viewport.pan_by(delta.x, delta.y));
        }
    }

    pub fn zoom_by(&self, logarithmic_delta: f32) {
        if self.is_usable() {
            self.viewport
                .with_viewport_mut(|viewport| viewport.zoom_by(logarithmic_delta));
        }
    }

    pub fn select_at(&self, point: [f32; 2]) {
        if self.is_usable() {
            self.viewport.with_viewport_mut(|viewport| {
                viewport.select_at(point, PointOrigin::TopLeft);
            });
        }
    }

    pub fn finish_frame(&self) -> Option<(StageViewportSnapshot, bool)> {
        self.is_usable().then(|| {
            self.viewport.with_viewport_mut(|viewport| {
                let drain = viewport.drain_events(MAX_SCENE_EVENT_DRAIN);
                let discarded = drain.discarded_before_drain();
                let had_events = !drain.events().is_empty() || discarded > 0;
                let redraw = viewport.take_redraw_request();
                (snapshot_from(viewport), redraw || had_events)
            })
        })
    }

    #[must_use]
    pub fn diagnostics_summary(&self) -> String {
        self.viewport.with_viewport(|viewport| {
            diagnostics_summary(viewport.diagnostics(), self.health.status())
        })
    }

    fn snapshot(&self) -> StageViewportSnapshot {
        self.viewport.with_viewport(snapshot_from)
    }

    fn unavailable_message(&self) -> Option<String> {
        host_unavailable_message(self.fatal_error.as_deref(), self.health.status())
    }

    fn reject_pending(&mut self, events: &mut Vec<ViewportHostEvent>, message: String) {
        if let Some(event) = take_pending_rejection(&mut self.pending_commit, &message) {
            events.push(event);
        } else {
            events.push(ViewportHostEvent::RenderFailed(message));
        }
    }

    fn latch_fatal(&mut self, fatal: bool, message: &str) {
        latch_fatal_error(&mut self.fatal_error, fatal, message);
    }

    #[must_use]
    pub fn fatal_error(&self) -> Option<&str> {
        self.fatal_error.as_deref()
    }
}

fn host_is_usable(fatal_error: Option<&str>, health: DeviceHealthStatus) -> bool {
    fatal_error.is_none() && health == DeviceHealthStatus::Healthy
}

fn host_unavailable_message(
    fatal_error: Option<&str>,
    health: DeviceHealthStatus,
) -> Option<String> {
    if host_is_usable(fatal_error, health) {
        return None;
    }
    Some(match fatal_error {
        Some(message) => message.to_owned(),
        None => {
            format!("CAD graphics device health is {health:?}; restart the app to rebuild graphics")
        }
    })
}

const PENDING_CLEAR_MESSAGE: &str = "A stage clear is already awaiting GPU completion";
const SUPERSEDED_REPLACEMENT_MESSAGE: &str =
    "Stage replacement was superseded by a newer queued stage transaction";

fn pending_clear_blocks_supersession(pending_commit: &Option<PendingViewportCommit>) -> bool {
    matches!(pending_commit, Some(PendingViewportCommit::Clear(_)))
}

fn install_queued_commit(
    pending_commit: &mut Option<PendingViewportCommit>,
    queued_commit: PendingViewportCommit,
) -> Option<ViewportHostEvent> {
    match pending_commit.take() {
        Some(PendingViewportCommit::Replace(retired)) => {
            let event = ViewportHostEvent::Rejected {
                commit: *retired,
                message: SUPERSEDED_REPLACEMENT_MESSAGE.to_owned(),
            };
            *pending_commit = Some(queued_commit);
            Some(event)
        }
        Some(PendingViewportCommit::Clear(current)) => {
            let event = reject_queued_commit(queued_commit, PENDING_CLEAR_MESSAGE);
            *pending_commit = Some(PendingViewportCommit::Clear(current));
            Some(event)
        }
        None => {
            *pending_commit = Some(queued_commit);
            None
        }
    }
}

fn reject_queued_commit(commit: PendingViewportCommit, message: &str) -> ViewportHostEvent {
    match commit {
        PendingViewportCommit::Replace(commit) => ViewportHostEvent::Rejected {
            commit: *commit,
            message: message.to_owned(),
        },
        PendingViewportCommit::Clear(commit) => ViewportHostEvent::ClearRejected {
            commit,
            message: message.to_owned(),
        },
    }
}

fn take_stale_pending_event(
    pending_commit: &mut Option<PendingViewportCommit>,
) -> Option<ViewportHostEvent> {
    match pending_commit.take() {
        Some(PendingViewportCommit::Replace(commit)) => Some(ViewportHostEvent::Rejected {
            commit: *commit,
            message: "Stage replacement became stale during GPU staging".to_owned(),
        }),
        Some(PendingViewportCommit::Clear(commit)) => Some(ViewportHostEvent::ClearRejected {
            commit,
            message: "Stage clear became stale during GPU staging".to_owned(),
        }),
        None => None,
    }
}

fn collect_device_health_transition(
    last_health: &mut DeviceHealthStatus,
    health: DeviceHealthStatus,
    pending_commit: &mut Option<PendingViewportCommit>,
    fatal_error: &mut Option<String>,
    events: &mut Vec<ViewportHostEvent>,
) {
    if health == *last_health {
        return;
    }
    *last_health = health;
    if health == DeviceHealthStatus::Healthy {
        return;
    }

    let message = format!(
        "CAD graphics device health changed to {health:?}; restart the app to rebuild graphics"
    );
    collect_render_failure(pending_commit, fatal_error, events, true, message);
}

fn collect_render_failure(
    pending_commit: &mut Option<PendingViewportCommit>,
    fatal_error: &mut Option<String>,
    events: &mut Vec<ViewportHostEvent>,
    fatal: bool,
    message: String,
) {
    if fatal && let Some(event) = take_pending_rejection(pending_commit, &message) {
        events.push(event);
    }
    latch_fatal_error(fatal_error, fatal, &message);
    events.push(ViewportHostEvent::RenderFailed(message));
}

fn take_pending_rejection(
    pending_commit: &mut Option<PendingViewportCommit>,
    message: &str,
) -> Option<ViewportHostEvent> {
    match pending_commit.take() {
        Some(PendingViewportCommit::Replace(commit)) => Some(ViewportHostEvent::Rejected {
            commit: *commit,
            message: message.to_owned(),
        }),
        Some(PendingViewportCommit::Clear(commit)) => Some(ViewportHostEvent::ClearRejected {
            commit,
            message: message.to_owned(),
        }),
        None => None,
    }
}

fn latch_fatal_error(fatal_error: &mut Option<String>, fatal: bool, message: &str) {
    if fatal && fatal_error.is_none() {
        *fatal_error = Some(format!(
            "{message}. Rendering is stopped until graphics are rebuilt by restarting the app"
        ));
    }
}

fn snapshot_from(viewport: &WgpuViewport) -> StageViewportSnapshot {
    let camera = camera_snapshot(viewport.camera_state());
    let selected = viewport.selected_mesh();
    let selected_mesh_index =
        selected.and_then(|selected| viewport.meshes().position(|mesh| mesh.id() == selected));
    let triangle_count = viewport.meshes().fold(0_u64, |total, mesh| {
        total.saturating_add(u64::try_from(mesh.triangle_count()).unwrap_or(u64::MAX))
    });
    StageViewportSnapshot {
        camera,
        wireframe: viewport.wireframe(),
        selected_mesh_index,
        mesh_count: viewport.mesh_count(),
        triangle_count,
        projection: viewport.text_projection(),
    }
}

fn camera_state(snapshot: CameraSnapshot) -> CameraState {
    CameraState {
        version: snapshot.version,
        yaw_radians: snapshot.yaw_radians,
        pitch_radians: snapshot.pitch_radians,
        target_x: snapshot.target[0],
        target_y: snapshot.target[1],
        target_z: snapshot.target[2],
        distance: snapshot.distance,
    }
}

fn camera_snapshot(camera: CameraState) -> CameraSnapshot {
    CameraSnapshot {
        version: camera.version,
        yaw_radians: camera.yaw_radians,
        pitch_radians: camera.pitch_radians,
        target: [camera.target_x, camera.target_y, camera.target_z],
        distance: camera.distance,
    }
}

fn diagnostics_summary(diagnostics: &AdapterDiagnostics, health: DeviceHealthStatus) -> String {
    let label = diagnostics.label.as_deref().unwrap_or("unlabeled adapter");
    format!(
        "Backend: {:?} | Device class: {:?} | Vendor: {:04x} | Device: {:04x} | Adapter: {} | Health: {:?}",
        diagnostics.backend,
        diagnostics.device_class,
        diagnostics.vendor_id,
        diagnostics.device_id,
        label,
        health
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    fn test_stage_commit(activity: &str) -> StageCommit {
        StageCommit {
            workspace_id: WorkspaceId::new(),
            selection_generation: SelectionGeneration::default(),
            source_run_id: None,
            source_generation: None,
            model_name: "test model".to_owned(),
            objects: Vec::new(),
            local_run: None,
            restore_request: None,
            desired_selected_object: None,
            activity: activity.to_owned(),
        }
    }

    fn test_clear_commit(project_transition: RequestId) -> StageClearCommit {
        StageClearCommit::new_project(&AppState::default(), project_transition)
    }

    #[test]
    fn camera_snapshot_round_trips_without_axis_or_yaw_changes() {
        let snapshot = CameraSnapshot {
            version: 1,
            yaw_radians: -0.75,
            pitch_radians: 0.4,
            target: [1.0, 2.0, 3.0],
            distance: 12.0,
        };
        assert_eq!(camera_snapshot(camera_state(snapshot.clone())), snapshot);
    }

    #[test]
    fn fatal_latch_makes_the_host_inert_until_rebuild() {
        assert!(host_is_usable(None, DeviceHealthStatus::Healthy));
        assert!(!host_is_usable(
            Some("device lost; restart required"),
            DeviceHealthStatus::Healthy
        ));
    }

    #[test]
    fn live_device_health_blocks_admission_and_interactions_before_fatal_is_latched() {
        let health = DeviceHealth::default();
        let fatal_error = None;
        assert!(host_is_usable(fatal_error, health.status()));
        assert!(host_unavailable_message(fatal_error, health.status()).is_none());

        health.report_out_of_memory();
        let status = health.status();
        assert_eq!(status, DeviceHealthStatus::OutOfMemory);
        assert!(!host_is_usable(fatal_error, status));
        let admission_error = match host_unavailable_message(fatal_error, status) {
            Some(message) => message,
            None => panic!("live unhealthy device must reject admission before the drain"),
        };
        assert!(admission_error.contains("OutOfMemory"));

        let queue_rejection = reject_queued_commit(
            PendingViewportCommit::Replace(Box::new(test_stage_commit("health-blocked queue"))),
            &admission_error,
        );
        assert!(matches!(
            queue_rejection,
            ViewportHostEvent::Rejected { commit, .. }
                if commit.activity == "health-blocked queue"
        ));
        let clear_transition = RequestId::new();
        let clear_rejection = reject_queued_commit(
            PendingViewportCommit::Clear(test_clear_commit(clear_transition.clone())),
            &admission_error,
        );
        assert!(matches!(
            clear_rejection,
            ViewportHostEvent::ClearRejected { commit, .. }
                if commit.project_transition == clear_transition
        ));

        let live_usable = host_is_usable(fatal_error, status);
        let gated_operations = ["paint", "camera", "selection", "wireframe", "finish frame"]
            .map(|operation| live_usable.then_some(operation));
        assert!(gated_operations.iter().all(Option::is_none));
    }

    #[test]
    fn fatal_health_transition_rejects_pending_transaction_once_and_makes_host_inert() {
        let replace =
            PendingViewportCommit::Replace(Box::new(test_stage_commit("test replacement")));
        let clear = PendingViewportCommit::Clear(StageClearCommit::new_project(
            &AppState::default(),
            RequestId::new(),
        ));

        for (pending, expects_clear_rejection) in [(replace, false), (clear, true)] {
            let mut pending_commit = Some(pending);
            let mut last_health = DeviceHealthStatus::Healthy;
            let mut fatal_error = None;
            let mut events = Vec::new();

            collect_device_health_transition(
                &mut last_health,
                DeviceHealthStatus::Lost,
                &mut pending_commit,
                &mut fatal_error,
                &mut events,
            );
            collect_device_health_transition(
                &mut last_health,
                DeviceHealthStatus::Lost,
                &mut pending_commit,
                &mut fatal_error,
                &mut events,
            );
            collect_device_health_transition(
                &mut last_health,
                DeviceHealthStatus::OutOfMemory,
                &mut pending_commit,
                &mut fatal_error,
                &mut events,
            );

            assert!(pending_commit.is_none());
            assert!(!host_is_usable(fatal_error.as_deref(), last_health));
            assert_eq!(events.len(), 3);
            assert!(match events.first() {
                Some(ViewportHostEvent::Rejected { .. }) => !expects_clear_rejection,
                Some(ViewportHostEvent::ClearRejected { .. }) => expects_clear_rejection,
                _ => false,
            });
            assert_eq!(
                events
                    .iter()
                    .filter(|event| matches!(event, ViewportHostEvent::Rejected { .. }))
                    .count(),
                usize::from(!expects_clear_rejection)
            );
            assert_eq!(
                events
                    .iter()
                    .filter(|event| matches!(event, ViewportHostEvent::ClearRejected { .. }))
                    .count(),
                usize::from(expects_clear_rejection)
            );
            assert_eq!(
                events
                    .iter()
                    .filter(|event| matches!(event, ViewportHostEvent::RenderFailed(_)))
                    .count(),
                2
            );
        }
    }

    #[test]
    fn fatal_health_flip_after_initial_sample_preempts_a_ready_applied_result() {
        let mut pending_commit = Some(PendingViewportCommit::Replace(Box::new(test_stage_commit(
            "ready replacement",
        ))));
        let mut last_health = DeviceHealthStatus::Healthy;
        let mut fatal_error = None;
        let mut events = Vec::new();
        let health = DeviceHealth::default();

        collect_device_health_transition(
            &mut last_health,
            health.status(),
            &mut pending_commit,
            &mut fatal_error,
            &mut events,
        );
        assert!(events.is_empty());

        // The prepare result is now taken and ready, then the device callback wins before its
        // identity is consumed. This is the second health sample in drain_callback_results.
        let prepare_result: Option<
            Result<lattice_viewport::WgpuPrepareOutcome, lattice_viewport::WgpuViewportError>,
        > = Some(Ok(lattice_viewport::WgpuPrepareOutcome {
            frame: lattice_viewport::WgpuFrameStatus::Ready,
            replacement: Some(Ok(ReplacementOutcome::Applied)),
        }));
        health.report_out_of_memory();
        collect_device_health_transition(
            &mut last_health,
            health.status(),
            &mut pending_commit,
            &mut fatal_error,
            &mut events,
        );

        let published_applied = matches!(
            prepare_result,
            Some(Ok(lattice_viewport::WgpuPrepareOutcome {
                replacement: Some(Ok(ReplacementOutcome::Applied)),
                ..
            }))
        ) && pending_commit.take().is_some();
        assert!(!published_applied);
        assert!(matches!(
            events.as_slice(),
            [
                ViewportHostEvent::Rejected { .. },
                ViewportHostEvent::RenderFailed(_)
            ]
        ));
        assert!(!host_is_usable(fatal_error.as_deref(), health.status()));
    }

    #[test]
    fn fatal_paint_rejects_pending_transaction_once_and_makes_host_inert() {
        let replace =
            PendingViewportCommit::Replace(Box::new(test_stage_commit("paint replacement")));
        let clear = PendingViewportCommit::Clear(StageClearCommit::new_project(
            &AppState::default(),
            RequestId::new(),
        ));

        for (pending, expects_clear_rejection) in [(replace, false), (clear, true)] {
            let mut pending_commit = Some(pending);
            let mut fatal_error = None;
            let mut events = Vec::new();

            collect_render_failure(
                &mut pending_commit,
                &mut fatal_error,
                &mut events,
                true,
                "CAD viewport paint failed: test fatal paint".to_owned(),
            );
            collect_render_failure(
                &mut pending_commit,
                &mut fatal_error,
                &mut events,
                true,
                "CAD viewport paint failed: later fatal paint".to_owned(),
            );

            assert!(pending_commit.is_none());
            assert!(!host_is_usable(
                fatal_error.as_deref(),
                DeviceHealthStatus::Healthy
            ));
            assert_eq!(events.len(), 3);
            assert!(match events.first() {
                Some(ViewportHostEvent::Rejected { .. }) => !expects_clear_rejection,
                Some(ViewportHostEvent::ClearRejected { .. }) => expects_clear_rejection,
                _ => false,
            });
            assert_eq!(
                events
                    .iter()
                    .filter(|event| matches!(event, ViewportHostEvent::Rejected { .. }))
                    .count(),
                usize::from(!expects_clear_rejection)
            );
            assert_eq!(
                events
                    .iter()
                    .filter(|event| matches!(event, ViewportHostEvent::ClearRejected { .. }))
                    .count(),
                usize::from(expects_clear_rejection)
            );
        }

        let mut pending_commit = None;
        let mut fatal_error = None;
        let mut events = vec![ViewportHostEvent::Applied {
            commit: test_stage_commit("already applied"),
            snapshot: StageViewportSnapshot {
                camera: CameraSnapshot::default(),
                wireframe: false,
                selected_mesh_index: None,
                mesh_count: 0,
                triangle_count: 0,
                projection: "test projection".to_owned(),
            },
        }];
        collect_render_failure(
            &mut pending_commit,
            &mut fatal_error,
            &mut events,
            true,
            "CAD viewport paint failed: after Applied".to_owned(),
        );
        assert!(matches!(
            events.as_slice(),
            [
                ViewportHostEvent::Applied { .. },
                ViewportHostEvent::RenderFailed(_)
            ]
        ));
    }

    #[test]
    fn queued_clear_blocks_newer_begin_and_queue_without_losing_restore_identity() {
        let original_transition = RequestId::new();
        let mut pending_commit = None;
        assert!(
            install_queued_commit(
                &mut pending_commit,
                PendingViewportCommit::Clear(test_clear_commit(original_transition.clone())),
            )
            .is_none()
        );

        assert!(pending_clear_blocks_supersession(&pending_commit));

        let queue_rejection = install_queued_commit(
            &mut pending_commit,
            PendingViewportCommit::Replace(Box::new(test_stage_commit(
                "newer prepared replacement",
            ))),
        );
        assert!(matches!(
            queue_rejection,
            Some(ViewportHostEvent::Rejected { commit, .. })
                if commit.activity == "newer prepared replacement"
        ));
        assert!(matches!(
            pending_commit.as_ref(),
            Some(PendingViewportCommit::Clear(commit))
                if commit.project_transition == original_transition
        ));

        let eventual = take_pending_rejection(&mut pending_commit, "clear callback failed");
        assert!(matches!(
            eventual,
            Some(ViewportHostEvent::ClearRejected { commit, .. })
                if commit.project_transition == original_transition
        ));
        assert!(take_pending_rejection(&mut pending_commit, "duplicate callback").is_none());
    }

    #[test]
    fn queued_replacement_allows_invalidation_and_stale_result_cannot_publish() {
        let mut pending_commit = None;
        assert!(
            install_queued_commit(
                &mut pending_commit,
                PendingViewportCommit::Replace(Box::new(test_stage_commit(
                    "selection A replacement",
                ))),
            )
            .is_none()
        );

        // begin_stage_preparation uses this distinction before minting selection B's token.
        assert!(!pending_clear_blocks_supersession(&pending_commit));
        let stale_event = take_stale_pending_event(&mut pending_commit);
        assert!(matches!(
            stale_event,
            Some(ViewportHostEvent::Rejected { commit, .. })
                if commit.activity == "selection A replacement"
        ));
        assert!(pending_commit.is_none());
        assert!(take_stale_pending_event(&mut pending_commit).is_none());
    }

    #[test]
    fn newer_replacement_retires_prior_replacement_exactly_once() {
        let mut pending_commit = None;
        assert!(
            install_queued_commit(
                &mut pending_commit,
                PendingViewportCommit::Replace(Box::new(test_stage_commit("replacement A"))),
            )
            .is_none()
        );

        let retirement = install_queued_commit(
            &mut pending_commit,
            PendingViewportCommit::Replace(Box::new(test_stage_commit("replacement B"))),
        );
        assert!(matches!(
            retirement,
            Some(ViewportHostEvent::Rejected { commit, message })
                if commit.activity == "replacement A"
                    && message == SUPERSEDED_REPLACEMENT_MESSAGE
        ));
        assert!(matches!(
            pending_commit.as_ref(),
            Some(PendingViewportCommit::Replace(commit))
                if commit.activity == "replacement B"
        ));

        let eventual = take_pending_rejection(&mut pending_commit, "replacement B callback failed");
        assert!(matches!(
            eventual,
            Some(ViewportHostEvent::Rejected { commit, .. })
                if commit.activity == "replacement B"
        ));
        assert!(take_pending_rejection(&mut pending_commit, "duplicate callback").is_none());
    }

    #[test]
    fn queued_clear_retires_replacement_and_keeps_restore_identity() {
        let mut pending_commit = None;
        assert!(
            install_queued_commit(
                &mut pending_commit,
                PendingViewportCommit::Replace(Box::new(test_stage_commit(
                    "replacement before restore",
                ))),
            )
            .is_none()
        );
        let restore_transition = RequestId::new();

        let retirement = install_queued_commit(
            &mut pending_commit,
            PendingViewportCommit::Clear(test_clear_commit(restore_transition.clone())),
        );
        assert!(matches!(
            retirement,
            Some(ViewportHostEvent::Rejected { commit, message })
                if commit.activity == "replacement before restore"
                    && message == SUPERSEDED_REPLACEMENT_MESSAGE
        ));
        assert!(matches!(
            pending_commit.as_ref(),
            Some(PendingViewportCommit::Clear(commit))
                if commit.project_transition == restore_transition
        ));

        let eventual = take_pending_rejection(&mut pending_commit, "restore callback failed");
        assert!(matches!(
            eventual,
            Some(ViewportHostEvent::ClearRejected { commit, .. })
                if commit.project_transition == restore_transition
        ));
        assert!(take_pending_rejection(&mut pending_commit, "duplicate callback").is_none());
    }
}
