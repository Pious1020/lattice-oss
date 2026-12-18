use std::collections::{HashMap, HashSet, VecDeque};
use std::future::Future;
use std::panic::AssertUnwindSafe;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, TryLockError, mpsc as std_mpsc};
use std::thread::{self, JoinHandle};
use std::time::{Duration, Instant};

use futures_util::FutureExt as _;
use lattice_core::{
    ApiErrorEnvelope, AssistantAttachmentRef, AssistantEventFrame, AssistantMode,
    AssistantTurnRequest, BackendError, BackendManager, BackendOwnership, BackendStart,
    ClientConfig, ClientError, CoordinatorError, CoordinatorEvent, CreateLocalRemoteRequest, Edit,
    FinishedRun, HistoryArtifactPointer, HistoryBranch, HistoryCommit, HistoryCommitDetails,
    HistoryComparison, HistoryMergePreview, HistoryOverview, HistoryRepositoryIdentity,
    HistorySelector, InputArtifact, LatticeClient, PollCancellation, RemoteBranchStatus,
    RemoteConfiguration, RemoteFetchRequest, RemoteOperation, RemoteOperationAcceptance,
    RemotePublishRequest, RemotePullRequest, RemotePushRequest, RemoteSyncStamp, RunCoordinator,
    SubmissionCommand, TemplateFamily,
};
use serde_json::{Map, Value};
use tokio::sync::{Semaphore, mpsc, watch};
use tokio::task::JoinSet;

use crate::protocol::{
    AssistantResumeClarificationPayload, AssistantStagedAttachment, AssistantStartTurnPayload,
    AssistantTurnPayload, AttachmentMetadata, AttachmentReference, BridgeArtifacts, BridgeChecks,
    BridgeEvent, BridgeParts, BridgeRun, BridgeRunStatus, BridgeRuns, Command, CommandContext,
    CommandEnvelope, DownloadArtifactPayload, DraftSnapshot, EventEnvelope,
    HistoryRemoteActionPayload, HistorySelectorPayload, IteratePayload, LEGACY_PROTOCOL_VERSION,
    MAX_ATTACHMENT_BYTES, MAX_SUBMISSION_ATTACHMENT_BYTES, PROTOCOL_VERSION, ResourceResult,
    SafeError, ScalarValue, StartingPoint, SubmitPayload, TemplateFamilyName, correlation_from_raw,
    missing_stl, normalize_edit_targets, parse_command, sanitize_event_map, sanitize_event_text,
    sanitize_event_value, sanitize_event_value_bounded,
};
use crate::strings::MAX_DISPLAY_NAME_BYTES;

pub const DEFAULT_EVENT_CAPACITY: usize = 2_048;
pub const DEFAULT_EVENT_BYTE_CAPACITY: usize = 64 * 1024 * 1024;
pub const DEFAULT_TRANSFER_COUNT_LIMIT: usize = 64;
pub const DEFAULT_TRANSFER_ITEM_LIMIT: usize = 256 * 1024 * 1024;
pub const DEFAULT_TRANSFER_BYTE_LIMIT: usize = 512 * 1024 * 1024;
pub const DEFAULT_DESTROY_TIMEOUT_MS: u32 = 2_000;

const COMMAND_QUEUE_CAPACITY: usize = 128;
const TERMINAL_RESERVATION_BYTES: usize = 4 * 1024;
const MAX_REQUEST_IDS_PER_WORKSPACE: usize = 4_096;
const MAX_SUBMISSION_IDS_PER_WORKSPACE: usize = 2_048;
const MAX_OPEN_WORKSPACES: usize = 256;
const MAX_ACTIVE_COMMANDS: usize = 8;
const DOWNLOAD_CONCURRENCY_LIMIT: usize = 1;
const ACTIVE_ATTACHMENT_BYTE_LIMIT: usize = 512 * 1024 * 1024;
const RETRY_ARCHIVE_BYTE_LIMIT: usize = 128 * 1024 * 1024;
const WORKER_TASK_DRAIN_TIMEOUT: Duration = Duration::from_millis(750);
const ASSISTANT_STREAM_RETRY_BUDGET: u32 = 5;

#[derive(Clone, Debug)]
pub(crate) struct RuntimeLimits {
    pub event_capacity: usize,
    pub event_byte_capacity: usize,
    pub transfer_count_limit: usize,
    pub transfer_item_limit: usize,
    pub transfer_byte_limit: usize,
    pub poll_interval: Duration,
}

impl Default for RuntimeLimits {
    fn default() -> Self {
        Self {
            event_capacity: DEFAULT_EVENT_CAPACITY,
            event_byte_capacity: DEFAULT_EVENT_BYTE_CAPACITY,
            transfer_count_limit: DEFAULT_TRANSFER_COUNT_LIMIT,
            transfer_item_limit: DEFAULT_TRANSFER_ITEM_LIMIT,
            transfer_byte_limit: DEFAULT_TRANSFER_BYTE_LIMIT,
            poll_interval: Duration::from_secs(1),
        }
    }
}

pub struct LatticeRuntime {
    command_tx: mpsc::Sender<QueuedCommand>,
    shutdown_tx: watch::Sender<bool>,
    shared: Arc<RuntimeShared>,
    worker: Mutex<WorkerState>,
    shutdown_requested: AtomicBool,
    negotiated_protocol: u32,
}

pub struct LatticeByteTransfer {
    pub(crate) bytes: Box<[u8]>,
    _lease: TransferLease,
}

struct WorkerState {
    handle: Option<JoinHandle<()>>,
    completion: std_mpsc::Receiver<Result<(), String>>,
}

struct RuntimeShared {
    state_gate: Mutex<()>,
    events: Arc<EventBuffer>,
    transfers: Mutex<TransferStore>,
    ledger: Mutex<SubmissionLedger>,
    watches: WatchRegistry,
    history_observations: HistoryObservationRegistry,
    epochs: WorkspaceEpochs,
    active_commands: Arc<std::sync::atomic::AtomicUsize>,
    download_slots: Arc<Semaphore>,
    poll_interval: Duration,
}

impl RuntimeShared {
    fn context_is_current(&self, context: &CommandContext) -> bool {
        self.epochs.current(&context.workspace_id) == Some(context.workspace_epoch)
    }

    fn with_current<R>(
        &self,
        context: &CommandContext,
        operation: impl FnOnce() -> R,
    ) -> Option<R> {
        let _state = lock(&self.state_gate);
        self.context_is_current(context).then(operation)
    }

    fn emit_if_current(
        &self,
        context: &CommandContext,
        reservation: &mut EventReservation,
        event: BridgeEvent,
    ) -> bool {
        self.with_current(context, || {
            reservation.emit(EventEnvelope::new(context, event));
        })
        .is_some()
    }

    fn push_replaceable_if_current(&self, context: &CommandContext, event: BridgeEvent) -> bool {
        self.with_current(context, || {
            self.events
                .push_replaceable(EventEnvelope::new(context, event));
        })
        .is_some()
    }
}

impl LatticeRuntime {
    pub(crate) fn spawn(base_url: String) -> Result<Self, String> {
        Self::spawn_with_protocol_limits(
            base_url,
            RuntimeLimits::default(),
            LEGACY_PROTOCOL_VERSION,
        )
    }

    pub(crate) fn spawn_with_protocol(
        base_url: String,
        protocol_version: u32,
    ) -> Result<Self, String> {
        if !crate::protocol::SUPPORTED_PROTOCOL_VERSIONS.contains(&protocol_version) {
            return Err(format!(
                "unsupported bridge protocol version {protocol_version}"
            ));
        }
        Self::spawn_with_protocol_limits(base_url, RuntimeLimits::default(), protocol_version)
    }

    #[allow(dead_code)]
    fn spawn_with_limits(base_url: String, limits: RuntimeLimits) -> Result<Self, String> {
        Self::spawn_with_protocol_limits(base_url, limits, PROTOCOL_VERSION)
    }

    fn spawn_with_protocol_limits(
        base_url: String,
        limits: RuntimeLimits,
        negotiated_protocol: u32,
    ) -> Result<Self, String> {
        validate_limits(&limits)?;
        let events = Arc::new(EventBuffer::new(
            limits.event_capacity,
            limits.event_byte_capacity,
        ));
        let shared = Arc::new(RuntimeShared {
            state_gate: Mutex::new(()),
            events,
            transfers: Mutex::new(TransferStore::new(&limits)),
            ledger: Mutex::new(SubmissionLedger::default()),
            watches: WatchRegistry::default(),
            history_observations: HistoryObservationRegistry::default(),
            epochs: WorkspaceEpochs::default(),
            active_commands: Arc::new(std::sync::atomic::AtomicUsize::new(0)),
            download_slots: Arc::new(Semaphore::new(DOWNLOAD_CONCURRENCY_LIMIT)),
            poll_interval: limits.poll_interval,
        });
        let (command_tx, command_rx) = mpsc::channel(COMMAND_QUEUE_CAPACITY);
        let (shutdown_tx, shutdown_rx) = watch::channel(false);
        let (ready_tx, ready_rx) = std_mpsc::sync_channel(1);
        let (completion_tx, completion_rx) = std_mpsc::sync_channel(1);
        let worker_shared = Arc::clone(&shared);
        let poll_interval = limits.poll_interval;
        let artifact_response_limit = limits.transfer_item_limit.min(limits.transfer_byte_limit);
        let handle = thread::Builder::new()
            .name("lattice-swift-runtime".into())
            .spawn(move || {
                let runtime = tokio::runtime::Builder::new_multi_thread()
                    .worker_threads(2)
                    .enable_all()
                    .build()
                    .map_err(|error| format!("could not create Tokio runtime: {error}"));
                let runtime = match runtime {
                    Ok(runtime) => runtime,
                    Err(error) => {
                        let _ = ready_tx.send(Err(error));
                        let _ =
                            completion_tx
                                .send(Err("Tokio runtime creation failed before worker startup"
                                    .to_owned()));
                        return;
                    }
                };
                let client = match LatticeClient::with_config(
                    &base_url,
                    ClientConfig {
                        artifact_response_limit,
                        ..ClientConfig::default()
                    },
                ) {
                    Ok(client) => client,
                    Err(error) => {
                        let _ = ready_tx.send(Err(client_error(&error).message));
                        let _ = completion_tx.send(Err(
                            "HTTP client creation failed before worker startup".into(),
                        ));
                        return;
                    }
                };
                let _ = ready_tx.send(Ok(()));
                let worker_result = runtime.block_on(worker_loop(
                    client,
                    poll_interval,
                    command_rx,
                    shutdown_rx,
                    worker_shared,
                ));
                runtime.shutdown_timeout(WORKER_TASK_DRAIN_TIMEOUT);
                let _ = completion_tx.send(worker_result);
            })
            .map_err(|error| format!("could not start runtime worker: {error}"))?;

        match ready_rx.recv() {
            Ok(Ok(())) => Ok(Self {
                command_tx,
                shutdown_tx,
                shared,
                worker: Mutex::new(WorkerState {
                    handle: Some(handle),
                    completion: completion_rx,
                }),
                shutdown_requested: AtomicBool::new(false),
                negotiated_protocol,
            }),
            Ok(Err(error)) => {
                let _ = handle.join();
                Err(error)
            }
            Err(_) => {
                let _ = handle.join();
                Err("runtime worker exited during startup".into())
            }
        }
    }

    pub(crate) fn send_json(&self, bytes: &[u8]) -> Result<(), String> {
        if self.shutdown_requested.load(Ordering::Acquire) {
            return Err("the runtime is shutting down".into());
        }
        let envelope = match parse_command(bytes) {
            Ok(envelope) => envelope,
            Err(error) => {
                self.emit_protocol_error(bytes, &error);
                return Err(error);
            }
        };
        self.enqueue(envelope)
    }

    fn enqueue(&self, envelope: CommandEnvelope) -> Result<(), String> {
        let _state = lock(&self.shared.state_gate);
        if self.shutdown_requested.load(Ordering::Acquire) {
            return Err("the runtime is shutting down".into());
        }
        let CommandEnvelope {
            version,
            workspace_id,
            request_id,
            command,
            ..
        } = envelope;
        if version != self.negotiated_protocol {
            let context = CommandContext {
                workspace_id,
                request_id,
                workspace_epoch: 0,
                protocol_version: version,
            };
            let error = format!(
                "protocol version {version} was not negotiated; runtime uses {}",
                self.negotiated_protocol
            );
            if let Ok(mut reservation) = self.shared.events.reserve(1) {
                reservation.emit(EventEnvelope::new(
                    &context,
                    BridgeEvent::ProtocolError {
                        received_version: Some(version),
                        error: SafeError::new("protocol_mismatch", error.clone()),
                    },
                ));
            }
            return Err(error);
        }
        let draft = {
            let ledger = lock(&self.shared.ledger);
            let transfers = lock(&self.shared.transfers);
            command_draft(&workspace_id, &command, &ledger, &transfers)
        };

        if matches!(command, Command::Shutdown(_)) {
            let context = CommandContext {
                workspace_epoch: self.shared.epochs.current(&workspace_id).unwrap_or(0),
                protocol_version: version,
                workspace_id,
                request_id,
            };
            let mut reservation = self.shared.events.reserve(1)?;
            self.shutdown_requested.store(true, Ordering::Release);
            let _ = self.shutdown_tx.send(true);
            reservation.emit(EventEnvelope::new(
                &context,
                BridgeEvent::ShutdownRequested {
                    message: "Runtime shutdown was requested; local work is being canceled and only an app-owned backend may be stopped.".into(),
                },
            ));
            return Ok(());
        }

        if matches!(command, Command::CloseWorkspace(_)) {
            let context = CommandContext {
                workspace_epoch: self.shared.epochs.current(&workspace_id).unwrap_or(0),
                protocol_version: version,
                workspace_id,
                request_id,
            };
            // Workspace lifetime is authoritative runtime state, not presentation state. Invalidate
            // the epoch and release every workspace-owned resource even when the bounded event
            // queue has no room for an acknowledgement. `send_json` returning success therefore
            // guarantees cleanup completed synchronously.
            self.shared.epochs.close(&context.workspace_id);
            let canceled_watches = self.shared.watches.cancel_workspace(&context.workspace_id);
            self.shared
                .history_observations
                .cancel_workspace(&context.workspace_id);
            lock(&self.shared.ledger).close_workspace(&context.workspace_id);
            let discarded_transfers =
                lock(&self.shared.transfers).discard_workspace(&context.workspace_id);
            if let Ok(mut reservation) = self.shared.events.reserve(1) {
                reservation.emit(EventEnvelope::new(
                    &context,
                    BridgeEvent::WorkspaceClosed {
                        canceled_watches,
                        discarded_transfers,
                        server_runs_may_continue: true,
                    },
                ));
            }
            return Ok(());
        }

        let workspace_epoch = match self.shared.epochs.propose(&workspace_id) {
            Ok(epoch) => epoch,
            Err(error) => {
                let context = CommandContext {
                    workspace_epoch: 0,
                    protocol_version: version,
                    workspace_id,
                    request_id,
                };
                if let Ok(mut reservation) = self.shared.events.reserve(1) {
                    emit_command_error(
                        &context,
                        command.submission_id().map(str::to_owned),
                        draft,
                        &error,
                        &mut reservation,
                    );
                }
                return Err(error);
            }
        };
        let context = CommandContext {
            workspace_epoch,
            protocol_version: version,
            workspace_id,
            request_id,
        };

        if let Command::StopWatching(payload) = &command {
            let mut reservation = self.shared.events.reserve(1)?;
            if let Err(error) =
                lock(&self.shared.ledger).record_request(&context.workspace_id, &context.request_id)
            {
                emit_command_error(&context, None, None, &error, &mut reservation);
                return Err(error);
            }
            self.shared
                .epochs
                .commit(&context.workspace_id, context.workspace_epoch);
            let found = self
                .shared
                .watches
                .cancel(&context.workspace_id, &payload.run_id);
            let message = if found {
                "Local polling cancellation was requested; the server run may continue."
            } else {
                "No local watcher was active; the server run may still continue."
            };
            reservation.emit(EventEnvelope::new(
                &context,
                BridgeEvent::WatchingStopped {
                    run_id: payload.run_id.clone(),
                    submission_id: None,
                    server_may_continue: true,
                    message: message.into(),
                },
            ));
            return Ok(());
        }

        let submission_id = command.submission_id().map(str::to_owned);
        let reserved_slots = command
            .terminal_slots()
            .checked_add(1)
            .ok_or_else(|| "event reservation overflow".to_owned())?;
        let mut reservation = self.shared.events.reserve(reserved_slots)?;
        let panic_reservation = reservation.split_off(1);
        let active = match ActiveCommandPermit::acquire(&self.shared.active_commands) {
            Ok(active) => active,
            Err(error) => {
                emit_command_error(&context, submission_id, draft, &error, &mut reservation);
                return Err(error);
            }
        };
        let permit = match self.command_tx.try_reserve() {
            Ok(permit) => permit,
            Err(error) => {
                let error = format!("runtime command queue is unavailable: {error}");
                emit_command_error(&context, submission_id, draft, &error, &mut reservation);
                return Err(error);
            }
        };
        let prepared = (|| -> Result<PreparedCommand, String> {
            let mut ledger = lock(&self.shared.ledger);
            Ok(match command {
                Command::Submit(payload) => {
                    ledger.check_submission(
                        &context.workspace_id,
                        &context.request_id,
                        &payload.submission_id,
                    )?;
                    let mut transfers = lock(&self.shared.transfers);
                    let attachment_bytes = transfers
                        .validate_attachments(&context.workspace_id, &payload.attachments)?;
                    ledger.check_active_attachment_capacity(attachment_bytes)?;
                    let attachments = transfers
                        .consume_attachments(&context.workspace_id, &payload.attachments)?;
                    let spec = Arc::new(CreateSubmissionSpec::new(payload, attachments));
                    ledger.accept_submission(
                        &context.workspace_id,
                        &context.request_id,
                        spec_submission_id(&spec),
                        Some(Arc::clone(&spec)),
                    )?;
                    PreparedCommand::Submit {
                        submission_id: spec_submission_id(&spec).to_owned(),
                        spec,
                    }
                }
                Command::Retry(payload) => {
                    let spec = ledger.accept_retry(
                        &context.workspace_id,
                        &context.request_id,
                        &payload.submission_id,
                        &payload.original_submission_id,
                    )?;
                    PreparedCommand::Submit {
                        submission_id: payload.submission_id,
                        spec,
                    }
                }
                Command::Iterate(payload) => {
                    ledger.accept_submission(
                        &context.workspace_id,
                        &context.request_id,
                        &payload.submission_id,
                        None,
                    )?;
                    PreparedCommand::Iterate(payload)
                }
                Command::AssistantStartTurn(payload) => {
                    ledger.record_request(&context.workspace_id, &context.request_id)?;
                    let attachments = lock(&self.shared.transfers).consume_assistant_attachments(
                        &context.workspace_id,
                        &payload.attachments,
                    )?;
                    PreparedCommand::AssistantStart {
                        payload,
                        attachments,
                    }
                }
                Command::AssistantCancelTurn(payload) => {
                    ledger.record_request(&context.workspace_id, &context.request_id)?;
                    PreparedCommand::AssistantCancel(payload)
                }
                Command::AssistantReconnectTurn(payload) => {
                    ledger.record_request(&context.workspace_id, &context.request_id)?;
                    PreparedCommand::AssistantReconnect(payload)
                }
                Command::AssistantGetCapabilities(_) => {
                    ledger.record_request(&context.workspace_id, &context.request_id)?;
                    PreparedCommand::AssistantCapabilities
                }
                Command::AssistantResumeClarification(payload) => {
                    ledger.record_request(&context.workspace_id, &context.request_id)?;
                    PreparedCommand::AssistantResumeClarification(payload)
                }
                other => {
                    ledger.record_request(&context.workspace_id, &context.request_id)?;
                    PreparedCommand::from_protocol(other)?
                }
            })
        })();
        let prepared = match prepared {
            Ok(prepared) => prepared,
            Err(error) => {
                emit_command_error(&context, submission_id, draft, &error, &mut reservation);
                return Err(error);
            }
        };
        self.shared
            .epochs
            .commit(&context.workspace_id, context.workspace_epoch);
        permit.send(QueuedCommand {
            context,
            command: prepared,
            reservation,
            panic_reservation,
            _active: active,
        });
        Ok(())
    }

    fn emit_protocol_error(&self, bytes: &[u8], message: &str) {
        let (workspace_id, request_id, version) = correlation_from_raw(bytes);
        let (Some(workspace_id), Some(request_id)) = (workspace_id, request_id) else {
            return;
        };
        let _state = lock(&self.shared.state_gate);
        if self.shutdown_requested.load(Ordering::Acquire) {
            return;
        }
        let context = CommandContext {
            workspace_epoch: self.shared.epochs.current(&workspace_id).unwrap_or(0),
            protocol_version: version.unwrap_or(self.negotiated_protocol),
            workspace_id,
            request_id,
        };
        if let Ok(mut reservation) = self.shared.events.reserve(1) {
            reservation.emit(EventEnvelope::new(
                &context,
                BridgeEvent::ProtocolError {
                    received_version: version,
                    error: SafeError::new("protocol", message),
                },
            ));
        }
    }

    pub(crate) fn drain_events_json(&self) -> Result<String, String> {
        self.shared.events.drain_json()
    }

    pub(crate) fn stage_transfer(&self, bytes: &[u8], display_name: String) -> Result<u64, String> {
        let _state = lock(&self.shared.state_gate);
        if self.shutdown_requested.load(Ordering::Acquire) {
            return Err("the runtime is shutting down".into());
        }
        validate_display_name(&display_name)?;
        let mut transfers = lock(&self.shared.transfers);
        transfers.validate_capacity(bytes.len())?;
        transfers.stage(bytes.to_vec(), display_name)
    }

    pub(crate) fn stage_transfer_for_workspace(
        &self,
        workspace_id: String,
        bytes: &[u8],
        display_name: String,
    ) -> Result<u64, String> {
        let _state = lock(&self.shared.state_gate);
        if self.shutdown_requested.load(Ordering::Acquire) {
            return Err("the runtime is shutting down".into());
        }
        if workspace_id.is_empty()
            || workspace_id.len() > 256
            || workspace_id.chars().any(char::is_control)
        {
            return Err("workspace_id is invalid".into());
        }
        validate_display_name(&display_name)?;
        let mut transfers = lock(&self.shared.transfers);
        transfers.validate_capacity(bytes.len())?;
        transfers.stage_owned(bytes.to_vec(), display_name, workspace_id)
    }

    pub(crate) fn take_transfer(&self, transfer_id: u64) -> Result<LatticeByteTransfer, String> {
        let _state = lock(&self.shared.state_gate);
        let entry = lock(&self.shared.transfers)
            .take(transfer_id)
            .ok_or_else(|| format!("transfer {transfer_id} does not exist or was already taken"))?;
        let TransferEntry { bytes, lease, .. } = entry;
        Ok(LatticeByteTransfer {
            bytes: bytes.into_boxed_slice(),
            _lease: lease,
        })
    }

    pub(crate) fn discard_transfer(&self, transfer_id: u64) -> bool {
        let _state = lock(&self.shared.state_gate);
        lock(&self.shared.transfers).discard(transfer_id)
    }

    pub(crate) fn shutdown(&self, timeout: Duration) -> Result<(), String> {
        let deadline = Instant::now() + timeout;
        {
            let _state = lock_until(&self.shared.state_gate, deadline, timeout, "runtime state")?;
            self.shutdown_requested.store(true, Ordering::Release);
            let _ = self.shutdown_tx.send(true);
        }
        let mut worker = lock_until(&self.worker, deadline, timeout, "shutdown ownership")?;
        if worker.handle.is_none() {
            return Ok(());
        }
        let remaining = deadline.saturating_duration_since(Instant::now());
        match worker.completion.recv_timeout(remaining) {
            Ok(worker_result) => {
                let handle = worker.handle.take().expect("worker handle was checked");
                handle
                    .join()
                    .map_err(|_| "runtime worker panicked during shutdown".to_owned())?;
                worker_result?;
                let _state = lock_until(
                    &self.shared.state_gate,
                    deadline,
                    timeout,
                    "runtime cleanup state",
                )?;
                lock(&self.shared.transfers).clear();
                lock(&self.shared.ledger).clear();
                Ok(())
            }
            Err(std_mpsc::RecvTimeoutError::Disconnected) => {
                let handle = worker.handle.take().expect("worker handle was checked");
                handle
                    .join()
                    .map_err(|_| "runtime worker panicked during shutdown".to_owned())?;
                Err("runtime worker exited without a shutdown result".into())
            }
            Err(std_mpsc::RecvTimeoutError::Timeout) => Err(format!(
                "runtime did not stop within {} ms",
                timeout.as_millis()
            )),
        }
    }

    pub(crate) fn destroy_fallback(&self) {
        let _ = self.shutdown(Duration::from_millis(u64::from(DEFAULT_DESTROY_TIMEOUT_MS)));
        match self.shared.state_gate.try_lock() {
            Ok(_state) => {
                lock(&self.shared.transfers).clear();
                lock(&self.shared.ledger).clear();
            }
            Err(TryLockError::Poisoned(poisoned)) => {
                let _state = poisoned.into_inner();
                lock(&self.shared.transfers).clear();
                lock(&self.shared.ledger).clear();
            }
            Err(TryLockError::WouldBlock) => {
                // The worker owns this state transition and will clear both stores after it
                // observes the shutdown signal that was already sent above.
            }
        }
    }
}

fn emit_command_error(
    context: &CommandContext,
    submission_id: Option<String>,
    draft: Option<DraftSnapshot>,
    message: &str,
    reservation: &mut EventReservation,
) {
    reservation.emit(EventEnvelope::new(
        context,
        BridgeEvent::CommandError {
            submission_id,
            draft,
            error: SafeError::new("command", message),
        },
    ));
}

fn command_draft(
    workspace_id: &str,
    command: &Command,
    ledger: &SubmissionLedger,
    transfers: &TransferStore,
) -> Option<DraftSnapshot> {
    match command {
        Command::Submit(payload) => Some(DraftSnapshot::Create {
            brief: sanitize_event_text(payload.brief.clone()),
            params: sanitize_event_map(payload.params.clone()),
            starting_point: payload.starting_point.clone(),
            attachments: transfers.draft_metadata(&payload.attachments),
        }),
        Command::Iterate(payload) => Some(DraftSnapshot::Iterate {
            parent_run_id: payload.parent_run_id.clone(),
            parent_generation: payload.parent_generation.clone(),
            history_branch: payload.history_branch.clone(),
            edits: payload
                .edits
                .iter()
                .cloned()
                .map(|mut edit| {
                    if let ScalarValue::String { value } = &mut edit.value {
                        *value = sanitize_event_text(std::mem::take(value));
                    }
                    edit
                })
                .collect(),
        }),
        Command::Retry(payload) => {
            ledger.retry_draft(workspace_id, &payload.original_submission_id)
        }
        _ => None,
    }
}

impl Drop for LatticeRuntime {
    fn drop(&mut self) {
        self.destroy_fallback();
    }
}

struct QueuedCommand {
    context: CommandContext,
    command: PreparedCommand,
    reservation: EventReservation,
    panic_reservation: EventReservation,
    _active: ActiveCommandPermit,
}

struct ActiveCommandPermit(Arc<std::sync::atomic::AtomicUsize>);

impl ActiveCommandPermit {
    fn acquire(counter: &Arc<std::sync::atomic::AtomicUsize>) -> Result<Self, String> {
        counter
            .fetch_update(Ordering::AcqRel, Ordering::Acquire, |current| {
                (current < MAX_ACTIVE_COMMANDS).then_some(current + 1)
            })
            .map_err(|_| {
                format!("the bounded {MAX_ACTIVE_COMMANDS}-command concurrency limit is reached")
            })?;
        Ok(Self(Arc::clone(counter)))
    }
}

impl Drop for ActiveCommandPermit {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::AcqRel);
    }
}

enum PreparedCommand {
    Launch,
    RefreshRuns,
    WatchRun {
        run_id: String,
    },
    Submit {
        submission_id: String,
        spec: Arc<CreateSubmissionSpec>,
    },
    LoadRunDetails {
        run_id: String,
    },
    DownloadArtifact(DownloadArtifactPayload),
    DownloadPackage {
        run_id: String,
    },
    LoadEditTargets {
        run_id: String,
    },
    Iterate(IteratePayload),
    AssistantStart {
        payload: AssistantStartTurnPayload,
        attachments: Vec<ResolvedAssistantAttachment>,
    },
    AssistantCancel(AssistantTurnPayload),
    AssistantReconnect(AssistantTurnPayload),
    AssistantCapabilities,
    AssistantResumeClarification(AssistantResumeClarificationPayload),
    History(Command),
}

enum PanicCleanup {
    None,
    Submission(String),
    Watch(String),
}

impl PreparedCommand {
    fn panic_cleanup(&self) -> PanicCleanup {
        match self {
            Self::Submit { submission_id, .. } => PanicCleanup::Submission(submission_id.clone()),
            Self::Iterate(payload) => PanicCleanup::Submission(payload.submission_id.clone()),
            Self::WatchRun { run_id } => PanicCleanup::Watch(run_id.clone()),
            _ => PanicCleanup::None,
        }
    }

    fn from_protocol(command: Command) -> Result<Self, String> {
        match command {
            Command::Launch(_) => Ok(Self::Launch),
            Command::RefreshRuns(_) => Ok(Self::RefreshRuns),
            Command::WatchRun(payload) => Ok(Self::WatchRun {
                run_id: payload.run_id,
            }),
            Command::LoadRunDetails(payload) => Ok(Self::LoadRunDetails {
                run_id: payload.run_id,
            }),
            Command::DownloadArtifact(payload) => Ok(Self::DownloadArtifact(payload)),
            Command::DownloadPackage(payload) => Ok(Self::DownloadPackage {
                run_id: payload.run_id,
            }),
            Command::LoadEditTargets(payload) => Ok(Self::LoadEditTargets {
                run_id: payload.run_id,
            }),
            Command::Submit(_)
            | Command::Retry(_)
            | Command::Iterate(_)
            | Command::StopWatching(_)
            | Command::CloseWorkspace(_)
            | Command::Shutdown(_)
            | Command::AssistantCancelTurn(_)
            | Command::AssistantReconnectTurn(_) => {
                Err("command preparation invariant failed".into())
            }
            Command::AssistantStartTurn(_) => Err("command preparation invariant failed".into()),
            history if history.is_history() => Ok(Self::History(history)),
            Command::AssistantGetCapabilities(_) | Command::AssistantResumeClarification(_) => {
                Err("command preparation invariant failed".into())
            }
            _ => Err("command preparation invariant failed".into()),
        }
    }
}

