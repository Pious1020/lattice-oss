use std::{
    collections::{BTreeMap, BTreeSet},
    time::Duration,
};

use base64::{engine::general_purpose::STANDARD as BASE64_STANDARD, Engine as _};
use futures_util::StreamExt as _;
use reqwest::{Method, Response, StatusCode, Url};
use ring::digest::{digest, SHA256};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::{Map, Value};
use thiserror::Error;

use crate::models::{
    ApiErrorEnvelope, ArtifactList, ChecksResponse, CreateLocalRemoteRequest, Edit,
    EditTargetsResponse, HealthResponse, HistoryArtifactPointer, HistoryBranch, HistoryCommit,
    HistoryCommitDetails, HistoryComparison, HistoryLogResponse, HistoryMergePreview,
    HistoryObjectFormat, HistoryOverview, HistoryRepositoryIdentity, HistoryRestoreResponse,
    HistorySelector, HistorySelectorKind, ImmutableAssetDescriptor, InputArtifact,
    ListRunsResponse, PartsResponse, RemoteAuthentication, RemoteBranchStatus, RemoteCapability,
    RemoteConfiguration, RemoteFetchRequest, RemoteMergePreviewRequest, RemoteOperation,
    RemoteOperationAcceptance, RemoteOperationRequest, RemotePublishRequest, RemotePullRequest,
    RemotePushRequest, RemoteTransport, RunRecord, RunStatusResponse, RunSubmission,
    TemplateFamily, UniversalProjectDocument, VerifiedCompetencyAuthorityProjection,
    VerifiedReleaseAuthorityProjection,
};

const ERROR_RESPONSE_LIMIT: usize = 256 * 1024;
const MAX_HISTORY_BRANCHES: usize = 1024;
const MAX_HISTORY_LOG: usize = 200;
const MAX_HISTORY_REMOTES: usize = 16;
const MAX_REMOTE_STATUSES: usize = 1024;
const MAX_REMOTE_OPERATIONS: usize = 256;
const MAX_REMOTE_OPERATION_PAGE: usize = 200;
const MAX_REMOTE_REF_CHANGES: usize = 2048;
const MAX_REMOTE_TRACKING_REFS: usize = 1024;
const MAX_HISTORY_ENTITIES: usize = 1024;
const MAX_HISTORY_PARENTS: usize = 2;

#[derive(Clone, Debug)]
pub struct ClientConfig {
    pub connect_timeout: Duration,
    pub request_timeout: Duration,
    pub json_response_limit: usize,
    pub report_response_limit: usize,
    pub artifact_response_limit: usize,
}

impl Default for ClientConfig {
    fn default() -> Self {
        Self {
            connect_timeout: Duration::from_secs(3),
            request_timeout: Duration::from_secs(45),
            json_response_limit: 16 * 1024 * 1024,
            report_response_limit: 16 * 1024 * 1024,
            artifact_response_limit: 512 * 1024 * 1024,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum TransportKind {
    Connect,
    Request,
}

#[derive(Clone, Debug, Error, PartialEq)]
pub enum ClientError {
    #[error("invalid Lattice base URL: {0}")]
    InvalidBaseUrl(String),
    #[error("invalid client configuration: {0}")]
    InvalidConfiguration(String),
    #[error("invalid run id: {0}")]
    InvalidRunId(String),
    #[error("response run id did not match the requested run at {path}")]
    RunIdMismatch { path: String },
    #[error("unsafe artifact basename: {0}")]
    UnsafeArtifactName(String),
    #[error("request timed out: {method} {path}")]
    Timeout { method: String, path: String },
    #[error("transport error during {method} {path}: {message}")]
    Transport {
        kind: TransportKind,
        method: String,
        path: String,
        message: String,
    },
    #[error("resource not found at {path}: {envelope:?}")]
    NotFound {
        path: String,
        envelope: ApiErrorEnvelope,
    },
    #[error("request conflicts with server state at {path}: {envelope:?}")]
    Conflict {
        path: String,
        envelope: ApiErrorEnvelope,
    },
    #[error("server rejected request with HTTP {status} at {path}: {envelope:?}")]
    Rejected {
        status: u16,
        path: String,
        envelope: ApiErrorEnvelope,
    },
    #[error("Lattice server failed with HTTP {status} at {path}: {envelope:?}")]
    Server {
        status: u16,
        path: String,
        envelope: ApiErrorEnvelope,
    },
    #[error("response from {path} exceeded the {limit_bytes}-byte limit")]
    ResponseTooLarge { path: String, limit_bytes: usize },
    #[error("could not decode response from {path}: {message}")]
    Decode { path: String, message: String },
}

impl ClientError {
    pub fn is_transient_get(&self) -> bool {
        matches!(
            self,
            Self::Timeout { .. } | Self::Transport { .. } | Self::Server { .. }
        )
    }

    pub fn is_connect_failure(&self) -> bool {
        matches!(
            self,
            Self::Transport {
                kind: TransportKind::Connect,
                ..
            }
        )
    }
}

/// Async client for the real Lattice HTTP API.
#[derive(Clone, Debug)]
pub struct LatticeClient {
    base_url: Url,
    pub(crate) http: reqwest::Client,
    pub(crate) streaming_http: reqwest::Client,
    config: ClientConfig,
}

impl LatticeClient {
    pub fn new(base_url: impl AsRef<str>) -> Result<Self, ClientError> {
        Self::with_config(base_url, ClientConfig::default())
    }

    pub fn with_config(
        base_url: impl AsRef<str>,
        config: ClientConfig,
    ) -> Result<Self, ClientError> {
        validate_config(&config)?;
        let base_url = normalize_base_url(base_url.as_ref())?;
        let http = build_http_client(&config, Some(config.request_timeout))?;
        // SSE responses are intentionally long-lived. Build their client from
        // the same centralized TLS/proxy/header/connect policy while omitting
        // only the total request timeout; assistant.rs separately bounds the
        // response-header open and every parsed byte/frame/count.
        let streaming_http = build_http_client(&config, None)?;
        Ok(Self {
            base_url,
            http,
            streaming_http,
            config,
        })
    }

    pub fn base_url(&self) -> &Url {
        &self.base_url
    }

    pub async fn health(&self) -> Result<HealthResponse, ClientError> {
        self.get_json(&["health"]).await
    }

    pub async fn list_runs(&self) -> Result<ListRunsResponse, ClientError> {
        self.get_json(&["runs"]).await
    }

    pub async fn create_general_run(
        &self,
        text: impl Into<String>,
        params: Map<String, Value>,
        input_artifacts: Vec<InputArtifact>,
    ) -> Result<RunSubmission, ClientError> {
        self.create_run(None, text.into(), params, input_artifacts)
            .await
    }

    pub async fn create_template_run(
        &self,
        family: TemplateFamily,
        text: impl Into<String>,
        params: Map<String, Value>,
        input_artifacts: Vec<InputArtifact>,
    ) -> Result<RunSubmission, ClientError> {
        self.create_run(
            Some(family.as_str().to_owned()),
            text.into(),
            params,
            input_artifacts,
        )
        .await
    }

    pub async fn status(&self, run_id: &str) -> Result<RunStatusResponse, ClientError> {
        validate_run_id(run_id)?;
        let segments = ["runs", run_id, "status"];
        let status: RunStatusResponse = self.get_json(&segments).await?;
        self.validate_response_run_id(&segments, run_id, &status.id)?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_projection(
            &path,
            status.history_status.as_deref(),
            status.history_branch.as_deref(),
            status.history_commit.as_deref(),
            status.history_object_format.as_deref(),
            status.history_authored_state_sha256.as_deref(),
            status.history_requires_regeneration,
        )?;
        Ok(status)
    }

    pub async fn run(&self, run_id: &str) -> Result<RunRecord, ClientError> {
        validate_run_id(run_id)?;
        let segments = ["runs", run_id];
        let run: RunRecord = self.get_json(&segments).await?;
        self.validate_response_run_id(&segments, run_id, &run.id)?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_projection(
            &path,
            run.history_status.as_deref(),
            run.history_branch.as_deref(),
            run.history_commit.as_deref(),
            run.history_object_format.as_deref(),
            run.history_authored_state_sha256.as_deref(),
            run.history_requires_regeneration,
        )?;
        Ok(run)
    }

    pub async fn parts(&self, run_id: &str) -> Result<PartsResponse, ClientError> {
        validate_run_id(run_id)?;
        self.get_json(&["runs", run_id, "parts"]).await
    }

    pub async fn artifacts(&self, run_id: &str) -> Result<ArtifactList, ClientError> {
        validate_run_id(run_id)?;
        let segments = ["runs", run_id, "artifacts"];
        let artifacts: ArtifactList = self.get_json(&segments).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_artifact_list(run_id, &path, &artifacts)?;
        Ok(artifacts)
    }

    pub async fn universal_project(
        &self,
        run_id: &str,
    ) -> Result<UniversalProjectDocument, ClientError> {
        validate_run_id(run_id)?;
        self.get_json(&["runs", run_id, "universal"]).await
    }

    /// Load the server-verified, immutable release authority for this run.
    pub async fn verified_release_authority(
        &self,
        run_id: &str,
    ) -> Result<VerifiedReleaseAuthorityProjection, ClientError> {
        validate_run_id(run_id)?;
        self.get_json(&["runs", run_id, "universal", "release", "status"])
            .await
    }

    /// Fetch the server projection and bind it to universal identity pins on
    /// the already-fetched durable run record before it reaches the UI.
    pub async fn verified_release_authority_for_run(
        &self,
        run: &RunRecord,
    ) -> Result<VerifiedReleaseAuthorityProjection, ClientError> {
        let authority = self.verified_release_authority(&run.id).await?;
        authority
            .validate_run_baseline(run)
            .map_err(|message| ClientError::Decode {
                path: format!("/runs/{}/universal/release/status", run.id),
                message,
            })?;
        Ok(authority)
    }

    pub async fn verified_competency_authority_for_run(
        &self,
        run: &RunRecord,
    ) -> Result<VerifiedCompetencyAuthorityProjection, ClientError> {
        let authority = self.verified_competency_authority(&run.id).await?;
        authority
            .validate_run_baseline(run)
            .map_err(|message| ClientError::Decode {
                path: format!("/runs/{}/universal/competency/status", run.id),
                message,
            })?;
        Ok(authority)
    }

    pub async fn verified_competency_authority(
        &self,
        run_id: &str,
    ) -> Result<VerifiedCompetencyAuthorityProjection, ClientError> {
        validate_run_id(run_id)?;
        self.get_json(&["runs", run_id, "universal", "competency", "status"])
            .await
    }

    pub async fn checks(&self, run_id: &str) -> Result<ChecksResponse, ClientError> {
        validate_run_id(run_id)?;
        self.get_json(&["runs", run_id, "checks"]).await
    }

    pub async fn report(&self, run_id: &str) -> Result<String, ClientError> {
        validate_run_id(run_id)?;
        let endpoint = self.endpoint(&["runs", run_id, "report"])?;
        let path = endpoint.path().to_owned();
        let response = self
            .send(self.http.get(endpoint), Method::GET, &path)
            .await?;
        let bytes = self
            .successful_bytes(
                response,
                &path,
                self.config.report_response_limit,
                Method::GET,
            )
            .await?;
        String::from_utf8(bytes).map_err(|error| ClientError::Decode {
            path,
            message: error.to_string(),
        })
    }

    pub async fn artifact_bytes(&self, run_id: &str, name: &str) -> Result<Vec<u8>, ClientError> {
        validate_run_id(run_id)?;
        validate_artifact_name(name)?;
        let endpoint = self.endpoint(&["runs", run_id, "artifacts", name])?;
        let path = endpoint.path().to_owned();
        let response = self
            .send(self.http.get(endpoint), Method::GET, &path)
            .await?;
        self.successful_bytes(
            response,
            &path,
            self.config.artifact_response_limit,
            Method::GET,
        )
        .await
    }

    /// Download one hash-addressed artifact and verify its bytes locally.
    pub async fn artifact_bytes_by_sha256(
        &self,
        run_id: &str,
        name: &str,
        content_hash: &str,
    ) -> Result<Vec<u8>, ClientError> {
        validate_run_id(run_id)?;
        validate_artifact_name(name)?;
        validate_sha256(content_hash)?;
        let endpoint =
            self.endpoint(&["runs", run_id, "artifacts", name, "sha256", content_hash])?;
        let path = endpoint.path().to_owned();
        let response = self
            .send(self.http.get(endpoint), Method::GET, &path)
            .await?;
        let bytes = self
            .successful_bytes(
                response,
                &path,
                self.config.artifact_response_limit,
                Method::GET,
            )
            .await?;
        if sha256_hex(&bytes) != content_hash {
            return Err(ClientError::Decode {
                path,
                message: "immutable artifact bytes did not match their SHA-256".into(),
            });
        }
        Ok(bytes)
    }

    /// Download a descriptor returned by [`Self::artifacts`].
    pub async fn immutable_artifact_bytes(
        &self,
        run_id: &str,
        asset: &ImmutableAssetDescriptor,
    ) -> Result<Vec<u8>, ClientError> {
        validate_run_id(run_id)?;
        let path = self
            .endpoint(&["runs", run_id, "artifacts"])?
            .path()
            .to_owned();
        validate_immutable_asset(run_id, &path, asset)?;
        self.artifact_bytes_by_sha256(run_id, &asset.name, &asset.sha256)
            .await
    }

    pub async fn package_bytes(&self, run_id: &str) -> Result<Vec<u8>, ClientError> {
        validate_run_id(run_id)?;
        let endpoint = self.endpoint(&["runs", run_id, "package"])?;
        let path = endpoint.path().to_owned();
        let response = self
            .send(self.http.get(endpoint), Method::GET, &path)
            .await?;
        self.successful_bytes(
            response,
            &path,
            self.config.artifact_response_limit,
            Method::GET,
        )
        .await
    }

    pub async fn edit_targets(&self, run_id: &str) -> Result<EditTargetsResponse, ClientError> {
        validate_run_id(run_id)?;
        self.get_json(&["runs", run_id, "edit-targets"]).await
    }

    pub async fn iterate(
        &self,
        run_id: &str,
        parent_generation: Option<String>,
        edits: Vec<Edit>,
    ) -> Result<RunSubmission, ClientError> {
        self.iterate_with_history(run_id, parent_generation, None, edits)
            .await
    }

    /// Iterate from an exact recorded generation on an explicitly selected
    /// design-history branch.
    pub async fn iterate_on_history_branch(
        &self,
        run_id: &str,
        parent_generation: Option<String>,
        history_branch: impl Into<String>,
        edits: Vec<Edit>,
    ) -> Result<RunSubmission, ClientError> {
        self.iterate_with_history(
            run_id,
            parent_generation,
            Some(history_branch.into()),
            edits,
        )
        .await
    }

    pub async fn history_overview(&self, run_id: &str) -> Result<HistoryOverview, ClientError> {
        validate_run_id(run_id)?;
        let segments = ["runs", run_id, "history"];
        let overview: HistoryOverview = self.get_json(&segments).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_overview(run_id, &path, &overview)?;
        Ok(overview)
    }

    pub async fn history_log(
        &self,
        identity: &HistoryRepositoryIdentity,
        branch: &str,
        limit: u16,
    ) -> Result<HistoryLogResponse, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_history_branch(branch)?;
        if !(1..=MAX_HISTORY_LOG as u16).contains(&limit) {
            return Err(ClientError::InvalidConfiguration(format!(
                "invalid design-history log limit {limit}; expected 1 through 200"
            )));
        }
        let max_commits = usize::from(limit);
        let segments = ["runs", run_id, "history", "log"];
        let limit = limit.to_string();
        let query = [("branch", branch), ("limit", limit.as_str())];
        let log: HistoryLogResponse = self.get_json_with_query(&segments, &query).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_log(identity, branch, &path, &log)?;
        if log.commits.len() > max_commits {
            return Err(identity_mismatch(&path, "commits"));
        }
        Ok(log)
    }

    pub async fn create_history_branch(
        &self,
        identity: &HistoryRepositoryIdentity,
        name: &str,
        from_commit: Option<&str>,
    ) -> Result<HistoryBranch, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_history_branch(name)?;
        if let Some(oid) = from_commit {
            validate_history_oid_for(identity.object_format, oid)?;
        }
        let segments = ["runs", run_id, "history", "branches"];
        let body = CreateHistoryBranchRequest { name, from_commit };
        let branch: HistoryBranch = self.post_json(&segments, &body).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        if branch.run_id.as_deref() != Some(run_id)
            || branch.project.as_deref() != Some(identity.project.as_str())
            || branch.object_format != Some(identity.object_format)
        {
            return Err(identity_mismatch(&path, "identity"));
        }
        if branch.name != name {
            return Err(identity_mismatch(&path, "name"));
        }
        validate_history_branch(&branch.name).map_err(|_| identity_mismatch(&path, "name"))?;
        validate_history_oid_for(identity.object_format, &branch.tip)
            .map_err(|_| identity_mismatch(&path, "tip"))?;
        if from_commit.is_some_and(|oid| oid != branch.tip) {
            return Err(identity_mismatch(&path, "tip"));
        }
        Ok(branch)
    }

    pub async fn history_commit(
        &self,
        identity: &HistoryRepositoryIdentity,
        commit_oid: &str,
    ) -> Result<HistoryCommitDetails, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        let oid_length = validate_history_oid_for(identity.object_format, commit_oid)?;
        let segments = ["runs", run_id, "history", "commits", commit_oid];
        let commit: HistoryCommitDetails = self.get_json(&segments).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_commit_details(identity, commit_oid, oid_length, &path, &commit)?;
        Ok(commit)
    }

