//! Clean-room deterministic context selection and verification.
//!
//! The public library API is the source of truth. Protocol and CLI modules are
//! thin consumers and cannot elevate an advisory result into authorization.

pub mod bench;
pub mod board;
pub mod compiler;
pub mod eval;
pub mod identity;
pub mod ledger;
pub mod model;
pub mod protocol;
pub mod search;

pub use board::{Board, BoardError, Square};
pub use eval::{EvalAccumulator, EvalError, ScoreBreakdown};
pub use identity::{PositionIdentity, Sha256, Signature64};
pub use model::{
    Action, ActionId, Candidate, CandidateId, Piece, PieceId, Position, SearchLimits, SearchMode,
    SearchRequest, SearchResult,
};
pub use search::{CancellationToken, SearchEngine, SearchError};
