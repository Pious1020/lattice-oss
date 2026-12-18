//! ContextFish command-line interface and CEI JSON-lines process.

use std::collections::{BTreeMap, BTreeSet};
use std::env;
use std::fmt::{self, Write as _};
use std::fs::File;
use std::io::{self, BufRead, BufReader, BufWriter, Read, Write};
use std::path::{Path, PathBuf};
use std::process::ExitCode;
use std::sync::atomic::{AtomicU8, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};

use contextfish::bench::{BenchConfig, run_contextbench};
use contextfish::board::{Lane, Maturity, Square};
use contextfish::compiler::{
    COMPILER_SCHEMA_VERSION, CompileInput, ContextPack, RepositoryWorldBindings,
    capture_repository_world, compile,
};
use contextfish::eval::EvalFeatures;
use contextfish::identity::Sha256;
use contextfish::ledger::{Ledger, LedgerSnapshot, LedgerStats};
use contextfish::model::{
    Action, ActionCost, ActionEffect, ActionId, ActionKind, ArgumentRole, AuthorityLevel,
    BudgetState, Candidate, CandidateId, EngineVersions, EvidenceId, MandatoryClass, Piece,
    PieceId, PieceRole, SearchMode, SearchTermination, TrustLevel,
};
use contextfish::protocol::{
    BenchResponse, BestmoveResponse, CeiRequest, CeiSession, DisplayResponse, ErrorCode,
    ErrorResponse, InfoResponse, MAX_CEI_LINE_BYTES, StoppedResponse, decode_request_line,
    encode_response_line,
};
use contextfish::search::{CancellationToken, SearchEngine};
use serde::{Deserialize, Serialize};

const MAX_CLI_JSON_BYTES: usize = 64 * 1_048_576;
const MAX_DESCRIPTOR_FILE_BYTES: usize = 4 * 1_048_576;
const REPOSITORY_DESCRIPTOR_SCHEMA: &str = "contextfish.repository-descriptors.v1";
const CLI_VERSION: &str = "contextfish.cli.v1";

fn main() -> ExitCode {
    match run(env::args().skip(1).collect()) {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            let _ = writeln!(io::stderr().lock(), "contextfish: {error}");
            ExitCode::from(2)
        }
    }
}

fn run(args: Vec<String>) -> Result<(), CliError> {
    let Some((command, rest)) = args.split_first() else {
        return Err(CliError::new("missing command; use `contextfish help`"));
    };
    match command.as_str() {
        "cei" if rest.is_empty() => run_cei(),
        "compile" => run_compile(rest),
        "analyze" => run_analyze(rest),
        "display" => run_display(rest),
        "bench" => run_bench(rest),
        "ledger" => run_ledger(rest),
        "help" | "--help" | "-h" if rest.is_empty() => write_help(),
        _ => Err(CliError::new("unknown command or unexpected argument")),
    }
}

fn write_help() -> Result<(), CliError> {
    const HELP: &str = "ContextFish\n\
usage:\n\
  contextfish cei\n\
  contextfish compile --repo PATH [--task TEXT] [--task-class CLASS]\n\
      [--owner-policy-sha256 HASH] [--capability-sha256 HASH]\n\
      [--status-sha256 HASH] [--descriptors FILE]\n\
  contextfish analyze --pack FILE [--mode verification|acquisition]\n\
      [--nodes N] [--action-limit N] [--searchmove ACTION_ID ...]\n\
  contextfish display --pack FILE\n\
  contextfish bench --corpus PATH [--repeat N] [--nodes N]\n\
  contextfish ledger --snapshot FILE\n";
    let mut stdout = io::stdout().lock();
    stdout
        .write_all(HELP.as_bytes())
        .and_then(|()| stdout.flush())
        .map_err(|_| CliError::new("failed to write help"))
}