    pub async fn compare_history(
        &self,
        identity: &HistoryRepositoryIdentity,
        base: &str,
        head: &str,
    ) -> Result<HistoryComparison, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_history_branch(base)?;
        validate_history_branch(head)?;
        let segments = ["runs", run_id, "history", "compare"];
        let query = [("base", base), ("head", head)];
        let comparison: HistoryComparison = self.get_json_with_query(&segments, &query).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        let expected_base = HistorySelector::branch(base);
        let expected_head = HistorySelector::branch(head);
        validate_history_comparison(identity, &path, &comparison)?;
        validate_comparison_selectors(&path, &comparison, &expected_base, &expected_head)?;
        Ok(comparison)
    }

    pub async fn preview_history_merge(
        &self,
        identity: &HistoryRepositoryIdentity,
        ours: &str,
        theirs: &str,
    ) -> Result<HistoryMergePreview, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_history_branch(ours)?;
        validate_history_branch(theirs)?;
        let segments = ["runs", run_id, "history", "merge-preview"];
        let body = MergePreviewRequest { ours, theirs };
        let preview: HistoryMergePreview = self.post_json(&segments, &body).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        let expected_ours = HistorySelector::branch(ours);
        let expected_theirs = HistorySelector::branch(theirs);
        validate_history_merge_preview(identity, &path, &preview)?;
        validate_merge_selectors(&path, &preview, &expected_ours, &expected_theirs)?;
        Ok(preview)
    }

    pub async fn restore_history(
        &self,
        identity: &HistoryRepositoryIdentity,
        commit: &str,
        branch: &str,
    ) -> Result<HistoryRestoreResponse, ClientError> {
        let material = format!("{}\0{commit}\0{branch}", identity.run_id);
        let idempotency_key = format!("restore-{}", sha256_hex(material.as_bytes()));
        self.restore_history_with_idempotency(identity, commit, branch, &idempotency_key)
            .await
    }

    pub async fn restore_history_with_idempotency(
        &self,
        identity: &HistoryRepositoryIdentity,
        commit: &str,
        branch: &str,
        idempotency_key: &str,
    ) -> Result<HistoryRestoreResponse, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_history_oid_for(identity.object_format, commit)?;
        validate_history_branch(branch)?;
        validate_idempotency_key(idempotency_key)?;
        let segments = ["runs", run_id, "history", "restore"];
        let body = RestoreHistoryRequest { commit, branch };
        let (restored, _headers): (HistoryRestoreResponse, _) = self
            .post_json_with_headers(&segments, &body, Some(idempotency_key))
            .await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_run_id(&restored.run_id).map_err(|_| identity_mismatch(&path, "run_id"))?;
        validate_run_id(&restored.context_run)
            .map_err(|_| identity_mismatch(&path, "context_run"))?;
        if restored.context_run != run_id {
            return Err(identity_mismatch(&path, "context_run"));
        }
        validate_run_id(&restored.source_run)
            .map_err(|_| identity_mismatch(&path, "source_run"))?;
        if restored.run_id == restored.context_run || restored.run_id == restored.source_run {
            return Err(identity_mismatch(&path, "run_id"));
        }
        if restored.source_commit != commit {
            return Err(identity_mismatch(&path, "source_commit"));
        }
        if restored.branch != branch {
            return Err(identity_mismatch(&path, "branch"));
        }
        if !restored.requires_regeneration {
            return Err(identity_mismatch(&path, "requires_regeneration"));
        }
        validate_response_identity(
            &path,
            identity,
            &restored.context_run,
            &restored.project,
            restored.object_format,
        )?;
        Ok(restored)
    }

    /// Explicit selector variant for the current closed selector API. The
    /// legacy branch-only wrappers remain available above for source
    /// compatibility, while this method always sends both `*_kind` fields.
    pub async fn compare_history_selectors(
        &self,
        identity: &HistoryRepositoryIdentity,
        base: HistorySelector,
        head: HistorySelector,
    ) -> Result<HistoryComparison, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_history_selector_for(identity.object_format, &base)?;
        validate_history_selector_for(identity.object_format, &head)?;
        let segments = ["runs", run_id, "history", "compare"];
        let query = [
            ("base", base.value.as_str()),
            ("head", head.value.as_str()),
            ("base_kind", base.kind.as_str()),
            ("head_kind", head.kind.as_str()),
        ];
        let comparison: HistoryComparison = self.get_json_with_query(&segments, &query).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_comparison(identity, &path, &comparison)?;
        validate_comparison_selectors(&path, &comparison, &base, &head)?;
        Ok(comparison)
    }

    /// Explicit selector variant for merge preview; request bodies include
    /// the selector kind required by the live API.
    pub async fn preview_history_merge_selectors(
        &self,
        identity: &HistoryRepositoryIdentity,
        ours: HistorySelector,
        theirs: HistorySelector,
    ) -> Result<HistoryMergePreview, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_history_selector_for(identity.object_format, &ours)?;
        validate_history_selector_for(identity.object_format, &theirs)?;
        let segments = ["runs", run_id, "history", "merge-preview"];
        let body = MergePreviewSelectorRequest {
            ours: ours.value.clone(),
            theirs: theirs.value.clone(),
            ours_kind: ours.kind.as_str(),
            theirs_kind: theirs.kind.as_str(),
        };
        let preview: HistoryMergePreview = self.post_json(&segments, &body).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_merge_preview(identity, &path, &preview)?;
        validate_merge_selectors(&path, &preview, &ours, &theirs)?;
        Ok(preview)
    }

    pub async fn list_history_remotes(
        &self,
        identity: &HistoryRepositoryIdentity,
    ) -> Result<Vec<RemoteConfiguration>, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        let segments = ["runs", run_id, "history", "remotes"];
        let response: RemoteListResponse = self.get_json(&segments).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_identity(
            &path,
            identity,
            &response.run_id,
            &response.project,
            response.object_format,
        )?;
        if response.remotes.len() > MAX_HISTORY_REMOTES {
            return Err(identity_mismatch(&path, "remotes"));
        }
        let mut previous_name = None;
        for remote in &response.remotes {
            validate_remote_configuration(
                &path,
                identity,
                &response.run_id,
                &response.project,
                response.object_format,
                remote,
            )?;
            if previous_name.is_some_and(|previous| previous >= remote.name.as_str()) {
                return Err(identity_mismatch(&path, "remotes.name"));
            }
            previous_name = Some(remote.name.as_str());
        }
        Ok(response.remotes)
    }

    pub async fn configure_history_remote(
        &self,
        identity: &HistoryRepositoryIdentity,
        name: &str,
        url: &str,
        expected_revision: Option<u64>,
    ) -> Result<RemoteConfiguration, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(name)?;
        validate_remote_url(url)?;
        if expected_revision.is_some_and(|revision| !remote_revision_is_valid(revision)) {
            return Err(ClientError::InvalidConfiguration(
                "invalid remote revision".into(),
            ));
        }
        let segments = ["runs", run_id, "history", "remotes", "configure"];
        let response: RemoteConfigurationResponse = self
            .post_json(
                &segments,
                &ConfigureRemoteRequest {
                    name,
                    url,
                    expected_revision,
                },
            )
            .await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_configuration(
            &path,
            identity,
            &response.run_id,
            &response.project,
            response.object_format,
            &response.remote,
        )?;
        let requested_transport =
            url.split_once(':')
                .map(|(scheme, _)| scheme)
                .ok_or_else(|| {
                    ClientError::InvalidConfiguration("invalid history remote URL".into())
                })?;
        if response.remote.name != name || response.remote.transport.as_str() != requested_transport
        {
            return Err(identity_mismatch(&path, "remote"));
        }
        Ok(response.remote)
    }

    pub async fn remove_history_remote(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        expected_revision: u64,
    ) -> Result<(), ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(remote)?;
        if !remote_revision_is_valid(expected_revision) {
            return Err(ClientError::InvalidConfiguration(
                "invalid remote revision".into(),
            ));
        }
        let segments = ["runs", run_id, "history", "remotes", remote, "remove"];
        let response: RemoteRemoveResponse = self
            .post_json(&segments, &RemoveRemoteRequest { expected_revision })
            .await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_identity(
            &path,
            identity,
            &response.run_id,
            &response.project,
            response.object_format,
        )?;
        if !response.removed || response.remote != remote {
            return Err(identity_mismatch(&path, "remote"));
        }
        Ok(())
    }

    pub async fn history_remote_status(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        branch: &str,
    ) -> Result<RemoteBranchStatus, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(remote)?;
        validate_history_branch(branch)?;
        let segments = ["runs", run_id, "history", "remotes", remote, "status"];
        let query = [("branch", branch)];
        let response: RemoteStatusResponse = self.get_json_with_query(&segments, &query).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_branch_status(
            &path,
            identity,
            remote,
            &response.run_id,
            &response.project,
            response.object_format,
            &response.status,
        )?;
        if response.status.branch != branch {
            return Err(identity_mismatch(&path, "branch"));
        }
        Ok(response.status)
    }

    pub async fn list_history_remote_branches(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
    ) -> Result<Vec<RemoteBranchStatus>, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(remote)?;
        let segments = ["runs", run_id, "history", "remotes", remote, "branches"];
        let response: RemoteBranchesResponse = self.get_json(&segments).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_identity(
            &path,
            identity,
            &response.run_id,
            &response.project,
            response.object_format,
        )?;
        if response.remote != remote {
            return Err(identity_mismatch(&path, "remote"));
        }
        if response.branches.len() > MAX_REMOTE_STATUSES {
            return Err(identity_mismatch(&path, "branches"));
        }
        let mut previous_branch = None;
        for status in &response.branches {
            validate_remote_branch_status_fields(
                &path,
                remote,
                status,
                Some(identity.object_format),
            )?;
            if previous_branch.is_some_and(|previous| previous >= status.branch.as_str()) {
                return Err(identity_mismatch(&path, "branches"));
            }
            previous_branch = Some(status.branch.as_str());
        }
        Ok(response.branches)
    }

    pub async fn start_history_remote_fetch(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        request: RemoteFetchRequest,
    ) -> Result<RemoteOperationAcceptance, ClientError> {
        self.start_remote_operation(identity, remote, "fetch", &request)
            .await
    }

    pub async fn start_history_remote_publish(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        request: RemotePublishRequest,
    ) -> Result<RemoteOperationAcceptance, ClientError> {
        self.start_remote_operation(identity, remote, "publish", &request)
            .await
    }

    pub async fn start_history_remote_push(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        request: RemotePushRequest,
    ) -> Result<RemoteOperationAcceptance, ClientError> {
        self.start_remote_operation(identity, remote, "push", &request)
            .await
    }

    pub async fn start_history_remote_pull(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        request: RemotePullRequest,
    ) -> Result<RemoteOperationAcceptance, ClientError> {
        self.start_remote_operation(identity, remote, "pull", &request)
            .await
    }

    pub async fn create_local_history_branch_from_remote(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        request: CreateLocalRemoteRequest,
    ) -> Result<HistoryBranch, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(remote)?;
        validate_remote_request_branch(&request.remote_branch)?;
        validate_remote_request_branch(&request.local_branch)?;
        validate_history_oid_for(identity.object_format, &request.expected_remote_tip)?;
        let segments = ["runs", run_id, "history", "remotes", remote, "create-local"];
        let response: RemoteCreateLocalResponse = self.post_json(&segments, &request).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_identity(
            &path,
            identity,
            &response.run_id,
            &response.project,
            response.object_format,
        )?;
        if response.remote != remote || response.remote_branch != request.remote_branch {
            return Err(identity_mismatch(&path, "remote_branch"));
        }
        validate_history_branch(&response.branch.name)
            .map_err(|_| identity_mismatch(&path, "branch"))?;
        validate_history_oid_for(identity.object_format, &response.branch.tip)
            .map_err(|_| identity_mismatch(&path, "tip"))?;
        if response.branch.name != request.local_branch
            || response.branch.tip != request.expected_remote_tip
        {
            return Err(identity_mismatch(&path, "branch"));
        }
        Ok(response.branch)
    }

    pub async fn compare_history_remote(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        local_branch: &str,
        remote_branch: &str,
    ) -> Result<HistoryComparison, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(remote)?;
        validate_history_branch(local_branch)?;
        validate_history_branch(remote_branch)?;
        let segments = ["runs", run_id, "history", "remotes", remote, "compare"];
        let query = [
            ("local_branch", local_branch),
            ("remote_branch", remote_branch),
        ];
        let response: HistoryComparison = self.get_json_with_query(&segments, &query).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_comparison(identity, &path, &response)?;
        validate_remote_compare_echoes(
            &path,
            remote,
            local_branch,
            remote_branch,
            &response.extra,
        )?;
        Ok(response)
    }

    pub async fn preview_history_remote_merge(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        request: RemoteMergePreviewRequest,
    ) -> Result<HistoryMergePreview, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(remote)?;
        validate_history_branch(&request.local_branch)?;
        validate_history_branch(&request.remote_branch)?;
        let segments = [
            "runs",
            run_id,
            "history",
            "remotes",
            remote,
            "merge-preview",
        ];
        let response: HistoryMergePreview = self.post_json(&segments, &request).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_history_merge_preview(identity, &path, &response)?;
        validate_remote_compare_echoes(
            &path,
            remote,
            &request.local_branch,
            &request.remote_branch,
            &response.extra,
        )?;
        Ok(response)
    }

    pub async fn list_history_remote_operations(
        &self,
        identity: &HistoryRepositoryIdentity,
        limit: u16,
    ) -> Result<Vec<RemoteOperation>, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        if !(1..=MAX_REMOTE_OPERATION_PAGE as u16).contains(&limit) {
            return Err(ClientError::InvalidConfiguration(
                "remote operation limit must be 1 through 200".into(),
            ));
        }
        let segments = ["runs", run_id, "history", "remote-operations"];
        let limit_text = limit.to_string();
        let response: RemoteOperationsResponse = self
            .get_json_with_query(&segments, &[("limit", limit_text.as_str())])
            .await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_identity(
            &path,
            identity,
            &response.run_id,
            &response.project,
            response.object_format,
        )?;
        if response.operations.len() > MAX_REMOTE_OPERATIONS {
            return Err(identity_mismatch(&path, "operations"));
        }
        for operation in &response.operations {
            validate_remote_operation(&path, identity, None, None, None, operation)?;
        }
        Ok(response.operations)
    }

    pub async fn get_history_remote_operation(
        &self,
        identity: &HistoryRepositoryIdentity,
        operation_id: &str,
    ) -> Result<RemoteOperation, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_uuid(operation_id)?;
        let segments = ["runs", run_id, "history", "remote-operations", operation_id];
        let operation: RemoteOperation = self.get_json(&segments).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_operation(&path, identity, Some(operation_id), None, None, &operation)?;
        Ok(operation)
    }

    pub async fn cancel_history_remote_operation(
        &self,
        identity: &HistoryRepositoryIdentity,
        operation_id: &str,
    ) -> Result<RemoteOperation, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_uuid(operation_id)?;
        let segments = [
            "runs",
            run_id,
            "history",
            "remote-operations",
            operation_id,
            "cancel",
        ];
        let operation: RemoteOperation = self.post_json(&segments, &EmptyRequest {}).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_operation(&path, identity, Some(operation_id), None, None, &operation)?;
        Ok(operation)
    }

    async fn start_remote_operation<B: Serialize + ?Sized>(
        &self,
        identity: &HistoryRepositoryIdentity,
        remote: &str,
        action: &str,
        body: &B,
    ) -> Result<RemoteOperationAcceptance, ClientError> {
        validate_history_repository_identity(identity)?;
        let run_id = identity.run_id.as_str();
        validate_remote_name(remote)?;
        let request_value = serde_json::to_value(body).map_err(|error| {
            ClientError::InvalidConfiguration(format!("invalid remote operation request: {error}"))
        })?;
        normalize_remote_operation_request(action, &request_value, true, identity.object_format)?;
        let segments = ["runs", run_id, "history", "remotes", remote, action];
        let (operation, headers): (RemoteOperation, _) =
            self.post_json_with_headers(&segments, body, None).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_remote_operation(
            &path,
            identity,
            None,
            Some((action, remote)),
            Some(&request_value),
            &operation,
        )?;
        let replay = match headers
            .get("idempotent-replay")
            .and_then(|v| v.to_str().ok())
        {
            Some("true") => true,
            Some("false") => false,
            _ => return Err(identity_mismatch(&path, "idempotent-replay")),
        };
        let location = headers
            .get("location")
            .and_then(|v| v.to_str().ok())
            .ok_or_else(|| identity_mismatch(&path, "location"))?;
        let expected_location =
            format!("/runs/{run_id}/history/remote-operations/{}", operation.id);
        if location != expected_location {
            return Err(identity_mismatch(&path, "location"));
        }
        Ok(RemoteOperationAcceptance {
            operation,
            idempotent_replay: replay,
            location: Some(location.to_owned()),
        })
    }

    pub(crate) fn validate_run_id(run_id: &str) -> Result<(), ClientError> {
        validate_run_id(run_id)
    }

    async fn iterate_with_history(
        &self,
        run_id: &str,
        parent_generation: Option<String>,
        history_branch: Option<String>,
        edits: Vec<Edit>,
    ) -> Result<RunSubmission, ClientError> {
        validate_run_id(run_id)?;
        if let Some(branch) = history_branch.as_deref() {
            validate_history_branch(branch)?;
        }
        let segments = ["runs", run_id, "iterate"];
        let body = IterateRequest {
            edits,
            parent_generation: parent_generation.clone(),
            history_branch: history_branch.clone(),
        };
        let submission: RunSubmission = self.post_json(&segments, &body).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_run_id(&submission.run_id).map_err(|_| identity_mismatch(&path, "run_id"))?;
        if submission.parent.as_deref() != Some(run_id) {
            return Err(identity_mismatch(&path, "parent"));
        }
        if parent_generation
            .as_deref()
            .is_some_and(|generation| submission.parent_generation.as_deref() != Some(generation))
        {
            return Err(identity_mismatch(&path, "parent_generation"));
        }
        if let Some(response_branch) = submission.history_branch.as_deref() {
            validate_history_branch(response_branch)
                .map_err(|_| identity_mismatch(&path, "history_branch"))?;
        }
        if history_branch
            .as_deref()
            .is_some_and(|branch| submission.history_branch.as_deref() != Some(branch))
        {
            return Err(identity_mismatch(&path, "history_branch"));
        }
        Ok(submission)
    }

    fn validate_response_run_id(
        &self,
        segments: &[&str],
        requested_run_id: &str,
        response_run_id: &str,
    ) -> Result<(), ClientError> {
        if response_run_id == requested_run_id {
            return Ok(());
        }
        Err(ClientError::RunIdMismatch {
            path: self.endpoint(segments)?.path().to_owned(),
        })
    }

    async fn create_run(
        &self,
        product_family: Option<String>,
        text: String,
        params: Map<String, Value>,
        input_artifacts: Vec<InputArtifact>,
    ) -> Result<RunSubmission, ClientError> {
        let input_artifacts = input_artifacts
            .into_iter()
            .map(InputArtifactRequest::from)
            .collect();
        let body = CreateRunRequest {
            brief: BriefRequest {
                product_family,
                text,
                params,
                input_artifacts,
            },
        };
        let segments = ["runs"];
        let submission: RunSubmission = self.post_json(&segments, &body).await?;
        let path = self.endpoint(&segments)?.path().to_owned();
        validate_run_id(&submission.run_id).map_err(|_| identity_mismatch(&path, "run_id"))?;
        Ok(submission)
    }

    pub(crate) async fn get_json<T: DeserializeOwned>(
        &self,
        segments: &[&str],
    ) -> Result<T, ClientError> {
        self.get_json_with_query(segments, &[]).await
    }

    async fn get_json_with_query<T: DeserializeOwned>(
        &self,
        segments: &[&str],
        query: &[(&str, &str)],
    ) -> Result<T, ClientError> {
        let mut endpoint = self.endpoint(segments)?;
        if !query.is_empty() {
            let mut pairs = endpoint.query_pairs_mut();
            for (name, value) in query {
                pairs.append_pair(name, value);
            }
        }
        let path = endpoint.path().to_owned();
        let response = self
            .send(self.http.get(endpoint), Method::GET, &path)
            .await?;
        self.decode_json(response, &path, Method::GET).await
    }

    pub(crate) async fn post_json<B: Serialize + ?Sized, T: DeserializeOwned>(
        &self,
        segments: &[&str],
        body: &B,
    ) -> Result<T, ClientError> {
        let endpoint = self.endpoint(segments)?;
        let path = endpoint.path().to_owned();
        let response = self
            .send(self.http.post(endpoint).json(body), Method::POST, &path)
            .await?;
        self.decode_json(response, &path, Method::POST).await
    }

    async fn post_json_with_headers<B: Serialize + ?Sized, T: DeserializeOwned>(
        &self,
        segments: &[&str],
        body: &B,
        idempotency_key: Option<&str>,
    ) -> Result<(T, reqwest::header::HeaderMap), ClientError> {
        let endpoint = self.endpoint(segments)?;
        let path = endpoint.path().to_owned();
        let mut request = self.http.post(endpoint).json(body);
        if let Some(key) = idempotency_key {
            request = request.header("Idempotency-Key", key);
        }
        let response = self.send(request, Method::POST, &path).await?;
        let headers = response.headers().clone();
        let value = self.decode_json(response, &path, Method::POST).await?;
        Ok((value, headers))
    }

    pub(crate) async fn send(
        &self,
        request: reqwest::RequestBuilder,
        method: Method,
        path: &str,
    ) -> Result<Response, ClientError> {
        request.send().await.map_err(|error| {
            if error.is_timeout() {
                ClientError::Timeout {
                    method: method.to_string(),
                    path: path.to_owned(),
                }
            } else {
                ClientError::Transport {
                    kind: if error.is_connect() {
                        TransportKind::Connect
                    } else {
                        TransportKind::Request
                    },
                    method: method.to_string(),
                    path: path.to_owned(),
                    message: error.to_string(),
                }
            }
        })
    }

    pub(crate) async fn decode_json<T: DeserializeOwned>(
        &self,
        response: Response,
        path: &str,
        method: Method,
    ) -> Result<T, ClientError> {
        let bytes = self
            .successful_bytes(response, path, self.config.json_response_limit, method)
            .await?;
        serde_json::from_slice(&bytes).map_err(|error| ClientError::Decode {
            path: path.to_owned(),
            message: error.to_string(),
        })
    }

    pub(crate) async fn successful_bytes(
        &self,
        response: Response,
        path: &str,
        success_limit: usize,
        method: Method,
    ) -> Result<Vec<u8>, ClientError> {
        let status = response.status();
        if !status.is_success() {
            let bytes = read_limited_lossy(response, ERROR_RESPONSE_LIMIT).await;
            let envelope = ApiErrorEnvelope::from_body(&bytes);
            return Err(classify_status(status, path, envelope));
        }
        read_limited(response, path, success_limit, method).await
    }

    pub(crate) fn endpoint(&self, segments: &[&str]) -> Result<Url, ClientError> {
        let mut endpoint = self.base_url.clone();
        let mut path = endpoint
            .path_segments_mut()
            .map_err(|_| ClientError::InvalidBaseUrl("URL cannot hold path segments".into()))?;
        path.pop_if_empty();
        for segment in segments {
            path.push(segment);
        }
        drop(path);
        Ok(endpoint)
    }
}