#[derive(Clone)]
struct CreateSubmissionSpec {
    submission_id: String,
    brief: String,
    original_brief: String,
    params: Map<String, Value>,
    starting_point: Option<StartingPoint>,
    attachments: Vec<ResolvedAttachment>,
}

impl CreateSubmissionSpec {
    fn new(payload: SubmitPayload, attachments: Vec<ResolvedAttachment>) -> Self {
        Self {
            submission_id: payload.submission_id,
            brief: payload.brief.trim().to_owned(),
            original_brief: payload.brief,
            params: payload.params,
            starting_point: payload.starting_point,
            attachments,
        }
    }

    fn attachment_bytes(&self) -> usize {
        self.attachments
            .iter()
            .map(|attachment| attachment.bytes.len())
            .sum()
    }

    fn snapshot(&self) -> DraftSnapshot {
        DraftSnapshot::Create {
            brief: sanitize_event_text(self.original_brief.clone()),
            params: sanitize_event_map(self.params.clone()),
            starting_point: self.starting_point.clone(),
            attachments: self
                .attachments
                .iter()
                .map(|attachment| AttachmentMetadata {
                    filename: attachment.filename.clone(),
                    kind: attachment.kind.clone(),
                    byte_count: attachment.bytes.len(),
                })
                .collect(),
        }
    }

    fn core_command(&self) -> SubmissionCommand {
        let input_artifacts = self
            .attachments
            .iter()
            .map(|attachment| InputArtifact {
                filename: attachment.filename.clone(),
                kind: attachment.kind.clone(),
                bytes: attachment.bytes.to_vec(),
                provenance: attachment.provenance.clone(),
            })
            .collect();
        match &self.starting_point {
            None => SubmissionCommand::General {
                text: self.brief.clone(),
                params: self.params.clone(),
                input_artifacts,
            },
            Some(StartingPoint::Template {
                family: TemplateFamilyName::ElectronicsEnclosure,
            }) => SubmissionCommand::Template {
                family: TemplateFamily::ElectronicsEnclosure,
                text: self.brief.clone(),
                params: self.params.clone(),
                input_artifacts,
            },
            Some(StartingPoint::Template {
                family: TemplateFamilyName::AdapterPlate,
            }) => SubmissionCommand::Template {
                family: TemplateFamily::AdapterPlate,
                text: self.brief.clone(),
                params: self.params.clone(),
                input_artifacts,
            },
        }
    }
}

fn spec_submission_id(spec: &CreateSubmissionSpec) -> &str {
    &spec.submission_id
}

#[derive(Clone)]
struct ResolvedAttachment {
    filename: String,
    kind: String,
    provenance: Map<String, Value>,
    bytes: Arc<[u8]>,
}

#[derive(Clone, Debug)]
struct ResolvedAssistantAttachment {
    metadata: AssistantStagedAttachment,
    bytes: Arc<[u8]>,
}

async fn worker_loop(
    client: LatticeClient,
    poll_interval: Duration,
    mut commands: mpsc::Receiver<QueuedCommand>,
    mut shutdown: watch::Receiver<bool>,
    shared: Arc<RuntimeShared>,
) -> Result<(), String> {
    let coordinator = RunCoordinator::with_config(
        client.clone(),
        lattice_core::CoordinatorConfig {
            poll_interval,
            max_transient_get_retries: 3,
        },
    )
    .expect("validated nonzero poll interval");
    let backend = Arc::new(tokio::sync::Mutex::new(BackendManager::new(client.clone())));
    let mut tasks = JoinSet::new();
    let mut task_error = None;

    loop {
        tokio::select! {
            biased;
            changed = shutdown.changed() => {
                if changed.is_err() || *shutdown.borrow() {
                    break;
                }
            }
            command = commands.recv() => {
                let Some(command) = command else { break; };
                dispatch_command(
                    command,
                    client.clone(),
                    coordinator.clone(),
                    Arc::clone(&backend),
                    Arc::clone(&shared),
                    &mut tasks,
                );
            }
            joined = tasks.join_next(), if !tasks.is_empty() => {
                if let Some(Err(error)) = joined {
                    task_error = Some(format!("runtime command task failed: {error}"));
                    break;
                }
            }
        }
    }

    commands.close();
    shared.watches.cancel_all();
    shared.history_observations.cancel_all();
    tasks.abort_all();
    let deadline = tokio::time::Instant::now() + WORKER_TASK_DRAIN_TIMEOUT;
    while !tasks.is_empty() {
        if tokio::time::timeout_at(deadline, tasks.join_next())
            .await
            .is_err()
        {
            break;
        }
    }
    let mut backend = backend.lock().await;
    let backend_result = backend.stop().map_err(|error| {
        format!(
            "could not stop the app-owned backend: {}",
            backend_error_message(&error)
        )
    });
    {
        let _state = lock(&shared.state_gate);
        lock(&shared.transfers).clear();
        lock(&shared.ledger).clear();
    }
    match (task_error, backend_result) {
        (Some(task_error), Err(backend_error)) => Err(format!("{task_error}; {backend_error}")),
        (Some(task_error), Ok(())) => Err(task_error),
        (None, backend_result) => backend_result,
    }
}

fn dispatch_command(
    queued: QueuedCommand,
    client: LatticeClient,
    coordinator: RunCoordinator,
    backend: Arc<tokio::sync::Mutex<BackendManager>>,
    shared: Arc<RuntimeShared>,
    tasks: &mut JoinSet<()>,
) {
    let QueuedCommand {
        context,
        command,
        reservation,
        mut panic_reservation,
        _active,
    } = queued;
    if !shared.context_is_current(&context) {
        return;
    }
    let panic_context = context.clone();
    let panic_cleanup = command.panic_cleanup();
    let panic_shared = Arc::clone(&shared);
    tasks.spawn(async move {
        let _active = _active;
        let outcome = AssertUnwindSafe(async move {
            match command {
                PreparedCommand::Launch => {
                    execute_launch(context, client, backend, shared, reservation).await;
                }
                PreparedCommand::RefreshRuns => {
                    execute_refresh(context, client, shared, reservation).await;
                }
                PreparedCommand::WatchRun { run_id } => {
                    execute_watch(context, run_id, coordinator, shared, reservation).await;
                }
                PreparedCommand::Submit {
                    submission_id,
                    spec,
                } => {
                    execute_submission(SubmissionExecution {
                        context,
                        submission_id,
                        command: spec.core_command(),
                        draft: spec.snapshot(),
                        iteration_parent: None,
                        coordinator,
                        shared,
                        reservation,
                    })
                    .await;
                }
                PreparedCommand::Iterate(payload) => {
                    let draft = DraftSnapshot::Iterate {
                        parent_run_id: payload.parent_run_id.clone(),
                        parent_generation: payload.parent_generation.clone(),
                        history_branch: payload.history_branch.clone(),
                        edits: payload
                            .edits
                            .iter()
                            .cloned()
                            .map(|mut edit| {
                                if let ScalarValue::String { value } = &mut edit.value {
                                    *value = sanitize_event_text(std::mem::take(value));
                                }
                                edit
                            })
                            .collect(),
                    };
                    let edits = payload
                        .edits
                        .iter()
                        .map(|edit| Edit {
                            entity: edit.entity.clone(),
                            field: edit.field.clone(),
                            new_value: edit.value.to_json(),
                        })
                        .collect();
                    let command = if let Some(history_branch) = payload.history_branch.clone() {
                        SubmissionCommand::IterateOnHistoryBranch {
                            parent_run_id: payload.parent_run_id.clone(),
                            parent_generation: Some(payload.parent_generation.clone()),
                            history_branch,
                            edits,
                        }
                    } else {
                        SubmissionCommand::Iterate {
                            parent_run_id: payload.parent_run_id.clone(),
                            parent_generation: Some(payload.parent_generation.clone()),
                            edits,
                        }
                    };
                    execute_submission(SubmissionExecution {
                        context,
                        submission_id: payload.submission_id,
                        command,
                        draft,
                        iteration_parent: Some((payload.parent_run_id, payload.parent_generation)),
                        coordinator,
                        shared,
                        reservation,
                    })
                    .await;
                }
                PreparedCommand::LoadRunDetails { run_id } => {
                    execute_details(context, run_id, client, shared, reservation).await;
                }
                PreparedCommand::DownloadArtifact(payload) => {
                    execute_artifact_download(context, payload, client, shared, reservation).await;
                }
                PreparedCommand::DownloadPackage { run_id } => {
                    execute_package_download(context, run_id, client, shared, reservation).await;
                }
                PreparedCommand::LoadEditTargets { run_id } => {
                    execute_edit_targets(context, run_id, client, shared, reservation).await;
                }
                PreparedCommand::AssistantStart {
                    payload,
                    attachments,
                } => {
                    execute_assistant_start(
                        context,
                        payload,
                        attachments,
                        client,
                        shared,
                        reservation,
                    )
                    .await
                }
                PreparedCommand::AssistantCancel(payload) => {
                    execute_assistant_cancel(context, payload, client, shared, reservation).await
                }
                PreparedCommand::AssistantReconnect(payload) => {
                    execute_assistant_reconnect(context, payload, client, shared, reservation).await
                }
                PreparedCommand::AssistantCapabilities => {
                    execute_assistant_capabilities(context, client, shared, reservation).await
                }
                PreparedCommand::AssistantResumeClarification(payload) => {
                    execute_assistant_resume_clarification(
                        context,
                        payload,
                        client,
                        shared,
                        reservation,
                    )
                    .await
                }
                PreparedCommand::History(command) => {
                    execute_history(context, command, client, shared, reservation).await
                }
            }
        })
        .catch_unwind()
        .await;
        if outcome.is_err() {
            handle_command_panic(
                &panic_context,
                panic_cleanup,
                &panic_shared,
                &mut panic_reservation,
            );
        }
    });
}

async fn execute_assistant_capabilities(
    context: CommandContext,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let capabilities = client.assistant_capabilities_typed().await;
    let backend_healthy = client
        .health()
        .await
        .map(|health| matches!(health.status.as_str(), "ok" | "healthy" | "ready"))
        .unwrap_or(false);
    let capabilities = capabilities.unwrap_or_else(|_| lattice_core::AssistantCapabilities {
        protocol_version: lattice_core::ASSISTANT_PROTOCOL_VERSION,
        assistant: lattice_core::AssistantCapabilitySurface {
            available: false,
            reason_code: Some("capabilities_unavailable".into()),
            ..Default::default()
        },
        ..Default::default()
    });
    let _ = emit_assistant_event(
        &context,
        BridgeEvent::AssistantCapabilities {
            capabilities,
            backend_healthy,
        },
        shared,
        &mut reservation,
    )
    .await;
}

async fn execute_assistant_resume_clarification(
    context: CommandContext,
    payload: AssistantResumeClarificationPayload,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let request = lattice_core::AssistantClarificationResumeRequest {
        protocol_version: lattice_core::ASSISTANT_PROTOCOL_VERSION,
        idempotency_key: payload.idempotency_key,
        clarification_id: payload.clarification_id,
        answer: payload.answer,
    };
    match client
        .assistant_resume_clarification(&payload.turn_id, &request.clarification_id, &request)
        .await
    {
        Ok(status) => {
            watch_assistant_events(
                &context,
                &status.turn_id,
                Some(status.latest_sequence.saturating_sub(1)),
                client,
                shared,
                &mut reservation,
            )
            .await
        }
        Err(error) => {
            let _ = emit_assistant_event(
                &context,
                BridgeEvent::AssistantStreamState {
                    turn_id: payload.turn_id,
                    state: "resume_rejected".into(),
                    after_sequence: None,
                    attempt: 0,
                    recovery_required: false,
                    error: Some(client_error(&error)),
                },
                shared,
                &mut reservation,
            )
            .await;
        }
    }
}

async fn execute_assistant_start(
    context: CommandContext,
    payload: AssistantStartTurnPayload,
    attachments: Vec<ResolvedAssistantAttachment>,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let mode = match payload.mode.as_str() {
        "autopilot" => AssistantMode::Autopilot,
        "advanced" => AssistantMode::Advanced,
        _ => {
            reservation.emit(EventEnvelope::new(
                &context,
                BridgeEvent::AssistantUnavailable {
                    turn_id: payload.conversation_id,
                    submission_id: Some(payload.idempotency_key),
                    error: SafeError::new("invalid_mode", "assistant mode is invalid"),
                },
            ));
            return;
        }
    };
    let mut uploaded_attachments = Vec::with_capacity(attachments.len());
    for attachment in attachments {
        let metadata = attachment.metadata;
        if !emit_assistant_event(
            &context,
            BridgeEvent::AssistantAttachmentState {
                attachment_id: metadata.sha256.clone(),
                display_name: metadata.display_filename.clone(),
                state: "uploading".into(),
                progress: 0.0,
                error: None,
            },
            shared.clone(),
            &mut reservation,
        )
        .await
        {
            return;
        }
        let uploaded = match client
            .assistant_upload_attachment(
                &metadata.display_filename,
                &attachment.bytes,
                Some(&metadata.media_type),
            )
            .await
        {
            Ok(uploaded)
                if uploaded.protocol_version == lattice_core::ASSISTANT_PROTOCOL_VERSION
                    && uploaded.attachment_id == metadata.sha256
                    && uploaded.sha256 == metadata.sha256
                    && uploaded.display_filename == metadata.display_filename
                    && uploaded.size_bytes == metadata.size_bytes =>
            {
                uploaded
            }
            Ok(_) => {
                let message = "the attachment service returned mismatched integrity metadata";
                let _ = emit_assistant_event(
                    &context,
                    BridgeEvent::AssistantAttachmentState {
                        attachment_id: metadata.sha256.clone(),
                        display_name: metadata.display_filename.clone(),
                        state: "failed".into(),
                        progress: 0.0,
                        error: Some(SafeError::new("attachment_integrity", message)),
                    },
                    shared.clone(),
                    &mut reservation,
                )
                .await;
                let _ = emit_assistant_event(
                    &context,
                    BridgeEvent::AssistantUnavailable {
                        turn_id: payload.conversation_id.clone(),
                        submission_id: Some(payload.idempotency_key.clone()),
                        error: SafeError::new("attachment_integrity", message),
                    },
                    shared,
                    &mut reservation,
                )
                .await;
                return;
            }
            Err(error) => {
                let message = error.to_string();
                let _ = emit_assistant_event(
                    &context,
                    BridgeEvent::AssistantAttachmentState {
                        attachment_id: metadata.sha256.clone(),
                        display_name: metadata.display_filename.clone(),
                        state: "failed".into(),
                        progress: 0.0,
                        error: Some(SafeError::new("attachment_upload", &message)),
                    },
                    shared.clone(),
                    &mut reservation,
                )
                .await;
                let _ = emit_assistant_event(
                    &context,
                    BridgeEvent::AssistantUnavailable {
                        turn_id: payload.conversation_id.clone(),
                        submission_id: Some(payload.idempotency_key.clone()),
                        error: SafeError::new("attachment_upload", &message),
                    },
                    shared,
                    &mut reservation,
                )
                .await;
                return;
            }
        };
        if !emit_assistant_event(
            &context,
            BridgeEvent::AssistantAttachmentState {
                attachment_id: uploaded.attachment_id.clone(),
                display_name: uploaded.display_filename.clone(),
                state: "ready".into(),
                progress: 1.0,
                error: None,
            },
            shared.clone(),
            &mut reservation,
        )
        .await
        {
            return;
        }
        uploaded_attachments.push(AssistantAttachmentRef {
            attachment_id: uploaded.attachment_id,
            sha256: uploaded.sha256,
            display_filename: uploaded.display_filename,
            media_type: uploaded.media_type,
            size_bytes: uploaded.size_bytes,
            kind: uploaded.kind,
        });
    }
    let request = AssistantTurnRequest {
        protocol_version: lattice_core::ASSISTANT_PROTOCOL_VERSION,
        idempotency_key: payload.idempotency_key,
        workspace_id: payload
            .workspace_id
            .or_else(|| Some(context.workspace_id.clone())),
        project_id: payload.project_id,
        conversation_id: payload.conversation_id,
        message: payload.message,
        mode,
        attachments: uploaded_attachments,
        allow_web_search: payload.allow_web_search,
        engineering_settings: payload
            .engineering_settings
            .map(|settings| settings.into_iter().collect()),
        parent_generation: payload.parent_generation,
        parent_version: payload.parent_version,
    };
    match client.assistant_start_turn(&request).await {
        Ok(status) => {
            let _ = emit_assistant_event(
                &context,
                BridgeEvent::AssistantTurnAdmitted {
                    submission_id: request.idempotency_key.clone(),
                    conversation_id: request.conversation_id.clone(),
                    turn_id: status.turn_id.clone(),
                    idempotency_key: request.idempotency_key.clone(),
                    run_id: None,
                },
                shared.clone(),
                &mut reservation,
            )
            .await;
            watch_assistant_events(
                &context,
                &status.turn_id,
                None,
                client,
                shared,
                &mut reservation,
            )
            .await
        }
        Err(error) => reservation.emit(EventEnvelope::new(
            &context,
            BridgeEvent::AssistantUnavailable {
                turn_id: request.conversation_id,
                submission_id: Some(request.idempotency_key),
                error: client_error(&error),
            },
        )),
    }
}

async fn execute_assistant_cancel(
    context: CommandContext,
    payload: AssistantTurnPayload,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    match client.assistant_cancel_turn(&payload.turn_id).await {
        Ok(status) => {
            watch_assistant_events(
                &context,
                &status.turn_id,
                Some(status.latest_sequence.saturating_sub(1)),
                client,
                shared,
                &mut reservation,
            )
            .await
        }
        Err(error) => reservation.emit(EventEnvelope::new(
            &context,
            BridgeEvent::AssistantCancelUncertain {
                turn_id: payload.turn_id,
                recovery_required: true,
                error: SafeError::new("assistant_cancel_uncertain", error.to_string()),
            },
        )),
    }
}

async fn execute_assistant_reconnect(
    context: CommandContext,
    payload: AssistantTurnPayload,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    watch_assistant_events(
        &context,
        &payload.turn_id,
        payload.after_sequence,
        client,
        shared,
        &mut reservation,
    )
    .await;
}

async fn watch_assistant_events(
    context: &CommandContext,
    turn_id: &str,
    after: Option<u64>,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    reservation: &mut EventReservation,
) {
    let mut cursor = after;
    let mut attempt = 0u32;
    while shared.context_is_current(context) {
        let (terminal, last) = replay_assistant_events(
            context,
            turn_id,
            cursor,
            client.clone(),
            shared.clone(),
            reservation,
        )
        .await;
        if terminal || !shared.context_is_current(context) {
            break;
        }
        if let Some(last) = last {
            cursor = Some(last);
        }
        attempt = attempt.saturating_add(1);
        let exhausted = attempt > ASSISTANT_STREAM_RETRY_BUDGET;
        let _ = emit_assistant_event(
            context,
            BridgeEvent::AssistantStreamState {
                turn_id: turn_id.to_owned(),
                state: if exhausted { "exhausted" } else { "retrying" }.into(),
                after_sequence: cursor,
                attempt,
                recovery_required: exhausted,
                error: None,
            },
            shared.clone(),
            reservation,
        )
        .await;
        if exhausted {
            break;
        }
        tokio::time::sleep(Duration::from_millis(
            40u64.saturating_mul(1u64 << attempt.min(6)),
        ))
        .await;
    }
}

async fn replay_assistant_events(
    context: &CommandContext,
    turn_id: &str,
    after: Option<u64>,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    reservation: &mut EventReservation,
) -> (bool, Option<u64>) {
    let (sender, frames) = mpsc::channel(8);
    let skipped_sequences = Arc::new(Mutex::new(HashSet::new()));
    let observed_skips = skipped_sequences.clone();
    let streaming = client.stream_assistant_events_observing_skips(
        turn_id,
        after,
        sender,
        move |sequence, _event_type| {
            lock(&observed_skips).insert(sequence);
        },
    );
    replay_assistant_frame_stream(
        context,
        turn_id,
        after,
        &client,
        shared,
        reservation,
        frames,
        skipped_sequences,
        streaming,
    )
    .await
}

fn advance_assistant_cursor_over_skips(
    after: Option<u64>,
    last: &mut Option<u64>,
    skipped_sequences: &Mutex<HashSet<u64>>,
) {
    let initial_cursor = last.or(after).unwrap_or(0);
    let mut cursor = initial_cursor;
    let mut skipped = lock(skipped_sequences);
    skipped.retain(|sequence| *sequence > cursor);
    while let Some(next) = cursor.checked_add(1) {
        if !skipped.remove(&next) {
            break;
        }
        cursor = next;
    }
    if cursor > initial_cursor {
        *last = Some(cursor);
    }
}

#[allow(clippy::too_many_arguments)]
async fn replay_assistant_frame_stream<F>(
    context: &CommandContext,
    turn_id: &str,
    after: Option<u64>,
    client: &LatticeClient,
    shared: Arc<RuntimeShared>,
    reservation: &mut EventReservation,
    mut frames: mpsc::Receiver<AssistantEventFrame>,
    skipped_sequences: Arc<Mutex<HashSet<u64>>>,
    streaming: F,
) -> (bool, Option<u64>)
where
    F: Future<Output = Result<(), ClientError>>,
{
    tokio::pin!(streaming);
    let mut stream_result = None;
    let mut last = None;

    loop {
        if !shared.context_is_current(context) {
            return (true, last);
        }
        let next = if stream_result.is_some() {
            frames.recv().await
        } else {
            tokio::select! {
                result = &mut streaming => {
                    stream_result = Some(result);
                    continue;
                }
                frame = frames.recv() => frame,
                _ = tokio::time::sleep(Duration::from_millis(40)) => {
                    continue;
                }
            }
        };
        let Some(mut frame) = next else {
            advance_assistant_cursor_over_skips(after, &mut last, &skipped_sequences);
            let result = match stream_result.take() {
                Some(result) => result,
                None => streaming.as_mut().await,
            };
            if let Err(error) = result {
                let _ = emit_assistant_event(
                    context,
                    BridgeEvent::AssistantStreamState {
                        turn_id: turn_id.to_owned(),
                        state: "transport_error".into(),
                        after_sequence: last,
                        attempt: 0,
                        recovery_required: true,
                        error: Some(client_error(&error)),
                    },
                    shared,
                    reservation,
                )
                .await;
                return (false, last);
            }
            return (false, last);
        };

        advance_assistant_cursor_over_skips(after, &mut last, &skipped_sequences);
        if frame.sequence <= last.unwrap_or(after.unwrap_or(0)) {
            continue;
        }
        if let Some(previous) = last.or(after) {
            if frame.sequence > previous.saturating_add(1) {
                let _ = emit_assistant_event(
                    context,
                    BridgeEvent::AssistantStreamState {
                        turn_id: turn_id.to_owned(),
                        state: "gap_detected".into(),
                        after_sequence: Some(previous),
                        attempt: 0,
                        recovery_required: true,
                        error: Some(SafeError::new(
                            "assistant_stream_gap",
                            "assistant event replay has a sequence gap",
                        )),
                    },
                    shared.clone(),
                    reservation,
                )
                .await;
                return (false, last);
            }
        }
        last = Some(frame.sequence);
        let mut staged_transfer_id = None;
        if frame.event_type == "artifact_ready" && frame.data.get("artifact_id").is_some() {
            let Ok((transfer_id, byte_count)) =
                stage_assistant_artifact(context, turn_id, &frame.data, client, &shared).await
            else {
                // A rich artifact frame is an integrity claim. If its bytes
                // cannot be authenticated and staged, do not forward a
                // metadata-only substitute that Swift might present as real.
                continue;
            };
            let Some(data) = frame.data.as_object_mut() else {
                lock(&shared.transfers).discard(transfer_id);
                continue;
            };
            data.insert("transfer_id".into(), Value::from(transfer_id));
            data.insert("byte_count".into(), Value::from(byte_count));
            staged_transfer_id = Some(transfer_id);
        }
        let terminal = matches!(
            frame.event_type.as_str(),
            "completed" | "canceled" | "failed"
        );
        if !emit_assistant_event(
            context,
            bridge_assistant_frame(frame),
            shared.clone(),
            reservation,
        )
        .await
        {
            if let Some(transfer_id) = staged_transfer_id {
                lock(&shared.transfers).discard(transfer_id);
            }
            return (true, last);
        }
        if terminal {
            return (true, last);
        }
    }
}

fn bridge_assistant_frame(mut frame: AssistantEventFrame) -> BridgeEvent {
    frame.data = sanitize_event_value_bounded(frame.data);
    if frame.event_type != "turn_status" {
        return BridgeEvent::AssistantFrame { frame };
    }

    let status = frame.data.as_object();
    let phase = status
        .and_then(|values| values.get("phase"))
        .and_then(Value::as_str)
        .filter(|value| !value.trim().is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| "unknown".into());
    let total_steps = status
        .and_then(|values| values.get("total_steps"))
        .and_then(Value::as_u64)
        .unwrap_or(0);
    let completed_steps = status
        .and_then(|values| values.get("completed_steps"))
        .and_then(Value::as_u64)
        .unwrap_or(0)
        .min(total_steps);
    let cost_usd = status
        .and_then(|values| values.get("cost_usd"))
        .and_then(Value::as_f64)
        .filter(|value| value.is_finite() && *value >= 0.0);
    let model_usage = status
        .and_then(|values| values.get("model_usage"))
        .filter(|value| !value.is_null())
        .cloned();

    BridgeEvent::AssistantTurnStatus {
        turn_id: frame.turn_id,
        sequence: frame.sequence,
        phase,
        completed_steps,
        total_steps,
        cost_usd,
        model_usage,
    }
}

async fn stage_assistant_artifact(
    context: &CommandContext,
    turn_id: &str,
    data: &Value,
    client: &LatticeClient,
    shared: &RuntimeShared,
) -> Result<(u64, usize), String> {
    let object = data
        .as_object()
        .ok_or_else(|| "assistant artifact metadata is not an object".to_owned())?;
    let required_string = |name: &str| {
        object
            .get(name)
            .and_then(Value::as_str)
            .filter(|value| !value.is_empty())
            .ok_or_else(|| format!("assistant artifact is missing {name}"))
    };
    let artifact_id = required_string("artifact_id")?;
    let kind = required_string("kind")?;
    let bytes = client
        .assistant_artifact_bytes(turn_id, data)
        .await
        .map_err(|error| error.to_string())?;
    let display_name = format!("{artifact_id}.{kind}");
    let staged = shared.with_current(context, || {
        lock(&shared.transfers).insert_download(bytes, display_name, context.workspace_id.clone())
    });
    staged.ok_or_else(|| "assistant artifact completed for a stale workspace".to_owned())?
}

async fn emit_assistant_event(
    context: &CommandContext,
    event: BridgeEvent,
    shared: Arc<RuntimeShared>,
    reservation: &mut EventReservation,
) -> bool {
    while !reservation.has_remaining() {
        if !shared.context_is_current(context) {
            return false;
        }
        match shared.events.reserve(1) {
            Ok(next) => {
                *reservation = next;
                break;
            }
            Err(_) => tokio::time::sleep(Duration::from_millis(10)).await,
        }
    }
    if !shared.context_is_current(context) {
        return false;
    }
    reservation.emit(EventEnvelope::new(context, event));
    true
}

fn handle_command_panic(
    context: &CommandContext,
    cleanup: PanicCleanup,
    shared: &RuntimeShared,
    reservation: &mut EventReservation,
) {
    let _state = lock(&shared.state_gate);
    if !shared.context_is_current(context) {
        return;
    }
    let submission_id = match cleanup {
        PanicCleanup::None => None,
        PanicCleanup::Submission(submission_id) => {
            let run_id =
                lock(&shared.ledger).cancel_submission(&context.workspace_id, &submission_id);
            if let Some(run_id) = run_id {
                shared.watches.cancel(&context.workspace_id, &run_id);
            }
            Some(submission_id)
        }
        PanicCleanup::Watch(run_id) => {
            shared.watches.cancel(&context.workspace_id, &run_id);
            None
        }
    };
    reservation.emit(EventEnvelope::new(
        context,
        BridgeEvent::CommandError {
            submission_id,
            draft: None,
            error: SafeError::new(
                "internal_panic",
                "a runtime command panic was contained and its local state was canceled",
            ),
        },
    ));
}

async fn execute_launch(
    context: CommandContext,
    client: LatticeClient,
    backend: Arc<tokio::sync::Mutex<BackendManager>>,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let backend_event = {
        let mut backend = backend.lock().await;
        let start = backend.start_if_needed().await;
        let ownership = backend.ownership();
        match start {
            Ok(BackendStart::ConnectedExisting) => BridgeEvent::BackendStatus {
                healthy: true,
                ownership: "external".into(),
                started_by_app: false,
                message: "Backend ready".into(),
            },
            Ok(BackendStart::AlreadyOwned { .. } | BackendStart::StartedOwned { .. }) => {
                BridgeEvent::BackendStatus {
                    healthy: true,
                    ownership: "owned".into(),
                    started_by_app: true,
                    message: "App-owned backend ready".into(),
                }
            }
            Err(error) => BridgeEvent::BackendStatus {
                healthy: false,
                ownership: backend_ownership_name(ownership).into(),
                started_by_app: matches!(ownership, BackendOwnership::Owned { .. }),
                message: backend_error_message(&error),
            },
        }
    };
    if !shared.emit_if_current(&context, &mut reservation, backend_event) {
        return;
    }
    let runs_event = match client.list_runs().await {
        Ok(runs) => BridgeEvent::RunsLoaded {
            runs: BridgeRuns::from(runs),
        },
        Err(error) => BridgeEvent::RunsError {
            error: client_error(&error),
        },
    };
    shared.emit_if_current(&context, &mut reservation, runs_event);
}

