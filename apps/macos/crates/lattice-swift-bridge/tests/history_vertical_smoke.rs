use std::{
    collections::{BTreeMap, VecDeque},
    env,
    ffi::{CStr, CString, c_char},
    fs::{self, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    process::Command,
    ptr, slice, thread,
    time::{Duration, Instant},
};

use lattice_swift_bridge::*;
use serde_json::{Value, json};

const WORKSPACE_ID: &str = "history-vertical-smoke";
const SYNC_BRANCH: &str = "review/smoke";
const ITERATION_BRANCH: &str = "iteration/smoke";
const EVENT_TIMEOUT: Duration = Duration::from_secs(60);
const GENERATION_TIMEOUT: Duration = Duration::from_secs(600);
const MAX_JOURNAL_BYTES: u64 = 256 * 1024;
const MAX_JOURNAL_ENTRIES: usize = 4_096;
const MAX_TRANSCRIPT_BYTES: usize = 64 * 1024;

const PEER_SCRIPT: &str = r#"
import hashlib
import sys
from pathlib import Path

from design_state import DesignHistoryRepository

(
    mode,
    root_text,
    project_id,
    object_format,
    branch,
    expected_tip,
    change_kind,
    label,
) = sys.argv[1:9]
root = Path(root_text)
if mode == "init":
    repository = DesignHistoryRepository.initialize(
        root,
        project_id=project_id,
        prefer_sha256=object_format == "sha256",
    )
    if repository.project_id != project_id or repository.object_format != object_format:
        raise RuntimeError("controlled peer identity mismatch")
    print(repository.object_format)
elif mode == "commit":
    repository = DesignHistoryRepository(root)
    tip = repository.tip(branch)
    if tip != expected_tip:
        raise RuntimeError("controlled peer branch moved beyond the expected tip")
    snapshot = repository.checkout_oid(tip)
    entities = []
    changed = False
    for entity in snapshot.authored_entities:
        if not changed and change_kind == "project_title" and entity.type == "project":
            entity = entity.model_copy(update={"title": entity.title + " " + label})
            changed = True
        elif not changed and change_kind == "numeric_parameter":
            parameters = getattr(entity, "parameters", None)
            if isinstance(parameters, dict):
                for key in sorted(parameters):
                    value = parameters[key]
                    if isinstance(value, (int, float)) and not isinstance(value, bool):
                        updated = dict(parameters)
                        updated[key] = float(value) + 0.5
                        entity = entity.model_copy(update={"parameters": updated})
                        changed = True
                        break
        entities.append(entity)
    if not changed:
        raise RuntimeError("controlled peer change target is missing")
    committed = repository.commit(
        branch=branch,
        expected_tip=tip,
        entities=entities,
        message="Provider-free " + label,
        source_generation="ver-" + label,
        source_state_hash=hashlib.sha256(label.encode()).hexdigest(),
        actor={"kind": "user", "name": "Local peer fixture"},
        metadata={"source": "provider-free-native-smoke"},
    )
    print(committed.oid)
else:
    raise RuntimeError("unknown controlled peer mode")
"#;

#[test]
#[ignore = "run by scripts/ci/native/run-history-vertical-smoke.sh against the actual API"]
fn exported_bridge_completes_provider_free_history_vertical() {
    assert_provider_environment_is_absent();
    let base_url = required_env("LATTICE_HISTORY_API_BASE_URL");
    assert!(
        base_url.starts_with("http://127.0.0.1:"),
        "history smoke API must use IPv4 loopback"
    );
    let journal_path = absolute_env_path("LATTICE_HISTORY_REQUEST_JOURNAL");
    let remote_root = absolute_env_path("LATTICE_HISTORY_REMOTE_ROOT");
    let local_storage_root = absolute_env_path("LATTICE_HISTORY_LOCAL_STORAGE_ROOT");
    let evidence_root = absolute_env_path("LATTICE_HISTORY_EVIDENCE_DIR");
    let repo_root = absolute_env_path("LATTICE_HISTORY_REPO_ROOT");
    let uv_bin = absolute_env_path("LATTICE_HISTORY_UV_BIN");
    assert_real_directory(&evidence_root);
    assert_real_directory(&repo_root);

    let journal_before_runtime = read_journal(&journal_path);
    let mut bridge = BridgeHarness::new(&base_url);
    thread::sleep(Duration::from_millis(100));
    assert_no_automatic_mutation(&read_journal(&journal_path)[journal_before_runtime.len()..]);

    bridge.send("launch-0001", "launch", json!({}));
    let backend = bridge.wait(EVENT_TIMEOUT, |event| {
        event["request_id"] == "launch-0001" && event["type"] == "backend_status"
    });
    assert_eq!(backend["payload"]["healthy"], true);
    assert_eq!(backend["payload"]["ownership"], "external");
    assert_eq!(backend["payload"]["started_by_app"], false);
    let runs = bridge.wait(EVENT_TIMEOUT, |event| {
        event["request_id"] == "launch-0001" && event["type"] == "runs_loaded"
    });
    assert_eq!(
        runs["payload"]["runs"]["runs"]
            .as_array()
            .expect("runs list")
            .len(),
        0
    );
    let launch_journal = read_journal(&journal_path);
    assert_no_automatic_mutation(&launch_journal[journal_before_runtime.len()..]);

    bridge.send(
        "seed-submit-0001",
        "submit",
        json!({
            "submission_id": "seed-submission-0001",
            "brief": "Deterministic provider-free electronics enclosure",
            "params": {
                "pcb_x_mm": 50.0,
                "pcb_y_mm": 40.0,
                "wall_thickness_mm": 2.5
            },
            "starting_point": {"kind": "template", "family": "electronics_enclosure"},
            "attachments": []
        }),
    );
    let seed_finished = bridge.wait(GENERATION_TIMEOUT, |event| {
        event["request_id"] == "seed-submit-0001" && event["type"] == "submission_finished"
    });
    assert_finished(&seed_finished);
    let seed_run = string_at(&seed_finished, &["payload", "run_id"]);

    let seed_overview = history_result(
        &mut bridge,
        "seed-overview-0001",
        "history_load_overview",
        json!({"run_id": seed_run}),
        "overview",
    );
    let project_id = string_at(&seed_overview, &["result", "identity", "project"]);
    assert_safe_component(&project_id);
    let local_root = local_storage_root.join(&project_id);
    assert_real_directory(&local_root);
    let object_format = string_at(&seed_overview, &["result", "identity", "object_format"]);
    assert!(matches!(object_format.as_str(), "sha1" | "sha256"));
    let seed_generation = string_at(&seed_overview, &["result", "generation"]);
    let baseline_commit = string_at(&seed_overview, &["result", "active_commit"]);
    assert_oid(&baseline_commit, &object_format);
    assert_eq!(
        string_at(&seed_overview, &["result", "active_branch"]),
        "main"
    );

    let seed_log = history_result(
        &mut bridge,
        "seed-log-0001",
        "history_load_log",
        json!({"run_id": seed_run, "branch": "main"}),
        "log",
    );
    let seed_log_count = array_at(&seed_log, &["result", "commits"]).len();
    assert!(seed_log_count >= 1);

    let branch_created = history_result(
        &mut bridge,
        "seed-branch-0001",
        "history_create_branch",
        json!({
            "run_id": seed_run,
            "branch": "review/smoke",
            "from_commit": baseline_commit
        }),
        "branch_created",
    );
    assert_eq!(
        string_at(&branch_created, &["result", "branch", "tip"]),
        baseline_commit
    );
    let iteration_branch = history_result(
        &mut bridge,
        "seed-iteration-branch-0001",
        "history_create_branch",
        json!({
            "run_id": seed_run,
            "branch": ITERATION_BRANCH,
            "from_commit": baseline_commit
        }),
        "branch_created",
    );
    assert_eq!(
        string_at(&iteration_branch, &["result", "branch", "tip"]),
        baseline_commit
    );

    let initialized_format = run_peer(
        &uv_bin,
        &repo_root,
        &project_id,
        &object_format,
        PeerInvocation {
            mode: "init",
            history_root: &remote_root,
            branch: "main",
            expected_tip: "",
            change_kind: "project_title",
            label: "initialize",
        },
    );
    assert_eq!(initialized_format, object_format);
    let remote_url = local_file_url(&remote_root.join("repository.git"));
    let configured = history_result(
        &mut bridge,
        "remote-configure-0001",
        "history_configure_remote",
        json!({
            "run_id": seed_run,
            "remote": "origin",
            "url": remote_url,
            "expected_revision": null
        }),
        "remote_configured",
    );
    assert_eq!(string_at(&configured, &["result", "transport"]), "file");
    assert_eq!(
        string_at(&configured, &["result", "display_url"]),
        "local Lattice history · repository.git"
    );
    let remote_revision = u64_at(&configured, &["result", "revision"]);
    assert_eq!(remote_revision, 1);

    let reopen_journal_start = read_journal(&journal_path).len();
    bridge.shutdown();
    bridge = BridgeHarness::new(&base_url);
    thread::sleep(Duration::from_millis(100));
    bridge.send("reopen-launch-0001", "launch", json!({}));
    let reopened_backend = bridge.wait(EVENT_TIMEOUT, |event| {
        event["request_id"] == "reopen-launch-0001" && event["type"] == "backend_status"
    });
    assert_eq!(reopened_backend["payload"]["healthy"], true);
    assert_eq!(reopened_backend["payload"]["ownership"], "external");
    let reopened_runs = bridge.wait(EVENT_TIMEOUT, |event| {
        event["request_id"] == "reopen-launch-0001" && event["type"] == "runs_loaded"
    });
    assert!(
        array_at(&reopened_runs, &["payload", "runs", "runs"])
            .iter()
            .any(|run| run["id"] == seed_run),
        "reopened bridge did not reload the seed run"
    );
    let reopened_remotes = history_result(
        &mut bridge,
        "reopen-remotes-0001",
        "history_list_remotes",
        json!({"run_id": seed_run}),
        "remotes",
    );
    let origin = array_at(&reopened_remotes, &["result", "remotes"])
        .iter()
        .find(|remote| remote["name"] == "origin")
        .expect("configured origin remote survives runtime reopen");
    assert_eq!(origin["revision"], remote_revision);
    assert_eq!(origin["transport"], "file");
    assert_no_automatic_mutation(&read_journal(&journal_path)[reopen_journal_start..]);

    let publish = remote_operation(
        &mut bridge,
        "remote-publish-0001",
        &seed_run,
        "publish",
        RemoteOperationLease {
            branch: SYNC_BRANCH,
            remote_revision,
            local_tip: Some(&baseline_commit),
            remote_tip: None,
        },
    );
    let initial_fetch = remote_operation(
        &mut bridge,
        "remote-fetch-0001",
        &seed_run,
        "fetch",
        RemoteOperationLease {
            branch: SYNC_BRANCH,
            remote_revision,
            local_tip: None,
            remote_tip: None,
        },
    );
    let seed_operations = history_result(
        &mut bridge,
        "seed-remote-operations-0001",
        "history_list_operations",
        json!({"run_id": seed_run}),
        "operations",
    );
    let seed_operation_count = array_at(&seed_operations, &["result", "operations"]).len();
    assert!(
        seed_operation_count >= 2,
        "seed remote operations must be durable and listable"
    );

    let targets = command_event(
        &mut bridge,
        "seed-targets-0001",
        "load_edit_targets",
        json!({"run_id": seed_run}),
        "edit_targets_loaded",
        EVENT_TIMEOUT,
    );
    let (edit_entity, edit_field, original_edit_value, edit_value) = reusable_edit(&targets);
    assert_ne!(edit_value, original_edit_value);
    bridge.send(
        "local-iterate-0001",
        "iterate",
        json!({
            "submission_id": "local-iteration-0001",
            "parent_run_id": seed_run,
            "parent_generation": seed_generation,
            "history_branch": ITERATION_BRANCH,
            "edits": [{
                "entity": edit_entity,
                "field": edit_field,
                "value": edit_value
            }]
        }),
    );
    let local_finished = bridge.wait(GENERATION_TIMEOUT, |event| {
        event["request_id"] == "local-iterate-0001" && event["type"] == "submission_finished"
    });
    assert_finished(&local_finished);
    let local_run = string_at(&local_finished, &["payload", "run_id"]);
    assert_ne!(local_run, seed_run);
    let local_generation = string_at(&local_finished, &["payload", "status", "generation"]);
    assert_ne!(local_generation, seed_generation);
    assert_eq!(
        string_at(&local_finished, &["payload", "status", "history_branch"]),
        ITERATION_BRANCH
    );
    let local_targets = command_event(
        &mut bridge,
        "local-targets-0001",
        "load_edit_targets",
        json!({"run_id": local_run}),
        "edit_targets_loaded",
        EVENT_TIMEOUT,
    );
    assert_eq!(
        string_at(&local_targets, &["payload", "generation"]),
        local_generation
    );
    let persisted_target = edit_target(&local_targets, &edit_entity, &edit_field);
    assert_eq!(persisted_target["value"], edit_value);
    assert_number_edit_value(persisted_target, 1.9);
    let local_overview = history_result(
        &mut bridge,
        "local-overview-0001",
        "history_load_overview",
        json!({"run_id": local_run}),
        "overview",
    );
    let iterated_commit = string_at(&local_overview, &["result", "active_commit"]);
    assert_oid(&iterated_commit, &object_format);
    assert_ne!(iterated_commit, baseline_commit);
    let local_log = history_result(
        &mut bridge,
        "local-log-0001",
        "history_load_log",
        json!({"run_id": local_run, "branch": ITERATION_BRANCH}),
        "log",
    );
    let local_log_count = array_at(&local_log, &["result", "commits"]).len();
    assert!(local_log_count > seed_log_count);

    let restore = history_result(
        &mut bridge,
        "restore-request-0001",
        "history_restore",
        json!({
            "run_id": local_run,
            "commit": baseline_commit,
            "branch": "restore/smoke"
        }),
        "restore_accepted",
    );
    let restored_run = string_at(&restore, &["result", "run_id"]);
    assert_eq!(string_at(&restore, &["result", "context_run"]), local_run);
    assert_eq!(string_at(&restore, &["result", "source_run"]), seed_run);
    assert_eq!(
        string_at(&restore, &["result", "identity", "run_id"]),
        local_run
    );
    assert_ne!(restored_run, seed_run);
    assert_ne!(restored_run, local_run);
    assert_eq!(restore["result"]["requires_regeneration"], true);
    assert_eq!(string_at(&restore, &["result", "branch"]), "restore/smoke");
    assert_eq!(
        string_at(&restore, &["result", "source_commit"]),
        baseline_commit
    );

    let restored_finished = command_event(
        &mut bridge,
        "restored-watch-0001",
        "watch_run",
        json!({"run_id": restored_run}),
        "run_watch_finished",
        GENERATION_TIMEOUT,
    );
    assert_finished(&restored_finished);
    assert_eq!(
        string_at(&restored_finished, &["payload", "status", "history_status"]),
        "recorded"
    );
    assert_eq!(
        string_at(&restored_finished, &["payload", "status", "history_branch"]),
        "restore/smoke"
    );
    let restored_generation = string_at(&restored_finished, &["payload", "status", "generation"]);
    // Generation labels are scoped to a run, so a regenerated baseline may
    // legitimately reuse the seed run's label. The authored target assertions
    // below prove the restored state rather than treating the label as global.
    assert!(!restored_generation.is_empty());
    assert_ne!(restored_generation, local_generation);
    let restored_commit = string_at(&restored_finished, &["payload", "status", "history_commit"]);
    assert_oid(&restored_commit, &object_format);
    assert_ne!(restored_commit, baseline_commit);
    let restored_overview = history_result(
        &mut bridge,
        "restored-overview-0001",
        "history_load_overview",
        json!({"run_id": restored_run}),
        "overview",
    );
    assert_eq!(
        string_at(&restored_overview, &["result", "active_branch"]),
        "restore/smoke"
    );
    assert_eq!(
        string_at(&restored_overview, &["result", "active_commit"]),
        restored_commit
    );
    let restored_log = history_result(
        &mut bridge,
        "restored-log-0001",
        "history_load_log",
        json!({"run_id": restored_run, "branch": "restore/smoke"}),
        "log",
    );
    let restored_commits = array_at(&restored_log, &["result", "commits"]);
    assert!(restored_commits.len() >= 2);
    assert_eq!(restored_commits[0]["oid"], restored_commit);
    assert_eq!(restored_commits[0]["source_run_id"], restored_run);
    assert_eq!(restored_commits[0]["parents"], json!([baseline_commit]));
    let restored_targets = command_event(
        &mut bridge,
        "restored-targets-0001",
        "load_edit_targets",
        json!({"run_id": restored_run}),
        "edit_targets_loaded",
        EVENT_TIMEOUT,
    );
    assert_eq!(
        string_at(&restored_targets, &["payload", "generation"]),
        restored_generation
    );
    let restored_target = edit_target(&restored_targets, &edit_entity, &edit_field);
    assert_eq!(restored_target["value"], original_edit_value);
    assert_ne!(restored_target["value"], edit_value);
    assert_number_edit_value(restored_target, 2.0);
    let local_targets_after_restore = command_event(
        &mut bridge,
        "local-targets-after-restore-0001",
        "load_edit_targets",
        json!({"run_id": local_run}),
        "edit_targets_loaded",
        EVENT_TIMEOUT,
    );
    let local_target_after_restore =
        edit_target(&local_targets_after_restore, &edit_entity, &edit_field);
    assert_eq!(local_target_after_restore["value"], edit_value);
    assert_number_edit_value(local_target_after_restore, 1.9);
    let stl_name = stl_name_from_parts(&restored_finished);
    assert_safe_component(&stl_name);
    let artifact = command_event(
        &mut bridge,
        "restored-download-0001",
        "download_artifact",
        json!({"run_id": restored_run, "name": stl_name, "purpose": "view"}),
        "artifact_ready",
        EVENT_TIMEOUT,
    );
    let transfer_id = u64_at(&artifact, &["payload", "transfer_id"]);
    let declared_bytes = u64_at(&artifact, &["payload", "byte_count"]);
    let stl_bytes = bridge.take_transfer(transfer_id);
    assert_eq!(declared_bytes, stl_bytes.len() as u64);
    assert!(stl_bytes.len() >= 84, "restored STL is unexpectedly short");

    let pushed_local_commit = run_peer(
        &uv_bin,
        &repo_root,
        &project_id,
        &object_format,
        PeerInvocation {
            mode: "commit",
            history_root: &local_root,
            branch: SYNC_BRANCH,
            expected_tip: &baseline_commit,
            change_kind: "numeric_parameter",
            label: "local-push",
        },
    );
    assert_oid(&pushed_local_commit, &object_format);
    assert_ne!(pushed_local_commit, baseline_commit);
    let pushed = remote_operation(
        &mut bridge,
        "remote-push-0001",
        &local_run,
        "push",
        RemoteOperationLease {
            branch: SYNC_BRANCH,
            remote_revision,
            local_tip: Some(&pushed_local_commit),
            remote_tip: Some(&baseline_commit),
        },
    );
    assert_eq!(pushed["result"]["remote_branch_updated"], true);

    let remote_fast_forward_commit = run_peer(
        &uv_bin,
        &repo_root,
        &project_id,
        &object_format,
        PeerInvocation {
            mode: "commit",
            history_root: &remote_root,
            branch: SYNC_BRANCH,
            expected_tip: &pushed_local_commit,
            change_kind: "project_title",
            label: "remote-fast-forward",
        },
    );
    assert_oid(&remote_fast_forward_commit, &object_format);
    assert_ne!(remote_fast_forward_commit, pushed_local_commit);

    let fast_forward_fetch = remote_operation(
        &mut bridge,
        "remote-fetch-0002",
        &local_run,
        "fetch",
        RemoteOperationLease {
            branch: SYNC_BRANCH,
            remote_revision,
            local_tip: None,
            remote_tip: None,
        },
    );
    let behind_branches = history_result(
        &mut bridge,
        "remote-branches-behind-0001",
        "history_list_remote_branches",
        json!({"run_id": local_run, "remote": "origin"}),
        "remote_branches",
    );
    let behind_main = remote_branch(&behind_branches, SYNC_BRANCH);
    assert_eq!(behind_main["state"], "behind");
    assert_eq!(behind_main["ahead"], 0);
    assert_eq!(behind_main["behind"], 1);
    assert_eq!(behind_main["local_tip"], pushed_local_commit);
    assert_eq!(behind_main["remote_tip"], remote_fast_forward_commit);

    let pulled = remote_operation(
        &mut bridge,
        "remote-pull-0001",
        &local_run,
        "pull",
        RemoteOperationLease {
            branch: SYNC_BRANCH,
            remote_revision,
            local_tip: Some(&pushed_local_commit),
            remote_tip: None,
        },
    );
    assert_eq!(pulled["result"]["local_branch_updated"], true);
    let pulled_branches = history_result(
        &mut bridge,
        "remote-branches-pulled-0001",
        "history_list_remote_branches",
        json!({"run_id": local_run, "remote": "origin"}),
        "remote_branches",
    );
    let pulled_main = remote_branch(&pulled_branches, SYNC_BRANCH);
    assert_eq!(pulled_main["state"], "up_to_date");
    assert_eq!(pulled_main["ahead"], 0);
    assert_eq!(pulled_main["behind"], 0);
    assert_eq!(pulled_main["local_tip"], remote_fast_forward_commit);
    assert_eq!(pulled_main["remote_tip"], remote_fast_forward_commit);

    let local_commit = run_peer(
        &uv_bin,
        &repo_root,
        &project_id,
        &object_format,
        PeerInvocation {
            mode: "commit",
            history_root: &local_root,
            branch: SYNC_BRANCH,
            expected_tip: &remote_fast_forward_commit,
            change_kind: "numeric_parameter",
            label: "local-divergence",
        },
    );
    assert_oid(&local_commit, &object_format);
    assert_ne!(local_commit, remote_fast_forward_commit);
    let peer_commit = run_peer(
        &uv_bin,
        &repo_root,
        &project_id,
        &object_format,
        PeerInvocation {
            mode: "commit",
            history_root: &remote_root,
            branch: SYNC_BRANCH,
            expected_tip: &remote_fast_forward_commit,
            change_kind: "project_title",
            label: "remote-divergence",
        },
    );
    assert_oid(&peer_commit, &object_format);
    assert_ne!(peer_commit, remote_fast_forward_commit);
    assert_ne!(peer_commit, local_commit);

    let divergent_fetch = remote_operation(
        &mut bridge,
        "remote-fetch-0003",
        &local_run,
        "fetch",
        RemoteOperationLease {
            branch: SYNC_BRANCH,
            remote_revision,
            local_tip: None,
            remote_tip: None,
        },
    );
    let remote_branches = history_result(
        &mut bridge,
        "remote-branches-0001",
        "history_list_remote_branches",
        json!({"run_id": local_run, "remote": "origin"}),
        "remote_branches",
    );
    let main_remote = remote_branch(&remote_branches, SYNC_BRANCH);
    assert_eq!(main_remote["state"], "diverged");
    assert_eq!(main_remote["ahead"], 1);
    assert_eq!(main_remote["behind"], 1);
    assert_eq!(main_remote["local_tip"], local_commit);
    assert_eq!(main_remote["remote_tip"], peer_commit);

    let after_fetch_overview = history_result(
        &mut bridge,
        "after-fetch-overview-0001",
        "history_load_overview",
        json!({"run_id": local_run}),
        "overview",
    );
    assert_eq!(
        string_at(&after_fetch_overview, &["result", "active_commit"]),
        iterated_commit,
        "syncing a review branch must not mutate the active run commit"
    );

    let peer_branch = history_result(
        &mut bridge,
        "peer-branch-0001",
        "history_create_local_branch",
        json!({
            "run_id": local_run,
            "remote": "origin",
            "remote_branch": SYNC_BRANCH,
            "local_branch": "peer/preview",
            "expected_remote_tip": peer_commit
        }),
        "branch_created",
    );
    assert_eq!(
        string_at(&peer_branch, &["result", "branch", "tip"]),
        peer_commit
    );

    let tips_before_preview = branch_tips(&history_result(
        &mut bridge,
        "preview-branches-before-0001",
        "history_load_branches",
        json!({"run_id": local_run}),
        "branches",
    ));
    let comparison = history_result(
        &mut bridge,
        "divergent-compare-0001",
        "history_compare",
        json!({
            "run_id": local_run,
            "base": {"kind": "branch", "value": SYNC_BRANCH},
            "head": {"kind": "branch", "value": "peer/preview"}
        }),
        "comparison",
    );
    assert_eq!(
        string_at(&comparison, &["result", "base_oid"]),
        local_commit
    );
    assert_eq!(string_at(&comparison, &["result", "head_oid"]), peer_commit);
    assert_eq!(comparison["result"]["authored_state_changed"], true);
    let preview = history_result(
        &mut bridge,
        "divergent-preview-0001",
        "history_merge_preview",
        json!({
            "run_id": local_run,
            "ours": {"kind": "branch", "value": SYNC_BRANCH},
            "theirs": {"kind": "branch", "value": "peer/preview"}
        }),
        "merge_preview",
    );
    assert_eq!(
        string_at(&preview, &["result", "ours_commit"]),
        local_commit
    );
    assert_eq!(
        string_at(&preview, &["result", "theirs_commit"]),
        peer_commit
    );
    assert_eq!(preview["result"]["clean"], true);
    assert_eq!(preview["result"]["requires_regeneration"], true);
    let tips_after_preview = branch_tips(&history_result(
        &mut bridge,
        "preview-branches-after-0001",
        "history_load_branches",
        json!({"run_id": local_run}),
        "branches",
    ));
    assert_eq!(
        tips_after_preview, tips_before_preview,
        "compare and merge preview must not mutate branch tips"
    );

    let operations = history_result(
        &mut bridge,
        "remote-operations-0001",
        "history_list_operations",
        json!({"run_id": local_run}),
        "operations",
    );
    let local_operation_count = array_at(&operations, &["result", "operations"]).len();
    assert!(
        local_operation_count >= 4,
        "child remote operations must be durable and listable"
    );
    let operation_count = seed_operation_count + local_operation_count;
    assert!(operation_count >= 6);

    bridge.shutdown();

    write_new(&evidence_root.join("restored.stl"), &stl_bytes);
    let transcript = json!({
        "schema": "lattice-native-history-smoke-v1",
        "provider_free": true,
        "launch": {
            "automatic_post_requests": 0,
            "automatic_sync_requests": 0,
            "ownership": "external",
            "reopened_after_remote_configuration": true,
            "reopen_navigation_was_read_only": true
        },
        "seed": {
            "run_id": seed_run,
            "status": "finished",
            "generation": seed_generation
        },
        "history": {
            "object_format": object_format,
            "baseline_commit": baseline_commit,
            "iterated_commit": iterated_commit,
            "pushed_local_commit": pushed_local_commit,
            "remote_fast_forward_commit": remote_fast_forward_commit,
            "local_commit": local_commit,
            "peer_commit": peer_commit,
            "seed_log_count": seed_log_count,
            "local_log_count": local_log_count,
            "branch_count": tips_after_preview.len(),
            "preview_clean": true,
            "preview_preserved_tips": true
        },
        "remote": {
            "transport": "file",
            "branch": SYNC_BRANCH,
            "revision": remote_revision,
            "operation_count": operation_count,
            "operations": [
                operation_summary(&publish),
                operation_summary(&initial_fetch),
                operation_summary(&pushed),
                operation_summary(&fast_forward_fetch),
                operation_summary(&pulled),
                operation_summary(&divergent_fetch)
            ],
            "leased_push": true,
            "fast_forward_pull": true,
            "divergence": {"state": "diverged", "ahead": 1, "behind": 1}
        },
        "restore": {
            "run_id": restored_run,
            "context_run": local_run,
            "source_run": seed_run,
            "source_commit": baseline_commit,
            "status": "finished",
            "history_status": "recorded",
            "branch": "restore/smoke",
            "commit": restored_commit,
            "artifact": stl_name,
            "byte_count": stl_bytes.len()
        }
    });
    assert_eq!(transcript["restore"]["context_run"], local_run);
    assert_eq!(transcript["restore"]["source_run"], seed_run);
    assert_eq!(transcript["restore"]["source_commit"], baseline_commit);
    assert_transcript_safe(&transcript);
    let transcript_bytes = serde_json::to_vec_pretty(&transcript).expect("serialize transcript");
    assert!(transcript_bytes.len() <= MAX_TRANSCRIPT_BYTES);
    write_new(
        &evidence_root.join("history-transcript.json"),
        &transcript_bytes,
    );

    println!(
        "history_vertical_complete runs=3 remote_operations={operation_count} restored_stl_bytes={}",
        stl_bytes.len()
    );
}

struct BridgeHarness {
    runtime: *mut LatticeRuntime,
    pending: VecDeque<Value>,
}

impl BridgeHarness {
    fn new(base_url: &str) -> Self {
        let base_url = CString::new(base_url).expect("base URL without NUL");
        let mut error = ptr::null_mut();
        // SAFETY: The URL and writable error slot remain valid for the call; the returned handle
        // is uniquely owned by this harness until shutdown/drop.
        let runtime =
            unsafe { lattice_runtime_create_with_protocol(base_url.as_ptr(), 3, &mut error) };
        assert!(
            !runtime.is_null(),
            "runtime creation failed: {}",
            take_error(error)
        );
        Self {
            runtime,
            pending: VecDeque::new(),
        }
    }

    fn send(&mut self, request_id: &str, command_type: &str, payload: Value) {
        let command = json!({
            "version": 3,
            "workspace_id": WORKSPACE_ID,
            "request_id": request_id,
            "type": command_type,
            "payload": payload
        });
        let command = CString::new(command.to_string()).expect("command JSON without NUL");
        let mut error = ptr::null_mut();
        // SAFETY: The runtime is live and uniquely driven by this harness. Both pointers remain
        // valid for the duration of the call.
        let accepted =
            unsafe { lattice_runtime_send_json(self.runtime, command.as_ptr(), &mut error) };
        assert!(accepted, "{command_type} rejected: {}", take_error(error));
    }

    fn wait<F>(&mut self, timeout: Duration, mut predicate: F) -> Value
    where
        F: FnMut(&Value) -> bool,
    {
        let deadline = Instant::now() + timeout;
        loop {
            if let Some(index) = self.pending.iter().position(&mut predicate) {
                return self.pending.remove(index).expect("pending event index");
            }
            if let Some(failure) = self.pending.iter().find(|event| event_is_failure(event)) {
                panic!("bridge emitted a failure event: {failure}");
            }
            assert!(
                Instant::now() < deadline,
                "timed out waiting for bridge event"
            );
            let drained = drain_events(self.runtime);
            self.pending.extend(drained);
            if self.pending.is_empty() {
                thread::sleep(Duration::from_millis(25));
            }
        }
    }

    fn take_transfer(&mut self, transfer_id: u64) -> Vec<u8> {
        let mut error = ptr::null_mut();
        // SAFETY: The runtime is live, transfer_id came from its event, and the writable error
        // slot remains valid for the call.
        let transfer =
            unsafe { lattice_runtime_take_transfer(self.runtime, transfer_id, &mut error) };
        assert!(
            !transfer.is_null(),
            "could not take bridge transfer: {}",
            take_error(error)
        );
        // SAFETY: The transfer remains live until destroyed below. Its ABI exposes one immutable
        // byte region whose exact length is queried before constructing the borrowed slice.
        let bytes = unsafe {
            let length = lattice_byte_transfer_length(transfer);
            let data = lattice_byte_transfer_data(transfer);
            assert!(!data.is_null() || length == 0);
            slice::from_raw_parts(data, length).to_vec()
        };
        // SAFETY: This is the unique transfer handle and it is destroyed exactly once here.
        unsafe { lattice_byte_transfer_destroy(transfer) };
        bytes
    }

    fn shutdown(&mut self) {
        if self.runtime.is_null() {
            return;
        }
        let mut error = ptr::null_mut();
        // SAFETY: This harness uniquely owns the live runtime and writable error slot.
        let stopped = unsafe { lattice_runtime_shutdown(self.runtime, 10_000, &mut error) };
        assert!(stopped, "runtime shutdown failed: {}", take_error(error));
        // SAFETY: This is the unique runtime handle and it is destroyed exactly once here.
        unsafe { lattice_runtime_destroy(self.runtime) };
        self.runtime = ptr::null_mut();
    }
}

impl Drop for BridgeHarness {
    fn drop(&mut self) {
        if self.runtime.is_null() {
            return;
        }
        let mut error = ptr::null_mut();
        // SAFETY: Drop has unique access to the harness and its live runtime.
        let _ = unsafe { lattice_runtime_shutdown(self.runtime, 2_000, &mut error) };
        if !error.is_null() {
            let _ = take_error(error);
        }
        // SAFETY: Drop consumes the unique runtime handle once.
        unsafe { lattice_runtime_destroy(self.runtime) };
        self.runtime = ptr::null_mut();
    }
}

fn history_result(
    bridge: &mut BridgeHarness,
    request_id: &str,
    command_type: &str,
    payload: Value,
    result_type: &str,
) -> Value {
    command_event(
        bridge,
        request_id,
        command_type,
        payload,
        "history_result",
        EVENT_TIMEOUT,
    )
    .tap(|event| assert_eq!(event["payload"]["result_type"], result_type))
    .get("payload")
    .cloned()
    .expect("history result payload")
}

fn command_event(
    bridge: &mut BridgeHarness,
    request_id: &str,
    command_type: &str,
    payload: Value,
    event_type: &str,
    timeout: Duration,
) -> Value {
    bridge.send(request_id, command_type, payload);
    bridge.wait(timeout, |event| {
        event["request_id"] == request_id && event["type"] == event_type
    })
}

struct RemoteOperationLease<'a> {
    branch: &'a str,
    remote_revision: u64,
    local_tip: Option<&'a str>,
    remote_tip: Option<&'a str>,
}

