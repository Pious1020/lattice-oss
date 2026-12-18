use std::collections::HashMap;
use std::fs::File;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};

use crossbeam_channel::{Receiver, Sender};
use lattice_core::{
    BackendManager, BackendOwnership, ClientError, HistoryRepositoryIdentity, HistorySelector,
    InputArtifact, LatticeClient, PollCancellation, RunCoordinator, SubmissionCommand,
    TemplateFamily,
};
use ring::digest::{SHA256, digest};
use serde_json::{Map, Value};

use crate::model::{
    ArtifactRecord, AssistantCapability, Attachment, AttachmentState, BackendOwnershipState,
    ConnectionState, EditTargetDraft, EditValueType, HistoryBranchView, HistoryCommitView,
    HistoryView, ResourceState, RunNode, RunTruth, RuntimeCommand, RuntimeEvent, StartingPoint,
    StudioMode, SubmissionSnapshot,
};
use crate::persistence::{load_project, save_project, write_atomic_bytes};
use crate::validation::{
    MAX_ATTACHMENT_BYTES, MAX_LOCAL_STL_BATCH_BYTES, MAX_LOCAL_STL_BYTES, attachment_kind,
    display_filename, sanitized_error, validate_file_size,
};

const COMMAND_CAPACITY: usize = 128;
const EVENT_CAPACITY: usize = 1_024;
// Prepared meshes may retain tens of MiB each. Keep exactly one candidate in the UI handoff;
// producers apply bounded backpressure instead of multiplying geometry by the general event cap.
const STAGE_EVENT_CAPACITY: usize = 1;

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
struct WatchToken(u64);

struct ActiveWatch {
    token: WatchToken,
    run_id: Option<String>,
    cancellation: PollCancellation,
}

#[derive(Default)]
struct WatchRegistry {
    // Request identity exists before the server assigns a run identity, while the monotonic token
    // distinguishes an older task from any later admission that reuses an identity.
    next_token: u64,
    active: HashMap<crate::ids::RequestId, ActiveWatch>,
    admitted_requests: HashMap<crate::ids::RequestId, WatchToken>,
    cancelled_requests: HashMap<crate::ids::RequestId, WatchToken>,
}

type SharedWatchRegistry = Arc<Mutex<WatchRegistry>>;

fn watch_producing_request(command: &RuntimeCommand) -> Option<&crate::ids::RequestId> {
    match command {
        RuntimeCommand::CreateRun { request_id, .. }
        | RuntimeCommand::WatchRun { request_id, .. }
        | RuntimeCommand::RestoreHistory { request_id, .. }
        | RuntimeCommand::RefineRun { request_id, .. } => Some(request_id),
        _ => None,
    }
}

fn retire_watch_locked(
    registry: &mut WatchRegistry,
    request_id: &crate::ids::RequestId,
    token: WatchToken,
) -> Option<PollCancellation> {
    if registry.admitted_requests.get(request_id) == Some(&token) {
        registry.admitted_requests.remove(request_id);
    }
    if registry.cancelled_requests.get(request_id) == Some(&token) {
        registry.cancelled_requests.remove(request_id);
    }
    if registry
        .active
        .get(request_id)
        .is_some_and(|active| active.token == token)
    {
        return registry
            .active
            .remove(request_id)
            .map(|active| active.cancellation);
    }
    None
}

fn admit_watch_request(
    registry: &SharedWatchRegistry,
    request_id: crate::ids::RequestId,
) -> Option<WatchToken> {
    let mut registry = registry.lock().ok()?;
    if registry.admitted_requests.contains_key(&request_id) {
        return None;
    }
    let next = registry.next_token.checked_add(1)?;
    registry.next_token = next;
    let token = WatchToken(next);
    registry.cancelled_requests.remove(&request_id);
    registry.admitted_requests.insert(request_id, token);
    Some(token)
}

fn claim_watch_request(
    registry: &SharedWatchRegistry,
    request_id: &crate::ids::RequestId,
) -> Option<WatchToken> {
    let mut cancellation = None;
    let token = match registry.lock() {
        Ok(mut registry) => {
            let token = registry.admitted_requests.get(request_id).copied()?;
            if registry.cancelled_requests.get(request_id) == Some(&token) {
                cancellation = retire_watch_locked(&mut registry, request_id, token);
                None
            } else {
                Some(token)
            }
        }
        Err(_) => None,
    };
    if let Some(cancellation) = cancellation {
        cancellation.cancel();
    }
    token
}

fn register_watch(
    registry: &SharedWatchRegistry,
    request_id: crate::ids::RequestId,
    token: WatchToken,
    run_id: Option<String>,
    cancellation: PollCancellation,
) -> bool {
    let mut displaced = Vec::new();
    let registered = match registry.lock() {
        Ok(mut registry) => {
            if registry.admitted_requests.get(&request_id) != Some(&token) {
                false
            } else if registry.cancelled_requests.get(&request_id) == Some(&token) {
                if let Some(previous) = retire_watch_locked(&mut registry, &request_id, token) {
                    displaced.push(previous);
                }
                false
            } else if registry.active.contains_key(&request_id) {
                false
            } else {
                let collision = run_id.as_deref().and_then(|run_id| {
                    registry
                        .active
                        .iter()
                        .find(|(_, active)| active.run_id.as_deref() == Some(run_id))
                        .map(|(request_id, active)| (request_id.clone(), active.token))
                });
                if let Some((previous_request, previous_token)) = collision {
                    if previous_token > token {
                        retire_watch_locked(&mut registry, &request_id, token);
                        false
                    } else {
                        if let Some(previous) =
                            retire_watch_locked(&mut registry, &previous_request, previous_token)
                        {
                            displaced.push(previous);
                        }
                        registry.active.insert(
                            request_id,
                            ActiveWatch {
                                token,
                                run_id,
                                cancellation: cancellation.clone(),
                            },
                        );
                        true
                    }
                } else {
                    registry.active.insert(
                        request_id,
                        ActiveWatch {
                            token,
                            run_id,
                            cancellation: cancellation.clone(),
                        },
                    );
                    true
                }
            }
        }
        Err(_) => false,
    };
    for previous in displaced {
        previous.cancel();
    }
    if !registered {
        cancellation.cancel();
    }
    registered
}

fn bind_watch_run(
    registry: &SharedWatchRegistry,
    request_id: &crate::ids::RequestId,
    token: WatchToken,
    run_id: &str,
) -> bool {
    let mut displaced = Vec::new();
    let bound = match registry.lock() {
        Ok(mut registry) => {
            let owns_admission = registry.admitted_requests.get(request_id) == Some(&token);
            let owns_active = registry
                .active
                .get(request_id)
                .is_some_and(|active| active.token == token);
            if !owns_admission || !owns_active {
                false
            } else if registry.cancelled_requests.get(request_id) == Some(&token) {
                if let Some(previous) = retire_watch_locked(&mut registry, request_id, token) {
                    displaced.push(previous);
                }
                false
            } else {
                let collision = registry
                    .active
                    .iter()
                    .find(|(candidate_request, active)| {
                        *candidate_request != request_id && active.run_id.as_deref() == Some(run_id)
                    })
                    .map(|(request_id, active)| (request_id.clone(), active.token));
                if let Some((previous_request, previous_token)) = collision {
                    if previous_token > token {
                        if let Some(previous) =
                            retire_watch_locked(&mut registry, request_id, token)
                        {
                            displaced.push(previous);
                        }
                        false
                    } else {
                        if let Some(previous) =
                            retire_watch_locked(&mut registry, &previous_request, previous_token)
                        {
                            displaced.push(previous);
                        }
                        registry
                            .active
                            .get_mut(request_id)
                            .expect("token ownership checked under the same lock")
                            .run_id = Some(run_id.to_owned());
                        true
                    }
                } else {
                    registry
                        .active
                        .get_mut(request_id)
                        .expect("token ownership checked under the same lock")
                        .run_id = Some(run_id.to_owned());
                    true
                }
            }
        }
        Err(_) => false,
    };
    for previous in displaced {
        previous.cancel();
    }
    bound
}

fn cancel_registered_watch(
    registry: &SharedWatchRegistry,
    run_id: &str,
    request_id: Option<&crate::ids::RequestId>,
) -> bool {
    let cancellation = match registry.lock() {
        Ok(mut registry) => {
            if let Some(request_id) = request_id {
                if let Some(token) = registry.active.get(request_id).map(|active| active.token) {
                    retire_watch_locked(&mut registry, request_id, token)
                } else if let Some(token) = registry.admitted_requests.get(request_id).copied() {
                    // A queued command or in-flight HTTP request has no server run identity yet.
                    registry
                        .cancelled_requests
                        .insert(request_id.clone(), token);
                    None
                } else {
                    None
                }
            } else {
                let identity = registry
                    .active
                    .iter()
                    .find(|(_, active)| active.run_id.as_deref() == Some(run_id))
                    .map(|(request_id, active)| (request_id.clone(), active.token));
                identity.and_then(|(request_id, token)| {
                    retire_watch_locked(&mut registry, &request_id, token)
                })
            }
        }
        Err(_) => None,
    };
    if let Some(cancellation) = cancellation {
        cancellation.cancel();
        true
    } else {
        false
    }
}

fn finish_watch(
    registry: &SharedWatchRegistry,
    request_id: &crate::ids::RequestId,
    token: WatchToken,
) {
    let cancellation = registry
        .lock()
        .ok()
        .and_then(|mut registry| retire_watch_locked(&mut registry, request_id, token));
    if let Some(cancellation) = cancellation {
        cancellation.cancel();
    }
}

fn cancel_all_watches(registry: &SharedWatchRegistry) {
    let cancellations = match registry.lock() {
        Ok(mut registry) => {
            let cancellations = registry
                .active
                .drain()
                .map(|(_, active)| active.cancellation)
                .collect::<Vec<_>>();
            registry.admitted_requests.clear();
            registry.cancelled_requests.clear();
            cancellations
        }
        Err(_) => Vec::new(),
    };
    for cancellation in cancellations {
        cancellation.cancel();
    }
}

#[derive(Clone)]
struct RuntimeEventSender {
    general: Sender<RuntimeEvent>,
    stage: Sender<RuntimeEvent>,
}

