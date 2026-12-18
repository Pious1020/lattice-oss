//! Structural board invariants for ContextFish.
//!
//! The board is deliberately small and unopinionated about evidence semantics:
//! it stores stable piece identifiers at exact lane/maturity coordinates.  The
//! semantic `Piece` lives in `model`; keeping the board structural lets search
//! apply and unapply moves without duplicating evidence bodies.

use std::collections::BTreeMap;
use std::fmt;

use serde::de::{self, SeqAccess, Visitor};
use serde::ser::SerializeSeq;
use serde::{Deserialize, Deserializer, Serialize, Serializer};

/// The fixed number of squares in a ContextFish board.
pub const BOARD_SQUARES: usize = 64;

/// A semantic evidence lane.  Its ordinal is part of the board encoding.
#[derive(Clone, Copy, Debug, Deserialize, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize)]
pub enum Lane {
    A,
    B,
    C,
    D,
    E,
    F,
    G,
    H,
}

impl Lane {
    pub const ALL: [Self; 8] = [
        Self::A,
        Self::B,
        Self::C,
        Self::D,
        Self::E,
        Self::F,
        Self::G,
        Self::H,
    ];

    #[must_use]
    pub const fn index(self) -> usize {
        match self {
            Self::A => 0,
            Self::B => 1,
            Self::C => 2,
            Self::D => 3,
            Self::E => 4,
            Self::F => 5,
            Self::G => 6,
            Self::H => 7,
        }
    }

    #[must_use]
    pub const fn label(self) -> char {
        match self {
            Self::A => 'A',
            Self::B => 'B',
            Self::C => 'C',
            Self::D => 'D',
            Self::E => 'E',
            Self::F => 'F',
            Self::G => 'G',
            Self::H => 'H',
        }
    }
}

/// Evidence maturity, constrained to ranks 1 through 8.
#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(transparent)]
pub struct Maturity(u8);

impl Maturity {
    pub const RAW: Self = Self(1);
    pub const RETRIEVED: Self = Self(2);
    pub const PARSED: Self = Self(3);
    pub const TASK_RELEVANT: Self = Self(4);
    pub const CORROBORATED: Self = Self(5);
    pub const TESTED: Self = Self(6);
    pub const ACCEPTED: Self = Self(7);
    pub const LOCKED: Self = Self(8);

    #[must_use]
    pub const fn get(self) -> u8 {
        self.0
    }

    #[must_use]
    pub const fn index(self) -> usize {
        (self.0 - 1) as usize
    }
}

impl TryFrom<u8> for Maturity {
    type Error = BoardError;

    fn try_from(value: u8) -> Result<Self, Self::Error> {
        if (1..=8).contains(&value) {
            Ok(Self(value))
        } else {
            Err(BoardError::InvalidMaturity { value })
        }
    }
}

impl<'de> Deserialize<'de> for Maturity {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        let value = u8::deserialize(deserializer)?;
        Self::try_from(value).map_err(de::Error::custom)
    }
}

/// One exact lane/maturity cell.
#[derive(Clone, Copy, Debug, Deserialize, Eq, Hash, Ord, PartialEq, PartialOrd, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Square {
    pub lane: Lane,
    pub maturity: Maturity,
}

impl Square {
    #[must_use]
    pub const fn new(lane: Lane, maturity: Maturity) -> Self {
        Self { lane, maturity }
    }

    #[must_use]
    pub const fn index(self) -> usize {
        self.lane.index() * 8 + self.maturity.index()
    }

    #[must_use]
    pub const fn from_index(index: usize) -> Option<Self> {
        if index >= BOARD_SQUARES {
            return None;
        }
        let lane = Lane::ALL[index / 8];
        let maturity = Maturity((index % 8 + 1) as u8);
        Some(Self { lane, maturity })
    }
}

impl fmt::Display for Square {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{}{}", self.lane.label(), self.maturity.get())
    }
}

