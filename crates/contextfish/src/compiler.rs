//! Deterministic repository/shadow compilation into a bounded ContextFish pack.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::fs;
use std::io::Read;
use std::path::{Component, Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::board::{BOARD_SQUARES, Board, BoardError, BoardTransition, Lane, Maturity, Square};
use crate::eval::EvalFeatures;
use crate::identity::{IdentityError, Sha256};
use crate::model::{
    Action, ActionCost, ActionEffect, ActionId, ActionKind, ArgumentRole, AuthorityLevel,
    BudgetState, Candidate, CandidateId, EngineVersions, EvidenceId, ForcingItem, Hypothesis,
    MAX_CANDIDATES, MandatoryClass, Observation, Piece, PieceId, PieceRole, Position, PositionSeed,
    TrustLevel,
};

pub const COMPILER_SCHEMA_VERSION: &str = "contextfish.compiler.v1";
pub const CONTEXT_PACK_SCHEMA_VERSION: &str = "contextfish.pack.v1";
pub const SHADOW_REQUEST_SCHEMA_VERSION: &str = "contextfish-shadow-request.v1";
pub const SHADOW_AGGREGATION_RULE_VERSION: &str = "contextfish.shadow-aggregate.v1";
pub const MAX_SHADOW_SNAPSHOT_BYTES: usize = 1_048_576;
pub const MAX_ATTACHMENTS: usize = 256;
pub const MAX_REQUIREMENTS: usize = 1_024;
pub const MAX_FACTS: usize = 4_096;
pub const MAX_DESCRIPTORS: usize = MAX_CANDIDATES;
pub const MAX_DESCRIPTOR_LIST_ITEMS: usize = 256;
const MAX_GIT_METADATA_BYTES: usize = 16 * 1_048_576;
const MAX_TRACKED_DIFF_BYTES: usize = 64 * 1_048_576;
const MAX_UNTRACKED_ENTRIES: usize = 100_000;
const GIT_COMMAND_TIMEOUT: Duration = Duration::from_secs(10);

/// The origin of a world hash controls how it is revalidated.
#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum WorldSourceKind {
    Repository,
    ShadowSnapshot,
}

/// Exact, path-free identity of the repository/task/policy world.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct WorldIdentity {
    pub schema_version: String,
    pub source_kind: WorldSourceKind,
    pub project_sha256: Sha256,
    pub git_object_format: Option<String>,
    #[serde(default)]
    pub git_root_oids: Vec<String>,
    pub git_commit: Option<String>,
    pub git_tree: Option<String>,
    pub tracked_diff_sha256: Sha256,
    pub untracked_manifest_sha256: Sha256,
    pub untracked_count: u64,
    pub task_sha256: Sha256,
    pub task_class: String,
    pub owner_policy_sha256: Sha256,
    pub capability_sha256: Sha256,
    pub status_sha256: Sha256,
    pub policy_sha256: Sha256,
    pub policy_versions: BTreeMap<String, String>,
    pub source_snapshot_sha256: Option<Sha256>,
    pub world_sha256: Sha256,
}

