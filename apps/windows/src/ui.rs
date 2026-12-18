use std::path::PathBuf;
use std::time::{Duration, Instant};

use eframe::egui;

use crate::design_system::{self, TurnTelemetry};
use crate::model::{
    AppState, ArtifactRecord, BackendOwnershipState, ConnectionState, ResourceState, RunTruth,
    StartingPoint, StudioMode,
};
use crate::persistence::{PROJECT_EXTENSION, default_project_path};
use crate::platform::{DialogBridge, DialogKind, DialogRequestId, DialogResult};
use crate::reducer::{AppIntent, Effect, reduce};
use crate::runtime::RuntimeBridge;
use crate::viewport::{ViewportHost, ViewportHostEvent};

const AUTOSAVE_DELAY: Duration = Duration::from_millis(750);

pub struct LatticeApp {
    pub state: AppState,
    runtime: Option<RuntimeBridge>,
    dialogs: DialogBridge,
    launch_dispatched: bool,
    last_edit: Instant,
    evidence_tab: EvidenceTab,
    dialog_epoch: u64,
    pending_open_project: Option<PendingDialog<()>>,
    pending_project_save: Option<PendingDialog<()>>,
    pending_import_stl: Option<PendingDialog<()>>,
    pending_attachment: Option<PendingDialog<()>>,
    pending_artifact_save: Option<PendingDialog<(ArtifactRecord, crate::ids::SelectionGeneration)>>,
    pending_package_save: Option<PendingDialog<crate::ids::SelectionGeneration>>,
    settings_open: bool,
    api_base_url_draft: String,
    design_map_search: String,
    viewport: Option<ViewportHost>,
    viewport_unavailable: Option<String>,
    dark_mode: bool,
}

#[derive(Clone, Debug)]
struct PendingDialog<T> {
    request_id: DialogRequestId,
    workspace_id: crate::ids::WorkspaceId,
    epoch: u64,
    payload: T,
}

impl<T> PendingDialog<T> {
    fn new(
        request_id: DialogRequestId,
        workspace_id: crate::ids::WorkspaceId,
        epoch: u64,
        payload: T,
    ) -> Self {
        Self {
            request_id,
            workspace_id,
            epoch,
            payload,
        }
    }
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq)]
enum EvidenceTab {
    #[default]
    Evidence,
    History,
    Activity,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum ProjectTransitionIntent {
    New,
    Open,
}

impl LatticeApp {
    pub fn new(context: &eframe::CreationContext<'_>, fixture: bool) -> Self {
        let dark_mode = context.egui_ctx.style().visuals.dark_mode;
        design_system::apply(&context.egui_ctx, dark_mode);
        let mut state = if fixture {
            crate::model::fixture_state()
        } else {
            AppState::default()
        };
        let (viewport, viewport_unavailable) = if fixture {
            (None, None)
        } else {
            match ViewportHost::new(context) {
                Ok(viewport) => (Some(viewport), None),
                Err(error) => {
                    state.notice = Some(error.clone());
                    (None, Some(error))
                }
            }
        };
        let runtime = match RuntimeBridge::start(context.egui_ctx.clone()) {
            Ok(runtime) => Some(runtime),
            Err(error) => {
                state.notice = Some(error.to_string());
                None
            }
        };
        let api_base_url_draft = state.base_url.clone();
        Self {
            state,
            runtime,
            dialogs: DialogBridge::default(),
            launch_dispatched: fixture,
            last_edit: Instant::now(),
            evidence_tab: EvidenceTab::default(),
            dialog_epoch: 0,
            pending_open_project: None,
            pending_project_save: None,
            pending_import_stl: None,
            pending_attachment: None,
            pending_artifact_save: None,
            pending_package_save: None,
            settings_open: false,
            api_base_url_draft,
            design_map_search: String::new(),
            viewport,
            viewport_unavailable,
            dark_mode,
        }
    }

    pub fn fixture_for_test() -> Self {
        let state = crate::model::fixture_state();
        let api_base_url_draft = state.base_url.clone();
        Self {
            state,
            runtime: None,
            dialogs: DialogBridge::default(),
            launch_dispatched: true,
            last_edit: Instant::now(),
            evidence_tab: EvidenceTab::default(),
            dialog_epoch: 0,
            pending_open_project: None,
            pending_project_save: None,
            pending_import_stl: None,
            pending_attachment: None,
            pending_artifact_save: None,
            pending_package_save: None,
            settings_open: false,
            api_base_url_draft,
            design_map_search: String::new(),
            viewport: None,
            viewport_unavailable: None,
            dark_mode: true,
        }
    }

    fn dispatch(&mut self, intent: AppIntent) {
        let workspace_before = self.state.workspace_id.clone();
        let transition_before = self.state.pending.project_transition.clone();
        let transition_intent = project_transition_intent(&intent);
        let exact_project_clear_terminal = exact_pending_project_clear(&self.state, &intent);
        let effects = reduce(&mut self.state, intent);
        let admitted_project_transition = project_transition_was_admitted(
            transition_intent,
            transition_before.as_ref(),
            self.state.pending.project_transition.as_ref(),
            &effects,
        );
        let project_transition_terminated =
            transition_before.is_some() && self.state.pending.project_transition.is_none();
        if admitted_project_transition
            || exact_project_clear_terminal
            || project_transition_terminated
            || self.state.workspace_id != workspace_before
        {
            self.invalidate_pending_dialogs();
        }
        self.handle_effects(effects);
    }

    fn invalidate_pending_dialogs(&mut self) {
        self.dialog_epoch = self.dialog_epoch.saturating_add(1);
        self.clear_pending_dialogs();
    }

    fn clear_pending_dialogs(&mut self) {
        self.pending_open_project = None;
        self.pending_project_save = None;
        self.pending_import_stl = None;
        self.pending_attachment = None;
        self.pending_artifact_save = None;
        self.pending_package_save = None;
    }

    fn handle_effects(&mut self, effects: Vec<Effect>) {
        for effect in effects {
            match effect {
                Effect::Runtime(command) => {
                    self.send_runtime(command);
                }
                Effect::CancelRuntimeWatch { run_id, request_id } => {
                    if let Some(runtime) = self.runtime.as_ref() {
                        runtime.cancel_watch(&run_id, request_id.as_ref());
                    }
                }
                Effect::BeginStagePreparation(mut command) => {
                    self.send_stage_preparation(&mut command);
                }
                Effect::InvalidateStage => {
                    if let Some(viewport) = self.viewport.as_mut()
                        && let Err(error) = viewport.begin_stage_preparation()
                    {
                        self.state.notice = Some(error);
                    }
                }
                Effect::StagePrepared(replacement) => {
                    let event = match self.viewport.as_mut() {
                        Some(viewport) => viewport.queue_replacement(replacement),
                        None => Some(ViewportHostEvent::Rejected {
                            commit: replacement.commit,
                            message: self
                                .viewport_unavailable
                                .clone()
                                .unwrap_or_else(|| "CAD viewport is unavailable".to_owned()),
                        }),
                    };
                    if let Some(event) = event {
                        self.handle_viewport_event(event);
                    }
                }
                Effect::StageClear(commit) => {
                    let event = match self.viewport.as_mut() {
                        Some(viewport) => viewport.clear_scene(commit),
                        None => Some(ViewportHostEvent::ClearRejected {
                            commit,
                            message: self
                                .viewport_unavailable
                                .clone()
                                .unwrap_or_else(|| "CAD viewport is unavailable".to_owned()),
                        }),
                    };
                    if let Some(event) = event {
                        self.handle_viewport_event(event);
                    }
                }
                Effect::Persist => {
                    self.last_edit = Instant::now();
                }
            }
        }
    }

    fn send_runtime(&mut self, command: crate::model::RuntimeCommand) {
        let rejected = match self.runtime.as_ref() {
            Some(runtime) => match runtime.send(command) {
                Ok(()) => None,
                Err(error) => {
                    let message = error.to_string();
                    error
                        .into_rejected_command()
                        .map(|command| (command, message))
                }
            },
            None => Some((command, "background runtime is unavailable".to_owned())),
        };
        if let Some((command, message)) = rejected {
            self.dispatch(AppIntent::RuntimeCommandRejected { command, message });
        }
    }

    fn send_stage_preparation(&mut self, command: &mut crate::model::RuntimeCommand) {
        let permit = match self.runtime.as_ref() {
            Some(runtime) => match runtime.try_reserve_stage_command() {
                Ok(permit) => permit,
                Err(error) => {
                    self.dispatch(AppIntent::RuntimeCommandRejected {
                        command: command.clone(),
                        message: error.to_string(),
                    });
                    return;
                }
            },
            None => {
                self.dispatch(AppIntent::RuntimeCommandRejected {
                    command: command.clone(),
                    message: "background runtime is unavailable".to_owned(),
                });
                return;
            }
        };
        let token = self
            .viewport
            .as_mut()
            .ok_or_else(|| {
                self.viewport_unavailable
                    .clone()
                    .unwrap_or_else(|| "CAD viewport is unavailable".to_owned())
            })
            .and_then(ViewportHost::begin_stage_preparation);
        match token {
            Ok(token) => {
                set_replacement_token(command, token);
                permit.send(command.clone());
            }
            Err(error) => {
                drop(permit);
                self.dispatch(AppIntent::RuntimeCommandRejected {
                    command: command.clone(),
                    message: error,
                });
            }
        }
    }

    fn handle_viewport_event(&mut self, event: ViewportHostEvent) {
        match event {
            ViewportHostEvent::Applied { commit, snapshot } => {
                self.dispatch(AppIntent::StageApplied { commit, snapshot });
            }
            ViewportHostEvent::Rejected { commit, message } => {
                self.dispatch(AppIntent::StageRejected { commit, message });
            }
            ViewportHostEvent::Cleared(commit) => {
                let opened_project = matches!(
                    &commit.action,
                    crate::viewport::StageClearAction::OpenProject { .. }
                );
                self.dispatch(AppIntent::StageCleared(commit));
                if opened_project {
                    self.api_base_url_draft.clone_from(&self.state.base_url);
                    self.launch_dispatched = true;
                }
            }
            ViewportHostEvent::ClearRejected { commit, message } => {
                self.dispatch(AppIntent::StageClearRejected { commit, message });
            }
            ViewportHostEvent::RenderFailed(message) => {
                self.dispatch(AppIntent::StageRenderFailed(message));
            }
        }
    }

    fn drain_viewport(&mut self) {
        let events = self
            .viewport
            .as_mut()
            .map(ViewportHost::drain_callback_results)
            .unwrap_or_default();
        for event in events {
            self.handle_viewport_event(event);
        }
    }

    fn drain_runtime(&mut self) {
        let events = self
            .runtime
            .as_ref()
            .map(|runtime| runtime.drain().collect::<Vec<_>>())
            .unwrap_or_default();
        for event in events {
            self.dispatch(AppIntent::Runtime(event));
        }
    }