fn remote_operation(
    bridge: &mut BridgeHarness,
    request_id: &str,
    run_id: &str,
    action: &str,
    lease: RemoteOperationLease<'_>,
) -> Value {
    let request = json!({
        "branch": lease.branch,
        "prune": false,
        "expected_remote_revision": lease.remote_revision,
        "expected_remote_tip": lease.remote_tip,
        "expected_local_tip": lease.local_tip
    });
    bridge.send(
        request_id,
        "history_start_remote_operation",
        json!({
            "run_id": run_id,
            "remote": "origin",
            "action": action,
            "request": request
        }),
    );
    let event = bridge.wait(EVENT_TIMEOUT, |event| {
        event["request_id"] == request_id
            && event["type"] == "history_operation_observed"
            && event["payload"]["terminal"] == true
    });
    let operation = event["payload"]["operation"].clone();
    assert_eq!(operation["action"], action);
    assert_eq!(operation["state"], "succeeded");
    assert_eq!(operation["remote"], "origin");
    assert_eq!(operation["result"]["action"], action);
    operation
}

fn reusable_edit(event: &Value) -> (String, String, Value, Value) {
    let target = edit_target(event, "spec-enc-lid", "parameters.thickness_mm");
    assert_eq!(target["value"]["kind"], "number");
    let old = target["value"]["value"]
        .as_f64()
        .expect("lid thickness target is numeric");
    assert!((old - 2.0).abs() < f64::EPSILON);
    let original = target["value"].clone();
    let requested = json!({"kind": "number", "value": old - 0.1});
    (
        string_at(target, &["entity"]),
        string_at(target, &["field"]),
        original,
        requested,
    )
}