/// A structural board transition.  Semantic legality is checked by `model`.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum BoardTransition {
    Admit { piece_id: String, to: Square },
    Mature { piece_id: String, to: Square },
    Relane { piece_id: String, to: Square },
    Capture { piece_id: String, to: Square },
    Evict { piece_id: String },
    Promote { piece_id: String },
}

/// Auditable result of a structural board transition.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct TransitionRecord {
    pub piece_id: String,
    pub from: Option<Square>,
    pub to: Option<Square>,
    pub displaced_piece_id: Option<String>,
    pub transition: String,
}

/// Errors which preserve exact board invariants.
#[derive(Clone, Debug, Eq, PartialEq)]
pub enum BoardError {
    InvalidMaturity { value: u8 },
    EmptyPieceId,
    DuplicatePieceId { piece_id: String, square: Square },
    Occupied { square: Square, occupant_id: String },
    MissingPiece { piece_id: String },
    EmptySquare { square: Square },
    InvalidMaturityMove { piece_id: String, expected: Lane },
    InvalidRelaneMove { piece_id: String, expected_rank: u8 },
    EmptyCaptureTarget { square: Square },
    InvalidCellCount { actual: usize },
}

impl fmt::Display for BoardError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidMaturity { value } => {
                write!(formatter, "maturity must be in 1..=8, got {value}")
            }
            Self::EmptyPieceId => formatter.write_str("piece identifier must not be empty"),
            Self::DuplicatePieceId { piece_id, square } => {
                write!(
                    formatter,
                    "piece {piece_id:?} is already active at {square}"
                )
            }
            Self::Occupied {
                square,
                occupant_id,
            } => write!(formatter, "square {square} is occupied by {occupant_id:?}"),
            Self::MissingPiece { piece_id } => {
                write!(formatter, "piece {piece_id:?} is not active")
            }
            Self::EmptySquare { square } => write!(formatter, "square {square} is empty"),
            Self::InvalidMaturityMove { piece_id, expected } => write!(
                formatter,
                "maturity move for {piece_id:?} must stay in lane {expected:?} and increase rank"
            ),
            Self::InvalidRelaneMove {
                piece_id,
                expected_rank,
            } => write!(
                formatter,
                "relane move for {piece_id:?} must change lane and preserve rank {expected_rank}"
            ),
            Self::EmptyCaptureTarget { square } => {
                write!(formatter, "capture target {square} is empty")
            }
            Self::InvalidCellCount { actual } => write!(
                formatter,
                "serialized board must contain exactly 64 cells, got {actual}"
            ),
        }
    }
}

impl std::error::Error for BoardError {}

/// The active 64-square attention frontier.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Board {
    squares: [Option<String>; BOARD_SQUARES],
}

impl Default for Board {
    fn default() -> Self {
        Self {
            squares: std::array::from_fn(|_| None),
        }
    }
}

impl Board {
    #[must_use]
    pub fn empty() -> Self {
        Self::default()
    }

    pub fn try_from_cells(cells: Vec<Option<String>>) -> Result<Self, BoardError> {
        if cells.len() != BOARD_SQUARES {
            return Err(BoardError::InvalidCellCount {
                actual: cells.len(),
            });
        }
        let squares: [Option<String>; BOARD_SQUARES] =
            cells.try_into().map_err(|cells: Vec<Option<String>>| {
                BoardError::InvalidCellCount {
                    actual: cells.len(),
                }
            })?;
        let board = Self { squares };
        board.validate()?;
        Ok(board)
    }

    pub fn validate(&self) -> Result<(), BoardError> {
        let mut seen = BTreeMap::<&str, Square>::new();
        for (square, piece_id) in self.iter() {
            if piece_id.is_empty() {
                return Err(BoardError::EmptyPieceId);
            }
            if let Some(first_square) = seen.insert(piece_id, square) {
                return Err(BoardError::DuplicatePieceId {
                    piece_id: piece_id.to_owned(),
                    square: first_square,
                });
            }
        }
        Ok(())
    }

    #[must_use]
    pub fn get(&self, square: Square) -> Option<&str> {
        self.squares[square.index()].as_deref()
    }

