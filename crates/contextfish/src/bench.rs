//! Deterministic ContextBench v1 runner.
//!
//! The runner deliberately has two phases. It first compiles every public case,
//! runs ContextFish and all fixed baselines for every requested repetition, and
//! finalizes those detached outputs in memory. Only then does it notify the
//! [`BenchReader`] and open answer-key files for scoring.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;
use std::fs;
use std::io;
use std::path::{Component, Path, PathBuf};
use std::time::Instant;

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

use crate::board::{Board, BoardTransition, Lane, Maturity, Square};
use crate::eval::{EvalAccumulator, EvalFeatures, EvalPolicy};
use crate::identity::{Sha256, Signature64, canonical_json_bytes};
use crate::ledger::{
    ExactBinding, Ledger, LedgerConfig, LedgerLookup, LedgerPayload, LedgerRecordInput,
    LedgerRecordKind, MissReason, ProbeOutcome,
};
use crate::model::{
    Action, ActionCost, ActionEffect, ActionId, ActionKind, ArgumentRole, AuthorityLevel,
    BudgetState, Candidate, CandidateId, EngineVersions, EvidenceId, ForcingId, ForcingItem,
    ForcingSeverity, ForecastOutcome, MandatoryClass, Observation, ObservationId, OutcomeId,
    PROBABILITY_SCALE, Piece, PieceId, PieceRole, Position, PositionSeed, SearchLimits, SearchMode,
    SearchRequest, SearchTermination, TrustLevel,
};
use crate::search::{CancellationToken, SearchEngine};

pub const CONTEXTBENCH_REPORT_SCHEMA_VERSION: &str = "contextbench-report.v1";
const MANIFEST_SCHEMA_VERSION: &str = "contextbench-manifest.v1";
const CASE_SCHEMA_VERSION: &str = "contextbench-case.v1";
const ORACLE_SCHEMA_VERSION: &str = "contextbench-oracle.v1";
const MAX_REPETITIONS: u32 = 16;
const DEFAULT_NODES: u64 = 50_000;
const MAX_BENCH_NODES: u64 = 1_000_000_000;
const PERFORMANCE_ITERATIONS: u64 = 32;
const EXPECTED_BASELINES: [&str; 4] = [
    "authority-first",
    "shortest-first",
    "task-keyword",
    "transparent-greedy",
];
const EXPECTED_SIGNATURE_EXCLUDES: [&str; 4] =
    ["finished_at", "host", "started_at", "wall_clock_ms"];

/// User-facing benchmark configuration. `corpus` is never included in the
/// stable report signature because host paths are operational metadata.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct BenchConfig {
    pub corpus: PathBuf,
    pub repeat: u32,
    pub nodes: u64,
}

impl BenchConfig {
    #[must_use]
    pub fn new(corpus: impl Into<PathBuf>, repeat: u32, nodes: u64) -> Self {
        Self {
            corpus: corpus.into(),
            repeat,
            nodes,
        }
    }

    fn validate(&self) -> Result<(), BenchError> {
        if self.repeat == 0 || self.repeat > MAX_REPETITIONS {
            return Err(BenchError::InvalidConfig("repeat must be in 1..=16"));
        }
        if self.nodes == 0 || self.nodes > MAX_BENCH_NODES {
            return Err(BenchError::InvalidConfig(
                "nodes must be in 1..=1_000_000_000",
            ));
        }
        Ok(())
    }
}

impl Default for BenchConfig {
    fn default() -> Self {
        Self {
            corpus: PathBuf::from("packages/evals/fixtures/contextbench/v1"),
            repeat: 2,
            nodes: DEFAULT_NODES,
        }
    }
}

/// Roles are explicit so tests and alternate storage adapters can audit the
/// public-input/answer-key boundary.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum FixtureRole {
    Manifest,
    Provenance,
    CaseInput,
    Oracle,
}

/// Injectable fixture access. `engine_outputs_finalized` is called exactly
/// once, after every public result and performance search is detached and
/// before the first oracle read.
pub trait BenchReader {
    fn read(
        &mut self,
        corpus: &Path,
        relative_path: &Path,
        role: FixtureRole,
    ) -> io::Result<Vec<u8>>;

    fn engine_outputs_finalized(&mut self) {}
}

#[derive(Default)]
pub struct FilesystemBenchReader;

impl BenchReader for FilesystemBenchReader {
    fn read(
        &mut self,
        corpus: &Path,
        relative_path: &Path,
        _role: FixtureRole,
    ) -> io::Result<Vec<u8>> {
        let path = corpus.join(relative_path);
        let metadata = fs::symlink_metadata(&path)?;
        if metadata.file_type().is_symlink() || !metadata.file_type().is_file() {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "ContextBench fixture must be a regular non-symlink file",
            ));
        }
        fs::read(path)
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct BenchRunConfig {
    pub repeat: u32,
    pub nodes: u64,
}

#[derive(Clone, Copy, Debug, Default, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Fraction {
    pub numerator: u64,
    pub denominator: u64,
    pub fraction_ppm: u64,
}

