//! Transparent, integer-only incremental evaluation.

use std::collections::BTreeMap;
use std::fmt;

use serde::{Deserialize, Serialize};

use crate::model::{ArgumentRole, Piece, PieceId, Position};

/// Raw bounded integer features supplied by the compiler for one piece.
/// Floating-point values, including NaN and infinities, are not part of the
/// schema and are rejected by deserialization.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EvalFeatures {
    pub authority: u32,
    pub relevance: u32,
    pub maturity: u32,
    pub corroboration: u32,
    pub directness: u32,
    pub freshness: u32,
    pub exact_binding: u32,
    pub source_test_dependency_coverage: u32,
    pub hypothesis_support: u32,
    pub hypothesis_opposition: u32,
    pub novelty: u32,
    pub forcing_coverage: u32,
    pub information_gain: u32,
    pub stability: u32,
    pub contradiction_penalty: u32,
    pub redundancy_penalty: u32,
    pub untrusted_penalty: u32,
    pub safety_exposure_penalty: u32,
    pub risk_penalty: u32,
    pub cost_penalty: u32,
}

/// Versioned integer weights. No opaque model or learned-network claim is made.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct EvalPolicy {
    pub authority: i64,
    pub relevance: i64,
    pub maturity: i64,
    pub corroboration: i64,
    pub directness: i64,
    pub freshness: i64,
    pub exact_binding: i64,
    pub source_test_dependency_coverage: i64,
    pub hypothesis_support: i64,
    pub hypothesis_opposition: i64,
    pub novelty: i64,
    pub forcing_coverage: i64,
    pub information_gain: i64,
    pub stability: i64,
    pub contradiction_penalty: i64,
    pub redundancy_penalty: i64,
    pub untrusted_penalty: i64,
    pub safety_exposure_penalty: i64,
    pub risk_penalty: i64,
    pub cost_penalty: i64,
}

impl Default for EvalPolicy {
    fn default() -> Self {
        Self {
            authority: 1,
            relevance: 1,
            maturity: 1,
            corroboration: 1,
            directness: 1,
            freshness: 1,
            exact_binding: 1,
            source_test_dependency_coverage: 1,
            hypothesis_support: 1,
            hypothesis_opposition: 1,
            novelty: 1,
            forcing_coverage: 1,
            information_gain: 1,
            stability: 1,
            contradiction_penalty: 1,
            redundancy_penalty: 1,
            untrusted_penalty: 1,
            safety_exposure_penalty: 1,
            risk_penalty: 1,
            cost_penalty: 1,
        }
    }
}

/// Protocol-visible component terms and their checked sum, from the Builder's
/// perspective. Positive supports Builder; negative supports Skeptic.
#[derive(Clone, Copy, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ScoreBreakdown {
    pub authority: i64,
    pub relevance: i64,
    pub maturity: i64,
    pub corroboration: i64,
    pub directness: i64,
    pub freshness: i64,
    pub exact_binding: i64,
    pub source_test_dependency_coverage: i64,
    pub hypothesis_support: i64,
    pub hypothesis_opposition: i64,
    pub novelty: i64,
    pub forcing_coverage: i64,
    pub information_gain: i64,
    pub stability: i64,
    pub contradiction: i64,
    pub redundancy: i64,
    pub untrusted: i64,
    pub safety_exposure: i64,
    pub risk: i64,
    pub cost: i64,
    pub repetition: i64,
    pub total: i64,
}

impl ScoreBreakdown {
    pub const ZERO: Self = Self {
        authority: 0,
        relevance: 0,
        maturity: 0,
        corroboration: 0,
        directness: 0,
        freshness: 0,
        exact_binding: 0,
        source_test_dependency_coverage: 0,
        hypothesis_support: 0,
        hypothesis_opposition: 0,
        novelty: 0,
        forcing_coverage: 0,
        information_gain: 0,
        stability: 0,
        contradiction: 0,
        redundancy: 0,
        untrusted: 0,
        safety_exposure: 0,
        risk: 0,
        cost: 0,
        repetition: 0,
        total: 0,
    };