fn build_http_client(
    config: &ClientConfig,
    request_timeout: Option<Duration>,
) -> Result<reqwest::Client, ClientError> {
    let mut builder = reqwest::Client::builder()
        .connect_timeout(config.connect_timeout)
        .user_agent(concat!("lattice-macos-core/", env!("CARGO_PKG_VERSION")));
    if let Some(timeout) = request_timeout {
        builder = builder.timeout(timeout);
    }
    builder
        .build()
        .map_err(|error| ClientError::InvalidConfiguration(error.to_string()))
}

#[derive(Serialize)]
struct CreateRunRequest {
    brief: BriefRequest,
}

#[derive(Serialize)]
struct BriefRequest {
    #[serde(skip_serializing_if = "Option::is_none")]
    product_family: Option<String>,
    text: String,
    params: Map<String, Value>,
    input_artifacts: Vec<InputArtifactRequest>,
}

#[derive(Serialize)]
struct InputArtifactRequest {
    filename: String,
    kind: String,
    content_base64: String,
    provenance: Map<String, Value>,
}

impl From<InputArtifact> for InputArtifactRequest {
    fn from(value: InputArtifact) -> Self {
        Self {
            filename: value.filename,
            kind: value.kind,
            content_base64: BASE64_STANDARD.encode(value.bytes),
            provenance: value.provenance,
        }
    }
}

