use crate::ids::{RequestId, SubmissionId};
use crate::model::{
    AppState, AssistantArtifactAdmission, AssistantArtifactAdmissionStatus, ChatMessage, ChatRole,
    ConnectionState, MessageStatus, ProjectTransition, ResourceState, RunNode, RunTruth,
    RuntimeCommand, RuntimeEvent, StageObject, SubmissionSnapshot, now_ms,
};
use crate::validation::{sanitized_error, validate_base_url};
use crate::viewport::{
    PreparedStageReplacement, StageCameraPolicy, StageCommit, StageViewportSnapshot,
};

#[derive(Debug)]
// Runtime payloads are already bounded and cross a bounded queue; keeping them inline makes the
// reducer's identity-bearing protocol exhaustive without a second allocation on every event.
#[allow(clippy::large_enum_variant)]
pub enum AppIntent {
    Launch,
    Reconnect(String),
    Refresh,
    SelectRun {
        run_id: String,
        generation: Option<String>,
    },
    Create,
    RetryIdentical,
    StopWatching,
    OpenProject(std::path::PathBuf),
    SaveProject(std::path::PathBuf),
    ImportLocalStl(std::path::PathBuf),
    ImportLocalStls(Vec<std::path::PathBuf>),
    AddAttachment(std::path::PathBuf),
    ReloadSelectedResources,
    CreateHistoryBranch,
    InspectHistoryCommit,
    CompareHistory,
    PreviewHistoryMerge,
    RestoreHistory,
    SubmitRefinement,
    SendAssistant,
    RetryAssistant,
    CancelAssistant,
    ViewArtifact(crate::model::ArtifactRecord),
    SaveArtifact {
        artifact: crate::model::ArtifactRecord,
        destination: std::path::PathBuf,
    },
    SavePackage(std::path::PathBuf),
    Runtime(RuntimeEvent),
    RuntimeCommandRejected {
        command: RuntimeCommand,
        message: String,
    },
    StageApplied {
        commit: StageCommit,
        snapshot: StageViewportSnapshot,
    },
    StageRejected {
        commit: StageCommit,
        message: String,
    },
    StageCleared(crate::viewport::StageClearCommit),
    StageClearRejected {
        commit: crate::viewport::StageClearCommit,
        message: String,
    },
    StageRenderFailed(String),
    StageViewportChanged(StageViewportSnapshot),
    NewProject,
    DismissNotice,
}

#[derive(Debug)]
#[allow(clippy::large_enum_variant)]
pub enum Effect {
    Runtime(RuntimeCommand),
    CancelRuntimeWatch {
        run_id: String,
        request_id: Option<RequestId>,
    },
    BeginStagePreparation(RuntimeCommand),
    InvalidateStage,
    StagePrepared(PreparedStageReplacement),
    StageClear(crate::viewport::StageClearCommit),
    Persist,
}

pub fn reduce(state: &mut AppState, intent: AppIntent) -> Vec<Effect> {
    match intent {
        AppIntent::Launch => launch(state),
        AppIntent::Reconnect(base_url) => reconnect(state, base_url),
        AppIntent::Refresh => refresh(state),
        AppIntent::SelectRun { run_id, generation } => select_run(state, run_id, generation),
        AppIntent::Create => create(state, false),
        AppIntent::RetryIdentical => create(state, true),
        AppIntent::StopWatching => stop_watching(state),
        AppIntent::OpenProject(path) => open_project(state, path),
        AppIntent::SaveProject(path) => save_project(state, path),
        AppIntent::ImportLocalStl(path) => import_local_stl(state, path),
        AppIntent::ImportLocalStls(paths) => import_local_stls(state, paths),
        AppIntent::AddAttachment(path) => add_attachment(state, path),
        AppIntent::ReloadSelectedResources => reload_selected_resources(state),
        AppIntent::CreateHistoryBranch => create_history_branch(state),
        AppIntent::InspectHistoryCommit => inspect_history_commit(state),
        AppIntent::CompareHistory => compare_history(state),
        AppIntent::PreviewHistoryMerge => preview_history_merge(state),
        AppIntent::RestoreHistory => restore_history(state),
        AppIntent::SubmitRefinement => submit_refinement(state),
        AppIntent::SendAssistant => send_assistant(state),
        AppIntent::RetryAssistant => retry_assistant(state),
        AppIntent::CancelAssistant => cancel_assistant(state),
        AppIntent::ViewArtifact(artifact) => download_artifact(state, artifact, None, true),
        AppIntent::SaveArtifact {
            artifact,
            destination,
        } => download_artifact(state, artifact, Some(destination), false),
        AppIntent::SavePackage(destination) => save_package(state, destination),
        AppIntent::Runtime(event) => apply_runtime_event(state, event),
        AppIntent::RuntimeCommandRejected { command, message } => {
            reject_runtime_command(state, command, message)
        }
        AppIntent::StageApplied { commit, snapshot } => apply_stage_commit(state, commit, snapshot),
        AppIntent::StageRejected { commit, message } => reject_stage_commit(state, commit, message),
        AppIntent::StageCleared(commit) => apply_stage_clear(state, commit),
        AppIntent::StageClearRejected { commit, message } => {
            reject_stage_clear(state, commit, message)
        }
        AppIntent::StageRenderFailed(message) => report_stage_render_failure(state, message),
        AppIntent::StageViewportChanged(snapshot) => apply_stage_viewport_snapshot(state, snapshot),
        AppIntent::NewProject => new_project(state),
        AppIntent::DismissNotice => {
            state.notice = None;
            Vec::new()
        }
    }
}

fn open_project(state: &mut AppState, path: std::path::PathBuf) -> Vec<Effect> {
    if project_transition_active(state) {
        state.notice = Some("Wait for the current project transition to finish.".to_owned());
        return Vec::new();
    }
    let request_id = RequestId::new();
    let transition_id = RequestId::new();
    state.pending.project_io = Some(request_id.clone());
    state.pending.project_transition = Some(ProjectTransition {
        transition_id,
        project_io: Some(request_id.clone()),
        clear_queued: false,
    });
    state.pending.project_save_revision = None;
    state.pending.project_save_path = None;
    state.pending.project_save_snapshot = None;
    vec![Effect::Runtime(RuntimeCommand::LoadProject {
        workspace_id: state.workspace_id.clone(),
        request_id,
        path,
    })]
}

fn save_project(state: &mut AppState, path: std::path::PathBuf) -> Vec<Effect> {
    if project_transition_active(state) {
        state.notice = Some("Wait for the current project transition to finish.".to_owned());
        return Vec::new();
    }
    let request_id = RequestId::new();
    state.save_revision = state.save_revision.saturating_add(1);
    let save_revision = state.save_revision;
    let save_snapshot =
        serde_json::to_value(crate::persistence::state_for_persistence(state, &path)).ok();
    state.pending.project_io = Some(request_id.clone());
    state.pending.project_transition = None;
    state.pending.project_save_revision = Some(save_revision);
    state.pending.project_save_path = Some(path.clone());
    state.pending.project_save_snapshot = save_snapshot;
    vec![Effect::Runtime(RuntimeCommand::SaveProject {
        workspace_id: state.workspace_id.clone(),
        request_id,
        save_revision,
        path,
        state: Box::new(state.clone()),
    })]
}

fn new_project(state: &mut AppState) -> Vec<Effect> {
    if project_transition_active(state) {
        state.notice = Some("Wait for the current project transition to finish.".to_owned());
        return Vec::new();
    }
    let transition_id = RequestId::new();
    state.pending.project_transition = Some(ProjectTransition {
        transition_id: transition_id.clone(),
        project_io: None,
        clear_queued: true,
    });
    vec![Effect::StageClear(
        crate::viewport::StageClearCommit::new_project(state, transition_id),
    )]
}

fn import_local_stl(state: &mut AppState, path: std::path::PathBuf) -> Vec<Effect> {
    import_local_stls(state, vec![path])
}

fn import_local_stls(state: &mut AppState, paths: Vec<std::path::PathBuf>) -> Vec<Effect> {
    if paths.is_empty() {
        return Vec::new();
    }
    if project_transition_active(state) {
        state.notice = Some("Wait for the current project transition to finish.".to_owned());
        return Vec::new();
    }
    if !run_capacity_available(state) {
        return Vec::new();
    }
    let request_id = RequestId::new();
    state.pending.local_stl = Some(request_id.clone());
    vec![Effect::BeginStagePreparation(
        RuntimeCommand::ImportLocalStls {
            workspace_id: state.workspace_id.clone(),
            request_id,
            selection_generation: state.selection.generation_token,
            paths,
            replacement_token: None,
        },
    )]
}

fn add_attachment(state: &mut AppState, path: std::path::PathBuf) -> Vec<Effect> {
    if project_transition_active(state) {
        state.notice = Some("Wait for the current project transition to finish.".to_owned());
        return Vec::new();
    }
    if state.forge.attachments.len() >= crate::validation::MAX_ATTACHMENTS {
        state.notice = Some(format!(
            "At most {} attachments can be sent in one turn.",
            crate::validation::MAX_ATTACHMENTS
        ));
        return Vec::new();
    }
    let request_id = RequestId::new();
    state.pending.attachment = Some(request_id.clone());
    vec![Effect::Runtime(RuntimeCommand::AddAttachment {
        workspace_id: state.workspace_id.clone(),
        request_id,
        path,
    })]
}

fn load_selected_resources(state: &mut AppState) -> Vec<Effect> {
    let Some((run_id, generation)) = selected_remote_context(state) else {
        return Vec::new();
    };
    let resources_request = RequestId::new();
    let history_request = RequestId::new();
    state.evidence.run = crate::model::ResourceState::Loading(resources_request.clone());
    state.evidence.parts = crate::model::ResourceState::Loading(resources_request.clone());
    state.evidence.checks = crate::model::ResourceState::Loading(resources_request.clone());
    state.evidence.report = crate::model::ResourceState::Loading(resources_request.clone());
    state.evidence.artifacts = crate::model::ResourceState::Loading(resources_request.clone());
    state.evidence.edit_targets = crate::model::ResourceState::Loading(resources_request.clone());
    state.evidence.history = crate::model::ResourceState::Loading(history_request.clone());
    state.evidence.package = crate::model::ResourceState::Idle;
    vec![
        Effect::Runtime(RuntimeCommand::LoadRunResources {
            workspace_id: state.workspace_id.clone(),
            request_id: resources_request,
            selection_generation: state.selection.generation_token,
            run_id: run_id.clone(),
            generation: generation.clone(),
        }),
        Effect::Runtime(RuntimeCommand::LoadHistory {
            workspace_id: state.workspace_id.clone(),
            request_id: history_request,
            selection_generation: state.selection.generation_token,
            run_id,
            generation,
        }),
    ]
}

fn reload_selected_resources(state: &mut AppState) -> Vec<Effect> {
    let before = normalized_state_identity(state);
    let effects = load_selected_resources(state);
    persist_normalized_changes(state, before, effects)
}

fn watch_selected_run(state: &mut AppState) -> Vec<Effect> {
    if state.fixture_mode
        || !matches!(state.connection, ConnectionState::Ready { .. })
        || !state.pending.submissions.is_empty()
    {
        return Vec::new();
    }
    let Some(run) = state.selected_run() else {
        return Vec::new();
    };
    if run.local_only
        || !run.truth.is_remotely_active()
        || state.pending.run_watches.contains_key(&run.run_id)
    {
        return Vec::new();
    }
    let run_id = run.run_id.clone();
    let request_id = RequestId::new();
    state
        .pending
        .run_watches
        .insert(run_id.clone(), request_id.clone());
    vec![Effect::Runtime(RuntimeCommand::WatchRun {
        workspace_id: state.workspace_id.clone(),
        request_id,
        run_id,
    })]
}

fn create_history_branch(state: &mut AppState) -> Vec<Effect> {
    let Some((run_id, _)) = selected_remote_context(state) else {
        return Vec::new();
    };
    let name = state.history_inputs.new_branch.trim().to_owned();
    if name.is_empty() {
        state.notice = Some("Enter a design-history branch name.".to_owned());
        return Vec::new();
    }
    let from_commit = nonempty(&state.history_inputs.from_commit);
    let request_id = RequestId::new();
    state.pending.history_branch = Some(request_id.clone());
    vec![Effect::Runtime(RuntimeCommand::CreateHistoryBranch {
        workspace_id: state.workspace_id.clone(),
        request_id,
        selection_generation: state.selection.generation_token,
        run_id,
        name,
        from_commit,
    })]
}

fn inspect_history_commit(state: &mut AppState) -> Vec<Effect> {
    let Some((run_id, _)) = selected_remote_context(state) else {
        return Vec::new();
    };
    let Some(commit) = nonempty(&state.history_inputs.inspect_commit) else {
        state.notice = Some("Enter a commit OID to inspect.".to_owned());
        return Vec::new();
    };
    let request_id = RequestId::new();
    state.pending.history_commit = Some(request_id.clone());
    vec![Effect::Runtime(RuntimeCommand::InspectHistoryCommit {
        workspace_id: state.workspace_id.clone(),
        request_id,
        selection_generation: state.selection.generation_token,
        run_id,
        commit,
    })]
}

fn compare_history(state: &mut AppState) -> Vec<Effect> {
    let Some((run_id, _)) = selected_remote_context(state) else {
        return Vec::new();
    };
    let (Some(base), Some(head)) = (
        nonempty(&state.history_inputs.compare_base),
        nonempty(&state.history_inputs.compare_head),
    ) else {
        state.notice = Some("Enter both history refs to compare.".to_owned());
        return Vec::new();
    };
    let request_id = RequestId::new();
    state.pending.history_compare = Some(request_id.clone());
    vec![Effect::Runtime(RuntimeCommand::CompareHistory {
        workspace_id: state.workspace_id.clone(),
        request_id,
        selection_generation: state.selection.generation_token,
        run_id,
        base,
        head,
    })]
}

fn preview_history_merge(state: &mut AppState) -> Vec<Effect> {
    let Some((run_id, _)) = selected_remote_context(state) else {
        return Vec::new();
    };
    let (Some(ours), Some(theirs)) = (
        nonempty(&state.history_inputs.merge_ours),
        nonempty(&state.history_inputs.merge_theirs),
    ) else {
        state.notice = Some("Enter ours and theirs branches for merge preview.".to_owned());
        return Vec::new();
    };
    let request_id = RequestId::new();
    state.pending.history_merge = Some(request_id.clone());
    vec![Effect::Runtime(RuntimeCommand::PreviewHistoryMerge {
        workspace_id: state.workspace_id.clone(),
        request_id,
        selection_generation: state.selection.generation_token,
        run_id,
        ours,
        theirs,
    })]
}

fn restore_history(state: &mut AppState) -> Vec<Effect> {
    let Some((source_run_id, _)) = selected_remote_context(state) else {
        return Vec::new();
    };
    let (Some(commit), Some(branch)) = (
        nonempty(&state.history_inputs.restore_commit),
        nonempty(&state.history_inputs.restore_branch),
    ) else {
        state.notice = Some("Enter an exact commit OID and fresh restore branch.".to_owned());
        return Vec::new();
    };
    if state.active_remote_run().is_some() {
        state.notice = Some("Refresh the active run to terminal truth before restore.".to_owned());
        return Vec::new();
    }
    if !run_capacity_available(state) {
        return Vec::new();
    }
    let submission_id = SubmissionId::new();
    let request_id = RequestId::new();
    state
        .pending
        .submissions
        .insert(submission_id.clone(), request_id.clone());
    state.project.runs.push(RunNode {
        run_id: format!("pending-{}", submission_id.as_str()),
        submission_id: Some(submission_id.clone()),
        generation: None,
        parent_run_id: Some(source_run_id.clone()),
        title: format!("Restore {commit}"),
        truth: RunTruth::Accepted,
        local_only: false,
        created_at_ms: now_ms(),
    });
    vec![Effect::Runtime(RuntimeCommand::RestoreHistory {
        workspace_id: state.workspace_id.clone(),
        request_id,
        submission_id,
        selection_generation: state.selection.generation_token,
        run_id: source_run_id,
        commit,
        branch,
    })]
}

fn submit_refinement(state: &mut AppState) -> Vec<Effect> {
    let Some((parent_run_id, parent_generation)) = selected_remote_context(state) else {
        return Vec::new();
    };
    let edits = match &state.evidence.edit_targets {
        crate::model::ResourceState::Ready(targets) => targets
            .iter()
            .filter(|target| target.edited != target.original)
            .cloned()
            .collect::<Vec<_>>(),
        _ => Vec::new(),
    };
    if edits.is_empty() {
        state.notice = Some("Change at least one supported editable value.".to_owned());
        return Vec::new();
    }
    if edits.iter().any(|target| {
        target.entity.trim().is_empty()
            || target.entity.chars().count() > crate::validation::MAX_EDIT_TARGET_CHARS
            || target.field.trim().is_empty()
            || target.field.chars().count() > crate::validation::MAX_EDIT_TARGET_CHARS
    }) {
        state.notice = Some("An editable target has an invalid entity or field name.".to_owned());
        return Vec::new();
    }
    if edits.iter().any(|target| match target.value_type {
        crate::model::EditValueType::Boolean => !target.edited.is_boolean(),
        crate::model::EditValueType::Number => !target.edited.is_number(),
        crate::model::EditValueType::String => target
            .edited
            .as_str()
            .is_none_or(|value| value.chars().count() > crate::validation::MAX_EDIT_STRING_CHARS),
        crate::model::EditValueType::Unsupported => true,
    }) {
        state.notice = Some("An editable value is invalid or exceeds its limit.".to_owned());
        return Vec::new();
    }
    if state.active_remote_run().is_some() {
        state.notice = Some("Refresh the active run to terminal truth before refining.".to_owned());
        return Vec::new();
    }
    if !run_capacity_available(state) {
        return Vec::new();
    }
    let submission_id = SubmissionId::new();
    let request_id = RequestId::new();
    state
        .pending
        .submissions
        .insert(submission_id.clone(), request_id.clone());
    state.project.runs.push(RunNode {
        run_id: format!("pending-{}", submission_id.as_str()),
        submission_id: Some(submission_id.clone()),
        generation: None,
        parent_run_id: Some(parent_run_id.clone()),
        title: "Typed refinement".to_owned(),
        truth: RunTruth::Accepted,
        local_only: false,
        created_at_ms: now_ms(),
    });
    let history_branch = match &state.evidence.history {
        crate::model::ResourceState::Ready(history) => Some(history.active_branch.clone()),
        _ => None,
    };
    vec![Effect::Runtime(RuntimeCommand::RefineRun {
        workspace_id: state.workspace_id.clone(),
        request_id,
        submission_id,
        parent_run_id,
        parent_generation,
        history_branch,
        edits,
    })]
}

fn send_assistant(state: &mut AppState) -> Vec<Effect> {
    if state.fixture_mode {
        state.notice =
            Some("Fixture mode is read-only and never starts assistant turns.".to_owned());
        return Vec::new();
    }
    if !matches!(state.connection, ConnectionState::Ready { .. }) {
        state.notice = Some("Assistant Send is unavailable while offline.".to_owned());
        return Vec::new();
    }
    let capability = match &state.chat.capability {
        crate::model::ResourceState::Ready(capability) if capability.provider_available => {
            capability
        }
        crate::model::ResourceState::Ready(_)
        | crate::model::ResourceState::Unavailable(_)
        | crate::model::ResourceState::Failed(_) => {
            state.notice = Some("No assistant provider is available.".to_owned());
            return Vec::new();
        }
        crate::model::ResourceState::Idle | crate::model::ResourceState::Loading(_) => {
            state.notice = Some("Assistant capabilities are not loaded yet.".to_owned());
            return Vec::new();
        }
    };
    if state.chat.active_turn.is_some() || state.pending.assistant_start.is_some() {
        state.notice = Some("An assistant turn is already active.".to_owned());
        return Vec::new();
    }
    let message = state.chat.draft.trim().to_owned();
    if message.is_empty() {
        state.notice = Some("Write a message before choosing Send.".to_owned());
        return Vec::new();
    }
    if message.chars().count() > crate::validation::MAX_PROMPT_CHARS {
        state.notice = Some("The assistant message exceeds the character limit.".to_owned());
        return Vec::new();
    }
    if state.chat.search_allowed_for_next_turn && !capability.search_available {
        state.notice = Some("Web search is unavailable for this turn.".to_owned());
        return Vec::new();
    }
    if !state.forge.attachments.is_empty() && !capability.upload_available {
        state.notice = Some("Assistant attachment upload is unavailable.".to_owned());
        return Vec::new();
    }
    let before = normalized_state_identity(state);
    let request_id = RequestId::new();
    state.pending.assistant_start = Some(request_id.clone());
    state.pending.assistant_draft = Some(message.clone());
    state.chat.push_message(crate::model::ChatMessage {
        message_id: request_id.to_string(),
        role: crate::model::ChatRole::User,
        text: message.clone(),
        created_at_ms: now_ms(),
        status: crate::model::MessageStatus::Sent,
        turn_id: None,
        citations: Vec::new(),
    });
    let (parent_run_id, parent_generation) = state
        .selected_run()
        .filter(|run| !run.local_only)
        .map(|run| (Some(run.run_id.clone()), run.generation.clone()))
        .unwrap_or((None, None));
    let effects = vec![Effect::Runtime(RuntimeCommand::SendAssistant {
        workspace_id: state.workspace_id.clone(),
        request_id,
        selection_generation: state.selection.generation_token,
        project_id: state.project.project_id.clone(),
        conversation_id: state.chat.conversation_id.clone(),
        message,
        mode: state.mode,
        attachments: state.forge.attachments.clone(),
        allow_web_search: state.chat.search_allowed_for_next_turn,
        parent_run_id,
        parent_generation,
    })];
    persist_normalized_changes(state, before, effects)
}

fn cancel_assistant(state: &mut AppState) -> Vec<Effect> {
    let Some(turn_id) = state.chat.active_turn.clone() else {
        return Vec::new();
    };
    let before = normalized_state_identity(state);
    state.add_activity(format!("Assistant cancellation requested for {turn_id}"));
    let request_id = RequestId::new();
    state.pending.assistant_cancel = Some(request_id.clone());
    let effects = vec![Effect::Runtime(RuntimeCommand::CancelAssistant {
        workspace_id: state.workspace_id.clone(),
        request_id,
        turn_id,
    })];
    persist_normalized_changes(state, before, effects)
}

fn retry_assistant(state: &mut AppState) -> Vec<Effect> {
    let retry_turn = state.chat.messages.iter().rev().find_map(|message| {
        (message.role == ChatRole::Assistant
            && matches!(
                message.status,
                MessageStatus::Failed(_) | MessageStatus::Canceled | MessageStatus::Interrupted
            ))
        .then(|| message.turn_id.clone())
        .flatten()
    });
    let retry_text = retry_turn.as_ref().and_then(|turn_id| {
        state
            .chat
            .messages
            .iter()
            .rev()
            .find(|message| {
                message.role == ChatRole::User && message.turn_id.as_ref() == Some(turn_id)
            })
            .map(|message| message.text.clone())
    });
    let Some(retry_text) = retry_text else {
        state.notice =
            Some("No failed or canceled assistant message is available to retry.".to_owned());
        return Vec::new();
    };
    let before = normalized_state_identity(state);
    state.chat.draft = retry_text;
    let effects = send_assistant(state);
    persist_normalized_changes(state, before, effects)
}

fn download_artifact(
    state: &mut AppState,
    artifact: crate::model::ArtifactRecord,
    destination: Option<std::path::PathBuf>,
    load_in_stage: bool,
) -> Vec<Effect> {
    if project_transition_active(state) {
        state.notice = Some("Wait for the current project transition to finish.".to_owned());
        return Vec::new();
    }
    let Some((run_id, generation)) = selected_remote_context(state) else {
        state.notice =
            Some("Remote artifact transfer is unavailable for this selection.".to_owned());
        return Vec::new();
    };
    if load_in_stage && !artifact.name.to_ascii_lowercase().ends_with(".stl") {
        state.notice = Some("Only STL artifacts can be loaded into the Stage.".to_owned());
        return Vec::new();
    }
    let before = normalized_state_identity(state);
    state.add_activity(if load_in_stage {
        "Downloading an artifact for validated Stage loading"
    } else {
        "Downloading exact artifact bytes for Save As"
    });
    let transfer_id = crate::ids::TransferId::new();
    let request_id = RequestId::new();
    state
        .pending
        .transfers
        .insert(request_id.clone(), transfer_id.clone());
    if load_in_stage {
        state.pending.stage_transfer = Some(transfer_id.clone());
    }
    let command = RuntimeCommand::DownloadArtifact {
        workspace_id: state.workspace_id.clone(),
        request_id,
        transfer_id,
        selection_generation: state.selection.generation_token,
        run_id,
        generation,
        artifact,
        destination,
        load_in_stage,
        replacement_token: None,
    };
    let effects = if load_in_stage {
        vec![Effect::BeginStagePreparation(command)]
    } else {
        vec![Effect::Runtime(command)]
    };
    persist_normalized_changes(state, before, effects)
}

fn save_package(state: &mut AppState, destination: std::path::PathBuf) -> Vec<Effect> {
    if project_transition_active(state) {
        state.notice = Some("Wait for the current project transition to finish.".to_owned());
        return Vec::new();
    }
    let Some((run_id, generation)) = selected_remote_context(state) else {
        state.notice = Some("Package download is unavailable for this selection.".to_owned());
        return Vec::new();
    };
    let before = normalized_state_identity(state);
    let request_id = RequestId::new();
    let transfer_id = crate::ids::TransferId::new();
    state.evidence.package = crate::model::ResourceState::Loading(request_id.clone());
    state
        .pending
        .transfers
        .insert(request_id.clone(), transfer_id.clone());
    state.add_activity("Downloading exact package bytes for Save As");
    let effects = vec![Effect::Runtime(RuntimeCommand::DownloadPackage {
        workspace_id: state.workspace_id.clone(),
        request_id,
        transfer_id,
        selection_generation: state.selection.generation_token,
        run_id,
        generation,
        destination,
    })];
    persist_normalized_changes(state, before, effects)
}

fn selected_remote_context(state: &AppState) -> Option<(String, String)> {
    if state.fixture_mode || !matches!(state.connection, ConnectionState::Ready { .. }) {
        return None;
    }
    let run = state.selected_run()?;
    if run.local_only {
        return None;
    }
    Some((run.run_id.clone(), run.generation.clone()?))
}

fn nonempty(value: &str) -> Option<String> {
    let value = value.trim();
    (!value.is_empty()).then(|| value.to_owned())
}

fn launch(state: &mut AppState) -> Vec<Effect> {
    if state.fixture_mode {
        return Vec::new();
    }
    if let Err(error) = validate_base_url(&state.base_url) {
        state.connection = ConnectionState::Offline {
            reason: error.to_string(),
        };
        return Vec::new();
    }
    let request_id = RequestId::new();
    state.pending.launch = Some(request_id.clone());
    state.connection = ConnectionState::Connecting;
    vec![Effect::Runtime(RuntimeCommand::Launch {
        workspace_id: state.workspace_id.clone(),
        request_id,
        base_url: state.base_url.clone(),
    })]
}

fn reconnect(state: &mut AppState, base_url: String) -> Vec<Effect> {
    if state.fixture_mode {
        state.notice = Some("Fixture mode never connects to a backend.".to_owned());
        return Vec::new();
    }
    if state.active_remote_run().is_some() {
        state.notice =
            Some("Stop watching or refresh the active run before reconnecting.".to_owned());
        return Vec::new();
    }
    let parsed = match validate_base_url(&base_url) {
        Ok(parsed) => parsed,
        Err(error) => {
            state.notice = Some(error.to_string());
            return Vec::new();
        }
    };
    state.base_url = parsed.as_str().trim_end_matches('/').to_owned();
    state.notice = None;
    state.dirty = true;
    let mut effects = launch(state);
    effects.push(Effect::Persist);
    effects
}

fn refresh(state: &mut AppState) -> Vec<Effect> {
    if !matches!(state.connection, ConnectionState::Ready { .. }) {
        state.notice = Some("Refresh is unavailable while the backend is offline.".to_owned());
        return Vec::new();
    }
    let request_id = RequestId::new();
    state.pending.run_list = Some(request_id.clone());
    vec![Effect::Runtime(RuntimeCommand::RefreshRuns {
        workspace_id: state.workspace_id.clone(),
        request_id,
    })]
}

fn select_run(state: &mut AppState, run_id: String, generation: Option<String>) -> Vec<Effect> {
    if !state.project.runs.iter().any(|run| run.run_id == run_id) {
        return Vec::new();
    }
    clear_selection_pending(state);
    clear_selection_resources(state);
    if let Some(request_id) = state.pending.stage_restore.clone() {
        clear_matching_stage_restore(state, &request_id);
    }
    state.project.selected_run_id = Some(run_id.clone());
    state.selection.select_run(Some(run_id), generation);
    state.dirty = true;
    let mut effects = vec![Effect::InvalidateStage, Effect::Persist];
    effects.extend(load_selected_resources(state));
    effects.extend(watch_selected_run(state));
    effects
}