fn assert_number_edit_value(target: &Value, expected: f64) {
    assert_eq!(target["value"]["kind"], "number");
    let actual = target["value"]["value"]
        .as_f64()
        .unwrap_or_else(|| panic!("edit target value is not numeric: {target}"));
    assert!(
        (actual - expected).abs() < f64::EPSILON,
        "expected edit target value {expected}, got {actual}"
    );
}

fn edit_target<'a>(event: &'a Value, entity: &str, field: &str) -> &'a Value {
    array_at(event, &["payload", "targets"])
        .iter()
        .find(|target| target["entity"] == entity && target["field"] == field)
        .unwrap_or_else(|| panic!("required edit target {entity}/{field} is missing: {event}"))
}

fn stl_name_from_parts(event: &Value) -> String {
    for part in array_at(event, &["payload", "parts", "value", "parts"]) {
        for name in array_at(part, &["cad"]) {
            if let Some(name) = name.as_str()
                && name.to_ascii_lowercase().ends_with(".stl")
            {
                return name.to_owned();
            }
        }
    }
    panic!("restored run parts did not expose an STL: {event}");
}

fn branch_tips(history_payload: &Value) -> BTreeMap<String, String> {
    array_at(history_payload, &["result", "branches"])
        .iter()
        .map(|branch| (string_at(branch, &["name"]), string_at(branch, &["tip"])))
        .collect()
}

