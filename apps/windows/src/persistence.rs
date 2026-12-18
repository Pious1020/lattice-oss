use std::collections::BTreeSet;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};

use ring::digest::{SHA256, digest};
use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::model::{AppState, ConnectionState, PendingState, ResourceState};
use crate::validation::{
    MAX_ACTIVITY_ITEMS, MAX_ASSISTANT_ARTIFACT_BYTES, MAX_ASSISTANT_ARTIFACTS,
    MAX_ATTACHMENT_BATCH_BYTES, MAX_ATTACHMENT_BYTES, MAX_ATTACHMENTS, MAX_PROJECT_BYTES,
    MAX_PROJECT_RUNS, MAX_RECENT_PROJECTS, MAX_TRANSCRIPT_MESSAGES, is_lower_sha256,
    validate_base_url,
};

pub const PROJECT_SCHEMA: &str = "lattice.windows-project/v1";
pub const PROJECT_EXTENSION: &str = "latticewin";

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ProjectEnvelope {
    schema: String,
    state: AppState,
}

#[derive(Debug, thiserror::Error)]
pub enum ProjectError {
    #[error("project path must use the .latticewin extension")]
    WrongExtension,
    #[error("project file is empty")]
    Empty,
    #[error("project file exceeds the {MAX_PROJECT_BYTES} byte limit")]
    TooLarge,
    #[error("project file could not be read")]
    Read(#[source] std::io::Error),
    #[error("project file could not be decoded")]
    Decode(#[source] serde_json::Error),
    #[error("project schema is unsupported: {0}")]
    UnsupportedSchema(String),
    #[error("project state is invalid: {0}")]
    Invalid(String),
    #[error("project file could not be encoded")]
    Encode(#[source] serde_json::Error),
    #[error("project file could not be saved atomically")]
    Write(#[source] std::io::Error),
}

pub fn load_project(path: &Path) -> Result<AppState, ProjectError> {
    validate_extension(path)?;
    let file = File::open(path).map_err(ProjectError::Read)?;
    let metadata = file.metadata().map_err(ProjectError::Read)?;
    if metadata.len() == 0 {
        return Err(ProjectError::Empty);
    }
    if metadata.len() > MAX_PROJECT_BYTES {
        return Err(ProjectError::TooLarge);
    }
    let take_limit = MAX_PROJECT_BYTES.saturating_add(1);
    let mut bytes = Vec::with_capacity(usize::try_from(metadata.len()).unwrap_or(0));
    file.take(take_limit)
        .read_to_end(&mut bytes)
        .map_err(ProjectError::Read)?;
    if bytes.len() as u64 > MAX_PROJECT_BYTES {
        return Err(ProjectError::TooLarge);
    }
    let envelope: ProjectEnvelope = serde_json::from_slice(&bytes).map_err(ProjectError::Decode)?;
    if envelope.schema != PROJECT_SCHEMA {
        return Err(ProjectError::UnsupportedSchema(envelope.schema));
    }
    validate_loaded_state(envelope.state, path)
}

pub fn save_project(path: &Path, state: &AppState) -> Result<(), ProjectError> {
    validate_extension(path)?;
    let parent = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent).map_err(ProjectError::Write)?;
    let envelope = ProjectEnvelope {
        schema: PROJECT_SCHEMA.to_owned(),
        state: state_for_persistence(state, path),
    };
    let bytes = serde_json::to_vec_pretty(&envelope).map_err(ProjectError::Encode)?;
    if bytes.is_empty() {
        return Err(ProjectError::Empty);
    }
    if bytes.len() as u64 > MAX_PROJECT_BYTES {
        return Err(ProjectError::TooLarge);
    }
    let file_name = path
        .file_name()
        .and_then(|value| value.to_str())
        .ok_or(ProjectError::WrongExtension)?;
    let temp_path = parent.join(format!(".{file_name}.{}.tmp", Uuid::new_v4()));
    let result = write_then_replace(&temp_path, path, &bytes);
    if result.is_err() {
        let _ = fs::remove_file(&temp_path);
    }
    result.map_err(ProjectError::Write)
}

pub fn write_atomic_bytes(path: &Path, bytes: &[u8]) -> std::io::Result<()> {
    if bytes.is_empty() || path.file_name().is_none() {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidInput,
            "atomic output requires a non-empty file payload and destination filename",
        ));
    }
    let parent = path
        .parent()
        .filter(|parent| !parent.as_os_str().is_empty())
        .unwrap_or_else(|| Path::new("."));
    fs::create_dir_all(parent)?;
    let file_name = path
        .file_name()
        .and_then(|name| name.to_str())
        .ok_or_else(|| {
            std::io::Error::new(
                std::io::ErrorKind::InvalidInput,
                "invalid destination filename",
            )
        })?;
    let temporary = parent.join(format!(".{file_name}.{}.tmp", Uuid::new_v4()));
    let result = write_then_replace(&temporary, path, bytes);
    if result.is_err() {
        let _ = fs::remove_file(&temporary);
    }
    result
}

pub(crate) fn state_for_persistence(state: &AppState, path: &Path) -> AppState {
    let mut persisted = state.clone();
    persisted.project.manifest_path = Some(path.to_path_buf());
    persisted.project.runs.retain(|run| {
        !run.submission_id.as_ref().is_some_and(|submission_id| {
            run.run_id == format!("pending-{}", submission_id.as_str())
        })
    });
    if persisted
        .project
        .selected_run_id
        .as_ref()
        .is_some_and(|selected| {
            !persisted
                .project
                .runs
                .iter()
                .any(|run| &run.run_id == selected)
        })
    {
        persisted.project.selected_run_id = None;
        persisted.selection = Default::default();
        persisted.evidence = Default::default();
    }
    persisted.connection = ConnectionState::Idle;
    persisted.forge.active_submission = None;
    persisted.forge.retry_snapshot = None;
    persisted.chat.active_turn = None;
    persisted.chat.last_sequence = 0;
    clear_loading(&mut persisted.chat.capability);
    for message in &mut persisted.chat.messages {
        if matches!(
            message.status,
            crate::model::MessageStatus::Sent | crate::model::MessageStatus::Streaming
        ) {
            message.status = crate::model::MessageStatus::Interrupted;
        }
    }
    persisted.pending = PendingState::default();
    persisted.notice = None;
    persisted.fixture_mode = false;
    persisted.dirty = false;
    clear_loading(&mut persisted.evidence.run);
    clear_loading(&mut persisted.evidence.parts);
    clear_loading(&mut persisted.evidence.checks);
    clear_loading(&mut persisted.evidence.report);
    clear_loading(&mut persisted.evidence.artifacts);
    clear_loading(&mut persisted.evidence.package);
    clear_loading(&mut persisted.evidence.edit_targets);
    clear_loading(&mut persisted.evidence.history);
    persisted
}

fn clear_loading<T>(resource: &mut ResourceState<T>) {
    if resource.is_loading() {
        *resource = ResourceState::Idle;
    }
}

fn validate_loaded_state(mut state: AppState, path: &Path) -> Result<AppState, ProjectError> {
    validate_base_url(&state.base_url).map_err(|error| ProjectError::Invalid(error.to_string()))?;
    crate::ids::ProjectId::parse(state.project.project_id.to_string())
        .map_err(|error| ProjectError::Invalid(error.to_string()))?;
    crate::ids::ConversationId::parse(state.chat.conversation_id.to_string())
        .map_err(|error| ProjectError::Invalid(error.to_string()))?;
    if state.project.name.trim().is_empty() || state.project.name.len() > 256 {
        return Err(ProjectError::Invalid(
            "project name is empty or too long".to_owned(),
        ));
    }
    if !(160..=600).contains(&state.panes.design_map_width)
        || !(200..=720).contains(&state.panes.evidence_width)
        || !(140..=600).contains(&state.panes.forge_height)
    {
        return Err(ProjectError::Invalid(
            "pane size is outside supported bounds".to_owned(),
        ));
    }
    if state.chat.messages.len() > MAX_TRANSCRIPT_MESSAGES {
        return Err(ProjectError::Invalid(
            "transcript exceeds its item bound".to_owned(),
        ));
    }
    if state.chat.artifacts.len() > MAX_ASSISTANT_ARTIFACTS {
        return Err(ProjectError::Invalid(
            "assistant artifact list exceeds its item bound".to_owned(),
        ));
    }
    if state.activity.len() > MAX_ACTIVITY_ITEMS {
        return Err(ProjectError::Invalid(
            "activity list exceeds its item bound".to_owned(),
        ));
    }
    if state.project.runs.len() > MAX_PROJECT_RUNS
        || state.project.recent_projects.len() > MAX_RECENT_PROJECTS
    {
        return Err(ProjectError::Invalid(
            "project navigation exceeds its item bound".to_owned(),
        ));
    }
    let attachment_bytes = state
        .forge
        .attachments
        .iter()
        .map(|attachment| attachment.size_bytes)
        .fold(0_u64, u64::saturating_add);
    if state.forge.attachments.len() > MAX_ATTACHMENTS
        || attachment_bytes > MAX_ATTACHMENT_BATCH_BYTES
        || state.forge.attachments.iter().any(|attachment| {
            attachment.size_bytes == 0
                || attachment.size_bytes > MAX_ATTACHMENT_BYTES
                || !is_lower_sha256(&attachment.sha256)
                || attachment.display_name.is_empty()
                || attachment.display_name.len() > 255
                || attachment.path.file_name().is_none()
        })
    {
        return Err(ProjectError::Invalid(
            "attachment metadata is outside supported bounds".to_owned(),
        ));
    }
    if state.chat.artifacts.iter().any(|artifact| {
        artifact.size_bytes == 0
            || artifact.size_bytes > MAX_ASSISTANT_ARTIFACT_BYTES
            || !is_lower_sha256(&artifact.sha256)
            || !matches!(artifact.kind.as_str(), "stl" | "step")
            || artifact.path.file_name().is_none()
            || crate::ids::TurnId::parse(artifact.turn_id.to_string()).is_err()
    }) {
        return Err(ProjectError::Invalid(
            "assistant artifact metadata is invalid".to_owned(),
        ));
    }
    for artifact in &state.chat.artifacts {
        validate_assistant_artifact_bytes(artifact)?;
    }
    if state.chat.messages.iter().any(|message| {
        message
            .turn_id
            .as_ref()
            .is_some_and(|turn_id| crate::ids::TurnId::parse(turn_id.to_string()).is_err())
    }) {
        return Err(ProjectError::Invalid(
            "assistant transcript contains an invalid turn identity".to_owned(),
        ));
    }
    if state.project.selected_run_id != state.selection.run_id
        || state
            .selection
            .run_id
            .as_ref()
            .is_some_and(|selected| !state.project.runs.iter().any(|run| &run.run_id == selected))
    {
        return Err(ProjectError::Invalid(
            "selected run is not present in the project".to_owned(),
        ));
    }
    let camera = &state.stage.camera;
    if camera.version != 1
        || !camera.yaw_radians.is_finite()
        || !camera.pitch_radians.is_finite()
        || !camera.distance.is_finite()
        || camera.distance <= 0.0
        || !camera.target.iter().all(|value| value.is_finite())
    {
        return Err(ProjectError::Invalid("camera state is invalid".to_owned()));
    }
    if state.stage.objects.len() > lattice_viewport::MAX_SCENE_MESHES
        || (!state.stage.objects.is_empty() && state.stage.objects.len() != state.stage.mesh_count)
        || state.stage.last_valid_local_stls.len() > lattice_viewport::MAX_SCENE_MESHES
    {
        return Err(ProjectError::Invalid(
            "Stage object metadata exceeds scene bounds".to_owned(),
        ));
    }
    let mut object_ids = BTreeSet::new();
    let object_triangles = state
        .stage
        .objects
        .iter()
        .map(|object| object.triangle_count)
        .fold(0_u64, u64::saturating_add);
    if state.stage.objects.iter().any(|object| {
        object.object_id.is_empty()
            || object.object_id.len() > 512
            || object.display_name.is_empty()
            || object.display_name.len() > lattice_viewport::MAX_MESH_DISPLAY_NAME_BYTES
            || object.triangle_count == 0
            || object.source_path.file_name().is_none()
            || !object_ids.insert(object.object_id.clone())
    }) || (!state.stage.objects.is_empty() && object_triangles != state.stage.triangle_count)
        || state
            .stage
            .selected_object
            .as_ref()
            .is_some_and(|selected| !object_ids.contains(selected))
    {
        return Err(ProjectError::Invalid(
            "Stage object identity metadata is invalid".to_owned(),
        ));
    }
    state.workspace_id = crate::ids::WorkspaceId::new();
    // Request identities and the workspace identity are rotated on load, so no in-flight work can
    // legitimately retain this local correlation token. Reset it to keep a persisted/crafted
    // saturated value from making later selection changes reuse the same token.
    state.selection.generation_token = Default::default();
    state.project.manifest_path = Some(path.to_path_buf());
    state.connection = ConnectionState::Idle;
    state.pending = PendingState::default();
    state.forge.active_submission = None;
    state.forge.retry_snapshot = None;
    state.chat.active_turn = None;
    state.chat.last_sequence = 0;
    for message in &mut state.chat.messages {
        if matches!(
            message.status,
            crate::model::MessageStatus::Sent | crate::model::MessageStatus::Streaming
        ) {
            message.status = crate::model::MessageStatus::Interrupted;
        }
    }
    state.fixture_mode = false;
    state.notice = None;
    state.dirty = false;
    Ok(state)
}

fn validate_assistant_artifact_bytes(
    artifact: &crate::model::AssistantArtifact,
) -> Result<(), ProjectError> {
    let file = File::open(&artifact.path).map_err(|_| {
        ProjectError::Invalid("a verified assistant artifact is no longer available".to_owned())
    })?;
    let metadata = file.metadata().map_err(|_| {
        ProjectError::Invalid("a verified assistant artifact cannot be inspected".to_owned())
    })?;
    if metadata.len() != artifact.size_bytes
        || metadata.len() == 0
        || metadata.len() > MAX_ASSISTANT_ARTIFACT_BYTES
    {
        return Err(ProjectError::Invalid(
            "a verified assistant artifact no longer has the recorded size".to_owned(),
        ));
    }
    let mut bytes = Vec::with_capacity(usize::try_from(metadata.len()).unwrap_or(0));
    file.take(MAX_ASSISTANT_ARTIFACT_BYTES.saturating_add(1))
        .read_to_end(&mut bytes)
        .map_err(|_| {
            ProjectError::Invalid("a verified assistant artifact cannot be read".to_owned())
        })?;
    let actual = digest(&SHA256, &bytes)
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect::<String>();
    if bytes.len() as u64 != artifact.size_bytes || actual != artifact.sha256 {
        return Err(ProjectError::Invalid(
            "a verified assistant artifact no longer matches its recorded SHA-256".to_owned(),
        ));
    }
    Ok(())
}

fn validate_extension(path: &Path) -> Result<(), ProjectError> {
    if path
        .extension()
        .and_then(|value| value.to_str())
        .is_some_and(|value| value.eq_ignore_ascii_case(PROJECT_EXTENSION))
    {
        Ok(())
    } else {
        Err(ProjectError::WrongExtension)
    }
}

fn write_then_replace(temp_path: &Path, destination: &Path, bytes: &[u8]) -> std::io::Result<()> {
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    let mut file = options.open(temp_path)?;
    file.write_all(bytes)?;
    file.flush()?;
    file.sync_all()?;
    drop(file);
    atomic_replace(temp_path, destination)?;
    sync_parent(destination)
}

#[cfg(not(windows))]
fn atomic_replace(temp_path: &Path, destination: &Path) -> std::io::Result<()> {
    fs::rename(temp_path, destination)
}

#[cfg(windows)]
fn atomic_replace(temp_path: &Path, destination: &Path) -> std::io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{
        MOVEFILE_REPLACE_EXISTING, MOVEFILE_WRITE_THROUGH, MoveFileExW,
    };