    pub fn from_features(
        features: EvalFeatures,
        policy: EvalPolicy,
        side: ArgumentRole,
    ) -> Result<Self, EvalError> {
        let sign = match side {
            ArgumentRole::Builder => 1,
            ArgumentRole::Skeptic => -1,
        };
        let mut score = Self {
            authority: term(features.authority, policy.authority, sign)?,
            relevance: term(features.relevance, policy.relevance, sign)?,
            maturity: term(features.maturity, policy.maturity, sign)?,
            corroboration: term(features.corroboration, policy.corroboration, sign)?,
            directness: term(features.directness, policy.directness, sign)?,
            freshness: term(features.freshness, policy.freshness, sign)?,
            exact_binding: term(features.exact_binding, policy.exact_binding, sign)?,
            source_test_dependency_coverage: term(
                features.source_test_dependency_coverage,
                policy.source_test_dependency_coverage,
                sign,
            )?,
            hypothesis_support: term(features.hypothesis_support, policy.hypothesis_support, sign)?,
            hypothesis_opposition: penalty(
                features.hypothesis_opposition,
                policy.hypothesis_opposition,
                sign,
            )?,
            novelty: term(features.novelty, policy.novelty, sign)?,
            forcing_coverage: term(features.forcing_coverage, policy.forcing_coverage, sign)?,
            information_gain: term(features.information_gain, policy.information_gain, sign)?,
            stability: term(features.stability, policy.stability, sign)?,
            contradiction: penalty(
                features.contradiction_penalty,
                policy.contradiction_penalty,
                sign,
            )?,
            redundancy: penalty(features.redundancy_penalty, policy.redundancy_penalty, sign)?,
            untrusted: penalty(features.untrusted_penalty, policy.untrusted_penalty, sign)?,
            safety_exposure: penalty(
                features.safety_exposure_penalty,
                policy.safety_exposure_penalty,
                sign,
            )?,
            risk: penalty(features.risk_penalty, policy.risk_penalty, sign)?,
            cost: penalty(features.cost_penalty, policy.cost_penalty, sign)?,
            repetition: 0,
            total: 0,
        };
        score.refresh_total()?;
        Ok(score)
    }

    pub fn checked_add(self, other: Self) -> Result<Self, EvalError> {
        let mut result = Self {
            authority: add(self.authority, other.authority)?,
            relevance: add(self.relevance, other.relevance)?,
            maturity: add(self.maturity, other.maturity)?,
            corroboration: add(self.corroboration, other.corroboration)?,
            directness: add(self.directness, other.directness)?,
            freshness: add(self.freshness, other.freshness)?,
            exact_binding: add(self.exact_binding, other.exact_binding)?,
            source_test_dependency_coverage: add(
                self.source_test_dependency_coverage,
                other.source_test_dependency_coverage,
            )?,
            hypothesis_support: add(self.hypothesis_support, other.hypothesis_support)?,
            hypothesis_opposition: add(self.hypothesis_opposition, other.hypothesis_opposition)?,
            novelty: add(self.novelty, other.novelty)?,
            forcing_coverage: add(self.forcing_coverage, other.forcing_coverage)?,
            information_gain: add(self.information_gain, other.information_gain)?,
            stability: add(self.stability, other.stability)?,
            contradiction: add(self.contradiction, other.contradiction)?,
            redundancy: add(self.redundancy, other.redundancy)?,
            untrusted: add(self.untrusted, other.untrusted)?,
            safety_exposure: add(self.safety_exposure, other.safety_exposure)?,
            risk: add(self.risk, other.risk)?,
            cost: add(self.cost, other.cost)?,
            repetition: add(self.repetition, other.repetition)?,
            total: 0,
        };
        result.refresh_total()?;
        Ok(result)
    }

    pub fn checked_sub(self, other: Self) -> Result<Self, EvalError> {
        self.checked_add(other.checked_neg()?)
    }

    pub fn checked_neg(self) -> Result<Self, EvalError> {
        let mut result = Self {
            authority: neg(self.authority)?,
            relevance: neg(self.relevance)?,
            maturity: neg(self.maturity)?,
            corroboration: neg(self.corroboration)?,
            directness: neg(self.directness)?,
            freshness: neg(self.freshness)?,
            exact_binding: neg(self.exact_binding)?,
            source_test_dependency_coverage: neg(self.source_test_dependency_coverage)?,
            hypothesis_support: neg(self.hypothesis_support)?,
            hypothesis_opposition: neg(self.hypothesis_opposition)?,
            novelty: neg(self.novelty)?,
            forcing_coverage: neg(self.forcing_coverage)?,
            information_gain: neg(self.information_gain)?,
            stability: neg(self.stability)?,
            contradiction: neg(self.contradiction)?,
            redundancy: neg(self.redundancy)?,
            untrusted: neg(self.untrusted)?,
            safety_exposure: neg(self.safety_exposure)?,
            risk: neg(self.risk)?,
            cost: neg(self.cost)?,
            repetition: neg(self.repetition)?,
            total: 0,
        };
        result.refresh_total()?;
        Ok(result)
    }