#[derive(Serialize)]
struct IterateRequest {
    edits: Vec<Edit>,
    #[serde(skip_serializing_if = "Option::is_none")]
    parent_generation: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    history_branch: Option<String>,
}

#[derive(Serialize)]
struct CreateHistoryBranchRequest<'a> {
    name: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    from_commit: Option<&'a str>,
}

#[derive(Serialize)]
struct MergePreviewRequest<'a> {
    ours: &'a str,
    theirs: &'a str,
}

#[derive(Serialize)]
struct RestoreHistoryRequest<'a> {
    commit: &'a str,
    branch: &'a str,
}

#[derive(Deserialize)]
struct RemoteListResponse {
    run_id: String,
    project: String,
    object_format: HistoryObjectFormat,
    #[serde(default)]
    remotes: Vec<RemoteConfiguration>,
}

#[derive(Deserialize)]
struct RemoteConfigurationResponse {
    run_id: String,
    project: String,
    object_format: HistoryObjectFormat,
    #[serde(flatten)]
    remote: RemoteConfiguration,
}

#[derive(Deserialize)]
struct RemoteRemoveResponse {
    run_id: String,
    project: String,
    object_format: HistoryObjectFormat,
    removed: bool,
    remote: String,
}

#[derive(Deserialize)]
struct RemoteStatusResponse {
    run_id: String,
    project: String,
    object_format: HistoryObjectFormat,
    #[serde(flatten)]
    status: RemoteBranchStatus,
}

#[derive(Deserialize)]
struct RemoteBranchesResponse {
    run_id: String,
    project: String,
    object_format: HistoryObjectFormat,
    remote: String,
    #[serde(default)]
    branches: Vec<RemoteBranchStatus>,
}

#[derive(Deserialize)]
struct RemoteCreateLocalResponse {
    run_id: String,
    project: String,
    object_format: HistoryObjectFormat,
    remote: String,
    remote_branch: String,
    #[serde(flatten)]
    branch: HistoryBranch,
}

