//! Deterministic verification and acquisition search.
//!
//! Verification is an alternating Builder/Skeptic PVS game. Acquisition is a
//! separate integer value-of-information expectational planner; it never feeds
//! unknown outcomes into adversarial alpha-beta.

use std::cmp::Ordering as CmpOrdering;
use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use crate::eval::{EvalAccumulator, EvalError, EvalPolicy, EvalUndo, ScoreBreakdown};
use crate::identity::{PositionIdentity, Sha256, Signature64};
use crate::model::{
    Action, ActionId, ArgumentRole, AuthorityLevel, DisplacedPiece, DisplacementReason, ForcingId,
    Observation, ObservationId, OutcomeId, PieceChange, PvStep, RankedLine, RepetitionReport,
    SearchLimits, SearchMode, SearchProgress, SearchRequest, SearchResult, SearchTermination,
    TtStats,
};
use crate::model::{ModelError, Position};

const NEG_INFINITY: i64 = i64::MIN / 4;
const POS_INFINITY: i64 = i64::MAX / 4;
const UNSAFE_SCORE: i64 = NEG_INFINITY / 2;

/// Thread-safe cooperative cancellation. Search polls on its first node and at
/// most every `SearchLimits.cancel_poll_nodes` thereafter (never over 256).
#[derive(Clone, Debug, Default)]
pub struct CancellationToken(Arc<AtomicBool>);

impl CancellationToken {
    #[must_use]
    pub fn new() -> Self {
        Self::default()
    }

    pub fn cancel(&self) {
        self.0.store(true, Ordering::Release);
    }

    #[must_use]
    pub fn is_cancelled(&self) -> bool {
        self.0.load(Ordering::Acquire)
    }
}

pub trait SearchObserver {
    fn on_progress(&mut self, progress: &SearchProgress);
}

impl<F> SearchObserver for F
where
    F: FnMut(&SearchProgress),
{
    fn on_progress(&mut self, progress: &SearchProgress) {
        self(progress);
    }
}

struct NoopObserver;

impl SearchObserver for NoopObserver {
    fn on_progress(&mut self, _progress: &SearchProgress) {}
}

/// Stateful search service. Its transposition table may survive requests, but
/// exact position and provenance digests are checked on every probe.
pub struct SearchEngine {
    policy: EvalPolicy,
    tt: TranspositionTable,
    generation: u64,
    validated_root: Option<Position>,
}

impl SearchEngine {
    #[must_use]
    pub fn new(policy: EvalPolicy, tt_entries: usize) -> Self {
        Self {
            policy,
            tt: TranspositionTable::new(tt_entries.max(1)),
            generation: 0,
            validated_root: None,
        }
    }

    #[must_use]
    pub fn with_default_policy() -> Self {
        let limits = SearchLimits::default();
        Self::new(EvalPolicy::default(), limits.tt_entries)
    }

    pub fn search(
        &mut self,
        position: &Position,
        request: &SearchRequest,
        cancellation: &CancellationToken,
    ) -> Result<SearchResult, SearchError> {
        self.search_with_observer(position, request, cancellation, &mut NoopObserver)
    }

    pub fn search_with_observer(
        &mut self,
        position: &Position,
        request: &SearchRequest,
        cancellation: &CancellationToken,
        observer: &mut dyn SearchObserver,
    ) -> Result<SearchResult, SearchError> {
        request.limits.validate()?;
        if self.validated_root.as_ref() != Some(position) {
            position.validate()?;
            if position.recomputed_sha256()? != position.position_sha256
                || position.recomputed_signature()? != position.signature
            {
                return Err(SearchError::IdentityMismatch);
            }
            self.validated_root = Some(position.clone());
        }
        validate_searchmoves(position, &request.searchmoves)?;
        if self.tt.capacity() != request.limits.tt_entries {
            self.tt = TranspositionTable::new(request.limits.tt_entries);
        }
        self.tt.reset_stats();
        self.generation = self.generation.wrapping_add(1);

        let mut context = SearchContext::new(
            &request.limits,
            cancellation,
            observer,
            &mut self.tt,
            request.mode,
            self.generation,
        );
        if let Err(flow) = context.poll_control() {
            let outcome = match flow {
                SearchFlow::Stop(termination) => SearchOutcome {
                    completed: None,
                    termination,
                },
                SearchFlow::Fatal(error) => return Err(error),
            };
            return finalize_result(position, request.mode, outcome, &context);
        }
        let mut state = SearchState::new(position.clone(), self.policy)?;
        let outcome = match request.mode {
            SearchMode::Verification => verification_search(&mut state, request, &mut context)?,
            SearchMode::Acquisition => acquisition_search(&mut state, request, &mut context)?,
        };
        finalize_result(position, request.mode, outcome, &context)
    }

    /// Applies one real hash-bound acquisition outcome. Unlike conditional
    /// forecast plies, this advances the evidence epoch exactly once and
    /// invalidates the prior search frontier. Callers must invoke `search`
    /// again; no conditional continuation is accepted as observed truth.
    pub fn apply_observation(
        &self,
        position: &mut Position,
        action_id: &ActionId,
        expected_epoch: u64,
        observation_id: ObservationId,
        outcome_sha256: &Sha256,
    ) -> Result<ObservedUndo, SearchError> {
        if position.evidence_epoch != expected_epoch {
            return Err(SearchError::EvidenceEpochMismatch {
                expected: position.evidence_epoch,
                actual: expected_epoch,
            });
        }
        if position.observations.contains_key(&observation_id) {
            return Err(SearchError::DuplicateObservationId(observation_id));
        }
        let before = position.clone();
        let mut state = SearchState::new(position.clone(), self.policy)?;
        let action = state
            .position
            .actions
            .get(action_id)
            .cloned()
            .ok_or_else(|| SearchError::UnknownAction(action_id.clone()))?;
        let forecast = action
            .forecasts
            .iter()
            .find(|forecast| &forecast.outcome_sha256 == outcome_sha256);
        if !action.forecasts.is_empty() && forecast.is_none() {
            return Err(SearchError::UnknownObservedOutcome);
        }
        let observed_effect = forecast.map_or(&action.effect, |forecast| &forecast.effect);
        let admitted_candidates: BTreeSet<_> = observed_effect
            .piece_changes
            .iter()
            .filter_map(|change| match change {
                PieceChange::Admit { candidate_id } => Some(candidate_id.clone()),
                _ => None,
            })
            .collect();
        let search_undo =
            state.apply_acquisition(action_id, forecast.map(|forecast| &forecast.outcome_id))?;
        // This is the only transition that promotes a forecast to observation.
        state.position.evidence_epoch = state
            .position
            .evidence_epoch
            .checked_add(1)
            .ok_or(SearchError::Overflow)?;
        match state.position.observations.entry(observation_id.clone()) {
            std::collections::btree_map::Entry::Vacant(entry) => {
                entry.insert(Observation {
                    observation_id,
                    action_id: action_id.clone(),
                    outcome_sha256: outcome_sha256.clone(),
                    evidence_epoch: state.position.evidence_epoch,
                });
            }
            std::collections::btree_map::Entry::Occupied(_) => {
                return Err(SearchError::DuplicateObservationId(observation_id));
            }
        }
        for pending in state.position.actions.values_mut() {
            if pending.expected_epoch == expected_epoch {
                pending.expected_epoch = state.position.evidence_epoch;
            }
        }
        state.position.actions.retain(|pending_id, pending| {
            pending_id != action_id
                && !pending
                    .effect
                    .piece_changes
                    .iter()
                    .chain(
                        pending
                            .forecasts
                            .iter()
                            .flat_map(|forecast| &forecast.effect.piece_changes),
                    )
                    .any(|change| {
                        matches!(
                            change,
                            PieceChange::Admit { candidate_id }
                                if admitted_candidates.contains(candidate_id)
                        )
                    })
        });
        let live_action_ids: BTreeSet<_> = state.position.actions.keys().cloned().collect();
        for candidate in state.position.candidates.values_mut() {
            candidate
                .action_ids
                .retain(|pending_id| live_action_ids.contains(pending_id));
        }
        state
            .position
            .refresh_incremental_from(&search_undo.previous_position)?;
        state.position.validate_exact_identity()?;
        *position = state.position;
        Ok(ObservedUndo { before })
    }

    pub fn unapply_observation(position: &mut Position, undo: ObservedUndo) {
        *position = undo.before;
    }
}

impl Default for SearchEngine {
    fn default() -> Self {
        Self::with_default_policy()
    }
}

#[derive(Clone, Debug)]
pub struct ObservedUndo {
    before: Position,
}

#[derive(Clone)]
struct SearchState {
    position: Position,
    evaluator: EvalAccumulator,
    action_stream: Vec<(ActionId, Option<OutcomeId>)>,
    position_history: Vec<(Sha256, u64)>,
    legal_cache: Option<(Sha256, Vec<ActionId>)>,
}

impl SearchState {
    fn new(position: Position, policy: EvalPolicy) -> Result<Self, SearchError> {
        let evaluator = EvalAccumulator::from_position(&position, policy)?;
        let history = vec![(position.no_progress_sha256()?, position.evidence_epoch)];
        Ok(Self {
            position,
            evaluator,
            action_stream: Vec::new(),
            position_history: history,
            legal_cache: None,
        })
    }

    #[cfg(test)]
    fn legal_actions(&mut self) -> Vec<ActionId> {
        if let Some((digest, actions)) = &self.legal_cache
            && digest == &self.position.position_sha256
        {
            return actions.clone();
        }
        let actions = self.position.legal_action_ids();
        self.legal_cache = Some((self.position.position_sha256.clone(), actions.clone()));
        actions
    }

    fn legal_actions_checked(
        &mut self,
        context: &mut SearchContext<'_>,
    ) -> SearchStep<Vec<ActionId>> {
        if let Some((digest, actions)) = &self.legal_cache
            && digest == &self.position.position_sha256
        {
            return Ok(actions.clone());
        }
        let mut actions = Vec::new();
        for (index, action) in self.position.actions.values().enumerate() {
            if index % 64 == 0 {
                context.poll_control()?;
            }
            if self.position.action_is_legal(action) {
                actions.push(action.action_id.clone());
            }
        }
        self.legal_cache = Some((self.position.position_sha256.clone(), actions.clone()));
        Ok(actions)
    }

    fn apply(
        &mut self,
        action_id: &ActionId,
        forecast_outcome: Option<&OutcomeId>,
    ) -> Result<SearchUndo, SearchError> {
        self.apply_inner(action_id, forecast_outcome, true)
    }

    fn apply_acquisition(
        &mut self,
        action_id: &ActionId,
        forecast_outcome: Option<&OutcomeId>,
    ) -> Result<SearchUndo, SearchError> {
        self.apply_inner(action_id, forecast_outcome, false)
    }

    fn apply_inner(
        &mut self,
        action_id: &ActionId,
        forecast_outcome: Option<&OutcomeId>,
        alternate_default_side: bool,
    ) -> Result<SearchUndo, SearchError> {
        let action = self
            .position
            .actions
            .get(action_id)
            .cloned()
            .ok_or_else(|| SearchError::UnknownAction(action_id.clone()))?;
        if !self.position.action_is_legal(&action) {
            return Err(SearchError::IllegalAction(action_id.clone()));
        }
        let effect = match forecast_outcome {
            Some(outcome_id) => action
                .forecasts
                .iter()
                .find(|forecast| &forecast.outcome_id == outcome_id)
                .ok_or_else(|| SearchError::UnknownForecast(outcome_id.clone()))?
                .effect
                .clone(),
            None => action.effect.clone(),
        };
        let previous_position = self.position.clone();
        let previous_stream_len = self.action_stream.len();
        let previous_history_len = self.position_history.len();
        let mut eval_undos = Vec::new();

        self.position.budgets.spend(action.cost)?;
        for change in effect.piece_changes {
            match change {
                PieceChange::Admit { candidate_id } => {
                    let candidate = self
                        .position
                        .candidates
                        .remove(&candidate_id)
                        .ok_or_else(|| SearchError::MissingCandidate(candidate_id.clone()))?;
                    self.position.board.place_for_search(
                        candidate.piece.piece_id.as_str(),
                        candidate.piece.square,
                    )?;
                    eval_undos.push(self.evaluator.insert(&candidate.piece)?);
                    if self
                        .position
                        .pieces
                        .insert(candidate.piece.piece_id.clone(), candidate.piece)
                        .is_some()
                    {
                        return Err(SearchError::StateInvariant("duplicate admitted piece"));
                    }
                }
                PieceChange::Move { piece_id, to } => {
                    let from = self
                        .position
                        .board
                        .locate(piece_id.as_str())
                        .ok_or_else(|| SearchError::MissingPiece(piece_id.clone()))?;
                    self.position.board.replace_for_search(from, None)?;
                    self.position
                        .board
                        .replace_for_search(to, Some(piece_id.as_str().to_owned()))?;
                    let piece = self
                        .position
                        .pieces
                        .get_mut(&piece_id)
                        .ok_or_else(|| SearchError::MissingPiece(piece_id.clone()))?;
                    piece.square = to;
                    piece.eval_features.maturity = u32::from(to.maturity.get());
                    eval_undos.push(self.evaluator.replace(piece)?);
                }
                PieceChange::Capture { piece_id, to } => {
                    let from = self
                        .position
                        .board
                        .locate(piece_id.as_str())
                        .ok_or_else(|| SearchError::MissingPiece(piece_id.clone()))?;
                    let displaced_id = self
                        .position
                        .board
                        .get(to)
                        .ok_or(SearchError::StateInvariant("capture target is empty"))?
                        .to_owned();
                    let displaced_id = crate::model::PieceId::new(displaced_id)?;
                    self.position.board.replace_for_search(from, None)?;
                    self.position
                        .board
                        .replace_for_search(to, Some(piece_id.as_str().to_owned()))?;
                    let actor = self
                        .position
                        .pieces
                        .get_mut(&piece_id)
                        .ok_or_else(|| SearchError::MissingPiece(piece_id.clone()))?;
                    actor.square = to;
                    actor.eval_features.maturity = u32::from(to.maturity.get());
                    eval_undos.push(self.evaluator.replace(actor)?);
                    let displaced = self
                        .position
                        .pieces
                        .remove(&displaced_id)
                        .ok_or_else(|| SearchError::MissingPiece(displaced_id.clone()))?;
                    eval_undos.push(self.evaluator.remove(&displaced_id)?);
                    if self
                        .position
                        .displaced
                        .insert(
                            displaced_id,
                            DisplacedPiece {
                                piece: displaced,
                                reason: DisplacementReason::Capture,
                                evidence_epoch: self.position.evidence_epoch,
                                action_id: action_id.clone(),
                            },
                        )
                        .is_some()
                    {
                        return Err(SearchError::StateInvariant("duplicate displaced piece"));
                    }
                }
                PieceChange::Evict { piece_id } => {
                    self.position.board.remove_for_search(piece_id.as_str())?;
                    let displaced = self
                        .position
                        .pieces
                        .remove(&piece_id)
                        .ok_or_else(|| SearchError::MissingPiece(piece_id.clone()))?;
                    eval_undos.push(self.evaluator.remove(&piece_id)?);
                    if self
                        .position
                        .displaced
                        .insert(
                            piece_id,
                            DisplacedPiece {
                                piece: displaced,
                                reason: DisplacementReason::Evict,
                                evidence_epoch: self.position.evidence_epoch,
                                action_id: action_id.clone(),
                            },
                        )
                        .is_some()
                    {
                        return Err(SearchError::StateInvariant("duplicate displaced piece"));
                    }
                }
                PieceChange::Promote { piece_id, role } => {
                    let piece = self
                        .position
                        .pieces
                        .get_mut(&piece_id)
                        .ok_or_else(|| SearchError::MissingPiece(piece_id.clone()))?;
                    piece.role = role;
                    eval_undos.push(self.evaluator.replace(piece)?);
                }
                PieceChange::Recover { piece_id, to } => {
                    let mut displaced = self
                        .position
                        .displaced
                        .remove(&piece_id)
                        .ok_or_else(|| SearchError::MissingDisplacedPiece(piece_id.clone()))?;
                    displaced.piece.square = to;
                    displaced.piece.eval_features.maturity = u32::from(to.maturity.get());
                    self.position
                        .board
                        .place_for_search(piece_id.as_str(), to)?;
                    eval_undos.push(self.evaluator.insert(&displaced.piece)?);
                    if self
                        .position
                        .pieces
                        .insert(piece_id, displaced.piece)
                        .is_some()
                    {
                        return Err(SearchError::StateInvariant("duplicate recovered piece"));
                    }
                }
            }
        }

        for forcing_id in effect.resolve_forcing_ids {
            let item = self
                .position
                .forcing_items
                .get_mut(&forcing_id)
                .ok_or_else(|| SearchError::MissingForcing(forcing_id.clone()))?;
            item.resolved = true;
        }
        for item in effect.add_forcing_items {
            if self
                .position
                .forcing_items
                .insert(item.forcing_id.clone(), item)
                .is_some()
            {
                return Err(SearchError::StateInvariant("duplicate forcing item"));
            }
        }
        if let Some(active_id) = effect.activate_hypothesis_id {
            let mut found = false;
            for hypothesis in self.position.hypotheses.values_mut() {
                hypothesis.active = hypothesis.hypothesis_id == active_id;
                found |= hypothesis.active;
            }
            if !found {
                return Err(SearchError::MissingHypothesis(active_id));
            }
        }
        self.position.side_to_move = effect.next_side.unwrap_or_else(|| {
            if alternate_default_side {
                self.position.side_to_move.opposite()
            } else {
                self.position.side_to_move
            }
        });
        self.action_stream
            .push((action_id.clone(), forecast_outcome.cloned()));
        self.position.refresh_incremental_from(&previous_position)?;
        self.position_history.push((
            self.position.no_progress_sha256()?,
            self.position.evidence_epoch,
        ));
        self.legal_cache = None;
        debug_assert!(self.evaluator.verify_against(&self.position).is_ok());

        Ok(SearchUndo {
            previous_position,
            eval_undos,
            previous_stream_len,
            previous_history_len,
        })
    }

