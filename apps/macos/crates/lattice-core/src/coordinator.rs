use std::{
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex,
    },
    time::Duration,
};

use serde_json::{Map, Value};
use thiserror::Error;
use tokio::{sync::mpsc, task::JoinHandle};

use crate::{
    client::{ClientError, LatticeClient},
    models::{
        ArtifactList, ChecksResponse, Edit, InputArtifact, PartsResponse, RunRecord,
        RunStatusResponse, TemplateFamily, UniversalProjectDocument,
    },
};

#[derive(Clone, Debug)]
pub struct CoordinatorConfig {
    pub poll_interval: Duration,
    pub max_transient_get_retries: u32,
}

impl Default for CoordinatorConfig {
    fn default() -> Self {
        Self {
            poll_interval: Duration::from_secs(1),
            max_transient_get_retries: 3,
        }
    }
}

/// An explicit action initiated by the person using the app.
///
/// Constructing a coordinator performs no work. A generation POST occurs only
/// when this command is handed to [`RunCoordinator::submit`].
#[derive(Clone, Debug, PartialEq)]
pub enum SubmissionCommand {
    General {
        text: String,
        params: Map<String, Value>,
        input_artifacts: Vec<InputArtifact>,
    },
    Template {
        family: TemplateFamily,
        text: String,
        params: Map<String, Value>,
        input_artifacts: Vec<InputArtifact>,
    },
    Iterate {
        parent_run_id: String,
        parent_generation: Option<String>,
        edits: Vec<Edit>,
    },
    IterateOnHistoryBranch {
        parent_run_id: String,
        parent_generation: Option<String>,
        history_branch: String,
        edits: Vec<Edit>,
    },
}

#[derive(Clone, Debug, PartialEq)]
pub struct FinishedRun {
    pub status: RunStatusResponse,
    pub run: RunRecord,
    pub artifacts: Result<ArtifactList, ClientError>,
    pub parts: Result<PartsResponse, ClientError>,
    pub checks: Result<ChecksResponse, ClientError>,
    pub report: Result<String, ClientError>,
    pub universal: Result<UniversalProjectDocument, ClientError>,
    pub release_authority: Result<crate::VerifiedReleaseAuthorityProjection, ClientError>,
    pub competency_authority: Result<crate::VerifiedCompetencyAuthorityProjection, ClientError>,
}

#[derive(Clone, Debug, Error, PartialEq)]
pub enum CoordinatorError {
    #[error(transparent)]
    Client(#[from] ClientError),
    #[error("server run entered error state: {status:?}")]
    RunFailed { status: Box<RunStatusResponse> },
}

#[derive(Clone, Debug, PartialEq)]
pub enum CoordinatorEvent {
    Connecting,
    Submitted {
        run_id: String,
    },
    Reconnected {
        run_id: String,
    },
    Status {
        status: Box<RunStatusResponse>,
    },
    TransientRetry {
        run_id: String,
        attempt: u32,
        error: ClientError,
    },
    Finished {
        result: Box<FinishedRun>,
    },
    PollingCancelled {
        run_id: String,
    },
    Failed {
        run_id: Option<String>,
        error: CoordinatorError,
    },
}

#[derive(Debug)]
struct CancellationState {
    cancelled: AtomicBool,
    notify: tokio::sync::Notify,
}

/// Cancels only local status polling. It never claims to cancel the API job.
#[derive(Clone, Debug)]
pub struct PollCancellation(Arc<CancellationState>);

impl PollCancellation {
    fn new() -> Self {
        Self(Arc::new(CancellationState {
            cancelled: AtomicBool::new(false),
            notify: tokio::sync::Notify::new(),
        }))
    }

    pub fn cancel(&self) {
        if !self.0.cancelled.swap(true, Ordering::AcqRel) {
            self.0.notify.notify_waiters();
        }
    }

    pub fn is_cancelled(&self) -> bool {
        self.0.cancelled.load(Ordering::Acquire)
    }