    /// Semantic alias used by move generation and display code.
    #[must_use]
    pub fn piece_at(&self, square: Square) -> Option<&str> {
        self.get(square)
    }

    #[must_use]
    pub fn locate(&self, piece_id: &str) -> Option<Square> {
        self.squares
            .iter()
            .position(|entry| entry.as_deref() == Some(piece_id))
            .and_then(Square::from_index)
    }

    #[must_use]
    pub fn occupied_count(&self) -> usize {
        self.squares.iter().flatten().count()
    }

    pub fn iter(&self) -> impl Iterator<Item = (Square, &str)> {
        self.squares
            .iter()
            .enumerate()
            .filter_map(|(index, entry)| Some((Square::from_index(index)?, entry.as_deref()?)))
    }

    #[must_use]
    pub fn cells(&self) -> &[Option<String>; BOARD_SQUARES] {
        &self.squares
    }

    /// In-place primitive for search.  Public callers should prefer
    /// [`Board::transition`], which is pure and produces an audit record.
    pub(crate) fn place_for_search(
        &mut self,
        piece_id: &str,
        square: Square,
    ) -> Result<(), BoardError> {
        self.validate_new_piece_id(piece_id)?;
        self.require_empty(square)?;
        self.squares[square.index()] = Some(piece_id.to_owned());
        Ok(())
    }

    /// Remove one exact active piece for search and return its former square.
    pub(crate) fn remove_for_search(&mut self, piece_id: &str) -> Result<Square, BoardError> {
        let square = self.require_piece(piece_id)?;
        self.squares[square.index()] = None;
        Ok(square)
    }

    /// Replace a cell while applying or undoing a previously validated search
    /// effect.  The caller must restore the returned value on unapply.
    pub(crate) fn replace_for_search(
        &mut self,
        square: Square,
        piece_id: Option<String>,
    ) -> Result<Option<String>, BoardError> {
        if piece_id.as_deref() == Some("") {
            return Err(BoardError::EmptyPieceId);
        }
        if let Some(candidate_id) = piece_id.as_deref()
            && let Some(existing_square) = self.locate(candidate_id)
            && existing_square != square
        {
            return Err(BoardError::DuplicatePieceId {
                piece_id: candidate_id.to_owned(),
                square: existing_square,
            });
        }
        Ok(std::mem::replace(
            &mut self.squares[square.index()],
            piece_id,
        ))
    }

    /// Return a transitioned copy, leaving the source board untouched.
    pub fn transition(
        &self,
        transition: &BoardTransition,
    ) -> Result<(Self, TransitionRecord), BoardError> {
        let mut next = self.clone();
        let record = next.apply_transition(transition)?;
        Ok((next, record))
    }

    fn apply_transition(
        &mut self,
        transition: &BoardTransition,
    ) -> Result<TransitionRecord, BoardError> {
        match transition {
            BoardTransition::Admit { piece_id, to } => {
                self.validate_new_piece_id(piece_id)?;
                self.require_empty(*to)?;
                self.squares[to.index()] = Some(piece_id.clone());
                Ok(record(piece_id, None, Some(*to), None, "admit"))
            }
            BoardTransition::Mature { piece_id, to } => {
                let from = self.require_piece(piece_id)?;
                if from.lane != to.lane || from.maturity >= to.maturity {
                    return Err(BoardError::InvalidMaturityMove {
                        piece_id: piece_id.clone(),
                        expected: from.lane,
                    });
                }
                self.move_to_empty(piece_id, from, *to)?;
                Ok(record(piece_id, Some(from), Some(*to), None, "mature"))
            }
            BoardTransition::Relane { piece_id, to } => {
                let from = self.require_piece(piece_id)?;
                if from.lane == to.lane || from.maturity != to.maturity {
                    return Err(BoardError::InvalidRelaneMove {
                        piece_id: piece_id.clone(),
                        expected_rank: from.maturity.get(),
                    });
                }
                self.move_to_empty(piece_id, from, *to)?;
                Ok(record(piece_id, Some(from), Some(*to), None, "relane"))
            }
            BoardTransition::Capture { piece_id, to } => {
                let from = self.require_piece(piece_id)?;
                let displaced = self
                    .get(*to)
                    .ok_or(BoardError::EmptyCaptureTarget { square: *to })?
                    .to_owned();
                if displaced == *piece_id {
                    return Err(BoardError::EmptyCaptureTarget { square: *to });
                }
                self.squares[from.index()] = None;
                self.squares[to.index()] = Some(piece_id.clone());
                Ok(record(
                    piece_id,
                    Some(from),
                    Some(*to),
                    Some(displaced),
                    "capture",
                ))
            }
            BoardTransition::Evict { piece_id } => {
                let from = self.require_piece(piece_id)?;
                self.squares[from.index()] = None;
                Ok(record(piece_id, Some(from), None, None, "evict"))
            }
            BoardTransition::Promote { piece_id } => {
                let square = self.require_piece(piece_id)?;
                Ok(record(
                    piece_id,
                    Some(square),
                    Some(square),
                    None,
                    "promote",
                ))
            }
        }
    }