impl WorldIdentity {
    pub fn validate(&self) -> Result<(), CompilerError> {
        if self.schema_version != COMPILER_SCHEMA_VERSION {
            return Err(CompilerError::UnsupportedSchema(
                self.schema_version.clone(),
            ));
        }
        validate_label("task_class", &self.task_class, 128)?;
        validate_policy_versions(&self.policy_versions)?;
        if let Some(commit) = &self.git_commit {
            validate_git_oid(commit)?;
        }
        if let Some(tree) = &self.git_tree {
            validate_git_oid(tree)?;
        }
        if self.source_kind == WorldSourceKind::Repository {
            if self.source_snapshot_sha256.is_some() {
                return Err(CompilerError::HashMismatch(
                    "repository source_snapshot_sha256",
                ));
            }
            let object_format = self
                .git_object_format
                .as_deref()
                .ok_or(CompilerError::InvalidGitObjectFormat)?;
            validate_git_oids(&self.git_root_oids, object_format)?;
            let oid_len = if object_format == "sha1" { 40 } else { 64 };
            if let Some(commit) = &self.git_commit {
                validate_git_oid_len(commit, oid_len)?;
            }
            if let Some(tree) = &self.git_tree {
                validate_git_oid_len(tree, oid_len)?;
            }
            if self.git_root_oids.is_empty() {
                return Err(CompilerError::UnbornRepositoryIdentity);
            }
            let expected_policy = policy_digest(&self.owner_policy_sha256, &self.policy_versions)?;
            if expected_policy != self.policy_sha256 {
                return Err(CompilerError::HashMismatch("policy_sha256"));
            }
            let expected_project = project_digest(&self.git_root_oids)?;
            if expected_project != self.project_sha256 {
                return Err(CompilerError::HashMismatch("project_sha256"));
            }
            let expected_world = repository_world_digest(self)?;
            if expected_world != self.world_sha256 {
                return Err(CompilerError::HashMismatch("world_sha256"));
            }
        } else {
            if self.git_object_format.is_some()
                || !self.git_root_oids.is_empty()
                || self.git_commit.is_some()
                || self.git_tree.is_some()
            {
                return Err(CompilerError::InvalidShadowGitFields);
            }
            if self.source_snapshot_sha256.as_ref() != Some(&self.world_sha256) {
                return Err(CompilerError::HashMismatch("source_snapshot_sha256"));
            }
            let policy_version = self
                .policy_versions
                .get("shadow")
                .ok_or(CompilerError::InvalidField("policy_versions.shadow"))?;
            let expected_policy = shadow_policy_digest(policy_version)?;
            if self.owner_policy_sha256 != expected_policy || self.policy_sha256 != expected_policy
            {
                return Err(CompilerError::HashMismatch("shadow policy_sha256"));
            }
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct RepositoryWorldBindings {
    pub task_sha256: Sha256,
    pub task_class: String,
    pub owner_policy_sha256: Sha256,
    pub capability_sha256: Sha256,
    pub relevant_status_sha256: Sha256,
    pub policy_versions: BTreeMap<String, String>,
}

/// One explicit, recoverable aggregate admitted by the compiler.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct AggregateBinding {
    pub piece_id: PieceId,
    pub aggregation_rule_version: String,
    pub member_ids: Vec<String>,
    pub members_sha256: Sha256,
}

/// Why an otherwise valid descriptor stayed in the off-board pool.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum OmissionReason {
    Occupied {
        square: Square,
        occupant_piece_id: PieceId,
    },
    BoardCapacity,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Omission {
    pub candidate_id: CandidateId,
    pub piece_id: PieceId,
    pub mandatory: Option<MandatoryClass>,
    pub reason: OmissionReason,
}

/// Why one active piece was selected into the 64-square frontier.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum SelectionReason {
    /// A caller-supplied active piece that is not drawn from the ranked
    /// candidate pool. Its own mandatory/authority fields remain the source
    /// of truth; fixed placement alone does not imply owner authority.
    FixedInput,
    MandatoryClass {
        class: MandatoryClass,
    },
    RankedOptional {
        admission_priority: i32,
        tie_break_candidate_id: CandidateId,
    },
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Selection {
    pub piece_id: PieceId,
    pub source_candidate_id: Option<CandidateId>,
    pub square: Square,
    pub reason: SelectionReason,
}

/// Normative serialized input to search and CEI `position.pack`.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ContextPack {
    pub schema_version: String,
    pub world: WorldIdentity,
    pub position: Position,
    /// Exact mirror of the position's off-board candidates, in stable order.
    pub candidates: Vec<Candidate>,
    pub selections: Vec<Selection>,
    pub omissions: Vec<Omission>,
    #[serde(default)]
    pub aggregates: Vec<AggregateBinding>,
    pub source_snapshot_sha256: Option<Sha256>,
    pub pack_sha256: Sha256,
}

impl ContextPack {
    pub fn validate(&self) -> Result<(), CompilerError> {
        if self.schema_version != CONTEXT_PACK_SCHEMA_VERSION {
            return Err(CompilerError::UnsupportedSchema(
                self.schema_version.clone(),
            ));
        }
        self.world.validate()?;
        self.position
            .validate_exact_identity()
            .map_err(CompilerError::Model)?;
        if self.position.world_sha256 != self.world.world_sha256
            || self.position.policy_sha256 != self.world.policy_sha256
        {
            return Err(CompilerError::HashMismatch("position world/policy"));
        }
        match self.world.source_kind {
            WorldSourceKind::Repository if self.source_snapshot_sha256.is_some() => {
                return Err(CompilerError::HashMismatch(
                    "repository source_snapshot_sha256",
                ));
            }
            WorldSourceKind::ShadowSnapshot
                if self.source_snapshot_sha256.as_ref() != Some(&self.world.world_sha256)
                    || self.world.source_snapshot_sha256 != self.source_snapshot_sha256 =>
            {
                return Err(CompilerError::HashMismatch("source_snapshot_sha256"));
            }
            _ => {}
        }
        let expected_candidates = self
            .position
            .candidates
            .values()
            .cloned()
            .collect::<Vec<_>>();
        if expected_candidates != self.candidates {
            return Err(CompilerError::CandidateMirrorMismatch);
        }
        validate_selections(self)?;
        validate_omissions(self)?;
        validate_aggregates(&self.aggregates)?;
        if self
            .aggregates
            .iter()
            .any(|aggregate| !self.position.pieces.contains_key(&aggregate.piece_id))
        {
            return Err(CompilerError::BrokenAggregatePiece);
        }
        let expected = pack_digest(self)?;
        if expected != self.pack_sha256 {
            return Err(CompilerError::HashMismatch("pack_sha256"));
        }
        Ok(())
    }
}

/// Library result with deterministic compilation counters.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct CompiledContext {
    pub pack: ContextPack,
    pub stats: CompileStats,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct CompileStats {
    pub input_candidates: u64,
    pub active_pieces: u64,
    pub offboard_candidates: u64,
    pub omissions: u64,
    pub aggregates: u64,
}

/// Semantic inputs after repository/task extraction and before board admission.
#[derive(Clone, Debug)]
pub struct CompileInput {
    pub world: WorldIdentity,
    pub fixed_pieces: Vec<Piece>,
    pub candidates: Vec<Candidate>,
    pub hypotheses: Vec<Hypothesis>,
    pub forcing_items: Vec<ForcingItem>,
    pub observations: Vec<Observation>,
    pub actions: Vec<Action>,
    pub side_to_move: ArgumentRole,
    pub evidence_epoch: u64,
    pub budgets: BudgetState,
    pub versions: EngineVersions,
    pub aggregates: Vec<AggregateBinding>,
    pub source_snapshot_sha256: Option<Sha256>,
}

#[derive(Clone, Debug)]
struct CandidateActionBinding {
    action_id: ActionId,
    candidate_id: CandidateId,
    piece_id: PieceId,
    source_sha256: Sha256,
}

/// Strict body-free snapshot accepted from the production shadow adapter.
#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ShadowSnapshotInput {
    pub schema_version: String,
    pub request_sha256: Sha256,
    pub registry_fingerprint: Sha256,
    pub policy_version: String,
    pub attachment_hashes: Vec<ShadowAttachmentHash>,
    pub requirements: Vec<ShadowRequirement>,
    pub facts: Vec<ShadowFact>,
    pub descriptors: Vec<ShadowDescriptor>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ShadowAttachmentHash {
    pub sha256: Sha256,
    pub media_type: String,
    pub size_bytes: u64,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ShadowRequirement {
    pub requirement_id: String,
    pub kind: String,
    pub status: String,
    pub text_sha256: Sha256,
    pub source_sha256: Sha256,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ShadowFact {
    pub fact_sha256: Sha256,
    pub value_kind: String,
    pub item_count: u64,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ShadowDescriptor {
    pub action_id: String,
    pub tool_id: String,
    pub tool_version: String,
    pub provider_id: String,
    pub category: String,
    pub risk_class: String,
    pub approval_required: bool,
    pub required_containment: String,
    pub timeout_milliseconds: u64,
    pub required_capabilities: Vec<String>,
    pub required_evidence: Vec<String>,
    pub produced_artifact_types: Vec<String>,
}

impl ShadowSnapshotInput {
    pub fn canonicalized(self) -> Result<Self, CompilerError> {
        self.validate_shape()?;
        if !self.attachment_hashes.windows(2).all(|pair| {
            (&pair[0].sha256, &pair[0].media_type, pair[0].size_bytes)
                < (&pair[1].sha256, &pair[1].media_type, pair[1].size_bytes)
        }) || !self
            .requirements
            .windows(2)
            .all(|pair| pair[0].requirement_id < pair[1].requirement_id)
            || !self
                .facts
                .windows(2)
                .all(|pair| pair[0].fact_sha256 < pair[1].fact_sha256)
            || !self
                .descriptors
                .windows(2)
                .all(|pair| pair[0].action_id < pair[1].action_id)
        {
            return Err(CompilerError::NonCanonicalShadowOrder);
        }
        for descriptor in &self.descriptors {
            require_sorted_unique(&descriptor.required_capabilities, "required_capabilities")?;
            require_sorted_unique(&descriptor.required_evidence, "required_evidence")?;
            require_sorted_unique(
                &descriptor.produced_artifact_types,
                "produced_artifact_types",
            )?;
        }
        let bytes = crate::identity::canonical_json_bytes(&self)?;
        if bytes.len() > MAX_SHADOW_SNAPSHOT_BYTES {
            return Err(CompilerError::CollectionLimit("shadow snapshot bytes"));
        }
        Ok(self)
    }

    fn validate_shape(&self) -> Result<(), CompilerError> {
        if self.schema_version != SHADOW_REQUEST_SCHEMA_VERSION {
            return Err(CompilerError::UnsupportedSchema(
                self.schema_version.clone(),
            ));
        }
        validate_label("policy_version", &self.policy_version, 128)?;
        check_len(
            self.attachment_hashes.len(),
            MAX_ATTACHMENTS,
            "attachment_hashes",
        )?;
        check_len(self.requirements.len(), MAX_REQUIREMENTS, "requirements")?;
        check_len(self.facts.len(), MAX_FACTS, "facts")?;
        check_len(self.descriptors.len(), MAX_DESCRIPTORS, "descriptors")?;
        for attachment in &self.attachment_hashes {
            validate_label("media_type", &attachment.media_type, 128)?;
        }
        for requirement in &self.requirements {
            validate_stable_id_text("requirement_id", &requirement.requirement_id)?;
            validate_label("requirement.kind", &requirement.kind, 128)?;
            validate_label("requirement.status", &requirement.status, 128)?;
        }
        for fact in &self.facts {
            validate_label("fact.value_kind", &fact.value_kind, 128)?;
        }
        for descriptor in &self.descriptors {
            descriptor.validate()?;
        }
        Ok(())
    }
}

impl ShadowDescriptor {
    fn validate(&self) -> Result<(), CompilerError> {
        validate_stable_id_text("action_id", &self.action_id)?;
        validate_stable_id_text("tool_id", &self.tool_id)?;
        if self.action_id != self.tool_id {
            return Err(CompilerError::ActionToolIdMismatch);
        }
        validate_label("tool_version", &self.tool_version, 128)?;
        validate_stable_id_text("provider_id", &self.provider_id)?;
        validate_label("category", &self.category, 128)?;
        validate_label("risk_class", &self.risk_class, 32)?;
        validate_label("required_containment", &self.required_containment, 128)?;
        if self.timeout_milliseconds == 0 || self.timeout_milliseconds > 600_000 {
            return Err(CompilerError::InvalidTimeoutMilliseconds);
        }
        for (name, values) in [
            ("required_capabilities", &self.required_capabilities),
            ("required_evidence", &self.required_evidence),
            ("produced_artifact_types", &self.produced_artifact_types),
        ] {
            check_len(values.len(), MAX_DESCRIPTOR_LIST_ITEMS, name)?;
            for value in values {
                validate_label(name, value, 128)?;
            }
        }
        Ok(())
    }
}

/// Capture a Git repository identity without persisting a path or private body.
pub fn capture_repository_world(
    repository: &Path,
    bindings: RepositoryWorldBindings,
) -> Result<WorldIdentity, CompilerError> {
    validate_label("task_class", &bindings.task_class, 128)?;
    validate_policy_versions(&bindings.policy_versions)?;
    let root = git_root(repository)?;
    let mut roots = git_lines(&root, &["rev-list", "--max-parents=0", "--all"])?;
    roots.sort();
    roots.dedup();
    if roots.is_empty() {
        return Err(CompilerError::UnbornRepositoryIdentity);
    }
    let git_object_format = git_lines(&root, &["rev-parse", "--show-object-format"])?
        .into_iter()
        .next()
        .ok_or(CompilerError::InvalidGitObjectFormat)?;
    validate_git_oids(&roots, &git_object_format)?;
    let git_commit = optional_git_line(&root, &["rev-parse", "--verify", "HEAD"])?;
    let git_tree = optional_git_line(&root, &["rev-parse", "--verify", "HEAD^{tree}"])?;
    let tracked_diff = if git_commit.is_some() {
        git_bytes(
            &root,
            &[
                "diff",
                "--binary",
                "--full-index",
                "--no-ext-diff",
                "--no-textconv",
                "HEAD",
            ],
            MAX_TRACKED_DIFF_BYTES,
        )?
    } else {
        let staged = git_bytes(
            &root,
            &[
                "diff",
                "--cached",
                "--binary",
                "--full-index",
                "--no-ext-diff",
                "--no-textconv",
            ],
            MAX_TRACKED_DIFF_BYTES / 2,
        )?;
        let unstaged = git_bytes(
            &root,
            &[
                "diff",
                "--binary",
                "--full-index",
                "--no-ext-diff",
                "--no-textconv",
            ],
            MAX_TRACKED_DIFF_BYTES / 2,
        )?;
        length_frame(&[&staged, &unstaged])
    };
    let status = git_bytes(
        &root,
        &[
            "status",
            "--porcelain=v2",
            "--branch",
            "-z",
            "--untracked-files=no",
            "--ignored=no",
        ],
        MAX_GIT_METADATA_BYTES,
    )?;
    let (untracked_manifest_sha256, untracked_count) = untracked_manifest(&root)?;
    let project_sha256 = project_digest(&roots)?;
    let tracked_diff_sha256 = Sha256::digest_bytes(&tracked_diff);
    let git_status_sha256 = Sha256::digest_bytes(&status);
    let status_sha256 = Sha256::digest_serializable(&(
        "contextfish.status.v1",
        git_status_sha256,
        bindings.relevant_status_sha256,
    ))?;
    let policy_sha256 = policy_digest(&bindings.owner_policy_sha256, &bindings.policy_versions)?;
    let mut identity = WorldIdentity {
        schema_version: COMPILER_SCHEMA_VERSION.to_owned(),
        source_kind: WorldSourceKind::Repository,
        project_sha256,
        git_object_format: Some(git_object_format),
        git_root_oids: roots,
        git_commit,
        git_tree,
        tracked_diff_sha256,
        untracked_manifest_sha256,
        untracked_count,
        task_sha256: bindings.task_sha256,
        task_class: bindings.task_class,
        owner_policy_sha256: bindings.owner_policy_sha256,
        capability_sha256: bindings.capability_sha256,
        status_sha256,
        policy_sha256,
        policy_versions: bindings.policy_versions,
        source_snapshot_sha256: None,
        world_sha256: Sha256::digest_bytes(b"uninitialized-world"),
    };
    identity.world_sha256 = repository_world_digest(&identity)?;
    identity.validate()?;
    Ok(identity)
}

/// Compile semantic descriptors into an exact board and off-board pool.
pub fn compile(input: CompileInput) -> Result<CompiledContext, CompilerError> {
    input.world.validate()?;
    if input.candidates.len() > MAX_CANDIDATES {
        return Err(CompilerError::CollectionLimit("candidates"));
    }
    validate_aggregates(&input.aggregates)?;
    let input_candidate_count = input.candidates.len();
    let mandatory_count = input
        .fixed_pieces
        .iter()
        .filter(|piece| piece.mandatory.is_some())
        .count()
        + input
            .candidates
            .iter()
            .filter(|candidate| candidate.is_mandatory())
            .count();
    if mandatory_count > BOARD_SQUARES {
        return Err(CompilerError::MandatoryOverflow {
            count: mandatory_count,
        });
    }
    validate_unique_inputs(&input.fixed_pieces, &input.candidates)?;
    let candidate_action_bindings = candidate_action_bindings(&input.candidates)?;

    let mut board = Board::empty();
    let mut active = Vec::new();
    let mut selections = Vec::new();
    let mut offboard = Vec::new();
    let mut omissions = Vec::new();

    let mut fixed = input.fixed_pieces;
    fixed.sort_by(piece_admission_order);
    for piece in fixed {
        admit_required_piece(&mut board, &piece)?;
        selections.push(Selection {
            piece_id: piece.piece_id.clone(),
            source_candidate_id: None,
            square: piece.square,
            reason: SelectionReason::FixedInput,
        });
        active.push(piece);
    }

    let mut mandatory = Vec::new();
    let mut optional = Vec::new();
    for candidate in input.candidates {
        if candidate.is_mandatory() {
            mandatory.push(candidate);
        } else {
            optional.push(candidate);
        }
    }
    mandatory.sort_by(candidate_mandatory_order);
    for candidate in mandatory {
        if let Some(occupant) = board.piece_at(candidate.piece.square) {
            return Err(CompilerError::MandatoryCollision {
                square: candidate.piece.square,
                first_piece_id: occupant.to_owned(),
                second_piece_id: candidate.piece.piece_id.to_string(),
            });
        }
        admit_required_piece(&mut board, &candidate.piece)?;
        selections.push(Selection {
            piece_id: candidate.piece.piece_id.clone(),
            source_candidate_id: Some(candidate.candidate_id),
            square: candidate.piece.square,
            reason: SelectionReason::MandatoryClass {
                class: candidate
                    .piece
                    .mandatory
                    .ok_or(CompilerError::MissingMandatoryClass)?,
            },
        });
        active.push(candidate.piece);
    }

    optional.sort_by(candidate_optional_order);
    for candidate in optional {
        if let Some(occupant) = board.piece_at(candidate.piece.square) {
            let occupant_piece_id =
                PieceId::new(occupant.to_owned()).map_err(CompilerError::Model)?;
            omissions.push(Omission {
                candidate_id: candidate.candidate_id.clone(),
                piece_id: candidate.piece.piece_id.clone(),
                mandatory: None,
                reason: OmissionReason::Occupied {
                    square: candidate.piece.square,
                    occupant_piece_id,
                },
            });
            offboard.push(candidate);
        } else if board.occupied_count() == BOARD_SQUARES {
            omissions.push(Omission {
                candidate_id: candidate.candidate_id.clone(),
                piece_id: candidate.piece.piece_id.clone(),
                mandatory: None,
                reason: OmissionReason::BoardCapacity,
            });
            offboard.push(candidate);
        } else {
            admit_required_piece(&mut board, &candidate.piece)?;
            selections.push(Selection {
                piece_id: candidate.piece.piece_id.clone(),
                source_candidate_id: Some(candidate.candidate_id.clone()),
                square: candidate.piece.square,
                reason: SelectionReason::RankedOptional {
                    admission_priority: candidate.admission_priority,
                    tie_break_candidate_id: candidate.candidate_id,
                },
            });
            active.push(candidate.piece);
        }
    }

    active.sort_by(|left, right| left.piece_id.cmp(&right.piece_id));
    selections.sort_by(|left, right| left.piece_id.cmp(&right.piece_id));
    offboard.sort_by(|left, right| left.candidate_id.cmp(&right.candidate_id));
    omissions.sort_by(|left, right| left.candidate_id.cmp(&right.candidate_id));
    let active_candidate_ids = selections
        .iter()
        .filter_map(|selection| selection.source_candidate_id.clone())
        .collect::<BTreeSet<_>>();
    let mut actions = input.actions;
    normalize_candidate_actions(
        &mut actions,
        &candidate_action_bindings,
        &active_candidate_ids,
    )?;
    let position = Position::from_compiler(PositionSeed {
        world_sha256: input.world.world_sha256.clone(),
        policy_sha256: input.world.policy_sha256.clone(),
        board,
        pieces: active,
        displaced: Vec::new(),
        candidates: offboard.clone(),
        hypotheses: input.hypotheses,
        forcing_items: input.forcing_items,
        observations: input.observations,
        actions,
        side_to_move: input.side_to_move,
        evidence_epoch: input.evidence_epoch,
        budgets: input.budgets,
        versions: input.versions,
    })?;
    let mut pack = ContextPack {
        schema_version: CONTEXT_PACK_SCHEMA_VERSION.to_owned(),
        world: input.world,
        position,
        candidates: offboard,
        selections,
        omissions,
        aggregates: input.aggregates,
        source_snapshot_sha256: input.source_snapshot_sha256,
        pack_sha256: Sha256::digest_bytes(b"uninitialized-pack"),
    };
    pack.pack_sha256 = pack_digest(&pack)?;
    pack.validate()?;
    let stats = CompileStats {
        input_candidates: input_candidate_count as u64,
        active_pieces: pack.position.pieces.len() as u64,
        offboard_candidates: pack.candidates.len() as u64,
        omissions: pack.omissions.len() as u64,
        aggregates: pack.aggregates.len() as u64,
    };
    Ok(CompiledContext { pack, stats })
}

/// Validate and deterministically compile the body-free production snapshot.
pub fn compile_shadow_snapshot(
    snapshot: ShadowSnapshotInput,
) -> Result<CompiledContext, CompilerError> {
    let snapshot = snapshot.canonicalized()?;
    let snapshot_sha256 = Sha256::digest_serializable(&snapshot)?;
    let policy_sha256 = shadow_policy_digest(&snapshot.policy_version)?;
    let capabilities = snapshot
        .descriptors
        .iter()
        .flat_map(|descriptor| descriptor.required_capabilities.iter().cloned())
        .collect::<BTreeSet<_>>();
    let capability_sha256 = Sha256::digest_serializable(&capabilities)?;
    let status_sha256 = Sha256::digest_serializable(&(
        snapshot
            .requirements
            .iter()
            .map(|item| (&item.requirement_id, &item.status))
            .collect::<Vec<_>>(),
        snapshot
            .facts
            .iter()
            .map(|item| (&item.fact_sha256, item.item_count))
            .collect::<Vec<_>>(),
    ))?;
    let mut policy_versions = BTreeMap::new();
    policy_versions.insert("compiler".to_owned(), COMPILER_SCHEMA_VERSION.to_owned());
    policy_versions.insert("shadow".to_owned(), snapshot.policy_version.clone());
    let world = WorldIdentity {
        schema_version: COMPILER_SCHEMA_VERSION.to_owned(),
        source_kind: WorldSourceKind::ShadowSnapshot,
        project_sha256: Sha256::digest_serializable(&(
            "contextfish.shadow-project.v1",
            &snapshot.registry_fingerprint,
        ))?,
        git_object_format: None,
        git_root_oids: Vec::new(),
        git_commit: None,
        git_tree: None,
        tracked_diff_sha256: Sha256::digest_bytes(b"contextfish.no-tracked-diff.v1"),
        untracked_manifest_sha256: Sha256::digest_bytes(b"contextfish.no-untracked.v1"),
        untracked_count: 0,
        task_sha256: snapshot.request_sha256.clone(),
        task_class: "shadow_tool_plan".to_owned(),
        owner_policy_sha256: policy_sha256.clone(),
        capability_sha256,
        status_sha256,
        policy_sha256: policy_sha256.clone(),
        policy_versions,
        source_snapshot_sha256: Some(snapshot_sha256.clone()),
        world_sha256: snapshot_sha256.clone(),
    };
    world.validate()?;

    let policy_piece_id = PieceId::new("shadow:owner-policy")?;
    let request_piece_id = PieceId::new("shadow:request")?;
    let policy_members = shadow_policy_members(&snapshot)?;
    let request_members = shadow_request_members(&snapshot);
    let fixed_pieces = vec![
        Piece {
            piece_id: policy_piece_id.clone(),
            evidence_id: EvidenceId::new("shadow:owner-policy")?,
            source_sha256: policy_sha256,
            square: Square::new(Lane::A, Maturity::LOCKED),
            role: PieceRole::King,
            side: ArgumentRole::Builder,
            mandatory: Some(MandatoryClass::OwnerAuthority),
            authority: AuthorityLevel::Owner,
            trust: TrustLevel::Trusted,
            estimated_bytes: 0,
            estimated_tokens: 0,
            forcing_ids: BTreeSet::new(),
            eval_features: EvalFeatures {
                authority: 1_000,
                relevance: 1_000,
                maturity: 8,
                directness: 1_000,
                ..EvalFeatures::default()
            },
        },
        Piece {
            piece_id: request_piece_id.clone(),
            evidence_id: EvidenceId::new("shadow:request")?,
            source_sha256: snapshot.request_sha256.clone(),
            square: Square::new(Lane::B, Maturity::LOCKED),
            role: PieceRole::Rook,
            side: ArgumentRole::Builder,
            mandatory: Some(MandatoryClass::OwnerAuthority),
            authority: AuthorityLevel::Owner,
            trust: TrustLevel::Trusted,
            estimated_bytes: 0,
            estimated_tokens: 0,
            forcing_ids: BTreeSet::new(),
            eval_features: EvalFeatures {
                authority: 1_000,
                relevance: 1_000,
                maturity: 8,
                directness: 1_000,
                ..EvalFeatures::default()
            },
        },
    ];

    let mut candidates = Vec::with_capacity(snapshot.descriptors.len());
    let mut actions = Vec::with_capacity(snapshot.descriptors.len());
    for descriptor in &snapshot.descriptors {
        let descriptor_sha256 = Sha256::digest_serializable(descriptor)?;
        let action_id = ActionId::new(descriptor.action_id.clone())?;
        let candidate_id = CandidateId::new(descriptor.action_id.clone())?;
        let piece_id = PieceId::new(descriptor.action_id.clone())?;
        let evidence_id = EvidenceId::new(descriptor.action_id.clone())?;
        let risk_penalty = match descriptor.risk_class.as_str() {
            "low" => 0,
            "moderate" => 250,
            "high" => 600,
            "critical" => 1_000,
            _ => return Err(CompilerError::InvalidRiskClass),
        };
        let safety_sensitive = descriptor.approval_required || descriptor.risk_class != "low";
        let square = Square::new(
            if safety_sensitive { Lane::G } else { Lane::E },
            Maturity::PARSED,
        );
        let piece = Piece {
            piece_id,
            evidence_id,
            source_sha256: descriptor_sha256.clone(),
            square,
            role: PieceRole::Knight,
            side: ArgumentRole::Builder,
            mandatory: None,
            authority: AuthorityLevel::Direct,
            trust: TrustLevel::Trusted,
            estimated_bytes: 0,
            estimated_tokens: 0,
            forcing_ids: BTreeSet::new(),
            eval_features: EvalFeatures {
                authority: 700,
                relevance: 500,
                maturity: 3,
                directness: 700,
                risk_penalty,
                cost_penalty: u32::try_from(descriptor.timeout_milliseconds / 1_000)
                    .unwrap_or(u32::MAX),
                ..EvalFeatures::default()
            },
        };
        candidates.push(Candidate {
            candidate_id,
            piece,
            admission_priority: 1_000_i32.saturating_sub(risk_penalty as i32),
            action_ids: BTreeSet::from([action_id.clone()]),
        });
        actions.push(Action {
            action_id,
            kind: ActionKind::Inspect,
            actor: ArgumentRole::Builder,
            target: Some(square),
            source_piece_id: None,
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: safety_sensitive,
            expected_epoch: 0,
            precondition_sha256: descriptor_sha256,
            cost: ActionCost {
                actions: 1,
                tokens: 0,
                spend_micros: 0,
            },
            effect: ActionEffect::default(),
            forecasts: Vec::new(),
        });
    }
    let aggregates = vec![
        aggregate_binding(policy_piece_id, policy_members)?,
        aggregate_binding(request_piece_id, request_members)?,
    ];
    compile(CompileInput {
        world,
        fixed_pieces,
        candidates,
        hypotheses: Vec::new(),
        forcing_items: Vec::new(),
        observations: Vec::new(),
        actions,
        side_to_move: ArgumentRole::Builder,
        evidence_epoch: 0,
        budgets: BudgetState::default(),
        versions: EngineVersions::default(),
        aggregates,
        source_snapshot_sha256: Some(snapshot_sha256),
    })
}

fn admit_required_piece(board: &mut Board, piece: &Piece) -> Result<(), CompilerError> {
    board
        .transition(&BoardTransition::Admit {
            piece_id: piece.piece_id.to_string(),
            to: piece.square,
        })
        .map(|(next, _)| *board = next)
        .map_err(CompilerError::Board)
}

fn piece_admission_order(left: &Piece, right: &Piece) -> std::cmp::Ordering {
    left.mandatory
        .map_or(u8::MAX, MandatoryClass::priority)
        .cmp(&right.mandatory.map_or(u8::MAX, MandatoryClass::priority))
        .then_with(|| left.piece_id.cmp(&right.piece_id))
}

fn candidate_mandatory_order(left: &Candidate, right: &Candidate) -> std::cmp::Ordering {
    left.piece
        .mandatory
        .map_or(u8::MAX, MandatoryClass::priority)
        .cmp(
            &right
                .piece
                .mandatory
                .map_or(u8::MAX, MandatoryClass::priority),
        )
        .then_with(|| left.candidate_id.cmp(&right.candidate_id))
}

fn candidate_optional_order(left: &Candidate, right: &Candidate) -> std::cmp::Ordering {
    right
        .admission_priority
        .cmp(&left.admission_priority)
        .then_with(|| left.candidate_id.cmp(&right.candidate_id))
}

fn validate_unique_inputs(fixed: &[Piece], candidates: &[Candidate]) -> Result<(), CompilerError> {
    let mut piece_ids = BTreeSet::new();
    let mut candidate_ids = BTreeSet::new();
    for piece in fixed {
        if !piece_ids.insert(piece.piece_id.clone()) {
            return Err(CompilerError::DuplicateId("piece_id"));
        }
    }
    for candidate in candidates {
        if !candidate_ids.insert(candidate.candidate_id.clone()) {
            return Err(CompilerError::DuplicateId("candidate_id"));
        }
        if !piece_ids.insert(candidate.piece.piece_id.clone()) {
            return Err(CompilerError::DuplicateId("piece_id"));
        }
    }
    Ok(())
}

fn candidate_action_bindings(
    candidates: &[Candidate],
) -> Result<Vec<CandidateActionBinding>, CompilerError> {
    let mut bound_actions = BTreeSet::new();
    let mut bindings = Vec::new();
    for candidate in candidates {
        for action_id in &candidate.action_ids {
            if !bound_actions.insert(action_id.clone()) {
                return Err(CompilerError::InvalidField(
                    "candidate action must bind exactly one candidate",
                ));
            }
            bindings.push(CandidateActionBinding {
                action_id: action_id.clone(),
                candidate_id: candidate.candidate_id.clone(),
                piece_id: candidate.piece.piece_id.clone(),
                source_sha256: candidate.piece.source_sha256.clone(),
            });
        }
    }
    bindings.sort_by(|left, right| left.action_id.cmp(&right.action_id));
    Ok(bindings)
}

fn normalize_candidate_actions(
    actions: &mut [Action],
    bindings: &[CandidateActionBinding],
    active_candidate_ids: &BTreeSet<CandidateId>,
) -> Result<(), CompilerError> {
    let mut action_indices = BTreeMap::new();
    for (index, action) in actions.iter().enumerate() {
        if action_indices
            .insert(action.action_id.clone(), index)
            .is_some()
        {
            return Err(CompilerError::DuplicateId("action_id"));
        }
    }
    for binding in bindings {
        let index = action_indices
            .get(&binding.action_id)
            .copied()
            .ok_or(CompilerError::InvalidField("candidate action_id"))?;
        let action = actions
            .get_mut(index)
            .ok_or(CompilerError::InvalidField("candidate action_id"))?;
        if action.precondition_sha256 != binding.source_sha256 {
            return Err(CompilerError::HashMismatch(
                "candidate action precondition_sha256",
            ));
        }
        if active_candidate_ids.contains(&binding.candidate_id) {
            if action
                .source_piece_id
                .as_ref()
                .is_some_and(|piece_id| piece_id != &binding.piece_id)
            {
                return Err(CompilerError::InvalidField(
                    "active candidate action source_piece_id",
                ));
            }
            action.source_piece_id = Some(binding.piece_id.clone());
        } else if action.source_piece_id.is_some() {
            return Err(CompilerError::InvalidField(
                "off-board candidate action source_piece_id",
            ));
        }
    }
    Ok(())
}

fn validate_selections(pack: &ContextPack) -> Result<(), CompilerError> {
    if pack.selections.len() != pack.position.pieces.len()
        || !pack
            .selections
            .windows(2)
            .all(|pair| pair[0].piece_id < pair[1].piece_id)
    {
        return Err(CompilerError::SelectionBijection);
    }
    for selection in &pack.selections {
        let piece = pack
            .position
            .pieces
            .get(&selection.piece_id)
            .ok_or(CompilerError::SelectionBijection)?;
        if piece.square != selection.square
            || pack.position.board.piece_at(selection.square) != Some(piece.piece_id.as_str())
        {
            return Err(CompilerError::SelectionBijection);
        }
        match &selection.reason {
            SelectionReason::FixedInput => {
                if selection.source_candidate_id.is_some() {
                    return Err(CompilerError::SelectionBijection);
                }
            }
            SelectionReason::MandatoryClass { class } => {
                if selection.source_candidate_id.is_none() || piece.mandatory != Some(*class) {
                    return Err(CompilerError::SelectionBijection);
                }
            }
            SelectionReason::RankedOptional {
                tie_break_candidate_id,
                ..
            } => {
                if selection.source_candidate_id.as_ref() != Some(tie_break_candidate_id)
                    || piece.mandatory.is_some()
                {
                    return Err(CompilerError::SelectionBijection);
                }
            }
        }
    }
    Ok(())
}

fn validate_omissions(pack: &ContextPack) -> Result<(), CompilerError> {
    if pack.omissions.len() != pack.candidates.len()
        || !pack
            .omissions
            .windows(2)
            .all(|pair| pair[0].candidate_id < pair[1].candidate_id)
    {
        return Err(CompilerError::OmissionBijection);
    }
    for (candidate, omission) in pack.candidates.iter().zip(&pack.omissions) {
        if candidate.candidate_id != omission.candidate_id
            || candidate.piece.piece_id != omission.piece_id
            || candidate.piece.mandatory != omission.mandatory
            || candidate.is_mandatory()
        {
            return Err(CompilerError::OmissionBijection);
        }
        match &omission.reason {
            OmissionReason::Occupied {
                square,
                occupant_piece_id,
            } => {
                if candidate.piece.square != *square
                    || pack.position.board.piece_at(*square) != Some(occupant_piece_id.as_str())
                    || !pack.position.pieces.contains_key(occupant_piece_id)
                {
                    return Err(CompilerError::OmissionBijection);
                }
            }
            OmissionReason::BoardCapacity => {
                if pack.position.board.occupied_count() != BOARD_SQUARES {
                    return Err(CompilerError::OmissionBijection);
                }
            }
        }
    }
    Ok(())
}

fn aggregate_binding(
    piece_id: PieceId,
    mut member_ids: Vec<String>,
) -> Result<AggregateBinding, CompilerError> {
    member_ids.sort();
    member_ids.dedup();
    let members_sha256 =
        Sha256::digest_serializable(&(SHADOW_AGGREGATION_RULE_VERSION, &member_ids))?;
    Ok(AggregateBinding {
        piece_id,
        aggregation_rule_version: SHADOW_AGGREGATION_RULE_VERSION.to_owned(),
        member_ids,
        members_sha256,
    })
}

fn shadow_request_members(snapshot: &ShadowSnapshotInput) -> Vec<String> {
    let mut members = vec![format!("request:{}", snapshot.request_sha256)];
    members.extend(snapshot.attachment_hashes.iter().map(|item| {
        format!(
            "attachment:{}:{}:{}",
            item.sha256, item.media_type, item.size_bytes
        )
    }));
    members.extend(snapshot.requirements.iter().map(|item| {
        format!(
            "requirement:{}:{}:{}",
            item.requirement_id, item.text_sha256, item.source_sha256
        )
    }));
    members.extend(
        snapshot
            .facts
            .iter()
            .map(|item| format!("fact:{}:{}", item.fact_sha256, item.item_count)),
    );
    members
}

fn shadow_policy_members(snapshot: &ShadowSnapshotInput) -> Result<Vec<String>, CompilerError> {
    let mut members = vec![
        format!("registry:{}", snapshot.registry_fingerprint),
        format!("policy:{}", snapshot.policy_version),
    ];
    for descriptor in &snapshot.descriptors {
        members.push(format!(
            "descriptor:{}:{}",
            descriptor.action_id,
            Sha256::digest_serializable(descriptor)?
        ));
    }
    Ok(members)
}

fn validate_aggregates(aggregates: &[AggregateBinding]) -> Result<(), CompilerError> {
    let mut pieces = BTreeSet::new();
    for aggregate in aggregates {
        if !pieces.insert(&aggregate.piece_id) {
            return Err(CompilerError::DuplicateId("aggregate piece_id"));
        }
        validate_label(
            "aggregation_rule_version",
            &aggregate.aggregation_rule_version,
            128,
        )?;
        if aggregate.member_ids.is_empty()
            || !aggregate
                .member_ids
                .windows(2)
                .all(|pair| pair[0] < pair[1])
        {
            return Err(CompilerError::InvalidAggregateMembers);
        }
        let expected = Sha256::digest_serializable(&(
            aggregate.aggregation_rule_version.as_str(),
            &aggregate.member_ids,
        ))?;
        if expected != aggregate.members_sha256 {
            return Err(CompilerError::HashMismatch("aggregate members"));
        }
    }
    Ok(())
}

#[derive(Serialize)]
struct PackProjection<'a> {
    schema_version: &'a str,
    world: &'a WorldIdentity,
    position: &'a Position,
    candidates: &'a [Candidate],
    selections: &'a [Selection],
    omissions: &'a [Omission],
    aggregates: &'a [AggregateBinding],
    source_snapshot_sha256: &'a Option<Sha256>,
}

fn pack_digest(pack: &ContextPack) -> Result<Sha256, CompilerError> {
    Ok(Sha256::digest_serializable(&PackProjection {
        schema_version: &pack.schema_version,
        world: &pack.world,
        position: &pack.position,
        candidates: &pack.candidates,
        selections: &pack.selections,
        omissions: &pack.omissions,
        aggregates: &pack.aggregates,
        source_snapshot_sha256: &pack.source_snapshot_sha256,
    })?)
}

#[derive(Serialize)]
struct RepositoryWorldProjection<'a> {
    schema_version: &'a str,
    source_kind: WorldSourceKind,
    project_sha256: &'a Sha256,
    git_object_format: &'a Option<String>,
    git_root_oids: &'a [String],
    git_commit: &'a Option<String>,
    git_tree: &'a Option<String>,
    tracked_diff_sha256: &'a Sha256,
    untracked_manifest_sha256: &'a Sha256,
    untracked_count: u64,
    task_sha256: &'a Sha256,
    task_class: &'a str,
    owner_policy_sha256: &'a Sha256,
    capability_sha256: &'a Sha256,
    status_sha256: &'a Sha256,
    policy_sha256: &'a Sha256,
    policy_versions: &'a BTreeMap<String, String>,
    source_snapshot_sha256: &'a Option<Sha256>,
}

fn repository_world_digest(identity: &WorldIdentity) -> Result<Sha256, CompilerError> {
    Ok(Sha256::digest_serializable(&RepositoryWorldProjection {
        schema_version: &identity.schema_version,
        source_kind: identity.source_kind,
        project_sha256: &identity.project_sha256,
        git_object_format: &identity.git_object_format,
        git_root_oids: &identity.git_root_oids,
        git_commit: &identity.git_commit,
        git_tree: &identity.git_tree,
        tracked_diff_sha256: &identity.tracked_diff_sha256,
        untracked_manifest_sha256: &identity.untracked_manifest_sha256,
        untracked_count: identity.untracked_count,
        task_sha256: &identity.task_sha256,
        task_class: &identity.task_class,
        owner_policy_sha256: &identity.owner_policy_sha256,
        capability_sha256: &identity.capability_sha256,
        status_sha256: &identity.status_sha256,
        policy_sha256: &identity.policy_sha256,
        policy_versions: &identity.policy_versions,
        source_snapshot_sha256: &identity.source_snapshot_sha256,
    })?)
}

fn project_digest(root_oids: &[String]) -> Result<Sha256, CompilerError> {
    Ok(Sha256::digest_serializable(&(
        "contextfish.project.git-roots.v1",
        root_oids,
    ))?)
}

fn policy_digest(
    owner_policy_sha256: &Sha256,
    versions: &BTreeMap<String, String>,
) -> Result<Sha256, CompilerError> {
    Ok(Sha256::digest_serializable(&(
        "contextfish.policy.v1",
        owner_policy_sha256,
        versions,
    ))?)
}

#[derive(Serialize)]
struct ShadowPolicyMaterial<'a> {
    policy_version: &'a str,
}

fn shadow_policy_digest(policy_version: &str) -> Result<Sha256, CompilerError> {
    Ok(Sha256::digest_serializable(&ShadowPolicyMaterial {
        policy_version,
    })?)
}

fn validate_policy_versions(versions: &BTreeMap<String, String>) -> Result<(), CompilerError> {
    if versions.is_empty() || versions.len() > 64 {
        return Err(CompilerError::CollectionLimit("policy_versions"));
    }
    for (name, version) in versions {
        validate_label("policy version name", name, 64)?;
        validate_label("policy version value", version, 128)?;
    }
    Ok(())
}

fn validate_git_oids(oids: &[String], object_format: &str) -> Result<(), CompilerError> {
    let expected_len = match object_format {
        "sha1" => 40,
        "sha256" => 64,
        _ => return Err(CompilerError::InvalidGitObjectFormat),
    };
    if !oids.windows(2).all(|pair| pair[0] < pair[1]) {
        return Err(CompilerError::NonCanonicalGitRoots);
    }
    for oid in oids {
        validate_git_oid_len(oid, expected_len)?;
    }
    Ok(())
}

fn validate_git_oid(oid: &str) -> Result<(), CompilerError> {
    if !matches!(oid.len(), 40 | 64)
        || !oid
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
    {
        return Err(CompilerError::InvalidGitOid);
    }
    Ok(())
}

fn validate_git_oid_len(oid: &str, expected_len: usize) -> Result<(), CompilerError> {
    if oid.len() != expected_len {
        return Err(CompilerError::InvalidGitOid);
    }
    validate_git_oid(oid)
}

fn validate_stable_id_text(name: &'static str, value: &str) -> Result<(), CompilerError> {
    if value.is_empty()
        || value.len() > 128
        || value.starts_with('/')
        || value
            .split('/')
            .any(|component| component.is_empty() || matches!(component, "." | ".."))
        || !value.bytes().all(|byte| {
            byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b':' | b'-' | b'/')
        })
    {
        return Err(CompilerError::InvalidField(name));
    }
    Ok(())
}