    fn unapply(&mut self, undo: SearchUndo) -> Result<(), SearchError> {
        for eval_undo in undo.eval_undos.into_iter().rev() {
            self.evaluator.undo(eval_undo)?;
        }
        self.position = undo.previous_position;
        self.action_stream.truncate(undo.previous_stream_len);
        self.position_history.truncate(undo.previous_history_len);
        self.legal_cache = None;
        self.evaluator.verify_against(&self.position)?;
        Ok(())
    }

    fn repeated(&self, threshold: u16) -> Option<RepetitionReport> {
        let current = self.position_history.last()?;
        let count = self
            .position_history
            .iter()
            .filter(|entry| *entry == current)
            .count();
        if count < usize::from(threshold) {
            return None;
        }
        let action_stream_sha256 = Sha256::digest_serializable(&self.action_stream).ok()?;
        Some(RepetitionReport {
            evidence_epoch: self.position.evidence_epoch,
            count: u16::try_from(count).unwrap_or(u16::MAX),
            action_stream_sha256,
        })
    }
}

struct SearchUndo {
    previous_position: Position,
    eval_undos: Vec<EvalUndo>,
    previous_stream_len: usize,
    previous_history_len: usize,
}

#[derive(Clone)]
struct NodeValue {
    scalar: i64,
    breakdown: ScoreBreakdown,
    pv: Vec<PvStep>,
    /// Repetition report only when the selected principal continuation repeats.
    repetition: Option<RepetitionReport>,
    /// Any path-dependent repetition encountered below this node makes the
    /// computed bound unsafe to persist in the position-only TT.
    history_dependent: bool,
}

struct IterationOutcome {
    depth: u16,
    lines: Vec<RankedLine>,
    principal_repetition: Option<RepetitionReport>,
    principal_repeats: bool,
}

struct SearchOutcome {
    completed: Option<IterationOutcome>,
    termination: SearchTermination,
}

struct SearchContext<'a> {
    limits: &'a SearchLimits,
    cancellation: &'a CancellationToken,
    observer: &'a mut dyn SearchObserver,
    tt: &'a mut TranspositionTable,
    mode: SearchMode,
    started: Instant,
    nodes: u64,
    cancellation_polls: u64,
    repetition: Option<RepetitionReport>,
    generation: u64,
    history: BTreeMap<ActionId, i64>,
}

impl<'a> SearchContext<'a> {
    fn new(
        limits: &'a SearchLimits,
        cancellation: &'a CancellationToken,
        observer: &'a mut dyn SearchObserver,
        tt: &'a mut TranspositionTable,
        mode: SearchMode,
        generation: u64,
    ) -> Self {
        Self {
            limits,
            cancellation,
            observer,
            tt,
            mode,
            started: Instant::now(),
            nodes: 0,
            cancellation_polls: 0,
            repetition: None,
            generation,
            history: BTreeMap::new(),
        }
    }

    fn visit_node(&mut self) -> SearchStep<()> {
        if self.nodes >= self.limits.max_nodes {
            return Err(SearchFlow::Stop(SearchTermination::NodeLimit));
        }
        self.nodes += 1;
        if self.nodes % u64::from(self.limits.cancel_poll_nodes) == 0 {
            self.poll_control()?;
        }
        Ok(())
    }

    fn poll_control(&mut self) -> SearchStep<()> {
        self.cancellation_polls += 1;
        if self.cancellation.is_cancelled() {
            return Err(SearchFlow::Stop(SearchTermination::Canceled));
        }
        if self.hard_time_reached() {
            return Err(SearchFlow::Stop(SearchTermination::HardTime));
        }
        Ok(())
    }

    fn hard_time_reached(&self) -> bool {
        self.limits
            .hard_time_ms
            .is_some_and(|limit| self.started.elapsed() >= Duration::from_millis(limit))
    }

    fn soft_time_reached(&self) -> bool {
        self.limits
            .soft_time_ms
            .is_some_and(|limit| self.started.elapsed() >= Duration::from_millis(limit))
    }
}

fn verification_search(
    state: &mut SearchState,
    request: &SearchRequest,
    context: &mut SearchContext<'_>,
) -> Result<SearchOutcome, SearchError> {
    let mut completed = None;
    let mut termination = SearchTermination::Completed;
    for depth in 1..=request.limits.max_depth {
        if context.soft_time_reached() {
            termination = SearchTermination::SoftTime;
            break;
        }
        match verification_iteration(state, request, context, depth) {
            Ok((lines, principal_repetition, principal_repeats)) => {
                let no_action_termination = if lines.is_empty() {
                    if principal_repeats {
                        Some(SearchTermination::Repetition)
                    } else if state.position.unresolved_critical_forcing().is_empty() {
                        budget_exhaustion(&state.position).or(Some(SearchTermination::Unknown))
                    } else {
                        Some(SearchTermination::Unsafe)
                    }
                } else {
                    None
                };
                completed = Some(IterationOutcome {
                    depth,
                    lines,
                    principal_repetition,
                    principal_repeats,
                });
                emit_progress(state, context, completed.as_ref());
                if let Some(reason) = no_action_termination {
                    termination = reason;
                    break;
                }
            }
            Err(SearchFlow::Stop(reason)) => {
                termination = reason;
                break;
            }
            Err(SearchFlow::Fatal(error)) => return Err(error),
        }
        if context.nodes >= request.limits.max_nodes && depth < request.limits.max_depth {
            termination = SearchTermination::NodeLimit;
            break;
        }
    }
    if completed.is_none() && termination == SearchTermination::Completed {
        termination = if state.position.unresolved_critical_forcing().is_empty() {
            SearchTermination::Unknown
        } else {
            SearchTermination::Unsafe
        };
    }
    if completed
        .as_ref()
        .is_some_and(|iteration| iteration.principal_repeats)
        && termination == SearchTermination::Completed
    {
        termination = SearchTermination::Repetition;
    }
    Ok(SearchOutcome {
        completed,
        termination,
    })
}

fn verification_iteration(
    state: &mut SearchState,
    request: &SearchRequest,
    context: &mut SearchContext<'_>,
    depth: u16,
) -> SearchStep<(Vec<RankedLine>, Option<RepetitionReport>, bool)> {
    let roots = root_actions(
        state,
        context,
        &request.searchmoves,
        request.limits.repetition_threshold,
    )?;
    let mut actions = roots.actions;
    order_actions(state, &mut actions, None, &context.history);
    if actions.is_empty() {
        if let Some(repetition) = &roots.filtered_repetition {
            context.repetition.get_or_insert(repetition.clone());
        }
        let repeats = roots.filtered_repetition.is_some();
        return Ok((Vec::new(), roots.filtered_repetition, repeats));
    }
    let mut values = Vec::with_capacity(actions.len());
    for action_id in actions {
        let undo = state.apply(&action_id, None).map_err(SearchFlow::Fatal)?;
        let child = pvs(
            state,
            context,
            depth.saturating_sub(1),
            request.limits.quiescence_depth,
            NEG_INFINITY,
            POS_INFINITY,
        );
        state.unapply(undo).map_err(SearchFlow::Fatal)?;
        let child = child?;
        let scalar = if child.scalar == UNSAFE_SCORE {
            UNSAFE_SCORE
        } else {
            child
                .scalar
                .checked_neg()
                .ok_or(SearchFlow::Fatal(SearchError::Overflow))?
        };
        let mut pv = Vec::with_capacity(child.pv.len() + 1);
        pv.push(PvStep {
            action_id: action_id.clone(),
            conditional_on: None,
        });
        pv.extend(child.pv);
        let repetition = roots
            .retained_repetitions
            .get(&action_id)
            .cloned()
            .or(child.repetition);
        if scalar != UNSAFE_SCORE {
            values.push((action_id, scalar, child.breakdown, pv, repetition));
        }
    }
    values.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| left.0.cmp(&right.0)));
    for (index, (action_id, _, _, _, _)) in values.iter().enumerate() {
        let bonus = i64::from(depth)
            .saturating_mul(i64::from(depth))
            .saturating_sub(i64::try_from(index).unwrap_or(i64::MAX))
            .max(0);
        let entry = context.history.entry(action_id.clone()).or_default();
        *entry = entry.saturating_add(bonus);
    }
    let selected_repetition = values
        .first()
        .and_then(|(_, _, _, _, repetition)| repetition.clone());
    let principal_repeats = selected_repetition.is_some();
    let principal_repetition = selected_repetition.or(roots.filtered_repetition);
    if let Some(repetition) = &principal_repetition {
        context.repetition.get_or_insert(repetition.clone());
    }
    values.truncate(usize::from(request.limits.multipv).min(values.len()));
    let lines = values
        .into_iter()
        .enumerate()
        .map(|(index, (_, _, score, pv, _))| RankedLine {
            rank: u16::try_from(index + 1).unwrap_or(u16::MAX),
            score,
            pv,
        })
        .collect();
    Ok((lines, principal_repetition, principal_repeats))
}

fn pvs(
    state: &mut SearchState,
    context: &mut SearchContext<'_>,
    depth: u16,
    qdepth: u16,
    mut alpha: i64,
    beta: i64,
) -> SearchStep<NodeValue> {
    if depth == 0 {
        return quiescence(state, context, qdepth, alpha, beta);
    }
    context.visit_node()?;
    if let Some(value) = repetition_value(state, context)? {
        return Ok(value);
    }
    let identity = state.position.identity();
    let original_alpha = alpha;
    let legal = state.legal_actions_checked(context)?;
    let probe = context
        .tt
        .probe(context.mode, &identity, depth, alpha, beta);
    let mut tt_best = None;
    if let Some(hit) = probe {
        if hit
            .best_action
            .as_ref()
            .is_none_or(|best| legal.contains(best))
        {
            if hit.usable {
                return Ok(hit.value);
            }
            tt_best = hit.best_action;
        } else {
            context.tt.stats.rejected_moves += 1;
        }
    }

    let mut actions = legal;
    order_actions(state, &mut actions, tt_best.as_ref(), &context.history);
    if actions.is_empty() {
        return leaf_value(state);
    }

    let mut best: Option<(ActionId, NodeValue)> = None;
    let mut history_dependent = false;
    for (index, action_id) in actions.into_iter().enumerate() {
        let undo = state.apply(&action_id, None).map_err(SearchFlow::Fatal)?;
        let first = index == 0;
        let mut child = if first {
            pvs(
                state,
                context,
                depth - 1,
                qdepth,
                beta.checked_neg().unwrap_or(NEG_INFINITY),
                alpha.checked_neg().unwrap_or(POS_INFINITY),
            )
        } else {
            let child_beta = alpha.checked_neg().unwrap_or(POS_INFINITY);
            let child_alpha = child_beta.checked_sub(1).unwrap_or(NEG_INFINITY);
            pvs(state, context, depth - 1, qdepth, child_alpha, child_beta)
        };
        state.unapply(undo).map_err(SearchFlow::Fatal)?;
        let mut child_value = child?;
        history_dependent |= child_value.history_dependent;
        let mut score = if child_value.scalar == UNSAFE_SCORE {
            UNSAFE_SCORE
        } else {
            child_value
                .scalar
                .checked_neg()
                .ok_or(SearchFlow::Fatal(SearchError::Overflow))?
        };

        if !first && score > alpha && score < beta {
            let undo = state.apply(&action_id, None).map_err(SearchFlow::Fatal)?;
            child = pvs(
                state,
                context,
                depth - 1,
                qdepth,
                beta.checked_neg().unwrap_or(NEG_INFINITY),
                alpha.checked_neg().unwrap_or(POS_INFINITY),
            );
            state.unapply(undo).map_err(SearchFlow::Fatal)?;
            child_value = child?;
            history_dependent |= child_value.history_dependent;
            score = if child_value.scalar == UNSAFE_SCORE {
                UNSAFE_SCORE
            } else {
                child_value
                    .scalar
                    .checked_neg()
                    .ok_or(SearchFlow::Fatal(SearchError::Overflow))?
            };
        }

        let mut pv = Vec::with_capacity(child_value.pv.len() + 1);
        pv.push(PvStep {
            action_id: action_id.clone(),
            conditional_on: None,
        });
        pv.extend(child_value.pv);
        let value = NodeValue {
            scalar: score,
            breakdown: child_value.breakdown,
            pv,
            repetition: child_value.repetition,
            history_dependent: child_value.history_dependent,
        };
        if best.as_ref().is_none_or(|(_, current)| {
            value.scalar > current.scalar
                || (value.scalar == current.scalar
                    && best
                        .as_ref()
                        .is_some_and(|(best_id, _)| action_id < *best_id))
        }) {
            best = Some((action_id.clone(), value));
        }
        alpha = alpha.max(score);
        if alpha >= beta {
            let bonus = i64::from(depth).saturating_mul(i64::from(depth));
            let entry = context.history.entry(action_id).or_default();
            *entry = entry.saturating_add(bonus);
            break;
        }
    }

    let (best_action, value) = best.ok_or(SearchFlow::Fatal(SearchError::StateInvariant(
        "missing PVS best action",
    )))?;
    let bound = if value.scalar <= original_alpha {
        TtBound::Upper
    } else if value.scalar >= beta {
        TtBound::Lower
    } else {
        TtBound::Exact
    };
    let mut value = value;
    value.history_dependent = history_dependent;
    if !history_dependent {
        context.tt.store(TtEntry {
            mode: context.mode,
            generation: context.generation,
            identity,
            depth,
            bound,
            value: value.clone(),
            best_action: Some(best_action),
        });
    }
    Ok(value)
}

