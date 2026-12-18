use std::{
    collections::VecDeque,
    future::Future,
    io::{self, BufRead, BufReader, Read},
    path::{Path, PathBuf},
    pin::Pin,
    process::{Child, Command, ExitStatus, Stdio},
    sync::{Arc, Mutex},
    thread::{self, JoinHandle},
    time::Duration,
};

#[cfg(unix)]
use std::os::unix::process::CommandExt;
#[cfg(windows)]
use std::os::windows::{
    io::{AsRawHandle, FromRawHandle, OwnedHandle},
    process::CommandExt,
};

#[cfg(windows)]
use windows_sys::Win32::{
    Foundation::{HANDLE, INVALID_HANDLE_VALUE},
    System::{
        Diagnostics::ToolHelp::{
            CreateToolhelp32Snapshot, Thread32First, Thread32Next, TH32CS_SNAPTHREAD, THREADENTRY32,
        },
        JobObjects::{
            AssignProcessToJobObject, CreateJobObjectW, JobObjectExtendedLimitInformation,
            SetInformationJobObject, TerminateJobObject, JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
            JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
        },
        Threading::{OpenThread, ResumeThread, CREATE_SUSPENDED, THREAD_SUSPEND_RESUME},
    },
};

use reqwest::Url;
use thiserror::Error;
use tokio::time::Instant;

use crate::{ClientError, HealthResponse, LatticeClient};

#[derive(Clone, Debug)]
pub struct BackendConfig {
    pub startup_timeout: Duration,
    pub health_poll_interval: Duration,
    pub repository_search_start: Option<PathBuf>,
    pub log_line_capacity: usize,
}