impl RuntimeEventSender {
    fn send(&self, event: RuntimeEvent) -> Result<(), ()> {
        let is_stage_candidate = matches!(
            &event,
            RuntimeEvent::LocalStlPrepared { .. }
                | RuntimeEvent::LocalStlsPrepared { .. }
                | RuntimeEvent::RestoredStlPrepared { .. }
                | RuntimeEvent::RestoredStlsPrepared { .. }
                | RuntimeEvent::RemoteStlPrepared { .. }
                | RuntimeEvent::AssistantArtifactPrepared {
                    prepared_mesh: Some(_),
                    ..
                }
        );
        if is_stage_candidate {
            self.stage.send(event).map_err(|_| ())
        } else {
            self.general.send(event).map_err(|_| ())
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub enum RuntimeError {
    #[error("background runtime could not be started: {0}")]
    Start(String),
    #[error("background command queue is full")]
    QueueFull(Box<RuntimeCommand>),
    #[error("background runtime is closed")]
    Closed(Box<RuntimeCommand>),
    #[error("background watch request identity is already admitted")]
    DuplicateWatchRequest(Box<RuntimeCommand>),
}

impl RuntimeError {
    pub fn into_rejected_command(self) -> Option<RuntimeCommand> {
        match self {
            Self::QueueFull(command)
            | Self::Closed(command)
            | Self::DuplicateWatchRequest(command) => Some(*command),
            Self::Start(_) => None,
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub enum RuntimeReserveError {
    #[error("background command queue is full")]
    QueueFull,
    #[error("background runtime is closed")]
    Closed,
}

pub struct RuntimeBridge {
    commands: tokio::sync::mpsc::Sender<RuntimeCommand>,
    shutdown: tokio::sync::watch::Sender<bool>,
    watch_registry: SharedWatchRegistry,
    events: Option<Receiver<RuntimeEvent>>,
    stage_events: Option<Receiver<RuntimeEvent>>,
    thread: Option<JoinHandle<()>>,
}

impl RuntimeBridge {
    pub fn start(repaint: egui::Context) -> Result<Self, RuntimeError> {
        Self::start_inner(repaint, None)
    }

    #[doc(hidden)]
    pub fn start_with_cache_root(
        repaint: egui::Context,
        cache_root: PathBuf,
    ) -> Result<Self, RuntimeError> {
        Self::start_inner(repaint, Some(cache_root))
    }

    fn start_inner(
        repaint: egui::Context,
        cache_root: Option<PathBuf>,
    ) -> Result<Self, RuntimeError> {
        let (commands_tx, commands_rx) = tokio::sync::mpsc::channel(COMMAND_CAPACITY);
        let (shutdown_tx, shutdown_rx) = tokio::sync::watch::channel(false);
        let watch_registry = Arc::new(Mutex::new(WatchRegistry::default()));
        let (events_tx, events_rx) = crossbeam_channel::bounded(EVENT_CAPACITY);
        let (stage_events_tx, stage_events_rx) = crossbeam_channel::bounded(STAGE_EVENT_CAPACITY);
        let event_sender = RuntimeEventSender {
            general: events_tx,
            stage: stage_events_tx,
        };
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_all()
            .thread_name("lattice-tokio")
            .build()
            .map_err(|error| RuntimeError::Start(sanitized_error(error)))?;
        let runtime_watch_registry = watch_registry.clone();
        let thread = thread::Builder::new()
            .name("lattice-runtime".to_owned())
            .spawn(move || {
                runtime.block_on(runtime_loop(
                    commands_rx,
                    shutdown_rx,
                    runtime_watch_registry,
                    event_sender,
                    repaint,
                    cache_root,
                ));
            })
            .map_err(|error| RuntimeError::Start(sanitized_error(error)))?;
        Ok(Self {
            commands: commands_tx,
            shutdown: shutdown_tx,
            watch_registry,
            events: Some(events_rx),
            stage_events: Some(stage_events_rx),
            thread: Some(thread),
        })
    }

    pub fn send(&self, command: RuntimeCommand) -> Result<(), RuntimeError> {
        if matches!(command, RuntimeCommand::Shutdown) {
            self.shutdown
                .send(true)
                .map_err(|_| RuntimeError::Closed(Box::new(RuntimeCommand::Shutdown)))?;
            return Ok(());
        }
        if *self.shutdown.borrow() {
            return Err(RuntimeError::Closed(Box::new(command)));
        }
        let watch_admission = if let Some(request_id) = watch_producing_request(&command).cloned() {
            // Track before enqueue so a fast runtime consumer cannot finish before admission is
            // visible. A failed enqueue releases the lease below.
            let Some(token) = admit_watch_request(&self.watch_registry, request_id.clone()) else {
                return Err(RuntimeError::DuplicateWatchRequest(Box::new(command)));
            };
            Some((request_id, token))
        } else {
            None
        };
        self.commands.try_send(command).map_err(|error| {
            if let Some((request_id, token)) = watch_admission.as_ref() {
                finish_watch(&self.watch_registry, request_id, *token);
            }
            match error {
                tokio::sync::mpsc::error::TrySendError::Full(command) => {
                    RuntimeError::QueueFull(Box::new(command))
                }
                tokio::sync::mpsc::error::TrySendError::Closed(command) => {
                    RuntimeError::Closed(Box::new(command))
                }
            }
        })
    }

    pub fn try_reserve_stage_command(
        &self,
    ) -> Result<tokio::sync::mpsc::OwnedPermit<RuntimeCommand>, RuntimeReserveError> {
        if *self.shutdown.borrow() {
            return Err(RuntimeReserveError::Closed);
        }
        self.commands
            .clone()
            .try_reserve_owned()
            .map_err(|error| match error {
                tokio::sync::mpsc::error::TrySendError::Full(_) => RuntimeReserveError::QueueFull,
                tokio::sync::mpsc::error::TrySendError::Closed(_) => RuntimeReserveError::Closed,
            })
    }

    pub fn cancel_watch(&self, run_id: &str, request_id: Option<&crate::ids::RequestId>) -> bool {
        cancel_registered_watch(&self.watch_registry, run_id, request_id)
    }

    pub fn drain(&self) -> impl Iterator<Item = RuntimeEvent> + '_ {
        // Identity/control events are emitted before their heavy prepared candidates. Preserve
        // that causal order when both queues are ready in one UI frame.
        self.events
            .as_ref()
            .into_iter()
            .flat_map(Receiver::try_iter)
            .chain(
                self.stage_events
                    .as_ref()
                    .into_iter()
                    .flat_map(Receiver::try_iter),
            )
    }
}

impl Drop for RuntimeBridge {
    fn drop(&mut self) {
        // Drop the bounded event receiver before joining. Any producer applying backpressure is
        // released with Disconnected, so shutdown cannot deadlock behind an undrained UI queue.
        self.stage_events.take();
        self.events.take();
        let _ = self.shutdown.send(true);
        if let Some(thread) = self.thread.take() {
            let _ = thread.join();
        }
    }
}

struct RuntimeState {
    client: Option<LatticeClient>,
    backend: Option<BackendManager>,
    watch_registry: SharedWatchRegistry,
    cache_root: Option<PathBuf>,
}

async fn runtime_loop(
    mut commands: tokio::sync::mpsc::Receiver<RuntimeCommand>,
    mut shutdown: tokio::sync::watch::Receiver<bool>,
    watch_registry: SharedWatchRegistry,
    events: RuntimeEventSender,
    repaint: egui::Context,
    cache_root: Option<PathBuf>,
) {
    let mut state = RuntimeState {
        client: None,
        backend: None,
        watch_registry,
        cache_root,
    };
    loop {
        let command = tokio::select! {
            biased;
            _ = shutdown.changed() => break,
            command = commands.recv() => match command {
                Some(command) => command,
                None => break,
            },
        };
        if matches!(command, RuntimeCommand::Shutdown) {
            break;
        }
        let execute = async {
            match command {
                RuntimeCommand::Launch {
                    workspace_id,
                    request_id,
                    base_url,
                } => {
                    launch(
                        &mut state,
                        workspace_id,
                        request_id,
                        base_url,
                        &events,
                        &repaint,
                    )
                    .await;
                }
                RuntimeCommand::RefreshRuns {
                    workspace_id,
                    request_id,
                } => {
                    refresh_runs(&state, workspace_id, request_id, &events, &repaint).await;
                }
                RuntimeCommand::CreateRun {
                    workspace_id,
                    request_id,
                    submission_id,
                    snapshot,
                } => {
                    if let Some(watch_token) =
                        claim_watch_request(&state.watch_registry, &request_id)
                    {
                        create_run(
                            &state,
                            watch_token,
                            workspace_id,
                            request_id,
                            submission_id,
                            snapshot,
                            events.clone(),
                            repaint.clone(),
                        )
                        .await;
                    }
                }
                RuntimeCommand::StopWatching {
                    workspace_id,
                    run_id,
                } => {
                    let was_active = cancel_registered_watch(&state.watch_registry, &run_id, None);
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::WatchStopped {
                            workspace_id,
                            run_id,
                            was_active,
                        },
                    );
                }
                RuntimeCommand::WatchRun {
                    workspace_id,
                    request_id,
                    run_id,
                } => {
                    if let Some(watch_token) =
                        claim_watch_request(&state.watch_registry, &request_id)
                    {
                        match state.client.clone() {
                            Some(client) => watch_existing_run(
                                &state,
                                watch_token,
                                client,
                                workspace_id,
                                request_id,
                                None,
                                run_id,
                                events.clone(),
                                repaint.clone(),
                            ),
                            None => {
                                finish_watch(&state.watch_registry, &request_id, watch_token);
                                send_failure(
                                    &events,
                                    &repaint,
                                    workspace_id,
                                    request_id,
                                    None,
                                    "Watch existing run",
                                    "backend is not connected",
                                );
                            }
                        }
                    }
                }
                RuntimeCommand::LoadProject {
                    workspace_id,
                    request_id,
                    path,
                } => match tokio::task::spawn_blocking(move || load_project(&path)).await {
                    Ok(Ok(loaded)) => send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::ProjectLoaded {
                            workspace_id,
                            request_id,
                            state: Box::new(loaded),
                        },
                    ),
                    Ok(Err(error)) => send_failure(
                        &events,
                        &repaint,
                        workspace_id,
                        request_id,
                        None,
                        "Open project",
                        error,
                    ),
                    Err(error) => send_failure(
                        &events,
                        &repaint,
                        workspace_id,
                        request_id,
                        None,
                        "Open project worker",
                        error,
                    ),
                },
                RuntimeCommand::SaveProject {
                    workspace_id,
                    request_id,
                    save_revision,
                    path,
                    state: snapshot,
                } => {
                    let saved_path = path.clone();
                    match tokio::task::spawn_blocking(move || save_project(&path, &snapshot)).await
                    {
                        Ok(Ok(())) => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::ProjectSaved {
                                workspace_id,
                                request_id,
                                save_revision,
                                path: saved_path,
                            },
                        ),
                        Ok(Err(error)) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Save project",
                            error,
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Save project worker",
                            error,
                        ),
                    }
                }
                RuntimeCommand::ImportLocalStl {
                    workspace_id,
                    request_id,
                    selection_generation,
                    path,
                    replacement_token,
                } => {
                    let prepared_path = path.clone();
                    let result =
                        tokio::task::spawn_blocking(move || prepare_local_stl(&path)).await;
                    match result {
                        Ok(Ok((display_name, triangle_count, prepared_mesh))) => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::LocalStlPrepared {
                                workspace_id,
                                request_id,
                                selection_generation,
                                path: prepared_path,
                                display_name,
                                triangle_count,
                                prepared_mesh,
                                replacement_token,
                            },
                        ),
                        Ok(Err(error)) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Import STL",
                            error,
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Import STL worker",
                            error,
                        ),
                    }
                }
                RuntimeCommand::ImportLocalStls {
                    workspace_id,
                    request_id,
                    selection_generation,
                    paths,
                    replacement_token,
                } => {
                    let result =
                        tokio::task::spawn_blocking(move || prepare_local_stls(paths)).await;
                    match result {
                        Ok(Ok((paths, display_names, triangle_counts, prepared_meshes))) => {
                            send_event(
                                &events,
                                &repaint,
                                RuntimeEvent::LocalStlsPrepared {
                                    workspace_id,
                                    request_id,
                                    selection_generation,
                                    paths,
                                    display_names,
                                    triangle_counts,
                                    prepared_meshes,
                                    replacement_token,
                                },
                            )
                        }
                        Ok(Err(error)) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Import STL batch",
                            error,
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Import STL batch worker",
                            error,
                        ),
                    }
                }
                RuntimeCommand::RestoreStageStl {
                    workspace_id,
                    request_id,
                    selection_generation,
                    path,
                    replacement_token,
                } => {
                    let prepared_path = path.clone();
                    let result =
                        tokio::task::spawn_blocking(move || prepare_local_stl(&path)).await;
                    match result {
                        Ok(Ok((display_name, triangle_count, prepared_mesh))) => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::RestoredStlPrepared {
                                workspace_id,
                                request_id,
                                selection_generation,
                                path: prepared_path,
                                display_name,
                                triangle_count,
                                prepared_mesh,
                                replacement_token,
                            },
                        ),
                        Ok(Err(error)) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Restore Stage STL",
                            error,
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Restore Stage STL worker",
                            error,
                        ),
                    }
                }
                RuntimeCommand::RestoreStageStls {
                    workspace_id,
                    request_id,
                    selection_generation,
                    paths,
                    replacement_token,
                } => {
                    let result =
                        tokio::task::spawn_blocking(move || prepare_local_stls(paths)).await;
                    match result {
                        Ok(Ok((paths, display_names, triangle_counts, prepared_meshes))) => {
                            send_event(
                                &events,
                                &repaint,
                                RuntimeEvent::RestoredStlsPrepared {
                                    workspace_id,
                                    request_id,
                                    selection_generation,
                                    paths,
                                    display_names,
                                    triangle_counts,
                                    prepared_meshes,
                                    replacement_token,
                                },
                            )
                        }
                        Ok(Err(error)) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Restore Stage STL batch",
                            error,
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Restore Stage STL batch worker",
                            error,
                        ),
                    }
                }
                RuntimeCommand::AddAttachment {
                    workspace_id,
                    request_id,
                    path,
                } => {
                    let result =
                        tokio::task::spawn_blocking(move || prepare_attachment(&path)).await;
                    match result {
                        Ok(Ok(attachment)) => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::AttachmentPrepared {
                                workspace_id,
                                request_id,
                                attachment,
                            },
                        ),
                        Ok(Err(error)) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Add attachment",
                            error,
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Add attachment worker",
                            error,
                        ),
                    }
                }
                RuntimeCommand::LoadRunResources {
                    workspace_id,
                    request_id,
                    selection_generation,
                    run_id,
                    generation,
                } => {
                    load_run_resources(
                        &state,
                        workspace_id,
                        request_id,
                        selection_generation,
                        run_id,
                        generation,
                        &events,
                        &repaint,
                    )
                    .await;
                }
                RuntimeCommand::LoadHistory {
                    workspace_id,
                    request_id,
                    selection_generation,
                    run_id,
                    generation,
                } => {
                    load_history(
                        &state,
                        workspace_id,
                        request_id,
                        selection_generation,
                        run_id,
                        generation,
                        &events,
                        &repaint,
                    )
                    .await;
                }
                RuntimeCommand::CreateHistoryBranch {
                    workspace_id,
                    request_id,
                    selection_generation,
                    run_id,
                    name,
                    from_commit,
                } => match state.client.as_ref() {
                    Some(client) => match async {
                        let identity = history_repository_identity(client, &run_id).await?;
                        client
                            .create_history_branch(&identity, &name, from_commit.as_deref())
                            .await
                    }
                    .await
                    {
                        Ok(branch) => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::HistoryBranchCreated {
                                workspace_id,
                                request_id,
                                selection_generation,
                                run_id,
                                branch: HistoryBranchView {
                                    name: branch.name,
                                    tip: branch.tip,
                                },
                            },
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Create history branch",
                            error,
                        ),
                    },
                    None => send_failure(
                        &events,
                        &repaint,
                        workspace_id,
                        request_id,
                        None,
                        "Create history branch",
                        "backend is not connected",
                    ),
                },
                RuntimeCommand::InspectHistoryCommit {
                    workspace_id,
                    request_id,
                    selection_generation,
                    run_id,
                    commit,
                } => match state.client.as_ref() {
                    Some(client) => match async {
                        let identity = history_repository_identity(client, &run_id).await?;
                        client.history_commit(&identity, &commit).await
                    }
                    .await
                    {
                        Ok(commit) => match serde_json::to_value(commit) {
                            Ok(commit) => send_event(
                                &events,
                                &repaint,
                                RuntimeEvent::HistoryCommitLoaded {
                                    workspace_id,
                                    request_id,
                                    selection_generation,
                                    run_id,
                                    commit,
                                },
                            ),
                            Err(error) => send_failure(
                                &events,
                                &repaint,
                                workspace_id,
                                request_id,
                                None,
                                "Inspect history commit",
                                error,
                            ),
                        },
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Inspect history commit",
                            error,
                        ),
                    },
                    None => send_failure(
                        &events,
                        &repaint,
                        workspace_id,
                        request_id,
                        None,
                        "Inspect history commit",
                        "backend is not connected",
                    ),
                },
                RuntimeCommand::CompareHistory {
                    workspace_id,
                    request_id,
                    selection_generation,
                    run_id,
                    base,
                    head,
                } => match state.client.as_ref() {
                    Some(client) => match async {
                        let identity = history_repository_identity(client, &run_id).await?;
                        client
                            .compare_history_selectors(
                                &identity,
                                HistorySelector::branch(&base),
                                HistorySelector::branch(&head),
                            )
                            .await
                    }
                    .await
                    {
                        Ok(comparison) => match serde_json::to_value(comparison) {
                            Ok(comparison) => send_event(
                                &events,
                                &repaint,
                                RuntimeEvent::HistoryComparisonLoaded {
                                    workspace_id,
                                    request_id,
                                    selection_generation,
                                    run_id,
                                    comparison,
                                },
                            ),
                            Err(error) => send_failure(
                                &events,
                                &repaint,
                                workspace_id,
                                request_id,
                                None,
                                "Compare history",
                                error,
                            ),
                        },
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Compare history",
                            error,
                        ),
                    },
                    None => send_failure(
                        &events,
                        &repaint,
                        workspace_id,
                        request_id,
                        None,
                        "Compare history",
                        "backend is not connected",
                    ),
                },
                RuntimeCommand::PreviewHistoryMerge {
                    workspace_id,
                    request_id,
                    selection_generation,
                    run_id,
                    ours,
                    theirs,
                } => match state.client.as_ref() {
                    Some(client) => {
                        match async {
                            let identity = history_repository_identity(client, &run_id).await?;
                            client
                                .preview_history_merge_selectors(
                                    &identity,
                                    HistorySelector::branch(&ours),
                                    HistorySelector::branch(&theirs),
                                )
                                .await
                        }
                        .await
                        {
                            Ok(preview) => match serde_json::to_value(preview) {
                                Ok(preview) => send_event(
                                    &events,
                                    &repaint,
                                    RuntimeEvent::HistoryMergePreviewLoaded {
                                        workspace_id,
                                        request_id,
                                        selection_generation,
                                        run_id,
                                        preview,
                                    },
                                ),
                                Err(error) => send_failure(
                                    &events,
                                    &repaint,
                                    workspace_id,
                                    request_id,
                                    None,
                                    "Preview history merge",
                                    error,
                                ),
                            },
                            Err(error) => send_failure(
                                &events,
                                &repaint,
                                workspace_id,
                                request_id,
                                None,
                                "Preview history merge",
                                error,
                            ),
                        }
                    }
                    None => send_failure(
                        &events,
                        &repaint,
                        workspace_id,
                        request_id,
                        None,
                        "Preview history merge",
                        "backend is not connected",
                    ),
                },
                RuntimeCommand::RestoreHistory {
                    workspace_id,
                    request_id,
                    submission_id,
                    selection_generation: _,
                    run_id,
                    commit,
                    branch,
                } => {
                    if let Some(watch_token) =
                        claim_watch_request(&state.watch_registry, &request_id)
                    {
                        restore_history_run(
                            &state,
                            watch_token,
                            workspace_id,
                            request_id,
                            submission_id,
                            run_id,
                            commit,
                            branch,
                            events.clone(),
                            repaint.clone(),
                        )
                        .await;
                    }
                }
                RuntimeCommand::RefineRun {
                    workspace_id,
                    request_id,
                    submission_id,
                    parent_run_id,
                    parent_generation,
                    history_branch,
                    edits,
                } => {
                    if let Some(watch_token) =
                        claim_watch_request(&state.watch_registry, &request_id)
                    {
                        refine_run(
                            &state,
                            watch_token,
                            workspace_id,
                            request_id,
                            submission_id,
                            parent_run_id,
                            parent_generation,
                            history_branch,
                            edits,
                            events.clone(),
                            repaint.clone(),
                        )
                        .await;
                    }
                }
                RuntimeCommand::LoadAssistantCapabilities {
                    workspace_id,
                    request_id,
                } => {
                    let capability = match state.client.as_ref() {
                        Some(client) => match client.assistant_capabilities().await {
                            Ok(value) => parse_assistant_capability(&value),
                            Err(error) => ResourceState::Failed(sanitized_error(error)),
                        },
                        None => ResourceState::Unavailable("backend is not connected".to_owned()),
                    };
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::AssistantCapabilitiesLoaded {
                            workspace_id,
                            request_id,
                            capability,
                        },
                    );
                }
                RuntimeCommand::SendAssistant {
                    workspace_id,
                    request_id,
                    selection_generation,
                    project_id,
                    conversation_id,
                    message,
                    mode,
                    attachments,
                    allow_web_search,
                    parent_run_id,
                    parent_generation,
                } => {
                    send_assistant_turn(
                        &state,
                        workspace_id,
                        request_id,
                        selection_generation,
                        project_id,
                        conversation_id,
                        message,
                        mode,
                        attachments,
                        allow_web_search,
                        parent_run_id,
                        parent_generation,
                        events.clone(),
                        repaint.clone(),
                    )
                    .await;
                }
                RuntimeCommand::PrepareAssistantArtifact {
                    workspace_id,
                    turn_id,
                    sequence,
                    selection_generation,
                    metadata,
                    replacement_token,
                } => {
                    let artifact_id = metadata
                        .get("artifact_id")
                        .and_then(Value::as_str)
                        .map(|value| value.chars().take(128).collect::<String>());
                    let prepared = match state.client.as_ref() {
                        Some(client) => {
                            prepare_assistant_artifact(
                                client,
                                turn_id.as_str(),
                                &metadata,
                                state.cache_root.as_deref(),
                            )
                            .await
                        }
                        None => Err("backend is not connected".to_owned()),
                    };
                    match prepared {
                        Ok(prepared) => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::AssistantArtifactPrepared {
                                workspace_id,
                                turn_id,
                                sequence,
                                selection_generation,
                                kind: prepared.kind,
                                generation: prepared.generation,
                                path: prepared.path,
                                display_name: prepared.display_name,
                                triangle_count: prepared.triangle_count,
                                prepared_mesh: prepared.prepared_mesh,
                                size_bytes: prepared.size_bytes,
                                sha256: prepared.sha256,
                                replacement_token,
                            },
                        ),
                        Err(error) => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::AssistantArtifactFailed {
                                workspace_id,
                                turn_id,
                                sequence,
                                selection_generation,
                                artifact_id,
                                operation: "Verify assistant artifact".to_owned(),
                                message: sanitized_error(error),
                            },
                        ),
                    }
                }
                RuntimeCommand::CancelAssistant {
                    workspace_id,
                    request_id,
                    turn_id,
                } => match state.client.as_ref() {
                    Some(client) => match client.assistant_cancel_turn(turn_id.as_str()).await {
                        Ok(status)
                            if status.protocol_version
                                == lattice_core::ASSISTANT_PROTOCOL_VERSION
                                && status.turn_id == turn_id.as_str() =>
                        {
                            send_event(
                                &events,
                                &repaint,
                                RuntimeEvent::AssistantCancelAcknowledged {
                                    workspace_id,
                                    request_id,
                                    turn_id,
                                    status: status.status,
                                },
                            );
                        }
                        Ok(_) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Cancel assistant turn",
                            "assistant cancellation response identity did not match the request",
                        ),
                        Err(error) => send_failure(
                            &events,
                            &repaint,
                            workspace_id,
                            request_id,
                            None,
                            "Cancel assistant turn",
                            error,
                        ),
                    },
                    None => send_failure(
                        &events,
                        &repaint,
                        workspace_id,
                        request_id,
                        None,
                        "Cancel assistant turn",
                        "backend is not connected",
                    ),
                },
                RuntimeCommand::DownloadArtifact {
                    workspace_id,
                    request_id,
                    transfer_id,
                    selection_generation,
                    run_id,
                    generation,
                    artifact,
                    destination,
                    load_in_stage,
                    replacement_token,
                } => {
                    download_artifact(
                        &state,
                        workspace_id,
                        request_id,
                        transfer_id,
                        selection_generation,
                        run_id,
                        generation,
                        artifact,
                        destination,
                        load_in_stage,
                        replacement_token,
                        &events,
                        &repaint,
                    )
                    .await;
                }
                RuntimeCommand::DownloadPackage {
                    workspace_id,
                    request_id,
                    transfer_id,
                    selection_generation,
                    run_id,
                    generation,
                    destination,
                } => {
                    download_package(
                        &state,
                        workspace_id,
                        request_id,
                        transfer_id,
                        selection_generation,
                        run_id,
                        generation,
                        destination,
                        &events,
                        &repaint,
                    )
                    .await;
                }
                RuntimeCommand::Shutdown => unreachable!("shutdown is handled out of band"),
            }
        };
        tokio::select! {
            biased;
            _ = shutdown.changed() => break,
            () = execute => {}
        }
    }
    drop(commands);
    cancel_all_watches(&state.watch_registry);
    if let Some(backend) = state.backend.as_mut() {
        let _ = backend.stop();
    }
}