    pub fn with_repetition(mut self, penalty: i64) -> Result<Self, EvalError> {
        self.repetition = penalty;
        self.refresh_total()?;
        Ok(self)
    }

    pub fn acquisition_utility(information_gain: i64, cost: i64) -> Result<Self, EvalError> {
        let cost = cost.checked_neg().ok_or(EvalError::Overflow)?;
        let total = information_gain
            .checked_add(cost)
            .ok_or(EvalError::Overflow)?;
        Ok(Self {
            information_gain,
            cost,
            total,
            ..Self::ZERO
        })
    }

    pub fn validate(&self) -> Result<(), EvalError> {
        let mut copy = *self;
        copy.refresh_total()?;
        if copy.total != self.total {
            return Err(EvalError::InconsistentTotal);
        }
        Ok(())
    }

    fn refresh_total(&mut self) -> Result<(), EvalError> {
        self.total = [
            self.authority,
            self.relevance,
            self.maturity,
            self.corroboration,
            self.directness,
            self.freshness,
            self.exact_binding,
            self.source_test_dependency_coverage,
            self.hypothesis_support,
            self.hypothesis_opposition,
            self.novelty,
            self.forcing_coverage,
            self.information_gain,
            self.stability,
            self.contradiction,
            self.redundancy,
            self.untrusted,
            self.safety_exposure,
            self.risk,
            self.cost,
            self.repetition,
        ]
        .into_iter()
        .try_fold(0_i64, add)?;
        Ok(())
    }
}

/// Incremental score state. Per-piece terms make remove/replace and exact undo
/// auditable without rescanning the whole position.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct EvalAccumulator {
    policy: EvalPolicy,
    by_piece: BTreeMap<PieceId, ScoreBreakdown>,
    total: ScoreBreakdown,
}

impl EvalAccumulator {
    #[must_use]
    pub fn empty(policy: EvalPolicy) -> Self {
        Self {
            policy,
            by_piece: BTreeMap::new(),
            total: ScoreBreakdown::ZERO,
        }
    }

    pub fn from_position(position: &Position, policy: EvalPolicy) -> Result<Self, EvalError> {
        let mut accumulator = Self::empty(policy);
        for piece in position.pieces.values() {
            accumulator.insert(piece)?;
        }
        Ok(accumulator)
    }

    #[must_use]
    pub const fn score(&self) -> ScoreBreakdown {
        self.total
    }

    #[must_use]
    pub fn contribution(&self, piece_id: &PieceId) -> Option<ScoreBreakdown> {
        self.by_piece.get(piece_id).copied()
    }

    pub fn prospective(&self, piece: &Piece) -> Result<ScoreBreakdown, EvalError> {
        ScoreBreakdown::from_features(piece.eval_features, self.policy, piece.side)
    }

    pub fn insert(&mut self, piece: &Piece) -> Result<EvalUndo, EvalError> {
        if self.by_piece.contains_key(&piece.piece_id) {
            return Err(EvalError::DuplicatePiece(piece.piece_id.clone()));
        }
        let contribution =
            ScoreBreakdown::from_features(piece.eval_features, self.policy, piece.side)?;
        self.total = self.total.checked_add(contribution)?;
        self.by_piece.insert(piece.piece_id.clone(), contribution);
        Ok(EvalUndo::Inserted {
            piece_id: piece.piece_id.clone(),
            contribution,
        })
    }

    pub fn remove(&mut self, piece_id: &PieceId) -> Result<EvalUndo, EvalError> {
        let contribution = self
            .by_piece
            .remove(piece_id)
            .ok_or_else(|| EvalError::MissingPiece(piece_id.clone()))?;
        self.total = self.total.checked_sub(contribution)?;
        Ok(EvalUndo::Removed {
            piece_id: piece_id.clone(),
            contribution,
        })
    }

    pub fn replace(&mut self, piece: &Piece) -> Result<EvalUndo, EvalError> {
        let old = self
            .by_piece
            .get(&piece.piece_id)
            .copied()
            .ok_or_else(|| EvalError::MissingPiece(piece.piece_id.clone()))?;
        let new = ScoreBreakdown::from_features(piece.eval_features, self.policy, piece.side)?;
        self.total = self.total.checked_sub(old)?.checked_add(new)?;
        self.by_piece.insert(piece.piece_id.clone(), new);
        Ok(EvalUndo::Replaced {
            piece_id: piece.piece_id.clone(),
            old,
            new,
        })
    }

