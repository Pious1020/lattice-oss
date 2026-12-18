//! Versioned domain types shared by the compiler, board, search, and protocol.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use serde::{Deserialize, Deserializer, Serialize, Serializer, de};

use crate::board::{Board, Square};
use crate::eval::{EvalFeatures, ScoreBreakdown};
use crate::identity::{IdentityError, PositionIdentity, Sha256, Signature64, SignatureDelta};

pub const MODEL_SCHEMA_VERSION: &str = "contextfish.model.v1";
pub const ENGINE_VERSION: &str = env!("CARGO_PKG_VERSION");
pub const MAX_STABLE_ID_BYTES: usize = 128;
pub const PROBABILITY_SCALE: u32 = 1_000_000;
pub const MAX_CANDIDATES: usize = 4_096;
pub const MAX_ACTIONS: usize = 16_384;
pub const MAX_HYPOTHESES: usize = 256;
pub const MAX_FORCING_ITEMS: usize = 1_024;
pub const MAX_OBSERVATIONS: usize = 4_096;
pub const MAX_DISPLACED_PIECES: usize = 4_096;

macro_rules! stable_id {
    ($name:ident) => {
        #[derive(Clone, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
        pub struct $name(String);

        impl $name {
            pub fn new(value: impl Into<String>) -> Result<Self, ModelError> {
                let value = value.into();
                validate_stable_id(stringify!($name), &value)?;
                Ok(Self(value))
            }

            #[must_use]
            pub fn as_str(&self) -> &str {
                &self.0
            }
        }

        impl fmt::Display for $name {
            fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str(self.as_str())
            }
        }

        impl Serialize for $name {
            fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
                serializer.serialize_str(self.as_str())
            }
        }

        impl<'de> Deserialize<'de> for $name {
            fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
                let value = String::deserialize(deserializer)?;
                Self::new(value).map_err(de::Error::custom)
            }
        }
    };
}

stable_id!(PieceId);
stable_id!(EvidenceId);
stable_id!(CandidateId);
stable_id!(ActionId);
stable_id!(HypothesisId);
stable_id!(ForcingId);
stable_id!(ObservationId);
stable_id!(OutcomeId);

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ArgumentRole {
    Builder,
    Skeptic,
}

