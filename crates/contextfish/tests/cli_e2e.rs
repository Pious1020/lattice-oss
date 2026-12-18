use std::collections::BTreeSet;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{ChildStdin, Command, Output, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::mpsc;
use std::thread;
use std::time::{Duration, Instant};

use contextfish::compiler::ContextPack;
use contextfish::identity::Sha256;
use contextfish::model::{ActionId, PieceId};

static SCRATCH_SEQUENCE: AtomicU64 = AtomicU64::new(0);

struct ScratchRepository {
    path: PathBuf,
}

impl ScratchRepository {
    fn new() -> Self {
        let sequence = SCRATCH_SEQUENCE.fetch_add(1, Ordering::Relaxed);
        let scratch_root = std::env::temp_dir()
            .canonicalize()
            .unwrap_or_else(|_| std::env::temp_dir());
        let path = scratch_root.join(format!(
            "contextfish-cli-e2e-{}-{sequence}",
            std::process::id()
        ));
        fs::create_dir(&path).expect("create isolated test repository");
        let repository = Self { path };
        repository.git(&["init", "-q"]);
        repository.git(&["config", "user.email", "contextfish@example.invalid"]);
        repository.git(&["config", "user.name", "ContextFish Test"]);
        fs::write(repository.path.join("tracked.txt"), b"committed\n")
            .expect("write tracked fixture");
        repository.git(&["add", "tracked.txt"]);
        repository.git(&["commit", "-q", "-m", "fixture"]);
        fs::write(repository.path.join("tracked.txt"), b"dirty current diff\n")
            .expect("create current tracked diff");
        repository
    }

    fn git(&self, args: &[&str]) {
        let status = Command::new("git")
            .arg("--no-optional-locks")
            .arg("-C")
            .arg(&self.path)
            .args(args)
            .env("GIT_NO_LAZY_FETCH", "1")
            .env("GIT_TERMINAL_PROMPT", "0")
            .status()
            .expect("run Git fixture command");
        assert!(status.success(), "Git fixture command failed");
    }
}

impl Drop for ScratchRepository {
    fn drop(&mut self) {
        let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
        let remover = manifest.join("../../scripts/ci/safe_remove.py");
        let allowed_root = std::env::temp_dir()
            .canonicalize()
            .unwrap_or_else(|_| std::env::temp_dir());
        let _ = Command::new("python3")
            .arg(remover)
            .arg("--target")
            .arg(&self.path)
            .arg("--allowed-root")
            .arg(allowed_root)
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
}

fn contextfish(args: &[&str]) -> Output {
    Command::new(env!("CARGO_BIN_EXE_contextfish"))
        .args(args)
        .env("GIT_NO_LAZY_FETCH", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .output()
        .expect("run ContextFish binary")
}

fn send_request(stdin: &mut ChildStdin, value: &serde_json::Value) {
    serde_json::to_writer(&mut *stdin, value).expect("serialize CEI request");
    stdin.write_all(b"\n").expect("terminate CEI request");
    stdin.flush().expect("flush CEI request");
}

fn receive_response(receiver: &mpsc::Receiver<String>, deadline: Instant) -> serde_json::Value {
    let remaining = deadline.saturating_duration_since(Instant::now());
    let line = receiver
        .recv_timeout(remaining)
        .expect("CEI response arrives before the test deadline");
    serde_json::from_str(&line).expect("CEI response is JSON")
}

#[test]
fn compile_repo_emits_meaningful_body_free_exact_pack() {
    let repository = ScratchRepository::new();
    let descriptor_path = repository.path.join("descriptors.json");
    let descriptor_sha256 = Sha256::digest_bytes(b"descriptor source");
    let offboard_descriptor_sha256 = Sha256::digest_bytes(b"offboard descriptor source");
    fs::write(
        &descriptor_path,
        format!(
            concat!(
                "{{\"schema_version\":\"contextfish.repository-descriptors.v1\",",
                "\"descriptors\":[{{",
                "\"descriptor_id\":\"user:descriptor\",",
                "\"source_sha256\":\"{}\",",
                "\"square\":{{\"lane\":\"C\",\"maturity\":3}},",
                "\"role\":\"bishop\",\"side\":\"builder\",",
                "\"mandatory\":null,\"authority\":\"direct\",",
                "\"trust\":\"trusted\",\"admission_priority\":500,",
                "\"estimated_bytes\":1024,\"estimated_tokens\":321",
                "}},{{",
                "\"descriptor_id\":\"user:offboard\",",
                "\"source_sha256\":\"{}\",",
                "\"square\":{{\"lane\":\"C\",\"maturity\":3}},",
                "\"role\":\"bishop\",\"side\":\"builder\",",
                "\"mandatory\":null,\"authority\":\"direct\",",
                "\"trust\":\"trusted\",\"admission_priority\":400",
                "}}]}}"
            ),
            descriptor_sha256, offboard_descriptor_sha256
        ),
    )
    .expect("write body-free descriptor fixture");

    let task_body = "diagnose a private task body";
    let output = contextfish(&[
        "compile",
        "--repo",
        repository.path.to_str().expect("temporary path is UTF-8"),
        "--task",
        task_body,
        "--descriptors",
        descriptor_path.to_str().expect("descriptor path is UTF-8"),
    ]);
    assert!(
        output.status.success(),
        "compile failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    assert!(
        output.stderr.is_empty(),
        "successful compile is quiet on stderr"
    );
    assert_eq!(
        output.stdout.iter().filter(|byte| **byte == b'\n').count(),
        1
    );
    let pack: ContextPack =
        serde_json::from_slice(&output.stdout).expect("stdout is one ContextPack document");
    pack.validate().expect("CLI pack validates exactly");
    let descriptor_action_id =
        ActionId::new("user:descriptor").expect("descriptor action ID is valid");
    let descriptor_action = pack
        .position
        .actions
        .get(&descriptor_action_id)
        .expect("repository descriptor has a bounded inspect action");
    assert_eq!(
        descriptor_action.source_piece_id.as_ref(),
        Some(&PieceId::new("user:descriptor").expect("descriptor piece ID is valid"))
    );
    assert_eq!(descriptor_action.precondition_sha256, descriptor_sha256);
    assert_eq!(descriptor_action.cost.tokens, 321);
    assert!(descriptor_action.effect.piece_changes.is_empty());
    let offboard_action = pack
        .position
        .actions
        .get(&ActionId::new("user:offboard").expect("off-board action ID is valid"))
        .expect("off-board descriptor retains its inspect action");
    assert!(offboard_action.source_piece_id.is_none());
    assert_eq!(
        offboard_action.precondition_sha256,
        offboard_descriptor_sha256
    );
    assert!(offboard_action.effect.piece_changes.is_empty());
    assert!(pack.position.action_is_legal(offboard_action));
    let mut forged_snapshot_binding = pack.clone();
    forged_snapshot_binding.source_snapshot_sha256 = Some(Sha256::digest_bytes(b"forged"));
    assert!(
        forged_snapshot_binding.validate().is_err(),
        "repository packs reject a shadow source-snapshot binding"
    );

    let piece_ids = pack
        .position
        .pieces
        .keys()
        .map(ToString::to_string)
        .collect::<BTreeSet<_>>();
    for required in [
        "repository:owner-policy",
        "repository:task",
        "repository:git-head",
        "repository:git-status",
        "repository:current-diff",
        "repository:safety-policy",
        "user:descriptor",
    ] {
        assert!(piece_ids.contains(required), "missing {required}");
    }
    let serialized = String::from_utf8(output.stdout).expect("pack JSON is UTF-8");
    assert!(!serialized.contains(task_body));
    assert!(!serialized.contains(repository.path.to_string_lossy().as_ref()));
    assert!(!serialized.contains(descriptor_path.to_string_lossy().as_ref()));

    let pack_path = repository.path.join("compiled-pack.json");
    fs::write(&pack_path, serialized.as_bytes()).expect("write compiled pack for analysis");
    let analysis = contextfish(&[
        "analyze",
        "--pack",
        pack_path.to_str().expect("pack path is UTF-8"),
        "--mode",
        "acquisition",
        "--nodes",
        "64",
        "--action-limit",
        "1",
        "--searchmove",
        "user:descriptor",
    ]);
    assert!(
        analysis.status.success(),
        "analysis failed: {}",
        String::from_utf8_lossy(&analysis.stderr)
    );
    assert!(
        analysis.stderr.is_empty(),
        "successful analysis is quiet on stderr"
    );
    let response: serde_json::Value =
        serde_json::from_slice(&analysis.stdout).expect("analysis emits one JSON response");
    assert_eq!(response["response"], "bestmove");
    assert_eq!(response["outcome"]["kind"], "actions");
    assert_eq!(
        response["outcome"]["ranked_action_ids"],
        serde_json::json!(["user:descriptor"])
    );
    assert!(response["pack_sha256"].is_string());
    assert!(response["result_sha256"].is_string());
}

#[test]
fn display_is_a_human_readable_complete_board_without_paths() {
    let repository = ScratchRepository::new();
    let compile = contextfish(&[
        "compile",
        "--repo",
        repository.path.to_str().expect("temporary path is UTF-8"),
    ]);
    assert!(compile.status.success());
    let pack_path = repository.path.join("pack.json");
    fs::write(&pack_path, &compile.stdout).expect("write generated pack");
    let display = contextfish(&[
        "display",
        "--pack",
        pack_path.to_str().expect("temporary path is UTF-8"),
    ]);
    assert!(display.status.success());
    let text = String::from_utf8(display.stdout).expect("display is UTF-8");
    assert!(text.starts_with("ContextFish board\n"));
    assert_eq!(
        text.lines()
            .filter(|line| {
                line.as_bytes().first().is_some_and(u8::is_ascii_uppercase)
                    && line.as_bytes().get(1).is_some_and(u8::is_ascii_digit)
            })
            .count(),
        64
    );
    assert!(text.contains("repository:owner-policy"));
    assert!(!text.contains(repository.path.to_string_lossy().as_ref()));
}

#[test]
fn cei_targeted_stop_is_concurrent_and_returns_canceled_bestmove() {
    let deadline = Instant::now() + Duration::from_secs(60);
    let mut descriptors = Vec::new();
    let mut action_ids = Vec::new();
    // This stays below the compiler and CEI line byte limits while exercising
    // a large descriptor legality frontier.
    for index in 0..3200 {
        let action_id = format!("t.{index:04}");
        action_ids.push(action_id.clone());
        descriptors.push(serde_json::json!({
            "action_id": action_id,
            "approval_required": false,
            "category": "i",
            "produced_artifact_types": [],
            "provider_id": "p",
            "required_capabilities": [],
            "required_containment": "c",
            "required_evidence": [],
            "risk_class": "low",
            "timeout_milliseconds": 1000,
            "tool_id": action_id,
            "tool_version": "1"
        }));
    }
    let snapshot = serde_json::json!({
        "schema_version": "contextfish-shadow-request.v1",
        "request_sha256": Sha256::digest_bytes(b"concurrent stop request"),
        "registry_fingerprint": Sha256::digest_bytes(b"concurrent stop registry"),
        "policy_version": "contextfish-policy@1",
        "attachment_hashes": [],
        "requirements": [],
        "facts": [],
        "descriptors": descriptors
    });
    let mut child = Command::new(env!("CARGO_BIN_EXE_contextfish"))
        .arg("cei")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .expect("spawn CEI process");
    let mut stdin = child.stdin.take().expect("CEI stdin is piped");
    let stdout = child.stdout.take().expect("CEI stdout is piped");
    let (sender, receiver) = mpsc::channel();
    let reader = thread::spawn(move || {
        for line in BufReader::new(stdout).lines() {
            let Ok(line) = line else {
                break;
            };
            if sender.send(line).is_err() {
                break;
            }
        }
    });

    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "hello",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-hello"
        }),
    );
    let hello = receive_response(&receiver, deadline);
    assert_eq!(hello["response"], "ready");
    assert_eq!(hello["ready_for"], "hello");

    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "position",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-position",
            "shadow_snapshot": snapshot
        }),
    );
    let position = receive_response(&receiver, deadline);
    assert_eq!(position["response"], "ready");
    assert_eq!(position["ready_for"], "position");

    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "setoption",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-option",
            "name": "acquisition_horizon",
            "value": 1
        }),
    );
    let option = receive_response(&receiver, deadline);
    assert_eq!(option["response"], "ready");
    assert_eq!(option["ready_for"], "setoption");

    let first_searchmoves: Vec<_> = action_ids.iter().take(512).cloned().collect();
    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "go",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-go-wrong-target",
            "mode": "acquisition",
            "limits": {
                "action_limit": 1,
                "hard_time_ms": 10000,
                "node_limit": 100000,
                "soft_time_ms": 10000
            },
            "searchmoves": first_searchmoves
        }),
    );
    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "stop",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-stop-wrong",
            "target_request_id": "missing-go"
        }),
    );
    let mut wrong_stop = None;
    let mut uncanceled_bestmove = None;
    while wrong_stop.is_none() || uncanceled_bestmove.is_none() {
        let response = receive_response(&receiver, deadline);
        match response["response"].as_str() {
            Some("error") if response["request_id"] == "e2e-stop-wrong" => {
                wrong_stop = Some(response);
            }
            Some("bestmove") if response["request_id"] == "e2e-go-wrong-target" => {
                uncanceled_bestmove = Some(response);
            }
            Some("info") => {}
            _ => panic!("unexpected CEI response during wrong-target search: {response}"),
        }
    }
    let wrong_stop = wrong_stop.expect("wrong active target is rejected");
    assert_eq!(wrong_stop["response"], "error");
    assert_eq!(wrong_stop["request_id"], "e2e-stop-wrong");
    let uncanceled_bestmove = uncanceled_bestmove.expect("active search completes normally");
    assert_eq!(uncanceled_bestmove["outcome"]["kind"], "actions");

    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "setoption",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-option-deep",
            "name": "acquisition_horizon",
            "value": 64
        }),
    );
    let deep_option = receive_response(&receiver, deadline);
    assert_eq!(deep_option["response"], "ready");
    assert_eq!(deep_option["ready_for"], "setoption");

    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "go",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-go",
            "mode": "acquisition",
            "limits": {
                "action_limit": 64,
                "hard_time_ms": 10000,
                "node_limit": 1000000000,
                "soft_time_ms": 10000
            },
            "searchmoves": action_ids
        }),
    );
    send_request(
        &mut stdin,
        &serde_json::json!({
            "command": "stop",
            "protocol": "contextfish.cei.v1",
            "request_id": "e2e-stop",
            "target_request_id": "e2e-go"
        }),
    );

    let mut stopped = None;
    let mut bestmove = None;
    while stopped.is_none() || bestmove.is_none() {
        let response = receive_response(&receiver, deadline);
        match response["response"].as_str() {
            Some("stopped") => stopped = Some(response),
            Some("bestmove") => bestmove = Some(response),
            Some("info") => {}
            Some("error") => panic!("CEI returned an error: {response}"),
            _ => panic!("unexpected CEI response: {response}"),
        }
    }
    let stopped = stopped.expect("targeted stop is acknowledged");
    assert_eq!(stopped["request_id"], "e2e-stop");
    assert_eq!(stopped["target_request_id"], "e2e-go");
    let bestmove = bestmove.expect("canceled search returns a terminal bestmove");
    assert_eq!(bestmove["request_id"], "e2e-go");
    assert_eq!(bestmove["outcome"]["kind"], "stop");
    assert_eq!(bestmove["outcome"]["reason"], "canceled");
    assert!(bestmove["pack_sha256"].is_string());
    assert!(bestmove["result_sha256"].is_string());
    assert!(bestmove["score"].is_object());

    drop(stdin);
    let status = child.wait().expect("CEI exits after stdin closes");
    assert!(status.success());
    reader.join().expect("stdout reader exits");
    let mut stderr = String::new();
    child
        .stderr
        .take()
        .expect("CEI stderr is piped")
        .read_to_string(&mut stderr)
        .expect("read CEI stderr");
    assert!(
        stderr.is_empty(),
        "successful CEI session is quiet on stderr"
    );
}