    pub fn undo(&mut self, undo: EvalUndo) -> Result<(), EvalError> {
        match undo {
            EvalUndo::Inserted {
                piece_id,
                contribution,
            } => {
                let actual = self
                    .by_piece
                    .remove(&piece_id)
                    .ok_or_else(|| EvalError::MissingPiece(piece_id.clone()))?;
                if actual != contribution {
                    return Err(EvalError::UndoMismatch);
                }
                self.total = self.total.checked_sub(contribution)?;
            }
            EvalUndo::Removed {
                piece_id,
                contribution,
            } => {
                if self.by_piece.insert(piece_id, contribution).is_some() {
                    return Err(EvalError::UndoMismatch);
                }
                self.total = self.total.checked_add(contribution)?;
            }
            EvalUndo::Replaced { piece_id, old, new } => {
                let current = self
                    .by_piece
                    .get_mut(&piece_id)
                    .ok_or_else(|| EvalError::MissingPiece(piece_id.clone()))?;
                if *current != new {
                    return Err(EvalError::UndoMismatch);
                }
                *current = old;
                self.total = self.total.checked_sub(new)?.checked_add(old)?;
            }
        }
        Ok(())
    }

    pub fn verify_against(&self, position: &Position) -> Result<(), EvalError> {
        let rebuilt = Self::from_position(position, self.policy)?;
        if rebuilt.by_piece != self.by_piece || rebuilt.total != self.total {
            return Err(EvalError::AccumulatorMismatch);
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum EvalUndo {
    Inserted {
        piece_id: PieceId,
        contribution: ScoreBreakdown,
    },
    Removed {
        piece_id: PieceId,
        contribution: ScoreBreakdown,
    },
    Replaced {
        piece_id: PieceId,
        old: ScoreBreakdown,
        new: ScoreBreakdown,
    },
}

fn term(feature: u32, weight: i64, sign: i64) -> Result<i64, EvalError> {
    i64::from(feature)
        .checked_mul(weight)
        .and_then(|value| value.checked_mul(sign))
        .ok_or(EvalError::Overflow)
}

fn penalty(feature: u32, weight: i64, side_sign: i64) -> Result<i64, EvalError> {
    term(feature, weight, -side_sign)
}

fn add(left: i64, right: i64) -> Result<i64, EvalError> {
    left.checked_add(right).ok_or(EvalError::Overflow)
}

fn neg(value: i64) -> Result<i64, EvalError> {
    value.checked_neg().ok_or(EvalError::Overflow)
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum EvalError {
    Overflow,
    InconsistentTotal,
    DuplicatePiece(PieceId),
    MissingPiece(PieceId),
    UndoMismatch,
    AccumulatorMismatch,
}

impl fmt::Display for EvalError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Overflow => formatter.write_str("evaluation integer overflow"),
            Self::InconsistentTotal => formatter.write_str("score component total is inconsistent"),
            Self::DuplicatePiece(id) => write!(formatter, "duplicate evaluated piece {id}"),
            Self::MissingPiece(id) => write!(formatter, "missing evaluated piece {id}"),
            Self::UndoMismatch => {
                formatter.write_str("evaluation undo does not match current state")
            }
            Self::AccumulatorMismatch => {
                formatter.write_str("incremental evaluation differs from full recomputation")
            }
        }
    }
}

impl std::error::Error for EvalError {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn score_total_is_checked_and_transparent() {
        let score = ScoreBreakdown::from_features(
            EvalFeatures {
                authority: 3,
                relevance: 2,
                risk_penalty: 1,
                ..EvalFeatures::default()
            },
            EvalPolicy::default(),
            ArgumentRole::Builder,
        )
        .expect("small score should fit");
        assert_eq!(score.authority, 3);
        assert_eq!(score.relevance, 2);
        assert_eq!(score.risk, -1);
        assert_eq!(score.total, 4);
        assert_eq!(score.validate(), Ok(()));
    }

    #[test]
    fn floating_point_features_are_rejected() {
        let mut valid = serde_json::to_value(EvalFeatures::default()).expect("serialize fixture");
        assert!(serde_json::from_value::<EvalFeatures>(valid.clone()).is_ok());
        valid["authority"] = serde_json::json!(1.5);
        assert!(serde_json::from_value::<EvalFeatures>(valid).is_err());
    }

    #[test]
    fn extreme_feature_weight_overflow_fails_closed() {
        let policy = EvalPolicy {
            authority: i64::MAX,
            ..EvalPolicy::default()
        };
        let features = EvalFeatures {
            authority: u32::MAX,
            ..EvalFeatures::default()
        };
        assert!(matches!(
            ScoreBreakdown::from_features(features, policy, ArgumentRole::Builder),
            Err(EvalError::Overflow)
        ));
    }
}