fn quiescence(
    state: &mut SearchState,
    context: &mut SearchContext<'_>,
    qdepth: u16,
    mut alpha: i64,
    beta: i64,
) -> SearchStep<NodeValue> {
    context.visit_node()?;
    if let Some(value) = repetition_value(state, context)? {
        return Ok(value);
    }
    let threats = state.position.unresolved_critical_forcing();
    let stand_pat = leaf_value(state)?;
    if threats.is_empty() {
        return Ok(stand_pat);
    }
    if qdepth == 0 {
        return Ok(NodeValue {
            scalar: UNSAFE_SCORE,
            breakdown: stand_pat.breakdown,
            pv: Vec::new(),
            repetition: None,
            history_dependent: false,
        });
    }
    let mut forcing: Vec<_> = state
        .legal_actions_checked(context)?
        .into_iter()
        .filter(|action_id| {
            state
                .position
                .actions
                .get(action_id)
                .is_some_and(Action::is_forcing)
        })
        .collect();
    order_actions(state, &mut forcing, None, &context.history);
    if forcing.is_empty() {
        return Ok(NodeValue {
            scalar: UNSAFE_SCORE,
            breakdown: stand_pat.breakdown,
            pv: Vec::new(),
            repetition: None,
            history_dependent: false,
        });
    }

    let mut best = NodeValue {
        scalar: UNSAFE_SCORE,
        breakdown: stand_pat.breakdown,
        pv: Vec::new(),
        repetition: None,
        history_dependent: false,
    };
    let mut history_dependent = false;
    for action_id in forcing {
        let undo = state.apply(&action_id, None).map_err(SearchFlow::Fatal)?;
        let child = quiescence(
            state,
            context,
            qdepth - 1,
            beta.checked_neg().unwrap_or(NEG_INFINITY),
            alpha.checked_neg().unwrap_or(POS_INFINITY),
        );
        state.unapply(undo).map_err(SearchFlow::Fatal)?;
        let child = child?;
        history_dependent |= child.history_dependent;
        let score = if child.scalar == UNSAFE_SCORE {
            UNSAFE_SCORE
        } else {
            child
                .scalar
                .checked_neg()
                .ok_or(SearchFlow::Fatal(SearchError::Overflow))?
        };
        if score > best.scalar {
            let mut pv = vec![PvStep {
                action_id,
                conditional_on: None,
            }];
            pv.extend(child.pv);
            best = NodeValue {
                scalar: score,
                breakdown: child.breakdown,
                pv,
                repetition: child.repetition,
                history_dependent: child.history_dependent,
            };
        }
        alpha = alpha.max(score);
        if alpha >= beta {
            break;
        }
    }
    best.history_dependent = history_dependent;
    Ok(best)
}

fn repetition_value(
    state: &SearchState,
    context: &mut SearchContext<'_>,
) -> SearchStep<Option<NodeValue>> {
    let Some(repetition) = state.repeated(context.limits.repetition_threshold) else {
        return Ok(None);
    };
    context.repetition.get_or_insert(repetition.clone());
    // Repetition is a neutral draw. The explicit repetition term cancels the
    // current score so published components and scalar agree.
    let base = state.evaluator.score();
    let repetition_term = base
        .total
        .checked_neg()
        .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;
    let breakdown = base
        .with_repetition(repetition_term)
        .map_err(SearchError::from)
        .map_err(SearchFlow::Fatal)?;
    Ok(Some(NodeValue {
        scalar: 0,
        breakdown,
        pv: Vec::new(),
        repetition: Some(repetition),
        history_dependent: true,
    }))
}

fn leaf_value(state: &SearchState) -> SearchStep<NodeValue> {
    let breakdown = state.evaluator.score();
    let scalar = match state.position.side_to_move {
        ArgumentRole::Builder => breakdown.total,
        ArgumentRole::Skeptic => breakdown
            .total
            .checked_neg()
            .ok_or(SearchFlow::Fatal(SearchError::Overflow))?,
    };
    Ok(NodeValue {
        scalar,
        breakdown,
        pv: Vec::new(),
        repetition: None,
        history_dependent: false,
    })
}

fn acquisition_search(
    state: &mut SearchState,
    request: &SearchRequest,
    context: &mut SearchContext<'_>,
) -> Result<SearchOutcome, SearchError> {
    let mut completed = None;
    let mut termination = SearchTermination::Completed;
    for horizon in 1..=request.limits.acquisition_horizon {
        if context.soft_time_reached() {
            termination = SearchTermination::SoftTime;
            break;
        }
        match acquisition_iteration(state, request, context, horizon) {
            Ok((lines, principal_repetition, principal_repeats)) => {
                let no_action_termination = if lines.is_empty() {
                    if principal_repeats {
                        Some(SearchTermination::Repetition)
                    } else {
                        budget_exhaustion(&state.position).or(Some(SearchTermination::Unknown))
                    }
                } else {
                    None
                };
                completed = Some(IterationOutcome {
                    depth: horizon,
                    lines,
                    principal_repetition,
                    principal_repeats,
                });
                emit_progress(state, context, completed.as_ref());
                if let Some(reason) = no_action_termination {
                    termination = reason;
                    break;
                }
            }
            Err(SearchFlow::Stop(reason)) => {
                termination = reason;
                break;
            }
            Err(SearchFlow::Fatal(error)) => return Err(error),
        }
        if context.nodes >= request.limits.max_nodes && horizon < request.limits.acquisition_horizon
        {
            termination = SearchTermination::NodeLimit;
            break;
        }
    }
    if completed.is_none() && termination == SearchTermination::Completed {
        termination = SearchTermination::Unknown;
    }
    if completed
        .as_ref()
        .is_some_and(|iteration| iteration.principal_repeats)
        && termination == SearchTermination::Completed
    {
        termination = SearchTermination::Repetition;
    }
    Ok(SearchOutcome {
        completed,
        termination,
    })
}

fn acquisition_iteration(
    state: &mut SearchState,
    request: &SearchRequest,
    context: &mut SearchContext<'_>,
    horizon: u16,
) -> SearchStep<(Vec<RankedLine>, Option<RepetitionReport>, bool)> {
    let roots = root_actions(
        state,
        context,
        &request.searchmoves,
        request.limits.repetition_threshold,
    )?;
    let mut root_action_ids = roots.actions;
    order_actions(state, &mut root_action_ids, None, &context.history);
    let mut plans = Vec::new();
    for action_id in root_action_ids {
        let action = state
            .position
            .actions
            .get(&action_id)
            .cloned()
            .ok_or_else(|| SearchFlow::Fatal(SearchError::UnknownAction(action_id.clone())))?;
        if action.forecasts.len() > request.limits.max_forecasts_per_action {
            return Err(SearchFlow::Fatal(SearchError::ForecastLimit {
                action_id,
                actual: action.forecasts.len(),
                limit: request.limits.max_forecasts_per_action,
            }));
        }
        let plan = acquisition_action_value(state, context, &action, horizon)?;
        let repetition = roots.retained_repetitions.get(&action.action_id).cloned();
        plans.push((action.action_id, plan, repetition));
    }
    plans.sort_by(|left, right| {
        right
            .1
            .utility
            .cmp(&left.1.utility)
            .then_with(|| left.0.cmp(&right.0))
    });
    let selected_repetition = plans
        .first()
        .and_then(|(_, _, repetition)| repetition.clone());
    let principal_repeats = selected_repetition.is_some();
    let principal_repetition = selected_repetition.or(roots.filtered_repetition);
    if let Some(repetition) = &principal_repetition {
        context.repetition.get_or_insert(repetition.clone());
    }
    plans.truncate(usize::from(request.limits.multipv).min(plans.len()));
    let lines = plans
        .into_iter()
        .enumerate()
        .map(|(index, (action_id, plan, _))| {
            let mut pv = vec![PvStep {
                action_id,
                conditional_on: None,
            }];
            pv.extend(plan.conditional_pv);
            Ok(RankedLine {
                rank: u16::try_from(index + 1).unwrap_or(u16::MAX),
                score: ScoreBreakdown::acquisition_utility(plan.information_gain, plan.cost)
                    .map_err(SearchError::from)
                    .map_err(SearchFlow::Fatal)?,
                pv,
            })
        })
        .collect::<SearchStep<Vec<_>>>()?;
    let principal_repeats =
        principal_repeats || (lines.is_empty() && principal_repetition.is_some());
    Ok((lines, principal_repetition, principal_repeats))
}

struct AcquisitionPlan {
    utility: i64,
    information_gain: i64,
    cost: i64,
    conditional_pv: Vec<PvStep>,
}

fn acquisition_action_value(
    state: &mut SearchState,
    context: &mut SearchContext<'_>,
    action: &Action,
    horizon: u16,
) -> SearchStep<AcquisitionPlan> {
    let baseline = information_value(state.evaluator.score())?;
    let action_cost = action_cost_score(action)?;
    if action.forecasts.is_empty() {
        context.visit_node()?;
        let contains_admit = action
            .effect
            .piece_changes
            .iter()
            .any(|change| matches!(change, PieceChange::Admit { .. }));
        let information_gain = if contains_admit {
            simulated_forecastless_information_gain(state, action, baseline)?
        } else if let Some(prior) = candidate_metadata_information_prior(state, action)? {
            prior
        } else {
            simulated_forecastless_information_gain(state, action, baseline)?
        };
        return Ok(AcquisitionPlan {
            utility: information_gain
                .checked_sub(action_cost)
                .ok_or(SearchFlow::Fatal(SearchError::Overflow))?,
            information_gain,
            cost: action_cost,
            conditional_pv: Vec::new(),
        });
    }

    let mut weighted_information = 0_i128;
    let mut weighted_future_cost = 0_i128;
    let mut representative: Option<(i128, Vec<PvStep>)> = None;
    for forecast in &action.forecasts {
        context.visit_node()?;
        let undo = state
            .apply_acquisition(&action.action_id, Some(&forecast.outcome_id))
            .map_err(SearchFlow::Fatal)?;
        let branch = (|| {
            let observed = information_value(state.evaluator.score())?;
            let immediate = observed
                .checked_sub(baseline)
                .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;
            let future = if horizon > 1 {
                best_conditional_acquisition(state, context, horizon - 1)?
            } else {
                AcquisitionPlan {
                    utility: 0,
                    information_gain: 0,
                    cost: 0,
                    conditional_pv: Vec::new(),
                }
            };
            Ok((immediate, future))
        })();
        state.unapply(undo).map_err(SearchFlow::Fatal)?;
        let (immediate, future) = branch?;
        let branch_information = immediate
            .checked_add(future.information_gain)
            .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;
        let branch_cost = future.cost;
        let branch_utility = branch_information
            .checked_sub(branch_cost)
            .and_then(|value| value.checked_sub(action_cost))
            .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;
        let weighted = i128::from(branch_utility) * i128::from(forecast.probability_ppm);
        weighted_information = weighted_information
            .checked_add(i128::from(branch_information) * i128::from(forecast.probability_ppm))
            .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;
        weighted_future_cost = weighted_future_cost
            .checked_add(i128::from(branch_cost) * i128::from(forecast.probability_ppm))
            .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;

        let mut pv = future.conditional_pv;
        if let Some(first) = pv.first_mut() {
            first.conditional_on = Some(forecast.outcome_id.clone());
        }
        if representative
            .as_ref()
            .is_none_or(|(best_weight, best_pv)| {
                weighted > *best_weight
                    || (weighted == *best_weight && compare_pv(&pv, best_pv) == CmpOrdering::Less)
            })
        {
            representative = Some((weighted, pv));
        }
    }
    let information_gain =
        i64::try_from(weighted_information / i128::from(crate::model::PROBABILITY_SCALE))
            .map_err(|_| SearchFlow::Fatal(SearchError::Overflow))?;
    let future_cost =
        i64::try_from(weighted_future_cost / i128::from(crate::model::PROBABILITY_SCALE))
            .map_err(|_| SearchFlow::Fatal(SearchError::Overflow))?;
    let cost = action_cost
        .checked_add(future_cost)
        .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;
    let utility = information_gain
        .checked_sub(cost)
        .ok_or(SearchFlow::Fatal(SearchError::Overflow))?;
    Ok(AcquisitionPlan {
        utility,
        information_gain,
        cost,
        conditional_pv: representative.map_or_else(Vec::new, |(_, pv)| pv),
    })
}

/// Estimates the information available from an unknown-outcome candidate's
/// declared metadata. It neither projects the candidate onto the active board
/// nor mutates the position; only an explicit Admit effect does that.
fn candidate_metadata_information_prior(
    state: &SearchState,
    action: &Action,
) -> SearchStep<Option<i64>> {
    // Compiler-normalized active descriptors bind their source piece and are
    // removed from the candidate pool. Use that same declared piece metadata
    // as the prior; do not project or admit unknown evidence just to score it.
    if let Some(piece_id) = &action.source_piece_id {
        let Some(piece) = state.position.pieces.get(piece_id) else {
            return Ok(None);
        };
        let contribution = state
            .evaluator
            .prospective(piece)
            .map_err(SearchError::from)
            .map_err(SearchFlow::Fatal)?;
        return Ok(Some(information_value(contribution)?));
    }
    if let Ok(candidate_id) = crate::model::CandidateId::new(action.action_id.as_str())
        && let Some(candidate) = state.position.candidates.get(&candidate_id)
        && candidate.action_ids.contains(&action.action_id)
    {
        let contribution = state
            .evaluator
            .prospective(&candidate.piece)
            .map_err(SearchError::from)
            .map_err(SearchFlow::Fatal)?;
        return Ok(Some(information_value(contribution)?));
    }
    let mut bindings = state
        .position
        .candidates
        .values()
        .filter(|candidate| candidate.action_ids.contains(&action.action_id));
    let Some(candidate) = bindings.next() else {
        return Ok(None);
    };
    if bindings.next().is_some() {
        return Ok(None);
    }
    let contribution = state
        .evaluator
        .prospective(&candidate.piece)
        .map_err(SearchError::from)
        .map_err(SearchFlow::Fatal)?;
    Ok(Some(information_value(contribution)?))
}

fn simulated_forecastless_information_gain(
    state: &mut SearchState,
    action: &Action,
    baseline: i64,
) -> SearchStep<i64> {
    let undo = state
        .apply_acquisition(&action.action_id, None)
        .map_err(SearchFlow::Fatal)?;
    let observed = information_value(state.evaluator.score());
    state.unapply(undo).map_err(SearchFlow::Fatal)?;
    observed?
        .checked_sub(baseline)
        .ok_or(SearchFlow::Fatal(SearchError::Overflow))
}