#[allow(clippy::too_many_arguments)]
async fn download_artifact(
    state: &RuntimeState,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    transfer_id: crate::ids::TransferId,
    selection_generation: crate::ids::SelectionGeneration,
    run_id: String,
    generation: String,
    artifact: ArtifactRecord,
    destination: Option<std::path::PathBuf>,
    load_in_stage: bool,
    replacement_token: Option<lattice_viewport::ReplacementToken>,
    events: &RuntimeEventSender,
    repaint: &egui::Context,
) {
    let Some(client) = state.client.as_ref() else {
        send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Download artifact",
            "backend is not connected",
        );
        return;
    };
    let digest_verified = artifact.sha256.is_some();
    let bytes = match artifact.sha256.as_deref() {
        Some(content_hash) => {
            client
                .artifact_bytes_by_sha256(&run_id, &artifact.name, content_hash)
                .await
        }
        None => client.artifact_bytes(&run_id, &artifact.name).await,
    };
    let bytes = match bytes {
        Ok(bytes) => bytes,
        Err(error) => {
            send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Download artifact",
                error,
            );
            return;
        }
    };
    if artifact
        .size_bytes
        .is_some_and(|expected| expected != bytes.len() as u64)
    {
        send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Download artifact",
            "artifact bytes did not match the advertised size",
        );
        return;
    }

    if let Some(destination) = destination {
        let saved_path = destination.clone();
        let saved_bytes = bytes.clone();
        match tokio::task::spawn_blocking(move || write_atomic_bytes(&destination, &saved_bytes))
            .await
        {
            Ok(Ok(())) => send_event(
                events,
                repaint,
                RuntimeEvent::ArtifactSaved {
                    workspace_id,
                    request_id,
                    transfer_id,
                    selection_generation,
                    run_id,
                    generation,
                    name: artifact.name,
                    output: crate::model::SavedOutput {
                        path: saved_path,
                        exact_bytes_preserved: true,
                        digest_verified,
                    },
                },
            ),
            Ok(Err(error)) => send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Save artifact",
                error,
            ),
            Err(error) => send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Save artifact worker",
                error,
            ),
        }
        return;
    }

    if load_in_stage {
        let display_name = artifact.name;
        let advertised_hash = artifact.sha256;
        let result = tokio::task::spawn_blocking(move || {
            prepare_remote_stl(&display_name, advertised_hash.as_deref(), &bytes).map(
                |(path, triangle_count, prepared_mesh)| {
                    (display_name, path, triangle_count, prepared_mesh)
                },
            )
        })
        .await;
        match result {
            Ok(Ok((display_name, path, triangle_count, prepared_mesh))) => send_event(
                events,
                repaint,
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
                },
            ),
            Ok(Err(error)) => send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Prepare remote STL",
                error,
            ),
            Err(error) => send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Prepare remote STL worker",
                error,
            ),
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn download_package(
    state: &RuntimeState,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    transfer_id: crate::ids::TransferId,
    selection_generation: crate::ids::SelectionGeneration,
    run_id: String,
    generation: String,
    destination: std::path::PathBuf,
    events: &RuntimeEventSender,
    repaint: &egui::Context,
) {
    let Some(client) = state.client.as_ref() else {
        send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Download package",
            "backend is not connected",
        );
        return;
    };
    let bytes = match client.package_bytes(&run_id).await {
        Ok(bytes) => bytes,
        Err(error) => {
            send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Download package",
                error,
            );
            return;
        }
    };
    let saved_path = destination.clone();
    match tokio::task::spawn_blocking(move || write_atomic_bytes(&destination, &bytes)).await {
        Ok(Ok(())) => send_event(
            events,
            repaint,
            RuntimeEvent::PackageSaved {
                workspace_id,
                request_id,
                transfer_id,
                selection_generation,
                run_id,
                generation,
                output: crate::model::SavedOutput {
                    path: saved_path,
                    exact_bytes_preserved: true,
                    digest_verified: false,
                },
            },
        ),
        Ok(Err(error)) => send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Save package",
            error,
        ),
        Err(error) => send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Save package worker",
            error,
        ),
    }
}

async fn launch(
    state: &mut RuntimeState,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    base_url: String,
    events: &RuntimeEventSender,
    repaint: &egui::Context,
) {
    let client = match LatticeClient::new(&base_url) {
        Ok(client) => client,
        Err(error) => {
            send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Validate backend address",
                error,
            );
            return;
        }
    };
    cancel_all_watches(&state.watch_registry);
    state.client = None;
    state.backend = None;
    let mut backend = BackendManager::new(client.clone());
    match backend.start_if_needed().await {
        Ok(_) => {
            let ownership = match backend.ownership() {
                BackendOwnership::Owned { .. } => BackendOwnershipState::AppOwned,
                BackendOwnership::None | BackendOwnership::External => {
                    BackendOwnershipState::External
                }
            };
            state.client = Some(client.clone());
            state.backend = Some(backend);
            send_event(
                events,
                repaint,
                RuntimeEvent::Connection {
                    workspace_id: workspace_id.clone(),
                    request_id: request_id.clone(),
                    state: ConnectionState::Ready { ownership },
                },
            );
            load_runs(client, workspace_id, request_id, events, repaint).await;
        }
        Err(error) => {
            send_event(
                events,
                repaint,
                RuntimeEvent::Connection {
                    workspace_id: workspace_id.clone(),
                    request_id: request_id.clone(),
                    state: ConnectionState::Offline {
                        reason: sanitized_error(&error),
                    },
                },
            );
            send_failure(
                events,
                repaint,
                workspace_id,
                request_id,
                None,
                "Connect or start backend",
                error,
            );
        }
    }
}

async fn refresh_runs(
    state: &RuntimeState,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    events: &RuntimeEventSender,
    repaint: &egui::Context,
) {
    match state.client.clone() {
        Some(client) => load_runs(client, workspace_id, request_id, events, repaint).await,
        None => send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Refresh runs",
            "backend is not connected",
        ),
    }
}

