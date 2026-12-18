//! Bounded UTF-8 JSON-lines Context Engine Interface (CEI) v1.
//!
//! This module owns wire validation and response projection. It deliberately
//! exposes hashes, stable IDs, integer scores, and bounded metadata only; task
//! bodies, source bodies, filesystem paths, and chain-of-thought are never
//! protocol fields.

use std::collections::BTreeSet;
use std::fmt;

use serde::{Deserialize, Serialize};

use crate::bench::ContextBenchReport;
use crate::board::Square;
use crate::compiler::{ContextPack, ShadowSnapshotInput, compile_shadow_snapshot};
use crate::identity::Sha256;
use crate::model::{
    ActionId, ArgumentRole, BudgetState, ENGINE_VERSION, ForcingId, Position, PvStep, RankedLine,
    SearchLimits, SearchMode, SearchProgress, SearchRequest, SearchResult, SearchTermination,
    TtStats,
};

pub const CEI_PROTOCOL: &str = "contextfish.cei.v1";
pub const MAX_CEI_LINE_BYTES: usize = 1_048_576;
pub const MAX_REQUEST_ID_BYTES: usize = 128;
const MAX_PROTOCOL_MULTIPV: u16 = 16;
const MAX_DISPLAY_IDS: usize = 256;

/// Strict request envelope. Every variant repeats the mandatory protocol and
/// request ID so unknown or misplaced fields fail deserialization.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq)]
#[serde(tag = "command", rename_all = "snake_case", deny_unknown_fields)]
pub enum CeiRequest {
    Hello {
        protocol: String,
        request_id: String,
    },
    Position {
        protocol: String,
        request_id: String,
        #[serde(default)]
        pack: Option<Box<ContextPack>>,
        #[serde(default)]
        shadow_snapshot: Option<ShadowSnapshotInput>,
    },
    Setoption {
        protocol: String,
        request_id: String,
        name: String,
        value: u64,
    },
    Go {
        protocol: String,
        request_id: String,
        mode: SearchMode,
        limits: GoLimits,
        #[serde(default)]
        searchmoves: Vec<ActionId>,
    },
    Stop {
        protocol: String,
        request_id: String,
        target_request_id: String,
    },
    Bench {
        protocol: String,
        request_id: String,
        corpus: String,
        repeat: u32,
        nodes: u64,
    },
    Display {
        protocol: String,
        request_id: String,
    },
}

impl CeiRequest {
    #[must_use]
    pub fn protocol(&self) -> &str {
        match self {
            Self::Hello { protocol, .. }
            | Self::Position { protocol, .. }
            | Self::Setoption { protocol, .. }
            | Self::Go { protocol, .. }
            | Self::Stop { protocol, .. }
            | Self::Bench { protocol, .. }
            | Self::Display { protocol, .. } => protocol,
        }
    }

    #[must_use]
    pub fn request_id(&self) -> &str {
        match self {
            Self::Hello { request_id, .. }
            | Self::Position { request_id, .. }
            | Self::Setoption { request_id, .. }
            | Self::Go { request_id, .. }
            | Self::Stop { request_id, .. }
            | Self::Bench { request_id, .. }
            | Self::Display { request_id, .. } => request_id,
        }
    }

    fn validate(&self) -> Result<(), ProtocolError> {
        if self.protocol() != CEI_PROTOCOL {
            return Err(ProtocolError::new(
                ErrorCode::UnsupportedProtocol,
                "unsupported CEI protocol",
            ));
        }
        validate_wire_id(self.request_id())?;
        match self {
            Self::Position {
                pack,
                shadow_snapshot,
                ..
            } if pack.is_some() == shadow_snapshot.is_some() => Err(ProtocolError::new(
                ErrorCode::InvalidRequest,
                "position requires exactly one of pack or shadow_snapshot",
            )),
            Self::Stop {
                target_request_id, ..
            } => validate_wire_id(target_request_id),
            Self::Go {
                limits,
                searchmoves,
                ..
            } => {
                limits.validate()?;
                let unique = searchmoves.iter().collect::<BTreeSet<_>>();
                if unique.len() != searchmoves.len() {
                    return Err(ProtocolError::new(
                        ErrorCode::InvalidRequest,
                        "searchmoves contains a duplicate action ID",
                    ));
                }
                Ok(())
            }
            Self::Bench {
                corpus,
                repeat,
                nodes,
                ..
            } => {
                if corpus.is_empty()
                    || corpus.len() > 4_096
                    || corpus.chars().any(char::is_control)
                    || *repeat == 0
                    || *repeat > 1_000
                    || *nodes == 0
                    || *nodes > 1_000_000_000
                {
                    return Err(ProtocolError::new(
                        ErrorCode::InvalidRequest,
                        "invalid bounded bench request",
                    ));
                }
                Ok(())
            }
            Self::Setoption { name, .. } if !valid_option_name(name) => Err(ProtocolError::new(
                ErrorCode::UnsupportedOption,
                "unsupported search option",
            )),
            _ => Ok(()),
        }
    }
}