fn create(state: &mut AppState, retry: bool) -> Vec<Effect> {
    if state.fixture_mode {
        state.notice =
            Some("Fixture mode is read-only and never sends generation requests.".to_owned());
        return Vec::new();
    }
    if !matches!(state.connection, ConnectionState::Ready { .. }) {
        state.notice = Some("Create is unavailable while the backend is offline.".to_owned());
        return Vec::new();
    }
    if state.active_remote_run().is_some() {
        state.notice = Some(
            "A run may still be active. Refresh it to terminal truth before creating another."
                .to_owned(),
        );
        return Vec::new();
    }
    if !run_capacity_available(state) {
        return Vec::new();
    }
    let snapshot = if retry {
        match state.forge.retry_snapshot.clone() {
            Some(snapshot) => snapshot,
            None => {
                state.notice = Some(
                    "Repeat-identical Retry is unavailable after restart or before acceptance."
                        .to_owned(),
                );
                return Vec::new();
            }
        }
    } else {
        let text = state.forge.draft.trim().to_owned();
        if text.is_empty() {
            state.notice = Some("Describe a design before choosing Create.".to_owned());
            return Vec::new();
        }
        SubmissionSnapshot {
            text,
            starting_point: state.forge.starting_point.clone(),
            attachments: state.forge.attachments.clone(),
        }
    };
    if snapshot.text.chars().count() > crate::validation::MAX_PROMPT_CHARS {
        state.notice = Some("The design description exceeds the character limit.".to_owned());
        return Vec::new();
    }
    let before = normalized_state_identity(state);
    let submission_id = SubmissionId::new();
    let request_id = RequestId::new();
    state
        .pending
        .submissions
        .insert(submission_id.clone(), request_id.clone());
    state.forge.active_submission = Some(submission_id.clone());
    let prior_retry_snapshot = state.forge.retry_snapshot.replace(snapshot.clone());
    state
        .pending
        .retry_snapshot_rollbacks
        .insert(submission_id.clone(), prior_retry_snapshot);
    state.project.runs.push(RunNode {
        run_id: format!("pending-{}", submission_id.as_str()),
        submission_id: Some(submission_id.clone()),
        generation: None,
        parent_run_id: state.selection.run_id.clone(),
        title: snapshot.text.clone(),
        truth: RunTruth::Accepted,
        local_only: false,
        created_at_ms: now_ms(),
    });
    state.add_activity(if retry {
        "Explicit repeat-identical retry requested"
    } else {
        "Explicit design creation requested"
    });
    let effects = vec![Effect::Runtime(RuntimeCommand::CreateRun {
        workspace_id: state.workspace_id.clone(),
        request_id,
        submission_id,
        snapshot,
    })];
    persist_normalized_changes(state, before, effects)
}

fn stop_watching(state: &mut AppState) -> Vec<Effect> {
    let Some(run_id) = state.selection.run_id.clone() else {
        return Vec::new();
    };
    let Some(run) = state
        .project
        .runs
        .iter_mut()
        .find(|run| run.run_id == run_id && !run.local_only)
    else {
        return Vec::new();
    };
    if !run.truth.is_remotely_active() {
        return Vec::new();
    }
    run.truth = RunTruth::WatchingStopped;
    let submission_id = run.submission_id.clone();
    let watch_request_id = state.pending.run_watches.get(&run_id).cloned().or_else(|| {
        submission_id
            .as_ref()
            .and_then(|submission_id| state.pending.submissions.get(submission_id).cloned())
    });
    state.pending.run_watches.remove(&run_id);
    if let Some(submission_id) = submission_id {
        state.pending.submissions.remove(&submission_id);
        if state.forge.active_submission.as_ref() == Some(&submission_id) {
            state.forge.active_submission = None;
        }
    }
    state.add_activity(format!(
        "Stopped watching {run_id}; the server may continue"
    ));
    state.dirty = true;
    vec![
        Effect::CancelRuntimeWatch {
            run_id,
            request_id: watch_request_id,
        },
        Effect::Persist,
    ]
}

fn apply_stage_commit(
    state: &mut AppState,
    commit: StageCommit,
    snapshot: StageViewportSnapshot,
) -> Vec<Effect> {
    if commit.workspace_id != state.workspace_id {
        return Vec::new();
    }
    if commit.selection_generation != state.selection.generation_token {
        if let Some(request_id) = commit.restore_request.as_ref() {
            clear_matching_stage_restore(state, request_id);
        }
        return Vec::new();
    }

    if let Some(local_run) = commit.local_run {
        if !make_room_for_authoritative_run(state) {
            return report_stage_render_failure(
                state,
                "The applied local Stage run could not be represented within the project run bound"
                    .to_owned(),
            );
        }
        let run_id = local_run.run_id.clone();
        let generation = local_run.generation.clone();
        state.project.runs.push(local_run);
        state.project.selected_run_id = Some(run_id.clone());
        clear_selection_pending(state);
        clear_selection_resources(state);
        if let Some(request_id) = state.pending.stage_restore.clone() {
            clear_matching_stage_restore(state, &request_id);
        }
        state.selection.select_run(Some(run_id), generation);
    }
    if let Some(request_id) = commit.restore_request.as_ref() {
        clear_matching_stage_restore(state, request_id);
    }

    let selected_object = snapshot.selected_mesh_index.and_then(|index| {
        commit
            .objects
            .get(index)
            .map(|object| object.object_id.clone())
    });
    let paths = commit
        .objects
        .iter()
        .map(|object| object.source_path.clone())
        .collect::<Vec<_>>();
    state.stage.source_run_id = commit.source_run_id;
    state.stage.source_generation = commit.source_generation;
    state.stage.model_name = Some(commit.model_name);
    state.stage.mesh_count = snapshot.mesh_count;
    state.stage.triangle_count = snapshot.triangle_count;
    state.stage.objects = commit.objects;
    state.stage.selected_object = selected_object;
    state.stage.wireframe = snapshot.wireframe;
    state.stage.camera = snapshot.camera;
    state.stage.last_valid_local_stl = paths.first().cloned();
    state.stage.last_valid_local_stls = paths;
    state.stage.error = None;
    state.add_activity(commit.activity);
    state.dirty = true;
    vec![Effect::Persist]
}

fn apply_stage_clear(
    state: &mut AppState,
    commit: crate::viewport::StageClearCommit,
) -> Vec<Effect> {
    if commit.workspace_id != state.workspace_id {
        return Vec::new();
    }
    if state
        .pending
        .project_transition
        .as_ref()
        .filter(|transition| transition.clear_queued)
        .map(|transition| &transition.transition_id)
        != Some(&commit.project_transition)
    {
        return Vec::new();
    }
    match commit.action {
        crate::viewport::StageClearAction::NewProject {
            base_url,
            fixture_mode,
            connection,
            mut watch_cancellations,
        } => {
            crate::viewport::extend_active_watch_cancellations(&mut watch_cancellations, state);
            *state = AppState {
                base_url,
                fixture_mode,
                connection,
                dirty: true,
                ..AppState::default()
            };
            let mut effects = watch_cancellations
                .into_iter()
                .map(|(run_id, request_id)| Effect::CancelRuntimeWatch { run_id, request_id })
                .collect::<Vec<_>>();
            effects.push(Effect::Persist);
            if matches!(state.connection, ConnectionState::Ready { .. }) {
                effects.extend(refresh(state));
            }
            effects
        }
        crate::viewport::StageClearAction::OpenProject {
            loaded,
            mut watch_cancellations,
        } => {
            crate::viewport::extend_active_watch_cancellations(&mut watch_cancellations, state);
            *state = *loaded;
            let saved_stage = state.stage.clone();
            let mut effects = watch_cancellations
                .into_iter()
                .map(|(run_id, request_id)| Effect::CancelRuntimeWatch { run_id, request_id })
                .collect::<Vec<_>>();
            if saved_stage.mesh_count > 0 {
                let paths = if !saved_stage.objects.is_empty() {
                    saved_stage
                        .objects
                        .iter()
                        .map(|object| object.source_path.clone())
                        .collect::<Vec<_>>()
                } else if !saved_stage.last_valid_local_stls.is_empty() {
                    saved_stage.last_valid_local_stls.clone()
                } else {
                    saved_stage
                        .last_valid_local_stl
                        .clone()
                        .into_iter()
                        .collect()
                };
                if !paths.is_empty() {
                    let request_id = RequestId::new();
                    state.pending.stage_restore = Some(request_id.clone());
                    state.pending.stage_restore_objects = saved_stage.objects.clone();
                    state.pending.stage_restore_model_name = saved_stage.model_name.clone();
                    state.pending.stage_restore_selected_object =
                        saved_stage.selected_object.clone();
                    state.stage.model_name = None;
                    state.stage.mesh_count = 0;
                    state.stage.triangle_count = 0;
                    state.stage.objects.clear();
                    state.stage.selected_object = None;
                    state.stage.error = Some(
                        "Restoring the saved Stage geometry before publishing viewport truth"
                            .to_owned(),
                    );
                    effects.push(Effect::BeginStagePreparation(
                        RuntimeCommand::RestoreStageStls {
                            workspace_id: state.workspace_id.clone(),
                            request_id,
                            selection_generation: state.selection.generation_token,
                            paths,
                            replacement_token: None,
                        },
                    ));
                } else {
                    state.stage.model_name = None;
                    state.stage.mesh_count = 0;
                    state.stage.triangle_count = 0;
                    state.stage.selected_object = None;
                    state.stage.error =
                        Some("Saved Stage metadata had no bounded local STL to restore".to_owned());
                }
            }
            // A saved Stage is deliberately blank while its geometry is prepared. Do not
            // autosave that transitional blank or append a durable activity until the GPU
            // transaction either applies or reaches a stable failure state.
            if state.pending.stage_restore.is_none() {
                state.add_activity("Opened Windows project after the prior GPU scene cleared");
                state.dirty = true;
                effects.push(Effect::Persist);
            }
            effects.extend(launch(state));
            effects
        }
    }
}

fn reject_stage_clear(
    state: &mut AppState,
    commit: crate::viewport::StageClearCommit,
    message: String,
) -> Vec<Effect> {
    if commit.workspace_id != state.workspace_id {
        return Vec::new();
    }
    let Some(transition) = state.pending.project_transition.as_ref() else {
        return Vec::new();
    };
    if !transition.clear_queued || transition.transition_id != commit.project_transition {
        return Vec::new();
    }
    let before = normalized_state_identity(state);
    let project_io = transition.project_io.clone();
    state.pending.project_transition = None;
    if let Some(request_id) = project_io
        && state.pending.project_io.as_ref() == Some(&request_id)
    {
        clear_matching_project_io(state, &request_id);
    }
    let message = sanitized_error(message);
    state.stage.error = Some(message.clone());
    state.notice = Some(format!(
        "{message}. The existing project and prior valid Stage scene were retained."
    ));
    persist_normalized_changes(state, before, Vec::new())
}

fn reject_stage_commit(state: &mut AppState, commit: StageCommit, message: String) -> Vec<Effect> {
    if commit.workspace_id != state.workspace_id {
        return Vec::new();
    }
    if let Some(request_id) = commit.restore_request.as_ref() {
        clear_matching_stage_restore(state, request_id);
    }
    if commit.selection_generation != state.selection.generation_token {
        return Vec::new();
    }
    let message = sanitized_error(message);
    state.stage.error = Some(message.clone());
    state.notice = Some(format!(
        "{message}. The prior valid Stage scene was retained exactly."
    ));
    state.add_activity(format!(
        "Rejected Stage replacement for {}; retained the prior valid scene",
        commit.model_name
    ));
    state.dirty = true;
    vec![Effect::Persist]
}

fn report_stage_render_failure(state: &mut AppState, message: String) -> Vec<Effect> {
    let message = sanitized_error(message);
    if state.stage.error.as_deref() == Some(message.as_str()) {
        return Vec::new();
    }
    let before = normalized_state_identity(state);
    state.stage.error = Some(message.clone());
    state.notice = Some(message);
    persist_normalized_changes(state, before, Vec::new())
}

fn persist_stage_preparation_error(state: &mut AppState, message: String) -> Vec<Effect> {
    let before = normalized_state_identity(state);
    state.stage.error = Some(message);
    persist_normalized_changes(state, before, Vec::new())
}

fn reject_runtime_command(
    state: &mut AppState,
    command: RuntimeCommand,
    message: String,
) -> Vec<Effect> {
    if runtime_command_workspace(&command).is_some_and(|workspace| workspace != &state.workspace_id)
    {
        return Vec::new();
    }
    let message = sanitized_error(message);
    let mut handled = false;
    let mut persist = false;
    match command {
        RuntimeCommand::Launch { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.launch, &request_id);
            if handled {
                state.connection = ConnectionState::Offline {
                    reason: message.clone(),
                };
                persist = true;
            }
        }
        RuntimeCommand::RefreshRuns { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.run_list, &request_id);
        }
        RuntimeCommand::CreateRun {
            request_id,
            submission_id,
            ..
        } => {
            if state.pending.submissions.get(&submission_id) == Some(&request_id) {
                handled = true;
                state.pending.submissions.remove(&submission_id);
                state
                    .project
                    .runs
                    .retain(|run| run.submission_id.as_ref() != Some(&submission_id));
                if state.forge.active_submission.as_ref() == Some(&submission_id) {
                    state.forge.active_submission = None;
                }
                restore_retry_snapshot_rollback(state, &submission_id);
                persist = true;
            }
        }
        RuntimeCommand::RestoreHistory {
            request_id,
            submission_id,
            ..
        }
        | RuntimeCommand::RefineRun {
            request_id,
            submission_id,
            ..
        } => {
            if state.pending.submissions.get(&submission_id) == Some(&request_id) {
                handled = true;
                state.pending.submissions.remove(&submission_id);
                state
                    .project
                    .runs
                    .retain(|run| run.submission_id.as_ref() != Some(&submission_id));
                if state.forge.active_submission.as_ref() == Some(&submission_id) {
                    state.forge.active_submission = None;
                }
                persist = true;
            }
        }
        RuntimeCommand::StopWatching { .. } => {}
        RuntimeCommand::WatchRun {
            request_id, run_id, ..
        } => {
            if state.pending.run_watches.get(&run_id) == Some(&request_id) {
                handled = true;
                state.pending.run_watches.remove(&run_id);
            }
        }
        RuntimeCommand::LoadProject { request_id, .. } => {
            handled = clear_matching_project_io(state, &request_id);
        }
        RuntimeCommand::SaveProject {
            request_id,
            save_revision,
            path,
            ..
        } => {
            if state.pending.project_io.as_ref() == Some(&request_id)
                && state.pending.project_save_revision == Some(save_revision)
                && state.pending.project_save_path.as_ref() == Some(&path)
            {
                handled = true;
                persist = reconcile_failed_project_save(state, &request_id);
                clear_matching_project_io(state, &request_id);
            }
        }
        RuntimeCommand::ImportLocalStl { request_id, .. }
        | RuntimeCommand::ImportLocalStls { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.local_stl, &request_id);
            if handled {
                state.stage.error = Some(message.clone());
                persist = true;
            }
        }
        RuntimeCommand::RestoreStageStl { request_id, .. }
        | RuntimeCommand::RestoreStageStls { request_id, .. } => {
            handled = clear_matching_stage_restore(state, &request_id);
            if handled {
                state.stage.error = Some(message.clone());
                persist = true;
            }
        }
        RuntimeCommand::AddAttachment { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.attachment, &request_id);
        }
        RuntimeCommand::LoadRunResources { request_id, .. } => {
            handled = resource_loading_matches(&state.evidence.run, &request_id)
                || resource_loading_matches(&state.evidence.parts, &request_id)
                || resource_loading_matches(&state.evidence.checks, &request_id)
                || resource_loading_matches(&state.evidence.report, &request_id)
                || resource_loading_matches(&state.evidence.artifacts, &request_id)
                || resource_loading_matches(&state.evidence.edit_targets, &request_id);
            if handled {
                fail_loading(&mut state.evidence.run, &request_id, &message);
                fail_loading(&mut state.evidence.parts, &request_id, &message);
                fail_loading(&mut state.evidence.checks, &request_id, &message);
                fail_loading(&mut state.evidence.report, &request_id, &message);
                fail_loading(&mut state.evidence.artifacts, &request_id, &message);
                fail_loading(&mut state.evidence.edit_targets, &request_id, &message);
                persist = true;
            }
        }
        RuntimeCommand::LoadHistory { request_id, .. } => {
            handled = resource_loading_matches(&state.evidence.history, &request_id);
            if handled {
                fail_loading(&mut state.evidence.history, &request_id, &message);
                persist = true;
            }
        }
        RuntimeCommand::CreateHistoryBranch { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.history_branch, &request_id);
        }
        RuntimeCommand::InspectHistoryCommit { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.history_commit, &request_id);
        }
        RuntimeCommand::CompareHistory { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.history_compare, &request_id);
        }
        RuntimeCommand::PreviewHistoryMerge { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.history_merge, &request_id);
        }
        RuntimeCommand::LoadAssistantCapabilities { request_id, .. } => {
            handled =
                clear_matching_request(&mut state.pending.assistant_capabilities, &request_id);
            if handled {
                state.chat.capability = ResourceState::Failed(message.clone());
                persist = true;
            }
        }
        RuntimeCommand::SendAssistant { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.assistant_start, &request_id);
            if handled {
                state.pending.assistant_draft = None;
                let message_id = request_id.to_string();
                state
                    .chat
                    .messages
                    .retain(|chat_message| chat_message.message_id != message_id);
                persist = true;
            }
        }
        RuntimeCommand::PrepareAssistantArtifact {
            turn_id,
            sequence,
            metadata,
            ..
        } => {
            let artifact_id = assistant_artifact_id(&metadata);
            handled =
                record_assistant_artifact_failure(state, &turn_id, sequence, artifact_id.clone());
            if handled {
                let artifact = artifact_id.as_deref().unwrap_or("unknown artifact");
                state.add_activity(format!(
                    "Could not queue assistant artifact {artifact} for {turn_id} at sequence {sequence}: {message}"
                ));
                persist = true;
            }
        }
        RuntimeCommand::CancelAssistant { request_id, .. } => {
            handled = clear_matching_request(&mut state.pending.assistant_cancel, &request_id);
        }
        RuntimeCommand::DownloadArtifact {
            request_id,
            transfer_id,
            load_in_stage,
            ..
        } => {
            let transfer_matches = state.pending.transfers.get(&request_id) == Some(&transfer_id);
            let stage_matches =
                load_in_stage && state.pending.stage_transfer.as_ref() == Some(&transfer_id);
            handled = transfer_matches || stage_matches;
            if transfer_matches {
                state.pending.transfers.remove(&request_id);
            }
            if stage_matches {
                state.pending.stage_transfer = None;
                state.stage.error = Some(message.clone());
                persist = true;
            }
        }
        RuntimeCommand::DownloadPackage {
            request_id,
            transfer_id,
            ..
        } => {
            let transfer_matches = state.pending.transfers.get(&request_id) == Some(&transfer_id);
            let package_matches = matches!(state.evidence.package, ResourceState::Loading(ref active) if active == &request_id);
            handled = transfer_matches || package_matches;
            if transfer_matches {
                state.pending.transfers.remove(&request_id);
            }
            if package_matches {
                state.evidence.package = ResourceState::Failed(message.clone());
                persist = true;
            }
        }
        RuntimeCommand::Shutdown => return Vec::new(),
    }
    if !handled {
        return Vec::new();
    }
    state.notice = Some(message.clone());
    if persist {
        state.add_activity(format!(
            "Background command was rejected before execution: {message}"
        ));
        state.dirty = true;
        vec![Effect::Persist]
    } else {
        Vec::new()
    }
}

fn runtime_command_workspace(command: &RuntimeCommand) -> Option<&crate::ids::WorkspaceId> {
    match command {
        RuntimeCommand::Launch { workspace_id, .. }
        | RuntimeCommand::RefreshRuns { workspace_id, .. }
        | RuntimeCommand::CreateRun { workspace_id, .. }
        | RuntimeCommand::StopWatching { workspace_id, .. }
        | RuntimeCommand::WatchRun { workspace_id, .. }
        | RuntimeCommand::LoadProject { workspace_id, .. }
        | RuntimeCommand::SaveProject { workspace_id, .. }
        | RuntimeCommand::ImportLocalStl { workspace_id, .. }
        | RuntimeCommand::ImportLocalStls { workspace_id, .. }
        | RuntimeCommand::RestoreStageStl { workspace_id, .. }
        | RuntimeCommand::RestoreStageStls { workspace_id, .. }
        | RuntimeCommand::AddAttachment { workspace_id, .. }
        | RuntimeCommand::LoadRunResources { workspace_id, .. }
        | RuntimeCommand::LoadHistory { workspace_id, .. }
        | RuntimeCommand::CreateHistoryBranch { workspace_id, .. }
        | RuntimeCommand::InspectHistoryCommit { workspace_id, .. }
        | RuntimeCommand::CompareHistory { workspace_id, .. }
        | RuntimeCommand::PreviewHistoryMerge { workspace_id, .. }
        | RuntimeCommand::RestoreHistory { workspace_id, .. }
        | RuntimeCommand::RefineRun { workspace_id, .. }
        | RuntimeCommand::LoadAssistantCapabilities { workspace_id, .. }
        | RuntimeCommand::SendAssistant { workspace_id, .. }
        | RuntimeCommand::PrepareAssistantArtifact { workspace_id, .. }
        | RuntimeCommand::CancelAssistant { workspace_id, .. }
        | RuntimeCommand::DownloadArtifact { workspace_id, .. }
        | RuntimeCommand::DownloadPackage { workspace_id, .. } => Some(workspace_id),
        RuntimeCommand::Shutdown => None,
    }
}

fn apply_stage_viewport_snapshot(
    state: &mut AppState,
    snapshot: StageViewportSnapshot,
) -> Vec<Effect> {
    if state.pending.stage_restore.is_some()
        || snapshot.mesh_count != state.stage.mesh_count
        || snapshot.triangle_count != state.stage.triangle_count
    {
        return Vec::new();
    }
    let selected_object = snapshot.selected_mesh_index.and_then(|index| {
        state
            .stage
            .objects
            .get(index)
            .map(|object| object.object_id.clone())
    });
    let changed = state.stage.camera != snapshot.camera
        || state.stage.wireframe != snapshot.wireframe
        || state.stage.selected_object != selected_object;
    if !changed {
        return Vec::new();
    }
    state.stage.camera = snapshot.camera;
    state.stage.wireframe = snapshot.wireframe;
    state.stage.selected_object = selected_object;
    state.dirty = true;
    vec![Effect::Persist]
}