fn run_compile(args: &[String]) -> Result<(), CliError> {
    let flags = parse_flags(
        args,
        &[
            "--repo",
            "--task",
            "--task-class",
            "--owner-policy-sha256",
            "--capability-sha256",
            "--status-sha256",
            "--descriptors",
        ],
        &[],
    )?;
    let repository = required_path(&flags, "--repo")?;
    let task = optional_value(&flags, "--task")
        .unwrap_or("orient to the exact current repository state")
        .to_owned();
    if task.is_empty() || task.len() > 64 * 1_024 {
        return Err(CliError::new("task text is empty or too large"));
    }
    let task_class = optional_value(&flags, "--task-class")
        .unwrap_or("repository_orientation")
        .to_owned();
    let owner_policy_sha256 = optional_hash(&flags, "--owner-policy-sha256")?
        .unwrap_or_else(|| Sha256::digest_bytes(b"contextfish.cli-owner-policy.v1"));
    let capability_sha256 = optional_hash(&flags, "--capability-sha256")?
        .unwrap_or_else(|| Sha256::digest_bytes(b"contextfish.cli-capabilities.none.v1"));
    let relevant_status_sha256 = optional_hash(&flags, "--status-sha256")?
        .unwrap_or_else(|| Sha256::digest_bytes(b"contextfish.cli-status.default.v1"));
    let task_sha256 = Sha256::digest_bytes(task.as_bytes());
    let mut policy_versions = BTreeMap::new();
    policy_versions.insert("compiler".to_owned(), COMPILER_SCHEMA_VERSION.to_owned());
    policy_versions.insert("cli".to_owned(), CLI_VERSION.to_owned());
    let world = capture_repository_world(
        &repository,
        RepositoryWorldBindings {
            task_sha256: task_sha256.clone(),
            task_class,
            owner_policy_sha256: owner_policy_sha256.clone(),
            capability_sha256,
            relevant_status_sha256,
            policy_versions,
        },
    )
    .map_err(|_| CliError::new("repository identity capture failed"))?;
    let fixed_pieces = repository_authority_pieces(&world, task_sha256, owner_policy_sha256)?;
    let descriptor_inputs = optional_value(&flags, "--descriptors")
        .map(PathBuf::from)
        .map(load_repository_descriptors)
        .transpose()?
        .unwrap_or_default();
    let compiled = compile(CompileInput {
        world,
        fixed_pieces,
        candidates: descriptor_inputs.candidates,
        hypotheses: Vec::new(),
        forcing_items: Vec::new(),
        observations: Vec::new(),
        actions: descriptor_inputs.actions,
        side_to_move: ArgumentRole::Builder,
        evidence_epoch: 0,
        budgets: BudgetState::default(),
        versions: EngineVersions::default(),
        aggregates: Vec::new(),
        source_snapshot_sha256: None,
    })
    .map_err(|_| CliError::new("repository context compilation failed"))?;
    write_json_stdout(&compiled.pack)
}

fn repository_authority_pieces(
    world: &contextfish::compiler::WorldIdentity,
    task_sha256: Sha256,
    owner_policy_sha256: Sha256,
) -> Result<Vec<Piece>, CliError> {
    let safety_sha256 =
        Sha256::digest_serializable(&("contextfish.cli-safety.v1", owner_policy_sha256.as_hex()))
            .map_err(|_| CliError::new("failed to bind safety policy"))?;
    let git_head_sha256 = Sha256::digest_serializable(&(
        world.git_commit.as_deref(),
        world.git_tree.as_deref(),
        &world.git_root_oids,
    ))
    .map_err(|_| CliError::new("failed to bind Git identity"))?;
    Ok(vec![
        repository_piece(
            "repository:owner-policy",
            owner_policy_sha256,
            Square::new(Lane::A, Maturity::LOCKED),
            PieceRole::King,
            MandatoryClass::OwnerAuthority,
            AuthorityLevel::Owner,
        )?,
        repository_piece(
            "repository:task",
            task_sha256,
            Square::new(Lane::B, Maturity::LOCKED),
            PieceRole::Queen,
            MandatoryClass::OwnerAuthority,
            AuthorityLevel::Owner,
        )?,
        repository_piece(
            "repository:git-head",
            git_head_sha256,
            Square::new(Lane::F, Maturity::ACCEPTED),
            PieceRole::Rook,
            MandatoryClass::AuthoritativeAnchor,
            AuthorityLevel::Direct,
        )?,
        repository_piece(
            "repository:git-status",
            world.status_sha256.clone(),
            Square::new(Lane::F, Maturity::CORROBORATED),
            PieceRole::Bishop,
            MandatoryClass::AuthoritativeAnchor,
            AuthorityLevel::Derived,
        )?,
        repository_piece(
            "repository:current-diff",
            world.tracked_diff_sha256.clone(),
            Square::new(Lane::F, Maturity::TASK_RELEVANT),
            PieceRole::Rook,
            MandatoryClass::CurrentDiff,
            AuthorityLevel::Direct,
        )?,
        repository_piece(
            "repository:safety-policy",
            safety_sha256,
            Square::new(Lane::G, Maturity::LOCKED),
            PieceRole::Rook,
            MandatoryClass::Safety,
            AuthorityLevel::Owner,
        )?,
    ])
}