    let mut source: Vec<u16> = temp_path.as_os_str().encode_wide().collect();
    source.push(0);
    let mut target: Vec<u16> = destination.as_os_str().encode_wide().collect();
    target.push(0);
    // SAFETY: both buffers are NUL-terminated and remain alive for the duration of the call.
    let moved = unsafe {
        MoveFileExW(
            source.as_ptr(),
            target.as_ptr(),
            MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH,
        )
    };
    if moved == 0 {
        Err(std::io::Error::last_os_error())
    } else {
        Ok(())
    }
}

#[cfg(unix)]
fn sync_parent(destination: &Path) -> std::io::Result<()> {
    let parent = destination.parent().unwrap_or_else(|| Path::new("."));
    File::open(parent)?.sync_all()
}

#[cfg(not(unix))]
fn sync_parent(_destination: &Path) -> std::io::Result<()> {
    Ok(())
}

pub fn default_project_path(directory: &Path, name: &str) -> PathBuf {
    let stem: String = name
        .chars()
        .map(|character| {
            if character.is_ascii_alphanumeric() || matches!(character, '-' | '_') {
                character
            } else {
                '-'
            }
        })
        .take(80)
        .collect();
    let stem = stem.trim_matches('-');
    directory.join(format!(
        "{}.{}",
        if stem.is_empty() {
            "Untitled-Design"
        } else {
            stem
        },
        PROJECT_EXTENSION
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ids::{RequestId, SubmissionId, TurnId};
    use crate::model::{
        AppState, AssistantArtifact, Attachment, AttachmentState, ChatMessage, ChatRole,
        MessageStatus, RunNode, RunTruth,
    };

    #[test]
    fn round_trip_resets_ephemeral_runtime_state() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let path = directory.path().join("design.latticewin");
        let mut state = AppState {
            connection: ConnectionState::Connecting,
            fixture_mode: true,
            notice: Some("transient".to_owned()),
            dirty: true,
            ..AppState::default()
        };
        let original_workspace = state.workspace_id.clone();
        state.selection.generation_token =
            serde_json::from_value(serde_json::json!(u64::MAX)).expect("maximum selection token");
        state.chat.capability = ResourceState::Loading(
            RequestId::parse("req-transient-capability").expect("capability request"),
        );
        state.project.runs.push(RunNode {
            run_id: "run-roundtrip".to_owned(),
            submission_id: None,
            generation: Some("ver-roundtrip".to_owned()),
            parent_run_id: None,
            title: "Round trip".to_owned(),
            truth: RunTruth::Passed,
            local_only: false,
            created_at_ms: 1,
        });
        save_project(&path, &state).expect("save project");
        let loaded = load_project(&path).expect("load project");
        assert_eq!(loaded.project.runs, state.project.runs);
        assert_ne!(loaded.workspace_id, original_workspace);
        assert_eq!(loaded.selection.generation_token.value(), 0);
        assert_eq!(loaded.connection, ConnectionState::Idle);
        assert!(!loaded.fixture_mode);
        assert!(loaded.notice.is_none());
        assert!(matches!(loaded.chat.capability, ResourceState::Idle));
        assert!(!loaded.dirty);
    }

    #[test]
    fn future_schema_is_rejected_without_rewriting_source() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let path = directory.path().join("future.latticewin");
        let bytes = br#"{"schema":"lattice.windows-project/v99","state":{}}"#;
        fs::write(&path, bytes).expect("write fixture");
        let result = load_project(&path);
        assert!(matches!(
            result,
            Err(ProjectError::Decode(_)) | Err(ProjectError::UnsupportedSchema(_))
        ));
        assert_eq!(fs::read(&path).expect("read source"), bytes);
    }

    #[test]
    fn save_replaces_existing_file_and_leaves_no_temporary_file() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let path = directory.path().join("design.latticewin");
        let mut state = AppState::default();
        save_project(&path, &state).expect("first save");
        state.project.name = "Replacement".to_owned();
        save_project(&path, &state).expect("replacement save");
        assert_eq!(
            load_project(&path).expect("load").project.name,
            "Replacement"
        );
        let files = fs::read_dir(directory.path())
            .expect("read directory")
            .collect::<Result<Vec<_>, _>>()
            .expect("collect files");
        assert_eq!(files.len(), 1);
    }

    #[test]
    fn persistence_drops_unaccepted_pending_run_placeholders() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let path = directory.path().join("pending-run.latticewin");
        let submission_id =
            SubmissionId::parse("sub-not-yet-accepted").expect("submission identity");
        let pending_run_id = format!("pending-{}", submission_id.as_str());
        let mut state = AppState::default();
        state.project.selected_run_id = Some(pending_run_id.clone());
        state.selection.run_id = Some(pending_run_id.clone());
        state.project.runs.push(RunNode {
            run_id: pending_run_id,
            submission_id: Some(submission_id),
            generation: None,
            parent_run_id: None,
            title: "Not yet accepted".to_owned(),
            truth: RunTruth::Accepted,
            local_only: false,
            created_at_ms: 1,
        });

        save_project(&path, &state).expect("save project without tentative run");
        let loaded = load_project(&path).expect("load project without tentative run");
        assert!(loaded.project.runs.is_empty());
        assert!(loaded.project.selected_run_id.is_none());
        assert!(loaded.selection.run_id.is_none());
    }

    #[test]
    fn default_path_never_uses_macos_package_identity() {
        let path = default_project_path(Path::new("projects"), "Gearbox / v1");
        assert_eq!(path, Path::new("projects/Gearbox---v1.latticewin"));
    }

    #[test]
    fn persistence_drops_session_attachment_bytes_and_marks_unfinished_chat() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let path = directory.path().join("session.latticewin");
        let mut state = AppState::default();
        state.forge.attachments.push(Attachment {
            path: PathBuf::from("part.stl"),
            display_name: "part.stl".to_owned(),
            kind: "cad".to_owned(),
            size_bytes: 3,
            sha256: "a".repeat(64),
            state: AttachmentState::Pending,
            session_bytes: b"stl".to_vec(),
        });
        state.chat.push_message(ChatMessage {
            message_id: "assistant-pending".to_owned(),
            role: ChatRole::Assistant,
            text: "partial".to_owned(),
            created_at_ms: 1,
            status: MessageStatus::Streaming,
            turn_id: Some(TurnId::parse("turn-persisted").expect("turn id")),
            citations: Vec::new(),
        });

        save_project(&path, &state).expect("save session state");
        let loaded = load_project(&path).expect("load session state");
        assert!(loaded.forge.attachments[0].session_bytes.is_empty());
        assert_eq!(loaded.chat.messages[0].status, MessageStatus::Interrupted);
    }

    #[test]
    fn inconsistent_selection_is_rejected_on_load() {
        let path = Path::new("invalid.latticewin");
        let mut state = AppState::default();
        state.project.selected_run_id = Some("missing-run".to_owned());
        let error = validate_loaded_state(state, path).expect_err("selection must exist");
        assert!(matches!(error, ProjectError::Invalid(_)));
    }

    #[test]
    fn verified_assistant_artifacts_are_rehashed_on_every_project_load() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let artifact_path = directory.path().join("verified.stl");
        let project_path = directory.path().join("verified.latticewin");
        let bytes = b"verified assistant artifact";
        fs::write(&artifact_path, bytes).expect("write verified artifact");
        let sha256 = digest(&SHA256, bytes)
            .as_ref()
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect();
        let mut state = AppState::default();
        state.chat.artifacts.push(AssistantArtifact {
            turn_id: TurnId::parse("turn-verified-artifact").expect("turn id"),
            sequence: 1,
            kind: "stl".to_owned(),
            generation: "gen-verified".to_owned(),
            path: artifact_path.clone(),
            display_name: "verified.stl".to_owned(),
            size_bytes: bytes.len() as u64,
            sha256,
        });
        save_project(&project_path, &state).expect("save verified project");
        load_project(&project_path).expect("unchanged verified artifact loads");

        fs::write(&artifact_path, b"tampered assistant artifact").expect("tamper artifact");
        let error = load_project(&project_path).expect_err("tampered artifact must be rejected");
        assert!(matches!(error, ProjectError::Invalid(message) if message.contains("artifact")));
    }
}