async fn execute_refresh(
    context: CommandContext,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let event = match client.list_runs().await {
        Ok(runs) => BridgeEvent::RunsLoaded {
            runs: BridgeRuns::from(runs),
        },
        Err(error) => BridgeEvent::RunsError {
            error: client_error(&error),
        },
    };
    shared.emit_if_current(&context, &mut reservation, event);
}

struct SubmissionExecution {
    context: CommandContext,
    submission_id: String,
    command: SubmissionCommand,
    draft: DraftSnapshot,
    iteration_parent: Option<(String, String)>,
    coordinator: RunCoordinator,
    shared: Arc<RuntimeShared>,
    reservation: EventReservation,
}

async fn execute_submission(execution: SubmissionExecution) {
    let SubmissionExecution {
        context,
        submission_id,
        command,
        draft,
        iteration_parent,
        coordinator,
        shared,
        mut reservation,
    } = execution;
    let mut handle = coordinator.submit(command);
    let cancellation = handle.cancellation();
    let mut registered_watch = None;
    while let Some(event) = handle.next_event().await {
        if !shared.context_is_current(&context) {
            handle.cancel_polling();
            return;
        }
        match event {
            CoordinatorEvent::Connecting => {
                if !shared.push_replaceable_if_current(
                    &context,
                    BridgeEvent::SubmissionConnecting {
                        submission_id: submission_id.clone(),
                    },
                ) {
                    handle.cancel_polling();
                    return;
                }
            }
            CoordinatorEvent::Submitted { run_id } => {
                let accepted = shared.with_current(&context, || {
                    if !lock(&shared.ledger).bind_run(
                        &context.workspace_id,
                        &submission_id,
                        &run_id,
                    ) {
                        reservation.emit(EventEnvelope::new(
                            &context,
                            BridgeEvent::CommandError {
                                submission_id: Some(submission_id.clone()),
                                draft: None,
                                error: SafeError::new(
                                    "runtime",
                                    "the accepted server run could not be bound to its active submission",
                                ),
                            },
                        ));
                        return None;
                    }
                    let token = shared.watches.register(
                        &context.workspace_id,
                        &run_id,
                        cancellation.clone(),
                    );
                    reservation.emit(EventEnvelope::new(
                        &context,
                        BridgeEvent::SubmissionAccepted {
                            submission_id: submission_id.clone(),
                            run_id: run_id.clone(),
                        },
                    ));
                    Some((run_id, token))
                });
                let Some(Some(accepted)) = accepted else {
                    handle.cancel_polling();
                    return;
                };
                registered_watch = Some(accepted);
            }
            CoordinatorEvent::Status { status } => {
                let run_id = status.id.clone();
                if !shared.push_replaceable_if_current(
                    &context,
                    BridgeEvent::SubmissionStatus {
                        submission_id: submission_id.clone(),
                        run_id,
                        status: BridgeRunStatus::from(*status),
                    },
                ) {
                    handle.cancel_polling();
                    return;
                }
            }
            CoordinatorEvent::TransientRetry {
                run_id,
                attempt,
                error,
            } => {
                if !shared.push_replaceable_if_current(
                    &context,
                    BridgeEvent::SubmissionTransientRetry {
                        submission_id: submission_id.clone(),
                        run_id,
                        attempt,
                        error: client_error(&error),
                    },
                ) {
                    handle.cancel_polling();
                    return;
                }
            }
            CoordinatorEvent::Finished { result } => {
                let FinishedRun {
                    status,
                    run,
                    artifacts,
                    parts,
                    checks,
                    report,
                    universal,
                    release_authority,
                    competency_authority,
                } = *result;
                let artifacts = client_resource(artifacts, BridgeArtifacts::from);
                let missing_stl = missing_stl(&artifacts);
                shared.with_current(&context, || {
                    if let Some((run_id, token)) = &registered_watch {
                        shared.watches.remove(&context.workspace_id, run_id, *token);
                    }
                    let retry_available =
                        lock(&shared.ledger).finish(&context.workspace_id, &submission_id);
                    reservation.emit(EventEnvelope::new(
                        &context,
                        BridgeEvent::SubmissionFinished {
                            submission_id,
                            run_id: run.id.clone(),
                            status: BridgeRunStatus::from(status),
                            run: run.into(),
                            artifacts,
                            parts: client_resource(parts, BridgeParts::from),
                            checks: client_resource(checks, BridgeChecks::from),
                            report: client_resource(report, sanitize_event_text),
                            universal: client_resource(universal, |document| {
                                sanitize_event_value(document.into_value())
                            }),
                            release_authority: authority_resource(
                                context.protocol_version,
                                release_authority,
                            ),
                            competency_authority: competency_resource(
                                context.protocol_version,
                                competency_authority,
                            ),
                            missing_stl,
                            retry_available,
                        },
                    ));
                });
                return;
            }
            CoordinatorEvent::PollingCancelled { run_id } => {
                shared.with_current(&context, || {
                    if let Some((watched_run_id, token)) = &registered_watch {
                        shared
                            .watches
                            .remove(&context.workspace_id, watched_run_id, *token);
                    }
                    reservation.emit(EventEnvelope::new(
                        &context,
                        BridgeEvent::WatchingStopped {
                            run_id,
                            submission_id: Some(submission_id),
                            server_may_continue: true,
                            message: "Local polling stopped; the server run may continue.".into(),
                        },
                    ));
                });
                return;
            }
            CoordinatorEvent::Failed { run_id, error } => {
                shared.with_current(&context, || {
                    if let Some((run_id, token)) = &registered_watch {
                        shared.watches.remove(&context.workspace_id, run_id, *token);
                    }
                    let terminal =
                        run_id.is_none() || matches!(&error, CoordinatorError::RunFailed { .. });
                    let retry_available = terminal
                        && lock(&shared.ledger).finish(&context.workspace_id, &submission_id);
                    let event = if let (
                        Some((parent_run_id, parent_generation)),
                        CoordinatorError::Client(ClientError::Conflict { .. }),
                    ) = (&iteration_parent, &error)
                    {
                        BridgeEvent::StaleGeneration {
                            submission_id,
                            parent_run_id: parent_run_id.clone(),
                            parent_generation: parent_generation.clone(),
                            error: coordinator_error(&error),
                            reload_edit_targets: true,
                            draft,
                        }
                    } else {
                        BridgeEvent::SubmissionError {
                            submission_id,
                            run_id,
                            error: coordinator_error(&error),
                            draft,
                            retry_available,
                        }
                    };
                    reservation.emit(EventEnvelope::new(&context, event));
                });
                return;
            }
            CoordinatorEvent::Reconnected { .. } => {}
        }
    }
    shared.with_current(&context, || {
        if let Some((run_id, token)) = &registered_watch {
            shared.watches.remove(&context.workspace_id, run_id, *token);
        }
        let retry_available = registered_watch.is_none()
            && lock(&shared.ledger).finish(&context.workspace_id, &submission_id);
        reservation.emit(EventEnvelope::new(
            &context,
            BridgeEvent::SubmissionError {
                submission_id,
                run_id: registered_watch.map(|(run_id, _)| run_id),
                error: SafeError::new(
                    "runtime",
                    "the coordinator event stream ended without a terminal event",
                ),
                draft,
                retry_available,
            },
        ));
    });
}

async fn execute_watch(
    context: CommandContext,
    run_id: String,
    coordinator: RunCoordinator,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let mut handle = match coordinator.reconnect(run_id.clone()) {
        Ok(handle) => handle,
        Err(error) => {
            shared.emit_if_current(
                &context,
                &mut reservation,
                BridgeEvent::RunWatchError {
                    run_id: Some(run_id),
                    submission_id: None,
                    error: client_error(&error),
                    retry_available: false,
                },
            );
            return;
        }
    };
    let Some((watch_token, bound_submission_id)) = shared.with_current(&context, || {
        let watch_token =
            shared
                .watches
                .register(&context.workspace_id, &run_id, handle.cancellation());
        let bound_submission_id =
            lock(&shared.ledger).submission_for_run(&context.workspace_id, &run_id);
        (watch_token, bound_submission_id)
    }) else {
        handle.cancel_polling();
        return;
    };
    while let Some(event) = handle.next_event().await {
        if !shared.context_is_current(&context) {
            handle.cancel_polling();
            return;
        }
        match event {
            CoordinatorEvent::Reconnected { run_id } => {
                if !shared.emit_if_current(
                    &context,
                    &mut reservation,
                    BridgeEvent::RunWatchReconnected { run_id },
                ) {
                    handle.cancel_polling();
                    return;
                }
            }
            CoordinatorEvent::Status { status } => {
                let run_id = status.id.clone();
                if !shared.push_replaceable_if_current(
                    &context,
                    BridgeEvent::RunWatchStatus {
                        run_id,
                        status: BridgeRunStatus::from(*status),
                    },
                ) {
                    handle.cancel_polling();
                    return;
                }
            }
            CoordinatorEvent::TransientRetry {
                run_id,
                attempt,
                error,
            } => {
                if !shared.push_replaceable_if_current(
                    &context,
                    BridgeEvent::RunWatchTransientRetry {
                        run_id,
                        attempt,
                        error: client_error(&error),
                    },
                ) {
                    handle.cancel_polling();
                    return;
                }
            }
            CoordinatorEvent::Finished { result } => {
                let FinishedRun {
                    status,
                    run,
                    artifacts,
                    parts,
                    checks,
                    report,
                    universal,
                    release_authority,
                    competency_authority,
                } = *result;
                let artifacts = client_resource(artifacts, BridgeArtifacts::from);
                let missing_stl = missing_stl(&artifacts);
                shared.with_current(&context, || {
                    shared
                        .watches
                        .remove(&context.workspace_id, &run_id, watch_token);
                    let retry_available =
                        bound_submission_id.as_ref().is_some_and(|submission_id| {
                            lock(&shared.ledger)
                                .finish_bound_run(&context.workspace_id, submission_id, &run_id)
                                .unwrap_or(false)
                        });
                    reservation.emit(EventEnvelope::new(
                        &context,
                        BridgeEvent::RunWatchFinished {
                            run_id: run.id.clone(),
                            submission_id: bound_submission_id,
                            status: BridgeRunStatus::from(status),
                            run: run.into(),
                            artifacts,
                            parts: client_resource(parts, BridgeParts::from),
                            checks: client_resource(checks, BridgeChecks::from),
                            report: client_resource(report, sanitize_event_text),
                            universal: client_resource(universal, |document| {
                                sanitize_event_value(document.into_value())
                            }),
                            release_authority: authority_resource(
                                context.protocol_version,
                                release_authority,
                            ),
                            competency_authority: competency_resource(
                                context.protocol_version,
                                competency_authority,
                            ),
                            missing_stl,
                            retry_available,
                        },
                    ));
                });
                return;
            }
            CoordinatorEvent::PollingCancelled { run_id } => {
                shared.with_current(&context, || {
                    shared
                        .watches
                        .remove(&context.workspace_id, &run_id, watch_token);
                    reservation.emit(EventEnvelope::new(
                        &context,
                        BridgeEvent::WatchingStopped {
                            run_id,
                            submission_id: None,
                            server_may_continue: true,
                            message: "Local polling stopped; the server run may continue.".into(),
                        },
                    ));
                });
                return;
            }
            CoordinatorEvent::Failed {
                run_id: failed_run_id,
                error,
            } => {
                shared.with_current(&context, || {
                    shared
                        .watches
                        .remove(&context.workspace_id, &run_id, watch_token);
                    let terminal = matches!(&error, CoordinatorError::RunFailed { .. });
                    let retry_available = terminal
                        && bound_submission_id.as_ref().is_some_and(|submission_id| {
                            lock(&shared.ledger)
                                .finish_bound_run(&context.workspace_id, submission_id, &run_id)
                                .unwrap_or(false)
                        });
                    reservation.emit(EventEnvelope::new(
                        &context,
                        BridgeEvent::RunWatchError {
                            run_id: failed_run_id.or_else(|| Some(run_id.clone())),
                            submission_id: bound_submission_id,
                            error: coordinator_error(&error),
                            retry_available,
                        },
                    ));
                });
                return;
            }
            CoordinatorEvent::Connecting | CoordinatorEvent::Submitted { .. } => {}
        }
    }
    shared.with_current(&context, || {
        shared
            .watches
            .remove(&context.workspace_id, &run_id, watch_token);
        reservation.emit(EventEnvelope::new(
            &context,
            BridgeEvent::RunWatchError {
                run_id: Some(run_id),
                submission_id: bound_submission_id,
                error: SafeError::new(
                    "runtime",
                    "the reconnect event stream ended without a terminal event",
                ),
                retry_available: false,
            },
        ));
    });
}

async fn execute_details(
    context: CommandContext,
    run_id: String,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let (run, artifacts, parts, checks, report, universal, release_authority, competency_authority) = tokio::join!(
        client.run(&run_id),
        client.artifacts(&run_id),
        client.parts(&run_id),
        client.checks(&run_id),
        client.report(&run_id),
        client.universal_project(&run_id),
        client.verified_release_authority(&run_id),
        client.verified_competency_authority(&run_id),
    );
    let release_authority = bind_authority_to_run(&run, &run_id, release_authority);
    let competency_authority = bind_competency_to_run(&run, &run_id, competency_authority);
    shared.emit_if_current(
        &context,
        &mut reservation,
        BridgeEvent::RunDetailsLoaded {
            run_id,
            run: client_resource(run, BridgeRun::from),
            artifacts: client_resource(artifacts, BridgeArtifacts::from),
            parts: client_resource(parts, BridgeParts::from),
            checks: client_resource(checks, BridgeChecks::from),
            report: client_resource(report, sanitize_event_text),
            universal: client_resource(universal, |document| {
                sanitize_event_value(document.into_value())
            }),
            release_authority: authority_resource(context.protocol_version, release_authority),
            competency_authority: competency_resource(
                context.protocol_version,
                competency_authority,
            ),
        },
    );
}

async fn execute_artifact_download(
    context: CommandContext,
    payload: DownloadArtifactPayload,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let Ok(_download_permit) = Arc::clone(&shared.download_slots).acquire_owned().await else {
        return;
    };
    if shared.with_current(&context, || ()).is_none() {
        return;
    }
    let result = client.artifact_bytes(&payload.run_id, &payload.name).await;
    shared.with_current(&context, || {
        let event = match result {
            Ok(bytes) => match lock(&shared.transfers).insert_download(
                bytes,
                payload.name.clone(),
                context.workspace_id.clone(),
            ) {
                Ok((transfer_id, byte_count)) => BridgeEvent::ArtifactReady {
                    run_id: payload.run_id,
                    name: payload.name,
                    purpose: payload.purpose,
                    transfer_id,
                    byte_count,
                },
                Err(error) => BridgeEvent::ArtifactError {
                    run_id: payload.run_id,
                    name: payload.name,
                    purpose: payload.purpose,
                    error: SafeError::new("transfer_limit", error),
                },
            },
            Err(error) => BridgeEvent::ArtifactError {
                run_id: payload.run_id,
                name: payload.name,
                purpose: payload.purpose,
                error: client_error(&error),
            },
        };
        reservation.emit(EventEnvelope::new(&context, event));
    });
}

async fn execute_package_download(
    context: CommandContext,
    run_id: String,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let Ok(_download_permit) = Arc::clone(&shared.download_slots).acquire_owned().await else {
        return;
    };
    if shared.with_current(&context, || ()).is_none() {
        return;
    }
    let result = client.package_bytes(&run_id).await;
    let filename = format!("{run_id}-package.zip");
    shared.with_current(&context, || {
        let event = match result {
            Ok(bytes) => match lock(&shared.transfers).insert_download(
                bytes,
                filename.clone(),
                context.workspace_id.clone(),
            ) {
                Ok((transfer_id, byte_count)) => BridgeEvent::PackageReady {
                    run_id,
                    filename,
                    purpose: crate::protocol::DownloadPurpose::Save,
                    transfer_id,
                    byte_count,
                },
                Err(error) => BridgeEvent::PackageError {
                    run_id,
                    filename,
                    purpose: crate::protocol::DownloadPurpose::Save,
                    error: SafeError::new("transfer_limit", error),
                },
            },
            Err(error) => BridgeEvent::PackageError {
                run_id,
                filename,
                purpose: crate::protocol::DownloadPurpose::Save,
                error: client_error(&error),
            },
        };
        reservation.emit(EventEnvelope::new(&context, event));
    });
}

async fn execute_edit_targets(
    context: CommandContext,
    run_id: String,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let result = client.edit_targets(&run_id).await;
    let event = match result {
        Ok(response) => {
            let (generation, targets) = normalize_edit_targets(response);
            BridgeEvent::EditTargetsLoaded {
                run_id,
                generation,
                targets,
            }
        }
        Err(error) => BridgeEvent::EditTargetsError {
            run_id,
            error: client_error(&error),
        },
    };
    shared.emit_if_current(&context, &mut reservation, event);
}

async fn execute_history(
    context: CommandContext,
    command: Command,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    match command {
        Command::HistoryLoadOverview(payload) => {
            let result = client.history_overview(&payload.run_id).await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "overview",
                result.map(|overview| normalize_history_overview(&overview)),
            );
        }
        Command::HistoryLoadBranches(payload) => {
            let result = client.history_overview(&payload.run_id).await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "branches",
                result.map(|overview| normalize_history_branches(&overview)),
            );
        }
        Command::HistoryLoadLog(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let log = client
                    .history_log(&overview.repository_identity(), &payload.branch, 200)
                    .await?;
                Ok((overview, log))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "log",
                result.map(|(overview, log)| normalize_history_log(&overview, &log)),
            );
        }
        Command::HistoryLoadCommit(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let commit = client
                    .history_commit(&overview.repository_identity(), &payload.commit)
                    .await?;
                Ok((overview, commit))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "commit",
                result.map(|(overview, commit)| normalize_history_commit(&overview, &commit)),
            );
        }
        Command::HistoryCreateBranch(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let branch = client
                    .create_history_branch(
                        &overview.repository_identity(),
                        &payload.branch,
                        Some(&payload.from_commit),
                    )
                    .await?;
                Ok((overview, branch))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "branch_created",
                result.map(|(overview, branch)| {
                    history_value(
                        &overview.repository_identity(),
                        serde_json::json!({"branch": normalize_history_branch(&branch)}),
                    )
                }),
            );
        }
        Command::HistoryCompare(payload) => {
            let base = match core_history_selector(&payload.base) {
                Ok(selector) => selector,
                Err(message) => {
                    emit_history_protocol_failure(
                        &context,
                        &shared,
                        &mut reservation,
                        Some(payload.run_id),
                        message,
                    );
                    return;
                }
            };
            let head = match core_history_selector(&payload.head) {
                Ok(selector) => selector,
                Err(message) => {
                    emit_history_protocol_failure(
                        &context,
                        &shared,
                        &mut reservation,
                        Some(payload.run_id),
                        message,
                    );
                    return;
                }
            };
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let comparison = client
                    .compare_history_selectors(
                        &overview.repository_identity(),
                        base.clone(),
                        head.clone(),
                    )
                    .await?;
                Ok((overview, comparison))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "comparison",
                result.map(|(overview, comparison)| {
                    normalize_history_comparison(&overview, &comparison, &base, &head)
                }),
            );
        }
        Command::HistoryMergePreview(payload) => {
            let ours = match core_history_selector(&payload.ours) {
                Ok(selector) => selector,
                Err(message) => {
                    emit_history_protocol_failure(
                        &context,
                        &shared,
                        &mut reservation,
                        Some(payload.run_id),
                        message,
                    );
                    return;
                }
            };
            let theirs = match core_history_selector(&payload.theirs) {
                Ok(selector) => selector,
                Err(message) => {
                    emit_history_protocol_failure(
                        &context,
                        &shared,
                        &mut reservation,
                        Some(payload.run_id),
                        message,
                    );
                    return;
                }
            };
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let preview = client
                    .preview_history_merge_selectors(
                        &overview.repository_identity(),
                        ours.clone(),
                        theirs.clone(),
                    )
                    .await?;
                Ok((overview, preview))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "merge_preview",
                result.map(|(overview, preview)| {
                    normalize_history_merge_preview(&overview, &preview, &ours, &theirs)
                }),
            );
        }
        Command::HistoryRestore(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let restored = client
                    .restore_history_with_idempotency(
                        &overview.repository_identity(),
                        &payload.commit,
                        &payload.branch,
                        &context.request_id,
                    )
                    .await?;
                Ok((overview, restored))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "restore_accepted",
                result.map(|(overview, restored)| {
                    history_value(
                        &overview.repository_identity(),
                        serde_json::json!({
                            "run_id": restored.run_id,
                            "context_run": restored.context_run,
                            "source_run": restored.source_run,
                            "source_commit": restored.source_commit,
                            "branch": restored.branch,
                            "requires_regeneration": restored.requires_regeneration,
                        }),
                    )
                }),
            );
        }
        Command::HistoryListRemotes(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let remotes = client
                    .list_history_remotes(&overview.repository_identity())
                    .await?;
                Ok((overview, remotes))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "remotes",
                result.map(|(overview, remotes)| normalize_history_remotes(&overview, &remotes)),
            );
        }
        Command::HistoryListRemoteBranches(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let branches = client
                    .list_history_remote_branches(&overview.repository_identity(), &payload.remote)
                    .await?;
                Ok((overview, branches))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "remote_branches",
                result.map(|(overview, branches)| {
                    normalize_history_remote_branches(&overview, &payload.remote, &branches)
                }),
            );
        }
        Command::HistoryConfigureRemote(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let remote = client
                    .configure_history_remote(
                        &overview.repository_identity(),
                        &payload.remote,
                        &payload.url,
                        payload.expected_revision,
                    )
                    .await?;
                Ok((overview, remote))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "remote_configured",
                result.map(|(overview, remote)| {
                    history_value(
                        &overview.repository_identity(),
                        normalize_history_remote(&remote),
                    )
                }),
            );
        }
        Command::HistoryRemoveRemote(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                client
                    .remove_history_remote(
                        &overview.repository_identity(),
                        &payload.remote,
                        payload.expected_revision,
                    )
                    .await?;
                Ok(overview)
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "remote_removed",
                result.map(|overview| {
                    history_value(
                        &overview.repository_identity(),
                        serde_json::json!({"remote": payload.remote}),
                    )
                }),
            );
        }
        Command::HistoryCreateLocalBranch(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let branch = client
                    .create_local_history_branch_from_remote(
                        &overview.repository_identity(),
                        &payload.remote,
                        CreateLocalRemoteRequest {
                            remote_branch: payload.remote_branch.clone(),
                            local_branch: payload.local_branch,
                            expected_remote_tip: payload.expected_remote_tip,
                        },
                    )
                    .await?;
                Ok((overview, branch))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "branch_created",
                result.map(|(overview, branch)| {
                    history_value(
                        &overview.repository_identity(),
                        serde_json::json!({
                            "branch": normalize_history_branch(&branch),
                            "remote": payload.remote,
                            "remote_branch": payload.remote_branch,
                        }),
                    )
                }),
            );
        }
        Command::HistoryStartRemoteOperation(payload) => {
            execute_history_remote_start(context, payload, client, shared, reservation).await;
        }
        Command::HistoryListOperations(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let operations = client
                    .list_history_remote_operations(&overview.repository_identity(), 200)
                    .await?;
                Ok((overview, operations))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "operations",
                result.and_then(|(overview, operations)| {
                    normalize_history_operations(&overview, &operations)
                        .map_err(history_protocol_client_error)
                }),
            );
        }
        Command::HistoryCancelOperation(payload) => {
            let result = async {
                let overview = client.history_overview(&payload.run_id).await?;
                let operation = client
                    .cancel_history_remote_operation(
                        &overview.repository_identity(),
                        &payload.operation_id,
                    )
                    .await?;
                Ok((overview, operation))
            }
            .await;
            emit_history_result(
                &context,
                &shared,
                &mut reservation,
                payload.run_id,
                "operation",
                result.and_then(|(overview, operation)| {
                    normalize_history_operation(&overview, &operation)
                        .map_err(history_protocol_client_error)
                }),
            );
        }
        _ => {
            emit_history_protocol_failure(
                &context,
                &shared,
                &mut reservation,
                None,
                "non-history command reached history execution".into(),
            );
        }
    }
}

fn emit_history_result(
    context: &CommandContext,
    shared: &RuntimeShared,
    reservation: &mut EventReservation,
    run_id: String,
    result_type: &str,
    result: Result<Value, ClientError>,
) {
    let event = match result {
        Ok(result) => BridgeEvent::HistoryResult {
            run_id,
            result_type: result_type.to_owned(),
            result,
        },
        Err(error) => history_client_failure(Some(run_id), &error),
    };
    shared.emit_if_current(context, reservation, event);
}

fn emit_history_protocol_failure(
    context: &CommandContext,
    shared: &RuntimeShared,
    reservation: &mut EventReservation,
    run_id: Option<String>,
    message: String,
) {
    shared.emit_if_current(
        context,
        reservation,
        BridgeEvent::HistoryError {
            run_id,
            code: "malformed_response".into(),
            message: sanitize_event_text(message),
            retryable: true,
        },
    );
}

fn history_protocol_client_error(message: String) -> ClientError {
    ClientError::Decode {
        path: "/history".into(),
        message,
    }
}

fn history_client_failure(run_id: Option<String>, error: &ClientError) -> BridgeEvent {
    let api = match error {
        ClientError::NotFound { envelope, .. }
        | ClientError::Conflict { envelope, .. }
        | ClientError::Rejected { envelope, .. }
        | ClientError::Server { envelope, .. } => Some(envelope),
        _ => None,
    };
    let raw_code = api.and_then(ApiErrorEnvelope::code);
    let code = normalized_history_error_code(raw_code).unwrap_or(match error {
        ClientError::InvalidBaseUrl(_)
        | ClientError::InvalidConfiguration(_)
        | ClientError::InvalidRunId(_)
        | ClientError::UnsafeArtifactName(_) => "invalid_configuration",
        ClientError::RunIdMismatch { .. } | ClientError::Decode { .. } => "malformed_response",
        ClientError::Timeout { .. } => "timeout",
        ClientError::Transport { .. } => "remote_unreachable",
        ClientError::NotFound { .. } => "not_found",
        ClientError::Conflict { .. } => "operation_conflict",
        ClientError::Rejected { .. } => "request_unavailable",
        ClientError::Server { .. } => "request_unavailable",
        ClientError::ResponseTooLarge { .. } => "oversized_transfer",
    });
    let fallback = client_error(error).message;
    let message = api
        .and_then(ApiErrorEnvelope::message)
        .map(|value| sanitize_event_text(value.to_owned()))
        .filter(|value| !value.is_empty())
        .unwrap_or(fallback);
    let retryable = matches!(
        error,
        ClientError::Timeout { .. } | ClientError::Transport { .. } | ClientError::Server { .. }
    ) || matches!(
        code,
        "authentication_required"
            | "remote_unreachable"
            | "timeout"
            | "interrupted"
            | "local_storage_failure"
    );
    BridgeEvent::HistoryError {
        run_id,
        code: code.into(),
        message,
        retryable,
    }
}

fn normalized_history_error_code(code: Option<&str>) -> Option<&str> {
    match code? {
        "ref_conflict" => Some("history_branch_moved"),
        code @ ("invalid_identity"
        | "malformed_response"
        | "request_unavailable"
        | "not_found"
        | "branch_exists"
        | "history_branch_moved"
        | "parent_history_unavailable"
        | "restore_source_mismatch"
        | "restore_input_mismatch"
        | "restore_submission_unavailable"
        | "idempotency_conflict"
        | "request_too_large"
        | "git_unavailable"
        | "history_unavailable"
        | "history_storage_unavailable"
        | "history_integrity_error"
        | "restore_backing_run_unavailable"
        | "invalid_configuration"
        | "capability_unavailable"
        | "authentication_required"
        | "remote_unreachable"
        | "remote_ref_missing"
        | "timeout"
        | "cancelled"
        | "object_format_mismatch"
        | "project_mismatch"
        | "hostile_or_corrupt_remote"
        | "oversized_transfer"
        | "remote_moved"
        | "stale_lease"
        | "non_fast_forward"
        | "diverged"
        | "verification_failed"
        | "local_storage_failure"
        | "operation_conflict"
        | "interrupted") => Some(code),
        _ => None,
    }
}

fn core_history_selector(payload: &HistorySelectorPayload) -> Result<HistorySelector, String> {
    match payload.kind.as_str() {
        "branch" => Ok(HistorySelector::branch(payload.value.clone())),
        "commit" => Ok(HistorySelector::commit(payload.value.clone())),
        _ => Err("history selector kind was not admitted by protocol validation".into()),
    }
}

fn history_identity_value(identity: &HistoryRepositoryIdentity) -> Value {
    serde_json::json!({
        "run_id": identity.run_id,
        "project": identity.project,
        "object_format": identity.object_format.as_str(),
    })
}

fn history_value(identity: &HistoryRepositoryIdentity, value: Value) -> Value {
    let mut value = value.as_object().cloned().unwrap_or_default();
    value.insert("identity".into(), history_identity_value(identity));
    Value::Object(value)
}

fn normalize_history_branch(branch: &HistoryBranch) -> Value {
    serde_json::json!({"name": branch.name, "tip": branch.tip})
}

fn normalize_history_overview(overview: &HistoryOverview) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "generation": overview.generation,
            "active_branch": overview.active_branch,
            "active_commit": overview.active_commit,
            "authored_state_sha256": overview.authored_state_sha256,
            "sha256_enabled": overview.sha256_enabled,
            "branches": overview.branches.iter().map(normalize_history_branch).collect::<Vec<_>>(),
        }),
    )
}

fn normalize_history_branches(overview: &HistoryOverview) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "branches": overview.branches.iter().map(normalize_history_branch).collect::<Vec<_>>(),
        }),
    )
}