fn remote_branch<'a>(history_payload: &'a Value, name: &str) -> &'a Value {
    array_at(history_payload, &["result", "branches"])
        .iter()
        .find(|branch| branch["branch"] == name)
        .unwrap_or_else(|| panic!("remote branch {name} is missing: {history_payload}"))
}

fn operation_summary(operation: &Value) -> Value {
    json!({
        "action": string_at(operation, &["action"]),
        "state": string_at(operation, &["state"])
    })
}

struct PeerInvocation<'a> {
    mode: &'a str,
    history_root: &'a Path,
    branch: &'a str,
    expected_tip: &'a str,
    change_kind: &'a str,
    label: &'a str,
}

fn run_peer(
    uv_bin: &Path,
    repo_root: &Path,
    project_id: &str,
    object_format: &str,
    invocation: PeerInvocation<'_>,
) -> String {
    let output = Command::new(uv_bin)
        .current_dir(repo_root)
        .args([
            "run",
            "--isolated",
            "--locked",
            "--package",
            "lattice-design-state",
            "python",
            "-c",
            PEER_SCRIPT,
            invocation.mode,
        ])
        .arg(invocation.history_root)
        .arg(project_id)
        .arg(object_format)
        .arg(invocation.branch)
        .arg(invocation.expected_tip)
        .arg(invocation.change_kind)
        .arg(invocation.label)
        .env_remove("ZAI_API_KEY")
        .env_remove("ANTHROPIC_API_KEY")
        .env_remove("OPENAI_API_KEY")
        .env_remove("LATTICE_API_BEARER_TOKEN")
        .env_remove("LATTICE_API_SYNC")
        .env_remove("LATTICE_DEMO")
        .output()
        .expect("launch controlled local history peer");
    assert!(output.stdout.len() <= 1_024);
    assert!(output.stderr.len() <= 8 * 1_024);
    assert!(
        output.status.success(),
        "controlled local history peer failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let value = String::from_utf8(output.stdout)
        .expect("peer output is UTF-8")
        .trim()
        .to_owned();
    assert!(!value.is_empty() && value.len() <= 64);
    value
}

fn read_journal(path: &Path) -> Vec<Value> {
    let metadata = fs::metadata(path).expect("request journal metadata");
    assert!(metadata.is_file() && metadata.len() <= MAX_JOURNAL_BYTES);
    let text = fs::read_to_string(path).expect("read request journal");
    let entries: Vec<Value> = text
        .lines()
        .map(|line| {
            assert!(line.len() <= 1_024);
            serde_json::from_str(line).expect("valid request journal line")
        })
        .collect();
    assert!(entries.len() <= MAX_JOURNAL_ENTRIES);
    entries
}

fn assert_no_automatic_mutation(entries: &[Value]) {
    for entry in entries {
        assert_ne!(
            entry["method"], "POST",
            "runtime navigation issued an automatic POST"
        );
        let path = entry["path"].as_str().expect("journal path string");
        assert!(
            !path.contains("/sync"),
            "runtime navigation issued an automatic sync request"
        );
    }
}

fn drain_events(runtime: *mut LatticeRuntime) -> Vec<Value> {
    // SAFETY: The runtime is live and the returned string is an owned ABI allocation.
    let events = unsafe { lattice_runtime_drain_events_json(runtime) };
    assert!(!events.is_null());
    // SAFETY: The pointer is a valid NUL-terminated string until freed below.
    let text = unsafe { CStr::from_ptr(events) }
        .to_string_lossy()
        .into_owned();
    // SAFETY: `events` is the unique owned ABI string.
    unsafe { lattice_string_free(events) };
    serde_json::from_str(&text)
        .unwrap_or_else(|error| panic!("invalid event JSON: {error}: {text}"))
}

fn event_is_failure(event: &Value) -> bool {
    matches!(
        event["type"].as_str(),
        Some(
            "artifact_error"
                | "command_error"
                | "history_error"
                | "protocol_error"
                | "run_watch_error"
                | "submission_error"
        )
    )
}

fn assert_finished(event: &Value) {
    assert_eq!(
        event["payload"]["status"]["status"], "finished",
        "run did not finish: {event}"
    );
    assert_eq!(
        event["payload"]["status"]["passed"], true,
        "run finished without passing: {event}"
    );
}

fn string_at(value: &Value, path: &[&str]) -> String {
    let mut current = value;
    for segment in path {
        current = &current[*segment];
    }
    current
        .as_str()
        .unwrap_or_else(|| panic!("expected string at {path:?}: {value}"))
        .to_owned()
}

fn u64_at(value: &Value, path: &[&str]) -> u64 {
    let mut current = value;
    for segment in path {
        current = &current[*segment];
    }
    current
        .as_u64()
        .unwrap_or_else(|| panic!("expected unsigned integer at {path:?}: {value}"))
}

fn array_at<'a>(value: &'a Value, path: &[&str]) -> &'a [Value] {
    let mut current = value;
    for segment in path {
        current = &current[*segment];
    }
    current
        .as_array()
        .unwrap_or_else(|| panic!("expected array at {path:?}: {value}"))
}