fn validate_label(name: &'static str, value: &str, limit: usize) -> Result<(), CompilerError> {
    if value.is_empty()
        || value.len() > limit
        || !value.is_ascii()
        || value.chars().any(char::is_control)
        || value.starts_with('/')
        || value.contains("\\")
        || value.contains("/Users/")
        || value.contains("../")
    {
        return Err(CompilerError::InvalidField(name));
    }
    Ok(())
}

fn check_len(actual: usize, maximum: usize, name: &'static str) -> Result<(), CompilerError> {
    if actual > maximum {
        Err(CompilerError::CollectionLimit(name))
    } else {
        Ok(())
    }
}

fn require_sorted_unique(values: &[String], name: &'static str) -> Result<(), CompilerError> {
    if values.windows(2).all(|pair| pair[0] < pair[1]) {
        Ok(())
    } else {
        Err(CompilerError::DuplicateId(name))
    }
}

fn git_root(repository: &Path) -> Result<PathBuf, CompilerError> {
    if !repository.is_dir() {
        return Err(CompilerError::NotRepository);
    }
    let bytes = git_bytes(repository, &["rev-parse", "--show-toplevel"], 64 * 1_024)?;
    let text = std::str::from_utf8(&bytes).map_err(|_| CompilerError::NonUtf8GitMetadata)?;
    let root = PathBuf::from(text.trim());
    if !root.is_absolute() || !root.is_dir() {
        return Err(CompilerError::NotRepository);
    }
    Ok(root)
}