fn normalize_history_actor(actor: Option<&Value>) -> Value {
    let Some(actor) = actor.and_then(Value::as_object) else {
        return Value::Null;
    };
    let kind = actor
        .get("kind")
        .or_else(|| actor.get("type"))
        .and_then(Value::as_str)
        .map(|value| sanitize_event_text(value.to_owned()));
    let name = actor
        .get("name")
        .or_else(|| actor.get("display_name"))
        .and_then(Value::as_str)
        .map(|value| sanitize_event_text(value.to_owned()));
    serde_json::json!({"kind": kind, "name": name})
}

fn normalize_history_log(
    overview: &HistoryOverview,
    log: &lattice_core::HistoryLogResponse,
) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "branch": log.branch,
            "commits": log.commits.iter().map(normalize_history_commit_summary).collect::<Vec<_>>(),
        }),
    )
}

fn normalize_history_commit_summary(commit: &HistoryCommit) -> Value {
    serde_json::json!({
        "oid": commit.oid,
        "parents": commit.parents,
        "branch": commit.branch,
        "message": sanitize_event_text(commit.message.clone()),
        "committed_at": commit.committed_at,
        "created_at": commit.created_at,
        "actor": normalize_history_actor(commit.actor.as_ref()),
        "source_run_id": commit.source_run_id,
        "source_generation": commit.source_generation,
        "source_state_hash": commit.source_state_hash,
        "authored_state_sha256": commit.authored_state_sha256,
        "operation": commit.operation,
    })
}

fn normalize_history_commit(overview: &HistoryOverview, commit: &HistoryCommitDetails) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "commit": commit.commit,
            "parents": commit.parents,
            "operation": commit.operation,
            "created_at": commit.created_at,
            "actor": normalize_history_actor(commit.actor.as_ref()),
            "source_run_id": commit.source_run_id,
            "source_generation": commit.source_generation,
            "source_state_hash": commit.source_state_hash,
            "authored_state_sha256": commit.authored_state_sha256,
            "authored_entities": commit.authored_entities.iter().map(normalize_history_entity).collect::<Vec<_>>(),
            "derived_entities": commit.derived_entities.iter().map(normalize_history_entity).collect::<Vec<_>>(),
            "artifact_pointers": commit.artifact_pointers.iter().map(normalize_history_artifact_pointer).collect::<Vec<_>>(),
            "input_artifact_pointers": commit.input_artifact_pointers.iter().map(|pointer| {
                serde_json::json!({
                    "id": pointer.id,
                    "kind": pointer.kind,
                    "sha256": pointer.sha256,
                    "size_bytes": pointer.size_bytes,
                    "availability": normalize_history_byte_availability(pointer.availability.as_ref()),
                })
            }).collect::<Vec<_>>(),
            "unsealed_artifact_ids": commit.unsealed_artifact_ids,
            "invalidated_entities": commit.invalidated_entities,
            "byte_availability": normalize_history_byte_availability(commit.byte_availability.as_ref()),
        }),
    )
}

fn normalize_history_entity(entity: &Value) -> Value {
    let object = entity.as_object();
    let id = object.and_then(|value| value.get("id")).cloned();
    let kind = object
        .and_then(|value| value.get("kind").or_else(|| value.get("type")))
        .cloned();
    serde_json::json!({
        "id": id,
        "kind": kind,
        "value": sanitize_event_value_bounded(entity.clone()),
    })
}

fn normalize_history_byte_availability(
    availability: Option<&lattice_core::HistoryByteAvailability>,
) -> Value {
    serde_json::json!({
        "bytes_in_history": availability.is_some_and(|value| value.bytes_in_history),
        "local_backing_state": availability
            .and_then(|value| value.local_backing_state.as_deref())
            .unwrap_or("unavailable"),
    })
}

fn normalize_history_artifact_pointer(pointer: &HistoryArtifactPointer) -> Value {
    serde_json::json!({
        "id": pointer.id,
        "kind": pointer.kind,
        "sha256": pointer.sha256,
        "size_bytes": pointer.size_bytes,
        "availability": normalize_history_byte_availability(pointer.availability.as_ref()),
    })
}

fn normalize_history_selector(selector: &HistorySelector) -> Value {
    serde_json::json!({"kind": selector.kind.as_str(), "value": selector.value})
}

fn normalize_history_comparison(
    overview: &HistoryOverview,
    comparison: &HistoryComparison,
    base: &HistorySelector,
    head: &HistorySelector,
) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "base_selector": normalize_history_selector(base),
            "head_selector": normalize_history_selector(head),
            "base_oid": comparison.base_oid,
            "head_oid": comparison.head_oid,
            "merge_bases": comparison.merge_bases,
            "authored_state_changed": comparison.authored_state_changed,
            "authored": normalize_history_diff(&comparison.authored),
            "derived": normalize_history_diff(&comparison.derived),
            "artifact_changes": comparison.artifact_changes.iter().map(|change| {
                serde_json::json!({
                    "id": change.id,
                    "before": change.before.as_ref().map(normalize_history_artifact_pointer),
                    "after": change.after.as_ref().map(normalize_history_artifact_pointer),
                })
            }).collect::<Vec<_>>(),
            "measurement_changes": comparison.measurement_changes.iter().map(|change| {
                serde_json::json!({
                    "id": change.id,
                    "before": change.before.clone().map(sanitize_event_value_bounded),
                    "after": change.after.clone().map(sanitize_event_value_bounded),
                })
            }).collect::<Vec<_>>(),
        }),
    )
}

fn normalize_history_diff(diff: &lattice_core::HistoryStateDiff) -> Value {
    serde_json::json!({
        "added": diff.added,
        "removed": diff.removed,
        "changed": diff.changed.iter().map(|change| {
            serde_json::json!({
                "id": change.id,
                "fields": change.fields.iter().map(|field| {
                    serde_json::json!({
                        "path": sanitize_event_text(field.path.clone()),
                        "old": sanitize_event_value_bounded(field.old.clone()),
                        "new": sanitize_event_value_bounded(field.new.clone()),
                    })
                }).collect::<Vec<_>>(),
            })
        }).collect::<Vec<_>>(),
    })
}

fn normalize_history_merge_preview(
    overview: &HistoryOverview,
    preview: &HistoryMergePreview,
    ours: &HistorySelector,
    theirs: &HistorySelector,
) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "ours_selector": normalize_history_selector(ours),
            "theirs_selector": normalize_history_selector(theirs),
            "base_commit": preview.base_commit,
            "ours_commit": preview.ours_commit,
            "theirs_commit": preview.theirs_commit,
            "clean": preview.clean,
            "conflicts": preview.conflicts.iter().map(|conflict| {
                serde_json::json!({
                    "entity_id": conflict.entity_id,
                    "path": sanitize_event_text(conflict.path.clone()),
                    "reason": sanitize_event_text(conflict.reason.clone()),
                    "base": sanitize_event_value_bounded(conflict.base.clone()),
                    "ours": sanitize_event_value_bounded(conflict.ours.clone()),
                    "theirs": sanitize_event_value_bounded(conflict.theirs.clone()),
                })
            }).collect::<Vec<_>>(),
            "merged_entity_ids": preview.merged_entity_ids,
            "authored_state_sha256": preview.authored_state_sha256,
            "invalidated_entities": preview.invalidated_entities,
            "requires_regeneration": preview.requires_regeneration,
        }),
    )
}

fn normalize_history_remote(remote: &RemoteConfiguration) -> Value {
    serde_json::json!({
        "name": remote.name,
        "transport": remote.transport.as_str(),
        "display_url": sanitize_event_text(remote.display_url.clone()),
        "authentication": remote.authentication.as_str(),
        "capability": remote.capability.as_str(),
        "revision": remote.revision,
        "last_attempt": remote.last_attempt.as_ref().map(normalize_history_sync_stamp),
        "last_success": remote.last_success.as_ref().map(normalize_history_sync_stamp),
    })
}

fn normalize_history_sync_stamp(stamp: &RemoteSyncStamp) -> Value {
    serde_json::json!({
        "operation_id": stamp.operation_id,
        "action": stamp.action.as_str(),
        "at": stamp.at,
        "result": stamp.result.as_str(),
        "branch_count": stamp.branch_count,
    })
}

fn normalize_history_remotes(overview: &HistoryOverview, remotes: &[RemoteConfiguration]) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "remotes": remotes.iter().map(normalize_history_remote).collect::<Vec<_>>(),
        }),
    )
}

fn normalize_history_remote_branch(status: &RemoteBranchStatus) -> Value {
    serde_json::json!({
        "remote": status.remote,
        "branch": status.branch,
        "local_tip": status.local_tip,
        "remote_tip": status.remote_tip,
        "state": status.state.as_str(),
        "ahead": status.ahead,
        "behind": status.behind,
    })
}

fn normalize_history_remote_branches(
    overview: &HistoryOverview,
    remote: &str,
    branches: &[RemoteBranchStatus],
) -> Value {
    history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "remote": remote,
            "branches": branches.iter().map(normalize_history_remote_branch).collect::<Vec<_>>(),
        }),
    )
}

fn normalize_history_operations(
    overview: &HistoryOverview,
    operations: &[RemoteOperation],
) -> Result<Value, String> {
    let operations = operations
        .iter()
        .map(|operation| normalize_history_operation_value(overview, operation))
        .collect::<Result<Vec<_>, _>>()?;
    Ok(history_value(
        &overview.repository_identity(),
        serde_json::json!({"operations": operations}),
    ))
}

fn normalize_history_operation(
    overview: &HistoryOverview,
    operation: &RemoteOperation,
) -> Result<Value, String> {
    let operation = normalize_history_operation_value(overview, operation)?;
    Ok(history_value(&overview.repository_identity(), operation))
}

fn normalize_history_operation_value(
    overview: &HistoryOverview,
    operation: &RemoteOperation,
) -> Result<Value, String> {
    if operation.run_id != overview.run_id || operation.project_id != overview.project {
        return Err("remote operation identity did not match its history repository".into());
    }
    let normalized_request = serde_json::json!({
        "branch": operation.request.branch,
        "prune": operation.request.prune,
        "expected_remote_revision": operation.request.expected_remote_revision,
        "expected_remote_tip": operation.request.expected_remote_tip,
        "expected_local_tip": operation.request.expected_local_tip,
    });
    let result = operation.result.as_ref().map(|result| {
        serde_json::json!({
            "operation_id": result.operation_id,
            "action": result.action.as_str(),
            "remote": result.remote,
            "branches": result.branches.iter().map(normalize_history_remote_branch).collect::<Vec<_>>(),
            "updated_tracking_refs": result.updated_tracking_refs,
            "pruned_tracking_refs": result.pruned_tracking_refs,
            "local_branch_updated": result.local_branch_updated,
            "remote_branch_updated": result.remote_branch_updated,
            "atomic_transport": result.atomic_transport,
            "reconciled_after_interrupt": result.reconciled_after_interrupt,
        })
    });
    let error = operation.error.as_ref().map(|error| {
        serde_json::json!({
            "code": normalized_history_error_code(Some(error.code.as_str())).unwrap_or("request_unavailable"),
            "message": public_history_operation_message(error.code.as_str()),
        })
    });
    Ok(history_value(
        &overview.repository_identity(),
        serde_json::json!({
            "id": operation.id,
            "run_id": operation.run_id,
            "project_id": operation.project_id,
            "action": operation.action.as_str(),
            "remote": operation.remote,
            "request": normalized_request,
            "state": operation.state.as_str(),
            "cancel_requested": operation.cancel_requested,
            "created_at": operation.created_at,
            "updated_at": operation.updated_at,
            "result": result,
            "error": error,
        }),
    ))
}

fn public_history_operation_message(code: &str) -> &'static str {
    match normalized_history_error_code(Some(code)).unwrap_or("request_unavailable") {
        "cancelled" => "The remote history operation was cancelled.",
        "timeout" => "The remote history operation timed out.",
        "authentication_required" => {
            "This remote requires noninteractive authentication that is not configured."
        }
        "remote_unreachable" => "The remote history repository could not be reached.",
        "object_format_mismatch" => "The remote repository uses an incompatible Git object format.",
        "project_mismatch" => "The remote history belongs to a different Lattice project.",
        "hostile_or_corrupt_remote" => "The remote repository failed bounded history admission.",
        "oversized_transfer" => "The remote transfer exceeded the configured safety limit.",
        "remote_moved" | "stale_lease" | "history_branch_moved" => {
            "The remote branch moved after the expected tip was selected."
        }
        "non_fast_forward" | "diverged" => {
            "The local and remote histories diverged; no branch was changed automatically."
        }
        "verification_failed" => "The fetched history could not be verified.",
        "local_storage_failure" => "The verified history could not be stored locally.",
        "interrupted" => "The remote operation was interrupted and may be retried safely.",
        _ => "The remote history operation failed.",
    }
}

async fn execute_history_remote_start(
    context: CommandContext,
    payload: crate::protocol::HistoryStartRemoteOperationPayload,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let overview = match client.history_overview(&payload.run_id).await {
        Ok(overview) => overview,
        Err(error) => {
            shared.emit_if_current(
                &context,
                &mut reservation,
                history_client_failure(Some(payload.run_id), &error),
            );
            return;
        }
    };
    let identity = overview.repository_identity();
    let idempotency_key = context.request_id.clone();
    let request = &payload.request;
    let acceptance = match payload.action {
        HistoryRemoteActionPayload::Fetch => {
            client
                .start_history_remote_fetch(
                    &identity,
                    &payload.remote,
                    RemoteFetchRequest {
                        idempotency_key,
                        branch: request.branch.clone(),
                        prune: request.prune,
                        expected_remote_revision: request.expected_remote_revision,
                    },
                )
                .await
        }
        HistoryRemoteActionPayload::Publish => {
            let (Some(branch), Some(expected_local_tip)) =
                (request.branch.clone(), request.expected_local_tip.clone())
            else {
                emit_history_protocol_failure(
                    &context,
                    &shared,
                    &mut reservation,
                    Some(payload.run_id),
                    "publish request lost its validated branch or local tip".into(),
                );
                return;
            };
            client
                .start_history_remote_publish(
                    &identity,
                    &payload.remote,
                    RemotePublishRequest {
                        idempotency_key,
                        branch,
                        expected_local_tip,
                        expected_remote_revision: request.expected_remote_revision,
                    },
                )
                .await
        }
        HistoryRemoteActionPayload::Push => {
            let (Some(branch), Some(expected_local_tip), Some(expected_remote_tip)) = (
                request.branch.clone(),
                request.expected_local_tip.clone(),
                request.expected_remote_tip.clone(),
            ) else {
                emit_history_protocol_failure(
                    &context,
                    &shared,
                    &mut reservation,
                    Some(payload.run_id),
                    "push request lost its validated branch or expected tips".into(),
                );
                return;
            };
            client
                .start_history_remote_push(
                    &identity,
                    &payload.remote,
                    RemotePushRequest {
                        idempotency_key,
                        branch,
                        expected_local_tip,
                        expected_remote_tip,
                        expected_remote_revision: request.expected_remote_revision,
                    },
                )
                .await
        }
        HistoryRemoteActionPayload::Pull => {
            let (Some(branch), Some(expected_local_tip)) =
                (request.branch.clone(), request.expected_local_tip.clone())
            else {
                emit_history_protocol_failure(
                    &context,
                    &shared,
                    &mut reservation,
                    Some(payload.run_id),
                    "pull request lost its validated branch or local tip".into(),
                );
                return;
            };
            client
                .start_history_remote_pull(
                    &identity,
                    &payload.remote,
                    RemotePullRequest {
                        idempotency_key,
                        branch,
                        expected_local_tip,
                        expected_remote_revision: request.expected_remote_revision,
                    },
                )
                .await
        }
    };
    let RemoteOperationAcceptance { operation, .. } = match acceptance {
        Ok(acceptance) => acceptance,
        Err(error) => {
            shared.emit_if_current(
                &context,
                &mut reservation,
                history_client_failure(Some(payload.run_id), &error),
            );
            return;
        }
    };
    let accepted = match normalize_history_operation(&overview, &operation) {
        Ok(accepted) => accepted,
        Err(message) => {
            emit_history_protocol_failure(
                &context,
                &shared,
                &mut reservation,
                Some(payload.run_id),
                message,
            );
            return;
        }
    };
    if !shared.emit_if_current(
        &context,
        &mut reservation,
        BridgeEvent::HistoryResult {
            run_id: payload.run_id.clone(),
            result_type: "operation_accepted".into(),
            result: accepted,
        },
    ) {
        return;
    }
    observe_history_operation(
        context,
        payload.run_id,
        operation,
        overview,
        client,
        shared,
        reservation,
    )
    .await;
}

async fn observe_history_operation(
    context: CommandContext,
    run_id: String,
    initial: RemoteOperation,
    overview: HistoryOverview,
    client: LatticeClient,
    shared: Arc<RuntimeShared>,
    mut reservation: EventReservation,
) {
    let operation_id = initial.id.clone();
    if history_operation_is_terminal(&initial) {
        emit_history_operation_observation(
            &context,
            &shared,
            &mut reservation,
            &run_id,
            &overview,
            &initial,
            true,
        );
        return;
    }
    let (token, mut cancellation) = shared
        .history_observations
        .register(&context.workspace_id, &operation_id);
    loop {
        tokio::select! {
            biased;
            changed = cancellation.changed() => {
                if changed.is_err() || *cancellation.borrow() {
                    break;
                }
            }
            () = tokio::time::sleep(shared.poll_interval) => {}
        }
        if !shared.context_is_current(&context) {
            break;
        }
        let operation = match client
            .get_history_remote_operation(&overview.repository_identity(), &operation_id)
            .await
        {
            Ok(operation) => operation,
            Err(error) if error.is_transient_get() => continue,
            Err(error) => {
                shared.emit_if_current(
                    &context,
                    &mut reservation,
                    history_client_failure(Some(run_id.clone()), &error),
                );
                break;
            }
        };
        let terminal = history_operation_is_terminal(&operation);
        if terminal {
            emit_history_operation_observation(
                &context,
                &shared,
                &mut reservation,
                &run_id,
                &overview,
                &operation,
                true,
            );
            break;
        }
        let normalized = match normalize_history_operation(&overview, &operation) {
            Ok(normalized) => normalized,
            Err(message) => {
                emit_history_protocol_failure(
                    &context,
                    &shared,
                    &mut reservation,
                    Some(run_id.clone()),
                    message,
                );
                break;
            }
        };
        shared.push_replaceable_if_current(
            &context,
            BridgeEvent::HistoryOperationObserved {
                run_id: run_id.clone(),
                operation_id: operation.id,
                terminal: false,
                operation: normalized,
            },
        );
    }
    shared
        .history_observations
        .remove(&context.workspace_id, &operation_id, token);
}

fn history_operation_is_terminal(operation: &RemoteOperation) -> bool {
    operation.state.is_terminal()
}

fn emit_history_operation_observation(
    context: &CommandContext,
    shared: &RuntimeShared,
    reservation: &mut EventReservation,
    run_id: &str,
    overview: &HistoryOverview,
    operation: &RemoteOperation,
    terminal: bool,
) {
    match normalize_history_operation(overview, operation) {
        Ok(operation_value) => {
            shared.emit_if_current(
                context,
                reservation,
                BridgeEvent::HistoryOperationObserved {
                    run_id: run_id.to_owned(),
                    operation_id: operation.id.clone(),
                    terminal,
                    operation: operation_value,
                },
            );
        }
        Err(message) => emit_history_protocol_failure(
            context,
            shared,
            reservation,
            Some(run_id.to_owned()),
            message,
        ),
    }
}

fn client_resource<T, U>(
    result: Result<T, ClientError>,
    sanitize: impl FnOnce(T) -> U,
) -> ResourceResult<U> {
    match result {
        Ok(value) => ResourceResult::Ready {
            value: sanitize(value),
        },
        Err(error) => ResourceResult::Error {
            error: client_error(&error),
        },
    }
}

fn authority_resource(
    protocol_version: u32,
    result: Result<lattice_core::VerifiedReleaseAuthorityProjection, ClientError>,
) -> Option<ResourceResult<lattice_core::VerifiedReleaseAuthorityProjection>> {
    if protocol_version < 4 {
        return None;
    }
    Some(client_resource(result, |value| value))
}

fn competency_resource(
    protocol_version: u32,
    result: Result<lattice_core::VerifiedCompetencyAuthorityProjection, ClientError>,
) -> Option<ResourceResult<lattice_core::VerifiedCompetencyAuthorityProjection>> {
    (protocol_version >= 4).then(|| client_resource(result, |value| value))
}

fn bind_competency_to_run(
    run: &Result<lattice_core::RunRecord, ClientError>,
    run_id: &str,
    authority: Result<lattice_core::VerifiedCompetencyAuthorityProjection, ClientError>,
) -> Result<lattice_core::VerifiedCompetencyAuthorityProjection, ClientError> {
    let authority = authority?;
    let run = run.as_ref().map_err(|_| ClientError::Decode {
        path: format!("/runs/{run_id}/universal/competency/status"),
        message: "competency authority requires durable run identity".into(),
    })?;
    authority
        .validate_run_baseline(run)
        .map_err(|message| ClientError::Decode {
            path: format!("/runs/{run_id}/universal/competency/status"),
            message,
        })?;
    Ok(authority)
}

fn bind_authority_to_run(
    run: &Result<lattice_core::RunRecord, ClientError>,
    run_id: &str,
    authority: Result<lattice_core::VerifiedReleaseAuthorityProjection, ClientError>,
) -> Result<lattice_core::VerifiedReleaseAuthorityProjection, ClientError> {
    let authority = authority?;
    let run = run.as_ref().map_err(|_| ClientError::Decode {
        path: format!("/runs/{run_id}/universal/release/status"),
        message: "release authority cannot be trusted without the durable run record".into(),
    })?;
    authority
        .validate_run_baseline(run)
        .map_err(|message| ClientError::Decode {
            path: format!("/runs/{run_id}/universal/release/status"),
            message,
        })?;
    Ok(authority)
}

fn client_error(error: &ClientError) -> SafeError {
    let (category, message) = match error {
        ClientError::InvalidBaseUrl(value) => (
            "validation",
            format!("invalid Lattice base URL: {}", safe_component(value)),
        ),
        ClientError::InvalidConfiguration(value) => (
            "validation",
            format!("invalid client configuration: {}", safe_component(value)),
        ),
        ClientError::InvalidRunId(value) => (
            "validation",
            format!("invalid run id: {}", safe_component(value)),
        ),
        ClientError::RunIdMismatch { path } => (
            "protocol_mismatch",
            format!(
                "response run id did not match the requested run at {}",
                safe_component(path)
            ),
        ),
        ClientError::UnsafeArtifactName(value) => (
            "validation",
            format!("unsafe artifact basename: {}", safe_component(value)),
        ),
        ClientError::Timeout { method, path } => (
            "timeout",
            format!(
                "request timed out: {} {}",
                safe_component(method),
                safe_component(path)
            ),
        ),
        ClientError::Transport { method, path, .. } => (
            "transport",
            format!(
                "transport error during {} {}",
                safe_component(method),
                safe_component(path)
            ),
        ),
        ClientError::NotFound { path, envelope } => (
            "not_found",
            format!(
                "resource not found at {}: {}",
                safe_component(path),
                safe_api_detail(envelope)
            ),
        ),
        ClientError::Conflict { path, envelope } => (
            "conflict",
            format!(
                "request conflicts with server state at {}: {}",
                safe_component(path),
                safe_api_detail(envelope)
            ),
        ),
        ClientError::Rejected {
            status,
            path,
            envelope,
        } => (
            "rejected",
            format!(
                "server rejected request with HTTP {status} at {}: {}",
                safe_component(path),
                safe_api_detail(envelope)
            ),
        ),
        ClientError::Server {
            status,
            path,
            envelope,
        } => (
            "server",
            format!(
                "Lattice server failed with HTTP {status} at {}: {}",
                safe_component(path),
                safe_api_detail(envelope)
            ),
        ),
        ClientError::ResponseTooLarge { path, limit_bytes } => (
            "response_too_large",
            format!(
                "response from {} exceeded the {limit_bytes}-byte limit",
                safe_component(path)
            ),
        ),
        ClientError::Decode { path, .. } => (
            "decode",
            format!("could not decode response from {}", safe_component(path)),
        ),
    };
    SafeError::new(category, message)
}

fn coordinator_error(error: &CoordinatorError) -> SafeError {
    match error {
        CoordinatorError::Client(error) => client_error(error),
        CoordinatorError::RunFailed { status } => {
            let mut message = format!(
                "server run {} entered terminal status {}",
                safe_component(&status.id),
                safe_component(status.status.as_str())
            );
            if let Some(reason) = status.recovery_reason.as_deref() {
                message.push_str(": ");
                message.push_str(&safe_component(reason));
            }
            SafeError::new("run_failed", message)
        }
    }
}

fn safe_api_detail(envelope: &ApiErrorEnvelope) -> String {
    match crate::protocol::sanitize_event_value(envelope.detail.clone()) {
        Value::Null => "no safe detail provided".into(),
        Value::String(value) => value,
        value => serde_json::to_string(&value).unwrap_or_else(|_| "unavailable detail".into()),
    }
}

fn safe_component(value: &str) -> String {
    sanitize_event_text(value.to_owned())
}

fn backend_error_message(error: &BackendError) -> String {
    let message = match error {
        BackendError::Client(error)
        | BackendError::ExistingEndpointUnhealthy(error)
        | BackendError::OwnedBackendUnhealthy(error) => client_error(error).message,
        BackendError::InvalidConfiguration(message) => {
            format!("invalid backend configuration: {}", safe_component(message))
        }
        BackendError::UnsupportedSpawnEndpoint(endpoint) => format!(
            "the configured endpoint cannot be satisfied by the repo-local backend: {}",
            safe_component(endpoint)
        ),
        BackendError::RepositoryRootNotFound => {
            "could not discover a Lattice repository root".into()
        }
        BackendError::Spawn(_) => "could not spawn the repo-local backend".into(),
        BackendError::Process { action, .. } => {
            format!("owned backend process {action} failed")
        }
        BackendError::UnexpectedHealthStatus(status) => format!(
            "backend health endpoint returned unexpected status {}",
            safe_component(status)
        ),
        BackendError::ExitedBeforeHealthy { code, .. } => {
            format!("owned backend exited before it became healthy (code {code:?})")
        }
        BackendError::StartupTimeout { timeout, .. } => {
            format!("owned backend did not become healthy before {timeout:?}")
        }
    };
    SafeError::new("backend", message).message
}

fn backend_ownership_name(ownership: BackendOwnership) -> &'static str {
    match ownership {
        BackendOwnership::None => "none",
        BackendOwnership::External => "external",
        BackendOwnership::Owned { .. } => "owned",
    }
}

struct EventBuffer {
    limits: EventLimits,
    inner: Mutex<EventBufferInner>,
}

#[derive(Clone, Copy)]
struct EventLimits {
    count: usize,
    bytes: usize,
}

#[derive(Default)]
struct EventBufferInner {
    events: VecDeque<QueuedEvent>,
    bytes: usize,
    reserved_slots: usize,
    reserved_bytes: usize,
}

struct QueuedEvent {
    envelope: EventEnvelope,
    encoded_len: usize,
    replaceable_key: Option<String>,
}

impl EventBuffer {
    fn new(count: usize, bytes: usize) -> Self {
        Self {
            limits: EventLimits { count, bytes },
            inner: Mutex::new(EventBufferInner::default()),
        }
    }

    fn reserve(self: &Arc<Self>, slots: usize) -> Result<EventReservation, String> {
        let reserve_bytes = slots
            .checked_mul(TERMINAL_RESERVATION_BYTES)
            .ok_or_else(|| "event reservation overflow".to_owned())?;
        let mut inner = lock(&self.inner);
        if inner.events.len() + inner.reserved_slots + slots > self.limits.count
            || inner.bytes + inner.reserved_bytes + reserve_bytes > self.limits.bytes
        {
            return Err("event queue is full; drain events before sending more commands".into());
        }
        inner.reserved_slots += slots;
        inner.reserved_bytes += reserve_bytes;
        drop(inner);
        Ok(EventReservation {
            buffer: Arc::clone(self),
            remaining: slots,
        })
    }

    fn push_replaceable(&self, envelope: EventEnvelope) {
        let Some(replaceable_key) = envelope.replaceable_key() else {
            return;
        };
        let encoded_len = encoded_len(&envelope);
        let mut inner = lock(&self.inner);
        remove_matching_replaceable(&mut inner, &replaceable_key);
        make_replaceable_room(&mut inner, self.limits, encoded_len);
        if inner.events.len() + inner.reserved_slots >= self.limits.count
            || inner.bytes + inner.reserved_bytes + encoded_len > self.limits.bytes
        {
            return;
        }
        inner.bytes += encoded_len;
        inner.events.push_back(QueuedEvent {
            envelope,
            encoded_len,
            replaceable_key: Some(replaceable_key),
        });
    }

    fn push_reserved(&self, envelope: EventEnvelope) {
        let mut inner = lock(&self.inner);
        if inner.reserved_slots == 0 {
            return;
        }
        inner.reserved_slots -= 1;
        inner.reserved_bytes = inner
            .reserved_bytes
            .saturating_sub(TERMINAL_RESERVATION_BYTES);
        let mut envelope = envelope;
        let mut event_len = encoded_len(&envelope);
        make_replaceable_room(&mut inner, self.limits, event_len);
        if inner.bytes + inner.reserved_bytes + event_len > self.limits.bytes {
            envelope = envelope.queue_limit_error(self.limits.bytes);
            event_len = encoded_len(&envelope);
            make_replaceable_room(&mut inner, self.limits, event_len);
        }
        if inner.events.len() + inner.reserved_slots >= self.limits.count {
            remove_oldest_replaceable(&mut inner);
        }
        // The reservation guarantees one count slot and enough bytes for the
        // small queue-limit error fallback. Terminal/error events are never
        // silently dropped.
        inner.bytes += event_len;
        inner.events.push_back(QueuedEvent {
            envelope,
            encoded_len: event_len,
            replaceable_key: None,
        });
    }

    fn release(&self, slots: usize) {
        let mut inner = lock(&self.inner);
        inner.reserved_slots = inner.reserved_slots.saturating_sub(slots);
        inner.reserved_bytes = inner
            .reserved_bytes
            .saturating_sub(slots.saturating_mul(TERMINAL_RESERVATION_BYTES));
    }