    fn validate_new_piece_id(&self, piece_id: &str) -> Result<(), BoardError> {
        if piece_id.is_empty() {
            return Err(BoardError::EmptyPieceId);
        }
        if let Some(square) = self.locate(piece_id) {
            return Err(BoardError::DuplicatePieceId {
                piece_id: piece_id.to_owned(),
                square,
            });
        }
        Ok(())
    }

    fn require_piece(&self, piece_id: &str) -> Result<Square, BoardError> {
        if piece_id.is_empty() {
            return Err(BoardError::EmptyPieceId);
        }
        self.locate(piece_id)
            .ok_or_else(|| BoardError::MissingPiece {
                piece_id: piece_id.to_owned(),
            })
    }

    fn require_empty(&self, square: Square) -> Result<(), BoardError> {
        if let Some(occupant_id) = self.get(square) {
            return Err(BoardError::Occupied {
                square,
                occupant_id: occupant_id.to_owned(),
            });
        }
        Ok(())
    }

    fn move_to_empty(
        &mut self,
        piece_id: &str,
        from: Square,
        to: Square,
    ) -> Result<(), BoardError> {
        self.require_empty(to)?;
        self.squares[from.index()] = None;
        self.squares[to.index()] = Some(piece_id.to_owned());
        Ok(())
    }
}

fn record(
    piece_id: &str,
    from: Option<Square>,
    to: Option<Square>,
    displaced_piece_id: Option<String>,
    transition: &str,
) -> TransitionRecord {
    TransitionRecord {
        piece_id: piece_id.to_owned(),
        from,
        to,
        displaced_piece_id,
        transition: transition.to_owned(),
    }
}

impl Serialize for Board {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: Serializer,
    {
        let mut sequence = serializer.serialize_seq(Some(BOARD_SQUARES))?;
        for entry in &self.squares {
            sequence.serialize_element(entry)?;
        }
        sequence.end()
    }
}

impl<'de> Deserialize<'de> for Board {
    fn deserialize<D>(deserializer: D) -> Result<Self, D::Error>
    where
        D: Deserializer<'de>,
    {
        struct BoardVisitor;

        impl<'de> Visitor<'de> for BoardVisitor {
            type Value = Board;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                formatter.write_str("an array of exactly 64 nullable piece identifiers")
            }

            fn visit_seq<A>(self, mut sequence: A) -> Result<Self::Value, A::Error>
            where
                A: SeqAccess<'de>,
            {
                let mut cells = Vec::with_capacity(BOARD_SQUARES);
                while let Some(cell) = sequence.next_element::<Option<String>>()? {
                    cells.push(cell);
                    if cells.len() > BOARD_SQUARES {
                        return Err(de::Error::custom(BoardError::InvalidCellCount {
                            actual: cells.len(),
                        }));
                    }
                }
                Board::try_from_cells(cells).map_err(de::Error::custom)
            }
        }