fn apply_runtime_event(state: &mut AppState, event: RuntimeEvent) -> Vec<Effect> {
    match event {
        RuntimeEvent::Connection {
            workspace_id,
            request_id,
            state: connection,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.launch.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.connection = connection;
            if matches!(state.connection, ConnectionState::Ready { .. }) {
                let capabilities_request = RequestId::new();
                state.pending.assistant_capabilities = Some(capabilities_request.clone());
                state.chat.capability =
                    crate::model::ResourceState::Loading(capabilities_request.clone());
                return vec![Effect::Runtime(RuntimeCommand::LoadAssistantCapabilities {
                    workspace_id: state.workspace_id.clone(),
                    request_id: capabilities_request,
                })];
            }
        }
        RuntimeEvent::RunsLoaded {
            workspace_id,
            request_id,
            mut runs,
        } => {
            let before = normalized_state_identity(state);
            let matches_launch = state.pending.launch.as_ref() == Some(&request_id);
            let matches_refresh = state.pending.run_list.as_ref() == Some(&request_id);
            if workspace_id != state.workspace_id || (!matches_launch && !matches_refresh) {
                return Vec::new();
            }
            let mut protected_runs = state
                .project
                .runs
                .iter()
                .filter(|run| {
                    run.local_only
                        || run.submission_id.as_ref().is_some_and(|submission_id| {
                            state.pending.submissions.contains_key(submission_id)
                        })
                })
                .cloned()
                .collect::<Vec<_>>();
            let mut seen_server_runs = std::collections::BTreeSet::new();
            runs.retain(|run| seen_server_runs.insert(run.run_id.clone()));
            for protected in &protected_runs {
                let Some(submission_id) = protected
                    .submission_id
                    .as_ref()
                    .filter(|submission_id| state.pending.submissions.contains_key(*submission_id))
                else {
                    continue;
                };
                if let Some(server_run) = runs.iter_mut().find(|run| {
                    run.run_id == protected.run_id
                        || run.submission_id.as_ref() == Some(submission_id)
                }) {
                    server_run.submission_id = Some(submission_id.clone());
                }
            }
            let protected_run_ids = protected_runs
                .iter()
                .map(|run| run.run_id.clone())
                .collect::<std::collections::BTreeSet<_>>();
            let protected_submission_ids = protected_runs
                .iter()
                .filter_map(|run| run.submission_id.clone())
                .collect::<std::collections::BTreeSet<_>>();
            let server_run_ids = runs
                .iter()
                .map(|run| run.run_id.clone())
                .collect::<std::collections::BTreeSet<_>>();
            let server_submission_ids = runs
                .iter()
                .filter_map(|run| run.submission_id.clone())
                .collect::<std::collections::BTreeSet<_>>();
            protected_runs.retain(|protected| {
                !server_run_ids.contains(&protected.run_id)
                    && protected
                        .submission_id
                        .as_ref()
                        .is_none_or(|submission_id| !server_submission_ids.contains(submission_id))
            });
            protected_runs.truncate(crate::validation::MAX_PROJECT_RUNS);
            let server_capacity =
                crate::validation::MAX_PROJECT_RUNS.saturating_sub(protected_runs.len());
            let is_priority = |run: &RunNode| {
                protected_run_ids.contains(&run.run_id)
                    || run.submission_id.as_ref().is_some_and(|submission_id| {
                        protected_submission_ids.contains(submission_id)
                    })
            };
            let priority_count = runs.iter().filter(|run| is_priority(run)).count();
            let mut priority_budget = priority_count.min(server_capacity);
            let mut filler_budget = server_capacity.saturating_sub(priority_budget);
            state.project.runs = runs
                .into_iter()
                .filter(|run| {
                    if is_priority(run) {
                        let keep = priority_budget > 0;
                        priority_budget = priority_budget.saturating_sub(1);
                        keep
                    } else {
                        let keep = filler_budget > 0;
                        filler_budget = filler_budget.saturating_sub(1);
                        keep
                    }
                })
                .collect();
            state.project.runs.extend(protected_runs);
            if matches_launch {
                state.pending.launch = None;
            }
            if matches_refresh {
                state.pending.run_list = None;
            }
            let prior_selection = state.selection.generation_token;
            reconcile_selection(state);
            if state.selection.generation_token != prior_selection
                && let Some(request_id) = state.pending.stage_restore.clone()
            {
                clear_matching_stage_restore(state, &request_id);
            }
            let mut effects = load_selected_resources(state);
            effects.extend(watch_selected_run(state));
            if state.selection.generation_token != prior_selection {
                effects.insert(0, Effect::InvalidateStage);
            }
            return persist_normalized_changes(state, before, effects);
        }
        RuntimeEvent::RunAccepted {
            workspace_id,
            request_id,
            submission_id,
            run_id,
        } => {
            if !matching_submission(state, &workspace_id, &request_id, &submission_id) {
                return Vec::new();
            }
            state
                .pending
                .retry_snapshot_rollbacks
                .remove(&submission_id);
            let pending_index = state
                .project
                .runs
                .iter()
                .position(|run| run.submission_id.as_ref() == Some(&submission_id));
            let accepted_index = state
                .project
                .runs
                .iter()
                .position(|run| run.run_id == run_id);
            match (pending_index, accepted_index) {
                (Some(pending_index), Some(accepted_index)) if pending_index != accepted_index => {
                    state.project.runs.remove(pending_index);
                    let accepted_index = if accepted_index > pending_index {
                        accepted_index - 1
                    } else {
                        accepted_index
                    };
                    state.project.runs[accepted_index].submission_id = Some(submission_id.clone());
                }
                (Some(pending_index), None) => {
                    let pending = &mut state.project.runs[pending_index];
                    pending.run_id.clone_from(&run_id);
                    pending.truth = RunTruth::Accepted;
                }
                (Some(accepted_index), Some(_)) | (None, Some(accepted_index)) => {
                    state.project.runs[accepted_index].submission_id = Some(submission_id.clone());
                }
                (None, None) => {
                    if !make_room_for_authoritative_run(state) {
                        state.notice = Some(
                            "The accepted server run could not be represented within the project run bound"
                                .to_owned(),
                        );
                        return Vec::new();
                    }
                    let title = state
                        .forge
                        .retry_snapshot
                        .as_ref()
                        .map(|snapshot| snapshot.text.clone())
                        .unwrap_or_else(|| format!("Accepted run {run_id}"));
                    state.project.runs.push(RunNode {
                        run_id: run_id.clone(),
                        submission_id: Some(submission_id.clone()),
                        generation: None,
                        parent_run_id: None,
                        title,
                        truth: RunTruth::Accepted,
                        local_only: false,
                        created_at_ms: now_ms(),
                    });
                }
            }
            clear_selection_pending(state);
            clear_selection_resources(state);
            if let Some(request_id) = state.pending.stage_restore.clone() {
                clear_matching_stage_restore(state, &request_id);
            }
            let accepted_generation = state
                .project
                .runs
                .iter()
                .find(|run| run.run_id == run_id)
                .and_then(|run| run.generation.clone());
            state.project.selected_run_id = Some(run_id.clone());
            state
                .selection
                .select_run(Some(run_id.clone()), accepted_generation);
            if state.forge.active_submission.as_ref() == Some(&submission_id)
                && state
                    .forge
                    .retry_snapshot
                    .as_ref()
                    .is_some_and(|snapshot| snapshot.text == state.forge.draft.trim())
            {
                state.forge.draft.clear();
                state.forge.attachments.clear();
            }
            state.add_activity(format!("Backend accepted run {run_id}"));
            state.dirty = true;
            return vec![Effect::InvalidateStage, Effect::Persist];
        }
        RuntimeEvent::RunStatus {
            workspace_id,
            request_id,
            submission_id,
            run_id,
            generation,
            truth,
            detail,
        } => {
            if workspace_id != state.workspace_id {
                return Vec::new();
            }
            match submission_id.as_ref() {
                Some(submission_id)
                    if !matching_submission(state, &workspace_id, &request_id, submission_id) =>
                {
                    return Vec::new();
                }
                None if state.pending.run_watches.get(&run_id) != Some(&request_id) => {
                    return Vec::new();
                }
                Some(_) | None => {}
            }
            let before = normalized_state_identity(state);
            let watching_stopped = truth == RunTruth::WatchingStopped;
            let completes_local_tracking = watching_stopped || !truth.is_remotely_active();
            let preserves_generation = watching_stopped && generation.is_none();
            let selected_generation_changed = !preserves_generation
                && state.selection.run_id.as_deref() == Some(run_id.as_str())
                && state.selection.generation != generation;
            let terminal_detail = completes_local_tracking
                .then_some(detail)
                .flatten()
                .map(sanitized_error);
            if let Some(run) = state
                .project
                .runs
                .iter_mut()
                .find(|run| run.run_id == run_id)
            {
                if !preserves_generation {
                    run.generation.clone_from(&generation);
                }
                run.truth = truth.clone();
            }
            if selected_generation_changed {
                clear_selection_pending(state);
                clear_selection_resources(state);
                if let Some(request_id) = state.pending.stage_restore.clone() {
                    clear_matching_stage_restore(state, &request_id);
                }
                state
                    .selection
                    .select_run(Some(run_id.clone()), generation.clone());
            }
            if completes_local_tracking {
                state.pending.run_watches.remove(&run_id);
                if let Some(submission_id) = submission_id {
                    state.pending.submissions.remove(&submission_id);
                    if state.forge.active_submission.as_ref() == Some(&submission_id) {
                        state.forge.active_submission = None;
                    }
                }
            }
            if let Some(detail) = terminal_detail {
                state.notice = Some(detail.clone());
                state.add_activity(format!("Run {run_id} reached {}: {detail}", truth.label()));
            }
            let mut effects = Vec::new();
            if selected_generation_changed {
                effects.insert(0, Effect::InvalidateStage);
            }
            if !watching_stopped
                && !truth.is_remotely_active()
                && state.selection.run_id.as_deref() == Some(run_id.as_str())
            {
                effects.extend(load_selected_resources(state));
            }
            return persist_normalized_changes(state, before, effects);
        }
        RuntimeEvent::WatchStopped {
            workspace_id,
            run_id,
            was_active: _,
        } => {
            if workspace_id != state.workspace_id {
                return Vec::new();
            }
            state.pending.run_watches.remove(&run_id);
        }
        RuntimeEvent::Failed {
            workspace_id,
            request_id,
            submission_id,
            operation,
            message,
        } => {
            if workspace_id != state.workspace_id {
                return Vec::new();
            }
            let watched_run_id =
                state
                    .pending
                    .run_watches
                    .iter()
                    .find_map(|(run_id, pending_request)| {
                        (pending_request == &request_id).then(|| run_id.clone())
                    });
            let recognized = submission_id.as_ref().is_some_and(|submission_id| {
                matching_submission(state, &workspace_id, &request_id, submission_id)
            }) || state.pending.launch.as_ref() == Some(&request_id)
                || state.pending.run_list.as_ref() == Some(&request_id)
                || state.pending.project_io.as_ref() == Some(&request_id)
                || state.pending.local_stl.as_ref() == Some(&request_id)
                || state.pending.stage_restore.as_ref() == Some(&request_id)
                || state.pending.attachment.as_ref() == Some(&request_id)
                || state.pending.assistant_capabilities.as_ref() == Some(&request_id)
                || state.pending.assistant_start.as_ref() == Some(&request_id)
                || state.pending.assistant_cancel.as_ref() == Some(&request_id)
                || state.pending.history_branch.as_ref() == Some(&request_id)
                || state.pending.history_commit.as_ref() == Some(&request_id)
                || state.pending.history_compare.as_ref() == Some(&request_id)
                || state.pending.history_merge.as_ref() == Some(&request_id)
                || state.pending.transfers.contains_key(&request_id)
                || resource_loading_matches(&state.evidence.run, &request_id)
                || resource_loading_matches(&state.evidence.parts, &request_id)
                || resource_loading_matches(&state.evidence.checks, &request_id)
                || resource_loading_matches(&state.evidence.report, &request_id)
                || resource_loading_matches(&state.evidence.artifacts, &request_id)
                || resource_loading_matches(&state.evidence.package, &request_id)
                || resource_loading_matches(&state.evidence.edit_targets, &request_id)
                || resource_loading_matches(&state.evidence.history, &request_id)
                || resource_loading_matches(&state.chat.capability, &request_id)
                || watched_run_id.is_some();
            if !recognized {
                return Vec::new();
            }
            let before = normalized_state_identity(state);
            let save_failure = state.pending.project_io.as_ref() == Some(&request_id)
                && state.pending.project_save_revision.is_some();
            let message = sanitized_error(message);
            if let Some(run_id) = watched_run_id {
                state.pending.run_watches.remove(&run_id);
                if let Some(run) = state
                    .project
                    .runs
                    .iter_mut()
                    .find(|run| run.run_id == run_id)
                {
                    run.truth = RunTruth::WatchingStopped;
                }
                state.notice = Some(format!(
                    "{operation}: {message}. Watching stopped locally; the server may continue."
                ));
                state.add_activity(format!(
                    "Lost the watcher for {run_id}; the server may continue"
                ));
                state.dirty = true;
                return vec![Effect::Persist];
            }
            state.notice = Some(format!("{operation}: {message}"));
            if state.pending.launch.as_ref() == Some(&request_id) {
                state.pending.launch = None;
                state.connection = ConnectionState::Offline {
                    reason: message.clone(),
                };
            }
            if state.pending.run_list.as_ref() == Some(&request_id) {
                state.pending.run_list = None;
            }
            if state.pending.project_io.as_ref() == Some(&request_id) {
                reconcile_failed_project_save(state, &request_id);
                clear_matching_project_io(state, &request_id);
            }
            if state.pending.local_stl.as_ref() == Some(&request_id) {
                state.pending.local_stl = None;
                state.stage.error = Some(message.clone());
            }
            if state.pending.stage_restore.as_ref() == Some(&request_id) {
                clear_matching_stage_restore(state, &request_id);
                state.stage.error = Some(message.clone());
            }
            if state.pending.attachment.as_ref() == Some(&request_id) {
                state.pending.attachment = None;
            }
            if state.pending.assistant_capabilities.as_ref() == Some(&request_id) {
                state.pending.assistant_capabilities = None;
            }
            fail_loading(&mut state.chat.capability, &request_id, &message);
            if state.pending.assistant_start.as_ref() == Some(&request_id) {
                state.pending.assistant_start = None;
                state.pending.assistant_draft = None;
                if let Some(chat_message) = state
                    .chat
                    .messages
                    .iter_mut()
                    .rev()
                    .find(|message| message.message_id == request_id.to_string())
                {
                    chat_message.status = crate::model::MessageStatus::Failed(message.clone());
                }
            }
            if state.pending.assistant_cancel.as_ref() == Some(&request_id) {
                state.pending.assistant_cancel = None;
            }
            if let Some(transfer_id) = state.pending.transfers.remove(&request_id)
                && state.pending.stage_transfer.as_ref() == Some(&transfer_id)
            {
                state.pending.stage_transfer = None;
                state.stage.error = Some(message.clone());
            }
            for pending in [
                &mut state.pending.history_branch,
                &mut state.pending.history_commit,
                &mut state.pending.history_compare,
                &mut state.pending.history_merge,
            ] {
                if pending.as_ref() == Some(&request_id) {
                    *pending = None;
                }
            }
            fail_loading(&mut state.evidence.run, &request_id, &message);
            fail_loading(&mut state.evidence.parts, &request_id, &message);
            fail_loading(&mut state.evidence.checks, &request_id, &message);
            fail_loading(&mut state.evidence.report, &request_id, &message);
            fail_loading(&mut state.evidence.artifacts, &request_id, &message);
            fail_loading(&mut state.evidence.package, &request_id, &message);
            fail_loading(&mut state.evidence.edit_targets, &request_id, &message);
            fail_loading(&mut state.evidence.history, &request_id, &message);
            if let Some(submission_id) = submission_id {
                if let Some(run) = state
                    .project
                    .runs
                    .iter_mut()
                    .find(|run| run.submission_id.as_ref() == Some(&submission_id))
                {
                    run.truth = RunTruth::Failed;
                }
                state.pending.submissions.remove(&submission_id);
                restore_retry_snapshot_rollback(state, &submission_id);
                if state.forge.active_submission.as_ref() == Some(&submission_id) {
                    state.forge.active_submission = None;
                }
            }
            let mut effects = persist_normalized_changes(state, before, Vec::new());
            if save_failure
                && state.dirty
                && !effects
                    .iter()
                    .any(|effect| matches!(effect, Effect::Persist))
            {
                effects.push(Effect::Persist);
            }
            return effects;
        }
        RuntimeEvent::ProjectLoaded {
            workspace_id,
            request_id,
            state: loaded,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.project_io.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            let Some(transition) = state
                .pending
                .project_transition
                .as_mut()
                .filter(|transition| {
                    transition.project_io.as_ref() == Some(&request_id) && !transition.clear_queued
                })
            else {
                return Vec::new();
            };
            transition.clear_queued = true;
            let transition_id = transition.transition_id.clone();
            // Loading is complete; retain only the transition token while the clear/apply phase
            // owns the project. This makes duplicate success and late load failures stale.
            state.pending.project_io = None;
            return vec![Effect::StageClear(
                crate::viewport::StageClearCommit::open_project(state, loaded, transition_id),
            )];
        }
        RuntimeEvent::ProjectSaved {
            workspace_id,
            request_id,
            save_revision,
            path,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.project_io.as_ref() != Some(&request_id)
                || state.pending.project_save_revision != Some(save_revision)
                || state.pending.project_save_path.as_ref() != Some(&path)
            {
                return Vec::new();
            }
            let current_snapshot =
                serde_json::to_value(crate::persistence::state_for_persistence(state, &path)).ok();
            let saved_unchanged = state.pending.project_save_snapshot.is_some()
                && state.pending.project_save_snapshot == current_snapshot;
            clear_matching_project_io(state, &request_id);
            state.project.manifest_path = Some(path);
            state.dirty = !saved_unchanged;
        }
        RuntimeEvent::LocalStlPrepared {
            workspace_id,
            request_id,
            selection_generation,
            path,
            display_name,
            triangle_count,
            prepared_mesh,
            replacement_token,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.local_stl.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.local_stl = None;
            if selection_generation != state.selection.generation_token {
                return Vec::new();
            }
            let Some(token) = replacement_token else {
                return persist_stage_preparation_error(
                    state,
                    "The CAD viewport was unavailable when local STL preparation began".to_owned(),
                );
            };
            let run_id = format!("local-{}", request_id.as_str());
            let generation = format!("local-ver-{}", request_id.as_str());
            let object = StageObject {
                object_id: format!("local:{}:0", request_id.as_str()),
                display_name: display_name.clone(),
                triangle_count,
                source_path: path,
            };
            let local_run = RunNode {
                run_id: run_id.clone(),
                submission_id: None,
                generation: Some(generation.clone()),
                parent_run_id: None,
                title: display_name.clone(),
                truth: RunTruth::FinishedWithoutPass,
                local_only: true,
                created_at_ms: now_ms(),
            };
            return vec![Effect::StagePrepared(PreparedStageReplacement {
                token,
                meshes: vec![prepared_mesh],
                camera_policy: StageCameraPolicy::Fit,
                commit: StageCommit {
                    workspace_id,
                    selection_generation,
                    source_run_id: Some(run_id),
                    source_generation: Some(generation),
                    model_name: display_name,
                    objects: vec![object],
                    local_run: Some(local_run),
                    restore_request: None,
                    desired_selected_object: None,
                    activity: "Imported a local STL without backend work".to_owned(),
                },
            })];
        }
        RuntimeEvent::LocalStlsPrepared {
            workspace_id,
            request_id,
            selection_generation,
            paths,
            display_names,
            triangle_counts,
            prepared_meshes,
            replacement_token,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.local_stl.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.local_stl = None;
            if selection_generation != state.selection.generation_token {
                return Vec::new();
            }
            let Some(token) = replacement_token else {
                return persist_stage_preparation_error(
                    state,
                    "The CAD viewport was unavailable when the STL batch preparation began"
                        .to_owned(),
                );
            };
            if paths.is_empty()
                || paths.len() != display_names.len()
                || paths.len() != triangle_counts.len()
                || paths.len() != prepared_meshes.len()
            {
                return persist_stage_preparation_error(
                    state,
                    "The prepared STL batch was internally inconsistent".to_owned(),
                );
            }
            let run_id = format!("local-{}", request_id.as_str());
            let generation = format!("local-ver-{}", request_id.as_str());
            let model_name = if display_names.len() == 1 {
                display_names[0].clone()
            } else {
                format!("{} local STL parts", display_names.len())
            };
            let objects = paths
                .into_iter()
                .zip(display_names)
                .zip(triangle_counts)
                .enumerate()
                .map(
                    |(index, ((source_path, display_name), triangle_count))| StageObject {
                        object_id: format!("local:{}:{index}", request_id.as_str()),
                        display_name,
                        triangle_count,
                        source_path,
                    },
                )
                .collect::<Vec<_>>();
            let local_run = RunNode {
                run_id: run_id.clone(),
                submission_id: None,
                generation: Some(generation.clone()),
                parent_run_id: None,
                title: model_name.clone(),
                truth: RunTruth::FinishedWithoutPass,
                local_only: true,
                created_at_ms: now_ms(),
            };
            return vec![Effect::StagePrepared(PreparedStageReplacement {
                token,
                meshes: prepared_meshes,
                camera_policy: StageCameraPolicy::Fit,
                commit: StageCommit {
                    workspace_id,
                    selection_generation,
                    source_run_id: Some(run_id),
                    source_generation: Some(generation),
                    model_name,
                    objects,
                    local_run: Some(local_run),
                    restore_request: None,
                    desired_selected_object: None,
                    activity: "Imported a transactional local STL batch without backend work"
                        .to_owned(),
                },
            })];
        }
        RuntimeEvent::RestoredStlPrepared {
            workspace_id,
            request_id,
            selection_generation,
            path,
            display_name,
            triangle_count,
            prepared_mesh,
            replacement_token,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.stage_restore.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            if selection_generation != state.selection.generation_token {
                clear_matching_stage_restore(state, &request_id);
                return Vec::new();
            }
            let Some(token) = replacement_token else {
                clear_matching_stage_restore(state, &request_id);
                return persist_stage_preparation_error(
                    state,
                    "The CAD viewport was unavailable during project restore".to_owned(),
                );
            };
            let saved_objects = std::mem::take(&mut state.pending.stage_restore_objects);
            let objects = vec![StageObject {
                object_id: saved_objects
                    .first()
                    .map(|object| object.object_id.clone())
                    .unwrap_or_else(|| "restored:0".to_owned()),
                display_name: display_name.clone(),
                triangle_count,
                source_path: path,
            }];
            let model_name = state
                .pending
                .stage_restore_model_name
                .clone()
                .unwrap_or(display_name);
            return vec![Effect::StagePrepared(PreparedStageReplacement {
                token,
                meshes: vec![prepared_mesh],
                camera_policy: StageCameraPolicy::Explicit(state.stage.camera.clone()),
                commit: StageCommit {
                    workspace_id,
                    selection_generation,
                    source_run_id: state.stage.source_run_id.clone(),
                    source_generation: state.stage.source_generation.clone(),
                    model_name,
                    objects,
                    local_run: None,
                    restore_request: Some(request_id),
                    desired_selected_object: state.pending.stage_restore_selected_object.clone(),
                    activity: "Restored saved Stage geometry through the GPU transaction"
                        .to_owned(),
                },
            })];
        }
        RuntimeEvent::RestoredStlsPrepared {
            workspace_id,
            request_id,
            selection_generation,
            paths,
            display_names,
            triangle_counts,
            prepared_meshes,
            replacement_token,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.stage_restore.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            if selection_generation != state.selection.generation_token {
                clear_matching_stage_restore(state, &request_id);
                return Vec::new();
            }
            let Some(token) = replacement_token else {
                clear_matching_stage_restore(state, &request_id);
                return persist_stage_preparation_error(
                    state,
                    "The CAD viewport was unavailable during project restore".to_owned(),
                );
            };
            if paths.is_empty()
                || paths.len() != display_names.len()
                || paths.len() != triangle_counts.len()
                || paths.len() != prepared_meshes.len()
            {
                clear_matching_stage_restore(state, &request_id);
                return persist_stage_preparation_error(
                    state,
                    "The restored STL batch was internally inconsistent".to_owned(),
                );
            }
            let saved_objects = std::mem::take(&mut state.pending.stage_restore_objects);
            let objects = paths
                .into_iter()
                .zip(display_names)
                .zip(triangle_counts)
                .enumerate()
                .map(
                    |(index, ((source_path, display_name), triangle_count))| StageObject {
                        object_id: saved_objects
                            .get(index)
                            .map(|object| object.object_id.clone())
                            .unwrap_or_else(|| format!("restored:{index}")),
                        display_name,
                        triangle_count,
                        source_path,
                    },
                )
                .collect::<Vec<_>>();
            let model_name = state
                .pending
                .stage_restore_model_name
                .clone()
                .unwrap_or_else(|| format!("{} restored STL parts", objects.len()));
            return vec![Effect::StagePrepared(PreparedStageReplacement {
                token,
                meshes: prepared_meshes,
                camera_policy: StageCameraPolicy::Explicit(state.stage.camera.clone()),
                commit: StageCommit {
                    workspace_id,
                    selection_generation,
                    source_run_id: state.stage.source_run_id.clone(),
                    source_generation: state.stage.source_generation.clone(),
                    model_name,
                    objects,
                    local_run: None,
                    restore_request: Some(request_id),
                    desired_selected_object: state.pending.stage_restore_selected_object.clone(),
                    activity: "Restored a saved multi-mesh Stage through one GPU transaction"
                        .to_owned(),
                },
            })];
        }
        RuntimeEvent::AttachmentPrepared {
            workspace_id,
            request_id,
            attachment,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.attachment.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.attachment = None;
            if state
                .forge
                .attachments
                .iter()
                .any(|existing| existing.sha256 == attachment.sha256)
            {
                state.notice = Some("That attachment is already included.".to_owned());
                return Vec::new();
            }
            let aggregate = state
                .forge
                .attachments
                .iter()
                .map(|item| item.size_bytes)
                .sum::<u64>()
                .saturating_add(attachment.size_bytes);
            if aggregate > crate::validation::MAX_ATTACHMENT_BATCH_BYTES {
                state.notice = Some(format!(
                    "Attachments exceed the {} MiB turn limit.",
                    crate::validation::MAX_ATTACHMENT_BATCH_BYTES / 1024 / 1024
                ));
                return Vec::new();
            }
            state.forge.attachments.push(attachment);
            state.dirty = true;
            return vec![Effect::Persist];
        }
        RuntimeEvent::RunResourcesLoaded {
            workspace_id,
            request_id,
            selection_generation,
            run_id,
            generation,
            run,
            parts,
            checks,
            report,
            artifacts,
            edit_targets,
        } => {
            let before = normalized_state_identity(state);
            if !current_selection(
                state,
                &workspace_id,
                selection_generation,
                &run_id,
                Some(&generation),
            ) || !matches!(
                &state.evidence.run,
                crate::model::ResourceState::Loading(active) if active == &request_id
            ) {
                return Vec::new();
            }
            state.evidence.run = run;
            state.evidence.parts = parts;
            state.evidence.checks = checks;
            state.evidence.report = report;
            state.evidence.artifacts = artifacts;
            state.evidence.edit_targets = edit_targets;
            return persist_normalized_changes(state, before, Vec::new());
        }
        RuntimeEvent::HistoryLoaded {
            workspace_id,
            request_id,
            selection_generation,
            run_id,
            generation,
            history,
        } => {
            let before = normalized_state_identity(state);
            if !current_selection(
                state,
                &workspace_id,
                selection_generation,
                &run_id,
                Some(&generation),
            ) || !matches!(
                &state.evidence.history,
                crate::model::ResourceState::Loading(active) if active == &request_id
            ) {
                return Vec::new();
            }
            state.evidence.history = history;
            return persist_normalized_changes(state, before, Vec::new());
        }
        RuntimeEvent::HistoryBranchCreated {
            workspace_id,
            request_id,
            selection_generation,
            run_id,
            branch,
        } => {
            let before = normalized_state_identity(state);
            if !current_selection(state, &workspace_id, selection_generation, &run_id, None)
                || state.pending.history_branch.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.history_branch = None;
            if let crate::model::ResourceState::Ready(history) = &mut state.evidence.history
                && !history.branches.iter().any(|item| item.name == branch.name)
            {
                history.branches.push(branch);
            }
            return persist_normalized_changes(state, before, Vec::new());
        }
        RuntimeEvent::HistoryCommitLoaded {
            workspace_id,
            request_id,
            selection_generation,
            run_id,
            commit,
        } => {
            let before = normalized_state_identity(state);
            if !current_selection(state, &workspace_id, selection_generation, &run_id, None)
                || state.pending.history_commit.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.history_commit = None;
            if let crate::model::ResourceState::Ready(history) = &mut state.evidence.history {
                history.selected_commit = Some(commit);
            }
            return persist_normalized_changes(state, before, Vec::new());
        }
        RuntimeEvent::HistoryComparisonLoaded {
            workspace_id,
            request_id,
            selection_generation,
            run_id,
            comparison,
        } => {
            let before = normalized_state_identity(state);
            if !current_selection(state, &workspace_id, selection_generation, &run_id, None)
                || state.pending.history_compare.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.history_compare = None;
            if let crate::model::ResourceState::Ready(history) = &mut state.evidence.history {
                history.comparison = Some(comparison);
            }
            return persist_normalized_changes(state, before, Vec::new());
        }
        RuntimeEvent::HistoryMergePreviewLoaded {
            workspace_id,
            request_id,
            selection_generation,
            run_id,
            preview,
        } => {
            let before = normalized_state_identity(state);
            if !current_selection(state, &workspace_id, selection_generation, &run_id, None)
                || state.pending.history_merge.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.history_merge = None;
            if let crate::model::ResourceState::Ready(history) = &mut state.evidence.history {
                history.requires_regeneration = preview
                    .get("requires_regeneration")
                    .and_then(serde_json::Value::as_bool)
                    .unwrap_or(history.requires_regeneration);
                history.merge_preview = Some(preview);
            }
            return persist_normalized_changes(state, before, Vec::new());
        }
        RuntimeEvent::AssistantCapabilitiesLoaded {
            workspace_id,
            request_id,
            capability,
        } => {
            let before = normalized_state_identity(state);
            if workspace_id != state.workspace_id
                || state.pending.assistant_capabilities.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.assistant_capabilities = None;
            state.chat.capability = capability;
            return persist_normalized_changes(state, before, Vec::new());
        }
        RuntimeEvent::AssistantTurnStarted {
            workspace_id,
            request_id,
            turn_id,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.assistant_start.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.assistant_start = None;
            if state
                .pending
                .assistant_draft
                .as_deref()
                .is_some_and(|draft| state.chat.draft.trim() == draft)
            {
                state.chat.draft.clear();
            }
            state.pending.assistant_draft = None;
            state.chat.active_turn = Some(turn_id.clone());
            state.chat.last_sequence = 0;
            state.chat.search_allowed_for_next_turn = false;
            if let Some(message) = state
                .chat
                .messages
                .iter_mut()
                .rev()
                .find(|message| message.message_id == request_id.to_string())
            {
                message.status = crate::model::MessageStatus::Complete;
                message.turn_id = Some(turn_id.clone());
            }
            state.chat.push_message(crate::model::ChatMessage {
                message_id: format!("assistant-{turn_id}"),
                role: crate::model::ChatRole::Assistant,
                text: String::new(),
                created_at_ms: now_ms(),
                status: crate::model::MessageStatus::Streaming,
                turn_id: Some(turn_id),
                citations: Vec::new(),
            });
            state.dirty = true;
            return vec![Effect::Persist];
        }
        RuntimeEvent::AssistantCancelAcknowledged {
            workspace_id,
            request_id,
            turn_id,
            status,
        } => {
            if workspace_id != state.workspace_id
                || state.chat.active_turn.as_ref() != Some(&turn_id)
                || state.pending.assistant_cancel.as_ref() != Some(&request_id)
            {
                return Vec::new();
            }
            state.pending.assistant_cancel = None;
            let terminal_status = match status.as_str() {
                "canceled" => Some(MessageStatus::Canceled),
                "completed" => Some(MessageStatus::Complete),
                "failed" => Some(MessageStatus::Failed("Assistant turn failed".to_owned())),
                _ => None,
            };
            if let Some(terminal_status) = terminal_status {
                if let Some(message) = state
                    .chat
                    .messages
                    .iter_mut()
                    .rev()
                    .find(|message| message.turn_id.as_ref() == Some(&turn_id))
                {
                    message.status = terminal_status;
                }
                state.chat.active_turn = None;
                state.dirty = true;
                return vec![Effect::Persist];
            } else {
                state.notice = Some(
                    "Cancellation was requested; the server may continue until terminal truth is replayed."
                        .to_owned(),
                );
            }
        }
        RuntimeEvent::AssistantArtifactAnnounced {
            workspace_id,
            turn_id,
            sequence,
            selection_generation,
            metadata,
        } => {
            if workspace_id != state.workspace_id
                || !known_assistant_turn(state, &turn_id)
                || assistant_artifact_cached(state, &turn_id, sequence)
            {
                return Vec::new();
            }
            let Some(artifact_id) = assistant_artifact_id(&metadata) else {
                return Vec::new();
            };
            if !admit_assistant_artifact(state, &turn_id, sequence, artifact_id) {
                return Vec::new();
            }
            let replaces_stage = metadata
                .get("kind")
                .and_then(serde_json::Value::as_str)
                .is_some_and(|kind| kind == "stl")
                && selection_generation == state.selection.generation_token;
            let command = RuntimeCommand::PrepareAssistantArtifact {
                workspace_id,
                turn_id,
                sequence,
                selection_generation,
                metadata,
                replacement_token: None,
            };
            if replaces_stage {
                return vec![Effect::BeginStagePreparation(command)];
            }
            return vec![Effect::Runtime(command)];
        }
        RuntimeEvent::AssistantArtifactPrepared {
            workspace_id,
            turn_id,
            sequence,
            selection_generation,
            kind,
            generation,
            path,
            display_name,
            triangle_count,
            prepared_mesh,
            size_bytes,
            sha256,
            replacement_token,
        } => {
            if workspace_id != state.workspace_id
                || !known_assistant_turn(state, &turn_id)
                || assistant_artifact_cached(state, &turn_id, sequence)
                || !complete_assistant_artifact(state, &turn_id, sequence)
            {
                return Vec::new();
            }
            let assistant_object_id = format!("assistant:{}:{sequence}", turn_id.as_str());
            state.chat.push_artifact(crate::model::AssistantArtifact {
                turn_id,
                sequence,
                kind: kind.clone(),
                generation: generation.clone(),
                path: path.clone(),
                display_name: display_name.clone(),
                size_bytes,
                sha256,
            });
            if kind == "stl" && selection_generation == state.selection.generation_token {
                match (triangle_count, prepared_mesh, replacement_token) {
                    (Some(triangle_count), Some(prepared_mesh), Some(token)) => {
                        state.dirty = true;
                        return vec![
                            Effect::Persist,
                            Effect::StagePrepared(PreparedStageReplacement {
                                token,
                                meshes: vec![prepared_mesh],
                                camera_policy: StageCameraPolicy::Fit,
                                commit: StageCommit {
                                    workspace_id,
                                    selection_generation,
                                    source_run_id: state.selection.run_id.clone(),
                                    source_generation: Some(generation),
                                    model_name: display_name.clone(),
                                    objects: vec![StageObject {
                                        object_id: assistant_object_id,
                                        display_name,
                                        triangle_count,
                                        source_path: path,
                                    }],
                                    local_run: None,
                                    restore_request: None,
                                    desired_selected_object: None,
                                    activity: "Loaded a verified assistant STL artifact".to_owned(),
                                },
                            }),
                        ];
                    }
                    _ => {
                        state.notice = Some(
                            "Verified assistant STL metadata did not include a prepared mesh and an intent-time viewport token."
                                .to_owned(),
                        );
                    }
                }
            } else if kind == "stl" {
                state.add_activity(
                    "Cached a verified assistant STL without replacing the newer Stage selection",
                );
            } else {
                state.add_activity("Cached a verified assistant STEP artifact");
            }
            state.dirty = true;
            return vec![Effect::Persist];
        }
        RuntimeEvent::AssistantArtifactFailed {
            workspace_id,
            turn_id,
            sequence,
            selection_generation,
            artifact_id,
            operation,
            message,
        } => {
            if workspace_id != state.workspace_id
                || !known_assistant_turn(state, &turn_id)
                || assistant_artifact_cached(state, &turn_id, sequence)
            {
                return Vec::new();
            }
            let artifact_id =
                artifact_id.and_then(|artifact| normalize_assistant_artifact_id(&artifact));
            if !record_assistant_artifact_failure(state, &turn_id, sequence, artifact_id.clone()) {
                return Vec::new();
            }
            let message = sanitized_error(message);
            let artifact = artifact_id.unwrap_or_else(|| format!("sequence {sequence}"));
            state.notice = Some(format!("{operation}: {message}"));
            state.add_activity(format!(
                "Assistant artifact {artifact} at sequence {sequence} (selection generation {}) failed verification: {message}",
                selection_generation.value()
            ));
            state.dirty = true;
            return vec![Effect::Persist];
        }
        RuntimeEvent::AssistantError {
            workspace_id,
            turn_id,
            selection_generation,
            operation,
            message,
            terminal,
        } => {
            if workspace_id != state.workspace_id
                || state.chat.active_turn.as_ref() != Some(&turn_id)
                || selection_generation
                    .is_some_and(|generation| generation != state.selection.generation_token)
            {
                return Vec::new();
            }
            let message = sanitized_error(message);
            state.notice = Some(format!("{operation}: {message}"));
            if terminal {
                if let Some(chat_message) = state
                    .chat
                    .messages
                    .iter_mut()
                    .rev()
                    .find(|chat_message| chat_message.turn_id.as_ref() == Some(&turn_id))
                {
                    chat_message.status = MessageStatus::Failed(message);
                }
                state.chat.active_turn = None;
                state.dirty = true;
                return vec![Effect::Persist];
            }
        }
        RuntimeEvent::ArtifactSaved {
            workspace_id,
            request_id,
            transfer_id,
            selection_generation,
            run_id,
            generation,
            name,
            output,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.transfers.get(&request_id) != Some(&transfer_id)
            {
                return Vec::new();
            }
            state.pending.transfers.remove(&request_id);
            if !current_selection(
                state,
                &workspace_id,
                selection_generation,
                &run_id,
                Some(&generation),
            ) {
                return Vec::new();
            }
            if !output.exact_bytes_preserved {
                state.notice = Some(
                    "Artifact output was rejected because exact-byte preservation was not proven."
                        .to_owned(),
                );
                return Vec::new();
            }
            if let crate::model::ResourceState::Ready(artifacts) = &mut state.evidence.artifacts
                && let Some(artifact) = artifacts.iter_mut().find(|artifact| artifact.name == name)
            {
                artifact.saved_path = Some(output.path.clone());
            }
            state.add_activity(format!(
                "Saved artifact bytes{}",
                if output.digest_verified {
                    " with authoritative SHA-256 verification"
                } else {
                    " without an advertised digest"
                }
            ));
            state.dirty = true;
            return vec![Effect::Persist];
        }
        RuntimeEvent::PackageSaved {
            workspace_id,
            request_id,
            transfer_id,
            selection_generation,
            run_id,
            generation,
            output,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.transfers.get(&request_id) != Some(&transfer_id)
            {
                return Vec::new();
            }
            state.pending.transfers.remove(&request_id);
            if !current_selection(
                state,
                &workspace_id,
                selection_generation,
                &run_id,
                Some(&generation),
            ) {
                return Vec::new();
            }
            let before = normalized_state_identity(state);
            if !matches!(
                &state.evidence.package,
                crate::model::ResourceState::Loading(active) if active == &request_id
            ) {
                return Vec::new();
            }
            if !output.exact_bytes_preserved {
                state.evidence.package = crate::model::ResourceState::Failed(
                    "Package output did not prove exact-byte preservation".to_owned(),
                );
                return persist_normalized_changes(state, before, Vec::new());
            }
            state.evidence.package = crate::model::ResourceState::Ready(output);
            state.add_activity("Saved exact package bytes; no digest was advertised");
            state.dirty = true;
            return vec![Effect::Persist];
        }
        RuntimeEvent::RemoteStlPrepared {
            workspace_id,
            request_id,
            transfer_id,
            selection_generation,
            run_id,
            generation,
            path,
            display_name,
            triangle_count,
            prepared_mesh,
            digest_verified,
            replacement_token,
        } => {
            if workspace_id != state.workspace_id
                || state.pending.transfers.get(&request_id) != Some(&transfer_id)
            {
                return Vec::new();
            }
            state.pending.transfers.remove(&request_id);
            let current = current_selection(
                state,
                &workspace_id,
                selection_generation,
                &run_id,
                Some(&generation),
            );
            let stage_matches = state.pending.stage_transfer.as_ref() == Some(&transfer_id);
            if !current || !stage_matches {
                if stage_matches {
                    state.pending.stage_transfer = None;
                }
                return Vec::new();
            }
            state.pending.stage_transfer = None;
            let Some(token) = replacement_token else {
                return persist_stage_preparation_error(
                    state,
                    "The CAD viewport was unavailable when the artifact transfer began".to_owned(),
                );
            };
            let object = StageObject {
                object_id: format!("remote:{}", transfer_id.as_str()),
                display_name: display_name.clone(),
                triangle_count,
                source_path: path,
            };
            return vec![Effect::StagePrepared(PreparedStageReplacement {
                token,
                meshes: vec![prepared_mesh],
                camera_policy: StageCameraPolicy::Fit,
                commit: StageCommit {
                    workspace_id,
                    selection_generation,
                    source_run_id: Some(run_id),
                    source_generation: Some(generation),
                    model_name: display_name,
                    objects: vec![object],
                    local_run: None,
                    restore_request: None,
                    desired_selected_object: None,
                    activity: if digest_verified {
                        "Loaded an authoritatively hash-verified STL artifact".to_owned()
                    } else {
                        "Loaded exact STL bytes; the server advertised no digest".to_owned()
                    },
                },
            })];
        }
        RuntimeEvent::AssistantFrame {
            workspace_id,
            turn_id,
            sequence,
            event_type,
            data,
        } => {
            let terminal_frame = matches!(event_type.as_str(), "completed" | "canceled" | "failed");
            let known_turn = state
                .chat
                .messages
                .iter()
                .any(|message| message.turn_id.as_ref() == Some(&turn_id));
            let active_or_late_terminal = state.chat.active_turn.as_ref() == Some(&turn_id)
                || (state.chat.active_turn.is_none() && terminal_frame && known_turn);
            if workspace_id != state.workspace_id
                || !active_or_late_terminal
                || sequence <= state.chat.last_sequence
            {
                return Vec::new();
            }
            state.chat.last_sequence = sequence;
            let text = ["text", "delta", "message", "detail", "result", "question"]
                .into_iter()
                .find_map(|key| data.get(key).and_then(serde_json::Value::as_str))
                .unwrap_or_default();
            if !text.is_empty() {
                if let Some(message) = state
                    .chat
                    .messages
                    .iter_mut()
                    .rev()
                    .find(|message| message.turn_id.as_ref() == Some(&turn_id))
                {
                    message.text.push_str(text);
                    message.status = MessageStatus::Streaming;
                } else {
                    state.chat.push_message(ChatMessage {
                        message_id: format!("{turn_id}:{sequence:08}"),
                        role: ChatRole::Assistant,
                        text: text.to_owned(),
                        created_at_ms: now_ms(),
                        status: MessageStatus::Streaming,
                        turn_id: Some(turn_id.clone()),
                        citations: Vec::new(),
                    });
                }
            }
            if event_type == "citation"
                && let (Some(title), Some(url)) = (
                    data.get("title").and_then(serde_json::Value::as_str),
                    data.get("url").and_then(serde_json::Value::as_str),
                )
                && let Some(message) = state
                    .chat
                    .messages
                    .iter_mut()
                    .rev()
                    .find(|message| message.turn_id.as_ref() == Some(&turn_id))
            {
                let verified_public_https = crate::validation::is_public_https_url(url);
                message.citations.push(crate::model::Citation {
                    title: title.to_owned(),
                    url: url.to_owned(),
                    verified_public_https,
                });
            }
            if text.is_empty() && !matches!(event_type.as_str(), "accepted" | "completed") {
                state.add_activity(format!("Assistant event: {event_type}"));
            }
            if terminal_frame {
                if let Some(message) = state
                    .chat
                    .messages
                    .iter_mut()
                    .rev()
                    .find(|message| message.turn_id.as_ref() == Some(&turn_id))
                {
                    message.status = match event_type.as_str() {
                        "completed" => MessageStatus::Complete,
                        "canceled" => MessageStatus::Canceled,
                        _ => MessageStatus::Failed("Assistant turn failed".to_owned()),
                    };
                }
                state.chat.active_turn = None;
            }
            state.dirty = true;
            return vec![Effect::Persist];
        }
    }
    Vec::new()
}