/// Per-search limits sent by the Python shadow adapter. Other deterministic
/// search settings are controlled by bounded `setoption` requests.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct GoLimits {
    pub action_limit: u32,
    pub hard_time_ms: u64,
    pub node_limit: u64,
    pub soft_time_ms: u64,
}

impl GoLimits {
    fn validate(self) -> Result<(), ProtocolError> {
        if self.action_limit == 0
            || self.node_limit == 0
            || self.node_limit > 1_000_000_000
            || self.soft_time_ms > 86_400_000
            || self.hard_time_ms > 86_400_000
            || self.hard_time_ms < self.soft_time_ms
        {
            return Err(ProtocolError::new(
                ErrorCode::InvalidRequest,
                "invalid go limits",
            ));
        }
        Ok(())
    }
}

/// Decode one complete JSONL record. One trailing LF (and its optional CR) is
/// accepted; embedded record separators are rejected.
pub fn decode_request_line(line: &[u8]) -> Result<CeiRequest, ProtocolError> {
    if line.len() > MAX_CEI_LINE_BYTES + 2 {
        return Err(ProtocolError::new(
            ErrorCode::LineTooLong,
            "CEI request exceeds the line limit",
        ));
    }
    let line = line.strip_suffix(b"\n").unwrap_or(line);
    let line = line.strip_suffix(b"\r").unwrap_or(line);
    if line.is_empty() || line.len() > MAX_CEI_LINE_BYTES {
        return Err(ProtocolError::new(
            if line.is_empty() {
                ErrorCode::InvalidRequest
            } else {
                ErrorCode::LineTooLong
            },
            if line.is_empty() {
                "empty CEI request"
            } else {
                "CEI request exceeds the line limit"
            },
        ));
    }
    if line.iter().any(|byte| matches!(byte, b'\n' | b'\r')) {
        return Err(ProtocolError::new(
            ErrorCode::InvalidRequest,
            "embedded CEI record separator",
        ));
    }
    std::str::from_utf8(line).map_err(|_| {
        ProtocolError::new(ErrorCode::InvalidUtf8, "CEI request is not valid UTF-8")
    })?;
    let request = serde_json::from_slice::<CeiRequest>(line)
        .map_err(|_| ProtocolError::new(ErrorCode::InvalidJson, "invalid CEI request schema"))?;
    request.validate()?;
    Ok(request)
}

/// Encode one bounded JSONL response. The returned buffer always contains one
/// terminal LF and no diagnostic logging.
pub fn encode_response_line<T: Serialize>(response: &T) -> Result<Vec<u8>, ProtocolError> {
    let mut bytes = serde_json::to_vec(response)
        .map_err(|_| ProtocolError::new(ErrorCode::Internal, "response serialization failed"))?;
    if bytes.len() > MAX_CEI_LINE_BYTES {
        return Err(ProtocolError::new(
            ErrorCode::ResponseTooLarge,
            "CEI response exceeds the line limit",
        ));
    }
    bytes.push(b'\n');
    Ok(bytes)
}

/// Installed protocol state and persistent bounded search defaults. The CLI
/// keeps the search engine itself outside this value so `go` can run on a
/// worker while the input loop remains responsive to targeted `stop`.
#[derive(Clone, Debug)]
pub struct CeiSession {
    installed: Option<InstalledPosition>,
    search_defaults: SearchLimits,
}

impl CeiSession {
    #[must_use]
    pub fn new() -> Self {
        Self {
            installed: None,
            search_defaults: protocol_search_defaults(),
        }
    }

    #[must_use]
    pub fn hello_response(&self, request_id: impl Into<String>) -> ReadyResponse {
        self.ready_response(request_id, ReadyFor::Hello)
    }