fn git_lines(root: &Path, args: &[&str]) -> Result<Vec<String>, CompilerError> {
    let bytes = git_bytes(root, args, MAX_GIT_METADATA_BYTES)?;
    let text = std::str::from_utf8(&bytes).map_err(|_| CompilerError::NonUtf8GitMetadata)?;
    Ok(text
        .lines()
        .map(str::trim)
        .filter(|line| !line.is_empty())
        .map(str::to_owned)
        .collect())
}

fn optional_git_line(root: &Path, args: &[&str]) -> Result<Option<String>, CompilerError> {
    match git_bytes_allow_failure(root, args, 64 * 1_024)? {
        Some(bytes) => {
            let text = std::str::from_utf8(&bytes)
                .map_err(|_| CompilerError::NonUtf8GitMetadata)?
                .trim()
                .to_owned();
            if text.is_empty() {
                Ok(None)
            } else {
                validate_git_oid(&text)?;
                Ok(Some(text))
            }
        }
        None => Ok(None),
    }
}

fn git_bytes(root: &Path, args: &[&str], limit: usize) -> Result<Vec<u8>, CompilerError> {
    git_bytes_allow_failure(root, args, limit)?.ok_or(CompilerError::GitCommandFailed)
}

fn git_bytes_allow_failure(
    root: &Path,
    args: &[&str],
    limit: usize,
) -> Result<Option<Vec<u8>>, CompilerError> {
    let mut command = Command::new("git");
    configure_git_environment(&mut command);
    command
        .arg("--no-optional-locks")
        .args(["-c", "core.fsmonitor=false"])
        .args(["-c", "core.untrackedCache=false"])
        .args(["-c", "diff.external="])
        .arg("-C")
        .arg(root)
        .args(args);
    run_bounded_command(command, limit, GIT_COMMAND_TIMEOUT)
}