fn current_selection(
    state: &AppState,
    workspace_id: &crate::ids::WorkspaceId,
    selection_generation: crate::ids::SelectionGeneration,
    run_id: &str,
    generation: Option<&str>,
) -> bool {
    workspace_id == &state.workspace_id
        && selection_generation == state.selection.generation_token
        && state.selection.run_id.as_deref() == Some(run_id)
        && generation
            .is_none_or(|generation| state.selection.generation.as_deref() == Some(generation))
}

fn normalized_state_identity(state: &AppState) -> Option<serde_json::Value> {
    let fallback = std::path::Path::new("Untitled-Design.latticewin");
    let path = state.project.manifest_path.as_deref().unwrap_or(fallback);
    serde_json::to_value(crate::persistence::state_for_persistence(state, path)).ok()
}

fn persist_normalized_changes(
    state: &mut AppState,
    before: Option<serde_json::Value>,
    mut effects: Vec<Effect>,
) -> Vec<Effect> {
    if before.is_some() && before == normalized_state_identity(state) {
        return effects;
    }
    state.dirty = true;
    if !effects
        .iter()
        .any(|effect| matches!(effect, Effect::Persist))
    {
        effects.push(Effect::Persist);
    }
    effects
}

fn clear_selection_pending(state: &mut AppState) {
    state.pending.history_branch = None;
    state.pending.history_commit = None;
    state.pending.history_compare = None;
    state.pending.history_merge = None;
    state.pending.stage_transfer = None;
}

fn clear_matching_request(slot: &mut Option<RequestId>, request_id: &RequestId) -> bool {
    if slot.as_ref() != Some(request_id) {
        return false;
    }
    *slot = None;
    true
}

fn clear_matching_project_io(state: &mut AppState, request_id: &RequestId) -> bool {
    if state.pending.project_io.as_ref() != Some(request_id) {
        return false;
    }
    state.pending.project_io = None;
    if state
        .pending
        .project_transition
        .as_ref()
        .is_some_and(|transition| transition.project_io.as_ref() == Some(request_id))
    {
        state.pending.project_transition = None;
    }
    state.pending.project_save_revision = None;
    state.pending.project_save_path = None;
    state.pending.project_save_snapshot = None;
    true
}

fn reconcile_failed_project_save(state: &mut AppState, request_id: &RequestId) -> bool {
    if state.pending.project_io.as_ref() != Some(request_id)
        || state.pending.project_save_revision.is_none()
    {
        return false;
    }
    let current_matches_snapshot = state
        .pending
        .project_save_path
        .as_ref()
        .and_then(|path| {
            serde_json::to_value(crate::persistence::state_for_persistence(state, path)).ok()
        })
        .zip(state.pending.project_save_snapshot.as_ref())
        .is_some_and(|(current, saved)| &current == saved);
    state.dirty |= !current_matches_snapshot;
    state.dirty
}

fn project_transition_active(state: &AppState) -> bool {
    state.pending.project_io.is_some()
        || state.pending.project_transition.is_some()
        || state.pending.stage_restore.is_some()
}

fn run_capacity_available(state: &mut AppState) -> bool {
    if state.project.runs.len() < crate::validation::MAX_PROJECT_RUNS {
        return true;
    }
    state.notice = Some(format!(
        "This project already contains the maximum of {} runs.",
        crate::validation::MAX_PROJECT_RUNS
    ));
    false
}

fn make_room_for_authoritative_run(state: &mut AppState) -> bool {
    if state.project.runs.len() < crate::validation::MAX_PROJECT_RUNS {
        return true;
    }
    let selected = state.project.selected_run_id.as_deref();
    let is_untracked = |run: &RunNode| {
        !state.pending.run_watches.contains_key(&run.run_id)
            && run
                .submission_id
                .as_ref()
                .is_none_or(|submission_id| !state.pending.submissions.contains_key(submission_id))
    };
    let candidate = state
        .project
        .runs
        .iter()
        .position(|run| {
            is_untracked(run)
                && !run.truth.is_remotely_active()
                && Some(run.run_id.as_str()) != selected
        })
        .or_else(|| {
            state
                .project
                .runs
                .iter()
                .position(|run| is_untracked(run) && !run.truth.is_remotely_active())
        })
        .or_else(|| {
            state
                .project
                .runs
                .iter()
                .position(|run| is_untracked(run) && Some(run.run_id.as_str()) != selected)
        })
        .or_else(|| state.project.runs.iter().position(is_untracked));
    let Some(candidate) = candidate else {
        return false;
    };
    state.project.runs.remove(candidate);
    true
}

fn known_assistant_turn(state: &AppState, turn_id: &crate::ids::TurnId) -> bool {
    state
        .chat
        .messages
        .iter()
        .any(|message| message.turn_id.as_ref() == Some(turn_id))
}

fn assistant_artifact_cached(
    state: &AppState,
    turn_id: &crate::ids::TurnId,
    sequence: u64,
) -> bool {
    state
        .chat
        .artifacts
        .iter()
        .any(|artifact| artifact.turn_id == *turn_id && artifact.sequence == sequence)
}

fn assistant_artifact_id(metadata: &serde_json::Value) -> Option<String> {
    normalize_assistant_artifact_id(metadata.get("artifact_id")?.as_str()?)
}

fn normalize_assistant_artifact_id(artifact_id: &str) -> Option<String> {
    (!artifact_id.is_empty()).then(|| artifact_id.chars().take(128).collect())
}

fn admit_assistant_artifact(
    state: &mut AppState,
    turn_id: &crate::ids::TurnId,
    sequence: u64,
    artifact_id: String,
) -> bool {
    let key = (turn_id.clone(), sequence);
    if state
        .pending
        .assistant_artifact_admissions
        .contains_key(&key)
    {
        return false;
    }
    retain_known_assistant_artifact_watermarks(state);
    if !state
        .pending
        .assistant_artifact_watermarks
        .contains_key(turn_id)
    {
        if state.pending.assistant_artifact_watermarks.len()
            >= crate::validation::MAX_TRANSCRIPT_MESSAGES
        {
            return false;
        }
        state
            .pending
            .assistant_artifact_watermarks
            .insert(turn_id.clone(), None);
    }
    if state
        .pending
        .assistant_artifact_watermarks
        .get(turn_id)
        .copied()
        .flatten()
        .is_some_and(|watermark| sequence <= watermark)
        || state.pending.assistant_artifact_admissions.len()
            >= crate::validation::MAX_ASSISTANT_ARTIFACTS
    {
        return false;
    }
    state.pending.assistant_artifact_admissions.insert(
        key,
        AssistantArtifactAdmission {
            artifact_id: Some(artifact_id),
            status: AssistantArtifactAdmissionStatus::Preparing,
        },
    );
    true
}

fn complete_assistant_artifact(
    state: &mut AppState,
    turn_id: &crate::ids::TurnId,
    sequence: u64,
) -> bool {
    let key = (turn_id.clone(), sequence);
    let Some(admission) = state.pending.assistant_artifact_admissions.get_mut(&key) else {
        return false;
    };
    if admission.status != AssistantArtifactAdmissionStatus::Preparing {
        return false;
    }
    if !advance_assistant_artifact_watermark(state, turn_id, sequence) {
        return false;
    }
    state.pending.assistant_artifact_admissions.remove(&key);
    true
}

fn record_assistant_artifact_failure(
    state: &mut AppState,
    turn_id: &crate::ids::TurnId,
    sequence: u64,
    artifact_id: Option<String>,
) -> bool {
    let key = (turn_id.clone(), sequence);
    let Some(admission) = state.pending.assistant_artifact_admissions.get(&key) else {
        return false;
    };
    if admission.status != AssistantArtifactAdmissionStatus::Preparing
        || admission.artifact_id.as_ref() != artifact_id.as_ref()
        || !advance_assistant_artifact_watermark(state, turn_id, sequence)
    {
        return false;
    }
    state.pending.assistant_artifact_admissions.remove(&key);
    true
}

fn advance_assistant_artifact_watermark(
    state: &mut AppState,
    turn_id: &crate::ids::TurnId,
    sequence: u64,
) -> bool {
    let Some(watermark) = state.pending.assistant_artifact_watermarks.get_mut(turn_id) else {
        return false;
    };
    *watermark = Some(watermark.map_or(sequence, |current| current.max(sequence)));
    true
}

fn retain_known_assistant_artifact_watermarks(state: &mut AppState) {
    let known_turns = state
        .chat
        .messages
        .iter()
        .filter_map(|message| message.turn_id.clone())
        .collect::<std::collections::BTreeSet<_>>();
    state
        .pending
        .assistant_artifact_watermarks
        .retain(|turn_id, _| known_turns.contains(turn_id));
}

fn clear_matching_stage_restore(state: &mut AppState, request_id: &RequestId) -> bool {
    if state.pending.stage_restore.as_ref() != Some(request_id) {
        return false;
    }
    state.pending.stage_restore = None;
    state.pending.stage_restore_objects.clear();
    state.pending.stage_restore_model_name = None;
    state.pending.stage_restore_selected_object = None;
    true
}

fn clear_selection_resources(state: &mut AppState) {
    state.evidence = crate::model::EvidenceState::default();
}

fn fail_loading<T>(
    resource: &mut crate::model::ResourceState<T>,
    request_id: &RequestId,
    message: &str,
) {
    if matches!(resource, crate::model::ResourceState::Loading(active) if active == request_id) {
        *resource = crate::model::ResourceState::Failed(message.to_owned());
    }
}

fn resource_loading_matches<T>(
    resource: &crate::model::ResourceState<T>,
    request_id: &RequestId,
) -> bool {
    matches!(resource, crate::model::ResourceState::Loading(active) if active == request_id)
}

fn matching_submission(
    state: &AppState,
    workspace_id: &crate::ids::WorkspaceId,
    request_id: &RequestId,
    submission_id: &SubmissionId,
) -> bool {
    workspace_id == &state.workspace_id
        && state.pending.submissions.get(submission_id) == Some(request_id)
}

fn restore_retry_snapshot_rollback(state: &mut AppState, submission_id: &SubmissionId) {
    if let Some(prior_retry_snapshot) = state.pending.retry_snapshot_rollbacks.remove(submission_id)
    {
        state.forge.retry_snapshot = prior_retry_snapshot;
    }
}