    fn drain_json(&self) -> Result<String, String> {
        let events = {
            let mut inner = lock(&self.inner);
            inner.bytes = 0;
            inner
                .events
                .drain(..)
                .map(|queued| queued.envelope)
                .collect::<Vec<_>>()
        };
        serde_json::to_string(&events)
            .map_err(|error| format!("could not serialize events: {error}"))
    }
}

struct EventReservation {
    buffer: Arc<EventBuffer>,
    remaining: usize,
}

impl EventReservation {
    fn has_remaining(&self) -> bool {
        self.remaining != 0
    }

    fn split_off(&mut self, slots: usize) -> Self {
        assert!(
            slots <= self.remaining,
            "cannot split more event slots than were reserved"
        );
        self.remaining -= slots;
        Self {
            buffer: Arc::clone(&self.buffer),
            remaining: slots,
        }
    }

    fn emit(&mut self, event: EventEnvelope) {
        if self.remaining == 0 {
            return;
        }
        self.remaining -= 1;
        self.buffer.push_reserved(event);
    }
}

impl Drop for EventReservation {
    fn drop(&mut self) {
        if self.remaining != 0 {
            self.buffer.release(self.remaining);
        }
    }
}

fn encoded_len(event: &EventEnvelope) -> usize {
    serde_json::to_vec(event).map_or(TERMINAL_RESERVATION_BYTES, |bytes| bytes.len())
}

fn remove_matching_replaceable(inner: &mut EventBufferInner, key: &str) {
    if let Some(index) = inner
        .events
        .iter()
        .position(|event| event.replaceable_key.as_deref() == Some(key))
    {
        if let Some(event) = inner.events.remove(index) {
            inner.bytes = inner.bytes.saturating_sub(event.encoded_len);
        }
    }
}

fn remove_oldest_replaceable(inner: &mut EventBufferInner) -> bool {
    let Some(index) = inner
        .events
        .iter()
        .position(|event| event.replaceable_key.is_some())
    else {
        return false;
    };
    if let Some(event) = inner.events.remove(index) {
        inner.bytes = inner.bytes.saturating_sub(event.encoded_len);
    }
    true
}

fn make_replaceable_room(inner: &mut EventBufferInner, limits: EventLimits, needed_bytes: usize) {
    while inner.events.len() + inner.reserved_slots >= limits.count
        || inner.bytes + inner.reserved_bytes + needed_bytes > limits.bytes
    {
        if !remove_oldest_replaceable(inner) {
            break;
        }
    }
}

struct TransferStore {
    entries: HashMap<u64, TransferEntry>,
    next_id: u64,
    budget: Arc<TransferBudget>,
    item_limit: usize,
}

struct TransferEntry {
    bytes: Vec<u8>,
    display_name: String,
    workspace_id: Option<String>,
    lease: TransferLease,
}

struct TransferBudget {
    state: Mutex<TransferBudgetState>,
    count_limit: usize,
    byte_limit: usize,
}

#[derive(Default)]
struct TransferBudgetState {
    count: usize,
    bytes: usize,
}

struct TransferLease {
    budget: Arc<TransferBudget>,
    byte_count: usize,
}

impl TransferBudget {
    fn validate_capacity(&self, byte_count: usize) -> Result<(), String> {
        let state = lock(&self.state);
        if state.count >= self.count_limit {
            return Err(format!(
                "the {}-transfer limit is reached",
                self.count_limit
            ));
        }
        if state.bytes.saturating_add(byte_count) > self.byte_limit {
            return Err(format!(
                "outstanding transfers would exceed the {}-byte aggregate limit",
                self.byte_limit
            ));
        }
        Ok(())
    }

    fn reserve(self: &Arc<Self>, byte_count: usize) -> Result<TransferLease, String> {
        self.validate_capacity(byte_count)?;
        let mut state = lock(&self.state);
        state.count += 1;
        state.bytes += byte_count;
        Ok(TransferLease {
            budget: Arc::clone(self),
            byte_count,
        })
    }
}

impl Drop for TransferLease {
    fn drop(&mut self) {
        let mut state = lock(&self.budget.state);
        state.count = state.count.saturating_sub(1);
        state.bytes = state.bytes.saturating_sub(self.byte_count);
    }
}

impl TransferStore {
    fn new(limits: &RuntimeLimits) -> Self {
        Self {
            entries: HashMap::new(),
            next_id: 1,
            budget: Arc::new(TransferBudget {
                state: Mutex::new(TransferBudgetState::default()),
                count_limit: limits.transfer_count_limit,
                byte_limit: limits.transfer_byte_limit,
            }),
            item_limit: limits.transfer_item_limit,
        }
    }

    fn stage(&mut self, bytes: Vec<u8>, display_name: String) -> Result<u64, String> {
        self.insert(bytes, display_name, None).map(|(id, _)| id)
    }

    fn stage_owned(
        &mut self,
        bytes: Vec<u8>,
        display_name: String,
        workspace_id: String,
    ) -> Result<u64, String> {
        self.insert(bytes, display_name, Some(workspace_id))
            .map(|(id, _)| id)
    }

    fn insert_download(
        &mut self,
        bytes: Vec<u8>,
        display_name: String,
        workspace_id: String,
    ) -> Result<(u64, usize), String> {
        self.insert(bytes, display_name, Some(workspace_id))
    }

    fn insert(
        &mut self,
        bytes: Vec<u8>,
        display_name: String,
        workspace_id: Option<String>,
    ) -> Result<(u64, usize), String> {
        let byte_count = bytes.len();
        self.validate_capacity(byte_count)?;
        let lease = self.budget.reserve(byte_count)?;
        let id = self.next_id;
        if id == 0 {
            return Err("transfer identifiers are exhausted".into());
        }
        self.next_id = self
            .next_id
            .checked_add(1)
            .ok_or_else(|| "transfer identifiers are exhausted".to_owned())?;
        self.entries.insert(
            id,
            TransferEntry {
                bytes,
                display_name,
                workspace_id,
                lease,
            },
        );
        Ok((id, byte_count))
    }

    fn validate_capacity(&self, byte_count: usize) -> Result<(), String> {
        if byte_count > self.item_limit {
            return Err(format!(
                "transfer is {byte_count} bytes; the individual limit is {} bytes",
                self.item_limit
            ));
        }
        self.budget.validate_capacity(byte_count)
    }

    fn consume_attachments(
        &mut self,
        workspace_id: &str,
        references: &[AttachmentReference],
    ) -> Result<Vec<ResolvedAttachment>, String> {
        self.validate_attachments(workspace_id, references)?;
        let mut resolved = Vec::with_capacity(references.len());
        for reference in references {
            let entry = self
                .remove(reference.transfer_id)
                .expect("attachment entries were validated before removal");
            resolved.push(ResolvedAttachment {
                filename: reference.filename.clone(),
                kind: reference.kind.clone(),
                provenance: reference.provenance.clone(),
                bytes: Arc::from(entry.bytes),
            });
        }
        Ok(resolved)
    }

    fn consume_assistant_attachments(
        &mut self,
        workspace_id: &str,
        references: &[AssistantStagedAttachment],
    ) -> Result<Vec<ResolvedAssistantAttachment>, String> {
        self.validate_assistant_attachments(workspace_id, references)?;
        let mut resolved = Vec::with_capacity(references.len());
        for reference in references {
            let entry = self
                .remove(reference.transfer_id)
                .expect("assistant attachment entries were validated before removal");
            resolved.push(ResolvedAssistantAttachment {
                metadata: reference.clone(),
                bytes: Arc::from(entry.bytes),
            });
        }
        Ok(resolved)
    }

    fn validate_assistant_attachments(
        &self,
        workspace_id: &str,
        references: &[AssistantStagedAttachment],
    ) -> Result<(), String> {
        for reference in references {
            let entry = self.entries.get(&reference.transfer_id).ok_or_else(|| {
                format!(
                    "assistant attachment transfer {} does not exist or was already consumed",
                    reference.transfer_id
                )
            })?;
            if entry.workspace_id.as_deref() != Some(workspace_id) {
                return Err(format!(
                    "assistant attachment transfer {} does not belong to this workspace",
                    reference.transfer_id
                ));
            }
            if entry.display_name != reference.display_filename {
                return Err(format!(
                    "assistant attachment transfer {} was staged as {:?}, not {:?}",
                    reference.transfer_id, entry.display_name, reference.display_filename
                ));
            }
            if entry.bytes.len() != reference.size_bytes {
                return Err(format!(
                    "assistant attachment {:?} size does not match its staged bytes",
                    reference.display_filename
                ));
            }
        }
        Ok(())
    }

    fn validate_attachments(
        &self,
        workspace_id: &str,
        references: &[AttachmentReference],
    ) -> Result<usize, String> {
        let mut aggregate = 0_usize;
        for reference in references {
            let entry = self.entries.get(&reference.transfer_id).ok_or_else(|| {
                format!(
                    "attachment transfer {} does not exist or was already consumed",
                    reference.transfer_id
                )
            })?;
            if entry
                .workspace_id
                .as_deref()
                .is_some_and(|owner| owner != workspace_id)
            {
                return Err(format!(
                    "attachment transfer {} belongs to another workspace",
                    reference.transfer_id
                ));
            }
            if entry.display_name != reference.filename {
                return Err(format!(
                    "attachment transfer {} was staged as {:?}, not {:?}",
                    reference.transfer_id, entry.display_name, reference.filename
                ));
            }
            if entry.bytes.len() > MAX_ATTACHMENT_BYTES {
                return Err(format!(
                    "attachment {:?} exceeds the {MAX_ATTACHMENT_BYTES}-byte submission limit",
                    reference.filename
                ));
            }
            aggregate = aggregate.saturating_add(entry.bytes.len());
        }
        if aggregate > MAX_SUBMISSION_ATTACHMENT_BYTES {
            return Err(format!(
                "attachments exceed the {MAX_SUBMISSION_ATTACHMENT_BYTES}-byte aggregate submission limit"
            ));
        }
        Ok(aggregate)
    }

    fn draft_metadata(&self, references: &[AttachmentReference]) -> Vec<AttachmentMetadata> {
        references
            .iter()
            .map(|reference| AttachmentMetadata {
                filename: sanitize_event_text(reference.filename.clone()),
                kind: sanitize_event_text(reference.kind.clone()),
                byte_count: self
                    .entries
                    .get(&reference.transfer_id)
                    .map_or(0, |entry| entry.bytes.len()),
            })
            .collect()
    }

    fn take(&mut self, id: u64) -> Option<TransferEntry> {
        self.remove(id)
    }

    fn discard(&mut self, id: u64) -> bool {
        self.remove(id).is_some()
    }

    fn remove(&mut self, id: u64) -> Option<TransferEntry> {
        self.entries.remove(&id)
    }

    fn discard_workspace(&mut self, workspace_id: &str) -> usize {
        let ids = self
            .entries
            .iter()
            .filter_map(|(id, entry)| {
                (entry.workspace_id.as_deref() == Some(workspace_id)).then_some(*id)
            })
            .collect::<Vec<_>>();
        let count = ids.len();
        for id in ids {
            self.remove(id);
        }
        count
    }

    fn clear(&mut self) {
        self.entries.clear();
    }
}

#[derive(Default)]
struct SubmissionLedger {
    workspaces: HashMap<String, WorkspaceSubmissionState>,
    active_attachment_bytes: usize,
    archive_bytes: usize,
    next_archive_sequence: u64,
}

#[derive(Default)]
struct WorkspaceSubmissionState {
    seen_requests: HashSet<String>,
    seen_submissions: HashSet<String>,
    active: Option<ActiveSubmission>,
    retry: Option<RetryArchive>,
}

struct ActiveSubmission {
    submission_id: String,
    run_id: Option<String>,
    retry_spec: Option<Arc<CreateSubmissionSpec>>,
    attachment_bytes: usize,
}

struct RetryArchive {
    retryable_from: String,
    spec: Arc<CreateSubmissionSpec>,
    attachment_bytes: usize,
    sequence: u64,
}

impl SubmissionLedger {
    fn record_request(&mut self, workspace_id: &str, request_id: &str) -> Result<(), String> {
        self.check_workspace_capacity(workspace_id)?;
        let workspace = self.workspaces.entry(workspace_id.to_owned()).or_default();
        check_new_request(workspace, request_id)?;
        workspace.seen_requests.insert(request_id.to_owned());
        Ok(())
    }

    fn check_submission(
        &self,
        workspace_id: &str,
        request_id: &str,
        submission_id: &str,
    ) -> Result<(), String> {
        self.check_workspace_capacity(workspace_id)?;
        if let Some(workspace) = self.workspaces.get(workspace_id) {
            check_new_request(workspace, request_id)?;
            check_new_submission(workspace, submission_id)?;
        }
        Ok(())
    }

    fn accept_submission(
        &mut self,
        workspace_id: &str,
        request_id: &str,
        submission_id: &str,
        retry_spec: Option<Arc<CreateSubmissionSpec>>,
    ) -> Result<(), String> {
        self.check_workspace_capacity(workspace_id)?;
        let attachment_bytes = retry_spec
            .as_ref()
            .map_or(0, |spec| spec.attachment_bytes());
        if self
            .active_attachment_bytes
            .saturating_add(attachment_bytes)
            > ACTIVE_ATTACHMENT_BYTE_LIMIT
        {
            return Err(format!(
                "active submissions would exceed the {ACTIVE_ATTACHMENT_BYTE_LIMIT}-byte attachment limit"
            ));
        }
        let workspace = self.workspaces.entry(workspace_id.to_owned()).or_default();
        check_new_request(workspace, request_id)?;
        check_new_submission(workspace, submission_id)?;
        workspace.seen_requests.insert(request_id.to_owned());
        workspace.seen_submissions.insert(submission_id.to_owned());
        workspace.active = Some(ActiveSubmission {
            submission_id: submission_id.to_owned(),
            run_id: None,
            retry_spec,
            attachment_bytes,
        });
        self.active_attachment_bytes += attachment_bytes;
        Ok(())
    }

    fn accept_retry(
        &mut self,
        workspace_id: &str,
        request_id: &str,
        submission_id: &str,
        original_submission_id: &str,
    ) -> Result<Arc<CreateSubmissionSpec>, String> {
        self.check_workspace_capacity(workspace_id)?;
        let spec =
            {
                let workspace = self.workspaces.get(workspace_id).ok_or_else(|| {
                    "there is no repeatable terminal submission to retry".to_owned()
                })?;
                check_new_request(workspace, request_id)?;
                check_new_submission(workspace, submission_id)?;
                let archive = workspace.retry.as_ref().ok_or_else(|| {
                    "there is no repeatable terminal submission to retry".to_owned()
                })?;
                if archive.retryable_from != original_submission_id {
                    return Err(format!(
                        "retry must reference the latest terminal submission {:?}",
                        archive.retryable_from
                    ));
                }
                Arc::clone(&archive.spec)
            };
        self.accept_submission(
            workspace_id,
            request_id,
            submission_id,
            Some(Arc::clone(&spec)),
        )?;
        Ok(spec)
    }

    fn retry_draft(
        &self,
        workspace_id: &str,
        original_submission_id: &str,
    ) -> Option<DraftSnapshot> {
        let archive = self
            .workspaces
            .get(workspace_id)?
            .retry
            .as_ref()
            .filter(|archive| archive.retryable_from == original_submission_id)?;
        Some(archive.spec.snapshot())
    }

    fn bind_run(&mut self, workspace_id: &str, submission_id: &str, run_id: &str) -> bool {
        let Some(active) = self
            .workspaces
            .get_mut(workspace_id)
            .and_then(|workspace| workspace.active.as_mut())
        else {
            return false;
        };
        if active.submission_id != submission_id {
            return false;
        }
        match active.run_id.as_deref() {
            Some(existing) => existing == run_id,
            None => {
                active.run_id = Some(run_id.to_owned());
                true
            }
        }
    }

    fn submission_for_run(&self, workspace_id: &str, run_id: &str) -> Option<String> {
        Some(
            self.workspaces
                .get(workspace_id)
                .and_then(|workspace| workspace.active.as_ref())
                .filter(|active| active.run_id.as_deref() == Some(run_id))?
                .submission_id
                .clone(),
        )
    }

    fn finish_bound_run(
        &mut self,
        workspace_id: &str,
        submission_id: &str,
        run_id: &str,
    ) -> Option<bool> {
        let active = self
            .workspaces
            .get(workspace_id)
            .and_then(|workspace| workspace.active.as_ref())?;
        if active.submission_id != submission_id || active.run_id.as_deref() != Some(run_id) {
            return None;
        }
        let retry_available = self.finish(workspace_id, submission_id);
        Some(retry_available)
    }

    fn finish(&mut self, workspace_id: &str, submission_id: &str) -> bool {
        let Some(workspace) = self.workspaces.get_mut(workspace_id) else {
            return false;
        };
        let Some(active) = workspace.active.as_ref() else {
            return false;
        };
        if active.submission_id != submission_id {
            return false;
        }
        let active = workspace
            .active
            .take()
            .expect("active submission was checked");
        self.active_attachment_bytes = self
            .active_attachment_bytes
            .saturating_sub(active.attachment_bytes);
        if let Some(previous) = workspace.retry.take() {
            self.archive_bytes = self.archive_bytes.saturating_sub(previous.attachment_bytes);
        }
        let Some(spec) = active.retry_spec else {
            return false;
        };
        let attachment_bytes = spec.attachment_bytes();
        if attachment_bytes > RETRY_ARCHIVE_BYTE_LIMIT {
            return false;
        }
        self.next_archive_sequence = self.next_archive_sequence.saturating_add(1);
        workspace.retry = Some(RetryArchive {
            retryable_from: submission_id.to_owned(),
            spec,
            attachment_bytes,
            sequence: self.next_archive_sequence,
        });
        self.archive_bytes += attachment_bytes;
        self.evict_retry_archives();
        self.workspaces
            .get(workspace_id)
            .and_then(|workspace| workspace.retry.as_ref())
            .is_some_and(|archive| archive.retryable_from == submission_id)
    }

    fn cancel_submission(&mut self, workspace_id: &str, submission_id: &str) -> Option<String> {
        let workspace = self.workspaces.get_mut(workspace_id)?;
        if workspace
            .active
            .as_ref()
            .is_none_or(|active| active.submission_id != submission_id)
        {
            return None;
        }
        let active = workspace
            .active
            .take()
            .expect("active submission was checked");
        self.active_attachment_bytes = self
            .active_attachment_bytes
            .saturating_sub(active.attachment_bytes);
        active.run_id
    }

    fn evict_retry_archives(&mut self) {
        while self.archive_bytes > RETRY_ARCHIVE_BYTE_LIMIT {
            let oldest = self
                .workspaces
                .iter()
                .filter_map(|(workspace_id, workspace)| {
                    workspace
                        .retry
                        .as_ref()
                        .map(|archive| (workspace_id.clone(), archive.sequence))
                })
                .min_by_key(|(_, sequence)| *sequence);
            let Some((workspace_id, _)) = oldest else {
                break;
            };
            if let Some(archive) = self
                .workspaces
                .get_mut(&workspace_id)
                .and_then(|workspace| workspace.retry.take())
            {
                self.archive_bytes = self.archive_bytes.saturating_sub(archive.attachment_bytes);
            }
        }
    }

    fn close_workspace(&mut self, workspace_id: &str) {
        if let Some(workspace) = self.workspaces.remove(workspace_id) {
            if let Some(active) = workspace.active {
                self.active_attachment_bytes = self
                    .active_attachment_bytes
                    .saturating_sub(active.attachment_bytes);
            }
            if let Some(archive) = workspace.retry {
                self.archive_bytes = self.archive_bytes.saturating_sub(archive.attachment_bytes);
            }
        }
    }

    fn clear(&mut self) {
        self.workspaces.clear();
        self.active_attachment_bytes = 0;
        self.archive_bytes = 0;
    }

    fn check_active_attachment_capacity(&self, attachment_bytes: usize) -> Result<(), String> {
        if self
            .active_attachment_bytes
            .saturating_add(attachment_bytes)
            > ACTIVE_ATTACHMENT_BYTE_LIMIT
        {
            return Err(format!(
                "active submissions would exceed the {ACTIVE_ATTACHMENT_BYTE_LIMIT}-byte attachment limit"
            ));
        }
        Ok(())
    }

    fn check_workspace_capacity(&self, workspace_id: &str) -> Result<(), String> {
        if !self.workspaces.contains_key(workspace_id)
            && self.workspaces.len() >= MAX_OPEN_WORKSPACES
        {
            return Err(format!(
                "the bounded {MAX_OPEN_WORKSPACES}-workspace limit is reached; close an inactive workspace first"
            ));
        }
        Ok(())
    }
}

fn check_new_request(workspace: &WorkspaceSubmissionState, request_id: &str) -> Result<(), String> {
    if workspace.seen_requests.contains(request_id) {
        return Err(format!("request_id {request_id:?} was already accepted"));
    }
    if workspace.seen_requests.len() >= MAX_REQUEST_IDS_PER_WORKSPACE {
        return Err(format!(
            "workspace reached the bounded {MAX_REQUEST_IDS_PER_WORKSPACE}-request history; close and reopen it before sending more commands"
        ));
    }
    Ok(())
}

fn check_new_submission(
    workspace: &WorkspaceSubmissionState,
    submission_id: &str,
) -> Result<(), String> {
    if workspace.active.is_some() {
        return Err("a submission is already in flight for this workspace".into());
    }
    if workspace.seen_submissions.contains(submission_id) {
        return Err(format!(
            "submission_id {submission_id:?} was already accepted and cannot POST again"
        ));
    }
    if workspace.seen_submissions.len() >= MAX_SUBMISSION_IDS_PER_WORKSPACE {
        return Err(format!(
            "workspace reached the bounded {MAX_SUBMISSION_IDS_PER_WORKSPACE}-submission history; close and reopen it before submitting again"
        ));
    }
    Ok(())
}

type WatchToken = u64;

#[derive(Default)]
struct WatchRegistry(Mutex<WatchRegistryState>);

#[derive(Default)]
struct WatchRegistryState {
    entries: HashMap<(String, String), WatchEntry>,
    next_token: WatchToken,
}

struct WatchEntry {
    token: WatchToken,
    cancellation: PollCancellation,
}

impl WatchRegistry {
    fn register(
        &self,
        workspace_id: &str,
        run_id: &str,
        cancellation: PollCancellation,
    ) -> WatchToken {
        let mut state = lock(&self.0);
        state.next_token = state.next_token.saturating_add(1).max(1);
        let token = state.next_token;
        if let Some(previous) = state.entries.insert(
            (workspace_id.to_owned(), run_id.to_owned()),
            WatchEntry {
                token,
                cancellation,
            },
        ) {
            previous.cancellation.cancel();
        }
        token
    }

    fn cancel(&self, workspace_id: &str, run_id: &str) -> bool {
        let entry = lock(&self.0)
            .entries
            .remove(&(workspace_id.to_owned(), run_id.to_owned()));
        if let Some(entry) = entry {
            entry.cancellation.cancel();
            true
        } else {
            false
        }
    }

    fn remove(&self, workspace_id: &str, run_id: &str, token: WatchToken) {
        let mut state = lock(&self.0);
        let key = (workspace_id.to_owned(), run_id.to_owned());
        if state
            .entries
            .get(&key)
            .is_some_and(|entry| entry.token == token)
        {
            state.entries.remove(&key);
        }
    }

    fn cancel_workspace(&self, workspace_id: &str) -> usize {
        let mut state = lock(&self.0);
        let keys = state
            .entries
            .keys()
            .filter(|(workspace, _)| workspace == workspace_id)
            .cloned()
            .collect::<Vec<_>>();
        let count = keys.len();
        for key in keys {
            if let Some(entry) = state.entries.remove(&key) {
                entry.cancellation.cancel();
            }
        }
        count
    }

    fn cancel_all(&self) {
        let mut state = lock(&self.0);
        for (_, entry) in state.entries.drain() {
            entry.cancellation.cancel();
        }
    }
}

type HistoryObservationToken = u64;

#[derive(Default)]
struct HistoryObservationRegistry(Mutex<HistoryObservationRegistryState>);

#[derive(Default)]
struct HistoryObservationRegistryState {
    entries: HashMap<(String, String), HistoryObservationEntry>,
    next_token: HistoryObservationToken,
}

struct HistoryObservationEntry {
    token: HistoryObservationToken,
    cancellation: watch::Sender<bool>,
}

impl HistoryObservationRegistry {
    fn register(
        &self,
        workspace_id: &str,
        operation_id: &str,
    ) -> (HistoryObservationToken, watch::Receiver<bool>) {
        let (cancellation, receiver) = watch::channel(false);
        let mut state = lock(&self.0);
        state.next_token = state.next_token.saturating_add(1).max(1);
        let token = state.next_token;
        if let Some(previous) = state.entries.insert(
            (workspace_id.to_owned(), operation_id.to_owned()),
            HistoryObservationEntry {
                token,
                cancellation,
            },
        ) {
            let _ = previous.cancellation.send(true);
        }
        (token, receiver)
    }

    fn remove(&self, workspace_id: &str, operation_id: &str, token: HistoryObservationToken) {
        let mut state = lock(&self.0);
        let key = (workspace_id.to_owned(), operation_id.to_owned());
        if state
            .entries
            .get(&key)
            .is_some_and(|entry| entry.token == token)
        {
            state.entries.remove(&key);
        }
    }

    fn cancel_workspace(&self, workspace_id: &str) -> usize {
        let mut state = lock(&self.0);
        let keys = state
            .entries
            .keys()
            .filter(|(workspace, _)| workspace == workspace_id)
            .cloned()
            .collect::<Vec<_>>();
        let count = keys.len();
        for key in keys {
            if let Some(entry) = state.entries.remove(&key) {
                let _ = entry.cancellation.send(true);
            }
        }
        count
    }

    fn cancel_all(&self) {
        let mut state = lock(&self.0);
        for (_, entry) in state.entries.drain() {
            let _ = entry.cancellation.send(true);
        }
    }
}

#[derive(Default)]
struct WorkspaceEpochs(Mutex<WorkspaceEpochState>);

#[derive(Default)]
struct WorkspaceEpochState {
    current: HashMap<String, u64>,
    next: u64,
}

impl WorkspaceEpochs {
    fn current(&self, workspace_id: &str) -> Option<u64> {
        lock(&self.0).current.get(workspace_id).copied()
    }

    fn propose(&self, workspace_id: &str) -> Result<u64, String> {
        let mut state = lock(&self.0);
        if let Some(epoch) = state.current.get(workspace_id) {
            return Ok(*epoch);
        }
        if state.current.len() >= MAX_OPEN_WORKSPACES {
            return Err(format!(
                "the bounded {MAX_OPEN_WORKSPACES}-workspace limit is reached; close an inactive workspace first"
            ));
        }
        state.next = state
            .next
            .checked_add(1)
            .ok_or_else(|| "workspace generations are exhausted".to_owned())?;
        Ok(state.next)
    }

    fn commit(&self, workspace_id: &str, epoch: u64) {
        lock(&self.0)
            .current
            .entry(workspace_id.to_owned())
            .or_insert(epoch);
    }

    fn close(&self, workspace_id: &str) {
        lock(&self.0).current.remove(workspace_id);
    }
}

fn validate_limits(limits: &RuntimeLimits) -> Result<(), String> {
    if limits.event_capacity == 0
        || limits.event_byte_capacity < TERMINAL_RESERVATION_BYTES
        || limits.transfer_count_limit == 0
        || limits.transfer_item_limit == 0
        || limits.transfer_byte_limit == 0
        || limits.poll_interval.is_zero()
    {
        return Err("runtime limits must be nonzero and internally consistent".into());
    }
    Ok(())
}

pub(crate) fn validate_display_name(name: &str) -> Result<(), String> {
    if name.is_empty() || name.len() > MAX_DISPLAY_NAME_BYTES || name.chars().any(char::is_control)
    {
        return Err(format!(
            "display_name must be 1-{MAX_DISPLAY_NAME_BYTES} UTF-8 bytes without control characters"
        ));
    }
    Ok(())
}

fn lock<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

fn lock_until<'a, T>(
    mutex: &'a Mutex<T>,
    deadline: Instant,
    timeout: Duration,
    label: &str,
) -> Result<MutexGuard<'a, T>, String> {
    loop {
        match mutex.try_lock() {
            Ok(guard) => return Ok(guard),
            Err(TryLockError::Poisoned(poisoned)) => return Ok(poisoned.into_inner()),
            Err(TryLockError::WouldBlock) if Instant::now() >= deadline => {
                return Err(format!(
                    "{label} was unavailable within the {} ms shutdown budget",
                    timeout.as_millis()
                ));
            }
            Err(TryLockError::WouldBlock) => thread::yield_now(),
        }
    }
}

#[cfg(test)]
mod tests {
    use std::collections::VecDeque;
    use std::io::{Read, Write};
    use std::net::{TcpListener, TcpStream};
    use std::time::Instant;

    use super::*;
    use serde_json::json;
    use wiremock::matchers::{body_json, header, method, path};
    use wiremock::{Mock, MockServer, Request, Respond, ResponseTemplate};

    #[test]
    fn release_authority_is_omitted_before_protocol_v4() {
        assert!(authority_resource(3, Err(ClientError::InvalidRunId("run-1".into()))).is_none());
        assert!(matches!(
            authority_resource(4, Err(ClientError::InvalidRunId("run-1".into()))),
            Some(ResourceResult::Error { .. })
        ));
    }

    #[derive(Clone)]
    struct SequenceResponder {
        responses: Arc<Mutex<VecDeque<ResponseTemplate>>>,
        fallback: ResponseTemplate,
    }

    impl SequenceResponder {
        fn new(responses: Vec<ResponseTemplate>) -> Self {
            let fallback = responses.last().expect("response sequence").clone();
            Self {
                responses: Arc::new(Mutex::new(responses.into())),
                fallback,
            }
        }
    }

    impl Respond for SequenceResponder {
        fn respond(&self, _request: &Request) -> ResponseTemplate {
            lock(&self.responses)
                .pop_front()
                .unwrap_or_else(|| self.fallback.clone())
        }
    }