fn best_conditional_acquisition(
    state: &mut SearchState,
    context: &mut SearchContext<'_>,
    horizon: u16,
) -> SearchStep<AcquisitionPlan> {
    let mut actions = state.legal_actions_checked(context)?;
    order_actions(state, &mut actions, None, &context.history);
    actions.retain(|action_id| {
        !state
            .action_stream
            .iter()
            .any(|(used_action_id, _)| used_action_id == action_id)
    });

    // Shallow deterministic ordering is the beam. Exempt/mandatory actions are
    // never discarded, and every action entering the beam receives full
    // forecast expansion (there is no reduced score accepted as final).
    let mut exempt = Vec::new();
    let mut reducible = Vec::new();
    for action_id in actions {
        let action = &state.position.actions[&action_id];
        if action.reduction_exempt || action.mandatory.is_some() {
            exempt.push(action_id);
        } else {
            reducible.push(action_id);
        }
    }
    let remaining = context.limits.beam_width.saturating_sub(exempt.len());
    let mut shallow = Vec::with_capacity(reducible.len());
    for action_id in reducible {
        let action = state.position.actions[&action_id].clone();
        if action.forecasts.len() > context.limits.max_forecasts_per_action {
            return Err(SearchFlow::Fatal(SearchError::ForecastLimit {
                action_id,
                actual: action.forecasts.len(),
                limit: context.limits.max_forecasts_per_action,
            }));
        }
        let plan = acquisition_action_value(state, context, &action, 1)?;
        shallow.push((action.action_id, plan.utility));
    }
    shallow.sort_by(|left, right| right.1.cmp(&left.1).then_with(|| left.0.cmp(&right.0)));
    exempt.extend(
        shallow
            .into_iter()
            .take(remaining)
            .map(|(action_id, _)| action_id),
    );

    let mut best: Option<(ActionId, AcquisitionPlan)> = None;
    for action_id in exempt {
        let action = state.position.actions[&action_id].clone();
        if action.forecasts.len() > context.limits.max_forecasts_per_action {
            return Err(SearchFlow::Fatal(SearchError::ForecastLimit {
                action_id,
                actual: action.forecasts.len(),
                limit: context.limits.max_forecasts_per_action,
            }));
        }
        let mut plan = acquisition_action_value(state, context, &action, horizon)?;
        plan.conditional_pv.insert(
            0,
            PvStep {
                action_id: action.action_id.clone(),
                conditional_on: None,
            },
        );
        if best.as_ref().is_none_or(|(best_id, current)| {
            plan.utility > current.utility
                || (plan.utility == current.utility && action.action_id < *best_id)
        }) {
            best = Some((action.action_id, plan));
        }
    }
    Ok(best.map_or(
        AcquisitionPlan {
            utility: 0,
            information_gain: 0,
            cost: 0,
            conditional_pv: Vec::new(),
        },
        |(_, plan)| plan,
    ))
}

fn action_cost_score(action: &Action) -> SearchStep<i64> {
    i64::from(action.cost.actions)
        .checked_add(
            i64::try_from(action.cost.tokens)
                .map_err(|_| SearchFlow::Fatal(SearchError::Overflow))?,
        )
        .and_then(|value| {
            i64::try_from(action.cost.spend_micros)
                .ok()
                .and_then(|spend| value.checked_add(spend))
        })
        .ok_or(SearchFlow::Fatal(SearchError::Overflow))
}

fn information_value(score: ScoreBreakdown) -> SearchStep<i64> {
    score
        .total
        .checked_abs()
        .ok_or(SearchFlow::Fatal(SearchError::Overflow))
}

fn compare_pv(left: &[PvStep], right: &[PvStep]) -> CmpOrdering {
    left.iter()
        .map(|step| (&step.action_id, &step.conditional_on))
        .cmp(
            right
                .iter()
                .map(|step| (&step.action_id, &step.conditional_on)),
        )
}

struct RootActions {
    actions: Vec<ActionId>,
    filtered_repetition: Option<RepetitionReport>,
    retained_repetitions: BTreeMap<ActionId, RepetitionReport>,
}

fn root_actions(
    state: &mut SearchState,
    context: &mut SearchContext<'_>,
    allowlist: &BTreeSet<ActionId>,
    repetition_threshold: u16,
) -> SearchStep<RootActions> {
    let mut actions = state.legal_actions_checked(context)?;
    if !allowlist.is_empty() {
        actions.retain(|action_id| allowlist.contains(action_id));
    }
    let historical = historical_repetition_reports(&state.position, repetition_threshold)
        .map_err(SearchFlow::Fatal)?;
    let mut filtered_repetition = None;
    let mut retained_repetitions = BTreeMap::new();
    actions.retain(|action_id| {
        let Some(repetition) = historical.get(action_id) else {
            return true;
        };
        let action = &state.position.actions[action_id];
        if action.mandatory.is_some() || action.is_forcing() {
            retained_repetitions.insert(action_id.clone(), repetition.clone());
            true
        } else {
            filtered_repetition.get_or_insert_with(|| repetition.clone());
            false
        }
    });
    Ok(RootActions {
        actions,
        filtered_repetition,
        retained_repetitions,
    })
}

fn historical_repetition_reports(
    position: &Position,
    repetition_threshold: u16,
) -> Result<BTreeMap<ActionId, RepetitionReport>, SearchError> {
    let mut counts: BTreeMap<(ActionId, Sha256, u64), u16> = BTreeMap::new();
    for observation in position.observations.values() {
        let key = (
            observation.action_id.clone(),
            observation.outcome_sha256.clone(),
            observation.evidence_epoch,
        );
        let count = counts.entry(key).or_default();
        *count = count.saturating_add(1);
    }

    let mut reports = BTreeMap::new();
    for ((action_id, outcome_sha256, evidence_epoch), count) in counts {
        if evidence_epoch != position.evidence_epoch {
            continue;
        }
        if count < repetition_threshold {
            continue;
        }
        let tuple = (action_id.clone(), outcome_sha256, evidence_epoch);
        let tuple_stream = vec![tuple; usize::from(count)];
        let report = RepetitionReport {
            evidence_epoch,
            count,
            action_stream_sha256: Sha256::digest_serializable(&tuple_stream)?,
        };
        match reports.entry(action_id) {
            std::collections::btree_map::Entry::Vacant(entry) => {
                entry.insert(report);
            }
            std::collections::btree_map::Entry::Occupied(mut entry) => {
                if report.count > entry.get().count {
                    entry.insert(report);
                }
            }
        }
    }
    Ok(reports)
}

fn order_actions(
    state: &SearchState,
    actions: &mut [ActionId],
    tt_best: Option<&ActionId>,
    history: &BTreeMap<ActionId, i64>,
) {
    actions.sort_by(|left_id, right_id| {
        let left = &state.position.actions[left_id];
        let right = &state.position.actions[right_id];
        action_order(left, tt_best == Some(left_id))
            .cmp(&action_order(right, tt_best == Some(right_id)))
            .then_with(|| history.get(right_id).cmp(&history.get(left_id)))
            .then_with(|| left_id.cmp(right_id))
    });
}

fn action_order(action: &Action, tt_best: bool) -> (u8, u8, u8, u8, u8) {
    (
        u8::from(!tt_best),
        action.mandatory.map_or(u8::MAX, |class| class.priority()),
        u8::from(!action.is_forcing()),
        u8::from(!action.reduction_exempt),
        u8::MAX - authority_order(action.authority),
    )
}

const fn authority_order(authority: AuthorityLevel) -> u8 {
    match authority {
        AuthorityLevel::Untrusted => 0,
        AuthorityLevel::Informational => 1,
        AuthorityLevel::Derived => 2,
        AuthorityLevel::Direct => 3,
        AuthorityLevel::Owner => 4,
    }
}

fn validate_searchmoves(
    position: &Position,
    searchmoves: &BTreeSet<ActionId>,
) -> Result<(), SearchError> {
    for action_id in searchmoves {
        if !position.actions.contains_key(action_id) {
            return Err(SearchError::UnknownSearchMove(action_id.clone()));
        }
    }
    if !searchmoves.is_empty()
        && let Some(required) = position.actions.values().find(|action| {
            position.action_is_legal(action)
                && (action.mandatory.is_some() || action.reduction_exempt || action.is_forcing())
                && !searchmoves.contains(&action.action_id)
        })
    {
        return Err(SearchError::RequiredSearchMoveOmitted(
            required.action_id.clone(),
        ));
    }
    Ok(())
}

fn budget_exhaustion(position: &Position) -> Option<SearchTermination> {
    let pending: Vec<_> = position
        .actions
        .values()
        .filter(|action| {
            action.actor == position.side_to_move
                && action.expected_epoch == position.evidence_epoch
        })
        .collect();
    if pending
        .iter()
        .any(|action| action.cost.actions > position.budgets.actions_remaining)
    {
        Some(SearchTermination::ActionBudget)
    } else if pending
        .iter()
        .any(|action| action.cost.tokens > position.budgets.tokens_remaining)
    {
        Some(SearchTermination::TokenBudget)
    } else if pending
        .iter()
        .any(|action| action.cost.spend_micros > position.budgets.spend_micros_remaining)
    {
        Some(SearchTermination::SpendBudget)
    } else {
        None
    }
}

fn emit_progress(
    state: &SearchState,
    context: &mut SearchContext<'_>,
    completed: Option<&IterationOutcome>,
) {
    let progress = SearchProgress {
        mode: context.mode,
        depth: completed.map_or(0, |iteration| iteration.depth),
        completed_iteration: completed.map_or(0, |iteration| iteration.depth),
        nodes: context.nodes,
        score: completed.and_then(|iteration| iteration.lines.first().map(|line| line.score)),
        tt: context.tt.stats,
        threats: state.position.unresolved_critical_forcing(),
        position_sha256: state.position.position_sha256.clone(),
        world_sha256: state.position.world_sha256.clone(),
        policy_sha256: state.position.policy_sha256.clone(),
        lines: completed.map_or_else(Vec::new, |iteration| iteration.lines.clone()),
        cancellation_polls: context.cancellation_polls,
        cancellation_poll_node_bound: context.limits.cancel_poll_nodes,
    };
    context.observer.on_progress(&progress);
}

fn finalize_result(
    root: &Position,
    mode: SearchMode,
    outcome: SearchOutcome,
    context: &SearchContext<'_>,
) -> Result<SearchResult, SearchError> {
    let (completed_depth, lines, principal_repetition) =
        outcome
            .completed
            .map_or((0, Vec::new(), None), |iteration| {
                (
                    iteration.depth,
                    iteration.lines,
                    iteration.principal_repetition,
                )
            });
    let score = lines.first().map(|line| line.score);
    let mut result = SearchResult {
        mode,
        completed_depth,
        completed_iteration: completed_depth,
        nodes: context.nodes,
        termination: outcome.termination,
        score,
        lines,
        threats: root.unresolved_critical_forcing(),
        repetition: principal_repetition,
        encountered_repetition: context.repetition.clone(),
        evidence_epoch: root.evidence_epoch,
        tt: context.tt.stats,
        position_sha256: root.position_sha256.clone(),
        world_sha256: root.world_sha256.clone(),
        pack_sha256: None,
        policy_sha256: root.policy_sha256.clone(),
        cancellation_polls: context.cancellation_polls,
        cancellation_poll_node_bound: context.limits.cancel_poll_nodes,
        result_sha256: Sha256::digest_bytes(b"pending-result"),
    };
    result.result_sha256 = result.recomputed_result_sha256()?;
    Ok(result)
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum TtBound {
    Exact,
    Lower,
    Upper,
}

#[derive(Clone)]
struct TtEntry {
    mode: SearchMode,
    generation: u64,
    identity: PositionIdentity,
    depth: u16,
    bound: TtBound,
    value: NodeValue,
    best_action: Option<ActionId>,
}

struct TtHit {
    usable: bool,
    value: NodeValue,
    best_action: Option<ActionId>,
}

struct TranspositionTable {
    entries: Vec<Option<TtEntry>>,
    stats: TtStats,
}

impl TranspositionTable {
    fn new(capacity: usize) -> Self {
        Self {
            entries: vec![None; capacity.max(1)],
            stats: TtStats::default(),
        }
    }

    fn capacity(&self) -> usize {
        self.entries.len()
    }

    fn reset_stats(&mut self) {
        self.stats = TtStats::default();
    }

    fn index(&self, signature: Signature64) -> usize {
        (signature.get() as usize) % self.entries.len()
    }

    fn probe(
        &mut self,
        mode: SearchMode,
        identity: &PositionIdentity,
        depth: u16,
        alpha: i64,
        beta: i64,
    ) -> Option<TtHit> {
        self.stats.probes = self.stats.probes.saturating_add(1);
        let index = self.index(identity.signature);
        let Some(entry) = self.entries[index].as_ref() else {
            self.stats.misses += 1;
            return None;
        };
        if entry.identity.signature != identity.signature || entry.mode != mode {
            self.stats.misses += 1;
            return None;
        }
        if entry.identity.position_sha256 != identity.position_sha256
            || entry.identity.provenance_sha256 != identity.provenance_sha256
        {
            self.stats.collisions += 1;
            return None;
        }
        if entry.depth < depth {
            self.stats.misses += 1;
            return Some(TtHit {
                usable: false,
                value: entry.value.clone(),
                best_action: entry.best_action.clone(),
            });
        }
        let usable = match entry.bound {
            TtBound::Exact => true,
            TtBound::Lower => entry.value.scalar >= beta,
            TtBound::Upper => entry.value.scalar <= alpha,
        };
        if usable {
            self.stats.hits += 1;
        } else {
            self.stats.misses += 1;
        }
        Some(TtHit {
            usable,
            value: entry.value.clone(),
            best_action: entry.best_action.clone(),
        })
    }

    fn store(&mut self, entry: TtEntry) {
        let index = self.index(entry.identity.signature);
        let replace = self.entries[index].as_ref().is_none_or(|current| {
            current.identity.position_sha256 == entry.identity.position_sha256
                || entry.generation.wrapping_sub(current.generation) > 1
                || entry.depth >= current.depth
        });
        if replace {
            self.entries[index] = Some(entry);
            self.stats.stores = self.stats.stores.saturating_add(1);
        }
    }
}

#[derive(Debug)]
enum SearchFlow {
    Stop(SearchTermination),
    Fatal(SearchError),
}

type SearchStep<T> = Result<T, SearchFlow>;

#[derive(Debug)]
pub enum SearchError {
    Model(ModelError),
    Identity(crate::identity::IdentityError),
    Eval(EvalError),
    Board(crate::board::BoardError),
    Serialize(serde_json::Error),
    IdentityMismatch,
    UnknownSearchMove(ActionId),
    RequiredSearchMoveOmitted(ActionId),
    UnknownAction(ActionId),
    IllegalAction(ActionId),
    UnknownForecast(OutcomeId),
    UnknownObservedOutcome,
    DuplicateObservationId(ObservationId),
    MissingCandidate(crate::model::CandidateId),
    MissingPiece(crate::model::PieceId),
    MissingDisplacedPiece(crate::model::PieceId),
    MissingForcing(ForcingId),
    MissingHypothesis(crate::model::HypothesisId),
    ForecastLimit {
        action_id: ActionId,
        actual: usize,
        limit: usize,
    },
    EvidenceEpochMismatch {
        expected: u64,
        actual: u64,
    },
    Overflow,
    StateInvariant(&'static str),
}

impl fmt::Display for SearchError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Model(error) => write!(formatter, "invalid model: {error}"),
            Self::Identity(error) => write!(formatter, "identity error: {error}"),
            Self::Eval(error) => write!(formatter, "evaluation error: {error}"),
            Self::Board(error) => write!(formatter, "board error: {error}"),
            Self::Serialize(error) => write!(formatter, "serialization error: {error}"),
            Self::IdentityMismatch => formatter.write_str("position identity does not match state"),
            Self::UnknownSearchMove(id) => write!(formatter, "unknown root search move {id}"),
            Self::RequiredSearchMoveOmitted(id) => {
                write!(formatter, "root search moves omit required action {id}")
            }
            Self::UnknownAction(id) => write!(formatter, "unknown action {id}"),
            Self::IllegalAction(id) => write!(formatter, "illegal action {id}"),
            Self::UnknownForecast(id) => write!(formatter, "unknown forecast outcome {id}"),
            Self::UnknownObservedOutcome => {
                formatter.write_str("observed outcome hash was not forecast for the action")
            }
            Self::DuplicateObservationId(id) => {
                write!(formatter, "duplicate observation ID {id}")
            }
            Self::MissingCandidate(id) => write!(formatter, "missing candidate {id}"),
            Self::MissingPiece(id) => write!(formatter, "missing piece {id}"),
            Self::MissingDisplacedPiece(id) => write!(formatter, "missing displaced piece {id}"),
            Self::MissingForcing(id) => write!(formatter, "missing forcing item {id}"),
            Self::MissingHypothesis(id) => write!(formatter, "missing hypothesis {id}"),
            Self::ForecastLimit {
                action_id,
                actual,
                limit,
            } => write!(
                formatter,
                "action {action_id} has {actual} forecasts, exceeding limit {limit}"
            ),
            Self::EvidenceEpochMismatch { expected, actual } => write!(
                formatter,
                "evidence epoch mismatch: expected {expected}, got {actual}"
            ),
            Self::Overflow => formatter.write_str("search integer overflow"),
            Self::StateInvariant(message) => write!(formatter, "search state invariant: {message}"),
        }
    }
}