    pub fn install_position(
        &mut self,
        request_id: impl Into<String>,
        pack: Option<Box<ContextPack>>,
        shadow_snapshot: Option<ShadowSnapshotInput>,
    ) -> Result<ReadyResponse, ProtocolError> {
        let installed = match (pack, shadow_snapshot) {
            (Some(pack), None) => {
                pack.validate().map_err(|_| {
                    ProtocolError::new(ErrorCode::InvalidPosition, "invalid context pack")
                })?;
                InstalledPosition {
                    position: pack.position.clone(),
                    pack_sha256: Some(pack.pack_sha256.clone()),
                }
            }
            (None, Some(snapshot)) => {
                let compiled = compile_shadow_snapshot(snapshot).map_err(|_| {
                    ProtocolError::new(ErrorCode::InvalidPosition, "invalid shadow snapshot")
                })?;
                InstalledPosition {
                    position: compiled.pack.position,
                    pack_sha256: Some(compiled.pack.pack_sha256),
                }
            }
            _ => {
                return Err(ProtocolError::new(
                    ErrorCode::InvalidRequest,
                    "position requires exactly one of pack or shadow_snapshot",
                ));
            }
        };
        installed.position.validate_exact_identity().map_err(|_| {
            ProtocolError::new(ErrorCode::InvalidPosition, "invalid position identity")
        })?;
        self.installed = Some(installed);
        Ok(self.ready_response(request_id, ReadyFor::Position))
    }

    pub fn set_option(
        &mut self,
        request_id: impl Into<String>,
        name: &str,
        value: u64,
    ) -> Result<ReadyResponse, ProtocolError> {
        apply_option(&mut self.search_defaults, name, value)?;
        self.search_defaults.validate().map_err(|_| {
            ProtocolError::new(ErrorCode::InvalidRequest, "invalid search option value")
        })?;
        Ok(self.ready_response(request_id, ReadyFor::Setoption))
    }

    pub fn prepare_search(
        &self,
        mode: SearchMode,
        limits: GoLimits,
        searchmoves: Vec<ActionId>,
    ) -> Result<SearchJob, ProtocolError> {
        limits.validate()?;
        let installed = self
            .installed
            .as_ref()
            .ok_or_else(|| ProtocolError::new(ErrorCode::NoPosition, "no position is installed"))?;
        let unique = searchmoves.iter().cloned().collect::<BTreeSet<_>>();
        if unique.len() != searchmoves.len() {
            return Err(ProtocolError::new(
                ErrorCode::InvalidRequest,
                "searchmoves contains a duplicate action ID",
            ));
        }
        let mut search_limits = self.search_defaults.clone();
        search_limits.max_nodes = limits.node_limit;
        search_limits.soft_time_ms = Some(limits.soft_time_ms);
        search_limits.hard_time_ms = Some(limits.hard_time_ms);
        search_limits
            .validate()
            .map_err(|_| ProtocolError::new(ErrorCode::InvalidRequest, "invalid search limits"))?;
        let mut position = installed.position.clone();
        position.budgets.actions_remaining =
            position.budgets.actions_remaining.min(limits.action_limit);
        position.refresh_identities().map_err(|_| {
            ProtocolError::new(
                ErrorCode::InvalidPosition,
                "position identity refresh failed",
            )
        })?;
        Ok(SearchJob {
            position,
            request: SearchRequest {
                mode,
                limits: search_limits,
                searchmoves: unique,
            },
            pack_sha256: installed.pack_sha256.clone(),
        })
    }

    pub fn display_response(
        &self,
        request_id: impl Into<String>,
    ) -> Result<DisplayResponse, ProtocolError> {
        let installed = self
            .installed
            .as_ref()
            .ok_or_else(|| ProtocolError::new(ErrorCode::NoPosition, "no position is installed"))?;
        let position = &installed.position;
        let active_piece_ids = position
            .pieces
            .keys()
            .take(MAX_DISPLAY_IDS)
            .map(ToString::to_string)
            .collect();
        let candidate_ids = position
            .candidates
            .keys()
            .take(MAX_DISPLAY_IDS)
            .map(ToString::to_string)
            .collect();
        let action_ids = position
            .actions
            .keys()
            .take(MAX_DISPLAY_IDS)
            .map(ToString::to_string)
            .collect();
        let board = crate::board::Lane::ALL
            .into_iter()
            .flat_map(|lane| {
                [
                    crate::board::Maturity::RAW,
                    crate::board::Maturity::RETRIEVED,
                    crate::board::Maturity::PARSED,
                    crate::board::Maturity::TASK_RELEVANT,
                    crate::board::Maturity::CORROBORATED,
                    crate::board::Maturity::TESTED,
                    crate::board::Maturity::ACCEPTED,
                    crate::board::Maturity::LOCKED,
                ]
                .into_iter()
                .map(move |maturity| {
                    let square = Square::new(lane, maturity);
                    DisplaySquare {
                        square,
                        piece_id: position.board.piece_at(square).map(str::to_owned),
                    }
                })
            })
            .collect();
        Ok(DisplayResponse {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Display,
            position_sha256: position.position_sha256.clone(),
            world_sha256: position.world_sha256.clone(),
            policy_sha256: position.policy_sha256.clone(),
            pack_sha256: installed.pack_sha256.clone(),
            evidence_epoch: position.evidence_epoch,
            side_to_move: position.side_to_move,
            budget: position.budgets,
            active_piece_count: position.pieces.len() as u64,
            candidate_count: position.candidates.len() as u64,
            action_count: position.actions.len() as u64,
            active_piece_ids,
            candidate_ids,
            action_ids,
            board,
            threat_ids: position.unresolved_critical_forcing(),
        })
    }