    fn drain_dialogs(&mut self) {
        let results = self.dialogs.drain().collect::<Vec<_>>();
        for DialogResult {
            request_id,
            kind,
            path,
        } in results
        {
            match kind {
                DialogKind::OpenProject => {
                    let pending = take_pending_dialog(
                        &mut self.pending_open_project,
                        request_id,
                        &self.state.workspace_id,
                        self.dialog_epoch,
                    );
                    if let (Some(path), Some(())) = (path, pending) {
                        self.dispatch(AppIntent::OpenProject(path));
                    }
                }
                DialogKind::SaveProject => {
                    let pending = take_pending_dialog(
                        &mut self.pending_project_save,
                        request_id,
                        &self.state.workspace_id,
                        self.dialog_epoch,
                    );
                    if let (Some(path), Some(())) = (path, pending) {
                        let path = with_project_extension(path);
                        self.dispatch(AppIntent::SaveProject(path));
                    }
                }
                DialogKind::ImportStl => {
                    let pending = take_pending_dialog(
                        &mut self.pending_import_stl,
                        request_id,
                        &self.state.workspace_id,
                        self.dialog_epoch,
                    );
                    if let (Some(path), Some(())) = (path, pending) {
                        self.dispatch(AppIntent::ImportLocalStl(path));
                    }
                }
                DialogKind::AddAttachment => {
                    let pending = take_pending_dialog(
                        &mut self.pending_attachment,
                        request_id,
                        &self.state.workspace_id,
                        self.dialog_epoch,
                    );
                    if let (Some(path), Some(())) = (path, pending) {
                        self.dispatch(AppIntent::AddAttachment(path));
                    }
                }
                DialogKind::SaveArtifact => {
                    let pending = take_pending_dialog(
                        &mut self.pending_artifact_save,
                        request_id,
                        &self.state.workspace_id,
                        self.dialog_epoch,
                    );
                    if let (Some(path), Some((artifact, selection_generation))) = (path, pending) {
                        if selection_generation == self.state.selection.generation_token {
                            self.dispatch(AppIntent::SaveArtifact {
                                artifact,
                                destination: path,
                            });
                        } else {
                            self.state.notice = Some(
                                "The selection changed while Save As was open; no artifact was downloaded."
                                    .to_owned(),
                            );
                        }
                    }
                }
                DialogKind::SavePackage => {
                    let pending = take_pending_dialog(
                        &mut self.pending_package_save,
                        request_id,
                        &self.state.workspace_id,
                        self.dialog_epoch,
                    );
                    if let (Some(path), Some(selection_generation)) = (path, pending) {
                        if selection_generation == self.state.selection.generation_token {
                            self.dispatch(AppIntent::SavePackage(with_zip_extension(path)));
                        } else {
                            self.state.notice = Some(
                                "The selection changed while Save As was open; no package was downloaded."
                                    .to_owned(),
                            );
                        }
                    }
                }
            }
        }
    }

    fn maybe_autosave(&mut self) {
        if self.state.dirty
            && self.last_edit.elapsed() >= AUTOSAVE_DELAY
            && let Some(path) = self.state.project.manifest_path.clone()
            && self.state.pending.project_io.is_none()
        {
            self.dispatch(AppIntent::SaveProject(path));
            self.last_edit = Instant::now();
        }
    }

    fn mark_edited(&mut self) {
        self.state.dirty = true;
        self.last_edit = Instant::now();
    }