fn configure_git_environment(command: &mut Command) {
    for (name, _) in std::env::vars_os() {
        if name.to_string_lossy().starts_with("GIT_") {
            command.env_remove(name);
        }
    }
    command
        // Promisor/partial clones may otherwise fetch a missing object during
        // an apparently read-only query. Analysis is always network-silent.
        .env("GIT_NO_LAZY_FETCH", "1")
        .env("GIT_TERMINAL_PROMPT", "0");
}

fn run_bounded_command(
    mut command: Command,
    limit: usize,
    timeout: Duration,
) -> Result<Option<Vec<u8>>, CompilerError> {
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(CompilerError::Io)?;
    let mut stdout = child.stdout.take().ok_or(CompilerError::GitCommandFailed)?;
    let mut reader = Some(thread::spawn(move || {
        let mut bytes = Vec::new();
        stdout
            .by_ref()
            .take(limit as u64 + 1)
            .read_to_end(&mut bytes)
            .map(|_| bytes)
    }));
    let mut read_result = None;
    let deadline = Instant::now() + timeout;
    loop {
        if read_result.is_none() && reader.as_ref().is_some_and(thread::JoinHandle::is_finished) {
            let handle = reader.take().ok_or(CompilerError::GitCommandFailed)?;
            let bytes = handle
                .join()
                .map_err(|_| CompilerError::GitCommandFailed)?
                .map_err(CompilerError::Io)?;
            if bytes.len() > limit {
                let _ = child.kill();
                let _ = child.wait();
                return Err(CompilerError::GitOutputLimit);
            }
            read_result = Some(bytes);
        }
        if let Some(status) = child.try_wait().map_err(CompilerError::Io)? {
            let bytes = match read_result {
                Some(bytes) => bytes,
                None => reader
                    .take()
                    .ok_or(CompilerError::GitCommandFailed)?
                    .join()
                    .map_err(|_| CompilerError::GitCommandFailed)?
                    .map_err(CompilerError::Io)?,
            };
            if bytes.len() > limit {
                return Err(CompilerError::GitOutputLimit);
            }
            return if status.success() {
                Ok(Some(bytes))
            } else {
                Ok(None)
            };
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            if let Some(handle) = reader.take() {
                let _ = handle.join();
            }
            return Err(CompilerError::GitCommandTimeout);
        }
        thread::sleep(Duration::from_millis(2));
    }
}

