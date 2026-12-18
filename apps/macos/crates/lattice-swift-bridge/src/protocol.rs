use std::collections::HashSet;

use lattice_core::{
    ArtifactList, CheckResult, ChecksResponse, EditTarget, EditTargetsResponse, ListRunsResponse,
    PartSummary, PartsResponse, RequirementCheck, RunRecord, RunStatus, RunStatusResponse,
    RunSummary,
};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value};

pub const ABI_VERSION: u32 = 1;
pub const LEGACY_PROTOCOL_VERSION: u32 = 1;
pub const PROTOCOL_VERSION: u32 = 4;
pub const ASSISTANT_PROTOCOL_VERSION: u32 = 2;
pub const ASSISTANT_HTTP_PROTOCOL_VERSION: u32 = 1;
const _: () = assert!(ASSISTANT_PROTOCOL_VERSION == 2);
pub const SUPPORTED_PROTOCOL_VERSIONS: &[u32] = &[1, 2, 3, 4];
pub const MAX_ATTACHMENTS_PER_SUBMISSION: usize = 8;
pub const MAX_ATTACHMENT_BYTES: usize = 5 * 1024 * 1024;
pub const MAX_SUBMISSION_ATTACHMENT_BYTES: usize = 20 * 1024 * 1024;

const MAX_IDENTIFIER_BYTES: usize = 256;
const MAX_BRIEF_BYTES: usize = 256 * 1024;
const MAX_ERROR_MESSAGE_BYTES: usize = 4 * 1024;

#[derive(Clone, Debug, Default, Deserialize, PartialEq, Serialize)]
pub struct EmptyPayload {}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct CommandEnvelope {
    pub version: u32,
    pub workspace_id: String,
    pub request_id: String,
    #[serde(flatten)]
    pub command: Command,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
#[serde(tag = "type", content = "payload", rename_all = "snake_case")]
pub enum Command {
    Launch(EmptyPayload),
    RefreshRuns(EmptyPayload),
    WatchRun(WatchRunPayload),
    StopWatching(StopWatchingPayload),
    Submit(SubmitPayload),
    Retry(RetryPayload),
    LoadRunDetails(RunPayload),
    DownloadArtifact(DownloadArtifactPayload),
    DownloadPackage(RunPayload),
    LoadEditTargets(RunPayload),
    Iterate(IteratePayload),
    CloseWorkspace(EmptyPayload),
    Shutdown(EmptyPayload),
    AssistantStartTurn(AssistantStartTurnPayload),
    AssistantCancelTurn(AssistantTurnPayload),
    AssistantReconnectTurn(AssistantTurnPayload),
    AssistantGetCapabilities(EmptyPayload),
    AssistantResumeClarification(AssistantResumeClarificationPayload),
    HistoryLoadOverview(RunPayload),
    HistoryLoadBranches(RunPayload),
    HistoryLoadLog(HistoryLogPayload),
    HistoryLoadCommit(HistoryCommitPayload),
    HistoryCreateBranch(HistoryCreateBranchPayload),
    HistoryCompare(HistoryComparePayload),
    HistoryMergePreview(HistoryMergePreviewPayload),
    HistoryRestore(HistoryRestorePayload),
    HistoryListRemotes(RunPayload),
    HistoryListRemoteBranches(HistoryRemotePayload),
    HistoryConfigureRemote(HistoryConfigureRemotePayload),
    HistoryRemoveRemote(HistoryRemoveRemotePayload),
    HistoryCreateLocalBranch(HistoryCreateLocalBranchPayload),
    HistoryStartRemoteOperation(HistoryStartRemoteOperationPayload),
    HistoryListOperations(RunPayload),
    HistoryCancelOperation(HistoryCancelOperationPayload),
}

impl Command {
    pub fn submission_id(&self) -> Option<&str> {
        match self {
            Self::Submit(payload) => Some(&payload.submission_id),
            Self::Retry(payload) => Some(&payload.submission_id),
            Self::Iterate(payload) => Some(&payload.submission_id),
            _ => None,
        }
    }

    pub fn terminal_slots(&self) -> usize {
        match self {
            Self::Launch(_) | Self::Submit(_) | Self::Retry(_) | Self::Iterate(_) => 2,
            Self::WatchRun(_) => 2,
            Self::RefreshRuns(_)
            | Self::StopWatching(_)
            | Self::LoadRunDetails(_)
            | Self::DownloadArtifact(_)
            | Self::DownloadPackage(_)
            | Self::LoadEditTargets(_)
            | Self::CloseWorkspace(_) => 1,
            Self::Shutdown(_) => 1,
            // Assistant streams acquire one queue slot at a time with
            // backpressure. Reserving the 1,024-event protocol bound up front
            // would prevent a second document from starting a turn.
            Self::AssistantStartTurn(_)
            | Self::AssistantCancelTurn(_)
            | Self::AssistantReconnectTurn(_)
            | Self::AssistantGetCapabilities(_)
            | Self::AssistantResumeClarification(_) => 1,
            Self::HistoryLoadOverview(_)
            | Self::HistoryLoadBranches(_)
            | Self::HistoryLoadLog(_)
            | Self::HistoryLoadCommit(_)
            | Self::HistoryCreateBranch(_)
            | Self::HistoryCompare(_)
            | Self::HistoryMergePreview(_)
            | Self::HistoryRestore(_)
            | Self::HistoryListRemotes(_)
            | Self::HistoryListRemoteBranches(_)
            | Self::HistoryConfigureRemote(_)
            | Self::HistoryRemoveRemote(_)
            | Self::HistoryCreateLocalBranch(_)
            | Self::HistoryListOperations(_)
            | Self::HistoryCancelOperation(_) => 1,
            Self::HistoryStartRemoteOperation(_) => 2,
        }
    }