async fn load_runs(
    client: LatticeClient,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    events: &RuntimeEventSender,
    repaint: &egui::Context,
) {
    match client.list_runs().await {
        Ok(response) => {
            let runs = response
                .runs
                .into_iter()
                .map(|summary| {
                    let generation = summary
                        .extra
                        .get("generation")
                        .and_then(Value::as_str)
                        .map(ToOwned::to_owned);
                    let passed = summary.extra.get("passed").and_then(Value::as_bool);
                    let partial = summary
                        .extra
                        .get("partial")
                        .and_then(Value::as_bool)
                        .unwrap_or(false);
                    let refusal = summary
                        .extra
                        .get("refusal")
                        .is_some_and(|value| !value.is_null());
                    RunNode {
                        run_id: summary.id,
                        submission_id: None,
                        generation,
                        parent_run_id: summary
                            .extra
                            .get("parent")
                            .and_then(Value::as_str)
                            .map(ToOwned::to_owned),
                        title: summary.example,
                        truth: RunTruth::from_server(
                            summary.status.as_str(),
                            passed,
                            partial,
                            refusal,
                            None,
                            None,
                        ),
                        local_only: false,
                        created_at_ms: 0,
                    }
                })
                .collect();
            send_event(
                events,
                repaint,
                RuntimeEvent::RunsLoaded {
                    workspace_id,
                    request_id,
                    runs,
                },
            );
        }
        Err(error) => send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "List runs",
            error,
        ),
    }
}

#[allow(clippy::too_many_arguments)]
async fn load_run_resources(
    state: &RuntimeState,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    selection_generation: crate::ids::SelectionGeneration,
    run_id: String,
    generation: String,
    events: &RuntimeEventSender,
    repaint: &egui::Context,
) {
    let Some(client) = state.client.as_ref() else {
        send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Load run resources",
            "backend is not connected",
        );
        return;
    };
    let (run, parts, checks, report, artifacts, edit_targets) = tokio::join!(
        client.run(&run_id),
        client.parts(&run_id),
        client.checks(&run_id),
        client.report(&run_id),
        client.artifacts(&run_id),
        client.edit_targets(&run_id),
    );
    let run = match run {
        Ok(value) if value.generation.as_deref() == Some(generation.as_str()) => json_ready(value),
        Ok(_) => ResourceState::Failed("run generation did not match the selection".to_owned()),
        Err(error) => resource_error(error),
    };
    let parts = match parts {
        Ok(value) if value.generation == generation => json_ready(value),
        Ok(_) => ResourceState::Failed("parts generation did not match the selection".to_owned()),
        Err(error) => resource_error(error),
    };
    let checks = match checks {
        Ok(value) if value.generation == generation => json_ready(value),
        Ok(_) => ResourceState::Failed("checks generation did not match the selection".to_owned()),
        Err(error) => resource_error(error),
    };
    let report = match report {
        Ok(value) => ResourceState::Ready(value),
        Err(error) => resource_error(error),
    };
    let artifacts = match artifacts {
        Ok(value) if value.generation == generation => {
            let mut records = value
                .artifacts
                .into_iter()
                .map(|name| ArtifactRecord {
                    name,
                    size_bytes: None,
                    sha256: None,
                    immutable_url: None,
                    saved_path: None,
                })
                .collect::<Vec<_>>();
            for immutable in value.immutable_assets {
                if let Some(existing) = records.iter_mut().find(|item| item.name == immutable.name)
                {
                    existing.sha256 = Some(immutable.sha256);
                    existing.immutable_url = Some(immutable.url);
                } else {
                    records.push(ArtifactRecord {
                        name: immutable.name,
                        size_bytes: None,
                        sha256: Some(immutable.sha256),
                        immutable_url: Some(immutable.url),
                        saved_path: None,
                    });
                }
            }
            ResourceState::Ready(records)
        }
        Ok(_) => {
            ResourceState::Failed("artifacts generation did not match the selection".to_owned())
        }
        Err(error) => resource_error(error),
    };
    let edit_targets = match edit_targets {
        Ok(value) if value.generation == generation => ResourceState::Ready(
            value
                .targets
                .into_iter()
                .map(|target| {
                    let value_type = match &target.value {
                        Value::Bool(_) => EditValueType::Boolean,
                        Value::Number(_) => EditValueType::Number,
                        Value::String(_) => EditValueType::String,
                        _ => EditValueType::Unsupported,
                    };
                    EditTargetDraft {
                        entity: target.entity,
                        field: target.field,
                        original: target.value.clone(),
                        edited: target.value,
                        value_type,
                    }
                })
                .collect(),
        ),
        Ok(_) => ResourceState::Failed(
            "editable-values generation did not match the selection".to_owned(),
        ),
        Err(error) => resource_error(error),
    };
    send_event(
        events,
        repaint,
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
        },
    );
}

#[allow(clippy::too_many_arguments)]
async fn load_history(
    state: &RuntimeState,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    selection_generation: crate::ids::SelectionGeneration,
    run_id: String,
    generation: String,
    events: &RuntimeEventSender,
    repaint: &egui::Context,
) {
    let Some(client) = state.client.as_ref() else {
        send_failure(
            events,
            repaint,
            workspace_id,
            request_id,
            None,
            "Load design history",
            "backend is not connected",
        );
        return;
    };
    let history = match client.history_overview(&run_id).await {
        Ok(overview) if overview.generation == generation => {
            let identity = overview.repository_identity();
            let log_result = client
                .history_log(&identity, &overview.active_branch, 50)
                .await;
            let (log, detail) = match log_result {
                Ok(log) => (
                    log.commits
                        .into_iter()
                        .map(|commit| HistoryCommitView {
                            oid: commit.oid,
                            parents: commit.parents,
                            message: commit.message,
                            committed_at: commit.committed_at,
                            operation: commit.operation,
                            source_generation: commit.source_generation,
                            authored_state_sha256: commit.authored_state_sha256,
                        })
                        .collect(),
                    "History overview and log loaded".to_owned(),
                ),
                Err(error) => (
                    Vec::new(),
                    format!(
                        "Overview loaded; log unavailable: {}",
                        sanitized_error(error)
                    ),
                ),
            };
            ResourceState::Ready(HistoryView {
                project: overview.project,
                generation: overview.generation,
                active_branch: overview.active_branch,
                active_commit: overview.active_commit,
                authored_state_sha256: overview.authored_state_sha256,
                object_format: overview.object_format.as_str().to_owned(),
                oid_length: overview.oid_length,
                branches: overview
                    .branches
                    .into_iter()
                    .map(|branch| HistoryBranchView {
                        name: branch.name,
                        tip: branch.tip,
                    })
                    .collect(),
                log,
                selected_commit: None,
                comparison: None,
                merge_preview: None,
                requires_regeneration: false,
                detail,
            })
        }
        Ok(_) => ResourceState::Failed(
            "design-history generation did not match the selection".to_owned(),
        ),
        Err(error) => resource_error(error),
    };
    send_event(
        events,
        repaint,
        RuntimeEvent::HistoryLoaded {
            workspace_id,
            request_id,
            selection_generation,
            run_id,
            generation,
            history,
        },
    );
}

async fn history_repository_identity(
    client: &LatticeClient,
    run_id: &str,
) -> Result<HistoryRepositoryIdentity, ClientError> {
    Ok(client.history_overview(run_id).await?.repository_identity())
}

fn json_ready<T: serde::Serialize>(value: T) -> ResourceState<Value> {
    match serde_json::to_value(value) {
        Ok(value) => ResourceState::Ready(value),
        Err(error) => ResourceState::Failed(sanitized_error(error)),
    }
}

fn resource_error<T>(error: lattice_core::ClientError) -> ResourceState<T> {
    match error {
        lattice_core::ClientError::NotFound { .. } => {
            ResourceState::Unavailable(sanitized_error(error))
        }
        _ => ResourceState::Failed(sanitized_error(error)),
    }
}

#[allow(clippy::too_many_arguments)]
async fn create_run(
    state: &RuntimeState,
    watch_token: WatchToken,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    submission_id: crate::ids::SubmissionId,
    snapshot: SubmissionSnapshot,
    events: RuntimeEventSender,
    repaint: egui::Context,
) {
    let Some(client) = state.client.clone() else {
        finish_watch(&state.watch_registry, &request_id, watch_token);
        send_failure(
            &events,
            &repaint,
            workspace_id,
            request_id,
            Some(submission_id),
            "Create run",
            "backend is not connected",
        );
        return;
    };
    let artifacts = match read_submission_attachments(&snapshot).await {
        Ok(artifacts) => artifacts,
        Err(error) => {
            finish_watch(&state.watch_registry, &request_id, watch_token);
            send_failure(
                &events,
                &repaint,
                workspace_id,
                request_id,
                Some(submission_id),
                "Read accepted attachments",
                error,
            );
            return;
        }
    };
    let command = match snapshot.starting_point {
        StartingPoint::General => SubmissionCommand::General {
            text: snapshot.text,
            params: Map::new(),
            input_artifacts: artifacts,
        },
        StartingPoint::ElectronicsEnclosure => SubmissionCommand::Template {
            family: TemplateFamily::ElectronicsEnclosure,
            text: snapshot.text,
            params: Map::new(),
            input_artifacts: artifacts,
        },
        StartingPoint::AdapterPlate => SubmissionCommand::Template {
            family: TemplateFamily::AdapterPlate,
            text: snapshot.text,
            params: Map::new(),
            input_artifacts: artifacts,
        },
    };
    let coordinator = RunCoordinator::new(client);
    let mut handle = coordinator.submit(command);
    let cancellation = handle.cancellation();
    if !register_watch(
        &state.watch_registry,
        request_id.clone(),
        watch_token,
        None,
        cancellation,
    ) {
        return;
    }
    let watch_registry = state.watch_registry.clone();
    tokio::spawn(async move {
        let mut pending_terminal_status = None;
        while let Some(event) = handle.next_event().await {
            match event {
                lattice_core::CoordinatorEvent::Submitted { run_id } => {
                    // Bind the server identity before publishing acceptance. A successful
                    // NewProject clear may have cancelled this request while submission was in
                    // flight, in which case no old-workspace acceptance is published.
                    if !bind_watch_run(&watch_registry, &request_id, watch_token, &run_id) {
                        break;
                    }
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::RunAccepted {
                            workspace_id: workspace_id.clone(),
                            request_id: request_id.clone(),
                            submission_id: submission_id.clone(),
                            run_id,
                        },
                    );
                }
                lattice_core::CoordinatorEvent::Status { status } => {
                    // Finished normally follows with artifact truth, while Failed may follow if
                    // detail enrichment fails. Retain terminal server truth for either outcome.
                    if !should_publish_coordinator_status(&status.status) {
                        pending_terminal_status = Some(status);
                        continue;
                    }
                    let error_code = status
                        .error
                        .as_ref()
                        .and_then(|error| error.get("code"))
                        .and_then(Value::as_str);
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::RunStatus {
                            workspace_id: workspace_id.clone(),
                            request_id: request_id.clone(),
                            submission_id: Some(submission_id.clone()),
                            run_id: status.id.clone(),
                            generation: status.generation.clone(),
                            truth: RunTruth::from_server(
                                status.status.as_str(),
                                status.passed,
                                status.partial.unwrap_or(false),
                                status.refusal.is_some(),
                                None,
                                error_code,
                            ),
                            detail: None,
                        },
                    );
                }
                lattice_core::CoordinatorEvent::Finished { result } => {
                    pending_terminal_status = None;
                    let has_stl = result.artifacts.as_ref().ok().map(|artifacts| {
                        artifacts
                            .artifacts
                            .iter()
                            .any(|name| name.to_ascii_lowercase().ends_with(".stl"))
                    });
                    let status = &result.status;
                    let error_code = status
                        .error
                        .as_ref()
                        .and_then(|error| error.get("code"))
                        .and_then(Value::as_str);
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::RunStatus {
                            workspace_id: workspace_id.clone(),
                            request_id: request_id.clone(),
                            submission_id: Some(submission_id.clone()),
                            run_id: status.id.clone(),
                            generation: status.generation.clone(),
                            truth: RunTruth::from_server(
                                status.status.as_str(),
                                status.passed,
                                status.partial.unwrap_or(false),
                                status.refusal.is_some(),
                                has_stl,
                                error_code,
                            ),
                            detail: None,
                        },
                    );
                }
                lattice_core::CoordinatorEvent::PollingCancelled { .. } => {}
                lattice_core::CoordinatorEvent::TransientRetry { .. }
                | lattice_core::CoordinatorEvent::Connecting
                | lattice_core::CoordinatorEvent::Reconnected { .. } => {}
                lattice_core::CoordinatorEvent::Failed { run_id, error } => {
                    let terminal_status = pending_terminal_status.take();
                    match error {
                        lattice_core::CoordinatorError::RunFailed { status } => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::RunStatus {
                                workspace_id: workspace_id.clone(),
                                request_id: request_id.clone(),
                                submission_id: Some(submission_id.clone()),
                                run_id: status.id.clone(),
                                generation: status.generation.clone(),
                                truth: truth_from_status(&status, None),
                                detail: terminal_run_detail(&status),
                            },
                        ),
                        error => match terminal_status {
                            Some(status) => send_event(
                                &events,
                                &repaint,
                                RuntimeEvent::RunStatus {
                                    workspace_id: workspace_id.clone(),
                                    request_id: request_id.clone(),
                                    submission_id: Some(submission_id.clone()),
                                    run_id: status.id.clone(),
                                    generation: status.generation.clone(),
                                    truth: truth_from_status(&status, None),
                                    detail: Some(terminal_enrichment_failure_detail(
                                        &status, error,
                                    )),
                                },
                            ),
                            None => match run_id {
                                Some(run_id) => send_event(
                                    &events,
                                    &repaint,
                                    RuntimeEvent::RunStatus {
                                        workspace_id: workspace_id.clone(),
                                        request_id: request_id.clone(),
                                        submission_id: Some(submission_id.clone()),
                                        run_id,
                                        generation: None,
                                        truth: RunTruth::WatchingStopped,
                                        detail: Some(watch_lost_detail(error)),
                                    },
                                ),
                                None => send_failure(
                                    &events,
                                    &repaint,
                                    workspace_id.clone(),
                                    request_id.clone(),
                                    Some(submission_id.clone()),
                                    "Run coordination",
                                    error,
                                ),
                            },
                        },
                    }
                }
            }
        }
        finish_watch(&watch_registry, &request_id, watch_token);
    });
}