        deserializer.deserialize_seq(BoardVisitor)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn square(lane: Lane, rank: u8) -> Square {
        Square::new(lane, Maturity::try_from(rank).expect("test rank is valid"))
    }

    #[test]
    fn square_index_round_trips_all_cells() {
        for index in 0..BOARD_SQUARES {
            let square = Square::from_index(index).expect("index is on board");
            assert_eq!(square.index(), index);
        }
        assert_eq!(Square::from_index(BOARD_SQUARES), None);
    }

    #[test]
    fn admission_is_pure_and_rejects_collisions() {
        let board = Board::empty();
        let target = square(Lane::A, 1);
        let (placed, _) = board
            .transition(&BoardTransition::Admit {
                piece_id: "owner-goal".to_owned(),
                to: target,
            })
            .expect("first admission succeeds");
        assert_eq!(board.occupied_count(), 0);
        assert_eq!(placed.get(target), Some("owner-goal"));

        let error = placed
            .transition(&BoardTransition::Admit {
                piece_id: "policy".to_owned(),
                to: target,
            })
            .expect_err("a square admits exactly one piece");
        assert!(matches!(error, BoardError::Occupied { .. }));
    }

    #[test]
    fn mature_and_relane_enforce_exact_geometry() {
        let (board, _) = Board::empty()
            .transition(&BoardTransition::Admit {
                piece_id: "evidence".to_owned(),
                to: square(Lane::C, 2),
            })
            .expect("admit evidence");
        let (matured, _) = board
            .transition(&BoardTransition::Mature {
                piece_id: "evidence".to_owned(),
                to: square(Lane::C, 4),
            })
            .expect("forward maturity is legal");
        let (relaned, _) = matured
            .transition(&BoardTransition::Relane {
                piece_id: "evidence".to_owned(),
                to: square(Lane::D, 4),
            })
            .expect("relane preserves maturity");
        assert_eq!(relaned.locate("evidence"), Some(square(Lane::D, 4)));

        let error = relaned
            .transition(&BoardTransition::Mature {
                piece_id: "evidence".to_owned(),
                to: square(Lane::D, 3),
            })
            .expect_err("evidence cannot become less mature");
        assert!(matches!(error, BoardError::InvalidMaturityMove { .. }));
    }

    #[test]
    fn capture_reports_displacement_without_erasing_its_identity() {
        let (board, _) = Board::empty()
            .transition(&BoardTransition::Admit {
                piece_id: "builder".to_owned(),
                to: square(Lane::B, 3),
            })
            .expect("admit builder");
        let (board, _) = board
            .transition(&BoardTransition::Admit {
                piece_id: "skeptic".to_owned(),
                to: square(Lane::G, 5),
            })
            .expect("admit skeptic");
        let (captured, record) = board
            .transition(&BoardTransition::Capture {
                piece_id: "builder".to_owned(),
                to: square(Lane::G, 5),
            })
            .expect("occupied target can be captured");
        assert_eq!(record.displaced_piece_id.as_deref(), Some("skeptic"));
        assert_eq!(captured.locate("skeptic"), None);
        assert_eq!(captured.locate("builder"), Some(square(Lane::G, 5)));
    }

    #[test]
    fn serde_rejects_duplicate_piece_ids() {
        let mut cells = vec![None; BOARD_SQUARES];
        cells[0] = Some("duplicate".to_owned());
        cells[1] = Some("duplicate".to_owned());
        let json = serde_json::to_string(&cells).expect("serialize fixture");
        let error = serde_json::from_str::<Board>(&json).expect_err("duplicate is invalid");
        assert!(error.to_string().contains("already active"));
    }

    #[test]
    fn serde_requires_exact_cell_count() {
        let json =
            serde_json::to_string(&vec![Option::<String>::None; 63]).expect("serialize fixture");
        let error = serde_json::from_str::<Board>(&json).expect_err("short board is invalid");
        assert!(error.to_string().contains("exactly 64"));
    }
}