impl Default for BackendConfig {
    fn default() -> Self {
        Self {
            startup_timeout: Duration::from_secs(30),
            health_poll_interval: Duration::from_millis(200),
            repository_search_start: None,
            log_line_capacity: 200,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BackendOwnership {
    None,
    External,
    Owned { pid: u32 },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BackendStart {
    ConnectedExisting,
    AlreadyOwned { pid: u32 },
    StartedOwned { pid: u32 },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BackendLogStream {
    Stdout,
    Stderr,
    Manager,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BackendLogLine {
    pub stream: BackendLogStream,
    pub message: String,
}

#[derive(Clone, Debug, Error, PartialEq)]
pub enum BackendError {
    #[error(transparent)]
    Client(#[from] ClientError),
    #[error("invalid backend configuration: {0}")]
    InvalidConfiguration(String),
    #[error("the configured endpoint cannot be satisfied by the repo-local backend: {0}")]
    UnsupportedSpawnEndpoint(String),
    #[error("could not discover a Lattice repository root from the configured search locations")]
    RepositoryRootNotFound,
    #[error("failed to spawn the repo-local backend: {0}")]
    Spawn(String),
    #[error("owned backend process {action} failed: {message}")]
    Process {
        action: &'static str,
        message: String,
    },
    #[error("an existing endpoint responded but was not healthy: {0}")]
    ExistingEndpointUnhealthy(ClientError),
    #[error("backend health endpoint returned unexpected status {0:?}")]
    UnexpectedHealthStatus(String),
    #[error("owned backend exited before it became healthy (code {code:?})")]
    ExitedBeforeHealthy {
        code: Option<i32>,
        diagnostics: Vec<BackendLogLine>,
    },
    #[error("owned backend did not become healthy before {timeout:?}")]
    StartupTimeout {
        timeout: Duration,
        last_error: Option<String>,
        diagnostics: Vec<BackendLogLine>,
    },
    #[error("owned backend is still running but its health check failed: {0}")]
    OwnedBackendUnhealthy(ClientError),
}

#[derive(Clone)]
struct LogBuffer {
    capacity: usize,
    lines: Arc<Mutex<VecDeque<BackendLogLine>>>,
}

impl LogBuffer {
    fn new(capacity: usize) -> Self {
        Self {
            capacity,
            lines: Arc::new(Mutex::new(VecDeque::with_capacity(capacity))),
        }
    }

    fn push(&self, stream: BackendLogStream, raw: &str) {
        let message = sanitize_log_line(raw);
        let mut lines = self
            .lines
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner());
        if lines.len() == self.capacity {
            lines.pop_front();
        }
        lines.push_back(BackendLogLine { stream, message });
    }

    fn snapshot(&self) -> Vec<BackendLogLine> {
        self.lines
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .iter()
            .cloned()
            .collect()
    }
}

type HealthFuture<'a> =
    Pin<Box<dyn Future<Output = Result<HealthResponse, ClientError>> + Send + 'a>>;

trait HealthProbe: Send + Sync {
    fn base_url(&self) -> &Url;
    fn health(&self) -> HealthFuture<'_>;
}

impl HealthProbe for LatticeClient {
    fn base_url(&self) -> &Url {
        self.base_url()
    }

    fn health(&self) -> HealthFuture<'_> {
        Box::pin(LatticeClient::health(self))
    }
}

trait ManagedProcess: Send {
    fn id(&self) -> u32;
    fn try_wait(&mut self) -> io::Result<Option<ExitStatus>>;
    fn terminate_and_reap(&mut self) -> io::Result<ExitStatus>;
}

trait ProcessSpawner: Send + Sync {
    fn spawn(&self, repository_root: &Path, logs: LogBuffer)
        -> io::Result<Box<dyn ManagedProcess>>;

    #[cfg(test)]
    fn is_test_double(&self) -> bool {
        false
    }
}

#[derive(Debug, Default)]
struct UvProcessSpawner;

impl ProcessSpawner for UvProcessSpawner {
    fn spawn(
        &self,
        repository_root: &Path,
        logs: LogBuffer,
    ) -> io::Result<Box<dyn ManagedProcess>> {
        let mut command = Command::new("uv");
        command
            .current_dir(repository_root)
            .args(["run", "--package", "lattice-api", "lattice-api"])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        spawn_managed_command(command, logs)
    }
}

fn spawn_managed_command(
    mut command: Command,
    logs: LogBuffer,
) -> io::Result<Box<dyn ManagedProcess>> {
    // Give the wrapper and every backend descendant an app-owned process tree. Killing only
    // the `uv` wrapper can otherwise leave uvicorn alive with these log pipes open forever.
    #[cfg(unix)]
    command.process_group(0);
    #[cfg(windows)]
    command.creation_flags(CREATE_SUSPENDED);
    #[cfg(windows)]
    let windows_job = WindowsJob::new()?;
    // Command inherits the caller's environment. In particular, this code
    // neither serializes it nor sets ZAI_API_KEY/LATTICE_DEV_UNCONTAINED.
    let mut child = command.spawn()?;
    #[cfg(unix)]
    let process_group_id = match libc::pid_t::try_from(child.id()) {
        Ok(process_group_id) => process_group_id,
        Err(_) => {
            let _ = child.kill();
            let _ = child.wait();
            return Err(io::Error::other(
                "backend process identifier does not fit the platform pid type",
            ));
        }
    };
    #[cfg(windows)]
    {
        let guard = SuspendedChildGuard::new(child);
        windows_job.assign(guard.child())?;
        resume_process_threads(guard.child().id())?;
        child = guard.disarm();
    }
    let mut readers = Vec::new();
    if let Some(stdout) = child.stdout.take() {
        readers.push(spawn_log_reader(
            stdout,
            BackendLogStream::Stdout,
            logs.clone(),
        ));
    }
    if let Some(stderr) = child.stderr.take() {
        readers.push(spawn_log_reader(stderr, BackendLogStream::Stderr, logs));
    }
    Ok(Box::new(RealManagedProcess {
        child: Some(child),
        readers,
        #[cfg(unix)]
        process_group_id,
        #[cfg(windows)]
        windows_job: Some(windows_job),
    }))
}

struct RealManagedProcess {
    child: Option<Child>,
    readers: Vec<JoinHandle<()>>,
    #[cfg(unix)]
    process_group_id: libc::pid_t,
    #[cfg(windows)]
    windows_job: Option<WindowsJob>,
}

impl RealManagedProcess {
    fn join_readers(&mut self) {
        for reader in self.readers.drain(..) {
            let _ = reader.join();
        }
    }
}

impl ManagedProcess for RealManagedProcess {
    fn id(&self) -> u32 {
        self.child.as_ref().map_or(0, Child::id)
    }

    fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> {
        let status = match self.child.as_mut() {
            Some(child) => child.try_wait()?,
            None => return Err(io::Error::other("backend child was already reaped")),
        };
        if status.is_some() {
            #[cfg(unix)]
            terminate_process_group(self.process_group_id)?;
            #[cfg(windows)]
            let terminate_result = self.terminate_windows_job();
            self.child.take();
            self.join_readers();
            #[cfg(windows)]
            terminate_result?;
        }
        Ok(status)
    }

    fn terminate_and_reap(&mut self) -> io::Result<ExitStatus> {
        let Some(child) = self.child.as_mut() else {
            return Err(io::Error::other("backend child was already reaped"));
        };
        let status = child.try_wait()?;
        if let Some(status) = status {
            #[cfg(unix)]
            terminate_process_group(self.process_group_id)?;
            #[cfg(windows)]
            let terminate_result = self.terminate_windows_job();
            self.child.take();
            self.join_readers();
            #[cfg(windows)]
            terminate_result?;
            return Ok(status);
        }
        #[cfg(unix)]
        let kill_result = terminate_process_group(self.process_group_id);
        #[cfg(windows)]
        let kill_result = self.terminate_windows_job();
        #[cfg(not(any(unix, windows)))]
        let kill_result = self.child.as_mut().expect("checked child").kill();
        let wait_result = self.child.as_mut().expect("checked child").wait();
        self.child.take();
        self.join_readers();
        match (kill_result, wait_result) {
            (_, Ok(status)) => Ok(status),
            (Err(kill_error), Err(wait_error)) => Err(io::Error::new(
                wait_error.kind(),
                format!("kill failed ({kill_error}); wait failed ({wait_error})"),
            )),
            (Ok(()), Err(wait_error)) => Err(wait_error),
        }
    }
}

#[cfg(windows)]
impl RealManagedProcess {
    fn terminate_windows_job(&mut self) -> io::Result<()> {
        let job = self
            .windows_job
            .take()
            .ok_or_else(|| io::Error::other("backend Job Object was already closed"))?;
        let result = job.terminate();
        // Closing the last handle is an independent kill-on-close backstop if explicit
        // termination failed, and also guarantees teardown if the app itself exits abruptly.
        drop(job);
        result
    }
}

#[cfg(unix)]
fn terminate_process_group(process_group_id: libc::pid_t) -> io::Result<()> {
    // SAFETY: `process_group_id` is the ID of the child placed into a new process group by this
    // spawner. A negative signal target is not used; `killpg` is passed the positive group ID.
    if unsafe { libc::killpg(process_group_id, libc::SIGKILL) } == 0 {
        return Ok(());
    }
    let error = io::Error::last_os_error();
    if error.raw_os_error() == Some(libc::ESRCH) {
        Ok(())
    } else {
        Err(error)
    }
}

#[cfg(windows)]
struct WindowsJob {
    handle: OwnedHandle,
}

#[cfg(windows)]
impl WindowsJob {
    fn new() -> io::Result<Self> {
        // SAFETY: null attributes and name request a private, non-inheritable Job Object.
        let raw_handle = unsafe { CreateJobObjectW(std::ptr::null(), std::ptr::null()) };
        if raw_handle.is_null() {
            return Err(io::Error::last_os_error());
        }
        // SAFETY: CreateJobObjectW returned a new owned handle, checked non-null above.
        let job = Self {
            handle: unsafe { OwnedHandle::from_raw_handle(raw_handle.cast()) },
        };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        // SAFETY: the handle is live and `limits` exactly matches the selected information class.
        let configured = unsafe {
            SetInformationJobObject(
                job.raw_handle(),
                JobObjectExtendedLimitInformation,
                std::ptr::from_ref(&limits).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        };
        if configured == 0 {
            return Err(io::Error::last_os_error());
        }
        Ok(job)
    }

    fn raw_handle(&self) -> HANDLE {
        self.handle.as_raw_handle().cast()
    }

    fn assign(&self, child: &Child) -> io::Result<()> {
        // SAFETY: both handles remain live for this call. The Job handle is non-inheritable.
        let assigned =
            unsafe { AssignProcessToJobObject(self.raw_handle(), child.as_raw_handle().cast()) };
        if assigned == 0 {
            Err(io::Error::last_os_error())
        } else {
            Ok(())
        }
    }

    fn terminate(&self) -> io::Result<()> {
        // SAFETY: this object exclusively owns a live Job handle.
        if unsafe { TerminateJobObject(self.raw_handle(), 1) } == 0 {
            Err(io::Error::last_os_error())
        } else {
            Ok(())
        }
    }
}

#[cfg(windows)]
struct SuspendedChildGuard {
    child: Option<Child>,
}

#[cfg(windows)]
impl SuspendedChildGuard {
    fn new(child: Child) -> Self {
        Self { child: Some(child) }
    }

    fn child(&self) -> &Child {
        self.child.as_ref().expect("suspended child guard is armed")
    }

    fn disarm(mut self) -> Child {
        self.child.take().expect("suspended child guard is armed")
    }
}

#[cfg(windows)]
impl Drop for SuspendedChildGuard {
    fn drop(&mut self) {
        if let Some(mut child) = self.child.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

#[cfg(windows)]
fn resume_process_threads(pid: u32) -> io::Result<()> {
    // SAFETY: a thread snapshot ignores its pid argument and returns an owned handle.
    let raw_snapshot = unsafe { CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0) };
    if raw_snapshot == INVALID_HANDLE_VALUE {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: the successful snapshot call returned a new owned handle.
    let snapshot = unsafe { OwnedHandle::from_raw_handle(raw_snapshot.cast()) };
    let mut entry = THREADENTRY32 {
        dwSize: std::mem::size_of::<THREADENTRY32>() as u32,
        ..THREADENTRY32::default()
    };
    // SAFETY: `snapshot` is live and `entry.dwSize` identifies the full structure.
    let mut has_entry = unsafe { Thread32First(snapshot.as_raw_handle().cast(), &mut entry) };
    let mut resumed = 0;
    let mut last_error = None;
    while has_entry != 0 {
        if entry.th32OwnerProcessID == pid {
            match resume_thread(entry.th32ThreadID) {
                Ok(()) => resumed += 1,
                Err(error) => last_error = Some(error),
            }
        }
        // SAFETY: same live snapshot and initialized entry as above.
        has_entry = unsafe { Thread32Next(snapshot.as_raw_handle().cast(), &mut entry) };
    }
    if resumed == 0 {
        Err(last_error.unwrap_or_else(|| {
            io::Error::other("no thread found to resume the contained backend process")
        }))
    } else {
        Ok(())
    }
}

#[cfg(windows)]
fn resume_thread(thread_id: u32) -> io::Result<()> {
    // SAFETY: opens one thread by its snapshot-provided identifier.
    let raw_thread = unsafe { OpenThread(THREAD_SUSPEND_RESUME, 0, thread_id) };
    if raw_thread.is_null() {
        return Err(io::Error::last_os_error());
    }
    // SAFETY: OpenThread returned a new owned handle, checked non-null above.
    let thread = unsafe { OwnedHandle::from_raw_handle(raw_thread.cast()) };
    // SAFETY: the handle grants THREAD_SUSPEND_RESUME. CREATE_SUSPENDED contributes one count.
    if unsafe { ResumeThread(thread.as_raw_handle().cast()) } == u32::MAX {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

impl Drop for RealManagedProcess {
    fn drop(&mut self) {
        if self.child.is_some() {
            let _ = self.terminate_and_reap();
        }
    }
}

/// Owns only a backend process created by this instance.
pub struct BackendManager {
    probe: Arc<dyn HealthProbe>,
    config: BackendConfig,
    ownership: BackendOwnership,
    process: Option<Box<dyn ManagedProcess>>,
    logs: LogBuffer,
    spawner: Arc<dyn ProcessSpawner>,
}

impl std::fmt::Debug for BackendManager {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("BackendManager")
            .field("base_url", self.probe.base_url())
            .field("config", &self.config)
            .field("ownership", &self.ownership)
            .finish_non_exhaustive()
    }
}

impl BackendManager {
    pub fn new(client: LatticeClient) -> Self {
        Self::with_config(client, BackendConfig::default())
            .expect("default backend configuration must be valid")
    }

    pub fn with_config(client: LatticeClient, config: BackendConfig) -> Result<Self, BackendError> {
        Self::with_components(Arc::new(client), config, Arc::new(UvProcessSpawner))
    }

    fn with_components(
        probe: Arc<dyn HealthProbe>,
        config: BackendConfig,
        spawner: Arc<dyn ProcessSpawner>,
    ) -> Result<Self, BackendError> {
        validate_config(&config)?;
        Ok(Self {
            probe,
            logs: LogBuffer::new(config.log_line_capacity),
            config,
            ownership: BackendOwnership::None,
            process: None,
            spawner,
        })
    }

    pub fn ownership(&self) -> BackendOwnership {
        self.ownership
    }

    pub fn logs(&self) -> Vec<BackendLogLine> {
        self.logs.snapshot()
    }

    pub async fn health(&self) -> Result<HealthResponse, BackendError> {
        let health = self.probe.health().await?;
        require_ok_status(health)
    }

    pub async fn start_if_needed(&mut self) -> Result<BackendStart, BackendError> {
        if self.process.is_some() {
            let status = self
                .process
                .as_mut()
                .expect("checked owned process")
                .try_wait();
            match status {
                Ok(Some(_)) => {
                    self.process.take();
                    self.ownership = BackendOwnership::None;
                }
                Ok(None) => {
                    let pid = self.process.as_ref().expect("checked owned process").id();
                    return match self.probe.health().await {
                        Ok(health) if health.status == "ok" => {
                            Ok(BackendStart::AlreadyOwned { pid })
                        }
                        Ok(health) => Err(BackendError::UnexpectedHealthStatus(health.status)),
                        Err(error) => Err(BackendError::OwnedBackendUnhealthy(error)),
                    };
                }
                Err(error) => {
                    let status_error = BackendError::Process {
                        action: "status check",
                        message: error.to_string(),
                    };
                    return match self.stop_owned() {
                        Ok(()) => Err(status_error),
                        Err(cleanup_error) => Err(cleanup_error),
                    };
                }
            }
        }

        let initial_error = match self.probe.health().await {
            Ok(health) if health.status == "ok" => {
                self.ownership = BackendOwnership::External;
                return Ok(BackendStart::ConnectedExisting);
            }
            Ok(health) => return Err(BackendError::UnexpectedHealthStatus(health.status)),
            Err(error) if error.is_connect_failure() => error.to_string(),
            Err(error) => return Err(BackendError::ExistingEndpointUnhealthy(error)),
        };

        validate_spawn_endpoint(self.probe.base_url())?;
        let repository_root =
            discover_repository_root(self.config.repository_search_start.as_deref())
                .ok_or(BackendError::RepositoryRootNotFound)?;
        let process = self
            .spawner
            .spawn(&repository_root, self.logs.clone())
            .map_err(|error| BackendError::Spawn(error.to_string()))?;
        let pid = process.id();
        self.process = Some(process);
        self.ownership = BackendOwnership::Owned { pid };

        let deadline = Instant::now() + self.config.startup_timeout;
        let mut last_error = Some(initial_error);
        loop {
            let exited = self
                .process
                .as_mut()
                .expect("owned process exists during startup")
                .try_wait();
            let exited = match exited {
                Ok(exited) => exited,
                Err(error) => {
                    let status_error = BackendError::Process {
                        action: "startup status check",
                        message: error.to_string(),
                    };
                    return match self.stop_owned() {
                        Ok(()) => Err(status_error),
                        Err(cleanup_error) => Err(cleanup_error),
                    };
                }
            };
            if let Some(status) = exited {
                self.process.take();
                self.ownership = BackendOwnership::None;
                return Err(BackendError::ExitedBeforeHealthy {
                    code: status.code(),
                    diagnostics: self.logs.snapshot(),
                });
            }
            if Instant::now() >= deadline {
                let diagnostics = self.logs.snapshot();
                self.stop_owned()?;
                return Err(BackendError::StartupTimeout {
                    timeout: self.config.startup_timeout,
                    last_error,
                    diagnostics,
                });
            }
            match self.probe.health().await {
                Ok(health) if health.status == "ok" => {
                    return Ok(BackendStart::StartedOwned { pid });
                }
                Ok(health) => {
                    last_error = Some(format!("health returned status {:?}", health.status));
                }
                Err(error) => last_error = Some(error.to_string()),
            }
            tokio::time::sleep(self.config.health_poll_interval).await;
        }
    }

    /// Stop and reap only the child created by this manager. Repeated calls are safe.
    pub fn stop(&mut self) -> Result<(), BackendError> {
        self.stop_owned()
    }

    fn stop_owned(&mut self) -> Result<(), BackendError> {
        let Some(mut process) = self.process.take() else {
            return Ok(());
        };
        let result = process.terminate_and_reap();
        self.ownership = BackendOwnership::None;
        result.map(|_| ()).map_err(|error| BackendError::Process {
            action: "termination/reap",
            message: error.to_string(),
        })
    }
}

impl Drop for BackendManager {
    fn drop(&mut self) {
        let _ = self.stop_owned();
    }
}

fn validate_config(config: &BackendConfig) -> Result<(), BackendError> {
    if config.startup_timeout.is_zero() || config.health_poll_interval.is_zero() {
        return Err(BackendError::InvalidConfiguration(
            "startup timeout and health poll interval must be greater than zero".into(),
        ));
    }
    if config.log_line_capacity == 0 {
        return Err(BackendError::InvalidConfiguration(
            "log line capacity must be greater than zero".into(),
        ));
    }
    Ok(())
}

fn require_ok_status(health: HealthResponse) -> Result<HealthResponse, BackendError> {
    if health.status == "ok" {
        Ok(health)
    } else {
        Err(BackendError::UnexpectedHealthStatus(health.status))
    }
}

fn validate_spawn_endpoint(base_url: &Url) -> Result<(), BackendError> {
    let host = base_url.host_str().unwrap_or_default();
    let supported_host = matches!(host, "127.0.0.1" | "localhost");
    let supported_port = base_url.port_or_known_default() == Some(8000);
    let supported_path = base_url.path() == "/";
    if base_url.scheme() == "http" && supported_host && supported_port && supported_path {
        Ok(())
    } else {
        Err(BackendError::UnsupportedSpawnEndpoint(
            "automatic start requires http://127.0.0.1:8000 (localhost is also accepted)".into(),
        ))
    }
}

fn discover_repository_root(configured_start: Option<&Path>) -> Option<PathBuf> {
    let mut starts = Vec::new();
    if let Some(start) = configured_start {
        starts.push(start.to_path_buf());
    } else {
        if let Ok(current_dir) = std::env::current_dir() {
            starts.push(current_dir);
        }
        if let Ok(executable) = std::env::current_exe() {
            if let Some(parent) = executable.parent() {
                starts.push(parent.to_path_buf());
            }
        }
    }
    for start in starts {
        let directory = if start.is_file() {
            start.parent().unwrap_or(&start)
        } else {
            start.as_path()
        };
        for candidate in directory.ancestors() {
            if candidate.join("pyproject.toml").is_file()
                && candidate.join("apps/api/api/main.py").is_file()
            {
                return Some(candidate.to_path_buf());
            }
        }
    }
    None
}

fn spawn_log_reader<R: Read + Send + 'static>(
    reader: R,
    stream: BackendLogStream,
    logs: LogBuffer,
) -> JoinHandle<()> {
    thread::spawn(move || {
        for line in BufReader::new(reader).lines() {
            match line {
                Ok(line) => logs.push(stream, &line),
                Err(_) => {
                    logs.push(BackendLogStream::Manager, "backend log reader stopped");
                    break;
                }
            }
        }
    })
}

fn sanitize_log_line(raw: &str) -> String {
    let normalized = raw.to_ascii_lowercase();
    let sensitive = [
        "zai_api_key",
        "api-key",
        "api_key",
        "authorization",
        "bearer ",
        "access_token",
        "secret",
        "credential",
    ]
    .iter()
    .any(|marker| normalized.contains(marker));
    if sensitive {
        return "[redacted potentially sensitive backend output]".into();
    }
    const MAX_CHARS: usize = 2_048;
    let mut chars = raw.chars();
    let mut output: String = chars.by_ref().take(MAX_CHARS).collect();
    if chars.next().is_some() {
        output.push_str("…[truncated]");
    }
    output
}

#[cfg(test)]
mod tests {
    use std::{
        collections::{BTreeMap, VecDeque},
        fs,
        sync::{Arc, Mutex},
        time::Duration,
    };

    use reqwest::Url;
    use tempfile::TempDir;

    use super::*;
    use crate::TransportKind;

    #[derive(Clone)]
    struct SequenceProbe {
        url: Url,
        responses: Arc<Mutex<VecDeque<Result<HealthResponse, ClientError>>>>,
        fallback: Result<HealthResponse, ClientError>,
    }

    impl HealthProbe for SequenceProbe {
        fn base_url(&self) -> &Url {
            &self.url
        }

        fn health(&self) -> HealthFuture<'_> {
            let response = self
                .responses
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner())
                .pop_front()
                .unwrap_or_else(|| self.fallback.clone());
            Box::pin(async move { response })
        }
    }

    #[derive(Default)]
    struct ProcessState {
        spawn_count: usize,
        terminate_count: usize,
        reap_count: usize,
        running: bool,
    }

    struct FakeProcess {
        state: Arc<Mutex<ProcessState>>,
        pid: u32,
    }

    impl ManagedProcess for FakeProcess {
        fn id(&self) -> u32 {
            self.pid
        }

        fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> {
            Ok(None)
        }

        fn terminate_and_reap(&mut self) -> io::Result<ExitStatus> {
            let mut state = self
                .state
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            if state.running {
                state.terminate_count += 1;
                state.reap_count += 1;
                state.running = false;
            }
            success_exit_status()
        }
    }

    struct FakeSpawner {
        state: Arc<Mutex<ProcessState>>,
    }

    impl ProcessSpawner for FakeSpawner {
        fn spawn(
            &self,
            _repository_root: &Path,
            _logs: LogBuffer,
        ) -> io::Result<Box<dyn ManagedProcess>> {
            let mut state = self
                .state
                .lock()
                .unwrap_or_else(|poisoned| poisoned.into_inner());
            state.spawn_count += 1;
            state.running = true;
            drop(state);
            Ok(Box::new(FakeProcess {
                state: self.state.clone(),
                pid: 4242,
            }))
        }

        fn is_test_double(&self) -> bool {
            true
        }
    }

    fn success_exit_status() -> io::Result<ExitStatus> {
        #[cfg(unix)]
        {
            use std::os::unix::process::ExitStatusExt;
            Ok(ExitStatus::from_raw(0))
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::ExitStatusExt;
            Ok(ExitStatus::from_raw(0))
        }
        #[cfg(not(any(unix, windows)))]
        {
            Err(io::Error::other(
                "test requires platform exit status construction support",
            ))
        }
    }

    fn healthy() -> Result<HealthResponse, ClientError> {
        Ok(HealthResponse {
            status: "ok".into(),
            extra: BTreeMap::new(),
        })
    }

    fn missing() -> Result<HealthResponse, ClientError> {
        Err(ClientError::Transport {
            kind: TransportKind::Connect,
            method: "GET".into(),
            path: "/health".into(),
            message: "connection unavailable".into(),
        })
    }

    fn unhealthy() -> Result<HealthResponse, ClientError> {
        Ok(HealthResponse {
            status: "degraded".into(),
            extra: BTreeMap::new(),
        })
    }

    fn repository_fixture() -> TempDir {
        let root = tempfile::tempdir().expect("temp repo");
        fs::write(
            root.path().join("pyproject.toml"),
            "[project]\nname='test'\n",
        )
        .expect("pyproject");
        fs::create_dir_all(root.path().join("apps/api/api")).expect("api dirs");
        fs::write(root.path().join("apps/api/api/main.py"), "app = object()\n").expect("api main");
        root
    }

    fn manager(
        responses: Vec<Result<HealthResponse, ClientError>>,
        fallback: Result<HealthResponse, ClientError>,
        state: Arc<Mutex<ProcessState>>,
        root: &TempDir,
    ) -> BackendManager {
        let probe = SequenceProbe {
            url: Url::parse("http://127.0.0.1:8000/").expect("url"),
            responses: Arc::new(Mutex::new(responses.into())),
            fallback,
        };
        BackendManager::with_components(
            Arc::new(probe),
            BackendConfig {
                startup_timeout: Duration::from_millis(30),
                health_poll_interval: Duration::from_millis(1),
                repository_search_start: Some(root.path().to_path_buf()),
                log_line_capacity: 10,
            },
            Arc::new(FakeSpawner {
                state: state.clone(),
            }),
        )
        .expect("manager")
    }

    #[tokio::test]
    async fn healthy_existing_server_is_never_spawned_or_killed() {
        let root = repository_fixture();
        let state = Arc::new(Mutex::new(ProcessState::default()));
        let mut manager = manager(vec![healthy()], healthy(), state.clone(), &root);
        assert_eq!(
            manager.start_if_needed().await.expect("connect"),
            BackendStart::ConnectedExisting
        );
        assert_eq!(manager.ownership(), BackendOwnership::External);
        manager.stop().expect("external stop is a no-op");
        let state = state.lock().expect("state");
        assert_eq!(state.spawn_count, 0);
        assert_eq!(state.terminate_count, 0);
        assert_eq!(state.reap_count, 0);
    }

    #[tokio::test]
    async fn dropping_manager_never_terminates_an_external_backend() {
        let root = repository_fixture();
        let state = Arc::new(Mutex::new(ProcessState::default()));
        {
            let mut manager = manager(vec![healthy()], healthy(), state.clone(), &root);
            assert_eq!(
                manager.start_if_needed().await.expect("connect"),
                BackendStart::ConnectedExisting
            );
        }
        let state = state.lock().expect("state");
        assert_eq!(state.spawn_count, 0);
        assert_eq!(state.terminate_count, 0);
        assert_eq!(state.reap_count, 0);
    }

    #[tokio::test]
    async fn responding_but_unhealthy_endpoint_is_not_replaced() {
        let root = repository_fixture();
        let state = Arc::new(Mutex::new(ProcessState::default()));
        let mut manager = manager(vec![unhealthy()], unhealthy(), state.clone(), &root);
        assert_eq!(
            manager.start_if_needed().await.expect_err("not healthy"),
            BackendError::UnexpectedHealthStatus("degraded".into())
        );
        assert_eq!(manager.ownership(), BackendOwnership::None);
        let state = state.lock().expect("state");
        assert_eq!(state.spawn_count, 0);
        assert_eq!(state.terminate_count, 0);
    }

    #[tokio::test]
    async fn owned_child_is_reaped_and_repeated_stop_is_safe() {
        let root = repository_fixture();
        let state = Arc::new(Mutex::new(ProcessState::default()));
        let mut manager = manager(vec![missing(), healthy()], healthy(), state.clone(), &root);
        assert_eq!(
            manager.start_if_needed().await.expect("start"),
            BackendStart::StartedOwned { pid: 4242 }
        );
        assert_eq!(manager.ownership(), BackendOwnership::Owned { pid: 4242 });
        manager.stop().expect("first stop");
        manager.stop().expect("second stop");
        let state = state.lock().expect("state");
        assert_eq!(state.spawn_count, 1);
        assert_eq!(state.terminate_count, 1);
        assert_eq!(state.reap_count, 1);
        assert!(!state.running);
    }

    #[tokio::test]
    async fn dropping_manager_reaps_its_owned_child() {
        let root = repository_fixture();
        let state = Arc::new(Mutex::new(ProcessState::default()));
        {
            let mut manager = manager(vec![missing(), healthy()], healthy(), state.clone(), &root);
            manager.start_if_needed().await.expect("start");
        }
        let state = state.lock().expect("state");
        assert_eq!(state.spawn_count, 1);
        assert_eq!(state.terminate_count, 1);
        assert_eq!(state.reap_count, 1);
        assert!(!state.running);
    }

    #[tokio::test]
    async fn failed_start_terminates_and_reaps_owned_child() {
        let root = repository_fixture();
        let state = Arc::new(Mutex::new(ProcessState::default()));
        let mut manager = manager(vec![missing()], missing(), state.clone(), &root);
        let error = manager
            .start_if_needed()
            .await
            .expect_err("startup timeout");
        assert!(matches!(error, BackendError::StartupTimeout { .. }));
        assert_eq!(manager.ownership(), BackendOwnership::None);
        let state = state.lock().expect("state");
        assert_eq!(state.spawn_count, 1);
        assert_eq!(state.terminate_count, 1);
        assert_eq!(state.reap_count, 1);
        assert!(!state.running);
    }

    #[cfg(unix)]
    #[test]
    fn real_owned_process_group_reaps_descendants_that_hold_log_pipes() {
        use std::os::unix::process::CommandExt as _;

        let logs = LogBuffer::new(10);
        let mut command = Command::new("/bin/sh");
        command
            .args(["-c", "sleep 30 & echo descendant-ready; wait"])
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .process_group(0);
        let mut child = command.spawn().expect("spawn process-group fixture");
        let process_group_id = libc::pid_t::try_from(child.id()).expect("fixture pid fits pid_t");
        let readers = vec![
            spawn_log_reader(
                child.stdout.take().expect("fixture stdout"),
                BackendLogStream::Stdout,
                logs.clone(),
            ),
            spawn_log_reader(
                child.stderr.take().expect("fixture stderr"),
                BackendLogStream::Stderr,
                logs.clone(),
            ),
        ];
        let mut process = RealManagedProcess {
            child: Some(child),
            readers,
            process_group_id,
        };

        let ready_deadline = std::time::Instant::now() + Duration::from_secs(2);
        while !logs
            .snapshot()
            .iter()
            .any(|line| line.message == "descendant-ready")
        {
            assert!(
                std::time::Instant::now() < ready_deadline,
                "fixture descendant did not start"
            );
            std::thread::sleep(Duration::from_millis(10));
        }

        let started = std::time::Instant::now();
        process
            .terminate_and_reap()
            .expect("terminate the entire owned group");
        assert!(
            started.elapsed() < Duration::from_secs(5),
            "descendant-held log pipes delayed process reaping"
        );
    }

    #[cfg(windows)]
    const WINDOWS_JOB_HELPER_ENV: &str = "LATTICE_TEST_WINDOWS_JOB_HELPER";

    fn windows_job_descendant_pid(message: &str) -> Option<u32> {
        const MARKER: &str = "descendant-ready:";
        let (_, suffix) = message.rsplit_once(MARKER)?;
        if suffix.is_empty()
            || suffix.len() > 10
            || !suffix.bytes().all(|byte| byte.is_ascii_digit())
        {
            return None;
        }
        suffix.parse().ok()
    }

    #[test]
    fn windows_job_descendant_marker_accepts_libtest_prefix_only() {
        assert_eq!(
            windows_job_descendant_pid("descendant-ready:8248"),
            Some(8248)
        );
        assert_eq!(
            windows_job_descendant_pid(
                "test backend::tests::windows_job_helper_process ... descendant-ready:8248"
            ),
            Some(8248)
        );
        assert_eq!(
            windows_job_descendant_pid("descendant-ready:8248 extra"),
            None
        );
        assert_eq!(windows_job_descendant_pid("descendant-ready:-1"), None);
    }

    #[cfg(windows)]
    #[test]
    fn windows_job_helper_process() {
        use std::io::Write as _;

        let Some(role) = std::env::var_os(WINDOWS_JOB_HELPER_ENV) else {
            return;
        };
        if role == "descendant" {
            loop {
                std::thread::sleep(Duration::from_secs(30));
            }
        }
        assert_eq!(role, "root");
        let mut descendant = Command::new(std::env::current_exe().expect("test executable"))
            .args([
                "windows_job_helper_process",
                "--nocapture",
                "--test-threads=1",
            ])
            .env(WINDOWS_JOB_HELPER_ENV, "descendant")
            .spawn()
            .expect("spawn fast descendant");
        println!("descendant-ready:{}", descendant.id());
        std::io::stdout().flush().expect("flush helper marker");
        let status = descendant.wait().expect("wait for descendant");
        panic!("descendant unexpectedly exited before its Job Object: {status}");
    }

    #[cfg(windows)]
    #[test]
    fn windows_job_is_kill_on_close_and_reaps_fast_descendant_tree() {
        use std::os::windows::io::{FromRawHandle as _, OwnedHandle};
        use windows_sys::Win32::{
            Foundation::WAIT_OBJECT_0,
            System::{
                JobObjects::{JobObjectExtendedLimitInformation, QueryInformationJobObject},
                Threading::{OpenProcess, WaitForSingleObject, PROCESS_SYNCHRONIZE},
            },
        };

        let job = WindowsJob::new().expect("create Job Object");
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        // SAFETY: both the Job handle and output structure are live and correctly sized.
        let queried = unsafe {
            QueryInformationJobObject(
                job.raw_handle(),
                JobObjectExtendedLimitInformation,
                std::ptr::from_mut(&mut limits).cast(),
                std::mem::size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
                std::ptr::null_mut(),
            )
        };
        assert_ne!(queried, 0, "query Job Object limits");
        assert_ne!(
            limits.BasicLimitInformation.LimitFlags & JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            0,
            "Job Object must kill every member when its last handle closes"
        );
        drop(job);

        let logs = LogBuffer::new(32);
        let mut command = Command::new(std::env::current_exe().expect("test executable"));
        command
            .args([
                "windows_job_helper_process",
                "--nocapture",
                "--test-threads=1",
            ])
            .env(WINDOWS_JOB_HELPER_ENV, "root")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut process = spawn_managed_command(command, logs.clone()).expect("spawn owned tree");

        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        let descendant_pid = loop {
            if let Some(pid) = logs
                .snapshot()
                .iter()
                .find_map(|line| windows_job_descendant_pid(&line.message))
            {
                break pid;
            }
            assert!(
                std::time::Instant::now() < deadline,
                "helper did not create its adversarial descendant; logs: {:?}",
                logs.snapshot()
            );
            std::thread::sleep(Duration::from_millis(10));
        };

        // Hold a synchronization handle so PID reuse cannot produce a false-positive result.
        // SAFETY: OpenProcess returns either null or a new owned process handle.
        let raw_descendant = unsafe { OpenProcess(PROCESS_SYNCHRONIZE, 0, descendant_pid) };
        assert!(!raw_descendant.is_null(), "open descendant process");
        // SAFETY: the successful OpenProcess call returned a new owned handle.
        let descendant = unsafe { OwnedHandle::from_raw_handle(raw_descendant.cast()) };

        let started = std::time::Instant::now();
        process
            .terminate_and_reap()
            .expect("terminate and reap the entire Job Object");
        assert!(
            started.elapsed() < Duration::from_secs(5),
            "descendant-held log pipes delayed process-tree reaping"
        );
        // SAFETY: the process handle is live and waitable.
        assert_eq!(
            unsafe { WaitForSingleObject(descendant.as_raw_handle().cast(), 5_000) },
            WAIT_OBJECT_0,
            "owned descendant survived Job Object termination"
        );
    }

    #[test]
    fn log_buffer_is_bounded_and_redacts_secret_markers() {
        let logs = LogBuffer::new(2);
        logs.push(BackendLogStream::Stdout, "first");
        logs.push(BackendLogStream::Stderr, "Authorization: Bearer example");
        logs.push(BackendLogStream::Stdout, "last");
        assert_eq!(
            logs.snapshot(),
            vec![
                BackendLogLine {
                    stream: BackendLogStream::Stderr,
                    message: "[redacted potentially sensitive backend output]".into(),
                },
                BackendLogLine {
                    stream: BackendLogStream::Stdout,
                    message: "last".into(),
                },
            ]
        );
    }

    #[test]
    fn repository_discovery_requires_both_markers() {
        let root = repository_fixture();
        let nested = root.path().join("apps/macos/crates/lattice-core");
        fs::create_dir_all(&nested).expect("nested");
        assert_eq!(
            discover_repository_root(Some(&nested)),
            Some(root.path().into())
        );
        let empty = tempfile::tempdir().expect("empty");
        assert_eq!(discover_repository_root(Some(empty.path())), None);
    }

    #[test]
    fn normal_constructor_has_no_runtime_mock_spawner() {
        let client = LatticeClient::new("http://127.0.0.1:8000").expect("client");
        let manager = BackendManager::new(client);
        assert!(!manager.spawner.is_test_double());
    }
}