#[allow(clippy::too_many_arguments)]
async fn refine_run(
    state: &RuntimeState,
    watch_token: WatchToken,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    submission_id: crate::ids::SubmissionId,
    parent_run_id: String,
    parent_generation: String,
    history_branch: Option<String>,
    edits: Vec<EditTargetDraft>,
    events: RuntimeEventSender,
    repaint: egui::Context,
) {
    let Some(client) = state.client.clone() else {
        finish_watch(&state.watch_registry, &request_id, watch_token);
        send_failure(
            &events,
            &repaint,
            workspace_id,
            request_id,
            Some(submission_id),
            "Refine run",
            "backend is not connected",
        );
        return;
    };
    let edits = edits
        .into_iter()
        .map(|edit| lattice_core::Edit {
            entity: edit.entity,
            field: edit.field,
            new_value: edit.edited,
        })
        .collect::<Vec<_>>();
    let result = match history_branch {
        Some(branch) => {
            client
                .iterate_on_history_branch(&parent_run_id, Some(parent_generation), branch, edits)
                .await
        }
        None => {
            client
                .iterate(&parent_run_id, Some(parent_generation), edits)
                .await
        }
    };
    match result {
        Ok(submission) => watch_existing_run(
            state,
            watch_token,
            client,
            workspace_id,
            request_id,
            Some(submission_id),
            submission.run_id,
            events,
            repaint,
        ),
        Err(error) => {
            finish_watch(&state.watch_registry, &request_id, watch_token);
            send_failure(
                &events,
                &repaint,
                workspace_id,
                request_id,
                Some(submission_id),
                "Refine run",
                error,
            );
        }
    }
}

#[allow(clippy::too_many_arguments)]
async fn restore_history_run(
    state: &RuntimeState,
    watch_token: WatchToken,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    submission_id: crate::ids::SubmissionId,
    source_run_id: String,
    commit: String,
    branch: String,
    events: RuntimeEventSender,
    repaint: egui::Context,
) {
    let Some(client) = state.client.clone() else {
        finish_watch(&state.watch_registry, &request_id, watch_token);
        send_failure(
            &events,
            &repaint,
            workspace_id,
            request_id,
            Some(submission_id),
            "Restore history",
            "backend is not connected",
        );
        return;
    };
    let result = async {
        let identity = history_repository_identity(&client, &source_run_id).await?;
        client.restore_history(&identity, &commit, &branch).await
    }
    .await;
    match result {
        Ok(restored) => watch_existing_run(
            state,
            watch_token,
            client,
            workspace_id,
            request_id,
            Some(submission_id),
            restored.run_id,
            events,
            repaint,
        ),
        Err(error) => {
            finish_watch(&state.watch_registry, &request_id, watch_token);
            send_failure(
                &events,
                &repaint,
                workspace_id,
                request_id,
                Some(submission_id),
                "Restore history",
                error,
            );
        }
    }
}

#[allow(clippy::too_many_arguments)]
fn watch_existing_run(
    state: &RuntimeState,
    watch_token: WatchToken,
    client: LatticeClient,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    submission_id: Option<crate::ids::SubmissionId>,
    run_id: String,
    events: RuntimeEventSender,
    repaint: egui::Context,
) {
    let coordinator = RunCoordinator::new(client);
    let Ok(mut handle) = coordinator.reconnect(run_id.clone()) else {
        finish_watch(&state.watch_registry, &request_id, watch_token);
        send_failure(
            &events,
            &repaint,
            workspace_id,
            request_id,
            submission_id,
            "Watch existing run",
            "server returned an invalid run identity",
        );
        return;
    };
    let cancellation = handle.cancellation();
    if !register_watch(
        &state.watch_registry,
        request_id.clone(),
        watch_token,
        Some(run_id.clone()),
        cancellation,
    ) {
        return;
    }
    // Refine/restore HTTP completion assigns a server run before the coordinator exists. Register
    // first so a successful NewProject clear can always cancel it, then publish acceptance.
    if let Some(submission_id) = submission_id.as_ref() {
        send_event(
            &events,
            &repaint,
            RuntimeEvent::RunAccepted {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                submission_id: submission_id.clone(),
                run_id: run_id.clone(),
            },
        );
    }
    let watch_registry = state.watch_registry.clone();
    tokio::spawn(async move {
        let mut pending_terminal_status = None;
        while let Some(event) = handle.next_event().await {
            match event {
                lattice_core::CoordinatorEvent::Status { status } => {
                    // Preserve preliminary terminal truth until artifact/detail enrichment either
                    // finishes or fails; publishing it here would retire the request identity.
                    if !should_publish_coordinator_status(&status.status) {
                        pending_terminal_status = Some(status);
                        continue;
                    }
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::RunStatus {
                            workspace_id: workspace_id.clone(),
                            request_id: request_id.clone(),
                            submission_id: submission_id.clone(),
                            run_id: status.id.clone(),
                            generation: status.generation.clone(),
                            truth: truth_from_status(&status, None),
                            detail: None,
                        },
                    );
                }
                lattice_core::CoordinatorEvent::Finished { result } => {
                    pending_terminal_status = None;
                    let has_stl = result.artifacts.as_ref().ok().map(|artifacts| {
                        artifacts
                            .artifacts
                            .iter()
                            .any(|name| name.to_ascii_lowercase().ends_with(".stl"))
                    });
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::RunStatus {
                            workspace_id: workspace_id.clone(),
                            request_id: request_id.clone(),
                            submission_id: submission_id.clone(),
                            run_id: result.status.id.clone(),
                            generation: result.status.generation.clone(),
                            truth: truth_from_status(&result.status, has_stl),
                            detail: None,
                        },
                    );
                }
                lattice_core::CoordinatorEvent::Failed { run_id, error } => {
                    let terminal_status = pending_terminal_status.take();
                    match error {
                        lattice_core::CoordinatorError::RunFailed { status } => send_event(
                            &events,
                            &repaint,
                            RuntimeEvent::RunStatus {
                                workspace_id: workspace_id.clone(),
                                request_id: request_id.clone(),
                                submission_id: submission_id.clone(),
                                run_id: status.id.clone(),
                                generation: status.generation.clone(),
                                truth: truth_from_status(&status, None),
                                detail: terminal_run_detail(&status),
                            },
                        ),
                        error => match terminal_status {
                            Some(status) => send_event(
                                &events,
                                &repaint,
                                RuntimeEvent::RunStatus {
                                    workspace_id: workspace_id.clone(),
                                    request_id: request_id.clone(),
                                    submission_id: submission_id.clone(),
                                    run_id: status.id.clone(),
                                    generation: status.generation.clone(),
                                    truth: truth_from_status(&status, None),
                                    detail: Some(terminal_enrichment_failure_detail(
                                        &status, error,
                                    )),
                                },
                            ),
                            None => match (submission_id.as_ref(), run_id) {
                                (Some(submission_id), Some(run_id)) => send_event(
                                    &events,
                                    &repaint,
                                    RuntimeEvent::RunStatus {
                                        workspace_id: workspace_id.clone(),
                                        request_id: request_id.clone(),
                                        submission_id: Some(submission_id.clone()),
                                        run_id,
                                        generation: None,
                                        truth: RunTruth::WatchingStopped,
                                        detail: Some(watch_lost_detail(error)),
                                    },
                                ),
                                _ => send_failure(
                                    &events,
                                    &repaint,
                                    workspace_id.clone(),
                                    request_id.clone(),
                                    submission_id.clone(),
                                    "Watch existing run",
                                    error,
                                ),
                            },
                        },
                    }
                }
                lattice_core::CoordinatorEvent::Connecting
                | lattice_core::CoordinatorEvent::Submitted { .. }
                | lattice_core::CoordinatorEvent::Reconnected { .. }
                | lattice_core::CoordinatorEvent::TransientRetry { .. }
                | lattice_core::CoordinatorEvent::PollingCancelled { .. } => {}
            }
        }
        finish_watch(&watch_registry, &request_id, watch_token);
    });
}

fn truth_from_status(status: &lattice_core::RunStatusResponse, has_stl: Option<bool>) -> RunTruth {
    let error_code = status
        .error
        .as_ref()
        .and_then(|error| error.get("code"))
        .and_then(Value::as_str);
    RunTruth::from_server(
        status.status.as_str(),
        status.passed,
        status.partial.unwrap_or(false),
        status.refusal.is_some(),
        has_stl,
        error_code,
    )
}

fn should_publish_coordinator_status(status: &lattice_core::RunStatus) -> bool {
    // Finished is followed by artifact-aware Finished; error is followed by Failed with the
    // sanitized coordinator detail. Cache either preliminary terminal status so the reducer's
    // request identity remains live through enrichment.
    !status.is_terminal()
}

fn terminal_run_detail(status: &lattice_core::RunStatusResponse) -> Option<String> {
    let error = status.error.as_ref();
    let code = error
        .and_then(|value| value.get("code"))
        .and_then(Value::as_str);
    let message = error
        .and_then(|value| value.get("message").or_else(|| value.get("detail")))
        .and_then(Value::as_str);
    let recovery = status.recovery_reason.as_deref();
    let detail = match (code, message, recovery) {
        (Some(code), Some(message), Some(recovery)) => {
            format!("{code}: {message}; recovery: {recovery}")
        }
        (Some(code), Some(message), None) => format!("{code}: {message}"),
        (Some(code), None, Some(recovery)) => format!("{code}; recovery: {recovery}"),
        (Some(code), None, None) => code.to_owned(),
        (None, Some(message), Some(recovery)) => format!("{message}; recovery: {recovery}"),
        (None, Some(message), None) => message.to_owned(),
        (None, None, Some(recovery)) => recovery.to_owned(),
        (None, None, None) => return None,
    };
    Some(sanitized_error(detail))
}

fn terminal_enrichment_failure_detail(
    status: &lattice_core::RunStatusResponse,
    error: impl std::fmt::Display,
) -> String {
    let enrichment =
        format!("Terminal status is authoritative, but run detail enrichment failed: {error}");
    match terminal_run_detail(status) {
        Some(detail) => sanitized_error(format!("{detail}; {enrichment}")),
        None => sanitized_error(enrichment),
    }
}

fn watch_lost_detail(error: impl std::fmt::Display) -> String {
    sanitized_error(format!(
        "Run status polling stopped locally: {error}; the server may continue"
    ))
}

fn parse_assistant_capability(value: &Value) -> ResourceState<AssistantCapability> {
    if value.get("protocol_version").and_then(Value::as_u64)
        != Some(u64::from(lattice_core::ASSISTANT_PROTOCOL_VERSION))
    {
        return ResourceState::Failed("assistant protocol is unsupported".to_owned());
    }
    let provider_available = value
        .pointer("/assistant/available")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let search_available = value
        .pointer("/research/search")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let reader_available = value
        .pointer("/research/read")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let upload_available = value
        .pointer("/attachments/upload")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    ResourceState::Ready(AssistantCapability {
        provider_available,
        search_available,
        reader_available,
        upload_available,
        detail: format!(
            "assistant {}; search {}; reader {}; attachment upload {}",
            availability_word(provider_available),
            availability_word(search_available),
            availability_word(reader_available),
            availability_word(upload_available),
        ),
    })
}

fn availability_word(value: bool) -> &'static str {
    if value { "available" } else { "unavailable" }
}

#[allow(clippy::too_many_arguments)]
async fn send_assistant_turn(
    state: &RuntimeState,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    selection_generation: crate::ids::SelectionGeneration,
    project_id: crate::ids::ProjectId,
    conversation_id: crate::ids::ConversationId,
    message: String,
    mode: StudioMode,
    attachments: Vec<Attachment>,
    allow_web_search: bool,
    parent_run_id: Option<String>,
    parent_generation: Option<String>,
    events: RuntimeEventSender,
    repaint: egui::Context,
) {
    let Some(client) = state.client.clone() else {
        send_failure(
            &events,
            &repaint,
            workspace_id,
            request_id,
            None,
            "Start assistant turn",
            "backend is not connected",
        );
        return;
    };
    let uploaded = match upload_assistant_attachments(&client, attachments).await {
        Ok(uploaded) => uploaded,
        Err(error) => {
            send_failure(
                &events,
                &repaint,
                workspace_id,
                request_id,
                None,
                "Upload assistant attachments",
                error,
            );
            return;
        }
    };
    let request = lattice_core::AssistantTurnRequest {
        protocol_version: lattice_core::ASSISTANT_PROTOCOL_VERSION,
        idempotency_key: request_id.to_string(),
        workspace_id: Some(workspace_id.to_string()),
        project_id: Some(project_id.to_string()),
        conversation_id: conversation_id.to_string(),
        message,
        mode: match mode {
            StudioMode::Autopilot => lattice_core::AssistantMode::Autopilot,
            StudioMode::Advanced => lattice_core::AssistantMode::Advanced,
        },
        attachments: uploaded,
        allow_web_search,
        engineering_settings: None,
        parent_generation,
        parent_version: parent_run_id,
    };
    let status = match client.assistant_start_turn(&request).await {
        Ok(status) => status,
        Err(error) => {
            send_failure(
                &events,
                &repaint,
                workspace_id,
                request_id,
                None,
                "Start assistant turn",
                error,
            );
            return;
        }
    };
    if status.protocol_version != lattice_core::ASSISTANT_PROTOCOL_VERSION
        || status.workspace_id.as_deref() != request.workspace_id.as_deref()
        || status.project_id.as_deref() != request.project_id.as_deref()
        || status.conversation_id != request.conversation_id
        || status.mode != request.mode
        || status.allow_web_search != request.allow_web_search
        || status.attachments != request.attachments
        || status.parent_generation != request.parent_generation
        || status.parent_version != request.parent_version
    {
        send_failure(
            &events,
            &repaint,
            workspace_id,
            request_id,
            None,
            "Start assistant turn",
            "assistant response identity did not match the request",
        );
        return;
    }
    let turn_id = match crate::ids::TurnId::parse(status.turn_id.clone()) {
        Ok(turn_id) => turn_id,
        Err(error) => {
            send_failure(
                &events,
                &repaint,
                workspace_id,
                request_id,
                None,
                "Start assistant turn",
                error,
            );
            return;
        }
    };
    send_event(
        &events,
        &repaint,
        RuntimeEvent::AssistantTurnStarted {
            workspace_id: workspace_id.clone(),
            request_id,
            turn_id: turn_id.clone(),
        },
    );
    stream_assistant_turn(AssistantStreamContext {
        client,
        workspace_id,
        turn_id,
        selection_generation,
        // A newly accepted local transcript has no frames yet, even if the POST completed
        // synchronously and reports a nonzero server cursor. Replay from the beginning; the
        // reducer's monotonic sequence gate deduplicates any reconnect overlap.
        after: None,
        events,
        repaint,
    });
}