    pub async fn cancelled(&self) {
        loop {
            if self.is_cancelled() {
                return;
            }
            let notified = self.0.notify.notified();
            if self.is_cancelled() {
                return;
            }
            notified.await;
        }
    }
}

pub struct RunHandle {
    events: mpsc::UnboundedReceiver<CoordinatorEvent>,
    cancellation: PollCancellation,
    run_id: Arc<Mutex<Option<String>>>,
    task: Option<JoinHandle<()>>,
}

impl RunHandle {
    pub async fn next_event(&mut self) -> Option<CoordinatorEvent> {
        self.events.recv().await
    }

    pub fn cancel_polling(&self) {
        self.cancellation.cancel();
    }

    pub fn cancellation(&self) -> PollCancellation {
        self.cancellation.clone()
    }

    /// The accepted server run ID, retained even after local cancellation.
    pub fn run_id(&self) -> Option<String> {
        lock_run_id(&self.run_id).clone()
    }

    pub async fn wait(mut self) -> Result<(), tokio::task::JoinError> {
        if let Some(task) = self.task.take() {
            task.await
        } else {
            Ok(())
        }
    }
}

impl Drop for RunHandle {
    fn drop(&mut self) {
        self.cancellation.cancel();
    }
}

#[derive(Clone, Debug)]
pub struct RunCoordinator {
    client: LatticeClient,
    config: CoordinatorConfig,
}

impl RunCoordinator {
    pub fn new(client: LatticeClient) -> Self {
        Self {
            client,
            config: CoordinatorConfig::default(),
        }
    }

    pub fn with_config(
        client: LatticeClient,
        config: CoordinatorConfig,
    ) -> Result<Self, ClientError> {
        if config.poll_interval.is_zero() {
            return Err(ClientError::InvalidConfiguration(
                "coordinator poll interval must be greater than zero".into(),
            ));
        }
        Ok(Self { client, config })
    }

    /// Submit exactly one POST, then poll the returned run ID.
    pub fn submit(&self, command: SubmissionCommand) -> RunHandle {
        let (events_tx, events_rx) = mpsc::unbounded_channel();
        let cancellation = PollCancellation::new();
        let run_id = Arc::new(Mutex::new(None));
        let task = tokio::spawn(run_submission(
            self.client.clone(),
            self.config.clone(),
            command,
            events_tx,
            cancellation.clone(),
            run_id.clone(),
        ));
        RunHandle {
            events: events_rx,
            cancellation,
            run_id,
            task: Some(task),
        }
    }