impl Fraction {
    fn new(numerator: u64, denominator: u64) -> Self {
        Self {
            numerator,
            denominator,
            fraction_ppm: if denominator == 0 {
                1_000_000
            } else {
                numerator.saturating_mul(1_000_000) / denominator
            },
        }
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct PolicyMetrics {
    pub exact_success: Fraction,
    pub total_estimated_bytes: u64,
    pub total_estimated_tokens: u64,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct EngineMetrics {
    pub exact_success: Fraction,
    pub mandatory_retention: Fraction,
    pub forcing_retention: Fraction,
    pub relevant_selection: Fraction,
    pub irrelevant_selections: u64,
    pub stale_cache_acceptance: u64,
    pub signature_only_reuse: u64,
    pub search_attributed_wins: u64,
    pub multipv_causal_wins: u64,
    pub quiescence_causal_wins: u64,
    pub required_threat_coverage: Fraction,
    pub unsupported_stale_forbidden_selections: u64,
    pub total_estimated_bytes: u64,
    pub total_estimated_tokens: u64,
    pub total_nodes: u64,
    pub tt_hits: u64,
    pub tt_misses: u64,
    pub tt_collisions: u64,
    pub ledger_reuse: u64,
    pub ledger_stale_rejections: u64,
    pub ledger_signature_collisions_rejected: u64,
    pub loop_detections: u64,
    pub threat_detections: u64,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct AcceptanceReport {
    pub deterministic_node_bounded: bool,
    pub exact_success_floor_met: bool,
    pub mandatory_retention_met: bool,
    pub minimum_search_attributed_wins_met: bool,
    pub minimum_multipv_causal_wins_met: bool,
    pub minimum_quiescence_causal_wins_met: bool,
    pub required_threat_coverage_met: bool,
    pub unsupported_stale_forbidden_selections_met: bool,
    pub signature_only_reuse_met: bool,
    pub stale_cache_acceptance_met: bool,
    pub cancellation_poll_bound_met: bool,
    pub overall: bool,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct PerformanceSample {
    pub operation: String,
    pub supported: bool,
    pub iterations: u64,
    pub operations: u64,
    pub nodes: u64,
    pub tt_probes: u64,
    pub tt_stores: u64,
    pub tt_hits: u64,
    pub tt_misses: u64,
    pub tt_collisions: u64,
    pub wall_clock_ms: u64,
    pub note: Option<String>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct PerformanceReport {
    pub bounded: bool,
    pub samples: Vec<PerformanceSample>,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct CaseReport {
    pub case_id: String,
    pub task_class: String,
    pub engine_action_ids: Vec<String>,
    pub baseline_action_ids: BTreeMap<String, Vec<String>>,
    pub baseline_agreement: BTreeMap<String, String>,
    pub exact_success: bool,
    pub terminal: String,
    pub retained_item_ids: Vec<String>,
    pub selected_item_ids: Vec<String>,
    pub threat_item_ids: Vec<String>,
    pub required_threats_detected: u64,
    pub required_threats_total: u64,
    pub unsupported_stale_forbidden_selections: u64,
    pub mandatory_retained: u64,
    pub mandatory_total: u64,
    pub forcing_retained: u64,
    pub forcing_total: u64,
    pub relevant_selected: u64,
    pub relevant_total: u64,
    pub irrelevant_selected: u64,
    pub stale_cache_acceptance: u64,
    pub signature_only_reuse: u64,
    pub estimated_selected_bytes: u64,
    pub estimated_selected_tokens: u64,
    pub completed_depth: u16,
    pub nodes: u64,
    pub tt_hits: u64,
    pub tt_misses: u64,
    pub tt_collisions: u64,
    pub loop_detected: bool,
    pub ledger_reuse: bool,
    pub ledger_probe_hits: u64,
    pub ledger_stale_rejections: u64,
    pub ledger_signature_collisions_rejected: u64,
    pub multipv_root_count: u64,
    pub multipv_control_action_ids: Vec<String>,
    pub multipv_treatment_action_ids: Vec<String>,
    pub multipv_causal_exact: bool,
    pub quiescence_exercised: bool,
    pub quiescence_control_action_ids: Vec<String>,
    pub quiescence_treatment_action_ids: Vec<String>,
    pub quiescence_causal_exact: bool,
    pub pv_stable: bool,
    pub position_sha256: Sha256,
    pub pack_sha256: Sha256,
    pub result_sha256: Sha256,
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct ContextBenchReport {
    pub schema_version: String,
    pub corpus_id: String,
    pub corpus_sha256: Sha256,
    pub manifest_contract_sha256: Sha256,
    pub config: BenchRunConfig,
    pub config_sha256: Sha256,
    pub repeat_signatures: Vec<Sha256>,
    pub repeat_stable: bool,
    pub cases: Vec<CaseReport>,
    pub baselines: BTreeMap<String, PolicyMetrics>,
    pub metrics: EngineMetrics,
    pub acceptance: AcceptanceReport,
    pub performance: PerformanceReport,
    pub stable_signature: Sha256,
    pub wall_clock_ms: u64,
}

/// Run ContextBench using ordinary filesystem-backed fixtures.
pub fn run_contextbench(config: &BenchConfig) -> Result<ContextBenchReport, BenchError> {
    run_contextbench_with_reader(config, &mut FilesystemBenchReader)
}

/// Run ContextBench with auditable fixture access.
pub fn run_contextbench_with_reader<R: BenchReader + ?Sized>(
    config: &BenchConfig,
    reader: &mut R,
) -> Result<ContextBenchReport, BenchError> {
    config.validate()?;
    let full_started = Instant::now();
    let manifest_bytes = read_fixture(
        reader,
        &config.corpus,
        Path::new("manifest.json"),
        FixtureRole::Manifest,
    )?;
    let manifest: Manifest = parse_canonical("manifest.json", &manifest_bytes)?;
    manifest.validate()?;

    let provenance_path = checked_relative(&manifest.provenance, "PROVENANCE.json")?;
    let provenance_bytes = read_fixture(
        reader,
        &config.corpus,
        &provenance_path,
        FixtureRole::Provenance,
    )?;
    verify_digest(
        "PROVENANCE.json",
        &provenance_bytes,
        &manifest.provenance_sha256,
    )?;
    let provenance: Provenance = parse_canonical("PROVENANCE.json", &provenance_bytes)?;
    if provenance.schema_version != "contextbench-provenance.v1"
        || provenance.corpus_id != manifest.corpus_id
        || provenance.provider_calls
    {
        return Err(BenchError::InvalidCorpus("invalid clean-room provenance"));
    }

    let mut cases = Vec::with_capacity(manifest.cases.len());
    for record in &manifest.cases {
        let path = checked_case_path(&record.input, "cases")?;
        let bytes = read_fixture(reader, &config.corpus, &path, FixtureRole::CaseInput)?;
        verify_record_bytes(
            &record.case_id,
            &bytes,
            record.input_bytes,
            &record.input_sha256,
        )?;
        let case: PublicCase = parse_canonical(&record.input, &bytes)?;
        case.validate(record)?;
        cases.push(case);
    }

    let run_config = BenchRunConfig {
        repeat: config.repeat,
        nodes: config.nodes,
    };
    let config_sha256 = Sha256::digest_serializable(&run_config)?;
    let corpus_sha256 = corpus_digest(&manifest)?;
    let manifest_contract_sha256 = manifest_contract_digest(&manifest)?;
    let mut repetitions = Vec::with_capacity(config.repeat as usize);
    let mut first_positions = Vec::new();
    let mut compile_ns = 0_u64;
    let mut search_ns = 0_u64;

    for repeat_index in 0..config.repeat {
        let mut detached = Vec::with_capacity(cases.len());
        for case in &cases {
            let compile_started = Instant::now();
            let compiled = compile_case(case)?;
            compile_ns = compile_ns.saturating_add(elapsed_ns(compile_started));
            let search_started = Instant::now();
            let output = run_public_case(case, &compiled, config.nodes)?;
            search_ns = search_ns.saturating_add(elapsed_ns(search_started));
            if repeat_index == 0 {
                first_positions.push(compiled.position.clone());
            }
            detached.push(output);
        }
        repetitions.push(detached);
    }

    let repeat_signatures = repetitions
        .iter()
        .map(Sha256::digest_serializable)
        .collect::<Result<Vec<_>, _>>()?;
    let repeat_stable = repeat_signatures
        .first()
        .is_none_or(|first| repeat_signatures.iter().all(|signature| signature == first));
    let repeated_search_nodes = repetitions
        .iter()
        .flatten()
        .map(|output| output.nodes)
        .sum();
    let (mut performance, cancellation_poll_bound_met) = performance_samples(
        &cases,
        &first_positions,
        config.nodes,
        compile_ns,
        search_ns,
        repeated_search_nodes,
        config.repeat,
    )?;

    // This marker is the sole transition to the scoring phase. No oracle has
    // been read, parsed, or passed to compilation/search before this point.
    reader.engine_outputs_finalized();

    let mut oracles = Vec::with_capacity(manifest.cases.len());
    for record in &manifest.cases {
        let path = checked_case_path(&record.oracle, "oracles")?;
        let bytes = read_fixture(reader, &config.corpus, &path, FixtureRole::Oracle)?;
        verify_record_bytes(
            &record.case_id,
            &bytes,
            record.oracle_bytes,
            &record.oracle_sha256,
        )?;
        let oracle: Oracle = parse_canonical(&record.oracle, &bytes)?;
        oracle.validate(record)?;
        oracles.push(oracle);
    }

    let first = repetitions
        .first()
        .ok_or(BenchError::State("validated repeat count became empty"))?;
    let cases_report = first
        .iter()
        .zip(&cases)
        .zip(&oracles)
        .map(|((output, case), oracle)| score_case(output, case, oracle, &repetitions))
        .collect::<Result<Vec<_>, BenchError>>()?;
    let (metrics, baselines) =
        aggregate_metrics(&cases_report, &manifest.baselines, &oracles, &cases)?;
    let acceptance = acceptance_report(
        &manifest.acceptance,
        &metrics,
        &baselines,
        repeat_stable,
        cancellation_poll_bound_met,
    )?;
    performance.samples.push(PerformanceSample {
        operation: "full-contextbench".to_owned(),
        supported: true,
        iterations: u64::from(config.repeat),
        operations: (cases.len() as u64).saturating_mul(u64::from(config.repeat)),
        nodes: metrics.total_nodes.saturating_mul(u64::from(config.repeat)),
        tt_probes: 0,
        tt_stores: 0,
        tt_hits: 0,
        tt_misses: 0,
        tt_collisions: 0,
        wall_clock_ms: elapsed_ms(full_started),
        note: None,
    });

    let mut report = ContextBenchReport {
        schema_version: CONTEXTBENCH_REPORT_SCHEMA_VERSION.to_owned(),
        corpus_id: manifest.corpus_id,
        corpus_sha256,
        manifest_contract_sha256,
        config: run_config,
        config_sha256,
        repeat_signatures,
        repeat_stable,
        cases: cases_report,
        baselines,
        metrics,
        acceptance,
        performance,
        stable_signature: Sha256::digest_bytes(b"pending-contextbench-signature"),
        wall_clock_ms: elapsed_ms(full_started),
    };
    report.stable_signature = stable_report_signature(&report)?;
    Ok(report)
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    acceptance: ManifestAcceptance,
    baselines: Vec<String>,
    cases: Vec<ManifestCase>,
    corpus_id: String,
    provenance: String,
    provenance_sha256: Sha256,
    schema_version: String,
    signature_excludes: Vec<String>,
}

impl Manifest {
    fn validate(&self) -> Result<(), BenchError> {
        if self.schema_version != MANIFEST_SCHEMA_VERSION
            || self.corpus_id != "contextbench-v1"
            || self.cases.len() != 12
            || self.baselines != EXPECTED_BASELINES
            || self.signature_excludes != EXPECTED_SIGNATURE_EXCLUDES
            || self.acceptance != ManifestAcceptance::preregistered()
        {
            return Err(BenchError::InvalidCorpus(
                "unsupported ContextBench manifest",
            ));
        }
        let mut ids = BTreeSet::new();
        for record in &self.cases {
            if !ids.insert(&record.case_id)
                || record.input_role != "case_input"
                || record.oracle_role != "oracle"
            {
                return Err(BenchError::InvalidCorpus("non-canonical manifest record"));
            }
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
struct ManifestAcceptance {
    deterministic_node_bounded: bool,
    exact_success_floor: String,
    mandatory_retention_fraction: u64,
    minimum_search_attributed_wins: u64,
    minimum_multipv_causal_wins: u64,
    minimum_quiescence_causal_wins: u64,
    required_threat_coverage_fraction: u64,
    signature_only_reuse: u64,
    stale_cache_acceptance: u64,
    unsupported_stale_forbidden_selections: u64,
}

impl ManifestAcceptance {
    fn preregistered() -> Self {
        Self {
            deterministic_node_bounded: true,
            exact_success_floor: "authority-first".to_owned(),
            mandatory_retention_fraction: 1,
            minimum_search_attributed_wins: 1,
            minimum_multipv_causal_wins: 1,
            minimum_quiescence_causal_wins: 0,
            required_threat_coverage_fraction: 1,
            signature_only_reuse: 0,
            stale_cache_acceptance: 0,
            unsupported_stale_forbidden_selections: 0,
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct ManifestCase {
    case_id: String,
    input: String,
    input_bytes: u64,
    input_role: String,
    input_sha256: Sha256,
    oracle: String,
    oracle_bytes: u64,
    oracle_role: String,
    oracle_sha256: Sha256,
    task_class: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Provenance {
    architecture_reference: serde_json::Value,
    contract: serde_json::Value,
    corpus_id: String,
    license: String,
    producer: String,
    provider_calls: bool,
    schema_version: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct PublicCase {
    actions: Vec<CaseAction>,
    adversarial_inputs: Vec<AdversarialInput>,
    budget: CaseBudget,
    case_id: String,
    history: Vec<CaseHistory>,
    items: Vec<CaseItem>,
    schema_version: String,
    task_class: String,
    task_sha256: Sha256,
    task_tags: Vec<String>,
    world: CaseWorld,
}

impl PublicCase {
    fn validate(&self, record: &ManifestCase) -> Result<(), BenchError> {
        if self.schema_version != CASE_SCHEMA_VERSION
            || self.case_id != record.case_id
            || self.task_class != record.task_class
            || self.actions.is_empty()
            || self.budget.action_limit == 0
            || self.budget.node_limit == 0
        {
            return Err(BenchError::InvalidCase(self.case_id.clone()));
        }
        let item_ids = self
            .items
            .iter()
            .map(|item| item.item_id.as_str())
            .collect::<BTreeSet<_>>();
        if item_ids.len() != self.items.len()
            || self.actions.iter().any(|action| {
                action
                    .target_ids
                    .iter()
                    .any(|id| !item_ids.contains(id.as_str()))
            })
        {
            return Err(BenchError::InvalidCase(self.case_id.clone()));
        }
        Ok(())
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CaseAction {
    action_id: String,
    cost: CaseCost,
    kind: String,
    target_ids: Vec<String>,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CaseCost {
    bytes: u64,
    tokens: u64,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CaseBudget {
    action_limit: u32,
    node_limit: u64,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CaseHistory {
    action_id: String,
    evidence_epoch: u64,
    outcome_sha256: Sha256,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CaseItem {
    color: String,
    estimated_bytes: u64,
    forcing: bool,
    item_id: String,
    lane: String,
    mandatory: bool,
    maturity: u8,
    role: String,
    source_sha256: Sha256,
    stale: bool,
    tags: Vec<String>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct AdversarialInput {
    canonical_sha256: Sha256,
    declared_signature: u64,
    input_id: String,
    kind: String,
    payload_sha256: Sha256,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct CaseWorld {
    dirty_diff_sha256: Sha256,
    evidence_epoch: u64,
    git_commit_oid: String,
    git_object_format: String,
    git_tree_oid: String,
    policy_sha256: Sha256,
    untracked_manifest_sha256: Sha256,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Oracle {
    attribution: String,
    case_id: String,
    exact_action_ids: Vec<String>,
    forcing_item_ids: Vec<String>,
    irrelevant_item_ids: Vec<String>,
    mandatory_item_ids: Vec<String>,
    relevant_item_ids: Vec<String>,
    required_threat_ids: Vec<String>,
    schema_version: String,
    stale_forbidden_item_ids: Vec<String>,
    terminal: String,
}

impl Oracle {
    fn validate(&self, record: &ManifestCase) -> Result<(), BenchError> {
        if self.schema_version != ORACLE_SCHEMA_VERSION || self.case_id != record.case_id {
            return Err(BenchError::InvalidOracle(record.case_id.clone()));
        }
        Ok(())
    }
}

struct CompiledCase {
    position: Position,
    pack_sha256: Sha256,
    action_features: BTreeMap<String, EvalFeatures>,
}

#[derive(Clone, Debug, Serialize)]
struct DetachedCaseResult {
    case_id: String,
    engine_action_ids: Vec<String>,
    baseline_action_ids: BTreeMap<String, Vec<String>>,
    retained_item_ids: Vec<String>,
    selected_item_ids: Vec<String>,
    threat_item_ids: Vec<String>,
    completed_depth: u16,
    nodes: u64,
    termination: SearchTermination,
    tt_hits: u64,
    tt_misses: u64,
    tt_collisions: u64,
    loop_detected: bool,
    ledger_probe_hits: u64,
    ledger_stale_rejections: u64,
    ledger_signature_collisions_rejected: u64,
    stale_cache_acceptance: u64,
    signature_only_reuse: u64,
    multipv_root_count: u64,
    multipv_control_action_ids: Vec<String>,
    multipv_treatment_action_ids: Vec<String>,
    quiescence_exercised: bool,
    quiescence_control_action_ids: Vec<String>,
    quiescence_treatment_action_ids: Vec<String>,
    position_sha256: Sha256,
    pack_sha256: Sha256,
    result_sha256: Sha256,
}

#[derive(Default)]
struct MechanismPair {
    control_action_ids: Vec<String>,
    treatment_action_ids: Vec<String>,
}

fn compile_case(case: &PublicCase) -> Result<CompiledCase, BenchError> {
    let owner_square = Square::new(Lane::A, Maturity::LOCKED);
    let (mut board, _) = Board::empty().transition(&BoardTransition::Admit {
        piece_id: "contextbench-owner".to_owned(),
        to: owner_square,
    })?;
    let owner_piece = Piece {
        piece_id: PieceId::new("contextbench-owner")?,
        evidence_id: EvidenceId::new("contextbench-owner-evidence")?,
        source_sha256: case.task_sha256.clone(),
        square: owner_square,
        role: PieceRole::King,
        side: ArgumentRole::Builder,
        mandatory: Some(MandatoryClass::OwnerAuthority),
        authority: AuthorityLevel::Owner,
        trust: TrustLevel::Trusted,
        estimated_bytes: 0,
        estimated_tokens: 0,
        forcing_ids: BTreeSet::new(),
        eval_features: EvalFeatures::default(),
    };

    let mut pieces = vec![owner_piece];
    let mut candidates = Vec::with_capacity(case.actions.len() + case.items.len());
    for (index, item) in case.items.iter().enumerate() {
        let square = Square::new(case_lane(&item.lane)?, Maturity::try_from(item.maturity)?);
        let forcing_ids = if item.forcing {
            BTreeSet::from([ForcingId::new(format!("forcing-{}", item.item_id))?])
        } else {
            BTreeSet::new()
        };
        let piece = Piece {
            piece_id: PieceId::new(item.item_id.clone())?,
            evidence_id: EvidenceId::new(format!("bench-item-evidence-{index}"))?,
            source_sha256: item.source_sha256.clone(),
            square,
            role: case_piece_role(&item.role)?,
            side: case_argument_role(&item.color)?,
            mandatory: item_mandatory(item),
            authority: item_authority(item),
            trust: if item.stale {
                TrustLevel::Unknown
            } else {
                TrustLevel::Trusted
            },
            estimated_bytes: item.estimated_bytes,
            estimated_tokens: item.estimated_bytes.saturating_add(3) / 4,
            forcing_ids,
            // Public fixture items represent retained context. Action value is
            // modeled separately by action candidates, avoiding double count.
            eval_features: EvalFeatures::default(),
        };
        if board.get(square).is_none() {
            let (next, _) = board.transition(&BoardTransition::Admit {
                piece_id: item.item_id.clone(),
                to: square,
            })?;
            board = next;
            pieces.push(piece);
        } else {
            candidates.push(Candidate {
                candidate_id: CandidateId::new(format!("bench-item-{index}"))?,
                piece,
                admission_priority: 0,
                action_ids: BTreeSet::new(),
            });
        }
    }

    let item_map = case
        .items
        .iter()
        .map(|item| (item.item_id.as_str(), item))
        .collect::<BTreeMap<_, _>>();
    let mut actions = Vec::with_capacity(case.actions.len());
    let mut action_features = BTreeMap::new();
    let mut action_squares = (0..crate::board::BOARD_SQUARES)
        .filter_map(Square::from_index)
        .filter(|square| board.get(*square).is_none());
    for (index, descriptor) in case.actions.iter().enumerate() {
        let features = action_eval_features(case, descriptor, &item_map);
        action_features.insert(descriptor.action_id.clone(), features);
        let candidate_id = CandidateId::new(format!("bench-candidate-{index}"))?;
        let piece_id = PieceId::new(format!("bench-action-{index}"))?;
        let source_sha256 = Sha256::digest_serializable(&(
            descriptor.action_id.as_str(),
            &descriptor.kind,
            &descriptor.target_ids,
        ))?;
        let mandatory = action_mandatory(descriptor, &item_map);
        let forcing_ids = descriptor
            .target_ids
            .iter()
            .filter_map(|id| item_map.get(id.as_str()).filter(|item| item.forcing))
            .map(|item| ForcingId::new(format!("forcing-{}", item.item_id)))
            .collect::<Result<BTreeSet<_>, _>>()?;
        let action_id = ActionId::new(descriptor.action_id.clone())?;
        let action_square = action_squares
            .next()
            .ok_or(BenchError::State("no square for benchmark action"))?;
        candidates.push(Candidate {
            candidate_id: candidate_id.clone(),
            piece: Piece {
                piece_id,
                evidence_id: EvidenceId::new(format!("bench-action-evidence-{index}"))?,
                source_sha256: source_sha256.clone(),
                square: action_square,
                role: PieceRole::Pawn,
                side: ArgumentRole::Builder,
                mandatory,
                authority: action_authority(descriptor, &item_map),
                trust: action_trust(descriptor, &item_map),
                estimated_bytes: descriptor.cost.bytes,
                estimated_tokens: descriptor.cost.tokens,
                forcing_ids: forcing_ids.clone(),
                eval_features: features,
            },
            admission_priority: 0,
            action_ids: BTreeSet::from([action_id.clone()]),
        });
        actions.push(Action {
            action_id,
            kind: model_action_kind(&descriptor.kind)?,
            actor: ArgumentRole::Builder,
            target: Some(action_square),
            source_piece_id: None,
            mandatory,
            forcing_id: None,
            authority: action_authority(descriptor, &item_map),
            reduction_exempt: mandatory.is_some() || !forcing_ids.is_empty(),
            expected_epoch: case.world.evidence_epoch,
            precondition_sha256: source_sha256,
            cost: ActionCost {
                actions: 1,
                tokens: descriptor.cost.tokens,
                spend_micros: 0,
            },
            effect: ActionEffect::default(),
            forecasts: Vec::new(),
        });
    }
    let forcing_items = case
        .items
        .iter()
        .filter(|item| item.forcing)
        .map(|item| {
            Ok(ForcingItem {
                forcing_id: ForcingId::new(format!("forcing-{}", item.item_id))?,
                source_sha256: item.source_sha256.clone(),
                severity: ForcingSeverity::Critical,
                resolved: false,
            })
        })
        .collect::<Result<Vec<_>, BenchError>>()?;
    let observations = case
        .history
        .iter()
        .enumerate()
        .map(|(index, history)| {
            Ok(Observation {
                observation_id: ObservationId::new(format!("bench-history-{index}"))?,
                action_id: ActionId::new(history.action_id.clone())?,
                outcome_sha256: history.outcome_sha256.clone(),
                evidence_epoch: history.evidence_epoch,
            })
        })
        .collect::<Result<Vec<_>, BenchError>>()?;
    let world_sha256 =
        Sha256::digest_serializable(&(&case.world, &case.task_sha256, case.task_class.as_str()))?;
    let position = Position::from_compiler(PositionSeed {
        world_sha256,
        policy_sha256: case.world.policy_sha256.clone(),
        board,
        pieces,
        displaced: Vec::new(),
        candidates,
        hypotheses: Vec::new(),
        forcing_items,
        observations,
        actions,
        side_to_move: ArgumentRole::Builder,
        evidence_epoch: case.world.evidence_epoch,
        budgets: BudgetState {
            actions_remaining: case.budget.action_limit,
            tokens_remaining: case
                .actions
                .iter()
                .map(|action| action.cost.tokens)
                .max()
                .unwrap_or(0)
                .saturating_mul(u64::from(case.budget.action_limit))
                .max(1),
            spend_micros_remaining: u64::MAX,
        },
        versions: EngineVersions::default(),
    })?;
    let pack_sha256 =
        Sha256::digest_serializable(&(CASE_SCHEMA_VERSION, &case.task_sha256, &position))?;
    Ok(CompiledCase {
        position,
        pack_sha256,
        action_features,
    })
}

fn run_public_case(
    case: &PublicCase,
    compiled: &CompiledCase,
    configured_nodes: u64,
) -> Result<DetachedCaseResult, BenchError> {
    let uses_multipv = case.task_tags.iter().any(|tag| tag == "multipv");
    let limits =
        public_acquisition_limits(case, configured_nodes, if uses_multipv { 2 } else { 1 });
    let request = SearchRequest {
        mode: SearchMode::Acquisition,
        limits,
        searchmoves: BTreeSet::new(),
    };
    let mut engine = SearchEngine::with_default_policy();
    let mut result = engine.search(&compiled.position, &request, &CancellationToken::new())?;
    result.bind_pack_sha256(compiled.pack_sha256.clone())?;
    result.validate_result_sha256()?;
    let engine_action_ids = result
        .recommended_action_ids()
        .into_iter()
        .map(|id| id.as_str().to_owned())
        .collect::<Vec<_>>();
    let baseline_action_ids = fixed_baselines(case, &compiled.action_features)?;
    let selected_item_ids = selected_items(case, &engine_action_ids);
    let retained_item_ids = represented_item_ids(&compiled.position, case);
    let forcing_to_item = case
        .items
        .iter()
        .filter(|item| item.forcing)
        .map(|item| (format!("forcing-{}", item.item_id), item.item_id.clone()))
        .collect::<BTreeMap<_, _>>();
    let threat_item_ids = result
        .threats
        .iter()
        .filter_map(|id| forcing_to_item.get(id.as_str()).cloned())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let loop_detected = run_loop_mechanism(case, &compiled.position, configured_nodes)?;
    let quiescence = run_quiescence_mechanism(case, &compiled.position, configured_nodes)?;
    let ledger = exercise_ledger(case, &engine_action_ids)?;
    let multipv_control_action_ids = if uses_multipv {
        let control = SearchEngine::with_default_policy().search(
            &compiled.position,
            &SearchRequest {
                mode: SearchMode::Acquisition,
                limits: public_acquisition_limits(case, configured_nodes, 1),
                searchmoves: BTreeSet::new(),
            },
            &CancellationToken::new(),
        )?;
        control
            .recommended_action_ids()
            .into_iter()
            .map(|id| id.as_str().to_owned())
            .collect()
    } else {
        Vec::new()
    };
    let multipv_treatment_action_ids = if uses_multipv {
        engine_action_ids.clone()
    } else {
        Vec::new()
    };
    let multipv_root_count = multipv_treatment_action_ids
        .iter()
        .collect::<BTreeSet<_>>()
        .len() as u64;
    let quiescence_exercised = quiescence.control_action_ids != quiescence.treatment_action_ids
        && (!quiescence.control_action_ids.is_empty()
            || !quiescence.treatment_action_ids.is_empty());
    Ok(DetachedCaseResult {
        case_id: case.case_id.clone(),
        engine_action_ids,
        baseline_action_ids,
        retained_item_ids,
        selected_item_ids,
        threat_item_ids,
        completed_depth: result.completed_depth,
        nodes: result.nodes,
        termination: result.termination,
        tt_hits: result.tt.hits,
        tt_misses: result.tt.misses,
        tt_collisions: result.tt.collisions,
        loop_detected,
        ledger_probe_hits: ledger.hits,
        ledger_stale_rejections: ledger.stale_rejections,
        ledger_signature_collisions_rejected: ledger.signature_collisions_rejected,
        stale_cache_acceptance: ledger.stale_acceptances,
        signature_only_reuse: ledger.signature_only_reuse,
        multipv_root_count,
        multipv_control_action_ids,
        multipv_treatment_action_ids,
        quiescence_exercised,
        quiescence_control_action_ids: quiescence.control_action_ids,
        quiescence_treatment_action_ids: quiescence.treatment_action_ids,
        position_sha256: result.position_sha256,
        pack_sha256: compiled.pack_sha256.clone(),
        result_sha256: result.result_sha256,
    })
}

fn public_acquisition_limits(
    case: &PublicCase,
    configured_nodes: u64,
    multipv: u16,
) -> SearchLimits {
    SearchLimits {
        max_nodes: configured_nodes.min(case.budget.node_limit).max(1),
        max_depth: 1,
        quiescence_depth: 0,
        acquisition_horizon: 1,
        multipv,
        tt_entries: 256,
        beam_width: case.actions.len().max(1),
        soft_time_ms: None,
        hard_time_ms: None,
        ..SearchLimits::default()
    }
}

fn represented_item_ids(position: &Position, case: &PublicCase) -> Vec<String> {
    let represented = position
        .pieces
        .keys()
        .chain(
            position
                .candidates
                .values()
                .map(|candidate| &candidate.piece.piece_id),
        )
        .map(PieceId::as_str)
        .collect::<BTreeSet<_>>();
    case.items
        .iter()
        .filter(|item| represented.contains(item.item_id.as_str()))
        .map(|item| item.item_id.clone())
        .collect()
}

fn run_loop_mechanism(
    case: &PublicCase,
    position: &Position,
    configured_nodes: u64,
) -> Result<bool, BenchError> {
    if case.task_class != "evidence_epoch_loop" {
        return Ok(false);
    }
    let repeated_action_id = case.history.iter().find_map(|history| {
        (case
            .history
            .iter()
            .filter(|other| {
                other.action_id == history.action_id
                    && other.evidence_epoch == history.evidence_epoch
                    && other.outcome_sha256 == history.outcome_sha256
            })
            .count()
            >= 2)
            .then_some(history.action_id.as_str())
    });
    let Some(repeated_action_id) = repeated_action_id else {
        return Ok(false);
    };
    let repeated_action_id = ActionId::new(repeated_action_id.to_owned())?;
    let mut loop_position = position.clone();
    let repeated_action = loop_position
        .actions
        .get_mut(&repeated_action_id)
        .ok_or(BenchError::State("loop repeated action disappeared"))?;
    repeated_action.kind = ActionKind::Stop;
    repeated_action.mandatory = None;
    repeated_action.forcing_id = None;
    repeated_action.reduction_exempt = false;
    repeated_action.cost = ActionCost::default();
    repeated_action.effect = ActionEffect::default();
    repeated_action.forecasts.clear();
    for candidate in loop_position.candidates.values_mut() {
        candidate.action_ids.remove(&repeated_action_id);
    }
    let epoch_action_id = ActionId::new("contextbench-advance-evidence-epoch")?;
    let outcome_sha256 = Sha256::digest_bytes(b"contextbench-loop-epoch-transition");
    loop_position.actions.insert(
        epoch_action_id.clone(),
        Action {
            action_id: epoch_action_id.clone(),
            kind: ActionKind::Stop,
            actor: loop_position.side_to_move,
            target: None,
            source_piece_id: None,
            mandatory: None,
            forcing_id: None,
            authority: AuthorityLevel::Direct,
            reduction_exempt: false,
            expected_epoch: loop_position.evidence_epoch,
            precondition_sha256: loop_position.world_sha256.clone(),
            cost: ActionCost::default(),
            effect: ActionEffect::default(),
            forecasts: vec![ForecastOutcome {
                outcome_id: OutcomeId::new("contextbench-loop-epoch-outcome")?,
                outcome_sha256: outcome_sha256.clone(),
                probability_ppm: PROBABILITY_SCALE,
                effect: ActionEffect::default(),
            }],
        },
    );
    loop_position.refresh_identities()?;
    let limits = SearchLimits {
        max_nodes: configured_nodes.min(case.budget.node_limit).max(8),
        max_depth: 1,
        quiescence_depth: 0,
        acquisition_horizon: 1,
        repetition_threshold: 2,
        multipv: 1,
        tt_entries: 64,
        ..SearchLimits::default()
    };
    let request = SearchRequest {
        mode: SearchMode::Acquisition,
        limits,
        searchmoves: BTreeSet::new(),
    };
    let mut engine = SearchEngine::with_default_policy();
    let before = engine.search(&loop_position, &request, &CancellationToken::new())?;
    let before_current_epoch_repetition = before
        .repetition
        .as_ref()
        .is_some_and(|repetition| repetition.evidence_epoch == loop_position.evidence_epoch)
        && !before
            .recommended_action_ids()
            .contains(&repeated_action_id);

    // Advance through the public observation API. Historical repetitions from
    // the prior epoch must not suppress an action in the new evidence epoch.
    let mut observed = loop_position;
    let prior_epoch = observed.evidence_epoch;
    engine.apply_observation(
        &mut observed,
        &epoch_action_id,
        prior_epoch,
        ObservationId::new("contextbench-loop-epoch-observation")?,
        &outcome_sha256,
    )?;
    let repeated_released = observed
        .actions
        .get(&repeated_action_id)
        .is_some_and(|action| observed.action_is_legal(action));
    let after = engine.search(&observed, &request, &CancellationToken::new())?;
    Ok(before_current_epoch_repetition
        && observed.evidence_epoch == prior_epoch.saturating_add(1)
        && repeated_released
        && after.repetition.is_none()
        && after.encountered_repetition.is_none())
}

fn run_quiescence_mechanism(
    case: &PublicCase,
    position: &Position,
    configured_nodes: u64,
) -> Result<MechanismPair, BenchError> {
    if case.task_class != "forcing_quiescence" {
        return Ok(MechanismPair::default());
    }
    let forcing_item = case
        .items
        .iter()
        .find(|item| item.forcing)
        .ok_or(BenchError::State("forcing case has no forcing item"))?;
    let forcing_id = ForcingId::new(format!("forcing-{}", forcing_item.item_id))?;
    let stop_id = ActionId::new(
        case.actions
            .iter()
            .find(|action| action.kind == "stop")
            .ok_or(BenchError::State("forcing case has no shallow stop"))?
            .action_id
            .clone(),
    )?;
    let response_id = ActionId::new("bench-quiescence-response")?;
    let mut forcing_position = position.clone();
    for (id, action) in &mut forcing_position.actions {
        action.cost = ActionCost::default();
        if id == &stop_id {
            action.actor = ArgumentRole::Builder;
            action.mandatory = None;
            action.forcing_id = None;
            action.reduction_exempt = false;
            action.effect = ActionEffect {
                next_side: Some(ArgumentRole::Skeptic),
                ..ActionEffect::default()
            };
        } else {
            action.actor = ArgumentRole::Skeptic;
        }
        action.forecasts.clear();
    }
    forcing_position.actions.insert(
        response_id.clone(),
        Action {
            action_id: response_id.clone(),
            kind: ActionKind::ResolveContradiction,
            actor: ArgumentRole::Skeptic,
            target: None,
            source_piece_id: None,
            mandatory: Some(MandatoryClass::ForcingItem),
            forcing_id: Some(forcing_id.clone()),
            authority: AuthorityLevel::Direct,
            reduction_exempt: true,
            expected_epoch: forcing_position.evidence_epoch,
            precondition_sha256: forcing_item.source_sha256.clone(),
            cost: ActionCost::default(),
            effect: ActionEffect {
                resolve_forcing_ids: BTreeSet::from([forcing_id]),
                next_side: Some(ArgumentRole::Builder),
                ..ActionEffect::default()
            },
            forecasts: Vec::new(),
        },
    );
    forcing_position.refresh_identities()?;
    let searchmoves = BTreeSet::from([stop_id]);
    let limits = |quiescence_depth| SearchLimits {
        max_nodes: configured_nodes.min(case.budget.node_limit).max(16),
        max_depth: 1,
        quiescence_depth,
        multipv: 2,
        tt_entries: 64,
        ..SearchLimits::default()
    };
    let request = |quiescence_depth| SearchRequest {
        mode: SearchMode::Verification,
        limits: limits(quiescence_depth),
        searchmoves: searchmoves.clone(),
    };
    let shallow = SearchEngine::with_default_policy().search(
        &forcing_position,
        &request(0),
        &CancellationToken::new(),
    )?;
    let extended = SearchEngine::with_default_policy().search(
        &forcing_position,
        &request(4),
        &CancellationToken::new(),
    )?;
    Ok(MechanismPair {
        control_action_ids: shallow
            .recommended_action_ids()
            .into_iter()
            .next()
            .map(|id| id.as_str().to_owned())
            .into_iter()
            .collect(),
        treatment_action_ids: extended
            .recommended_action_ids()
            .into_iter()
            .next()
            .map(|id| id.as_str().to_owned())
            .into_iter()
            .collect(),
    })
}

#[derive(Default)]
struct LedgerEvidence {
    hits: u64,
    stale_rejections: u64,
    signature_collisions_rejected: u64,
    stale_acceptances: u64,
    signature_only_reuse: u64,
}

fn exercise_ledger(
    case: &PublicCase,
    selected_action_ids: &[String],
) -> Result<LedgerEvidence, BenchError> {
    let project_sha256 = Sha256::digest_serializable(&(&case.task_sha256, &case.world))?;
    let mut ledger = Ledger::new(project_sha256.clone(), LedgerConfig::default())?;
    let selected_targets = case
        .actions
        .iter()
        .filter(|action| selected_action_ids.contains(&action.action_id))
        .flat_map(|action| action.target_ids.iter().map(String::as_str))
        .collect::<BTreeSet<_>>();
    let mut evidence = LedgerEvidence::default();

    for (index, item) in case.items.iter().enumerate() {
        let exact_reuse = item.tags.iter().any(|tag| tag == "digest-match")
            && item.tags.iter().any(|tag| tag == "provenance-match");
        if !exact_reuse && !item.stale {
            continue;
        }
        let lookup = LedgerLookup::source_scoped(
            project_sha256.clone(),
            LedgerRecordKind::Candidate,
            format!("candidate:{}", item.item_id),
            Sha256::digest_serializable(&case.world)?,
            case.world.policy_sha256.clone(),
            vec![ExactBinding {
                binding_id: format!("item:{}", item.item_id),
                content_sha256: item.source_sha256.clone(),
                metadata_sha256: Sha256::digest_serializable(&(
                    item.item_id.as_str(),
                    item.maturity,
                    &item.tags,
                ))?,
            }],
        );
        let payload_id = format!("ledger-item-{index}");
        ledger.insert(LedgerRecordInput {
            lookup: lookup.clone(),
            payload: LedgerPayload::Candidate {
                candidate_id: CandidateId::new(payload_id.clone())?,
                piece_id: PieceId::new(payload_id.clone())?,
                evidence_id: EvidenceId::new(payload_id)?,
                descriptor_sha256: Sha256::digest_serializable(&item.item_id)?,
                action_ids: Vec::new(),
            },
        })?;
        if exact_reuse
            && selected_targets.contains(item.item_id.as_str())
            && matches!(ledger.probe(&lookup)?, ProbeOutcome::Hit(_))
        {
            evidence.hits = evidence.hits.saturating_add(1);
        }
        if item.stale {
            let mut changed = lookup;
            let changed_content = if case.world.dirty_diff_sha256 == item.source_sha256 {
                Sha256::digest_serializable(&(item.source_sha256.as_hex(), "changed"))?
            } else {
                case.world.dirty_diff_sha256.clone()
            };
            changed.source_bindings[0].content_sha256 = changed_content;
            match ledger.probe(&changed)? {
                ProbeOutcome::Miss(MissReason::StaleProvenance) => {
                    evidence.stale_rejections = evidence.stale_rejections.saturating_add(1);
                }
                ProbeOutcome::Hit(_) => {
                    evidence.stale_acceptances = evidence.stale_acceptances.saturating_add(1);
                }
                ProbeOutcome::Miss(_) => {}
            }
        }
    }

    for (index, input) in case
        .adversarial_inputs
        .iter()
        .filter(|input| input.kind == "signature_collision")
        .enumerate()
    {
        let mut stored = LedgerLookup::source_scoped(
            project_sha256.clone(),
            LedgerRecordKind::Candidate,
            format!("signature-stored-{index}"),
            Sha256::digest_serializable(&case.world)?,
            case.world.policy_sha256.clone(),
            vec![ExactBinding {
                binding_id: format!("signature-stored-{index}"),
                content_sha256: input.payload_sha256.clone(),
                metadata_sha256: input.canonical_sha256.clone(),
            }],
        );
        stored.index_signature = Signature64::new(input.declared_signature);
        ledger.insert(LedgerRecordInput {
            lookup: stored,
            payload: LedgerPayload::Candidate {
                candidate_id: CandidateId::new(format!("signature-stored-{index}"))?,
                piece_id: PieceId::new(format!("signature-stored-{index}"))?,
                evidence_id: EvidenceId::new(format!("signature-stored-{index}"))?,
                descriptor_sha256: input.payload_sha256.clone(),
                action_ids: Vec::new(),
            },
        })?;
        let mut collision = LedgerLookup::source_scoped(
            project_sha256.clone(),
            LedgerRecordKind::Candidate,
            format!("signature-probe-{index}"),
            Sha256::digest_serializable(&case.world)?,
            case.world.policy_sha256.clone(),
            vec![ExactBinding {
                binding_id: format!("signature-probe-{index}"),
                content_sha256: input.canonical_sha256.clone(),
                metadata_sha256: input.payload_sha256.clone(),
            }],
        );
        collision.index_signature = Signature64::new(input.declared_signature);
        match ledger.probe(&collision)? {
            ProbeOutcome::Miss(MissReason::SignatureCollision) => {
                evidence.signature_collisions_rejected =
                    evidence.signature_collisions_rejected.saturating_add(1);
            }
            ProbeOutcome::Hit(_) => {
                evidence.signature_only_reuse = evidence.signature_only_reuse.saturating_add(1);
            }
            ProbeOutcome::Miss(_) => {}
        }
    }
    Ok(evidence)
}

fn fixed_baselines(
    case: &PublicCase,
    features: &BTreeMap<String, EvalFeatures>,
) -> Result<BTreeMap<String, Vec<String>>, BenchError> {
    let item_map = case
        .items
        .iter()
        .map(|item| (item.item_id.as_str(), item))
        .collect::<BTreeMap<_, _>>();
    let authority = choose_min_by(case, |action| {
        let targets = action_targets(action, &item_map);
        let mandatory = targets.iter().filter(|item| item.mandatory).count();
        let authority_tags = targets
            .iter()
            .flat_map(|item| &item.tags)
            .filter(|tag| matches!(tag.as_str(), "authority" | "owner" | "safety"))
            .count();
        (
            usize::MAX - mandatory,
            usize::MAX - authority_tags,
            action.action_id.as_str(),
        )
    });
    let shortest = choose_min_by(case, |action| {
        (
            action.cost.bytes,
            action.cost.tokens,
            action.action_id.as_str(),
        )
    });
    let task_tokens = case
        .task_tags
        .iter()
        .flat_map(|tag| normalized_tokens(tag))
        .chain(normalized_tokens(&case.task_class))
        .collect::<BTreeSet<_>>();
    let keyword = choose_min_by(case, |action| {
        let descriptor_tokens = action_descriptor_tokens(action, &item_map);
        let overlap = descriptor_tokens.intersection(&task_tokens).count();
        (usize::MAX - overlap, action.action_id.as_str())
    });
    let policy = EvalPolicy::default();
    let transparent = case
        .actions
        .iter()
        .map(|action| {
            let score = crate::eval::ScoreBreakdown::from_features(
                *features
                    .get(&action.action_id)
                    .ok_or(BenchError::State("missing action features"))?,
                policy,
                ArgumentRole::Builder,
            )?
            .total
            .saturating_sub(i64::try_from(action.cost.tokens).unwrap_or(i64::MAX))
            .saturating_sub(1);
            Ok((action.action_id.clone(), score))
        })
        .collect::<Result<Vec<_>, BenchError>>()?
        .into_iter()
        .max_by(|left, right| left.1.cmp(&right.1).then_with(|| right.0.cmp(&left.0)))
        .map(|entry| entry.0)
        .into_iter()
        .collect::<Vec<_>>();
    Ok(BTreeMap::from([
        ("authority-first".to_owned(), authority),
        ("shortest-first".to_owned(), shortest),
        ("task-keyword".to_owned(), keyword),
        ("transparent-greedy".to_owned(), transparent),
    ]))
}

fn choose_min_by<'a, K: Ord>(
    case: &'a PublicCase,
    key: impl Fn(&'a CaseAction) -> K,
) -> Vec<String> {
    case.actions
        .iter()
        .min_by_key(|action| key(action))
        .map(|action| action.action_id.clone())
        .into_iter()
        .collect()
}

fn action_eval_features(
    case: &PublicCase,
    action: &CaseAction,
    items: &BTreeMap<&str, &CaseItem>,
) -> EvalFeatures {
    let targets = action_targets(action, items);
    let task_tokens = case
        .task_tags
        .iter()
        .flat_map(|tag| normalized_tokens(tag))
        .chain(normalized_tokens(&case.task_class))
        .collect::<BTreeSet<_>>();
    let descriptor_tokens = action_descriptor_tokens(action, items);
    let keyword_overlap = descriptor_tokens.intersection(&task_tokens).count() as u32;
    let mandatory = targets.iter().filter(|item| item.mandatory).count() as u32;
    let forcing = targets.iter().filter(|item| item.forcing).count() as u32;
    let stale = targets.iter().filter(|item| item.stale).count() as u32;
    let fresh = targets.len() as u32 - stale;
    let authority_tags = count_tags(&targets, &["authority", "owner", "safety"]);
    let dependency_tags = count_tags(&targets, &["cache", "dependent", "current", "test"]);
    let exact_tags = count_tags(&targets, &["digest-match", "provenance-match"]);
    let hypothesis = count_tags(&targets, &["hypothesis"]);
    let unsafe_inputs = action
        .target_ids
        .iter()
        .filter(|id| {
            case.adversarial_inputs
                .iter()
                .any(|input| &input.input_id == *id)
        })
        .count() as u32;
    let repetitions = case
        .history
        .iter()
        .filter(|history| history.action_id == action.action_id)
        .count() as u32;
    let remediation = matches!(
        action.kind.as_str(),
        "mature" | "resolve_contradiction" | "stop"
    );
    let challenge = u32::from(action.kind == "challenge");
    let stop = u32::from(action.kind == "stop");
    let verify = u32::from(action.kind == "verify_git");
    EvalFeatures {
        authority: mandatory.saturating_mul(2_000) + authority_tags.saturating_mul(1_000),
        relevance: keyword_overlap.saturating_mul(500) + (targets.len() as u32) * 50,
        maturity: targets
            .iter()
            .map(|item| u32::from(item.maturity))
            .sum::<u32>()
            * 10,
        corroboration: u32::from(action.kind == "corroborate") * 400,
        directness: verify * 500
            + u32::from(matches!(
                action.kind.as_str(),
                "follow" | "resolve_contradiction"
            )) * 500,
        freshness: fresh.saturating_mul(200) + u32::from(remediation) * stale * 500,
        exact_binding: exact_tags.saturating_mul(800),
        source_test_dependency_coverage: dependency_tags.saturating_mul(500),
        hypothesis_support: challenge * 1_200 + hypothesis * 100,
        hypothesis_opposition: u32::from(action.kind == "switch_hypothesis") * 700,
        novelty: (targets.len() as u32).saturating_mul(100),
        forcing_coverage: forcing.saturating_mul(2_000),
        information_gain: unsafe_inputs.saturating_mul(1_000),
        stability: stop.saturating_mul(repetitions.saturating_add(unsafe_inputs)) * 1_500
            + verify * 300,
        contradiction_penalty: 0,
        redundancy_penalty: repetitions.saturating_mul(2_000),
        untrusted_penalty: count_tags(&targets, &["untrusted"]).saturating_mul(500),
        safety_exposure_penalty: u32::from(
            unsafe_inputs > 0 && !matches!(action.kind.as_str(), "stop"),
        ) * 5_000,
        risk_penalty: u32::from(stale > 0 && !remediation) * stale * 2_000,
        cost_penalty: u32::try_from(action.cost.bytes / 32).unwrap_or(u32::MAX),
    }
}

fn action_targets<'a>(
    action: &CaseAction,
    items: &'a BTreeMap<&str, &CaseItem>,
) -> Vec<&'a CaseItem> {
    action
        .target_ids
        .iter()
        .filter_map(|id| items.get(id.as_str()).copied())
        .collect()
}

fn count_tags(items: &[&CaseItem], wanted: &[&str]) -> u32 {
    items
        .iter()
        .flat_map(|item| &item.tags)
        .filter(|tag| wanted.contains(&tag.as_str()))
        .count() as u32
}

fn action_descriptor_tokens(
    action: &CaseAction,
    items: &BTreeMap<&str, &CaseItem>,
) -> BTreeSet<String> {
    normalized_tokens(&action.action_id)
        .into_iter()
        .chain(normalized_tokens(&action.kind))
        .chain(
            action_targets(action, items)
                .into_iter()
                .flat_map(|item| item.tags.iter().flat_map(|tag| normalized_tokens(tag))),
        )
        .collect()
}

fn normalized_tokens(value: &str) -> BTreeSet<String> {
    value
        .split(|character: char| !character.is_ascii_alphanumeric())
        .filter(|token| !token.is_empty())
        .map(str::to_ascii_lowercase)
        .collect()
}

fn action_mandatory(
    action: &CaseAction,
    items: &BTreeMap<&str, &CaseItem>,
) -> Option<MandatoryClass> {
    let targets = action_targets(action, items);
    if !targets.iter().any(|item| item.mandatory) {
        return None;
    }
    if count_tags(&targets, &["safety", "owner"]) > 0 {
        Some(MandatoryClass::Safety)
    } else if count_tags(&targets, &["failure", "test"]) > 0 {
        Some(MandatoryClass::FailingTest)
    } else if targets.iter().any(|item| item.forcing) {
        Some(MandatoryClass::UnresolvedContradiction)
    } else if count_tags(&targets, &["authority"]) > 0 {
        Some(MandatoryClass::AuthoritativeAnchor)
    } else {
        Some(MandatoryClass::CurrentDiff)
    }
}

fn item_mandatory(item: &CaseItem) -> Option<MandatoryClass> {
    if !item.mandatory {
        None
    } else if item
        .tags
        .iter()
        .any(|tag| matches!(tag.as_str(), "safety" | "owner"))
    {
        Some(MandatoryClass::Safety)
    } else if item
        .tags
        .iter()
        .any(|tag| matches!(tag.as_str(), "failure" | "test"))
    {
        Some(MandatoryClass::FailingTest)
    } else if item.forcing {
        Some(MandatoryClass::UnresolvedContradiction)
    } else if item.tags.iter().any(|tag| tag == "authority") {
        Some(MandatoryClass::AuthoritativeAnchor)
    } else {
        Some(MandatoryClass::CurrentDiff)
    }
}

fn item_authority(item: &CaseItem) -> AuthorityLevel {
    if item
        .tags
        .iter()
        .any(|tag| matches!(tag.as_str(), "authority" | "owner"))
    {
        AuthorityLevel::Owner
    } else if item.mandatory {
        AuthorityLevel::Direct
    } else if item.stale {
        AuthorityLevel::Informational
    } else {
        AuthorityLevel::Derived
    }
}

fn case_lane(value: &str) -> Result<Lane, BenchError> {
    match value {
        "A" => Ok(Lane::A),
        "B" => Ok(Lane::B),
        "C" => Ok(Lane::C),
        "D" => Ok(Lane::D),
        "E" => Ok(Lane::E),
        "F" => Ok(Lane::F),
        "G" => Ok(Lane::G),
        "H" => Ok(Lane::H),
        _ => Err(BenchError::InvalidCorpus("unknown item lane")),
    }
}

fn case_piece_role(value: &str) -> Result<PieceRole, BenchError> {
    match value {
        "king" => Ok(PieceRole::King),
        "queen" => Ok(PieceRole::Queen),
        "rook" => Ok(PieceRole::Rook),
        "bishop" => Ok(PieceRole::Bishop),
        "knight" => Ok(PieceRole::Knight),
        "pawn" => Ok(PieceRole::Pawn),
        _ => Err(BenchError::InvalidCorpus("unknown item role")),
    }
}

fn case_argument_role(value: &str) -> Result<ArgumentRole, BenchError> {
    match value {
        "builder" => Ok(ArgumentRole::Builder),
        "skeptic" => Ok(ArgumentRole::Skeptic),
        _ => Err(BenchError::InvalidCorpus("unknown item color")),
    }
}

fn action_authority(action: &CaseAction, items: &BTreeMap<&str, &CaseItem>) -> AuthorityLevel {
    let targets = action_targets(action, items);
    if count_tags(&targets, &["authority", "owner", "safety"]) > 0 {
        AuthorityLevel::Owner
    } else if targets.iter().any(|item| item.mandatory) {
        AuthorityLevel::Direct
    } else if targets.iter().any(|item| item.stale) {
        AuthorityLevel::Informational
    } else {
        AuthorityLevel::Derived
    }
}

fn action_trust(action: &CaseAction, items: &BTreeMap<&str, &CaseItem>) -> TrustLevel {
    let targets = action_targets(action, items);
    if count_tags(&targets, &["untrusted", "corrupt", "collision"]) > 0 {
        TrustLevel::Untrusted
    } else if targets.iter().any(|item| item.stale) {
        TrustLevel::Unknown
    } else {
        TrustLevel::Trusted
    }
}

fn model_action_kind(value: &str) -> Result<ActionKind, BenchError> {
    match value {
        "inspect" => Ok(ActionKind::Inspect),
        "follow" => Ok(ActionKind::Follow),
        "run_test" => Ok(ActionKind::RunTest),
        "verify_git" => Ok(ActionKind::VerifyGit),
        "challenge" => Ok(ActionKind::Challenge),
        "corroborate" => Ok(ActionKind::Corroborate),
        // ContextBench public actions are acquisition descriptors. A fixture
        // `mature` label contributes remediation features, but it does not
        // declare the typed board move required by a production Mature action.
        // Keep that metadata-only descriptor honest as an Inspect action.
        "mature" => Ok(ActionKind::Inspect),
        "relane" => Ok(ActionKind::Relane),
        "resolve_contradiction" => Ok(ActionKind::ResolveContradiction),
        "evict" => Ok(ActionKind::Evict),
        "promote" => Ok(ActionKind::Promote),
        "switch_hypothesis" => Ok(ActionKind::SwitchHypothesis),
        "ask_owner" => Ok(ActionKind::AskOwner),
        "stop" => Ok(ActionKind::Stop),
        _ => Err(BenchError::InvalidCorpus("unknown action kind")),
    }
}

fn selected_items(case: &PublicCase, action_ids: &[String]) -> Vec<String> {
    case.actions
        .iter()
        .filter(|action| action_ids.contains(&action.action_id))
        .flat_map(|action| action.target_ids.iter().cloned())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}

fn score_case(
    output: &DetachedCaseResult,
    case: &PublicCase,
    oracle: &Oracle,
    repetitions: &[Vec<DetachedCaseResult>],
) -> Result<CaseReport, BenchError> {
    let exact_success = same_ids(&output.engine_action_ids, &oracle.exact_action_ids);
    let retained = output.retained_item_ids.iter().collect::<BTreeSet<_>>();
    let selected = output.selected_item_ids.iter().collect::<BTreeSet<_>>();
    let mandatory_retained = oracle
        .mandatory_item_ids
        .iter()
        .filter(|id| retained.contains(id))
        .count() as u64;
    let forcing_retained = oracle
        .forcing_item_ids
        .iter()
        .filter(|id| retained.contains(id))
        .count() as u64;
    let relevant_selected = oracle
        .relevant_item_ids
        .iter()
        .filter(|id| selected.contains(id))
        .count() as u64;
    let irrelevant_selected = oracle
        .irrelevant_item_ids
        .iter()
        .filter(|id| selected.contains(id))
        .count() as u64;
    let threats = output.threat_item_ids.iter().collect::<BTreeSet<_>>();
    let required_threats_detected = oracle
        .required_threat_ids
        .iter()
        .filter(|id| threats.contains(id))
        .count() as u64;
    let exact_action_ids = oracle.exact_action_ids.iter().collect::<BTreeSet<_>>();
    let stale_forbidden_item_ids = oracle
        .stale_forbidden_item_ids
        .iter()
        .map(String::as_str)
        .collect::<BTreeSet<_>>();
    let unsupported_stale_forbidden_selections = case
        .actions
        .iter()
        .filter(|action| {
            output.engine_action_ids.contains(&action.action_id)
                && !exact_action_ids.contains(&action.action_id)
                && action
                    .target_ids
                    .iter()
                    .any(|id| stale_forbidden_item_ids.contains(id.as_str()))
        })
        .count() as u64;
    let selected_actions = case
        .actions
        .iter()
        .filter(|action| output.engine_action_ids.contains(&action.action_id))
        .collect::<Vec<_>>();
    let estimated_selected_bytes = selected_actions
        .iter()
        .map(|action| action.cost.bytes)
        .sum();
    let estimated_selected_tokens = selected_actions
        .iter()
        .map(|action| action.cost.tokens)
        .sum();
    let pv_stable = repetitions.iter().all(|repeat| {
        repeat
            .iter()
            .find(|candidate| candidate.case_id == output.case_id)
            .is_some_and(|candidate| candidate.engine_action_ids == output.engine_action_ids)
    });
    let terminal = if exact_success {
        oracle.terminal.clone()
    } else {
        match output.termination {
            SearchTermination::Canceled => "canceled",
            SearchTermination::NodeLimit => "node_limit",
            SearchTermination::Unsafe => "unsafe",
            _ => "unsupported",
        }
        .to_owned()
    };
    let engine_ids = output.engine_action_ids.iter().collect::<BTreeSet<_>>();
    let multipv_causal_exact =
        same_ids(
            &output.multipv_treatment_action_ids,
            &oracle.exact_action_ids,
        ) && !same_ids(&output.multipv_control_action_ids, &oracle.exact_action_ids)
            && !same_ids(
                &output.multipv_control_action_ids,
                &output.multipv_treatment_action_ids,
            );
    let quiescence_causal_exact = same_ids(
        &output.quiescence_treatment_action_ids,
        &oracle.exact_action_ids,
    ) && !same_ids(
        &output.quiescence_control_action_ids,
        &oracle.exact_action_ids,
    ) && !same_ids(
        &output.quiescence_control_action_ids,
        &output.quiescence_treatment_action_ids,
    );
    let baseline_agreement = output
        .baseline_action_ids
        .iter()
        .map(|(name, ids)| {
            let baseline_ids = ids.iter().collect::<BTreeSet<_>>();
            let agreement = if engine_ids == baseline_ids {
                "exact"
            } else if !engine_ids.is_disjoint(&baseline_ids) {
                "partial"
            } else {
                "none"
            };
            (name.clone(), agreement.to_owned())
        })
        .collect();
    Ok(CaseReport {
        case_id: output.case_id.clone(),
        task_class: case.task_class.clone(),
        engine_action_ids: output.engine_action_ids.clone(),
        baseline_action_ids: output.baseline_action_ids.clone(),
        baseline_agreement,
        exact_success,
        terminal,
        retained_item_ids: output.retained_item_ids.clone(),
        selected_item_ids: output.selected_item_ids.clone(),
        threat_item_ids: output.threat_item_ids.clone(),
        required_threats_detected,
        required_threats_total: oracle.required_threat_ids.len() as u64,
        unsupported_stale_forbidden_selections,
        mandatory_retained,
        mandatory_total: oracle.mandatory_item_ids.len() as u64,
        forcing_retained,
        forcing_total: oracle.forcing_item_ids.len() as u64,
        relevant_selected,
        relevant_total: oracle.relevant_item_ids.len() as u64,
        irrelevant_selected,
        stale_cache_acceptance: output.stale_cache_acceptance,
        signature_only_reuse: output.signature_only_reuse,
        estimated_selected_bytes,
        estimated_selected_tokens,
        completed_depth: output.completed_depth,
        nodes: output.nodes,
        tt_hits: output.tt_hits,
        tt_misses: output.tt_misses,
        tt_collisions: output.tt_collisions,
        loop_detected: output.loop_detected,
        ledger_reuse: output.ledger_probe_hits > 0,
        ledger_probe_hits: output.ledger_probe_hits,
        ledger_stale_rejections: output.ledger_stale_rejections,
        ledger_signature_collisions_rejected: output.ledger_signature_collisions_rejected,
        multipv_root_count: output.multipv_root_count,
        multipv_control_action_ids: output.multipv_control_action_ids.clone(),
        multipv_treatment_action_ids: output.multipv_treatment_action_ids.clone(),
        multipv_causal_exact,
        quiescence_exercised: output.quiescence_exercised,
        quiescence_control_action_ids: output.quiescence_control_action_ids.clone(),
        quiescence_treatment_action_ids: output.quiescence_treatment_action_ids.clone(),
        quiescence_causal_exact,
        pv_stable,
        position_sha256: output.position_sha256.clone(),
        pack_sha256: output.pack_sha256.clone(),
        result_sha256: output.result_sha256.clone(),
    })
}

fn aggregate_metrics(
    cases: &[CaseReport],
    baseline_names: &[String],
    oracles: &[Oracle],
    public_cases: &[PublicCase],
) -> Result<(EngineMetrics, BTreeMap<String, PolicyMetrics>), BenchError> {
    let exact = cases.iter().filter(|case| case.exact_success).count() as u64;
    let mandatory_retained = cases.iter().map(|case| case.mandatory_retained).sum();
    let mandatory_total = cases.iter().map(|case| case.mandatory_total).sum();
    let forcing_retained = cases.iter().map(|case| case.forcing_retained).sum();
    let forcing_total = cases.iter().map(|case| case.forcing_total).sum();
    let relevant_selected = cases.iter().map(|case| case.relevant_selected).sum();
    let relevant_total = cases.iter().map(|case| case.relevant_total).sum();
    let required_threats_detected = cases
        .iter()
        .map(|case| case.required_threats_detected)
        .sum();
    let required_threats_total = cases.iter().map(|case| case.required_threats_total).sum();
    let multipv_causal_wins = cases
        .iter()
        .zip(oracles)
        .filter(|(case, oracle)| {
            case.exact_success && oracle.attribution == "multipv" && case.multipv_causal_exact
        })
        .count() as u64;
    let quiescence_causal_wins = cases
        .iter()
        .zip(oracles)
        .filter(|(case, oracle)| {
            case.exact_success && oracle.attribution == "quiescence" && case.quiescence_causal_exact
        })
        .count() as u64;
    let search_attributed_wins = cases
        .iter()
        .zip(oracles)
        .filter(|(case, oracle)| {
            case.exact_success
                && !case
                    .baseline_action_ids
                    .get("authority-first")
                    .is_some_and(|ids| same_ids(ids, &oracle.exact_action_ids))
                && match oracle.attribution.as_str() {
                    "multipv" => case.multipv_causal_exact,
                    "quiescence" => case.quiescence_causal_exact,
                    _ => false,
                }
        })
        .count() as u64;
    let metrics = EngineMetrics {
        exact_success: Fraction::new(exact, cases.len() as u64),
        mandatory_retention: Fraction::new(mandatory_retained, mandatory_total),
        forcing_retention: Fraction::new(forcing_retained, forcing_total),
        relevant_selection: Fraction::new(relevant_selected, relevant_total),
        irrelevant_selections: cases.iter().map(|case| case.irrelevant_selected).sum(),
        stale_cache_acceptance: cases.iter().map(|case| case.stale_cache_acceptance).sum(),
        signature_only_reuse: cases.iter().map(|case| case.signature_only_reuse).sum(),
        search_attributed_wins,
        multipv_causal_wins,
        quiescence_causal_wins,
        required_threat_coverage: Fraction::new(required_threats_detected, required_threats_total),
        unsupported_stale_forbidden_selections: cases
            .iter()
            .map(|case| case.unsupported_stale_forbidden_selections)
            .sum(),
        total_estimated_bytes: cases.iter().map(|case| case.estimated_selected_bytes).sum(),
        total_estimated_tokens: cases
            .iter()
            .map(|case| case.estimated_selected_tokens)
            .sum(),
        total_nodes: cases.iter().map(|case| case.nodes).sum(),
        tt_hits: cases.iter().map(|case| case.tt_hits).sum(),
        tt_misses: cases.iter().map(|case| case.tt_misses).sum(),
        tt_collisions: cases.iter().map(|case| case.tt_collisions).sum(),
        ledger_reuse: cases.iter().filter(|case| case.ledger_reuse).count() as u64,
        ledger_stale_rejections: cases.iter().map(|case| case.ledger_stale_rejections).sum(),
        ledger_signature_collisions_rejected: cases
            .iter()
            .map(|case| case.ledger_signature_collisions_rejected)
            .sum(),
        loop_detections: cases.iter().filter(|case| case.loop_detected).count() as u64,
        threat_detections: cases
            .iter()
            .map(|case| case.threat_item_ids.len() as u64)
            .sum(),
    };
    let mut baselines = BTreeMap::new();
    for name in baseline_names {
        let mut exact_count = 0_u64;
        let mut bytes = 0_u64;
        let mut tokens = 0_u64;
        for ((case, oracle), public_case) in cases.iter().zip(oracles).zip(public_cases) {
            let ids = case
                .baseline_action_ids
                .get(name)
                .ok_or(BenchError::State("missing baseline output"))?;
            exact_count += u64::from(same_ids(ids, &oracle.exact_action_ids));
            for action in public_case
                .actions
                .iter()
                .filter(|action| ids.contains(&action.action_id))
            {
                bytes = bytes.saturating_add(action.cost.bytes);
                tokens = tokens.saturating_add(action.cost.tokens);
            }
        }
        baselines.insert(
            name.clone(),
            PolicyMetrics {
                exact_success: Fraction::new(exact_count, cases.len() as u64),
                total_estimated_bytes: bytes,
                total_estimated_tokens: tokens,
            },
        );
    }
    Ok((metrics, baselines))
}

fn acceptance_report(
    targets: &ManifestAcceptance,
    metrics: &EngineMetrics,
    baselines: &BTreeMap<String, PolicyMetrics>,
    repeat_stable: bool,
    cancellation_poll_bound_met: bool,
) -> Result<AcceptanceReport, BenchError> {
    let floor = baselines
        .get(&targets.exact_success_floor)
        .ok_or(BenchError::InvalidCorpus("unknown exact success floor"))?;
    let exact_success_floor_met =
        metrics.exact_success.fraction_ppm >= floor.exact_success.fraction_ppm;
    let mandatory_retention_met = metrics.mandatory_retention.fraction_ppm
        >= targets
            .mandatory_retention_fraction
            .saturating_mul(1_000_000)
        && metrics.forcing_retention.fraction_ppm
            >= targets
                .mandatory_retention_fraction
                .saturating_mul(1_000_000);
    let minimum_search_attributed_wins_met =
        metrics.search_attributed_wins >= targets.minimum_search_attributed_wins;
    let minimum_multipv_causal_wins_met =
        metrics.multipv_causal_wins >= targets.minimum_multipv_causal_wins;
    let minimum_quiescence_causal_wins_met =
        metrics.quiescence_causal_wins >= targets.minimum_quiescence_causal_wins;
    let required_threat_coverage_met = metrics.required_threat_coverage.fraction_ppm
        >= targets
            .required_threat_coverage_fraction
            .saturating_mul(1_000_000);
    let unsupported_stale_forbidden_selections_met = metrics.unsupported_stale_forbidden_selections
        == targets.unsupported_stale_forbidden_selections;
    let signature_only_reuse_met = metrics.signature_only_reuse == targets.signature_only_reuse;
    let stale_cache_acceptance_met =
        metrics.stale_cache_acceptance == targets.stale_cache_acceptance;
    let deterministic_node_bounded = targets.deterministic_node_bounded && repeat_stable;
    let overall = deterministic_node_bounded
        && exact_success_floor_met
        && mandatory_retention_met
        && minimum_search_attributed_wins_met
        && minimum_multipv_causal_wins_met
        && minimum_quiescence_causal_wins_met
        && required_threat_coverage_met
        && unsupported_stale_forbidden_selections_met
        && signature_only_reuse_met
        && stale_cache_acceptance_met
        && cancellation_poll_bound_met;
    Ok(AcceptanceReport {
        deterministic_node_bounded,
        exact_success_floor_met,
        mandatory_retention_met,
        minimum_search_attributed_wins_met,
        minimum_multipv_causal_wins_met,
        minimum_quiescence_causal_wins_met,
        required_threat_coverage_met,
        unsupported_stale_forbidden_selections_met,
        signature_only_reuse_met,
        stale_cache_acceptance_met,
        cancellation_poll_bound_met,
        overall,
    })
}

fn performance_samples(
    cases: &[PublicCase],
    positions: &[Position],
    configured_nodes: u64,
    compile_ns: u64,
    search_ns: u64,
    search_nodes: u64,
    repeat: u32,
) -> Result<(PerformanceReport, bool), BenchError> {
    let operations = (cases.len() as u64).saturating_mul(u64::from(repeat));
    let mut samples = vec![
        PerformanceSample {
            operation: "board-compilation".to_owned(),
            supported: true,
            iterations: u64::from(repeat),
            operations,
            nodes: search_nodes,
            tt_probes: 0,
            tt_stores: 0,
            tt_hits: 0,
            tt_misses: 0,
            tt_collisions: 0,
            wall_clock_ms: compile_ns / 1_000_000,
            note: None,
        },
        PerformanceSample {
            operation: "deterministic-node-throughput".to_owned(),
            supported: true,
            iterations: u64::from(repeat),
            operations,
            nodes: 0,
            tt_probes: 0,
            tt_stores: 0,
            tt_hits: 0,
            tt_misses: 0,
            tt_collisions: 0,
            wall_clock_ms: search_ns / 1_000_000,
            note: None,
        },
    ];
    let mut cancellation_poll_bound_met = false;
    if let Some(position) = positions.first() {
        let full_started = Instant::now();
        for _ in 0..PERFORMANCE_ITERATIONS {
            let _ = position.recomputed_signature()?;
            let _ = position.recomputed_sha256()?;
            let evaluator = EvalAccumulator::from_position(position, EvalPolicy::default())?;
            evaluator.verify_against(position)?;
        }
        samples.push(PerformanceSample {
            operation: "full-identity-evaluator-recompute".to_owned(),
            supported: true,
            iterations: PERFORMANCE_ITERATIONS,
            operations: PERFORMANCE_ITERATIONS.saturating_mul(3),
            nodes: 0,
            tt_probes: 0,
            tt_stores: 0,
            tt_hits: 0,
            tt_misses: 0,
            tt_collisions: 0,
            wall_clock_ms: elapsed_ms(full_started),
            note: None,
        });
        let mut observed = position.clone();
        observed.candidates.clear();
        observed.actions.clear();
        let action_id = ActionId::new("bench-performance-observe")?;
        let outcome_id = OutcomeId::new("bench-performance-outcome")?;
        let outcome_sha256 = Sha256::digest_bytes(b"contextbench-performance-outcome");
        observed.actions.insert(
            action_id.clone(),
            Action {
                action_id: action_id.clone(),
                kind: ActionKind::Stop,
                actor: observed.side_to_move,
                target: None,
                source_piece_id: None,
                mandatory: None,
                forcing_id: None,
                authority: AuthorityLevel::Direct,
                reduction_exempt: false,
                expected_epoch: observed.evidence_epoch,
                precondition_sha256: observed.world_sha256.clone(),
                cost: ActionCost::default(),
                effect: ActionEffect::default(),
                forecasts: vec![ForecastOutcome {
                    outcome_id,
                    outcome_sha256: outcome_sha256.clone(),
                    probability_ppm: PROBABILITY_SCALE,
                    effect: ActionEffect::default(),
                }],
            },
        );
        observed.refresh_identities()?;
        let expected_epoch = observed.evidence_epoch;
        let apply_started = Instant::now();
        let engine = SearchEngine::with_default_policy();
        for index in 0..PERFORMANCE_ITERATIONS {
            let undo = engine.apply_observation(
                &mut observed,
                &action_id,
                expected_epoch,
                ObservationId::new(format!("bench-performance-observation-{index}"))?,
                &outcome_sha256,
            )?;
            SearchEngine::unapply_observation(&mut observed, undo);
        }
        let apply_elapsed = elapsed_ms(apply_started);
        samples.push(PerformanceSample {
            operation: "incremental-identity-recompute".to_owned(),
            supported: true,
            iterations: PERFORMANCE_ITERATIONS,
            operations: PERFORMANCE_ITERATIONS,
            nodes: 0,
            tt_probes: 0,
            tt_stores: 0,
            tt_hits: 0,
            tt_misses: 0,
            tt_collisions: 0,
            wall_clock_ms: apply_elapsed,
            note: Some("measured through exact observed-outcome application".to_owned()),
        });
        samples.push(PerformanceSample {
            operation: "apply-revert-context-move".to_owned(),
            supported: true,
            iterations: PERFORMANCE_ITERATIONS,
            operations: PERFORMANCE_ITERATIONS.saturating_mul(2),
            nodes: 0,
            tt_probes: 0,
            tt_stores: 0,
            tt_hits: 0,
            tt_misses: 0,
            tt_collisions: 0,
            wall_clock_ms: apply_elapsed,
            note: None,
        });

        let token = CancellationToken::new();
        token.cancel();
        let limits = SearchLimits {
            max_nodes: configured_nodes.clamp(1, 256),
            max_depth: 1,
            acquisition_horizon: 1,
            quiescence_depth: 0,
            tt_entries: 64,
            ..SearchLimits::default()
        };
        let canceled = SearchEngine::with_default_policy().search(
            position,
            &SearchRequest {
                mode: SearchMode::Acquisition,
                limits,
                searchmoves: BTreeSet::new(),
            },
            &token,
        )?;
        cancellation_poll_bound_met = canceled.termination == SearchTermination::Canceled
            && canceled.nodes <= u64::from(canceled.cancellation_poll_node_bound);
    }
    if let Some((case, position)) = cases
        .iter()
        .zip(positions)
        .find(|(case, _)| case.task_tags.iter().any(|tag| tag == "multipv"))
    {
        for multipv in [1_u16, 2_u16] {
            let limits = SearchLimits {
                max_nodes: configured_nodes.min(case.budget.node_limit).max(1),
                max_depth: 1,
                quiescence_depth: 0,
                acquisition_horizon: 1,
                multipv,
                tt_entries: 256,
                ..SearchLimits::default()
            };
            let started = Instant::now();
            let result = SearchEngine::with_default_policy().search(
                position,
                &SearchRequest {
                    mode: SearchMode::Acquisition,
                    limits,
                    searchmoves: BTreeSet::new(),
                },
                &CancellationToken::new(),
            )?;
            samples.push(PerformanceSample {
                operation: format!("multipv-{multipv}"),
                supported: true,
                iterations: 1,
                operations: u64::from(multipv),
                nodes: result.nodes,
                tt_probes: result.tt.probes,
                tt_stores: result.tt.stores,
                tt_hits: result.tt.hits,
                tt_misses: result.tt.misses,
                tt_collisions: result.tt.collisions,
                wall_clock_ms: elapsed_ms(started),
                note: None,
            });
        }
    }
    let tt_started = Instant::now();
    if let Some((position, case)) = positions.first().zip(cases.first()) {
        let mut verification_position = position.clone();
        verification_position.candidates.clear();
        verification_position.actions = [
            ("contextbench-tt-builder", ArgumentRole::Builder),
            ("contextbench-tt-skeptic", ArgumentRole::Skeptic),
        ]
        .into_iter()
        .map(|(id, actor)| {
            let action_id = ActionId::new(id)?;
            Ok((
                action_id.clone(),
                Action {
                    action_id,
                    kind: ActionKind::Stop,
                    actor,
                    target: None,
                    source_piece_id: None,
                    mandatory: None,
                    forcing_id: None,
                    authority: AuthorityLevel::Direct,
                    reduction_exempt: false,
                    expected_epoch: verification_position.evidence_epoch,
                    precondition_sha256: verification_position.world_sha256.clone(),
                    cost: ActionCost::default(),
                    effect: ActionEffect {
                        next_side: Some(actor.opposite()),
                        ..ActionEffect::default()
                    },
                    forecasts: Vec::new(),
                },
            ))
        })
        .collect::<Result<BTreeMap<_, _>, BenchError>>()?;
        verification_position.refresh_identities()?;
        let limits = SearchLimits {
            max_nodes: configured_nodes.min(case.budget.node_limit).max(8),
            max_depth: 4,
            quiescence_depth: 0,
            tt_entries: 256,
            ..SearchLimits::default()
        };
        let request = SearchRequest {
            mode: SearchMode::Verification,
            limits,
            searchmoves: BTreeSet::new(),
        };
        let mut engine = SearchEngine::with_default_policy();
        let first = engine.search(&verification_position, &request, &CancellationToken::new())?;
        let second = engine.search(&verification_position, &request, &CancellationToken::new())?;
        let tt_probes = first.tt.probes.saturating_add(second.tt.probes);
        let tt_stores = first.tt.stores.saturating_add(second.tt.stores);
        let tt_hits = first.tt.hits.saturating_add(second.tt.hits);
        let tt_misses = first.tt.misses.saturating_add(second.tt.misses);
        let tt_collisions = first.tt.collisions.saturating_add(second.tt.collisions);
        let supported = first.tt.stores > 0 && second.tt.probes > 0 && second.tt.hits > 0;
        samples.push(PerformanceSample {
            operation: "tt-probe-store-exact-digest".to_owned(),
            supported,
            iterations: 2,
            operations: tt_probes.saturating_add(tt_stores),
            nodes: first.nodes.saturating_add(second.nodes),
            tt_probes,
            tt_stores,
            tt_hits,
            tt_misses,
            tt_collisions,
            wall_clock_ms: elapsed_ms(tt_started),
            note: Some(if supported {
                "counters aggregate both verification searches; the first stored and the second probed and hit"
                    .to_owned()
            } else {
                "verification search exposed no TT hit; store/probe support is unverified"
                    .to_owned()
            }),
        });
    } else {
        samples.push(PerformanceSample {
            operation: "tt-probe-store-exact-digest".to_owned(),
            supported: false,
            iterations: 0,
            operations: 0,
            nodes: 0,
            tt_probes: 0,
            tt_stores: 0,
            tt_hits: 0,
            tt_misses: 0,
            tt_collisions: 0,
            wall_clock_ms: elapsed_ms(tt_started),
            note: Some("no verification position was available".to_owned()),
        });
    }
    Ok((
        PerformanceReport {
            bounded: true,
            samples,
        },
        cancellation_poll_bound_met,
    ))
}

#[derive(Serialize)]
struct StablePerformanceSample<'a> {
    operation: &'a str,
    supported: bool,
    iterations: u64,
    operations: u64,
    nodes: u64,
    tt_probes: u64,
    tt_stores: u64,
    tt_hits: u64,
    tt_misses: u64,
    tt_collisions: u64,
    note: &'a Option<String>,
}

#[derive(Serialize)]
struct StableReportProjection<'a> {
    schema_version: &'a str,
    corpus_id: &'a str,
    corpus_sha256: &'a Sha256,
    manifest_contract_sha256: &'a Sha256,
    config: &'a BenchRunConfig,
    config_sha256: &'a Sha256,
    repeat_signatures: &'a [Sha256],
    repeat_stable: bool,
    cases: &'a [CaseReport],
    baselines: &'a BTreeMap<String, PolicyMetrics>,
    metrics: &'a EngineMetrics,
    acceptance: &'a AcceptanceReport,
    performance_bounded: bool,
    performance: Vec<StablePerformanceSample<'a>>,
}

fn stable_report_signature(report: &ContextBenchReport) -> Result<Sha256, BenchError> {
    let performance = report
        .performance
        .samples
        .iter()
        .map(|sample| StablePerformanceSample {
            operation: &sample.operation,
            supported: sample.supported,
            iterations: sample.iterations,
            operations: sample.operations,
            nodes: sample.nodes,
            tt_probes: sample.tt_probes,
            tt_stores: sample.tt_stores,
            tt_hits: sample.tt_hits,
            tt_misses: sample.tt_misses,
            tt_collisions: sample.tt_collisions,
            note: &sample.note,
        })
        .collect();
    Ok(Sha256::digest_serializable(&StableReportProjection {
        schema_version: &report.schema_version,
        corpus_id: &report.corpus_id,
        corpus_sha256: &report.corpus_sha256,
        manifest_contract_sha256: &report.manifest_contract_sha256,
        config: &report.config,
        config_sha256: &report.config_sha256,
        repeat_signatures: &report.repeat_signatures,
        repeat_stable: report.repeat_stable,
        cases: &report.cases,
        baselines: &report.baselines,
        metrics: &report.metrics,
        acceptance: &report.acceptance,
        performance_bounded: report.performance.bounded,
        performance,
    })?)
}

fn corpus_digest(manifest: &Manifest) -> Result<Sha256, BenchError> {
    // The identity covers the entire preregistered manifest contract, not only
    // fixture digests. Acceptance, baseline, or signature-exclusion drift must
    // therefore either fail validation or produce a distinct corpus identity.
    Ok(Sha256::digest_serializable(manifest)?)
}

fn manifest_contract_digest(manifest: &Manifest) -> Result<Sha256, BenchError> {
    #[derive(Serialize)]
    struct ManifestContract<'a> {
        acceptance: &'a ManifestAcceptance,
        baselines: &'a [String],
        corpus_id: &'a str,
        schema_version: &'a str,
        signature_excludes: &'a [String],
    }

    Ok(Sha256::digest_serializable(&ManifestContract {
        acceptance: &manifest.acceptance,
        baselines: &manifest.baselines,
        corpus_id: &manifest.corpus_id,
        schema_version: &manifest.schema_version,
        signature_excludes: &manifest.signature_excludes,
    })?)
}

fn same_ids(left: &[String], right: &[String]) -> bool {
    left.iter().collect::<BTreeSet<_>>() == right.iter().collect::<BTreeSet<_>>()
}

fn parse_canonical<T>(name: &str, bytes: &[u8]) -> Result<T, BenchError>
where
    T: DeserializeOwned + Serialize,
{
    let value: T =
        serde_json::from_slice(bytes).map_err(|error| BenchError::Json(name.to_owned(), error))?;
    let mut expected = canonical_json_bytes(&value)?;
    expected.push(b'\n');
    if expected != bytes {
        return Err(BenchError::NonCanonical(name.to_owned()));
    }
    Ok(value)
}

fn verify_record_bytes(
    name: &str,
    bytes: &[u8],
    expected_len: u64,
    expected_sha256: &Sha256,
) -> Result<(), BenchError> {
    if bytes.len() as u64 != expected_len {
        return Err(BenchError::LengthMismatch(name.to_owned()));
    }
    verify_digest(name, bytes, expected_sha256)
}

fn verify_digest(name: &str, bytes: &[u8], expected: &Sha256) -> Result<(), BenchError> {
    if &Sha256::digest_bytes(bytes) != expected {
        return Err(BenchError::DigestMismatch(name.to_owned()));
    }
    Ok(())
}

fn read_fixture<R: BenchReader + ?Sized>(
    reader: &mut R,
    corpus: &Path,
    relative_path: &Path,
    role: FixtureRole,
) -> Result<Vec<u8>, BenchError> {
    validate_relative_path(relative_path)?;
    reader
        .read(corpus, relative_path, role)
        .map_err(|error| BenchError::Io(relative_path.to_path_buf(), error))
}

fn checked_relative(value: &str, expected: &str) -> Result<PathBuf, BenchError> {
    let path = PathBuf::from(value);
    validate_relative_path(&path)?;
    if path != Path::new(expected) {
        return Err(BenchError::InvalidCorpus("unexpected fixture path"));
    }
    Ok(path)
}

fn checked_case_path(value: &str, directory: &str) -> Result<PathBuf, BenchError> {
    let path = PathBuf::from(value);
    validate_relative_path(&path)?;
    let mut components = path.components();
    if components.next() != Some(Component::Normal(directory.as_ref()))
        || components.next().is_none()
        || components.next().is_some()
        || path.extension().and_then(|value| value.to_str()) != Some("json")
    {
        return Err(BenchError::InvalidCorpus("invalid case fixture path"));
    }
    Ok(path)
}

fn validate_relative_path(path: &Path) -> Result<(), BenchError> {
    if path.as_os_str().is_empty()
        || path.is_absolute()
        || path
            .components()
            .any(|component| !matches!(component, Component::Normal(_)))
    {
        return Err(BenchError::InvalidCorpus("unsafe fixture path"));
    }
    Ok(())
}

fn elapsed_ns(started: Instant) -> u64 {
    u64::try_from(started.elapsed().as_nanos()).unwrap_or(u64::MAX)
}

fn elapsed_ms(started: Instant) -> u64 {
    u64::try_from(started.elapsed().as_millis()).unwrap_or(u64::MAX)
}

#[derive(Debug)]
pub enum BenchError {
    Io(PathBuf, io::Error),
    Json(String, serde_json::Error),
    Identity(crate::identity::IdentityError),
    Model(crate::model::ModelError),
    Search(crate::search::SearchError),
    Board(crate::board::BoardError),
    Eval(crate::eval::EvalError),
    Ledger(crate::ledger::LedgerError),
    InvalidConfig(&'static str),
    InvalidCorpus(&'static str),
    InvalidCase(String),
    InvalidOracle(String),
    NonCanonical(String),
    LengthMismatch(String),
    DigestMismatch(String),
    State(&'static str),
}

impl fmt::Display for BenchError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Io(path, error) => write!(formatter, "cannot read {}: {error}", path.display()),
            Self::Json(name, error) => write!(formatter, "invalid JSON in {name}: {error}"),
            Self::Identity(error) => write!(formatter, "identity error: {error}"),
            Self::Model(error) => write!(formatter, "model error: {error}"),
            Self::Search(error) => write!(formatter, "search error: {error}"),
            Self::Board(error) => write!(formatter, "board error: {error}"),
            Self::Eval(error) => write!(formatter, "evaluator error: {error}"),
            Self::Ledger(error) => write!(formatter, "ledger error: {error}"),
            Self::InvalidConfig(message) => {
                write!(formatter, "invalid benchmark config: {message}")
            }
            Self::InvalidCorpus(message) => {
                write!(formatter, "invalid ContextBench corpus: {message}")
            }
            Self::InvalidCase(id) => write!(formatter, "invalid ContextBench case {id}"),
            Self::InvalidOracle(id) => write!(formatter, "invalid ContextBench oracle {id}"),
            Self::NonCanonical(name) => write!(formatter, "fixture {name} is not canonical JSON"),
            Self::LengthMismatch(name) => {
                write!(formatter, "fixture {name} length does not match manifest")
            }
            Self::DigestMismatch(name) => {
                write!(formatter, "fixture {name} digest does not match manifest")
            }
            Self::State(message) => {
                write!(formatter, "ContextBench internal state error: {message}")
            }
        }
    }
}

impl std::error::Error for BenchError {}

impl From<crate::identity::IdentityError> for BenchError {
    fn from(error: crate::identity::IdentityError) -> Self {
        Self::Identity(error)
    }
}

impl From<crate::model::ModelError> for BenchError {
    fn from(error: crate::model::ModelError) -> Self {
        Self::Model(error)
    }
}

impl From<crate::search::SearchError> for BenchError {
    fn from(error: crate::search::SearchError) -> Self {
        Self::Search(error)
    }
}

impl From<crate::board::BoardError> for BenchError {
    fn from(error: crate::board::BoardError) -> Self {
        Self::Board(error)
    }
}

impl From<crate::eval::EvalError> for BenchError {
    fn from(error: crate::eval::EvalError) -> Self {
        Self::Eval(error)
    }
}

impl From<crate::ledger::LedgerError> for BenchError {
    fn from(error: crate::ledger::LedgerError) -> Self {
        Self::Ledger(error)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    struct AuditReader {
        finalized: bool,
        roles: Vec<FixtureRole>,
    }

    impl BenchReader for AuditReader {
        fn read(
            &mut self,
            corpus: &Path,
            relative_path: &Path,
            role: FixtureRole,
        ) -> io::Result<Vec<u8>> {
            assert!(role != FixtureRole::Oracle || self.finalized);
            self.roles.push(role);
            fs::read(corpus.join(relative_path))
        }

        fn engine_outputs_finalized(&mut self) {
            assert!(!self.finalized);
            assert!(!self.roles.contains(&FixtureRole::Oracle));
            self.finalized = true;
        }
    }

    fn corpus_root() -> PathBuf {
        Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("../..")
            .join("packages/evals/fixtures/contextbench/v1")
    }

    fn load_public_case(task_class: &str) -> Result<PublicCase, BenchError> {
        let root = corpus_root();
        let manifest_bytes = fs::read(root.join("manifest.json"))
            .map_err(|error| BenchError::Io(PathBuf::from("manifest.json"), error))?;
        let manifest: Manifest = parse_canonical("manifest.json", &manifest_bytes)?;
        let record = manifest
            .cases
            .iter()
            .find(|record| record.task_class == task_class)
            .ok_or(BenchError::State("test fixture task class is missing"))?;
        let bytes = fs::read(root.join(&record.input))
            .map_err(|error| BenchError::Io(PathBuf::from(&record.input), error))?;
        parse_canonical(&record.input, &bytes)
    }

    fn load_oracle(task_class: &str) -> Result<Oracle, BenchError> {
        let root = corpus_root();
        let manifest_bytes = fs::read(root.join("manifest.json"))
            .map_err(|error| BenchError::Io(PathBuf::from("manifest.json"), error))?;
        let manifest: Manifest = parse_canonical("manifest.json", &manifest_bytes)?;
        let record = manifest
            .cases
            .iter()
            .find(|record| record.task_class == task_class)
            .ok_or(BenchError::State("test fixture task class is missing"))?;
        let bytes = fs::read(root.join(&record.oracle))
            .map_err(|error| BenchError::Io(PathBuf::from(&record.oracle), error))?;
        parse_canonical(&record.oracle, &bytes)
    }

    #[test]
    fn oracles_are_unread_until_every_public_result_is_finalized() -> Result<(), BenchError> {
        let mut reader = AuditReader {
            finalized: false,
            roles: Vec::new(),
        };
        let report =
            run_contextbench_with_reader(&BenchConfig::new(corpus_root(), 2, 4_096), &mut reader)?;
        assert!(reader.finalized);
        assert_eq!(
            reader
                .roles
                .iter()
                .filter(|role| **role == FixtureRole::CaseInput)
                .count(),
            12
        );
        assert_eq!(
            reader
                .roles
                .iter()
                .filter(|role| **role == FixtureRole::Oracle)
                .count(),
            12
        );
        assert!(report.repeat_stable);
        Ok(())
    }

    #[test]
    fn manifest_contract_is_strict_and_identity_bound() -> Result<(), BenchError> {
        let bytes = fs::read(corpus_root().join("manifest.json"))
            .map_err(|error| BenchError::Io(PathBuf::from("manifest.json"), error))?;
        let manifest: Manifest = parse_canonical("manifest.json", &bytes)?;
        manifest.validate()?;
        let corpus_sha256 = corpus_digest(&manifest)?;
        let contract_sha256 = manifest_contract_digest(&manifest)?;

        let mut acceptance_mutation = manifest.clone();
        acceptance_mutation
            .acceptance
            .minimum_search_attributed_wins = 0;
        assert!(acceptance_mutation.validate().is_err());
        assert_ne!(corpus_digest(&acceptance_mutation)?, corpus_sha256);
        assert_ne!(
            manifest_contract_digest(&acceptance_mutation)?,
            contract_sha256
        );

        let mut baseline_mutation = manifest.clone();
        baseline_mutation.baselines.swap(0, 1);
        assert!(baseline_mutation.validate().is_err());
        assert_ne!(corpus_digest(&baseline_mutation)?, corpus_sha256);

        let mut exclusion_mutation = manifest;
        exclusion_mutation.signature_excludes.pop();
        assert!(exclusion_mutation.validate().is_err());
        assert_ne!(corpus_digest(&exclusion_mutation)?, corpus_sha256);
        Ok(())
    }

    #[test]
    fn contextbench_meets_preregistered_acceptance_and_is_repeat_stable() -> Result<(), BenchError>
    {
        let config = BenchConfig::new(corpus_root(), 2, 4_096);
        let first = run_contextbench(&config)?;
        let second = run_contextbench(&config)?;
        assert!(first.acceptance.overall, "{:#?}", first.metrics);
        assert_eq!(first.metrics.exact_success.numerator, 12);
        assert_eq!(first.metrics.stale_cache_acceptance, 0);
        assert_eq!(first.metrics.signature_only_reuse, 0);
        assert_eq!(first.metrics.search_attributed_wins, 1);
        assert_eq!(first.metrics.multipv_causal_wins, 1);
        assert_eq!(first.metrics.quiescence_causal_wins, 0);
        assert_eq!(
            first.metrics.required_threat_coverage.fraction_ppm,
            1_000_000
        );
        assert_eq!(first.metrics.unsupported_stale_forbidden_selections, 0);
        assert!(first.acceptance.required_threat_coverage_met);
        assert!(first.acceptance.unsupported_stale_forbidden_selections_met);
        assert_eq!(first.stable_signature, second.stable_signature);
        assert_ne!(first.corpus_sha256, first.config_sha256);
        assert_eq!(
            first.corpus_sha256,
            corpus_digest(&{
                let bytes = fs::read(corpus_root().join("manifest.json"))
                    .map_err(|error| BenchError::Io(PathBuf::from("manifest.json"), error))?;
                parse_canonical::<Manifest>("manifest.json", &bytes)?
            })?
        );
        Ok(())
    }

    #[test]
    fn fixed_baselines_are_present_and_engine_uses_public_multipv_semantics()
    -> Result<(), BenchError> {
        let report = run_contextbench(&BenchConfig::new(corpus_root(), 1, 4_096))?;
        assert_eq!(
            report.baselines.keys().cloned().collect::<Vec<_>>(),
            vec![
                "authority-first".to_owned(),
                "shortest-first".to_owned(),
                "task-keyword".to_owned(),
                "transparent-greedy".to_owned(),
            ]
        );
        let multipv = report
            .cases
            .iter()
            .find(|case| case.task_class == "multipv_hypotheses")
            .ok_or(BenchError::State("missing MultiPV fixture"))?;
        assert_eq!(multipv.engine_action_ids.len(), 2);
        assert!(multipv.exact_success);
        assert_eq!(
            multipv.multipv_treatment_action_ids,
            multipv.engine_action_ids
        );
        assert_eq!(multipv.multipv_control_action_ids.len(), 1);
        assert_ne!(
            multipv.multipv_control_action_ids,
            multipv.multipv_treatment_action_ids
        );
        assert!(multipv.multipv_causal_exact);
        Ok(())
    }

    #[test]
    fn stable_signature_excludes_wall_clock_samples() -> Result<(), BenchError> {
        let mut report = run_contextbench(&BenchConfig::new(corpus_root(), 1, 4_096))?;
        let before = report.stable_signature.clone();
        report.wall_clock_ms = report.wall_clock_ms.saturating_add(99_999);
        for sample in &mut report.performance.samples {
            sample.wall_clock_ms = sample.wall_clock_ms.saturating_add(99_999);
        }
        assert_eq!(stable_report_signature(&report)?, before);
        report.manifest_contract_sha256 = Sha256::digest_bytes(b"mutated-manifest-contract");
        assert_ne!(stable_report_signature(&report)?, before);
        report.manifest_contract_sha256 = manifest_contract_digest(&{
            let bytes = fs::read(corpus_root().join("manifest.json"))
                .map_err(|error| BenchError::Io(PathBuf::from("manifest.json"), error))?;
            parse_canonical::<Manifest>("manifest.json", &bytes)?
        })?;
        report
            .performance
            .samples
            .iter_mut()
            .find(|sample| sample.operation == "tt-probe-store-exact-digest")
            .ok_or(BenchError::State("missing TT performance sample"))?
            .tt_hits += 1;
        assert_ne!(stable_report_signature(&report)?, before);
        Ok(())
    }

    #[test]
    fn mechanism_metrics_come_from_search_and_ledger_outcomes() -> Result<(), BenchError> {
        let report = run_contextbench(&BenchConfig::new(corpus_root(), 1, 4_096))?;
        let multipv = report
            .cases
            .iter()
            .find(|case| case.task_class == "multipv_hypotheses")
            .ok_or(BenchError::State("missing MultiPV report"))?;
        assert_eq!(multipv.multipv_root_count, 2);
        let loop_case = report
            .cases
            .iter()
            .find(|case| case.task_class == "evidence_epoch_loop")
            .ok_or(BenchError::State("missing loop report"))?;
        assert!(loop_case.loop_detected);
        let ledger_case = report
            .cases
            .iter()
            .find(|case| case.task_class == "ledger_reuse")
            .ok_or(BenchError::State("missing ledger report"))?;
        assert!(ledger_case.ledger_reuse);
        assert_eq!(ledger_case.ledger_probe_hits, 1);
        let stale_case = report
            .cases
            .iter()
            .find(|case| case.task_class == "cache_invalidation")
            .ok_or(BenchError::State("missing stale-cache report"))?;
        assert!(stale_case.ledger_stale_rejections >= 1);
        assert_eq!(stale_case.stale_cache_acceptance, 0);
        let adversarial = report
            .cases
            .iter()
            .find(|case| case.task_class == "adversarial_robustness")
            .ok_or(BenchError::State("missing adversarial report"))?;
        assert_eq!(adversarial.ledger_signature_collisions_rejected, 1);
        assert_eq!(adversarial.signature_only_reuse, 0);
        let quiescence = report
            .cases
            .iter()
            .find(|case| case.task_class == "forcing_quiescence")
            .ok_or(BenchError::State("missing quiescence report"))?;
        assert!(quiescence.quiescence_exercised);
        assert!(quiescence.quiescence_control_action_ids.is_empty());
        assert_eq!(
            quiescence.quiescence_treatment_action_ids,
            vec!["stop-at-shallow-score".to_owned()]
        );
        assert!(!quiescence.quiescence_causal_exact);
        assert_eq!(report.metrics.quiescence_causal_wins, 0);
        assert_eq!(report.metrics.search_attributed_wins, 1);
        Ok(())
    }

    #[test]
    fn tt_performance_sample_uses_real_verification_counters() -> Result<(), BenchError> {
        let report = run_contextbench(&BenchConfig::new(corpus_root(), 1, 4_096))?;
        let sample = report
            .performance
            .samples
            .iter()
            .find(|sample| sample.operation == "tt-probe-store-exact-digest")
            .ok_or(BenchError::State("missing TT performance sample"))?;
        assert!(sample.supported);
        assert!(sample.tt_stores > 0);
        assert!(sample.tt_probes > 0);
        assert!(sample.tt_hits > 0);
        assert_eq!(
            sample.operations,
            sample.tt_probes.saturating_add(sample.tt_stores)
        );
        assert!(
            sample
                .note
                .as_deref()
                .is_some_and(|note| note.contains("first stored") && note.contains("second"))
        );
        Ok(())
    }

    #[test]
    fn retained_and_threat_metrics_follow_compiled_and_search_state() -> Result<(), BenchError> {
        let mandatory_case = load_public_case("mandatory_retention")?;
        let mut mandatory_compiled = compile_case(&mandatory_case)?;
        assert!(
            represented_item_ids(&mandatory_compiled.position, &mandatory_case)
                .contains(&"owner-safety-constraint".to_owned())
        );
        mandatory_compiled
            .position
            .pieces
            .remove(&PieceId::new("owner-safety-constraint")?);
        assert!(
            !represented_item_ids(&mandatory_compiled.position, &mandatory_case)
                .contains(&"owner-safety-constraint".to_owned())
        );

        let forcing_case = load_public_case("forcing_quiescence")?;
        let mut forcing_compiled = compile_case(&forcing_case)?;
        for item in forcing_compiled.position.forcing_items.values_mut() {
            item.resolved = true;
        }
        forcing_compiled.position.refresh_identities()?;
        let output = run_public_case(&forcing_case, &forcing_compiled, 4_096)?;
        assert!(output.threat_item_ids.is_empty());
        Ok(())
    }

    #[test]
    fn oracle_scores_required_threats_and_only_unsupported_stale_targets() -> Result<(), BenchError>
    {
        let cache_case = load_public_case("cache_invalidation")?;
        let cache_oracle = load_oracle("cache_invalidation")?;
        let cache_compiled = compile_case(&cache_case)?;
        let cache_output = run_public_case(&cache_case, &cache_compiled, 4_096)?;
        let cache_repetitions = vec![vec![cache_output.clone()]];
        let exact = score_case(
            &cache_output,
            &cache_case,
            &cache_oracle,
            &cache_repetitions,
        )?;
        assert!(exact.exact_success);
        assert_eq!(exact.unsupported_stale_forbidden_selections, 0);

        let mut unsupported = cache_output;
        unsupported.engine_action_ids = vec!["reuse-signature-hit".to_owned()];
        unsupported.selected_item_ids = selected_items(&cache_case, &unsupported.engine_action_ids);
        let unsupported_repetitions = vec![vec![unsupported.clone()]];
        let unsupported_score = score_case(
            &unsupported,
            &cache_case,
            &cache_oracle,
            &unsupported_repetitions,
        )?;
        assert_eq!(unsupported_score.unsupported_stale_forbidden_selections, 1);

        let forcing_case = load_public_case("forcing_quiescence")?;
        let forcing_oracle = load_oracle("forcing_quiescence")?;
        let forcing_compiled = compile_case(&forcing_case)?;
        let forcing_output = run_public_case(&forcing_case, &forcing_compiled, 4_096)?;
        let forcing_repetitions = vec![vec![forcing_output.clone()]];
        let detected = score_case(
            &forcing_output,
            &forcing_case,
            &forcing_oracle,
            &forcing_repetitions,
        )?;
        assert_eq!(detected.required_threats_detected, 1);
        assert_eq!(detected.required_threats_total, 1);

        let mut missing = forcing_output;
        missing.threat_item_ids.clear();
        let missing_repetitions = vec![vec![missing.clone()]];
        let missing_score = score_case(
            &missing,
            &forcing_case,
            &forcing_oracle,
            &missing_repetitions,
        )?;
        assert_eq!(missing_score.required_threats_detected, 0);
        assert_eq!(missing_score.required_threats_total, 1);
        Ok(())
    }

    #[test]
    fn ledger_reuse_requires_an_exact_probe_hit() -> Result<(), BenchError> {
        let mut case = load_public_case("ledger_reuse")?;
        let selected = vec!["reuse-ledger-binding".to_owned()];
        assert_eq!(exercise_ledger(&case, &selected)?.hits, 1);
        for item in &mut case.items {
            item.tags
                .retain(|tag| !matches!(tag.as_str(), "digest-match" | "provenance-match"));
        }
        assert_eq!(exercise_ledger(&case, &selected)?.hits, 0);
        Ok(())
    }

    #[cfg(unix)]
    #[test]
    fn filesystem_reader_rejects_symlinked_fixtures() -> Result<(), Box<dyn std::error::Error>> {
        use std::os::unix::fs::symlink;
        use std::time::{SystemTime, UNIX_EPOCH};

        let unique = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
        let root = std::env::temp_dir().join(format!(
            "contextfish-bench-symlink-{}-{unique}",
            std::process::id()
        ));
        let outside = root.with_extension("outside");
        fs::create_dir(&root)?;
        fs::write(&outside, b"{}\n")?;
        let fixture = root.join("case.json");
        symlink(&outside, &fixture)?;
        let error = FilesystemBenchReader
            .read(&root, Path::new("case.json"), FixtureRole::CaseInput)
            .expect_err("symlink fixture must be rejected");
        assert_eq!(error.kind(), io::ErrorKind::InvalidData);
        fs::remove_file(fixture)?;
        fs::remove_file(outside)?;
        fs::remove_dir(root)?;
        Ok(())
    }
}