async fn upload_assistant_attachments(
    client: &LatticeClient,
    attachments: Vec<Attachment>,
) -> Result<Vec<lattice_core::AssistantAttachmentRef>, String> {
    let mut uploaded = Vec::with_capacity(attachments.len());
    for attachment in attachments {
        let attachment_for_read = attachment.clone();
        let bytes =
            tokio::task::spawn_blocking(move || accepted_attachment_bytes(&attachment_for_read))
                .await
                .map_err(sanitized_error)??;
        let result = client
            .assistant_upload_attachment(
                &attachment.display_name,
                &bytes,
                Some(attachment_media_type(&attachment.path)),
            )
            .await
            .map_err(sanitized_error)?;
        if result.protocol_version != lattice_core::ASSISTANT_PROTOCOL_VERSION
            || result.sha256 != attachment.sha256
            || result.display_filename != attachment.display_name
            || result.size_bytes != bytes.len()
        {
            return Err("assistant upload response did not match the selected bytes".to_owned());
        }
        uploaded.push(lattice_core::AssistantAttachmentRef {
            attachment_id: result.attachment_id,
            sha256: result.sha256,
            display_filename: result.display_filename,
            media_type: result.media_type,
            size_bytes: result.size_bytes,
            kind: result.kind,
        });
    }
    Ok(uploaded)
}

fn attachment_media_type(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|extension| extension.to_str())
        .map(str::to_ascii_lowercase)
        .as_deref()
    {
        Some("stl") => "model/stl",
        Some("step" | "stp") => "model/step",
        Some("png") => "image/png",
        Some("jpg" | "jpeg") => "image/jpeg",
        Some("webp") => "image/webp",
        Some("pdf") => "application/pdf",
        Some("json" | "latticeproject" | "latticewin") => "application/json",
        Some("csv") => "text/csv",
        Some("md") => "text/markdown",
        _ => "text/plain",
    }
}

struct AssistantStreamContext {
    client: LatticeClient,
    workspace_id: crate::ids::WorkspaceId,
    turn_id: crate::ids::TurnId,
    selection_generation: crate::ids::SelectionGeneration,
    after: Option<u64>,
    events: RuntimeEventSender,
    repaint: egui::Context,
}

fn stream_assistant_turn(context: AssistantStreamContext) {
    let AssistantStreamContext {
        client,
        workspace_id,
        turn_id,
        selection_generation,
        after,
        events,
        repaint,
    } = context;
    tokio::spawn(async move {
        const MAX_RECONNECTS_WITHOUT_PROGRESS: u32 = 5;
        let mut cursor = after;
        let mut reconnects_without_progress = 0_u32;
        loop {
            let (frames_tx, mut frames_rx) = tokio::sync::mpsc::channel(64);
            let stream_client = client.clone();
            let stream_turn = turn_id.to_string();
            let stream_cursor = cursor;
            let producer = tokio::spawn(async move {
                stream_client
                    .stream_assistant_events(&stream_turn, stream_cursor, frames_tx)
                    .await
            });
            let mut made_progress = false;
            let mut terminal = false;
            while let Some(frame) = frames_rx.recv().await {
                made_progress = true;
                cursor = Some(frame.sequence);
                terminal = matches!(
                    frame.event_type.as_str(),
                    "completed" | "canceled" | "failed"
                );
                let data = frame.data.as_object().cloned().unwrap_or_default();
                send_event(
                    &events,
                    &repaint,
                    RuntimeEvent::AssistantFrame {
                        workspace_id: workspace_id.clone(),
                        turn_id: turn_id.clone(),
                        sequence: frame.sequence,
                        event_type: frame.event_type.clone(),
                        data,
                    },
                );
                if frame.event_type == "artifact_ready" && frame.data.get("artifact_id").is_some() {
                    send_event(
                        &events,
                        &repaint,
                        RuntimeEvent::AssistantArtifactAnnounced {
                            workspace_id: workspace_id.clone(),
                            turn_id: turn_id.clone(),
                            sequence: frame.sequence,
                            selection_generation,
                            metadata: frame.data.clone(),
                        },
                    );
                }
            }
            let stream_result = match producer.await {
                Ok(result) => result.map_err(sanitized_error),
                Err(error) => Err(sanitized_error(error)),
            };
            if terminal {
                return;
            }
            if made_progress {
                reconnects_without_progress = 0;
            } else {
                reconnects_without_progress = reconnects_without_progress.saturating_add(1);
            }
            if reconnects_without_progress >= MAX_RECONNECTS_WITHOUT_PROGRESS {
                let message = stream_result.err().unwrap_or_else(|| {
                    "assistant event stream closed before terminal truth".to_owned()
                });
                send_event(
                    &events,
                    &repaint,
                    RuntimeEvent::AssistantError {
                        workspace_id,
                        turn_id,
                        selection_generation: None,
                        operation: "Replay assistant events".to_owned(),
                        message,
                        terminal: true,
                    },
                );
                return;
            }
            let exponent = reconnects_without_progress.min(4);
            let delay_ms = 250_u64.saturating_mul(1_u64 << exponent);
            tokio::time::sleep(std::time::Duration::from_millis(delay_ms)).await;
        }
    });
}

struct PreparedAssistantArtifact {
    kind: String,
    generation: String,
    path: std::path::PathBuf,
    display_name: String,
    triangle_count: Option<u64>,
    prepared_mesh: Option<lattice_viewport::PreparedMesh>,
    size_bytes: u64,
    sha256: String,
}

async fn prepare_assistant_artifact(
    client: &LatticeClient,
    turn_id: &str,
    metadata: &Value,
    cache_root: Option<&Path>,
) -> Result<PreparedAssistantArtifact, String> {
    let bytes = client
        .assistant_artifact_bytes(turn_id, metadata)
        .await
        .map_err(sanitized_error)?;
    let kind = metadata
        .get("kind")
        .and_then(Value::as_str)
        .ok_or_else(|| "assistant artifact kind is missing".to_owned())?
        .to_owned();
    let artifact_id = metadata
        .get("artifact_id")
        .and_then(Value::as_str)
        .ok_or_else(|| "assistant artifact identity is missing".to_owned())?;
    let generation = metadata
        .get("generation")
        .and_then(Value::as_str)
        .ok_or_else(|| "assistant artifact generation is missing".to_owned())?
        .to_owned();
    let sha256 = metadata
        .get("sha256")
        .and_then(Value::as_str)
        .ok_or_else(|| "assistant artifact hash is missing".to_owned())?
        .to_owned();
    let extension = match kind.as_str() {
        "stl" => "stl",
        "step" => "step",
        _ => return Err("assistant artifact kind is unsupported".to_owned()),
    };
    let display_name = format!("{artifact_id}.{extension}");
    let (triangle_count, prepared_mesh) = if kind == "stl" {
        let prepared =
            lattice_viewport::prepare_stl(display_name.clone(), &bytes).map_err(sanitized_error)?;
        let triangle_count = Some(
            u64::try_from(prepared.triangle_count())
                .map_err(|_| "assistant STL triangle count is unsupported".to_owned())?,
        );
        (triangle_count, Some(prepared))
    } else {
        (None, None)
    };
    let path = match cache_root {
        Some(cache_root) => write_assistant_cache_in(
            &cache_root.join("assistant-artifacts"),
            &sha256,
            extension,
            &bytes,
        ),
        None => write_assistant_cache(&sha256, extension, &bytes),
    }
    .map_err(sanitized_error)?;
    Ok(PreparedAssistantArtifact {
        kind,
        generation,
        path,
        display_name,
        triangle_count,
        prepared_mesh,
        size_bytes: u64::try_from(bytes.len())
            .map_err(|_| "assistant artifact size is unsupported".to_owned())?,
        sha256,
    })
}

fn write_assistant_cache(
    sha256: &str,
    extension: &str,
    bytes: &[u8],
) -> std::io::Result<std::path::PathBuf> {
    let directories = directories::ProjectDirs::from("com", "Lattice", "Lattice")
        .ok_or_else(|| std::io::Error::other("application cache directory is unavailable"))?;
    let directory = directories.cache_dir().join("assistant-artifacts");
    write_assistant_cache_in(&directory, sha256, extension, bytes)
}

fn write_assistant_cache_in(
    directory: &Path,
    sha256: &str,
    extension: &str,
    bytes: &[u8],
) -> std::io::Result<std::path::PathBuf> {
    std::fs::create_dir_all(directory)?;
    let destination = directory.join(format!("{sha256}.{extension}"));
    if destination.exists() {
        let existing = read_bounded(&destination, 64 * 1024 * 1024)?;
        if sha256_hex(&existing) == sha256 {
            return Ok(destination);
        }
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            "cached assistant artifact failed integrity verification",
        ));
    }
    let temporary = directory.join(format!(".{sha256}.{}.tmp", uuid::Uuid::new_v4()));
    let mut file = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&temporary)?;
    use std::io::Write as _;
    file.write_all(bytes)?;
    file.flush()?;
    file.sync_all()?;
    drop(file);
    match std::fs::rename(&temporary, &destination) {
        Ok(()) => Ok(destination),
        Err(error) if destination.exists() => {
            let _ = std::fs::remove_file(&temporary);
            let existing = read_bounded(&destination, 64 * 1024 * 1024)?;
            if sha256_hex(&existing) == sha256 {
                Ok(destination)
            } else {
                Err(error)
            }
        }
        Err(error) => {
            let _ = std::fs::remove_file(&temporary);
            Err(error)
        }
    }
}

async fn read_submission_attachments(
    snapshot: &SubmissionSnapshot,
) -> Result<Vec<InputArtifact>, String> {
    let attachments = snapshot.attachments.clone();
    tokio::task::spawn_blocking(move || {
        attachments
            .into_iter()
            .map(|attachment| {
                let bytes = accepted_attachment_bytes(&attachment)?;
                Ok(InputArtifact::new(
                    attachment.display_name,
                    attachment.kind,
                    bytes,
                ))
            })
            .collect()
    })
    .await
    .map_err(sanitized_error)?
}

fn accepted_attachment_bytes(attachment: &Attachment) -> Result<Vec<u8>, String> {
    let bytes = if attachment.session_bytes.is_empty() {
        read_bounded(&attachment.path, MAX_ATTACHMENT_BYTES).map_err(sanitized_error)?
    } else {
        attachment.session_bytes.clone()
    };
    if bytes.len() as u64 != attachment.size_bytes || sha256_hex(&bytes) != attachment.sha256 {
        return Err(format!(
            "attachment {} changed after selection; choose it again",
            attachment.display_name
        ));
    }
    Ok(bytes)
}

fn prepare_local_stl(path: &Path) -> Result<(String, u64, lattice_viewport::PreparedMesh), String> {
    let name = display_filename(path).map_err(|error| error.to_string())?;
    let bytes = read_bounded(path, MAX_LOCAL_STL_BYTES).map_err(sanitized_error)?;
    let prepared = lattice_viewport::prepare_stl(name.clone(), &bytes).map_err(sanitized_error)?;
    let triangles = u64::try_from(prepared.triangle_count())
        .map_err(|_| "STL triangle count is unsupported".to_owned())?;
    Ok((name, triangles, prepared))
}

type PreparedStlBatch = (
    Vec<PathBuf>,
    Vec<String>,
    Vec<u64>,
    Vec<lattice_viewport::PreparedMesh>,
);

fn prepare_local_stls(paths: Vec<PathBuf>) -> Result<PreparedStlBatch, String> {
    if paths.is_empty() {
        return Err("an STL batch must contain at least one file".to_owned());
    }
    if paths.len() > lattice_viewport::MAX_SCENE_MESHES {
        return Err(format!(
            "an STL batch contains {} files; the scene limit is {}",
            paths.len(),
            lattice_viewport::MAX_SCENE_MESHES
        ));
    }
    let mut raw_bytes = 0_u64;
    let mut expanded_bytes = 0_usize;
    let mut prepared_paths = Vec::with_capacity(paths.len());
    let mut display_names = Vec::with_capacity(paths.len());
    let mut triangle_counts = Vec::with_capacity(paths.len());
    let mut prepared_meshes = Vec::with_capacity(paths.len());
    for path in paths {
        let size = std::fs::metadata(&path).map_err(sanitized_error)?.len();
        validate_file_size("local STL", size, MAX_LOCAL_STL_BYTES)
            .map_err(|error| error.to_string())?;
        raw_bytes = raw_bytes.saturating_add(size);
        if raw_bytes > MAX_LOCAL_STL_BATCH_BYTES {
            return Err(format!(
                "the STL batch exceeds the {MAX_LOCAL_STL_BATCH_BYTES} byte limit"
            ));
        }
        let (display_name, triangle_count, prepared_mesh) = prepare_local_stl(&path)?;
        expanded_bytes = expanded_bytes.saturating_add(prepared_mesh.expanded_byte_count());
        if expanded_bytes > lattice_viewport::MAX_SCENE_EXPANDED_BYTES {
            return Err(format!(
                "the STL batch expands beyond the {} byte scene limit",
                lattice_viewport::MAX_SCENE_EXPANDED_BYTES
            ));
        }
        prepared_paths.push(path);
        display_names.push(display_name);
        triangle_counts.push(triangle_count);
        prepared_meshes.push(prepared_mesh);
    }
    Ok((
        prepared_paths,
        display_names,
        triangle_counts,
        prepared_meshes,
    ))
}

fn prepare_remote_stl(
    display_name: &str,
    advertised_hash: Option<&str>,
    bytes: &[u8],
) -> Result<(std::path::PathBuf, u64, lattice_viewport::PreparedMesh), String> {
    let directories = directories::ProjectDirs::from("com", "Lattice", "Lattice")
        .ok_or_else(|| "application cache directory is unavailable".to_owned())?;
    prepare_remote_stl_in_cache(
        display_name,
        advertised_hash,
        bytes,
        directories.cache_dir(),
    )
}