fn repository_piece(
    id: &str,
    source_sha256: Sha256,
    square: Square,
    role: PieceRole,
    mandatory: MandatoryClass,
    authority: AuthorityLevel,
) -> Result<Piece, CliError> {
    let feature_authority = authority_feature(authority);
    Ok(Piece {
        piece_id: PieceId::new(id).map_err(|_| CliError::new("invalid repository piece ID"))?,
        evidence_id: EvidenceId::new(id)
            .map_err(|_| CliError::new("invalid repository evidence ID"))?,
        source_sha256,
        square,
        role,
        side: ArgumentRole::Builder,
        mandatory: Some(mandatory),
        authority,
        trust: TrustLevel::Trusted,
        estimated_bytes: 0,
        estimated_tokens: 0,
        forcing_ids: BTreeSet::new(),
        eval_features: EvalFeatures {
            authority: feature_authority,
            relevance: 1_000,
            maturity: u32::from(square.maturity.get()),
            directness: feature_authority,
            exact_binding: 1_000,
            ..EvalFeatures::default()
        },
    })
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RepositoryDescriptorFile {
    schema_version: String,
    descriptors: Vec<RepositoryDescriptor>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RepositoryDescriptor {
    descriptor_id: String,
    source_sha256: Sha256,
    square: Square,
    role: PieceRole,
    side: ArgumentRole,
    mandatory: Option<MandatoryClass>,
    authority: AuthorityLevel,
    trust: TrustLevel,
    admission_priority: i32,
    #[serde(default)]
    estimated_bytes: u64,
    #[serde(default)]
    estimated_tokens: u64,
}

#[derive(Default)]
struct RepositoryDescriptorInputs {
    candidates: Vec<Candidate>,
    actions: Vec<Action>,
}

fn load_repository_descriptors(path: PathBuf) -> Result<RepositoryDescriptorInputs, CliError> {
    let bytes = read_bounded_file(&path, MAX_DESCRIPTOR_FILE_BYTES)?;
    let mut file = serde_json::from_slice::<RepositoryDescriptorFile>(&bytes)
        .map_err(|_| CliError::new("invalid repository descriptor schema"))?;
    if file.schema_version != REPOSITORY_DESCRIPTOR_SCHEMA || file.descriptors.len() > 4_096 {
        return Err(CliError::new(
            "unsupported or oversized repository descriptors",
        ));
    }
    file.descriptors
        .sort_by(|left, right| left.descriptor_id.cmp(&right.descriptor_id));
    let mut seen = BTreeSet::new();
    let mut inputs = RepositoryDescriptorInputs {
        candidates: Vec::with_capacity(file.descriptors.len()),
        actions: Vec::with_capacity(file.descriptors.len()),
    };
    for descriptor in file.descriptors {
        if !seen.insert(descriptor.descriptor_id.clone()) {
            return Err(CliError::new("duplicate repository descriptor ID"));
        }
        let action_id = ActionId::new(descriptor.descriptor_id.clone())
            .map_err(|_| CliError::new("invalid repository descriptor ID"))?;
        let piece_id = PieceId::new(descriptor.descriptor_id.clone())
            .map_err(|_| CliError::new("invalid repository descriptor ID"))?;
        let evidence_id = EvidenceId::new(descriptor.descriptor_id.clone())
            .map_err(|_| CliError::new("invalid repository descriptor ID"))?;
        let candidate_id = CandidateId::new(descriptor.descriptor_id)
            .map_err(|_| CliError::new("invalid repository descriptor ID"))?;
        let authority = authority_feature(descriptor.authority);
        inputs.candidates.push(Candidate {
            candidate_id,
            piece: Piece {
                piece_id,
                evidence_id,
                source_sha256: descriptor.source_sha256.clone(),
                square: descriptor.square,
                role: descriptor.role,
                side: descriptor.side,
                mandatory: descriptor.mandatory,
                authority: descriptor.authority,
                trust: descriptor.trust,
                estimated_bytes: descriptor.estimated_bytes,
                estimated_tokens: descriptor.estimated_tokens,
                forcing_ids: BTreeSet::new(),
                eval_features: EvalFeatures {
                    authority,
                    relevance: 500,
                    maturity: u32::from(descriptor.square.maturity.get()),
                    exact_binding: 1_000,
                    directness: authority,
                    untrusted_penalty: u32::from(descriptor.trust == TrustLevel::Untrusted) * 1_000,
                    ..EvalFeatures::default()
                },
            },
            admission_priority: descriptor.admission_priority,
            action_ids: BTreeSet::from([action_id.clone()]),
        });
        inputs.actions.push(Action {
            action_id,
            kind: ActionKind::Inspect,
            actor: ArgumentRole::Builder,
            target: Some(descriptor.square),
            source_piece_id: None,
            mandatory: descriptor.mandatory,
            forcing_id: None,
            authority: descriptor.authority,
            reduction_exempt: descriptor.mandatory.is_some(),
            expected_epoch: 0,
            precondition_sha256: descriptor.source_sha256,
            cost: ActionCost {
                actions: 1,
                tokens: descriptor.estimated_tokens,
                spend_micros: 0,
            },
            effect: ActionEffect::default(),
            forecasts: Vec::new(),
        });
    }
    Ok(inputs)
}

const fn authority_feature(authority: AuthorityLevel) -> u32 {
    match authority {
        AuthorityLevel::Untrusted => 0,
        AuthorityLevel::Informational => 250,
        AuthorityLevel::Derived => 500,
        AuthorityLevel::Direct => 750,
        AuthorityLevel::Owner => 1_000,
    }
}

fn run_analyze(args: &[String]) -> Result<(), CliError> {
    let flags = parse_flags(
        args,
        &[
            "--pack",
            "--mode",
            "--nodes",
            "--action-limit",
            "--searchmove",
        ],
        &["--searchmove"],
    )?;
    let pack = read_pack(&required_path(&flags, "--pack")?)?;
    let mode = match optional_value(&flags, "--mode").unwrap_or("verification") {
        "verification" => SearchMode::Verification,
        "acquisition" => SearchMode::Acquisition,
        _ => return Err(CliError::new("invalid analysis mode")),
    };
    let nodes = optional_u64(&flags, "--nodes")?.unwrap_or(100_000);
    let action_limit = optional_u32(&flags, "--action-limit")?.unwrap_or(u32::MAX);
    let searchmoves = flags
        .get("--searchmove")
        .into_iter()
        .flatten()
        .map(|value| {
            contextfish::model::ActionId::new(value.clone())
                .map_err(|_| CliError::new("invalid searchmove action ID"))
        })
        .collect::<Result<Vec<_>, _>>()?;
    let mut session = CeiSession::new();
    session
        .install_position("cli-position", Some(Box::new(pack)), None)
        .map_err(|_| CliError::new("invalid context pack"))?;
    let job = session
        .prepare_search(
            mode,
            contextfish::protocol::GoLimits {
                action_limit,
                hard_time_ms: 86_400_000,
                node_limit: nodes,
                soft_time_ms: 86_400_000,
            },
            searchmoves,
        )
        .map_err(|_| CliError::new("invalid analysis request"))?;
    let mut engine = SearchEngine::default();
    let mut result = engine
        .search(&job.position, &job.request, &CancellationToken::new())
        .map_err(|_| CliError::new("analysis failed"))?;
    if let Some(pack_sha256) = job.pack_sha256 {
        result
            .bind_pack_sha256(pack_sha256)
            .map_err(|_| CliError::new("failed to bind analysis result to pack"))?;
    }
    result
        .validate_result_sha256()
        .map_err(|_| CliError::new("analysis result hash validation failed"))?;
    let response = BestmoveResponse::from_result("cli-analyze", &result, job.position.budgets);
    write_json_stdout(&response)
}

fn run_display(args: &[String]) -> Result<(), CliError> {
    let flags = parse_flags(args, &["--pack"], &[])?;
    let pack = read_pack(&required_path(&flags, "--pack")?)?;
    let mut session = CeiSession::new();
    session
        .install_position("cli-position", Some(Box::new(pack)), None)
        .map_err(|_| CliError::new("invalid context pack"))?;
    let display = session
        .display_response("cli-display")
        .map_err(|_| CliError::new("display failed"))?;
    write_human_board(&display)
}

fn write_human_board(display: &DisplayResponse) -> Result<(), CliError> {
    let mut text = String::new();
    writeln!(&mut text, "ContextFish board").map_err(|_| CliError::new("display failed"))?;
    writeln!(&mut text, "position {}", display.position_sha256)
        .map_err(|_| CliError::new("display failed"))?;
    writeln!(&mut text, "world    {}", display.world_sha256)
        .map_err(|_| CliError::new("display failed"))?;
    writeln!(&mut text, "policy   {}", display.policy_sha256)
        .map_err(|_| CliError::new("display failed"))?;
    for entry in &display.board {
        writeln!(
            &mut text,
            "{:<3} {}",
            entry.square,
            entry.piece_id.as_deref().unwrap_or(".")
        )
        .map_err(|_| CliError::new("display failed"))?;
    }
    let mut stdout = io::stdout().lock();
    stdout
        .write_all(text.as_bytes())
        .and_then(|()| stdout.flush())
        .map_err(|_| CliError::new("failed to write display"))
}

fn run_bench(args: &[String]) -> Result<(), CliError> {
    let flags = parse_flags(args, &["--corpus", "--repeat", "--nodes"], &[])?;
    let config = BenchConfig::new(
        required_path(&flags, "--corpus")?,
        optional_u32(&flags, "--repeat")?.unwrap_or(2),
        optional_u64(&flags, "--nodes")?.unwrap_or(4_096),
    );
    let report = run_contextbench(&config).map_err(|_| CliError::new("ContextBench failed"))?;
    write_json_stdout(&report)
}

#[derive(Serialize)]
#[serde(deny_unknown_fields)]
struct LedgerSummary {
    schema_version: &'static str,
    project_sha256: Sha256,
    record_count: u64,
    total_bytes: u64,
    stats: LedgerStats,
}

fn run_ledger(args: &[String]) -> Result<(), CliError> {
    let flags = parse_flags(args, &["--snapshot"], &[])?;
    let bytes = read_bounded_file(&required_path(&flags, "--snapshot")?, MAX_CLI_JSON_BYTES)?;
    let snapshot = serde_json::from_slice::<LedgerSnapshot>(&bytes)
        .map_err(|_| CliError::new("invalid ledger snapshot schema"))?;
    let ledger = Ledger::from_snapshot(snapshot)
        .map_err(|_| CliError::new("ledger snapshot validation failed"))?;
    let summary = LedgerSummary {
        schema_version: contextfish::ledger::LEDGER_SCHEMA_VERSION,
        project_sha256: ledger.snapshot().project_sha256,
        record_count: ledger.len() as u64,
        total_bytes: ledger.total_bytes(),
        stats: ledger.stats(),
    };
    write_json_stdout(&summary)
}

fn run_cei() -> Result<(), CliError> {
    let stdin = io::stdin();
    let mut input = BufReader::new(stdin);
    let output = Arc::new(Mutex::new(BufWriter::new(io::stdout())));
    let engine = Arc::new(Mutex::new(SearchEngine::default()));
    let mut session = CeiSession::new();
    let mut active: Option<ActiveSearch> = None;

    loop {
        reap_finished_search(&mut active, &output);
        let line = match read_bounded_record(&mut input)
            .map_err(|_| CliError::new("failed to read CEI input"))?
        {
            RecordRead::Eof => break,
            RecordRead::TooLong => {
                emit_shared(
                    &output,
                    &ErrorResponse::new(
                        "invalid-request",
                        ErrorCode::LineTooLong,
                        "CEI request exceeds the line limit",
                    ),
                );
                continue;
            }
            RecordRead::Line(line) => line,
        };
        let request = match decode_request_line(&line) {
            Ok(request) => request,
            Err(error) => {
                emit_shared(
                    &output,
                    &ErrorResponse::from_error("invalid-request", &error),
                );
                continue;
            }
        };
        reap_finished_search(&mut active, &output);
        match request {
            CeiRequest::Hello { request_id, .. } => {
                emit_shared(&output, &session.hello_response(request_id));
            }
            CeiRequest::Position {
                request_id,
                pack,
                shadow_snapshot,
                ..
            } => {
                if active.is_some() {
                    emit_busy(&output, request_id);
                    continue;
                }
                match session.install_position(request_id.clone(), pack, shadow_snapshot) {
                    Ok(response) => emit_shared(&output, &response),
                    Err(error) => {
                        emit_shared(&output, &ErrorResponse::from_error(request_id, &error))
                    }
                }
            }
            CeiRequest::Setoption {
                request_id,
                name,
                value,
                ..
            } => {
                if active.is_some() {
                    emit_busy(&output, request_id);
                    continue;
                }
                match session.set_option(request_id.clone(), &name, value) {
                    Ok(response) => emit_shared(&output, &response),
                    Err(error) => {
                        emit_shared(&output, &ErrorResponse::from_error(request_id, &error))
                    }
                }
            }
            CeiRequest::Go {
                request_id,
                mode,
                limits,
                searchmoves,
                ..
            } => {
                if active.is_some() {
                    emit_busy(&output, request_id);
                    continue;
                }
                match session.prepare_search(mode, limits, searchmoves) {
                    Ok(job) => {
                        active = Some(spawn_search(
                            request_id,
                            job,
                            Arc::clone(&engine),
                            Arc::clone(&output),
                        ));
                    }
                    Err(error) => {
                        emit_shared(&output, &ErrorResponse::from_error(request_id, &error))
                    }
                }
            }
            CeiRequest::Stop {
                request_id,
                target_request_id,
                ..
            } => match &active {
                Some(search)
                    if request_targeted_search_cancellation(
                        &search.request_id,
                        &target_request_id,
                        &search.lifecycle,
                    ) =>
                {
                    search.cancellation.cancel();
                    emit_shared(
                        &output,
                        &StoppedResponse::new(request_id, target_request_id),
                    );
                }
                _ => emit_shared(
                    &output,
                    &ErrorResponse::new(
                        request_id,
                        ErrorCode::InvalidRequest,
                        "stop target request is not active",
                    ),
                ),
            },
            CeiRequest::Bench {
                request_id,
                corpus,
                repeat,
                nodes,
                ..
            } => {
                if active.is_some() {
                    emit_busy(&output, request_id);
                    continue;
                }
                let config = BenchConfig::new(PathBuf::from(corpus), repeat, nodes);
                match run_contextbench(&config) {
                    Ok(report) => {
                        emit_shared(&output, &BenchResponse::new(request_id, report));
                    }
                    Err(_) => emit_shared(
                        &output,
                        &ErrorResponse::new(
                            request_id,
                            ErrorCode::BenchFailed,
                            "ContextBench failed",
                        ),
                    ),
                }
            }
            CeiRequest::Display { request_id, .. } => {
                match session.display_response(request_id.clone()) {
                    Ok(response) => emit_shared(&output, &response),
                    Err(error) => {
                        emit_shared(&output, &ErrorResponse::from_error(request_id, &error))
                    }
                }
            }
        }
    }

    if let Some(search) = active.take() {
        search.cancellation.cancel();
        let _ = search.handle.join();
    }
    Ok(())
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
#[repr(u8)]
enum SearchLifecycle {
    Running,
    CancelRequested,
    Completed,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum SearchCompletion {
    Normal,
    Canceled,
}

struct ActiveSearch {
    request_id: String,
    cancellation: CancellationToken,
    lifecycle: Arc<AtomicU8>,
    handle: JoinHandle<()>,
}

fn request_targeted_search_cancellation(
    active_request_id: &str,
    target_request_id: &str,
    lifecycle: &AtomicU8,
) -> bool {
    if active_request_id != target_request_id {
        return false;
    }
    lifecycle
        .compare_exchange(
            SearchLifecycle::Running as u8,
            SearchLifecycle::CancelRequested as u8,
            Ordering::AcqRel,
            Ordering::Acquire,
        )
        .is_ok()
}

fn claim_search_completion(lifecycle: &AtomicU8) -> SearchCompletion {
    match lifecycle.swap(SearchLifecycle::Completed as u8, Ordering::AcqRel) {
        value if value == SearchLifecycle::Running as u8 => SearchCompletion::Normal,
        value if value == SearchLifecycle::CancelRequested as u8 => SearchCompletion::Canceled,
        _ => {
            debug_assert!(false, "search completion may only be claimed once");
            SearchCompletion::Canceled
        }
    }
}

fn spawn_search(
    request_id: String,
    job: contextfish::protocol::SearchJob,
    engine: Arc<Mutex<SearchEngine>>,
    output: Arc<Mutex<BufWriter<io::Stdout>>>,
) -> ActiveSearch {
    let cancellation = CancellationToken::new();
    let lifecycle = Arc::new(AtomicU8::new(SearchLifecycle::Running as u8));
    let worker_lifecycle = Arc::clone(&lifecycle);
    let worker_cancellation = cancellation.clone();
    let worker_request_id = request_id.clone();
    let handle = thread::spawn(move || {
        let progress_output = Arc::clone(&output);
        let progress_request_id = worker_request_id.clone();
        let mut observer = move |progress: &contextfish::model::SearchProgress| {
            emit_shared(
                &progress_output,
                &InfoResponse::from_progress(progress_request_id.clone(), progress),
            );
        };
        let result = match engine.lock() {
            Ok(mut engine) => engine.search_with_observer(
                &job.position,
                &job.request,
                &worker_cancellation,
                &mut observer,
            ),
            Err(_) => {
                claim_search_completion(&worker_lifecycle);
                emit_shared(
                    &output,
                    &ErrorResponse::new(
                        worker_request_id,
                        ErrorCode::Internal,
                        "search engine state is unavailable",
                    ),
                );
                return;
            }
        };
        match result {
            Ok(mut result) => {
                let completion = claim_search_completion(&worker_lifecycle);
                let cancellation_binding = if completion == SearchCompletion::Canceled {
                    result.termination = SearchTermination::Canceled;
                    result.recomputed_result_sha256().map(|digest| {
                        result.result_sha256 = digest;
                    })
                } else {
                    Ok(())
                };
                let binding = cancellation_binding
                    .and_then(|()| match job.pack_sha256 {
                        Some(pack_sha256) => result.bind_pack_sha256(pack_sha256),
                        None => Ok(()),
                    })
                    .and_then(|()| result.validate_result_sha256());
                if binding.is_err() {
                    emit_shared(
                        &output,
                        &ErrorResponse::new(
                            worker_request_id,
                            ErrorCode::Internal,
                            "search result hash validation failed",
                        ),
                    );
                } else {
                    emit_shared(
                        &output,
                        &BestmoveResponse::from_result(
                            worker_request_id,
                            &result,
                            job.position.budgets,
                        ),
                    );
                }
            }
            Err(_) => {
                claim_search_completion(&worker_lifecycle);
                emit_shared(
                    &output,
                    &ErrorResponse::new(
                        worker_request_id,
                        ErrorCode::SearchFailed,
                        "search failed",
                    ),
                );
            }
        }
    });
    ActiveSearch {
        request_id,
        cancellation,
        lifecycle,
        handle,
    }
}

fn reap_finished_search(
    active: &mut Option<ActiveSearch>,
    output: &Arc<Mutex<BufWriter<io::Stdout>>>,
) {
    if !active.as_ref().is_some_and(|search| {
        search.lifecycle.load(Ordering::Acquire) == SearchLifecycle::Completed as u8
            || search.handle.is_finished()
    }) {
        return;
    }
    let Some(search) = active.take() else {
        return;
    };
    let request_id = search.request_id.clone();
    if search.handle.join().is_err() {
        emit_shared(
            output,
            &ErrorResponse::new(request_id, ErrorCode::Internal, "search worker failed"),
        );
    }
}

fn emit_busy(output: &Arc<Mutex<BufWriter<io::Stdout>>>, request_id: String) {
    emit_shared(
        output,
        &ErrorResponse::new(
            request_id,
            ErrorCode::Busy,
            "a search request is already active",
        ),
    );
}

fn emit_shared<T: Serialize>(output: &Arc<Mutex<BufWriter<io::Stdout>>>, response: &T) {
    let bytes = match encode_response_line(response) {
        Ok(bytes) => bytes,
        Err(error) => {
            let fallback = ErrorResponse::from_error("response-error", &error);
            match encode_response_line(&fallback) {
                Ok(bytes) => bytes,
                Err(_) => return,
            }
        }
    };
    if let Ok(mut output) = output.lock() {
        let _ = output.write_all(&bytes).and_then(|()| output.flush());
    }
}

enum RecordRead {
    Eof,
    Line(Vec<u8>),
    TooLong,
}

fn read_bounded_record(reader: &mut impl BufRead) -> io::Result<RecordRead> {
    let mut line = Vec::new();
    let mut too_long = false;
    loop {
        let available = reader.fill_buf()?;
        if available.is_empty() {
            return if too_long {
                Ok(RecordRead::TooLong)
            } else if line.is_empty() {
                Ok(RecordRead::Eof)
            } else {
                Ok(RecordRead::Line(line))
            };
        }
        let newline = available.iter().position(|byte| *byte == b'\n');
        let consumed = newline.map_or(available.len(), |index| index + 1);
        if !too_long {
            if line.len().saturating_add(consumed) > MAX_CEI_LINE_BYTES + 2 {
                too_long = true;
                line.clear();
            } else {
                line.extend_from_slice(&available[..consumed]);
            }
        }
        reader.consume(consumed);
        if newline.is_some() {
            return if too_long {
                Ok(RecordRead::TooLong)
            } else {
                Ok(RecordRead::Line(line))
            };
        }
    }
}

fn read_pack(path: &Path) -> Result<ContextPack, CliError> {
    let bytes = read_bounded_file(path, MAX_CLI_JSON_BYTES)?;
    let pack = serde_json::from_slice::<ContextPack>(&bytes)
        .map_err(|_| CliError::new("invalid context pack schema"))?;
    pack.validate()
        .map_err(|_| CliError::new("context pack validation failed"))?;
    Ok(pack)
}

fn read_bounded_file(path: &Path, limit: usize) -> Result<Vec<u8>, CliError> {
    let file = File::open(path).map_err(|_| CliError::new("failed to open input file"))?;
    let mut bytes = Vec::new();
    file.take(limit as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| CliError::new("failed to read input file"))?;
    if bytes.len() > limit {
        return Err(CliError::new("input file exceeds the size limit"));
    }
    Ok(bytes)
}

fn write_json_stdout<T: Serialize>(value: &T) -> Result<(), CliError> {
    let mut bytes = serde_json::to_vec(value)
        .map_err(|_| CliError::new("failed to serialize command result"))?;
    if bytes.len() > MAX_CLI_JSON_BYTES {
        return Err(CliError::new("command result exceeds the output limit"));
    }
    bytes.push(b'\n');
    let mut stdout = io::stdout().lock();
    stdout
        .write_all(&bytes)
        .and_then(|()| stdout.flush())
        .map_err(|_| CliError::new("failed to write command result"))
}

fn parse_flags(
    args: &[String],
    allowed: &[&str],
    repeatable: &[&str],
) -> Result<BTreeMap<String, Vec<String>>, CliError> {
    let allowed = allowed.iter().copied().collect::<BTreeSet<_>>();
    let repeatable = repeatable.iter().copied().collect::<BTreeSet<_>>();
    let mut output = BTreeMap::<String, Vec<String>>::new();
    let mut index = 0;
    while index < args.len() {
        let flag = args[index].as_str();
        if !allowed.contains(flag) {
            return Err(CliError::new("unknown or misplaced command option"));
        }
        let value = args
            .get(index + 1)
            .ok_or_else(|| CliError::new("command option is missing its value"))?;
        let values = output.entry(flag.to_owned()).or_default();
        if !values.is_empty() && !repeatable.contains(flag) {
            return Err(CliError::new("duplicate command option"));
        }
        values.push(value.clone());
        index += 2;
    }
    Ok(output)
}

fn required_path(flags: &BTreeMap<String, Vec<String>>, name: &str) -> Result<PathBuf, CliError> {
    optional_value(flags, name)
        .map(PathBuf::from)
        .ok_or_else(|| CliError::new("required path option is missing"))
}

fn optional_value<'a>(flags: &'a BTreeMap<String, Vec<String>>, name: &str) -> Option<&'a str> {
    flags
        .get(name)
        .and_then(|values| values.first())
        .map(String::as_str)
}

fn optional_hash(
    flags: &BTreeMap<String, Vec<String>>,
    name: &str,
) -> Result<Option<Sha256>, CliError> {
    optional_value(flags, name)
        .map(|value| {
            Sha256::from_hex(value.to_owned()).map_err(|_| CliError::new("invalid SHA-256 option"))
        })
        .transpose()
}

fn optional_u64(
    flags: &BTreeMap<String, Vec<String>>,
    name: &str,
) -> Result<Option<u64>, CliError> {
    optional_value(flags, name)
        .map(|value| {
            value
                .parse::<u64>()
                .map_err(|_| CliError::new("invalid unsigned integer option"))
        })
        .transpose()
}

fn optional_u32(
    flags: &BTreeMap<String, Vec<String>>,
    name: &str,
) -> Result<Option<u32>, CliError> {
    optional_value(flags, name)
        .map(|value| {
            value
                .parse::<u32>()
                .map_err(|_| CliError::new("invalid unsigned integer option"))
        })
        .transpose()
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
struct CliError {
    message: &'static str,
}

impl CliError {
    const fn new(message: &'static str) -> Self {
        Self { message }
    }
}

impl fmt::Display for CliError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.message)
    }
}