    fn ready_response(&self, request_id: impl Into<String>, ready_for: ReadyFor) -> ReadyResponse {
        let installed = self.installed.as_ref();
        ReadyResponse {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Ready,
            ready_for,
            engine_version: ENGINE_VERSION,
            max_line_bytes: MAX_CEI_LINE_BYTES as u64,
            position_sha256: installed.map(|value| value.position.position_sha256.clone()),
            world_sha256: installed.map(|value| value.position.world_sha256.clone()),
            policy_sha256: installed.map(|value| value.position.policy_sha256.clone()),
            pack_sha256: installed.and_then(|value| value.pack_sha256.clone()),
        }
    }
}

impl Default for CeiSession {
    fn default() -> Self {
        Self::new()
    }
}

#[derive(Clone, Debug)]
struct InstalledPosition {
    position: Position,
    pack_sha256: Option<Sha256>,
}

#[derive(Clone, Debug)]
pub struct SearchJob {
    pub position: Position,
    pub request: SearchRequest,
    pub pack_sha256: Option<Sha256>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ResponseKind {
    Ready,
    Info,
    Bestmove,
    Bench,
    Display,
    Stopped,
    Error,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ReadyFor {
    Hello,
    Position,
    Setoption,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ReadyResponse {
    pub protocol: &'static str,
    pub request_id: String,
    pub response: ResponseKind,
    pub ready_for: ReadyFor,
    pub engine_version: &'static str,
    pub max_line_bytes: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub position_sha256: Option<Sha256>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub world_sha256: Option<Sha256>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub policy_sha256: Option<Sha256>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pack_sha256: Option<Sha256>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ProtocolPv {
    pub rank: u16,
    /// Scalar total from the transparent component breakdown.
    pub score: i64,
    pub steps: Vec<PvStep>,
}

impl From<&RankedLine> for ProtocolPv {
    fn from(line: &RankedLine) -> Self {
        Self {
            rank: line.rank,
            score: line.score.total,
            steps: line.pv.clone(),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct InfoResponse {
    pub protocol: &'static str,
    pub request_id: String,
    pub response: ResponseKind,
    pub mode: SearchMode,
    pub depth: u16,
    pub completed_iteration: u16,
    pub nodes: u64,
    pub score: crate::eval::ScoreBreakdown,
    pub tt: TtStats,
    pub threat_ids: Vec<ForcingId>,
    pub position_sha256: Sha256,
    pub world_sha256: Sha256,
    pub policy_sha256: Sha256,
    pub pvs: Vec<ProtocolPv>,
    pub cancellation_polls: u64,
    pub cancellation_poll_node_bound: u16,
}

impl InfoResponse {
    #[must_use]
    pub fn from_progress(request_id: impl Into<String>, progress: &SearchProgress) -> Self {
        Self {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Info,
            mode: progress.mode,
            depth: progress.depth,
            completed_iteration: progress.completed_iteration,
            nodes: progress.nodes,
            score: progress.score.unwrap_or(crate::eval::ScoreBreakdown::ZERO),
            tt: progress.tt,
            threat_ids: progress.threats.clone(),
            position_sha256: progress.position_sha256.clone(),
            world_sha256: progress.world_sha256.clone(),
            policy_sha256: progress.policy_sha256.clone(),
            pvs: progress.lines.iter().map(ProtocolPv::from).collect(),
            cancellation_polls: progress.cancellation_polls,
            cancellation_poll_node_bound: progress.cancellation_poll_node_bound,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum StopReason {
    Supported,
    Unknown,
    Exhausted,
    Canceled,
    Unsafe,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum BestmoveOutcome {
    Actions { ranked_action_ids: Vec<ActionId> },
    Stop { reason: StopReason },
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct BestmoveResponse {
    pub protocol: &'static str,
    pub request_id: String,
    pub response: ResponseKind,
    pub outcome: BestmoveOutcome,
    pub completed_depth: u16,
    pub completed_iteration: u16,
    pub nodes: u64,
    pub score: crate::eval::ScoreBreakdown,
    pub tt: TtStats,
    pub threat_ids: Vec<ForcingId>,
    pub evidence_epoch: u64,
    pub budget: BudgetState,
    pub position_sha256: Sha256,
    pub world_sha256: Sha256,
    pub policy_sha256: Sha256,
    pub result_sha256: Sha256,
    pub pvs: Vec<ProtocolPv>,
    pub cancellation_polls: u64,
    pub cancellation_poll_node_bound: u16,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pack_sha256: Option<Sha256>,
}

impl BestmoveResponse {
    #[must_use]
    pub fn from_result(
        request_id: impl Into<String>,
        result: &SearchResult,
        budget: BudgetState,
    ) -> Self {
        let ranked_action_ids = result.recommended_action_ids();
        let outcome = if result.termination == SearchTermination::Canceled {
            BestmoveOutcome::Stop {
                reason: StopReason::Canceled,
            }
        } else if result.termination == SearchTermination::Unsafe {
            BestmoveOutcome::Stop {
                reason: StopReason::Unsafe,
            }
        } else if !ranked_action_ids.is_empty() {
            BestmoveOutcome::Actions { ranked_action_ids }
        } else {
            BestmoveOutcome::Stop {
                reason: stop_reason(result.termination),
            }
        };
        Self {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Bestmove,
            outcome,
            completed_depth: result.completed_depth,
            completed_iteration: result.completed_iteration,
            nodes: result.nodes,
            score: result.score.unwrap_or(crate::eval::ScoreBreakdown::ZERO),
            tt: result.tt,
            threat_ids: result.threats.clone(),
            evidence_epoch: result.evidence_epoch,
            budget,
            position_sha256: result.position_sha256.clone(),
            world_sha256: result.world_sha256.clone(),
            policy_sha256: result.policy_sha256.clone(),
            result_sha256: result.result_sha256.clone(),
            pvs: result.lines.iter().map(ProtocolPv::from).collect(),
            cancellation_polls: result.cancellation_polls,
            cancellation_poll_node_bound: result.cancellation_poll_node_bound,
            pack_sha256: result.pack_sha256.clone(),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct StoppedResponse {
    pub protocol: &'static str,
    pub request_id: String,
    pub response: ResponseKind,
    pub target_request_id: String,
}

impl StoppedResponse {
    #[must_use]
    pub fn new(request_id: impl Into<String>, target_request_id: impl Into<String>) -> Self {
        Self {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Stopped,
            target_request_id: target_request_id.into(),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct DisplayResponse {
    pub protocol: &'static str,
    pub request_id: String,
    pub response: ResponseKind,
    pub position_sha256: Sha256,
    pub world_sha256: Sha256,
    pub policy_sha256: Sha256,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pack_sha256: Option<Sha256>,
    pub evidence_epoch: u64,
    pub side_to_move: ArgumentRole,
    pub budget: BudgetState,
    pub active_piece_count: u64,
    pub candidate_count: u64,
    pub action_count: u64,
    pub active_piece_ids: Vec<String>,
    pub candidate_ids: Vec<String>,
    pub action_ids: Vec<String>,
    /// Exactly 64 lane-major square records; piece IDs are sanitized stable
    /// identifiers and empty squares carry `null`.
    pub board: Vec<DisplaySquare>,
    pub threat_ids: Vec<ForcingId>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct DisplaySquare {
    pub square: Square,
    pub piece_id: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct BenchResponse {
    pub protocol: &'static str,
    pub request_id: String,
    pub response: ResponseKind,
    pub report: ContextBenchReport,
}

impl BenchResponse {
    #[must_use]
    pub fn new(request_id: impl Into<String>, report: ContextBenchReport) -> Self {
        Self {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Bench,
            report,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum ErrorCode {
    InvalidJson,
    InvalidUtf8,
    LineTooLong,
    UnsupportedProtocol,
    InvalidRequest,
    InvalidPosition,
    NoPosition,
    Busy,
    SearchFailed,
    BenchFailed,
    UnsupportedOption,
    ResponseTooLarge,
    Internal,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ErrorResponse {
    pub protocol: &'static str,
    pub request_id: String,
    pub response: ResponseKind,
    pub code: ErrorCode,
    pub message: &'static str,
}

impl ErrorResponse {
    #[must_use]
    pub fn from_error(request_id: impl Into<String>, error: &ProtocolError) -> Self {
        Self {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Error,
            code: error.code,
            message: error.message,
        }
    }

    #[must_use]
    pub fn new(request_id: impl Into<String>, code: ErrorCode, message: &'static str) -> Self {
        Self {
            protocol: CEI_PROTOCOL,
            request_id: request_id.into(),
            response: ResponseKind::Error,
            code,
            message,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct ProtocolError {
    pub code: ErrorCode,
    pub message: &'static str,
}

impl ProtocolError {
    #[must_use]
    pub const fn new(code: ErrorCode, message: &'static str) -> Self {
        Self { code, message }
    }
}

impl fmt::Display for ProtocolError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.message)
    }
}

impl std::error::Error for ProtocolError {}

fn stop_reason(termination: SearchTermination) -> StopReason {
    match termination {
        SearchTermination::Completed => StopReason::Supported,
        SearchTermination::Unknown => StopReason::Unknown,
        SearchTermination::Canceled => StopReason::Canceled,
        SearchTermination::Unsafe => StopReason::Unsafe,
        SearchTermination::SoftTime
        | SearchTermination::HardTime
        | SearchTermination::NodeLimit
        | SearchTermination::ActionBudget
        | SearchTermination::TokenBudget
        | SearchTermination::SpendBudget
        | SearchTermination::Repetition => StopReason::Exhausted,
    }
}

fn protocol_search_defaults() -> SearchLimits {
    let mut limits = SearchLimits::default();
    limits.multipv = limits.multipv.min(MAX_PROTOCOL_MULTIPV);
    limits
}

fn valid_option_name(name: &str) -> bool {
    matches!(
        name,
        "max_depth"
            | "quiescence_depth"
            | "multipv"
            | "tt_entries"
            | "beam_width"
            | "acquisition_horizon"
            | "max_forecasts_per_action"
            | "repetition_threshold"
            | "cancel_poll_nodes"
    )
}

fn apply_option(limits: &mut SearchLimits, name: &str, value: u64) -> Result<(), ProtocolError> {
    if !valid_option_name(name) {
        return Err(ProtocolError::new(
            ErrorCode::UnsupportedOption,
            "unsupported search option",
        ));
    }
    match name {
        "max_depth" => {
            let value = u16::try_from(value).map_err(|_| invalid_option_value())?;
            if value > 64 {
                return Err(invalid_option_value());
            }
            limits.max_depth = value;
        }
        "quiescence_depth" => {
            let value = u16::try_from(value).map_err(|_| invalid_option_value())?;
            if value > 32 {
                return Err(invalid_option_value());
            }
            limits.quiescence_depth = value;
        }
        "multipv" => {
            let value = u16::try_from(value).map_err(|_| invalid_option_value())?;
            if value > MAX_PROTOCOL_MULTIPV {
                return Err(invalid_option_value());
            }
            limits.multipv = value;
        }
        "tt_entries" => {
            limits.tt_entries = usize::try_from(value).map_err(|_| invalid_option_value())?
        }
        "beam_width" => {
            limits.beam_width = usize::try_from(value).map_err(|_| invalid_option_value())?
        }
        "acquisition_horizon" => {
            limits.acquisition_horizon = u16::try_from(value).map_err(|_| invalid_option_value())?
        }
        "max_forecasts_per_action" => {
            limits.max_forecasts_per_action =
                usize::try_from(value).map_err(|_| invalid_option_value())?
        }
        "repetition_threshold" => {
            limits.repetition_threshold =
                u16::try_from(value).map_err(|_| invalid_option_value())?
        }
        "cancel_poll_nodes" => {
            limits.cancel_poll_nodes = u16::try_from(value).map_err(|_| invalid_option_value())?
        }
        _ => return Err(invalid_option_value()),
    }
    Ok(())
}

const fn invalid_option_value() -> ProtocolError {
    ProtocolError::new(ErrorCode::InvalidRequest, "invalid search option value")
}

fn validate_wire_id(value: &str) -> Result<(), ProtocolError> {
    if value.is_empty()
        || value.len() > MAX_REQUEST_ID_BYTES
        || value.starts_with('/')
        || !value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b':' | b'-'))
    {
        return Err(ProtocolError::new(
            ErrorCode::InvalidRequest,
            "invalid bounded request ID",
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;
    use crate::compiler::{
        SHADOW_REQUEST_SCHEMA_VERSION, ShadowDescriptor, compile_shadow_snapshot,
    };
    use crate::eval::ScoreBreakdown;
    use crate::model::{SearchTermination, TtStats};

    fn hash(label: &str) -> Sha256 {
        Sha256::digest_bytes(label.as_bytes())
    }

    fn snapshot() -> ShadowSnapshotInput {
        ShadowSnapshotInput {
            schema_version: SHADOW_REQUEST_SCHEMA_VERSION.to_owned(),
            request_sha256: hash("request"),
            registry_fingerprint: hash("registry"),
            policy_version: "contextfish-policy@1".to_owned(),
            attachment_hashes: Vec::new(),
            requirements: Vec::new(),
            facts: Vec::new(),
            descriptors: vec![ShadowDescriptor {
                action_id: "inspect.model".to_owned(),
                tool_id: "inspect.model".to_owned(),
                tool_version: "1".to_owned(),
                provider_id: "local".to_owned(),
                category: "inspection".to_owned(),
                risk_class: "low".to_owned(),
                approval_required: false,
                required_containment: "none".to_owned(),
                timeout_milliseconds: 1_000,
                required_capabilities: Vec::new(),
                required_evidence: Vec::new(),
                produced_artifact_types: Vec::new(),
            }],
        }
    }

    #[test]
    fn hello_is_exact_and_unknown_fields_fail() {
        let hello =
            br#"{"command":"hello","protocol":"contextfish.cei.v1","request_id":"r-hello"}"#;
        assert!(matches!(
            decode_request_line(hello).expect("exact hello parses"),
            CeiRequest::Hello { .. }
        ));
        let unknown = br#"{"command":"hello","protocol":"contextfish.cei.v1","request_id":"r-hello","extra":1}"#;
        assert_eq!(
            decode_request_line(unknown)
                .expect_err("unknown field is rejected")
                .code,
            ErrorCode::InvalidJson
        );
    }

    #[test]
    fn line_codec_rejects_oversize_utf8_and_embedded_records() {
        assert_eq!(
            decode_request_line(&vec![b'x'; MAX_CEI_LINE_BYTES + 3])
                .expect_err("oversize line fails")
                .code,
            ErrorCode::LineTooLong
        );
        assert_eq!(
            decode_request_line(&[0xff])
                .expect_err("non UTF-8 fails")
                .code,
            ErrorCode::InvalidUtf8
        );
        assert_eq!(
            decode_request_line(b"{}\n{}")
                .expect_err("embedded line fails")
                .code,
            ErrorCode::InvalidRequest
        );
    }

    #[test]
    fn shadow_position_ready_exposes_distinct_exact_hashes() {
        let expected = compile_shadow_snapshot(snapshot()).expect("fixture compiles");
        let mut session = CeiSession::new();
        let ready = session
            .install_position("r-position", None, Some(snapshot()))
            .expect("position installs");
        assert_eq!(ready.ready_for, ReadyFor::Position);
        assert_eq!(
            ready.position_sha256.as_ref(),
            Some(&expected.pack.position.position_sha256)
        );
        assert_eq!(
            ready.world_sha256.as_ref(),
            Some(&expected.pack.world.world_sha256)
        );
        assert_eq!(
            ready.policy_sha256.as_ref(),
            Some(&expected.pack.world.policy_sha256)
        );
        assert_eq!(ready.pack_sha256.as_ref(), Some(&expected.pack.pack_sha256));
        assert_ne!(ready.position_sha256, ready.world_sha256);
        let display = session
            .display_response("r-display")
            .expect("installed position displays");
        assert_eq!(display.board.len(), 64);
        assert_eq!(
            display
                .board
                .iter()
                .map(|entry| entry.square)
                .collect::<BTreeSet<_>>()
                .len(),
            64
        );
        assert!(
            display
                .board
                .iter()
                .any(|entry| entry.piece_id.as_deref() == Some("shadow:owner-policy"))
        );
    }

    #[test]
    fn go_limits_clamp_actions_and_preserve_hash_truth() {
        let mut session = CeiSession::new();
        session
            .install_position("r-position", None, Some(snapshot()))
            .expect("position installs");
        let job = session
            .prepare_search(
                SearchMode::Acquisition,
                GoLimits {
                    action_limit: 7,
                    hard_time_ms: 1_000,
                    node_limit: 4_096,
                    soft_time_ms: 250,
                },
                Vec::new(),
            )
            .expect("job builds");
        assert_eq!(job.position.budgets.actions_remaining, 7);
        assert_eq!(job.request.limits.max_nodes, 4_096);
        assert_eq!(job.request.limits.soft_time_ms, Some(250));
        assert_eq!(job.request.limits.hard_time_ms, Some(1_000));
        job.position
            .validate_exact_identity()
            .expect("budget clamp refreshes the exact position identity");
    }

    #[test]
    fn info_score_serializes_all_transparent_components() {
        let score = ScoreBreakdown::ZERO;
        let progress = SearchProgress {
            mode: SearchMode::Verification,
            depth: 1,
            completed_iteration: 1,
            nodes: 1,
            score: Some(score),
            tt: TtStats::default(),
            threats: Vec::new(),
            position_sha256: hash("position"),
            world_sha256: hash("world"),
            policy_sha256: hash("policy"),
            lines: Vec::new(),
            cancellation_polls: 1,
            cancellation_poll_node_bound: 64,
        };
        let value = serde_json::to_value(InfoResponse::from_progress("r-go", &progress))
            .expect("response serializes");
        let keys = value["score"]
            .as_object()
            .expect("score is an object")
            .keys()
            .cloned()
            .collect::<BTreeSet<_>>();
        let expected = [
            "authority",
            "relevance",
            "maturity",
            "corroboration",
            "directness",
            "freshness",
            "exact_binding",
            "source_test_dependency_coverage",
            "hypothesis_support",
            "hypothesis_opposition",
            "novelty",
            "forcing_coverage",
            "information_gain",
            "stability",
            "contradiction",
            "redundancy",
            "untrusted",
            "safety_exposure",
            "risk",
            "cost",
            "repetition",
            "total",
        ]
        .into_iter()
        .map(str::to_owned)
        .collect::<BTreeSet<_>>();
        assert_eq!(keys, expected);
    }

    #[test]
    fn canceled_result_never_recommends_a_stale_completed_line() {
        let mut result = SearchResult {
            mode: SearchMode::Verification,
            completed_depth: 1,
            completed_iteration: 1,
            nodes: 2,
            termination: SearchTermination::Canceled,
            score: Some(ScoreBreakdown::ZERO),
            lines: Vec::new(),
            threats: Vec::new(),
            repetition: None,
            encountered_repetition: None,
            evidence_epoch: 0,
            tt: TtStats::default(),
            position_sha256: hash("position"),
            world_sha256: hash("world"),
            pack_sha256: None,
            policy_sha256: hash("policy"),
            cancellation_polls: 1,
            cancellation_poll_node_bound: 64,
            result_sha256: hash("result"),
        };
        result.result_sha256 = result
            .recomputed_result_sha256()
            .expect("unbound result hashes");
        let unbound_result_sha256 = result.result_sha256.clone();
        let pack_sha256 = hash("pack");
        result
            .bind_pack_sha256(pack_sha256.clone())
            .expect("pack binding rehashes the result");
        assert_ne!(result.result_sha256, unbound_result_sha256);
        result
            .validate_result_sha256()
            .expect("bound result validates");
        let response = BestmoveResponse::from_result("r-go", &result, BudgetState::default());
        assert_eq!(response.pack_sha256, Some(pack_sha256));
        assert_eq!(response.result_sha256, result.result_sha256);
        assert_eq!(
            response.outcome,
            BestmoveOutcome::Stop {
                reason: StopReason::Canceled
            }
        );
        let mut tampered = result;
        tampered.pack_sha256 = Some(hash("other pack"));
        assert!(tampered.validate_result_sha256().is_err());
    }

    #[test]
    fn python_go_envelope_is_accepted_without_schema_drift() {
        let line = serde_json::to_vec(&json!({
            "command": "go",
            "limits": {
                "action_limit": 64,
                "hard_time_ms": 1000,
                "node_limit": 4096,
                "soft_time_ms": 250
            },
            "mode": "acquisition",
            "protocol": CEI_PROTOCOL,
            "request_id": "shadow-go",
            "searchmoves": ["inspect.model"]
        }))
        .expect("fixture serializes");
        assert!(matches!(
            decode_request_line(&line).expect("adapter request parses"),
            CeiRequest::Go { .. }
        ));
    }
}