    fn top_bar(&mut self, context: &egui::Context) {
        egui::TopBottomPanel::top("lattice-top-bar").show(context, |ui| {
            ui.horizontal(|ui| {
                ui.heading("Lattice");
                ui.separator();
                if ui
                    .add_enabled(
                        !self.state.fixture_mode && mutating_dialog_launches_enabled(&self.state),
                        egui::Button::new("New"),
                    )
                    .on_hover_text("Create a new Windows project")
                    .clicked()
                {
                    self.dispatch(AppIntent::NewProject);
                }
                if ui
                    .add_enabled(
                        !self.state.fixture_mode && mutating_dialog_launches_enabled(&self.state),
                        egui::Button::new("Open..."),
                    )
                    .on_hover_text("Open a Lattice Windows project; unavailable while another file operation is active")
                    .clicked()
                {
                    let request_id = self.dialogs.open(DialogKind::OpenProject, None);
                    self.pending_open_project = Some(PendingDialog::new(
                        request_id,
                        self.state.workspace_id.clone(),
                        self.dialog_epoch,
                        (),
                    ));
                }
                if ui
                    .add_enabled(
                        !self.state.fixture_mode && mutating_dialog_launches_enabled(&self.state),
                        egui::Button::new("Save"),
                    )
                    .on_hover_text("Save this project; unavailable while another file operation is active")
                    .clicked()
                {
                    if let Some(path) = self.state.project.manifest_path.clone() {
                        self.dispatch(AppIntent::SaveProject(path));
                    } else {
                        let name = default_project_path(
                            std::path::Path::new("."),
                            &self.state.project.name,
                        )
                        .file_name()
                        .and_then(|value| value.to_str())
                        .unwrap_or("Untitled-Design.latticewin")
                        .to_owned();
                        let request_id = self.dialogs.open(DialogKind::SaveProject, Some(name));
                        self.pending_project_save = Some(PendingDialog::new(
                            request_id,
                            self.state.workspace_id.clone(),
                            self.dialog_epoch,
                            (),
                        ));
                    }
                }
                if ui
                    .add_enabled(
                        !self.state.fixture_mode && mutating_dialog_launches_enabled(&self.state),
                        egui::Button::new("Import STL..."),
                    )
                    .on_hover_text("Import an STL locally; this never starts an Assistant turn")
                    .clicked()
                {
                    let request_id = self.dialogs.open(DialogKind::ImportStl, None);
                    self.pending_import_stl = Some(PendingDialog::new(
                        request_id,
                        self.state.workspace_id.clone(),
                        self.dialog_epoch,
                        (),
                    ));
                }
                ui.separator();
                let refresh = ui.add_enabled(
                    !self.state.fixture_mode
                        && matches!(self.state.connection, ConnectionState::Ready { .. }),
                    egui::Button::new("Refresh"),
                )
                .on_hover_text("Refresh is available when the configured server is connected");
                if refresh.clicked() {
                    self.dispatch(AppIntent::Refresh);
                }
                ui.separator();
                if ui.button("Settings...").clicked() {
                    self.api_base_url_draft.clone_from(&self.state.base_url);
                    self.settings_open = true;
                }
                let prior_mode = self.state.mode;
                ui.selectable_value(&mut self.state.mode, StudioMode::Autopilot, "Autopilot");
                ui.selectable_value(&mut self.state.mode, StudioMode::Advanced, "Advanced");
                if self.state.mode != prior_mode {
                    self.mark_edited();
                }
                ui.separator();
                connection_badge(ui, &self.state.connection);
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let theme_label = if self.dark_mode { "☀ Light" } else { "☾ Dark" };
                    if ui.button(theme_label).on_hover_text("Switch the Lattice color theme").clicked() {
                        self.dark_mode = !self.dark_mode;
                        design_system::apply(context, self.dark_mode);
                    }
                    ui.label(&self.state.project.name);
                });
            });
        });
    }

    fn fixture_banner(&self, context: &egui::Context) {
        if !self.state.fixture_mode {
            return;
        }
        egui::TopBottomPanel::top("fixture-warning")
            .exact_height(30.0)
            .show(context, |ui| {
                let rect = ui.max_rect();
                ui.painter()
                    .rect_filled(rect, 0.0, design_system::tokens(self.dark_mode).failure);
                ui.centered_and_justified(|ui| {
                    ui.label(
                        egui::RichText::new("FIXTURE DATA - NOT BACKEND")
                            .strong()
                            .color(design_system::tokens(self.dark_mode).accent_foreground),
                    );
                });
            });
    }

    fn settings(&mut self, context: &egui::Context) {
        if !self.settings_open {
            return;
        }
        let mut open = self.settings_open;
        let mut apply = false;
        egui::Window::new("Windows client settings")
            .open(&mut open)
            .collapsible(false)
            .resizable(true)
            .show(context, |ui| {
                ui.label("Lattice API base URL");
                ui.add(
                    egui::TextEdit::singleline(&mut self.api_base_url_draft)
                        .char_limit(crate::validation::MAX_BASE_URL_CHARS)
                        .desired_width(420.0),
                );
                ui.small("HTTP is accepted only for literal loopback addresses; HTTPS may be configured for an external backend.");
                ui.small("Repository-local automatic start is limited to http://127.0.0.1:8000 (or localhost) and currently reports the Python POSIX portability prerequisite truthfully on Windows.");
                if let ConnectionState::Offline { reason } = &self.state.connection {
                    ui.colored_label(
                        design_system::tokens(self.dark_mode).failure,
                        format!("Offline: {reason}"),
                    );
                }
                ui.horizontal(|ui| {
                    let can_apply = !self.state.fixture_mode
                        && self.state.active_remote_run().is_none()
                        && self.api_base_url_draft.trim() != self.state.base_url;
                    if ui
                        .add_enabled(can_apply, egui::Button::new("Apply and reconnect"))
                        .clicked()
                    {
                        apply = true;
                    }
                    if ui.button("Reset field").clicked() {
                        self.api_base_url_draft.clone_from(&self.state.base_url);
                    }
                });
            });
        self.settings_open = open;
        if apply {
            self.dispatch(AppIntent::Reconnect(self.api_base_url_draft.clone()));
            if self.state.notice.is_none() {
                self.settings_open = false;
            }
        }
    }

    fn design_map(&mut self, context: &egui::Context) {
        if !self.state.panes.design_map_visible {
            return;
        }
        let panel = egui::SidePanel::left("design-map")
            .resizable(true)
            .default_width(f32::from(self.state.panes.design_map_width))
            .width_range(180.0..=560.0)
            .show(context, |ui| {
                ui.horizontal(|ui| {
                    ui.heading("Design Map");
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui.small_button("Hide").clicked() {
                            self.state.panes.design_map_visible = false;
                            self.mark_edited();
                        }
                    });
                });
                ui.separator();
                let name_response = ui.add(
                    egui::TextEdit::singleline(&mut self.state.project.name)
                        .hint_text("Project name")
                        .char_limit(256),
                );
                if name_response.changed() {
                    self.mark_edited();
                }
                ui.add_space(8.0);
                ui.add(
                    egui::TextEdit::singleline(&mut self.design_map_search)
                        .hint_text("Search design map")
                        .char_limit(256),
                );
                let query = self.design_map_search.trim().to_ascii_lowercase();
                let objects = design_map_objects(&self.state.evidence.parts, &query);
                let mut selection = None;
                let mut object_selection = None;
                egui::ScrollArea::vertical().show(ui, |ui| {
                    ui.label(egui::RichText::new("DESIGN").small().strong());
                    ui.label(format!(
                        "{}\n{} version(s)",
                        self.state.project.name,
                        self.state.project.runs.len()
                    ));
                    ui.add_space(8.0);
                    ui.label(egui::RichText::new("OBJECTS").small().strong());
                    if objects.is_empty() {
                        ui.label(if query.is_empty() {
                            "No objects available for the selected version."
                        } else {
                            "No matching objects."
                        });
                    }
                    for object in &objects {
                        let selected =
                            self.state.selection.object_id.as_deref() == Some(object.id.as_str());
                        if ui
                            .selectable_label(
                                selected,
                                format!("{}\n{}", object.name, object.subtitle),
                            )
                            .clicked()
                        {
                            object_selection = Some(object.id.clone());
                        }
                    }
                    ui.add_space(8.0);
                    ui.label(egui::RichText::new("VERSIONS").small().strong());
                    if self.state.project.runs.is_empty() {
                        ui.label(
                            "No versions yet. Import an STL offline or explicitly create one.",
                        );
                    }
                    for run in &self.state.project.runs {
                        if !query.is_empty()
                            && !run.title.to_ascii_lowercase().contains(&query)
                            && !run.run_id.to_ascii_lowercase().contains(&query)
                        {
                            continue;
                        }
                        let selected = self.state.selection.run_id.as_deref() == Some(&run.run_id);
                        let label = format!("{}\n{}", run.title, run.truth.label());
                        if ui.selectable_label(selected, label).clicked() {
                            selection = Some((run.run_id.clone(), run.generation.clone()));
                        }
                    }
                    ui.add_space(8.0);
                    ui.label(egui::RichText::new("EVIDENCE").small().strong());
                    design_map_resource_row(ui, "Parts", &self.state.evidence.parts);
                    design_map_resource_row(ui, "Checks", &self.state.evidence.checks);
                    design_map_resource_row(ui, "Report", &self.state.evidence.report);
                    ui.add_space(8.0);
                    ui.label(egui::RichText::new("EXPORTS").small().strong());
                    match &self.state.evidence.artifacts {
                        ResourceState::Ready(artifacts) => {
                            for artifact in artifacts.iter().filter(|artifact| {
                                query.is_empty()
                                    || artifact.name.to_ascii_lowercase().contains(&query)
                            }) {
                                ui.label(&artifact.name);
                            }
                        }
                        other => resource_status(ui, other),
                    }
                });
                if let Some((run_id, generation)) = selection {
                    self.dispatch(AppIntent::SelectRun { run_id, generation });
                }
                if let Some(object_id) = object_selection {
                    self.state.selection.object_id = Some(object_id);
                    self.mark_edited();
                }
            });
        let width = panel.response.rect.width().round().clamp(180.0, 560.0) as u16;
        if self.state.panes.design_map_visible
            && self.state.panes.design_map_width.abs_diff(width) > 1
        {
            self.state.panes.design_map_width = width;
            self.mark_edited();
        }
    }

    fn evidence(&mut self, context: &egui::Context) {
        if !self.state.panes.evidence_visible {
            return;
        }
        let panel = egui::SidePanel::right("evidence")
            .resizable(true)
            .default_width(f32::from(self.state.panes.evidence_width))
            .width_range(220.0..=700.0)
            .show(context, |ui| {
                ui.horizontal(|ui| {
                    ui.heading("Evidence");
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui.small_button("Hide").clicked() {
                            self.state.panes.evidence_visible = false;
                            self.mark_edited();
                        }
                    });
                });
                ui.horizontal(|ui| {
                    ui.selectable_value(&mut self.evidence_tab, EvidenceTab::Evidence, "Evidence");
                    ui.selectable_value(&mut self.evidence_tab, EvidenceTab::History, "History");
                    ui.selectable_value(&mut self.evidence_tab, EvidenceTab::Activity, "Activity");
                });
                ui.separator();
                egui::ScrollArea::vertical().show(ui, |ui| match self.evidence_tab {
                    EvidenceTab::Evidence => self.evidence_content(ui),
                    EvidenceTab::History => self.history_content(ui),
                    EvidenceTab::Activity => {
                        for item in self.state.activity.iter().rev().take(20) {
                            ui.label(&item.summary);
                            ui.separator();
                        }
                    }
                });
            });
        let width = panel.response.rect.width().round().clamp(220.0, 700.0) as u16;
        if self.state.panes.evidence_visible && self.state.panes.evidence_width.abs_diff(width) > 1
        {
            self.state.panes.evidence_width = width;
            self.mark_edited();
        }
    }

    fn evidence_content(&mut self, ui: &mut egui::Ui) {
        let can_reload = !self.state.fixture_mode
            && self
                .state
                .selected_run()
                .is_some_and(|run| !run.local_only && run.generation.is_some())
            && matches!(self.state.connection, ConnectionState::Ready { .. });
        if ui
            .add_enabled(can_reload, egui::Button::new("Reload selected resources"))
            .on_hover_text(if can_reload {
                "Reload independent evidence resources for the selected version"
            } else {
                "Select a server-backed version while connected to reload its evidence"
            })
            .clicked()
        {
            self.dispatch(AppIntent::ReloadSelectedResources);
        }
        if let Some(run) = self.state.selected_run() {
            ui.heading(&run.title);
            truth_badge(ui, &run.truth);
            ui.monospace(format!("Run: {}", short_hash(&run.run_id)))
                .on_hover_text(&run.run_id);
            let generation = run.generation.as_deref().unwrap_or("unavailable");
            ui.monospace(format!("Generation: {}", short_hash(generation)))
                .on_hover_text(generation);
            if run.local_only {
                ui.label("Local STL - no backend checks or package exist.");
            }
        } else {
            ui.label("Select a version to inspect its independent evidence resources.");
        }
        ui.separator();
        resource_json(
            ui,
            "Run status, refusal, assumptions, and errors",
            &self.state.evidence.run,
        );
        resource_json(ui, "Parts", &self.state.evidence.parts);
        resource_json(ui, "Checks and measurements", &self.state.evidence.checks);
        resource_text(ui, "Report", &self.state.evidence.report);
        let artifacts = self.state.evidence.artifacts.clone();
        ui.collapsing("Artifacts", |ui| match artifacts {
            ResourceState::Ready(items) => {
                for item in items {
                    ui.group(|ui| {
                        ui.label(egui::RichText::new(&item.name).strong());
                        if let Some(hash) = &item.sha256 {
                            ui.monospace(format!("SHA-256: {}", short_oid(hash)));
                        } else {
                            ui.small("Legacy artifact: the backend advertised no digest.");
                        }
                        ui.horizontal(|ui| {
                            let can_view = item.name.to_ascii_lowercase().ends_with(".stl");
                            if ui
                                .add_enabled(can_view, egui::Button::new("View"))
                                .on_hover_text(if can_view {
                                    "Download, validate, and load this STL into Stage"
                                } else {
                                    "Only STL artifacts can be viewed on the CAD Stage"
                                })
                                .clicked()
                            {
                                self.dispatch(AppIntent::ViewArtifact(item.clone()));
                            }
                            if ui
                                .add_enabled(
                                    mutating_dialog_launches_enabled(&self.state),
                                    egui::Button::new("Save As..."),
                                )
                                .clicked()
                            {
                                let request_id = self
                                    .dialogs
                                    .open(DialogKind::SaveArtifact, Some(item.name.clone()));
                                self.pending_artifact_save = Some(PendingDialog::new(
                                    request_id,
                                    self.state.workspace_id.clone(),
                                    self.dialog_epoch,
                                    (item.clone(), self.state.selection.generation_token),
                                ));
                            }
                            if let Some(path) = item.saved_path.as_deref()
                                && ui.button("Reveal").clicked()
                                && let Err(error) = crate::platform::reveal(path)
                            {
                                self.state.notice =
                                    Some(format!("Could not reveal saved artifact: {error}"));
                            }
                        });
                    });
                }
            }
            other => resource_status(ui, &other),
        });
        ui.collapsing("Package", |ui| {
            let remote_run_id = self
                .state
                .selected_run()
                .filter(|run| !run.local_only && run.generation.is_some())
                .map(|run| run.run_id.clone());
            let can_save = remote_run_id.is_some()
                && !self.state.fixture_mode
                && matches!(self.state.connection, ConnectionState::Ready { .. })
                && !self.state.evidence.package.is_loading()
                && mutating_dialog_launches_enabled(&self.state);
            if ui
                .add_enabled(can_save, egui::Button::new("Save package as..."))
                .on_hover_text(if can_save {
                    "Download and save the exact package bytes"
                } else {
                    "Select a connected server-backed version to save its package"
                })
                .clicked()
            {
                let name = remote_run_id
                    .as_deref()
                    .map(|run_id| format!("{run_id}-package.zip"))
                    .unwrap_or_else(|| "lattice-package.zip".to_owned());
                let request_id = self.dialogs.open(DialogKind::SavePackage, Some(name));
                self.pending_package_save = Some(PendingDialog::new(
                    request_id,
                    self.state.workspace_id.clone(),
                    self.dialog_epoch,
                    self.state.selection.generation_token,
                ));
            }
            match self.state.evidence.package.clone() {
                ResourceState::Ready(output) => {
                    ui.label(format!("Saved: {}", output.path.display()));
                    ui.small(if output.digest_verified {
                        "Exact downloaded bytes; authoritative digest verified."
                    } else {
                        "Exact downloaded bytes; the backend advertised no package digest."
                    });
                    if ui.button("Reveal package").clicked()
                        && let Err(error) = crate::platform::reveal(&output.path)
                    {
                        self.state.notice =
                            Some(format!("Could not reveal saved package: {error}"));
                    }
                }
                ResourceState::Idle => {
                    ui.small("Package bytes are downloaded only after explicit Save As.");
                }
                other => resource_status(ui, &other),
            }
        });
        let mut edits_changed = false;
        ui.collapsing("Editable Values", |ui| {
            match &mut self.state.evidence.edit_targets {
                ResourceState::Ready(targets) => {
                    for target in targets.iter_mut() {
                        ui.horizontal(|ui| {
                            ui.label(format!("{}.{}", target.entity, target.field));
                            match target.value_type {
                                crate::model::EditValueType::Boolean => {
                                    if let Some(mut value) = target.edited.as_bool()
                                        && ui.checkbox(&mut value, "").changed()
                                    {
                                        target.edited = serde_json::Value::Bool(value);
                                        edits_changed = true;
                                    }
                                }
                                crate::model::EditValueType::Number => {
                                    if let Some(mut value) = target.edited.as_f64()
                                        && ui.add(egui::DragValue::new(&mut value)).changed()
                                        && let Some(number) = serde_json::Number::from_f64(value)
                                    {
                                        target.edited = serde_json::Value::Number(number);
                                        edits_changed = true;
                                    }
                                }
                                crate::model::EditValueType::String => {
                                    if let Some(mut value) =
                                        target.edited.as_str().map(ToOwned::to_owned)
                                        && ui
                                            .add(egui::TextEdit::singleline(&mut value).char_limit(
                                                crate::validation::MAX_EDIT_STRING_CHARS,
                                            ))
                                            .changed()
                                    {
                                        target.edited = serde_json::Value::String(value);
                                        edits_changed = true;
                                    }
                                }
                                crate::model::EditValueType::Unsupported => {
                                    ui.label("Unsupported compound value");
                                }
                            }
                        });
                    }
                    let has_edits = targets
                        .iter()
                        .any(|target| target.edited != target.original);
                    if ui
                        .add_enabled(
                            has_edits && !self.state.fixture_mode,
                            egui::Button::new("Create refined version"),
                        )
                        .on_hover_text(
                            "Uses the exact selected run, generation, and recorded history branch",
                        )
                        .clicked()
                    {
                        self.dispatch(AppIntent::SubmitRefinement);
                    }
                }
                other => resource_status(ui, other),
            }
        });
        if edits_changed {
            self.mark_edited();
        }
        ui.separator();
        ui.label("Geometry, measured pass, package, physical validation, and human release are separate truth states.");
    }

    fn history_content(&mut self, ui: &mut egui::Ui) {
        let prior_inputs = self.state.history_inputs.clone();
        let history = self.state.evidence.history.clone();
        match history {
            ResourceState::Ready(history) => {
                ui.label(format!("Project: {}", history.project));
                ui.label(format!("Generation: {}", history.generation));
                ui.label(format!("Branch: {}", history.active_branch));
                ui.monospace(format!("Commit: {}", short_hash(&history.active_commit)))
                    .on_hover_text(&history.active_commit);
                ui.label(format!(
                    "Git object format: {} ({} hex)",
                    history.object_format, history.oid_length
                ));
                ui.monospace(format!(
                    "Authored state: {}",
                    short_hash(&history.authored_state_sha256)
                ))
                .on_hover_text(&history.authored_state_sha256);
                if history.requires_regeneration {
                    ui.colored_label(
                        design_system::tokens(ui.visuals().dark_mode).warning,
                        "Authored state changed; geometry and evidence require regeneration.",
                    );
                }
                ui.separator();
                ui.label("Branches");
                for branch in &history.branches {
                    ui.horizontal(|ui| {
                        ui.label(&branch.name);
                        ui.monospace(short_hash(&branch.tip))
                            .on_hover_text(&branch.tip);
                    });
                }
                ui.separator();
                ui.label("Recent authored commits");
                for commit in &history.log {
                    if ui
                        .selectable_label(
                            self.state.history_inputs.inspect_commit == commit.oid,
                            format!("{} - {}", short_oid(&commit.oid), commit.message),
                        )
                        .clicked()
                    {
                        self.state.history_inputs.inspect_commit = commit.oid.clone();
                        self.state.history_inputs.restore_commit = commit.oid.clone();
                        self.mark_edited();
                    }
                    ui.small(format!(
                        "{} | {} | authored {}",
                        commit.operation,
                        commit
                            .committed_at
                            .get(..10)
                            .unwrap_or(&commit.committed_at),
                        short_oid(&commit.authored_state_sha256)
                    ));
                }
                ui.separator();
                ui.collapsing("Create branch", |ui| {
                    ui.text_edit_singleline(&mut self.state.history_inputs.new_branch);
                    ui.text_edit_singleline(&mut self.state.history_inputs.from_commit)
                        .on_hover_text("Optional exact commit OID");
                    if ui
                        .add_enabled(
                            !self.state.fixture_mode && self.state.pending.history_branch.is_none(),
                            egui::Button::new("Create branch"),
                        )
                        .clicked()
                    {
                        self.dispatch(AppIntent::CreateHistoryBranch);
                    }
                });
                ui.collapsing("Inspect commit", |ui| {
                    ui.text_edit_singleline(&mut self.state.history_inputs.inspect_commit);
                    if ui
                        .add_enabled(
                            !self.state.fixture_mode && self.state.pending.history_commit.is_none(),
                            egui::Button::new("Inspect exact commit"),
                        )
                        .clicked()
                    {
                        self.dispatch(AppIntent::InspectHistoryCommit);
                    }
                    if let Some(commit) = &history.selected_commit {
                        pretty_json(ui, commit);
                    }
                });
                ui.collapsing("Semantic compare", |ui| {
                    ui.horizontal(|ui| {
                        ui.label("Base");
                        ui.text_edit_singleline(&mut self.state.history_inputs.compare_base);
                    });
                    ui.horizontal(|ui| {
                        ui.label("Head");
                        ui.text_edit_singleline(&mut self.state.history_inputs.compare_head);
                    });
                    if ui
                        .add_enabled(
                            !self.state.fixture_mode
                                && self.state.pending.history_compare.is_none(),
                            egui::Button::new("Compare authored and derived state"),
                        )
                        .clicked()
                    {
                        self.dispatch(AppIntent::CompareHistory);
                    }
                    if let Some(comparison) = &history.comparison {
                        pretty_json(ui, comparison);
                    }
                });
                ui.collapsing("Merge preview", |ui| {
                    ui.horizontal(|ui| {
                        ui.label("Ours");
                        ui.text_edit_singleline(&mut self.state.history_inputs.merge_ours);
                    });
                    ui.horizontal(|ui| {
                        ui.label("Theirs");
                        ui.text_edit_singleline(&mut self.state.history_inputs.merge_theirs);
                    });
                    if ui
                        .add_enabled(
                            !self.state.fixture_mode
                                && self.state.pending.history_merge.is_none(),
                            egui::Button::new("Preview only - do not publish"),
                        )
                        .clicked()
                    {
                        self.dispatch(AppIntent::PreviewHistoryMerge);
                    }
                    if let Some(preview) = &history.merge_preview {
                        ui.colored_label(
                            design_system::tokens(ui.visuals().dark_mode).warning,
                            "Preview only. Any authored change requires regeneration; this does not publish a merge.",
                        );
                        pretty_json(ui, preview);
                    }
                });
                ui.collapsing("Verified restore", |ui| {
                    ui.horizontal(|ui| {
                        ui.label("Commit");
                        ui.text_edit_singleline(&mut self.state.history_inputs.restore_commit);
                    });
                    ui.horizontal(|ui| {
                        ui.label("Fresh branch");
                        ui.text_edit_singleline(&mut self.state.history_inputs.restore_branch);
                    });
                    if ui
                        .add_enabled(
                            !self.state.fixture_mode,
                            egui::Button::new("Restore into fresh run"),
                        )
                        .on_hover_text(
                            "Never rewinds the source; regenerated geometry/evidence starts unavailable",
                        )
                        .clicked()
                    {
                        self.dispatch(AppIntent::RestoreHistory);
                    }
                });
            }
            other => resource_status(ui, &other),
        }
        if self.state.history_inputs != prior_inputs {
            self.mark_edited();
        }
        ui.add_space(8.0);
        ui.label("Compare and merge preview never publish a merge. Restore creates a fresh run and invalidates derived evidence.");
    }

    fn forge(&mut self, context: &egui::Context) {
        if !self.state.panes.forge_visible {
            return;
        }
        let panel = egui::TopBottomPanel::bottom("forge-chat")
            .resizable(true)
            .default_height(f32::from(self.state.panes.forge_height))
            .height_range(160.0..=520.0)
            .show(context, |ui| {
                ui.horizontal(|ui| {
                    ui.heading("Assistant");
                    ui.weak("Design brief, conversation, and explicit generation controls");
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui.small_button("Hide").clicked() {
                            self.state.panes.forge_visible = false;
                            self.mark_edited();
                        }
                    });
                });
                ui.separator();
                let available = ui.available_size();
                ui.columns(2, |columns| {
                    columns[0].set_min_width(available.x * 0.44);
                    columns[1].set_min_width(available.x * 0.54);
                    columns[0].colored_label(
                        design_system::tokens(self.dark_mode).accent_text,
                        egui::RichText::new("Design brief").strong(),
                    );
                    self.forge_controls(&mut columns[0]);
                    columns[1].colored_label(
                        design_system::tokens(self.dark_mode).accent_text,
                        egui::RichText::new("Conversation").strong(),
                    );
                    self.chat_controls(&mut columns[1]);
                });
            });
        let height = panel.response.rect.height().round().clamp(160.0, 520.0) as u16;
        if self.state.panes.forge_visible && self.state.panes.forge_height.abs_diff(height) > 1 {
            self.state.panes.forge_height = height;
            self.mark_edited();
        }
    }

    fn forge_controls(&mut self, ui: &mut egui::Ui) {
        let prior_starting_point = self.state.forge.starting_point.clone();
        ui.horizontal(|ui| {
            ui.label("Starting point");
            egui::ComboBox::from_id_salt("starting-point")
                .selected_text(match self.state.forge.starting_point {
                    StartingPoint::General => "General brief",
                    StartingPoint::ElectronicsEnclosure => "Electronics enclosure",
                    StartingPoint::AdapterPlate => "Adapter plate",
                })
                .show_ui(ui, |ui| {
                    ui.selectable_value(
                        &mut self.state.forge.starting_point,
                        StartingPoint::General,
                        "General brief",
                    );
                    ui.selectable_value(
                        &mut self.state.forge.starting_point,
                        StartingPoint::ElectronicsEnclosure,
                        "Electronics enclosure",
                    );
                    ui.selectable_value(
                        &mut self.state.forge.starting_point,
                        StartingPoint::AdapterPlate,
                        "Adapter plate",
                    );
                });
        });
        if self.state.forge.starting_point != prior_starting_point {
            self.mark_edited();
        }
        let draft = ui.add(
            egui::TextEdit::multiline(&mut self.state.forge.draft)
                .hint_text("Describe a design...")
                .desired_rows(4)
                .char_limit(crate::validation::MAX_PROMPT_CHARS),
        );
        if draft.changed() {
            self.mark_edited();
        }
        if ui
            .add_enabled(
                !self.state.fixture_mode
                    && self.state.pending.attachment.is_none()
                    && mutating_dialog_launches_enabled(&self.state),
                egui::Button::new("Attach..."),
            )
            .clicked()
        {
            let request_id = self.dialogs.open(DialogKind::AddAttachment, None);
            self.pending_attachment = Some(PendingDialog::new(
                request_id,
                self.state.workspace_id.clone(),
                self.dialog_epoch,
                (),
            ));
        }
        let mut remove_attachment = None;
        for (index, attachment) in self.state.forge.attachments.iter().enumerate() {
            ui.horizontal_wrapped(|ui| {
                ui.label(format!(
                    "{} ({} KiB)",
                    attachment.display_name,
                    attachment.size_bytes / 1024
                ));
                if ui.small_button("Remove").clicked() {
                    remove_attachment = Some(index);
                }
            });
        }
        if let Some(index) = remove_attachment {
            if index < self.state.forge.attachments.len() {
                self.state.forge.attachments.remove(index);
                self.mark_edited();
            }
        }
        ui.horizontal(|ui| {
            let can_create = !self.state.fixture_mode
                && matches!(self.state.connection, ConnectionState::Ready { .. })
                && self.state.active_remote_run().is_none()
                && !self.state.forge.draft.trim().is_empty();
            if ui
                .add_enabled(can_create, egui::Button::new("Create"))
                .clicked()
            {
                self.dispatch(AppIntent::Create);
            }
            let can_retry = !self.state.fixture_mode
                && matches!(self.state.connection, ConnectionState::Ready { .. })
                && self.state.active_remote_run().is_none()
                && self.state.forge.retry_snapshot.is_some();
            if ui
                .add_enabled(can_retry, egui::Button::new("Retry identical"))
                .on_hover_text(
                    "Session-only replay of the exact accepted brief and attachment bytes",
                )
                .clicked()
            {
                self.dispatch(AppIntent::RetryIdentical);
            }
            let can_stop = self
                .state
                .selected_run()
                .is_some_and(|run| !run.local_only && run.truth.is_remotely_active());
            if ui
                .add_enabled(can_stop, egui::Button::new("Stop Watching"))
                .on_hover_text("Stops local polling only; the server may continue")
                .clicked()
            {
                self.dispatch(AppIntent::StopWatching);
            }
        });
    }

    fn chat_controls(&mut self, ui: &mut egui::Ui) {
        self.turn_status(ui);
        egui::ScrollArea::vertical()
            .id_salt("chat-transcript")
            .stick_to_bottom(true)
            .max_height(130.0)
            .show(ui, |ui| {
                if self.state.chat.messages.is_empty() {
                    ui.vertical_centered(|ui| {
                        ui.strong("Start with a design brief");
                        ui.weak("Describe the part, its constraints, and how you will verify it.");
                    });
                }
                for message in self.state.chat.messages.iter().rev().take(200).rev() {
                    ui.group(|ui| {
                        ui.vertical(|ui| {
                            ui.strong(match message.role {
                                crate::model::ChatRole::User => "You",
                                crate::model::ChatRole::Assistant => "Lattice Assistant",
                                crate::model::ChatRole::System => "Status",
                            });
                            ui.label(if message.text.trim().is_empty() {
                                "No response text was provided. Try again or revise the request."
                            } else {
                                &message.text
                            });
                            ui.weak(message_status_label(&message.status));
                        });
                        for citation in &message.citations {
                            let response = ui.add_enabled(
                                citation.verified_public_https,
                                egui::Button::new(format!("Source: {}", citation.title)),
                            );
                            if response
                                .on_hover_text(if citation.verified_public_https {
                                    &citation.url
                                } else {
                                    "Citation URL is unavailable because it is not public HTTPS"
                                })
                                .clicked()
                                && let Err(error) =
                                    crate::platform::open_public_https(&citation.url)
                            {
                                self.state.notice = Some(error.to_string());
                            }
                        }
                    });
                }
            });
        if !self.state.chat.artifacts.is_empty() {
            let mut reveal_path = None;
            ui.horizontal_wrapped(|ui| {
                ui.small("Verified assistant artifacts:");
                for artifact in self.state.chat.artifacts.iter().rev().take(4).rev() {
                    let digest = artifact.sha256.get(..12).unwrap_or(&artifact.sha256);
                    if ui
                        .small_button(format!(
                            "{} · {} · {} B · sha256 {}…",
                            artifact.display_name,
                            artifact.kind.to_ascii_uppercase(),
                            artifact.size_bytes,
                            digest
                        ))
                        .on_hover_text("Reveal the verified content-addressed local copy")
                        .clicked()
                    {
                        reveal_path = Some(artifact.path.clone());
                    }
                }
            });
            if let Some(path) = reveal_path
                && let Err(error) = crate::platform::reveal(&path)
            {
                self.state.notice = Some(format!(
                    "Could not reveal verified assistant artifact: {error}"
                ));
            }
        }
        let search_available = matches!(
            &self.state.chat.capability,
            ResourceState::Ready(capability) if capability.search_available
        );
        let search = ui
            .add_enabled(
                search_available && self.state.chat.active_turn.is_none(),
                egui::Checkbox::new(
                    &mut self.state.chat.search_allowed_for_next_turn,
                    "Allow web search for this turn",
                ),
            )
            .on_hover_text("Off by default and reset when a turn starts");
        if search.changed() {
            self.mark_edited();
        }
        ui.horizontal(|ui| {
            let draft = ui.add(
                egui::TextEdit::singleline(&mut self.state.chat.draft)
                    .hint_text("Ask about or refine the selected design...")
                    .desired_width(f32::INFINITY)
                    .char_limit(crate::validation::MAX_PROMPT_CHARS),
            );
            if draft.changed() {
                self.mark_edited();
            }
            let can_send = !self.state.fixture_mode
                && matches!(self.state.connection, ConnectionState::Ready { .. })
                && matches!(
                    &self.state.chat.capability,
                    ResourceState::Ready(capability) if capability.provider_available
                )
                && self.state.chat.active_turn.is_none()
                && self.state.pending.assistant_start.is_none()
                && !self.state.chat.draft.trim().is_empty();
            if ui
                .add_enabled(can_send, egui::Button::new("Send"))
                .on_hover_text("Starts one explicit assistant turn; no fabricated progress")
                .clicked()
            {
                self.dispatch(AppIntent::SendAssistant);
            }
            let can_retry = !self.state.fixture_mode
                && matches!(
                    &self.state.chat.capability,
                    ResourceState::Ready(capability) if capability.provider_available
                )
                && self.state.chat.active_turn.is_none()
                && self.state.pending.assistant_start.is_none()
                && self.state.chat.messages.iter().any(|message| {
                    message.role == crate::model::ChatRole::Assistant
                        && matches!(
                            message.status,
                            crate::model::MessageStatus::Failed(_)
                                | crate::model::MessageStatus::Canceled
                                | crate::model::MessageStatus::Interrupted
                        )
                });
            if ui
                .add_enabled(can_retry, egui::Button::new("Retry failed"))
                .on_hover_text(
                    "Explicitly resends the last failed/canceled text with current context",
                )
                .clicked()
            {
                self.dispatch(AppIntent::RetryAssistant);
            }
            if ui
                .add_enabled(
                    self.state.chat.active_turn.is_some(),
                    egui::Button::new("Stop"),
                )
                .on_hover_text("Calls the real assistant cancellation endpoint")
                .clicked()
            {
                self.dispatch(AppIntent::CancelAssistant);
            }
        });
        match &self.state.chat.capability {
            ResourceState::Ready(capability) => {
                let provider = if capability.provider_available {
                    "Assistant ready"
                } else {
                    "Assistant provider unavailable"
                };
                let search = if capability.search_available {
                    "search available"
                } else {
                    "search unavailable"
                };
                ui.weak(format!("{provider} · {search}"));
            }
            ResourceState::Unavailable(reason) | ResourceState::Failed(reason) => {
                ui.small(format!("Assistant unavailable: {reason}"));
            }
            ResourceState::Idle | ResourceState::Loading(_) => {
                ui.small("Assistant capabilities not loaded");
            }
        }
    }

    fn turn_status(&self, ui: &mut egui::Ui) {
        let active =
            self.state.chat.active_turn.is_some() || self.state.pending.assistant_start.is_some();
        let telemetry = self
            .state
            .fixture_mode
            .then_some(TurnTelemetry::fixture_finished());
        if !active && telemetry.is_none() {
            return;
        }
        let palette = design_system::tokens(self.dark_mode);
        egui::Frame::new()
            .fill(palette.surface_raised)
            .stroke(egui::Stroke::new(1.0, palette.border))
            .corner_radius(egui::CornerRadius::same(design_system::RADIUS_M))
            .inner_margin(egui::Margin::same(design_system::SPACING_M as i8))
            .show(ui, |ui| {
                ui.horizontal(|ui| {
                    ui.colored_label(
                        palette.accent_text,
                        egui::RichText::new(if active { "Building" } else { "Done" }).strong(),
                    );
                    ui.separator();
                    ui.weak("Cost");
                    ui.monospace(
                        telemetry
                            .and_then(TurnTelemetry::cost_usd)
                            .map_or_else(|| "$—".to_owned(), |cost| format!("${cost:.2}")),
                    );
                });
                if let Some(progress) = telemetry.and_then(TurnTelemetry::progress) {
                    ui.add(
                        egui::ProgressBar::new(progress)
                            .fill(design_system::ACCENT)
                            .show_percentage(),
                    );
                } else {
                    ui.add(
                        egui::ProgressBar::new(0.0)
                            .fill(design_system::ACCENT)
                            .animate(active)
                            .text("Progress not yet measurable"),
                    );
                }
                ui.vertical(|ui| {
                    ui.weak(if active {
                        self.state
                            .activity
                            .last()
                            .map_or("Waiting for the next server update", |item| {
                                item.summary.as_str()
                            })
                    } else {
                        "Model and checks are ready"
                    });
                    let timing = if active {
                        "estimating…".to_owned()
                    } else {
                        telemetry
                            .and_then(|value| value.elapsed_seconds)
                            .map_or_else(
                                || "elapsed —".to_owned(),
                                |seconds| format!("{}m {}s elapsed", seconds / 60, seconds % 60),
                            )
                    };
                    ui.monospace(timing);
                });
            });
        ui.add_space(design_system::SPACING_S);
    }

    fn stage(&mut self, context: &egui::Context) {
        let mut viewport_snapshot = None;
        let mut dropped_stls = None;
        let viewport_usable = self.viewport.as_ref().is_some_and(ViewportHost::is_usable);
        let palette = design_system::tokens(self.dark_mode);
        egui::CentralPanel::default().show(context, |ui| {
            ui.horizontal(|ui| {
                if !self.state.panes.design_map_visible && ui.button("Show Design Map").clicked() {
                    self.state.panes.design_map_visible = true;
                    self.mark_edited();
                }
                ui.heading("CAD Stage");
                if !self.state.panes.evidence_visible && ui.button("Show Evidence").clicked() {
                    self.state.panes.evidence_visible = true;
                    self.mark_edited();
                }
                if !self.state.panes.forge_visible && ui.button("Show Forge + Chat").clicked() {
                    self.state.panes.forge_visible = true;
                    self.mark_edited();
                }
            });
            ui.horizontal(|ui| {
                let controls_enabled = stage_controls_enabled(&self.state, viewport_usable);
                if ui
                    .add_enabled(controls_enabled, egui::Button::new("Fit"))
                    .on_hover_text(if controls_enabled {
                        "Fit the complete model in the Stage"
                    } else {
                        "Fit is available after a model loads"
                    })
                    .clicked()
                    && let Some(viewport) = self.viewport.as_ref()
                {
                    viewport.fit_all();
                }
                for (label, view) in [
                    ("Isometric", lattice_viewport::StandardView::Isometric),
                    ("Front", lattice_viewport::StandardView::Front),
                    ("Top", lattice_viewport::StandardView::Top),
                    ("Right", lattice_viewport::StandardView::Right),
                ] {
                    if ui
                        .add_enabled(controls_enabled, egui::Button::new(label))
                        .on_hover_text(if controls_enabled {
                            "Switch to this standard camera orientation"
                        } else {
                            "Camera orientations are available after a model loads"
                        })
                        .clicked()
                        && let Some(viewport) = self.viewport.as_ref()
                    {
                        viewport.set_standard_view(view);
                    }
                }
                let mut wireframe = self
                    .viewport
                    .as_ref()
                    .map(ViewportHost::wireframe)
                    .unwrap_or(self.state.stage.wireframe);
                if ui
                    .add_enabled(controls_enabled, egui::Checkbox::new(&mut wireframe, "Wireframe"))
                    .on_hover_text(if controls_enabled {
                        "Toggle surface and wireframe rendering"
                    } else {
                        "Wireframe is available after a model loads"
                    })
                    .changed()
                    && let Some(viewport) = self.viewport.as_ref()
                {
                    viewport.set_wireframe(wireframe);
                }
            });
            if let Some(viewport) = self.viewport.as_ref() {
                ui.small(viewport.diagnostics_summary());
            } else if !self.state.fixture_mode {
                ui.colored_label(
                    palette.failure,
                    self.viewport_unavailable
                        .as_deref()
                        .unwrap_or("CAD viewport is unavailable"),
                );
            }
            ui.separator();
            let available = ui.available_rect_before_wrap();
            let response = ui.allocate_rect(available, egui::Sense::click_and_drag());
            let painter = ui.painter_at(response.rect);
            if self.state.fixture_mode {
                paint_fixture_stage(&painter, response.rect, &self.state, self.dark_mode);
                let summary = stage_accessibility_summary(
                    self.state.stage.mesh_count,
                    self.state.stage.triangle_count,
                    "Deterministic fixture-only Stage",
                );
                response.widget_info(|| {
                    egui::WidgetInfo::labeled(egui::WidgetType::Image, false, &summary)
                });
                response.on_hover_text(
                    "Deterministic fixture-only CAD Stage; production uses the native wgpu callback",
                );
            } else if let Some(viewport) = self.viewport.as_ref()
                && viewport.is_usable()
            {
                let pointer_delta = context.input(|input| input.pointer.delta());
                let alt = context.input(|input| input.modifiers.alt);
                if response.dragged_by(egui::PointerButton::Primary) {
                    if alt {
                        viewport.pan_by(pointer_delta);
                    } else {
                        viewport.orbit_by(pointer_delta);
                    }
                } else if response.dragged_by(egui::PointerButton::Secondary)
                    || response.dragged_by(egui::PointerButton::Middle)
                {
                    viewport.pan_by(pointer_delta);
                }
                if response.hovered() {
                    let (zoom_delta, scroll_y) = context.input(|input| {
                        (input.zoom_delta(), input.smooth_scroll_delta.y)
                    });
                    if zoom_delta.is_finite() && zoom_delta > 0.0 && zoom_delta != 1.0 {
                        viewport.zoom_by((-zoom_delta.ln()).clamp(-2.0, 2.0));
                    }
                    if scroll_y.is_finite() && scroll_y != 0.0 {
                        viewport.zoom_by((-scroll_y * 0.002).clamp(-2.0, 2.0));
                    }
                }
                if response.clicked_by(egui::PointerButton::Primary)
                    && let Some(pointer) = response.interact_pointer_pos()
                {
                    viewport.select_at([
                        pointer.x - response.rect.left(),
                        pointer.y - response.rect.top(),
                    ]);
                }

                if let Some(callback) = viewport.paint_callback(response.rect) {
                    painter.add(callback);
                } else {
                    painter.rect_filled(
                        response.rect,
                        f32::from(design_system::RADIUS_S),
                        palette.viewport,
                    );
                    painter.text(
                        response.rect.center(),
                        egui::Align2::CENTER_CENTER,
                        viewport
                            .fatal_error()
                            .unwrap_or("CAD viewport rendering is stopped"),
                        egui::FontId::proportional(15.0),
                        palette.failure,
                    );
                }
                if let Some((snapshot, redraw)) = viewport.finish_frame() {
                    if redraw {
                        context.request_repaint();
                    }
                    let summary = stage_accessibility_summary(
                        snapshot.mesh_count,
                        snapshot.triangle_count,
                        &snapshot.projection,
                    );
                    response.widget_info(|| {
                        egui::WidgetInfo::labeled(egui::WidgetType::Image, true, &summary)
                    });
                    response.on_hover_text(snapshot.projection.clone());
                    viewport_snapshot = Some(snapshot);
                }
            } else if let Some(viewport) = self.viewport.as_ref() {
                let message = viewport
                    .fatal_error()
                    .unwrap_or("CAD viewport rendering is stopped");
                painter.rect_filled(
                    response.rect,
                    f32::from(design_system::RADIUS_S),
                    palette.viewport,
                );
                painter.text(
                    response.rect.center(),
                    egui::Align2::CENTER_CENTER,
                    message,
                    egui::FontId::proportional(15.0),
                    palette.failure,
                );
                let summary = stage_accessibility_summary(
                    self.state.stage.mesh_count,
                    self.state.stage.triangle_count,
                    message,
                );
                response.widget_info(|| {
                    egui::WidgetInfo::labeled(egui::WidgetType::Image, false, &summary)
                });
                response.on_hover_text(message);
            } else {
                painter.rect_filled(
                    response.rect,
                    f32::from(design_system::RADIUS_S),
                    palette.viewport,
                );
                painter.text(
                    response.rect.center(),
                    egui::Align2::CENTER_CENTER,
                    self.viewport_unavailable
                        .as_deref()
                        .unwrap_or("CAD viewport is unavailable"),
                    egui::FontId::proportional(15.0),
                    palette.failure,
                );
                let summary = stage_accessibility_summary(
                    self.state.stage.mesh_count,
                    self.state.stage.triangle_count,
                    "CAD viewport initialization failed",
                );
                response.widget_info(|| {
                    egui::WidgetInfo::labeled(egui::WidgetType::Image, false, &summary)
                });
                response.on_hover_text("CAD viewport initialization failed");
            }

            let dropped = if !stage_drop_enabled(&self.state, viewport_usable) {
                Vec::new()
            } else {
                context.input(|input| input.raw.dropped_files.clone())
            };
            let stl_paths = dropped.into_iter().filter_map(|file| {
                let path = file.path?;
                path.extension()
                    .and_then(|value| value.to_str())
                    .is_some_and(|value| value.eq_ignore_ascii_case("stl"))
                    .then_some(path)
            }).collect::<Vec<_>>();
            if !stl_paths.is_empty() {
                dropped_stls = Some(stl_paths);
            }
        });
        if let Some(snapshot) = viewport_snapshot {
            self.dispatch(AppIntent::StageViewportChanged(snapshot));
        }
        if let Some(paths) = dropped_stls {
            self.dispatch(AppIntent::ImportLocalStls(paths));
        }
    }

    fn notice(&mut self, context: &egui::Context) {
        let Some(message) = self.state.notice.clone() else {
            return;
        };
        egui::Window::new("Lattice notice")
            .collapsible(false)
            .resizable(true)
            .anchor(egui::Align2::CENTER_TOP, [0.0, 60.0])
            .show(context, |ui| {
                ui.label(message);
                if ui.button("Dismiss").clicked() {
                    self.dispatch(AppIntent::DismissNotice);
                }
            });
    }
}