#[derive(Deserialize)]
struct RemoteOperationsResponse {
    run_id: String,
    project: String,
    object_format: HistoryObjectFormat,
    #[serde(default)]
    operations: Vec<RemoteOperation>,
}

#[derive(Serialize)]
struct MergePreviewSelectorRequest {
    ours: String,
    theirs: String,
    ours_kind: &'static str,
    theirs_kind: &'static str,
}

#[derive(Serialize)]
struct ConfigureRemoteRequest<'a> {
    name: &'a str,
    url: &'a str,
    #[serde(skip_serializing_if = "Option::is_none")]
    expected_revision: Option<u64>,
}

#[derive(Serialize)]
struct RemoveRemoteRequest {
    expected_revision: u64,
}

#[derive(Serialize)]
struct EmptyRequest {}

fn validate_config(config: &ClientConfig) -> Result<(), ClientError> {
    if config.connect_timeout.is_zero() || config.request_timeout.is_zero() {
        return Err(ClientError::InvalidConfiguration(
            "timeouts must be greater than zero".into(),
        ));
    }
    if config.json_response_limit == 0
        || config.report_response_limit == 0
        || config.artifact_response_limit == 0
    {
        return Err(ClientError::InvalidConfiguration(
            "response limits must be greater than zero".into(),
        ));
    }
    Ok(())
}

fn normalize_base_url(raw: &str) -> Result<Url, ClientError> {
    let mut url =
        Url::parse(raw).map_err(|error| ClientError::InvalidBaseUrl(error.to_string()))?;
    if !matches!(url.scheme(), "http" | "https") {
        return Err(ClientError::InvalidBaseUrl(
            "scheme must be http or https".into(),
        ));
    }
    if url.host_str().is_none() {
        return Err(ClientError::InvalidBaseUrl("host is required".into()));
    }
    if !url.username().is_empty() || url.password().is_some() {
        return Err(ClientError::InvalidBaseUrl(
            "embedded credentials are not allowed".into(),
        ));
    }
    if url.query().is_some() || url.fragment().is_some() {
        return Err(ClientError::InvalidBaseUrl(
            "query strings and fragments are not allowed".into(),
        ));
    }
    let normalized_path = if url.path().ends_with('/') {
        url.path().to_owned()
    } else {
        format!("{}/", url.path())
    };
    url.set_path(&normalized_path);
    Ok(url)
}

fn validate_run_id(run_id: &str) -> Result<(), ClientError> {
    let valid = !run_id.is_empty()
        && run_id.len() <= 128
        && run_id != "."
        && run_id != ".."
        && run_id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'));
    if valid {
        Ok(())
    } else {
        Err(ClientError::InvalidRunId(run_id.to_owned()))
    }
}

fn validate_artifact_name(name: &str) -> Result<(), ClientError> {
    let valid = !name.is_empty()
        && name.len() <= 255
        && name != "."
        && name != ".."
        && !name.contains(['/', '\\', '\0']);
    if valid {
        Ok(())
    } else {
        Err(ClientError::UnsafeArtifactName(name.to_owned()))
    }
}

fn validate_history_branch(branch: &str) -> Result<(), ClientError> {
    let segments = branch.split('/').collect::<Vec<_>>();
    let valid = !branch.is_empty()
        && branch.len() <= 255
        && (1..=4).contains(&segments.len())
        && segments.iter().all(|segment| {
            let bytes = segment.as_bytes();
            !bytes.is_empty()
                && bytes.len() <= 63
                && (bytes[0].is_ascii_lowercase() || bytes[0].is_ascii_digit())
                && bytes[1..]
                    .iter()
                    .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || *byte == b'-')
        });
    if valid {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(format!(
            "invalid design-history branch: {branch}"
        )))
    }
}

fn validate_history_selector_for(
    format: HistoryObjectFormat,
    selector: &HistorySelector,
) -> Result<(), ClientError> {
    match selector.kind {
        HistorySelectorKind::Branch => validate_history_branch(&selector.value),
        HistorySelectorKind::Commit => {
            validate_history_oid_for(format, &selector.value).map(|_| ())
        }
    }
}

fn validate_history_repository_identity(
    identity: &HistoryRepositoryIdentity,
) -> Result<(), ClientError> {
    validate_run_id(&identity.run_id)?;
    let project = identity.project.as_bytes();
    let valid_project = identity.project.starts_with("prj-")
        && (5..=132).contains(&project.len())
        && project[4].is_ascii_alphanumeric()
        && project[5..]
            .iter()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-'));
    if valid_project {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(
            "invalid design-history project identity".into(),
        ))
    }
}

fn validate_remote_name(name: &str) -> Result<(), ClientError> {
    let bytes = name.as_bytes();
    let valid = (1..=32).contains(&bytes.len())
        && bytes[0].is_ascii_lowercase()
        && bytes[1..]
            .iter()
            .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || *byte == b'-');
    if valid {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(format!(
            "invalid history remote: {name}"
        )))
    }
}

fn validate_remote_url(url: &str) -> Result<(), ClientError> {
    let invalid = || ClientError::InvalidConfiguration("invalid history remote URL".into());
    if url.is_empty()
        || url.len() > 4096
        || !url.bytes().all(|byte| (b'!'..=b'~').contains(&byte))
        || url.contains(['%', '\\'])
        || url.contains("::")
        || url.contains('@')
    {
        return Err(invalid());
    }

    let (supplied_scheme, remainder) = url.split_once(':').ok_or_else(invalid)?;
    if supplied_scheme.is_empty() || supplied_scheme != supplied_scheme.to_ascii_lowercase() {
        return Err(invalid());
    }
    let parsed = Url::parse(url).map_err(|_| invalid())?;
    if parsed.scheme() != supplied_scheme
        || parsed.query().is_some()
        || parsed.fragment().is_some()
        || !parsed.username().is_empty()
        || parsed.password().is_some()
    {
        return Err(invalid());
    }

    let raw_path = if let Some(authority) = remainder.strip_prefix("//") {
        authority
            .find('/')
            .map_or("", |path_start| &authority[path_start..])
    } else {
        remainder
    };
    if parsed.path() != raw_path || !remote_url_path_is_safe(raw_path) {
        return Err(invalid());
    }

    match supplied_scheme {
        "file" => {
            if parsed.host_str().is_some() || raw_path.rsplit('/').next() != Some("repository.git")
            {
                return Err(invalid());
            }
        }
        "https" | "ssh" => {
            if !remainder.starts_with("//")
                || !parsed.host_str().is_some_and(remote_url_host_is_safe)
            {
                return Err(invalid());
            }
        }
        _ => return Err(invalid()),
    }
    Ok(())
}

fn remote_url_path_is_safe(path: &str) -> bool {
    if !(2..=4081).contains(&path.len()) || !path.starts_with('/') {
        return false;
    }
    if !path.bytes().all(|byte| {
        byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'~' | b'/' | b'-')
    }) {
        return false;
    }
    let leading_slashes = path.bytes().take_while(|byte| *byte == b'/').count();
    if !(1..=2).contains(&leading_slashes) {
        return false;
    }
    let components = &path[leading_slashes..];
    !components.is_empty()
        && components
            .split('/')
            .all(|component| !component.is_empty() && component != "." && component != "..")
}

fn remote_url_host_is_safe(host: &str) -> bool {
    if host.parse::<std::net::IpAddr>().is_ok() {
        return true;
    }
    (1..=253).contains(&host.len())
        && host.split('.').all(|label| {
            let bytes = label.as_bytes();
            (1..=63).contains(&bytes.len())
                && bytes[0].is_ascii_alphanumeric()
                && bytes[bytes.len() - 1].is_ascii_alphanumeric()
                && bytes
                    .iter()
                    .all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit() || *byte == b'-')
        })
}

fn validate_idempotency_key(value: &str) -> Result<(), ClientError> {
    if (8..=128).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b':'))
    {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(
            "invalid Idempotency-Key".into(),
        ))
    }
}

fn validate_remote_idempotency_key(value: &str) -> Result<(), ClientError> {
    let bytes = value.as_bytes();
    if (1..=128).contains(&bytes.len())
        && bytes[0].is_ascii_alphanumeric()
        && bytes
            .iter()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.'))
    {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(
            "invalid remote operation idempotency key".into(),
        ))
    }
}

fn remote_revision_is_valid(revision: u64) -> bool {
    (1..=i64::MAX as u64).contains(&revision)
}

fn validate_uuid(value: &str) -> Result<(), ClientError> {
    let bytes = value.as_bytes();
    let valid = bytes.len() == 36
        && [8, 13, 18, 23].iter().all(|&i| bytes[i] == b'-')
        && bytes.iter().enumerate().all(|(i, byte)| {
            [8, 13, 18, 23].contains(&i) || byte.is_ascii_digit() || (b'a'..=b'f').contains(byte)
        });
    if valid {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(
            "invalid remote operation UUID".into(),
        ))
    }
}

fn validate_remote_request_branch(branch: &str) -> Result<(), ClientError> {
    validate_history_branch(branch)
}

fn validate_response_identity(
    path: &str,
    expected: &HistoryRepositoryIdentity,
    run: &str,
    project: &str,
    format: HistoryObjectFormat,
) -> Result<(), ClientError> {
    if run != expected.run_id || project != expected.project || format != expected.object_format {
        return Err(identity_mismatch(path, "identity"));
    }
    Ok(())
}

fn validate_remote_identity(
    path: &str,
    expected: &HistoryRepositoryIdentity,
    run: &str,
    project: &str,
    format: HistoryObjectFormat,
) -> Result<(), ClientError> {
    validate_response_identity(path, expected, run, project, format)
}

fn validate_remote_configuration(
    path: &str,
    identity: &HistoryRepositoryIdentity,
    response_run: &str,
    project: &str,
    format: HistoryObjectFormat,
    remote: &RemoteConfiguration,
) -> Result<(), ClientError> {
    validate_remote_identity(path, identity, response_run, project, format)?;
    validate_remote_name(&remote.name).map_err(|_| identity_mismatch(path, "name"))?;
    let closed_capability = matches!(
        (remote.transport, remote.authentication, remote.capability,),
        (
            RemoteTransport::File,
            RemoteAuthentication::None,
            RemoteCapability::Available,
        ) | (
            RemoteTransport::Https,
            RemoteAuthentication::ExternalNoninteractiveRequired,
            RemoteCapability::AuthenticationRequired,
        ) | (
            RemoteTransport::Ssh,
            RemoteAuthentication::TrustedHostAndAgentRequired,
            RemoteCapability::CapabilityUnavailable,
        )
    );
    if !remote_revision_is_valid(remote.revision)
        || !remote.extra.is_empty()
        || !closed_capability
        || !remote_display_is_safe(remote.transport.as_str(), &remote.display_url)
        || !remote
            .last_attempt
            .as_ref()
            .map(validate_remote_sync_stamp)
            .unwrap_or(true)
        || !remote
            .last_success
            .as_ref()
            .map(|stamp| {
                validate_remote_sync_stamp(stamp)
                    && stamp.result == crate::models::RemoteSyncOutcome::Succeeded
            })
            .unwrap_or(true)
    {
        return Err(identity_mismatch(path, "revision"));
    }
    Ok(())
}