    fn read_http_request(socket: &mut TcpStream) -> String {
        socket
            .set_read_timeout(Some(Duration::from_secs(2)))
            .expect("set fixture read timeout");
        let mut request = Vec::new();
        let mut buffer = [0_u8; 4_096];
        let header_end = loop {
            let read = socket.read(&mut buffer).expect("read fixture request");
            assert!(read > 0, "fixture request ended before its headers");
            request.extend_from_slice(&buffer[..read]);
            if let Some(index) = request.windows(4).position(|value| value == b"\r\n\r\n") {
                break index + 4;
            }
            assert!(
                request.len() <= 64 * 1024,
                "fixture request headers are unbounded"
            );
        };
        let headers = String::from_utf8_lossy(&request[..header_end]);
        let content_length = headers
            .lines()
            .find_map(|line| {
                let (name, value) = line.split_once(':')?;
                name.eq_ignore_ascii_case("content-length")
                    .then(|| value.trim().parse::<usize>().expect("content length"))
            })
            .unwrap_or(0);
        while request.len() < header_end + content_length {
            let read = socket.read(&mut buffer).expect("read fixture request body");
            assert!(read > 0, "fixture request ended before its body");
            request.extend_from_slice(&buffer[..read]);
        }
        String::from_utf8_lossy(&request).into_owned()
    }

    fn context(request_id: &str) -> CommandContext {
        CommandContext {
            workspace_id: "workspace".into(),
            request_id: request_id.into(),
            workspace_epoch: 0,
            protocol_version: PROTOCOL_VERSION,
        }
    }

    fn test_runtime(server: &MockServer) -> LatticeRuntime {
        LatticeRuntime::spawn_with_limits(
            server.uri(),
            RuntimeLimits {
                poll_interval: Duration::from_millis(5),
                ..RuntimeLimits::default()
            },
        )
        .expect("test runtime")
    }

    fn test_runtime_v2(server: &MockServer) -> LatticeRuntime {
        LatticeRuntime::spawn_with_protocol_limits(
            server.uri(),
            RuntimeLimits {
                poll_interval: Duration::from_millis(5),
                ..RuntimeLimits::default()
            },
            2,
        )
        .expect("test runtime v2")
    }

    fn test_assistant_frame(sequence: u64, event_type: &str, data: Value) -> AssistantEventFrame {
        AssistantEventFrame {
            protocol_version: lattice_core::ASSISTANT_PROTOCOL_VERSION,
            event_id: format!("turn-live:{sequence:08}"),
            turn_id: "turn-live".into(),
            sequence,
            event_type: event_type.into(),
            created_at: "now".into(),
            data,
        }
    }

    fn history_overview_body(run_id: &str) -> Value {
        let oid = "a".repeat(40);
        json!({
            "run_id": run_id,
            "project": "prj-project-1",
            "generation": "generation-1",
            "active_branch": "main",
            "active_commit": oid,
            "authored_state_sha256": "b".repeat(64),
            "object_format": "sha1",
            "oid_length": 40,
            "sha256_enabled": false,
            "branches": [{"name": "main", "tip": "a".repeat(40)}]
        })
    }

    fn history_fetch_operation_body(state: &str) -> Value {
        let operation_id = "00000000-0000-0000-0000-000000000001";
        let terminal = state == "succeeded";
        json!({
            "id": operation_id,
            "run_id": "run-history",
            "project": "prj-project-1",
            "project_id": "prj-project-1",
            "object_format": "sha1",
            "action": "fetch",
            "remote": "origin",
            "request": {
                "branch": "main",
                "prune": true,
                "expected_remote_revision": 1,
                "expected_remote_tip": null,
                "expected_local_tip": null
            },
            "state": state,
            "cancel_requested": false,
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": if terminal { "2026-01-01T00:00:02Z" } else { "2026-01-01T00:00:01Z" },
            "result": terminal.then(|| json!({
                "operation_id": operation_id,
                "action": "fetch",
                "remote": "origin",
                "branches": [{
                    "remote": "origin",
                    "branch": "main",
                    "local_tip": "a".repeat(40),
                    "remote_tip": "a".repeat(40),
                    "state": "up_to_date",
                    "ahead": 0,
                    "behind": 0
                }],
                "updated_tracking_refs": ["main"],
                "pruned_tracking_refs": [],
                "local_branch_updated": false,
                "remote_branch_updated": false,
                "atomic_transport": true,
                "reconciled_after_interrupt": false
            })),
            "error": null
        })
    }

    fn send(runtime: &LatticeRuntime, mut command: Value) {
        command["version"] = json!(runtime.negotiated_protocol);
        runtime
            .send_json(&serde_json::to_vec(&command).unwrap())
            .unwrap();
    }