impl eframe::App for LatticeApp {
    fn update(&mut self, context: &egui::Context, _frame: &mut eframe::Frame) {
        self.drain_viewport();
        self.drain_runtime();
        self.drain_dialogs();
        if !self.launch_dispatched {
            self.launch_dispatched = true;
            self.dispatch(AppIntent::Launch);
        }
        self.maybe_autosave();
        self.top_bar(context);
        self.fixture_banner(context);
        self.design_map(context);
        self.evidence(context);
        self.forge(context);
        self.stage(context);
        self.settings(context);
        self.notice(context);
    }
}

fn set_replacement_token(
    command: &mut crate::model::RuntimeCommand,
    token: lattice_viewport::ReplacementToken,
) {
    let replacement_token = match command {
        crate::model::RuntimeCommand::ImportLocalStl {
            replacement_token, ..
        }
        | crate::model::RuntimeCommand::ImportLocalStls {
            replacement_token, ..
        }
        | crate::model::RuntimeCommand::RestoreStageStl {
            replacement_token, ..
        }
        | crate::model::RuntimeCommand::RestoreStageStls {
            replacement_token, ..
        }
        | crate::model::RuntimeCommand::PrepareAssistantArtifact {
            replacement_token, ..
        }
        | crate::model::RuntimeCommand::DownloadArtifact {
            replacement_token, ..
        } => replacement_token,
        _ => {
            debug_assert!(
                false,
                "stage preparation effect carried a non-stage command"
            );
            return;
        }
    };
    *replacement_token = Some(token);
}