fn prepare_remote_stl_in_cache(
    display_name: &str,
    advertised_hash: Option<&str>,
    bytes: &[u8],
    cache_root: &Path,
) -> Result<(std::path::PathBuf, u64, lattice_viewport::PreparedMesh), String> {
    if !display_name.to_ascii_lowercase().ends_with(".stl") {
        return Err("only STL artifacts can be loaded into the Stage".to_owned());
    }
    validate_file_size("remote STL", bytes.len() as u64, MAX_LOCAL_STL_BYTES)
        .map_err(|error| error.to_string())?;
    let actual_hash = sha256_hex(bytes);
    if let Some(expected_hash) = advertised_hash
        && expected_hash != actual_hash
    {
        return Err("remote STL bytes failed authoritative SHA-256 verification".to_owned());
    }
    let prepared =
        lattice_viewport::prepare_stl(display_name.to_owned(), bytes).map_err(sanitized_error)?;
    let triangles = u64::try_from(prepared.triangle_count())
        .map_err(|_| "remote STL triangle count is unsupported".to_owned())?;
    let destination = cache_root
        .join("run-artifacts")
        .join(format!("{actual_hash}.stl"));
    if destination.exists() {
        let existing = read_bounded(&destination, MAX_LOCAL_STL_BYTES).map_err(sanitized_error)?;
        if sha256_hex(&existing) != actual_hash {
            return Err("cached remote STL failed integrity verification".to_owned());
        }
    } else {
        write_atomic_bytes(&destination, bytes).map_err(sanitized_error)?;
    }
    Ok((destination, triangles, prepared))
}

fn prepare_attachment(path: &Path) -> Result<Attachment, String> {
    let name = display_filename(path).map_err(|error| error.to_string())?;
    let kind = attachment_kind(path).map_err(|error| error.to_string())?;
    let bytes = read_bounded(path, MAX_ATTACHMENT_BYTES).map_err(sanitized_error)?;
    validate_file_size("attachment", bytes.len() as u64, MAX_ATTACHMENT_BYTES)
        .map_err(|error| error.to_string())?;
    Ok(Attachment {
        path: path.to_path_buf(),
        display_name: name,
        kind: kind.to_owned(),
        size_bytes: bytes.len() as u64,
        sha256: sha256_hex(&bytes),
        state: AttachmentState::Pending,
        session_bytes: bytes,
    })
}

fn read_bounded(path: &Path, limit: u64) -> std::io::Result<Vec<u8>> {
    let file = File::open(path)?;
    let size = file.metadata()?.len();
    if size == 0 || size > limit {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            format!("file must contain between 1 and {limit} bytes"),
        ));
    }
    let mut bytes = Vec::with_capacity(usize::try_from(size).unwrap_or(0));
    file.take(limit.saturating_add(1)).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > limit {
        return Err(std::io::Error::new(
            std::io::ErrorKind::InvalidData,
            format!("file exceeds the {limit} byte limit"),
        ));
    }
    Ok(bytes)
}