impl std::error::Error for CliError {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bounded_reader_discards_one_oversized_record_and_recovers() {
        let mut input = vec![b'x'; MAX_CEI_LINE_BYTES + 3];
        input.extend_from_slice(b"\n");
        input.extend_from_slice(
            br#"{"command":"hello","protocol":"contextfish.cei.v1","request_id":"next"}"#,
        );
        input.push(b'\n');
        let mut reader = BufReader::new(input.as_slice());
        assert!(matches!(
            read_bounded_record(&mut reader).expect("reader succeeds"),
            RecordRead::TooLong
        ));
        let RecordRead::Line(next) =
            read_bounded_record(&mut reader).expect("reader recovers at the next record")
        else {
            panic!("expected a second bounded line");
        };
        assert!(matches!(
            decode_request_line(&next).expect("second line remains intact"),
            CeiRequest::Hello { .. }
        ));
    }

    #[test]
    fn flag_parser_rejects_unknowns_and_nonrepeat_duplicates() {
        assert!(parse_flags(&["--unknown".into(), "x".into()], &["--pack"], &[]).is_err());
        assert!(
            parse_flags(
                &["--pack".into(), "a".into(), "--pack".into(), "b".into(),],
                &["--pack"],
                &[],
            )
            .is_err()
        );
    }

    #[test]
    fn search_lifecycle_serializes_stop_and_completion_races() {
        let stop_wins = AtomicU8::new(SearchLifecycle::Running as u8);
        assert!(!request_targeted_search_cancellation(
            "active", "wrong", &stop_wins
        ));
        assert_eq!(
            stop_wins.load(Ordering::Acquire),
            SearchLifecycle::Running as u8
        );
        assert!(request_targeted_search_cancellation(
            "active", "active", &stop_wins
        ));
        assert_eq!(
            claim_search_completion(&stop_wins),
            SearchCompletion::Canceled
        );
        assert!(!request_targeted_search_cancellation(
            "active", "active", &stop_wins
        ));

        let completion_wins = AtomicU8::new(SearchLifecycle::Running as u8);
        assert_eq!(
            claim_search_completion(&completion_wins),
            SearchCompletion::Normal
        );
        assert!(!request_targeted_search_cancellation(
            "active",
            "active",
            &completion_wins
        ));
    }
}