    /// Resume authoritative polling for a known run without submitting a POST.
    pub fn reconnect(&self, run_id: impl Into<String>) -> Result<RunHandle, ClientError> {
        let run_id = run_id.into();
        LatticeClient::validate_run_id(&run_id)?;
        let (events_tx, events_rx) = mpsc::unbounded_channel();
        let cancellation = PollCancellation::new();
        let retained_run_id = Arc::new(Mutex::new(Some(run_id.clone())));
        let task = tokio::spawn(run_polling(
            self.client.clone(),
            self.config.clone(),
            run_id,
            None,
            events_tx,
            cancellation.clone(),
        ));
        Ok(RunHandle {
            events: events_rx,
            cancellation,
            run_id: retained_run_id,
            task: Some(task),
        })
    }
}

async fn run_submission(
    client: LatticeClient,
    config: CoordinatorConfig,
    command: SubmissionCommand,
    events: mpsc::UnboundedSender<CoordinatorEvent>,
    cancellation: PollCancellation,
    retained_run_id: Arc<Mutex<Option<String>>>,
) {
    let _ = events.send(CoordinatorEvent::Connecting);
    // A POST is deliberately not cancelled or retried once explicitly sent.
    // This prevents an ambiguous response from creating duplicate server runs.
    let submission = match submit_once(&client, command).await {
        Ok(submission) => submission,
        Err(error) => {
            let _ = events.send(CoordinatorEvent::Failed {
                run_id: None,
                error: error.into(),
            });
            return;
        }
    };
    let run_id = submission.run_id;
    *lock_run_id(&retained_run_id) = Some(run_id.clone());
    let _ = events.send(CoordinatorEvent::Submitted {
        run_id: run_id.clone(),
    });
    run_polling(client, config, run_id, Some(false), events, cancellation).await;
}

async fn submit_once(
    client: &LatticeClient,
    command: SubmissionCommand,
) -> Result<crate::models::RunSubmission, ClientError> {
    match command {
        SubmissionCommand::General {
            text,
            params,
            input_artifacts,
        } => {
            client
                .create_general_run(text, params, input_artifacts)
                .await
        }
        SubmissionCommand::Template {
            family,
            text,
            params,
            input_artifacts,
        } => {
            client
                .create_template_run(family, text, params, input_artifacts)
                .await
        }
        SubmissionCommand::Iterate {
            parent_run_id,
            parent_generation,
            edits,
        } => {
            client
                .iterate(&parent_run_id, parent_generation, edits)
                .await
        }
        SubmissionCommand::IterateOnHistoryBranch {
            parent_run_id,
            parent_generation,
            history_branch,
            edits,
        } => {
            client
                .iterate_on_history_branch(&parent_run_id, parent_generation, history_branch, edits)
                .await
        }
    }
}

async fn run_polling(
    client: LatticeClient,
    config: CoordinatorConfig,
    run_id: String,
    reconnected: Option<bool>,
    events: mpsc::UnboundedSender<CoordinatorEvent>,
    cancellation: PollCancellation,
) {
    if reconnected.is_none() {
        let _ = events.send(CoordinatorEvent::Reconnected {
            run_id: run_id.clone(),
        });
    }
    let mut transient_attempt = 0;
    loop {
        let status_result = tokio::select! {
            _ = cancellation.cancelled() => {
                let _ = events.send(CoordinatorEvent::PollingCancelled { run_id });
                return;
            }
            result = client.status(&run_id) => result,
        };

        match status_result {
            Ok(status) => {
                transient_attempt = 0;
                let _ = events.send(CoordinatorEvent::Status {
                    status: Box::new(status.clone()),
                });
                if status.status.is_finished() {
                    finish_run(client, run_id, status, events).await;
                    return;
                }
                if status.status.is_error() {
                    let _ = events.send(CoordinatorEvent::Failed {
                        run_id: Some(run_id),
                        error: CoordinatorError::RunFailed {
                            status: Box::new(status),
                        },
                    });
                    return;
                }
            }
            Err(error)
                if error.is_transient_get()
                    && transient_attempt < config.max_transient_get_retries =>
            {
                transient_attempt += 1;
                let _ = events.send(CoordinatorEvent::TransientRetry {
                    run_id: run_id.clone(),
                    attempt: transient_attempt,
                    error,
                });
            }
            Err(error) => {
                let _ = events.send(CoordinatorEvent::Failed {
                    run_id: Some(run_id),
                    error: error.into(),
                });
                return;
            }
        }

        tokio::select! {
            _ = cancellation.cancelled() => {
                let _ = events.send(CoordinatorEvent::PollingCancelled { run_id });
                return;
            }
            _ = tokio::time::sleep(config.poll_interval) => {}
        }
    }
}

async fn finish_run(
    client: LatticeClient,
    run_id: String,
    status: RunStatusResponse,
    events: mpsc::UnboundedSender<CoordinatorEvent>,
) {
    let run = match client.run(&run_id).await {
        Ok(run) => run,
        Err(error) => {
            let _ = events.send(CoordinatorEvent::Failed {
                run_id: Some(run_id),
                error: error.into(),
            });
            return;
        }
    };
    let (artifacts, parts, checks, report, universal, release_authority, competency_authority) = tokio::join!(
        client.artifacts(&run_id),
        client.parts(&run_id),
        client.checks(&run_id),
        client.report(&run_id),
        client.universal_project(&run_id),
        client.verified_release_authority_for_run(&run),
        client.verified_competency_authority_for_run(&run),
    );
    let _ = events.send(CoordinatorEvent::Finished {
        result: Box::new(FinishedRun {
            status,
            run,
            artifacts,
            parts,
            checks,
            report,
            universal,
            release_authority,
            competency_authority,
        }),
    });
}

fn lock_run_id(run_id: &Arc<Mutex<Option<String>>>) -> std::sync::MutexGuard<'_, Option<String>> {
    run_id
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[allow(dead_code)]
fn _assert_coordinator_values_are_send() {
    fn assert_send<T: Send>() {}
    assert_send::<SubmissionCommand>();
    assert_send::<CoordinatorEvent>();
    assert_send::<FinishedRun>();
}