fn remote_display_is_safe(transport: &str, display: &str) -> bool {
    if display.is_empty()
        || display.len() > 512
        || display.chars().any(char::is_control)
        || display.contains(['@', '?', '#'])
        || display.contains("/Users/")
        || display.contains("/private/")
        || display.to_ascii_lowercase().contains("token=")
    {
        return false;
    }
    match transport {
        "file" => display == "local Lattice history · repository.git",
        "https" | "ssh" => {
            let prefix = format!("{transport}://");
            let Some(rest) = display.strip_prefix(&prefix) else {
                return false;
            };
            let Some((authority, last)) = rest.split_once("/…/") else {
                return false;
            };
            if authority.is_empty()
                || authority != authority.to_ascii_lowercase()
                || last.is_empty()
                || matches!(last, "." | "..")
                || !last.bytes().all(|byte| {
                    byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'~' | b'-')
                })
            {
                return false;
            }
            let Ok(url) = Url::parse(&format!("{prefix}{authority}/repository")) else {
                return false;
            };
            url.scheme() == transport
                && url.username().is_empty()
                && url.password().is_none()
                && url.query().is_none()
                && url.fragment().is_none()
                && url.host_str().is_some_and(remote_url_host_is_safe)
        }
        _ => false,
    }
}

fn validate_remote_sync_stamp(value: &crate::models::RemoteSyncStamp) -> bool {
    validate_uuid(&value.operation_id).is_ok()
        && (20..=40).contains(&value.at.len())
        && value.at.is_ascii()
        && value.at.contains('T')
        && value.at.ends_with('Z')
        && value.branch_count <= MAX_REMOTE_REF_CHANGES as u64
}

fn validate_remote_branch_status(
    path: &str,
    identity: &HistoryRepositoryIdentity,
    remote_name: &str,
    response_run: &str,
    project: &str,
    format: HistoryObjectFormat,
    status: &RemoteBranchStatus,
) -> Result<(), ClientError> {
    validate_remote_identity(path, identity, response_run, project, format)?;
    validate_remote_branch_status_fields(path, remote_name, status, Some(format))
}

fn validate_remote_branch_status_fields(
    path: &str,
    remote_name: &str,
    status: &RemoteBranchStatus,
    object_format: Option<HistoryObjectFormat>,
) -> Result<(), ClientError> {
    validate_remote_name(&status.remote).map_err(|_| identity_mismatch(path, "remote"))?;
    validate_history_branch(&status.branch).map_err(|_| identity_mismatch(path, "branch"))?;
    if status.remote != remote_name
        || !status.extra.is_empty()
        || !matches!(
            status.state.as_str(),
            "absent"
                | "remote_only"
                | "unpublished"
                | "up_to_date"
                | "ahead"
                | "behind"
                | "diverged"
        )
        || status.ahead > MAX_HISTORY_LOG as u64
        || status.behind > MAX_HISTORY_LOG as u64
    {
        return Err(identity_mismatch(path, "branch_status"));
    }
    for oid in [&status.local_tip, &status.remote_tip]
        .into_iter()
        .flatten()
    {
        match object_format {
            Some(format) => validate_history_oid_for(format, oid),
            None => validate_history_oid(oid),
        }
        .map_err(|_| identity_mismatch(path, "tip"))?;
    }
    Ok(())
}

fn validate_remote_operation(
    path: &str,
    identity: &HistoryRepositoryIdentity,
    expected_operation_id: Option<&str>,
    expected_action_remote: Option<(&str, &str)>,
    expected_request: Option<&Value>,
    operation: &RemoteOperation,
) -> Result<(), ClientError> {
    validate_uuid(&operation.id).map_err(|_| identity_mismatch(path, "id"))?;
    if expected_operation_id.is_some_and(|value| value != operation.id)
        || operation.run_id != identity.run_id
        || operation.project != identity.project
        || operation.project_id != identity.project
        || operation.object_format != identity.object_format
        || !operation.extra.is_empty()
    {
        return Err(identity_mismatch(path, "identity"));
    }
    validate_remote_name(&operation.remote).map_err(|_| identity_mismatch(path, "remote"))?;
    if expected_action_remote.is_some_and(|(action, remote)| {
        action != operation.action.as_str() || remote != operation.remote
    }) {
        return Err(identity_mismatch(path, "operation"));
    }
    let request_value =
        serde_json::to_value(&operation.request).map_err(|_| identity_mismatch(path, "request"))?;
    let normalized_request = normalize_remote_operation_request(
        operation.action.as_str(),
        &request_value,
        false,
        identity.object_format,
    )
    .map_err(|_| identity_mismatch(path, "request"))?;
    if let Some(expected) = expected_request {
        let expected = normalize_remote_operation_request(
            operation.action.as_str(),
            expected,
            true,
            identity.object_format,
        )
        .map_err(|_| identity_mismatch(path, "request"))?;
        if normalized_request != expected {
            return Err(identity_mismatch(path, "request"));
        }
    }
    for timestamp in [&operation.created_at, &operation.updated_at] {
        if timestamp.len() < 20
            || timestamp.len() > 40
            || !timestamp.is_ascii()
            || !timestamp.contains('T')
            || !timestamp.ends_with('Z')
        {
            return Err(identity_mismatch(path, "timestamp"));
        }
    }
    if let Some(result) = &operation.result {
        if result.operation_id != operation.id
            || result.action != operation.action
            || result.remote != operation.remote
        {
            return Err(identity_mismatch(path, "result"));
        }
        if !result.extra.is_empty()
            || result.branches.len() > MAX_REMOTE_REF_CHANGES
            || result.updated_tracking_refs.len() > MAX_REMOTE_TRACKING_REFS
            || result.pruned_tracking_refs.len() > MAX_REMOTE_TRACKING_REFS
        {
            return Err(identity_mismatch(path, "result"));
        }
        for branch in &result.branches {
            validate_remote_branch_status_fields(
                path,
                &operation.remote,
                branch,
                Some(identity.object_format),
            )?;
        }
        for branch in result
            .updated_tracking_refs
            .iter()
            .chain(&result.pruned_tracking_refs)
        {
            validate_history_branch(branch)
                .map_err(|_| identity_mismatch(path, "result.branch"))?;
        }
        if !strictly_sorted_unique(&result.updated_tracking_refs)
            || !strictly_sorted_unique(&result.pruned_tracking_refs)
        {
            return Err(identity_mismatch(path, "result.branch"));
        }
    }
    if let Some(error) = &operation.error {
        if error.message.is_empty()
            || error.message.chars().count() > 240
            || error.details.len() > 16
            || !error.details.iter().all(|(key, value)| {
                let bytes = key.as_bytes();
                (1..=64).contains(&bytes.len())
                    && bytes[0].is_ascii_lowercase()
                    && bytes[1..].iter().all(|byte| {
                        byte.is_ascii_lowercase() || byte.is_ascii_digit() || *byte == b'_'
                    })
                    && remote_error_detail_is_safe(value)
            })
        {
            return Err(identity_mismatch(path, "error"));
        }
    }
    let terminal_shape_is_valid = match operation.state.as_str() {
        "queued" | "running" => operation.result.is_none() && operation.error.is_none(),
        "succeeded" => operation.result.is_some() && operation.error.is_none(),
        "failed" | "cancelled" => operation.result.is_none() && operation.error.is_some(),
        _ => false,
    };
    if !terminal_shape_is_valid {
        return Err(identity_mismatch(path, "state"));
    }
    Ok(())
}

fn strictly_sorted_unique(values: &[String]) -> bool {
    values.windows(2).all(|pair| pair[0] < pair[1])
}

fn remote_error_detail_is_safe(value: &Value) -> bool {
    value.is_null()
        || value.is_boolean()
        || value.as_i64().is_some()
        || value.as_u64().is_some()
        || value
            .as_str()
            .is_some_and(|text| text.chars().count() <= 256)
}

fn normalize_remote_operation_request(
    action: &str,
    value: &Value,
    require_idempotency: bool,
    object_format: HistoryObjectFormat,
) -> Result<RemoteOperationRequest, ClientError> {
    let object = value.as_object().ok_or_else(|| {
        ClientError::InvalidConfiguration("invalid remote operation request".into())
    })?;
    if require_idempotency {
        let key = object
            .get("idempotency_key")
            .and_then(Value::as_str)
            .ok_or_else(|| ClientError::InvalidConfiguration("invalid Idempotency-Key".into()))?;
        validate_remote_idempotency_key(key)?;
    } else if object.contains_key("idempotency_key") {
        return Err(ClientError::InvalidConfiguration(
            "remote operation response exposed an Idempotency-Key".into(),
        ));
    }
    let allowed = [
        "branch",
        "prune",
        "expected_remote_revision",
        "expected_remote_tip",
        "expected_local_tip",
        "idempotency_key",
    ];
    if object.keys().any(|key| !allowed.contains(&key.as_str())) {
        return Err(ClientError::InvalidConfiguration(
            "remote operation request contained unknown fields".into(),
        ));
    }
    let public_fields = [
        "branch",
        "prune",
        "expected_remote_revision",
        "expected_remote_tip",
        "expected_local_tip",
    ];
    if !require_idempotency
        && (object.len() != public_fields.len()
            || public_fields
                .iter()
                .any(|field| !object.contains_key(*field)))
    {
        return Err(ClientError::InvalidConfiguration(
            "remote operation response request is incomplete".into(),
        ));
    }
    let revision = object
        .get("expected_remote_revision")
        .and_then(Value::as_u64)
        .filter(|value| remote_revision_is_valid(*value))
        .ok_or_else(|| ClientError::InvalidConfiguration("invalid remote revision".into()))?;
    let _ = revision;
    let branch = match object.get("branch") {
        None => None,
        Some(Value::Null) => None,
        Some(value) => Some(value.as_str().ok_or_else(|| {
            ClientError::InvalidConfiguration("invalid remote operation branch".into())
        })?),
    };
    if let Some(branch) = branch {
        validate_history_branch(branch)?;
    }
    let mut tips = [None, None];
    for (index, field) in ["expected_local_tip", "expected_remote_tip"]
        .into_iter()
        .enumerate()
    {
        if let Some(value) = object.get(field) {
            if value.is_null() {
                continue;
            }
            let oid = value.as_str().ok_or_else(|| {
                ClientError::InvalidConfiguration("invalid remote operation tip".into())
            })?;
            validate_history_oid_for(object_format, oid)?;
            tips[index] = Some(oid);
        }
    }
    let prune = match object.get("prune") {
        None => false,
        Some(value) => value.as_bool().ok_or_else(|| {
            ClientError::InvalidConfiguration("invalid remote operation prune flag".into())
        })?,
    };
    if matches!(action, "publish" | "push" | "pull") && branch.is_none() {
        return Err(ClientError::InvalidConfiguration(
            "remote operation requires a branch".into(),
        ));
    }
    if action == "push" && tips[1].is_none() {
        return Err(ClientError::InvalidConfiguration(
            "push operation requires an expected remote tip".into(),
        ));
    }
    if action != "push" && tips[1].is_some() {
        return Err(ClientError::InvalidConfiguration(
            "remote operation has an unexpected remote tip".into(),
        ));
    }
    if matches!(action, "publish" | "push" | "pull") && (tips[0].is_none() || prune) {
        return Err(ClientError::InvalidConfiguration(
            "remote operation request does not match its action".into(),
        ));
    }
    if action == "fetch" && (tips[0].is_some() || tips[1].is_some()) {
        return Err(ClientError::InvalidConfiguration(
            "remote operation request does not match its action".into(),
        ));
    }
    if !matches!(action, "fetch" | "publish" | "push" | "pull") {
        return Err(ClientError::InvalidConfiguration(
            "remote operation action is invalid".into(),
        ));
    }
    Ok(RemoteOperationRequest {
        branch: branch.map(str::to_owned),
        prune,
        expected_remote_revision: revision,
        expected_remote_tip: tips[1].map(str::to_owned),
        expected_local_tip: tips[0].map(str::to_owned),
    })
}