fn assert_oid(value: &str, object_format: &str) {
    let expected = if object_format == "sha256" { 64 } else { 40 };
    assert_eq!(value.len(), expected);
    assert!(
        value
            .bytes()
            .all(|byte| byte.is_ascii_hexdigit() && !byte.is_ascii_uppercase())
    );
}

fn local_file_url(path: &Path) -> String {
    let path = path.to_str().expect("remote path is UTF-8");
    assert!(path.starts_with('/'));
    assert!(
        path.bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'/' | b'.' | b'_' | b'-')),
        "controlled file remote path is outside the admitted URL alphabet"
    );
    format!("file://{path}")
}

fn assert_transcript_safe(value: &Value) {
    match value {
        Value::String(text) => {
            assert!(text.len() <= 256);
            assert!(!text.starts_with('/'));
            assert!(!text.contains("://"));
            assert!(!text.contains('\0'));
        }
        Value::Array(values) => values.iter().for_each(assert_transcript_safe),
        Value::Object(values) => {
            assert!(values.len() <= 64);
            for (key, value) in values {
                assert!(key.len() <= 64);
                assert_transcript_safe(value);
            }
        }
        Value::Null | Value::Bool(_) | Value::Number(_) => {}
    }
}

fn assert_safe_component(value: &str) {
    assert!(!value.is_empty() && value.len() <= 256);
    assert_eq!(
        Path::new(value).file_name().and_then(|name| name.to_str()),
        Some(value)
    );
    assert!(!matches!(value, "." | ".."));
}