fn untracked_manifest(root: &Path) -> Result<(Sha256, u64), CompilerError> {
    let raw = git_bytes(
        root,
        &["ls-files", "--others", "--exclude-standard", "-z"],
        MAX_GIT_METADATA_BYTES,
    )?;
    let mut paths = raw
        .split(|byte| *byte == 0)
        .filter(|path| !path.is_empty())
        .map(<[u8]>::to_vec)
        .collect::<Vec<_>>();
    if paths.len() > MAX_UNTRACKED_ENTRIES {
        return Err(CompilerError::CollectionLimit("untracked entries"));
    }
    paths.sort();
    paths.dedup();
    let mut manifest = Vec::new();
    let mut included_count = 0_u64;
    for raw_path in &paths {
        if secret_like_untracked_path(raw_path) {
            continue;
        }
        let relative = path_from_git_bytes(raw_path)?;
        validate_relative_git_path(&relative)?;
        let metadata = fs::symlink_metadata(root.join(&relative)).map_err(CompilerError::Io)?;
        let kind = if metadata.file_type().is_symlink() {
            b'l'
        } else if metadata.is_file() {
            b'f'
        } else if metadata.is_dir() {
            b'd'
        } else {
            b'o'
        };
        let path_sha256 = Sha256::digest_bytes(raw_path);
        push_framed(&mut manifest, path_sha256.as_hex().as_bytes());
        manifest.push(kind);
        manifest.extend_from_slice(&metadata.len().to_be_bytes());
        included_count += 1;
    }
    Ok((Sha256::digest_bytes(&manifest), included_count))
}

fn secret_like_untracked_path(path: &[u8]) -> bool {
    let lower = path.iter().map(u8::to_ascii_lowercase).collect::<Vec<_>>();
    let basename = lower.rsplit(|byte| *byte == b'/').next().unwrap_or(&lower);
    basename == b".env"
        || basename.starts_with(b".env.")
        || basename.ends_with(b".pem")
        || basename.ends_with(b".key")
        || basename.ends_with(b".p12")
        || basename.ends_with(b".pfx")
        || basename.windows(6).any(|window| window == b"secret")
        || basename.windows(10).any(|window| window == b"credential")
        || basename.windows(5).any(|window| window == b"token")
}

#[cfg(unix)]
fn path_from_git_bytes(bytes: &[u8]) -> Result<PathBuf, CompilerError> {
    use std::ffi::OsString;
    use std::os::unix::ffi::OsStringExt;
    Ok(PathBuf::from(OsString::from_vec(bytes.to_vec())))
}

#[cfg(not(unix))]
fn path_from_git_bytes(bytes: &[u8]) -> Result<PathBuf, CompilerError> {
    let text = String::from_utf8(bytes.to_vec()).map_err(|_| CompilerError::NonUtf8GitMetadata)?;
    Ok(PathBuf::from(text))
}

fn validate_relative_git_path(path: &Path) -> Result<(), CompilerError> {
    if path.is_absolute() {
        return Err(CompilerError::UnsafeRepositoryPath);
    }
    for component in path.components() {
        match component {
            Component::Normal(value) if value != ".git" => {}
            _ => return Err(CompilerError::UnsafeRepositoryPath),
        }
    }
    Ok(())
}

fn push_framed(output: &mut Vec<u8>, bytes: &[u8]) {
    output.extend_from_slice(&(bytes.len() as u64).to_be_bytes());
    output.extend_from_slice(bytes);
}

fn length_frame(items: &[&[u8]]) -> Vec<u8> {
    let capacity = items.iter().map(|item| item.len().saturating_add(8)).sum();
    let mut output = Vec::with_capacity(capacity);
    for item in items {
        push_framed(&mut output, item);
    }
    output
}

#[derive(Debug)]
pub enum CompilerError {
    UnsupportedSchema(String),
    InvalidField(&'static str),
    InvalidGitOid,
    InvalidGitObjectFormat,
    UnbornRepositoryIdentity,
    NonCanonicalGitRoots,
    HashMismatch(&'static str),
    CandidateMirrorMismatch,
    SelectionBijection,
    OmissionBijection,
    BrokenAggregatePiece,
    MissingMandatoryClass,
    InvalidAggregateMembers,
    InvalidTimeoutMilliseconds,
    InvalidRiskClass,
    InvalidShadowGitFields,
    NonCanonicalShadowOrder,
    ActionToolIdMismatch,
    CollectionLimit(&'static str),
    DuplicateId(&'static str),
    MandatoryOverflow {
        count: usize,
    },
    MandatoryCollision {
        square: Square,
        first_piece_id: String,
        second_piece_id: String,
    },
    NotRepository,
    GitCommandFailed,
    GitOutputLimit,
    GitCommandTimeout,
    NonUtf8GitMetadata,
    UnsafeRepositoryPath,
    Board(BoardError),
    Identity(IdentityError),
    Model(crate::model::ModelError),
    Io(std::io::Error),
}

impl fmt::Display for CompilerError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::UnsupportedSchema(schema) => write!(formatter, "unsupported schema {schema}"),
            Self::InvalidField(field) => write!(formatter, "invalid bounded field {field}"),
            Self::InvalidGitOid => formatter.write_str("invalid Git object ID"),
            Self::InvalidGitObjectFormat => formatter.write_str("unsupported Git object format"),
            Self::UnbornRepositoryIdentity => {
                formatter.write_str("repository has no root commit identity")
            }
            Self::NonCanonicalGitRoots => {
                formatter.write_str("Git root object IDs must be sorted and unique")
            }
            Self::HashMismatch(field) => write!(formatter, "exact hash mismatch for {field}"),
            Self::CandidateMirrorMismatch => {
                formatter.write_str("pack candidate mirror differs from position")
            }
            Self::SelectionBijection => {
                formatter.write_str("active pieces require one consistent selection explanation")
            }
            Self::OmissionBijection => formatter
                .write_str("off-board candidates require one consistent omission explanation"),
            Self::BrokenAggregatePiece => {
                formatter.write_str("aggregate binding does not refer to an active piece")
            }
            Self::MissingMandatoryClass => {
                formatter.write_str("mandatory candidate is missing its mandatory class")
            }
            Self::InvalidAggregateMembers => {
                formatter.write_str("aggregate members must be sorted, unique, and non-empty")
            }
            Self::InvalidTimeoutMilliseconds => {
                formatter.write_str("timeout_milliseconds must be within 1..=600000")
            }
            Self::InvalidRiskClass => formatter.write_str("unsupported descriptor risk_class"),
            Self::InvalidShadowGitFields => {
                formatter.write_str("shadow world must not contain Git identity fields")
            }
            Self::NonCanonicalShadowOrder => {
                formatter.write_str("shadow snapshot arrays must be sorted and unique")
            }
            Self::ActionToolIdMismatch => {
                formatter.write_str("shadow action_id must equal tool_id")
            }
            Self::CollectionLimit(name) => write!(formatter, "{name} exceeds v1 bound"),
            Self::DuplicateId(name) => write!(formatter, "duplicate {name}"),
            Self::MandatoryOverflow { count } => {
                write!(
                    formatter,
                    "{count} mandatory pieces exceed the 64-square board"
                )
            }
            Self::MandatoryCollision {
                square,
                first_piece_id,
                second_piece_id,
            } => write!(
                formatter,
                "mandatory pieces {first_piece_id:?} and {second_piece_id:?} collide at {square}"
            ),
            Self::NotRepository => formatter.write_str("path is not inside a Git repository"),
            Self::GitCommandFailed => formatter.write_str("bounded Git metadata command failed"),
            Self::GitOutputLimit => {
                formatter.write_str("bounded Git metadata output exceeded limit")
            }
            Self::GitCommandTimeout => {
                formatter.write_str("bounded Git metadata command timed out")
            }
            Self::NonUtf8GitMetadata => formatter.write_str("required Git metadata is not UTF-8"),
            Self::UnsafeRepositoryPath => {
                formatter.write_str("Git metadata contained an unsafe repository path")
            }
            Self::Board(error) => write!(formatter, "board error: {error}"),
            Self::Identity(error) => write!(formatter, "identity error: {error}"),
            Self::Model(error) => write!(formatter, "model error: {error}"),
            Self::Io(_) => formatter.write_str("repository metadata I/O failed"),
        }
    }
}

impl std::error::Error for CompilerError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::Board(error) => Some(error),
            Self::Identity(error) => Some(error),
            Self::Model(error) => Some(error),
            Self::Io(error) => Some(error),
            _ => None,
        }
    }
}