    #[test]
    fn legacy_spawn_pins_v1_and_malformed_errors_use_the_negotiated_version() {
        let runtime = LatticeRuntime::spawn("http://127.0.0.1:9".into()).unwrap();
        assert_eq!(runtime.negotiated_protocol, LEGACY_PROTOCOL_VERSION);

        let malformed =
            br#"{"workspace_id":"legacy","request_id":"malformed","type":"launch","payload":{}}"#;
        assert!(runtime.send_json(malformed).is_err());
        let events: Value = serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert_eq!(events[0]["version"], LEGACY_PROTOCOL_VERSION);
        assert_eq!(events[0]["request_id"], "malformed");
        assert_eq!(events[0]["type"], "protocol_error");

        let current = json!({
            "version": PROTOCOL_VERSION,
            "workspace_id": "legacy",
            "request_id": "current",
            "type": "launch",
            "payload": {}
        });
        assert_eq!(
            runtime
                .send_json(&serde_json::to_vec(&current).unwrap())
                .unwrap_err(),
            "protocol version 4 was not negotiated; runtime uses 1"
        );
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[test]
    fn assistant_transfer_bytes_are_workspace_owned_and_single_use() {
        let mut store = TransferStore::new(&RuntimeLimits::default());
        let transfer_id = store
            .stage_owned(b"notes".to_vec(), "notes.txt".into(), "workspace-a".into())
            .unwrap();
        let reference = AssistantStagedAttachment {
            transfer_id,
            sha256: "a".repeat(64),
            display_filename: "notes.txt".into(),
            media_type: "text/plain".into(),
            size_bytes: 5,
            kind: "text".into(),
        };
        assert!(
            store
                .consume_assistant_attachments("workspace-b", std::slice::from_ref(&reference))
                .unwrap_err()
                .contains("does not belong")
        );
        let resolved = store
            .consume_assistant_attachments("workspace-a", std::slice::from_ref(&reference))
            .unwrap();
        assert_eq!(&*resolved[0].bytes, b"notes");
        assert!(
            store
                .consume_assistant_attachments("workspace-a", &[reference])
                .unwrap_err()
                .contains("does not exist")
        );
    }

    async fn wait_for_event(
        runtime: &LatticeRuntime,
        observed: &mut Vec<Value>,
        predicate: impl Fn(&Value) -> bool,
    ) -> Value {
        let deadline = tokio::time::Instant::now() + Duration::from_secs(4);
        loop {
            if let Some(event) = observed.iter().find(|event| predicate(event)) {
                return event.clone();
            }
            let drained: Vec<Value> =
                serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
            observed.extend(drained);
            if let Some(event) = observed.iter().find(|event| predicate(event)) {
                return event.clone();
            }
            assert!(
                tokio::time::Instant::now() < deadline,
                "timed out waiting for event; observed={observed:#?}"
            );
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
    }

    async fn mount_finished_resources(
        server: &MockServer,
        run_id: &str,
        generation: &str,
        count: u64,
    ) {
        Mock::given(method("GET"))
            .and(path(format!("/runs/{run_id}")))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "id":run_id,"status":"finished","passed":null,"partial":false,
                "generation":generation
            })))
            .expect(count)
            .mount(server)
            .await;
        Mock::given(method("GET"))
            .and(path(format!("/runs/{run_id}/artifacts")))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation":generation,"artifacts":["part.stl","report.md"]
            })))
            .expect(count)
            .mount(server)
            .await;
        Mock::given(method("GET"))
            .and(path(format!("/runs/{run_id}/checks")))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation":generation,"requirements":[],"results":[]
            })))
            .expect(count)
            .mount(server)
            .await;
        Mock::given(method("GET"))
            .and(path(format!("/runs/{run_id}/report")))
            .respond_with(ResponseTemplate::new(200).set_body_string("# report"))
            .expect(count)
            .mount(server)
            .await;
    }

    #[test]
    fn empty_drain_is_valid_array_and_order_is_destructive() {
        let events = Arc::new(EventBuffer::new(8, 64 * 1024));
        assert_eq!(events.drain_json().unwrap(), "[]");
        for request in ["first", "second"] {
            let mut reservation = events.reserve(1).unwrap();
            reservation.emit(EventEnvelope::new(
                &context(request),
                BridgeEvent::RunsError {
                    error: SafeError::new("test", request),
                },
            ));
        }
        let value: Value = serde_json::from_str(&events.drain_json().unwrap()).unwrap();
        assert_eq!(value[0]["request_id"], "first");
        assert_eq!(value[1]["request_id"], "second");
        assert_eq!(events.drain_json().unwrap(), "[]");
    }

    #[test]
    fn pressure_coalesces_status_but_retains_terminal_errors() {
        let events = Arc::new(EventBuffer::new(4, 64 * 1024));
        for state in ["running", "recovering", "running"] {
            let status: lattice_core::RunStatusResponse = serde_json::from_value(json!({
                "id":"run-1","status":state
            }))
            .unwrap();
            events.push_replaceable(EventEnvelope::new(
                &context("status"),
                BridgeEvent::SubmissionStatus {
                    submission_id: "submission".into(),
                    run_id: "run-1".into(),
                    status: status.into(),
                },
            ));
        }
        for request in ["terminal-1", "terminal-2"] {
            let mut reservation = events.reserve(1).unwrap();
            reservation.emit(EventEnvelope::new(
                &context(request),
                BridgeEvent::CommandError {
                    submission_id: None,
                    draft: None,
                    error: SafeError::new("terminal", request),
                },
            ));
        }
        let value: Value = serde_json::from_str(&events.drain_json().unwrap()).unwrap();
        assert_eq!(value.as_array().unwrap().len(), 3);
        assert!(value.as_array().unwrap().iter().any(|event| {
            event["type"] == "submission_status"
                && event["payload"]["status"]["status"] == "running"
        }));
        assert!(
            value
                .as_array()
                .unwrap()
                .iter()
                .any(|event| event["request_id"] == "terminal-1")
        );
        assert!(
            value
                .as_array()
                .unwrap()
                .iter()
                .any(|event| event["request_id"] == "terminal-2")
        );
    }

    #[test]
    fn transfer_take_discard_and_limits_are_owned() {
        let limits = RuntimeLimits {
            transfer_count_limit: 2,
            transfer_item_limit: 4,
            transfer_byte_limit: 6,
            ..RuntimeLimits::default()
        };
        let mut store = TransferStore::new(&limits);
        let first = store.stage(b"abc".to_vec(), "a.stl".into()).unwrap();
        let second = store.stage(b"de".to_vec(), "b.stl".into()).unwrap();
        assert!(store.stage(b"x".to_vec(), "c.stl".into()).is_err());
        let taken = store.take(first).unwrap();
        assert_eq!(taken.bytes, b"abc");
        assert!(store.take(first).is_none());
        assert!(store.stage(b"x".to_vec(), "c.stl".into()).is_err());
        assert!(store.discard(second));
        assert!(!store.discard(second));
        assert!(
            store
                .stage(b"wxyz".to_vec(), "still-over-budget.stl".into())
                .is_err()
        );
        drop(taken);
        let third = store
            .stage(b"wxyz".to_vec(), "released.stl".into())
            .unwrap();
        assert!(store.discard(third));
        let budget = lock(&store.budget.state);
        assert_eq!(budget.count, 0);
        assert_eq!(budget.bytes, 0);
    }

    #[test]
    fn taken_transfer_handle_retains_quota_until_destroy() {
        let runtime = LatticeRuntime::spawn_with_limits(
            "http://127.0.0.1:9".into(),
            RuntimeLimits {
                transfer_count_limit: 1,
                transfer_item_limit: 4,
                transfer_byte_limit: 4,
                ..RuntimeLimits::default()
            },
        )
        .unwrap();
        let id = runtime.stage_transfer(b"abc", "first.bin".into()).unwrap();
        let transfer = runtime.take_transfer(id).unwrap();
        assert_eq!(transfer.bytes.as_ref(), b"abc");
        assert!(runtime.stage_transfer(b"x", "blocked.bin".into()).is_err());
        drop(transfer);
        let replacement = runtime
            .stage_transfer(b"wxyz", "replacement.bin".into())
            .unwrap();
        assert!(runtime.discard_transfer(replacement));
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[test]
    fn duplicate_and_in_flight_submission_ids_fail_closed() {
        let spec = Arc::new(CreateSubmissionSpec {
            submission_id: "submission-1".into(),
            brief: "brief".into(),
            original_brief: "brief".into(),
            params: Map::new(),
            starting_point: None,
            attachments: Vec::new(),
        });
        let mut ledger = SubmissionLedger::default();
        ledger
            .accept_submission("w", "r1", "submission-1", Some(Arc::clone(&spec)))
            .unwrap();
        assert!(
            ledger
                .accept_submission("w", "r2", "submission-2", None)
                .unwrap_err()
                .contains("already in flight")
        );
        assert!(ledger.finish("w", "submission-1"));
        assert!(
            ledger
                .accept_submission("w", "r3", "submission-1", Some(spec))
                .unwrap_err()
                .contains("already accepted")
        );
    }

    #[test]
    fn stale_completion_never_unlocks_newer_submission() {
        let mut ledger = SubmissionLedger::default();
        ledger.accept_submission("w", "r1", "first", None).unwrap();
        assert!(!ledger.finish("w", "stale"));
        assert!(ledger.workspaces["w"].active.is_some());
    }

    #[test]
    fn command_mapping_keeps_launch_separate_from_submit() {
        assert!(matches!(
            PreparedCommand::from_protocol(Command::Launch(Default::default())).unwrap(),
            PreparedCommand::Launch
        ));
        assert!(
            PreparedCommand::from_protocol(Command::Submit(SubmitPayload {
                submission_id: "s".into(),
                brief: "brief".into(),
                params: Map::new(),
                starting_point: None,
                attachments: Vec::new(),
            }))
            .is_err()
        );
        assert_eq!(crate::protocol::ABI_VERSION, 1);
    }

    #[test]
    fn client_coordinator_and_backend_errors_discard_backend_extension_maps() {
        let envelope: ApiErrorEnvelope = serde_json::from_value(json!({
            "detail":{
                "message":"public explanation",
                "raw_log":"ordinary stack trace",
                "environment":"development box"
            },
            "backend_log":"ordinary backend output",
            "extension":"must not cross"
        }))
        .unwrap();
        let client = ClientError::Server {
            status: 500,
            path: "/runs/run-1/status".into(),
            envelope,
        };
        let safe_client = client_error(&client);
        assert!(safe_client.message.contains("public explanation"));
        for forbidden in [
            "ordinary stack trace",
            "development box",
            "ordinary backend output",
            "must not cross",
        ] {
            assert!(!safe_client.message.contains(forbidden));
        }
        let backend = BackendError::ExistingEndpointUnhealthy(client);
        let safe_backend = backend_error_message(&backend);
        assert!(safe_backend.contains("public explanation"));
        assert!(!safe_backend.contains("ordinary backend output"));

        let status: lattice_core::RunStatusResponse = serde_json::from_value(json!({
            "id":"run-1","status":"error","recovery_reason":"public recovery reason",
            "raw_log":"ordinary run trace","environment":"development box"
        }))
        .unwrap();
        let safe_run = coordinator_error(&CoordinatorError::RunFailed {
            status: Box::new(status),
        });
        assert!(safe_run.message.contains("public recovery reason"));
        assert!(!safe_run.message.contains("ordinary run trace"));
        assert!(!safe_run.message.contains("development box"));
    }

    #[tokio::test]
    async fn history_remote_operation_is_idempotent_typed_and_observed_to_terminal() {
        let server = MockServer::start().await;
        let operation_id = "00000000-0000-0000-0000-000000000001";
        Mock::given(method("GET"))
            .and(path("/runs/run-history/history"))
            .respond_with(
                ResponseTemplate::new(200).set_body_json(history_overview_body("run-history")),
            )
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("POST"))
            .and(path("/runs/run-history/history/remotes/origin/fetch"))
            .and(body_json(json!({
                "idempotency_key": "history-operation-request",
                "branch": "main",
                "prune": true,
                "expected_remote_revision": 1
            })))
            .respond_with(
                ResponseTemplate::new(202)
                    .insert_header(
                        "location",
                        format!("/runs/run-history/history/remote-operations/{operation_id}"),
                    )
                    .insert_header("idempotent-replay", "false")
                    .set_body_json(history_fetch_operation_body("queued")),
            )
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path(format!(
                "/runs/run-history/history/remote-operations/{operation_id}"
            )))
            .respond_with(SequenceResponder::new(vec![
                ResponseTemplate::new(200).set_body_json(history_fetch_operation_body("running")),
                ResponseTemplate::new(200).set_body_json(history_fetch_operation_body("succeeded")),
            ]))
            .expect(2)
            .mount(&server)
            .await;

        let runtime = test_runtime(&server);
        let mut observed = Vec::new();
        send(
            &runtime,
            json!({
                "version": 3,
                "workspace_id": "w",
                "request_id": "history-operation-request",
                "type": "history_start_remote_operation",
                "payload": {
                    "run_id": "run-history",
                    "remote": "origin",
                    "action": "fetch",
                    "request": {
                        "branch": "main",
                        "prune": true,
                        "expected_remote_revision": 1
                    }
                }
            }),
        );
        let accepted = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "history-operation-request"
                && event["type"] == "history_result"
                && event["payload"]["result_type"] == "operation_accepted"
        })
        .await;
        assert_eq!(
            accepted["payload"]["result"]["identity"]["run_id"],
            "run-history"
        );
        assert_eq!(accepted["payload"]["result"]["id"], operation_id);
        assert!(
            !serde_json::to_string(&accepted)
                .unwrap()
                .contains("idempotency_key")
        );

        let terminal = wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "history_operation_observed"
                && event["payload"]["operation_id"] == operation_id
                && event["payload"]["terminal"] == true
        })
        .await;
        assert_eq!(terminal["payload"]["operation"]["state"], "succeeded");
        assert!(observed.iter().any(|event| {
            event["type"] == "history_operation_observed"
                && event["payload"]["operation_id"] == operation_id
                && event["payload"]["terminal"] == false
        }));
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn closing_workspace_cancels_only_local_history_observation() {
        let server = MockServer::start().await;
        let operation_id = "00000000-0000-0000-0000-000000000001";
        Mock::given(method("GET"))
            .and(path("/runs/run-history/history"))
            .respond_with(
                ResponseTemplate::new(200).set_body_json(history_overview_body("run-history")),
            )
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("POST"))
            .and(path("/runs/run-history/history/remotes/origin/fetch"))
            .and(body_json(json!({
                "idempotency_key": "history-operation-close-request",
                "branch": "main",
                "prune": true,
                "expected_remote_revision": 1
            })))
            .respond_with(
                ResponseTemplate::new(202)
                    .insert_header(
                        "location",
                        format!("/runs/run-history/history/remote-operations/{operation_id}"),
                    )
                    .insert_header("idempotent-replay", "false")
                    .set_body_json(history_fetch_operation_body("queued")),
            )
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path(format!(
                "/runs/run-history/history/remote-operations/{operation_id}"
            )))
            .respond_with(
                ResponseTemplate::new(200)
                    .set_delay(Duration::from_millis(100))
                    .set_body_json(history_fetch_operation_body("running")),
            )
            .mount(&server)
            .await;

        let runtime = test_runtime(&server);
        let mut observed = Vec::new();
        send(
            &runtime,
            json!({
                "version": 3,
                "workspace_id": "w",
                "request_id": "history-operation-close-request",
                "type": "history_start_remote_operation",
                "payload": {
                    "run_id": "run-history",
                    "remote": "origin",
                    "action": "fetch",
                    "request": {
                        "branch": "main",
                        "prune": true,
                        "expected_remote_revision": 1
                    }
                }
            }),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "history_result"
                && event["payload"]["result_type"] == "operation_accepted"
        })
        .await;
        send(
            &runtime,
            json!({
                "version": 3,
                "workspace_id": "w",
                "request_id": "close-history-workspace",
                "type": "close_workspace",
                "payload": {}
            }),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "close-history-workspace" && event["type"] == "workspace_closed"
        })
        .await;
        let deadline = Instant::now() + Duration::from_secs(1);
        while !lock(&runtime.shared.history_observations.0)
            .entries
            .is_empty()
            && Instant::now() < deadline
        {
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        assert!(
            lock(&runtime.shared.history_observations.0)
                .entries
                .is_empty()
        );
        let requests = server.received_requests().await.unwrap();
        assert!(!requests.iter().any(|request| {
            request.method.as_str() == "POST" && request.url.path().ends_with("/cancel")
        }));
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn history_restore_uses_envelope_request_id_as_header() {
        let server = MockServer::start().await;
        let commit = "c".repeat(40);
        Mock::given(method("GET"))
            .and(path("/runs/run-history/history"))
            .respond_with(
                ResponseTemplate::new(200).set_body_json(history_overview_body("run-history")),
            )
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("POST"))
            .and(path("/runs/run-history/history/restore"))
            .and(header("idempotency-key", "history-restore-request"))
            .and(body_json(json!({"commit": commit, "branch": "restored"})))
            .respond_with(ResponseTemplate::new(202).set_body_json(json!({
                "run_id": "restored-run",
                "context_run": "run-history",
                "source_run": "historical-run",
                "source_commit": "c".repeat(40),
                "branch": "restored",
                "requires_regeneration": true,
                "project": "prj-project-1",
                "object_format": "sha1"
            })))
            .expect(1)
            .mount(&server)
            .await;

        let runtime = test_runtime(&server);
        let mut observed = Vec::new();
        send(
            &runtime,
            json!({
                "version": 3,
                "workspace_id": "w",
                "request_id": "history-restore-request",
                "type": "history_restore",
                "payload": {
                    "run_id": "run-history",
                    "commit": "c".repeat(40),
                    "branch": "restored"
                }
            }),
        );
        let event = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "history-restore-request" && event["type"] == "history_result"
        })
        .await;
        assert_eq!(event["payload"]["result_type"], "restore_accepted");
        assert_eq!(event["payload"]["run_id"], "run-history");
        assert_eq!(event["payload"]["result"]["run_id"], "restored-run");
        assert_eq!(event["payload"]["result"]["context_run"], "run-history");
        assert_eq!(event["payload"]["result"]["source_run"], "historical-run");
        assert_eq!(
            event["payload"]["result"]["identity"]["run_id"],
            "run-history"
        );
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn history_cancel_normalizes_server_error_without_leaking_details() {
        let server = MockServer::start().await;
        let operation_id = "00000000-0000-0000-0000-000000000002";
        let personal_path = ["/", "Users", "/private/repository.git"].concat();
        let leaking_message = format!("Authorization: Bearer secret at {personal_path}");
        Mock::given(method("GET"))
            .and(path("/runs/run-history/history"))
            .respond_with(
                ResponseTemplate::new(200).set_body_json(history_overview_body("run-history")),
            )
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("POST"))
            .and(path(format!(
                "/runs/run-history/history/remote-operations/{operation_id}/cancel"
            )))
            .and(body_json(json!({})))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "id": operation_id,
                "run_id": "run-history",
                "project": "prj-project-1",
                "project_id": "prj-project-1",
                "object_format": "sha1",
                "action": "fetch",
                "remote": "origin",
                "request": {
                    "branch": "main",
                    "prune": false,
                    "expected_remote_revision": 1,
                    "expected_remote_tip": null,
                    "expected_local_tip": null
                },
                "state": "cancelled",
                "cancel_requested": true,
                "created_at": "2026-01-01T00:00:00Z",
                "updated_at": "2026-01-01T00:00:01Z",
                "result": null,
                "error": {
                    "code": "cancelled",
                    "message": leaking_message,
                    "details": {"credential": "secret", "stderr": "private trace"}
                }
            })))
            .expect(1)
            .mount(&server)
            .await;

        let runtime = test_runtime(&server);
        let mut observed = Vec::new();
        send(
            &runtime,
            json!({
                "version": 3,
                "workspace_id": "w",
                "request_id": "history-cancel-request",
                "type": "history_cancel_operation",
                "payload": {"run_id": "run-history", "operation_id": operation_id}
            }),
        );
        let event = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "history-cancel-request" && event["type"] == "history_result"
        })
        .await;
        let encoded = serde_json::to_string(&event).unwrap();
        assert_eq!(event["payload"]["result"]["state"], "cancelled");
        assert_eq!(
            event["payload"]["result"]["error"]["message"],
            "The remote history operation was cancelled."
        );
        for forbidden in [
            "private-idempotency-key",
            "Bearer secret",
            "/Users/",
            "stderr",
        ] {
            assert!(!encoded.contains(forbidden));
        }
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[test]
    fn stop_watching_bypasses_saturated_long_lived_command_capacity() {
        let runtime = LatticeRuntime::spawn("http://127.0.0.1:9".into()).unwrap();
        runtime
            .shared
            .active_commands
            .store(MAX_ACTIVE_COMMANDS, Ordering::Release);
        let command = json!({
            "version":runtime.negotiated_protocol,"workspace_id":"w","request_id":"stop",
            "type":"stop_watching","payload":{"run_id":"run-1"}
        });
        runtime
            .send_json(&serde_json::to_vec(&command).unwrap())
            .unwrap();
        let events: Value = serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert_eq!(events[0]["type"], "watching_stopped");
        assert_eq!(events[0]["request_id"], "stop");
        assert_eq!(events[0]["payload"]["server_may_continue"], true);
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn close_workspace_cleans_authoritative_state_when_event_queue_is_full() {
        let runtime = LatticeRuntime::spawn_with_limits(
            "http://127.0.0.1:9".into(),
            RuntimeLimits {
                event_capacity: 1,
                event_byte_capacity: 8 * 1024,
                ..RuntimeLimits::default()
            },
        )
        .unwrap();
        let epoch = runtime.shared.epochs.propose("w").unwrap();
        runtime.shared.epochs.commit("w", epoch);
        lock(&runtime.shared.ledger)
            .record_request("w", "existing-request")
            .unwrap();
        let transfer_id = lock(&runtime.shared.transfers)
            .insert_download(b"artifact".to_vec(), "part.stl".into(), "w".into())
            .unwrap()
            .0;
        let coordinator = RunCoordinator::new(LatticeClient::new("http://127.0.0.1:9").unwrap());
        let watch = coordinator.reconnect("run-1").unwrap();
        let cancellation = watch.cancellation();
        runtime
            .shared
            .watches
            .register("w", "run-1", cancellation.clone());

        let mut reservation = runtime.shared.events.reserve(1).unwrap();
        reservation.emit(EventEnvelope::new(
            &CommandContext {
                workspace_id: "other".into(),
                request_id: "occupy-event-slot".into(),
                workspace_epoch: 0,
                protocol_version: PROTOCOL_VERSION,
            },
            BridgeEvent::RunsError {
                error: SafeError::new("test", "occupied"),
            },
        ));

        let close = json!({
            "version":PROTOCOL_VERSION,"workspace_id":"w","request_id":"close",
            "type":"close_workspace","payload":{}
        });
        runtime
            .send_json(&serde_json::to_vec(&close).unwrap())
            .expect("queue pressure must not reject authoritative cleanup");

        assert_eq!(runtime.shared.epochs.current("w"), None);
        assert!(!lock(&runtime.shared.ledger).workspaces.contains_key("w"));
        assert!(
            !lock(&runtime.shared.transfers)
                .entries
                .contains_key(&transfer_id)
        );
        assert!(cancellation.is_cancelled());
        assert!(lock(&runtime.shared.watches.0).entries.is_empty());
        {
            let transfers = lock(&runtime.shared.transfers);
            let budget = lock(&transfers.budget.state);
            assert_eq!(budget.count, 0);
            assert_eq!(budget.bytes, 0);
        }

        let events: Value = serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert_eq!(events.as_array().unwrap().len(), 1);
        assert_eq!(events[0]["request_id"], "occupy-event-slot");
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn stopped_submission_stays_in_flight_until_matching_reconnect_is_terminal() {
        let server = MockServer::start().await;
        Mock::given(method("POST"))
            .and(path("/runs"))
            .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id":"stopped-run"})))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/stopped-run/status"))
            .respond_with(SequenceResponder::new(vec![
                ResponseTemplate::new(200)
                    .set_body_json(json!({"id":"stopped-run","status":"running"})),
                ResponseTemplate::new(200).set_body_json(json!({
                    "id":"stopped-run","status":"finished","passed":true
                })),
            ]))
            .expect(2)
            .mount(&server)
            .await;
        mount_finished_resources(&server, "stopped-run", "ver-stop", 1).await;
        Mock::given(method("GET"))
            .and(path("/runs/stopped-run/parts"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation":"ver-stop","parts":[]
            })))
            .expect(1)
            .mount(&server)
            .await;

        let runtime = LatticeRuntime::spawn_with_limits(
            server.uri(),
            RuntimeLimits {
                poll_interval: Duration::from_millis(500),
                ..RuntimeLimits::default()
            },
        )
        .unwrap();
        let mut observed = Vec::new();
        send(
            &runtime,
            json!({
                "version":1,"workspace_id":"w","request_id":"submit",
                "type":"submit","payload":{"submission_id":"original","brief":"Keep me"}
            }),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "submit"
                && event["type"] == "submission_status"
                && event["payload"]["status"]["status"] == "running"
        })
        .await;
        send(
            &runtime,
            json!({
                "version":1,"workspace_id":"w","request_id":"stop",
                "type":"stop_watching","payload":{"run_id":"stopped-run"}
            }),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "stop" && event["type"] == "watching_stopped"
        })
        .await;

        let blocked = json!({
            "version":PROTOCOL_VERSION,"workspace_id":"w","request_id":"blocked",
            "type":"submit","payload":{"submission_id":"duplicate-risk","brief":"Do not POST"}
        });
        assert!(
            runtime
                .send_json(&serde_json::to_vec(&blocked).unwrap())
                .unwrap_err()
                .contains("already in flight")
        );
        let rejected = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "blocked" && event["type"] == "command_error"
        })
        .await;
        assert_eq!(rejected["payload"]["draft"]["kind"], "create");
        assert_eq!(rejected["payload"]["draft"]["brief"], "Do not POST");

        send(
            &runtime,
            json!({
                "version":1,"workspace_id":"w","request_id":"resume",
                "type":"watch_run","payload":{"run_id":"stopped-run"}
            }),
        );
        let finished = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "resume" && event["type"] == "run_watch_finished"
        })
        .await;
        assert_eq!(finished["payload"]["submission_id"], "original");
        assert_eq!(finished["payload"]["retry_available"], true);
        assert!(
            lock(&runtime.shared.ledger).workspaces["w"]
                .active
                .is_none()
        );
        assert_eq!(
            server
                .received_requests()
                .await
                .unwrap()
                .iter()
                .filter(|request| request.method.as_str() == "POST")
                .count(),
            1
        );
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.verify().await;
    }

    #[tokio::test]
    async fn contained_command_panic_cancels_state_and_emits_terminal_error() {
        let runtime = LatticeRuntime::spawn_with_limits(
            "http://127.0.0.1:9".into(),
            RuntimeLimits {
                event_capacity: 1,
                event_byte_capacity: 8 * 1024,
                ..RuntimeLimits::default()
            },
        )
        .unwrap();
        let epoch = runtime.shared.epochs.propose("w").unwrap();
        runtime.shared.epochs.commit("w", epoch);
        {
            let mut ledger = lock(&runtime.shared.ledger);
            ledger
                .accept_submission("w", "request", "submission", None)
                .unwrap();
            assert!(ledger.bind_run("w", "submission", "active-run"));
        }
        let coordinator = RunCoordinator::new(LatticeClient::new("http://127.0.0.1:9").unwrap());
        let active_watch = coordinator.reconnect("active-run").unwrap();
        let unrelated_watch = coordinator.reconnect("unrelated-run").unwrap();
        runtime
            .shared
            .watches
            .register("w", "active-run", active_watch.cancellation());
        runtime
            .shared
            .watches
            .register("w", "unrelated-run", unrelated_watch.cancellation());
        let context = CommandContext {
            workspace_id: "w".into(),
            request_id: "request".into(),
            workspace_epoch: epoch,
            protocol_version: PROTOCOL_VERSION,
        };
        let mut panic_reservation = runtime.shared.events.reserve(1).unwrap();
        runtime.shared.events.push_replaceable(EventEnvelope::new(
            &context,
            BridgeEvent::SubmissionStatus {
                submission_id: "racing".into(),
                run_id: "racing".into(),
                status: serde_json::from_value::<lattice_core::RunStatusResponse>(json!({
                    "id":"racing","status":"running"
                }))
                .unwrap()
                .into(),
            },
        ));
        handle_command_panic(
            &context,
            PanicCleanup::Submission("submission".into()),
            &runtime.shared,
            &mut panic_reservation,
        );
        assert!(
            lock(&runtime.shared.ledger).workspaces["w"]
                .active
                .is_none()
        );
        let events: Value = serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert_eq!(events[0]["type"], "command_error");
        assert_eq!(events[0]["payload"]["submission_id"], "submission");
        assert_eq!(events[0]["payload"]["error"]["category"], "internal_panic");
        assert!(active_watch.cancellation().is_cancelled());
        assert!(!unrelated_watch.cancellation().is_cancelled());
        assert!(runtime.shared.watches.cancel("w", "unrelated-run"));
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn deterministic_fixture_covers_real_runtime_flow_and_request_counts() {
        let server = MockServer::start().await;
        Mock::given(method("GET"))
            .and(path("/health"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({"status":"ok"})))
            .expect(2)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "runs":[{"id":"existing","example":"assembly_composer","status":"finished"}]
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("POST"))
            .and(path("/runs"))
            .and(body_json(json!({
                "brief":{
                    "text":"Design a fixture",
                    "params":{"units":"mm"},
                    "input_artifacts":[{
                        "filename":"notes.txt","kind":"requirements",
                        "content_base64":"bm90ZXM=","provenance":{"source":"test"}
                    }]
                }
            })))
            .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id":"run-1"})))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/status"))
            .respond_with(SequenceResponder::new(vec![
                ResponseTemplate::new(200).set_body_json(json!({"id":"run-1","status":"running"})),
                ResponseTemplate::new(200).set_body_json(json!({
                    "id":"run-1","status":"finished","passed":null,
                    "partial":false,"assumptions":["nominal"]
                })),
            ]))
            .expect(2)
            .mount(&server)
            .await;
        mount_finished_resources(&server, "run-1", "ver-1", 2).await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/parts"))
            .respond_with(
                ResponseTemplate::new(409).set_body_json(json!({"detail":"parts unavailable"})),
            )
            .expect(2)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/artifacts/part.stl"))
            .respond_with(ResponseTemplate::new(200).set_body_bytes(b"solid part".to_vec()))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/package"))
            .respond_with(ResponseTemplate::new(200).set_body_bytes(b"PK package".to_vec()))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/edit-targets"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation":"ver-1",
                "targets":[{
                    "entity":"ps-base","component":"cmp-base","label":"thickness",
                    "field":"parameters.thickness_mm","value":2.0,"units":"mm",
                    "minimum":1.0,"maximum":5.0
                }]
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("POST"))
            .and(path("/runs/run-1/iterate"))
            .and(body_json(json!({
                "parent_generation":"ver-1",
                "edits":[{"entity":"ps-base","field":"parameters.thickness_mm","new":2.5}]
            })))
            .respond_with(ResponseTemplate::new(202).set_body_json(json!({
                "run_id":"child-1","parent":"run-1","parent_generation":"ver-1"
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/child-1/status"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "id":"child-1","status":"finished","passed":true
            })))
            .expect(1)
            .mount(&server)
            .await;
        mount_finished_resources(&server, "child-1", "ver-2", 1).await;
        Mock::given(method("GET"))
            .and(path("/runs/child-1/parts"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation":"ver-2","parts":[]
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/watch-1/status"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "id":"watch-1","status":"running"
            })))
            .mount(&server)
            .await;

        let runtime = test_runtime(&server);
        assert!(
            server
                .received_requests()
                .await
                .expect("request log")
                .is_empty(),
            "runtime creation must be inert"
        );
        let mut observed = Vec::new();
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"launch","type":"launch","payload":{}}),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "launch" && event["type"] == "backend_status"
        })
        .await;
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "launch" && event["type"] == "runs_loaded"
        })
        .await;
        let requests = server.received_requests().await.expect("request log");
        assert_eq!(
            requests
                .iter()
                .filter(|request| request.method.as_str() == "POST")
                .count(),
            0,
            "launch must not POST"
        );

        let transfer_id = runtime
            .stage_transfer(b"notes", "notes.txt".into())
            .unwrap();
        send(
            &runtime,
            json!({
                "version":1,"workspace_id":"w","request_id":"submit","type":"submit",
                "payload":{
                    "submission_id":"submission-1","brief":"  Design a fixture  ",
                    "params":{"units":"mm"},
                    "attachments":[{
                        "transfer_id":transfer_id,"filename":"notes.txt","kind":"requirements",
                        "provenance":{"source":"test"}
                    }]
                }
            }),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "submit" && event["type"] == "submission_accepted"
        })
        .await;
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "submit"
                && event["type"] == "submission_status"
                && event["payload"]["status"]["status"] == "running"
        })
        .await;
        let finished = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "submit" && event["type"] == "submission_finished"
        })
        .await;
        assert_eq!(finished["payload"]["run"]["passed"], Value::Null);
        assert_eq!(finished["payload"]["parts"]["state"], "error");
        assert_eq!(finished["payload"]["missing_stl"], false);
        assert_eq!(finished["payload"]["retry_available"], true);
        assert!(runtime.take_transfer(transfer_id).is_err());
        assert!(
            !serde_json::to_string(&observed)
                .unwrap()
                .contains("content_base64")
        );

        for command in [
            json!({"version":1,"workspace_id":"w","request_id":"details","type":"load_run_details","payload":{"run_id":"run-1"}}),
            json!({"version":1,"workspace_id":"w","request_id":"artifact","type":"download_artifact","payload":{"run_id":"run-1","name":"part.stl","purpose":"view"}}),
            json!({"version":1,"workspace_id":"w","request_id":"package","type":"download_package","payload":{"run_id":"run-1"}}),
            json!({"version":1,"workspace_id":"w","request_id":"targets","type":"load_edit_targets","payload":{"run_id":"run-1"}}),
        ] {
            send(&runtime, command);
        }
        let details = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "details" && event["type"] == "run_details_loaded"
        })
        .await;
        assert_eq!(details["payload"]["parts"]["state"], "error");
        let artifact = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "artifact" && event["type"] == "artifact_ready"
        })
        .await;
        assert_eq!(artifact["payload"]["purpose"], "view");
        let artifact_id = artifact["payload"]["transfer_id"].as_u64().unwrap();
        assert_eq!(
            runtime.take_transfer(artifact_id).unwrap().bytes.as_ref(),
            b"solid part"
        );
        let package = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "package" && event["type"] == "package_ready"
        })
        .await;
        assert_eq!(package["payload"]["purpose"], "save");
        assert_eq!(package["payload"]["filename"], "run-1-package.zip");
        let package_id = package["payload"]["transfer_id"].as_u64().unwrap();
        assert_eq!(
            runtime.take_transfer(package_id).unwrap().bytes.as_ref(),
            b"PK package"
        );
        let targets = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "targets" && event["type"] == "edit_targets_loaded"
        })
        .await;
        assert_eq!(targets["payload"]["targets"][0]["value"]["kind"], "number");
        assert_eq!(targets["payload"]["targets"][0]["units"], "mm");

        send(
            &runtime,
            json!({
                "version":1,"workspace_id":"w","request_id":"iterate","type":"iterate",
                "payload":{
                    "submission_id":"submission-2","parent_run_id":"run-1",
                    "parent_generation":"ver-1","edits":[{
                        "entity":"ps-base","field":"parameters.thickness_mm",
                        "value":{"kind":"number","value":2.5}
                    }]
                }
            }),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "iterate" && event["type"] == "submission_finished"
        })
        .await;

        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"watch","type":"watch_run","payload":{"run_id":"watch-1"}}),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "watch" && event["type"] == "run_watch_reconnected"
        })
        .await;
        let posts_before_stop = server
            .received_requests()
            .await
            .unwrap()
            .iter()
            .filter(|request| request.method.as_str() == "POST")
            .count();
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"stop","type":"stop_watching","payload":{"run_id":"watch-1"}}),
        );
        let stopped = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "stop" && event["type"] == "watching_stopped"
        })
        .await;
        assert_eq!(stopped["payload"]["server_may_continue"], true);
        let requests = server.received_requests().await.unwrap();
        let posts = requests
            .iter()
            .filter(|request| request.method.as_str() == "POST")
            .collect::<Vec<_>>();
        assert_eq!(posts_before_stop, 2);
        assert_eq!(posts.len(), 2);
        assert_eq!(
            posts
                .iter()
                .filter(|request| request.url.path() == "/runs")
                .count(),
            1
        );
        assert_eq!(
            posts
                .iter()
                .filter(|request| request.url.path() == "/runs/run-1/iterate")
                .count(),
            1
        );

        runtime.shutdown(Duration::from_secs(2)).unwrap();
        assert_eq!(
            LatticeClient::new(server.uri())
                .unwrap()
                .health()
                .await
                .unwrap()
                .status,
            "ok",
            "shutdown must leave a pre-existing backend alive"
        );
        server.verify().await;
    }

    #[tokio::test]
    async fn retry_is_explicit_repeat_identical_and_never_implicit() {
        let server = MockServer::start().await;
        Mock::given(method("POST"))
            .and(path("/runs"))
            .and(body_json(json!({
                "brief":{"text":"Repeat me","params":{},"input_artifacts":[]}
            })))
            .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id":"retry-run"})))
            .expect(2)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/retry-run/status"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "id":"retry-run","status":"finished","passed":true
            })))
            .expect(2)
            .mount(&server)
            .await;
        mount_finished_resources(&server, "retry-run", "ver-1", 2).await;
        Mock::given(method("GET"))
            .and(path("/runs/retry-run/parts"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation":"ver-1","parts":[]
            })))
            .expect(2)
            .mount(&server)
            .await;

        let runtime = test_runtime(&server);
        let mut observed = Vec::new();
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"first","type":"submit","payload":{"submission_id":"original","brief":"Repeat me"}}),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "first" && event["type"] == "submission_finished"
        })
        .await;
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"retry","type":"retry","payload":{"submission_id":"retry-1","original_submission_id":"original"}}),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "retry" && event["type"] == "submission_finished"
        })
        .await;
        let invalid = json!({"version":PROTOCOL_VERSION,"workspace_id":"w","request_id":"stale-retry","type":"retry","payload":{"submission_id":"retry-2","original_submission_id":"original"}});
        assert!(
            runtime
                .send_json(&serde_json::to_vec(&invalid).unwrap())
                .is_err()
        );
        let rejected = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "stale-retry" && event["type"] == "command_error"
        })
        .await;
        assert_eq!(rejected["workspace_id"], "w");
        assert_eq!(rejected["payload"]["submission_id"], "retry-2");
        assert_eq!(rejected["payload"]["error"]["category"], "command");
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        let posts = server
            .received_requests()
            .await
            .unwrap()
            .into_iter()
            .filter(|request| request.method.as_str() == "POST")
            .collect::<Vec<_>>();
        assert_eq!(posts.len(), 2);
        assert_eq!(posts[0].body, posts[1].body);
        server.verify().await;
    }

    #[tokio::test]
    async fn stale_generation_is_distinct_preserves_draft_and_does_not_retry() {
        let server = MockServer::start().await;
        Mock::given(method("POST"))
            .and(path("/runs/parent/iterate"))
            .respond_with(
                ResponseTemplate::new(409)
                    .set_body_json(json!({"detail":"stale parent generation"})),
            )
            .expect(1)
            .mount(&server)
            .await;
        let runtime = test_runtime(&server);
        let command = json!({
            "version":1,"workspace_id":"w","request_id":"iterate","type":"iterate",
            "payload":{
                "submission_id":"child","parent_run_id":"parent","parent_generation":"old",
                "edits":[{"entity":"part","field":"parameters.size","value":{"kind":"number","value":3.0}}]
            }
        });
        send(&runtime, command);
        let mut observed = Vec::new();
        let stale = wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "stale_generation"
        })
        .await;
        assert_eq!(stale["payload"]["reload_edit_targets"], true);
        assert_eq!(stale["payload"]["draft"]["parent_generation"], "old");
        assert_eq!(
            stale["payload"]["draft"]["edits"][0]["value"]["kind"],
            "number"
        );
        tokio::time::sleep(Duration::from_millis(30)).await;
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        assert_eq!(
            server
                .received_requests()
                .await
                .unwrap()
                .iter()
                .filter(|request| request.method.as_str() == "POST")
                .count(),
            1
        );
        server.verify().await;
    }

    #[tokio::test]
    async fn history_branch_iteration_uses_branch_specific_submission_and_preserves_draft() {
        let server = MockServer::start().await;
        Mock::given(method("POST"))
            .and(path("/runs/parent/iterate"))
            .and(body_json(json!({
                "parent_generation": "old",
                "history_branch": "iteration/smoke",
                "edits": [{
                    "entity": "part",
                    "field": "parameters.size",
                    "new": 3.0
                }]
            })))
            .respond_with(
                ResponseTemplate::new(409)
                    .set_body_json(json!({"detail":"stale parent generation"})),
            )
            .expect(1)
            .mount(&server)
            .await;
        let runtime = test_runtime(&server);
        send(
            &runtime,
            json!({
                "version": 1,
                "workspace_id": "w",
                "request_id": "branch-iterate",
                "type": "iterate",
                "payload": {
                    "submission_id": "child",
                    "parent_run_id": "parent",
                    "parent_generation": "old",
                    "history_branch": "iteration/smoke",
                    "edits": [{
                        "entity": "part",
                        "field": "parameters.size",
                        "value": {"kind": "number", "value": 3.0}
                    }]
                }
            }),
        );
        let mut observed = Vec::new();
        let stale = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "branch-iterate" && event["type"] == "stale_generation"
        })
        .await;
        assert_eq!(
            stale["payload"]["draft"]["history_branch"],
            "iteration/smoke"
        );
        assert_eq!(stale["payload"]["draft"]["parent_generation"], "old");
        tokio::time::sleep(Duration::from_millis(30)).await;
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        assert_eq!(
            server
                .received_requests()
                .await
                .unwrap()
                .iter()
                .filter(|request| request.method.as_str() == "POST")
                .count(),
            1
        );
        server.verify().await;
    }

    #[tokio::test]
    async fn out_of_order_resources_keep_original_request_correlation() {
        let server = MockServer::start().await;
        for (run_id, delay) in [("old", 120_u64), ("new", 0_u64)] {
            let delayed = |template: ResponseTemplate| {
                if delay == 0 {
                    template
                } else {
                    template.set_delay(Duration::from_millis(delay))
                }
            };
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}")))
                .respond_with(delayed(ResponseTemplate::new(200).set_body_json(json!({
                    "id":run_id,"status":"finished"
                }))))
                .expect(1)
                .mount(&server)
                .await;
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}/artifacts")))
                .respond_with(delayed(ResponseTemplate::new(200).set_body_json(json!({
                    "generation":"ver","artifacts":[]
                }))))
                .expect(1)
                .mount(&server)
                .await;
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}/parts")))
                .respond_with(delayed(ResponseTemplate::new(200).set_body_json(json!({
                    "generation":"ver","parts":[]
                }))))
                .expect(1)
                .mount(&server)
                .await;
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}/checks")))
                .respond_with(delayed(ResponseTemplate::new(200).set_body_json(json!({
                    "generation":"ver","requirements":[],"results":[]
                }))))
                .expect(1)
                .mount(&server)
                .await;
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}/report")))
                .respond_with(delayed(
                    ResponseTemplate::new(200).set_body_string("report"),
                ))
                .expect(1)
                .mount(&server)
                .await;
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}/artifacts/part.stl")))
                .respond_with(delayed(
                    ResponseTemplate::new(200)
                        .set_body_bytes(format!("{run_id}-artifact").into_bytes()),
                ))
                .expect(1)
                .mount(&server)
                .await;
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}/package")))
                .respond_with(delayed(
                    ResponseTemplate::new(200)
                        .set_body_bytes(format!("{run_id}-package").into_bytes()),
                ))
                .expect(1)
                .mount(&server)
                .await;
            Mock::given(method("GET"))
                .and(path(format!("/runs/{run_id}/edit-targets")))
                .respond_with(delayed(ResponseTemplate::new(200).set_body_json(json!({
                    "generation":run_id,"targets":[]
                }))))
                .expect(1)
                .mount(&server)
                .await;
        }
        let runtime = test_runtime(&server);
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"old-request","type":"load_run_details","payload":{"run_id":"old"}}),
        );
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"new-request","type":"load_run_details","payload":{"run_id":"new"}}),
        );
        for run_id in ["old", "new"] {
            send(
                &runtime,
                json!({"version":1,"workspace_id":"w","request_id":format!("{run_id}-targets"),"type":"load_edit_targets","payload":{"run_id":run_id}}),
            );
            send(
                &runtime,
                json!({"version":1,"workspace_id":"w","request_id":format!("{run_id}-artifact"),"type":"download_artifact","payload":{"run_id":run_id,"name":"part.stl","purpose":"view"}}),
            );
            send(
                &runtime,
                json!({"version":1,"workspace_id":"w","request_id":format!("{run_id}-package"),"type":"download_package","payload":{"run_id":run_id}}),
            );
        }
        let mut observed = Vec::new();
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "new-request" && event["type"] == "run_details_loaded"
        })
        .await;
        wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "old-request" && event["type"] == "run_details_loaded"
        })
        .await;
        let details = observed
            .iter()
            .filter(|event| event["type"] == "run_details_loaded")
            .collect::<Vec<_>>();
        assert_eq!(details[0]["request_id"], "new-request");
        for event in details {
            let expected = if event["request_id"] == "old-request" {
                "old"
            } else {
                "new"
            };
            assert_eq!(event["payload"]["run_id"], expected);
            assert_eq!(event["payload"]["run"]["value"]["id"], expected);
        }
        for run_id in ["new", "old"] {
            let target = wait_for_event(&runtime, &mut observed, |event| {
                event["request_id"] == format!("{run_id}-targets")
                    && event["type"] == "edit_targets_loaded"
            })
            .await;
            assert_eq!(target["payload"]["run_id"], run_id);
            assert_eq!(target["payload"]["generation"], run_id);
        }
        for (suffix, event_type, expected_bytes) in [
            ("artifact", "artifact_ready", "artifact"),
            ("package", "package_ready", "package"),
        ] {
            for run_id in ["old", "new"] {
                let event = wait_for_event(&runtime, &mut observed, |event| {
                    event["request_id"] == format!("{run_id}-{suffix}")
                        && event["type"] == event_type
                })
                .await;
                assert_eq!(event["payload"]["run_id"], run_id);
                let transfer_id = event["payload"]["transfer_id"].as_u64().unwrap();
                let transfer = runtime.take_transfer(transfer_id).unwrap();
                assert_eq!(
                    transfer.bytes.as_ref(),
                    format!("{run_id}-{expected_bytes}").as_bytes()
                );
            }
        }
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.verify().await;
    }

    #[tokio::test]
    async fn run_details_reject_a_run_record_with_a_mismatched_identity() {
        let server = MockServer::start().await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "id": "other-run",
                "status": "finished",
                "history_status": "recorded",
                "history_branch": "main",
                "history_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
                "history_object_format": "sha256"
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/artifacts"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation": "ver-1",
                "artifacts": []
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/parts"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation": "ver-1",
                "parts": []
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/checks"))
            .respond_with(ResponseTemplate::new(200).set_body_json(json!({
                "generation": "ver-1",
                "requirements": [],
                "results": []
            })))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/run-1/report"))
            .respond_with(ResponseTemplate::new(200).set_body_string("# report"))
            .expect(1)
            .mount(&server)
            .await;

        let runtime = test_runtime(&server);
        send(
            &runtime,
            json!({
                "version": 1,
                "workspace_id": "w",
                "request_id": "details",
                "type": "load_run_details",
                "payload": {"run_id": "run-1"}
            }),
        );
        let mut observed = Vec::new();
        let details = wait_for_event(&runtime, &mut observed, |event| {
            event["request_id"] == "details" && event["type"] == "run_details_loaded"
        })
        .await;
        assert_eq!(details["payload"]["run_id"], "run-1");
        assert_eq!(details["payload"]["run"]["state"], "error");
        assert_eq!(
            details["payload"]["run"]["error"]["category"],
            "protocol_mismatch"
        );
        assert!(details["payload"]["run"].get("value").is_none());
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.verify().await;
    }

    #[tokio::test]
    async fn bounded_shutdown_interrupts_long_watch_and_disposes_transfers() {
        let server = MockServer::start().await;
        Mock::given(method("GET"))
            .and(path("/runs/slow/status"))
            .respond_with(
                ResponseTemplate::new(200)
                    .set_delay(Duration::from_secs(5))
                    .set_body_json(json!({"id":"slow","status":"running"})),
            )
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path("/runs/slow/artifacts/large.stl"))
            .respond_with(
                ResponseTemplate::new(200)
                    .set_delay(Duration::from_secs(5))
                    .set_body_bytes(b"late artifact"),
            )
            .mount(&server)
            .await;
        let runtime = test_runtime(&server);
        let transfer = runtime
            .stage_transfer(b"temporary", "temporary.bin".into())
            .unwrap();
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"watch","type":"watch_run","payload":{"run_id":"slow"}}),
        );
        let mut observed = Vec::new();
        wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "run_watch_reconnected"
        })
        .await;
        send(
            &runtime,
            json!({"version":1,"workspace_id":"w","request_id":"download","type":"download_artifact","payload":{"run_id":"slow","name":"large.stl","purpose":"save"}}),
        );
        let request_deadline = tokio::time::Instant::now() + Duration::from_secs(1);
        loop {
            if server
                .received_requests()
                .await
                .unwrap()
                .iter()
                .any(|request| request.url.path() == "/runs/slow/artifacts/large.stl")
            {
                break;
            }
            assert!(
                tokio::time::Instant::now() < request_deadline,
                "delayed download never started"
            );
            tokio::time::sleep(Duration::from_millis(5)).await;
        }
        let started = Instant::now();
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        assert!(started.elapsed() < Duration::from_secs(2));
        assert!(runtime.take_transfer(transfer).is_err());
        let after_shutdown: Vec<Value> =
            serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert!(after_shutdown.iter().all(|event| {
            event["request_id"] != "download" || event["type"] != "artifact_ready"
        }));
    }

    #[test]
    fn assistant_turn_status_is_bounded_and_sanitized_for_swift() {
        let event = EventEnvelope::new(
            &context("assistant-turn-status-sanitize"),
            bridge_assistant_frame(test_assistant_frame(
                4,
                "turn_status",
                json!({
                    "phase": "Authorization: Bearer private",
                    "completed_steps": 9,
                    "total_steps": 3,
                    "cost_usd": -1,
                    "model_usage": {
                        "api_key": "private",
                        // Build the sensitive absolute path at runtime so the fixture
                        // exercises redaction without embedding a personal path in
                        // native source scanned by the privacy gate.
                        "summary": (["/", "Users", "/private/model-usage.json"].concat())
                    }
                }),
            )),
        );
        let encoded = serde_json::to_value(event).unwrap();
        assert_eq!(encoded["type"], "assistant_turn_status");
        assert_eq!(encoded["payload"]["turn_id"], "turn-live");
        assert_eq!(encoded["payload"]["sequence"], 4);
        assert_eq!(
            encoded["payload"]["phase"],
            "[redacted potentially sensitive value]"
        );
        assert_eq!(encoded["payload"]["completed_steps"], 3);
        assert_eq!(encoded["payload"]["total_steps"], 3);
        assert!(encoded["payload"].get("cost_usd").is_none());
        assert!(encoded["payload"]["model_usage"].get("api_key").is_none());
        assert_eq!(
            encoded["payload"]["model_usage"]["summary"],
            "[redacted potentially sensitive value]"
        );
    }

    #[test]
    fn assistant_validation_preserves_public_verification_report_for_swift() {
        let event = EventEnvelope::new(
            &context("assistant-validation-report"),
            bridge_assistant_frame(test_assistant_frame(
                5,
                "validation",
                json!({
                    "verification_report": {
                        "contract_version": "lattice.cad-verification/1",
                        "status": "pass",
                        "missing_or_failed": [],
                        "api_key": "must-not-cross-the-bridge"
                    }
                }),
            )),
        );

        let encoded = serde_json::to_value(event).unwrap();
        assert_eq!(encoded["type"], "assistant_frame");
        assert_eq!(encoded["payload"]["frame"]["type"], "validation");
        assert_eq!(
            encoded["payload"]["frame"]["data"]["verification_report"]["contract_version"],
            "lattice.cad-verification/1"
        );
        assert_eq!(
            encoded["payload"]["frame"]["data"]["verification_report"]["status"],
            "pass"
        );
        assert!(
            encoded["payload"]["frame"]["data"]["verification_report"]
                .get("api_key")
                .is_none()
        );
    }

    #[tokio::test]
    async fn assistant_live_shape_replay_reaches_failed_without_recovery_states() {
        let server = MockServer::start().await;
        let artifact_bytes = b"solid triangle\nendsolid triangle\n";
        let digest = "7de6f7dd34ca0384c020dc536ba64516cf3daa492a8e4c4c7eecdefed779d233";
        for (artifact_id, media_type) in [
            ("artifact-step", "model/step"),
            ("artifact-stl", "model/stl"),
        ] {
            Mock::given(method("GET"))
                .and(path(format!(
                    "/assistant/turns/turn-live/artifacts/{artifact_id}/sha256/{digest}"
                )))
                .respond_with(
                    ResponseTemplate::new(200)
                        .insert_header("content-type", media_type)
                        .insert_header("etag", format!("\"sha256-{digest}\""))
                        .insert_header("x-lattice-artifact-generation", "generation-1")
                        .set_body_bytes(artifact_bytes),
                )
                .expect(1)
                .mount(&server)
                .await;
        }
        let runtime = test_runtime_v2(&server);
        let epoch = runtime.shared.epochs.propose("workspace").unwrap();
        runtime.shared.epochs.commit("workspace", epoch);
        let context = CommandContext {
            workspace_id: "workspace".into(),
            request_id: "assistant-live-shape".into(),
            workspace_epoch: epoch,
            protocol_version: 2,
        };
        let client = LatticeClient::new(server.uri()).unwrap();
        let replay = [
            test_assistant_frame(1, "accepted", json!({"mode":"advanced"})),
            test_assistant_frame(2, "planning", json!({"phase":"intake_recorded"})),
            test_assistant_frame(
                3,
                "planning",
                json!({"node_count":1,"phase":"plan_created"}),
            ),
            test_assistant_frame(
                4,
                "turn_status",
                json!({"phase":"building","completed_steps":0,"total_steps":1}),
            ),
            test_assistant_frame(5, "tool_started", json!({"phase":"plan_execution"})),
            test_assistant_frame(
                6,
                "tool_started",
                json!({"node_id":"node-1","tool_id":"solid.extrude"}),
            ),
            test_assistant_frame(
                7,
                "tool_finished",
                json!({"node_id":"node-1","status":"pass"}),
            ),
            test_assistant_frame(
                8,
                "turn_status",
                json!({
                    "phase":"building",
                    "completed_steps":1,
                    "total_steps":1,
                    "cost_usd":0.00002,
                    "model_usage":[{"model_id":"verified-model","usd":0.00002}]
                }),
            ),
            test_assistant_frame(
                9,
                "artifact_ready",
                json!({
                    "artifact_id":"artifact-step",
                    "kind":"step",
                    "media_type":"model/step",
                    "sha256":digest,
                    "size_bytes":artifact_bytes.len(),
                    "generation":"generation-1",
                    "download_endpoint":format!(
                        "assistant/turns/turn-live/artifacts/artifact-step/sha256/{digest}"
                    )
                }),
            ),
            test_assistant_frame(
                10,
                "artifact_ready",
                json!({
                    "artifact_id":"artifact-stl",
                    "kind":"stl",
                    "media_type":"model/stl",
                    "sha256":digest,
                    "size_bytes":artifact_bytes.len(),
                    "generation":"generation-1",
                    "download_endpoint":format!(
                        "assistant/turns/turn-live/artifacts/artifact-stl/sha256/{digest}"
                    )
                }),
            ),
            test_assistant_frame(
                11,
                "artifact_ready",
                json!({"artifact_ids":["artifact-report"],"generation":"generation-1"}),
            ),
            test_assistant_frame(
                12,
                "failed",
                json!({
                    "code":"verification_not_run",
                    "message":"The required verification did not run."
                }),
            ),
        ];
        let (sender, receiver) = mpsc::channel(replay.len());
        for frame in replay {
            sender.send(frame).await.unwrap();
        }
        drop(sender);
        let mut reservation = runtime.shared.events.reserve(12).unwrap();

        let (terminal, last) = replay_assistant_frame_stream(
            &context,
            "turn-live",
            None,
            &client,
            runtime.shared.clone(),
            &mut reservation,
            receiver,
            Arc::new(Mutex::new(HashSet::new())),
            async { Ok(()) },
        )
        .await;

        assert!(terminal);
        assert_eq!(last, Some(12));
        let observed: Vec<Value> =
            serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        let visible_sequence = observed
            .iter()
            .map(|event| {
                if event["type"] == "assistant_turn_status" {
                    "turn_status".to_owned()
                } else {
                    event["payload"]["frame"]["type"]
                        .as_str()
                        .expect("assistant frame type")
                        .to_owned()
                }
            })
            .collect::<Vec<_>>();
        assert_eq!(
            visible_sequence,
            [
                "accepted",
                "planning",
                "planning",
                "turn_status",
                "tool_started",
                "tool_started",
                "tool_finished",
                "turn_status",
                "artifact_ready",
                "artifact_ready",
                "artifact_ready",
                "failed",
            ]
        );
        assert!(
            observed
                .iter()
                .all(|event| event["type"] != "assistant_stream_state")
        );
        let statuses = observed
            .iter()
            .filter(|event| event["type"] == "assistant_turn_status")
            .collect::<Vec<_>>();
        assert_eq!(statuses.len(), 2);
        assert_eq!(statuses[0]["payload"]["phase"], "building");
        assert_eq!(statuses[0]["payload"]["completed_steps"], 0);
        assert_eq!(statuses[0]["payload"]["total_steps"], 1);
        assert!(statuses[0]["payload"].get("cost_usd").is_none());
        assert_eq!(statuses[1]["payload"]["completed_steps"], 1);
        assert_eq!(statuses[1]["payload"]["cost_usd"], 0.00002);
        assert_eq!(
            statuses[1]["payload"]["model_usage"][0]["model_id"],
            "verified-model"
        );
        for sequence in [9, 10] {
            let artifact = observed
                .iter()
                .find(|event| event["payload"]["frame"]["sequence"] == sequence)
                .expect("rich live artifact frame");
            assert_eq!(
                artifact["payload"]["frame"]["data"]["byte_count"],
                artifact_bytes.len()
            );
            let transfer_id = artifact["payload"]["frame"]["data"]["transfer_id"]
                .as_u64()
                .expect("staged live artifact transfer");
            assert_eq!(
                runtime.take_transfer(transfer_id).unwrap().bytes.as_ref(),
                artifact_bytes
            );
        }
        server.verify().await;
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn assistant_replay_accepts_forward_gap_from_core_vocabulary_skip() {
        let server = MockServer::start().await;
        let runtime = test_runtime_v2(&server);
        let epoch = runtime.shared.epochs.propose("workspace").unwrap();
        runtime.shared.epochs.commit("workspace", epoch);
        let context = CommandContext {
            workspace_id: "workspace".into(),
            request_id: "assistant-future-vocabulary".into(),
            workspace_epoch: epoch,
            protocol_version: 2,
        };
        let client = LatticeClient::new(server.uri()).unwrap();
        let (sender, receiver) = mpsc::channel(2);
        sender
            .send(test_assistant_frame(1, "accepted", json!({})))
            .await
            .unwrap();
        sender
            .send(test_assistant_frame(
                3,
                "failed",
                json!({"message":"terminal frame after a skipped future event"}),
            ))
            .await
            .unwrap();
        drop(sender);
        let mut reservation = runtime.shared.events.reserve(2).unwrap();
        let skipped_sequences = Arc::new(Mutex::new(HashSet::from([2])));

        let (terminal, last) = replay_assistant_frame_stream(
            &context,
            "turn-live",
            None,
            &client,
            runtime.shared.clone(),
            &mut reservation,
            receiver,
            skipped_sequences,
            async { Ok(()) },
        )
        .await;

        assert!(terminal);
        assert_eq!(last, Some(3));
        let observed: Vec<Value> =
            serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert_eq!(observed.len(), 2);
        assert_eq!(observed[0]["payload"]["frame"]["sequence"], 1);
        assert_eq!(observed[1]["payload"]["frame"]["sequence"], 3);
        assert!(
            observed
                .iter()
                .all(|event| event["type"] != "assistant_stream_state")
        );
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn assistant_replay_recovers_an_unexplained_forward_gap() {
        let server = MockServer::start().await;
        let runtime = test_runtime_v2(&server);
        let epoch = runtime.shared.epochs.propose("workspace").unwrap();
        runtime.shared.epochs.commit("workspace", epoch);
        let context = CommandContext {
            workspace_id: "workspace".into(),
            request_id: "assistant-missing-known-frame".into(),
            workspace_epoch: epoch,
            protocol_version: 2,
        };
        let client = LatticeClient::new(server.uri()).unwrap();
        let (sender, receiver) = mpsc::channel(2);
        sender
            .send(test_assistant_frame(1, "accepted", json!({})))
            .await
            .unwrap();
        sender
            .send(test_assistant_frame(
                3,
                "failed",
                json!({"message":"must not cross an unexplained gap"}),
            ))
            .await
            .unwrap();
        drop(sender);
        let mut reservation = runtime.shared.events.reserve(2).unwrap();

        let (terminal, last) = replay_assistant_frame_stream(
            &context,
            "turn-live",
            None,
            &client,
            runtime.shared.clone(),
            &mut reservation,
            receiver,
            Arc::new(Mutex::new(HashSet::new())),
            async { Ok(()) },
        )
        .await;

        assert!(!terminal);
        assert_eq!(last, Some(1));
        let observed: Vec<Value> =
            serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert_eq!(observed.len(), 2);
        assert_eq!(observed[0]["payload"]["frame"]["sequence"], 1);
        assert_eq!(observed[1]["type"], "assistant_stream_state");
        assert_eq!(observed[1]["payload"]["state"], "gap_detected");
        assert_eq!(observed[1]["payload"]["after_sequence"], 1);
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }

    #[tokio::test]
    async fn assistant_replay_advances_cursor_when_unknown_is_latest() {
        let server = MockServer::start().await;
        let sse = [
            test_assistant_frame(1, "accepted", json!({})),
            test_assistant_frame(
                2,
                "totally_new_event",
                json!({"must_not_cross":"the native bridge"}),
            ),
        ]
        .into_iter()
        .map(|frame| {
            let event_id = frame.event_id.clone();
            let data = serde_json::to_string(&frame).expect("serialize future vocabulary frame");
            format!("id: {event_id}\ndata: {data}\n\n")
        })
        .collect::<String>();
        Mock::given(method("GET"))
            .and(path("/assistant/turns/turn-live/events"))
            .respond_with(ResponseTemplate::new(200).set_body_raw(sse, "text/event-stream"))
            .expect(1)
            .mount(&server)
            .await;
        let runtime = test_runtime_v2(&server);
        let epoch = runtime.shared.epochs.propose("workspace").unwrap();
        runtime.shared.epochs.commit("workspace", epoch);
        let context = CommandContext {
            workspace_id: "workspace".into(),
            request_id: "assistant-latest-future-vocabulary".into(),
            workspace_epoch: epoch,
            protocol_version: 2,
        };
        let client = LatticeClient::new(server.uri()).unwrap();
        let mut reservation = runtime.shared.events.reserve(2).unwrap();

        let (terminal, last) = replay_assistant_events(
            &context,
            "turn-live",
            None,
            client,
            runtime.shared.clone(),
            &mut reservation,
        )
        .await;

        assert!(!terminal);
        assert_eq!(last, Some(2));
        let observed: Vec<Value> =
            serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        assert_eq!(observed.len(), 1);
        assert_eq!(observed[0]["type"], "assistant_frame");
        assert_eq!(observed[0]["payload"]["frame"]["sequence"], 1);
        assert!(!observed[0].to_string().contains("must_not_cross"));
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.verify().await;
    }

    #[tokio::test]
    async fn assistant_bridge_emits_sse_progress_before_terminal_frame() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind assistant fixture");
        let address = listener.local_addr().expect("assistant fixture address");
        let server = thread::spawn(move || {
            let (mut start, _) = listener.accept().expect("accept assistant start");
            let start_request = read_http_request(&mut start);
            assert!(start_request.starts_with("POST /assistant/turns HTTP/1.1"));
            let status = json!({
                "protocol_version":1,"turn_id":"turn-stream","status":"in_progress",
                "created_at":"now","updated_at":"now","workspace_id":"workspace",
                "project_id":"project","conversation_id":"conversation","mode":"autopilot",
                "allow_web_search":false,"attachments":[],"parent_generation":null,
                "parent_version":null,"latest_sequence":1,
                "latest_event_id":"turn-stream:00000001"
            })
            .to_string();
            write!(
                start,
                "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{}",
                status.len(),
                status
            )
            .expect("write assistant status");
            start.flush().expect("flush assistant status");

            let (mut events, _) = listener.accept().expect("accept assistant events");
            let events_request = read_http_request(&mut events);
            assert!(events_request.starts_with("GET /assistant/turns/turn-stream/events HTTP/1.1"));
            events
                .write_all(
                    b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close\r\n\r\n",
                )
                .expect("write assistant event headers");
            events
                .write_all(b"id: turn-stream:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"turn-stream:00000001\",\"turn_id\":\"turn-stream\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n")
                .expect("write accepted assistant frame");
            events.flush().expect("flush accepted assistant frame");
            thread::sleep(Duration::from_millis(750));
            events
                .write_all(b"id: turn-stream:00000002\ndata: {\"protocol_version\":1,\"event_id\":\"turn-stream:00000002\",\"turn_id\":\"turn-stream\",\"sequence\":2,\"type\":\"completed\",\"created_at\":\"now\",\"data\":{}}\n\n")
                .expect("write completed assistant frame");
            events.flush().expect("flush completed assistant frame");
        });
        let runtime = LatticeRuntime::spawn_with_protocol_limits(
            format!("http://{address}"),
            RuntimeLimits {
                poll_interval: Duration::from_millis(5),
                ..RuntimeLimits::default()
            },
            2,
        )
        .expect("assistant fixture runtime");
        let started = Instant::now();
        send(
            &runtime,
            json!({
                "version":2,"workspace_id":"workspace","request_id":"assistant-stream",
                "type":"assistant_start_turn","payload":{
                    "protocol_version":1,"idempotency_key":"idem-key",
                    "workspace_id":"workspace","project_id":"project",
                    "conversation_id":"conversation","message":"make a bracket",
                    "mode":"autopilot","attachments":[],"allow_web_search":false
                }
            }),
        );
        let mut observed = Vec::new();
        let accepted = wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame" && event["payload"]["frame"]["sequence"] == 1
        })
        .await;
        assert_eq!(accepted["payload"]["frame"]["type"], "accepted");
        assert!(
            started.elapsed() < Duration::from_millis(500),
            "accepted frame was buffered until the terminal frame"
        );
        let completed = wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame" && event["payload"]["frame"]["sequence"] == 2
        })
        .await;
        assert_eq!(completed["payload"]["frame"]["type"], "completed");
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.join().expect("assistant fixture server join");
    }

    #[tokio::test]
    async fn stale_workspace_drops_late_assistant_frame() {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind stale stream fixture");
        let address = listener.local_addr().expect("stale stream fixture address");
        let (close_sender, close_receiver) = std_mpsc::sync_channel(1);
        let (late_sender, late_receiver) = std_mpsc::sync_channel(1);
        let server = thread::spawn(move || {
            let (mut start, _) = listener.accept().expect("accept assistant start");
            assert!(read_http_request(&mut start).starts_with("POST /assistant/turns HTTP/1.1"));
            let status = json!({
                "protocol_version":1,"turn_id":"turn-stale","status":"in_progress",
                "created_at":"now","updated_at":"now","workspace_id":"workspace",
                "project_id":"project","conversation_id":"conversation","mode":"autopilot",
                "allow_web_search":false,"attachments":[],"parent_generation":null,
                "parent_version":null,"latest_sequence":1,
                "latest_event_id":"turn-stale:00000001"
            })
            .to_string();
            write!(
                start,
                "HTTP/1.1 200 OK\r\ncontent-type: application/json\r\ncontent-length: {}\r\nconnection: close\r\n\r\n{}",
                status.len(),
                status
            )
            .expect("write stale stream status");
            start.flush().expect("flush stale stream status");

            let (mut events, _) = listener.accept().expect("accept stale stream events");
            assert!(
                read_http_request(&mut events)
                    .starts_with("GET /assistant/turns/turn-stale/events HTTP/1.1")
            );
            events
                .write_all(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\nconnection: close\r\n\r\nid: turn-stale:00000001\ndata: {\"protocol_version\":1,\"event_id\":\"turn-stale:00000001\",\"turn_id\":\"turn-stale\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\n")
                .expect("write stale accepted frame");
            events.flush().expect("flush stale accepted frame");
            close_receiver
                .recv_timeout(Duration::from_secs(1))
                .expect("wait for workspace close");
            let late_frame = b"id: turn-stale:00000002\ndata: {\"protocol_version\":1,\"event_id\":\"turn-stale:00000002\",\"turn_id\":\"turn-stale\",\"sequence\":2,\"type\":\"failed\",\"created_at\":\"now\",\"data\":{}}\n\n";
            // The frame may fail to write if a future transport cancellation
            // closes the peer first; either transport outcome is acceptable.
            let _ = events.write_all(late_frame);
            let _ = events.flush();
            late_sender
                .send(())
                .expect("report late stale frame");
        });
        let runtime = LatticeRuntime::spawn_with_protocol_limits(
            format!("http://{address}"),
            RuntimeLimits::default(),
            2,
        )
        .expect("stale stream runtime");
        send(
            &runtime,
            json!({
                "version":2,"workspace_id":"workspace","request_id":"assistant-stale",
                "type":"assistant_start_turn","payload":{
                    "protocol_version":1,"idempotency_key":"idem-key",
                    "workspace_id":"workspace","project_id":"project",
                    "conversation_id":"conversation","message":"make a bracket",
                    "mode":"autopilot","attachments":[],"allow_web_search":false
                }
            }),
        );
        let mut observed = Vec::new();
        wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame" && event["payload"]["frame"]["sequence"] == 1
        })
        .await;
        send(
            &runtime,
            json!({
                "version":2,"workspace_id":"workspace","request_id":"close-stale",
                "type":"close_workspace","payload":{}
            }),
        );
        close_sender
            .send(())
            .expect("signal that the workspace was closed");
        late_receiver
            .recv_timeout(Duration::from_secs(1))
            .expect("late stale frame fixture did not run");
        tokio::time::sleep(Duration::from_millis(80)).await;
        let late: Vec<Value> = serde_json::from_str(&runtime.drain_events_json().unwrap()).unwrap();
        // Product contract: a frame delivered after workspace closure must never
        // surface in the app. This deliberately does not assert server-observable
        // TCP EOF; prompt transport teardown is a separate resource guarantee.
        assert!(late.iter().all(|event| event["request_id"] != "assistant-stale"));
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.join().expect("stale stream fixture join");
    }

    #[tokio::test]
    async fn assistant_artifact_is_verified_staged_and_forwarded_on_exact_route() {
        let server = MockServer::start().await;
        let bytes = b"solid triangle\nendsolid triangle\n";
        let digest = "7de6f7dd34ca0384c020dc536ba64516cf3daa492a8e4c4c7eecdefed779d233";
        let status = json!({
            "protocol_version":1,"turn_id":"turn-artifact","status":"in_progress",
            "created_at":"now","updated_at":"now","workspace_id":"workspace",
            "project_id":"project","conversation_id":"conversation","mode":"autopilot",
            "allow_web_search":false,"attachments":[],"parent_generation":null,
            "parent_version":null,"latest_sequence":1,
            "latest_event_id":"turn-artifact:00000001"
        });
        Mock::given(method("POST"))
            .and(path("/assistant/turns"))
            .respond_with(ResponseTemplate::new(200).set_body_json(status))
            .expect(1)
            .mount(&server)
            .await;
        let artifact_data = json!({
            "artifact_id":"artifact-1","kind":"stl","media_type":"model/stl",
            "sha256":digest,"size_bytes":bytes.len(),"generation":"generation-1",
            "download_endpoint":format!(
                "assistant/turns/turn-artifact/artifacts/artifact-1/sha256/{digest}"
            )
        });
        let sse = [
            json!({"protocol_version":1,"event_id":"turn-artifact:00000001","turn_id":"turn-artifact","sequence":1,"type":"accepted","created_at":"now","data":{}}),
            json!({"protocol_version":1,"event_id":"turn-artifact:00000002","turn_id":"turn-artifact","sequence":2,"type":"artifact_ready","created_at":"now","data":artifact_data}),
            json!({"protocol_version":1,"event_id":"turn-artifact:00000003","turn_id":"turn-artifact","sequence":3,"type":"completed","created_at":"now","data":{}}),
        ]
        .into_iter()
        .map(|frame| format!("id: {}\ndata: {frame}\n\n", frame["event_id"].as_str().unwrap()))
        .collect::<String>();
        Mock::given(method("GET"))
            .and(path("/assistant/turns/turn-artifact/events"))
            .respond_with(ResponseTemplate::new(200).set_body_raw(sse, "text/event-stream"))
            .expect(1)
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path(format!(
                "/assistant/turns/turn-artifact/artifacts/artifact-1/sha256/{digest}"
            )))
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

        let runtime = test_runtime_v2(&server);
        send(
            &runtime,
            json!({
                "version":2,"workspace_id":"workspace","request_id":"assistant-artifact",
                "type":"assistant_start_turn","payload":{
                    "protocol_version":1,"idempotency_key":"idem-key",
                    "workspace_id":"workspace","project_id":"project",
                    "conversation_id":"conversation","message":"make a bracket",
                    "mode":"autopilot","attachments":[],"allow_web_search":false
                }
            }),
        );
        let mut observed = Vec::new();
        let artifact = wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame"
                && event["payload"]["frame"]["type"] == "artifact_ready"
        })
        .await;
        let transfer_id = artifact["payload"]["frame"]["data"]["transfer_id"]
            .as_u64()
            .expect("host-generated assistant transfer ID");
        assert_eq!(
            artifact["payload"]["frame"]["data"]["byte_count"],
            bytes.len()
        );
        assert_eq!(
            runtime.take_transfer(transfer_id).unwrap().bytes.as_ref(),
            bytes
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame" && event["payload"]["frame"]["type"] == "completed"
        })
        .await;
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.verify().await;
    }

    #[tokio::test]
    async fn assistant_artifact_with_wrong_bytes_is_not_forwarded_or_staged() {
        let server = MockServer::start().await;
        let digest = "7de6f7dd34ca0384c020dc536ba64516cf3daa492a8e4c4c7eecdefed779d233";
        let status = json!({
            "protocol_version":1,"turn_id":"turn-tampered","status":"in_progress",
            "created_at":"now","updated_at":"now","workspace_id":"workspace",
            "project_id":"project","conversation_id":"conversation","mode":"autopilot",
            "allow_web_search":false,"attachments":[],"parent_generation":null,
            "parent_version":null,"latest_sequence":1,
            "latest_event_id":"turn-tampered:00000001"
        });
        Mock::given(method("POST"))
            .and(path("/assistant/turns"))
            .respond_with(ResponseTemplate::new(200).set_body_json(status))
            .mount(&server)
            .await;
        let artifact = json!({
            "artifact_id":"artifact-1","kind":"stl","media_type":"model/stl",
            "sha256":digest,"size_bytes":8,"generation":"generation-1",
            "download_endpoint":format!(
                "assistant/turns/turn-tampered/artifacts/artifact-1/sha256/{digest}"
            )
        });
        let sse = [
            json!({"protocol_version":1,"event_id":"turn-tampered:00000001","turn_id":"turn-tampered","sequence":1,"type":"accepted","created_at":"now","data":{}}),
            json!({"protocol_version":1,"event_id":"turn-tampered:00000002","turn_id":"turn-tampered","sequence":2,"type":"artifact_ready","created_at":"now","data":artifact}),
            json!({"protocol_version":1,"event_id":"turn-tampered:00000003","turn_id":"turn-tampered","sequence":3,"type":"completed","created_at":"now","data":{}}),
        ]
        .into_iter()
        .map(|frame| format!("id: {}\ndata: {frame}\n\n", frame["event_id"].as_str().unwrap()))
        .collect::<String>();
        Mock::given(method("GET"))
            .and(path("/assistant/turns/turn-tampered/events"))
            .respond_with(ResponseTemplate::new(200).set_body_raw(sse, "text/event-stream"))
            .mount(&server)
            .await;
        Mock::given(method("GET"))
            .and(path(format!(
                "/assistant/turns/turn-tampered/artifacts/artifact-1/sha256/{digest}"
            )))
            .respond_with(
                ResponseTemplate::new(200)
                    .insert_header("content-type", "model/stl")
                    .insert_header("etag", format!("\"sha256-{digest}\""))
                    .insert_header("x-lattice-artifact-generation", "generation-1")
                    .set_body_bytes(b"tampered"),
            )
            .mount(&server)
            .await;
        let runtime = test_runtime_v2(&server);
        send(
            &runtime,
            json!({
                "version":2,"workspace_id":"workspace","request_id":"assistant-tampered",
                "type":"assistant_start_turn","payload":{
                    "protocol_version":1,"idempotency_key":"idem-key",
                    "workspace_id":"workspace","project_id":"project",
                    "conversation_id":"conversation","message":"make a bracket",
                    "mode":"autopilot","attachments":[],"allow_web_search":false
                }
            }),
        );
        let mut observed = Vec::new();
        wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame" && event["payload"]["frame"]["type"] == "completed"
        })
        .await;
        assert!(observed.iter().all(|event| {
            event["type"] != "assistant_frame"
                || event["payload"]["frame"]["type"] != "artifact_ready"
        }));
        assert_eq!(lock(&runtime.shared.transfers).entries.len(), 0);
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.verify().await;
    }

    #[tokio::test]
    async fn assistant_artifact_finishing_after_workspace_close_is_discarded() {
        let server = MockServer::start().await;
        let bytes = b"solid triangle\nendsolid triangle\n";
        let digest = "7de6f7dd34ca0384c020dc536ba64516cf3daa492a8e4c4c7eecdefed779d233";
        Mock::given(method("GET"))
            .and(path(format!(
                "/assistant/turns/turn-stale-artifact/artifacts/artifact-1/sha256/{digest}"
            )))
            .respond_with(
                ResponseTemplate::new(200)
                    .set_delay(Duration::from_millis(100))
                    .insert_header("content-type", "model/stl")
                    .insert_header("etag", format!("\"sha256-{digest}\""))
                    .insert_header("x-lattice-artifact-generation", "generation-1")
                    .set_body_bytes(bytes),
            )
            .expect(1)
            .mount(&server)
            .await;
        let runtime = test_runtime_v2(&server);
        let epoch = runtime.shared.epochs.propose("workspace").unwrap();
        runtime.shared.epochs.commit("workspace", epoch);
        let context = CommandContext {
            workspace_id: "workspace".into(),
            request_id: "assistant-stale-artifact".into(),
            workspace_epoch: epoch,
            protocol_version: 2,
        };
        let client = LatticeClient::new(server.uri()).unwrap();
        let data = json!({
            "artifact_id":"artifact-1","kind":"stl","media_type":"model/stl",
            "sha256":digest,"size_bytes":bytes.len(),"generation":"generation-1",
            "download_endpoint":format!(
                "assistant/turns/turn-stale-artifact/artifacts/artifact-1/sha256/{digest}"
            )
        });
        let download = stage_assistant_artifact(
            &context,
            "turn-stale-artifact",
            &data,
            &client,
            &runtime.shared,
        );
        tokio::pin!(download);
        tokio::time::sleep(Duration::from_millis(20)).await;
        runtime.shared.epochs.close("workspace");
        assert!(download.await.unwrap_err().contains("stale workspace"));
        assert_eq!(lock(&runtime.shared.transfers).entries.len(), 0);
        runtime.shutdown(Duration::from_secs(2)).unwrap();
        server.verify().await;
    }

    #[tokio::test]
    async fn assistant_v2_start_replay_cancel_and_reconnect_use_goal1_transport() {
        let server = MockServer::start().await;
        let attachment_sha = "2508f58332a50c3fee16cc39d28bd45b17d7c3d65ec32b7ebd024d55b7a1393d";
        let uploaded_attachment = json!({
            "protocol_version":1,"attachment_id":attachment_sha,"sha256":attachment_sha,
            "display_filename":"notes.txt","media_type":"text/plain",
            "size_bytes":16,"kind":"text"
        });
        Mock::given(method("POST"))
            .and(path("/assistant/attachments"))
            .respond_with(ResponseTemplate::new(201).set_body_json(&uploaded_attachment))
            .mount(&server)
            .await;
        let status = json!({"protocol_version":1,"turn_id":"turn-1","status":"in_progress","created_at":"now","updated_at":"now","workspace_id":"workspace","project_id":"project","conversation_id":"conversation","mode":"autopilot","allow_web_search":false,"attachments":[uploaded_attachment],"parent_generation":null,"parent_version":null,"latest_sequence":1,"latest_event_id":"turn-1:00000001"});
        Mock::given(method("POST"))
            .and(path("/assistant/turns"))
            .respond_with(ResponseTemplate::new(200).set_body_json(&status))
            .mount(&server)
            .await;
        Mock::given(method("POST"))
            .and(path("/assistant/turns/turn-1/cancel"))
            .respond_with(ResponseTemplate::new(200).set_body_json(&status))
            .mount(&server)
            .await;
        let sse = "id: turn-1:00000001\nevent: accepted\ndata: {\"protocol_version\":1,\"event_id\":\"turn-1:00000001\",\"turn_id\":\"turn-1\",\"sequence\":1,\"type\":\"accepted\",\"created_at\":\"now\",\"data\":{}}\n\nid: turn-1:00000002\nevent: completed\ndata: {\"protocol_version\":1,\"event_id\":\"turn-1:00000002\",\"turn_id\":\"turn-1\",\"sequence\":2,\"type\":\"completed\",\"created_at\":\"now\",\"data\":{}}\n\n";
        Mock::given(method("GET"))
            .and(path("/assistant/turns/turn-1/events"))
            .respond_with(
                ResponseTemplate::new(200).set_body_raw(sse.as_bytes(), "text/event-stream"),
            )
            .mount(&server)
            .await;
        let runtime = test_runtime_v2(&server);
        let transfer_id = runtime
            .stage_transfer_for_workspace(
                "workspace".into(),
                b"attachment bytes",
                "notes.txt".into(),
            )
            .unwrap();
        send(
            &runtime,
            json!({"version":2,"workspace_id":"workspace","request_id":"assistant-start","type":"assistant_start_turn","payload":{"protocol_version":1,"idempotency_key":"idem-key","workspace_id":"workspace","project_id":"project","conversation_id":"conversation","message":"make a bracket","mode":"autopilot","attachments":[{"transfer_id":transfer_id,"sha256":attachment_sha,"display_filename":"notes.txt","media_type":"text/plain","size_bytes":16,"kind":"text"}],"allow_web_search":false}}),
        );
        let mut observed = Vec::new();
        wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame"
        })
        .await;
        let requests = server.received_requests().await.unwrap();
        let upload_request = requests
            .iter()
            .find(|request| request.url.path() == "/assistant/attachments")
            .expect("attachment upload request");
        assert_eq!(upload_request.body, b"attachment bytes");
        assert_eq!(
            upload_request
                .url
                .query_pairs()
                .find(|(key, _)| key == "filename")
                .map(|(_, value)| value.into_owned())
                .as_deref(),
            Some("notes.txt")
        );
        let start_request = requests
            .iter()
            .find(|request| request.url.path() == "/assistant/turns")
            .expect("start request");
        assert_eq!(
            serde_json::from_slice::<Value>(&start_request.body).unwrap(),
            json!({"protocol_version":1,"idempotency_key":"idem-key","workspace_id":"workspace","project_id":"project","conversation_id":"conversation","message":"make a bracket","mode":"autopilot","attachments":[{"attachment_id":attachment_sha,"sha256":attachment_sha,"display_filename":"notes.txt","media_type":"text/plain","size_bytes":16,"kind":"text"}],"allow_web_search":false,"parent_generation":null,"parent_version":null})
        );
        send(
            &runtime,
            json!({"version":2,"workspace_id":"workspace","request_id":"assistant-reconnect","type":"assistant_reconnect_turn","payload":{"turn_id":"turn-1","after_sequence":1}}),
        );
        wait_for_event(&runtime, &mut observed, |event| {
            event["type"] == "assistant_frame" && event["payload"]["frame"]["sequence"] == 2
        })
        .await;
        send(
            &runtime,
            json!({"version":2,"workspace_id":"workspace","request_id":"assistant-cancel","type":"assistant_cancel_turn","payload":{"turn_id":"turn-1"}}),
        );
        runtime.shutdown(Duration::from_secs(2)).unwrap();
    }
}
