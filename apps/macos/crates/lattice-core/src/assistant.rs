use std::{collections::BTreeMap, time::Duration};

use reqwest::{Method, Url};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::mpsc;

use crate::client::{ClientError, LatticeClient, TransportKind};

/// HTTP assistant API version. This is intentionally independent from the
/// native bridge protocol (which is negotiated as v1 or v2).
pub const ASSISTANT_PROTOCOL_VERSION: u32 = 1;
pub const MAX_TURN_ID_BYTES: usize = 128;
pub const MAX_ASSISTANT_TEXT_BYTES: usize = 64 * 1024;
pub const MAX_EVENT_FRAME_BYTES: usize = 64 * 1024;
pub const MAX_EVENTS_PER_REPLAY: usize = 1_024;
pub const NATIVE_ASSISTANT_EVENT_TYPES: &[&str] = &[
    "accepted",
    "clarification_required",
    "clarification_submitted",
    "planning",
    "tool_started",
    "tool_progress",
    "tool_finished",
    "search_started",
    "search_progress",
    "search_result",
    "search_error",
    "citation",
    "generation_started",
    "artifact_ready",
    "validation",
    "turn_status",
    "completed",
    "canceled",
    "failed",
];
pub const MAX_ATTACHMENTS: usize = 12;
pub const MAX_ATTACHMENT_BYTES: usize = 8 * 1024 * 1024;
const MAX_ASSISTANT_ARTIFACT_BYTES: usize = 64 * 1024 * 1024;
const MAX_SSE_FRAME_OVERHEAD_BYTES: usize = 4 * 1024;
const MAX_EVENT_TYPE_DIAGNOSTIC_CHARS: usize = 64;
const ASSISTANT_STREAM_OPEN_TIMEOUT: Duration = Duration::from_secs(10);

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssistantMode {
    Autopilot,
    Advanced,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AssistantAttachmentRef {
    pub attachment_id: String,
    pub sha256: String,
    pub display_filename: String,
    pub media_type: String,
    pub size_bytes: usize,
    pub kind: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AssistantTurnRequest {
    pub protocol_version: u32,
    pub idempotency_key: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub workspace_id: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub project_id: Option<String>,
    pub conversation_id: String,
    pub message: String,
    pub mode: AssistantMode,
    #[serde(default)]
    pub attachments: Vec<AssistantAttachmentRef>,
    pub allow_web_search: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub engineering_settings: Option<BTreeMap<String, Value>>,
    // Goal 1 protocol v1 requires root ancestry to be explicit JSON null.
    // Omitting either field is a malformed request even though both values
    // are absent for a root turn.
    #[serde(default)]
    pub parent_generation: Option<String>,
    #[serde(default)]
    pub parent_version: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AssistantTurnStatus {
    pub protocol_version: u32,
    pub turn_id: String,
    pub status: String,
    pub created_at: String,
    pub updated_at: String,
    #[serde(default)]
    pub workspace_id: Option<String>,
    #[serde(default)]
    pub project_id: Option<String>,
    pub conversation_id: String,
    pub mode: AssistantMode,
    pub allow_web_search: bool,
    #[serde(default)]
    pub attachments: Vec<AssistantAttachmentRef>,
    #[serde(default)]
    pub parent_generation: Option<String>,
    #[serde(default)]
    pub parent_version: Option<String>,
    pub latest_sequence: u64,
    pub latest_event_id: String,
}

/// Bounded, public projection of GET /assistant/capabilities. Provider
/// internals and raw backend metadata are intentionally not represented.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct AssistantCapabilities {
    #[serde(default)]
    pub protocol_version: u32,
    #[serde(default)]
    pub assistant: AssistantCapabilitySurface,
    #[serde(default)]
    pub research: ResearchCapabilitySurface,
    #[serde(default)]
    pub attachments: AttachmentCapabilitySurface,
    #[serde(default)]
    pub limits: AssistantCapabilityLimits,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct AssistantCapabilitySurface {
    pub available: bool,
    #[serde(default)]
    pub reason_code: Option<String>,
    #[serde(default)]
    pub display_name: Option<String>,
    #[serde(default)]
    pub model_label: Option<String>,
    #[serde(default)]
    pub modes: Vec<String>,
    #[serde(default)]
    pub replayable_events: bool,
    #[serde(default)]
    pub cancellation: bool,
    #[serde(default)]
    pub artifact_downloads: bool,
    #[serde(default)]
    pub clarification_resume: bool,
    #[serde(default)]
    pub history_run_binding: bool,
    #[serde(default)]
    pub generated_cad: Option<GeneratedCadCapabilitySurface>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

/// Typed public subset of `assistant.generated_cad`.
///
/// The shape excludes private adapter/provider details while `extra` retains
/// forward-compatible public extensions for a lossless bridge round trip.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct GeneratedCadCapabilitySurface {
    pub available: bool,
    pub configured: bool,
    pub containment_available: bool,
    #[serde(default)]
    pub reason_code: Option<String>,
    pub scope: String,
    pub standard_fallback: bool,
    #[serde(default)]
    pub experimental: bool,
    #[serde(default)]
    pub opt_in_prefix: Option<String>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct ResearchCapabilitySurface {
    #[serde(default)]
    pub search: bool,
    #[serde(default)]
    pub read: bool,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct AttachmentCapabilitySurface {
    #[serde(default)]
    pub upload: bool,
    #[serde(default)]
    pub content_addressed: bool,
    #[serde(default)]
    pub max_count_per_turn: Option<u32>,
    #[serde(default)]
    pub max_upload_bytes: Option<u64>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct AssistantCapabilityLimits {
    #[serde(default)]
    pub message_bytes: Option<u64>,
    #[serde(default)]
    pub events_per_turn: Option<u64>,
    #[serde(default)]
    pub research_results: Option<u64>,
    #[serde(flatten)]
    pub extra: BTreeMap<String, Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AssistantClarificationResumeRequest {
    pub protocol_version: u32,
    pub idempotency_key: String,
    pub clarification_id: String,
    pub answer: String,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AssistantUploadedAttachment {
    pub protocol_version: u32,
    pub attachment_id: String,
    pub sha256: String,
    pub display_filename: String,
    pub media_type: String,
    pub size_bytes: usize,
    pub kind: String,
    #[serde(default)]
    pub deduplicated: bool,
}

#[derive(Clone, Debug, PartialEq, Eq)]
struct AssistantArtifactDescriptor<'a> {
    artifact_id: &'a str,
    kind: &'a str,
    media_type: &'a str,
    sha256: &'a str,
    size_bytes: usize,
    generation: &'a str,
    download_endpoint: &'a str,
}

impl AssistantArtifactDescriptor<'_> {
    fn from_value(value: &Value) -> Result<AssistantArtifactDescriptor<'_>, ClientError> {
        let object = value.as_object().ok_or_else(|| {
            ClientError::InvalidConfiguration("assistant artifact metadata is not an object".into())
        })?;
        let required_string = |name: &str| {
            object
                .get(name)
                .and_then(Value::as_str)
                .filter(|value| !value.is_empty())
                .ok_or_else(|| {
                    ClientError::InvalidConfiguration(format!(
                        "assistant artifact is missing {name}"
                    ))
                })
        };
        Ok(AssistantArtifactDescriptor {
            artifact_id: required_string("artifact_id")?,
            kind: required_string("kind")?,
            media_type: required_string("media_type")?,
            sha256: required_string("sha256")?,
            size_bytes: object
                .get("size_bytes")
                .and_then(Value::as_u64)
                .and_then(|value| usize::try_from(value).ok())
                .ok_or_else(|| {
                    ClientError::InvalidConfiguration("assistant artifact size is invalid".into())
                })?,
            generation: required_string("generation")?,
            download_endpoint: required_string("download_endpoint")?,
        })
    }

    fn validate(&self, turn_id: &str) -> Result<(), ClientError> {
        validate_path_identifier(turn_id, "turn_id")?;
        validate_path_identifier(self.artifact_id, "artifact_id")?;
        validate_path_identifier(self.generation, "generation")?;
        if !is_lower_sha256(self.sha256) {
            return Err(ClientError::InvalidConfiguration(
                "invalid assistant artifact hash".into(),
            ));
        }
        let expected_media_type = match self.kind {
            "step" => "model/step",
            "stl" => "model/stl",
            _ => {
                return Err(ClientError::InvalidConfiguration(
                    "unsupported assistant artifact kind".into(),
                ));
            }
        };
        if self.media_type != expected_media_type {
            return Err(ClientError::InvalidConfiguration(
                "assistant artifact media type does not match its kind".into(),
            ));
        }
        if self.size_bytes == 0 || self.size_bytes > MAX_ASSISTANT_ARTIFACT_BYTES {
            return Err(ClientError::InvalidConfiguration(
                "assistant artifact size is outside the supported bound".into(),
            ));
        }
        let expected_endpoint = format!(
            "assistant/turns/{turn_id}/artifacts/{}/sha256/{}",
            self.artifact_id, self.sha256
        );
        if self.download_endpoint != expected_endpoint {
            return Err(ClientError::InvalidConfiguration(
                "assistant artifact endpoint does not match its identifiers".into(),
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AssistantEventFrame {
    pub protocol_version: u32,
    pub event_id: String,
    pub turn_id: String,
    pub sequence: u64,
    #[serde(rename = "type")]
    pub event_type: String,
    pub created_at: String,
    pub data: Value,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct AssistantCitation {
    pub title: String,
    pub url: String,
    #[serde(default)]
    pub domain: Option<String>,
    #[serde(default)]
    pub publication_date: Option<String>,
    #[serde(default)]
    pub claim: Option<String>,
}

impl AssistantCitation {
    pub fn validate(&self) -> Result<(), ClientError> {
        let url = Url::parse(&self.url)
            .map_err(|_| ClientError::InvalidConfiguration("invalid citation URL".into()))?;
        if url.scheme() != "https"
            || url.host_str().is_none()
            || url.username() != ""
            || url.password().is_some()
        {
            return Err(ClientError::InvalidConfiguration(
                "citation URL must be HTTPS without credentials".into(),
            ));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
#[allow(dead_code)]
pub enum AssistantEvent {
    Accepted {
        turn_id: String,
        sequence: u64,
    },
    TextDelta {
        turn_id: String,
        sequence: u64,
        text: String,
    },
    Activity {
        turn_id: String,
        sequence: u64,
        phase: String,
    },
    ToolDisclosure {
        turn_id: String,
        sequence: u64,
        tool: String,
        detail: String,
    },
    SearchStarted {
        turn_id: String,
        sequence: u64,
        query: String,
    },
    SearchProgress {
        turn_id: String,
        sequence: u64,
        message: String,
    },
    SearchResult {
        turn_id: String,
        sequence: u64,
        citation: AssistantCitation,
    },
    SearchError {
        turn_id: String,
        sequence: u64,
        message: String,
    },
    Citation {
        turn_id: String,
        sequence: u64,
        citation: AssistantCitation,
    },
    Clarification {
        turn_id: String,
        sequence: u64,
        question: String,
    },
    Generation {
        turn_id: String,
        sequence: u64,
        generation: String,
    },
    Artifact {
        turn_id: String,
        sequence: u64,
        artifact_id: String,
        name: String,
    },
    Validation {
        turn_id: String,
        sequence: u64,
        status: String,
        message: String,
    },
    Completed {
        turn_id: String,
        sequence: u64,
    },
    CancellationRequested {
        turn_id: String,
        sequence: u64,
    },
    Canceled {
        turn_id: String,
        sequence: u64,
    },
    Failed {
        turn_id: String,
        sequence: u64,
        category: String,
        message: String,
    },
    Offline {
        turn_id: String,
        sequence: u64,
        message: String,
    },
}

#[allow(dead_code)]
impl AssistantEvent {
    pub fn sequence(&self) -> u64 {
        match self {
            Self::Accepted { sequence, .. }
            | Self::TextDelta { sequence, .. }
            | Self::Activity { sequence, .. }
            | Self::ToolDisclosure { sequence, .. }
            | Self::SearchStarted { sequence, .. }
            | Self::SearchProgress { sequence, .. }
            | Self::SearchResult { sequence, .. }
            | Self::SearchError { sequence, .. }
            | Self::Citation { sequence, .. }
            | Self::Clarification { sequence, .. }
            | Self::Generation { sequence, .. }
            | Self::Artifact { sequence, .. }
            | Self::Validation { sequence, .. }
            | Self::Completed { sequence, .. }
            | Self::CancellationRequested { sequence, .. }
            | Self::Canceled { sequence, .. }
            | Self::Failed { sequence, .. }
            | Self::Offline { sequence, .. } => *sequence,
        }
    }
}

impl LatticeClient {
    pub async fn assistant_start_turn(
        &self,
        request: &AssistantTurnRequest,
    ) -> Result<AssistantTurnStatus, ClientError> {
        validate_turn_request(request)?;
        let status = self
            .post_json_public(&["assistant", "turns"], request)
            .await?;
        validate_turn_status(
            &status,
            None,
            Some(&request.conversation_id),
            request.workspace_id.as_deref(),
        )?;
        Ok(status)
    }

    pub async fn assistant_turn(&self, turn_id: &str) -> Result<AssistantTurnStatus, ClientError> {
        validate_id(turn_id, "turn_id")?;
        let status = self
            .get_json_public(&["assistant", "turns", turn_id])
            .await?;
        validate_turn_status(&status, Some(turn_id), None, None)?;
        Ok(status)
    }

    pub async fn assistant_cancel_turn(
        &self,
        turn_id: &str,
    ) -> Result<AssistantTurnStatus, ClientError> {
        validate_id(turn_id, "turn_id")?;
        let status = self
            .post_json_public(
                &["assistant", "turns", turn_id, "cancel"],
                &serde_json::json!({}),
            )
            .await?;
        validate_turn_status(&status, Some(turn_id), None, None)?;
        Ok(status)
    }

    pub async fn assistant_capabilities(&self) -> Result<Value, ClientError> {
        self.get_json_public(&["assistant", "capabilities"]).await
    }

    pub async fn assistant_capabilities_typed(&self) -> Result<AssistantCapabilities, ClientError> {
        let value = self.assistant_capabilities().await?;
        let object = value.as_object().ok_or_else(|| ClientError::Decode {
            path: "/assistant/capabilities".into(),
            message: "assistant capabilities must be an object".into(),
        })?;
        let protocol_value = object
            .get("protocol_version")
            .or_else(|| object.get("assistant_protocol_version"))
            .ok_or_else(|| ClientError::Decode {
                path: "/assistant/capabilities".into(),
                message: "assistant capabilities protocol_version is missing".into(),
            })?;
        let protocol_version = protocol_value
            .as_u64()
            .and_then(|v| u32::try_from(v).ok())
            .ok_or_else(|| ClientError::Decode {
                path: "/assistant/capabilities".into(),
                message: "assistant capabilities protocol_version is invalid".into(),
            })?;
        if protocol_version != ASSISTANT_PROTOCOL_VERSION {
            return Err(ClientError::InvalidConfiguration(format!(
                "unsupported assistant capabilities protocol version {protocol_version}"
            )));
        }
        let mut capabilities: AssistantCapabilities =
            serde_json::from_value(Value::Object(object.clone())).map_err(|error| {
                ClientError::Decode {
                    path: "/assistant/capabilities".into(),
                    message: error.to_string(),
                }
            })?;
        capabilities.protocol_version = protocol_version;
        capabilities.assistant.modes.truncate(16);
        capabilities.assistant.reason_code = capabilities
            .assistant
            .reason_code
            .map(|v| v.chars().take(128).collect());
        capabilities.assistant.display_name = capabilities
            .assistant
            .display_name
            .map(|v| v.chars().take(128).collect());
        capabilities.assistant.model_label = capabilities
            .assistant
            .model_label
            .map(|v| v.chars().take(128).collect());
        if let Some(generated_cad) = &capabilities.assistant.generated_cad {
            validate_generated_cad_capability(generated_cad)?;
        }
        Ok(capabilities)
    }

    pub async fn assistant_resume_clarification(
        &self,
        turn_id: &str,
        clarification_id: &str,
        request: &AssistantClarificationResumeRequest,
    ) -> Result<AssistantTurnStatus, ClientError> {
        validate_id(turn_id, "turn_id")?;
        validate_id(clarification_id, "clarification_id")?;
        if request.protocol_version != ASSISTANT_PROTOCOL_VERSION {
            return Err(ClientError::InvalidConfiguration(
                "unsupported assistant protocol version".into(),
            ));
        }
        validate_id(&request.idempotency_key, "idempotency_key")?;
        validate_id(&request.clarification_id, "clarification_id")?;
        if request.clarification_id != clarification_id || request.answer.trim().is_empty() {
            return Err(ClientError::InvalidConfiguration(
                "clarification answer is invalid".into(),
            ));
        }
        if request.answer.len() > MAX_ASSISTANT_TEXT_BYTES {
            return Err(ClientError::ResponseTooLarge {
                path: "/assistant/clarifications".into(),
                limit_bytes: MAX_ASSISTANT_TEXT_BYTES,
            });
        }
        let status = self
            .post_json_public(&["assistant", "turns", turn_id, "clarifications"], request)
            .await?;
        validate_turn_status(&status, Some(turn_id), None, None)?;
        Ok(status)
    }

    pub async fn assistant_upload_attachment(
        &self,
        filename: &str,
        bytes: &[u8],
        media_type: Option<&str>,
    ) -> Result<AssistantUploadedAttachment, ClientError> {
        if filename.is_empty() || filename.len() > 255 || filename.contains(['/', '\\', '\0']) {
            return Err(ClientError::UnsafeArtifactName(filename.to_owned()));
        }
        if bytes.len() > MAX_ATTACHMENT_BYTES {
            return Err(ClientError::ResponseTooLarge {
                path: "/assistant/attachments".into(),
                limit_bytes: MAX_ATTACHMENT_BYTES,
            });
        }
        let mut endpoint = self.endpoint_public(&["assistant", "attachments"])?;
        endpoint.query_pairs_mut().append_pair("filename", filename);
        let path = endpoint.path().to_owned();
        let mut request = self.http_public().post(endpoint).body(bytes.to_vec());
        if let Some(media_type) = media_type {
            request = request.header(reqwest::header::CONTENT_TYPE, media_type);
        }
        let response = self.send_public(request, Method::POST, &path).await?;
        self.decode_json_public(response, &path, Method::POST).await
    }

    /// Downloads an assistant artifact only from the same configured API
    /// origin and binds every byte to the metadata carried by its replayable
    /// event. The server-provided endpoint is checked for exact equivalence,
    /// but never used as a URL.
    pub async fn assistant_artifact_bytes(
        &self,
        turn_id: &str,
        metadata: &Value,
    ) -> Result<Vec<u8>, ClientError> {
        let artifact = AssistantArtifactDescriptor::from_value(metadata)?;
        artifact.validate(turn_id)?;
        let endpoint = self.endpoint_public(&[
            "assistant",
            "turns",
            turn_id,
            "artifacts",
            artifact.artifact_id,
            "sha256",
            artifact.sha256,
        ])?;
        let path = endpoint.path().to_owned();
        let response = self
            .send_public(self.http_public().get(endpoint), Method::GET, &path)
            .await?;
        if response.status().is_success() {
            let content_type = response
                .headers()
                .get(reqwest::header::CONTENT_TYPE)
                .and_then(|value| value.to_str().ok())
                .and_then(|value| value.split(';').next())
                .map(str::trim);
            if !content_type.is_some_and(|value| value.eq_ignore_ascii_case(artifact.media_type)) {
                return Err(ClientError::Decode {
                    path,
                    message: "assistant artifact content type does not match its event".into(),
                });
            }
            if response
                .content_length()
                .is_some_and(|length| length != artifact.size_bytes as u64)
            {
                return Err(ClientError::Decode {
                    path,
                    message: "assistant artifact Content-Length does not match its event".into(),
                });
            }
            let expected_etag = format!("\"sha256-{}\"", artifact.sha256);
            if response
                .headers()
                .get(reqwest::header::ETAG)
                .and_then(|value| value.to_str().ok())
                != Some(expected_etag.as_str())
            {
                return Err(ClientError::Decode {
                    path,
                    message: "assistant artifact ETag does not match its event".into(),
                });
            }
            if response
                .headers()
                .get("X-Lattice-Artifact-Generation")
                .and_then(|value| value.to_str().ok())
                != Some(artifact.generation)
            {
                return Err(ClientError::Decode {
                    path,
                    message: "assistant artifact generation does not match its event".into(),
                });
            }
        }
        let bytes = self
            .successful_bytes_public(response, &path, MAX_ASSISTANT_ARTIFACT_BYTES, Method::GET)
            .await?;
        if bytes.len() != artifact.size_bytes || sha256_hex(&bytes) != artifact.sha256 {
            return Err(ClientError::Decode {
                path,
                message: "assistant artifact bytes failed integrity verification".into(),
            });
        }
        Ok(bytes)
    }

    pub async fn assistant_events(
        &self,
        turn_id: &str,
        after: Option<u64>,
    ) -> Result<Vec<AssistantEventFrame>, ClientError> {
        validate_id(turn_id, "turn_id")?;
        let endpoint = self.endpoint_public(&["assistant", "turns", turn_id, "events"])?;
        let path = endpoint.path().to_owned();
        let mut request = self.http_public().get(endpoint);
        if let Some(sequence) = after {
            request = request.header("Last-Event-ID", format!("{turn_id}:{sequence:08}"));
        }
        let response = self.send_public(request, Method::GET, &path).await?;
        let bytes = self
            .successful_bytes_public(
                response,
                &path,
                MAX_EVENTS_PER_REPLAY * MAX_EVENT_FRAME_BYTES,
                Method::GET,
            )
            .await?;
        parse_sse(&bytes, &path, after)
    }

    /// Streams replay frames as the server flushes them. Unlike ordinary API
    /// requests, an SSE response is intentionally long-lived, so it cannot use
    /// the client's total request timeout. Opening the response remains
    /// bounded, and the parser enforces per-frame, total-byte, count, cursor,
    /// protocol, and turn limits before forwarding known frames. Unknown event
    /// vocabulary is diagnosed and skipped after its sequence is validated.
    pub async fn stream_assistant_events(
        &self,
        turn_id: &str,
        after: Option<u64>,
        sender: mpsc::Sender<AssistantEventFrame>,
    ) -> Result<(), ClientError> {
        self.stream_assistant_events_observing_skips(turn_id, after, sender, |_, _| {})
            .await
    }

    /// Streams known frames while reporting validated, skipped vocabulary to
    /// an opt-in cursor observer. The observer receives only the sequence and
    /// a bounded, escaped event-type label; the unknown payload is discarded.
    pub async fn stream_assistant_events_observing_skips<F>(
        &self,
        turn_id: &str,
        after: Option<u64>,
        sender: mpsc::Sender<AssistantEventFrame>,
        on_skipped: F,
    ) -> Result<(), ClientError>
    where
        F: FnMut(u64, String) + Send,
    {
        validate_id(turn_id, "turn_id")?;
        self.stream_assistant_events_with_cursor_and_skip_observer(
            turn_id,
            after.map(|sequence| format!("{turn_id}:{sequence:08}")),
            after,
            sender,
            on_skipped,
        )
        .await
    }

    pub async fn stream_assistant_events_with_cursor(
        &self,
        turn_id: &str,
        last_event_id: Option<String>,
        sender: mpsc::Sender<AssistantEventFrame>,
    ) -> Result<(), ClientError> {
        validate_id(turn_id, "turn_id")?;
        let after = last_event_id
            .as_deref()
            .map(|cursor| assistant_cursor_sequence(turn_id, cursor))
            .transpose()?;
        self.stream_assistant_events_with_cursor_and_skip_observer(
            turn_id,
            last_event_id,
            after,
            sender,
            |_, _| {},
        )
        .await
    }

    async fn stream_assistant_events_with_cursor_and_skip_observer<F>(
        &self,
        turn_id: &str,
        last_event_id: Option<String>,
        after: Option<u64>,
        sender: mpsc::Sender<AssistantEventFrame>,
        mut on_skipped: F,
    ) -> Result<(), ClientError>
    where
        F: FnMut(u64, String) + Send,
    {
        let endpoint = self.endpoint_public(&["assistant", "turns", turn_id, "events"])?;
        let path = endpoint.path().to_owned();
        let mut request = self.streaming_http_public().get(endpoint);
        if let Some(last_event_id) = last_event_id {
            request = request.header("Last-Event-ID", last_event_id);
        }
        let response = tokio::time::timeout(
            ASSISTANT_STREAM_OPEN_TIMEOUT,
            self.send_public(request, Method::GET, &path),
        )
        .await
        .map_err(|_| ClientError::Timeout {
            method: Method::GET.to_string(),
            path: path.clone(),
        })??;
        if !response.status().is_success() {
            tokio::time::timeout(
                ASSISTANT_STREAM_OPEN_TIMEOUT,
                self.successful_bytes_public(response, &path, MAX_EVENT_FRAME_BYTES, Method::GET),
            )
            .await
            .map_err(|_| ClientError::Timeout {
                method: Method::GET.to_string(),
                path: path.clone(),
            })??;
            return Err(ClientError::Decode {
                path,
                message: "assistant event stream returned no error for a failed status".into(),
            });
        }
        let content_type = response
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.split(';').next())
            .map(str::trim);
        if !content_type.is_some_and(|value| value.eq_ignore_ascii_case("text/event-stream")) {
            return Err(ClientError::Decode {
                path,
                message: "assistant event response is not text/event-stream".into(),
            });
        }

        let mut response = response;
        let mut parser = AssistantSseParser::new(&path, after);
        let mut total_bytes = 0usize;
        while let Some(chunk) = response
            .chunk()
            .await
            .map_err(|error| stream_transport_error(error, &path))?
        {
            total_bytes = total_bytes.saturating_add(chunk.len());
            if total_bytes > MAX_EVENTS_PER_REPLAY * MAX_EVENT_FRAME_BYTES {
                return Err(ClientError::ResponseTooLarge {
                    path,
                    limit_bytes: MAX_EVENTS_PER_REPLAY * MAX_EVENT_FRAME_BYTES,
                });
            }
            for &byte in chunk.as_ref() {
                if let Some(item) = parser.push(byte)? {
                    match item {
                        AssistantSseItem::Frame(frame) => {
                            if sender.send(frame).await.is_err() {
                                return Ok(());
                            }
                        }
                        AssistantSseItem::Skipped {
                            sequence,
                            event_type,
                        } => on_skipped(sequence, event_type),
                    }
                }
            }
        }
        if let Some(item) = parser.finish()? {
            match item {
                AssistantSseItem::Frame(frame) => {
                    let _ = sender.send(frame).await;
                }
                AssistantSseItem::Skipped {
                    sequence,
                    event_type,
                } => on_skipped(sequence, event_type),
            }
        }
        Ok(())
    }
}

#[cfg(test)]
#[allow(clippy::items_after_test_module)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;
    use std::thread;
    use wiremock::matchers::{method, path};
    use wiremock::{Mock, MockServer, ResponseTemplate};

    #[test]
    fn sse_replay_requires_monotonic_sequences() {
        let body = b"data: {\"protocol_version\":1,\"event_id\":\"e1\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\ndata: {\"protocol_version\":1,\"event_id\":\"e2\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"completed\",\"created_at\":\"now\",\"data\":{}}\n\n";
        assert!(parse_sse(body, "/assistant/turns/t/events", None).is_err());
    }

    #[test]
    fn sse_replay_accepts_goal1_cursor_and_rejects_wrong_protocol() {
        let body = b"id: t:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n";
        assert_eq!(
            parse_sse(body, "/assistant/turns/t/events", None)
                .unwrap()
                .len(),
            1
        );
        let wrong = b"id: t:00000001\ndata: {\"protocol_version\":2,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n";
        assert!(parse_sse(wrong, "/assistant/turns/t/events", None).is_err());
    }

    #[test]
    fn sse_replay_delivers_turn_status_and_skips_unknown_vocabulary() {
        let body = concat!(
            "id: t:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n",
            "id: t:00000002\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000002\",\"turn_id\":\"t\",\"sequence\":2,\"type\":\"clarification_submitted\",\"created_at\":\"now\",\"data\":{\"clarification_id\":\"c1\"}}\n\n",
            "id: t:00000003\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000003\",\"turn_id\":\"t\",\"sequence\":3,\"type\":\"turn_status\",\"created_at\":\"now\",\"data\":{\"phase\":\"building\",\"completed_steps\":1,\"total_steps\":2}}\n\n",
            "id: t:00000004\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000004\",\"turn_id\":\"t\",\"sequence\":4,\"type\":\"totally_new_event\",\"created_at\":\"now\",\"data\":{\"must_not_cross\":\"transport\"}}\n\n",
            "id: t:00000005\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000005\",\"turn_id\":\"t\",\"sequence\":5,\"type\":\"failed\",\"created_at\":\"now\",\"data\":{\"code\":\"verification_not_run\"}}\n\n",
        );

        let events = parse_sse(body.as_bytes(), "/assistant/turns/t/events", None)
            .expect("known frames around future vocabulary must survive");
        assert_eq!(
            events
                .iter()
                .map(|event| event.event_type.as_str())
                .collect::<Vec<_>>(),
            [
                "accepted",
                "clarification_submitted",
                "turn_status",
                "failed"
            ]
        );
        assert_eq!(events.last().map(|event| event.sequence), Some(5));
    }

    #[test]
    fn skipped_unknown_vocabulary_still_enforces_cursor_turn_and_sequence() {
        let wrong_cursor = b"id: t:00000009\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"totally_new_event\",\"created_at\":\"now\",\"data\":{}}\n\n";
        let error = parse_sse(wrong_cursor, "/assistant/turns/t/events", None)
            .expect_err("unknown vocabulary must not bypass cursor validation");
        assert!(error.to_string().contains("cursor mismatch"));

        let wrong_turn = b"id: other:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"other:00000001\",\"turn_id\":\"other\",\"sequence\":1,\"type\":\"totally_new_event\",\"created_at\":\"now\",\"data\":{}}\n\n";
        let error = parse_sse(wrong_turn, "/assistant/turns/t/events", None)
            .expect_err("unknown vocabulary must not bypass turn validation");
        assert!(error.to_string().contains("turn mismatch"));

        let duplicate_after_unknown = concat!(
            "id: t:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"totally_new_event\",\"created_at\":\"now\",\"data\":{}}\n\n",
            "id: t:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"failed\",\"created_at\":\"now\",\"data\":{}}\n\n",
        );
        let error = parse_sse(
            duplicate_after_unknown.as_bytes(),
            "/assistant/turns/t/events",
            None,
        )
        .expect_err("skipped vocabulary must still advance sequence state");
        assert!(error.to_string().contains("next bounded sequence"));
    }

    #[test]
    fn sse_replay_rejects_zero_gaps_and_out_of_range_sequences() {
        let zero = b"id: t:00000000\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000000\",\"turn_id\":\"t\",\"sequence\":0,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n";
        let error = parse_sse(zero, "/assistant/turns/t/events", None)
            .expect_err("sequence zero must fail closed");
        assert!(error.to_string().contains("next bounded sequence"));

        let gap = concat!(
            "id: t:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n",
            "id: t:00000003\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000003\",\"turn_id\":\"t\",\"sequence\":3,\"type\":\"failed\",\"created_at\":\"now\",\"data\":{}}\n\n",
        );
        let error = parse_sse(gap.as_bytes(), "/assistant/turns/t/events", None)
            .expect_err("a missing known or unknown frame must fail closed");
        assert!(error.to_string().contains("next bounded sequence"));

        let out_of_range = format!(
            "id: t:{sequence:08}\ndata: {{\"protocol_version\":1,\"event_id\":\"t:{sequence:08}\",\"turn_id\":\"t\",\"sequence\":{sequence},\"type\":\"failed\",\"created_at\":\"now\",\"data\":{{}}}}\n\n",
            sequence = MAX_EVENTS_PER_REPLAY as u64 + 1,
        );
        let error = parse_sse(
            out_of_range.as_bytes(),
            "/assistant/turns/t/events",
            Some(MAX_EVENTS_PER_REPLAY as u64),
        )
        .expect_err("a sequence beyond the server turn bound must fail closed");
        assert!(error.to_string().contains("next bounded sequence"));
    }

    #[test]
    fn incremental_parser_enforces_cursor_and_frame_bounds() {
        let path = "/assistant/turns/t/events";
        let stale = b"id: t:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n";
        let mut parser = AssistantSseParser::new(path, Some(1));
        let mut completed = None;
        for &byte in stale {
            match parser.push(byte) {
                Ok(Some(AssistantSseItem::Frame(frame))) => {
                    completed = Some(Ok(frame));
                    break;
                }
                Ok(Some(AssistantSseItem::Skipped { .. })) => {
                    panic!("known stale fixture was unexpectedly skipped");
                }
                Ok(None) => {}
                Err(error) => {
                    completed = Some(Err(error));
                    break;
                }
            }
        }
        let error = completed
            .expect("stale frame should complete")
            .expect_err("replayed cursor must be rejected");
        assert!(error.to_string().contains("next bounded sequence"));

        let mut parser = AssistantSseParser::new(path, None);
        let mut oversized = None;
        for _ in 0..=(MAX_EVENT_FRAME_BYTES + MAX_SSE_FRAME_OVERHEAD_BYTES) {
            if let Err(error) = parser.push(b'x') {
                oversized = Some(error);
                break;
            }
        }
        assert!(matches!(
            oversized,
            Some(ClientError::ResponseTooLarge { .. })
        ));
    }

    #[tokio::test]
    async fn long_lived_sse_delivers_accepted_before_terminal() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind fixture server");
        let address = listener.local_addr().expect("fixture address");
        let server = thread::spawn(move || {
            let (mut socket, _) = listener.accept().expect("accept fixture request");
            let mut request = [0_u8; 4_096];
            let bytes = socket.read(&mut request).expect("read fixture request");
            assert!(String::from_utf8_lossy(&request[..bytes])
                .starts_with("GET /assistant/turns/t/events HTTP/1.1"));
            socket
                .write_all(
                    b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close\r\n\r\n",
                )
                .expect("write fixture headers");
            socket
                .write_all(b"id: t:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000001\",\"turn_id\":\"t\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n")
                .expect("write accepted frame");
            socket.flush().expect("flush accepted frame");
            thread::sleep(Duration::from_millis(750));
            socket
                .write_all(b"id: t:00000002\ndata: {\"protocol_version\":1,\"event_id\":\"t:00000002\",\"turn_id\":\"t\",\"sequence\":2,\"type\":\"completed\",\"created_at\":\"now\",\"data\":{}}\n\n")
                .expect("write terminal frame");
            socket.flush().expect("flush terminal frame");
        });
        let client = LatticeClient::with_config(
            format!("http://{address}"),
            crate::client::ClientConfig {
                // An ordinary request with this policy would time out before
                // the terminal frame. SSE disables only that total timeout.
                request_timeout: Duration::from_millis(100),
                ..crate::client::ClientConfig::default()
            },
        )
        .expect("construct fixture client");
        let (sender, mut frames) = mpsc::channel(1);
        let streaming =
            tokio::spawn(async move { client.stream_assistant_events("t", None, sender).await });

        let accepted = tokio::time::timeout(Duration::from_millis(500), frames.recv())
            .await
            .expect("accepted frame must arrive before terminal delay")
            .expect("accepted frame");
        assert_eq!(accepted.sequence, 1);
        assert_eq!(accepted.event_type, "accepted");
        let completed = tokio::time::timeout(Duration::from_secs(2), frames.recv())
            .await
            .expect("terminal frame timeout")
            .expect("terminal frame");
        assert_eq!(completed.sequence, 2);
        assert_eq!(completed.event_type, "completed");
        streaming
            .await
            .expect("stream task join")
            .expect("stream result");
        server.join().expect("fixture server join");
    }

    #[tokio::test]
    async fn skip_observer_reports_bounded_cursor_metadata_without_a_frame() {
        let server = MockServer::start().await;
        let event_type = "x".repeat(MAX_EVENT_TYPE_DIAGNOSTIC_CHARS + 16);
        let event = serde_json::json!({
            "protocol_version": 1,
            "event_id": "t:00000001",
            "turn_id": "t",
            "sequence": 1,
            "type": event_type,
            "created_at": "now",
            "data": {"must_not_cross": "transport"},
        });
        Mock::given(method("GET"))
            .and(path("/assistant/turns/t/events"))
            .respond_with(ResponseTemplate::new(200).set_body_raw(
                format!("id: t:00000001\ndata: {event}\n\n"),
                "text/event-stream",
            ))
            .expect(1)
            .mount(&server)
            .await;
        let client = LatticeClient::new(server.uri()).expect("construct fixture client");
        let (sender, mut frames) = mpsc::channel(1);
        let mut skipped = Vec::new();

        client
            .stream_assistant_events_observing_skips("t", None, sender, |sequence, event_type| {
                skipped.push((sequence, event_type));
            })
            .await
            .expect("unknown vocabulary must not fail the stream");

        assert!(frames.try_recv().is_err());
        assert_eq!(
            skipped,
            [(
                1,
                format!("{}...", "x".repeat(MAX_EVENT_TYPE_DIAGNOSTIC_CHARS))
            )]
        );
        server.verify().await;
    }

    #[tokio::test]
    async fn event_stream_rejects_successful_non_sse_content_type() {
        let server = MockServer::start().await;
        Mock::given(method("GET"))
            .and(path("/assistant/turns/t/events"))
            .respond_with(
                ResponseTemplate::new(200)
                    .insert_header("content-type", "application/json")
                    .set_body_string("{}"),
            )
            .expect(1)
            .mount(&server)
            .await;
        let client = LatticeClient::new(server.uri()).expect("construct fixture client");
        let (sender, _frames) = mpsc::channel(1);
        let error = client
            .stream_assistant_events("t", None, sender)
            .await
            .expect_err("non-SSE success must fail closed");
        assert!(matches!(error, ClientError::Decode { .. }));
        assert!(error.to_string().contains("text/event-stream"));
        server.verify().await;
    }

    #[test]
    fn artifact_hash_uses_fixed_sha256_vectors() {
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    #[tokio::test]
    async fn assistant_artifact_download_uses_exact_same_origin_route_and_bindings() {
        let server = MockServer::start().await;
        let bytes = b"solid verified\nendsolid verified\n";
        let digest = sha256_hex(bytes);
        let route = format!("/assistant/turns/turn-1/artifacts/artifact-1/sha256/{digest}");
        Mock::given(method("GET"))
            .and(path(route))
            .respond_with(
                ResponseTemplate::new(200)
                    .insert_header("content-type", "model/stl")
                    .insert_header("etag", format!("\"sha256-{digest}\""))
                    .insert_header("x-lattice-artifact-generation", "generation-1")
                    .set_body_bytes(bytes),
            )
            .expect(1)
            .mount(&server)
            .await;
        let client = LatticeClient::new(server.uri()).expect("construct fixture client");
        let metadata = serde_json::json!({
            "artifact_id":"artifact-1","kind":"stl","media_type":"model/stl",
            "sha256":digest,"size_bytes":bytes.len(),"generation":"generation-1",
            "download_endpoint":format!(
                "assistant/turns/turn-1/artifacts/artifact-1/sha256/{digest}"
            )
        });
        let downloaded = client
            .assistant_artifact_bytes("turn-1", &metadata)
            .await
            .expect("download exact assistant artifact");
        assert_eq!(downloaded, bytes);
        server.verify().await;
    }

    #[tokio::test]
    async fn assistant_artifact_download_rejects_endpoint_or_integrity_mismatch() {
        let server = MockServer::start().await;
        let bytes = b"solid verified\nendsolid verified\n";
        let digest = sha256_hex(bytes);
        let client = LatticeClient::new(server.uri()).expect("construct fixture client");
        let unsafe_metadata = serde_json::json!({
            "artifact_id":"artifact-1","kind":"stl","media_type":"model/stl",
            "sha256":digest,"size_bytes":bytes.len(),"generation":"generation-1",
            "download_endpoint":"https://example.invalid/stolen"
        });
        let endpoint_error = client
            .assistant_artifact_bytes("turn-1", &unsafe_metadata)
            .await
            .expect_err("remote endpoint must be rejected before transport");
        assert!(matches!(
            endpoint_error,
            ClientError::InvalidConfiguration(_)
        ));

        Mock::given(method("GET"))
            .and(path(format!(
                "/assistant/turns/turn-1/artifacts/artifact-1/sha256/{digest}"
            )))
            .respond_with(
                ResponseTemplate::new(200)
                    .insert_header("content-type", "model/stl")
                    .insert_header("etag", "\"sha256-deadbeef\"")
                    .insert_header("x-lattice-artifact-generation", "generation-1")
                    .set_body_bytes(bytes),
            )
            .expect(1)
            .mount(&server)
            .await;
        let metadata = serde_json::json!({
            "artifact_id":"artifact-1","kind":"stl","media_type":"model/stl",
            "sha256":digest,"size_bytes":bytes.len(),"generation":"generation-1",
            "download_endpoint":format!(
                "assistant/turns/turn-1/artifacts/artifact-1/sha256/{digest}"
            )
        });
        let integrity_error = client
            .assistant_artifact_bytes("turn-1", &metadata)
            .await
            .expect_err("mismatched ETag must fail closed");
        assert!(matches!(integrity_error, ClientError::Decode { .. }));
        server.verify().await;
    }

    fn status_fixture(overrides: Value) -> Value {
        let mut status = serde_json::json!({
            "protocol_version": 1,
            "turn_id": "turn-1",
            "status": "accepted",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "workspace_id": "workspace-1",
            "conversation_id": "conversation-1",
            "mode": "autopilot",
            "allow_web_search": false,
            "attachments": [],
            "parent_generation": null,
            "parent_version": null,
            "latest_sequence": 1,
            "latest_event_id": "turn-1:00000001"
        });
        if let (Some(base), Some(extra)) = (status.as_object_mut(), overrides.as_object()) {
            for (key, value) in extra {
                base.insert(key.clone(), value.clone());
            }
        }
        status
    }

    fn turn_request() -> AssistantTurnRequest {
        AssistantTurnRequest {
            protocol_version: ASSISTANT_PROTOCOL_VERSION,
            idempotency_key: "idem-key-1".into(),
            workspace_id: Some("workspace-1".into()),
            project_id: None,
            conversation_id: "conversation-1".into(),
            message: "hello".into(),
            mode: AssistantMode::Autopilot,
            attachments: Vec::new(),
            allow_web_search: false,
            engineering_settings: None,
            parent_generation: None,
            parent_version: None,
        }
    }

    async fn start_with_status(status: Value) -> Result<AssistantTurnStatus, ClientError> {
        let server = MockServer::start().await;
        Mock::given(method("POST"))
            .and(path("/assistant/turns"))
            .respond_with(ResponseTemplate::new(202).set_body_json(status))
            .expect(1)
            .mount(&server)
            .await;
        let result = LatticeClient::new(server.uri())
            .expect("client")
            .assistant_start_turn(&turn_request())
            .await;
        server.verify().await;
        result
    }

    #[tokio::test]
    async fn malformed_turn_status_protocol_is_rejected() {
        let error = start_with_status(status_fixture(serde_json::json!({"protocol_version": 2})))
            .await
            .expect_err("wrong protocol must fail closed");
        assert!(error.to_string().contains("protocol_version"));
    }

    #[tokio::test]
    async fn malformed_turn_status_identity_and_cursor_are_rejected() {
        for (override_value, expected) in [
            (serde_json::json!({"turn_id": ""}), "invalid turn_id"),
            (
                serde_json::json!({"turn_id": "turn/unsafe"}),
                "invalid turn_id",
            ),
            (
                serde_json::json!({"conversation_id": "other"}),
                "conversation_id",
            ),
            (serde_json::json!({"workspace_id": "other"}), "workspace_id"),
            (
                serde_json::json!({"latest_event_id": "turn-1:00000002"}),
                "latest_event_id",
            ),
        ] {
            let error = start_with_status(status_fixture(override_value))
                .await
                .expect_err("malformed status must fail closed");
            assert!(error.to_string().contains(expected), "{error}");
        }
    }

    #[tokio::test]
    async fn valid_turn_status_is_accepted() {
        let status = start_with_status(status_fixture(serde_json::json!({})))
            .await
            .expect("valid status");
        assert_eq!(status.turn_id, "turn-1");
    }

    #[tokio::test]
    async fn capabilities_protocol_is_required_and_exact() {
        for body in [
            serde_json::json!({"assistant": {"available": false}}),
            serde_json::json!({"protocol_version": "1"}),
            serde_json::json!({"protocol_version": 2}),
        ] {
            let server = MockServer::start().await;
            Mock::given(method("GET"))
                .and(path("/assistant/capabilities"))
                .respond_with(ResponseTemplate::new(200).set_body_json(body))
                .expect(1)
                .mount(&server)
                .await;
            let error = LatticeClient::new(server.uri())
                .expect("client")
                .assistant_capabilities_typed()
                .await
                .expect_err("invalid capability protocol must fail closed");
            assert!(error.to_string().contains("protocol"));
            server.verify().await;
        }
    }

    #[tokio::test]
    async fn generated_cad_capability_is_typed_and_preserves_public_extensions() {
        let server = MockServer::start().await;
        Mock::given(method("GET"))
            .and(path("/assistant/capabilities"))
            .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!({
                "protocol_version": ASSISTANT_PROTOCOL_VERSION,
                "assistant": {
                    "available": true,
                    "modes": ["autopilot"],
                    "future_assistant_flag": {"mode": "future"},
                    "generated_cad": {
                        "available": true,
                        "configured": true,
                        "containment_available": true,
                        "reason_code": null,
                        "scope": "project_local_generated_engineering_code",
                        "standard_fallback": true,
                        "experimental": false,
                        "opt_in_prefix": null,
                        "future_execution_class": "isolated-v2"
                    }
                },
                "research": {
                    "search": false,
                    "read": false,
                    "future_research_flag": true
                },
                "future_top_level": {"contract": 2}
            })))
            .expect(1)
            .mount(&server)
            .await;

        let capabilities = LatticeClient::new(server.uri())
            .expect("client")
            .assistant_capabilities_typed()
            .await
            .expect("typed capabilities");
        let generated_cad = capabilities
            .assistant
            .generated_cad
            .as_ref()
            .expect("generated CAD capability");
        assert!(generated_cad.available);
        assert!(generated_cad.configured);
        assert!(generated_cad.containment_available);
        assert!(generated_cad.standard_fallback);
        assert_eq!(
            generated_cad.scope,
            "project_local_generated_engineering_code"
        );
        assert_eq!(generated_cad.extra["future_execution_class"], "isolated-v2");
        assert!(capabilities
            .assistant
            .extra
            .contains_key("future_assistant_flag"));
        assert!(capabilities
            .research
            .extra
            .contains_key("future_research_flag"));
        assert!(capabilities.extra.contains_key("future_top_level"));

        let encoded = serde_json::to_value(capabilities).expect("serialize capabilities");
        assert_eq!(
            encoded["assistant"]["generated_cad"]["future_execution_class"],
            "isolated-v2"
        );
        assert_eq!(encoded["future_top_level"]["contract"], 2);
        server.verify().await;
    }

    #[tokio::test]
    async fn malformed_generated_cad_capability_fails_closed() {
        let malformed = [
            serde_json::json!({
                "available": "yes",
                "configured": true,
                "containment_available": true,
                "scope": "project_local_generated_engineering_code",
                "standard_fallback": true
            }),
            serde_json::json!({
                "available": true,
                "configured": false,
                "containment_available": true,
                "reason_code": null,
                "scope": "project_local_generated_engineering_code",
                "standard_fallback": true
            }),
            serde_json::json!({
                "available": false,
                "configured": false,
                "containment_available": false,
                "reason_code": "unavailable",
                "scope": "",
                "standard_fallback": true
            }),
            serde_json::json!({
                "available": false,
                "configured": false,
                "containment_available": false,
                "reason_code": "unavailable",
                "scope": "project_local_generated_engineering_code",
                "standard_fallback": true,
                "experimental": true,
                "opt_in_prefix": "/cad"
            }),
        ];
        for generated_cad in malformed {
            let server = MockServer::start().await;
            Mock::given(method("GET"))
                .and(path("/assistant/capabilities"))
                .respond_with(ResponseTemplate::new(200).set_body_json(serde_json::json!({
                    "protocol_version": ASSISTANT_PROTOCOL_VERSION,
                    "assistant": {
                        "available": true,
                        "generated_cad": generated_cad
                    }
                })))
                .expect(1)
                .mount(&server)
                .await;
            let error = LatticeClient::new(server.uri())
                .expect("client")
                .assistant_capabilities_typed()
                .await
                .expect_err("malformed generated CAD must fail closed");
            assert!(
                error.to_string().contains("generated") || error.to_string().contains("boolean"),
                "{error}"
            );
            server.verify().await;
        }
    }

    #[test]
    fn turn_validation_enforces_http_version_and_message_bound() {
        let request = AssistantTurnRequest {
            protocol_version: 2,
            idempotency_key: "idem-key".into(),
            workspace_id: None,
            project_id: None,
            conversation_id: "c".into(),
            message: "hello".into(),
            mode: AssistantMode::Autopilot,
            attachments: Vec::new(),
            allow_web_search: false,
            engineering_settings: None,
            parent_generation: None,
            parent_version: None,
        };
        assert!(validate_turn_request(&request).is_err());
    }

    #[test]
    fn root_turn_serializes_explicit_null_ancestry() {
        let request = AssistantTurnRequest {
            protocol_version: ASSISTANT_PROTOCOL_VERSION,
            idempotency_key: "idem-key".into(),
            workspace_id: Some("workspace".into()),
            project_id: Some("project".into()),
            conversation_id: "conversation".into(),
            message: "make a bracket".into(),
            mode: AssistantMode::Autopilot,
            attachments: Vec::new(),
            allow_web_search: false,
            engineering_settings: None,
            parent_generation: None,
            parent_version: None,
        };
        let encoded = serde_json::to_value(request).unwrap();
        assert_eq!(encoded["parent_generation"], Value::Null);
        assert_eq!(encoded["parent_version"], Value::Null);
    }
}

fn validate_turn_request(request: &AssistantTurnRequest) -> Result<(), ClientError> {
    if request.protocol_version != ASSISTANT_PROTOCOL_VERSION {
        return Err(ClientError::InvalidConfiguration(format!(
            "unsupported assistant protocol version {}",
            request.protocol_version
        )));
    }
    for (value, label) in [
        (&request.idempotency_key, "idempotency_key"),
        (&request.conversation_id, "conversation_id"),
    ] {
        validate_id(value, label)?;
    }
    if request.idempotency_key.len() < 8 {
        return Err(ClientError::InvalidConfiguration(
            "invalid idempotency_key".into(),
        ));
    }
    if let Some(value) = &request.workspace_id {
        validate_id(value, "workspace_id")?;
    }
    if let Some(value) = &request.project_id {
        validate_id(value, "project_id")?;
    }
    if request.message.trim().is_empty() || request.message.len() > MAX_ASSISTANT_TEXT_BYTES {
        return Err(ClientError::InvalidConfiguration(
            "assistant message is empty or too large".into(),
        ));
    }
    if request.attachments.len() > MAX_ATTACHMENTS {
        return Err(ClientError::InvalidConfiguration(
            "too many assistant attachments".into(),
        ));
    }
    let mut total = 0usize;
    for attachment in &request.attachments {
        if attachment.attachment_id != attachment.sha256
            || attachment.sha256.len() != 64
            || !attachment
                .sha256
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            || attachment.size_bytes == 0
            || attachment.size_bytes > MAX_ATTACHMENT_BYTES
        {
            return Err(ClientError::InvalidConfiguration(
                "invalid assistant attachment reference".into(),
            ));
        }
        total = total.saturating_add(attachment.size_bytes);
        if attachment.display_filename.len() > 255
            || attachment.display_filename.contains(['/', '\\', '\0'])
        {
            return Err(ClientError::InvalidConfiguration(
                "unsafe attachment filename".into(),
            ));
        }
        if attachment.media_type.len() < 3
            || attachment.media_type.len() > 127
            || !attachment.media_type.contains('/')
            || attachment.kind.is_empty()
            || attachment.kind.len() > 64
        {
            return Err(ClientError::InvalidConfiguration(
                "invalid assistant attachment metadata".into(),
            ));
        }
    }
    if total > 32 * 1024 * 1024 {
        return Err(ClientError::InvalidConfiguration(
            "assistant attachment aggregate exceeds limit".into(),
        ));
    }
    Ok(())
}

fn validate_generated_cad_capability(
    capability: &GeneratedCadCapabilitySurface,
) -> Result<(), ClientError> {
    let invalid = |message: &str| ClientError::Decode {
        path: "/assistant/capabilities/assistant/generated_cad".into(),
        message: message.into(),
    };
    if capability.scope.is_empty() || capability.scope.chars().count() > 128 {
        return Err(invalid("generated CAD capability scope is invalid"));
    }
    if capability
        .reason_code
        .as_ref()
        .is_some_and(|value| value.is_empty() || value.chars().count() > 128)
    {
        return Err(invalid("generated CAD capability reason_code is invalid"));
    }
    if capability
        .opt_in_prefix
        .as_ref()
        .is_some_and(|value| value.is_empty() || value.len() > 128)
    {
        return Err(invalid("generated CAD capability opt_in_prefix is invalid"));
    }
    if capability.available
        && (!capability.configured
            || !capability.containment_available
            || capability.reason_code.is_some())
    {
        return Err(invalid(
            "available generated CAD capability lacks configuration or containment",
        ));
    }
    if capability.standard_fallback
        && (capability.experimental || capability.opt_in_prefix.is_some())
    {
        return Err(invalid(
            "standard generated CAD fallback conflicts with experimental opt-in",
        ));
    }
    Ok(())
}

fn validate_turn_status(
    status: &AssistantTurnStatus,
    expected_turn_id: Option<&str>,
    expected_conversation_id: Option<&str>,
    expected_workspace_id: Option<&str>,
) -> Result<(), ClientError> {
    if status.protocol_version != ASSISTANT_PROTOCOL_VERSION {
        return Err(ClientError::Decode {
            path: "/assistant/turns".into(),
            message: format!(
                "assistant turn status protocol_version must be {ASSISTANT_PROTOCOL_VERSION}"
            ),
        });
    }
    validate_path_identifier(&status.turn_id, "turn_id")?;
    if expected_turn_id.is_some_and(|expected| expected != status.turn_id) {
        return Err(ClientError::Decode {
            path: "/assistant/turns".into(),
            message: "assistant turn status turn_id does not match request".into(),
        });
    }
    if expected_conversation_id.is_some_and(|expected| expected != status.conversation_id) {
        return Err(ClientError::Decode {
            path: "/assistant/turns".into(),
            message: "assistant turn status conversation_id does not match request".into(),
        });
    }
    if expected_workspace_id
        .is_some_and(|expected| status.workspace_id.as_deref() != Some(expected))
    {
        return Err(ClientError::Decode {
            path: "/assistant/turns".into(),
            message: "assistant turn status workspace_id does not match request".into(),
        });
    }
    let expected_event_id = format!("{}:{:08}", status.turn_id, status.latest_sequence);
    if status.latest_event_id != expected_event_id {
        return Err(ClientError::Decode {
            path: "/assistant/turns".into(),
            message: "assistant turn status latest_event_id does not match latest_sequence".into(),
        });
    }
    Ok(())
}

fn validate_id(value: &str, label: &str) -> Result<(), ClientError> {
    if value.is_empty() || value.len() > MAX_TURN_ID_BYTES || value.chars().any(char::is_control) {
        return Err(ClientError::InvalidConfiguration(format!(
            "invalid {label}"
        )));
    }
    Ok(())
}

fn validate_path_identifier(value: &str, label: &str) -> Result<(), ClientError> {
    let valid = !value.is_empty()
        && value.len() <= MAX_TURN_ID_BYTES
        && value.as_bytes()[0].is_ascii_alphanumeric()
        && value.bytes().all(|byte| {
            byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.' | b':' | b'@' | b'+' | b'-')
        });
    if valid {
        Ok(())
    } else {
        Err(ClientError::InvalidConfiguration(format!(
            "invalid {label}"
        )))
    }
}

fn is_lower_sha256(value: &str) -> bool {
    value.len() == 64
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || matches!(byte, b'a'..=b'f'))
}

// Artifact digests use the audited SHA-256 implementation already required by
// the native TLS stack. Fixed vectors and wire-level integrity tests below
// keep this boundary deterministic.
fn sha256_hex(input: &[u8]) -> String {
    ring::digest::digest(&ring::digest::SHA256, input)
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn stream_transport_error(error: reqwest::Error, path: &str) -> ClientError {
    if error.is_timeout() {
        ClientError::Timeout {
            method: Method::GET.to_string(),
            path: path.to_owned(),
        }
    } else {
        ClientError::Transport {
            kind: if error.is_connect() {
                TransportKind::Connect
            } else {
                TransportKind::Request
            },
            method: Method::GET.to_string(),
            path: path.to_owned(),
            message: error.to_string(),
        }
    }
}

fn assistant_cursor_sequence(turn_id: &str, cursor: &str) -> Result<u64, ClientError> {
    let numeric =
        !cursor.is_empty() && cursor.len() <= 8 && cursor.bytes().all(|byte| byte.is_ascii_digit());
    let sequence_text = if numeric {
        cursor
    } else {
        let prefix = format!("{turn_id}:");
        cursor
            .strip_prefix(&prefix)
            .filter(|suffix| suffix.len() == 8 && suffix.bytes().all(|byte| byte.is_ascii_digit()))
            .ok_or_else(|| {
                ClientError::InvalidConfiguration("invalid assistant replay cursor".into())
            })?
    };
    let sequence = sequence_text
        .parse::<u64>()
        .map_err(|_| ClientError::InvalidConfiguration("invalid assistant replay cursor".into()))?;
    if sequence > MAX_EVENTS_PER_REPLAY as u64 {
        return Err(ClientError::InvalidConfiguration(
            "invalid assistant replay cursor".into(),
        ));
    }
    Ok(sequence)
}

fn parse_sse(
    bytes: &[u8],
    path: &str,
    after: Option<u64>,
) -> Result<Vec<AssistantEventFrame>, ClientError> {
    let mut events = Vec::new();
    let mut parser = AssistantSseParser::new(path, after);
    for &byte in bytes {
        if let Some(AssistantSseItem::Frame(event)) = parser.push(byte)? {
            events.push(event);
        }
    }
    if let Some(AssistantSseItem::Frame(event)) = parser.finish()? {
        events.push(event);
    }
    Ok(events)
}

enum AssistantSseItem {
    Frame(AssistantEventFrame),
    Skipped { sequence: u64, event_type: String },
}

struct AssistantSseParser {
    path: String,
    expected_turn: String,
    frame: Vec<u8>,
    last_sequence: Option<u64>,
    event_count: usize,
}

fn is_known_assistant_event_type(event_type: &str) -> bool {
    NATIVE_ASSISTANT_EVENT_TYPES.contains(&event_type)
}

fn diagnose_skipped_assistant_event(event_type: &str, sequence: u64) -> String {
    let mut characters = event_type.chars().flat_map(char::escape_default);
    let bounded_type = characters
        .by_ref()
        .take(MAX_EVENT_TYPE_DIAGNOSTIC_CHARS)
        .collect::<String>();
    let suffix = if characters.next().is_some() {
        "..."
    } else {
        ""
    };
    eprintln!(
        "lattice-core: skipped unknown assistant event type \"{bounded_type}{suffix}\" at sequence {sequence}"
    );
    format!("{bounded_type}{suffix}")
}

impl AssistantSseParser {
    fn new(path: &str, after: Option<u64>) -> Self {
        Self {
            path: path.to_owned(),
            expected_turn: path.split('/').rev().nth(1).unwrap_or_default().to_owned(),
            frame: Vec::new(),
            last_sequence: after,
            event_count: 0,
        }
    }

    fn push(&mut self, byte: u8) -> Result<Option<AssistantSseItem>, ClientError> {
        self.frame.push(byte);
        if self.frame.ends_with(b"\r\n\r\n") {
            self.frame.truncate(self.frame.len() - 4);
            return self.flush();
        }
        if self.frame.ends_with(b"\n\n") || self.frame.ends_with(b"\r\r") {
            self.frame.truncate(self.frame.len() - 2);
            return self.flush();
        }
        if self.frame.len() > MAX_EVENT_FRAME_BYTES + MAX_SSE_FRAME_OVERHEAD_BYTES {
            return Err(ClientError::ResponseTooLarge {
                path: self.path.clone(),
                limit_bytes: MAX_EVENT_FRAME_BYTES,
            });
        }
        Ok(None)
    }

    fn finish(&mut self) -> Result<Option<AssistantSseItem>, ClientError> {
        self.flush()
    }

    fn flush(&mut self) -> Result<Option<AssistantSseItem>, ClientError> {
        if self.frame.is_empty() {
            return Ok(None);
        }
        let frame = std::mem::take(&mut self.frame);
        let text = std::str::from_utf8(&frame).map_err(|error| ClientError::Decode {
            path: self.path.clone(),
            message: error.to_string(),
        })?;
        let mut data = String::new();
        let mut cursor = None::<String>;
        for line in text.lines() {
            if let Some(value) = line.strip_prefix("id:") {
                cursor = Some(value.trim().to_owned());
            } else if let Some(value) = line.strip_prefix("data:") {
                if !data.is_empty() {
                    data.push('\n');
                }
                data.push_str(value.strip_prefix(' ').unwrap_or(value));
            }
        }
        // SSE comments and keep-alive fields intentionally carry no data.
        if data.is_empty() {
            return Ok(None);
        }
        if data.len() > MAX_EVENT_FRAME_BYTES {
            return Err(ClientError::ResponseTooLarge {
                path: self.path.clone(),
                limit_bytes: MAX_EVENT_FRAME_BYTES,
            });
        }
        let event: AssistantEventFrame =
            serde_json::from_str(&data).map_err(|error| ClientError::Decode {
                path: self.path.clone(),
                message: error.to_string(),
            })?;
        if event.protocol_version != ASSISTANT_PROTOCOL_VERSION
            || event.turn_id != self.expected_turn
        {
            return Err(ClientError::Decode {
                path: self.path.clone(),
                message: "assistant event protocol or turn mismatch".into(),
            });
        }
        let expected_id = format!("{}:{:08}", event.turn_id, event.sequence);
        if event.event_id != expected_id || cursor.as_deref().is_some_and(|id| id != event.event_id)
        {
            return Err(ClientError::Decode {
                path: self.path.clone(),
                message: "assistant event cursor mismatch".into(),
            });
        }
        let expected_sequence =
            self.last_sequence
                .unwrap_or(0)
                .checked_add(1)
                .ok_or_else(|| ClientError::Decode {
                    path: self.path.clone(),
                    message: "assistant event sequence exceeds the replay contract".into(),
                })?;
        if event.sequence != expected_sequence || event.sequence > MAX_EVENTS_PER_REPLAY as u64 {
            return Err(ClientError::Decode {
                path: self.path.clone(),
                message: "assistant event sequence is not the next bounded sequence".into(),
            });
        }
        self.event_count = self.event_count.saturating_add(1);
        if self.event_count > MAX_EVENTS_PER_REPLAY {
            return Err(ClientError::ResponseTooLarge {
                path: self.path.clone(),
                limit_bytes: MAX_EVENTS_PER_REPLAY,
            });
        }
        self.last_sequence = Some(event.sequence);
        if is_known_assistant_event_type(&event.event_type) {
            Ok(Some(AssistantSseItem::Frame(event)))
        } else {
            let event_type = diagnose_skipped_assistant_event(&event.event_type, event.sequence);
            Ok(Some(AssistantSseItem::Skipped {
                sequence: event.sequence,
                event_type,
            }))
        }
    }
}

// Narrow wrappers keep the existing client helpers private while allowing this additive module
// to share their bounded transport and URL validation.
impl LatticeClient {
    async fn get_json_public<T: serde::de::DeserializeOwned>(
        &self,
        segments: &[&str],
    ) -> Result<T, ClientError> {
        self.get_json(segments).await
    }
    async fn post_json_public<B: Serialize + ?Sized, T: serde::de::DeserializeOwned>(
        &self,
        segments: &[&str],
        body: &B,
    ) -> Result<T, ClientError> {
        self.post_json(segments, body).await
    }
    fn endpoint_public(&self, segments: &[&str]) -> Result<Url, ClientError> {
        self.endpoint(segments)
    }
    fn http_public(&self) -> &reqwest::Client {
        &self.http
    }
    fn streaming_http_public(&self) -> &reqwest::Client {
        &self.streaming_http
    }
    async fn send_public(
        &self,
        request: reqwest::RequestBuilder,
        method: Method,
        path: &str,
    ) -> Result<reqwest::Response, ClientError> {
        self.send(request, method, path).await
    }
    async fn successful_bytes_public(
        &self,
        response: reqwest::Response,
        path: &str,
        limit: usize,
        method: Method,
    ) -> Result<Vec<u8>, ClientError> {
        self.successful_bytes(response, path, limit, method).await
    }
    async fn decode_json_public<T: serde::de::DeserializeOwned>(
        &self,
        response: reqwest::Response,
        path: &str,
        method: Method,
    ) -> Result<T, ClientError> {
        self.decode_json(response, path, method).await
    }
}