fn paint_fixture_stage(
    painter: &egui::Painter,
    rect: egui::Rect,
    state: &AppState,
    dark_mode: bool,
) {
    let palette = design_system::tokens(dark_mode);
    painter.rect_filled(rect, f32::from(design_system::RADIUS_S), palette.viewport);
    let grid_color = palette.viewport_grid;
    let step = 32.0;
    let mut x = rect.left();
    while x < rect.right() {
        painter.line_segment(
            [egui::pos2(x, rect.top()), egui::pos2(x, rect.bottom())],
            egui::Stroke::new(1.0, grid_color),
        );
        x += step;
    }
    let mut y = rect.top();
    while y < rect.bottom() {
        painter.line_segment(
            [egui::pos2(rect.left(), y), egui::pos2(rect.right(), y)],
            egui::Stroke::new(1.0, grid_color),
        );
        y += step;
    }
    let summary = if let Some(name) = &state.stage.model_name {
        format!(
            "{}\n{} mesh(es), {} triangles\nDeterministic fixture-only Stage",
            name, state.stage.mesh_count, state.stage.triangle_count
        )
    } else {
        "No fixture model loaded".to_owned()
    };
    painter.text(
        rect.center(),
        egui::Align2::CENTER_CENTER,
        summary,
        egui::FontId::proportional(16.0),
        palette.ink,
    );
}