impl ArgumentRole {
    #[must_use]
    pub const fn opposite(self) -> Self {
        match self {
            Self::Builder => Self::Skeptic,
            Self::Skeptic => Self::Builder,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PieceRole {
    King,
    Queen,
    Rook,
    Bishop,
    Knight,
    Pawn,
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MandatoryClass {
    OwnerAuthority,
    Safety,
    CurrentDiff,
    FailingTest,
    UnresolvedContradiction,
    ForcingItem,
    AuthoritativeAnchor,
}

impl MandatoryClass {
    #[must_use]
    pub const fn priority(self) -> u8 {
        match self {
            Self::OwnerAuthority => 0,
            Self::Safety => 1,
            Self::CurrentDiff => 2,
            Self::FailingTest => 3,
            Self::UnresolvedContradiction => 4,
            Self::ForcingItem => 5,
            Self::AuthoritativeAnchor => 6,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AuthorityLevel {
    Untrusted,
    Informational,
    Derived,
    Direct,
    Owner,
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TrustLevel {
    Untrusted,
    Unknown,
    Trusted,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Piece {
    pub piece_id: PieceId,
    pub evidence_id: EvidenceId,
    pub source_sha256: Sha256,
    pub square: Square,
    pub role: PieceRole,
    pub side: ArgumentRole,
    pub mandatory: Option<MandatoryClass>,
    pub authority: AuthorityLevel,
    pub trust: TrustLevel,
    pub estimated_bytes: u64,
    pub estimated_tokens: u64,
    #[serde(default)]
    pub forcing_ids: BTreeSet<ForcingId>,
    pub eval_features: EvalFeatures,
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DisplacementReason {
    Capture,
    Evict,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DisplacedPiece {
    pub piece: Piece,
    pub reason: DisplacementReason,
    pub evidence_epoch: u64,
    pub action_id: ActionId,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Candidate {
    pub candidate_id: CandidateId,
    pub piece: Piece,
    pub admission_priority: i32,
    #[serde(default)]
    pub action_ids: BTreeSet<ActionId>,
}

impl Candidate {
    #[must_use]
    pub fn is_mandatory(&self) -> bool {
        self.piece.mandatory.is_some()
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Hypothesis {
    pub hypothesis_id: HypothesisId,
    pub evidence_sha256: Sha256,
    /// Builder means evidence for this hypothesis; Skeptic means evidence
    /// against it. Argument role remains independent from source trust.
    pub side: ArgumentRole,
    pub active: bool,
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ForcingSeverity {
    Advisory,
    Material,
    Critical,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ForcingItem {
    pub forcing_id: ForcingId,
    pub source_sha256: Sha256,
    pub severity: ForcingSeverity,
    pub resolved: bool,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Observation {
    pub observation_id: ObservationId,
    pub action_id: ActionId,
    pub outcome_sha256: Sha256,
    pub evidence_epoch: u64,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionCost {
    pub actions: u32,
    pub tokens: u64,
    pub spend_micros: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct BudgetState {
    pub actions_remaining: u32,
    pub tokens_remaining: u64,
    pub spend_micros_remaining: u64,
}

impl BudgetState {
    #[must_use]
    pub const fn can_afford(self, cost: ActionCost) -> bool {
        self.actions_remaining >= cost.actions
            && self.tokens_remaining >= cost.tokens
            && self.spend_micros_remaining >= cost.spend_micros
    }

    pub fn spend(&mut self, cost: ActionCost) -> Result<(), ModelError> {
        if !self.can_afford(cost) {
            return Err(ModelError::BudgetExceeded);
        }
        self.actions_remaining -= cost.actions;
        self.tokens_remaining -= cost.tokens;
        self.spend_micros_remaining -= cost.spend_micros;
        Ok(())
    }
}

impl Default for BudgetState {
    fn default() -> Self {
        Self {
            actions_remaining: u32::MAX,
            tokens_remaining: u64::MAX,
            spend_micros_remaining: u64::MAX,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum ActionKind {
    Inspect,
    Follow,
    RunTest,
    VerifyGit,
    Challenge,
    Corroborate,
    Mature,
    Relane,
    ResolveContradiction,
    Evict,
    Recover,
    Promote,
    SwitchHypothesis,
    AskOwner,
    Stop,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum PieceChange {
    Admit { candidate_id: CandidateId },
    Move { piece_id: PieceId, to: Square },
    Capture { piece_id: PieceId, to: Square },
    Evict { piece_id: PieceId },
    Promote { piece_id: PieceId, role: PieceRole },
    Recover { piece_id: PieceId, to: Square },
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ActionEffect {
    #[serde(default)]
    pub piece_changes: Vec<PieceChange>,
    #[serde(default)]
    pub resolve_forcing_ids: BTreeSet<ForcingId>,
    #[serde(default)]
    pub add_forcing_items: Vec<ForcingItem>,
    pub activate_hypothesis_id: Option<HypothesisId>,
    pub next_side: Option<ArgumentRole>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ForecastOutcome {
    pub outcome_id: OutcomeId,
    pub outcome_sha256: Sha256,
    /// Integer probability in millionths. All branches for one action sum to
    /// [`PROBABILITY_SCALE`].
    pub probability_ppm: u32,
    pub effect: ActionEffect,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Action {
    pub action_id: ActionId,
    pub kind: ActionKind,
    pub actor: ArgumentRole,
    pub target: Option<Square>,
    pub source_piece_id: Option<PieceId>,
    pub mandatory: Option<MandatoryClass>,
    pub forcing_id: Option<ForcingId>,
    pub authority: AuthorityLevel,
    pub reduction_exempt: bool,
    pub expected_epoch: u64,
    pub precondition_sha256: Sha256,
    pub cost: ActionCost,
    pub effect: ActionEffect,
    #[serde(default)]
    pub forecasts: Vec<ForecastOutcome>,
}

impl Action {
    pub fn validate(&self) -> Result<(), ModelError> {
        if self.forecasts.is_empty() {
            return Ok(());
        }
        let total = self.forecasts.iter().try_fold(0_u32, |sum, branch| {
            sum.checked_add(branch.probability_ppm)
                .ok_or(ModelError::ProbabilityOverflow)
        })?;
        if total != PROBABILITY_SCALE {
            return Err(ModelError::InvalidProbabilityTotal(total));
        }
        let mut ids = BTreeSet::new();
        let mut hashes = BTreeSet::new();
        for forecast in &self.forecasts {
            if !ids.insert(&forecast.outcome_id) || !hashes.insert(&forecast.outcome_sha256) {
                return Err(ModelError::DuplicateForecast);
            }
        }
        Ok(())
    }

    #[must_use]
    pub fn is_forcing(&self) -> bool {
        self.forcing_id.is_some()
    }

    fn actual_effects(&self) -> impl Iterator<Item = &ActionEffect> {
        std::iter::once(&self.effect).chain(self.forecasts.iter().map(|forecast| &forecast.effect))
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EngineVersions {
    pub model: String,
    pub compiler: String,
    pub evaluator: String,
    pub engine: String,
    pub protocol: String,
    pub producer: String,
}

impl Default for EngineVersions {
    fn default() -> Self {
        Self {
            model: MODEL_SCHEMA_VERSION.to_owned(),
            compiler: "contextfish.compiler.v1".to_owned(),
            evaluator: "contextfish.eval.v1".to_owned(),
            engine: format!("contextfish.engine.{ENGINE_VERSION}"),
            protocol: "contextfish.cei.v1".to_owned(),
            producer: "contextfish.rust.v1".to_owned(),
        }
    }
}

/// Compiler input for the validated [`Position`] constructor.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PositionSeed {
    pub world_sha256: Sha256,
    pub policy_sha256: Sha256,
    pub board: Board,
    pub pieces: Vec<Piece>,
    pub displaced: Vec<DisplacedPiece>,
    pub candidates: Vec<Candidate>,
    pub hypotheses: Vec<Hypothesis>,
    pub forcing_items: Vec<ForcingItem>,
    pub observations: Vec<Observation>,
    pub actions: Vec<Action>,
    pub side_to_move: ArgumentRole,
    pub evidence_epoch: u64,
    pub budgets: BudgetState,
    pub versions: EngineVersions,
}

/// Complete semantic state searched by both modes.
#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
pub struct Position {
    pub schema_version: String,
    pub world_sha256: Sha256,
    pub policy_sha256: Sha256,
    pub board: Board,
    pub pieces: BTreeMap<PieceId, Piece>,
    pub displaced: BTreeMap<PieceId, DisplacedPiece>,
    pub candidates: BTreeMap<CandidateId, Candidate>,
    pub hypotheses: BTreeMap<HypothesisId, Hypothesis>,
    pub forcing_items: BTreeMap<ForcingId, ForcingItem>,
    pub observations: BTreeMap<ObservationId, Observation>,
    pub actions: BTreeMap<ActionId, Action>,
    pub side_to_move: ArgumentRole,
    pub evidence_epoch: u64,
    pub budgets: BudgetState,
    pub versions: EngineVersions,
    pub signature: Signature64,
    pub position_sha256: Sha256,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PositionWire {
    schema_version: String,
    world_sha256: Sha256,
    policy_sha256: Sha256,
    board: Board,
    pieces: BTreeMap<PieceId, Piece>,
    displaced: BTreeMap<PieceId, DisplacedPiece>,
    candidates: BTreeMap<CandidateId, Candidate>,
    hypotheses: BTreeMap<HypothesisId, Hypothesis>,
    forcing_items: BTreeMap<ForcingId, ForcingItem>,
    observations: BTreeMap<ObservationId, Observation>,
    actions: BTreeMap<ActionId, Action>,
    side_to_move: ArgumentRole,
    evidence_epoch: u64,
    budgets: BudgetState,
    versions: EngineVersions,
    signature: Signature64,
    position_sha256: Sha256,
}

impl<'de> Deserialize<'de> for Position {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let wire = PositionWire::deserialize(deserializer)?;
        let position = Self {
            schema_version: wire.schema_version,
            world_sha256: wire.world_sha256,
            policy_sha256: wire.policy_sha256,
            board: wire.board,
            pieces: wire.pieces,
            displaced: wire.displaced,
            candidates: wire.candidates,
            hypotheses: wire.hypotheses,
            forcing_items: wire.forcing_items,
            observations: wire.observations,
            actions: wire.actions,
            side_to_move: wire.side_to_move,
            evidence_epoch: wire.evidence_epoch,
            budgets: wire.budgets,
            versions: wire.versions,
            signature: wire.signature,
            position_sha256: wire.position_sha256,
        };
        position
            .validate_exact_identity()
            .map_err(de::Error::custom)?;
        Ok(position)
    }
}

impl Position {
    pub fn from_compiler(seed: PositionSeed) -> Result<Self, ModelError> {
        let mut position = Self {
            schema_version: MODEL_SCHEMA_VERSION.to_owned(),
            world_sha256: seed.world_sha256,
            policy_sha256: seed.policy_sha256,
            board: seed.board,
            pieces: collect_unique(seed.pieces, |piece| piece.piece_id.clone(), "piece")?,
            displaced: collect_unique(
                seed.displaced,
                |displaced| displaced.piece.piece_id.clone(),
                "displaced piece",
            )?,
            candidates: collect_unique(
                seed.candidates,
                |candidate| candidate.candidate_id.clone(),
                "candidate",
            )?,
            hypotheses: collect_unique(
                seed.hypotheses,
                |hypothesis| hypothesis.hypothesis_id.clone(),
                "hypothesis",
            )?,
            forcing_items: collect_unique(
                seed.forcing_items,
                |item| item.forcing_id.clone(),
                "forcing item",
            )?,
            observations: collect_unique(
                seed.observations,
                |observation| observation.observation_id.clone(),
                "observation",
            )?,
            actions: collect_unique(seed.actions, |action| action.action_id.clone(), "action")?,
            side_to_move: seed.side_to_move,
            evidence_epoch: seed.evidence_epoch,
            budgets: seed.budgets,
            versions: seed.versions,
            signature: Signature64::ZERO,
            position_sha256: Sha256::digest_bytes(b"uninitialized"),
        };
        position.validate()?;
        position.refresh_identities()?;
        position.validate_exact_identity()?;
        Ok(position)
    }

    pub fn validate(&self) -> Result<(), ModelError> {
        if self.schema_version != MODEL_SCHEMA_VERSION {
            return Err(ModelError::UnsupportedSchema(self.schema_version.clone()));
        }
        for action in self.actions.values() {
            action.validate()?;
        }
        if self
            .pieces
            .iter()
            .any(|(key, value)| key != &value.piece_id)
            || self
                .displaced
                .iter()
                .any(|(key, value)| key != &value.piece.piece_id)
            || self
                .candidates
                .iter()
                .any(|(key, value)| key != &value.candidate_id)
            || self
                .hypotheses
                .iter()
                .any(|(key, value)| key != &value.hypothesis_id)
            || self
                .forcing_items
                .iter()
                .any(|(key, value)| key != &value.forcing_id)
            || self
                .observations
                .iter()
                .any(|(key, value)| key != &value.observation_id)
            || self
                .actions
                .iter()
                .any(|(key, value)| key != &value.action_id)
        {
            return Err(ModelError::MapKeyMismatch);
        }

        let mut piece_ids = BTreeSet::new();
        for piece_id in self.pieces.keys().chain(self.displaced.keys()).chain(
            self.candidates
                .values()
                .map(|candidate| &candidate.piece.piece_id),
        ) {
            if !piece_ids.insert(piece_id) {
                return Err(ModelError::DuplicateId("piece identity across pools"));
            }
        }
        if self.pieces.len() > 64
            || self.displaced.len() > MAX_DISPLACED_PIECES
            || self.candidates.len() > MAX_CANDIDATES
            || self.actions.len() > MAX_ACTIONS
            || self.hypotheses.len() > MAX_HYPOTHESES
            || self.forcing_items.len() > MAX_FORCING_ITEMS
            || self.observations.len() > MAX_OBSERVATIONS
        {
            return Err(ModelError::CollectionLimit);
        }
        self.board.validate().map_err(ModelError::Board)?;
        if self.board.occupied_count() != self.pieces.len() {
            return Err(ModelError::BoardPieceMismatch);
        }
        for (square, piece_id) in self.board.iter() {
            let piece = self
                .pieces
                .get(&PieceId::new(piece_id.to_owned())?)
                .ok_or(ModelError::BoardPieceMismatch)?;
            if piece.square != square {
                return Err(ModelError::BoardPieceMismatch);
            }
        }
        if self
            .pieces
            .values()
            .any(|piece| self.board.locate(piece.piece_id.as_str()) != Some(piece.square))
        {
            return Err(ModelError::BoardPieceMismatch);
        }
        if self.displaced.values().any(|displaced| {
            self.board
                .locate(displaced.piece.piece_id.as_str())
                .is_some()
                || displaced.evidence_epoch > self.evidence_epoch
        }) {
            return Err(ModelError::DisplacedPieceInvariant);
        }
        let owner_kings = self
            .pieces
            .values()
            .filter(|piece| {
                piece.role == PieceRole::King
                    && piece.mandatory == Some(MandatoryClass::OwnerAuthority)
                    && piece.authority == AuthorityLevel::Owner
            })
            .count();
        if owner_kings != 1 {
            return Err(ModelError::OwnerKingInvariant);
        }
        let mut candidate_action_bindings = BTreeSet::new();
        for candidate in self.candidates.values() {
            if candidate
                .action_ids
                .iter()
                .any(|action_id| !self.actions.contains_key(action_id))
            {
                return Err(ModelError::BrokenReference("candidate action"));
            }
            for action_id in &candidate.action_ids {
                if !candidate_action_bindings.insert(action_id) {
                    return Err(ModelError::DuplicateId("candidate action binding"));
                }
            }
        }

        for piece in self
            .pieces
            .values()
            .chain(self.displaced.values().map(|displaced| &displaced.piece))
            .chain(self.candidates.values().map(|candidate| &candidate.piece))
        {
            if piece
                .forcing_ids
                .iter()
                .any(|forcing_id| !self.forcing_items.contains_key(forcing_id))
            {
                return Err(ModelError::BrokenReference("piece forcing item"));
            }
        }
        let candidate_piece_ids: BTreeSet<_> = self
            .candidates
            .values()
            .map(|candidate| candidate.piece.piece_id.clone())
            .collect();
        for action in self.actions.values() {
            let source_exists = action.source_piece_id.as_ref().is_none_or(|piece_id| {
                self.pieces.contains_key(piece_id)
                    || self.displaced.contains_key(piece_id)
                    || candidate_piece_ids.contains(piece_id)
            });
            if !source_exists
                || action
                    .forcing_id
                    .as_ref()
                    .is_some_and(|forcing_id| !self.forcing_items.contains_key(forcing_id))
            {
                return Err(ModelError::BrokenReference("action"));
            }
            self.validate_action_metadata(action)?;
            self.validate_effect(&action.effect)?;
            for forecast in &action.forecasts {
                self.validate_effect(&forecast.effect)?;
            }
        }
        Ok(())
    }

    fn validate_effect(&self, effect: &ActionEffect) -> Result<(), ModelError> {
        if effect.piece_changes.is_empty()
            && effect.resolve_forcing_ids.is_empty()
            && effect.add_forcing_items.is_empty()
            && effect.activate_hypothesis_id.is_none()
        {
            return Ok(());
        }
        let candidate_piece_ids: BTreeSet<_> = self
            .candidates
            .values()
            .map(|candidate| &candidate.piece.piece_id)
            .collect();
        for change in &effect.piece_changes {
            match change {
                PieceChange::Admit { candidate_id } => {
                    if !self.candidates.contains_key(candidate_id) {
                        return Err(ModelError::BrokenReference("effect candidate"));
                    }
                }
                PieceChange::Move { piece_id, .. }
                | PieceChange::Capture { piece_id, .. }
                | PieceChange::Evict { piece_id }
                | PieceChange::Promote { piece_id, .. } => {
                    if !self.pieces.contains_key(piece_id)
                        && !self.displaced.contains_key(piece_id)
                        && !candidate_piece_ids.contains(piece_id)
                    {
                        return Err(ModelError::BrokenReference("effect piece"));
                    }
                }
                PieceChange::Recover { piece_id, .. } => {
                    if !self.displaced.contains_key(piece_id)
                        && !self.pieces.contains_key(piece_id)
                        && !candidate_piece_ids.contains(piece_id)
                    {
                        return Err(ModelError::BrokenReference("effect displaced piece"));
                    }
                }
            }
        }
        let mut added_forcing = BTreeSet::new();
        for item in &effect.add_forcing_items {
            if !added_forcing.insert(&item.forcing_id) {
                return Err(ModelError::DuplicateId("effect forcing item"));
            }
        }
        if effect.resolve_forcing_ids.iter().any(|forcing_id| {
            !self.forcing_items.contains_key(forcing_id) && !added_forcing.contains(forcing_id)
        }) {
            return Err(ModelError::BrokenReference("effect forcing item"));
        }
        if effect
            .activate_hypothesis_id
            .as_ref()
            .is_some_and(|id| !self.hypotheses.contains_key(id))
        {
            return Err(ModelError::BrokenReference("effect hypothesis"));
        }
        Ok(())
    }

    fn validate_action_metadata(&self, action: &Action) -> Result<(), ModelError> {
        if action.mandatory.is_some() && !action.reduction_exempt {
            return Err(ModelError::ActionMetadataInvariant);
        }
        if action.mandatory == Some(MandatoryClass::ForcingItem) && action.forcing_id.is_none() {
            return Err(ModelError::ActionMetadataInvariant);
        }
        if let Some(forcing_id) = &action.forcing_id {
            if action.mandatory != Some(MandatoryClass::ForcingItem)
                || !action.reduction_exempt
                || !action
                    .actual_effects()
                    .all(|effect| effect.resolve_forcing_ids.contains(forcing_id))
            {
                return Err(ModelError::ActionMetadataInvariant);
            }
        }

        let recover_changes: Vec<_> = action
            .actual_effects()
            .flat_map(|effect| effect.piece_changes.iter())
            .filter_map(|change| match change {
                PieceChange::Recover { piece_id, .. } => Some(piece_id),
                _ => None,
            })
            .collect();
        if action.kind == ActionKind::Recover {
            let Some(source_piece_id) = &action.source_piece_id else {
                return Err(ModelError::ActionMetadataInvariant);
            };
            let expected_effect_count = action.forecasts.len() + 1;
            if recover_changes.len() != expected_effect_count
                || recover_changes
                    .iter()
                    .any(|piece_id| *piece_id != source_piece_id)
            {
                return Err(ModelError::ActionMetadataInvariant);
            }
        } else if !recover_changes.is_empty() {
            return Err(ModelError::ActionMetadataInvariant);
        }
        Ok(())
    }

    #[must_use]
    pub fn identity(&self) -> PositionIdentity {
        PositionIdentity {
            signature: self.signature,
            position_sha256: self.position_sha256.clone(),
            provenance_sha256: self.provenance_sha256(),
        }
    }

    #[must_use]
    pub fn provenance_sha256(&self) -> Sha256 {
        Sha256::digest_serializable(&(&self.world_sha256, &self.policy_sha256, &self.versions))
            .unwrap_or_else(|_| Sha256::digest_bytes(b"invalid-provenance"))
    }

    pub fn refresh_identities(&mut self) -> Result<(), ModelError> {
        self.signature = self.recomputed_signature()?;
        self.position_sha256 = Sha256::digest_serializable(&PositionProjection::from(&*self))?;
        Ok(())
    }

    pub fn recomputed_signature(&self) -> Result<Signature64, ModelError> {
        Ok(self
            .signature_atoms()?
            .into_iter()
            .fold(Signature64::ZERO, Signature64::toggled))
    }

    pub fn recomputed_sha256(&self) -> Result<Sha256, ModelError> {
        Ok(Sha256::digest_serializable(&PositionProjection::from(
            self,
        ))?)
    }

    /// Exact loop-detection identity for evidence progress. Consumptive
    /// budgets are deliberately excluded so a costful action cycle cannot hide
    /// behind a different authoritative position digest. This hash is never a
    /// cache key or reuse authority.
    pub fn no_progress_sha256(&self) -> Result<Sha256, ModelError> {
        Ok(Sha256::digest_serializable(&NoProgressProjection::from(
            self,
        ))?)
    }

    pub fn validate_exact_identity(&self) -> Result<(), ModelError> {
        self.validate()?;
        if self.recomputed_signature()? != self.signature
            || self.recomputed_sha256()? != self.position_sha256
        {
            return Err(ModelError::IdentityMismatch);
        }
        Ok(())
    }

    /// Incrementally updates the advisory XOR signature after a validated
    /// mutation, then recomputes the exact canonical digest. Applying the same
    /// delta to the new signature restores the old signature on unapply.
    pub fn refresh_incremental_from(&mut self, previous: &Self) -> Result<(), ModelError> {
        self.refresh_advisory_signature_from(previous)?;
        self.refresh_exact_digest()?;
        debug_assert_eq!(self.signature, self.recomputed_signature()?);
        Ok(())
    }

    /// Hashes only changed signature atoms. Map membership is compared in key
    /// order, but unchanged entry bodies are not serialized or hashed.
    pub fn refresh_advisory_signature_from(&mut self, previous: &Self) -> Result<(), ModelError> {
        fn atom<T: Serialize + ?Sized>(domain: &str, value: &T) -> Result<Signature64, ModelError> {
            let bytes = crate::identity::canonical_json_bytes(value)?;
            Ok(Signature64::atom(domain, &bytes))
        }

        fn scalar_delta<T: Eq + Serialize + ?Sized>(
            delta: &mut SignatureDelta,
            domain: &str,
            old: &T,
            new: &T,
        ) -> Result<(), ModelError> {
            if old != new {
                delta.replace(atom(domain, old)?, atom(domain, new)?);
            }
            Ok(())
        }

        fn map_delta<K, V>(
            delta: &mut SignatureDelta,
            domain: &str,
            old: &BTreeMap<K, V>,
            new: &BTreeMap<K, V>,
        ) -> Result<(), ModelError>
        where
            K: Ord + Serialize,
            V: Eq + Serialize,
        {
            for (key, old_value) in old {
                match new.get(key) {
                    None => delta.toggle(atom(domain, &(key, old_value))?),
                    Some(new_value) if new_value != old_value => delta.replace(
                        atom(domain, &(key, old_value))?,
                        atom(domain, &(key, new_value))?,
                    ),
                    Some(_) => {}
                }
            }
            for (key, new_value) in new {
                if !old.contains_key(key) {
                    delta.toggle(atom(domain, &(key, new_value))?);
                }
            }
            Ok(())
        }

        let mut delta = SignatureDelta::empty();
        scalar_delta(
            &mut delta,
            "schema",
            &previous.schema_version,
            &self.schema_version,
        )?;
        scalar_delta(
            &mut delta,
            "world",
            &previous.world_sha256,
            &self.world_sha256,
        )?;
        scalar_delta(
            &mut delta,
            "policy",
            &previous.policy_sha256,
            &self.policy_sha256,
        )?;
        scalar_delta(&mut delta, "board", &previous.board, &self.board)?;
        scalar_delta(
            &mut delta,
            "side",
            &previous.side_to_move,
            &self.side_to_move,
        )?;
        scalar_delta(
            &mut delta,
            "epoch",
            &previous.evidence_epoch,
            &self.evidence_epoch,
        )?;
        scalar_delta(&mut delta, "budgets", &previous.budgets, &self.budgets)?;
        scalar_delta(&mut delta, "versions", &previous.versions, &self.versions)?;
        map_delta(&mut delta, "piece", &previous.pieces, &self.pieces)?;
        map_delta(
            &mut delta,
            "displaced",
            &previous.displaced,
            &self.displaced,
        )?;
        map_delta(
            &mut delta,
            "candidate",
            &previous.candidates,
            &self.candidates,
        )?;
        map_delta(
            &mut delta,
            "hypothesis",
            &previous.hypotheses,
            &self.hypotheses,
        )?;
        map_delta(
            &mut delta,
            "forcing",
            &previous.forcing_items,
            &self.forcing_items,
        )?;
        map_delta(
            &mut delta,
            "observation",
            &previous.observations,
            &self.observations,
        )?;
        map_delta(&mut delta, "action", &previous.actions, &self.actions)?;
        self.signature = delta.apply(previous.signature);
        Ok(())
    }

    pub fn refresh_exact_digest(&mut self) -> Result<(), ModelError> {
        self.position_sha256 = self.recomputed_sha256()?;
        Ok(())
    }

    fn signature_atoms(&self) -> Result<Vec<Signature64>, ModelError> {
        fn atom<T: Serialize + ?Sized>(domain: &str, value: &T) -> Result<Signature64, ModelError> {
            let bytes = crate::identity::canonical_json_bytes(value)?;
            Ok(Signature64::atom(domain, &bytes))
        }

        let mut atoms = vec![
            atom("schema", &self.schema_version)?,
            atom("world", &self.world_sha256)?,
            atom("policy", &self.policy_sha256)?,
            atom("board", &self.board)?,
            atom("side", &self.side_to_move)?,
            atom("epoch", &self.evidence_epoch)?,
            atom("budgets", &self.budgets)?,
            atom("versions", &self.versions)?,
        ];
        for entry in &self.pieces {
            atoms.push(atom("piece", &entry)?);
        }
        for entry in &self.displaced {
            atoms.push(atom("displaced", &entry)?);
        }
        for entry in &self.candidates {
            atoms.push(atom("candidate", &entry)?);
        }
        for entry in &self.hypotheses {
            atoms.push(atom("hypothesis", &entry)?);
        }
        for entry in &self.forcing_items {
            atoms.push(atom("forcing", &entry)?);
        }
        for entry in &self.observations {
            atoms.push(atom("observation", &entry)?);
        }
        for entry in &self.actions {
            atoms.push(atom("action", &entry)?);
        }
        Ok(atoms)
    }

    #[must_use]
    pub fn unresolved_critical_forcing(&self) -> Vec<ForcingId> {
        self.forcing_items
            .values()
            .filter(|item| !item.resolved && item.severity == ForcingSeverity::Critical)
            .map(|item| item.forcing_id.clone())
            .collect()
    }

    #[must_use]
    pub fn action_is_legal(&self, action: &Action) -> bool {
        let source_piece = action.source_piece_id.as_ref().and_then(|piece_id| {
            self.pieces
                .get(piece_id)
                .or_else(|| self.displaced.get(piece_id).map(|item| &item.piece))
        });
        let source_binding_valid = match &action.source_piece_id {
            Some(piece_id) if action.kind == ActionKind::Recover => {
                self.displaced.get(piece_id).is_some_and(|displaced| {
                    displaced.piece.source_sha256 == action.precondition_sha256
                })
            }
            Some(piece_id) => self
                .pieces
                .get(piece_id)
                .is_some_and(|piece| piece.source_sha256 == action.precondition_sha256),
            None => {
                let direct = CandidateId::new(action.action_id.as_str())
                    .ok()
                    .and_then(|candidate_id| self.candidates.get(&candidate_id))
                    .filter(|candidate| candidate.action_ids.contains(&action.action_id));
                if let Some(candidate) = direct {
                    candidate.piece.source_sha256 == action.precondition_sha256
                        && action.mandatory == candidate.piece.mandatory
                        && action.authority == candidate.piece.authority
                        && (action.mandatory.is_none() || action.reduction_exempt)
                } else {
                    let mut bindings = self
                        .candidates
                        .values()
                        .filter(|candidate| candidate.action_ids.contains(&action.action_id));
                    match (bindings.next(), bindings.next()) {
                        (Some(candidate), None) => {
                            candidate.piece.source_sha256 == action.precondition_sha256
                                && action.mandatory == candidate.piece.mandatory
                                && action.authority == candidate.piece.authority
                                && (action.mandatory.is_none() || action.reduction_exempt)
                        }
                        (None, None) => matches!(
                            action.kind,
                            ActionKind::Mature
                                | ActionKind::Relane
                                | ActionKind::ResolveContradiction
                                | ActionKind::Evict
                                | ActionKind::Recover
                                | ActionKind::Promote
                                | ActionKind::SwitchHypothesis
                                | ActionKind::AskOwner
                                | ActionKind::Stop
                        ),
                        _ => false,
                    }
                }
            }
        };
        let metadata_binding_valid = action.kind != ActionKind::Inspect
            || source_piece.is_none_or(|piece| {
                action.mandatory == piece.mandatory
                    && action.authority == piece.authority
                    && (action.mandatory.is_none() || action.reduction_exempt)
            });
        action.actor == self.side_to_move
            && action.expected_epoch == self.evidence_epoch
            && self.budgets.can_afford(action.cost)
            && action.forcing_id.as_ref().is_none_or(|id| {
                self.forcing_items
                    .get(id)
                    .is_some_and(|item| !item.resolved)
            })
            && source_binding_valid
            && metadata_binding_valid
            && self.semantic_action_is_legal(action, source_piece)
            && self.effect_is_legal_for_action(&action.action_id, &action.effect)
            && action.forecasts.iter().all(|forecast| {
                self.effect_is_legal_for_action(&action.action_id, &forecast.effect)
            })
    }

    fn semantic_action_is_legal(&self, action: &Action, source_piece: Option<&Piece>) -> bool {
        if action.kind == ActionKind::Inspect {
            let target_valid = if let Some(source) = source_piece {
                action.target == Some(source.square)
            } else if let Ok(candidate_id) = CandidateId::new(action.action_id.as_str())
                && let Some(candidate) = self.candidates.get(&candidate_id)
                && candidate.action_ids.contains(&action.action_id)
            {
                action.target == Some(candidate.piece.square)
            } else {
                let mut bindings = self
                    .candidates
                    .values()
                    .filter(|candidate| candidate.action_ids.contains(&action.action_id));
                matches!((bindings.next(), bindings.next()), (Some(candidate), None) if action.target == Some(candidate.piece.square))
            };
            if !target_valid {
                return false;
            }
        }
        action.actual_effects().all(|effect| {
            let changes = &effect.piece_changes;
            let typed_changes_valid = changes.iter().all(|change| match change {
                PieceChange::Admit { candidate_id } => {
                    action.kind == ActionKind::Inspect
                        && action.source_piece_id.is_none()
                        && self.candidates.get(candidate_id).is_some_and(|candidate| {
                            candidate.action_ids.contains(&action.action_id)
                                && action.target == Some(candidate.piece.square)
                                && action.precondition_sha256 == candidate.piece.source_sha256
                                && action.mandatory == candidate.piece.mandatory
                                && action.authority == candidate.piece.authority
                                && (action.mandatory.is_none() || action.reduction_exempt)
                        })
                }
                PieceChange::Move { piece_id, to } => {
                    matches!(action.kind, ActionKind::Mature | ActionKind::Relane)
                        && source_piece.is_some_and(|source| {
                            piece_id == &source.piece_id && action.target == Some(*to)
                        })
                }
                PieceChange::Capture { piece_id, to } => {
                    matches!(
                        action.kind,
                        ActionKind::Challenge | ActionKind::ResolveContradiction
                    ) && source_piece.is_some_and(|source| {
                        piece_id == &source.piece_id && action.target == Some(*to)
                    })
                }
                PieceChange::Evict { piece_id } => {
                    action.kind == ActionKind::Evict
                        && source_piece.is_some_and(|source| {
                            piece_id == &source.piece_id && action.target == Some(source.square)
                        })
                }
                PieceChange::Promote { piece_id, role } => {
                    action.kind == ActionKind::Promote
                        && source_piece.is_some_and(|source| {
                            piece_id == &source.piece_id
                                && action.target == Some(source.square)
                                && source.role == PieceRole::Pawn
                                && source.mandatory != Some(MandatoryClass::OwnerAuthority)
                                && matches!(
                                    role,
                                    PieceRole::Bishop | PieceRole::Rook | PieceRole::Queen
                                )
                        })
                }
                PieceChange::Recover { piece_id, to } => {
                    action.kind == ActionKind::Recover
                        && action.target == Some(*to)
                        && action.source_piece_id.as_ref() == Some(piece_id)
                        && self.displaced.contains_key(piece_id)
                }
            });
            if !typed_changes_valid {
                return false;
            }
            match action.kind {
                ActionKind::Mature => {
                    changes.len() == 1
                        && source_piece.is_some_and(|source| {
                            action.target.is_some_and(|target| {
                                target.lane == source.square.lane
                                    && target.maturity > source.square.maturity
                            })
                        })
                }
                ActionKind::Relane => {
                    changes.len() == 1
                        && source_piece.is_some_and(|source| {
                            action.target.is_some_and(|target| {
                                target.lane != source.square.lane
                                    && target.maturity == source.square.maturity
                            })
                        })
                }
                ActionKind::Promote | ActionKind::Evict | ActionKind::Recover => changes.len() == 1,
                _ => true,
            }
        })
    }

    /// Simulates one bounded effect in order so malformed forecast branches
    /// cannot enter acquisition and fail after partially mutating search state.
    fn effect_is_legal_for_action(&self, action_id: &ActionId, effect: &ActionEffect) -> bool {
        // Most compiler-generated Inspect actions are metadata-only and carry
        // no state transition. Avoid cloning every pool/map for this common
        // case; the reference and precondition checks above still gate them.
        if effect.piece_changes.is_empty()
            && effect.resolve_forcing_ids.is_empty()
            && effect.add_forcing_items.is_empty()
            && effect.activate_hypothesis_id.is_none()
        {
            return true;
        }
        let mut pieces = self.pieces.clone();
        let mut displaced = self.displaced.clone();
        let mut candidates = self.candidates.clone();
        let mut forcing_items = self.forcing_items.clone();
        let mut occupied: BTreeMap<Square, PieceId> = pieces
            .values()
            .map(|piece| (piece.square, piece.piece_id.clone()))
            .collect();

        for change in &effect.piece_changes {
            match change {
                PieceChange::Admit { candidate_id } => {
                    let Some(candidate) = candidates.remove(candidate_id) else {
                        return false;
                    };
                    if !candidate.action_ids.contains(action_id)
                        || occupied.contains_key(&candidate.piece.square)
                        || pieces.contains_key(&candidate.piece.piece_id)
                        || displaced.contains_key(&candidate.piece.piece_id)
                    {
                        return false;
                    }
                    occupied.insert(candidate.piece.square, candidate.piece.piece_id.clone());
                    pieces.insert(candidate.piece.piece_id.clone(), candidate.piece);
                }
                PieceChange::Move { piece_id, to } => {
                    let Some(piece) = pieces.get_mut(piece_id) else {
                        return false;
                    };
                    if piece.square == *to || occupied.contains_key(to) {
                        return false;
                    }
                    occupied.remove(&piece.square);
                    occupied.insert(*to, piece_id.clone());
                    piece.square = *to;
                }
                PieceChange::Capture { piece_id, to } => {
                    let Some(actor) = pieces.get(piece_id) else {
                        return false;
                    };
                    let Some(displaced_id) = occupied.get(to).cloned() else {
                        return false;
                    };
                    if actor.square == *to
                        || displaced_id == *piece_id
                        || pieces
                            .get(&displaced_id)
                            .is_none_or(|target| target.mandatory.is_some())
                    {
                        return false;
                    }
                    let from = actor.square;
                    let Some(mut actor) = pieces.remove(piece_id) else {
                        return false;
                    };
                    let Some(target) = pieces.remove(&displaced_id) else {
                        return false;
                    };
                    occupied.remove(&from);
                    occupied.insert(*to, piece_id.clone());
                    actor.square = *to;
                    pieces.insert(piece_id.clone(), actor);
                    displaced.insert(
                        displaced_id,
                        DisplacedPiece {
                            piece: target,
                            reason: DisplacementReason::Capture,
                            evidence_epoch: self.evidence_epoch,
                            action_id: action_id.clone(),
                        },
                    );
                }
                PieceChange::Evict { piece_id } => {
                    let Some(piece) = pieces.remove(piece_id) else {
                        return false;
                    };
                    if piece.mandatory.is_some() {
                        return false;
                    }
                    occupied.remove(&piece.square);
                    displaced.insert(
                        piece_id.clone(),
                        DisplacedPiece {
                            piece,
                            reason: DisplacementReason::Evict,
                            evidence_epoch: self.evidence_epoch,
                            action_id: action_id.clone(),
                        },
                    );
                }
                PieceChange::Promote { piece_id, role } => {
                    let Some(piece) = pieces.get_mut(piece_id) else {
                        return false;
                    };
                    piece.role = *role;
                }
                PieceChange::Recover { piece_id, to } => {
                    let Some(mut recovered) = displaced.remove(piece_id) else {
                        return false;
                    };
                    if occupied.contains_key(to) || pieces.contains_key(piece_id) {
                        return false;
                    }
                    recovered.piece.square = *to;
                    occupied.insert(*to, piece_id.clone());
                    pieces.insert(piece_id.clone(), recovered.piece);
                }
            }
        }
        for forcing_id in &effect.resolve_forcing_ids {
            let Some(item) = forcing_items.get_mut(forcing_id) else {
                return false;
            };
            item.resolved = true;
        }
        for item in &effect.add_forcing_items {
            if forcing_items
                .insert(item.forcing_id.clone(), item.clone())
                .is_some()
            {
                return false;
            }
        }
        if effect
            .activate_hypothesis_id
            .as_ref()
            .is_some_and(|id| !self.hypotheses.contains_key(id))
        {
            return false;
        }
        true
    }

    #[must_use]
    pub fn legal_action_ids(&self) -> Vec<ActionId> {
        self.actions
            .values()
            .filter(|action| self.action_is_legal(action))
            .map(|action| action.action_id.clone())
            .collect()
    }
}

#[derive(Serialize)]
struct PositionProjection<'a> {
    schema_version: &'a str,
    world_sha256: &'a Sha256,
    policy_sha256: &'a Sha256,
    board: &'a Board,
    pieces: &'a BTreeMap<PieceId, Piece>,
    displaced: &'a BTreeMap<PieceId, DisplacedPiece>,
    candidates: &'a BTreeMap<CandidateId, Candidate>,
    hypotheses: &'a BTreeMap<HypothesisId, Hypothesis>,
    forcing_items: &'a BTreeMap<ForcingId, ForcingItem>,
    observations: &'a BTreeMap<ObservationId, Observation>,
    actions: &'a BTreeMap<ActionId, Action>,
    side_to_move: ArgumentRole,
    evidence_epoch: u64,
    budgets: BudgetState,
    versions: &'a EngineVersions,
}

impl<'a> From<&'a Position> for PositionProjection<'a> {
    fn from(position: &'a Position) -> Self {
        Self {
            schema_version: &position.schema_version,
            world_sha256: &position.world_sha256,
            policy_sha256: &position.policy_sha256,
            board: &position.board,
            pieces: &position.pieces,
            displaced: &position.displaced,
            candidates: &position.candidates,
            hypotheses: &position.hypotheses,
            forcing_items: &position.forcing_items,
            observations: &position.observations,
            actions: &position.actions,
            side_to_move: position.side_to_move,
            evidence_epoch: position.evidence_epoch,
            budgets: position.budgets,
            versions: &position.versions,
        }
    }
}

#[derive(Serialize)]
struct NoProgressProjection<'a> {
    schema_version: &'a str,
    world_sha256: &'a Sha256,
    policy_sha256: &'a Sha256,
    board: &'a Board,
    pieces: &'a BTreeMap<PieceId, Piece>,
    displaced: &'a BTreeMap<PieceId, DisplacedPiece>,
    candidates: &'a BTreeMap<CandidateId, Candidate>,
    hypotheses: &'a BTreeMap<HypothesisId, Hypothesis>,
    forcing_items: &'a BTreeMap<ForcingId, ForcingItem>,
    observations: &'a BTreeMap<ObservationId, Observation>,
    actions: &'a BTreeMap<ActionId, Action>,
    side_to_move: ArgumentRole,
    evidence_epoch: u64,
    versions: &'a EngineVersions,
}

impl<'a> From<&'a Position> for NoProgressProjection<'a> {
    fn from(position: &'a Position) -> Self {
        Self {
            schema_version: &position.schema_version,
            world_sha256: &position.world_sha256,
            policy_sha256: &position.policy_sha256,
            board: &position.board,
            pieces: &position.pieces,
            displaced: &position.displaced,
            candidates: &position.candidates,
            hypotheses: &position.hypotheses,
            forcing_items: &position.forcing_items,
            observations: &position.observations,
            actions: &position.actions,
            side_to_move: position.side_to_move,
            evidence_epoch: position.evidence_epoch,
            versions: &position.versions,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SearchMode {
    Verification,
    Acquisition,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SearchLimits {
    pub max_nodes: u64,
    pub max_depth: u16,
    pub quiescence_depth: u16,
    pub multipv: u16,
    pub tt_entries: usize,
    pub beam_width: usize,
    pub acquisition_horizon: u16,
    pub max_forecasts_per_action: usize,
    pub repetition_threshold: u16,
    pub cancel_poll_nodes: u16,
    pub soft_time_ms: Option<u64>,
    pub hard_time_ms: Option<u64>,
}

impl Default for SearchLimits {
    fn default() -> Self {
        Self {
            max_nodes: 100_000,
            max_depth: 6,
            quiescence_depth: 4,
            multipv: 1,
            tt_entries: 16_384,
            beam_width: 16,
            acquisition_horizon: 3,
            max_forecasts_per_action: 8,
            repetition_threshold: 3,
            cancel_poll_nodes: 64,
            soft_time_ms: None,
            hard_time_ms: None,
        }
    }
}

impl SearchLimits {
    pub fn validate(&self) -> Result<(), ModelError> {
        if self.max_nodes == 0
            || self.max_nodes > 1_000_000_000
            || self.max_depth == 0
            || self.max_depth > 128
            || self.quiescence_depth > 64
            || self.multipv == 0
            || self.multipv > 256
            || self.tt_entries == 0
            || self.tt_entries > 16_777_216
            || self.beam_width == 0
            || self.beam_width > 4_096
            || self.acquisition_horizon == 0
            || self.acquisition_horizon > 64
            || self.max_forecasts_per_action == 0
            || self.max_forecasts_per_action > 1_024
            || self.repetition_threshold < 2
            || self.repetition_threshold > 256
            || self.cancel_poll_nodes == 0
            || self.cancel_poll_nodes > 256
            || self.soft_time_ms.is_some_and(|value| value > 86_400_000)
            || self.hard_time_ms.is_some_and(|value| value > 86_400_000)
        {
            return Err(ModelError::InvalidSearchLimits);
        }
        if self
            .hard_time_ms
            .zip(self.soft_time_ms)
            .is_some_and(|(hard, soft)| hard < soft)
        {
            return Err(ModelError::InvalidSearchLimits);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SearchRequest {
    pub mode: SearchMode,
    pub limits: SearchLimits,
    #[serde(default)]
    pub searchmoves: BTreeSet<ActionId>,
}

#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TtStats {
    pub probes: u64,
    pub stores: u64,
    pub hits: u64,
    pub misses: u64,
    pub collisions: u64,
    pub rejected_moves: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SearchTermination {
    Completed,
    SoftTime,
    HardTime,
    NodeLimit,
    ActionBudget,
    TokenBudget,
    SpendBudget,
    Canceled,
    Repetition,
    Unknown,
    Unsafe,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PvStep {
    pub action_id: ActionId,
    pub conditional_on: Option<OutcomeId>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RankedLine {
    pub rank: u16,
    pub score: ScoreBreakdown,
    pub pv: Vec<PvStep>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RepetitionReport {
    pub evidence_epoch: u64,
    pub count: u16,
    pub action_stream_sha256: Sha256,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SearchProgress {
    pub mode: SearchMode,
    pub depth: u16,
    pub completed_iteration: u16,
    pub nodes: u64,
    pub score: Option<ScoreBreakdown>,
    pub tt: TtStats,
    pub threats: Vec<ForcingId>,
    pub position_sha256: Sha256,
    pub world_sha256: Sha256,
    pub policy_sha256: Sha256,
    pub lines: Vec<RankedLine>,
    pub cancellation_polls: u64,
    pub cancellation_poll_node_bound: u16,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SearchResult {
    pub mode: SearchMode,
    pub completed_depth: u16,
    pub completed_iteration: u16,
    pub nodes: u64,
    pub termination: SearchTermination,
    pub score: Option<ScoreBreakdown>,
    pub lines: Vec<RankedLine>,
    pub threats: Vec<ForcingId>,
    /// Exact repetition that either reaches the selected principal line or
    /// changes the root decision by suppressing a known no-progress action.
    pub repetition: Option<RepetitionReport>,
    /// Diagnostic-only repetition encountered on any explored line. This does
    /// not by itself characterize the selected result or termination.
    #[serde(default)]
    pub encountered_repetition: Option<RepetitionReport>,
    pub evidence_epoch: u64,
    pub tt: TtStats,
    pub position_sha256: Sha256,
    pub world_sha256: Sha256,
    pub pack_sha256: Option<Sha256>,
    pub policy_sha256: Sha256,
    pub cancellation_polls: u64,
    pub cancellation_poll_node_bound: u16,
    pub result_sha256: Sha256,
}

impl SearchResult {
    #[must_use]
    pub fn recommended_action_ids(&self) -> Vec<ActionId> {
        if self.completed_depth > 0
            && !matches!(
                self.termination,
                SearchTermination::Canceled
                    | SearchTermination::Repetition
                    | SearchTermination::Unsafe
            )
        {
            self.lines
                .iter()
                .filter_map(|line| line.pv.first().map(|step| step.action_id.clone()))
                .collect()
        } else {
            Vec::new()
        }
    }

    pub fn recomputed_result_sha256(&self) -> Result<Sha256, IdentityError> {
        Sha256::digest_serializable(&SearchResultProjection::from(self))
    }

    pub fn validate_result_sha256(&self) -> Result<(), IdentityError> {
        if self.recomputed_result_sha256()? == self.result_sha256 {
            Ok(())
        } else {
            Err(IdentityError::DigestMismatch)
        }
    }

    /// Binds an installed pack to this advisory result and refreshes the exact
    /// result digest. The prior binding is restored if canonicalization fails.
    pub fn bind_pack_sha256(&mut self, pack_sha256: Sha256) -> Result<(), IdentityError> {
        let previous_pack = self.pack_sha256.replace(pack_sha256);
        let previous_result = self.result_sha256.clone();
        match self.recomputed_result_sha256() {
            Ok(result_sha256) => {
                self.result_sha256 = result_sha256;
                Ok(())
            }
            Err(error) => {
                self.pack_sha256 = previous_pack;
                self.result_sha256 = previous_result;
                Err(error)
            }
        }
    }
}

#[derive(Serialize)]
struct SearchResultProjection<'a> {
    mode: SearchMode,
    completed_depth: u16,
    completed_iteration: u16,
    nodes: u64,
    termination: SearchTermination,
    score: &'a Option<ScoreBreakdown>,
    lines: &'a [RankedLine],
    threats: &'a [ForcingId],
    repetition: &'a Option<RepetitionReport>,
    encountered_repetition: &'a Option<RepetitionReport>,
    evidence_epoch: u64,
    tt: TtStats,
    position_sha256: &'a Sha256,
    world_sha256: &'a Sha256,
    pack_sha256: &'a Option<Sha256>,
    policy_sha256: &'a Sha256,
    cancellation_polls: u64,
    cancellation_poll_node_bound: u16,
}

impl<'a> From<&'a SearchResult> for SearchResultProjection<'a> {
    fn from(result: &'a SearchResult) -> Self {
        Self {
            mode: result.mode,
            completed_depth: result.completed_depth,
            completed_iteration: result.completed_iteration,
            nodes: result.nodes,
            termination: result.termination,
            score: &result.score,
            lines: &result.lines,
            threats: &result.threats,
            repetition: &result.repetition,
            encountered_repetition: &result.encountered_repetition,
            evidence_epoch: result.evidence_epoch,
            tt: result.tt,
            position_sha256: &result.position_sha256,
            world_sha256: &result.world_sha256,
            pack_sha256: &result.pack_sha256,
            policy_sha256: &result.policy_sha256,
            cancellation_polls: result.cancellation_polls,
            cancellation_poll_node_bound: result.cancellation_poll_node_bound,
        }
    }
}

fn validate_stable_id(kind: &'static str, value: &str) -> Result<(), ModelError> {
    if value.is_empty()
        || value.len() > MAX_STABLE_ID_BYTES
        || value.starts_with('/')
        || (value.len() >= 3
            && value.as_bytes()[0].is_ascii_alphabetic()
            && value.as_bytes()[1] == b':'
            && matches!(value.as_bytes()[2], b'/' | b'\\'))
        || value
            .split('/')
            .any(|component| component.is_empty() || matches!(component, "." | ".."))
        || !value.bytes().all(|byte| {
            byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b':' | b'-' | b'/')
        })
    {
        return Err(ModelError::InvalidStableId(kind));
    }
    Ok(())
}

fn collect_unique<T, K: Ord>(
    values: Vec<T>,
    key: impl Fn(&T) -> K,
    kind: &'static str,
) -> Result<BTreeMap<K, T>, ModelError> {
    let mut output = BTreeMap::new();
    for value in values {
        if output.insert(key(&value), value).is_some() {
            return Err(ModelError::DuplicateId(kind));
        }
    }
    Ok(output)
}

#[derive(Debug)]
pub enum ModelError {
    InvalidStableId(&'static str),
    DuplicateId(&'static str),
    DuplicateForecast,
    ProbabilityOverflow,
    InvalidProbabilityTotal(u32),
    BudgetExceeded,
    InvalidSearchLimits,
    CollectionLimit,
    OwnerKingInvariant,
    ActiveCandidateOverlap,
    BrokenReference(&'static str),
    MapKeyMismatch,
    BoardPieceMismatch,
    DisplacedPieceInvariant,
    ActionMetadataInvariant,
    Board(crate::board::BoardError),
    UnsupportedSchema(String),
    Identity(crate::identity::IdentityError),
    IdentityMismatch,
}

impl fmt::Display for ModelError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidStableId(kind) => write!(formatter, "invalid {kind} stable ID"),
            Self::DuplicateId(kind) => write!(formatter, "duplicate {kind} ID"),
            Self::DuplicateForecast => formatter.write_str("duplicate acquisition forecast"),
            Self::ProbabilityOverflow => formatter.write_str("forecast probability overflow"),
            Self::InvalidProbabilityTotal(total) => write!(
                formatter,
                "forecast probabilities sum to {total}, expected {PROBABILITY_SCALE}"
            ),
            Self::BudgetExceeded => formatter.write_str("action exceeds remaining budget"),
            Self::InvalidSearchLimits => formatter.write_str("invalid search limits"),
            Self::CollectionLimit => formatter.write_str("position collection exceeds v1 bound"),
            Self::OwnerKingInvariant => {
                formatter.write_str("position must contain exactly one mandatory owner King")
            }
            Self::ActiveCandidateOverlap => {
                formatter.write_str("piece cannot be active and off-board candidate")
            }
            Self::BrokenReference(kind) => write!(formatter, "broken {kind} reference"),
            Self::MapKeyMismatch => {
                formatter.write_str("map key does not match contained stable ID")
            }
            Self::BoardPieceMismatch => {
                formatter.write_str("board cells and active piece records disagree")
            }
            Self::DisplacedPieceInvariant => formatter.write_str(
                "displaced piece must be off-board, unique, and bound to a current evidence epoch",
            ),
            Self::ActionMetadataInvariant => formatter.write_str(
                "action mandatory, forcing, recovery, and reduction metadata are inconsistent",
            ),
            Self::Board(error) => write!(formatter, "invalid board: {error}"),
            Self::UnsupportedSchema(schema) => write!(formatter, "unsupported schema {schema}"),
            Self::Identity(error) => write!(formatter, "identity error: {error}"),
            Self::IdentityMismatch => {
                formatter.write_str("position signature or exact digest does not match state")
            }
        }
    }
}

impl std::error::Error for ModelError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Identity(error) => Some(error),
            Self::Board(error) => Some(error),
            _ => None,
        }
    }
}

impl From<crate::identity::IdentityError> for ModelError {
    fn from(error: crate::identity::IdentityError) -> Self {
        Self::Identity(error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::{BoardTransition, Lane, Maturity};
    use crate::eval::EvalFeatures;

    fn digest(byte: u8) -> Sha256 {
        Sha256::from_hex(format!("{byte:02x}").repeat(32)).expect("fixture digest")
    }

    fn minimal_position() -> Position {
        let piece_id = PieceId::new("owner-goal").expect("fixture ID");
        let square = Square::new(Lane::A, Maturity::LOCKED);
        let piece = Piece {
            piece_id: piece_id.clone(),
            evidence_id: EvidenceId::new("owner-evidence").expect("fixture ID"),
            source_sha256: digest(1),
            square,
            role: PieceRole::King,
            side: ArgumentRole::Builder,
            mandatory: Some(MandatoryClass::OwnerAuthority),
            authority: AuthorityLevel::Owner,
            trust: TrustLevel::Trusted,
            estimated_bytes: 1,
            estimated_tokens: 1,
            forcing_ids: BTreeSet::new(),
            eval_features: EvalFeatures::default(),
        };
        let board = Board::empty()
            .transition(&BoardTransition::Admit {
                piece_id: piece_id.as_str().to_owned(),
                to: square,
            })
            .expect("fixture board")
            .0;
        Position::from_compiler(PositionSeed {
            world_sha256: digest(2),
            policy_sha256: digest(3),
            board,
            pieces: vec![piece],
            displaced: Vec::new(),
            candidates: Vec::new(),
            hypotheses: Vec::new(),
            forcing_items: Vec::new(),
            observations: Vec::new(),
            actions: Vec::new(),
            side_to_move: ArgumentRole::Builder,
            evidence_epoch: 0,
            budgets: BudgetState::default(),
            versions: EngineVersions::default(),
        })
        .expect("minimal position")
    }

    #[test]
    fn stable_ids_reject_whitespace_and_absolute_paths() {
        assert!(ActionId::new("run-test:unit").is_ok());
        assert!(ActionId::new("contains space").is_err());
        assert!(ActionId::new("/Users/example").is_err());
        assert!(ActionId::new("C:/Users/example").is_err());
        assert!(ActionId::new("safe/../escape").is_err());
    }

    #[test]
    fn search_limits_enforce_documented_cancellation_bound() {
        assert!(SearchLimits::default().validate().is_ok());
        let invalid = SearchLimits {
            cancel_poll_nodes: 257,
            ..SearchLimits::default()
        };
        assert!(invalid.validate().is_err());
    }

    #[test]
    fn budget_spend_is_checked() {
        let mut budget = BudgetState {
            actions_remaining: 1,
            tokens_remaining: 10,
            spend_micros_remaining: 2,
        };
        let cost = ActionCost {
            actions: 1,
            tokens: 10,
            spend_micros: 2,
        };
        assert!(budget.spend(cost).is_ok());
        assert!(matches!(
            budget.spend(cost),
            Err(ModelError::BudgetExceeded)
        ));
    }

    #[test]
    fn deserialization_rejects_forged_exact_identity() {
        let position = minimal_position();
        let mut value = serde_json::to_value(position).expect("serialize fixture");
        value["signature"] = serde_json::Value::String("0000000000000000".to_owned());
        assert!(serde_json::from_value::<Position>(value).is_err());
    }

    #[test]
    fn validation_rejects_map_key_and_effect_reference_mismatches() {
        let mut key_mismatch = minimal_position();
        let owner_id = PieceId::new("owner-goal").expect("fixture ID");
        let owner = key_mismatch.pieces.remove(&owner_id).expect("owner exists");
        key_mismatch
            .pieces
            .insert(PieceId::new("wrong-key").expect("fixture ID"), owner);
        assert!(matches!(
            key_mismatch.validate(),
            Err(ModelError::MapKeyMismatch)
        ));

        let mut broken_effect = minimal_position();
        let action_id = ActionId::new("broken-effect").expect("fixture ID");
        broken_effect.actions.insert(
            action_id.clone(),
            Action {
                action_id,
                kind: ActionKind::Mature,
                actor: ArgumentRole::Builder,
                target: None,
                source_piece_id: Some(owner_id),
                mandatory: None,
                forcing_id: None,
                authority: AuthorityLevel::Direct,
                reduction_exempt: false,
                expected_epoch: 0,
                precondition_sha256: digest(1),
                cost: ActionCost::default(),
                effect: ActionEffect {
                    piece_changes: vec![PieceChange::Admit {
                        candidate_id: CandidateId::new("missing").expect("fixture ID"),
                    }],
                    ..ActionEffect::default()
                },
                forecasts: Vec::new(),
            },
        );
        assert!(matches!(
            broken_effect.validate(),
            Err(ModelError::BrokenReference("effect candidate"))
        ));
    }

    #[test]
    fn validation_rejects_duplicate_piece_pools_and_broken_forcing_links() {
        let mut duplicate = minimal_position();
        let mut candidate_piece = duplicate
            .pieces
            .values()
            .next()
            .expect("owner exists")
            .clone();
        candidate_piece.piece_id = PieceId::new("duplicate-candidate-piece").expect("fixture ID");
        candidate_piece.evidence_id =
            EvidenceId::new("duplicate-candidate-evidence").expect("fixture ID");
        candidate_piece.mandatory = None;
        candidate_piece.authority = AuthorityLevel::Direct;
        let first = Candidate {
            candidate_id: CandidateId::new("candidate-one").expect("fixture ID"),
            piece: candidate_piece.clone(),
            admission_priority: 1,
            action_ids: BTreeSet::new(),
        };
        let second = Candidate {
            candidate_id: CandidateId::new("candidate-two").expect("fixture ID"),
            piece: candidate_piece,
            admission_priority: 2,
            action_ids: BTreeSet::new(),
        };
        duplicate
            .candidates
            .insert(first.candidate_id.clone(), first);
        duplicate
            .candidates
            .insert(second.candidate_id.clone(), second);
        duplicate
            .refresh_identities()
            .expect("hash malformed fixture exactly");
        assert!(matches!(
            duplicate.validate(),
            Err(ModelError::DuplicateId("piece identity across pools"))
        ));
        let serialized = serde_json::to_value(&duplicate).expect("serialize malformed fixture");
        assert!(serde_json::from_value::<Position>(serialized).is_err());

        let mut broken_forcing = minimal_position();
        broken_forcing
            .pieces
            .values_mut()
            .next()
            .expect("owner exists")
            .forcing_ids
            .insert(ForcingId::new("missing-forcing").expect("fixture ID"));
        assert!(matches!(
            broken_forcing.validate(),
            Err(ModelError::BrokenReference("piece forcing item"))
        ));
    }

    #[test]
    fn validation_rejects_duplicate_candidate_action_bindings() {
        let mut position = minimal_position();
        let shared_action_id = ActionId::new("shared-candidate-action").expect("fixture ID");
        for suffix in ["one", "two"] {
            let candidate_id =
                CandidateId::new(format!("candidate-{suffix}")).expect("fixture candidate ID");
            let piece_id =
                PieceId::new(format!("candidate-piece-{suffix}")).expect("fixture piece ID");
            position.candidates.insert(
                candidate_id.clone(),
                Candidate {
                    candidate_id,
                    piece: Piece {
                        piece_id,
                        evidence_id: EvidenceId::new(format!("candidate-evidence-{suffix}"))
                            .expect("fixture evidence ID"),
                        source_sha256: digest(if suffix == "one" { 10 } else { 11 }),
                        square: Square::new(Lane::B, Maturity::RAW),
                        role: PieceRole::Pawn,
                        side: ArgumentRole::Builder,
                        mandatory: None,
                        authority: AuthorityLevel::Direct,
                        trust: TrustLevel::Trusted,
                        estimated_bytes: 0,
                        estimated_tokens: 0,
                        forcing_ids: BTreeSet::new(),
                        eval_features: EvalFeatures::default(),
                    },
                    admission_priority: 0,
                    action_ids: BTreeSet::from([shared_action_id.clone()]),
                },
            );
        }
        position.actions.insert(
            shared_action_id.clone(),
            Action {
                action_id: shared_action_id,
                kind: ActionKind::Inspect,
                actor: ArgumentRole::Builder,
                target: Some(Square::new(Lane::B, Maturity::RAW)),
                source_piece_id: None,
                mandatory: None,
                forcing_id: None,
                authority: AuthorityLevel::Direct,
                reduction_exempt: false,
                expected_epoch: 0,
                precondition_sha256: digest(10),
                cost: ActionCost::default(),
                effect: ActionEffect::default(),
                forecasts: Vec::new(),
            },
        );
        assert!(matches!(
            position.validate(),
            Err(ModelError::DuplicateId("candidate action binding"))
        ));
    }

    #[test]
    fn validation_rejects_inconsistent_mandatory_action_metadata() {
        let mut position = minimal_position();
        let owner = position
            .pieces
            .values()
            .next()
            .expect("owner exists")
            .clone();
        let action_id = ActionId::new("unsafe-reducible").expect("fixture ID");
        position.actions.insert(
            action_id.clone(),
            Action {
                action_id,
                kind: ActionKind::Challenge,
                actor: ArgumentRole::Builder,
                target: None,
                source_piece_id: Some(owner.piece_id),
                mandatory: Some(MandatoryClass::Safety),
                forcing_id: None,
                authority: AuthorityLevel::Direct,
                reduction_exempt: false,
                expected_epoch: 0,
                precondition_sha256: owner.source_sha256,
                cost: ActionCost::default(),
                effect: ActionEffect::default(),
                forecasts: Vec::new(),
            },
        );
        assert!(matches!(
            position.validate(),
            Err(ModelError::ActionMetadataInvariant)
        ));
    }

    #[test]
    fn action_legality_rejects_effect_kind_mismatch() {
        let mut position = minimal_position();
        let owner = position
            .pieces
            .values()
            .next()
            .expect("owner exists")
            .clone();
        let action_id = ActionId::new("corrupt-inspect").expect("fixture ID");
        position.actions.insert(
            action_id.clone(),
            Action {
                action_id: action_id.clone(),
                kind: ActionKind::Inspect,
                actor: ArgumentRole::Builder,
                target: Some(Square::new(Lane::A, Maturity::ACCEPTED)),
                source_piece_id: Some(owner.piece_id.clone()),
                mandatory: owner.mandatory,
                forcing_id: None,
                authority: owner.authority,
                reduction_exempt: true,
                expected_epoch: 0,
                precondition_sha256: owner.source_sha256,
                cost: ActionCost::default(),
                effect: ActionEffect {
                    piece_changes: vec![PieceChange::Move {
                        piece_id: owner.piece_id,
                        to: Square::new(Lane::A, Maturity::ACCEPTED),
                    }],
                    ..ActionEffect::default()
                },
                forecasts: Vec::new(),
            },
        );
        assert!(!position.action_is_legal(&position.actions[&action_id]));
        let mut wrong_active_target = position.actions[&action_id].clone();
        wrong_active_target.effect = ActionEffect::default();
        assert!(!position.action_is_legal(&wrong_active_target));

        let candidate_id = CandidateId::new("candidate-corrupt").expect("fixture ID");
        let candidate_action_id = ActionId::new("candidate-corrupt").expect("fixture ID");
        let candidate_piece_id = PieceId::new("candidate-corrupt-piece").expect("fixture ID");
        let candidate_piece = Piece {
            piece_id: candidate_piece_id.clone(),
            evidence_id: EvidenceId::new("candidate-corrupt-evidence").expect("fixture ID"),
            source_sha256: digest(4),
            square: Square::new(Lane::B, Maturity::RAW),
            role: PieceRole::Pawn,
            side: ArgumentRole::Builder,
            mandatory: None,
            authority: AuthorityLevel::Direct,
            trust: TrustLevel::Trusted,
            estimated_bytes: 0,
            estimated_tokens: 0,
            forcing_ids: BTreeSet::new(),
            eval_features: EvalFeatures::default(),
        };
        position.candidates.insert(
            candidate_id.clone(),
            Candidate {
                candidate_id: candidate_id.clone(),
                piece: candidate_piece.clone(),
                admission_priority: 1,
                action_ids: BTreeSet::from([candidate_action_id.clone()]),
            },
        );
        let mut source_bound_admit = position.actions[&action_id].clone();
        source_bound_admit.target = Some(candidate_piece.square);
        source_bound_admit.effect = ActionEffect {
            piece_changes: vec![PieceChange::Admit {
                candidate_id: candidate_id.clone(),
            }],
            ..ActionEffect::default()
        };
        assert!(!position.action_is_legal(&source_bound_admit));
        let candidate_action = Action {
            action_id: candidate_action_id.clone(),
            kind: ActionKind::Inspect,
            actor: ArgumentRole::Builder,
            target: Some(Square::new(Lane::B, Maturity::RAW)),
            source_piece_id: None,
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: candidate_piece.source_sha256.clone(),
            cost: ActionCost::default(),
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Move {
                    piece_id: candidate_piece_id.clone(),
                    to: Square::new(Lane::B, Maturity::PARSED),
                }],
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        position
            .actions
            .insert(candidate_action.action_id.clone(), candidate_action);
        assert!(!position.action_is_legal(&position.actions[&candidate_action_id]));
        let mut wrong_candidate_target = position.actions[&candidate_action_id].clone();
        wrong_candidate_target.effect = ActionEffect::default();
        wrong_candidate_target.target = Some(Square::new(Lane::B, Maturity::PARSED));
        assert!(!position.action_is_legal(&wrong_candidate_target));
        for change in [
            PieceChange::Capture {
                piece_id: candidate_piece_id.clone(),
                to: Square::new(Lane::B, Maturity::PARSED),
            },
            PieceChange::Evict {
                piece_id: candidate_piece_id.clone(),
            },
            PieceChange::Recover {
                piece_id: candidate_piece_id,
                to: Square::new(Lane::B, Maturity::PARSED),
            },
        ] {
            position
                .actions
                .get_mut(&candidate_action_id)
                .expect("candidate action exists")
                .effect
                .piece_changes = vec![change];
            assert!(!position.action_is_legal(&position.actions[&candidate_action_id]));
        }
    }

    #[test]
    fn incremental_signature_handles_variable_entry_insertion_and_removal() {
        let original = minimal_position();
        let mut inserted = original.clone();
        let observation_id = ObservationId::new("observation-1").expect("fixture ID");
        inserted.observations.insert(
            observation_id.clone(),
            Observation {
                observation_id,
                action_id: ActionId::new("historical-action").expect("fixture ID"),
                outcome_sha256: digest(8),
                evidence_epoch: 0,
            },
        );
        inserted
            .refresh_incremental_from(&original)
            .expect("incremental insertion");
        assert_eq!(
            inserted.signature,
            inserted.recomputed_signature().expect("full signature")
        );
        assert_eq!(
            inserted.position_sha256,
            inserted.recomputed_sha256().expect("full digest")
        );

        let before_removal = inserted.clone();
        inserted.observations.clear();
        inserted
            .refresh_incremental_from(&before_removal)
            .expect("incremental removal");
        assert_eq!(inserted.signature, original.signature);
        assert_eq!(inserted.position_sha256, original.position_sha256);
    }
}