fn sha256_hex(bytes: &[u8]) -> String {
    digest(&SHA256, bytes)
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn send_event(events: &RuntimeEventSender, repaint: &egui::Context, event: RuntimeEvent) {
    if events.send(event).is_ok() {
        repaint.request_repaint();
    }
}

fn send_failure(
    events: &RuntimeEventSender,
    repaint: &egui::Context,
    workspace_id: crate::ids::WorkspaceId,
    request_id: crate::ids::RequestId,
    submission_id: Option<crate::ids::SubmissionId>,
    operation: &str,
    error: impl std::fmt::Display,
) {
    send_event(
        events,
        repaint,
        RuntimeEvent::Failed {
            workspace_id,
            request_id,
            submission_id,
            operation: operation.to_owned(),
            message: sanitized_error(error),
        },
    );
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    const ASCII_TRIANGLE: &[u8] = br#"solid triangle
facet normal 0 0 1
  outer loop
    vertex 0 0 0
    vertex 2 0 0
    vertex 0 2 0
  endloop
endfacet
endsolid triangle
"#;

    #[test]
    fn only_nonterminal_coordinator_statuses_publish_directly() {
        assert!(should_publish_coordinator_status(
            &lattice_core::RunStatus::new("running")
        ));
        assert!(!should_publish_coordinator_status(
            &lattice_core::RunStatus::new("finished")
        ));
        assert!(!should_publish_coordinator_status(
            &lattice_core::RunStatus::new("error")
        ));
    }

    #[test]
    fn bounded_reader_rejects_empty_and_oversized_files() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let empty = directory.path().join("empty.txt");
        File::create(&empty).expect("create empty");
        assert!(read_bounded(&empty, 10).is_err());
        let oversized = directory.path().join("oversized.txt");
        let mut file = File::create(&oversized).expect("create oversized");
        file.write_all(b"01234567890").expect("write oversized");
        assert!(read_bounded(&oversized, 10).is_err());
    }

    #[test]
    fn attachment_hash_is_content_addressed() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let path = directory.path().join("notes.md");
        std::fs::write(&path, b"engineering note").expect("write attachment");
        let attachment = prepare_attachment(&path).expect("prepare attachment");
        assert_eq!(attachment.kind, "document");
        assert_eq!(attachment.sha256.len(), 64);
        assert_eq!(attachment.state, AttachmentState::Pending);
        assert_eq!(attachment.session_bytes, b"engineering note");

        std::fs::write(&path, b"changed after selection").expect("change source");
        assert_eq!(
            accepted_attachment_bytes(&attachment).expect("session snapshot remains immutable"),
            b"engineering note"
        );
    }

    #[test]
    fn assistant_capability_defaults_missing_provider_features_to_unavailable() {
        let parsed = parse_assistant_capability(&serde_json::json!({
            "protocol_version": lattice_core::ASSISTANT_PROTOCOL_VERSION,
            "assistant": {},
            "research": {"search": true}
        }));
        assert!(matches!(
            parsed,
            ResourceState::Ready(AssistantCapability {
                provider_available: false,
                search_available: true,
                reader_available: false,
                upload_available: false,
                ..
            })
        ));
        assert!(matches!(
            parse_assistant_capability(&serde_json::json!({"protocol_version": 999})),
            ResourceState::Failed(message) if message == "assistant protocol is unsupported"
        ));
    }

    #[test]
    fn remote_stl_cache_is_content_addressed_and_rejects_digest_mismatch() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let digest = sha256_hex(ASCII_TRIANGLE);
        let (path, triangles, prepared_mesh) = prepare_remote_stl_in_cache(
            "triangle.stl",
            Some(&digest),
            ASCII_TRIANGLE,
            directory.path(),
        )
        .expect("prepare verified STL");
        assert_eq!(triangles, 1);
        assert_eq!(prepared_mesh.triangle_count(), 1);
        assert_eq!(
            path.file_name().and_then(|name| name.to_str()),
            Some(&*format!("{digest}.stl"))
        );
        assert_eq!(std::fs::read(&path).expect("read cache"), ASCII_TRIANGLE);

        let error = prepare_remote_stl_in_cache(
            "triangle.stl",
            Some(&"0".repeat(64)),
            ASCII_TRIANGLE,
            directory.path(),
        )
        .expect_err("digest mismatch must fail");
        assert!(error.contains("SHA-256"));
        assert_eq!(
            std::fs::read(path).expect("prior cache retained"),
            ASCII_TRIANGLE
        );
    }

    #[test]
    fn multi_mesh_preparation_is_one_bounded_batch() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let left = directory.path().join("left.stl");
        let right = directory.path().join("right.stl");
        std::fs::write(&left, ASCII_TRIANGLE).expect("write left STL");
        std::fs::write(&right, ASCII_TRIANGLE).expect("write right STL");
        let (paths, names, triangles, meshes) =
            prepare_local_stls(vec![left.clone(), right.clone()]).expect("prepare STL batch");
        assert_eq!(paths, vec![left, right]);
        assert_eq!(names, vec!["left.stl", "right.stl"]);
        assert_eq!(triangles, vec![1, 1]);
        assert_eq!(meshes.len(), 2);
        assert!(
            meshes
                .iter()
                .map(lattice_viewport::PreparedMesh::expanded_byte_count)
                .sum::<usize>()
                <= lattice_viewport::MAX_SCENE_EXPANDED_BYTES
        );
    }

    #[test]
    fn one_slot_stage_handoff_drains_turn_identity_before_prepared_geometry() {
        let (general_tx, general_rx) = crossbeam_channel::bounded(EVENT_CAPACITY);
        let (stage_tx, stage_rx) = crossbeam_channel::bounded(STAGE_EVENT_CAPACITY);
        assert_eq!(stage_tx.capacity(), Some(1));
        let sender = RuntimeEventSender {
            general: general_tx,
            stage: stage_tx,
        };
        let workspace_id = crate::ids::WorkspaceId::parse("ws-causal-drain").expect("workspace");
        let turn_id = crate::ids::TurnId::parse("turn-causal-drain").expect("turn");
        sender
            .send(RuntimeEvent::AssistantTurnStarted {
                workspace_id: workspace_id.clone(),
                request_id: crate::ids::RequestId::parse("req-causal-drain").expect("request"),
                turn_id: turn_id.clone(),
            })
            .expect("enqueue turn identity");
        sender
            .send(RuntimeEvent::AssistantArtifactPrepared {
                workspace_id,
                turn_id,
                sequence: 1,
                selection_generation: crate::ids::SelectionGeneration::default(),
                kind: "stl".to_owned(),
                generation: "gen-causal".to_owned(),
                path: PathBuf::from("causal.stl"),
                display_name: "causal.stl".to_owned(),
                triangle_count: Some(1),
                prepared_mesh: Some(
                    lattice_viewport::prepare_stl("causal.stl".to_owned(), ASCII_TRIANGLE)
                        .expect("prepare causal mesh"),
                ),
                size_bytes: ASCII_TRIANGLE.len() as u64,
                sha256: sha256_hex(ASCII_TRIANGLE),
                replacement_token: None,
            })
            .expect("enqueue prepared artifact");
        let (commands, commands_rx) = tokio::sync::mpsc::channel(1);
        let (shutdown, _shutdown_rx) = tokio::sync::watch::channel(false);
        let bridge = RuntimeBridge {
            commands,
            shutdown,
            watch_registry: Arc::new(Mutex::new(WatchRegistry::default())),
            events: Some(general_rx),
            stage_events: Some(stage_rx),
            thread: None,
        };
        let drained = bridge.drain().collect::<Vec<_>>();
        assert!(matches!(
            drained.first(),
            Some(RuntimeEvent::AssistantTurnStarted { .. })
        ));
        assert!(matches!(
            drained.get(1),
            Some(RuntimeEvent::AssistantArtifactPrepared {
                prepared_mesh: Some(_),
                ..
            })
        ));
        drop(commands_rx);
        drop(bridge);
    }

    #[tokio::test]
    async fn watch_registration_and_request_cancellation_are_atomic_across_run_id_assignment() {
        fn cancellation_for(run_id: &str) -> (lattice_core::RunHandle, PollCancellation) {
            let client = LatticeClient::new("http://127.0.0.1:1").expect("test client");
            let handle = RunCoordinator::new(client)
                .reconnect(run_id)
                .expect("valid test run identity");
            let cancellation = handle.cancellation();
            (handle, cancellation)
        }

        // Queued command: NewProject records cancellation before the runtime can register a
        // coordinator. The later actual server run identity must not bypass that request tombstone.
        let registry = Arc::new(Mutex::new(WatchRegistry::default()));
        let queued_request =
            crate::ids::RequestId::parse("req-queued-new-project").expect("request");
        let queued_token =
            admit_watch_request(&registry, queued_request.clone()).expect("admit queued request");
        assert!(!cancel_registered_watch(
            &registry,
            "pending-submission",
            Some(&queued_request),
        ));
        let (_queued_handle, queued_cancellation) = cancellation_for("run-server-assigned");
        assert!(!register_watch(
            &registry,
            queued_request.clone(),
            queued_token,
            Some("run-server-assigned".to_owned()),
            queued_cancellation.clone(),
        ));
        assert!(queued_cancellation.is_cancelled());
        let registry_state = registry.lock().expect("watch registry");
        assert!(registry_state.active.is_empty());
        assert!(
            !registry_state
                .cancelled_requests
                .contains_key(&queued_request)
        );
        drop(registry_state);

        // In-flight create: registration precedes RunAccepted and has no run identity yet. The
        // request ID still finds and cancels it even though NewProject captured a pending run ID.
        let registry = Arc::new(Mutex::new(WatchRegistry::default()));
        let inflight_request =
            crate::ids::RequestId::parse("req-inflight-new-project").expect("request");
        let inflight_token = admit_watch_request(&registry, inflight_request.clone())
            .expect("admit in-flight request");
        let (_inflight_handle, inflight_cancellation) = cancellation_for("run-inflight-source");
        assert!(register_watch(
            &registry,
            inflight_request.clone(),
            inflight_token,
            None,
            inflight_cancellation.clone(),
        ));
        assert!(cancel_registered_watch(
            &registry,
            "pending-different-from-server",
            Some(&inflight_request),
        ));
        assert!(inflight_cancellation.is_cancelled());
        assert!(!bind_watch_run(
            &registry,
            &inflight_request,
            inflight_token,
            "run-event-arrived-after-cancel",
        ));
        assert!(registry.lock().expect("watch registry").active.is_empty());

        // Existing watch: registration and cancellation use the same lock, so either ordering
        // leaves no live coordinator.
        let registry = Arc::new(Mutex::new(WatchRegistry::default()));
        let existing_request = crate::ids::RequestId::parse("req-existing-watch").expect("request");
        let existing_token =
            admit_watch_request(&registry, existing_request.clone()).expect("admit existing watch");
        let (_existing_handle, existing_cancellation) = cancellation_for("run-existing-watch");
        assert!(register_watch(
            &registry,
            existing_request.clone(),
            existing_token,
            Some("run-existing-watch".to_owned()),
            existing_cancellation.clone(),
        ));
        assert!(cancel_registered_watch(
            &registry,
            "run-existing-watch",
            Some(&existing_request),
        ));
        assert!(existing_cancellation.is_cancelled());
        assert!(registry.lock().expect("watch registry").active.is_empty());

        // A second request for the same server run atomically retires every identity owned by the
        // displaced task; its eventual delayed finish cannot retain an admission lease.
        let registry = Arc::new(Mutex::new(WatchRegistry::default()));
        let displaced_request =
            crate::ids::RequestId::parse("req-displaced-watch").expect("request");
        let winning_request = crate::ids::RequestId::parse("req-winning-watch").expect("request");
        let displaced_token = admit_watch_request(&registry, displaced_request.clone())
            .expect("admit displaced watch");
        let winning_token =
            admit_watch_request(&registry, winning_request.clone()).expect("admit winning watch");
        let (_displaced_handle, displaced_cancellation) = cancellation_for("run-shared-watch");
        let (_winning_handle, winning_cancellation) = cancellation_for("run-winning-source");
        assert!(register_watch(
            &registry,
            displaced_request.clone(),
            displaced_token,
            Some("run-shared-watch".to_owned()),
            displaced_cancellation.clone(),
        ));
        assert!(register_watch(
            &registry,
            winning_request.clone(),
            winning_token,
            Some("run-shared-watch".to_owned()),
            winning_cancellation,
        ));
        assert!(displaced_cancellation.is_cancelled());
        let registry_state = registry.lock().expect("watch registry");
        assert_eq!(registry_state.active.len(), 1);
        assert!(registry_state.active.contains_key(&winning_request));
        assert_eq!(registry_state.admitted_requests.len(), 1);
        assert_eq!(
            registry_state.admitted_requests.get(&winning_request),
            Some(&winning_token)
        );
        assert!(
            !registry_state
                .cancelled_requests
                .contains_key(&displaced_request)
        );
        drop(registry_state);

        // An older pre-accept task cannot bind late and evict a newer watcher that already owns
        // the server run. Token order, not callback arrival order, decides the winner.
        let registry = Arc::new(Mutex::new(WatchRegistry::default()));
        let stale_request = crate::ids::RequestId::parse("req-stale-binder").expect("request");
        let newer_request = crate::ids::RequestId::parse("req-newer-owner").expect("request");
        let stale_token =
            admit_watch_request(&registry, stale_request.clone()).expect("admit stale request");
        let (_stale_handle, stale_cancellation) = cancellation_for("run-stale-source");
        assert!(register_watch(
            &registry,
            stale_request.clone(),
            stale_token,
            None,
            stale_cancellation.clone(),
        ));
        let newer_token =
            admit_watch_request(&registry, newer_request.clone()).expect("admit newer request");
        let (_newer_handle, newer_cancellation) = cancellation_for("run-newer-owner");
        assert!(register_watch(
            &registry,
            newer_request.clone(),
            newer_token,
            Some("run-collision".to_owned()),
            newer_cancellation.clone(),
        ));
        assert!(!bind_watch_run(
            &registry,
            &stale_request,
            stale_token,
            "run-collision",
        ));
        assert!(stale_cancellation.is_cancelled());
        assert!(!newer_cancellation.is_cancelled());
        finish_watch(&registry, &stale_request, stale_token);
        let registry_state = registry.lock().expect("watch registry");
        assert_eq!(registry_state.active.len(), 1);
        assert!(registry_state.active.contains_key(&newer_request));
        assert_eq!(
            registry_state.admitted_requests.get(&newer_request),
            Some(&newer_token)
        );
        drop(registry_state);
        assert!(cancel_registered_watch(
            &registry,
            "run-collision",
            Some(&newer_request),
        ));
        assert!(newer_cancellation.is_cancelled());

        // Natural completion releases admission. A delayed UI cancellation cannot create a
        // process-lifetime tombstone after that request has no remaining registration path.
        let completed_request =
            crate::ids::RequestId::parse("req-completed-watch").expect("request");
        let completed_token = admit_watch_request(&registry, completed_request.clone())
            .expect("admit completed request");
        let (_completed_handle, completed_cancellation) = cancellation_for("run-completed-watch");
        assert!(register_watch(
            &registry,
            completed_request.clone(),
            completed_token,
            Some("run-completed-watch".to_owned()),
            completed_cancellation,
        ));
        finish_watch(&registry, &completed_request, completed_token);
        assert!(!cancel_registered_watch(
            &registry,
            "run-completed-watch",
            Some(&completed_request),
        ));
        let registry = registry.lock().expect("watch registry");
        assert!(!registry.admitted_requests.contains_key(&completed_request));
        assert!(!registry.cancelled_requests.contains_key(&completed_request));
    }

    #[test]
    fn duplicate_watch_request_admission_cannot_replace_the_original_lease() {
        let (commands, mut commands_rx) = tokio::sync::mpsc::channel(2);
        let (shutdown, _shutdown_rx) = tokio::sync::watch::channel(false);
        let (_events_tx, events_rx) = crossbeam_channel::bounded(1);
        let (_stage_tx, stage_rx) = crossbeam_channel::bounded(1);
        let bridge = RuntimeBridge {
            commands,
            shutdown,
            watch_registry: Arc::new(Mutex::new(WatchRegistry::default())),
            events: Some(events_rx),
            stage_events: Some(stage_rx),
            thread: None,
        };
        let workspace_id = crate::ids::WorkspaceId::parse("ws-duplicate-watch").expect("workspace");
        let request_id =
            crate::ids::RequestId::parse("req-duplicate-watch").expect("watch request");
        bridge
            .send(RuntimeCommand::WatchRun {
                workspace_id: workspace_id.clone(),
                request_id: request_id.clone(),
                run_id: "run-original-watch".to_owned(),
            })
            .expect("original admission");
        let original_token = *bridge
            .watch_registry
            .lock()
            .expect("watch registry")
            .admitted_requests
            .get(&request_id)
            .expect("original lease");
        assert!(matches!(
            bridge.send(RuntimeCommand::WatchRun {
                workspace_id,
                request_id: request_id.clone(),
                run_id: "run-duplicate-watch".to_owned(),
            }),
            Err(RuntimeError::DuplicateWatchRequest(command))
                if matches!(command.as_ref(), RuntimeCommand::WatchRun { request_id: rejected, .. }
                    if rejected == &request_id)
        ));
        assert_eq!(
            bridge
                .watch_registry
                .lock()
                .expect("watch registry")
                .admitted_requests
                .get(&request_id),
            Some(&original_token)
        );
        assert!(matches!(
            commands_rx.try_recv(),
            Ok(RuntimeCommand::WatchRun { run_id, .. }) if run_id == "run-original-watch"
        ));
        assert!(commands_rx.try_recv().is_err());
        drop(commands_rx);
        drop(bridge);
    }

    #[test]
    fn reservation_and_send_return_exact_commands_when_full_or_closed() {
        let (commands, commands_rx) = tokio::sync::mpsc::channel(1);
        commands
            .try_send(RuntimeCommand::StopWatching {
                workspace_id: crate::ids::WorkspaceId::parse("ws-reserve-full").expect("workspace"),
                run_id: "occupy".to_owned(),
            })
            .expect("occupy queue");
        let (shutdown, _shutdown_rx) = tokio::sync::watch::channel(false);
        let (_events_tx, events_rx) = crossbeam_channel::bounded(1);
        let (_stage_tx, stage_rx) = crossbeam_channel::bounded(1);
        let bridge = RuntimeBridge {
            commands,
            shutdown,
            watch_registry: Arc::new(Mutex::new(WatchRegistry::default())),
            events: Some(events_rx),
            stage_events: Some(stage_rx),
            thread: None,
        };
        assert!(matches!(
            bridge.try_reserve_stage_command(),
            Err(RuntimeReserveError::QueueFull)
        ));
        let rejected = RuntimeCommand::RefreshRuns {
            workspace_id: crate::ids::WorkspaceId::parse("ws-reserve-full").expect("workspace"),
            request_id: crate::ids::RequestId::parse("req-reserve-full").expect("request"),
        };
        assert!(matches!(
            bridge.send(rejected),
            Err(RuntimeError::QueueFull(command))
                if matches!(command.as_ref(), RuntimeCommand::RefreshRuns { request_id, .. }
                    if request_id.as_str() == "req-reserve-full")
        ));
        let rejected_watch_request =
            crate::ids::RequestId::parse("req-rejected-watch-full").expect("watch request");
        assert!(matches!(
            bridge.send(RuntimeCommand::WatchRun {
                workspace_id: crate::ids::WorkspaceId::parse("ws-reserve-full")
                    .expect("workspace"),
                request_id: rejected_watch_request.clone(),
                run_id: "run-rejected-watch-full".to_owned(),
            }),
            Err(RuntimeError::QueueFull(command))
                if matches!(command.as_ref(), RuntimeCommand::WatchRun { request_id, .. }
                    if request_id == &rejected_watch_request)
        ));
        assert!(
            !bridge
                .watch_registry
                .lock()
                .expect("watch registry")
                .admitted_requests
                .contains_key(&rejected_watch_request)
        );
        bridge.shutdown.send(true).expect("signal shutdown");
        assert!(matches!(
            bridge.send(RuntimeCommand::RefreshRuns {
                workspace_id: crate::ids::WorkspaceId::parse("ws-after-shutdown")
                    .expect("workspace"),
                request_id: crate::ids::RequestId::parse("req-after-shutdown")
                    .expect("request"),
            }),
            Err(RuntimeError::Closed(command))
                if matches!(command.as_ref(), RuntimeCommand::RefreshRuns { request_id, .. }
                    if request_id.as_str() == "req-after-shutdown")
        ));
        drop(commands_rx);
        drop(bridge);

        let (commands, commands_rx) = tokio::sync::mpsc::channel(1);
        drop(commands_rx);
        let (shutdown, _shutdown_rx) = tokio::sync::watch::channel(false);
        let (_events_tx, events_rx) = crossbeam_channel::bounded(1);
        let (_stage_tx, stage_rx) = crossbeam_channel::bounded(1);
        let bridge = RuntimeBridge {
            commands,
            shutdown,
            watch_registry: Arc::new(Mutex::new(WatchRegistry::default())),
            events: Some(events_rx),
            stage_events: Some(stage_rx),
            thread: None,
        };
        assert!(matches!(
            bridge.try_reserve_stage_command(),
            Err(RuntimeReserveError::Closed)
        ));
        let rejected_watch_request =
            crate::ids::RequestId::parse("req-rejected-watch-closed").expect("watch request");
        assert!(matches!(
            bridge.send(RuntimeCommand::WatchRun {
                workspace_id: crate::ids::WorkspaceId::parse("ws-reserve-closed")
                    .expect("workspace"),
                request_id: rejected_watch_request.clone(),
                run_id: "run-rejected-watch-closed".to_owned(),
            }),
            Err(RuntimeError::Closed(command))
                if matches!(command.as_ref(), RuntimeCommand::WatchRun { request_id, .. }
                    if request_id == &rejected_watch_request)
        ));
        assert!(
            !bridge
                .watch_registry
                .lock()
                .expect("watch registry")
                .admitted_requests
                .contains_key(&rejected_watch_request)
        );
        assert!(matches!(
            bridge.send(RuntimeCommand::RefreshRuns {
                workspace_id: crate::ids::WorkspaceId::parse("ws-reserve-closed")
                    .expect("workspace"),
                request_id: crate::ids::RequestId::parse("req-reserve-closed")
                    .expect("request"),
            }),
            Err(RuntimeError::Closed(command))
                if matches!(command.as_ref(), RuntimeCommand::RefreshRuns { request_id, .. }
                    if request_id.as_str() == "req-reserve-closed")
        ));
        drop(bridge);
    }

    #[test]
    fn drop_cancels_stalled_work_and_discards_a_full_command_queue() {
        use std::net::TcpListener;
        use std::sync::mpsc;
        use std::time::{Duration, Instant};

        let listener = TcpListener::bind("127.0.0.1:0").expect("bind stalled server");
        let address = listener.local_addr().expect("server address");
        let (accepted_tx, accepted_rx) = mpsc::sync_channel(1);
        let (release_tx, release_rx) = mpsc::sync_channel(1);
        let server = std::thread::spawn(move || {
            let (stream, _) = listener.accept().expect("accept stalled request");
            accepted_tx.send(()).expect("signal stalled request");
            let _ = release_rx.recv();
            drop(stream);
        });

        let bridge = RuntimeBridge::start(egui::Context::default()).expect("runtime starts");
        let workspace_id = crate::ids::WorkspaceId::parse("ws-shutdown-stall").expect("workspace");
        bridge
            .send(RuntimeCommand::Launch {
                workspace_id: workspace_id.clone(),
                request_id: crate::ids::RequestId::parse("req-shutdown-stall").expect("request"),
                base_url: format!("http://{address}"),
            })
            .expect("stalled launch queued");
        accepted_rx
            .recv_timeout(Duration::from_secs(5))
            .expect("runtime entered stalled request");

        let mut queue_full = false;
        for index in 0..=COMMAND_CAPACITY {
            let result = bridge.send(RuntimeCommand::StopWatching {
                workspace_id: workspace_id.clone(),
                run_id: format!("queued-{index}"),
            });
            if matches!(result, Err(RuntimeError::QueueFull(_))) {
                queue_full = true;
                break;
            }
            result.expect("queue accepts command before capacity");
        }
        assert!(queue_full, "test must fill the bounded command queue");

        let started = Instant::now();
        drop(bridge);
        let elapsed = started.elapsed();
        let _ = release_tx.send(());
        server.join().expect("stalled server joins");
        assert!(
            elapsed < Duration::from_secs(2),
            "out-of-band shutdown took {elapsed:?}"
        );
    }

    #[test]
    fn assistant_step_cache_preserves_verified_bytes_and_extension() {
        let directory = tempfile::tempdir().expect("temporary directory");
        let bytes = b"ISO-10303-21;\nEND-ISO-10303-21;\n";
        let digest = sha256_hex(bytes);
        let path = write_assistant_cache_in(directory.path(), &digest, "step", bytes)
            .expect("cache verified STEP");
        assert_eq!(
            path.file_name().and_then(|name| name.to_str()),
            Some(format!("{digest}.step").as_str())
        );
        assert_eq!(std::fs::read(&path).expect("read cached STEP"), bytes);

        std::fs::write(&path, b"corrupt").expect("corrupt cached STEP");
        let error = write_assistant_cache_in(directory.path(), &digest, "step", bytes)
            .expect_err("corrupted cache must fail closed");
        assert_eq!(error.kind(), std::io::ErrorKind::InvalidData);
    }
}
