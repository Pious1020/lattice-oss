use std::collections::BTreeMap;
use std::path::PathBuf;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

use crate::ids::{
    ConversationId, ProjectId, RequestId, SelectionGeneration, SubmissionId, TransferId, TurnId,
    WorkspaceId,
};
use crate::validation::{MAX_ACTIVITY_ITEMS, MAX_ASSISTANT_ARTIFACTS, MAX_TRANSCRIPT_MESSAGES};

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StudioMode {
    Autopilot,
    #[default]
    Advanced,
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "state", content = "detail")]
pub enum ConnectionState {
    #[default]
    Idle,
    Connecting,
    Ready {
        ownership: BackendOwnershipState,
    },
    Offline {
        reason: String,
    },
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum BackendOwnershipState {
    #[default]
    External,
    AppOwned,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "state", content = "value")]
pub enum ResourceState<T> {
    Idle,
    Loading(RequestId),
    Ready(T),
    Unavailable(String),
    Failed(String),
}

impl<T> Default for ResourceState<T> {
    fn default() -> Self {
        Self::Idle
    }
}

impl<T> ResourceState<T> {
    pub fn is_loading(&self) -> bool {
        matches!(self, Self::Loading(_))
    }

    pub fn map<U>(self, mapper: impl FnOnce(T) -> U) -> ResourceState<U> {
        match self {
            Self::Idle => ResourceState::Idle,
            Self::Loading(request) => ResourceState::Loading(request),
            Self::Ready(value) => ResourceState::Ready(mapper(value)),
            Self::Unavailable(reason) => ResourceState::Unavailable(reason),
            Self::Failed(reason) => ResourceState::Failed(reason),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RunTruth {
    Accepted,
    Queued,
    Running,
    Recovering,
    Passed,
    FinishedWithoutPass,
    NeedsAttention,
    Partial,
    Refused,
    Failed,
    Timeout,
    Unsupported,
    NoModel,
    WatchingStopped,
    Unknown(String),
}

impl RunTruth {
    pub fn from_server(
        status: &str,
        passed: Option<bool>,
        partial: bool,
        refusal: bool,
        has_stl: Option<bool>,
        error_code: Option<&str>,
    ) -> Self {
        if status == "error" {
            return match error_code {
                Some("timeout") => Self::Timeout,
                Some("unsupported") => Self::Unsupported,
                _ => Self::Failed,
            };
        }
        match status {
            "accepted" => Self::Accepted,
            "queued" => Self::Queued,
            "running" => Self::Running,
            "recovering" => Self::Recovering,
            "finished" if refusal => Self::Refused,
            "finished" if partial => Self::Partial,
            "finished" if passed == Some(true) => Self::Passed,
            "finished" if passed == Some(false) => Self::NeedsAttention,
            "finished" if has_stl == Some(false) => Self::NoModel,
            "finished" => Self::FinishedWithoutPass,
            unknown => Self::Unknown(unknown.to_owned()),
        }
    }

    pub fn label(&self) -> &str {
        match self {
            Self::Accepted => "Accepted",
            Self::Queued => "Queued",
            Self::Running => "Running",
            Self::Recovering => "Recovering",
            Self::Passed => "Passed",
            Self::FinishedWithoutPass => "Finished - pass unavailable",
            Self::NeedsAttention => "Needs attention",
            Self::Partial => "Partial",
            Self::Refused => "Refused",
            Self::Failed => "Failed",
            Self::Timeout => "Timeout",
            Self::Unsupported => "Unsupported",
            Self::NoModel => "No model",
            Self::WatchingStopped => "Not watching - server may continue",
            Self::Unknown(value) => value,
        }
    }

    pub fn is_remotely_active(&self) -> bool {
        matches!(
            self,
            Self::Accepted
                | Self::Queued
                | Self::Running
                | Self::Recovering
                | Self::WatchingStopped
                | Self::Unknown(_)
        )
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct RunNode {
    pub run_id: String,
    #[serde(default)]
    pub submission_id: Option<SubmissionId>,
    pub generation: Option<String>,
    pub parent_run_id: Option<String>,
    pub title: String,
    pub truth: RunTruth,
    pub local_only: bool,
    pub created_at_ms: u64,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ProjectState {
    pub project_id: ProjectId,
    pub name: String,
    pub manifest_path: Option<PathBuf>,
    pub runs: Vec<RunNode>,
    pub selected_run_id: Option<String>,
    pub recent_projects: Vec<PathBuf>,
}

impl Default for ProjectState {
    fn default() -> Self {
        Self {
            project_id: ProjectId::new(),
            name: "Untitled Design".to_owned(),
            manifest_path: None,
            runs: Vec::new(),
            selected_run_id: None,
            recent_projects: Vec::new(),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StartingPoint {
    General,
    ElectronicsEnclosure,
    AdapterPlate,
}

impl Default for StartingPoint {
    fn default() -> Self {
        Self::General
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AttachmentState {
    Pending,
    Uploading,
    Ready,
    Canceled,
    Failed(String),
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Attachment {
    pub path: PathBuf,
    pub display_name: String,
    pub kind: String,
    pub size_bytes: u64,
    pub sha256: String,
    pub state: AttachmentState,
    #[serde(skip, default)]
    pub session_bytes: Vec<u8>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ForgeState {
    pub expanded: bool,
    pub draft: String,
    pub starting_point: StartingPoint,
    pub attachments: Vec<Attachment>,
    pub active_submission: Option<SubmissionId>,
    #[serde(skip)]
    pub retry_snapshot: Option<SubmissionSnapshot>,
}

impl Default for ForgeState {
    fn default() -> Self {
        Self {
            expanded: true,
            draft: String::new(),
            starting_point: StartingPoint::General,
            attachments: Vec::new(),
            active_submission: None,
            retry_snapshot: None,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct SubmissionSnapshot {
    pub text: String,
    pub starting_point: StartingPoint,
    pub attachments: Vec<Attachment>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ChatRole {
    User,
    Assistant,
    System,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MessageStatus {
    Sent,
    Streaming,
    Complete,
    Canceled,
    Interrupted,
    Failed(String),
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ChatMessage {
    pub message_id: String,
    pub role: ChatRole,
    pub text: String,
    pub created_at_ms: u64,
    pub status: MessageStatus,
    pub turn_id: Option<TurnId>,
    pub citations: Vec<Citation>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Citation {
    pub title: String,
    pub url: String,
    pub verified_public_https: bool,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AssistantArtifact {
    pub turn_id: TurnId,
    pub sequence: u64,
    pub kind: String,
    pub generation: String,
    pub path: PathBuf,
    pub display_name: String,
    pub size_bytes: u64,
    pub sha256: String,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum AssistantArtifactAdmissionStatus {
    Preparing,
    Prepared,
    Failed,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct AssistantArtifactAdmission {
    pub artifact_id: Option<String>,
    pub status: AssistantArtifactAdmissionStatus,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ChatState {
    pub conversation_id: ConversationId,
    pub draft: String,
    pub messages: Vec<ChatMessage>,
    pub active_turn: Option<TurnId>,
    pub last_sequence: u64,
    pub search_allowed_for_next_turn: bool,
    pub capability: ResourceState<AssistantCapability>,
    #[serde(default)]
    pub artifacts: Vec<AssistantArtifact>,
}

impl Default for ChatState {
    fn default() -> Self {
        Self {
            conversation_id: ConversationId::new(),
            draft: String::new(),
            messages: Vec::new(),
            active_turn: None,
            last_sequence: 0,
            search_allowed_for_next_turn: false,
            capability: ResourceState::Idle,
            artifacts: Vec::new(),
        }
    }
}

impl ChatState {
    pub fn push_message(&mut self, message: ChatMessage) {
        self.messages.push(message);
        let excess = self.messages.len().saturating_sub(MAX_TRANSCRIPT_MESSAGES);
        if excess > 0 {
            self.messages.drain(..excess);
        }
    }

    pub fn push_artifact(&mut self, artifact: AssistantArtifact) {
        if self.artifacts.iter().any(|existing| {
            existing.turn_id == artifact.turn_id && existing.sequence == artifact.sequence
        }) {
            return;
        }
        self.artifacts.push(artifact);
        let excess = self.artifacts.len().saturating_sub(MAX_ASSISTANT_ARTIFACTS);
        if excess > 0 {
            self.artifacts.drain(..excess);
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AssistantCapability {
    pub provider_available: bool,
    pub search_available: bool,
    pub reader_available: bool,
    #[serde(default)]
    pub upload_available: bool,
    pub detail: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct PaneState {
    pub design_map_visible: bool,
    pub evidence_visible: bool,
    pub forge_visible: bool,
    pub design_map_width: u16,
    pub evidence_width: u16,
    pub forge_height: u16,
}

impl Default for PaneState {
    fn default() -> Self {
        Self {
            design_map_visible: true,
            evidence_visible: true,
            forge_visible: true,
            design_map_width: 260,
            evidence_width: 320,
            forge_height: 320,
        }
    }
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct WorkspaceSelection {
    pub run_id: Option<String>,
    pub generation: Option<String>,
    pub object_id: Option<String>,
    pub generation_token: SelectionGeneration,
}

impl WorkspaceSelection {
    pub fn select_run(&mut self, run_id: Option<String>, generation: Option<String>) {
        self.run_id = run_id;
        self.generation = generation;
        self.object_id = None;
        self.generation_token.advance();
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct EvidenceState {
    pub run: ResourceState<Value>,
    pub parts: ResourceState<Value>,
    pub checks: ResourceState<Value>,
    pub report: ResourceState<String>,
    pub artifacts: ResourceState<Vec<ArtifactRecord>>,
    pub package: ResourceState<SavedOutput>,
    pub edit_targets: ResourceState<Vec<EditTargetDraft>>,
    pub history: ResourceState<HistoryView>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ArtifactRecord {
    pub name: String,
    pub size_bytes: Option<u64>,
    pub sha256: Option<String>,
    #[serde(default)]
    pub immutable_url: Option<String>,
    pub saved_path: Option<PathBuf>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SavedOutput {
    pub path: PathBuf,
    pub exact_bytes_preserved: bool,
    pub digest_verified: bool,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct EditTargetDraft {
    pub entity: String,
    pub field: String,
    pub original: Value,
    pub edited: Value,
    pub value_type: EditValueType,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EditValueType {
    Boolean,
    Number,
    String,
    Unsupported,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct HistoryView {
    pub project: String,
    pub generation: String,
    pub active_branch: String,
    pub active_commit: String,
    pub authored_state_sha256: String,
    pub object_format: String,
    pub oid_length: usize,
    pub branches: Vec<HistoryBranchView>,
    #[serde(default)]
    pub log: Vec<HistoryCommitView>,
    #[serde(default)]
    pub selected_commit: Option<Value>,
    #[serde(default)]
    pub comparison: Option<Value>,
    #[serde(default)]
    pub merge_preview: Option<Value>,
    pub requires_regeneration: bool,
    pub detail: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct HistoryBranchView {
    pub name: String,
    pub tip: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct HistoryCommitView {
    pub oid: String,
    pub parents: Vec<String>,
    pub message: String,
    pub committed_at: String,
    pub operation: String,
    pub source_generation: Option<String>,
    pub authored_state_sha256: String,
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct HistoryInputs {
    pub new_branch: String,
    pub from_commit: String,
    pub inspect_commit: String,
    pub compare_base: String,
    pub compare_head: String,
    pub merge_ours: String,
    pub merge_theirs: String,
    pub restore_commit: String,
    pub restore_branch: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct CameraSnapshot {
    pub version: u32,
    pub yaw_radians: f32,
    pub pitch_radians: f32,
    pub target: [f32; 3],
    pub distance: f32,
}

impl Default for CameraSnapshot {
    fn default() -> Self {
        Self {
            version: 1,
            yaw_radians: -std::f32::consts::FRAC_PI_4,
            pitch_radians: 0.615_479_7,
            target: [0.0; 3],
            distance: 10.0,
        }
    }
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct StageState {
    pub source_run_id: Option<String>,
    pub source_generation: Option<String>,
    pub model_name: Option<String>,
    pub mesh_count: usize,
    pub triangle_count: u64,
    #[serde(default)]
    pub objects: Vec<StageObject>,
    pub selected_object: Option<String>,
    pub wireframe: bool,
    pub camera: CameraSnapshot,
    pub last_valid_local_stl: Option<PathBuf>,
    #[serde(default)]
    pub last_valid_local_stls: Vec<PathBuf>,
    pub error: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct StageObject {
    pub object_id: String,
    pub display_name: String,
    pub triangle_count: u64,
    pub source_path: PathBuf,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ActivityItem {
    pub created_at_ms: u64,
    pub summary: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AppState {
    #[serde(skip, default)]
    pub workspace_id: WorkspaceId,
    pub project: ProjectState,
    pub mode: StudioMode,
    pub connection: ConnectionState,
    pub base_url: String,
    pub panes: PaneState,
    pub forge: ForgeState,
    pub chat: ChatState,
    pub selection: WorkspaceSelection,
    pub evidence: EvidenceState,
    pub history_inputs: HistoryInputs,
    pub stage: StageState,
    pub activity: Vec<ActivityItem>,
    pub notice: Option<String>,
    pub fixture_mode: bool,
    #[serde(skip, default)]
    pub dirty: bool,
    #[serde(skip, default)]
    pub save_revision: u64,
    #[serde(skip, default)]
    pub pending: PendingState,
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ProjectTransition {
    pub transition_id: RequestId,
    pub project_io: Option<RequestId>,
    pub clear_queued: bool,
}

#[derive(Clone, Debug, Default, Eq, PartialEq)]
pub struct PendingState {
    pub launch: Option<RequestId>,
    pub run_list: Option<RequestId>,
    pub project_io: Option<RequestId>,
    pub project_transition: Option<ProjectTransition>,
    pub project_save_revision: Option<u64>,
    pub project_save_path: Option<PathBuf>,
    pub project_save_snapshot: Option<Value>,
    pub local_stl: Option<RequestId>,
    pub stage_restore: Option<RequestId>,
    pub stage_restore_objects: Vec<StageObject>,
    pub stage_restore_model_name: Option<String>,
    pub stage_restore_selected_object: Option<String>,
    pub attachment: Option<RequestId>,
    pub assistant_start: Option<RequestId>,
    pub assistant_capabilities: Option<RequestId>,
    pub assistant_cancel: Option<RequestId>,
    pub assistant_draft: Option<String>,
    pub assistant_artifact_admissions: BTreeMap<(TurnId, u64), AssistantArtifactAdmission>,
    pub assistant_artifact_watermarks: BTreeMap<TurnId, Option<u64>>,
    pub history_branch: Option<RequestId>,
    pub history_commit: Option<RequestId>,
    pub history_compare: Option<RequestId>,
    pub history_merge: Option<RequestId>,
    pub stage_transfer: Option<TransferId>,
    pub transfers: BTreeMap<RequestId, TransferId>,
    pub run_watches: BTreeMap<String, RequestId>,
    pub submissions: BTreeMap<SubmissionId, RequestId>,
    pub retry_snapshot_rollbacks: BTreeMap<SubmissionId, Option<SubmissionSnapshot>>,
}

impl Default for AppState {
    fn default() -> Self {
        Self {
            workspace_id: WorkspaceId::new(),
            project: ProjectState::default(),
            mode: StudioMode::default(),
            connection: ConnectionState::Idle,
            base_url: crate::validation::DEFAULT_API_BASE_URL.to_owned(),
            panes: PaneState::default(),
            forge: ForgeState::default(),
            chat: ChatState::default(),
            selection: WorkspaceSelection::default(),
            evidence: EvidenceState::default(),
            history_inputs: HistoryInputs::default(),
            stage: StageState::default(),
            activity: Vec::new(),
            notice: None,
            fixture_mode: false,
            dirty: false,
            save_revision: 0,
            pending: PendingState::default(),
        }
    }
}

impl AppState {
    pub fn add_activity(&mut self, summary: impl Into<String>) {
        self.activity.push(ActivityItem {
            created_at_ms: now_ms(),
            summary: summary.into(),
        });
        let excess = self.activity.len().saturating_sub(MAX_ACTIVITY_ITEMS);
        if excess > 0 {
            self.activity.drain(..excess);
        }
    }

    pub fn selected_run(&self) -> Option<&RunNode> {
        let selected = self.selection.run_id.as_deref()?;
        self.project.runs.iter().find(|run| run.run_id == selected)
    }

    pub fn active_remote_run(&self) -> Option<&RunNode> {
        self.project
            .runs
            .iter()
            .find(|run| !run.local_only && run.truth.is_remotely_active())
    }
}

#[derive(Clone, Debug)]
pub enum RuntimeCommand {
    Launch {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        base_url: String,
    },
    RefreshRuns {
        workspace_id: WorkspaceId,
        request_id: RequestId,
    },
    CreateRun {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        submission_id: SubmissionId,
        snapshot: SubmissionSnapshot,
    },
    StopWatching {
        workspace_id: WorkspaceId,
        run_id: String,
    },
    WatchRun {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        run_id: String,
    },
    LoadProject {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        path: PathBuf,
    },
    SaveProject {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        save_revision: u64,
        path: PathBuf,
        state: Box<AppState>,
    },
    ImportLocalStl {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        path: PathBuf,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    ImportLocalStls {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        paths: Vec<PathBuf>,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    RestoreStageStl {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        path: PathBuf,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    RestoreStageStls {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        paths: Vec<PathBuf>,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    AddAttachment {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        path: PathBuf,
    },
    LoadRunResources {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
    },
    LoadHistory {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
    },
    CreateHistoryBranch {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        name: String,
        from_commit: Option<String>,
    },
    InspectHistoryCommit {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        commit: String,
    },
    CompareHistory {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        base: String,
        head: String,
    },
    PreviewHistoryMerge {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        ours: String,
        theirs: String,
    },
    RestoreHistory {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        submission_id: SubmissionId,
        selection_generation: SelectionGeneration,
        run_id: String,
        commit: String,
        branch: String,
    },
    RefineRun {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        submission_id: SubmissionId,
        parent_run_id: String,
        parent_generation: String,
        history_branch: Option<String>,
        edits: Vec<EditTargetDraft>,
    },
    LoadAssistantCapabilities {
        workspace_id: WorkspaceId,
        request_id: RequestId,
    },
    SendAssistant {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        project_id: ProjectId,
        conversation_id: ConversationId,
        message: String,
        mode: StudioMode,
        attachments: Vec<Attachment>,
        allow_web_search: bool,
        parent_run_id: Option<String>,
        parent_generation: Option<String>,
    },
    PrepareAssistantArtifact {
        workspace_id: WorkspaceId,
        turn_id: TurnId,
        sequence: u64,
        selection_generation: SelectionGeneration,
        metadata: Value,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    CancelAssistant {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        turn_id: TurnId,
    },
    DownloadArtifact {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        transfer_id: TransferId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
        artifact: ArtifactRecord,
        destination: Option<PathBuf>,
        load_in_stage: bool,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    DownloadPackage {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        transfer_id: TransferId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
        destination: PathBuf,
    },
    Shutdown,
}

#[derive(Debug)]
pub enum RuntimeEvent {
    Connection {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        state: ConnectionState,
    },
    RunsLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        runs: Vec<RunNode>,
    },
    RunAccepted {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        submission_id: SubmissionId,
        run_id: String,
    },
    RunStatus {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        submission_id: Option<SubmissionId>,
        run_id: String,
        generation: Option<String>,
        truth: RunTruth,
        detail: Option<String>,
    },
    WatchStopped {
        workspace_id: WorkspaceId,
        run_id: String,
        was_active: bool,
    },
    Failed {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        submission_id: Option<SubmissionId>,
        operation: String,
        message: String,
    },
    ProjectLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        state: Box<AppState>,
    },
    ProjectSaved {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        save_revision: u64,
        path: PathBuf,
    },
    LocalStlPrepared {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        path: PathBuf,
        display_name: String,
        triangle_count: u64,
        prepared_mesh: lattice_viewport::PreparedMesh,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    LocalStlsPrepared {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        paths: Vec<PathBuf>,
        display_names: Vec<String>,
        triangle_counts: Vec<u64>,
        prepared_meshes: Vec<lattice_viewport::PreparedMesh>,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    RestoredStlPrepared {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        path: PathBuf,
        display_name: String,
        triangle_count: u64,
        prepared_mesh: lattice_viewport::PreparedMesh,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    RestoredStlsPrepared {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        paths: Vec<PathBuf>,
        display_names: Vec<String>,
        triangle_counts: Vec<u64>,
        prepared_meshes: Vec<lattice_viewport::PreparedMesh>,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    AttachmentPrepared {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        attachment: Attachment,
    },
    RunResourcesLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
        run: ResourceState<Value>,
        parts: ResourceState<Value>,
        checks: ResourceState<Value>,
        report: ResourceState<String>,
        artifacts: ResourceState<Vec<ArtifactRecord>>,
        edit_targets: ResourceState<Vec<EditTargetDraft>>,
    },
    HistoryLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
        history: ResourceState<HistoryView>,
    },
    HistoryBranchCreated {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        branch: HistoryBranchView,
    },
    HistoryCommitLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        commit: Value,
    },
    HistoryComparisonLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        comparison: Value,
    },
    HistoryMergePreviewLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        selection_generation: SelectionGeneration,
        run_id: String,
        preview: Value,
    },
    AssistantCapabilitiesLoaded {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        capability: ResourceState<AssistantCapability>,
    },
    AssistantTurnStarted {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        turn_id: TurnId,
    },
    AssistantCancelAcknowledged {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        turn_id: TurnId,
        status: String,
    },
    AssistantArtifactAnnounced {
        workspace_id: WorkspaceId,
        turn_id: TurnId,
        sequence: u64,
        selection_generation: SelectionGeneration,
        metadata: Value,
    },
    AssistantArtifactPrepared {
        workspace_id: WorkspaceId,
        turn_id: TurnId,
        sequence: u64,
        selection_generation: SelectionGeneration,
        kind: String,
        generation: String,
        path: PathBuf,
        display_name: String,
        triangle_count: Option<u64>,
        prepared_mesh: Option<lattice_viewport::PreparedMesh>,
        size_bytes: u64,
        sha256: String,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    AssistantArtifactFailed {
        workspace_id: WorkspaceId,
        turn_id: TurnId,
        sequence: u64,
        selection_generation: SelectionGeneration,
        artifact_id: Option<String>,
        operation: String,
        message: String,
    },
    AssistantError {
        workspace_id: WorkspaceId,
        turn_id: TurnId,
        selection_generation: Option<SelectionGeneration>,
        operation: String,
        message: String,
        terminal: bool,
    },
    ArtifactSaved {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        transfer_id: TransferId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
        name: String,
        output: SavedOutput,
    },
    PackageSaved {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        transfer_id: TransferId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
        output: SavedOutput,
    },
    RemoteStlPrepared {
        workspace_id: WorkspaceId,
        request_id: RequestId,
        transfer_id: TransferId,
        selection_generation: SelectionGeneration,
        run_id: String,
        generation: String,
        path: PathBuf,
        display_name: String,
        triangle_count: u64,
        prepared_mesh: lattice_viewport::PreparedMesh,
        digest_verified: bool,
        replacement_token: Option<lattice_viewport::ReplacementToken>,
    },
    AssistantFrame {
        workspace_id: WorkspaceId,
        turn_id: TurnId,
        sequence: u64,
        event_type: String,
        data: Map<String, Value>,
    },
}

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |duration| {
            u64::try_from(duration.as_millis()).unwrap_or(u64::MAX)
        })
}

pub fn fixture_state() -> AppState {
    let mut state = AppState {
        fixture_mode: true,
        connection: ConnectionState::Ready {
            ownership: BackendOwnershipState::External,
        },
        ..AppState::default()
    };
    state.project.name = "Fixture Gearbox".to_owned();
    state.project.runs = vec![
        RunNode {
            run_id: "fixture-run-passed".to_owned(),
            submission_id: None,
            generation: Some("ver-fixture-003".to_owned()),
            parent_run_id: None,
            title: "Compact right-angle gearbox".to_owned(),
            truth: RunTruth::Passed,
            local_only: false,
            created_at_ms: 1_725_000_000_000,
        },
        RunNode {
            run_id: "fixture-run-partial".to_owned(),
            submission_id: None,
            generation: Some("ver-fixture-002".to_owned()),
            parent_run_id: Some("fixture-run-passed".to_owned()),
            title: "Vent pattern refinement".to_owned(),
            truth: RunTruth::Partial,
            local_only: false,
            created_at_ms: 1_725_000_000_100,
        },
    ];
    state.selection.select_run(
        Some("fixture-run-passed".to_owned()),
        Some("ver-fixture-003".to_owned()),
    );
    state.project.selected_run_id = state.selection.run_id.clone();
    state.stage.model_name = Some("gearbox.stl".to_owned());
    state.stage.mesh_count = 4;
    state.stage.triangle_count = 18_420;
    state.stage.objects = [
        ("fixture:housing", "housing", 5_000_u64),
        ("fixture:input-shaft", "input shaft", 4_500),
        ("fixture:output-shaft", "output shaft", 4_500),
        ("fixture:cover", "cover", 4_420),
    ]
    .into_iter()
    .map(|(object_id, display_name, triangle_count)| StageObject {
        object_id: object_id.to_owned(),
        display_name: display_name.to_owned(),
        triangle_count,
        source_path: PathBuf::from(format!("fixture/{object_id}.stl")),
    })
    .collect();
    state.stage.source_run_id = state.selection.run_id.clone();
    state.stage.source_generation = state.selection.generation.clone();
    state.evidence.parts = ResourceState::Ready(serde_json::json!({
        "parts": ["housing", "input shaft", "output shaft", "cover"]
    }));
    state.evidence.checks = ResourceState::Ready(serde_json::json!({
        "clearance": "passed",
        "wall_thickness": "passed"
    }));
    state.evidence.report = ResourceState::Ready(
        "Fixture measurements are deterministic and are not backend evidence.".to_owned(),
    );
    state.chat.push_message(ChatMessage {
        message_id: "fixture-message-1".to_owned(),
        role: ChatRole::User,
        text: "Make the gearbox compact and printable.".to_owned(),
        created_at_ms: 1_725_000_000_000,
        status: MessageStatus::Complete,
        turn_id: None,
        citations: Vec::new(),
    });
    state.chat.push_message(ChatMessage {
        message_id: "fixture-message-2".to_owned(),
        role: ChatRole::Assistant,
        text: "The fixture includes a four-part assembly and two measured checks.".to_owned(),
        created_at_ms: 1_725_000_000_050,
        status: MessageStatus::Complete,
        turn_id: Some(TurnId::new()),
        citations: Vec::new(),
    });
    state.evidence.history = ResourceState::Ready(HistoryView {
        project: "prj-fixture".to_owned(),
        generation: "ver-fixture-003".to_owned(),
        active_branch: "main".to_owned(),
        active_commit: "a".repeat(64),
        authored_state_sha256: "b".repeat(64),
        object_format: "sha256".to_owned(),
        oid_length: 64,
        branches: vec![HistoryBranchView {
            name: "main".to_owned(),
            tip: "a".repeat(64),
        }],
        log: vec![HistoryCommitView {
            oid: "a".repeat(64),
            parents: Vec::new(),
            message: "Fixture authored state".to_owned(),
            committed_at: "2026-07-17T00:00:00Z".to_owned(),
            operation: "generation".to_owned(),
            source_generation: Some("ver-fixture-003".to_owned()),
            authored_state_sha256: "b".repeat(64),
        }],
        selected_commit: None,
        comparison: None,
        merge_preview: None,
        requires_regeneration: false,
        detail: "Fixture history".to_owned(),
    });
    state.add_activity("Loaded deterministic fixture workspace");
    state
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn truth_mapping_does_not_equate_finished_with_passed() {
        assert_eq!(
            RunTruth::from_server("finished", None, false, false, Some(true), None),
            RunTruth::FinishedWithoutPass
        );
        assert_eq!(
            RunTruth::from_server("finished", Some(false), false, false, Some(true), None),
            RunTruth::NeedsAttention
        );
        assert_eq!(
            RunTruth::from_server("finished", Some(true), true, false, Some(true), None),
            RunTruth::Partial
        );
    }

    #[test]
    fn transcript_and_activity_are_bounded() {
        let mut state = AppState::default();
        for index in 0..(MAX_TRANSCRIPT_MESSAGES + 3) {
            state.chat.push_message(ChatMessage {
                message_id: format!("message-{index}"),
                role: ChatRole::System,
                text: String::new(),
                created_at_ms: 0,
                status: MessageStatus::Complete,
                turn_id: None,
                citations: Vec::new(),
            });
        }
        for index in 0..(MAX_ACTIVITY_ITEMS + 3) {
            state.add_activity(format!("activity-{index}"));
        }
        assert_eq!(state.chat.messages.len(), MAX_TRANSCRIPT_MESSAGES);
        assert_eq!(state.chat.messages[0].message_id, "message-3");
        assert_eq!(state.activity.len(), MAX_ACTIVITY_ITEMS);
        assert_eq!(state.activity[0].summary, "activity-3");
    }

    #[test]
    fn fixture_is_impossible_to_mistake_for_backend_data() {
        let state = fixture_state();
        assert!(state.fixture_mode);
        assert!(
            state
                .project
                .runs
                .iter()
                .all(|run| run.run_id.starts_with("fixture-"))
        );
        assert!(matches!(state.connection, ConnectionState::Ready { .. }));
    }
}