    pub fn is_history(&self) -> bool {
        matches!(
            self,
            Self::HistoryLoadOverview(_)
                | Self::HistoryLoadBranches(_)
                | Self::HistoryLoadLog(_)
                | Self::HistoryLoadCommit(_)
                | Self::HistoryCreateBranch(_)
                | Self::HistoryCompare(_)
                | Self::HistoryMergePreview(_)
                | Self::HistoryRestore(_)
                | Self::HistoryListRemotes(_)
                | Self::HistoryListRemoteBranches(_)
                | Self::HistoryConfigureRemote(_)
                | Self::HistoryRemoveRemote(_)
                | Self::HistoryCreateLocalBranch(_)
                | Self::HistoryStartRemoteOperation(_)
                | Self::HistoryListOperations(_)
                | Self::HistoryCancelOperation(_)
        )
    }
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct AssistantStartTurnPayload {
    pub protocol_version: u32,
    pub idempotency_key: String,
    #[serde(default)]
    pub workspace_id: Option<String>,
    #[serde(default)]
    pub project_id: Option<String>,
    pub conversation_id: String,
    pub message: String,
    pub mode: String,
    #[serde(default)]
    pub attachments: Vec<AssistantStagedAttachment>,
    pub allow_web_search: bool,
    #[serde(default)]
    pub engineering_settings: Option<Map<String, Value>>,
    #[serde(default)]
    pub parent_generation: Option<String>,
    #[serde(default)]
    pub parent_version: Option<String>,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct AssistantStagedAttachment {
    pub transfer_id: u64,
    pub sha256: String,
    pub display_filename: String,
    pub media_type: String,
    pub size_bytes: usize,
    pub kind: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct AssistantTurnPayload {
    pub turn_id: String,
    #[serde(default)]
    pub after_sequence: Option<u64>,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct AssistantResumeClarificationPayload {
    pub turn_id: String,
    pub clarification_id: String,
    pub idempotency_key: String,
    pub answer: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct WatchRunPayload {
    pub run_id: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct StopWatchingPayload {
    pub run_id: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct RunPayload {
    pub run_id: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryLogPayload {
    pub run_id: String,
    pub branch: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryCommitPayload {
    pub run_id: String,
    pub commit: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryCreateBranchPayload {
    pub run_id: String,
    pub branch: String,
    pub from_commit: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct HistorySelectorPayload {
    pub kind: String,
    pub value: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryComparePayload {
    pub run_id: String,
    pub base: HistorySelectorPayload,
    pub head: HistorySelectorPayload,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryMergePreviewPayload {
    pub run_id: String,
    pub ours: HistorySelectorPayload,
    pub theirs: HistorySelectorPayload,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryRestorePayload {
    pub run_id: String,
    pub commit: String,
    pub branch: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryRemotePayload {
    pub run_id: String,
    pub remote: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryConfigureRemotePayload {
    pub run_id: String,
    pub remote: String,
    pub url: String,
    #[serde(default)]
    pub expected_revision: Option<u64>,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryRemoveRemotePayload {
    pub run_id: String,
    pub remote: String,
    pub expected_revision: u64,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryCreateLocalBranchPayload {
    pub run_id: String,
    pub remote: String,
    pub remote_branch: String,
    pub local_branch: String,
    pub expected_remote_tip: String,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum HistoryRemoteActionPayload {
    Fetch,
    Publish,
    Push,
    Pull,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct HistoryOperationRequestPayload {
    #[serde(default)]
    pub branch: Option<String>,
    #[serde(default)]
    pub prune: bool,
    pub expected_remote_revision: u64,
    #[serde(default)]
    pub expected_remote_tip: Option<String>,
    #[serde(default)]
    pub expected_local_tip: Option<String>,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryStartRemoteOperationPayload {
    pub run_id: String,
    pub remote: String,
    pub action: HistoryRemoteActionPayload,
    pub request: HistoryOperationRequestPayload,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct HistoryCancelOperationPayload {
    pub run_id: String,
    pub operation_id: String,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct SubmitPayload {
    pub submission_id: String,
    pub brief: String,
    #[serde(default)]
    pub params: Map<String, Value>,
    #[serde(default)]
    pub starting_point: Option<StartingPoint>,
    #[serde(default)]
    pub attachments: Vec<AttachmentReference>,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum StartingPoint {
    Template { family: TemplateFamilyName },
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum TemplateFamilyName {
    ElectronicsEnclosure,
    AdapterPlate,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct AttachmentReference {
    pub transfer_id: u64,
    pub filename: String,
    pub kind: String,
    #[serde(default)]
    pub provenance: Map<String, Value>,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct RetryPayload {
    pub submission_id: String,
    pub original_submission_id: String,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum DownloadPurpose {
    View,
    Save,
}

#[derive(Clone, Debug, Deserialize, PartialEq)]
pub struct DownloadArtifactPayload {
    pub run_id: String,
    pub name: String,
    pub purpose: DownloadPurpose,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct IteratePayload {
    pub submission_id: String,
    pub parent_run_id: String,
    pub parent_generation: String,
    #[serde(default)]
    pub history_branch: Option<String>,
    pub edits: Vec<ScalarEdit>,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
pub struct ScalarEdit {
    pub entity: String,
    pub field: String,
    pub value: ScalarValue,
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ScalarValue {
    Boolean { value: bool },
    Number { value: f64 },
    String { value: String },
}

impl ScalarValue {
    pub fn to_json(&self) -> Value {
        match self {
            Self::Boolean { value } => Value::Bool(*value),
            Self::Number { value } => serde_json::json!(value),
            Self::String { value } => Value::String(value.clone()),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct AttachmentMetadata {
    pub filename: String,
    pub kind: String,
    pub byte_count: usize,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum DraftSnapshot {
    Create {
        brief: String,
        params: Map<String, Value>,
        starting_point: Option<StartingPoint>,
        attachments: Vec<AttachmentMetadata>,
    },
    Iterate {
        parent_run_id: String,
        parent_generation: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        history_branch: Option<String>,
        edits: Vec<ScalarEdit>,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct SafeError {
    pub category: String,
    pub message: String,
}

impl SafeError {
    pub fn new(category: impl Into<String>, message: impl AsRef<str>) -> Self {
        Self {
            category: category.into(),
            message: sanitize_message(message.as_ref()),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum ResourceResult<T> {
    Ready { value: T },
    Error { error: SafeError },
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeRuns {
    pub runs: Vec<BridgeRunSummary>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeRunSummary {
    pub id: String,
    pub example: String,
    pub status: RunStatus,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeRunStatus {
    pub id: String,
    pub status: RunStatus,
    pub state: Option<String>,
    pub passed: Option<bool>,
    pub error: Option<Value>,
    pub recovery_reason: Option<String>,
    pub parent: Option<String>,
    pub parent_generation: Option<String>,
    pub generation: Option<String>,
    pub checkpoint_generation: Option<String>,
    pub checkpoint_phase: Option<String>,
    pub completed_part_specs: Option<Vec<String>>,
    pub recovery_generation: Option<String>,
    pub resume_count: Option<u64>,
    pub resumed_from_generation: Option<String>,
    pub tier: Option<String>,
    pub assumptions: Option<Vec<Value>>,
    pub partial: Option<bool>,
    pub parts: Option<Value>,
    pub refusal: Option<Value>,
    pub history_status: Option<String>,
    pub history_branch: Option<String>,
    pub history_commit: Option<String>,
    pub history_object_format: Option<String>,
    pub history_error_code: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeRun {
    pub id: String,
    pub status: RunStatus,
    pub example: Option<String>,
    pub product_family: Option<String>,
    pub intake_kind: Option<String>,
    pub state: Option<String>,
    pub passed: Option<bool>,
    pub error: Option<Value>,
    pub recovery_reason: Option<String>,
    pub previous_status: Option<RunStatus>,
    pub parent: Option<String>,
    pub parent_generation: Option<String>,
    pub generation: Option<String>,
    pub checkpoint_generation: Option<String>,
    pub checkpoint_phase: Option<String>,
    pub completed_part_specs: Option<Vec<String>>,
    pub recovery_generation: Option<String>,
    pub resume_count: Option<u64>,
    pub resumed_from_generation: Option<String>,
    pub tier: Option<String>,
    pub assumptions: Option<Vec<Value>>,
    pub partial: Option<bool>,
    pub parts: Option<Value>,
    pub refusal: Option<Value>,
    pub history_status: Option<String>,
    pub history_branch: Option<String>,
    pub history_commit: Option<String>,
    pub history_object_format: Option<String>,
    pub history_error_code: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeArtifacts {
    pub generation: String,
    pub artifacts: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeParts {
    pub generation: String,
    pub parts: Vec<BridgePart>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgePart {
    pub id: String,
    pub name: String,
    pub kind: String,
    pub disposition: String,
    pub qty: u64,
    pub material: Option<String>,
    pub vendor: Option<String>,
    pub mpn: Option<String>,
    pub spec: Option<String>,
    pub cad: Vec<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeChecks {
    pub generation: String,
    pub requirements: Vec<BridgeRequirementCheck>,
    pub results: Vec<BridgeCheckResult>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeRequirementCheck {
    pub id: String,
    pub kind: String,
    pub text: String,
    pub verified_by: Vec<String>,
    pub applies_to: Vec<String>,
    pub unverifiable: Value,
    pub status: String,
    pub evidence: Vec<BridgeCheckResult>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct BridgeCheckResult {
    pub id: String,
    pub check: String,
    pub severity: String,
    pub status: String,
    pub target: Map<String, Value>,
    pub run: Option<String>,
    pub generation: Option<String>,
    pub producer: Option<String>,
    pub measured: Value,
    pub expected: Value,
    pub tolerance: Value,
    pub message: Option<String>,
    pub suggested_fix: Option<String>,
    pub requires_geometry_evidence: bool,
    pub evidence: Vec<Value>,
}

impl From<ListRunsResponse> for BridgeRuns {
    fn from(value: ListRunsResponse) -> Self {
        Self {
            runs: value.runs.into_iter().map(BridgeRunSummary::from).collect(),
        }
    }
}

impl From<RunSummary> for BridgeRunSummary {
    fn from(value: RunSummary) -> Self {
        Self {
            id: value.id,
            example: value.example,
            status: value.status,
        }
    }
}

impl From<RunStatusResponse> for BridgeRunStatus {
    fn from(value: RunStatusResponse) -> Self {
        Self {
            id: value.id,
            status: value.status,
            state: value.state,
            passed: value.passed,
            error: value.error.map(sanitize_event_value),
            recovery_reason: value.recovery_reason.map(sanitize_event_text),
            parent: value.parent,
            parent_generation: value.parent_generation,
            generation: value.generation,
            checkpoint_generation: value.checkpoint_generation,
            checkpoint_phase: value.checkpoint_phase,
            completed_part_specs: value.completed_part_specs,
            recovery_generation: value.recovery_generation,
            resume_count: value.resume_count,
            resumed_from_generation: value.resumed_from_generation,
            tier: value.tier,
            assumptions: value
                .assumptions
                .map(|values| values.into_iter().map(sanitize_event_value).collect()),
            partial: value.partial,
            parts: value.parts.map(sanitize_event_value),
            refusal: value.refusal.map(sanitize_event_value),
            history_status: value.history_status.map(sanitize_event_text),
            history_branch: value.history_branch.map(sanitize_event_text),
            history_commit: value.history_commit.map(sanitize_event_text),
            history_object_format: value.history_object_format.map(sanitize_event_text),
            history_error_code: value.history_error_code.map(sanitize_event_text),
        }
    }
}

impl From<RunRecord> for BridgeRun {
    fn from(value: RunRecord) -> Self {
        Self {
            id: value.id,
            status: value.status,
            example: value.example,
            product_family: value.product_family,
            intake_kind: value.intake_kind,
            state: value.state,
            passed: value.passed,
            error: value.error.map(sanitize_event_value),
            recovery_reason: value.recovery_reason.map(sanitize_event_text),
            previous_status: value.previous_status,
            parent: value.parent,
            parent_generation: value.parent_generation,
            generation: value.generation,
            checkpoint_generation: value.checkpoint_generation,
            checkpoint_phase: value.checkpoint_phase,
            completed_part_specs: value.completed_part_specs,
            recovery_generation: value.recovery_generation,
            resume_count: value.resume_count,
            resumed_from_generation: value.resumed_from_generation,
            tier: value.tier,
            assumptions: value
                .assumptions
                .map(|values| values.into_iter().map(sanitize_event_value).collect()),
            partial: value.partial,
            parts: value.parts.map(sanitize_event_value),
            refusal: value.refusal.map(sanitize_event_value),
            history_status: value.history_status.map(sanitize_event_text),
            history_branch: value.history_branch.map(sanitize_event_text),
            history_commit: value.history_commit.map(sanitize_event_text),
            history_object_format: value.history_object_format.map(sanitize_event_text),
            history_error_code: value.history_error_code.map(sanitize_event_text),
        }
    }
}

impl From<ArtifactList> for BridgeArtifacts {
    fn from(value: ArtifactList) -> Self {
        Self {
            generation: value.generation,
            artifacts: value.artifacts,
        }
    }
}

impl From<PartsResponse> for BridgeParts {
    fn from(value: PartsResponse) -> Self {
        Self {
            generation: value.generation,
            parts: value.parts.into_iter().map(BridgePart::from).collect(),
        }
    }
}

impl From<PartSummary> for BridgePart {
    fn from(value: PartSummary) -> Self {
        Self {
            id: value.id,
            name: value.name,
            kind: value.kind,
            disposition: value.disposition,
            qty: value.qty,
            material: value.material,
            vendor: value.vendor,
            mpn: value.mpn,
            spec: value.spec.map(sanitize_event_text),
            cad: value.cad,
        }
    }
}

impl From<ChecksResponse> for BridgeChecks {
    fn from(value: ChecksResponse) -> Self {
        Self {
            generation: value.generation,
            requirements: value
                .requirements
                .into_iter()
                .map(BridgeRequirementCheck::from)
                .collect(),
            results: value
                .results
                .into_iter()
                .map(BridgeCheckResult::from)
                .collect(),
        }
    }
}

impl From<RequirementCheck> for BridgeRequirementCheck {
    fn from(value: RequirementCheck) -> Self {
        Self {
            id: value.id,
            kind: value.kind,
            text: sanitize_event_text(value.text),
            verified_by: value.verified_by,
            applies_to: value.applies_to,
            unverifiable: sanitize_event_value(value.unverifiable),
            status: value.status,
            evidence: value
                .evidence
                .into_iter()
                .map(BridgeCheckResult::from)
                .collect(),
        }
    }
}

impl From<CheckResult> for BridgeCheckResult {
    fn from(value: CheckResult) -> Self {
        Self {
            id: value.id,
            check: value.check,
            severity: value.severity,
            status: value.status,
            target: sanitize_event_map(value.target),
            run: value.run,
            generation: value.generation,
            producer: value.producer,
            measured: sanitize_event_value(value.measured),
            expected: sanitize_event_value(value.expected),
            tolerance: sanitize_event_value(value.tolerance),
            message: value.message.map(sanitize_event_text),
            suggested_fix: value.suggested_fix.map(sanitize_event_text),
            requires_geometry_evidence: value.requires_geometry_evidence,
            evidence: value
                .evidence
                .into_iter()
                .map(sanitize_event_value)
                .collect(),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct EventEnvelope {
    pub version: u32,
    pub workspace_id: String,
    pub request_id: String,
    #[serde(flatten)]
    pub event: BridgeEvent,
}

impl EventEnvelope {
    pub fn new(context: &CommandContext, event: BridgeEvent) -> Self {
        Self {
            version: context.protocol_version,
            workspace_id: context.workspace_id.clone(),
            request_id: context.request_id.clone(),
            event,
        }
    }

    pub fn replaceable_key(&self) -> Option<String> {
        let identity = match &self.event {
            BridgeEvent::SubmissionConnecting { submission_id }
            | BridgeEvent::SubmissionStatus { submission_id, .. }
            | BridgeEvent::SubmissionTransientRetry { submission_id, .. } => {
                format!("submission:{submission_id}")
            }
            BridgeEvent::RunWatchStatus { run_id, .. }
            | BridgeEvent::RunWatchTransientRetry { run_id, .. } => {
                format!("watch:{run_id}")
            }
            BridgeEvent::HistoryOperationObserved {
                run_id,
                operation_id,
                terminal: false,
                ..
            } => format!("history-operation:{run_id}:{operation_id}"),
            _ => return None,
        };
        Some(format!("{}:{identity}", self.workspace_id))
    }

    pub fn queue_limit_error(self, byte_limit: usize) -> Self {
        Self {
            version: self.version,
            workspace_id: self.workspace_id,
            request_id: self.request_id,
            event: BridgeEvent::CommandError {
                submission_id: None,
                draft: None,
                error: SafeError::new(
                    "event_queue_limit",
                    format!(
                        "the command completed, but its event payload exceeded the {byte_limit}-byte event queue limit"
                    ),
                ),
            },
        }
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct CommandContext {
    pub workspace_id: String,
    pub request_id: String,
    pub workspace_epoch: u64,
    pub protocol_version: u32,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "type", content = "payload", rename_all = "snake_case")]
pub enum BridgeEvent {
    AssistantCapabilities {
        capabilities: lattice_core::AssistantCapabilities,
        backend_healthy: bool,
    },
    AssistantTurnAdmitted {
        submission_id: String,
        conversation_id: String,
        turn_id: String,
        idempotency_key: String,
        run_id: Option<String>,
    },
    AssistantStreamState {
        turn_id: String,
        state: String,
        after_sequence: Option<u64>,
        attempt: u32,
        recovery_required: bool,
        error: Option<SafeError>,
    },
    AssistantCancelUncertain {
        turn_id: String,
        recovery_required: bool,
        error: SafeError,
    },
    AssistantFrame {
        frame: lattice_core::AssistantEventFrame,
    },
    AssistantTurnStatus {
        turn_id: String,
        sequence: u64,
        phase: String,
        completed_steps: u64,
        total_steps: u64,
        #[serde(skip_serializing_if = "Option::is_none")]
        cost_usd: Option<f64>,
        #[serde(skip_serializing_if = "Option::is_none")]
        model_usage: Option<Value>,
    },
    AssistantAttachmentState {
        attachment_id: String,
        display_name: String,
        state: String,
        progress: f64,
        error: Option<SafeError>,
    },
    AssistantUnavailable {
        turn_id: String,
        #[serde(skip_serializing_if = "Option::is_none")]
        submission_id: Option<String>,
        error: SafeError,
    },
    BackendStatus {
        healthy: bool,
        ownership: String,
        started_by_app: bool,
        message: String,
    },
    RunsLoaded {
        runs: BridgeRuns,
    },
    RunsError {
        error: SafeError,
    },
    SubmissionConnecting {
        submission_id: String,
    },
    SubmissionAccepted {
        submission_id: String,
        run_id: String,
    },
    SubmissionStatus {
        submission_id: String,
        run_id: String,
        status: BridgeRunStatus,
    },
    SubmissionTransientRetry {
        submission_id: String,
        run_id: String,
        attempt: u32,
        error: SafeError,
    },
    SubmissionFinished {
        submission_id: String,
        run_id: String,
        status: BridgeRunStatus,
        run: BridgeRun,
        artifacts: ResourceResult<BridgeArtifacts>,
        parts: ResourceResult<BridgeParts>,
        checks: ResourceResult<BridgeChecks>,
        report: ResourceResult<String>,
        universal: ResourceResult<Value>,
        #[serde(skip_serializing_if = "Option::is_none")]
        release_authority: Option<ResourceResult<lattice_core::VerifiedReleaseAuthorityProjection>>,
        #[serde(skip_serializing_if = "Option::is_none")]
        competency_authority:
            Option<ResourceResult<lattice_core::VerifiedCompetencyAuthorityProjection>>,
        missing_stl: bool,
        retry_available: bool,
    },
    SubmissionError {
        submission_id: String,
        run_id: Option<String>,
        error: SafeError,
        draft: DraftSnapshot,
        retry_available: bool,
    },
    StaleGeneration {
        submission_id: String,
        parent_run_id: String,
        parent_generation: String,
        error: SafeError,
        reload_edit_targets: bool,
        draft: DraftSnapshot,
    },
    RunWatchReconnected {
        run_id: String,
    },
    RunWatchStatus {
        run_id: String,
        status: BridgeRunStatus,
    },
    RunWatchTransientRetry {
        run_id: String,
        attempt: u32,
        error: SafeError,
    },
    RunWatchFinished {
        run_id: String,
        submission_id: Option<String>,
        status: BridgeRunStatus,
        run: BridgeRun,
        artifacts: ResourceResult<BridgeArtifacts>,
        parts: ResourceResult<BridgeParts>,
        checks: ResourceResult<BridgeChecks>,
        report: ResourceResult<String>,
        universal: ResourceResult<Value>,
        #[serde(skip_serializing_if = "Option::is_none")]
        release_authority: Option<ResourceResult<lattice_core::VerifiedReleaseAuthorityProjection>>,
        #[serde(skip_serializing_if = "Option::is_none")]
        competency_authority:
            Option<ResourceResult<lattice_core::VerifiedCompetencyAuthorityProjection>>,
        missing_stl: bool,
        retry_available: bool,
    },
    WatchingStopped {
        run_id: String,
        submission_id: Option<String>,
        server_may_continue: bool,
        message: String,
    },
    RunWatchError {
        run_id: Option<String>,
        submission_id: Option<String>,
        error: SafeError,
        retry_available: bool,
    },
    RunDetailsLoaded {
        run_id: String,
        run: ResourceResult<BridgeRun>,
        artifacts: ResourceResult<BridgeArtifacts>,
        parts: ResourceResult<BridgeParts>,
        checks: ResourceResult<BridgeChecks>,
        report: ResourceResult<String>,
        universal: ResourceResult<Value>,
        #[serde(skip_serializing_if = "Option::is_none")]
        release_authority: Option<ResourceResult<lattice_core::VerifiedReleaseAuthorityProjection>>,
        #[serde(skip_serializing_if = "Option::is_none")]
        competency_authority:
            Option<ResourceResult<lattice_core::VerifiedCompetencyAuthorityProjection>>,
    },
    ArtifactReady {
        run_id: String,
        name: String,
        purpose: DownloadPurpose,
        transfer_id: u64,
        byte_count: usize,
    },
    ArtifactError {
        run_id: String,
        name: String,
        purpose: DownloadPurpose,
        error: SafeError,
    },
    PackageReady {
        run_id: String,
        filename: String,
        purpose: DownloadPurpose,
        transfer_id: u64,
        byte_count: usize,
    },
    PackageError {
        run_id: String,
        filename: String,
        purpose: DownloadPurpose,
        error: SafeError,
    },
    EditTargetsLoaded {
        run_id: String,
        generation: String,
        targets: Vec<NormalizedEditTarget>,
    },
    EditTargetsError {
        run_id: String,
        error: SafeError,
    },
    HistoryResult {
        run_id: String,
        result_type: String,
        result: Value,
    },
    HistoryError {
        run_id: Option<String>,
        code: String,
        message: String,
        retryable: bool,
    },
    HistoryOperationObserved {
        run_id: String,
        operation_id: String,
        terminal: bool,
        operation: Value,
    },
    ProtocolError {
        received_version: Option<u32>,
        error: SafeError,
    },
    CommandError {
        submission_id: Option<String>,
        draft: Option<DraftSnapshot>,
        error: SafeError,
    },
    WorkspaceClosed {
        canceled_watches: usize,
        discarded_transfers: usize,
        server_runs_may_continue: bool,
    },
    ShutdownRequested {
        message: String,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct NormalizedEditTarget {
    pub entity: String,
    pub component: String,
    pub label: String,
    pub field: String,
    pub value: NormalizedTargetValue,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub units: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub bounds: Option<NumberBounds>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub allowed_values: Vec<ScalarValue>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum NormalizedTargetValue {
    Boolean { value: bool },
    Number { value: f64 },
    String { value: String },
    Unsupported { json_type: String, reason: String },
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct NumberBounds {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub minimum: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub maximum: Option<f64>,
}

pub fn parse_command(bytes: &[u8]) -> Result<CommandEnvelope, String> {
    let envelope: CommandEnvelope =
        serde_json::from_slice(bytes).map_err(|error| format!("invalid command JSON: {error}"))?;
    validate_envelope(&envelope)?;
    Ok(envelope)
}

pub fn correlation_from_raw(bytes: &[u8]) -> (Option<String>, Option<String>, Option<u32>) {
    let Ok(Value::Object(value)) = serde_json::from_slice(bytes) else {
        return (None, None, None);
    };
    let workspace_id = value
        .get("workspace_id")
        .and_then(Value::as_str)
        .map(ToOwned::to_owned);
    let request_id = value
        .get("request_id")
        .and_then(Value::as_str)
        .map(ToOwned::to_owned);
    let version = value
        .get("version")
        .and_then(Value::as_u64)
        .and_then(|version| u32::try_from(version).ok());
    (workspace_id, request_id, version)
}

pub fn normalize_edit_targets(
    response: EditTargetsResponse,
) -> (String, Vec<NormalizedEditTarget>) {
    let targets = response
        .targets
        .into_iter()
        .map(normalize_edit_target)
        .collect();
    (response.generation, targets)
}

fn normalize_edit_target(target: EditTarget) -> NormalizedEditTarget {
    let value = match target.value {
        Value::Bool(value) => NormalizedTargetValue::Boolean { value },
        Value::Number(value) => value.as_f64().map_or_else(
            || NormalizedTargetValue::Unsupported {
                json_type: "number".into(),
                reason: "the numeric value cannot be represented as a finite 64-bit value".into(),
            },
            |value| NormalizedTargetValue::Number { value },
        ),
        Value::String(value) => NormalizedTargetValue::String { value },
        Value::Null => NormalizedTargetValue::Unsupported {
            json_type: "null".into(),
            reason: "null targets are metadata only and cannot be edited".into(),
        },
        Value::Array(_) => NormalizedTargetValue::Unsupported {
            json_type: "array".into(),
            reason: "array targets require a future typed editor and are not editable".into(),
        },
        Value::Object(_) => NormalizedTargetValue::Unsupported {
            json_type: "object".into(),
            reason: "object targets require a future typed editor and are not editable".into(),
        },
    };
    let units = target
        .extra
        .get("units")
        .or_else(|| target.extra.get("unit"))
        .and_then(Value::as_str)
        .map(ToOwned::to_owned);
    let minimum = target
        .extra
        .get("minimum")
        .or_else(|| target.extra.get("min"))
        .and_then(Value::as_f64);
    let maximum = target
        .extra
        .get("maximum")
        .or_else(|| target.extra.get("max"))
        .and_then(Value::as_f64);
    let bounds =
        (minimum.is_some() || maximum.is_some()).then_some(NumberBounds { minimum, maximum });
    let allowed_values = target
        .extra
        .get("allowed_values")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(scalar_from_json)
        .collect();
    NormalizedEditTarget {
        entity: target.entity,
        component: target.component,
        label: target.label,
        field: target.field,
        value,
        units,
        bounds,
        allowed_values,
    }
}

fn scalar_from_json(value: &Value) -> Option<ScalarValue> {
    match value {
        Value::Bool(value) => Some(ScalarValue::Boolean { value: *value }),
        Value::Number(value) => value.as_f64().map(|value| ScalarValue::Number { value }),
        Value::String(value) => Some(ScalarValue::String {
            value: value.clone(),
        }),
        _ => None,
    }
}

fn validate_envelope(envelope: &CommandEnvelope) -> Result<(), String> {
    if !SUPPORTED_PROTOCOL_VERSIONS.contains(&envelope.version) {
        return Err(format!(
            "unsupported command protocol version {}; expected {}",
            envelope.version, PROTOCOL_VERSION
        ));
    }
    validate_identifier(&envelope.workspace_id, "workspace_id")?;
    validate_identifier(&envelope.request_id, "request_id")?;
    if envelope.command.is_history() && envelope.version < 3 {
        return Err("history commands require bridge protocol version 3".into());
    }
    let assistant_command = matches!(
        &envelope.command,
        Command::AssistantStartTurn(_)
            | Command::AssistantCancelTurn(_)
            | Command::AssistantReconnectTurn(_)
            | Command::AssistantGetCapabilities(_)
            | Command::AssistantResumeClarification(_)
    );
    if assistant_command && envelope.version < 2 {
        return Err("assistant commands require bridge protocol version 2 or newer".into());
    }
    if matches!(
        &envelope.command,
        Command::AssistantGetCapabilities(_) | Command::AssistantResumeClarification(_)
    ) && envelope.version < 3
    {
        return Err(
            "assistant negotiation and resume controls require bridge protocol version 3".into(),
        );
    }
    match &envelope.command {
        Command::Launch(_)
        | Command::RefreshRuns(_)
        | Command::CloseWorkspace(_)
        | Command::Shutdown(_) => {}
        Command::WatchRun(payload) => validate_identifier(&payload.run_id, "run_id")?,
        Command::StopWatching(payload) => validate_identifier(&payload.run_id, "run_id")?,
        Command::LoadRunDetails(payload)
        | Command::DownloadPackage(payload)
        | Command::LoadEditTargets(payload) => validate_identifier(&payload.run_id, "run_id")?,
        Command::DownloadArtifact(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_filename(&payload.name, "artifact name")?;
        }
        Command::Submit(payload) => validate_submit(payload)?,
        Command::Retry(payload) => {
            validate_identifier(&payload.submission_id, "submission_id")?;
            validate_identifier(&payload.original_submission_id, "original_submission_id")?;
        }
        Command::Iterate(payload) => validate_iterate(payload)?,
        Command::AssistantStartTurn(payload) => validate_assistant_start(payload)?,
        Command::AssistantCancelTurn(payload) | Command::AssistantReconnectTurn(payload) => {
            validate_identifier(&payload.turn_id, "turn_id")?
        }
        Command::AssistantGetCapabilities(_) => {}
        Command::AssistantResumeClarification(payload) => {
            validate_identifier(&payload.turn_id, "turn_id")?;
            validate_identifier(&payload.clarification_id, "clarification_id")?;
            validate_identifier(&payload.idempotency_key, "idempotency_key")?;
            if payload.answer.trim().is_empty() || payload.answer.len() > 64 * 1024 {
                return Err("clarification answer is empty or too large".into());
            }
        }
        Command::HistoryLoadOverview(payload)
        | Command::HistoryLoadBranches(payload)
        | Command::HistoryListRemotes(payload)
        | Command::HistoryListOperations(payload) => {
            validate_identifier(&payload.run_id, "run_id")?
        }
        Command::HistoryLoadLog(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.branch, "branch")?;
        }
        Command::HistoryLoadCommit(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.commit, "commit")?;
        }
        Command::HistoryCreateBranch(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.branch, "branch")?;
            validate_identifier(&payload.from_commit, "from_commit")?;
        }
        Command::HistoryCompare(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_history_selector(&payload.base, "base")?;
            validate_history_selector(&payload.head, "head")?;
        }
        Command::HistoryMergePreview(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_history_selector(&payload.ours, "ours")?;
            validate_history_selector(&payload.theirs, "theirs")?;
        }
        Command::HistoryRestore(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.commit, "commit")?;
            validate_identifier(&payload.branch, "branch")?;
        }
        Command::HistoryListRemoteBranches(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.remote, "remote")?;
        }
        Command::HistoryConfigureRemote(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.remote, "remote")?;
            if payload.url.is_empty() || payload.url.len() > 2_048 {
                return Err("remote URL is empty or exceeds 2048 bytes".into());
            }
            if payload.url.chars().any(char::is_control) {
                return Err("remote URL must not contain control characters".into());
            }
        }
        Command::HistoryRemoveRemote(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.remote, "remote")?;
            if payload.expected_revision == 0 {
                return Err("expected_revision must be nonzero".into());
            }
        }
        Command::HistoryCreateLocalBranch(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.remote, "remote")?;
            validate_identifier(&payload.remote_branch, "remote_branch")?;
            validate_identifier(&payload.local_branch, "local_branch")?;
            validate_identifier(&payload.expected_remote_tip, "expected_remote_tip")?;
        }
        Command::HistoryStartRemoteOperation(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.remote, "remote")?;
            validate_history_operation_request(payload)?;
        }
        Command::HistoryCancelOperation(payload) => {
            validate_identifier(&payload.run_id, "run_id")?;
            validate_identifier(&payload.operation_id, "operation_id")?;
        }
    }
    Ok(())
}

fn validate_history_selector(selector: &HistorySelectorPayload, label: &str) -> Result<(), String> {
    if !matches!(selector.kind.as_str(), "branch" | "commit") {
        return Err(format!("{label} selector kind must be branch or commit"));
    }
    validate_identifier(&selector.value, &format!("{label} selector value"))
}

fn validate_history_operation_request(
    payload: &HistoryStartRemoteOperationPayload,
) -> Result<(), String> {
    let request = &payload.request;
    if request.expected_remote_revision == 0 {
        return Err("expected_remote_revision must be nonzero".into());
    }
    if let Some(branch) = &request.branch {
        validate_identifier(branch, "operation branch")?;
    }
    if let Some(tip) = &request.expected_remote_tip {
        validate_identifier(tip, "expected_remote_tip")?;
    }
    if let Some(tip) = &request.expected_local_tip {
        validate_identifier(tip, "expected_local_tip")?;
    }
    let valid = match payload.action {
        HistoryRemoteActionPayload::Fetch => {
            request.expected_remote_tip.is_none() && request.expected_local_tip.is_none()
        }
        HistoryRemoteActionPayload::Publish | HistoryRemoteActionPayload::Pull => {
            request.branch.is_some()
                && request.expected_local_tip.is_some()
                && request.expected_remote_tip.is_none()
                && !request.prune
        }
        HistoryRemoteActionPayload::Push => {
            request.branch.is_some()
                && request.expected_local_tip.is_some()
                && request.expected_remote_tip.is_some()
                && !request.prune
        }
    };
    valid
        .then_some(())
        .ok_or_else(|| "remote operation request does not match its action".into())
}

fn validate_assistant_start(payload: &AssistantStartTurnPayload) -> Result<(), String> {
    let _bridge_protocol = ASSISTANT_PROTOCOL_VERSION;
    if payload.protocol_version != ASSISTANT_HTTP_PROTOCOL_VERSION {
        return Err("assistant HTTP protocol_version must be 1".into());
    }
    if payload.message.trim().is_empty() || payload.message.len() > 64 * 1024 {
        return Err("assistant message is empty or too large".into());
    }
    for (value, label) in [
        (&payload.idempotency_key, "idempotency_key"),
        (&payload.conversation_id, "conversation_id"),
    ] {
        validate_identifier(value, label)?;
    }
    if let Some(workspace_id) = &payload.workspace_id {
        validate_identifier(workspace_id, "workspace_id")?;
    }
    if payload.attachments.len() > 12 {
        return Err("at most 12 assistant attachments are allowed".into());
    }
    let mut total = 0usize;
    let mut transfer_ids = HashSet::new();
    for attachment in &payload.attachments {
        if attachment.transfer_id == 0
            || !transfer_ids.insert(attachment.transfer_id)
            || attachment.sha256.len() != 64
            || !attachment
                .sha256
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            || attachment.size_bytes == 0
            || attachment.size_bytes > 8 * 1024 * 1024
        {
            return Err("invalid staged assistant attachment".into());
        }
        total = total.saturating_add(attachment.size_bytes);
        validate_filename(&attachment.display_filename, "attachment filename")?;
        validate_identifier(&attachment.media_type, "attachment media_type")?;
        validate_identifier(&attachment.kind, "attachment kind")?;
    }
    if total > 32 * 1024 * 1024 {
        return Err("assistant attachment aggregate exceeds limit".into());
    }
    Ok(())
}

fn validate_submit(payload: &SubmitPayload) -> Result<(), String> {
    validate_identifier(&payload.submission_id, "submission_id")?;
    if payload.brief.trim().is_empty() {
        return Err("brief must not be empty".into());
    }
    if payload.brief.len() > MAX_BRIEF_BYTES {
        return Err(format!(
            "brief exceeds the {MAX_BRIEF_BYTES}-byte bridge limit"
        ));
    }
    if payload.attachments.len() > MAX_ATTACHMENTS_PER_SUBMISSION {
        return Err(format!(
            "at most {MAX_ATTACHMENTS_PER_SUBMISSION} attachments are allowed"
        ));
    }
    let mut transfer_ids = HashSet::new();
    for attachment in &payload.attachments {
        if attachment.transfer_id == 0 {
            return Err("attachment transfer_id must be nonzero".into());
        }
        if !transfer_ids.insert(attachment.transfer_id) {
            return Err(format!(
                "attachment transfer {} is referenced more than once",
                attachment.transfer_id
            ));
        }
        validate_filename(&attachment.filename, "attachment filename")?;
        validate_identifier(&attachment.kind, "attachment kind")?;
    }
    Ok(())
}

fn validate_iterate(payload: &IteratePayload) -> Result<(), String> {
    validate_identifier(&payload.submission_id, "submission_id")?;
    validate_identifier(&payload.parent_run_id, "parent_run_id")?;
    validate_identifier(&payload.parent_generation, "parent_generation")?;
    if let Some(history_branch) = payload.history_branch.as_deref() {
        validate_identifier(history_branch, "history_branch")?;
    }
    if payload.edits.is_empty() {
        return Err("iterate requires at least one typed edit".into());
    }
    for edit in &payload.edits {
        validate_identifier(&edit.entity, "edit entity")?;
        validate_identifier(&edit.field, "edit field")?;
        match &edit.value {
            ScalarValue::Number { value } if !value.is_finite() => {
                return Err("numeric edit values must be finite".into());
            }
            ScalarValue::String { value } if value.len() > MAX_BRIEF_BYTES => {
                return Err("string edit value exceeds the bridge limit".into());
            }
            _ => {}
        }
    }
    Ok(())
}

fn validate_identifier(value: &str, label: &str) -> Result<(), String> {
    if value.is_empty() {
        return Err(format!("{label} must not be empty"));
    }
    if value.len() > MAX_IDENTIFIER_BYTES {
        return Err(format!("{label} exceeds {MAX_IDENTIFIER_BYTES} bytes"));
    }
    if value.chars().any(char::is_control) {
        return Err(format!("{label} must not contain control characters"));
    }
    Ok(())
}

fn validate_filename(value: &str, label: &str) -> Result<(), String> {
    validate_identifier(value, label)?;
    if matches!(value, "." | "..") || value.contains(['/', '\\', '\0']) {
        return Err(format!("{label} must be one safe basename"));
    }
    Ok(())
}

pub(crate) fn sanitize_event_text(raw: String) -> String {
    if contains_sensitive_marker(&raw)
        || raw.contains("/Users/")
        || raw.contains("/private/")
        || raw.starts_with("file://")
    {
        "[redacted potentially sensitive value]".into()
    } else {
        raw
    }
}

pub(crate) fn sanitize_event_map(values: Map<String, Value>) -> Map<String, Value> {
    values
        .into_iter()
        .filter_map(|(key, value)| {
            (!sensitive_key(&key)).then(|| (key, sanitize_event_value(value)))
        })
        .collect()
}

pub(crate) fn sanitize_event_value(value: Value) -> Value {
    match value {
        Value::String(value) => Value::String(sanitize_event_text(value)),
        Value::Array(values) => {
            Value::Array(values.into_iter().map(sanitize_event_value).collect())
        }
        Value::Object(values) => Value::Object(sanitize_event_map(values)),
        other => other,
    }
}

pub(crate) fn sanitize_event_value_bounded(value: Value) -> Value {
    fn visit(value: Value, depth: usize, nodes: &mut usize) -> Value {
        *nodes = nodes.saturating_add(1);
        if *nodes > 256 || depth > 6 {
            return Value::String("[redacted oversized assistant data]".into());
        }
        match value {
            Value::String(value) => {
                Value::String(sanitize_event_text(value.chars().take(4096).collect()))
            }
            Value::Array(values) => Value::Array(
                values
                    .into_iter()
                    .take(128)
                    .map(|v| visit(v, depth + 1, nodes))
                    .collect(),
            ),
            Value::Object(values) => Value::Object(
                values
                    .into_iter()
                    .take(128)
                    .filter_map(|(key, value)| {
                        (!sensitive_key(&key)).then(|| (key, visit(value, depth + 1, nodes)))
                    })
                    .collect(),
            ),
            other => other,
        }
    }
    visit(value, 0, &mut 0)
}

fn sensitive_key(key: &str) -> bool {
    let normalized = key.to_ascii_lowercase();
    [
        "api_key",
        "api-key",
        "authorization",
        "credential",
        "password",
        "secret",
        "access_token",
        "refresh_token",
        "environment",
        "env_vars",
        "raw_log",
        "backend_log",
        "file_path",
        "filesystem_path",
        "local_path",
        "raw_html",
        "reasoning",
        "analysis",
        "chain_of_thought",
        "system_prompt",
    ]
    .iter()
    .any(|marker| normalized.contains(marker))
        || normalized == "token"
}

fn contains_sensitive_marker(raw: &str) -> bool {
    let normalized = raw.to_ascii_lowercase();
    [
        "zai_api_key",
        "authorization",
        "bearer ",
        "access_token",
        "refresh_token",
        "credential",
        "api_key",
        "api-key",
        "password=",
        "secret=",
    ]
    .iter()
    .any(|marker| normalized.contains(marker))
        || normalized.starts_with("sk-")
        || normalized.contains(" sk-")
        || normalized.contains("=sk-")
        || normalized.contains(":sk-")
}

fn sanitize_message(raw: &str) -> String {
    if contains_sensitive_marker(raw) {
        return "[redacted potentially sensitive error]".into();
    }
    let mut output = String::new();
    for character in raw.chars().take(MAX_ERROR_MESSAGE_BYTES) {
        output.push(character);
    }
    if raw.chars().count() > MAX_ERROR_MESSAGE_BYTES {
        output.push_str("…[truncated]");
    }
    output
}

pub fn missing_stl(artifacts: &ResourceResult<BridgeArtifacts>) -> bool {
    match artifacts {
        ResourceResult::Ready { value } => !value
            .artifacts
            .iter()
            .any(|name| name.to_ascii_lowercase().ends_with(".stl")),
        ResourceResult::Error { .. } => true,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn version_is_required_and_unknown_fields_are_tolerated() {
        let v2 = br#"{"version":2,"workspace_id":"w","request_id":"r","type":"refresh_runs","payload":{}}"#;
        assert_eq!(parse_command(v2).unwrap().version, 2);

        let missing =
            br#"{"workspace_id":"w","request_id":"r","type":"refresh_runs","payload":{}}"#;
        assert!(
            parse_command(missing)
                .unwrap_err()
                .contains("missing field")
        );

        let future = br#"{"version":1,"workspace_id":"w","request_id":"r","future":true,"type":"refresh_runs","payload":{"future_payload":42}}"#;
        assert!(matches!(
            parse_command(future).unwrap().command,
            Command::RefreshRuns(_)
        ));
    }

    #[test]
    fn history_commands_are_v3_only_and_reserve_truthful_terminal_capacity() {
        let mut load = json!({
            "version": 3,
            "workspace_id": "w",
            "request_id": "history-load",
            "type": "history_load_overview",
            "payload": {"run_id": "run-1"}
        });
        let parsed = parse_command(&serde_json::to_vec(&load).unwrap()).unwrap();
        assert!(parsed.command.is_history());
        assert_eq!(parsed.command.terminal_slots(), 1);

        load["version"] = json!(2);
        assert_eq!(
            parse_command(&serde_json::to_vec(&load).unwrap()).unwrap_err(),
            "history commands require bridge protocol version 3"
        );

        let start = json!({
            "version": 3,
            "workspace_id": "w",
            "request_id": "history-operation-request",
            "type": "history_start_remote_operation",
            "payload": {
                "run_id": "run-1",
                "remote": "origin",
                "action": "fetch",
                "request": {
                    "branch": "main",
                    "prune": true,
                    "expected_remote_revision": 1
                }
            }
        });
        let parsed = parse_command(&serde_json::to_vec(&start).unwrap()).unwrap();
        assert_eq!(parsed.command.terminal_slots(), 2);
    }

    #[test]
    fn history_remote_action_shapes_fail_closed() {
        let invalid_push = json!({
            "version": 3,
            "workspace_id": "w",
            "request_id": "history-push-request",
            "type": "history_start_remote_operation",
            "payload": {
                "run_id": "run-1",
                "remote": "origin",
                "action": "push",
                "request": {
                    "branch": "main",
                    "prune": false,
                    "expected_remote_revision": 1,
                    "expected_local_tip": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
                }
            }
        });
        assert!(
            parse_command(&serde_json::to_vec(&invalid_push).unwrap())
                .unwrap_err()
                .contains("does not match its action")
        );

        let invalid_revision = json!({
            "version": 3,
            "workspace_id": "w",
            "request_id": "history-fetch-request",
            "type": "history_start_remote_operation",
            "payload": {
                "run_id": "run-1",
                "remote": "origin",
                "action": "fetch",
                "request": {"prune": false, "expected_remote_revision": 0}
            }
        });
        assert!(
            parse_command(&serde_json::to_vec(&invalid_revision).unwrap())
                .unwrap_err()
                .contains("must be nonzero")
        );
    }

    #[test]
    fn typed_edit_values_reject_compound_input() {
        let compound = br#"{"version":1,"workspace_id":"w","request_id":"r","type":"iterate","payload":{"submission_id":"s","parent_run_id":"run","parent_generation":"gen","edits":[{"entity":"e","field":"f","value":{"kind":"object","value":{}}}]}}"#;
        assert!(parse_command(compound).is_err());
    }

    #[test]
    fn iterate_history_branch_is_optional_and_validated() {
        let mut command = json!({
            "version": 1,
            "workspace_id": "w",
            "request_id": "iterate",
            "type": "iterate",
            "payload": {
                "submission_id": "submission-1",
                "parent_run_id": "run-1",
                "parent_generation": "generation-1",
                "history_branch": "iteration/smoke",
                "edits": [{
                    "entity": "spec-shell",
                    "field": "parameters.thickness_mm",
                    "value": {"kind": "number", "value": 1.9}
                }]
            }
        });

        let parsed = parse_command(&serde_json::to_vec(&command).unwrap()).unwrap();
        assert!(matches!(
            parsed.command,
            Command::Iterate(IteratePayload {
                history_branch: Some(ref branch),
                ..
            }) if branch == "iteration/smoke"
        ));

        command["payload"]
            .as_object_mut()
            .unwrap()
            .remove("history_branch");
        let parsed = parse_command(&serde_json::to_vec(&command).unwrap()).unwrap();
        assert!(matches!(
            parsed.command,
            Command::Iterate(IteratePayload {
                history_branch: None,
                ..
            })
        ));

        command["payload"]["history_branch"] = json!("iteration/\nsmoke");
        assert_eq!(
            parse_command(&serde_json::to_vec(&command).unwrap()).unwrap_err(),
            "history_branch must not contain control characters"
        );
    }

    #[test]
    fn normalization_keeps_scalar_types_and_marks_compounds_unsupported() {
        let response: EditTargetsResponse = serde_json::from_value(json!({
            "generation": "ver-1",
            "targets": [
                {"entity":"a","component":"c","label":"flag","field":"parameters.flag","value":true},
                {"entity":"b","component":"c","label":"size","field":"parameters.size","value":2.5,"units":"mm","minimum":1.0,"maximum":5.0},
                {"entity":"c","component":"c","label":"compound","field":"parameters.compound","value":{"x":1}}
            ]
        }))
        .unwrap();
        let (generation, targets) = normalize_edit_targets(response);
        assert_eq!(generation, "ver-1");
        assert!(matches!(
            targets[0].value,
            NormalizedTargetValue::Boolean { value: true }
        ));
        assert_eq!(targets[1].units.as_deref(), Some("mm"));
        assert_eq!(targets[1].bounds.as_ref().unwrap().maximum, Some(5.0));
        assert!(matches!(
            targets[2].value,
            NormalizedTargetValue::Unsupported { ref json_type, .. } if json_type == "object"
        ));
        let encoded = serde_json::to_string(&targets[2]).unwrap();
        assert!(!encoded.contains("\\\"x\\\""));
    }

    #[test]
    fn honest_finished_truth_survives_event_serialization() {
        let status: RunStatusResponse = serde_json::from_value(json!({
            "id":"run-1","status":"finished","passed":null,"partial":true,
            "refusal":{"reason":"ambiguous"}
        }))
        .unwrap();
        let run: RunRecord = serde_json::from_value(json!({
            "id":"run-1","status":"finished","passed":null,"partial":true,
            "refusal":{"reason":"ambiguous"}
        }))
        .unwrap();
        let artifacts = ResourceResult::Ready {
            value: BridgeArtifacts {
                generation: "ver-1".into(),
                artifacts: vec!["report.md".into()],
            },
        };
        let event = EventEnvelope::new(
            &CommandContext {
                workspace_id: "w".into(),
                request_id: "r".into(),
                workspace_epoch: 0,
                protocol_version: PROTOCOL_VERSION,
            },
            BridgeEvent::SubmissionFinished {
                submission_id: "s".into(),
                run_id: "run-1".into(),
                status: status.into(),
                run: run.into(),
                artifacts: artifacts.clone(),
                parts: ResourceResult::Error {
                    error: SafeError::new("conflict", "no geometry"),
                },
                checks: ResourceResult::Error {
                    error: SafeError::new("conflict", "no checks"),
                },
                report: ResourceResult::Ready {
                    value: "partial report".into(),
                },
                universal: ResourceResult::Error {
                    error: SafeError::new("not_found", "universal state unavailable"),
                },
                release_authority: None,
                competency_authority: None,
                missing_stl: missing_stl(&artifacts),
                retry_available: true,
            },
        );
        let encoded = serde_json::to_value(event).unwrap();
        assert_eq!(encoded["payload"]["run"]["passed"], Value::Null);
        assert_eq!(encoded["payload"]["run"]["partial"], true);
        assert_eq!(encoded["payload"]["run"]["refusal"]["reason"], "ambiguous");
        assert_eq!(encoded["payload"]["missing_stl"], true);
    }

    #[test]
    fn error_messages_redact_secret_markers() {
        assert_eq!(
            SafeError::new("test", "Authorization: Bearer private").message,
            "[redacted potentially sensitive error]"
        );
    }

    #[test]
    fn assistant_unavailable_preserves_submission_correlation() {
        let event = EventEnvelope::new(
            &CommandContext {
                workspace_id: "workspace-1".into(),
                request_id: "request-1".into(),
                workspace_epoch: 1,
                protocol_version: PROTOCOL_VERSION,
            },
            BridgeEvent::AssistantUnavailable {
                turn_id: "conversation-1".into(),
                submission_id: Some("assistant-submission-1".into()),
                error: SafeError::new("capability_unavailable", "assistant is unavailable"),
            },
        );
        let encoded = serde_json::to_value(event).unwrap();
        assert_eq!(encoded["type"], "assistant_unavailable");
        assert_eq!(
            encoded["payload"]["submission_id"],
            "assistant-submission-1"
        );
        assert_eq!(encoded["payload"]["turn_id"], "conversation-1");
    }

    #[test]
    fn backend_extensions_and_sensitive_values_cannot_cross_event_dtos() {
        let core_runs: ListRunsResponse = serde_json::from_value(json!({
            "runs":[{
                "id":"run-1","example":"assembly","status":"running",
                "api_key":"private-run-value"
            }],
            "raw_log":"Authorization: Bearer private-list-value"
        }))
        .unwrap();
        let runs = serde_json::to_value(BridgeRuns::from(core_runs)).unwrap();
        let encoded_runs = serde_json::to_string(&runs).unwrap();
        assert!(!encoded_runs.contains("api_key"));
        assert!(!encoded_runs.contains("raw_log"));
        assert!(!encoded_runs.contains("private"));

        let core_status: RunStatusResponse = serde_json::from_value(json!({
            "id":"run-1","status":"failed",
            "error":{"message":"Authorization: Bearer private-status-value","token":"hidden"},
            "history_status":"recorded",
            "history_branch":"main",
            "history_commit":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "history_object_format":"sha256",
            "history_attempted_commit":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            "backend_log":"must not escape"
        }))
        .unwrap();
        let status = serde_json::to_value(BridgeRunStatus::from(core_status)).unwrap();
        let encoded_status = serde_json::to_string(&status).unwrap();
        assert!(!encoded_status.contains("backend_log"));
        assert!(!encoded_status.contains("token"));
        assert!(!encoded_status.contains("private-status-value"));
        assert_eq!(
            status["error"]["message"],
            "[redacted potentially sensitive value]"
        );
        assert_eq!(status["history_status"], "recorded");
        assert_eq!(status["history_branch"], "main");
        assert_eq!(
            status["history_commit"],
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        );
        assert_eq!(status["history_object_format"], "sha256");
        assert!(status.get("history_attempted_commit").is_none());

        let conflict: RunStatusResponse = serde_json::from_value(json!({
            "id":"run-2","status":"finished",
            "history_status":"conflict",
            "history_branch":"mounting/right",
            "history_attempted_commit":"cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
        }))
        .unwrap();
        let conflict = serde_json::to_value(BridgeRunStatus::from(conflict)).unwrap();
        assert_eq!(conflict["history_status"], "conflict");
        assert_eq!(conflict["history_branch"], "mounting/right");
        assert_eq!(conflict["history_commit"], Value::Null);
        assert!(conflict.get("history_attempted_commit").is_none());

        let safe_map = sanitize_event_map(
            serde_json::from_value(json!({
                "width":42,
                "credentials":{"password":"private-draft-value"}
            }))
            .unwrap(),
        );
        assert_eq!(safe_map["width"], 42);
        assert!(
            !serde_json::to_string(&safe_map)
                .unwrap()
                .contains("private")
        );
    }
}