fn stage_controls_enabled(state: &AppState, viewport_usable: bool) -> bool {
    state.stage.mesh_count > 0 && !state.fixture_mode && viewport_usable
}

fn stage_drop_enabled(state: &AppState, viewport_usable: bool) -> bool {
    !state.fixture_mode && viewport_usable
}

fn stage_accessibility_summary(mesh_count: usize, triangle_count: u64, projection: &str) -> String {
    const MAX_PROJECTION_CHARS: usize = 512;
    let projection = projection
        .chars()
        .filter(|character| !character.is_control())
        .take(MAX_PROJECTION_CHARS)
        .collect::<String>();
    format!("CAD Stage: {mesh_count} meshes, {triangle_count} triangles. {projection}")
}

fn connection_badge(ui: &mut egui::Ui, connection: &ConnectionState) {
    let palette = design_system::tokens(ui.visuals().dark_mode);
    let (label, color) = match connection {
        ConnectionState::Idle => ("Local", palette.muted),
        ConnectionState::Connecting => ("Connecting", palette.warning),
        ConnectionState::Ready {
            ownership: BackendOwnershipState::External,
        } => ("Ready · external server", palette.success),
        ConnectionState::Ready {
            ownership: BackendOwnershipState::AppOwned,
        } => ("Ready · local server", palette.success),
        ConnectionState::Offline { .. } => ("Offline · local work available", palette.failure),
    };
    ui.colored_label(color, label);
}

fn truth_badge(ui: &mut egui::Ui, truth: &RunTruth) {
    let palette = design_system::tokens(ui.visuals().dark_mode);
    let color = match truth {
        RunTruth::Passed => palette.success,
        RunTruth::Running | RunTruth::Recovering | RunTruth::Accepted | RunTruth::Queued => {
            design_system::ACCENT
        }
        RunTruth::FinishedWithoutPass
        | RunTruth::NeedsAttention
        | RunTruth::Partial
        | RunTruth::NoModel
        | RunTruth::WatchingStopped => palette.warning,
        RunTruth::Refused | RunTruth::Failed | RunTruth::Timeout | RunTruth::Unsupported => {
            palette.failure
        }
        RunTruth::Unknown(_) => palette.muted,
    };
    ui.colored_label(color, truth.label());
}

fn resource_json(ui: &mut egui::Ui, title: &str, resource: &ResourceState<serde_json::Value>) {
    ui.collapsing(title, |ui| match resource {
        ResourceState::Ready(value) => {
            ui.monospace(
                serde_json::to_string_pretty(value)
                    .unwrap_or_else(|_| "Evidence is unavailable".to_owned()),
            );
        }
        other => resource_status(ui, other),
    });
}

fn resource_text(ui: &mut egui::Ui, title: &str, resource: &ResourceState<String>) {
    ui.collapsing(title, |ui| match resource {
        ResourceState::Ready(value) => {
            ui.label(value);
        }
        other => resource_status(ui, other),
    });
}