fn validate_history_oid(oid: &str) -> Result<usize, ClientError> {
    if matches!(oid.len(), 40 | 64) && is_lower_hex(oid) {
        Ok(oid.len())
    } else {
        Err(ClientError::InvalidConfiguration(format!(
            "invalid full design-history object id: {oid}"
        )))
    }
}

fn validate_history_oid_for(format: HistoryObjectFormat, oid: &str) -> Result<usize, ClientError> {
    let expected = format.oid_length();
    if oid.len() == expected && is_lower_hex(oid) {
        Ok(expected)
    } else {
        Err(ClientError::InvalidConfiguration(format!(
            "invalid full {} design-history object id: {oid}",
            format.as_str()
        )))
    }
}

fn validate_sha256(value: &str) -> Result<(), ClientError> {
    if value.len() == 64 && is_lower_hex(value) {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(format!(
            "invalid SHA-256 content hash: {value}"
        )))
    }
}

fn is_lower_hex(value: &str) -> bool {
    value
        .bytes()
        .all(|byte| byte.is_ascii_digit() || matches!(byte, b'a'..=b'f'))
}

fn identity_mismatch(path: &str, field: &str) -> ClientError {
    ClientError::Decode {
        path: path.to_owned(),
        message: format!("response identity field {field} was inconsistent"),
    }
}

fn validate_response_oid(
    path: &str,
    field: &str,
    oid: &str,
    expected_length: usize,
) -> Result<(), ClientError> {
    if oid.len() == expected_length && is_lower_hex(oid) {
        Ok(())
    } else {
        Err(identity_mismatch(path, field))
    }
}

fn validate_response_sha256(path: &str, field: &str, value: &str) -> Result<(), ClientError> {
    if value.len() == 64 && is_lower_hex(value) {
        Ok(())
    } else {
        Err(identity_mismatch(path, field))
    }
}

fn validate_response_state_hash(path: &str, field: &str, value: &str) -> Result<(), ClientError> {
    let digest = value.strip_prefix("sha256:").unwrap_or(value);
    validate_response_sha256(path, field, digest)
}

fn validate_history_projection(
    path: &str,
    status: Option<&str>,
    branch: Option<&str>,
    commit: Option<&str>,
    object_format: Option<&str>,
    authored_state_sha256: Option<&str>,
    requires_regeneration: Option<bool>,
) -> Result<(), ClientError> {
    if let Some(branch) = branch {
        validate_history_branch(branch).map_err(|_| identity_mismatch(path, "history_branch"))?;
    }
    let oid_length = match object_format {
        Some("sha1") => Some(HistoryObjectFormat::Sha1.oid_length()),
        Some("sha256") => Some(HistoryObjectFormat::Sha256.oid_length()),
        Some(_) => return Err(identity_mismatch(path, "history_object_format")),
        None => None,
    };
    if let Some(commit) = commit {
        if let Some(length) = oid_length {
            validate_response_oid(path, "history_commit", commit, length)?;
        } else {
            validate_history_oid(commit).map_err(|_| identity_mismatch(path, "history_commit"))?;
        }
    }
    if let Some(hash) = authored_state_sha256 {
        validate_response_sha256(path, "history_authored_state_sha256", hash)?;
    }
    if status == Some("recorded") {
        if branch.is_none() || commit.is_none() || oid_length.is_none() {
            return Err(identity_mismatch(path, "history_recorded_identity"));
        }
        if requires_regeneration == Some(true) {
            return Err(identity_mismatch(path, "history_requires_regeneration"));
        }
    }
    Ok(())
}

fn validate_history_overview(
    requested_run_id: &str,
    path: &str,
    overview: &HistoryOverview,
) -> Result<(), ClientError> {
    if overview.run_id != requested_run_id {
        return Err(identity_mismatch(path, "run_id"));
    }
    validate_history_repository_identity(&overview.repository_identity())
        .map_err(|_| identity_mismatch(path, "repository_identity"))?;
    if overview.generation.is_empty() {
        return Err(identity_mismatch(path, "project_generation"));
    }
    validate_history_branch(&overview.active_branch)
        .map_err(|_| identity_mismatch(path, "active_branch"))?;
    let oid_length = overview.object_format.oid_length();
    if overview.oid_length != oid_length {
        return Err(identity_mismatch(path, "oid_length"));
    }
    validate_response_oid(path, "active_commit", &overview.active_commit, oid_length)?;
    validate_response_sha256(
        path,
        "authored_state_sha256",
        &overview.authored_state_sha256,
    )?;

    let mut names = BTreeSet::new();
    let mut active_tip = None;
    for branch in &overview.branches {
        validate_history_branch(&branch.name)
            .map_err(|_| identity_mismatch(path, "branches.name"))?;
        validate_response_oid(path, "branches.tip", &branch.tip, oid_length)?;
        if !names.insert(branch.name.as_str()) {
            return Err(identity_mismatch(path, "branches.name"));
        }
        if branch.name == overview.active_branch {
            active_tip = Some(branch.tip.as_str());
        }
    }
    if overview.branches.len() > MAX_HISTORY_BRANCHES {
        return Err(identity_mismatch(path, "branches"));
    }
    if active_tip != Some(overview.active_commit.as_str()) {
        return Err(identity_mismatch(path, "active_branch"));
    }
    Ok(())
}

fn validate_history_log(
    identity: &HistoryRepositoryIdentity,
    requested_branch: &str,
    path: &str,
    log: &HistoryLogResponse,
) -> Result<(), ClientError> {
    validate_response_identity(path, identity, &log.run_id, &log.project, log.object_format)?;
    if log.branch != requested_branch {
        return Err(identity_mismatch(path, "branch"));
    }
    let expected_length = identity.object_format.oid_length();
    for commit in &log.commits {
        let oid_length = validate_history_oid_for(identity.object_format, &commit.oid)
            .map_err(|_| identity_mismatch(path, "commits.oid"))?;
        if expected_length != oid_length {
            return Err(identity_mismatch(path, "commits.oid"));
        }
        validate_history_commit(path, commit, oid_length, requested_branch)?;
    }
    if log.commits.len() > MAX_HISTORY_LOG {
        return Err(identity_mismatch(path, "commits"));
    }
    Ok(())
}

fn validate_history_commit(
    path: &str,
    commit: &HistoryCommit,
    oid_length: usize,
    requested_branch: &str,
) -> Result<(), ClientError> {
    validate_response_oid(path, "commits.oid", &commit.oid, oid_length)?;
    for parent in &commit.parents {
        validate_response_oid(path, "commits.parents", parent, oid_length)?;
    }
    if commit.parents.len() > MAX_HISTORY_PARENTS {
        return Err(identity_mismatch(path, "parents"));
    }
    if let Some(branch) = commit.branch.as_deref() {
        if branch != requested_branch {
            return Err(identity_mismatch(path, "commits.branch"));
        }
        validate_history_branch(branch).map_err(|_| identity_mismatch(path, "commits.branch"))?;
    }
    if let Some(hash) = commit.source_state_hash.as_deref() {
        validate_response_state_hash(path, "commits.source_state_hash", hash)?;
    }
    validate_response_sha256(
        path,
        "commits.authored_state_sha256",
        &commit.authored_state_sha256,
    )
}

fn validate_history_commit_details(
    identity: &HistoryRepositoryIdentity,
    requested_oid: &str,
    oid_length: usize,
    path: &str,
    commit: &HistoryCommitDetails,
) -> Result<(), ClientError> {
    if commit.commit != requested_oid {
        return Err(identity_mismatch(path, "commit"));
    }
    validate_response_identity(
        path,
        identity,
        &commit.run_id,
        &commit.project,
        commit.object_format,
    )?;
    if commit.object_format.oid_length() != oid_length {
        return Err(identity_mismatch(path, "object_format"));
    }
    validate_response_oid(path, "commit", &commit.commit, oid_length)?;
    for parent in &commit.parents {
        validate_response_oid(path, "parents", parent, oid_length)?;
    }
    if commit.parents.len() > MAX_HISTORY_PARENTS
        || commit.authored_entity_ids.len() > MAX_HISTORY_ENTITIES
        || commit.derived_entity_ids.len() > MAX_HISTORY_ENTITIES
        || commit.authored_entities.len() > MAX_HISTORY_ENTITIES
        || commit.derived_entities.len() > MAX_HISTORY_ENTITIES
    {
        return Err(identity_mismatch(path, "entities"));
    }
    if commit.project.is_empty() {
        return Err(identity_mismatch(path, "project"));
    }
    if let Some(source_run_id) = commit.source_run_id.as_deref() {
        validate_run_id(source_run_id).map_err(|_| identity_mismatch(path, "source_run_id"))?;
    }
    if let Some(hash) = commit.source_state_hash.as_deref() {
        validate_response_state_hash(path, "source_state_hash", hash)?;
    }
    validate_response_sha256(path, "authored_state_sha256", &commit.authored_state_sha256)?;
    if commit.artifact_pointers.len() > MAX_HISTORY_ENTITIES
        || commit.input_artifact_pointers.len() > MAX_HISTORY_ENTITIES
    {
        return Err(identity_mismatch(path, "artifact_pointers"));
    }
    for pointer in &commit.artifact_pointers {
        validate_history_artifact_pointer(path, "artifact_pointers", pointer)?;
    }
    for pointer in &commit.input_artifact_pointers {
        validate_response_sha256(path, "input_artifact_pointers.sha256", &pointer.sha256)?;
    }
    Ok(())
}

fn validate_history_artifact_pointer(
    path: &str,
    field: &str,
    pointer: &HistoryArtifactPointer,
) -> Result<(), ClientError> {
    validate_response_sha256(path, &format!("{field}.sha256"), &pointer.sha256)
}