fn reconcile_selection(state: &mut AppState) {
    clear_selection_pending(state);
    clear_selection_resources(state);
    let retained = state
        .selection
        .run_id
        .as_ref()
        .and_then(|selected| {
            state
                .project
                .runs
                .iter()
                .find(|run| &run.run_id == selected)
        })
        .map(|run| (run.run_id.clone(), run.generation.clone()));
    let fallback = state
        .project
        .runs
        .first()
        .map(|run| (run.run_id.clone(), run.generation.clone()));
    match retained.or(fallback) {
        Some((run_id, generation)) => {
            state.project.selected_run_id = Some(run_id.clone());
            if state.selection.run_id.as_ref() != Some(&run_id)
                || state.selection.generation != generation
            {
                state.selection.select_run(Some(run_id), generation);
            }
        }
        None => {
            state.project.selected_run_id = None;
            if state.selection.run_id.is_some() || state.selection.generation.is_some() {
                state.selection.select_run(None, None);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ids::{TurnId, WorkspaceId};
    use crate::model::{
        ArtifactRecord, AssistantCapability, BackendOwnershipState, ConnectionState,
        EditTargetDraft, EditValueType, ResourceState, SavedOutput, StartingPoint,
    };
    use std::path::PathBuf;

    fn ready_state() -> AppState {
        AppState {
            connection: ConnectionState::Ready {
                ownership: BackendOwnershipState::External,
            },
            ..AppState::default()
        }
    }

    fn selected_remote_state() -> AppState {
        let mut state = ready_state();
        state.project.runs.push(RunNode {
            run_id: "run-one".to_owned(),
            submission_id: None,
            generation: Some("ver-one".to_owned()),
            parent_run_id: None,
            title: "Remote version".to_owned(),
            truth: RunTruth::Passed,
            local_only: false,
            created_at_ms: 0,
        });
        state.project.selected_run_id = Some("run-one".to_owned());
        state
            .selection
            .select_run(Some("run-one".to_owned()), Some("ver-one".to_owned()));
        state
    }

    fn prepared_triangle(name: &str) -> lattice_viewport::PreparedMesh {
        lattice_viewport::prepare_stl(
            name.to_owned(),
            b"solid triangle\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid triangle\n",
        )
        .expect("prepared triangle")
    }

    fn prepared_triangles(name: &str, count: usize) -> lattice_viewport::PreparedMesh {
        let mut stl = String::from("solid triangles\n");
        for index in 0..count {
            let x = index as f32 * 2.0;
            stl.push_str(&format!(
                "facet normal 0 0 1\nouter loop\nvertex {x} 0 0\nvertex {} 0 0\nvertex {x} 1 0\nendloop\nendfacet\n",
                x + 1.0
            ));
        }
        stl.push_str("endsolid triangles\n");
        lattice_viewport::prepare_stl(name.to_owned(), stl.as_bytes()).expect("prepared triangles")
    }

    fn replacement_token() -> lattice_viewport::ReplacementToken {
        let mut scene = lattice_viewport::SceneController::new();
        scene.begin_replacement().expect("replacement token")
    }

    fn begin_project_transition(state: &mut AppState, project_io: Option<RequestId>) -> RequestId {
        let transition_id = RequestId::new();
        state.pending.project_transition = Some(ProjectTransition {
            transition_id: transition_id.clone(),
            project_io,
            clear_queued: true,
        });
        transition_id
    }

    #[test]
    fn launch_has_zero_generation_effects() {
        let mut state = AppState::default();
        let effects = reduce(&mut state, AppIntent::Launch);
        assert_eq!(effects.len(), 1);
        assert!(matches!(
            effects.first(),
            Some(Effect::Runtime(RuntimeCommand::Launch { .. }))
        ));
    }

    #[test]
    fn project_save_completion_only_cleans_the_exact_unchanged_snapshot() {
        let path = PathBuf::from("save-revision.latticewin");
        let mut state = ready_state();
        state.project.name = "snapshot name".to_owned();
        state.dirty = true;
        let (request_id, save_revision) =
            match reduce(&mut state, AppIntent::SaveProject(path.clone()))
                .into_iter()
                .next()
            {
                Some(Effect::Runtime(RuntimeCommand::SaveProject {
                    request_id,
                    save_revision,
                    state: snapshot,
                    ..
                })) => {
                    assert_eq!(snapshot.project.name, "snapshot name");
                    (request_id, save_revision)
                }
                _ => panic!("save command"),
            };

        let workspace_id = state.workspace_id.clone();
        let stale_revision = save_revision.saturating_add(1);
        assert!(
            reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::ProjectSaved {
                    workspace_id: workspace_id.clone(),
                    request_id: request_id.clone(),
                    save_revision: stale_revision,
                    path: path.clone(),
                }),
            )
            .is_empty()
        );
        assert_eq!(state.pending.project_io.as_ref(), Some(&request_id));

        state.project.name = "edited while saving".to_owned();
        state.dirty = true;
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::ProjectSaved {
                workspace_id,
                request_id,
                save_revision,
                path: path.clone(),
            }),
        );
        assert!(state.dirty);
        assert_eq!(state.project.manifest_path.as_ref(), Some(&path));
        assert!(state.pending.project_io.is_none());

        let (request_id, save_revision) =
            match reduce(&mut state, AppIntent::SaveProject(path.clone()))
                .into_iter()
                .next()
            {
                Some(Effect::Runtime(RuntimeCommand::SaveProject {
                    request_id,
                    save_revision,
                    ..
                })) => (request_id, save_revision),
                _ => panic!("second save command"),
            };
        let expected_snapshot = state
            .pending
            .project_save_snapshot
            .clone()
            .expect("normalized save snapshot");
        let workspace_id = state.workspace_id.clone();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::ProjectSaved {
                workspace_id,
                request_id,
                save_revision,
                path: path.clone(),
            }),
        );
        assert!(!state.dirty);
        assert_eq!(
            serde_json::to_value(crate::persistence::state_for_persistence(&state, &path))
                .expect("normalized current state"),
            expected_snapshot
        );
    }

    #[test]
    fn failed_save_recomputes_dirty_before_clearing_its_snapshot() {
        for queue_rejection in [false, true] {
            let path = PathBuf::from(if queue_rejection {
                "rejected-save.latticewin"
            } else {
                "failed-save.latticewin"
            });
            let mut state = ready_state();
            state.dirty = false;
            let command = match reduce(&mut state, AppIntent::SaveProject(path.clone()))
                .into_iter()
                .next()
            {
                Some(Effect::Runtime(command @ RuntimeCommand::SaveProject { .. })) => command,
                _ => panic!("save command"),
            };
            let request_id = match &command {
                RuntimeCommand::SaveProject { request_id, .. } => request_id.clone(),
                _ => unreachable!(),
            };

            // Simulate a persisted mutation whose caller failed to set dirty. Save failure must
            // recover from normalized truth, rather than merely retaining the stale bool.
            state.project.name = "edited during failed save".to_owned();
            state.dirty = false;
            let effects = if queue_rejection {
                reduce(
                    &mut state,
                    AppIntent::RuntimeCommandRejected {
                        command,
                        message: "save command was not queued".to_owned(),
                    },
                )
            } else {
                let workspace_id = state.workspace_id.clone();
                reduce(
                    &mut state,
                    AppIntent::Runtime(RuntimeEvent::Failed {
                        workspace_id,
                        request_id,
                        submission_id: None,
                        operation: "Save project".to_owned(),
                        message: "disk write failed".to_owned(),
                    }),
                )
            };

            assert!(state.dirty);
            assert!(state.pending.project_io.is_none());
            assert!(state.pending.project_save_revision.is_none());
            assert!(state.pending.project_save_snapshot.is_none());
            assert!(
                effects
                    .iter()
                    .any(|effect| matches!(effect, Effect::Persist))
            );
        }
    }

    #[test]
    fn stale_save_rejection_cannot_consume_the_active_save() {
        let path = PathBuf::from("active-save.latticewin");
        let mut state = ready_state();
        let mut command = match reduce(&mut state, AppIntent::SaveProject(path.clone()))
            .into_iter()
            .next()
        {
            Some(Effect::Runtime(command @ RuntimeCommand::SaveProject { .. })) => command,
            _ => panic!("save command"),
        };
        let active_request = state
            .pending
            .project_io
            .clone()
            .expect("active save request");
        if let RuntimeCommand::SaveProject { save_revision, .. } = &mut command {
            *save_revision = save_revision.saturating_add(1);
        }

        let effects = reduce(
            &mut state,
            AppIntent::RuntimeCommandRejected {
                command,
                message: "stale rejection".to_owned(),
            },
        );
        assert!(effects.is_empty());
        assert_eq!(state.pending.project_io.as_ref(), Some(&active_request));
        assert!(state.notice.is_none());
    }

    #[test]
    fn stage_apply_during_save_keeps_the_newer_state_dirty() {
        let path = PathBuf::from("stage-save-revision.latticewin");
        let mut state = ready_state();
        state.dirty = true;
        let (request_id, save_revision) = match reduce(&mut state, AppIntent::SaveProject(path))
            .into_iter()
            .next()
        {
            Some(Effect::Runtime(RuntimeCommand::SaveProject {
                request_id,
                save_revision,
                ..
            })) => (request_id, save_revision),
            _ => panic!("save command"),
        };
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        let stage_effects = reduce(
            &mut state,
            AppIntent::StageApplied {
                commit: StageCommit {
                    workspace_id: workspace_id.clone(),
                    selection_generation,
                    source_run_id: None,
                    source_generation: None,
                    model_name: "newer-stage.stl".to_owned(),
                    objects: vec![StageObject {
                        object_id: "stage:newer".to_owned(),
                        display_name: "newer-stage.stl".to_owned(),
                        triangle_count: 1,
                        source_path: PathBuf::from("newer-stage.stl"),
                    }],
                    local_run: None,
                    restore_request: None,
                    desired_selected_object: None,
                    activity: "Applied a newer Stage while saving".to_owned(),
                },
                snapshot: StageViewportSnapshot {
                    camera: crate::model::CameraSnapshot::default(),
                    wireframe: false,
                    selected_mesh_index: Some(0),
                    mesh_count: 1,
                    triangle_count: 1,
                    projection: "perspective".to_owned(),
                },
            },
        );
        assert!(matches!(stage_effects.as_slice(), [Effect::Persist]));

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::ProjectSaved {
                workspace_id,
                request_id,
                save_revision,
                path: PathBuf::from("stage-save-revision.latticewin"),
            }),
        );
        assert!(state.dirty);
        assert_eq!(state.stage.model_name.as_deref(), Some("newer-stage.stl"));
    }

    #[test]
    fn persisted_runtime_mutation_during_clean_save_becomes_dirty() {
        let path = PathBuf::from("runtime-save-revision.latticewin");
        let mut state = ready_state();
        state.dirty = false;
        let runs_request = RequestId::new();
        state.pending.run_list = Some(runs_request.clone());
        let (save_request, save_revision) =
            match reduce(&mut state, AppIntent::SaveProject(path.clone()))
                .into_iter()
                .next()
            {
                Some(Effect::Runtime(RuntimeCommand::SaveProject {
                    request_id,
                    save_revision,
                    ..
                })) => (request_id, save_revision),
                _ => panic!("save command"),
            };
        let saved_snapshot = state
            .pending
            .project_save_snapshot
            .clone()
            .expect("normalized save snapshot");
        let workspace_id = state.workspace_id.clone();
        let mutation_effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id: workspace_id.clone(),
                request_id: runs_request,
                runs: vec![RunNode {
                    run_id: "run-arrived-during-save".to_owned(),
                    submission_id: None,
                    generation: Some("gen-arrived-during-save".to_owned()),
                    parent_run_id: None,
                    title: "Arrived during save".to_owned(),
                    truth: RunTruth::Passed,
                    local_only: false,
                    created_at_ms: 1,
                }],
            }),
        );
        assert!(state.dirty);
        assert!(
            mutation_effects
                .iter()
                .any(|effect| matches!(effect, Effect::Persist))
        );
        state.dirty = false;

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::ProjectSaved {
                workspace_id,
                request_id: save_request,
                save_revision,
                path: path.clone(),
            }),
        );
        assert!(state.dirty);
        assert_ne!(
            serde_json::to_value(crate::persistence::state_for_persistence(&state, &path))
                .expect("normalized current state"),
            saved_snapshot
        );
    }

    #[test]
    fn project_transition_gates_save_open_and_new_through_stage_restore() {
        let mut state = selected_remote_state();
        let open_request = match reduce(
            &mut state,
            AppIntent::OpenProject(PathBuf::from("loaded.latticewin")),
        )
        .into_iter()
        .next()
        {
            Some(Effect::Runtime(RuntimeCommand::LoadProject { request_id, .. })) => request_id,
            _ => panic!("open command"),
        };
        assert!(
            reduce(
                &mut state,
                AppIntent::SaveProject(PathBuf::from("blocked-save.latticewin"))
            )
            .is_empty()
        );
        assert!(
            reduce(
                &mut state,
                AppIntent::OpenProject(PathBuf::from("blocked-open.latticewin"))
            )
            .is_empty()
        );
        assert!(reduce(&mut state, AppIntent::NewProject).is_empty());
        let artifact = ArtifactRecord {
            name: "blocked-transition.stl".to_owned(),
            size_bytes: Some(84),
            sha256: Some("a".repeat(64)),
            immutable_url: None,
            saved_path: None,
        };
        assert!(
            reduce(
                &mut state,
                AppIntent::ImportLocalStl(PathBuf::from("blocked-transition.stl"))
            )
            .is_empty()
        );
        assert!(
            reduce(
                &mut state,
                AppIntent::AddAttachment(PathBuf::from("blocked-transition.txt"))
            )
            .is_empty()
        );
        assert!(
            reduce(
                &mut state,
                AppIntent::SaveArtifact {
                    artifact: artifact.clone(),
                    destination: PathBuf::from("blocked-artifact.stl"),
                }
            )
            .is_empty()
        );
        assert!(reduce(&mut state, AppIntent::ViewArtifact(artifact)).is_empty());
        assert!(
            reduce(
                &mut state,
                AppIntent::SavePackage(PathBuf::from("blocked-package.zip"))
            )
            .is_empty()
        );
        assert!(state.pending.local_stl.is_none());
        assert!(state.pending.attachment.is_none());
        assert!(state.pending.transfers.is_empty());

        let mut loaded = AppState::default();
        loaded.stage.model_name = Some("saved-stage.stl".to_owned());
        loaded.stage.mesh_count = 1;
        loaded.stage.triangle_count = 1;
        loaded.stage.objects.push(StageObject {
            object_id: "saved:stage".to_owned(),
            display_name: "saved-stage.stl".to_owned(),
            triangle_count: 1,
            source_path: PathBuf::from("saved-stage.stl"),
        });
        let workspace_id = state.workspace_id.clone();
        let clear = match reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::ProjectLoaded {
                workspace_id,
                request_id: open_request,
                state: Box::new(loaded),
            }),
        )
        .into_iter()
        .next()
        {
            Some(Effect::StageClear(clear)) => clear,
            _ => panic!("open clear transaction"),
        };
        assert!(
            reduce(
                &mut state,
                AppIntent::SaveProject(PathBuf::from("blocked-before-clear.latticewin"))
            )
            .is_empty()
        );

        reduce(&mut state, AppIntent::StageCleared(clear));
        assert!(state.pending.stage_restore.is_some());
        assert!(
            reduce(
                &mut state,
                AppIntent::SaveProject(PathBuf::from("blocked-during-restore.latticewin"))
            )
            .is_empty()
        );
        assert!(
            reduce(
                &mut state,
                AppIntent::OpenProject(PathBuf::from("blocked-during-restore.latticewin"))
            )
            .is_empty()
        );
        assert!(reduce(&mut state, AppIntent::NewProject).is_empty());
    }

    #[test]
    fn project_load_success_queues_one_clear_and_retires_load_identity() {
        let mut state = ready_state();
        let request_id = match reduce(
            &mut state,
            AppIntent::OpenProject(PathBuf::from("loaded-once.latticewin")),
        )
        .into_iter()
        .next()
        {
            Some(Effect::Runtime(RuntimeCommand::LoadProject { request_id, .. })) => request_id,
            _ => panic!("load command"),
        };
        let workspace_id = state.workspace_id.clone();
        let mut loaded = AppState::default();
        loaded.project.name = "Loaded once".to_owned();
        let clear = match reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::ProjectLoaded {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                state: Box::new(loaded),
            }),
        )
        .into_iter()
        .next()
        {
            Some(Effect::StageClear(clear)) => clear,
            _ => panic!("first load success must queue one clear"),
        };
        assert!(state.pending.project_io.is_none());
        assert!(
            state
                .pending
                .project_transition
                .as_ref()
                .is_some_and(|transition| transition.clear_queued)
        );

        assert!(
            reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::ProjectLoaded {
                    workspace_id: workspace_id.clone(),
                    request_id: request_id.clone(),
                    state: Box::new(AppState::default()),
                }),
            )
            .is_empty()
        );
        assert!(
            reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::Failed {
                    workspace_id,
                    request_id,
                    submission_id: None,
                    operation: "Load project".to_owned(),
                    message: "late failure".to_owned(),
                }),
            )
            .is_empty()
        );
        assert!(state.notice.is_none());

        reduce(&mut state, AppIntent::StageCleared(clear));
        assert_eq!(state.project.name, "Loaded once");
        assert!(state.pending.project_transition.is_none());
    }

    #[test]
    fn stale_project_clear_cannot_consume_a_later_transition() {
        let mut completed = ready_state();
        let old_clear = match reduce(&mut completed, AppIntent::NewProject)
            .into_iter()
            .next()
        {
            Some(Effect::StageClear(clear)) => clear,
            _ => panic!("new-project clear"),
        };
        let later_id = RequestId::new();
        completed.pending.project_transition = Some(ProjectTransition {
            transition_id: later_id.clone(),
            project_io: None,
            clear_queued: true,
        });
        assert!(reduce(&mut completed, AppIntent::StageCleared(old_clear)).is_empty());
        assert_eq!(
            completed
                .pending
                .project_transition
                .as_ref()
                .map(|transition| &transition.transition_id),
            Some(&later_id)
        );

        let mut rejected = ready_state();
        let old_clear = match reduce(&mut rejected, AppIntent::NewProject)
            .into_iter()
            .next()
        {
            Some(Effect::StageClear(clear)) => clear,
            _ => panic!("new-project clear"),
        };
        let later_id = RequestId::new();
        rejected.pending.project_transition = Some(ProjectTransition {
            transition_id: later_id.clone(),
            project_io: None,
            clear_queued: true,
        });
        assert!(
            reduce(
                &mut rejected,
                AppIntent::StageClearRejected {
                    commit: old_clear,
                    message: "stale clear rejection".to_owned(),
                },
            )
            .is_empty()
        );
        assert_eq!(
            rejected
                .pending
                .project_transition
                .as_ref()
                .map(|transition| &transition.transition_id),
            Some(&later_id)
        );
        assert!(rejected.stage.error.is_none());
    }

    #[test]
    fn create_is_the_only_intent_that_emits_create_command() {
        let mut state = ready_state();
        state.forge.draft = "a bracket".to_owned();
        assert!(
            reduce(&mut state, AppIntent::Refresh)
                .iter()
                .all(|effect| !matches!(effect, Effect::Runtime(RuntimeCommand::CreateRun { .. })))
        );
        let effects = reduce(&mut state, AppIntent::Create);
        assert!(matches!(
            effects.first(),
            Some(Effect::Runtime(RuntimeCommand::CreateRun { snapshot, .. }))
                if snapshot.text == "a bracket" && snapshot.starting_point == StartingPoint::General
        ));
    }

    #[test]
    fn rejected_full_or_closed_commands_roll_back_assistant_stage_and_create_truth() {
        for message in [
            "background command queue is full",
            "background runtime is closed",
        ] {
            let mut assistant = ready_state();
            assistant.chat.draft = "keep this draft".to_owned();
            assistant.chat.capability = ResourceState::Ready(AssistantCapability {
                provider_available: true,
                search_available: true,
                reader_available: true,
                upload_available: true,
                detail: "ready".to_owned(),
            });
            let command = match reduce(&mut assistant, AppIntent::SendAssistant)
                .into_iter()
                .next()
            {
                Some(Effect::Runtime(command @ RuntimeCommand::SendAssistant { .. })) => command,
                _ => panic!("assistant command"),
            };
            assert!(assistant.pending.assistant_start.is_some());
            assert_eq!(assistant.chat.messages.len(), 1);
            let effects = reduce(
                &mut assistant,
                AppIntent::RuntimeCommandRejected {
                    command,
                    message: message.to_owned(),
                },
            );
            assert!(matches!(effects.as_slice(), [Effect::Persist]));
            assert!(assistant.pending.assistant_start.is_none());
            assert!(assistant.pending.assistant_draft.is_none());
            assert!(assistant.chat.messages.is_empty());
            assert_eq!(assistant.chat.draft, "keep this draft");

            let mut stage = ready_state();
            let mut command = match reduce(
                &mut stage,
                AppIntent::ImportLocalStls(vec![PathBuf::from("left.stl")]),
            )
            .into_iter()
            .next()
            {
                Some(Effect::BeginStagePreparation(
                    command @ RuntimeCommand::ImportLocalStls { .. },
                )) => command,
                _ => panic!("Stage import command"),
            };
            if let RuntimeCommand::ImportLocalStls {
                replacement_token: token_slot,
                ..
            } = &mut command
            {
                *token_slot = Some(replacement_token());
            }
            assert!(stage.pending.local_stl.is_some());
            let effects = reduce(
                &mut stage,
                AppIntent::RuntimeCommandRejected {
                    command,
                    message: message.to_owned(),
                },
            );
            assert!(matches!(effects.as_slice(), [Effect::Persist]));
            assert!(stage.pending.local_stl.is_none());
            assert_eq!(stage.stage.error.as_deref(), Some(message));

            let mut create = ready_state();
            create.forge.draft = "a bracket".to_owned();
            let command = match reduce(&mut create, AppIntent::Create).into_iter().next() {
                Some(Effect::Runtime(command @ RuntimeCommand::CreateRun { .. })) => command,
                _ => panic!("Create command"),
            };
            assert_eq!(create.pending.submissions.len(), 1);
            assert_eq!(create.project.runs.len(), 1);
            let effects = reduce(
                &mut create,
                AppIntent::RuntimeCommandRejected {
                    command,
                    message: message.to_owned(),
                },
            );
            assert!(matches!(effects.as_slice(), [Effect::Persist]));
            assert!(create.pending.submissions.is_empty());
            assert!(create.project.runs.is_empty());
            assert!(create.forge.active_submission.is_none());
            assert_eq!(create.forge.draft, "a bracket");
            assert!(create.forge.retry_snapshot.is_none());
            assert!(create.pending.retry_snapshot_rollbacks.is_empty());

            let mut create = ready_state();
            let prior_retry_snapshot = SubmissionSnapshot {
                text: "accepted adapter".to_owned(),
                starting_point: StartingPoint::AdapterPlate,
                attachments: Vec::new(),
            };
            create.forge.retry_snapshot = Some(prior_retry_snapshot.clone());
            create.forge.draft = "new bracket".to_owned();
            let command = match reduce(&mut create, AppIntent::Create).into_iter().next() {
                Some(Effect::Runtime(command @ RuntimeCommand::CreateRun { .. })) => command,
                _ => panic!("Create command"),
            };
            assert_eq!(
                create
                    .forge
                    .retry_snapshot
                    .as_ref()
                    .map(|snapshot| snapshot.text.as_str()),
                Some("new bracket")
            );
            assert_eq!(create.pending.retry_snapshot_rollbacks.len(), 1);
            let effects = reduce(
                &mut create,
                AppIntent::RuntimeCommandRejected {
                    command,
                    message: message.to_owned(),
                },
            );
            assert!(matches!(effects.as_slice(), [Effect::Persist]));
            assert_eq!(
                create.forge.retry_snapshot.as_ref(),
                Some(&prior_retry_snapshot)
            );
            assert!(create.pending.retry_snapshot_rollbacks.is_empty());
        }
    }

    #[test]
    fn create_failure_restores_only_a_still_tentative_retry_snapshot() {
        fn create_ids(state: &mut AppState, draft: &str) -> (RequestId, SubmissionId) {
            state.forge.draft = draft.to_owned();
            match reduce(state, AppIntent::Create).into_iter().next() {
                Some(Effect::Runtime(RuntimeCommand::CreateRun {
                    request_id,
                    submission_id,
                    ..
                })) => (request_id, submission_id),
                _ => panic!("Create command"),
            }
        }

        let prior_retry_snapshot = SubmissionSnapshot {
            text: "accepted adapter".to_owned(),
            starting_point: StartingPoint::AdapterPlate,
            attachments: Vec::new(),
        };
        for prior in [None, Some(prior_retry_snapshot.clone())] {
            let mut state = ready_state();
            state.forge.retry_snapshot = prior.clone();
            let (request_id, submission_id) = create_ids(&mut state, "tentative bracket");
            let workspace_id = state.workspace_id.clone();
            reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::Failed {
                    workspace_id,
                    request_id,
                    submission_id: Some(submission_id),
                    operation: "Create run".to_owned(),
                    message: "backend rejected Create".to_owned(),
                }),
            );
            assert_eq!(state.forge.retry_snapshot, prior);
            assert!(state.pending.retry_snapshot_rollbacks.is_empty());
            assert!(state.pending.submissions.is_empty());
            assert!(state.forge.active_submission.is_none());
        }

        let mut accepted = ready_state();
        accepted.forge.retry_snapshot = Some(prior_retry_snapshot);
        let (request_id, submission_id) = create_ids(&mut accepted, "accepted new bracket");
        let workspace_id = accepted.workspace_id.clone();
        reduce(
            &mut accepted,
            AppIntent::Runtime(RuntimeEvent::RunAccepted {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                submission_id: submission_id.clone(),
                run_id: "run-accepted-before-failure".to_owned(),
            }),
        );
        assert!(accepted.pending.retry_snapshot_rollbacks.is_empty());
        reduce(
            &mut accepted,
            AppIntent::Runtime(RuntimeEvent::Failed {
                workspace_id,
                request_id,
                submission_id: Some(submission_id),
                operation: "Create run".to_owned(),
                message: "generation failed after acceptance".to_owned(),
            }),
        );
        assert_eq!(
            accepted
                .forge
                .retry_snapshot
                .as_ref()
                .map(|snapshot| snapshot.text.as_str()),
            Some("accepted new bracket")
        );
        assert!(accepted.pending.retry_snapshot_rollbacks.is_empty());
    }

    #[test]
    fn accepted_run_poll_transport_loss_stops_tracking_without_erasing_server_truth() {
        let mut state = ready_state();
        state.forge.draft = "accepted transport-loss run".to_owned();
        let (request_id, submission_id) =
            match reduce(&mut state, AppIntent::Create).into_iter().next() {
                Some(Effect::Runtime(RuntimeCommand::CreateRun {
                    request_id,
                    submission_id,
                    ..
                })) => (request_id, submission_id),
                _ => panic!("Create command"),
            };
        let workspace_id = state.workspace_id.clone();
        let run_id = "run-accepted-transport-loss".to_owned();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunAccepted {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                submission_id: submission_id.clone(),
                run_id: run_id.clone(),
            }),
        );
        assert!(state.pending.retry_snapshot_rollbacks.is_empty());

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                submission_id: Some(submission_id.clone()),
                run_id: run_id.clone(),
                generation: Some("server-generation".to_owned()),
                truth: RunTruth::Running,
                detail: None,
            }),
        );
        state
            .pending
            .run_watches
            .insert(run_id.clone(), request_id.clone());
        state.evidence.run = ResourceState::Ready(serde_json::json!({"retained": "run"}));
        state.evidence.history = ResourceState::Unavailable("retained history".to_owned());
        let prior_evidence = state.evidence.clone();
        state.stage.model_name = Some("retained-stage.stl".to_owned());
        let prior_selection_generation = state.selection.generation.clone();
        let detail = "Run polling connection was lost; the server may continue";

        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id,
                request_id,
                submission_id: Some(submission_id.clone()),
                run_id: run_id.clone(),
                generation: None,
                truth: RunTruth::WatchingStopped,
                detail: Some(detail.to_owned()),
            }),
        );

        assert!(matches!(effects.as_slice(), [Effect::Persist]));
        assert!(effects.iter().all(|effect| !matches!(
            effect,
            Effect::InvalidateStage
                | Effect::Runtime(RuntimeCommand::LoadRunResources { .. })
                | Effect::Runtime(RuntimeCommand::LoadHistory { .. })
        )));
        assert_eq!(state.project.runs.len(), 1);
        assert_eq!(state.project.runs[0].run_id, run_id);
        assert_eq!(state.project.runs[0].truth, RunTruth::WatchingStopped);
        assert_eq!(
            state.project.runs[0].generation.as_deref(),
            Some("server-generation")
        );
        assert_eq!(state.selection.generation, prior_selection_generation);
        assert_eq!(state.evidence, prior_evidence);
        assert_eq!(
            state.stage.model_name.as_deref(),
            Some("retained-stage.stl")
        );
        assert!(!state.pending.submissions.contains_key(&submission_id));
        assert!(!state.pending.run_watches.contains_key(&run_id));
        assert!(state.forge.active_submission.is_none());
        assert!(state.pending.retry_snapshot_rollbacks.is_empty());
        assert_eq!(state.notice.as_deref(), Some(detail));
        assert!(
            state
                .activity
                .iter()
                .any(|item| item.summary.contains("server may continue"))
        );
    }

    #[test]
    fn unknown_server_status_remains_tracked_until_authoritative_terminal_truth() {
        let mut state = ready_state();
        state.forge.draft = "forward-compatible run".to_owned();
        let (request_id, submission_id) =
            match reduce(&mut state, AppIntent::Create).into_iter().next() {
                Some(Effect::Runtime(RuntimeCommand::CreateRun {
                    request_id,
                    submission_id,
                    ..
                })) => (request_id, submission_id),
                _ => panic!("Create command"),
            };
        let workspace_id = state.workspace_id.clone();
        let run_id = "run-forward-compatible".to_owned();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunAccepted {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                submission_id: submission_id.clone(),
                run_id: run_id.clone(),
            }),
        );

        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                submission_id: Some(submission_id.clone()),
                run_id: run_id.clone(),
                generation: None,
                truth: RunTruth::Unknown("awaiting_capacity".to_owned()),
                detail: None,
            }),
        );
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
        assert_eq!(
            state.project.runs[0].truth,
            RunTruth::Unknown("awaiting_capacity".to_owned())
        );
        assert_eq!(
            state.pending.submissions.get(&submission_id),
            Some(&request_id)
        );
        assert_eq!(state.forge.active_submission.as_ref(), Some(&submission_id));
        assert_eq!(
            state.active_remote_run().map(|run| run.run_id.as_str()),
            Some(run_id.as_str())
        );
        assert!(effects.iter().all(|effect| !matches!(
            effect,
            Effect::Runtime(RuntimeCommand::LoadRunResources { .. })
                | Effect::Runtime(RuntimeCommand::LoadHistory { .. })
        )));

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id,
                request_id,
                submission_id: Some(submission_id.clone()),
                run_id,
                generation: Some("ver-terminal".to_owned()),
                truth: RunTruth::Passed,
                detail: None,
            }),
        );
        assert!(!state.pending.submissions.contains_key(&submission_id));
        assert!(state.forge.active_submission.is_none());
    }

    #[test]
    fn runs_refresh_preserves_pending_submission_and_acceptance_deduplicates_server_run() {
        let mut state = ready_state();
        state.forge.draft = "refresh-safe run".to_owned();
        let (request_id, submission_id) =
            match reduce(&mut state, AppIntent::Create).into_iter().next() {
                Some(Effect::Runtime(RuntimeCommand::CreateRun {
                    request_id,
                    submission_id,
                    ..
                })) => (request_id, submission_id),
                _ => panic!("Create command"),
            };
        let pending_run_id = format!("pending-{}", submission_id.as_str());
        let workspace_id = state.workspace_id.clone();

        let empty_refresh = RequestId::new();
        state.pending.run_list = Some(empty_refresh.clone());
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id: workspace_id.clone(),
                request_id: empty_refresh,
                runs: Vec::new(),
            }),
        );
        assert!(state.project.runs.iter().any(|run| {
            run.run_id == pending_run_id && run.submission_id.as_ref() == Some(&submission_id)
        }));

        let run_id = "run-visible-before-accepted-event".to_owned();
        let server_refresh = RequestId::new();
        state.pending.run_list = Some(server_refresh.clone());
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id: workspace_id.clone(),
                request_id: server_refresh,
                runs: vec![RunNode {
                    run_id: run_id.clone(),
                    submission_id: None,
                    generation: Some("ver-from-refresh".to_owned()),
                    parent_run_id: None,
                    title: "Server-visible run".to_owned(),
                    truth: RunTruth::Running,
                    local_only: false,
                    created_at_ms: 2,
                }],
            }),
        );
        assert_eq!(state.project.runs.len(), 2);

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunAccepted {
                workspace_id,
                request_id: request_id.clone(),
                submission_id: submission_id.clone(),
                run_id: run_id.clone(),
            }),
        );
        assert_eq!(
            state
                .project
                .runs
                .iter()
                .filter(|run| run.run_id == run_id)
                .count(),
            1
        );
        let run = state
            .project
            .runs
            .iter()
            .find(|run| run.run_id == run_id)
            .expect("accepted run remains visible");
        assert_eq!(run.submission_id.as_ref(), Some(&submission_id));
        assert_eq!(run.truth, RunTruth::Running);
        assert_eq!(run.generation.as_deref(), Some("ver-from-refresh"));
        assert_eq!(
            state.project.selected_run_id.as_deref(),
            Some(run_id.as_str())
        );
        assert_eq!(state.selection.run_id.as_deref(), Some(run_id.as_str()));
        assert_eq!(
            state.selection.generation.as_deref(),
            Some("ver-from-refresh")
        );
        assert_eq!(
            state.pending.submissions.get(&submission_id),
            Some(&request_id)
        );

        let accepted_refresh = RequestId::new();
        state.pending.run_list = Some(accepted_refresh.clone());
        let workspace_id = state.workspace_id.clone();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id,
                request_id: accepted_refresh,
                runs: vec![RunNode {
                    run_id: run_id.clone(),
                    submission_id: None,
                    generation: Some("ver-after-accepted-refresh".to_owned()),
                    parent_run_id: None,
                    title: "Refreshed server run".to_owned(),
                    truth: RunTruth::Running,
                    local_only: false,
                    created_at_ms: 3,
                }],
            }),
        );
        assert_eq!(state.project.runs.len(), 1);
        assert_eq!(
            state.project.runs[0].submission_id.as_ref(),
            Some(&submission_id)
        );
        assert_eq!(
            state.pending.submissions.get(&submission_id),
            Some(&request_id)
        );

        let effects = reduce(&mut state, AppIntent::StopWatching);
        assert!(matches!(
            effects.first(),
            Some(Effect::CancelRuntimeWatch {
                run_id: cancelled_run,
                request_id: Some(cancelled_request),
            }) if cancelled_run == &run_id && cancelled_request == &request_id
        ));
        assert!(state.pending.submissions.is_empty());
        assert!(state.forge.active_submission.is_none());
    }

    #[test]
    fn run_admission_and_refresh_preserve_the_exact_project_run_bound() {
        fn terminal_run(index: usize) -> RunNode {
            RunNode {
                run_id: format!("run-cap-{index}"),
                submission_id: None,
                generation: Some(format!("ver-cap-{index}")),
                parent_run_id: None,
                title: format!("Bounded run {index}"),
                truth: RunTruth::Passed,
                local_only: false,
                created_at_ms: index as u64,
            }
        }

        let mut accepted = ready_state();
        accepted.project.runs = (0..crate::validation::MAX_PROJECT_RUNS - 1)
            .map(terminal_run)
            .collect();
        accepted.forge.draft = "last admissible run".to_owned();
        let (request_id, submission_id) =
            match reduce(&mut accepted, AppIntent::Create).into_iter().next() {
                Some(Effect::Runtime(RuntimeCommand::CreateRun {
                    request_id,
                    submission_id,
                    ..
                })) => (request_id, submission_id),
                _ => panic!("last bounded Create command"),
            };
        assert_eq!(
            accepted.project.runs.len(),
            crate::validation::MAX_PROJECT_RUNS
        );
        let workspace_id = accepted.workspace_id.clone();
        reduce(
            &mut accepted,
            AppIntent::Runtime(RuntimeEvent::RunAccepted {
                workspace_id,
                request_id,
                submission_id,
                run_id: "run-cap-accepted".to_owned(),
            }),
        );
        assert_eq!(
            accepted.project.runs.len(),
            crate::validation::MAX_PROJECT_RUNS
        );

        let mut full = ready_state();
        full.project.runs = (0..crate::validation::MAX_PROJECT_RUNS)
            .map(terminal_run)
            .collect();
        full.forge.draft = "must be rejected at the bound".to_owned();
        assert!(reduce(&mut full, AppIntent::Create).is_empty());
        assert_eq!(full.project.runs.len(), crate::validation::MAX_PROJECT_RUNS);
        assert!(full.pending.submissions.is_empty());
        assert!(full.forge.active_submission.is_none());
        assert!(
            full.notice
                .as_deref()
                .is_some_and(|notice| notice.contains("maximum"))
        );

        let submission_id = SubmissionId::new();
        let submission_request = RequestId::new();
        let protected_run_id = "run-protected-at-tail".to_owned();
        let mut refreshed = ready_state();
        refreshed.project.runs = vec![
            RunNode {
                run_id: "local-protected".to_owned(),
                submission_id: None,
                generation: Some("local-version".to_owned()),
                parent_run_id: None,
                title: "Local protected run".to_owned(),
                truth: RunTruth::FinishedWithoutPass,
                local_only: true,
                created_at_ms: 0,
            },
            RunNode {
                run_id: protected_run_id.clone(),
                submission_id: Some(submission_id.clone()),
                generation: None,
                parent_run_id: None,
                title: "Protected accepted run".to_owned(),
                truth: RunTruth::Accepted,
                local_only: false,
                created_at_ms: 1,
            },
        ];
        refreshed
            .pending
            .submissions
            .insert(submission_id.clone(), submission_request);
        let refresh_request = RequestId::new();
        refreshed.pending.run_list = Some(refresh_request.clone());
        let mut server_runs = (0..crate::validation::MAX_PROJECT_RUNS - 1)
            .map(terminal_run)
            .collect::<Vec<_>>();
        server_runs.push(RunNode {
            run_id: protected_run_id.clone(),
            submission_id: None,
            generation: Some("server-authoritative-generation".to_owned()),
            parent_run_id: None,
            title: "Server authoritative protected run".to_owned(),
            truth: RunTruth::Running,
            local_only: false,
            created_at_ms: u64::MAX,
        });
        let workspace_id = refreshed.workspace_id.clone();
        reduce(
            &mut refreshed,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id,
                request_id: refresh_request,
                runs: server_runs,
            }),
        );
        assert_eq!(
            refreshed.project.runs.len(),
            crate::validation::MAX_PROJECT_RUNS
        );
        assert!(refreshed.project.runs.iter().any(|run| run.local_only));
        let protected = refreshed
            .project
            .runs
            .iter()
            .find(|run| run.run_id == protected_run_id)
            .expect("tail server run is reserved ahead of filler runs");
        assert_eq!(protected.submission_id.as_ref(), Some(&submission_id));
        assert_eq!(protected.truth, RunTruth::Running);
        assert_eq!(
            protected.generation.as_deref(),
            Some("server-authoritative-generation")
        );
    }

    #[test]
    fn unchanged_active_run_poll_is_persistence_inert() {
        let mut state = selected_remote_state();
        state.project.runs[0].truth = RunTruth::Running;
        let request_id = RequestId::new();
        state
            .pending
            .run_watches
            .insert("run-one".to_owned(), request_id.clone());
        state.dirty = false;
        let workspace_id = state.workspace_id.clone();

        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id,
                request_id: request_id.clone(),
                submission_id: None,
                run_id: "run-one".to_owned(),
                generation: Some("ver-one".to_owned()),
                truth: RunTruth::Running,
                detail: None,
            }),
        );
        assert!(effects.is_empty());
        assert!(!state.dirty);
        assert_eq!(state.pending.run_watches.get("run-one"), Some(&request_id));
    }

    #[test]
    fn reducer_rejects_oversized_generation_and_assistant_prompts() {
        let oversized = "x".repeat(crate::validation::MAX_PROMPT_CHARS + 1);

        let mut create_state = ready_state();
        create_state.forge.draft = oversized.clone();
        assert!(reduce(&mut create_state, AppIntent::Create).is_empty());
        assert!(create_state.pending.submissions.is_empty());

        let mut assistant_state = ready_state();
        assistant_state.chat.capability = ResourceState::Ready(AssistantCapability {
            provider_available: true,
            search_available: true,
            reader_available: true,
            upload_available: true,
            detail: "ready".to_owned(),
        });
        assistant_state.chat.draft = oversized;
        assert!(reduce(&mut assistant_state, AppIntent::SendAssistant).is_empty());
        assert!(assistant_state.pending.assistant_start.is_none());
        assert!(assistant_state.chat.messages.is_empty());
    }

    #[test]
    fn retry_identical_reuses_the_immutable_session_attachment_snapshot() {
        let mut state = ready_state();
        state.forge.draft = "a bracket with notes".to_owned();
        state.forge.attachments.push(crate::model::Attachment {
            path: PathBuf::from("notes.md"),
            display_name: "notes.md".to_owned(),
            kind: "document".to_owned(),
            size_bytes: 8,
            sha256: "a".repeat(64),
            state: crate::model::AttachmentState::Pending,
            session_bytes: b"accepted".to_vec(),
        });
        let create_effects = reduce(&mut state, AppIntent::Create);
        let (request_id, submission_id) = match create_effects.first() {
            Some(Effect::Runtime(RuntimeCommand::CreateRun {
                request_id,
                submission_id,
                snapshot,
                ..
            })) => {
                assert_eq!(snapshot.attachments[0].session_bytes, b"accepted");
                (request_id.clone(), submission_id.clone())
            }
            _ => panic!("create command missing"),
        };
        let workspace_id = state.workspace_id.clone();
        assert!(matches!(
            state.pending.retry_snapshot_rollbacks.get(&submission_id),
            Some(None)
        ));
        state.dirty = false;
        let accepted_effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunAccepted {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                submission_id: submission_id.clone(),
                run_id: "run-created".to_owned(),
            }),
        );
        assert!(state.dirty);
        assert!(matches!(
            accepted_effects.as_slice(),
            [Effect::InvalidateStage, Effect::Persist]
        ));
        assert!(state.pending.retry_snapshot_rollbacks.is_empty());
        assert_eq!(
            state
                .forge
                .retry_snapshot
                .as_ref()
                .map(|snapshot| snapshot.text.as_str()),
            Some("a bracket with notes")
        );
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id,
                request_id,
                submission_id: Some(submission_id),
                run_id: "run-created".to_owned(),
                generation: Some("ver-created".to_owned()),
                truth: RunTruth::Passed,
                detail: None,
            }),
        );
        assert!(state.forge.attachments.is_empty());

        let retry_effects = reduce(&mut state, AppIntent::RetryIdentical);
        assert!(matches!(
            retry_effects.first(),
            Some(Effect::Runtime(RuntimeCommand::CreateRun { snapshot, .. }))
                if snapshot.text == "a bracket with notes"
                    && snapshot.attachments[0].session_bytes == b"accepted"
        ));
    }

    #[test]
    fn stale_workspace_and_request_events_do_not_mutate_state() {
        let mut state = AppState::default();
        let effects = reduce(&mut state, AppIntent::Launch);
        let request_id = match effects.first() {
            Some(Effect::Runtime(RuntimeCommand::Launch { request_id, .. })) => request_id.clone(),
            _ => panic!("launch command missing"),
        };
        let original = state.connection.clone();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::Connection {
                workspace_id: WorkspaceId::new(),
                request_id: request_id.clone(),
                state: ConnectionState::Ready {
                    ownership: BackendOwnershipState::External,
                },
            }),
        );
        assert_eq!(state.connection, original);
        let workspace_id = state.workspace_id.clone();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::Connection {
                workspace_id,
                request_id: RequestId::new(),
                state: ConnectionState::Ready {
                    ownership: BackendOwnershipState::External,
                },
            }),
        );
        assert_eq!(state.connection, original);
    }

    #[test]
    fn only_latest_resource_requests_can_publish_for_the_same_selection() {
        let mut state = selected_remote_state();
        let first = reduce(&mut state, AppIntent::ReloadSelectedResources);
        let first_resources = first
            .iter()
            .find_map(|effect| match effect {
                Effect::Runtime(RuntimeCommand::LoadRunResources { request_id, .. }) => {
                    Some(request_id.clone())
                }
                _ => None,
            })
            .expect("first resources request");
        let first_history = first
            .iter()
            .find_map(|effect| match effect {
                Effect::Runtime(RuntimeCommand::LoadHistory { request_id, .. }) => {
                    Some(request_id.clone())
                }
                _ => None,
            })
            .expect("first history request");
        let second = reduce(&mut state, AppIntent::ReloadSelectedResources);
        let second_resources = second
            .iter()
            .find_map(|effect| match effect {
                Effect::Runtime(RuntimeCommand::LoadRunResources { request_id, .. }) => {
                    Some(request_id.clone())
                }
                _ => None,
            })
            .expect("second resources request");
        let second_history = second
            .iter()
            .find_map(|effect| match effect {
                Effect::Runtime(RuntimeCommand::LoadHistory { request_id, .. }) => {
                    Some(request_id.clone())
                }
                _ => None,
            })
            .expect("second history request");
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;

        for request_id in [first_resources, second_resources.clone()] {
            reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::RunResourcesLoaded {
                    workspace_id: workspace_id.clone(),
                    request_id,
                    selection_generation,
                    run_id: "run-one".to_owned(),
                    generation: "ver-one".to_owned(),
                    run: ResourceState::Ready(serde_json::json!({"request": "ready"})),
                    parts: ResourceState::Ready(serde_json::json!({"parts": []})),
                    checks: ResourceState::Unavailable("checks unavailable".to_owned()),
                    report: ResourceState::Ready("report".to_owned()),
                    artifacts: ResourceState::Ready(Vec::new()),
                    edit_targets: ResourceState::Ready(Vec::new()),
                }),
            );
        }
        assert!(matches!(state.evidence.run, ResourceState::Ready(_)));

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::HistoryLoaded {
                workspace_id: workspace_id.clone(),
                request_id: first_history,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                history: ResourceState::Unavailable("stale history".to_owned()),
            }),
        );
        assert!(matches!(
            &state.evidence.history,
            ResourceState::Loading(active) if active == &second_history
        ));
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::HistoryLoaded {
                workspace_id,
                request_id: second_history,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                history: ResourceState::Unavailable("current history".to_owned()),
            }),
        );
        assert_eq!(
            state.evidence.history,
            ResourceState::Unavailable("current history".to_owned())
        );
    }

    #[test]
    fn durable_command_initiations_mark_clean_state_dirty_and_persist() {
        let has_persist = |effects: &[Effect]| {
            effects
                .iter()
                .any(|effect| matches!(effect, Effect::Persist))
        };

        let mut assistant = ready_state();
        assistant.chat.draft = "persist this user message".to_owned();
        assistant.chat.capability = ResourceState::Ready(AssistantCapability {
            provider_available: true,
            search_available: true,
            reader_available: true,
            upload_available: true,
            detail: "ready".to_owned(),
        });
        assistant.dirty = false;
        let effects = reduce(&mut assistant, AppIntent::SendAssistant);
        assert!(assistant.dirty && has_persist(&effects));

        let mut cancel = ready_state();
        cancel.chat.active_turn = Some(TurnId::parse("turn-cancel").expect("turn id"));
        cancel.dirty = false;
        let effects = reduce(&mut cancel, AppIntent::CancelAssistant);
        assert!(cancel.dirty && has_persist(&effects));

        let artifact = ArtifactRecord {
            name: "part.stl".to_owned(),
            size_bytes: Some(84),
            sha256: Some("a".repeat(64)),
            immutable_url: None,
            saved_path: None,
        };
        let mut download = selected_remote_state();
        download.dirty = false;
        let effects = reduce(&mut download, AppIntent::ViewArtifact(artifact));
        assert!(download.dirty && has_persist(&effects));

        let mut package = selected_remote_state();
        package.dirty = false;
        let effects = reduce(
            &mut package,
            AppIntent::SavePackage(PathBuf::from("package.zip")),
        );
        assert!(package.dirty && has_persist(&effects));

        let mut create = ready_state();
        create.forge.draft = "a durable create activity".to_owned();
        create.dirty = false;
        let effects = reduce(&mut create, AppIntent::Create);
        assert!(create.dirty && has_persist(&effects));

        let mut resources = selected_remote_state();
        resources.evidence.run = ResourceState::Ready(serde_json::json!({"old": "run"}));
        resources.evidence.parts = ResourceState::Ready(serde_json::json!({"old": "parts"}));
        resources.dirty = false;
        let effects = reduce(&mut resources, AppIntent::ReloadSelectedResources);
        assert!(resources.dirty && has_persist(&effects));
        assert!(matches!(resources.evidence.run, ResourceState::Loading(_)));
    }

    #[test]
    fn stable_runtime_results_from_clean_state_mark_dirty_and_persist() {
        let assert_persisted = |state: &AppState, effects: &[Effect]| {
            assert!(state.dirty);
            assert!(
                effects
                    .iter()
                    .any(|effect| matches!(effect, Effect::Persist))
            );
        };
        let mut state = selected_remote_state();
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;

        let resources_request = RequestId::new();
        state.evidence.run = ResourceState::Loading(resources_request.clone());
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunResourcesLoaded {
                workspace_id: workspace_id.clone(),
                request_id: resources_request,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                run: ResourceState::Ready(serde_json::json!({"run": "ready"})),
                parts: ResourceState::Ready(serde_json::json!({"parts": []})),
                checks: ResourceState::Unavailable("checks unavailable".to_owned()),
                report: ResourceState::Ready("report".to_owned()),
                artifacts: ResourceState::Ready(Vec::new()),
                edit_targets: ResourceState::Ready(Vec::new()),
            }),
        );
        assert_persisted(&state, &effects);

        let history_request = RequestId::new();
        state.evidence.history = ResourceState::Loading(history_request.clone());
        state.dirty = false;
        let history = match crate::model::fixture_state().evidence.history {
            ResourceState::Ready(history) => history,
            _ => panic!("fixture history"),
        };
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::HistoryLoaded {
                workspace_id: workspace_id.clone(),
                request_id: history_request,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                history: ResourceState::Ready(history),
            }),
        );
        assert_persisted(&state, &effects);

        let branch_request = RequestId::new();
        state.pending.history_branch = Some(branch_request.clone());
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::HistoryBranchCreated {
                workspace_id: workspace_id.clone(),
                request_id: branch_request,
                selection_generation,
                run_id: "run-one".to_owned(),
                branch: crate::model::HistoryBranchView {
                    name: "persisted-branch".to_owned(),
                    tip: "a".repeat(40),
                },
            }),
        );
        assert_persisted(&state, &effects);

        let commit_request = RequestId::new();
        state.pending.history_commit = Some(commit_request.clone());
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::HistoryCommitLoaded {
                workspace_id: workspace_id.clone(),
                request_id: commit_request,
                selection_generation,
                run_id: "run-one".to_owned(),
                commit: serde_json::json!({"oid": "persisted-commit"}),
            }),
        );
        assert_persisted(&state, &effects);

        let compare_request = RequestId::new();
        state.pending.history_compare = Some(compare_request.clone());
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::HistoryComparisonLoaded {
                workspace_id: workspace_id.clone(),
                request_id: compare_request,
                selection_generation,
                run_id: "run-one".to_owned(),
                comparison: serde_json::json!({"changed": true}),
            }),
        );
        assert_persisted(&state, &effects);

        let merge_request = RequestId::new();
        state.pending.history_merge = Some(merge_request.clone());
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::HistoryMergePreviewLoaded {
                workspace_id: workspace_id.clone(),
                request_id: merge_request,
                selection_generation,
                run_id: "run-one".to_owned(),
                preview: serde_json::json!({"requires_regeneration": true}),
            }),
        );
        assert_persisted(&state, &effects);

        let capability_request = RequestId::new();
        state.pending.assistant_capabilities = Some(capability_request.clone());
        state.chat.capability = ResourceState::Loading(capability_request.clone());
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantCapabilitiesLoaded {
                workspace_id: workspace_id.clone(),
                request_id: capability_request,
                capability: ResourceState::Ready(AssistantCapability {
                    provider_available: true,
                    search_available: false,
                    reader_available: true,
                    upload_available: false,
                    detail: "loaded".to_owned(),
                }),
            }),
        );
        assert_persisted(&state, &effects);

        let failed_request = RequestId::new();
        state.evidence.run = ResourceState::Loading(failed_request.clone());
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::Failed {
                workspace_id,
                request_id: failed_request,
                submission_id: None,
                operation: "Load run".to_owned(),
                message: "failed result".to_owned(),
            }),
        );
        assert_persisted(&state, &effects);

        state.stage.error = None;
        state.dirty = false;
        let effects = reduce(
            &mut state,
            AppIntent::StageRenderFailed("render failed".to_owned()),
        );
        assert_persisted(&state, &effects);
    }

    #[test]
    fn assistant_send_requires_capability_and_monotonic_matching_turn_events() {
        let mut unavailable = ready_state();
        unavailable.chat.draft = "hello".to_owned();
        unavailable.chat.capability = ResourceState::Ready(AssistantCapability {
            provider_available: false,
            search_available: false,
            reader_available: false,
            upload_available: false,
            detail: "provider unavailable".to_owned(),
        });
        assert!(reduce(&mut unavailable, AppIntent::SendAssistant).is_empty());
        assert_eq!(unavailable.chat.draft, "hello");

        let mut state = ready_state();
        state.chat.draft = "inspect this design".to_owned();
        state.chat.capability = ResourceState::Ready(AssistantCapability {
            provider_available: true,
            search_available: true,
            reader_available: true,
            upload_available: true,
            detail: "ready".to_owned(),
        });
        let effects = reduce(&mut state, AppIntent::SendAssistant);
        let request_id = match effects.first() {
            Some(Effect::Runtime(RuntimeCommand::SendAssistant {
                request_id,
                message,
                ..
            })) => {
                assert_eq!(message, "inspect this design");
                request_id.clone()
            }
            _ => panic!("assistant command missing"),
        };
        assert_eq!(state.chat.draft, "inspect this design");
        let workspace_id = state.workspace_id.clone();
        let turn_id = TurnId::parse("turn-reducer").expect("valid turn id");
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantTurnStarted {
                workspace_id: workspace_id.clone(),
                request_id: RequestId::new(),
                turn_id: turn_id.clone(),
            }),
        );
        assert_eq!(state.chat.draft, "inspect this design");
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantTurnStarted {
                workspace_id: workspace_id.clone(),
                request_id,
                turn_id: turn_id.clone(),
            }),
        );
        assert!(state.chat.draft.is_empty());
        assert_eq!(state.chat.active_turn.as_ref(), Some(&turn_id));

        state.dirty = false;
        let frame_effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantFrame {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 2,
                event_type: "text_delta".to_owned(),
                data: serde_json::Map::from_iter([(
                    "text".to_owned(),
                    serde_json::json!("current"),
                )]),
            }),
        );
        assert!(state.dirty);
        assert!(matches!(frame_effects.as_slice(), [Effect::Persist]));
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantFrame {
                workspace_id,
                turn_id,
                sequence: 1,
                event_type: "text_delta".to_owned(),
                data: serde_json::Map::from_iter([("text".to_owned(), serde_json::json!("stale"))]),
            }),
        );
        assert_eq!(state.chat.last_sequence, 2);
        assert_eq!(
            state
                .chat
                .messages
                .last()
                .map(|message| message.text.as_str()),
            Some("current")
        );
    }

    #[test]
    fn offline_assistant_retry_persists_the_restored_draft() {
        let mut state = AppState::default();
        let turn_id = TurnId::parse("turn-offline-retry").expect("turn id");
        state.chat.push_message(ChatMessage {
            message_id: "retry-user".to_owned(),
            role: ChatRole::User,
            text: "retry this exact prompt".to_owned(),
            created_at_ms: 0,
            status: MessageStatus::Complete,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        state.chat.push_message(ChatMessage {
            message_id: "retry-assistant".to_owned(),
            role: ChatRole::Assistant,
            text: "failed".to_owned(),
            created_at_ms: 1,
            status: MessageStatus::Failed("offline".to_owned()),
            turn_id: Some(turn_id),
            citations: Vec::new(),
        });
        state.dirty = false;

        let effects = reduce(&mut state, AppIntent::RetryAssistant);

        assert_eq!(state.chat.draft, "retry this exact prompt");
        assert!(state.pending.assistant_start.is_none());
        assert!(state.dirty);
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
    }

    #[test]
    fn assistant_send_is_stage_inert_and_each_stl_announcement_begins_a_candidate() {
        let mut state = ready_state();
        state.chat.draft = "a text-only question".to_owned();
        state.chat.capability = ResourceState::Ready(AssistantCapability {
            provider_available: true,
            search_available: true,
            reader_available: true,
            upload_available: true,
            detail: "ready".to_owned(),
        });
        let send_effects = reduce(&mut state, AppIntent::SendAssistant);
        assert!(matches!(
            send_effects.as_slice(),
            [
                Effect::Runtime(RuntimeCommand::SendAssistant { .. }),
                Effect::Persist
            ]
        ));
        assert!(send_effects.iter().all(|effect| !matches!(
            effect,
            Effect::BeginStagePreparation(_) | Effect::InvalidateStage
        )));

        let turn_id = TurnId::parse("turn-two-stls").expect("turn id");
        state.chat.push_message(ChatMessage {
            message_id: "assistant-two-stls".to_owned(),
            role: ChatRole::Assistant,
            text: String::new(),
            created_at_ms: 0,
            status: MessageStatus::Streaming,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        for (sequence, artifact_id) in [(7, "first"), (8, "second")] {
            let metadata = serde_json::json!({
                "artifact_id": artifact_id,
                "kind": "stl",
                "generation": "gen-two-stls",
                "sha256": "a".repeat(64),
            });
            let effects = reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                    workspace_id: workspace_id.clone(),
                    turn_id: turn_id.clone(),
                    sequence,
                    selection_generation,
                    metadata: metadata.clone(),
                }),
            );
            assert!(matches!(
                effects.as_slice(),
                [Effect::BeginStagePreparation(
                    RuntimeCommand::PrepareAssistantArtifact {
                        sequence: event_sequence,
                        replacement_token: None,
                        ..
                    }
                )] if *event_sequence == sequence
            ));
            let replay = reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                    workspace_id: workspace_id.clone(),
                    turn_id: turn_id.clone(),
                    sequence,
                    selection_generation,
                    metadata,
                }),
            );
            assert!(replay.is_empty());

            let conflicting_replay = reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                    workspace_id: workspace_id.clone(),
                    turn_id: turn_id.clone(),
                    sequence,
                    selection_generation,
                    metadata: serde_json::json!({
                        "artifact_id": format!("conflict-{artifact_id}"),
                        "kind": "stl",
                    }),
                }),
            );
            assert!(conflicting_replay.is_empty());
        }
        assert_eq!(state.pending.assistant_artifact_admissions.len(), 2);
    }

    #[test]
    fn assistant_artifact_admission_cap_never_evicts_preparing_identity() {
        let mut state = ready_state();
        let turn_id = TurnId::parse("turn-artifact-admission-cap").expect("turn id");
        state.chat.push_message(ChatMessage {
            message_id: "assistant-artifact-admission-cap".to_owned(),
            role: ChatRole::Assistant,
            text: String::new(),
            created_at_ms: 0,
            status: MessageStatus::Streaming,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        for index in 0..crate::validation::MAX_ASSISTANT_ARTIFACTS {
            let sequence = u64::try_from(index).expect("bounded artifact sequence") + 1;
            let effects = reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                    workspace_id: workspace_id.clone(),
                    turn_id: turn_id.clone(),
                    sequence,
                    selection_generation,
                    metadata: serde_json::json!({
                        "artifact_id": format!("artifact-{sequence}"),
                        "kind": "stl",
                    }),
                }),
            );
            assert!(matches!(
                effects.as_slice(),
                [Effect::BeginStagePreparation(_)]
            ));
        }

        let overflow_sequence = 10_000;
        let overflow = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: overflow_sequence,
                selection_generation,
                metadata: serde_json::json!({
                    "artifact_id": "artifact-overflow",
                    "kind": "stl",
                }),
            }),
        );
        assert!(overflow.is_empty());
        assert_eq!(
            state.pending.assistant_artifact_admissions.len(),
            crate::validation::MAX_ASSISTANT_ARTIFACTS
        );
        assert!(
            !state
                .pending
                .assistant_artifact_admissions
                .contains_key(&(turn_id.clone(), overflow_sequence))
        );
        assert_eq!(
            state
                .pending
                .assistant_artifact_admissions
                .get(&(turn_id.clone(), 1))
                .map(|admission| admission.status),
            Some(AssistantArtifactAdmissionStatus::Preparing)
        );

        let replay = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                workspace_id,
                turn_id: turn_id.clone(),
                sequence: 1,
                selection_generation,
                metadata: serde_json::json!({
                    "artifact_id": "artifact-1",
                    "kind": "stl",
                }),
            }),
        );
        assert!(replay.is_empty());
        assert_eq!(
            state
                .pending
                .assistant_artifact_admissions
                .get(&(turn_id, 1))
                .map(|admission| admission.status),
            Some(AssistantArtifactAdmissionStatus::Preparing)
        );
    }

    #[test]
    fn failed_artifact_watermark_blocks_replay_beyond_admission_cap() {
        let mut state = ready_state();
        let turn_id = TurnId::parse("turn-failed-artifact-window").expect("turn id");
        state.chat.push_message(ChatMessage {
            message_id: "assistant-failed-artifact-window".to_owned(),
            role: ChatRole::Assistant,
            text: String::new(),
            created_at_ms: 0,
            status: MessageStatus::Complete,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        let terminal_sequence = u64::try_from(crate::validation::MAX_ASSISTANT_ARTIFACTS + 16)
            .expect("bounded terminal sequence");
        for sequence in 1..=terminal_sequence {
            let artifact_id = format!("failed-artifact-{sequence}");
            let announced = reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                    workspace_id: workspace_id.clone(),
                    turn_id: turn_id.clone(),
                    sequence,
                    selection_generation,
                    metadata: serde_json::json!({
                        "artifact_id": artifact_id,
                        "kind": "step",
                    }),
                }),
            );
            assert!(matches!(
                announced.as_slice(),
                [Effect::Runtime(
                    RuntimeCommand::PrepareAssistantArtifact { .. }
                )]
            ));
            let failed = reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::AssistantArtifactFailed {
                    workspace_id: workspace_id.clone(),
                    turn_id: turn_id.clone(),
                    sequence,
                    selection_generation,
                    artifact_id: Some(format!("failed-artifact-{sequence}")),
                    operation: "Verify assistant artifact".to_owned(),
                    message: "digest mismatch".to_owned(),
                }),
            );
            assert!(matches!(failed.as_slice(), [Effect::Persist]));
        }
        assert!(state.pending.assistant_artifact_admissions.is_empty());
        assert_eq!(
            state
                .pending
                .assistant_artifact_watermarks
                .get(&turn_id)
                .copied()
                .flatten(),
            Some(terminal_sequence)
        );

        state.dirty = false;
        let replay = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 1,
                selection_generation,
                metadata: serde_json::json!({
                    "artifact_id": "failed-artifact-1",
                    "kind": "step",
                }),
            }),
        );
        assert!(replay.is_empty());
        let failed_replay = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactFailed {
                workspace_id,
                turn_id,
                sequence: 1,
                selection_generation,
                artifact_id: Some("failed-artifact-1".to_owned()),
                operation: "Verify assistant artifact".to_owned(),
                message: "digest mismatch".to_owned(),
            }),
        );
        assert!(failed_replay.is_empty());
        assert!(!state.dirty);
    }

    #[test]
    fn prepared_assistant_artifact_replay_never_stages_twice() {
        let mut state = ready_state();
        let turn_id = TurnId::parse("turn-prepared-replay").expect("turn id");
        state.chat.push_message(ChatMessage {
            message_id: "assistant-prepared-replay".to_owned(),
            role: ChatRole::Assistant,
            text: String::new(),
            created_at_ms: 0,
            status: MessageStatus::Complete,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        let announced = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 11,
                selection_generation,
                metadata: serde_json::json!({
                    "artifact_id": "artifact-replay",
                    "kind": "stl",
                    "generation": "gen-replay",
                    "sha256": "a".repeat(64),
                }),
            }),
        );
        assert!(matches!(
            announced.as_slice(),
            [Effect::BeginStagePreparation(_)]
        ));

        let token = replacement_token();
        let first = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactPrepared {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 11,
                selection_generation,
                kind: "stl".to_owned(),
                generation: "gen-replay".to_owned(),
                path: PathBuf::from("artifact-replay.stl"),
                display_name: "artifact-replay.stl".to_owned(),
                triangle_count: Some(1),
                prepared_mesh: Some(prepared_triangle("artifact-replay.stl")),
                size_bytes: 128,
                sha256: "a".repeat(64),
                replacement_token: Some(token),
            }),
        );
        assert!(matches!(
            first.as_slice(),
            [Effect::Persist, Effect::StagePrepared(_)]
        ));
        assert_eq!(state.chat.artifacts.len(), 1);

        state.dirty = false;
        let replay = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactPrepared {
                workspace_id,
                turn_id,
                sequence: 11,
                selection_generation,
                kind: "stl".to_owned(),
                generation: "gen-replay".to_owned(),
                path: PathBuf::from("artifact-replay.stl"),
                display_name: "artifact-replay.stl".to_owned(),
                triangle_count: Some(1),
                prepared_mesh: Some(prepared_triangle("artifact-replay.stl")),
                size_bytes: 128,
                sha256: "a".repeat(64),
                replacement_token: Some(token),
            }),
        );
        assert!(replay.is_empty());
        assert_eq!(state.chat.artifacts.len(), 1);
        assert!(!state.dirty);
    }

    #[test]
    fn refinement_binds_exact_parent_generation_branch_and_preserves_edits_on_409() {
        let mut state = selected_remote_state();
        state.evidence.edit_targets = ResourceState::Ready(vec![EditTargetDraft {
            entity: "part-a".to_owned(),
            field: "enabled".to_owned(),
            original: serde_json::json!(false),
            edited: serde_json::json!(true),
            value_type: EditValueType::Boolean,
        }]);
        state.evidence.history = crate::model::fixture_state().evidence.history;
        let effects = reduce(&mut state, AppIntent::SubmitRefinement);
        let (request_id, submission_id) = match effects.first() {
            Some(Effect::Runtime(RuntimeCommand::RefineRun {
                request_id,
                submission_id,
                parent_run_id,
                parent_generation,
                history_branch,
                edits,
                ..
            })) => {
                assert_eq!(parent_run_id, "run-one");
                assert_eq!(parent_generation, "ver-one");
                assert_eq!(history_branch.as_deref(), Some("main"));
                assert_eq!(edits.len(), 1);
                (request_id.clone(), submission_id.clone())
            }
            _ => panic!("refinement command missing"),
        };
        let workspace_id = state.workspace_id.clone();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::Failed {
                workspace_id,
                request_id,
                submission_id: Some(submission_id.clone()),
                operation: "Refine run".to_owned(),
                message: "HTTP 409 stale generation".to_owned(),
            }),
        );
        assert_eq!(state.selection.run_id.as_deref(), Some("run-one"));
        assert!(matches!(
            &state.evidence.edit_targets,
            ResourceState::Ready(targets) if targets[0].edited == serde_json::json!(true)
        ));
        assert!(state.project.runs.iter().any(|run| {
            run.submission_id.as_ref() == Some(&submission_id) && run.truth == RunTruth::Failed
        }));
    }

    #[test]
    fn refinement_rejects_malformed_or_oversized_typed_values() {
        let mut state = selected_remote_state();
        state.evidence.edit_targets = ResourceState::Ready(vec![EditTargetDraft {
            entity: "part-a".to_owned(),
            field: "label".to_owned(),
            original: serde_json::json!("old"),
            edited: serde_json::Value::String(
                "x".repeat(crate::validation::MAX_EDIT_STRING_CHARS + 1),
            ),
            value_type: EditValueType::String,
        }]);
        assert!(reduce(&mut state, AppIntent::SubmitRefinement).is_empty());
        assert!(state.pending.submissions.is_empty());

        if let ResourceState::Ready(targets) = &mut state.evidence.edit_targets {
            targets[0].edited = serde_json::json!("valid");
            targets[0].entity = "x".repeat(crate::validation::MAX_EDIT_TARGET_CHARS + 1);
        }
        assert!(reduce(&mut state, AppIntent::SubmitRefinement).is_empty());
        assert!(state.pending.submissions.is_empty());
    }

    #[test]
    fn only_latest_artifact_transfer_can_replace_the_stage() {
        let mut state = selected_remote_state();
        let artifact = |name: &str| ArtifactRecord {
            name: name.to_owned(),
            size_bytes: None,
            sha256: Some("a".repeat(64)),
            immutable_url: None,
            saved_path: None,
        };
        let first = reduce(&mut state, AppIntent::ViewArtifact(artifact("first.stl")));
        let second = reduce(&mut state, AppIntent::ViewArtifact(artifact("second.stl")));
        let transfer = |effects: &[Effect]| match effects.first() {
            Some(Effect::BeginStagePreparation(RuntimeCommand::DownloadArtifact {
                request_id,
                transfer_id,
                ..
            })) => (request_id.clone(), transfer_id.clone()),
            _ => panic!("artifact transfer missing"),
        };
        let (first_request, first_transfer) = transfer(&first);
        let (second_request, second_transfer) = transfer(&second);
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RemoteStlPrepared {
                workspace_id: workspace_id.clone(),
                request_id: first_request,
                transfer_id: first_transfer,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                path: PathBuf::from("first.stl"),
                display_name: "first.stl".to_owned(),
                triangle_count: 1,
                prepared_mesh: prepared_triangle("first.stl"),
                digest_verified: true,
                replacement_token: Some(replacement_token()),
            }),
        );
        assert!(state.stage.last_valid_local_stl.is_none());
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RemoteStlPrepared {
                workspace_id,
                request_id: second_request,
                transfer_id: second_transfer,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                path: PathBuf::from("second.stl"),
                display_name: "second.stl".to_owned(),
                triangle_count: 2,
                prepared_mesh: prepared_triangle("second.stl"),
                digest_verified: true,
                replacement_token: Some(replacement_token()),
            }),
        );
        let commit = match effects.into_iter().next() {
            Some(Effect::StagePrepared(replacement)) => replacement.commit,
            _ => panic!("current transfer did not stage a GPU replacement"),
        };
        let camera = state.stage.camera.clone();
        reduce(
            &mut state,
            AppIntent::StageApplied {
                commit,
                snapshot: StageViewportSnapshot {
                    camera,
                    wireframe: false,
                    selected_mesh_index: None,
                    mesh_count: 1,
                    triangle_count: 2,
                    projection: "1 mesh, 2 triangles".to_owned(),
                },
            },
        );
        assert_eq!(
            state.stage.last_valid_local_stl,
            Some(PathBuf::from("second.stl"))
        );
        assert_eq!(state.stage.triangle_count, 2);
    }

    #[test]
    fn stable_stage_preparation_failures_mark_clean_state_dirty_and_persist() {
        let assert_failure = |state: &AppState, effects: &[Effect]| {
            assert!(state.stage.error.is_some());
            assert!(state.dirty);
            assert!(matches!(effects, [Effect::Persist]));
        };

        let mut local = ready_state();
        let request_id = match reduce(
            &mut local,
            AppIntent::ImportLocalStls(vec![PathBuf::from("local.stl")]),
        )
        .into_iter()
        .next()
        {
            Some(Effect::BeginStagePreparation(RuntimeCommand::ImportLocalStls {
                request_id,
                ..
            })) => request_id,
            _ => panic!("local preparation command"),
        };
        local.dirty = false;
        let workspace_id = local.workspace_id.clone();
        let selection_generation = local.selection.generation_token;
        let effects = reduce(
            &mut local,
            AppIntent::Runtime(RuntimeEvent::LocalStlsPrepared {
                workspace_id,
                request_id,
                selection_generation,
                paths: vec![PathBuf::from("local.stl")],
                display_names: vec!["local.stl".to_owned()],
                triangle_counts: vec![1],
                prepared_meshes: vec![prepared_triangle("local.stl")],
                replacement_token: None,
            }),
        );
        assert_failure(&local, &effects);

        let mut restored = ready_state();
        let request_id = RequestId::new();
        restored.pending.stage_restore = Some(request_id.clone());
        restored.dirty = false;
        let workspace_id = restored.workspace_id.clone();
        let selection_generation = restored.selection.generation_token;
        let effects = reduce(
            &mut restored,
            AppIntent::Runtime(RuntimeEvent::RestoredStlsPrepared {
                workspace_id,
                request_id,
                selection_generation,
                paths: vec![PathBuf::from("restored.stl")],
                display_names: vec!["restored.stl".to_owned()],
                triangle_counts: vec![1],
                prepared_meshes: vec![prepared_triangle("restored.stl")],
                replacement_token: None,
            }),
        );
        assert_failure(&restored, &effects);
        assert!(restored.pending.stage_restore.is_none());

        let mut remote = selected_remote_state();
        let transfer = reduce(
            &mut remote,
            AppIntent::ViewArtifact(ArtifactRecord {
                name: "remote.stl".to_owned(),
                size_bytes: Some(84),
                sha256: Some("a".repeat(64)),
                immutable_url: None,
                saved_path: None,
            }),
        );
        let (request_id, transfer_id) = match transfer.first() {
            Some(Effect::BeginStagePreparation(RuntimeCommand::DownloadArtifact {
                request_id,
                transfer_id,
                ..
            })) => (request_id.clone(), transfer_id.clone()),
            _ => panic!("remote preparation command"),
        };
        remote.dirty = false;
        let workspace_id = remote.workspace_id.clone();
        let selection_generation = remote.selection.generation_token;
        let effects = reduce(
            &mut remote,
            AppIntent::Runtime(RuntimeEvent::RemoteStlPrepared {
                workspace_id,
                request_id,
                transfer_id,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                path: PathBuf::from("remote.stl"),
                display_name: "remote.stl".to_owned(),
                triangle_count: 1,
                prepared_mesh: prepared_triangle("remote.stl"),
                digest_verified: true,
                replacement_token: None,
            }),
        );
        assert_failure(&remote, &effects);
        assert!(remote.pending.stage_transfer.is_none());
    }

    #[test]
    fn package_completion_requires_the_matching_request_and_exact_bytes() {
        let mut state = selected_remote_state();
        let effects = reduce(
            &mut state,
            AppIntent::SavePackage(PathBuf::from("package.zip")),
        );
        let (request_id, transfer_id) = match effects.first() {
            Some(Effect::Runtime(RuntimeCommand::DownloadPackage {
                request_id,
                transfer_id,
                ..
            })) => (request_id.clone(), transfer_id.clone()),
            _ => panic!("package command missing"),
        };
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        let output = SavedOutput {
            path: PathBuf::from("package.zip"),
            exact_bytes_preserved: true,
            digest_verified: false,
        };
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::PackageSaved {
                workspace_id: workspace_id.clone(),
                request_id: RequestId::new(),
                transfer_id: crate::ids::TransferId::new(),
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                output: output.clone(),
            }),
        );
        assert!(matches!(state.evidence.package, ResourceState::Loading(_)));
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::PackageSaved {
                workspace_id,
                request_id,
                transfer_id,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                output: output.clone(),
            }),
        );
        assert_eq!(state.evidence.package, ResourceState::Ready(output));

        let effects = reduce(
            &mut state,
            AppIntent::SavePackage(PathBuf::from("unverified-package.zip")),
        );
        let (request_id, transfer_id) = match effects.first() {
            Some(Effect::Runtime(RuntimeCommand::DownloadPackage {
                request_id,
                transfer_id,
                ..
            })) => (request_id.clone(), transfer_id.clone()),
            _ => panic!("second package command missing"),
        };
        state.dirty = false;
        let workspace_id = state.workspace_id.clone();
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::PackageSaved {
                workspace_id,
                request_id,
                transfer_id,
                selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                output: SavedOutput {
                    path: PathBuf::from("unverified-package.zip"),
                    exact_bytes_preserved: false,
                    digest_verified: false,
                },
            }),
        );
        assert!(matches!(state.evidence.package, ResourceState::Failed(_)));
        assert!(state.dirty);
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
    }

    #[test]
    fn stale_package_completion_retires_its_transfer_without_mutating_new_selection() {
        let mut state = selected_remote_state();
        let (request_id, transfer_id) = match reduce(
            &mut state,
            AppIntent::SavePackage(PathBuf::from("stale-package.zip")),
        )
        .into_iter()
        .next()
        {
            Some(Effect::Runtime(RuntimeCommand::DownloadPackage {
                request_id,
                transfer_id,
                ..
            })) => (request_id, transfer_id),
            _ => panic!("package command"),
        };
        let old_selection_generation = state.selection.generation_token;
        state.project.runs.push(RunNode {
            run_id: "run-two".to_owned(),
            submission_id: None,
            generation: Some("ver-two".to_owned()),
            parent_run_id: None,
            title: "New selection".to_owned(),
            truth: RunTruth::Passed,
            local_only: false,
            created_at_ms: 2,
        });
        reduce(
            &mut state,
            AppIntent::SelectRun {
                run_id: "run-two".to_owned(),
                generation: Some("ver-two".to_owned()),
            },
        );
        let evidence_after_selection = state.evidence.clone();
        state.dirty = false;
        let workspace_id = state.workspace_id.clone();

        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::PackageSaved {
                workspace_id,
                request_id: request_id.clone(),
                transfer_id,
                selection_generation: old_selection_generation,
                run_id: "run-one".to_owned(),
                generation: "ver-one".to_owned(),
                output: SavedOutput {
                    path: PathBuf::from("stale-package.zip"),
                    exact_bytes_preserved: true,
                    digest_verified: false,
                },
            }),
        );
        assert!(effects.is_empty());
        assert!(!state.pending.transfers.contains_key(&request_id));
        assert_eq!(state.evidence, evidence_after_selection);
        assert!(!state.dirty);
    }

    #[test]
    fn unrecognized_failure_event_is_stale_and_inert() {
        let mut state = ready_state();
        let workspace_id = state.workspace_id.clone();
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::Failed {
                workspace_id,
                request_id: RequestId::new(),
                submission_id: None,
                operation: "Old request".to_owned(),
                message: "should not surface".to_owned(),
            }),
        );
        assert!(state.notice.is_none());
    }

    #[test]
    fn verified_assistant_step_is_persisted_and_stale_stl_never_replaces_the_stage() {
        let mut state = selected_remote_state();
        let turn_id = TurnId::parse("turn-artifacts").expect("turn id");
        state.chat.push_message(ChatMessage {
            message_id: "assistant-artifacts".to_owned(),
            role: ChatRole::Assistant,
            text: String::new(),
            created_at_ms: 0,
            status: MessageStatus::Complete,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        let stale_selection = state.selection.generation_token;
        state
            .selection
            .select_run(Some("run-one".to_owned()), Some("ver-two".to_owned()));
        let workspace_id = state.workspace_id.clone();

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 3,
                selection_generation: stale_selection,
                metadata: serde_json::json!({
                    "artifact_id": "design",
                    "kind": "step",
                    "generation": "ver-one",
                    "sha256": "a".repeat(64),
                }),
            }),
        );
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactPrepared {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 3,
                selection_generation: stale_selection,
                kind: "step".to_owned(),
                generation: "ver-one".to_owned(),
                path: PathBuf::from("verified.step"),
                display_name: "design.step".to_owned(),
                triangle_count: None,
                prepared_mesh: None,
                size_bytes: 12,
                sha256: "a".repeat(64),
                replacement_token: None,
            }),
        );
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 4,
                selection_generation: stale_selection,
                metadata: serde_json::json!({
                    "artifact_id": "stale",
                    "kind": "stl",
                    "generation": "ver-one",
                    "sha256": "b".repeat(64),
                }),
            }),
        );
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactPrepared {
                workspace_id,
                turn_id,
                sequence: 4,
                selection_generation: stale_selection,
                kind: "stl".to_owned(),
                generation: "ver-one".to_owned(),
                path: PathBuf::from("stale.stl"),
                display_name: "stale.stl".to_owned(),
                triangle_count: Some(1),
                prepared_mesh: None,
                size_bytes: 84,
                sha256: "b".repeat(64),
                replacement_token: None,
            }),
        );

        assert_eq!(state.chat.artifacts.len(), 2);
        assert_eq!(state.chat.artifacts[0].kind, "step");
        assert!(state.stage.last_valid_local_stl.is_none());
        assert!(state.activity.iter().any(|activity| {
            activity
                .summary
                .contains("without replacing the newer Stage selection")
        }));
    }

    #[test]
    fn multi_mesh_stage_commit_keeps_stable_ids_and_reconciles_applied_truth() {
        let mut state = ready_state();
        let paths = vec![PathBuf::from("left.stl"), PathBuf::from("right.stl")];
        let effects = reduce(&mut state, AppIntent::ImportLocalStls(paths.clone()));
        let request_id = match effects.first() {
            Some(Effect::BeginStagePreparation(RuntimeCommand::ImportLocalStls {
                request_id,
                paths: command_paths,
                ..
            })) => {
                assert_eq!(command_paths, &paths);
                request_id.clone()
            }
            _ => panic!("multi-mesh preparation command missing"),
        };
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::LocalStlsPrepared {
                workspace_id,
                request_id,
                selection_generation,
                paths,
                display_names: vec!["duplicate.stl".to_owned(), "duplicate.stl".to_owned()],
                triangle_counts: vec![1, 1],
                prepared_meshes: vec![
                    prepared_triangle("duplicate.stl"),
                    prepared_triangle("duplicate.stl"),
                ],
                replacement_token: Some(replacement_token()),
            }),
        );
        let replacement = match effects.into_iter().next() {
            Some(Effect::StagePrepared(replacement)) => replacement,
            _ => panic!("prepared multi-mesh batch missing"),
        };
        assert_eq!(replacement.meshes.len(), 2);
        assert_eq!(replacement.commit.objects.len(), 2);
        assert_ne!(
            replacement.commit.objects[0].object_id,
            replacement.commit.objects[1].object_id
        );

        let selected_id = replacement.commit.objects[1].object_id.clone();
        let camera = state.stage.camera.clone();
        reduce(
            &mut state,
            AppIntent::StageApplied {
                commit: replacement.commit,
                snapshot: StageViewportSnapshot {
                    camera,
                    wireframe: true,
                    selected_mesh_index: Some(1),
                    mesh_count: 2,
                    triangle_count: 2,
                    projection: "two duplicate-named meshes".to_owned(),
                },
            },
        );
        assert_eq!(state.stage.mesh_count, 2);
        assert_eq!(state.stage.objects.len(), 2);
        assert_eq!(
            state.stage.selected_object.as_deref(),
            Some(selected_id.as_str())
        );
        assert!(state.stage.wireframe);
        assert_eq!(state.stage.last_valid_local_stls.len(), 2);
    }

    #[test]
    fn stale_selection_stage_apply_cannot_mutate_app_truth() {
        let mut state = ready_state();
        let restore_request = RequestId::new();
        state.pending.stage_restore = Some(restore_request.clone());
        let stale_generation = state.selection.generation_token;
        state.selection.select_run(
            Some("newer-run".to_owned()),
            Some("newer-generation".to_owned()),
        );
        let workspace_id = state.workspace_id.clone();

        let effects = reduce(
            &mut state,
            AppIntent::StageApplied {
                commit: StageCommit {
                    workspace_id,
                    selection_generation: stale_generation,
                    source_run_id: Some("stale-run".to_owned()),
                    source_generation: Some("stale-generation".to_owned()),
                    model_name: "stale.stl".to_owned(),
                    objects: vec![StageObject {
                        object_id: "stale:0".to_owned(),
                        display_name: "stale.stl".to_owned(),
                        triangle_count: 1,
                        source_path: PathBuf::from("stale.stl"),
                    }],
                    local_run: None,
                    restore_request: Some(restore_request),
                    desired_selected_object: None,
                    activity: "must not be recorded".to_owned(),
                },
                snapshot: StageViewportSnapshot {
                    camera: crate::model::CameraSnapshot::default(),
                    wireframe: true,
                    selected_mesh_index: Some(0),
                    mesh_count: 1,
                    triangle_count: 1,
                    projection: "stale".to_owned(),
                },
            },
        );

        assert!(effects.is_empty());
        assert!(state.pending.stage_restore.is_none());
        assert!(state.stage.model_name.is_none());
        assert!(state.stage.objects.is_empty());
        assert!(state.activity.is_empty());
        assert!(!state.dirty);
    }

    #[test]
    fn loaded_max_selection_token_cannot_revalidate_stale_local_preparation() {
        let directory = tempfile::tempdir().expect("temporary project directory");
        let project_path = directory.path().join("max-selection-token.latticewin");
        let mut saved = ready_state();
        saved.project.runs = vec![
            RunNode {
                run_id: "run-before-load".to_owned(),
                submission_id: None,
                generation: Some("ver-before-load".to_owned()),
                parent_run_id: None,
                title: "Before load".to_owned(),
                truth: RunTruth::Passed,
                local_only: false,
                created_at_ms: 1,
            },
            RunNode {
                run_id: "run-after-selection".to_owned(),
                submission_id: None,
                generation: Some("ver-after-selection".to_owned()),
                parent_run_id: None,
                title: "After selection".to_owned(),
                truth: RunTruth::Passed,
                local_only: false,
                created_at_ms: 2,
            },
        ];
        saved.project.selected_run_id = Some("run-before-load".to_owned());
        saved.selection.run_id = Some("run-before-load".to_owned());
        saved.selection.generation = Some("ver-before-load".to_owned());
        saved.selection.generation_token =
            serde_json::from_value(serde_json::json!(u64::MAX)).expect("maximum selection token");
        crate::persistence::save_project(&project_path, &saved).expect("save crafted project");

        let mut state = crate::persistence::load_project(&project_path).expect("load project");
        assert_eq!(state.selection.generation_token.value(), 0);
        let command = reduce(
            &mut state,
            AppIntent::ImportLocalStl(PathBuf::from("stale-before-selection.stl")),
        )
        .into_iter()
        .next()
        .expect("local preparation effect");
        let (request_id, stale_generation) = match command {
            Effect::BeginStagePreparation(RuntimeCommand::ImportLocalStls {
                request_id,
                selection_generation,
                ..
            }) => (request_id, selection_generation),
            _ => panic!("single local preparation command"),
        };
        reduce(
            &mut state,
            AppIntent::SelectRun {
                run_id: "run-after-selection".to_owned(),
                generation: Some("ver-after-selection".to_owned()),
            },
        );
        assert_ne!(state.selection.generation_token, stale_generation);
        let workspace_id = state.workspace_id.clone();
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::LocalStlPrepared {
                workspace_id,
                request_id,
                selection_generation: stale_generation,
                path: PathBuf::from("stale-before-selection.stl"),
                display_name: "stale-before-selection.stl".to_owned(),
                triangle_count: 1,
                prepared_mesh: prepared_triangle("stale-before-selection.stl"),
                replacement_token: Some(replacement_token()),
            }),
        );
        assert!(effects.is_empty());
        assert!(state.pending.local_stl.is_none());
        assert!(state.stage.model_name.is_none());
        assert!(state.project.runs.iter().all(|run| !run.local_only));
    }

    #[test]
    fn project_restore_preserves_saved_pose_until_explicit_multi_mesh_apply() {
        let mut current = ready_state();
        let mut loaded = AppState::default();
        let saved_camera = crate::model::CameraSnapshot {
            version: 1,
            yaw_radians: -0.9,
            pitch_radians: 0.4,
            target: [3.0, 2.0, 1.0],
            distance: 18.0,
        };
        loaded.stage.camera = saved_camera.clone();
        loaded.stage.wireframe = true;
        loaded.stage.model_name = Some("saved assembly".to_owned());
        loaded.stage.mesh_count = 2;
        loaded.stage.triangle_count = 2;
        loaded.stage.selected_object = Some("saved:right".to_owned());
        loaded.stage.objects = vec![
            StageObject {
                object_id: "saved:left".to_owned(),
                display_name: "part.stl".to_owned(),
                triangle_count: 1,
                source_path: PathBuf::from("left.stl"),
            },
            StageObject {
                object_id: "saved:right".to_owned(),
                display_name: "part.stl".to_owned(),
                triangle_count: 1,
                source_path: PathBuf::from("right.stl"),
            },
        ];
        let transition_id = begin_project_transition(&mut current, None);
        let clear = crate::viewport::StageClearCommit::open_project(
            &current,
            Box::new(loaded),
            transition_id,
        );
        let effects = reduce(&mut current, AppIntent::StageCleared(clear));
        assert!(effects.iter().any(|effect| matches!(
            effect,
            Effect::BeginStagePreparation(RuntimeCommand::RestoreStageStls { paths, .. })
                if paths == &vec![PathBuf::from("left.stl"), PathBuf::from("right.stl")]
        )));
        assert_eq!(current.stage.camera, saved_camera);
        assert!(current.stage.wireframe);
        assert!(current.pending.stage_restore.is_some());

        let ignored = reduce(
            &mut current,
            AppIntent::StageViewportChanged(StageViewportSnapshot {
                camera: crate::model::CameraSnapshot::default(),
                wireframe: false,
                selected_mesh_index: None,
                mesh_count: 0,
                triangle_count: 0,
                projection: "cleared".to_owned(),
            }),
        );
        assert!(ignored.is_empty());
        assert_eq!(current.stage.camera, saved_camera);
        assert!(current.stage.wireframe);

        let request_id = current
            .pending
            .stage_restore
            .clone()
            .expect("restore request");
        let workspace_id = current.workspace_id.clone();
        let selection_generation = current.selection.generation_token;
        let prepared = reduce(
            &mut current,
            AppIntent::Runtime(RuntimeEvent::RestoredStlsPrepared {
                workspace_id,
                request_id,
                selection_generation,
                paths: vec![PathBuf::from("left.stl"), PathBuf::from("right.stl")],
                display_names: vec!["part.stl".to_owned(), "part.stl".to_owned()],
                triangle_counts: vec![1, 1],
                prepared_meshes: vec![
                    prepared_triangle("left.stl"),
                    prepared_triangle("right.stl"),
                ],
                replacement_token: Some(replacement_token()),
            }),
        );
        let replacement = match prepared.into_iter().next() {
            Some(Effect::StagePrepared(replacement)) => replacement,
            _ => panic!("restored batch was not staged"),
        };
        assert_eq!(
            replacement.commit.desired_selected_object.as_deref(),
            Some("saved:right")
        );
        reduce(
            &mut current,
            AppIntent::StageApplied {
                commit: replacement.commit,
                snapshot: StageViewportSnapshot {
                    camera: saved_camera.clone(),
                    wireframe: true,
                    selected_mesh_index: Some(1),
                    mesh_count: 2,
                    triangle_count: 2,
                    projection: "Perspective".to_owned(),
                },
            },
        );
        assert_eq!(
            current.stage.selected_object.as_deref(),
            Some("saved:right")
        );
        assert!(current.pending.stage_restore.is_none());
    }

    #[test]
    fn selecting_during_restore_clears_all_restore_state_and_accepts_viewport_truth() {
        let mut state = ready_state();
        state.project.runs.push(RunNode {
            run_id: "run-next".to_owned(),
            submission_id: None,
            generation: Some("gen-next".to_owned()),
            parent_run_id: None,
            title: "Next run".to_owned(),
            truth: RunTruth::Passed,
            local_only: false,
            created_at_ms: 0,
        });
        let request_id = RequestId::parse("req-stale-restore").expect("request id");
        state.pending.stage_restore = Some(request_id.clone());
        state.pending.stage_restore_objects = vec![StageObject {
            object_id: "saved:selected".to_owned(),
            display_name: "part.stl".to_owned(),
            triangle_count: 1,
            source_path: PathBuf::from("part.stl"),
        }];
        state.pending.stage_restore_model_name = Some("saved assembly".to_owned());
        state.pending.stage_restore_selected_object = Some("saved:selected".to_owned());
        let stale_generation = state.selection.generation_token;

        let effects = reduce(
            &mut state,
            AppIntent::SelectRun {
                run_id: "run-next".to_owned(),
                generation: Some("gen-next".to_owned()),
            },
        );
        assert!(
            effects
                .iter()
                .any(|effect| matches!(effect, Effect::InvalidateStage))
        );
        assert!(state.pending.stage_restore.is_none());
        assert!(state.pending.stage_restore_objects.is_empty());
        assert!(state.pending.stage_restore_model_name.is_none());
        assert!(state.pending.stage_restore_selected_object.is_none());

        let workspace_id = state.workspace_id.clone();
        assert!(
            reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::RestoredStlsPrepared {
                    workspace_id,
                    request_id,
                    selection_generation: stale_generation,
                    paths: vec![PathBuf::from("part.stl")],
                    display_names: vec!["part.stl".to_owned()],
                    triangle_counts: vec![1],
                    prepared_meshes: vec![prepared_triangle("part.stl")],
                    replacement_token: Some(replacement_token()),
                }),
            )
            .is_empty()
        );
        let camera = crate::model::CameraSnapshot::default();
        let snapshot_effects = reduce(
            &mut state,
            AppIntent::StageViewportChanged(StageViewportSnapshot {
                camera: camera.clone(),
                wireframe: true,
                selected_mesh_index: None,
                mesh_count: 0,
                triangle_count: 0,
                projection: "Perspective".to_owned(),
            }),
        );
        assert!(matches!(snapshot_effects.as_slice(), [Effect::Persist]));
        assert_eq!(state.stage.camera, camera);
        assert!(state.stage.wireframe);
    }

    #[test]
    fn restore_refreshes_changed_mesh_metadata_while_preserving_stable_ids() {
        let mut state = ready_state();
        let request_id = RequestId::parse("req-restore-changed-files").expect("request id");
        state.pending.stage_restore = Some(request_id.clone());
        state.pending.stage_restore_model_name = Some("saved assembly".to_owned());
        state.pending.stage_restore_objects = vec![
            StageObject {
                object_id: "stable:left".to_owned(),
                display_name: "old-left.stl".to_owned(),
                triangle_count: 1,
                source_path: PathBuf::from("old-left.stl"),
            },
            StageObject {
                object_id: "stable:right".to_owned(),
                display_name: "old-right.stl".to_owned(),
                triangle_count: 1,
                source_path: PathBuf::from("old-right.stl"),
            },
        ];
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RestoredStlsPrepared {
                workspace_id,
                request_id,
                selection_generation,
                paths: vec![
                    PathBuf::from("new-left.stl"),
                    PathBuf::from("new-right.stl"),
                ],
                display_names: vec!["new-left.stl".to_owned(), "new-right.stl".to_owned()],
                triangle_counts: vec![2, 3],
                prepared_meshes: vec![
                    prepared_triangles("new-left.stl", 2),
                    prepared_triangles("new-right.stl", 3),
                ],
                replacement_token: Some(replacement_token()),
            }),
        );
        let replacement = match effects.into_iter().next() {
            Some(Effect::StagePrepared(replacement)) => replacement,
            _ => panic!("changed restore batch was not staged"),
        };
        assert_eq!(
            replacement
                .commit
                .objects
                .iter()
                .map(|object| object.object_id.as_str())
                .collect::<Vec<_>>(),
            vec!["stable:left", "stable:right"]
        );
        assert_eq!(
            replacement
                .commit
                .objects
                .iter()
                .map(|object| (object.display_name.as_str(), object.triangle_count))
                .collect::<Vec<_>>(),
            vec![("new-left.stl", 2), ("new-right.stl", 3)]
        );
        reduce(
            &mut state,
            AppIntent::StageApplied {
                commit: replacement.commit,
                snapshot: StageViewportSnapshot {
                    camera: crate::model::CameraSnapshot::default(),
                    wireframe: false,
                    selected_mesh_index: None,
                    mesh_count: 2,
                    triangle_count: 5,
                    projection: "Perspective".to_owned(),
                },
            },
        );
        assert_eq!(
            state
                .stage
                .objects
                .iter()
                .map(|object| object.triangle_count)
                .sum::<u64>(),
            state.stage.triangle_count
        );
        let directory = tempfile::tempdir().expect("temporary directory");
        let project = directory.path().join("changed-restore.latticewin");
        crate::persistence::save_project(&project, &state).expect("save restored project");
        let loaded = crate::persistence::load_project(&project).expect("reload restored project");
        assert_eq!(loaded.stage.objects, state.stage.objects);
        assert_eq!(loaded.stage.triangle_count, 5);
    }

    #[test]
    fn run_refresh_preserves_identical_local_restore_but_invalidates_changed_identity() {
        let mut local = ready_state();
        let local_run = RunNode {
            run_id: "local:saved".to_owned(),
            submission_id: None,
            generation: Some("local-gen".to_owned()),
            parent_run_id: None,
            title: "Saved local model".to_owned(),
            truth: RunTruth::Passed,
            local_only: true,
            created_at_ms: 0,
        };
        local.project.runs.push(local_run.clone());
        local.project.selected_run_id = Some(local_run.run_id.clone());
        local
            .selection
            .select_run(Some(local_run.run_id.clone()), local_run.generation.clone());
        let stable_generation = local.selection.generation_token;
        let refresh_request = RequestId::parse("req-refresh-local").expect("request id");
        let restore_request = RequestId::parse("req-restore-local").expect("request id");
        local.pending.run_list = Some(refresh_request.clone());
        local.pending.stage_restore = Some(restore_request.clone());
        local.pending.stage_restore_objects = vec![StageObject {
            object_id: "saved:local".to_owned(),
            display_name: "saved.stl".to_owned(),
            triangle_count: 1,
            source_path: PathBuf::from("saved.stl"),
        }];
        let workspace_id = local.workspace_id.clone();
        let effects = reduce(
            &mut local,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id: workspace_id.clone(),
                request_id: refresh_request,
                runs: vec![RunNode {
                    run_id: "run-remote".to_owned(),
                    submission_id: None,
                    generation: Some("gen-remote".to_owned()),
                    parent_run_id: None,
                    title: "Remote model".to_owned(),
                    truth: RunTruth::Passed,
                    local_only: false,
                    created_at_ms: 0,
                }],
            }),
        );
        assert!(
            effects
                .iter()
                .all(|effect| !matches!(effect, Effect::InvalidateStage))
        );
        assert_eq!(local.selection.generation_token, stable_generation);
        assert_eq!(local.selection.run_id.as_deref(), Some("local:saved"));
        assert!(local.project.runs.iter().any(|run| run == &local_run));
        assert_eq!(local.pending.stage_restore.as_ref(), Some(&restore_request));
        let prepared = reduce(
            &mut local,
            AppIntent::Runtime(RuntimeEvent::RestoredStlsPrepared {
                workspace_id,
                request_id: restore_request,
                selection_generation: stable_generation,
                paths: vec![PathBuf::from("saved.stl")],
                display_names: vec!["saved.stl".to_owned()],
                triangle_counts: vec![1],
                prepared_meshes: vec![prepared_triangle("saved.stl")],
                replacement_token: Some(replacement_token()),
            }),
        );
        assert!(matches!(prepared.as_slice(), [Effect::StagePrepared(_)]));

        let mut changed = selected_remote_state();
        let prior_generation = changed.selection.generation_token;
        let refresh_request = RequestId::parse("req-refresh-changed").expect("request id");
        let restore_request = RequestId::parse("req-restore-changed").expect("request id");
        changed.pending.run_list = Some(refresh_request.clone());
        changed.pending.stage_restore = Some(restore_request);
        changed.pending.stage_restore_model_name = Some("stale restore".to_owned());
        let workspace_id = changed.workspace_id.clone();
        let changed_run = RunNode {
            generation: Some("ver-two".to_owned()),
            ..changed.project.runs[0].clone()
        };
        let effects = reduce(
            &mut changed,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id,
                request_id: refresh_request,
                runs: vec![changed_run],
            }),
        );
        assert!(
            effects
                .iter()
                .any(|effect| matches!(effect, Effect::InvalidateStage))
        );
        assert_ne!(changed.selection.generation_token, prior_generation);
        assert!(changed.pending.stage_restore.is_none());

        let mut empty = ready_state();
        let empty_generation = empty.selection.generation_token;
        let request_id = RequestId::parse("req-refresh-empty").expect("request id");
        empty.pending.run_list = Some(request_id.clone());
        let workspace_id = empty.workspace_id.clone();
        let effects = reduce(
            &mut empty,
            AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                workspace_id,
                request_id,
                runs: Vec::new(),
            }),
        );
        assert_eq!(empty.selection.generation_token, empty_generation);
        assert!(
            effects
                .iter()
                .all(|effect| !matches!(effect, Effect::InvalidateStage))
        );
    }

    #[test]
    fn terminal_cancel_acknowledgement_updates_and_persists_the_message() {
        let mut state = ready_state();
        let turn_id = TurnId::parse("turn-cancel-reducer").expect("turn id");
        let request_id = RequestId::parse("req-cancel-reducer").expect("request id");
        state.chat.active_turn = Some(turn_id.clone());
        state.pending.assistant_cancel = Some(request_id.clone());
        state.chat.push_message(ChatMessage {
            message_id: "assistant-cancel".to_owned(),
            role: ChatRole::Assistant,
            text: "partial".to_owned(),
            created_at_ms: 0,
            status: MessageStatus::Streaming,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        let workspace_id = state.workspace_id.clone();
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantCancelAcknowledged {
                workspace_id: workspace_id.clone(),
                request_id,
                turn_id: turn_id.clone(),
                status: "canceled".to_owned(),
            }),
        );
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
        assert!(state.chat.active_turn.is_none());
        assert_eq!(state.chat.messages[0].status, MessageStatus::Canceled);

        let replay = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantFrame {
                workspace_id,
                turn_id,
                sequence: 1,
                event_type: "canceled".to_owned(),
                data: serde_json::Map::new(),
            }),
        );
        assert!(matches!(replay.as_slice(), [Effect::Persist]));
        assert_eq!(state.chat.messages[0].status, MessageStatus::Canceled);
    }

    #[test]
    fn completed_turn_still_persists_late_artifact_verification_failure() {
        let mut state = ready_state();
        let turn_id = TurnId::parse("turn-late-artifact-error").expect("turn id");
        state.chat.active_turn = Some(turn_id.clone());
        state.chat.push_message(ChatMessage {
            message_id: "assistant-late-artifact".to_owned(),
            role: ChatRole::Assistant,
            text: "done".to_owned(),
            created_at_ms: 0,
            status: MessageStatus::Streaming,
            turn_id: Some(turn_id.clone()),
            citations: Vec::new(),
        });
        let workspace_id = state.workspace_id.clone();
        let selection_generation = state.selection.generation_token;
        let announced = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactAnnounced {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 1,
                selection_generation,
                metadata: serde_json::json!({
                    "artifact_id": "artifact-bad",
                    "kind": "stl",
                }),
            }),
        );
        assert!(matches!(
            announced.as_slice(),
            [Effect::BeginStagePreparation(_)]
        ));
        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantFrame {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 2,
                event_type: "completed".to_owned(),
                data: serde_json::Map::new(),
            }),
        );
        assert!(state.chat.active_turn.is_none());
        assert_eq!(state.chat.messages[0].status, MessageStatus::Complete);

        state.dirty = false;
        state.selection.select_run(
            Some("run-selected-later".to_owned()),
            Some("gen-selected-later".to_owned()),
        );
        assert_ne!(state.selection.generation_token, selection_generation);
        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactFailed {
                workspace_id: workspace_id.clone(),
                turn_id: turn_id.clone(),
                sequence: 1,
                selection_generation,
                artifact_id: Some("artifact-bad".to_owned()),
                operation: "Verify assistant artifact".to_owned(),
                message: "digest mismatch".to_owned(),
            }),
        );
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
        assert!(state.dirty);
        assert_eq!(
            state.notice.as_deref(),
            Some("Verify assistant artifact: digest mismatch")
        );
        assert!(state.activity.iter().any(|activity| {
            activity.summary.contains("artifact-bad")
                && activity.summary.contains("digest mismatch")
        }));
        let activity_count = state.activity.len();
        state.dirty = false;
        let replay = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::AssistantArtifactFailed {
                workspace_id,
                turn_id,
                sequence: 1,
                selection_generation,
                artifact_id: Some("artifact-bad".to_owned()),
                operation: "Verify assistant artifact".to_owned(),
                message: "digest mismatch".to_owned(),
            }),
        );
        assert!(replay.is_empty());
        assert!(!state.dirty);
        assert_eq!(state.activity.len(), activity_count);
    }

    #[test]
    fn stop_watching_is_local_and_never_a_cancel_command() {
        let mut state = ready_state();
        let submission_id = SubmissionId::new();
        let submission_request = RequestId::new();
        state.project.runs.push(RunNode {
            run_id: "run-active".to_owned(),
            submission_id: Some(submission_id.clone()),
            generation: Some("ver-active".to_owned()),
            parent_run_id: None,
            title: String::new(),
            truth: RunTruth::Running,
            local_only: false,
            created_at_ms: 0,
        });
        state
            .selection
            .select_run(Some("run-active".to_owned()), Some("ver-active".to_owned()));
        state.pending.run_watches.insert(
            "run-active".to_owned(),
            RequestId::parse("req-active-watch").expect("watch request"),
        );
        state
            .pending
            .submissions
            .insert(submission_id.clone(), submission_request);
        state.forge.active_submission = Some(submission_id);
        let effects = reduce(&mut state, AppIntent::StopWatching);
        assert!(matches!(
            effects.first(),
            Some(Effect::CancelRuntimeWatch {
                run_id,
                request_id: Some(request_id),
            }) if run_id == "run-active" && request_id.as_str() == "req-active-watch"
        ));
        assert_eq!(state.project.runs[0].truth, RunTruth::WatchingStopped);
        assert!(!state.pending.run_watches.contains_key("run-active"));
        assert!(state.pending.submissions.is_empty());
        assert!(state.forge.active_submission.is_none());
    }

    #[test]
    fn new_project_cancels_watchers_only_after_gpu_clear_applies() {
        fn active_state() -> AppState {
            let mut state = ready_state();
            state.project.runs.push(RunNode {
                run_id: "run-clear-active".to_owned(),
                submission_id: None,
                generation: Some("ver-active".to_owned()),
                parent_run_id: None,
                title: "Active run".to_owned(),
                truth: RunTruth::Running,
                local_only: false,
                created_at_ms: 0,
            });
            state.project.selected_run_id = Some("run-clear-active".to_owned());
            state.selection.select_run(
                Some("run-clear-active".to_owned()),
                Some("ver-active".to_owned()),
            );
            state.pending.run_watches.insert(
                "run-clear-active".to_owned(),
                RequestId::parse("req-clear-watch").expect("watch request"),
            );
            state
        }

        fn orphaned_pending_state() -> (AppState, SubmissionId, RequestId) {
            let mut state = ready_state();
            state.forge.draft = "pending bracket".to_owned();
            let (submission_id, submission_request) =
                match reduce(&mut state, AppIntent::Create).into_iter().next() {
                    Some(Effect::Runtime(RuntimeCommand::CreateRun {
                        submission_id,
                        request_id,
                        ..
                    })) => (submission_id, request_id),
                    _ => panic!("pending Create command"),
                };
            let refresh_request =
                RequestId::parse("req-refresh-with-pending-create").expect("refresh request");
            state.pending.run_list = Some(refresh_request.clone());
            let workspace_id = state.workspace_id.clone();
            reduce(
                &mut state,
                AppIntent::Runtime(RuntimeEvent::RunsLoaded {
                    workspace_id,
                    request_id: refresh_request,
                    runs: Vec::new(),
                }),
            );
            assert_eq!(state.project.runs.len(), 1);
            assert_eq!(
                state.project.runs[0].run_id,
                format!("pending-{}", submission_id.as_str())
            );
            assert_eq!(
                state.project.runs[0].submission_id.as_ref(),
                Some(&submission_id)
            );
            assert_eq!(state.project.runs[0].truth, RunTruth::Accepted);
            assert_eq!(
                state.pending.submissions.get(&submission_id),
                Some(&submission_request)
            );
            (state, submission_id, submission_request)
        }

        let mut rejected = active_state();
        let clear = match reduce(&mut rejected, AppIntent::NewProject)
            .into_iter()
            .next()
        {
            Some(Effect::StageClear(clear)) => clear,
            _ => panic!("transactional Stage clear"),
        };
        assert_eq!(rejected.project.runs[0].truth, RunTruth::Running);
        assert!(
            rejected
                .pending
                .run_watches
                .contains_key("run-clear-active")
        );
        let effects = reduce(
            &mut rejected,
            AppIntent::StageClearRejected {
                commit: clear,
                message: "GPU clear rejected".to_owned(),
            },
        );
        assert!(
            effects
                .iter()
                .all(|effect| !matches!(effect, Effect::CancelRuntimeWatch { .. }))
        );
        assert!(
            effects
                .iter()
                .any(|effect| matches!(effect, Effect::Persist))
        );
        assert!(rejected.dirty);
        assert_eq!(rejected.project.runs[0].truth, RunTruth::Running);
        assert!(
            rejected
                .pending
                .run_watches
                .contains_key("run-clear-active")
        );

        let mut applied = active_state();
        let transition_id = begin_project_transition(&mut applied, None);
        let clear = crate::viewport::StageClearCommit::new_project(&applied, transition_id);
        let late_submission = SubmissionId::parse("sub-new-project-late").expect("late submission");
        let late_request = RequestId::parse("req-new-project-late").expect("late request");
        let late_run_id = format!("pending-{}", late_submission.as_str());
        applied.project.runs.push(RunNode {
            run_id: late_run_id.clone(),
            submission_id: Some(late_submission.clone()),
            generation: None,
            parent_run_id: None,
            title: "Admitted while GPU clear was pending".to_owned(),
            truth: RunTruth::Accepted,
            local_only: false,
            created_at_ms: 1,
        });
        applied
            .pending
            .submissions
            .insert(late_submission, late_request.clone());
        let effects = reduce(&mut applied, AppIntent::StageCleared(clear));
        assert!(matches!(
            effects.as_slice(),
            [
                Effect::CancelRuntimeWatch {
                    run_id,
                    request_id: Some(request_id),
                },
                Effect::CancelRuntimeWatch {
                    run_id: late_run,
                    request_id: Some(late_identity),
                },
                ..
            ] if run_id == "run-clear-active"
                && request_id.as_str() == "req-clear-watch"
                && late_run == &late_run_id
                && late_identity == &late_request
        ));
        assert!(applied.project.runs.is_empty());

        let (mut pending, submission_id, submission_request) = orphaned_pending_state();
        let clear = match reduce(&mut pending, AppIntent::NewProject)
            .into_iter()
            .next()
        {
            Some(Effect::StageClear(clear)) => clear,
            _ => panic!("transactional Stage clear"),
        };
        let effects = reduce(
            &mut pending,
            AppIntent::StageClearRejected {
                commit: clear,
                message: "GPU clear rejected".to_owned(),
            },
        );
        assert!(
            effects
                .iter()
                .all(|effect| !matches!(effect, Effect::CancelRuntimeWatch { .. }))
        );
        assert_eq!(
            pending.pending.submissions.get(&submission_id),
            Some(&submission_request)
        );
        assert_eq!(
            pending.forge.active_submission.as_ref(),
            Some(&submission_id)
        );
        assert!(
            pending
                .pending
                .retry_snapshot_rollbacks
                .contains_key(&submission_id)
        );

        let (mut pending, submission_id, submission_request) = orphaned_pending_state();
        let pending_run_id = format!("pending-{}", submission_id.as_str());
        let clear = match reduce(&mut pending, AppIntent::NewProject)
            .into_iter()
            .next()
        {
            Some(Effect::StageClear(clear)) => clear,
            _ => panic!("transactional Stage clear"),
        };
        let effects = reduce(&mut pending, AppIntent::StageCleared(clear));
        assert!(effects.iter().any(|effect| matches!(
            effect,
            Effect::CancelRuntimeWatch {
                run_id,
                request_id: Some(request_id),
            } if run_id == &pending_run_id && request_id == &submission_request
        )));
        assert!(pending.project.runs.is_empty());
    }

    #[test]
    fn open_project_cancels_prior_watchers_only_after_gpu_clear_applies() {
        fn source_state() -> (AppState, String, RequestId, String, RequestId) {
            let mut state = ready_state();
            let watch_request = RequestId::parse("req-open-project-watch").expect("watch request");
            state.project.runs.push(RunNode {
                run_id: "run-open-project-active".to_owned(),
                submission_id: None,
                generation: Some("ver-active".to_owned()),
                parent_run_id: None,
                title: "Active run".to_owned(),
                truth: RunTruth::Running,
                local_only: false,
                created_at_ms: 0,
            });
            state
                .pending
                .run_watches
                .insert("run-open-project-active".to_owned(), watch_request.clone());
            state
                .pending
                .submissions
                .insert(SubmissionId::new(), watch_request.clone());

            let submission_id = SubmissionId::new();
            let submission_request =
                RequestId::parse("req-open-project-submission").expect("submission request");
            let pending_run_id = format!("pending-{}", submission_id.as_str());
            state.project.runs.push(RunNode {
                run_id: pending_run_id.clone(),
                submission_id: Some(submission_id.clone()),
                generation: None,
                parent_run_id: None,
                title: "Pending run".to_owned(),
                truth: RunTruth::Accepted,
                local_only: false,
                created_at_ms: 1,
            });
            state
                .pending
                .submissions
                .insert(submission_id, submission_request.clone());
            state.pending.project_io =
                Some(RequestId::parse("req-open-project-load").expect("project load request"));
            (
                state,
                "run-open-project-active".to_owned(),
                watch_request,
                pending_run_id,
                submission_request,
            )
        }

        let (mut rejected, active_run_id, active_request, pending_run_id, submission_request) =
            source_state();
        let project_io = rejected.pending.project_io.clone();
        let transition_id = begin_project_transition(&mut rejected, project_io);
        let clear = crate::viewport::StageClearCommit::open_project(
            &rejected,
            Box::default(),
            transition_id,
        );
        let effects = reduce(
            &mut rejected,
            AppIntent::StageClearRejected {
                commit: clear,
                message: "GPU clear rejected".to_owned(),
            },
        );
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
        assert_eq!(
            rejected.pending.run_watches.get(&active_run_id),
            Some(&active_request)
        );
        assert!(
            rejected
                .pending
                .submissions
                .values()
                .any(|request_id| request_id == &submission_request)
        );
        assert!(
            rejected
                .project
                .runs
                .iter()
                .any(|run| run.run_id == pending_run_id)
        );

        for message in [
            "background command queue is full",
            "background runtime is closed",
        ] {
            let (mut applied, active_run_id, active_request, pending_run_id, submission_request) =
                source_state();
            let loaded = Box::new(AppState::default());
            let loaded_workspace_id = loaded.workspace_id.clone();
            let project_io = applied.pending.project_io.clone();
            let transition_id = begin_project_transition(&mut applied, project_io);
            let clear =
                crate::viewport::StageClearCommit::open_project(&applied, loaded, transition_id);
            let late_submission =
                SubmissionId::parse("sub-open-project-late").expect("late submission");
            let late_request = RequestId::parse("req-open-project-late").expect("late request");
            let late_run_id = format!("pending-{}", late_submission.as_str());
            applied.project.runs.push(RunNode {
                run_id: late_run_id.clone(),
                submission_id: Some(late_submission.clone()),
                generation: None,
                parent_run_id: None,
                title: "Admitted while GPU clear was pending".to_owned(),
                truth: RunTruth::Accepted,
                local_only: false,
                created_at_ms: 2,
            });
            applied
                .pending
                .submissions
                .insert(late_submission, late_request.clone());
            let effects = reduce(&mut applied, AppIntent::StageCleared(clear));
            let launch_command = match effects.as_slice() {
                [
                    Effect::CancelRuntimeWatch {
                        run_id: canceled_active_run,
                        request_id: Some(canceled_active_request),
                    },
                    Effect::CancelRuntimeWatch {
                        run_id: canceled_pending_run,
                        request_id: Some(canceled_submission_request),
                    },
                    Effect::CancelRuntimeWatch {
                        run_id: canceled_late_run,
                        request_id: Some(canceled_late_request),
                    },
                    Effect::Persist,
                    Effect::Runtime(command @ RuntimeCommand::Launch { .. }),
                ] if canceled_active_run == &active_run_id
                    && canceled_active_request == &active_request
                    && canceled_pending_run == &pending_run_id
                    && canceled_submission_request == &submission_request
                    && canceled_late_run == &late_run_id
                    && canceled_late_request == &late_request =>
                {
                    command.clone()
                }
                _ => panic!("watch cancellations must precede loaded-project Launch"),
            };
            let rejection_effects = reduce(
                &mut applied,
                AppIntent::RuntimeCommandRejected {
                    command: launch_command,
                    message: message.to_owned(),
                },
            );
            assert!(matches!(rejection_effects.as_slice(), [Effect::Persist]));
            assert_eq!(applied.workspace_id, loaded_workspace_id);
            assert!(matches!(
                applied.connection,
                ConnectionState::Offline { ref reason } if reason == message
            ));
            assert!(applied.project.runs.is_empty());
            assert!(applied.pending.run_watches.is_empty());
            assert!(applied.pending.submissions.is_empty());
        }
    }

    #[test]
    fn selecting_an_existing_active_run_starts_one_identity_bound_watcher() {
        let mut state = ready_state();
        state.project.runs.push(RunNode {
            run_id: "run-active".to_owned(),
            submission_id: None,
            generation: Some("ver-one".to_owned()),
            parent_run_id: None,
            title: "Active remote run".to_owned(),
            truth: RunTruth::Running,
            local_only: false,
            created_at_ms: 0,
        });

        let effects = reduce(
            &mut state,
            AppIntent::SelectRun {
                run_id: "run-active".to_owned(),
                generation: Some("ver-one".to_owned()),
            },
        );
        assert!(
            effects
                .iter()
                .any(|effect| matches!(effect, Effect::InvalidateStage))
        );
        let request_id = effects
            .iter()
            .find_map(|effect| match effect {
                Effect::Runtime(RuntimeCommand::WatchRun {
                    request_id, run_id, ..
                }) if run_id == "run-active" => Some(request_id.clone()),
                _ => None,
            })
            .expect("watch command");
        assert_eq!(
            state.pending.run_watches.get("run-active"),
            Some(&request_id)
        );

        let duplicate = watch_selected_run(&mut state);
        assert!(duplicate.is_empty());
    }

    #[test]
    fn existing_run_status_requires_watch_identity_and_invalidates_old_generation_work() {
        let mut state = ready_state();
        state.project.runs.push(RunNode {
            run_id: "run-active".to_owned(),
            submission_id: None,
            generation: Some("ver-one".to_owned()),
            parent_run_id: None,
            title: "Active remote run".to_owned(),
            truth: RunTruth::Running,
            local_only: false,
            created_at_ms: 0,
        });
        state.project.selected_run_id = Some("run-active".to_owned());
        state
            .selection
            .select_run(Some("run-active".to_owned()), Some("ver-one".to_owned()));
        let watch_request = RequestId::new();
        state
            .pending
            .run_watches
            .insert("run-active".to_owned(), watch_request.clone());
        state.pending.stage_transfer = Some(crate::ids::TransferId::new());
        let old_selection_token = state.selection.generation_token;
        let workspace_id = state.workspace_id.clone();

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id: workspace_id.clone(),
                request_id: RequestId::new(),
                submission_id: None,
                run_id: "run-active".to_owned(),
                generation: Some("ver-stale".to_owned()),
                truth: RunTruth::Failed,
                detail: None,
            }),
        );
        assert_eq!(state.selection.generation.as_deref(), Some("ver-one"));
        assert_eq!(state.project.runs[0].truth, RunTruth::Running);

        reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id: workspace_id.clone(),
                request_id: watch_request.clone(),
                submission_id: None,
                run_id: "run-active".to_owned(),
                generation: Some("ver-two".to_owned()),
                truth: RunTruth::Recovering,
                detail: None,
            }),
        );
        assert_eq!(state.selection.generation.as_deref(), Some("ver-two"));
        assert_ne!(state.selection.generation_token, old_selection_token);
        assert!(state.pending.stage_transfer.is_none());
        assert_eq!(
            state.pending.run_watches.get("run-active"),
            Some(&watch_request)
        );

        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id,
                request_id: watch_request,
                submission_id: None,
                run_id: "run-active".to_owned(),
                generation: Some("ver-two".to_owned()),
                truth: RunTruth::Passed,
                detail: None,
            }),
        );
        assert!(!state.pending.run_watches.contains_key("run-active"));
        assert!(effects.iter().any(|effect| matches!(
            effect,
            Effect::Runtime(RuntimeCommand::LoadRunResources { .. })
        )));
    }

    #[test]
    fn watcher_failure_is_local_truth_and_does_not_claim_the_run_failed() {
        let mut state = ready_state();
        state.project.runs.push(RunNode {
            run_id: "run-active".to_owned(),
            submission_id: None,
            generation: Some("ver-one".to_owned()),
            parent_run_id: None,
            title: "Active remote run".to_owned(),
            truth: RunTruth::Running,
            local_only: false,
            created_at_ms: 0,
        });
        let request_id = RequestId::new();
        state
            .pending
            .run_watches
            .insert("run-active".to_owned(), request_id.clone());
        let workspace_id = state.workspace_id.clone();

        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::Failed {
                workspace_id,
                request_id,
                submission_id: None,
                operation: "Watch existing run".to_owned(),
                message: "connection closed".to_owned(),
            }),
        );
        assert_eq!(state.project.runs[0].truth, RunTruth::WatchingStopped);
        assert!(
            state
                .notice
                .as_deref()
                .is_some_and(|notice| notice.contains("server may continue"))
        );
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
    }

    #[test]
    fn authoritative_watched_run_timeout_retains_server_truth() {
        let mut state = ready_state();
        state.project.runs.push(RunNode {
            run_id: "run-timeout".to_owned(),
            submission_id: None,
            generation: Some("ver-one".to_owned()),
            parent_run_id: None,
            title: "Timed out remote run".to_owned(),
            truth: RunTruth::Running,
            local_only: false,
            created_at_ms: 0,
        });
        let request_id = RequestId::new();
        state
            .pending
            .run_watches
            .insert("run-timeout".to_owned(), request_id.clone());
        let workspace_id = state.workspace_id.clone();

        let effects = reduce(
            &mut state,
            AppIntent::Runtime(RuntimeEvent::RunStatus {
                workspace_id,
                request_id,
                submission_id: None,
                run_id: "run-timeout".to_owned(),
                generation: Some("ver-timeout".to_owned()),
                truth: RunTruth::Timeout,
                detail: Some("authoritative timeout detail".to_owned()),
            }),
        );

        assert_eq!(state.project.runs[0].truth, RunTruth::Timeout);
        assert!(!state.pending.run_watches.contains_key("run-timeout"));
        assert_eq!(
            state.notice.as_deref(),
            Some("authoritative timeout detail")
        );
        assert!(state.activity.iter().any(|item| {
            item.summary.contains("Timeout")
                && item.summary.contains("authoritative timeout detail")
        }));
        assert!(matches!(effects.as_slice(), [Effect::Persist]));
    }
}