fn write_new(path: &Path, bytes: &[u8]) {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .unwrap_or_else(|error| panic!("could not create evidence {}: {error}", path.display()));
    file.write_all(bytes)
        .unwrap_or_else(|error| panic!("could not write evidence {}: {error}", path.display()));
    file.sync_all()
        .unwrap_or_else(|error| panic!("could not sync evidence {}: {error}", path.display()));
}

fn required_env(key: &str) -> String {
    env::var(key).unwrap_or_else(|_| panic!("{key} is required"))
}

fn absolute_env_path(key: &str) -> PathBuf {
    let path = PathBuf::from(required_env(key));
    assert!(path.is_absolute(), "{key} must be absolute");
    path
}

fn assert_real_directory(path: &Path) {
    let metadata = fs::symlink_metadata(path).expect("directory metadata");
    assert!(metadata.is_dir() && !metadata.file_type().is_symlink());
}

fn assert_provider_environment_is_absent() {
    for key in [
        "ZAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "LATTICE_API_BEARER_TOKEN",
        "LATTICE_API_SYNC",
        "LATTICE_DEMO",
        "GIT_ASKPASS",
        "SSH_ASKPASS",
        "GIT_SSH_COMMAND",
        "GIT_SSH",
        "GIT_CONFIG_GLOBAL",
        "GIT_CONFIG_SYSTEM",
        "GIT_CONFIG_NOSYSTEM",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_CEILING_DIRECTORIES",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    ] {
        assert!(env::var_os(key).is_none(), "{key} must be absent");
    }
    for (key, _) in env::vars_os() {
        let key = key.to_string_lossy();
        assert!(
            !key.starts_with("GIT_CONFIG_KEY_") && !key.starts_with("GIT_CONFIG_VALUE_"),
            "{key} must be absent"
        );
    }
    assert_eq!(env::var("NO_PROXY").as_deref(), Ok("127.0.0.1,localhost"));
    assert_eq!(env::var("HTTPS_PROXY").as_deref(), Ok("http://127.0.0.1:9"));
    assert_eq!(env::var("UV_OFFLINE").as_deref(), Ok("1"));
    assert_eq!(env::var("CARGO_NET_OFFLINE").as_deref(), Ok("true"));
    assert_eq!(env::var("GIT_ALLOW_PROTOCOL").as_deref(), Ok("file"));
}

fn take_error(error: *mut c_char) -> String {
    if error.is_null() {
        return "no error".into();
    }
    // SAFETY: Error strings are owned, NUL-terminated ABI allocations.
    let message = unsafe { CStr::from_ptr(error) }
        .to_string_lossy()
        .into_owned();
    // SAFETY: `error` is the unique owned ABI string.
    unsafe { lattice_string_free(error) };
    message
}

trait Tap: Sized {
    fn tap(self, inspect: impl FnOnce(&Self)) -> Self {
        inspect(&self);
        self
    }
}

impl<T> Tap for T {}