impl From<BoardError> for CompilerError {
    fn from(error: BoardError) -> Self {
        Self::Board(error)
    }
}

impl From<IdentityError> for CompilerError {
    fn from(error: IdentityError) -> Self {
        Self::Identity(error)
    }
}

impl From<crate::model::ModelError> for CompilerError {
    fn from(error: crate::model::ModelError) -> Self {
        Self::Model(error)
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::{AtomicU64, Ordering};

    use super::*;

    #[derive(Deserialize)]
    #[serde(deny_unknown_fields)]
    struct ShadowHashVector {
        schema_version: String,
        snapshot: ShadowSnapshotInput,
        expected_world_sha256: Sha256,
        expected_policy_sha256: Sha256,
    }

    fn hash(label: &str) -> Sha256 {
        Sha256::digest_bytes(label.as_bytes())
    }

    fn descriptor(tool_id: &str) -> ShadowDescriptor {
        ShadowDescriptor {
            action_id: tool_id.to_owned(),
            tool_id: tool_id.to_owned(),
            tool_version: "1.0.0".to_owned(),
            provider_id: "provider.test".to_owned(),
            category: "inspection".to_owned(),
            risk_class: "low".to_owned(),
            approval_required: false,
            required_containment: "contained".to_owned(),
            timeout_milliseconds: 10_000,
            required_capabilities: vec!["cad.read".to_owned()],
            required_evidence: vec!["validity".to_owned()],
            produced_artifact_types: vec!["report".to_owned()],
        }
    }

    fn snapshot(descriptors: Vec<ShadowDescriptor>) -> ShadowSnapshotInput {
        ShadowSnapshotInput {
            schema_version: SHADOW_REQUEST_SCHEMA_VERSION.to_owned(),
            request_sha256: hash("request"),
            registry_fingerprint: hash("registry"),
            policy_version: "orchestrator-validation@1".to_owned(),
            attachment_hashes: vec![ShadowAttachmentHash {
                sha256: hash("attachment"),
                media_type: "model/step".to_owned(),
                size_bytes: 123,
            }],
            requirements: vec![ShadowRequirement {
                requirement_id: "requirement:solid".to_owned(),
                kind: "artifact".to_owned(),
                status: "required".to_owned(),
                text_sha256: hash("requirement text"),
                source_sha256: hash("requirement source"),
            }],
            facts: vec![ShadowFact {
                fact_sha256: hash("fact"),
                value_kind: "integer".to_owned(),
                item_count: 1,
            }],
            descriptors,
        }
    }

    fn test_piece(
        id: &str,
        square: Square,
        role: PieceRole,
        mandatory: MandatoryClass,
        authority: AuthorityLevel,
    ) -> Piece {
        Piece {
            piece_id: PieceId::new(id).expect("test piece ID is valid"),
            evidence_id: EvidenceId::new(id).expect("test evidence ID is valid"),
            source_sha256: hash(id),
            square,
            role,
            side: ArgumentRole::Builder,
            mandatory: Some(mandatory),
            authority,
            trust: TrustLevel::Trusted,
            estimated_bytes: 0,
            estimated_tokens: 0,
            forcing_ids: BTreeSet::new(),
            eval_features: EvalFeatures::default(),
        }
    }

    fn mandatory_candidate(id: &str, square: Square) -> Candidate {
        Candidate {
            candidate_id: CandidateId::new(id).expect("test candidate ID is valid"),
            piece: test_piece(
                id,
                square,
                PieceRole::Rook,
                MandatoryClass::Safety,
                AuthorityLevel::Direct,
            ),
            admission_priority: 0,
            action_ids: BTreeSet::new(),
        }
    }

    fn generic_input(candidates: Vec<Candidate>) -> CompileInput {
        let compiled = compile_shadow_snapshot(snapshot(vec![descriptor("inspect.model")]))
            .expect("world fixture compiles");
        CompileInput {
            world: compiled.pack.world,
            fixed_pieces: vec![test_piece(
                "owner.king",
                Square::new(Lane::A, Maturity::LOCKED),
                PieceRole::King,
                MandatoryClass::OwnerAuthority,
                AuthorityLevel::Owner,
            )],
            candidates,
            hypotheses: Vec::new(),
            forcing_items: Vec::new(),
            observations: Vec::new(),
            actions: Vec::new(),
            side_to_move: ArgumentRole::Builder,
            evidence_epoch: 0,
            budgets: BudgetState::default(),
            versions: EngineVersions::default(),
            aggregates: Vec::new(),
            source_snapshot_sha256: compiled.pack.source_snapshot_sha256,
        }
    }

    struct TestRepository {
        path: PathBuf,
    }

    impl TestRepository {
        fn new() -> Self {
            static NEXT: AtomicU64 = AtomicU64::new(0);
            let sequence = NEXT.fetch_add(1, Ordering::Relaxed);
            let path = std::env::temp_dir().join(format!(
                "contextfish-compiler-test-{}-{sequence}",
                std::process::id()
            ));
            fs::create_dir(&path).expect("create test repository");
            let repository = Self { path };
            repository.git(&["init", "-q"]);
            repository.git(&["config", "user.name", "ContextFish Test"]);
            repository.git(&["config", "user.email", "contextfish@example.invalid"]);
            fs::write(repository.path.join("tracked.txt"), b"initial\n")
                .expect("write tracked fixture");
            fs::write(repository.path.join(".gitignore"), b"ignored/\n")
                .expect("write ignore fixture");
            repository.git(&["add", "tracked.txt", ".gitignore"]);
            repository.git(&["commit", "-q", "-m", "fixture"]);
            repository
        }

        fn git(&self, args: &[&str]) {
            let status = Command::new("git")
                .arg("-C")
                .arg(&self.path)
                .args(args)
                .stdin(Stdio::null())
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .status()
                .expect("run fixture Git command");
            assert!(status.success(), "fixture Git command failed: {args:?}");
        }

        fn capture(&self) -> WorldIdentity {
            capture_repository_world(
                &self.path,
                RepositoryWorldBindings {
                    task_sha256: hash("task"),
                    task_class: "test".to_owned(),
                    owner_policy_sha256: hash("owner policy"),
                    capability_sha256: hash("capabilities"),
                    relevant_status_sha256: hash("status"),
                    policy_versions: BTreeMap::from([("test".to_owned(), "policy@1".to_owned())]),
                },
            )
            .expect("capture repository world")
        }
    }

    impl Drop for TestRepository {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.path);
        }
    }

    #[test]
    fn shadow_compilation_retains_ids_without_bodies() {
        let compiled = compile_shadow_snapshot(snapshot(vec![descriptor("inspect.model")]))
            .expect("valid sanitized snapshot compiles");
        let pack = &compiled.pack;
        assert_eq!(pack.position.world_sha256, pack.world.world_sha256);
        assert_eq!(pack.position.policy_sha256, pack.world.policy_sha256);
        assert!(
            pack.position
                .actions
                .contains_key(&ActionId::new("inspect.model").expect("test action ID is valid"))
        );
        assert_eq!(pack.aggregates.len(), 2);
        assert_eq!(pack.position.pieces.len(), 3);
        assert_eq!(pack.selections.len(), pack.position.pieces.len());
        assert!(pack.validate().is_ok());
        let encoded = serde_json::to_string(pack).expect("pack serializes");
        assert!(!encoded.contains("requirement text"));
        assert!(!encoded.contains("/Users/"));
    }

    #[test]
    fn shadow_hashes_match_cross_language_fixture() {
        let vector: ShadowHashVector =
            serde_json::from_str(include_str!("../tests/fixtures/shadow-hash-vector.json"))
                .expect("shared hash vector is valid JSON");
        assert_eq!(vector.schema_version, "contextfish-shadow-hash-vector.v1");
        let snapshot = vector
            .snapshot
            .canonicalized()
            .expect("fixture is in canonical order");
        assert_eq!(
            Sha256::digest_serializable(&snapshot).expect("snapshot canonicalizes"),
            vector.expected_world_sha256
        );
        assert_eq!(
            shadow_policy_digest(&snapshot.policy_version).expect("policy canonicalizes"),
            vector.expected_policy_sha256
        );
        let compiled = compile_shadow_snapshot(snapshot).expect("fixture compiles");
        assert_eq!(
            compiled.pack.world.world_sha256,
            vector.expected_world_sha256
        );
        assert_eq!(
            compiled.pack.world.policy_sha256,
            vector.expected_policy_sha256
        );
    }

    #[test]
    fn optional_square_collision_is_explicit_and_deterministic() {
        let mut active_descriptor = descriptor("a.inspect");
        active_descriptor.approval_required = true;
        let mut lower = descriptor("z.inspect");
        lower.approval_required = true;
        lower.risk_class = "critical".to_owned();
        let compiled = compile_shadow_snapshot(snapshot(vec![active_descriptor, lower]))
            .expect("optional collision remains off-board");
        assert!(
            compiled
                .pack
                .position
                .pieces
                .contains_key(&PieceId::new("a.inspect").expect("test piece ID is valid"))
        );
        assert!(
            compiled
                .pack
                .position
                .candidates
                .contains_key(&CandidateId::new("z.inspect").expect("test candidate ID is valid"))
        );
        assert_eq!(compiled.pack.omissions.len(), 1);
        assert!(matches!(
            compiled.pack.omissions[0].reason,
            OmissionReason::Occupied { .. }
        ));
        let active_action_id = ActionId::new("a.inspect").expect("test action ID is valid");
        let offboard_action_id = ActionId::new("z.inspect").expect("test action ID is valid");
        let active_action = compiled
            .pack
            .position
            .actions
            .get(&active_action_id)
            .expect("active descriptor action exists");
        assert_eq!(
            active_action.source_piece_id.as_ref(),
            Some(&PieceId::new("a.inspect").expect("test piece ID is valid"))
        );
        assert!(active_action.effect.piece_changes.is_empty());
        let offboard_action = compiled
            .pack
            .position
            .actions
            .get(&offboard_action_id)
            .expect("off-board descriptor action exists");
        assert!(offboard_action.source_piece_id.is_none());
        assert!(offboard_action.effect.piece_changes.is_empty());
        assert!(
            compiled.pack.position.action_is_legal(active_action)
                && compiled.pack.position.action_is_legal(offboard_action)
        );
        let mut wrong_precondition = offboard_action.clone();
        wrong_precondition.precondition_sha256 = hash("wrong descriptor");
        assert!(!compiled.pack.position.action_is_legal(&wrong_precondition));

        let limits = crate::model::SearchLimits {
            max_nodes: 64,
            acquisition_horizon: 1,
            multipv: 2,
            ..crate::model::SearchLimits::default()
        };
        let request = crate::model::SearchRequest {
            mode: crate::model::SearchMode::Acquisition,
            limits,
            searchmoves: BTreeSet::from([active_action_id.clone(), offboard_action_id]),
        };
        let mut engine = crate::search::SearchEngine::default();
        let result = engine
            .search(
                &compiled.pack.position,
                &request,
                &crate::search::CancellationToken::new(),
            )
            .expect("both admitted and omitted descriptor actions are searchable");
        assert_eq!(result.lines.len(), 2);
        assert_eq!(
            result.lines[0].pv[0].action_id, active_action_id,
            "active high-priority descriptor keeps its metadata prior"
        );
        let mut observed_position = compiled.pack.position.clone();
        engine
            .apply_observation(
                &mut observed_position,
                &ActionId::new("z.inspect").expect("test action ID is valid"),
                0,
                crate::model::ObservationId::new("observation:z")
                    .expect("test observation ID is valid"),
                &hash("observed descriptor outcome"),
            )
            .expect("forecastless off-board observation records and replans without admission");
        assert_eq!(observed_position.evidence_epoch, 1);
        assert!(
            !observed_position
                .actions
                .contains_key(&ActionId::new("z.inspect").expect("test action ID is valid"))
        );
        assert!(
            observed_position
                .candidates
                .get(&CandidateId::new("z.inspect").expect("test candidate ID is valid"))
                .is_some_and(|candidate| candidate.action_ids.is_empty())
        );
        observed_position
            .validate_exact_identity()
            .expect("observation preserves exact position identity");
    }

    #[test]
    fn shadow_arrays_must_arrive_in_canonical_order() {
        let unsorted = snapshot(vec![descriptor("b.inspect"), descriptor("a.inspect")]);
        let error = compile_shadow_snapshot(unsorted).expect_err("unsorted input is ambiguous");
        assert!(matches!(error, CompilerError::NonCanonicalShadowOrder));

        let sorted = snapshot(vec![descriptor("a.inspect"), descriptor("b.inspect")]);
        let first_pack = compile_shadow_snapshot(sorted.clone())
            .expect("canonical input compiles")
            .pack;
        let second_pack = compile_shadow_snapshot(sorted)
            .expect("repeat compiles")
            .pack;
        assert_eq!(first_pack.pack_sha256, second_pack.pack_sha256);
        assert_eq!(
            first_pack.world.world_sha256,
            second_pack.world.world_sha256
        );
    }

    #[test]
    fn shadow_schema_rejects_tool_id_substitution() {
        let mut item = descriptor("inspect.model");
        item.action_id = "different.action".to_owned();
        let error = compile_shadow_snapshot(snapshot(vec![item]))
            .expect_err("durable action ID must equal tool ID");
        assert!(matches!(error, CompilerError::ActionToolIdMismatch));
    }

    #[test]
    fn pack_rejects_tampered_position_identity_even_with_new_pack_hash() {
        let mut pack = compile_shadow_snapshot(snapshot(vec![descriptor("inspect.model")]))
            .expect("fixture compiles")
            .pack;
        pack.position.signature = crate::identity::Signature64::new(7);
        pack.pack_sha256 = pack_digest(&pack).expect("outer digest recomputes");
        assert!(matches!(pack.validate(), Err(CompilerError::Model(_))));
    }

    #[test]
    fn pack_requires_complete_selection_explanations() {
        let mut pack = compile_shadow_snapshot(snapshot(vec![descriptor("inspect.model")]))
            .expect("fixture compiles")
            .pack;
        pack.selections.pop();
        pack.pack_sha256 = pack_digest(&pack).expect("outer digest recomputes");
        assert!(matches!(
            pack.validate(),
            Err(CompilerError::SelectionBijection)
        ));
    }

    #[test]
    fn pack_requires_complete_omission_explanations() {
        let mut pack = compile_shadow_snapshot(snapshot(vec![
            descriptor("a.inspect"),
            descriptor("z.inspect"),
        ]))
        .expect("collision fixture compiles")
        .pack;
        pack.omissions.clear();
        pack.pack_sha256 = pack_digest(&pack).expect("outer digest recomputes");
        assert!(matches!(
            pack.validate(),
            Err(CompilerError::OmissionBijection)
        ));
    }

    #[test]
    fn mandatory_collision_fails_instead_of_pruning() {
        let square = Square::new(Lane::G, Maturity::RAW);
        let error = compile(generic_input(vec![
            mandatory_candidate("safety.one", square),
            mandatory_candidate("safety.two", square),
        ]))
        .expect_err("mandatory collision is a compilation error");
        assert!(matches!(error, CompilerError::MandatoryCollision { .. }));
    }

    #[test]
    fn mandatory_overflow_is_checked_before_selection() {
        let candidates = (0..65)
            .map(|index| {
                mandatory_candidate(
                    &format!("safety.{index:03}"),
                    Square::new(Lane::G, Maturity::RAW),
                )
            })
            .collect();
        let error = compile(generic_input(candidates))
            .expect_err("more than 64 mandatory items cannot compile");
        assert!(matches!(error, CompilerError::MandatoryOverflow { .. }));
    }

    #[test]
    fn oversized_shadow_collection_is_rejected() {
        let descriptors = (0..=MAX_DESCRIPTORS)
            .map(|index| descriptor(&format!("tool.{index:04}")))
            .collect();
        let error = compile_shadow_snapshot(snapshot(descriptors))
            .expect_err("descriptor count is bounded");
        assert!(matches!(
            error,
            CompilerError::CollectionLimit("descriptors")
        ));
    }

    #[test]
    fn tracked_dirty_diff_changes_world_identity() {
        let repository = TestRepository::new();
        let clean = repository.capture();
        fs::write(repository.path.join("tracked.txt"), b"changed\n")
            .expect("change tracked fixture");
        let dirty = repository.capture();
        assert_ne!(clean.tracked_diff_sha256, dirty.tracked_diff_sha256);
        assert_ne!(clean.world_sha256, dirty.world_sha256);
        assert_eq!(clean.project_sha256, dirty.project_sha256);
    }

    #[test]
    fn ignored_and_secret_like_untracked_names_do_not_change_world() {
        let repository = TestRepository::new();
        let clean = repository.capture();
        fs::create_dir(repository.path.join("ignored")).expect("create ignored directory");
        fs::write(
            repository.path.join("ignored/body.txt"),
            b"ignored private body",
        )
        .expect("write ignored body");
        fs::write(repository.path.join(".env"), b"secret=value").expect("write secret-like body");
        let private = repository.capture();
        assert_eq!(
            clean.untracked_manifest_sha256,
            private.untracked_manifest_sha256
        );
        assert_eq!(clean.untracked_count, private.untracked_count);
        assert_eq!(clean.status_sha256, private.status_sha256);
        assert_eq!(clean.world_sha256, private.world_sha256);
    }

    #[test]
    fn untracked_manifest_binds_metadata_not_body() {
        let repository = TestRepository::new();
        fs::write(repository.path.join("notes.txt"), b"alpha").expect("write untracked body");
        let first = repository.capture();
        fs::write(repository.path.join("notes.txt"), b"bravo")
            .expect("change body with same length");
        let same_metadata = repository.capture();
        assert_eq!(
            first.untracked_manifest_sha256,
            same_metadata.untracked_manifest_sha256
        );
        fs::write(repository.path.join("notes.txt"), b"longer body")
            .expect("change untracked length");
        let changed_metadata = repository.capture();
        assert_ne!(
            first.untracked_manifest_sha256,
            changed_metadata.untracked_manifest_sha256
        );
    }

    #[cfg(unix)]
    #[test]
    fn untracked_symlink_target_is_never_followed() {
        use std::os::unix::fs::symlink;

        let repository = TestRepository::new();
        let target = repository.path.with_extension("outside-target");
        fs::write(&target, b"first").expect("write outside target");
        symlink(&target, repository.path.join("outside-link")).expect("create untracked symlink");
        let first = repository.capture();
        fs::write(&target, b"a much larger private body").expect("change outside target body");
        let second = repository.capture();
        assert_eq!(
            first.untracked_manifest_sha256,
            second.untracked_manifest_sha256
        );
        let _ = fs::remove_file(target);
    }

    #[cfg(unix)]
    #[test]
    fn bounded_command_kills_a_hung_child() {
        let mut command = Command::new("sleep");
        command.arg("5");
        let started = Instant::now();
        let error = run_bounded_command(command, 1_024, Duration::from_millis(20))
            .expect_err("hung child must time out");
        assert!(matches!(error, CompilerError::GitCommandTimeout));
        assert!(started.elapsed() < Duration::from_secs(1));
    }

    #[test]
    fn git_children_disable_lazy_fetch_and_terminal_prompts() {
        let mut command = Command::new("git");
        configure_git_environment(&mut command);
        let configured = command
            .get_envs()
            .filter_map(|(name, value)| {
                value.map(|value| {
                    (
                        name.to_string_lossy().into_owned(),
                        value.to_string_lossy().into_owned(),
                    )
                })
            })
            .collect::<BTreeMap<_, _>>();
        assert_eq!(
            configured.get("GIT_NO_LAZY_FETCH").map(String::as_str),
            Some("1")
        );
        assert_eq!(
            configured.get("GIT_TERMINAL_PROMPT").map(String::as_str),
            Some("0")
        );
    }

    #[test]
    fn project_identity_sorts_root_commits() {
        let mut roots = vec!["b".repeat(40), "a".repeat(40)];
        roots.sort();
        let first = project_digest(&roots).expect("roots are canonical");
        roots.reverse();
        roots.sort();
        let second = project_digest(&roots).expect("roots are canonical");
        assert_eq!(first, second);
    }
}