fn resource_status<T>(ui: &mut egui::Ui, resource: &ResourceState<T>) {
    match resource {
        ResourceState::Idle => {
            ui.label("Not loaded");
        }
        ResourceState::Loading(_) => {
            ui.spinner();
        }
        ResourceState::Ready(_) => {
            ui.label("Available");
        }
        ResourceState::Unavailable(reason) => {
            ui.label(format!("Unavailable: {reason}"));
        }
        ResourceState::Failed(reason) => {
            ui.colored_label(
                design_system::tokens(ui.visuals().dark_mode).failure,
                format!("Failed: {reason}"),
            );
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
struct DesignMapObject {
    id: String,
    name: String,
    subtitle: String,
}

fn design_map_objects(
    resource: &ResourceState<serde_json::Value>,
    query: &str,
) -> Vec<DesignMapObject> {
    let ResourceState::Ready(value) = resource else {
        return Vec::new();
    };
    value
        .get("parts")
        .and_then(serde_json::Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|part| {
            if let Some(name) = part.as_str() {
                let matches = query.is_empty() || name.to_ascii_lowercase().contains(query);
                return matches.then(|| DesignMapObject {
                    id: name.to_owned(),
                    name: name.to_owned(),
                    subtitle: "part".to_owned(),
                });
            }
            let object = part.as_object()?;
            let name = object.get("name")?.as_str()?.to_owned();
            let id = object
                .get("id")
                .and_then(serde_json::Value::as_str)
                .unwrap_or(&name)
                .to_owned();
            if !query.is_empty()
                && !name.to_ascii_lowercase().contains(query)
                && !id.to_ascii_lowercase().contains(query)
            {
                return None;
            }
            let disposition = object
                .get("disposition")
                .and_then(serde_json::Value::as_str)
                .unwrap_or("part");
            let quantity = object
                .get("qty")
                .and_then(serde_json::Value::as_u64)
                .unwrap_or(1);
            let cad_count = object
                .get("cad")
                .and_then(serde_json::Value::as_array)
                .map_or(0, Vec::len);
            Some(DesignMapObject {
                id,
                name,
                subtitle: format!("{disposition} | qty {quantity} | {cad_count} CAD object(s)"),
            })
        })
        .take(500)
        .collect()
}

fn design_map_resource_row<T>(ui: &mut egui::Ui, label: &str, resource: &ResourceState<T>) {
    ui.horizontal(|ui| {
        ui.label(label);
        match resource {
            ResourceState::Idle => {
                ui.small("not loaded");
            }
            ResourceState::Loading(_) => {
                ui.spinner();
            }
            ResourceState::Ready(_) => {
                ui.small("available");
            }
            ResourceState::Unavailable(_) => {
                ui.small("unavailable");
            }
            ResourceState::Failed(_) => {
                ui.colored_label(
                    design_system::tokens(ui.visuals().dark_mode).failure,
                    "failed",
                );
            }
        }
    });
}

fn short_hash(value: &str) -> &str {
    value.get(..12).unwrap_or(value)
}

fn message_status_label(status: &crate::model::MessageStatus) -> &'static str {
    match status {
        crate::model::MessageStatus::Sent => "Sent",
        crate::model::MessageStatus::Streaming => "Responding",
        crate::model::MessageStatus::Complete => "Complete",
        crate::model::MessageStatus::Canceled => "Canceled",
        crate::model::MessageStatus::Interrupted => "Interrupted",
        crate::model::MessageStatus::Failed(_) => "Failed",
    }
}

fn short_oid(value: &str) -> &str {
    value.get(..value.len().min(12)).unwrap_or(value)
}

fn pretty_json(ui: &mut egui::Ui, value: &serde_json::Value) {
    ui.monospace(
        serde_json::to_string_pretty(value)
            .unwrap_or_else(|_| "Structured value is unavailable".to_owned()),
    );
}

fn project_transition_intent(intent: &AppIntent) -> Option<ProjectTransitionIntent> {
    match intent {
        AppIntent::NewProject => Some(ProjectTransitionIntent::New),
        AppIntent::OpenProject(_) => Some(ProjectTransitionIntent::Open),
        _ => None,
    }
}

fn project_transition_was_admitted(
    intent: Option<ProjectTransitionIntent>,
    transition_before: Option<&crate::model::ProjectTransition>,
    transition_after: Option<&crate::model::ProjectTransition>,
    effects: &[Effect],
) -> bool {
    let (Some(intent), Some(transition_after)) = (intent, transition_after) else {
        return false;
    };
    if transition_before == Some(transition_after) {
        return false;
    }

    match intent {
        ProjectTransitionIntent::New => {
            transition_after.project_io.is_none()
                && effects.iter().any(|effect| {
                    matches!(
                        effect,
                        Effect::StageClear(commit)
                            if commit.project_transition == transition_after.transition_id
                                && matches!(
                                    &commit.action,
                                    crate::viewport::StageClearAction::NewProject { .. }
                                )
                    )
                })
        }
        ProjectTransitionIntent::Open => {
            let Some(project_io) = transition_after.project_io.as_ref() else {
                return false;
            };
            effects.iter().any(|effect| {
                matches!(
                    effect,
                    Effect::Runtime(crate::model::RuntimeCommand::LoadProject {
                        request_id,
                        ..
                    }) if request_id == project_io
                )
            })
        }
    }
}

fn exact_pending_project_clear(state: &AppState, intent: &AppIntent) -> bool {
    let commit = match intent {
        AppIntent::StageCleared(commit) | AppIntent::StageClearRejected { commit, .. } => commit,
        _ => return false,
    };
    commit.workspace_id == state.workspace_id
        && state
            .pending
            .project_transition
            .as_ref()
            .is_some_and(|transition| {
                transition.clear_queued && transition.transition_id == commit.project_transition
            })
}

fn take_pending_dialog<T>(
    pending: &mut Option<PendingDialog<T>>,
    request_id: DialogRequestId,
    current_workspace_id: &crate::ids::WorkspaceId,
    current_epoch: u64,
) -> Option<T> {
    let correlation = pending.as_ref()?;
    if correlation.request_id != request_id {
        return None;
    }

    let correlation = pending.take()?;
    (correlation.workspace_id == *current_workspace_id && correlation.epoch == current_epoch)
        .then_some(correlation.payload)
}

fn mutating_dialog_launches_enabled(state: &AppState) -> bool {
    state.pending.project_transition.is_none() && state.pending.stage_restore.is_none()
}

fn with_project_extension(mut path: PathBuf) -> PathBuf {
    if !path
        .extension()
        .and_then(|value| value.to_str())
        .is_some_and(|value| value.eq_ignore_ascii_case(PROJECT_EXTENSION))
    {
        path.set_extension(PROJECT_EXTENSION);
    }
    path
}

fn with_zip_extension(mut path: PathBuf) -> PathBuf {
    if !path
        .extension()
        .and_then(|value| value.to_str())
        .is_some_and(|value| value.eq_ignore_ascii_case("zip"))
    {
        path.set_extension("zip");
    }
    path
}

#[cfg(test)]
mod tests {
    use super::*;
    use egui_kittest::kittest::{NodeT as _, Queryable as _};
    use egui_kittest::{Harness, SnapshotOptions};

    fn seed_all_pending_dialogs(app: &mut LatticeApp) {
        let workspace_id = app.state.workspace_id.clone();
        let selection_generation = app.state.selection.generation_token;
        let epoch = app.dialog_epoch;
        app.pending_open_project = Some(PendingDialog::new(
            DialogRequestId::for_test(101),
            workspace_id.clone(),
            epoch,
            (),
        ));
        app.pending_project_save = Some(PendingDialog::new(
            DialogRequestId::for_test(102),
            workspace_id.clone(),
            epoch,
            (),
        ));
        app.pending_import_stl = Some(PendingDialog::new(
            DialogRequestId::for_test(103),
            workspace_id.clone(),
            epoch,
            (),
        ));
        app.pending_attachment = Some(PendingDialog::new(
            DialogRequestId::for_test(104),
            workspace_id.clone(),
            epoch,
            (),
        ));
        app.pending_artifact_save = Some(PendingDialog::new(
            DialogRequestId::for_test(105),
            workspace_id.clone(),
            epoch,
            (
                ArtifactRecord {
                    name: "dialog-test.stl".to_owned(),
                    size_bytes: None,
                    sha256: None,
                    immutable_url: None,
                    saved_path: None,
                },
                selection_generation,
            ),
        ));
        app.pending_package_save = Some(PendingDialog::new(
            DialogRequestId::for_test(106),
            workspace_id,
            epoch,
            selection_generation,
        ));
    }

    fn assert_no_pending_dialogs(app: &LatticeApp) {
        assert!(app.pending_open_project.is_none());
        assert!(app.pending_project_save.is_none());
        assert!(app.pending_import_stl.is_none());
        assert!(app.pending_attachment.is_none());
        assert!(app.pending_artifact_save.is_none());
        assert!(app.pending_package_save.is_none());
    }

    #[test]
    fn save_path_gets_windows_project_extension() {
        assert_eq!(
            with_project_extension(PathBuf::from("gearbox")),
            PathBuf::from("gearbox.latticewin")
        );
        assert_eq!(
            with_project_extension(PathBuf::from("gearbox.latticewin")),
            PathBuf::from("gearbox.latticewin")
        );
    }

    #[test]
    fn stale_mutating_dialog_results_are_ignored_after_new_or_open_workspace_change() {
        let origin = crate::ids::WorkspaceId::parse("ws-dialog-origin").expect("origin workspace");
        let kinds = [
            DialogKind::OpenProject,
            DialogKind::ImportStl,
            DialogKind::AddAttachment,
            DialogKind::SaveArtifact,
            DialogKind::SavePackage,
            DialogKind::SaveProject,
        ];

        for (workspace_index, current) in ["ws-new-project", "ws-open-project"]
            .into_iter()
            .enumerate()
        {
            let current = crate::ids::WorkspaceId::parse(current).expect("current workspace");
            for (kind_index, kind) in kinds.into_iter().enumerate() {
                let request_id = DialogRequestId::for_test(
                    (workspace_index * kinds.len() + kind_index + 1) as u64,
                );
                let mut pending = Some(PendingDialog::new(request_id, origin.clone(), 7, kind));

                assert_eq!(
                    take_pending_dialog(&mut pending, request_id, &current, 7),
                    None,
                    "{kind:?} result from the old workspace must be stale"
                );
                assert!(pending.is_none());
            }
        }
    }

    #[test]
    fn superseded_project_save_result_does_not_consume_newer_dialog() {
        let workspace =
            crate::ids::WorkspaceId::parse("ws-save-current").expect("current workspace");
        let old_request_id = DialogRequestId::for_test(1);
        let current_request_id = DialogRequestId::for_test(2);
        let mut pending = Some(PendingDialog::new(
            current_request_id,
            workspace.clone(),
            11,
            PathBuf::from("current-save.latticewin"),
        ));

        assert_eq!(
            take_pending_dialog(&mut pending, old_request_id, &workspace, 11),
            None
        );
        assert_eq!(
            pending.as_ref().map(|pending| pending.request_id),
            Some(current_request_id)
        );
        assert_eq!(
            take_pending_dialog(&mut pending, current_request_id, &workspace, 11),
            Some(PathBuf::from("current-save.latticewin"))
        );
        assert!(pending.is_none());
    }

    #[test]
    fn only_the_exact_pending_stage_clear_counts_as_an_accepted_project_transition() {
        let mut state = AppState::default();
        let transition_id =
            crate::ids::RequestId::parse("req-dialog-transition").expect("transition id");
        state.pending.project_transition = Some(crate::model::ProjectTransition {
            transition_id: transition_id.clone(),
            project_io: None,
            clear_queued: true,
        });

        assert!(!exact_pending_project_clear(&state, &AppIntent::NewProject));

        let stale_commit = crate::viewport::StageClearCommit::new_project(
            &state,
            crate::ids::RequestId::parse("req-stale-dialog-transition")
                .expect("stale transition id"),
        );
        assert!(!exact_pending_project_clear(
            &state,
            &AppIntent::StageCleared(stale_commit)
        ));

        let exact_commit =
            crate::viewport::StageClearCommit::new_project(&state, transition_id.clone());
        assert!(exact_pending_project_clear(
            &state,
            &AppIntent::StageCleared(exact_commit)
        ));

        let exact_rejection = crate::viewport::StageClearCommit::new_project(&state, transition_id);
        assert!(exact_pending_project_clear(
            &state,
            &AppIntent::StageClearRejected {
                commit: exact_rejection,
                message: "clear failed".to_owned(),
            }
        ));
    }

    #[test]
    fn dialog_opened_during_project_clear_is_stale_after_apply_or_rejection() {
        for rejected in [false, true] {
            let mut app = LatticeApp::fixture_for_test();
            let workspace_id = app.state.workspace_id.clone();
            let transition_id = crate::ids::RequestId::parse(if rejected {
                "req-dialog-clear-rejected"
            } else {
                "req-dialog-clear-applied"
            })
            .expect("transition id");
            app.state.pending.project_transition = Some(crate::model::ProjectTransition {
                transition_id: transition_id.clone(),
                project_io: None,
                clear_queued: true,
            });

            // Model a platform dialog that slipped open after transition admission but before
            // the viewport's asynchronous clear callback completed.
            app.dialog_epoch = 41;
            let request_id = DialogRequestId::for_test(if rejected { 202 } else { 201 });
            let during_clear =
                PendingDialog::new(request_id, workspace_id.clone(), app.dialog_epoch, ());
            app.pending_import_stl = Some(during_clear.clone());
            let mut captured_result = Some(during_clear);
            let epoch_during_clear = app.dialog_epoch;

            let commit = if rejected {
                crate::viewport::StageClearCommit::new_project(&app.state, transition_id)
            } else {
                let loaded = AppState {
                    fixture_mode: true,
                    workspace_id: workspace_id.clone(),
                    ..AppState::default()
                };
                crate::viewport::StageClearCommit::open_project(
                    &app.state,
                    Box::new(loaded),
                    transition_id,
                )
            };
            if rejected {
                app.dispatch(AppIntent::StageClearRejected {
                    commit,
                    message: "viewport clear failed".to_owned(),
                });
            } else {
                app.dispatch(AppIntent::StageCleared(commit));
            }

            assert_eq!(app.state.workspace_id, workspace_id);
            assert_eq!(app.dialog_epoch, epoch_during_clear + 1);
            assert_no_pending_dialogs(&app);
            assert_eq!(
                take_pending_dialog(
                    &mut captured_result,
                    request_id,
                    &app.state.workspace_id,
                    app.dialog_epoch,
                ),
                None,
                "a matching {rejected} callback from the prior epoch must be stale"
            );
            assert!(captured_result.is_none());
        }
    }

    #[test]
    fn mutating_dialogs_are_disabled_during_transition_or_stage_restore() {
        let mut state = AppState::default();
        assert!(mutating_dialog_launches_enabled(&state));

        let transition_id =
            crate::ids::RequestId::parse("req-dialog-launch-gate").expect("transition id");
        state.pending.project_transition = Some(crate::model::ProjectTransition {
            transition_id: transition_id.clone(),
            project_io: None,
            clear_queued: true,
        });
        assert!(!mutating_dialog_launches_enabled(&state));

        state.pending.project_transition = None;
        state.pending.stage_restore = Some(transition_id);
        assert!(!mutating_dialog_launches_enabled(&state));
    }

    #[test]
    fn admitted_new_or_open_project_clears_dialogs_during_the_same_workspace_window() {
        for intent in [
            AppIntent::NewProject,
            AppIntent::OpenProject(PathBuf::from("admitted-open.latticewin")),
        ] {
            let mut app = LatticeApp::fixture_for_test();
            let workspace_before = app.state.workspace_id.clone();
            let epoch_before = app.dialog_epoch;
            seed_all_pending_dialogs(&mut app);

            app.dispatch(intent);

            assert_eq!(app.state.workspace_id, workspace_before);
            assert!(app.dialog_epoch >= epoch_before + 2);
            assert_no_pending_dialogs(&app);
        }
    }

    #[test]
    fn rejected_new_or_open_project_intent_keeps_dialog_correlations() {
        for intent in [
            AppIntent::NewProject,
            AppIntent::OpenProject(PathBuf::from("rejected-open.latticewin")),
        ] {
            let mut app = LatticeApp::fixture_for_test();
            let transition_id =
                crate::ids::RequestId::parse("req-already-transitioning").expect("transition id");
            app.state.pending.project_transition = Some(crate::model::ProjectTransition {
                transition_id,
                project_io: None,
                clear_queued: true,
            });
            let epoch_before = app.dialog_epoch;
            seed_all_pending_dialogs(&mut app);

            app.dispatch(intent);

            assert_eq!(app.dialog_epoch, epoch_before);
            assert!(app.pending_open_project.is_some());
            assert!(app.pending_project_save.is_some());
            assert!(app.pending_import_stl.is_some());
            assert!(app.pending_attachment.is_some());
            assert!(app.pending_artifact_save.is_some());
            assert!(app.pending_package_save.is_some());
        }
    }

    #[test]
    fn assistant_candidates_receive_distinct_ui_minted_tokens() {
        let mut scene = lattice_viewport::SceneController::new();
        let first_token = scene.begin_replacement().expect("first token");
        let second_token = scene.begin_replacement().expect("second token");
        assert_ne!(first_token, second_token);

        let make_command = |sequence| crate::model::RuntimeCommand::PrepareAssistantArtifact {
            workspace_id: crate::ids::WorkspaceId::new(),
            turn_id: crate::ids::TurnId::parse("turn-ui-token").expect("turn id"),
            sequence,
            selection_generation: crate::ids::SelectionGeneration::default(),
            metadata: serde_json::json!({"kind": "stl"}),
            replacement_token: None,
        };
        let mut first = make_command(1);
        let mut second = make_command(2);
        set_replacement_token(&mut first, first_token);
        set_replacement_token(&mut second, second_token);

        assert!(matches!(
            first,
            crate::model::RuntimeCommand::PrepareAssistantArtifact {
                replacement_token: Some(token),
                ..
            } if token == first_token
        ));
        assert!(matches!(
            second,
            crate::model::RuntimeCommand::PrepareAssistantArtifact {
                replacement_token: Some(token),
                ..
            } if token == second_token
        ));
    }

    #[test]
    fn unavailable_stage_host_rolls_back_without_preparing_or_minting_a_token() {
        let mut app = LatticeApp::fixture_for_test();
        app.state.fixture_mode = false;
        app.runtime =
            Some(RuntimeBridge::start(egui::Context::default()).expect("test runtime starts"));
        let request_id = crate::ids::RequestId::parse("req-no-viewport").expect("request id");
        app.state.pending.local_stl = Some(request_id.clone());
        let mut command = crate::model::RuntimeCommand::ImportLocalStls {
            workspace_id: app.state.workspace_id.clone(),
            request_id,
            selection_generation: app.state.selection.generation_token,
            paths: vec![PathBuf::from("missing-viewport.stl")],
            replacement_token: None,
        };
        app.send_stage_preparation(&mut command);
        assert!(app.state.pending.local_stl.is_none());
        assert_eq!(
            app.state.stage.error.as_deref(),
            Some("CAD viewport is unavailable")
        );
        assert!(matches!(
            command,
            crate::model::RuntimeCommand::ImportLocalStls {
                replacement_token: None,
                ..
            }
        ));
    }

    #[test]
    fn fixture_ui_state_contains_all_primary_regions() {
        let app = LatticeApp::fixture_for_test();
        assert!(app.state.panes.design_map_visible);
        assert!(app.state.panes.evidence_visible);
        assert!(app.state.panes.forge_visible);
        assert!(app.state.stage.mesh_count > 0);
        assert!(!app.state.chat.messages.is_empty());
        assert!(!stage_controls_enabled(&app.state, app.viewport.is_some()));
        assert!(!stage_drop_enabled(&app.state, app.viewport.is_some()));
    }

    #[test]
    fn fatal_or_missing_viewport_disables_every_stage_interaction() {
        let mut state = AppState::default();
        state.stage.mesh_count = 2;
        assert!(stage_controls_enabled(&state, true));
        assert!(stage_drop_enabled(&state, true));
        assert!(!stage_controls_enabled(&state, false));
        assert!(!stage_drop_enabled(&state, false));

        let summary = stage_accessibility_summary(2, 17, "Front\n\u{0007}selected: part");
        assert_eq!(
            summary,
            "CAD Stage: 2 meshes, 17 triangles. Frontselected: part"
        );
    }

    #[test]
    fn fixture_history_is_accessible_and_matches_the_deterministic_snapshot() {
        let mut builder = Harness::<LatticeApp>::builder()
            .with_size([1_440.0, 920.0])
            .with_pixels_per_point(1.0)
            .with_os(egui::os::OperatingSystem::Windows)
            .with_theme(egui::Theme::Dark);
        builder.with_options(
            SnapshotOptions::new().output_path(
                PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                    .join("tests")
                    .join("snapshots"),
            ),
        );
        let mut harness = builder.wgpu().build_eframe(|context| {
            design_system::apply(&context.egui_ctx, true);
            LatticeApp::fixture_for_test()
        });
        harness.run();

        assert!(
            harness
                .query_by_label("FIXTURE DATA - NOT BACKEND")
                .is_some()
        );
        assert!(
            harness
                .get_by_label("Create")
                .accesskit_node()
                .is_disabled()
        );
        assert!(harness.get_by_label("Send").accesskit_node().is_disabled());
        assert!(harness.get_by_label("Fit").accesskit_node().is_disabled());
        assert!(
            harness
                .query_by_label(
                    "CAD Stage: 4 meshes, 18420 triangles. Deterministic fixture-only Stage"
                )
                .is_some()
        );
        {
            let history = harness
                .get_all_by_label("History")
                .find(|node| {
                    matches!(
                        node.accesskit_node().role(),
                        egui::accesskit::Role::Button
                            | egui::accesskit::Role::RadioButton
                            | egui::accesskit::Role::Tab
                    )
                })
                .expect("History tab");
            history.click();
        }
        harness.run();
        assert!(harness.query_by_label("Project: prj-fixture").is_some());
        assert!(
            harness
                .query_by_label("Generation: ver-fixture-003")
                .is_some()
        );
        assert!(harness.query_by_label("Branch: main").is_some());
        harness.remove_cursor();
        harness.run();
        harness.snapshot("windows_fixture_history");
    }

    #[test]
    fn fixture_light_workspace_and_settings_match_deterministic_snapshots() {
        let mut builder = Harness::<LatticeApp>::builder()
            .with_size([1_440.0, 920.0])
            .with_pixels_per_point(1.0)
            .with_os(egui::os::OperatingSystem::Windows)
            .with_theme(egui::Theme::Light);
        builder.with_options(
            SnapshotOptions::new().output_path(
                PathBuf::from(env!("CARGO_MANIFEST_DIR"))
                    .join("tests")
                    .join("snapshots"),
            ),
        );
        let mut harness = builder.wgpu().build_eframe(|context| {
            design_system::apply(&context.egui_ctx, false);
            let mut app = LatticeApp::fixture_for_test();
            app.dark_mode = false;
            app
        });
        harness.run();
        assert!(harness.query_by_label("Cost").is_some());
        assert!(harness.query_by_label("$0.37").is_some());
        harness.remove_cursor();
        harness.run();
        harness.snapshot("windows_fixture_light");

        harness.get_by_label("Settings...").click();
        harness.run();
        assert!(harness.query_by_label("Windows client settings").is_some());
        harness.remove_cursor();
        harness.run();
        harness.snapshot("windows_fixture_settings_light");
    }
}
