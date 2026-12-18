//! Pure-Rust domain and I/O core for the native Lattice macOS application.
//!
//! This crate intentionally owns no AppKit or Metal object. All values exposed
//! to the application shell are owned, `Send` data.

mod assistant;
mod backend;
mod client;
mod coordinator;
mod models;

pub use assistant::{
    AssistantAttachmentRef, AssistantCapabilities, AssistantCapabilityLimits,
    AssistantCapabilitySurface, AssistantCitation, AssistantClarificationResumeRequest,
    AssistantEventFrame, AssistantMode, AssistantTurnRequest, AssistantTurnStatus,
    AssistantUploadedAttachment, AttachmentCapabilitySurface, GeneratedCadCapabilitySurface,
    ResearchCapabilitySurface, ASSISTANT_PROTOCOL_VERSION, MAX_EVENTS_PER_REPLAY,
    NATIVE_ASSISTANT_EVENT_TYPES,
};
pub use backend::{
    BackendConfig, BackendError, BackendLogLine, BackendLogStream, BackendManager,
    BackendOwnership, BackendStart,
};
pub use client::{ClientConfig, ClientError, LatticeClient, TransportKind};
pub use coordinator::{
    CoordinatorConfig, CoordinatorError, CoordinatorEvent, FinishedRun, PollCancellation,
    RunCoordinator, RunHandle, SubmissionCommand,
};
pub use models::{
    AnalysisGraphProjection, ApiErrorEnvelope, ArtifactList, CapabilityProjection,
    CapabilityRegistryProjection, CheckResult, CheckpointCountProjection, ChecksResponse,
    ClaimEvidenceGraphProjection, CompetencyAwardHistoryProjection, CompetencyAwardProjection,
    CompetencyProjection, CompetencyRequirementProjection, CompetencyWithdrawalProjection,
    ConfigurationProjection, CreateLocalRemoteRequest, Edit, EditTarget, EditTargetsResponse,
    EngineeringProgramProjection, HealthResponse, HistoryArtifactChange, HistoryArtifactPointer,
    HistoryBranch, HistoryByteAvailability, HistoryCommit, HistoryCommitDetails, HistoryComparison,
    HistoryEntityChange, HistoryFieldChange, HistoryInputArtifactPointer, HistoryLogResponse,
    HistoryMeasurementChange, HistoryMergeConflict, HistoryMergePreview, HistoryObjectFormat,
    HistoryOverview, HistoryRepositoryIdentity, HistoryRestoreResponse, HistorySelector,
    HistorySelectorKind, HistoryStateDiff, ImmutableAssetDescriptor, InputArtifact,
    LifecycleCheckpointProjection, ListRunsResponse, NotebookActionProjection, PartSummary,
    PartsResponse, ProductDefinitionGraphProjection, ProgramInvalidationProjection,
    ReleaseAuditOriginProjection, ReleaseAuditProjection, ReleaseAuthorityStatus,
    ReleaseAuthorizationProjection, ReleaseBaselineProjection, ReleaseBoundaryProjection,
    RemoteAction, RemoteAuthentication, RemoteBranchState, RemoteBranchStatus, RemoteCapability,
    RemoteConfiguration, RemoteErrorCode, RemoteFetchRequest, RemoteMergePreviewRequest,
    RemoteOperation, RemoteOperationAcceptance, RemoteOperationError, RemoteOperationRequest,
    RemoteOperationResult, RemoteOperationState, RemotePublishRequest, RemotePullRequest,
    RemotePushRequest, RemoteSyncOutcome, RemoteSyncStamp, RemoteTransport, RequirementCheck,
    RequirementGraphProjection, RiskProjection, RunRecord, RunStatus, RunStatusResponse,
    RunSubmission, RunSummary, TemplateFamily, UniversalProjectDocument,
    VerifiedCompetencyAuthorityProjection, VerifiedCompetencySubjectProjection,
    VerifiedReleaseAuthorityProjection, WorkPackageProjection,
};