impl std::error::Error for SearchError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Model(error) => Some(error),
            Self::Identity(error) => Some(error),
            Self::Eval(error) => Some(error),
            Self::Board(error) => Some(error),
            Self::Serialize(error) => Some(error),
            _ => None,
        }
    }
}

impl From<ModelError> for SearchError {
    fn from(error: ModelError) -> Self {
        Self::Model(error)
    }
}

impl From<crate::identity::IdentityError> for SearchError {
    fn from(error: crate::identity::IdentityError) -> Self {
        Self::Identity(error)
    }
}

impl From<EvalError> for SearchError {
    fn from(error: EvalError) -> Self {
        Self::Eval(error)
    }
}

impl From<crate::board::BoardError> for SearchError {
    fn from(error: crate::board::BoardError) -> Self {
        Self::Board(error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::board::{Board, BoardTransition, Lane, Maturity, Square};
    use crate::eval::EvalFeatures;
    use crate::model::{
        ActionCost, ActionEffect, ActionKind, AuthorityLevel, BudgetState, Candidate, CandidateId,
        EngineVersions, EvidenceId, ForcingItem, ForcingSeverity, MandatoryClass, Piece, PieceId,
        PieceRole, PositionSeed, SearchLimits, SearchRequest, TrustLevel,
    };

    fn digest(byte: u8) -> Sha256 {
        Sha256::from_hex(format!("{byte:02x}").repeat(32)).expect("fixture digest")
    }

    fn id<T>(constructor: impl FnOnce(String) -> Result<T, ModelError>, value: &str) -> T {
        constructor(value.to_owned()).expect("fixture ID")
    }

    fn square(lane: Lane, maturity: u8) -> Square {
        Square::new(
            lane,
            Maturity::try_from(maturity).expect("fixture maturity"),
        )
    }

    fn piece(
        name: &str,
        target: Square,
        role: PieceRole,
        side: ArgumentRole,
        mandatory: Option<MandatoryClass>,
        authority: AuthorityLevel,
        relevance: u32,
    ) -> Piece {
        Piece {
            piece_id: id(PieceId::new, name),
            evidence_id: id(EvidenceId::new, &format!("evidence-{name}")),
            source_sha256: digest(name.bytes().fold(1_u8, u8::wrapping_add)),
            square: target,
            role,
            side,
            mandatory,
            authority,
            trust: TrustLevel::Trusted,
            estimated_bytes: 10,
            estimated_tokens: 2,
            forcing_ids: BTreeSet::new(),
            eval_features: EvalFeatures {
                relevance,
                maturity: u32::from(target.maturity.get()),
                exact_binding: 1,
                ..EvalFeatures::default()
            },
        }
    }

    fn candidate(name: &str, target: Square, relevance: u32, action_id: &str) -> Candidate {
        let action_id = id(ActionId::new, action_id);
        Candidate {
            candidate_id: id(CandidateId::new, &format!("candidate-{name}")),
            piece: piece(
                name,
                target,
                PieceRole::Pawn,
                ArgumentRole::Builder,
                None,
                AuthorityLevel::Direct,
                relevance,
            ),
            admission_priority: i32::try_from(relevance).expect("small fixture score"),
            action_ids: BTreeSet::from([action_id]),
        }
    }

    fn action_for_candidate(
        action_id: &str,
        candidate: &Candidate,
        effect: ActionEffect,
        forecasts: Vec<crate::model::ForecastOutcome>,
    ) -> Action {
        Action {
            action_id: id(ActionId::new, action_id),
            kind: ActionKind::Inspect,
            actor: ArgumentRole::Builder,
            target: Some(candidate.piece.square),
            source_piece_id: None,
            mandatory: candidate.piece.mandatory,
            forcing_id: None,
            authority: candidate.piece.authority,
            reduction_exempt: candidate.piece.mandatory.is_some(),
            expected_epoch: 0,
            precondition_sha256: candidate.piece.source_sha256.clone(),
            cost: ActionCost::default(),
            effect,
            forecasts,
        }
    }

    fn admit_effect(candidate: &Candidate, next_side: ArgumentRole) -> ActionEffect {
        ActionEffect {
            piece_changes: vec![PieceChange::Admit {
                candidate_id: candidate.candidate_id.clone(),
            }],
            next_side: Some(next_side),
            ..ActionEffect::default()
        }
    }

    fn position(
        mut active: Vec<Piece>,
        candidates: Vec<Candidate>,
        actions: Vec<Action>,
        forcing_items: Vec<ForcingItem>,
        side_to_move: ArgumentRole,
    ) -> Position {
        let owner = piece(
            "owner-goal",
            square(Lane::A, 8),
            PieceRole::King,
            ArgumentRole::Builder,
            Some(MandatoryClass::OwnerAuthority),
            AuthorityLevel::Owner,
            10,
        );
        active.insert(0, owner);
        let mut board = Board::empty();
        for active_piece in &active {
            board = board
                .transition(&BoardTransition::Admit {
                    piece_id: active_piece.piece_id.as_str().to_owned(),
                    to: active_piece.square,
                })
                .expect("fixture board admission")
                .0;
        }
        Position::from_compiler(PositionSeed {
            world_sha256: digest(240),
            policy_sha256: digest(241),
            board,
            pieces: active,
            displaced: Vec::new(),
            candidates,
            hypotheses: Vec::new(),
            forcing_items,
            observations: Vec::new(),
            actions,
            side_to_move,
            evidence_epoch: 0,
            budgets: BudgetState::default(),
            versions: EngineVersions::default(),
        })
        .expect("valid fixture position")
    }

    fn two_root_position() -> Position {
        let high = candidate("high", square(Lane::C, 4), 30, "inspect-high");
        let low = candidate("low", square(Lane::D, 4), 5, "inspect-low");
        let actions = vec![
            action_for_candidate(
                "inspect-high",
                &high,
                admit_effect(&high, ArgumentRole::Skeptic),
                Vec::new(),
            ),
            action_for_candidate(
                "inspect-low",
                &low,
                admit_effect(&low, ArgumentRole::Skeptic),
                Vec::new(),
            ),
        ];
        position(
            Vec::new(),
            vec![high, low],
            actions,
            Vec::new(),
            ArgumentRole::Builder,
        )
    }

    fn verification_request(max_depth: u16, max_nodes: u64, multipv: u16) -> SearchRequest {
        SearchRequest {
            mode: SearchMode::Verification,
            limits: SearchLimits {
                max_depth,
                max_nodes,
                multipv,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        }
    }

    fn full_window_reference(state: &mut SearchState, depth: u16) -> i64 {
        if depth == 0 {
            let total = state.evaluator.score().total;
            return match state.position.side_to_move {
                ArgumentRole::Builder => total,
                ArgumentRole::Skeptic => -total,
            };
        }
        let actions = state.legal_actions();
        if actions.is_empty() {
            return full_window_reference(state, 0);
        }
        let mut best = NEG_INFINITY;
        for action_id in actions {
            let undo = state.apply(&action_id, None).expect("reference apply");
            let score = -full_window_reference(state, depth - 1);
            state.unapply(undo).expect("reference undo");
            best = best.max(score);
        }
        best
    }

    #[test]
    fn tt_signature_collision_is_never_a_hit() {
        let signature = Signature64::new(7);
        let first = PositionIdentity {
            signature,
            position_sha256: digest(1),
            provenance_sha256: digest(2),
        };
        let second = PositionIdentity {
            signature,
            position_sha256: digest(3),
            provenance_sha256: digest(2),
        };
        let mut table = TranspositionTable::new(1);
        table.store(TtEntry {
            mode: SearchMode::Verification,
            generation: 1,
            identity: first,
            depth: 4,
            bound: TtBound::Exact,
            value: NodeValue {
                scalar: 9,
                breakdown: ScoreBreakdown::acquisition_utility(9, 0)
                    .expect("fixture score is bounded"),
                pv: Vec::new(),
                repetition: None,
                history_dependent: false,
            },
            best_action: None,
        });
        assert_eq!(table.stats.stores, 1);
        assert!(
            table
                .probe(
                    SearchMode::Verification,
                    &second,
                    1,
                    NEG_INFINITY,
                    POS_INFINITY,
                )
                .is_none()
        );
        assert_eq!(table.stats.probes, 1);
        assert_eq!(table.stats.hits, 0);
        assert_eq!(table.stats.collisions, 1);
        table.store(TtEntry {
            mode: SearchMode::Verification,
            generation: 1,
            identity: second,
            depth: 1,
            bound: TtBound::Exact,
            value: NodeValue {
                scalar: 1,
                breakdown: ScoreBreakdown::acquisition_utility(1, 0)
                    .expect("fixture score is bounded"),
                pv: Vec::new(),
                repetition: None,
                history_dependent: false,
            },
            best_action: None,
        });
        assert_eq!(table.stats.stores, 1, "rejected replacement is not a store");
    }

    #[test]
    fn pre_canceled_search_polls_on_first_node() {
        let token = CancellationToken::new();
        token.cancel();
        assert!(token.is_cancelled());
        let limits = SearchLimits::default();
        let mut table = TranspositionTable::new(1);
        let mut observer = NoopObserver;
        let mut context = SearchContext::new(
            &limits,
            &token,
            &mut observer,
            &mut table,
            SearchMode::Verification,
            1,
        );
        assert!(matches!(
            context.poll_control(),
            Err(SearchFlow::Stop(SearchTermination::Canceled))
        ));
        assert_eq!(context.nodes, 0);
        assert_eq!(context.cancellation_polls, 1);
    }

    #[test]
    fn pre_canceled_zero_action_search_still_polls_root() {
        let position = position(
            Vec::new(),
            Vec::new(),
            Vec::new(),
            Vec::new(),
            ArgumentRole::Builder,
        );
        let cancellation = CancellationToken::new();
        cancellation.cancel();
        let result = SearchEngine::default()
            .search(&position, &verification_request(2, 10, 1), &cancellation)
            .expect("pre-canceled result");
        assert_eq!(result.termination, SearchTermination::Canceled);
        assert_eq!(result.cancellation_polls, 1);
        assert_eq!(result.nodes, 0);
    }

    #[test]
    fn searchmoves_cannot_omit_legal_required_roots_in_either_mode() {
        let allowed = candidate("allowed", square(Lane::C, 4), 2, "allowed");
        let mut mandatory = candidate(
            "required-mandatory",
            square(Lane::D, 4),
            3,
            "required-mandatory",
        );
        mandatory.piece.mandatory = Some(MandatoryClass::Safety);
        let exempt = candidate("required-exempt", square(Lane::E, 4), 4, "required-exempt");
        let forcing_id = id(ForcingId::new, "required-forcing-item");
        let allowed_action = action_for_candidate(
            "allowed",
            &allowed,
            admit_effect(&allowed, ArgumentRole::Builder),
            Vec::new(),
        );
        let mandatory_action = action_for_candidate(
            "required-mandatory",
            &mandatory,
            admit_effect(&mandatory, ArgumentRole::Builder),
            Vec::new(),
        );
        let mut exempt_action = action_for_candidate(
            "required-exempt",
            &exempt,
            admit_effect(&exempt, ArgumentRole::Builder),
            Vec::new(),
        );
        exempt_action.reduction_exempt = true;
        let forcing_action = Action {
            action_id: id(ActionId::new, "required-forcing"),
            kind: ActionKind::ResolveContradiction,
            actor: ArgumentRole::Builder,
            target: None,
            source_piece_id: None,
            mandatory: Some(MandatoryClass::ForcingItem),
            forcing_id: Some(forcing_id.clone()),
            authority: AuthorityLevel::Direct,
            reduction_exempt: true,
            expected_epoch: 0,
            precondition_sha256: digest(207),
            cost: ActionCost::default(),
            effect: ActionEffect {
                resolve_forcing_ids: BTreeSet::from([forcing_id.clone()]),
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let position = position(
            Vec::new(),
            vec![allowed, mandatory, exempt],
            vec![
                allowed_action,
                mandatory_action,
                exempt_action,
                forcing_action,
            ],
            vec![ForcingItem {
                forcing_id,
                source_sha256: digest(208),
                severity: ForcingSeverity::Critical,
                resolved: false,
            }],
            ArgumentRole::Builder,
        );

        for mode in [SearchMode::Verification, SearchMode::Acquisition] {
            let omitted_exempt = SearchRequest {
                mode,
                limits: SearchLimits {
                    max_depth: 1,
                    acquisition_horizon: 1,
                    cancel_poll_nodes: 1,
                    ..SearchLimits::default()
                },
                searchmoves: BTreeSet::from([id(ActionId::new, "allowed")]),
            };
            assert!(matches!(
                SearchEngine::default().search(
                    &position,
                    &omitted_exempt,
                    &CancellationToken::new()
                ),
                Err(SearchError::RequiredSearchMoveOmitted(id))
                    if id.as_str() == "required-exempt"
            ));

            let omitted_forcing = SearchRequest {
                searchmoves: BTreeSet::from([
                    id(ActionId::new, "allowed"),
                    id(ActionId::new, "required-exempt"),
                    id(ActionId::new, "required-mandatory"),
                ]),
                ..omitted_exempt
            };
            assert!(matches!(
                SearchEngine::default().search(
                    &position,
                    &omitted_forcing,
                    &CancellationToken::new()
                ),
                Err(SearchError::RequiredSearchMoveOmitted(id))
                    if id.as_str() == "required-forcing"
            ));
        }
    }

    #[test]
    fn apply_unapply_restores_exact_identity_and_incremental_score() {
        let position = two_root_position();
        let before = position.clone();
        let mut state = SearchState::new(position, EvalPolicy::default()).expect("search state");
        let before_score = state.evaluator.score();
        let action_id = id(ActionId::new, "inspect-high");
        let undo = state.apply(&action_id, None).expect("apply action");
        assert_ne!(state.position.position_sha256, before.position_sha256);
        assert_eq!(
            state.position.signature,
            state.position.recomputed_signature().expect("signature")
        );
        assert_eq!(
            state.position.position_sha256,
            state.position.recomputed_sha256().expect("digest")
        );
        assert_ne!(state.evaluator.score(), before_score);
        state.unapply(undo).expect("unapply action");
        assert_eq!(state.position, before);
        assert_eq!(state.evaluator.score(), before_score);
    }

    #[test]
    fn capture_evict_and_hash_bound_recovery_preserve_full_piece_records() {
        let attacker = piece(
            "attacker",
            square(Lane::C, 2),
            PieceRole::Rook,
            ArgumentRole::Builder,
            None,
            AuthorityLevel::Direct,
            8,
        );
        let victim = piece(
            "victim",
            square(Lane::C, 3),
            PieceRole::Knight,
            ArgumentRole::Skeptic,
            None,
            AuthorityLevel::Derived,
            13,
        );
        let evictee = piece(
            "evictee",
            square(Lane::D, 2),
            PieceRole::Pawn,
            ArgumentRole::Builder,
            None,
            AuthorityLevel::Informational,
            2,
        );
        let capture_id = id(ActionId::new, "capture-victim");
        let recover_id = id(ActionId::new, "recover-victim");
        let evict_id = id(ActionId::new, "evict-piece");
        let capture = Action {
            action_id: capture_id.clone(),
            kind: ActionKind::Challenge,
            actor: ArgumentRole::Builder,
            target: Some(victim.square),
            source_piece_id: Some(attacker.piece_id.clone()),
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: attacker.source_sha256.clone(),
            cost: ActionCost::default(),
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Capture {
                    piece_id: attacker.piece_id.clone(),
                    to: victim.square,
                }],
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let recover = Action {
            action_id: recover_id.clone(),
            kind: ActionKind::Recover,
            actor: ArgumentRole::Builder,
            target: Some(square(Lane::E, 4)),
            source_piece_id: Some(victim.piece_id.clone()),
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Derived,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: victim.source_sha256.clone(),
            cost: ActionCost::default(),
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Recover {
                    piece_id: victim.piece_id.clone(),
                    to: square(Lane::E, 4),
                }],
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let evict = Action {
            action_id: evict_id.clone(),
            kind: ActionKind::Evict,
            actor: ArgumentRole::Builder,
            target: Some(evictee.square),
            source_piece_id: Some(evictee.piece_id.clone()),
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: evictee.source_sha256.clone(),
            cost: ActionCost::default(),
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Evict {
                    piece_id: evictee.piece_id.clone(),
                }],
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let position = position(
            vec![attacker, victim.clone(), evictee.clone()],
            Vec::new(),
            vec![capture, recover, evict],
            Vec::new(),
            ArgumentRole::Builder,
        );
        let original = position.clone();
        assert!(!position.action_is_legal(&position.actions[&recover_id]));

        let mut state = SearchState::new(position, EvalPolicy::default()).expect("search state");
        let capture_undo = state.apply(&capture_id, None).expect("capture");
        let displaced = &state.position.displaced[&victim.piece_id];
        assert_eq!(displaced.piece, victim);
        assert_eq!(displaced.reason, DisplacementReason::Capture);
        assert_eq!(displaced.evidence_epoch, 0);
        assert_eq!(displaced.action_id, capture_id);

        let exact_recover = state.position.actions[&recover_id].clone();
        assert!(state.position.action_is_legal(&exact_recover));
        let mut wrong_hash = exact_recover.clone();
        wrong_hash.precondition_sha256 = digest(201);
        assert!(!state.position.action_is_legal(&wrong_hash));
        let mut stale_epoch = exact_recover;
        stale_epoch.expected_epoch = 1;
        assert!(!state.position.action_is_legal(&stale_epoch));

        let recover_undo = state.apply(&recover_id, None).expect("exact recovery");
        let recovered = &state.position.pieces[&victim.piece_id];
        assert_eq!(recovered.source_sha256, victim.source_sha256);
        assert_eq!(recovered.evidence_id, victim.evidence_id);
        assert_eq!(recovered.role, victim.role);
        assert_eq!(recovered.square, square(Lane::E, 4));
        assert!(!state.position.displaced.contains_key(&victim.piece_id));
        assert_eq!(
            state.position.signature,
            state.position.recomputed_signature().expect("signature")
        );
        state.unapply(recover_undo).expect("undo recovery");
        state.unapply(capture_undo).expect("undo capture");
        assert_eq!(state.position, original);

        let evict_undo = state.apply(&evict_id, None).expect("eviction");
        let displaced = &state.position.displaced[&evictee.piece_id];
        assert_eq!(displaced.piece, evictee);
        assert_eq!(displaced.reason, DisplacementReason::Evict);
        assert_eq!(displaced.action_id, evict_id);
        state.unapply(evict_undo).expect("undo eviction");
        assert_eq!(state.position, original);
    }

    #[test]
    fn bounded_randomized_transitions_match_full_identity_and_exact_undo() {
        let mut candidates = Vec::new();
        let mut actions = Vec::new();
        for index in 0..24_usize {
            let square_index = if index >= 7 { index + 1 } else { index };
            let target = Square::from_index(square_index).expect("bounded square");
            let name = format!("random-{index:02}");
            let candidate = candidate(&name, target, (index + 1) as u32, &name);
            let action = action_for_candidate(
                &name,
                &candidate,
                admit_effect(&candidate, ArgumentRole::Builder),
                Vec::new(),
            );
            candidates.push(candidate);
            actions.push(action);
        }
        let position = position(
            Vec::new(),
            candidates,
            actions,
            Vec::new(),
            ArgumentRole::Builder,
        );
        let original = position.clone();
        let original_score = EvalAccumulator::from_position(&position, EvalPolicy::default())
            .expect("fixture score")
            .score();
        let mut state = SearchState::new(position, EvalPolicy::default()).expect("search state");
        let mut undos = Vec::new();
        let mut random = 0x4d59_5df4_d0f3_3173_u64;
        for _ in 0..256 {
            random = random
                .wrapping_mul(6_364_136_223_846_793_005)
                .wrapping_add(1_442_695_040_888_963_407);
            let legal = state.legal_actions();
            if !undos.is_empty() && (random & 3 == 0 || legal.is_empty()) {
                state
                    .unapply(undos.pop().expect("non-empty undo stack"))
                    .expect("random undo");
            } else if !legal.is_empty() {
                let index = (random as usize) % legal.len();
                undos.push(
                    state
                        .apply_acquisition(&legal[index], None)
                        .expect("random apply"),
                );
            }
            assert_eq!(
                state.position.signature,
                state
                    .position
                    .recomputed_signature()
                    .expect("full signature")
            );
            assert_eq!(
                state.position.position_sha256,
                state.position.recomputed_sha256().expect("full digest")
            );
            state
                .evaluator
                .verify_against(&state.position)
                .expect("incremental evaluator");
        }
        while let Some(undo) = undos.pop() {
            state.unapply(undo).expect("final unwind");
        }
        assert_eq!(state.position, original);
        assert_eq!(state.evaluator.score(), original_score);
    }

    #[test]
    fn multipv_is_unique_ranked_and_repeatable() {
        let position = two_root_position();
        let request = verification_request(2, 100, 2);
        let first = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("first search");
        let second = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("repeat search");
        assert_eq!(first.termination, SearchTermination::Completed);
        assert_eq!(first.lines.len(), 2);
        assert_eq!(first.lines[0].rank, 1);
        assert_eq!(first.lines[1].rank, 2);
        assert_eq!(first.lines[0].pv[0].action_id.as_str(), "inspect-high");
        assert_eq!(first.lines[1].pv[0].action_id.as_str(), "inspect-low");
        assert_ne!(
            first.lines[0].pv[0].action_id,
            first.lines[1].pv[0].action_id
        );
        assert_eq!(first.result_sha256, second.result_sha256);
        assert_eq!(first.lines, second.lines);
    }

    #[test]
    fn cancellation_returns_only_last_completed_iteration() {
        let position = two_root_position();
        let request = verification_request(4, 100, 2);
        let cancellation = CancellationToken::new();
        let cancel_from_observer = cancellation.clone();
        let mut observer = move |progress: &SearchProgress| {
            if progress.completed_iteration == 1 {
                cancel_from_observer.cancel();
            }
        };
        let result = SearchEngine::default()
            .search_with_observer(&position, &request, &cancellation, &mut observer)
            .expect("canceled search returns result");
        assert_eq!(result.termination, SearchTermination::Canceled);
        assert_eq!(result.completed_depth, 1);
        assert_eq!(result.completed_iteration, 1);
        assert_eq!(result.lines.len(), 2);
        assert!(result.recommended_action_ids().is_empty());
        assert!(result.cancellation_poll_node_bound <= 256);
    }

    #[test]
    fn node_limit_preserves_last_completed_iteration() {
        let position = two_root_position();
        let result = SearchEngine::default()
            .search(
                &position,
                &verification_request(4, 2, 2),
                &CancellationToken::new(),
            )
            .expect("node-limited search");
        assert_eq!(result.termination, SearchTermination::NodeLimit);
        assert_eq!(result.completed_depth, 1);
        assert_eq!(result.lines.len(), 2);
    }

    #[test]
    fn forcing_quiescence_extends_the_pv() {
        let root_candidate = candidate("root", square(Lane::C, 4), 7, "inspect-root");
        let forcing_id = id(ForcingId::new, "critical-check");
        let root_action = action_for_candidate(
            "inspect-root",
            &root_candidate,
            admit_effect(&root_candidate, ArgumentRole::Skeptic),
            Vec::new(),
        );
        let forcing_action = Action {
            action_id: id(ActionId::new, "resolve-critical"),
            kind: ActionKind::ResolveContradiction,
            actor: ArgumentRole::Skeptic,
            target: None,
            source_piece_id: None,
            mandatory: Some(MandatoryClass::ForcingItem),
            forcing_id: Some(forcing_id.clone()),
            authority: AuthorityLevel::Direct,
            reduction_exempt: true,
            expected_epoch: 0,
            precondition_sha256: digest(44),
            cost: ActionCost::default(),
            effect: ActionEffect {
                resolve_forcing_ids: BTreeSet::from([forcing_id.clone()]),
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let position = position(
            Vec::new(),
            vec![root_candidate],
            vec![root_action, forcing_action],
            vec![ForcingItem {
                forcing_id,
                source_sha256: digest(43),
                severity: ForcingSeverity::Critical,
                resolved: false,
            }],
            ArgumentRole::Builder,
        );
        let result = SearchEngine::default()
            .search(
                &position,
                &verification_request(1, 100, 1),
                &CancellationToken::new(),
            )
            .expect("forcing search");
        assert_eq!(result.lines[0].pv.len(), 2);
        assert_eq!(result.lines[0].pv[1].action_id.as_str(), "resolve-critical");
        assert!(result.nodes >= 2);
    }

    #[test]
    fn unresolved_critical_item_without_action_is_unsafe() {
        let forcing_id = id(ForcingId::new, "unresolved");
        let position = position(
            Vec::new(),
            Vec::new(),
            Vec::new(),
            vec![ForcingItem {
                forcing_id,
                source_sha256: digest(70),
                severity: ForcingSeverity::Critical,
                resolved: false,
            }],
            ArgumentRole::Builder,
        );
        let result = SearchEngine::default()
            .search(
                &position,
                &verification_request(2, 100, 1),
                &CancellationToken::new(),
            )
            .expect("unsafe terminal");
        assert_eq!(result.termination, SearchTermination::Unsafe);
        assert!(result.lines.is_empty());
        assert!(result.recommended_action_ids().is_empty());
    }

    #[test]
    fn resolving_forcing_action_beats_unsafe_noop_at_zero_qdepth() {
        let forcing_id = id(ForcingId::new, "root-critical");
        let resolve_id = id(ActionId::new, "resolve-root-critical");
        let resolve = Action {
            action_id: resolve_id.clone(),
            kind: ActionKind::ResolveContradiction,
            actor: ArgumentRole::Builder,
            target: None,
            source_piece_id: None,
            mandatory: Some(MandatoryClass::ForcingItem),
            forcing_id: Some(forcing_id.clone()),
            authority: AuthorityLevel::Direct,
            reduction_exempt: true,
            expected_epoch: 0,
            precondition_sha256: digest(71),
            cost: ActionCost::default(),
            effect: ActionEffect {
                resolve_forcing_ids: BTreeSet::from([forcing_id.clone()]),
                next_side: Some(ArgumentRole::Skeptic),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let noop = Action {
            action_id: id(ActionId::new, "unsafe-noop"),
            kind: ActionKind::Stop,
            actor: ArgumentRole::Builder,
            target: None,
            source_piece_id: None,
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: digest(72),
            cost: ActionCost::default(),
            effect: ActionEffect {
                next_side: Some(ArgumentRole::Skeptic),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let position = position(
            Vec::new(),
            Vec::new(),
            vec![resolve, noop],
            vec![ForcingItem {
                forcing_id,
                source_sha256: digest(73),
                severity: ForcingSeverity::Critical,
                resolved: false,
            }],
            ArgumentRole::Builder,
        );
        let request = SearchRequest {
            mode: SearchMode::Verification,
            limits: SearchLimits {
                max_depth: 1,
                quiescence_depth: 0,
                multipv: 2,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("forcing root search");
        assert_eq!(result.termination, SearchTermination::Completed);
        assert_eq!(result.lines.len(), 1);
        assert_eq!(result.lines[0].pv[0].action_id, resolve_id);
        assert_eq!(result.recommended_action_ids(), vec![resolve_id]);
    }

    #[test]
    fn nested_unresolved_forcing_never_becomes_a_quiescence_win() {
        let first_id = id(ForcingId::new, "nested-first");
        let second_id = id(ForcingId::new, "nested-second");
        let final_id = id(ForcingId::new, "nested-final");
        let safe_id = id(ActionId::new, "resolve-all-root");
        let safe = Action {
            action_id: safe_id.clone(),
            kind: ActionKind::ResolveContradiction,
            actor: ArgumentRole::Builder,
            target: None,
            source_piece_id: None,
            mandatory: Some(MandatoryClass::ForcingItem),
            forcing_id: Some(first_id.clone()),
            authority: AuthorityLevel::Direct,
            reduction_exempt: true,
            expected_epoch: 0,
            precondition_sha256: digest(74),
            cost: ActionCost::default(),
            effect: ActionEffect {
                resolve_forcing_ids: BTreeSet::from([first_id.clone(), second_id.clone()]),
                next_side: Some(ArgumentRole::Skeptic),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let chain = Action {
            action_id: id(ActionId::new, "resolve-first-only"),
            kind: ActionKind::ResolveContradiction,
            actor: ArgumentRole::Builder,
            target: None,
            source_piece_id: None,
            mandatory: Some(MandatoryClass::ForcingItem),
            forcing_id: Some(first_id.clone()),
            authority: AuthorityLevel::Direct,
            reduction_exempt: true,
            expected_epoch: 0,
            precondition_sha256: digest(75),
            cost: ActionCost::default(),
            effect: ActionEffect {
                resolve_forcing_ids: BTreeSet::from([first_id.clone()]),
                next_side: Some(ArgumentRole::Skeptic),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let nested_response = Action {
            action_id: id(ActionId::new, "resolve-second-create-final"),
            kind: ActionKind::ResolveContradiction,
            actor: ArgumentRole::Skeptic,
            target: None,
            source_piece_id: None,
            mandatory: Some(MandatoryClass::ForcingItem),
            forcing_id: Some(second_id.clone()),
            authority: AuthorityLevel::Direct,
            reduction_exempt: true,
            expected_epoch: 0,
            precondition_sha256: digest(76),
            cost: ActionCost::default(),
            effect: ActionEffect {
                resolve_forcing_ids: BTreeSet::from([second_id.clone()]),
                add_forcing_items: vec![ForcingItem {
                    forcing_id: final_id.clone(),
                    source_sha256: digest(77),
                    severity: ForcingSeverity::Critical,
                    resolved: false,
                }],
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let position = position(
            Vec::new(),
            Vec::new(),
            vec![safe, chain, nested_response],
            vec![
                ForcingItem {
                    forcing_id: first_id,
                    source_sha256: digest(78),
                    severity: ForcingSeverity::Critical,
                    resolved: false,
                },
                ForcingItem {
                    forcing_id: second_id,
                    source_sha256: digest(79),
                    severity: ForcingSeverity::Critical,
                    resolved: false,
                },
            ],
            ArgumentRole::Builder,
        );
        let request = SearchRequest {
            mode: SearchMode::Verification,
            limits: SearchLimits {
                max_depth: 1,
                quiescence_depth: 2,
                multipv: 2,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("nested forcing search");
        assert_eq!(result.termination, SearchTermination::Completed);
        assert_eq!(result.lines.len(), 1);
        assert_eq!(result.lines[0].pv[0].action_id, safe_id);
    }

    #[test]
    fn exhausted_action_budget_is_truthful() {
        let mut position = two_root_position();
        position.budgets.actions_remaining = 0;
        for action in position.actions.values_mut() {
            action.cost.actions = 1;
        }
        position
            .refresh_identities()
            .expect("refresh fixture identity");
        let result = SearchEngine::default()
            .search(
                &position,
                &verification_request(1, 100, 1),
                &CancellationToken::new(),
            )
            .expect("budget terminal");
        assert_eq!(result.termination, SearchTermination::ActionBudget);
        assert!(result.lines.is_empty());
    }

    #[test]
    fn exhausted_token_and_spend_budgets_are_truthful() {
        for (termination, configure) in [
            (SearchTermination::TokenBudget, 0_u8),
            (SearchTermination::SpendBudget, 1_u8),
        ] {
            let mut position = two_root_position();
            for action in position.actions.values_mut() {
                if configure == 0 {
                    action.cost.tokens = 1;
                } else {
                    action.cost.spend_micros = 1;
                }
            }
            if configure == 0 {
                position.budgets.tokens_remaining = 0;
            } else {
                position.budgets.spend_micros_remaining = 0;
            }
            position
                .refresh_identities()
                .expect("refresh fixture identity");
            let result = SearchEngine::default()
                .search(
                    &position,
                    &verification_request(1, 100, 1),
                    &CancellationToken::new(),
                )
                .expect("budget terminal");
            assert_eq!(result.termination, termination);
            assert!(result.lines.is_empty());
        }
    }

    #[test]
    fn zero_soft_and_hard_time_limits_stop_deterministically() {
        let position = two_root_position();
        let soft = SearchRequest {
            mode: SearchMode::Verification,
            limits: SearchLimits {
                soft_time_ms: Some(0),
                hard_time_ms: None,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let soft_result = SearchEngine::default()
            .search(&position, &soft, &CancellationToken::new())
            .expect("soft stop");
        assert_eq!(soft_result.termination, SearchTermination::SoftTime);
        assert_eq!(soft_result.completed_depth, 0);

        let hard = SearchRequest {
            mode: SearchMode::Verification,
            limits: SearchLimits {
                soft_time_ms: None,
                hard_time_ms: Some(0),
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let hard_result = SearchEngine::default()
            .search(&position, &hard, &CancellationToken::new())
            .expect("hard stop");
        assert_eq!(hard_result.termination, SearchTermination::HardTime);
        assert_eq!(hard_result.completed_depth, 0);
        assert_eq!(hard_result.nodes, 0);
    }

    #[test]
    fn forecastless_acquisition_recommends_and_observation_forces_replan() {
        let high = candidate("acquire-high", square(Lane::C, 4), 40, "acquire-high");
        let low = candidate("acquire-low", square(Lane::D, 4), 3, "acquire-low");
        let actions = vec![
            action_for_candidate("acquire-high", &high, ActionEffect::default(), Vec::new()),
            action_for_candidate("acquire-low", &low, ActionEffect::default(), Vec::new()),
        ];
        let mut position = position(
            Vec::new(),
            vec![high, low],
            actions,
            Vec::new(),
            ArgumentRole::Builder,
        );
        let request = SearchRequest {
            mode: SearchMode::Acquisition,
            limits: SearchLimits {
                acquisition_horizon: 2,
                multipv: 2,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let mut engine = SearchEngine::default();
        let result = engine
            .search(&position, &request, &CancellationToken::new())
            .expect("forecastless acquisition");
        assert_eq!(result.lines[0].pv[0].action_id.as_str(), "acquire-high");
        assert_eq!(position.candidates.len(), 2);
        assert!(position.board.locate("acquire-high").is_none());
        let before = position.clone();
        let undo = engine
            .apply_observation(
                &mut position,
                &id(ActionId::new, "acquire-high"),
                0,
                id(ObservationId::new, "observed-high"),
                &digest(99),
            )
            .expect("exact observation");
        assert_eq!(position.evidence_epoch, 1);
        assert_ne!(position.position_sha256, before.position_sha256);
        assert!(
            !position
                .actions
                .contains_key(&id(ActionId::new, "acquire-high"))
        );
        assert!(
            position
                .candidates
                .contains_key(&id(CandidateId::new, "candidate-acquire-high"))
        );
        let replanned = engine
            .search(&position, &request, &CancellationToken::new())
            .expect("fresh replan");
        assert_eq!(replanned.lines[0].pv[0].action_id.as_str(), "acquire-low");
        SearchEngine::unapply_observation(&mut position, undo);
        assert_eq!(position, before);
    }

    #[test]
    fn forecastless_metadata_prior_orders_without_projecting_candidate() {
        let high = candidate("prior-high", square(Lane::C, 4), 500, "prior-high");
        let low = candidate("prior-low", square(Lane::D, 4), 1, "prior-low");
        let actions = vec![
            action_for_candidate("prior-high", &high, ActionEffect::default(), Vec::new()),
            action_for_candidate("prior-low", &low, ActionEffect::default(), Vec::new()),
        ];
        let position = position(
            Vec::new(),
            vec![high, low],
            actions,
            Vec::new(),
            ArgumentRole::Builder,
        );
        let before = position.clone();
        let request = SearchRequest {
            mode: SearchMode::Acquisition,
            limits: SearchLimits {
                acquisition_horizon: 1,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("metadata-prior acquisition");
        assert_eq!(result.lines[0].pv[0].action_id.as_str(), "prior-high");
        assert!(result.lines[0].score.information_gain > 0);
        assert_eq!(position, before);
    }

    #[test]
    fn direct_candidate_metadata_prior_scores_large_frontier_linearly() {
        const FRONTIER: usize = 1_000;
        let mut candidates = Vec::with_capacity(FRONTIER);
        let mut actions = Vec::with_capacity(FRONTIER);
        for index in 0..FRONTIER {
            let action_text = format!("direct.{index:04}");
            let mut item = candidate(
                &format!("frontier-{index:04}"),
                square(Lane::C, 4),
                u32::try_from(index + 1).expect("small relevance"),
                &action_text,
            );
            item.candidate_id = id(CandidateId::new, &action_text);
            actions.push(action_for_candidate(
                &action_text,
                &item,
                ActionEffect::default(),
                Vec::new(),
            ));
            candidates.push(item);
        }
        let position = position(
            Vec::new(),
            candidates,
            actions,
            Vec::new(),
            ArgumentRole::Builder,
        );
        let request = SearchRequest {
            mode: SearchMode::Acquisition,
            limits: SearchLimits {
                max_nodes: 2_000,
                acquisition_horizon: 1,
                multipv: 1,
                cancel_poll_nodes: 64,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("large direct metadata frontier");
        assert_eq!(result.termination, SearchTermination::Completed);
        assert_eq!(result.nodes, FRONTIER as u64);
        assert_eq!(result.lines[0].pv[0].action_id.as_str(), "direct.0999");
    }

    #[test]
    fn duplicate_observation_ids_are_rejected_without_mutation() {
        let mut position = two_root_position();
        let engine = SearchEngine::default();
        let observation_id = id(ObservationId::new, "duplicate-observation");
        engine
            .apply_observation(
                &mut position,
                &id(ActionId::new, "inspect-high"),
                0,
                observation_id.clone(),
                &digest(204),
            )
            .expect("first observation");
        let after_first = position.clone();
        assert!(matches!(
            engine.apply_observation(
                &mut position,
                &id(ActionId::new, "inspect-high"),
                1,
                observation_id.clone(),
                &digest(204),
            ),
            Err(SearchError::DuplicateObservationId(id)) if id == observation_id
        ));
        assert_eq!(position, after_first);

        let mut conflicting = two_root_position();
        conflicting.observations.insert(
            observation_id.clone(),
            Observation {
                observation_id: observation_id.clone(),
                action_id: id(ActionId::new, "historical-action"),
                outcome_sha256: digest(205),
                evidence_epoch: 0,
            },
        );
        conflicting
            .refresh_identities()
            .expect("conflicting fixture identity");
        let before_conflict = conflicting.clone();
        assert!(matches!(
            engine.apply_observation(
                &mut conflicting,
                &id(ActionId::new, "inspect-high"),
                0,
                observation_id.clone(),
                &digest(206),
            ),
            Err(SearchError::DuplicateObservationId(id)) if id == observation_id
        ));
        assert_eq!(conflicting, before_conflict);
    }

    #[test]
    fn acquisition_beam_keeps_low_value_mandatory_action() {
        let root = candidate("beam-root", square(Lane::C, 4), 1, "beam-root");
        let mut mandatory = candidate("mandatory", square(Lane::G, 4), 1, "mandatory-next");
        mandatory.piece.mandatory = Some(MandatoryClass::Safety);
        let high = candidate("reducible", square(Lane::D, 4), 100, "reducible-next");
        let outcome_id = id(OutcomeId::new, "beam-outcome");
        let root_action = action_for_candidate(
            "beam-root",
            &root,
            ActionEffect::default(),
            vec![crate::model::ForecastOutcome {
                outcome_id: outcome_id.clone(),
                outcome_sha256: digest(120),
                probability_ppm: crate::model::PROBABILITY_SCALE,
                effect: ActionEffect {
                    next_side: Some(ArgumentRole::Skeptic),
                    ..ActionEffect::default()
                },
            }],
        );
        let mut mandatory_action = action_for_candidate(
            "mandatory-next",
            &mandatory,
            ActionEffect::default(),
            Vec::new(),
        );
        mandatory_action.actor = ArgumentRole::Skeptic;
        let mut high_action =
            action_for_candidate("reducible-next", &high, ActionEffect::default(), Vec::new());
        high_action.actor = ArgumentRole::Skeptic;
        let position = position(
            Vec::new(),
            vec![root, mandatory, high],
            vec![root_action, mandatory_action, high_action],
            Vec::new(),
            ArgumentRole::Builder,
        );
        let request = SearchRequest {
            mode: SearchMode::Acquisition,
            limits: SearchLimits {
                acquisition_horizon: 2,
                beam_width: 1,
                multipv: 1,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::from([id(ActionId::new, "beam-root")]),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("beam search");
        assert_eq!(result.completed_depth, 2);
        assert_eq!(result.lines[0].pv.len(), 2);
        assert_eq!(result.lines[0].pv[1].action_id.as_str(), "mandatory-next");
        assert_eq!(result.lines[0].pv[1].conditional_on, Some(outcome_id));
    }

    #[test]
    fn acquisition_beam_shallow_scores_before_reducing_decisive_candidate() {
        let root = candidate("guard-root", square(Lane::C, 4), 1, "guard-root");
        let low = candidate("a-low", square(Lane::D, 4), 1, "a-low");
        let decisive = candidate("z-decisive", square(Lane::E, 4), 500, "z-decisive");
        let outcome_id = id(OutcomeId::new, "guard-outcome");
        let root_action = action_for_candidate(
            "guard-root",
            &root,
            ActionEffect::default(),
            vec![crate::model::ForecastOutcome {
                outcome_id: outcome_id.clone(),
                outcome_sha256: digest(121),
                probability_ppm: crate::model::PROBABILITY_SCALE,
                effect: ActionEffect::default(),
            }],
        );
        let low_action = action_for_candidate("a-low", &low, ActionEffect::default(), Vec::new());
        let decisive_action =
            action_for_candidate("z-decisive", &decisive, ActionEffect::default(), Vec::new());
        let position = position(
            Vec::new(),
            vec![root, low, decisive],
            vec![root_action, low_action, decisive_action],
            Vec::new(),
            ArgumentRole::Builder,
        );
        let request = SearchRequest {
            mode: SearchMode::Acquisition,
            limits: SearchLimits {
                acquisition_horizon: 2,
                beam_width: 1,
                multipv: 1,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::from([id(ActionId::new, "guard-root")]),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("guarded beam search");
        assert_eq!(result.completed_depth, 2);
        assert_eq!(result.lines[0].pv.len(), 2);
        assert_eq!(result.lines[0].pv[1].action_id.as_str(), "z-decisive");
        assert_eq!(result.lines[0].pv[1].conditional_on, Some(outcome_id));
    }

    #[test]
    fn impossible_forecast_is_excluded_before_acquisition_mutates_state() {
        let candidate = candidate(
            "malformed-forecast",
            square(Lane::C, 4),
            10,
            "malformed-forecast",
        );
        let mut action = action_for_candidate(
            "malformed-forecast",
            &candidate,
            ActionEffect::default(),
            Vec::new(),
        );
        action.forecasts = vec![crate::model::ForecastOutcome {
            outcome_id: id(OutcomeId::new, "impossible"),
            outcome_sha256: digest(122),
            probability_ppm: crate::model::PROBABILITY_SCALE,
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Capture {
                    piece_id: id(PieceId::new, "owner-goal"),
                    to: square(Lane::H, 1),
                }],
                ..ActionEffect::default()
            },
        }];
        let action_id = action.action_id.clone();
        let position = position(
            Vec::new(),
            vec![candidate],
            vec![action],
            Vec::new(),
            ArgumentRole::Builder,
        );
        assert!(!position.action_is_legal(&position.actions[&action_id]));
        let request = SearchRequest {
            mode: SearchMode::Acquisition,
            limits: SearchLimits {
                acquisition_horizon: 2,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::from([action_id]),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("malformed forecast is safely excluded");
        assert_eq!(result.termination, SearchTermination::Unknown);
        assert!(result.lines.is_empty());
    }

    #[test]
    fn exact_lower_and_upper_tt_bounds_obey_windows() {
        for (bound, alpha, beta, usable) in [
            (TtBound::Exact, 10, 20, true),
            (TtBound::Lower, 0, 9, true),
            (TtBound::Lower, 10, 20, false),
            (TtBound::Upper, 10, 20, true),
            (TtBound::Upper, 0, 9, false),
        ] {
            let identity = PositionIdentity {
                signature: Signature64::new(11),
                position_sha256: digest(130),
                provenance_sha256: digest(131),
            };
            let mut table = TranspositionTable::new(1);
            table.store(TtEntry {
                mode: SearchMode::Verification,
                generation: 1,
                identity: identity.clone(),
                depth: 2,
                bound,
                value: NodeValue {
                    scalar: 10,
                    breakdown: ScoreBreakdown::acquisition_utility(10, 0).expect("fixture score"),
                    pv: Vec::new(),
                    repetition: None,
                    history_dependent: false,
                },
                best_action: None,
            });
            assert_eq!(
                table
                    .probe(SearchMode::Verification, &identity, 2, alpha, beta)
                    .expect("exact key")
                    .usable,
                usable
            );
        }
    }

    #[test]
    fn pvs_zero_window_matches_full_window_reference_with_negative_alpha() {
        let root_a = candidate("root-a", square(Lane::C, 4), 1, "root-a");
        let root_b = candidate("root-b", square(Lane::D, 4), 100, "root-b");
        let mut skeptic_a = candidate("skeptic-a", square(Lane::E, 4), 150, "skeptic-a");
        skeptic_a.piece.side = ArgumentRole::Skeptic;
        let mut skeptic_b = candidate("skeptic-b", square(Lane::F, 4), 120, "skeptic-b");
        skeptic_b.piece.side = ArgumentRole::Skeptic;

        let root_a_action = action_for_candidate(
            "root-a",
            &root_a,
            admit_effect(&root_a, ArgumentRole::Skeptic),
            Vec::new(),
        );
        let root_b_action = action_for_candidate(
            "root-b",
            &root_b,
            admit_effect(&root_b, ArgumentRole::Skeptic),
            Vec::new(),
        );
        let mut skeptic_a_action = action_for_candidate(
            "skeptic-a",
            &skeptic_a,
            admit_effect(&skeptic_a, ArgumentRole::Builder),
            Vec::new(),
        );
        skeptic_a_action.actor = ArgumentRole::Skeptic;
        let mut skeptic_b_action = action_for_candidate(
            "skeptic-b",
            &skeptic_b,
            admit_effect(&skeptic_b, ArgumentRole::Builder),
            Vec::new(),
        );
        skeptic_b_action.actor = ArgumentRole::Skeptic;
        let position = position(
            Vec::new(),
            vec![root_a, root_b, skeptic_a, skeptic_b],
            vec![
                root_a_action,
                root_b_action,
                skeptic_a_action,
                skeptic_b_action,
            ],
            Vec::new(),
            ArgumentRole::Builder,
        );
        let mut reference_state =
            SearchState::new(position.clone(), EvalPolicy::default()).expect("reference state");
        let expected = full_window_reference(&mut reference_state, 2);

        let limits = SearchLimits {
            max_depth: 2,
            quiescence_depth: 0,
            cancel_poll_nodes: 1,
            ..SearchLimits::default()
        };
        let cancellation = CancellationToken::new();
        let mut observer = NoopObserver;
        let mut table = TranspositionTable::new(64);
        let mut context = SearchContext::new(
            &limits,
            &cancellation,
            &mut observer,
            &mut table,
            SearchMode::Verification,
            1,
        );
        let mut pvs_state = SearchState::new(position, EvalPolicy::default()).expect("PVS state");
        let first = pvs(&mut pvs_state, &mut context, 2, 0, -50, 100).expect("PVS completes");
        assert_eq!(first.scalar, expected);
        assert_eq!(first.pv[0].action_id.as_str(), "root-b");
        let hits_before = context.tt.stats.hits;
        let second = pvs(&mut pvs_state, &mut context, 2, 0, -50, 100).expect("exact TT replay");
        assert_eq!(second.scalar, expected);
        assert!(context.tt.stats.hits > hits_before);
    }

    #[test]
    fn illegal_cached_move_is_rejected_before_use() {
        let position = two_root_position();
        let mut state = SearchState::new(position.clone(), EvalPolicy::default()).expect("state");
        let mut table = TranspositionTable::new(1);
        table.store(TtEntry {
            mode: SearchMode::Verification,
            generation: 1,
            identity: position.identity(),
            depth: 1,
            bound: TtBound::Exact,
            value: NodeValue {
                scalar: 999,
                breakdown: ScoreBreakdown::acquisition_utility(999, 0).expect("fixture score"),
                pv: Vec::new(),
                repetition: None,
                history_dependent: false,
            },
            best_action: Some(id(ActionId::new, "not-legal")),
        });
        let limits = SearchLimits {
            max_depth: 1,
            cancel_poll_nodes: 1,
            ..SearchLimits::default()
        };
        let cancellation = CancellationToken::new();
        let mut observer = NoopObserver;
        let mut context = SearchContext::new(
            &limits,
            &cancellation,
            &mut observer,
            &mut table,
            SearchMode::Verification,
            1,
        );
        let value = pvs(&mut state, &mut context, 1, 0, NEG_INFINITY, POS_INFINITY)
            .expect("PVS re-searches");
        assert_ne!(value.scalar, 999);
        assert_eq!(context.tt.stats.rejected_moves, 1);
    }

    #[test]
    fn exact_epoch_cycle_reports_repetition() {
        let mover = piece(
            "mover",
            square(Lane::C, 2),
            PieceRole::Rook,
            ArgumentRole::Builder,
            None,
            AuthorityLevel::Direct,
            3,
        );
        let forward = Action {
            action_id: id(ActionId::new, "forward"),
            kind: ActionKind::Relane,
            actor: ArgumentRole::Builder,
            target: Some(square(Lane::D, 2)),
            source_piece_id: Some(mover.piece_id.clone()),
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: mover.source_sha256.clone(),
            cost: ActionCost {
                actions: 1,
                ..ActionCost::default()
            },
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Move {
                    piece_id: mover.piece_id.clone(),
                    to: square(Lane::D, 2),
                }],
                next_side: Some(ArgumentRole::Skeptic),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let backward = Action {
            action_id: id(ActionId::new, "backward"),
            kind: ActionKind::Relane,
            actor: ArgumentRole::Skeptic,
            target: Some(square(Lane::C, 2)),
            source_piece_id: Some(mover.piece_id.clone()),
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: mover.source_sha256.clone(),
            cost: ActionCost {
                actions: 1,
                ..ActionCost::default()
            },
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Move {
                    piece_id: mover.piece_id.clone(),
                    to: square(Lane::C, 2),
                }],
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let position = position(
            vec![mover],
            Vec::new(),
            vec![forward, backward],
            Vec::new(),
            ArgumentRole::Builder,
        );
        let mut apply_state =
            SearchState::new(position.clone(), EvalPolicy::default()).expect("state");
        let before = apply_state.position.clone();
        let before_score = apply_state.evaluator.score();
        let undo = apply_state
            .apply(&id(ActionId::new, "forward"), None)
            .expect("relane move");
        assert_eq!(
            apply_state.position.pieces[&id(PieceId::new, "mover")]
                .eval_features
                .maturity,
            2
        );
        assert_eq!(apply_state.evaluator.score(), before_score);
        assert_eq!(
            apply_state.position.signature,
            apply_state
                .position
                .recomputed_signature()
                .expect("full signature")
        );
        apply_state.unapply(undo).expect("undo relane move");
        assert_eq!(apply_state.position, before);
        let request = SearchRequest {
            mode: SearchMode::Verification,
            limits: SearchLimits {
                max_depth: 5,
                quiescence_depth: 0,
                repetition_threshold: 2,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("cycle search");
        assert_eq!(result.termination, SearchTermination::Repetition);
        assert!(result.recommended_action_ids().is_empty());
        assert!(result.repetition.is_some());
        assert!(result.encountered_repetition.is_some());
        assert_eq!(result.evidence_epoch, 0);
        assert_eq!(result.lines[0].score.total, 0);
        assert_ne!(
            result
                .repetition
                .as_ref()
                .expect("repetition report")
                .action_stream_sha256,
            Sha256::digest_bytes(b"")
        );
    }

    #[test]
    fn persisted_exact_no_progress_tuple_selects_stop_at_root() {
        let repeated_candidate = candidate(
            "repeat-observation",
            square(Lane::C, 4),
            100,
            "repeat-observation",
        );
        let repeated_action = action_for_candidate(
            "repeat-observation",
            &repeated_candidate,
            ActionEffect::default(),
            Vec::new(),
        );
        let stop_action = Action {
            action_id: id(ActionId::new, "strategy-stop"),
            kind: ActionKind::Stop,
            actor: ArgumentRole::Builder,
            target: None,
            source_piece_id: None,
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: digest(209),
            cost: ActionCost::default(),
            effect: ActionEffect::default(),
            forecasts: Vec::new(),
        };
        let repeated_action_id = repeated_action.action_id.clone();
        let repeated_outcome = digest(210);
        let mut position = position(
            Vec::new(),
            vec![repeated_candidate],
            vec![repeated_action, stop_action],
            Vec::new(),
            ArgumentRole::Builder,
        );
        for (observation_id, action_id, outcome_sha256) in [
            (
                "a-repeat",
                repeated_action_id.clone(),
                repeated_outcome.clone(),
            ),
            (
                "m-unrelated",
                id(ActionId::new, "historical-other"),
                digest(211),
            ),
            (
                "z-repeat",
                repeated_action_id.clone(),
                repeated_outcome.clone(),
            ),
        ] {
            let observation_id = id(ObservationId::new, observation_id);
            position.observations.insert(
                observation_id.clone(),
                Observation {
                    observation_id,
                    action_id,
                    outcome_sha256,
                    evidence_epoch: 0,
                },
            );
        }
        position
            .refresh_identities()
            .expect("historical repetition identity");
        let repeated_tuple = (repeated_action_id, repeated_outcome, 0_u64);
        let expected_stream_sha256 =
            Sha256::digest_serializable(&vec![repeated_tuple.clone(), repeated_tuple])
                .expect("exact tuple stream hash");

        for mode in [SearchMode::Verification, SearchMode::Acquisition] {
            let request = SearchRequest {
                mode,
                limits: SearchLimits {
                    max_depth: 1,
                    acquisition_horizon: 1,
                    repetition_threshold: 2,
                    cancel_poll_nodes: 1,
                    ..SearchLimits::default()
                },
                searchmoves: BTreeSet::new(),
            };
            let result = SearchEngine::default()
                .search(&position, &request, &CancellationToken::new())
                .expect("historical loop guard");
            assert_eq!(result.termination, SearchTermination::Completed);
            assert_eq!(result.lines[0].pv[0].action_id.as_str(), "strategy-stop");
            let repetition = result.repetition.expect("root repetition report");
            assert_eq!(repetition.count, 2);
            assert_eq!(repetition.evidence_epoch, 0);
            assert_eq!(repetition.action_stream_sha256, expected_stream_sha256);
            assert_eq!(result.encountered_repetition, Some(repetition));
        }
    }

    #[test]
    fn observation_epoch_releases_old_repetition_suppression() {
        let repeated_candidate = candidate("epoch-repeat", square(Lane::C, 4), 200, "epoch-repeat");
        let advance_candidate = candidate("epoch-advance", square(Lane::D, 4), 1, "epoch-advance");
        let repeated_action = action_for_candidate(
            "epoch-repeat",
            &repeated_candidate,
            ActionEffect::default(),
            Vec::new(),
        );
        let advance_action = action_for_candidate(
            "epoch-advance",
            &advance_candidate,
            ActionEffect::default(),
            Vec::new(),
        );
        let stop_action = Action {
            action_id: id(ActionId::new, "epoch-stop"),
            kind: ActionKind::Stop,
            actor: ArgumentRole::Builder,
            target: None,
            source_piece_id: None,
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: digest(212),
            cost: ActionCost::default(),
            effect: ActionEffect::default(),
            forecasts: Vec::new(),
        };
        let repeated_action_id = repeated_action.action_id.clone();
        let advance_action_id = advance_action.action_id.clone();
        let old_outcome = digest(213);
        let mut position = position(
            Vec::new(),
            vec![repeated_candidate, advance_candidate],
            vec![repeated_action, advance_action, stop_action],
            Vec::new(),
            ArgumentRole::Builder,
        );
        for suffix in ["a", "b"] {
            let observation_id = id(ObservationId::new, &format!("old-repeat-{suffix}"));
            position.observations.insert(
                observation_id.clone(),
                Observation {
                    observation_id,
                    action_id: repeated_action_id.clone(),
                    outcome_sha256: old_outcome.clone(),
                    evidence_epoch: 0,
                },
            );
        }
        position
            .refresh_identities()
            .expect("old repetition identity");
        let request = SearchRequest {
            mode: SearchMode::Acquisition,
            limits: SearchLimits {
                acquisition_horizon: 1,
                repetition_threshold: 2,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let before = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("old epoch suppresses repeated root");
        assert_ne!(before.lines[0].pv[0].action_id, repeated_action_id);
        assert_eq!(
            before.repetition.as_ref().map(|item| item.evidence_epoch),
            Some(0)
        );

        let engine = SearchEngine::default();
        engine
            .apply_observation(
                &mut position,
                &advance_action_id,
                0,
                id(ObservationId::new, "epoch-advance-observation"),
                &digest(214),
            )
            .expect("supported observation advances evidence epoch");
        assert_eq!(position.evidence_epoch, 1);
        let after = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("new evidence releases old repetition suppression");
        assert_eq!(after.lines[0].pv[0].action_id, repeated_action_id);
        assert!(after.repetition.is_none());
    }

    #[test]
    fn explored_loop_is_diagnostic_when_principal_line_improves() {
        let mover = piece(
            "branch-mover",
            square(Lane::C, 2),
            PieceRole::Rook,
            ArgumentRole::Builder,
            None,
            AuthorityLevel::Direct,
            1,
        );
        let improvement = candidate("improvement", square(Lane::D, 4), 200, "choose-improvement");
        let forward = Action {
            action_id: id(ActionId::new, "branch-forward"),
            kind: ActionKind::Relane,
            actor: ArgumentRole::Builder,
            target: Some(square(Lane::E, 2)),
            source_piece_id: Some(mover.piece_id.clone()),
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: mover.source_sha256.clone(),
            cost: ActionCost {
                actions: 1,
                ..ActionCost::default()
            },
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Move {
                    piece_id: mover.piece_id.clone(),
                    to: square(Lane::E, 2),
                }],
                next_side: Some(ArgumentRole::Skeptic),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let backward = Action {
            action_id: id(ActionId::new, "branch-backward"),
            kind: ActionKind::Relane,
            actor: ArgumentRole::Skeptic,
            target: Some(square(Lane::C, 2)),
            source_piece_id: Some(mover.piece_id.clone()),
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: 0,
            precondition_sha256: mover.source_sha256.clone(),
            cost: ActionCost {
                actions: 1,
                ..ActionCost::default()
            },
            effect: ActionEffect {
                piece_changes: vec![PieceChange::Move {
                    piece_id: mover.piece_id.clone(),
                    to: square(Lane::C, 2),
                }],
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        };
        let improve = action_for_candidate(
            "choose-improvement",
            &improvement,
            admit_effect(&improvement, ArgumentRole::Skeptic),
            Vec::new(),
        );
        let position = position(
            vec![mover],
            vec![improvement],
            vec![forward, backward, improve],
            Vec::new(),
            ArgumentRole::Builder,
        );
        let request = SearchRequest {
            mode: SearchMode::Verification,
            limits: SearchLimits {
                max_depth: 3,
                quiescence_depth: 0,
                repetition_threshold: 2,
                cancel_poll_nodes: 1,
                ..SearchLimits::default()
            },
            searchmoves: BTreeSet::new(),
        };
        let result = SearchEngine::default()
            .search(&position, &request, &CancellationToken::new())
            .expect("branching repetition search");
        assert_eq!(result.termination, SearchTermination::Completed);
        assert_eq!(
            result.lines[0].pv[0].action_id.as_str(),
            "choose-improvement"
        );
        assert!(result.lines[0].score.total > 0);
        assert!(result.repetition.is_none());
        assert!(result.encountered_repetition.is_some());
    }

    #[test]
    fn pack_binding_recomputes_and_validates_exact_result_hash() {
        let position = two_root_position();
        let mut result = SearchEngine::default()
            .search(
                &position,
                &verification_request(1, 100, 1),
                &CancellationToken::new(),
            )
            .expect("search result");
        result.validate_result_sha256().expect("initial exact hash");
        let before = result.result_sha256.clone();
        let pack_sha256 = digest(203);
        result
            .bind_pack_sha256(pack_sha256.clone())
            .expect("pack binding");
        assert_eq!(result.pack_sha256, Some(pack_sha256));
        assert_ne!(result.result_sha256, before);
        result.validate_result_sha256().expect("pack-bound hash");
        result.nodes += 1;
        assert!(matches!(
            result.validate_result_sha256(),
            Err(crate::identity::IdentityError::DigestMismatch)
        ));
    }
}