fn validate_history_comparison(
    identity: &HistoryRepositoryIdentity,
    path: &str,
    comparison: &HistoryComparison,
) -> Result<(), ClientError> {
    validate_response_identity(
        path,
        identity,
        &comparison.run_id,
        &comparison.project,
        comparison.object_format,
    )?;
    let expected = identity.object_format.oid_length();
    if comparison.base_oid.len() != expected {
        return Err(identity_mismatch(path, "base_oid"));
    }
    if let Some(selector) = &comparison.base_selector {
        validate_history_selector_for(identity.object_format, selector)
            .map_err(|_| identity_mismatch(path, "base_selector"))?;
    }
    if let Some(selector) = &comparison.head_selector {
        validate_history_selector_for(identity.object_format, selector)
            .map_err(|_| identity_mismatch(path, "head_selector"))?;
    }
    let oid_length = validate_history_oid_for(identity.object_format, &comparison.base_oid)
        .map_err(|_| identity_mismatch(path, "base_oid"))?;
    validate_response_oid(path, "head_oid", &comparison.head_oid, oid_length)?;
    for oid in &comparison.merge_bases {
        validate_response_oid(path, "merge_bases", oid, oid_length)?;
    }
    if comparison.merge_bases.is_empty() {
        return Err(identity_mismatch(path, "merge_bases"));
    }
    if comparison.merge_bases.len() > MAX_HISTORY_PARENTS {
        return Err(identity_mismatch(path, "merge_bases"));
    }
    if comparison.authored.added.len() > MAX_HISTORY_ENTITIES
        || comparison.authored.removed.len() > MAX_HISTORY_ENTITIES
        || comparison.authored.changed.len() > MAX_HISTORY_ENTITIES
        || comparison.derived.added.len() > MAX_HISTORY_ENTITIES
        || comparison.derived.removed.len() > MAX_HISTORY_ENTITIES
        || comparison.derived.changed.len() > MAX_HISTORY_ENTITIES
        || comparison.artifact_changes.len() > MAX_HISTORY_ENTITIES
        || comparison.measurement_changes.len() > MAX_HISTORY_ENTITIES
    {
        return Err(identity_mismatch(path, "entities"));
    }
    for change in &comparison.artifact_changes {
        if let Some(pointer) = change.before.as_ref() {
            if pointer.id != change.id {
                return Err(identity_mismatch(path, "artifact_changes.id"));
            }
            validate_history_artifact_pointer(path, "artifact_changes.before", pointer)?;
        }
        if let Some(pointer) = change.after.as_ref() {
            if pointer.id != change.id {
                return Err(identity_mismatch(path, "artifact_changes.id"));
            }
            validate_history_artifact_pointer(path, "artifact_changes.after", pointer)?;
        }
        if change.before.is_none() && change.after.is_none() {
            return Err(identity_mismatch(path, "artifact_changes"));
        }
    }
    Ok(())
}

fn validate_history_merge_preview(
    identity: &HistoryRepositoryIdentity,
    path: &str,
    preview: &HistoryMergePreview,
) -> Result<(), ClientError> {
    validate_response_identity(
        path,
        identity,
        &preview.run_id,
        &preview.project,
        preview.object_format,
    )?;
    if let Some(selector) = &preview.ours_selector {
        validate_history_selector_for(identity.object_format, selector)
            .map_err(|_| identity_mismatch(path, "ours_selector"))?;
    }
    if let Some(selector) = &preview.theirs_selector {
        validate_history_selector_for(identity.object_format, selector)
            .map_err(|_| identity_mismatch(path, "theirs_selector"))?;
    }
    let oid_length = validate_history_oid_for(identity.object_format, &preview.base_commit)
        .map_err(|_| identity_mismatch(path, "base_commit"))?;
    validate_response_oid(path, "ours_commit", &preview.ours_commit, oid_length)?;
    validate_response_oid(path, "theirs_commit", &preview.theirs_commit, oid_length)?;
    if !preview.requires_regeneration {
        return Err(identity_mismatch(path, "requires_regeneration"));
    }
    if preview.conflicts.len() > MAX_HISTORY_ENTITIES
        || preview.merged_entity_ids.len() > MAX_HISTORY_ENTITIES
        || preview.invalidated_entities.len() > MAX_HISTORY_ENTITIES
    {
        return Err(identity_mismatch(path, "entities"));
    }
    if preview.clean != preview.conflicts.is_empty() {
        return Err(identity_mismatch(path, "clean"));
    }
    match (preview.clean, preview.authored_state_sha256.as_deref()) {
        (true, Some(hash)) => validate_response_sha256(path, "authored_state_sha256", hash)?,
        (false, None) => {}
        _ => return Err(identity_mismatch(path, "authored_state_sha256")),
    }
    Ok(())
}

fn validate_comparison_selectors(
    path: &str,
    comparison: &HistoryComparison,
    expected_base: &HistorySelector,
    expected_head: &HistorySelector,
) -> Result<(), ClientError> {
    if comparison.base_selector.as_ref() != Some(expected_base)
        || comparison.head_selector.as_ref() != Some(expected_head)
    {
        return Err(identity_mismatch(path, "selectors"));
    }
    Ok(())
}

fn validate_merge_selectors(
    path: &str,
    preview: &HistoryMergePreview,
    expected_ours: &HistorySelector,
    expected_theirs: &HistorySelector,
) -> Result<(), ClientError> {
    if preview.ours_selector.as_ref() != Some(expected_ours)
        || preview.theirs_selector.as_ref() != Some(expected_theirs)
    {
        return Err(identity_mismatch(path, "selectors"));
    }
    Ok(())
}

fn validate_remote_compare_echoes(
    path: &str,
    remote: &str,
    local_branch: &str,
    remote_branch: &str,
    extra: &BTreeMap<String, Value>,
) -> Result<(), ClientError> {
    let exact = extra.get("remote").and_then(Value::as_str) == Some(remote)
        && extra.get("local_branch").and_then(Value::as_str) == Some(local_branch)
        && extra.get("remote_branch").and_then(Value::as_str) == Some(remote_branch);
    if exact {
        Ok(())
    } else {
        Err(identity_mismatch(path, "remote_selectors"))
    }
}

fn validate_artifact_list(
    run_id: &str,
    path: &str,
    artifacts: &ArtifactList,
) -> Result<(), ClientError> {
    let mut names = BTreeSet::new();
    for name in &artifacts.artifacts {
        validate_artifact_name(name).map_err(|_| identity_mismatch(path, "artifacts"))?;
        if !names.insert(name.as_str()) {
            return Err(identity_mismatch(path, "artifacts"));
        }
    }
    let mut immutable_identities = BTreeSet::new();
    for asset in &artifacts.immutable_assets {
        validate_immutable_asset(run_id, path, asset)?;
        if !names.contains(asset.name.as_str()) {
            return Err(identity_mismatch(path, "immutable_assets.name"));
        }
        if !immutable_identities.insert((asset.name.as_str(), asset.sha256.as_str())) {
            return Err(identity_mismatch(path, "immutable_assets"));
        }
    }
    Ok(())
}

fn validate_immutable_asset(
    run_id: &str,
    path: &str,
    asset: &ImmutableAssetDescriptor,
) -> Result<(), ClientError> {
    validate_artifact_name(&asset.name)
        .map_err(|_| identity_mismatch(path, "immutable_assets.name"))?;
    validate_sha256(&asset.sha256)
        .map_err(|_| identity_mismatch(path, "immutable_assets.sha256"))?;
    if !immutable_asset_url_matches(run_id, asset) {
        return Err(identity_mismatch(path, "immutable_assets.url"));
    }
    Ok(())
}

fn immutable_asset_url_matches(run_id: &str, asset: &ImmutableAssetDescriptor) -> bool {
    if !asset.url.starts_with('/') || asset.url.contains(['?', '#']) {
        return false;
    }
    let segments = asset.url.split('/').collect::<Vec<_>>();
    segments.len() == 7
        && segments[0].is_empty()
        && segments[1] == "runs"
        && segments[2] == run_id
        && segments[3] == "artifacts"
        && percent_decode_segment(segments[4]).as_deref() == Some(asset.name.as_str())
        && segments[5] == "sha256"
        && segments[6] == asset.sha256
}

fn percent_decode_segment(segment: &str) -> Option<String> {
    fn hex_nibble(byte: u8) -> Option<u8> {
        match byte {
            b'0'..=b'9' => Some(byte - b'0'),
            b'a'..=b'f' => Some(byte - b'a' + 10),
            b'A'..=b'F' => Some(byte - b'A' + 10),
            _ => None,
        }
    }

    let bytes = segment.as_bytes();
    let mut decoded = Vec::with_capacity(bytes.len());
    let mut index = 0;
    while index < bytes.len() {
        if bytes[index] == b'%' {
            let high = hex_nibble(*bytes.get(index + 1)?)?;
            let low = hex_nibble(*bytes.get(index + 2)?)?;
            decoded.push((high << 4) | low);
            index += 3;
        } else {
            decoded.push(bytes[index]);
            index += 1;
        }
    }
    String::from_utf8(decoded).ok()
}

fn sha256_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let digest = digest(&SHA256, bytes);
    let mut encoded = String::with_capacity(64);
    for byte in digest.as_ref() {
        encoded.push(HEX[(byte >> 4) as usize] as char);
        encoded.push(HEX[(byte & 0x0f) as usize] as char);
    }
    encoded
}

async fn read_limited(
    response: Response,
    path: &str,
    limit: usize,
    method: Method,
) -> Result<Vec<u8>, ClientError> {
    if response
        .content_length()
        .is_some_and(|content_length| content_length > limit as u64)
    {
        return Err(ClientError::ResponseTooLarge {
            path: path.to_owned(),
            limit_bytes: limit,
        });
    }
    let mut body = Vec::new();
    let mut stream = response.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|error| {
            if error.is_timeout() {
                ClientError::Timeout {
                    method: method.to_string(),
                    path: path.to_owned(),
                }
            } else {
                ClientError::Transport {
                    kind: if error.is_connect() {
                        TransportKind::Connect
                    } else {
                        TransportKind::Request
                    },
                    method: method.to_string(),
                    path: path.to_owned(),
                    message: error.to_string(),
                }
            }
        })?;
        if body.len().saturating_add(chunk.len()) > limit {
            return Err(ClientError::ResponseTooLarge {
                path: path.to_owned(),
                limit_bytes: limit,
            });
        }
        body.extend_from_slice(&chunk);
    }
    Ok(body)
}

async fn read_limited_lossy(response: Response, limit: usize) -> Vec<u8> {
    let mut body = Vec::new();
    let mut stream = response.bytes_stream();
    while let Some(Ok(chunk)) = stream.next().await {
        let remaining = limit.saturating_sub(body.len());
        if remaining == 0 {
            break;
        }
        body.extend_from_slice(&chunk[..chunk.len().min(remaining)]);
    }
    body
}

fn classify_status(status: StatusCode, path: &str, envelope: ApiErrorEnvelope) -> ClientError {
    match status {
        StatusCode::NOT_FOUND => ClientError::NotFound {
            path: path.to_owned(),
            envelope,
        },
        StatusCode::CONFLICT => ClientError::Conflict {
            path: path.to_owned(),
            envelope,
        },
        status if status.is_server_error() => ClientError::Server {
            status: status.as_u16(),
            path: path.to_owned(),
            envelope,
        },
        status => ClientError::Rejected {
            status: status.as_u16(),
            path: path.to_owned(),
            envelope,
        },
    }
}

#[allow(dead_code)]
fn _assert_public_values_are_send() {
    fn assert_send<T: Send>() {}
    assert_send::<LatticeClient>();
    assert_send::<RunRecord>();
    assert_send::<BTreeMap<String, Value>>();
}
