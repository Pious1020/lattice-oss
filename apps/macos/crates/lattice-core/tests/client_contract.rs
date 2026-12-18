use std::time::Duration;

use lattice_core::{
    ClientConfig, ClientError, CreateLocalRemoteRequest, Edit, HistoryObjectFormat,
    HistoryRepositoryIdentity, HistorySelector, InputArtifact, LatticeClient, RemoteFetchRequest,
    RemoteMergePreviewRequest, RemotePublishRequest, RemotePullRequest, RemotePushRequest,
    RunStatus, TemplateFamily, ASSISTANT_PROTOCOL_VERSION, NATIVE_ASSISTANT_EVENT_TYPES,
};
use serde_json::{json, Map, Value};
use wiremock::{
    matchers::{body_json, header, method, path, query_param},
    Mock, MockServer, ResponseTemplate,
};

const HISTORY_RUN: &str = "run-1";
const HISTORY_PROJECT: &str = "prj-history";
const OPERATION_ID: &str = "11111111-2222-4333-8444-555555555555";
const ASSISTANT_EVENT_VOCABULARY: &str =
    include_str!("../../../../../tests/fixtures/assistant_event_vocabulary.json");

fn client(server: &MockServer) -> LatticeClient {
    LatticeClient::new(server.uri()).expect("mock base URL")
}

fn assistant_sse_event(turn_id: &str, sequence: u64, event_type: &str, data: Value) -> String {
    let event_id = format!("{turn_id}:{sequence:08}");
    format!(
        "id: {event_id}\ndata: {}\n\n",
        json!({
            "protocol_version": 1,
            "event_id": event_id,
            "turn_id": turn_id,
            "sequence": sequence,
            "type": event_type,
            "created_at": "2026-07-21T12:00:00Z",
            "data": data,
        })
    )
}

fn identity_error(path: &str, field: &str) -> ClientError {
    ClientError::Decode {
        path: path.into(),
        message: format!("response identity field {field} was inconsistent"),
    }
}

fn history_identity(run_id: &str) -> HistoryRepositoryIdentity {
    repository_identity(run_id, HISTORY_PROJECT, HistoryObjectFormat::Sha256)
}

fn repository_identity(
    run_id: &str,
    project: &str,
    object_format: HistoryObjectFormat,
) -> HistoryRepositoryIdentity {
    HistoryRepositoryIdentity {
        run_id: run_id.into(),
        project: project.into(),
        object_format,
    }
}

async fn mount_json(server: &MockServer, http_method: &str, route: &str, body: Value) {
    Mock::given(method(http_method))
        .and(path(route))
        .respond_with(ResponseTemplate::new(200).set_body_json(body))
        .expect(1)
        .mount(server)
        .await;
}

#[test]
fn native_assistant_event_vocabulary_matches_the_shared_contract() {
    let fixture: Value = serde_json::from_str(ASSISTANT_EVENT_VOCABULARY)
        .expect("shared assistant event vocabulary must be valid JSON");
    let fixture = fixture
        .as_object()
        .expect("shared assistant event vocabulary must be an object");

    assert_eq!(fixture.len(), 3);
    assert_eq!(
        fixture.get("protocol_version").and_then(Value::as_u64),
        Some(u64::from(ASSISTANT_PROTOCOL_VERSION))
    );
    let native_allowlist = fixture
        .get("native_allowlist")
        .and_then(Value::as_array)
        .expect("shared native allowlist must be an array");
    let expected_allowlist = NATIVE_ASSISTANT_EVENT_TYPES
        .iter()
        .map(|event_type| Value::String((*event_type).to_owned()))
        .collect::<Vec<_>>();
    assert_eq!(native_allowlist, &expected_allowlist);
    assert_eq!(
        fixture
            .get("server_only")
            .and_then(Value::as_object)
            .map(Map::is_empty),
        Some(true)
    );
}

fn empty_comparison(run_id: &str, project: &str, base_oid: &str, head_oid: &str) -> Value {
    json!({
        "run_id": run_id,
        "project": project,
        "object_format": "sha256",
        "base_oid": base_oid,
        "head_oid": head_oid,
        "merge_bases": [base_oid],
        "authored_state_changed": false,
        "authored": {"added": [], "removed": [], "changed": []},
        "derived": {"added": [], "removed": [], "changed": []},
        "artifact_changes": [],
        "measurement_changes": []
    })
}

fn clean_merge_preview(run_id: &str, project: &str, base_oid: &str, head_oid: &str) -> Value {
    json!({
        "run_id": run_id,
        "project": project,
        "object_format": "sha256",
        "base_commit": base_oid,
        "ours_commit": base_oid,
        "theirs_commit": head_oid,
        "clean": true,
        "conflicts": [],
        "merged_entity_ids": [project],
        "authored_state_sha256": "c".repeat(64),
        "invalidated_entities": [],
        "requires_regeneration": true
    })
}

fn remote_status(remote: &str, branch: &str, local_tip: &str, remote_tip: &str) -> Value {
    json!({
        "remote": remote,
        "branch": branch,
        "local_tip": local_tip,
        "remote_tip": remote_tip,
        "state": "up_to_date",
        "ahead": 0,
        "behind": 0
    })
}

fn remote_configuration(name: &str) -> Value {
    json!({
        "name": name,
        "transport": "file",
        "display_url": "local Lattice history · repository.git",
        "authentication": "none",
        "capability": "available",
        "revision": 1,
        "last_attempt": null,
        "last_success": null
    })
}

fn remote_operation(
    id: &str,
    action: &str,
    remote: &str,
    mut request: Value,
    state: &str,
) -> Value {
    let request = request
        .as_object_mut()
        .expect("remote operation request fixture");
    request.entry("branch").or_insert(Value::Null);
    request.entry("prune").or_insert(json!(false));
    request.entry("expected_remote_tip").or_insert(Value::Null);
    request.entry("expected_local_tip").or_insert(Value::Null);
    json!({
        "run_id": HISTORY_RUN,
        "project": HISTORY_PROJECT,
        "object_format": "sha256",
        "id": id,
        "project_id": HISTORY_PROJECT,
        "action": action,
        "remote": remote,
        "request": request,
        "state": state,
        "cancel_requested": state == "cancelled",
        "created_at": "2026-07-17T12:00:00Z",
        "updated_at": "2026-07-17T12:00:01Z",
        "result": null,
        "error": null
    })
}

#[tokio::test]
async fn assistant_event_contract_delivers_turn_status_through_terminal() {
    let server = MockServer::start().await;
    let turn_id = "turn-status-contract";
    let body = [
        assistant_sse_event(turn_id, 1, "accepted", json!({})),
        assistant_sse_event(turn_id, 2, "planning", json!({})),
        assistant_sse_event(
            turn_id,
            3,
            "turn_status",
            json!({
                "phase": "building",
                "completed_steps": 1,
                "total_steps": 3,
                "cost_usd": 0.042,
            }),
        ),
        assistant_sse_event(turn_id, 4, "tool_started", json!({"tool": "cad"})),
        assistant_sse_event(turn_id, 5, "completed", json!({})),
    ]
    .concat();
    Mock::given(method("GET"))
        .and(path(format!("/assistant/turns/{turn_id}/events")))
        .respond_with(ResponseTemplate::new(200).set_body_raw(body, "text/event-stream"))
        .expect(1)
        .mount(&server)
        .await;

    let events = client(&server)
        .assistant_events(turn_id, None)
        .await
        .expect("turn_status must not poison the assistant replay");
    assert_eq!(
        events
            .iter()
            .map(|event| event.event_type.as_str())
            .collect::<Vec<_>>(),
        [
            "accepted",
            "planning",
            "turn_status",
            "tool_started",
            "completed",
        ]
    );
    assert_eq!(events.last().map(|event| event.sequence), Some(5));
    server.verify().await;
}

#[tokio::test]
async fn assistant_event_contract_skips_future_vocabulary_and_delivers_failure() {
    let server = MockServer::start().await;
    let turn_id = "future-event-contract";
    let body = [
        assistant_sse_event(turn_id, 1, "accepted", json!({})),
        assistant_sse_event(
            turn_id,
            2,
            "totally_new_event",
            json!({"must_not_cross": "transport"}),
        ),
        assistant_sse_event(
            turn_id,
            3,
            "failed",
            json!({"code": "verification_not_run"}),
        ),
    ]
    .concat();
    Mock::given(method("GET"))
        .and(path(format!("/assistant/turns/{turn_id}/events")))
        .respond_with(ResponseTemplate::new(200).set_body_raw(body, "text/event-stream"))
        .expect(1)
        .mount(&server)
        .await;

    let events = client(&server)
        .assistant_events(turn_id, None)
        .await
        .expect("future vocabulary must be skipped without ending the replay");
    assert_eq!(
        events
            .iter()
            .map(|event| event.event_type.as_str())
            .collect::<Vec<_>>(),
        ["accepted", "failed"]
    );
    assert_eq!(events.last().map(|event| event.sequence), Some(3));
    assert!(events
        .iter()
        .all(|event| event.data.get("must_not_cross").is_none()));
    server.verify().await;
}

#[tokio::test]
async fn generation_client_methods_use_the_live_http_contract() {
    let server = MockServer::start().await;
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(
        &server,
        "GET",
        "/runs",
        json!({"runs": [{"id": "run-1", "example": "assembly_composer", "status": "running"}]}),
    )
    .await;

    Mock::given(method("POST"))
        .and(path("/runs"))
        .and(body_json(json!({
            "brief": {
                "text": "design anything useful",
                "params": {"units": "mm"},
                "input_artifacts": [{
                    "filename": "notes.txt",
                    "kind": "requirements",
                    "content_base64": "bm90ZXM=",
                    "provenance": {"source": "owner"}
                }]
            }
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id": "general-1"})))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs"))
        .and(body_json(json!({
            "brief": {
                "product_family": "electronics_enclosure",
                "text": "measured enclosure",
                "params": {},
                "input_artifacts": []
            }
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id": "template-1"})))
        .expect(1)
        .mount(&server)
        .await;

    mount_json(
        &server,
        "GET",
        "/runs/run-1/status",
        json!({
            "id": "run-1",
            "status": "finished",
            "state": "PACKAGED",
            "passed": true,
            "tier": "proven",
            "assumptions": ["nominal dimensions"],
            "partial": false,
            "parts": ["base", "lid"],
            "refusal": null,
            "parent": "parent-1",
            "parent_generation": "ver-1",
            "generation": "ver-2",
            "checkpoint_generation": "ver-1",
            "checkpoint_phase": "part_validated",
            "completed_part_specs": ["ps-base"],
            "resumed_from_generation": "ver-1",
            "history_status": "recorded",
            "history_branch": "main",
            "history_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "history_object_format": "sha256"
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-1",
        json!({
            "id": "run-1",
            "example": "electronics_enclosure",
            "intake_kind": "brief",
            "status": "finished",
            "passed": true,
            "generation": "ver-2",
            "history_status": "recorded",
            "history_branch": "main",
            "history_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "history_object_format": "sha256",
            "dirty": ["ps-base"]
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-1/parts",
        json!({
            "generation": "ver-2",
            "parts": [{
                "id": "cmp-base",
                "name": "Base",
                "kind": "generated",
                "disposition": "print",
                "qty": 1,
                "material": "PETG",
                "vendor": null,
                "mpn": null,
                "spec": null,
                "cad": ["cmp-base.stl"]
            }]
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-1/artifacts",
        json!({"generation": "ver-2", "artifacts": ["cmp-base.stl", "package.zip"]}),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-1/checks",
        json!({
            "generation": "ver-2",
            "requirements": [{
                "id": "req-fit",
                "kind": "fit",
                "text": "must fit",
                "verified_by": ["chk-fit"],
                "applies_to": ["cmp-base"],
                "unverifiable": false,
                "status": "pass",
                "evidence": []
            }],
            "results": [{
                "id": "vr-fit",
                "check": "chk-fit",
                "severity": "error",
                "status": "pass",
                "target": {"component": "cmp-base"},
                "run": "run-run-1",
                "generation": "ver-2",
                "producer": "validator",
                "measured": {"clearance_mm": 0.5},
                "expected": {"minimum_mm": 0.2},
                "tolerance": null,
                "message": "clear",
                "suggested_fix": null,
                "requires_geometry_evidence": false,
                "evidence": []
            }]
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/report"))
        .respond_with(
            ResponseTemplate::new(200)
                .insert_header("content-type", "text/markdown")
                .set_body_string("# Verified report"),
        )
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/artifacts/cmp-base.stl"))
        .respond_with(ResponseTemplate::new(200).set_body_bytes(b"solid base".to_vec()))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/package"))
        .respond_with(ResponseTemplate::new(200).set_body_bytes(b"PK package".to_vec()))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-1/edit-targets",
        json!({
            "generation": "ver-2",
            "targets": [{
                "entity": "ps-base",
                "component": "cmp-base",
                "label": "base thickness",
                "field": "parameters.thickness_mm",
                "value": 2.0
            }]
        }),
    )
    .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/iterate"))
        .and(body_json(json!({
            "edits": [{
                "entity": "ps-base",
                "field": "parameters.thickness_mm",
                "new": 2.5
            }],
            "parent_generation": "ver-2"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "child-1",
            "parent": "run-1",
            "parent_generation": "ver-2"
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/iterate"))
        .and(body_json(json!({
            "edits": [{
                "entity": "ps-base",
                "field": "parameters.thickness_mm",
                "new": 3.0
            }],
            "parent_generation": "ver-2",
            "history_branch": "mounting/right"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "child-2",
            "parent": "run-1",
            "parent_generation": "ver-2",
            "history_branch": "mounting/right"
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    assert_eq!(client.health().await.expect("health").status, "ok");
    assert_eq!(
        client.list_runs().await.expect("runs").runs[0].status,
        RunStatus::from("running")
    );

    let mut provenance = Map::new();
    provenance.insert("source".into(), json!("owner"));
    let mut params = Map::new();
    params.insert("units".into(), json!("mm"));
    let general = client
        .create_general_run(
            "design anything useful",
            params,
            vec![InputArtifact {
                filename: "notes.txt".into(),
                kind: "requirements".into(),
                bytes: b"notes".to_vec(),
                provenance,
            }],
        )
        .await
        .expect("general submission");
    assert_eq!(general.run_id, "general-1");
    let template = client
        .create_template_run(
            TemplateFamily::ElectronicsEnclosure,
            "measured enclosure",
            Map::new(),
            Vec::new(),
        )
        .await
        .expect("template submission");
    assert_eq!(template.run_id, "template-1");

    let status = client.status("run-1").await.expect("status");
    assert!(status.status.is_finished());
    assert_eq!(status.parent.as_deref(), Some("parent-1"));
    assert_eq!(status.parts, Some(json!(["base", "lid"])));
    assert_eq!(status.history_status.as_deref(), Some("recorded"));
    assert_eq!(status.history_branch.as_deref(), Some("main"));
    assert_eq!(
        status.history_commit.as_deref(),
        Some("aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    );
    assert_eq!(status.history_object_format.as_deref(), Some("sha256"));
    let run = client.run("run-1").await.expect("run");
    assert_eq!(run.history_status.as_deref(), Some("recorded"));
    assert_eq!(run.history_commit, status.history_commit);
    assert_eq!(run.extra["dirty"], json!(["ps-base"]));
    assert_eq!(client.parts("run-1").await.expect("parts").parts.len(), 1);
    assert_eq!(
        client
            .artifacts("run-1")
            .await
            .expect("artifacts")
            .artifacts[0],
        "cmp-base.stl"
    );
    assert_eq!(
        client.checks("run-1").await.expect("checks").results.len(),
        1
    );
    assert_eq!(
        client.report("run-1").await.expect("report"),
        "# Verified report"
    );
    assert_eq!(
        client
            .artifact_bytes("run-1", "cmp-base.stl")
            .await
            .expect("artifact"),
        b"solid base"
    );
    assert_eq!(
        client.package_bytes("run-1").await.expect("package"),
        b"PK package"
    );
    assert_eq!(
        client
            .edit_targets("run-1")
            .await
            .expect("edit targets")
            .targets[0]
            .field,
        "parameters.thickness_mm"
    );
    let child = client
        .iterate(
            "run-1",
            Some("ver-2".into()),
            vec![Edit {
                entity: "ps-base".into(),
                field: "parameters.thickness_mm".into(),
                new_value: json!(2.5),
            }],
        )
        .await
        .expect("iterate");
    assert_eq!(child.parent.as_deref(), Some("run-1"));
    let branched_child = client
        .iterate_on_history_branch(
            "run-1",
            Some("ver-2".into()),
            "mounting/right",
            vec![Edit {
                entity: "ps-base".into(),
                field: "parameters.thickness_mm".into(),
                new_value: json!(3.0),
            }],
        )
        .await
        .expect("history-aware iterate");
    assert_eq!(
        branched_child.history_branch.as_deref(),
        Some("mounting/right")
    );
    server.verify().await;
}

#[tokio::test]
async fn typed_design_history_methods_match_the_live_contract() {
    let server = MockServer::start().await;
    let base_oid = "a".repeat(64);
    let head_oid = "b".repeat(64);
    let state_hash = format!("sha256:{}", "c".repeat(64));
    let authored_hash = "d".repeat(64);
    let artifact_hash = "e".repeat(64);
    let input_hash = "f".repeat(64);

    mount_json(
        &server,
        "GET",
        "/runs/run-1/history",
        json!({
            "run_id": "run-1",
            "project": "prj-history",
            "generation": "ver-2",
            "active_branch": "mounting/right",
            "active_commit": head_oid,
            "authored_state_sha256": authored_hash,
            "object_format": "sha256",
            "oid_length": 64,
            "sha256_enabled": true,
            "branches": [
                {"name": "main", "tip": base_oid},
                {"name": "mounting/right", "tip": head_oid}
            ]
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/log"))
        .and(query_param("branch", "mounting/right"))
        .and(query_param("limit", "25"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "run-1",
            "project": "prj-history",
            "object_format": "sha256",
            "branch": "mounting/right",
            "commits": [{
                "oid": head_oid,
                "parents": [base_oid],
                "branch": "mounting/right",
                "message": "Record verified run run-1 generation ver-2",
                "committed_at": "2026-07-17T12:00:00Z",
                "source_generation": "ver-2",
                "source_state_hash": state_hash,
                "authored_state_sha256": authored_hash,
                "operation": "commit"
            }]
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/branches"))
        .and(body_json(json!({
            "name": "review/right",
            "from_commit": head_oid
        })))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "run_id": "run-1",
            "project": "prj-history",
            "object_format": "sha256",
            "name": "review/right",
            "tip": head_oid
        })))
        .expect(1)
        .mount(&server)
        .await;

    let artifact_pointer = json!({
        "id": "art-shell",
        "kind": "step",
        "sha256": artifact_hash,
        "size_bytes": 4096,
        "run": "run-run-1",
        "producer": "cad",
        "source_generation": "ver-2",
        "validation_status": "passing",
        "measured_evidence_ids": ["mev-shell"]
    });
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/compare"))
        .and(query_param("base", "main"))
        .and(query_param("head", "mounting/right"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "run-1",
            "project": "prj-history",
            "object_format": "sha256",
            "base_selector": {"kind": "branch", "value": "main"},
            "head_selector": {"kind": "branch", "value": "mounting/right"},
            "base_oid": base_oid,
            "head_oid": head_oid,
            "merge_bases": [base_oid],
            "authored_state_changed": true,
            "authored": {
                "added": [],
                "removed": [],
                "changed": [{
                    "id": "spec-shell",
                    "fields": [{"path": "spec.mount_y", "old": 10.0, "new": 14.0}]
                }]
            },
            "derived": {"added": [], "removed": [], "changed": []},
            "artifact_changes": [{
                "id": "art-shell",
                "before": null,
                "after": artifact_pointer
            }],
            "measurement_changes": [{
                "id": "mev-shell",
                "before": null,
                "after": {"measured": {"offset_mm": 14.0}}
            }]
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/merge-preview"))
        .and(body_json(
            json!({"ours": "main", "theirs": "mounting/right"}),
        ))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "run-1",
            "project": "prj-history",
            "object_format": "sha256",
            "ours_selector": {"kind": "branch", "value": "main"},
            "theirs_selector": {"kind": "branch", "value": "mounting/right"},
            "base_commit": base_oid,
            "ours_commit": base_oid,
            "theirs_commit": head_oid,
            "clean": true,
            "conflicts": [],
            "merged_entity_ids": ["prj-history", "spec-shell"],
            "authored_state_sha256": authored_hash,
            "invalidated_entities": ["art-shell", "mev-shell"],
            "requires_regeneration": true
        })))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        &format!("/runs/run-1/history/commits/{head_oid}"),
        json!({
            "commit": head_oid,
            "parents": [base_oid],
            "run_id": "run-1",
            "project": "prj-history",
            "object_format": "sha256",
            "operation": "commit",
            "source_generation": "ver-2",
            "source_state_hash": state_hash,
            "authored_state_sha256": authored_hash,
            "entity_count": 5,
            "authored_entity_ids": ["prj-history", "spec-shell"],
            "artifact_pointers": [artifact_pointer],
            "input_artifact_pointers": [{
                "id": "inp-drawing",
                "kind": "board_outline",
                "sha256": input_hash,
                "size_bytes": null,
                "path": "inputs/drawing.csv",
                "provenance": {"source": "owner"}
            }]
        }),
    )
    .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/restore"))
        .and(body_json(json!({
            "commit": head_oid,
            "branch": "restore/known-good"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "restored-1",
            "context_run": "run-1",
            "source_run": "run-1",
            "source_commit": head_oid,
            "branch": "restore/known-good",
            "project": "prj-history",
            "object_format": "sha256",
            "requires_regeneration": true
        })))
        .expect(1)
        .mount(&server)
        .await;

    let mut selector_comparison = empty_comparison("run-1", "prj-history", &base_oid, &head_oid);
    selector_comparison["base_selector"] = json!({"kind": "commit", "value": base_oid});
    selector_comparison["head_selector"] = json!({"kind": "branch", "value": "review/right"});
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/compare"))
        .and(query_param("base", base_oid.clone()))
        .and(query_param("head", "review/right"))
        .and(query_param("base_kind", "commit"))
        .and(query_param("head_kind", "branch"))
        .respond_with(ResponseTemplate::new(200).set_body_json(selector_comparison))
        .expect(1)
        .mount(&server)
        .await;
    let mut selector_preview = clean_merge_preview("run-1", "prj-history", &base_oid, &head_oid);
    selector_preview["ours_selector"] = json!({"kind": "commit", "value": base_oid});
    selector_preview["theirs_selector"] = json!({"kind": "branch", "value": "review/right"});
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/merge-preview"))
        .and(body_json(json!({
            "ours": base_oid,
            "theirs": "review/right",
            "ours_kind": "commit",
            "theirs_kind": "branch"
        })))
        .respond_with(ResponseTemplate::new(200).set_body_json(selector_preview))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/restore"))
        .and(header("idempotency-key", "restore-request-0001"))
        .and(body_json(json!({
            "commit": head_oid,
            "branch": "restore/manual"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "restored-2",
            "context_run": "run-1",
            "source_run": "run-1",
            "source_commit": head_oid,
            "branch": "restore/manual",
            "project": "prj-history",
            "object_format": "sha256",
            "requires_regeneration": true
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    let overview = client.history_overview("run-1").await.expect("overview");
    assert_eq!(overview.object_format, HistoryObjectFormat::Sha256);
    assert_eq!(overview.oid_length, 64);
    assert_eq!(overview.branches.len(), 2);

    let log = client
        .history_log(&history_identity("run-1"), "mounting/right", 25)
        .await
        .expect("history log");
    assert_eq!(log.commits[0].parents, [base_oid.clone()]);
    let created = client
        .create_history_branch(&history_identity("run-1"), "review/right", Some(&head_oid))
        .await
        .expect("branch creation");
    assert_eq!(created.tip, head_oid);

    let comparison = client
        .compare_history(&history_identity("run-1"), "main", "mounting/right")
        .await
        .expect("comparison");
    assert!(comparison.authored_state_changed);
    assert_eq!(comparison.authored.changed[0].id, "spec-shell");
    assert_eq!(
        comparison.artifact_changes[0]
            .after
            .as_ref()
            .unwrap()
            .size_bytes,
        Some(4096)
    );

    let preview = client
        .preview_history_merge(&history_identity("run-1"), "main", "mounting/right")
        .await
        .expect("merge preview");
    assert!(preview.clean);
    assert!(preview.requires_regeneration);
    let commit = client
        .history_commit(&history_identity("run-1"), &head_oid)
        .await
        .expect("commit details");
    assert_eq!(commit.artifact_pointers[0].sha256, artifact_hash);
    assert_eq!(commit.input_artifact_pointers[0].sha256, input_hash);

    let selector_comparison = client
        .compare_history_selectors(
            &history_identity("run-1"),
            HistorySelector::commit(&base_oid),
            HistorySelector::branch("review/right"),
        )
        .await
        .expect("selector comparison");
    assert_eq!(
        selector_comparison.base_selector,
        Some(HistorySelector::commit(&base_oid))
    );
    let selector_preview = client
        .preview_history_merge_selectors(
            &history_identity("run-1"),
            HistorySelector::commit(&base_oid),
            HistorySelector::branch("review/right"),
        )
        .await
        .expect("selector merge preview");
    assert_eq!(
        selector_preview.theirs_selector,
        Some(HistorySelector::branch("review/right"))
    );

    let restored = client
        .restore_history(&history_identity("run-1"), &head_oid, "restore/known-good")
        .await
        .expect("restore");
    assert_eq!(restored.run_id, "restored-1");
    assert!(restored.requires_regeneration);
    let restored = client
        .restore_history_with_idempotency(
            &history_identity("run-1"),
            &head_oid,
            "restore/manual",
            "restore-request-0001",
        )
        .await
        .expect("explicit idempotency key");
    assert_eq!(restored.run_id, "restored-2");
    server.verify().await;
}

#[tokio::test]
async fn default_restore_idempotency_is_branch_bound_and_bounded() {
    let server = MockServer::start().await;
    let run_id = "r".repeat(128);
    let commit = "a".repeat(64);
    let route = format!("/runs/{run_id}/history/restore");
    for (branch, restored_run) in [
        ("restore/first", "restored-first"),
        ("restore/second", "restored-second"),
    ] {
        Mock::given(method("POST"))
            .and(path(route.clone()))
            .and(body_json(json!({"commit": commit, "branch": branch})))
            .respond_with(ResponseTemplate::new(202).set_body_json(json!({
                "run_id": restored_run,
                "context_run": run_id,
                "source_run": run_id,
                "source_commit": commit,
                "branch": branch,
                "project": HISTORY_PROJECT,
                "object_format": "sha256",
                "requires_regeneration": true
            })))
            .expect(1)
            .mount(&server)
            .await;
    }

    let client = client(&server);
    client
        .restore_history(&history_identity(&run_id), &commit, "restore/first")
        .await
        .expect("first restore");
    client
        .restore_history(&history_identity(&run_id), &commit, "restore/second")
        .await
        .expect("second restore");

    let requests = server.received_requests().await.expect("request log");
    let mut keys = Vec::new();
    for request in requests {
        let body: Value = serde_json::from_slice(&request.body).expect("restore body");
        assert_eq!(body.as_object().expect("object").len(), 2);
        assert!(!body.as_object().unwrap().contains_key("idempotency_key"));
        let key = request
            .headers
            .get("idempotency-key")
            .expect("Idempotency-Key")
            .to_str()
            .expect("ASCII Idempotency-Key")
            .to_owned();
        assert!((8..=128).contains(&key.len()));
        keys.push(key);
    }
    assert_eq!(keys.len(), 2);
    assert_ne!(keys[0], keys[1]);
    server.verify().await;
}

#[tokio::test]
async fn restore_accepts_a_bounded_historical_source_run_distinct_from_context() {
    let server = MockServer::start().await;
    let commit = "a".repeat(64);
    Mock::given(method("POST"))
        .and(path("/runs/context-run/history/restore"))
        .and(body_json(json!({
            "commit": commit,
            "branch": "restore/older-source"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "restored-run",
            "context_run": "context-run",
            "source_run": "historical-source-run",
            "source_commit": commit,
            "branch": "restore/older-source",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "requires_regeneration": true
        })))
        .expect(1)
        .mount(&server)
        .await;

    let restored = client(&server)
        .restore_history(
            &history_identity("context-run"),
            &commit,
            "restore/older-source",
        )
        .await
        .expect("restore from historical source run");

    assert_eq!(restored.context_run, "context-run");
    assert_eq!(restored.source_run, "historical-source-run");
    assert_eq!(restored.project, HISTORY_PROJECT);
    server.verify().await;
}

#[tokio::test]
async fn restore_rejects_invalid_context_source_and_context_repository_identity() {
    let server = MockServer::start().await;
    let commit = "b".repeat(64);
    let cases = [
        (
            "wrong-context",
            "other-context",
            "historical-source",
            HISTORY_PROJECT,
            "sha256",
            "context_run",
        ),
        (
            "malformed-context",
            "bad/context",
            "historical-source",
            HISTORY_PROJECT,
            "sha256",
            "context_run",
        ),
        (
            "malformed-source",
            "malformed-source",
            "bad/source",
            HISTORY_PROJECT,
            "sha256",
            "source_run",
        ),
        (
            "restored-is-context",
            "restored-is-context",
            "historical-source",
            HISTORY_PROJECT,
            "sha256",
            "run_id",
        ),
        (
            "restored-is-source",
            "restored-is-source",
            "restored-run",
            HISTORY_PROJECT,
            "sha256",
            "run_id",
        ),
        (
            "wrong-project",
            "wrong-project",
            "historical-source",
            "prj-other",
            "sha256",
            "identity",
        ),
        (
            "wrong-object-format",
            "wrong-object-format",
            "historical-source",
            HISTORY_PROJECT,
            "sha1",
            "identity",
        ),
    ];
    for (run_id, context_run, source_run, project, object_format, _) in cases {
        let restored_run = if run_id == "restored-is-context" {
            context_run
        } else {
            "restored-run"
        };
        Mock::given(method("POST"))
            .and(path(format!("/runs/{run_id}/history/restore")))
            .respond_with(ResponseTemplate::new(202).set_body_json(json!({
                "run_id": restored_run,
                "context_run": context_run,
                "source_run": source_run,
                "source_commit": commit,
                "branch": "restore/check",
                "project": project,
                "object_format": object_format,
                "requires_regeneration": true
            })))
            .expect(1)
            .mount(&server)
            .await;
    }

    let client = client(&server);
    for (run_id, _, _, _, _, field) in cases {
        assert_eq!(
            client
                .restore_history(&history_identity(run_id), &commit, "restore/check")
                .await
                .expect_err("invalid restore response identity"),
            identity_error(&format!("/runs/{run_id}/history/restore"), field),
            "restore case {run_id} crossed the typed client boundary"
        );
    }
    server.verify().await;
}

#[tokio::test]
async fn remote_operation_idempotency_uses_the_exact_one_to_128_byte_api_bound() {
    let server = MockServer::start().await;
    let max_key = "k".repeat(128);
    let response_request = json!({
        "branch": null,
        "prune": false,
        "expected_remote_revision": 1
    });
    for (key, id) in [
        ("k", "11111111-2222-4333-8444-555555555561"),
        (max_key.as_str(), "11111111-2222-4333-8444-555555555562"),
    ] {
        Mock::given(method("POST"))
            .and(path("/runs/run-1/history/remotes/origin/fetch"))
            .and(body_json(json!({
                "idempotency_key": key,
                "prune": false,
                "expected_remote_revision": 1
            })))
            .respond_with(
                ResponseTemplate::new(202)
                    .insert_header(
                        "location",
                        format!("/runs/run-1/history/remote-operations/{id}"),
                    )
                    .insert_header("idempotent-replay", "false")
                    .set_body_json(remote_operation(
                        id,
                        "fetch",
                        "origin",
                        response_request.clone(),
                        "queued",
                    )),
            )
            .expect(1)
            .mount(&server)
            .await;
    }
    let client = client(&server);
    for key in ["k", max_key.as_str()] {
        client
            .start_history_remote_fetch(
                &history_identity(HISTORY_RUN),
                "origin",
                RemoteFetchRequest {
                    idempotency_key: key.into(),
                    branch: None,
                    prune: false,
                    expected_remote_revision: 1,
                },
            )
            .await
            .expect("bounded remote idempotency key");
    }
    server.verify().await;
}

#[tokio::test]
async fn remote_operation_acceptance_headers_are_exact_and_bound_to_the_operation() {
    let server = MockServer::start().await;
    let request = json!({
        "branch": null,
        "prune": false,
        "expected_remote_revision": 1,
        "expected_remote_tip": null,
        "expected_local_tip": null
    });
    let cases = [
        (
            "missing-replay",
            "40000000-2222-4333-8444-000000000001",
            Some("false"),
            false,
            false,
        ),
        (
            "missing-location",
            "40000000-2222-4333-8444-000000000002",
            Some("false"),
            false,
            false,
        ),
        (
            "bad-replay",
            "40000000-2222-4333-8444-000000000003",
            Some("TRUE"),
            true,
            false,
        ),
        (
            "wrong-location",
            "40000000-2222-4333-8444-000000000004",
            Some("false"),
            true,
            true,
        ),
    ];
    for (remote, id, replay, include_location, wrong_location) in cases {
        let mut response = ResponseTemplate::new(202).set_body_json(remote_operation(
            id,
            "fetch",
            remote,
            request.clone(),
            "queued",
        ));
        if remote != "missing-replay" {
            response =
                response.insert_header("idempotent-replay", replay.expect("replay header fixture"));
        }
        if include_location {
            let location_id = if wrong_location {
                "40000000-2222-4333-8444-999999999999"
            } else {
                id
            };
            response = response.insert_header(
                "location",
                format!("/runs/run-1/history/remote-operations/{location_id}"),
            );
        } else if remote == "missing-replay" {
            response = response.insert_header(
                "location",
                format!("/runs/run-1/history/remote-operations/{id}"),
            );
        }
        Mock::given(method("POST"))
            .and(path(format!("/runs/run-1/history/remotes/{remote}/fetch")))
            .respond_with(response)
            .expect(1)
            .mount(&server)
            .await;
    }

    let client = client(&server);
    for (remote, _, _, _, _) in cases {
        assert!(matches!(
            client
                .start_history_remote_fetch(
                    &history_identity(HISTORY_RUN),
                    remote,
                    RemoteFetchRequest {
                        idempotency_key: "header-request-0001".into(),
                        branch: None,
                        prune: false,
                        expected_remote_revision: 1,
                    },
                )
                .await
                .expect_err("invalid acceptance headers"),
            ClientError::Decode { .. }
        ));
    }
    server.verify().await;
}

#[tokio::test]
async fn typed_remote_history_methods_match_every_live_route_and_shape() {
    let server = MockServer::start().await;
    let local_tip = "a".repeat(64);
    let remote_tip = "b".repeat(64);
    let configured_remote = json!({
        "name": "origin",
        "transport": "file",
        "display_url": "local Lattice history · repository.git",
        "authentication": "none",
        "capability": "available",
        "revision": 2,
        "last_attempt": null,
        "last_success": null
    });

    mount_json(
        &server,
        "GET",
        "/runs/run-1/history/remotes",
        json!({
            "run_id": HISTORY_RUN,
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remotes": [configured_remote]
        }),
    )
    .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/configure"))
        .and(body_json(json!({
            "name": "origin",
            "url": "file:///tmp/repository.git",
            "expected_revision": 1
        })))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "run_id": HISTORY_RUN,
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "name": "origin",
            "transport": "file",
            "display_url": "local Lattice history · repository.git",
            "authentication": "none",
            "capability": "available",
            "revision": 2,
            "last_attempt": null,
            "last_success": null
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/origin/remove"))
        .and(body_json(json!({"expected_revision": 2})))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": HISTORY_RUN,
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "removed": true,
            "remote": "origin"
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/remotes/origin/status"))
        .and(query_param("branch", "main"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": HISTORY_RUN,
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "branch": "main",
            "local_tip": local_tip,
            "remote_tip": remote_tip,
            "state": "diverged",
            "ahead": 1,
            "behind": 1
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/remotes/origin/branches"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": HISTORY_RUN,
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "branches": [remote_status("origin", "main", &local_tip, &remote_tip)]
        })))
        .expect(1)
        .mount(&server)
        .await;

    let fetch_id = "11111111-2222-4333-8444-555555555551";
    let publish_id = "11111111-2222-4333-8444-555555555552";
    let push_id = "11111111-2222-4333-8444-555555555553";
    let pull_id = "11111111-2222-4333-8444-555555555554";
    let fetch_request = json!({
        "branch": "main",
        "prune": true,
        "expected_remote_revision": 2
    });
    let publish_request = json!({
        "branch": "main",
        "expected_local_tip": local_tip,
        "expected_remote_revision": 2
    });
    let push_request = json!({
        "branch": "main",
        "expected_local_tip": local_tip,
        "expected_remote_tip": remote_tip,
        "expected_remote_revision": 2
    });
    let pull_request = json!({
        "branch": "main",
        "expected_local_tip": local_tip,
        "expected_remote_revision": 2
    });
    for (action, id, key, request, replay) in [
        (
            "fetch",
            fetch_id,
            "fetch-request-0001",
            fetch_request.clone(),
            "false",
        ),
        (
            "publish",
            publish_id,
            "publish-request-0001",
            publish_request.clone(),
            "true",
        ),
        (
            "push",
            push_id,
            "push-request-0001",
            push_request.clone(),
            "false",
        ),
        (
            "pull",
            pull_id,
            "pull-request-0001",
            pull_request.clone(),
            "false",
        ),
    ] {
        let mut request_body = request.clone();
        request_body["idempotency_key"] = json!(key);
        Mock::given(method("POST"))
            .and(path(format!("/runs/run-1/history/remotes/origin/{action}")))
            .and(body_json(request_body))
            .respond_with(
                ResponseTemplate::new(202)
                    .insert_header(
                        "location",
                        format!("/runs/run-1/history/remote-operations/{id}"),
                    )
                    .insert_header("idempotent-replay", replay)
                    .set_body_json(remote_operation(id, action, "origin", request, "queued")),
            )
            .expect(1)
            .mount(&server)
            .await;
    }

    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/origin/create-local"))
        .and(body_json(json!({
            "remote_branch": "concept/a",
            "local_branch": "review/a",
            "expected_remote_tip": remote_tip
        })))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "run_id": HISTORY_RUN,
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "remote_branch": "concept/a",
            "name": "review/a",
            "tip": remote_tip
        })))
        .expect(1)
        .mount(&server)
        .await;
    let mut remote_comparison =
        empty_comparison(HISTORY_RUN, HISTORY_PROJECT, &local_tip, &remote_tip);
    remote_comparison["remote"] = json!("origin");
    remote_comparison["local_branch"] = json!("main");
    remote_comparison["remote_branch"] = json!("origin/main");
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/remotes/origin/compare"))
        .and(query_param("local_branch", "main"))
        .and(query_param("remote_branch", "origin/main"))
        .respond_with(ResponseTemplate::new(200).set_body_json(remote_comparison))
        .expect(1)
        .mount(&server)
        .await;
    let mut remote_preview =
        clean_merge_preview(HISTORY_RUN, HISTORY_PROJECT, &local_tip, &remote_tip);
    remote_preview["remote"] = json!("origin");
    remote_preview["local_branch"] = json!("main");
    remote_preview["remote_branch"] = json!("origin/main");
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/origin/merge-preview"))
        .and(body_json(json!({
            "local_branch": "main",
            "remote_branch": "origin/main"
        })))
        .respond_with(ResponseTemplate::new(200).set_body_json(remote_preview))
        .expect(1)
        .mount(&server)
        .await;

    let observed = remote_operation(
        OPERATION_ID,
        "fetch",
        "origin",
        fetch_request.clone(),
        "running",
    );
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/remote-operations"))
        .and(query_param("limit", "25"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": HISTORY_RUN,
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "operations": [observed]
        })))
        .expect(1)
        .mount(&server)
        .await;
    let mut completed = remote_operation(
        OPERATION_ID,
        "fetch",
        "origin",
        fetch_request.clone(),
        "succeeded",
    );
    completed["result"] = json!({
        "operation_id": OPERATION_ID,
        "action": "fetch",
        "remote": "origin",
        "branches": [remote_status("origin", "main", &local_tip, &remote_tip)],
        "updated_tracking_refs": ["refs/remotes/origin/main"],
        "pruned_tracking_refs": [],
        "local_branch_updated": false,
        "remote_branch_updated": false,
        "atomic_transport": true,
        "reconciled_after_interrupt": false
    });
    mount_json(
        &server,
        "GET",
        &format!("/runs/run-1/history/remote-operations/{OPERATION_ID}"),
        completed,
    )
    .await;
    let mut cancelled_operation = remote_operation(
        OPERATION_ID,
        "fetch",
        "origin",
        fetch_request.clone(),
        "cancelled",
    );
    cancelled_operation["error"] = json!({
        "code": "cancelled",
        "message": "remote operation was cancelled"
    });
    Mock::given(method("POST"))
        .and(path(format!(
            "/runs/run-1/history/remote-operations/{OPERATION_ID}/cancel"
        )))
        .and(body_json(json!({})))
        .respond_with(ResponseTemplate::new(200).set_body_json(cancelled_operation))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    let remotes = client
        .list_history_remotes(&history_identity(HISTORY_RUN))
        .await
        .expect("list remotes");
    assert_eq!(remotes[0].revision, 2);
    let remote = client
        .configure_history_remote(
            &history_identity(HISTORY_RUN),
            "origin",
            "file:///tmp/repository.git",
            Some(1),
        )
        .await
        .expect("configure remote");
    assert_eq!(remote.name, "origin");
    let status = client
        .history_remote_status(&history_identity(HISTORY_RUN), "origin", "main")
        .await
        .expect("remote status");
    assert_eq!(status.state, "diverged");
    let branches = client
        .list_history_remote_branches(&history_identity(HISTORY_RUN), "origin")
        .await
        .expect("remote branches");
    assert_eq!(branches[0].state, "up_to_date");

    let fetch = client
        .start_history_remote_fetch(
            &history_identity(HISTORY_RUN),
            "origin",
            RemoteFetchRequest {
                idempotency_key: "fetch-request-0001".into(),
                branch: Some("main".into()),
                prune: true,
                expected_remote_revision: 2,
            },
        )
        .await
        .expect("fetch");
    assert!(!fetch.idempotent_replay);
    assert_eq!(
        fetch.location.as_deref(),
        Some("/runs/run-1/history/remote-operations/11111111-2222-4333-8444-555555555551")
    );
    let publish = client
        .start_history_remote_publish(
            &history_identity(HISTORY_RUN),
            "origin",
            RemotePublishRequest {
                idempotency_key: "publish-request-0001".into(),
                branch: "main".into(),
                expected_local_tip: local_tip.clone(),
                expected_remote_revision: 2,
            },
        )
        .await
        .expect("publish");
    assert!(publish.idempotent_replay);
    client
        .start_history_remote_push(
            &history_identity(HISTORY_RUN),
            "origin",
            RemotePushRequest {
                idempotency_key: "push-request-0001".into(),
                branch: "main".into(),
                expected_local_tip: local_tip.clone(),
                expected_remote_tip: remote_tip.clone(),
                expected_remote_revision: 2,
            },
        )
        .await
        .expect("push");
    client
        .start_history_remote_pull(
            &history_identity(HISTORY_RUN),
            "origin",
            RemotePullRequest {
                idempotency_key: "pull-request-0001".into(),
                branch: "main".into(),
                expected_local_tip: local_tip.clone(),
                expected_remote_revision: 2,
            },
        )
        .await
        .expect("pull");

    let branch = client
        .create_local_history_branch_from_remote(
            &history_identity(HISTORY_RUN),
            "origin",
            CreateLocalRemoteRequest {
                remote_branch: "concept/a".into(),
                local_branch: "review/a".into(),
                expected_remote_tip: remote_tip.clone(),
            },
        )
        .await
        .expect("create local branch");
    assert_eq!(branch.name, "review/a");
    client
        .compare_history_remote(
            &history_identity(HISTORY_RUN),
            "origin",
            "main",
            "origin/main",
        )
        .await
        .expect("remote compare");
    client
        .preview_history_remote_merge(
            &history_identity(HISTORY_RUN),
            "origin",
            RemoteMergePreviewRequest {
                local_branch: "main".into(),
                remote_branch: "origin/main".into(),
            },
        )
        .await
        .expect("remote merge preview");
    let operations = client
        .list_history_remote_operations(&history_identity(HISTORY_RUN), 25)
        .await
        .expect("list operations");
    assert_eq!(operations[0].id, OPERATION_ID);
    let operation = client
        .get_history_remote_operation(&history_identity(HISTORY_RUN), OPERATION_ID)
        .await
        .expect("get operation");
    assert_eq!(operation.state, "succeeded");
    assert_eq!(
        operation
            .result
            .as_ref()
            .map(|result| result.action.as_str()),
        Some("fetch")
    );
    let cancelled = client
        .cancel_history_remote_operation(&history_identity(HISTORY_RUN), OPERATION_ID)
        .await
        .expect("cancel operation");
    assert!(cancelled.cancel_requested);
    client
        .remove_history_remote(&history_identity(HISTORY_RUN), "origin", 2)
        .await
        .expect("remove remote");
    server.verify().await;
}

#[tokio::test]
async fn history_identity_validation_accepts_sha1_and_rejects_inconsistent_echoes() {
    let server = MockServer::start().await;
    let sha1_oid = "a".repeat(40);
    let sha256_oid = "b".repeat(64);
    let hash = "c".repeat(64);
    mount_json(
        &server,
        "GET",
        "/runs/sha1-run/history",
        json!({
            "run_id": "sha1-run",
            "project": "prj-sha1",
            "generation": "ver-1",
            "active_branch": "main",
            "active_commit": sha1_oid,
            "authored_state_sha256": hash,
            "object_format": "sha1",
            "oid_length": 40,
            "sha256_enabled": false,
            "branches": [{"name": "main", "tip": sha1_oid}]
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/bad-format/history",
        json!({
            "run_id": "bad-format",
            "project": "prj-sha1",
            "generation": "ver-1",
            "active_branch": "main",
            "active_commit": sha1_oid,
            "authored_state_sha256": hash,
            "object_format": "sha1",
            "oid_length": 64,
            "sha256_enabled": false,
            "branches": [{"name": "main", "tip": sha1_oid}]
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/bad-projection/status",
        json!({
            "id": "bad-projection",
            "status": "finished",
            "history_status": "recorded",
            "history_branch": "main",
            "history_commit": sha256_oid,
            "history_object_format": "sha1",
            "history_requires_regeneration": false
        }),
    )
    .await;
    Mock::given(method("POST"))
        .and(path("/runs/bad-restore/history/restore"))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "restored-1",
            "context_run": "bad-restore",
            "source_run": "bad-restore",
            "source_commit": sha256_oid,
            "branch": "restore/wrong-echo",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "requires_regeneration": true
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/bad-regen/history/merge-preview"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "bad-regen",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "ours_selector": {"kind": "branch", "value": "main"},
            "theirs_selector": {"kind": "branch", "value": "mounting/right"},
            "base_commit": sha256_oid,
            "ours_commit": sha256_oid,
            "theirs_commit": "c".repeat(64),
            "clean": true,
            "conflicts": [],
            "merged_entity_ids": [],
            "authored_state_sha256": hash,
            "invalidated_entities": [],
            "requires_regeneration": false
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/bad-log/history/log"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "bad-log",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "branch": "other",
            "commits": []
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    assert_eq!(
        client
            .history_overview("sha1-run")
            .await
            .expect("SHA-1 overview")
            .object_format,
        HistoryObjectFormat::Sha1
    );
    assert_eq!(
        client
            .history_overview("bad-format")
            .await
            .expect_err("OID length mismatch"),
        identity_error("/runs/bad-format/history", "oid_length")
    );
    assert_eq!(
        client
            .restore_history(
                &history_identity("bad-restore"),
                &sha256_oid,
                "restore/expected"
            )
            .await
            .expect_err("restore echo mismatch"),
        identity_error("/runs/bad-restore/history/restore", "branch")
    );
    assert_eq!(
        client
            .status("bad-projection")
            .await
            .expect_err("projection format mismatch"),
        identity_error("/runs/bad-projection/status", "history_commit")
    );
    assert_eq!(
        client
            .preview_history_merge(&history_identity("bad-regen"), "main", "mounting/right")
            .await
            .expect_err("merge regeneration invariant"),
        identity_error(
            "/runs/bad-regen/history/merge-preview",
            "requires_regeneration"
        )
    );
    assert_eq!(
        client
            .history_log(&history_identity("bad-log"), "main", 10)
            .await
            .expect_err("log branch mismatch"),
        identity_error("/runs/bad-log/history/log", "branch")
    );
    server.verify().await;
}

#[tokio::test]
async fn sha1_repository_identity_binds_every_request_and_response_object_id() {
    let server = MockServer::start().await;
    let identity = repository_identity("sha1-bound", "prj-sha1", HistoryObjectFormat::Sha1);
    let oid40 = "a".repeat(40);
    let oid64 = "b".repeat(64);
    let authored_hash = "c".repeat(64);
    mount_json(
        &server,
        "GET",
        &format!("/runs/sha1-bound/history/commits/{oid40}"),
        json!({
            "run_id": "sha1-bound",
            "project": "prj-sha1",
            "object_format": "sha256",
            "commit": oid40,
            "parents": [],
            "operation": "commit",
            "authored_state_sha256": authored_hash,
            "entity_count": 0,
            "authored_entity_ids": []
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/sha1-bound/history/remotes/origin/status"))
        .and(query_param("branch", "main"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "sha1-bound",
            "project": "prj-sha1",
            "object_format": "sha1",
            "remote": "origin",
            "branch": "main",
            "local_tip": oid64,
            "remote_tip": oid40,
            "state": "diverged",
            "ahead": 1,
            "behind": 1
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    assert!(matches!(
        client
            .history_commit(&identity, &oid64)
            .await
            .expect_err("SHA-256 OID under SHA-1 identity"),
        ClientError::InvalidConfiguration(_)
    ));
    assert!(matches!(
        client
            .compare_history_selectors(
                &identity,
                HistorySelector::commit(&oid64),
                HistorySelector::branch("main"),
            )
            .await
            .expect_err("SHA-256 selector under SHA-1 identity"),
        ClientError::InvalidConfiguration(_)
    ));
    assert!(matches!(
        client
            .start_history_remote_publish(
                &identity,
                "origin",
                RemotePublishRequest {
                    idempotency_key: "publish-request-0001".into(),
                    branch: "main".into(),
                    expected_local_tip: oid64.clone(),
                    expected_remote_revision: 1,
                },
            )
            .await
            .expect_err("SHA-256 lease under SHA-1 identity"),
        ClientError::InvalidConfiguration(_)
    ));
    assert!(matches!(
        client
            .history_commit(&identity, &oid40)
            .await
            .expect_err("wrong echoed object format"),
        ClientError::Decode { .. }
    ));
    assert!(matches!(
        client
            .history_remote_status(&identity, "origin", "main")
            .await
            .expect_err("wrong-length remote tip"),
        ClientError::Decode { .. }
    ));
    server.verify().await;
}

#[tokio::test]
async fn adversarial_history_response_identity_and_request_echoes_are_rejected() {
    let server = MockServer::start().await;
    let base_oid = "a".repeat(64);
    let head_oid = "b".repeat(64);

    let mut wrong_compare =
        empty_comparison("selector-compare", HISTORY_PROJECT, &base_oid, &head_oid);
    wrong_compare["base_selector"] = json!({"kind": "commit", "value": "c".repeat(64)});
    wrong_compare["head_selector"] = json!({"kind": "branch", "value": "main"});
    Mock::given(method("GET"))
        .and(path("/runs/selector-compare/history/compare"))
        .and(query_param("base", base_oid.clone()))
        .and(query_param("head", "main"))
        .and(query_param("base_kind", "commit"))
        .and(query_param("head_kind", "branch"))
        .respond_with(ResponseTemplate::new(200).set_body_json(wrong_compare))
        .expect(1)
        .mount(&server)
        .await;

    let mut wrong_preview =
        clean_merge_preview("selector-merge", HISTORY_PROJECT, &base_oid, &head_oid);
    wrong_preview["ours_selector"] = json!({"kind": "commit", "value": "c".repeat(64)});
    wrong_preview["theirs_selector"] = json!({"kind": "branch", "value": "main"});
    Mock::given(method("POST"))
        .and(path("/runs/selector-merge/history/merge-preview"))
        .and(body_json(json!({
            "ours": base_oid,
            "theirs": "main",
            "ours_kind": "commit",
            "theirs_kind": "branch"
        })))
        .respond_with(ResponseTemplate::new(200).set_body_json(wrong_preview))
        .expect(1)
        .mount(&server)
        .await;

    let mut remote_compare = empty_comparison("wrong-run", HISTORY_PROJECT, &base_oid, &head_oid);
    remote_compare["remote"] = json!("origin");
    remote_compare["local_branch"] = json!("main");
    remote_compare["remote_branch"] = json!("origin/main");
    Mock::given(method("GET"))
        .and(path("/runs/remote-compare/history/remotes/origin/compare"))
        .respond_with(ResponseTemplate::new(200).set_body_json(remote_compare))
        .expect(1)
        .mount(&server)
        .await;
    let mut remote_preview =
        clean_merge_preview("wrong-run", HISTORY_PROJECT, &base_oid, &head_oid);
    remote_preview["remote"] = json!("origin");
    remote_preview["local_branch"] = json!("main");
    remote_preview["remote_branch"] = json!("origin/main");
    Mock::given(method("POST"))
        .and(path(
            "/runs/remote-merge/history/remotes/origin/merge-preview",
        ))
        .respond_with(ResponseTemplate::new(200).set_body_json(remote_preview))
        .expect(1)
        .mount(&server)
        .await;

    Mock::given(method("POST"))
        .and(path("/runs/configure-echo/history/remotes/configure"))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "run_id": "configure-echo",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "name": "upstream",
            "transport": "file",
            "display_url": "provider-free remote",
            "authentication": "none",
            "capability": "available",
            "revision": 1
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/status-echo/history/remotes/origin/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "status-echo",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "branch": "other",
            "local_tip": base_oid,
            "remote_tip": head_oid,
            "state": "diverged",
            "ahead": 1,
            "behind": 1
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path(
            "/runs/create-echo/history/remotes/origin/create-local",
        ))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "run_id": "create-echo",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "remote_branch": "origin/main",
            "name": "wrong/local",
            "tip": head_oid
        })))
        .expect(1)
        .mount(&server)
        .await;

    let wrong_operation_id = "99999999-2222-4333-8444-555555555555";
    mount_json(
        &server,
        "GET",
        &format!("/runs/run-1/history/remote-operations/{OPERATION_ID}"),
        remote_operation(
            wrong_operation_id,
            "fetch",
            "origin",
            json!({
                "branch": "main",
                "prune": false,
                "expected_remote_revision": 1
            }),
            "running",
        ),
    )
    .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/origin/fetch"))
        .respond_with(ResponseTemplate::new(202).set_body_json(remote_operation(
            OPERATION_ID,
            "push",
            "upstream",
            json!({
                "branch": "main",
                "prune": false,
                "expected_remote_revision": 1
            }),
            "queued",
        )))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    let results = [
        (
            "selector comparison echo",
            client
                .compare_history_selectors(
                    &history_identity("selector-compare"),
                    HistorySelector::commit(&base_oid),
                    HistorySelector::branch("main"),
                )
                .await
                .map(|_| ()),
        ),
        (
            "selector merge echo",
            client
                .preview_history_merge_selectors(
                    &history_identity("selector-merge"),
                    HistorySelector::commit(&base_oid),
                    HistorySelector::branch("main"),
                )
                .await
                .map(|_| ()),
        ),
        (
            "remote compare run identity",
            client
                .compare_history_remote(
                    &history_identity("remote-compare"),
                    "origin",
                    "main",
                    "origin/main",
                )
                .await
                .map(|_| ()),
        ),
        (
            "remote merge run identity",
            client
                .preview_history_remote_merge(
                    &history_identity("remote-merge"),
                    "origin",
                    RemoteMergePreviewRequest {
                        local_branch: "main".into(),
                        remote_branch: "origin/main".into(),
                    },
                )
                .await
                .map(|_| ()),
        ),
        (
            "configured remote echo",
            client
                .configure_history_remote(
                    &history_identity("configure-echo"),
                    "origin",
                    "file:///tmp/repository.git",
                    None,
                )
                .await
                .map(|_| ()),
        ),
        (
            "status branch echo",
            client
                .history_remote_status(&history_identity("status-echo"), "origin", "main")
                .await
                .map(|_| ()),
        ),
        (
            "created local branch echo",
            client
                .create_local_history_branch_from_remote(
                    &history_identity("create-echo"),
                    "origin",
                    CreateLocalRemoteRequest {
                        remote_branch: "origin/main".into(),
                        local_branch: "expected/local".into(),
                        expected_remote_tip: head_oid.clone(),
                    },
                )
                .await
                .map(|_| ()),
        ),
        (
            "operation id echo",
            client
                .get_history_remote_operation(&history_identity(HISTORY_RUN), OPERATION_ID)
                .await
                .map(|_| ()),
        ),
        (
            "operation action and remote echo",
            client
                .start_history_remote_fetch(
                    &history_identity(HISTORY_RUN),
                    "origin",
                    RemoteFetchRequest {
                        idempotency_key: "fetch-request-0001".into(),
                        branch: Some("main".into()),
                        prune: false,
                        expected_remote_revision: 1,
                    },
                )
                .await
                .map(|_| ()),
        ),
    ];
    for (label, result) in results {
        assert!(
            matches!(result, Err(ClientError::Decode { .. })),
            "{label} crossed the client boundary: {result:?}"
        );
    }
    server.verify().await;
}

#[tokio::test]
async fn hostile_remote_operation_state_and_terminal_shapes_are_rejected() {
    let server = MockServer::start().await;
    let request = json!({
        "branch": "main",
        "prune": false,
        "expected_remote_revision": 1
    });
    let ids = [
        "10000000-2222-4333-8444-555555555551",
        "10000000-2222-4333-8444-555555555552",
        "10000000-2222-4333-8444-555555555553",
        "10000000-2222-4333-8444-555555555554",
        "10000000-2222-4333-8444-555555555555",
        "10000000-2222-4333-8444-555555555556",
    ];
    let mut hostile = Vec::new();

    let mut unknown = remote_operation(ids[0], "teleport", "origin", request.clone(), "mystery");
    unknown["request"]["idempotency_key"] = json!("must-not-cross");
    hostile.push(unknown);

    let mut queued_with_result =
        remote_operation(ids[1], "fetch", "origin", request.clone(), "queued");
    queued_with_result["result"] = json!({
        "operation_id": ids[1],
        "action": "fetch",
        "remote": "origin"
    });
    hostile.push(queued_with_result);

    hostile.push(remote_operation(
        ids[2],
        "fetch",
        "origin",
        request.clone(),
        "succeeded",
    ));
    hostile.push(remote_operation(
        ids[3],
        "fetch",
        "origin",
        request.clone(),
        "failed",
    ));

    let mut mismatched_result =
        remote_operation(ids[4], "fetch", "origin", request.clone(), "succeeded");
    mismatched_result["result"] = json!({
        "operation_id": ids[4],
        "action": "push",
        "remote": "origin"
    });
    hostile.push(mismatched_result);

    let mut hostile_branch = remote_operation(ids[5], "fetch", "origin", request, "succeeded");
    hostile_branch["result"] = json!({
        "operation_id": ids[5],
        "action": "fetch",
        "remote": "origin",
        "branches": [{
            "remote": "upstream",
            "branch": "../../private",
            "local_tip": null,
            "remote_tip": null,
            "state": "remote_only",
            "ahead": 0,
            "behind": 1
        }]
    });
    hostile.push(hostile_branch);

    for (id, operation) in ids.into_iter().zip(hostile) {
        mount_json(
            &server,
            "GET",
            &format!("/runs/run-1/history/remote-operations/{id}"),
            operation,
        )
        .await;
    }
    let client = client(&server);
    for id in ids {
        assert!(matches!(
            client
                .get_history_remote_operation(&history_identity(HISTORY_RUN), id)
                .await
                .expect_err("hostile operation"),
            ClientError::Decode { .. }
        ));
    }
    server.verify().await;
}

#[tokio::test]
async fn hostile_remote_configuration_capability_and_display_values_are_rejected() {
    let server = MockServer::start().await;
    let cases = [
        (
            "hostile-transport",
            json!({
                "name": "origin",
                "transport": "credential-helper",
                "display_url": "provider-free remote",
                "authentication": "none",
                "capability": "available",
                "revision": 1
            }),
        ),
        (
            "hostile-capability",
            json!({
                "name": "origin",
                "transport": "https",
                "display_url": "HTTPS remote · example.invalid/repository.git",
                "authentication": "embedded-password",
                "capability": "trusted-collaborator",
                "revision": 1
            }),
        ),
        (
            "hostile-display",
            json!({
                "name": "origin",
                "transport": "https",
                "display_url": "https://user:secret@example.invalid/repo.git?token=private",
                "authentication": "external-noninteractive-required",
                "capability": "authentication_required",
                "revision": 1
            }),
        ),
    ];
    for (run_id, remote) in &cases {
        mount_json(
            &server,
            "GET",
            &format!("/runs/{run_id}/history/remotes"),
            json!({
                "run_id": run_id,
                "project": HISTORY_PROJECT,
                "object_format": "sha256",
                "remotes": [remote]
            }),
        )
        .await;
    }
    let client = client(&server);
    for (run_id, _) in cases {
        assert!(matches!(
            client
                .list_history_remotes(&history_identity(run_id))
                .await
                .expect_err("hostile remote configuration"),
            ClientError::Decode { .. }
        ));
    }
    server.verify().await;
}

#[tokio::test]
async fn configure_remote_binds_exact_name_and_transport_echoes() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/runs/name-echo/history/remotes/configure"))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "run_id": "name-echo",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "name": "upstream",
            "transport": "file",
            "display_url": "local Lattice history · repository.git",
            "authentication": "none",
            "capability": "available",
            "revision": 1,
            "last_attempt": null,
            "last_success": null
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/transport-echo/history/remotes/configure"))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "run_id": "transport-echo",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "name": "origin",
            "transport": "https",
            "display_url": "https://example.invalid/…/repository.git",
            "authentication": "external-noninteractive-required",
            "capability": "authentication_required",
            "revision": 1,
            "last_attempt": null,
            "last_success": null
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    for run_id in ["name-echo", "transport-echo"] {
        assert!(matches!(
            client
                .configure_history_remote(
                    &history_identity(run_id),
                    "origin",
                    "file:///tmp/repository.git",
                    None,
                )
                .await
                .expect_err("mismatched configure echo"),
            ClientError::Decode { .. }
        ));
    }
    server.verify().await;
}

#[tokio::test]
async fn remote_lists_are_canonical_and_status_values_are_closed() {
    let server = MockServer::start().await;
    let oid = "a".repeat(64);
    for (run_id, remotes) in [
        (
            "unsorted-remotes",
            vec![remote_configuration("zeta"), remote_configuration("alpha")],
        ),
        (
            "duplicate-remotes",
            vec![
                remote_configuration("origin"),
                remote_configuration("origin"),
            ],
        ),
    ] {
        mount_json(
            &server,
            "GET",
            &format!("/runs/{run_id}/history/remotes"),
            json!({
                "run_id": run_id,
                "project": HISTORY_PROJECT,
                "object_format": "sha256",
                "remotes": remotes
            }),
        )
        .await;
    }
    for (run_id, branch_count) in [("max-sync-stamp", 2048), ("large-sync-stamp", 2049)] {
        let mut remote = remote_configuration("origin");
        remote["last_attempt"] = json!({
            "operation_id": "50000000-2222-4333-8444-000000000001",
            "action": "fetch",
            "at": "2026-07-17T12:00:00Z",
            "result": "succeeded",
            "branch_count": branch_count
        });
        mount_json(
            &server,
            "GET",
            &format!("/runs/{run_id}/history/remotes"),
            json!({
                "run_id": run_id,
                "project": HISTORY_PROJECT,
                "object_format": "sha256",
                "remotes": [remote]
            }),
        )
        .await;
    }
    let mut failed_last_success = remote_configuration("origin");
    failed_last_success["last_success"] = json!({
        "operation_id": "50000000-2222-4333-8444-000000000002",
        "action": "fetch",
        "at": "2026-07-17T12:00:00Z",
        "result": "interrupted",
        "branch_count": 1
    });
    mount_json(
        &server,
        "GET",
        "/runs/failed-last-success/history/remotes",
        json!({
            "run_id": "failed-last-success",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remotes": [failed_last_success]
        }),
    )
    .await;
    for (run_id, branches) in [
        (
            "unsorted-branches",
            vec![
                remote_status("origin", "zeta", &oid, &oid),
                remote_status("origin", "alpha", &oid, &oid),
            ],
        ),
        (
            "duplicate-branches",
            vec![
                remote_status("origin", "main", &oid, &oid),
                remote_status("origin", "main", &oid, &oid),
            ],
        ),
    ] {
        mount_json(
            &server,
            "GET",
            &format!("/runs/{run_id}/history/remotes/origin/branches"),
            json!({
                "run_id": run_id,
                "project": HISTORY_PROJECT,
                "object_format": "sha256",
                "remote": "origin",
                "branches": branches
            }),
        )
        .await;
    }
    Mock::given(method("GET"))
        .and(path("/runs/unknown-status/history/remotes/origin/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "unknown-status",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "branch": "main",
            "local_tip": oid,
            "remote_tip": oid,
            "state": "trusted_collaborator",
            "ahead": 0,
            "behind": 0
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/extra-status/history/remotes/origin/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "extra-status",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "branch": "main",
            "local_tip": oid,
            "remote_tip": oid,
            "state": "up_to_date",
            "ahead": 0,
            "behind": 0,
            "trusted": true
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    for run_id in ["unsorted-remotes", "duplicate-remotes"] {
        assert!(matches!(
            client
                .list_history_remotes(&history_identity(run_id))
                .await
                .expect_err("noncanonical remote list"),
            ClientError::Decode { .. }
        ));
    }
    let max_stamp = client
        .list_history_remotes(&history_identity("max-sync-stamp"))
        .await
        .expect("maximum branch-count sync stamp");
    assert_eq!(
        max_stamp[0]
            .last_attempt
            .as_ref()
            .map(|stamp| stamp.branch_count),
        Some(2048)
    );
    assert!(matches!(
        client
            .list_history_remotes(&history_identity("large-sync-stamp"))
            .await
            .expect_err("oversized branch-count sync stamp"),
        ClientError::Decode { .. }
    ));
    assert!(matches!(
        client
            .list_history_remotes(&history_identity("failed-last-success"))
            .await
            .expect_err("a failed attempt cannot be projected as last success"),
        ClientError::Decode { .. }
    ));
    for run_id in ["unsorted-branches", "duplicate-branches"] {
        assert!(matches!(
            client
                .list_history_remote_branches(&history_identity(run_id), "origin")
                .await
                .expect_err("noncanonical branch status list"),
            ClientError::Decode { .. }
        ));
    }
    for run_id in ["unknown-status", "extra-status"] {
        assert!(matches!(
            client
                .history_remote_status(&history_identity(run_id), "origin", "main")
                .await
                .expect_err("hostile status projection"),
            ClientError::Decode { .. }
        ));
    }
    server.verify().await;
}

#[tokio::test]
async fn public_operation_requests_and_tracking_ref_lists_are_canonical() {
    let server = MockServer::start().await;
    let complete_request = json!({
        "branch": "main",
        "prune": false,
        "expected_remote_revision": 1,
        "expected_remote_tip": null,
        "expected_local_tip": null
    });
    let request_fields = [
        "branch",
        "prune",
        "expected_remote_revision",
        "expected_remote_tip",
        "expected_local_tip",
    ];
    let mut ids = Vec::new();
    for (index, field) in request_fields.into_iter().enumerate() {
        let id = format!("20000000-2222-4333-8444-{:012}", index + 1);
        let mut operation =
            remote_operation(&id, "fetch", "origin", complete_request.clone(), "running");
        operation["request"]
            .as_object_mut()
            .expect("request object")
            .remove(field);
        mount_json(
            &server,
            "GET",
            &format!("/runs/run-1/history/remote-operations/{id}"),
            operation,
        )
        .await;
        ids.push(id);
    }
    for (id, updated, pruned) in [
        (
            "20000000-2222-4333-8444-000000000006",
            vec!["zeta", "alpha"],
            Vec::new(),
        ),
        (
            "20000000-2222-4333-8444-000000000007",
            Vec::new(),
            vec!["main", "main"],
        ),
    ] {
        let mut operation =
            remote_operation(id, "fetch", "origin", complete_request.clone(), "succeeded");
        operation["result"] = json!({
            "operation_id": id,
            "action": "fetch",
            "remote": "origin",
            "branches": [],
            "updated_tracking_refs": updated,
            "pruned_tracking_refs": pruned,
            "local_branch_updated": false,
            "remote_branch_updated": false,
            "atomic_transport": true,
            "reconciled_after_interrupt": false
        });
        mount_json(
            &server,
            "GET",
            &format!("/runs/run-1/history/remote-operations/{id}"),
            operation,
        )
        .await;
        ids.push(id.into());
    }

    let client = client(&server);
    for id in ids {
        assert!(matches!(
            client
                .get_history_remote_operation(&history_identity(HISTORY_RUN), &id)
                .await
                .expect_err("noncanonical operation projection"),
            ClientError::Decode { .. }
        ));
    }
    server.verify().await;
}

#[tokio::test]
async fn operation_error_messages_and_details_are_bounded_safe_scalars() {
    let server = MockServer::start().await;
    let request = json!({
        "branch": null,
        "prune": false,
        "expected_remote_revision": 1,
        "expected_remote_tip": null,
        "expected_local_tip": null
    });
    let mut hostile_errors = Vec::new();
    hostile_errors.push(json!({
        "code": "remote_unreachable",
        "message": "m".repeat(241),
        "details": {}
    }));
    hostile_errors.push(json!({
        "code": "remote_unreachable",
        "message": "bounded",
        "details": (0..17)
            .map(|index| (format!("field_{index}"), json!(index)))
            .collect::<Map<String, Value>>()
    }));
    hostile_errors.push(json!({
        "code": "remote_unreachable",
        "message": "bounded",
        "details": {"Bad-Key": true}
    }));
    hostile_errors.push(json!({
        "code": "remote_unreachable",
        "message": "bounded",
        "details": {"diagnostic": {"secret": "nested"}}
    }));
    hostile_errors.push(json!({
        "code": "remote_unreachable",
        "message": "bounded",
        "details": {"diagnostic": "x".repeat(257)}
    }));

    let mut hostile_ids = Vec::new();
    for (index, error) in hostile_errors.into_iter().enumerate() {
        let id = format!("30000000-2222-4333-8444-{:012}", index + 1);
        let mut operation = remote_operation(&id, "fetch", "origin", request.clone(), "failed");
        operation["error"] = error;
        mount_json(
            &server,
            "GET",
            &format!("/runs/run-1/history/remote-operations/{id}"),
            operation,
        )
        .await;
        hostile_ids.push(id);
    }

    let valid_id = "30000000-2222-4333-8444-000000000006";
    let mut valid_details = (0..15)
        .map(|index| (format!("field_{index}"), json!(index)))
        .collect::<Map<String, Value>>();
    valid_details.insert("maximum_text".into(), json!("x".repeat(256)));
    let mut valid = remote_operation(valid_id, "fetch", "origin", request, "failed");
    valid["error"] = json!({
        "code": "remote_unreachable",
        "message": "m".repeat(240),
        "details": valid_details
    });
    mount_json(
        &server,
        "GET",
        &format!("/runs/run-1/history/remote-operations/{valid_id}"),
        valid,
    )
    .await;

    let client = client(&server);
    for id in hostile_ids {
        assert!(matches!(
            client
                .get_history_remote_operation(&history_identity(HISTORY_RUN), &id)
                .await
                .expect_err("unsafe operation error"),
            ClientError::Decode { .. }
        ));
    }
    let valid = client
        .get_history_remote_operation(&history_identity(HISTORY_RUN), valid_id)
        .await
        .expect("bounded error details");
    assert_eq!(valid.error.expect("error").details.len(), 16);
    server.verify().await;
}

#[tokio::test]
async fn every_history_response_requires_bound_run_project_and_object_format_identity() {
    let server = MockServer::start().await;
    let base_oid = "a".repeat(64);
    let head_oid = "b".repeat(64);
    let authored_hash = "c".repeat(64);

    mount_json(
        &server,
        "GET",
        "/runs/missing-log/history/log",
        json!({"branch": "main", "commits": []}),
    )
    .await;
    Mock::given(method("POST"))
        .and(path("/runs/missing-branch/history/branches"))
        .respond_with(ResponseTemplate::new(201).set_body_json(json!({
            "name": "review/a",
            "tip": head_oid
        })))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        &format!("/runs/missing-commit/history/commits/{head_oid}"),
        json!({
            "commit": head_oid,
            "parents": [base_oid],
            "project": HISTORY_PROJECT,
            "operation": "commit",
            "authored_state_sha256": authored_hash,
            "entity_count": 0,
            "authored_entity_ids": []
        }),
    )
    .await;
    let mut comparison = empty_comparison("missing-compare", HISTORY_PROJECT, &base_oid, &head_oid);
    comparison
        .as_object_mut()
        .expect("comparison object")
        .retain(|key, _| !matches!(key.as_str(), "run_id" | "project" | "object_format"));
    Mock::given(method("GET"))
        .and(path("/runs/missing-compare/history/compare"))
        .respond_with(ResponseTemplate::new(200).set_body_json(comparison))
        .expect(1)
        .mount(&server)
        .await;
    let mut preview = clean_merge_preview("missing-merge", HISTORY_PROJECT, &base_oid, &head_oid);
    preview
        .as_object_mut()
        .expect("preview object")
        .retain(|key, _| !matches!(key.as_str(), "run_id" | "project" | "object_format"));
    Mock::given(method("POST"))
        .and(path("/runs/missing-merge/history/merge-preview"))
        .respond_with(ResponseTemplate::new(200).set_body_json(preview))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/missing-restore/history/restore"))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "restored-identity",
            "context_run": "missing-restore",
            "source_run": "missing-restore",
            "source_commit": head_oid,
            "branch": "restore/a",
            "requires_regeneration": true
        })))
        .expect(1)
        .mount(&server)
        .await;
    let mut operation = remote_operation(
        OPERATION_ID,
        "fetch",
        "origin",
        json!({
            "branch": "main",
            "prune": false,
            "expected_remote_revision": 1
        }),
        "running",
    );
    operation
        .as_object_mut()
        .expect("operation object")
        .retain(|key, _| !matches!(key.as_str(), "project" | "object_format"));
    mount_json(
        &server,
        "GET",
        &format!("/runs/run-1/history/remote-operations/{OPERATION_ID}"),
        operation,
    )
    .await;

    let client = client(&server);
    let results = [
        (
            "history log",
            client
                .history_log(&history_identity("missing-log"), "main", 10)
                .await
                .map(|_| ()),
        ),
        (
            "history branch",
            client
                .create_history_branch(
                    &history_identity("missing-branch"),
                    "review/a",
                    Some(&head_oid),
                )
                .await
                .map(|_| ()),
        ),
        (
            "commit detail",
            client
                .history_commit(&history_identity("missing-commit"), &head_oid)
                .await
                .map(|_| ()),
        ),
        (
            "comparison",
            client
                .compare_history(&history_identity("missing-compare"), "main", "review/a")
                .await
                .map(|_| ()),
        ),
        (
            "merge preview",
            client
                .preview_history_merge(&history_identity("missing-merge"), "main", "review/a")
                .await
                .map(|_| ()),
        ),
        (
            "restore",
            client
                .restore_history_with_idempotency(
                    &history_identity("missing-restore"),
                    &head_oid,
                    "restore/a",
                    "restore-identity-0001",
                )
                .await
                .map(|_| ()),
        ),
        (
            "remote operation",
            client
                .get_history_remote_operation(&history_identity(HISTORY_RUN), OPERATION_ID)
                .await
                .map(|_| ()),
        ),
    ];
    for (label, result) in results {
        assert!(
            matches!(result, Err(ClientError::Decode { .. })),
            "{label} without repository identity crossed the client boundary: {result:?}"
        );
    }
    server.verify().await;
}

#[tokio::test]
async fn malformed_history_inputs_are_rejected_before_http() {
    let server = MockServer::start().await;
    let client = client(&server);
    for project in ["", "project", "prj-", "prj-private/path", &"p".repeat(133)] {
        let identity = repository_identity("run-1", project, HistoryObjectFormat::Sha256);
        assert!(matches!(
            client
                .list_history_remotes(&identity)
                .await
                .expect_err("project identity"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    assert!(matches!(
        client
            .history_log(&history_identity("run-1"), "../../escape", 10)
            .await
            .expect_err("branch"),
        ClientError::InvalidConfiguration(_)
    ));
    assert!(matches!(
        client
            .history_log(&history_identity("run-1"), "main", 0)
            .await
            .expect_err("limit"),
        ClientError::InvalidConfiguration(_)
    ));
    for oid in ["HEAD~1", &"A".repeat(40), &"a".repeat(39)] {
        assert!(matches!(
            client
                .history_commit(&history_identity("run-1"), oid)
                .await
                .expect_err("OID"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    for selector in [
        HistorySelector::branch("../main"),
        HistorySelector::commit("A".repeat(64)),
        HistorySelector::commit("a".repeat(63)),
    ] {
        assert!(matches!(
            client
                .compare_history_selectors(
                    &history_identity("run-1"),
                    selector,
                    HistorySelector::branch("main")
                )
                .await
                .expect_err("selector"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    for remote in [
        "",
        "../origin",
        "origin/name",
        &"o".repeat(33),
        "bad\nname",
        "Origin",
        "1origin",
        "origin_name",
        "origin.name",
    ] {
        assert!(matches!(
            client
                .list_history_remote_branches(&history_identity("run-1"), remote)
                .await
                .expect_err("remote name"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    for url in [
        "",
        "file:///tmp/has a space.git",
        "file:///tmp/has\nnewline.git",
        "file:///tmp/café.git",
        "file:///tmp/history.git",
        "file:///tmp/../repository.git",
        "https://user:secret@example.invalid/repository.git",
        "https://example.invalid/repository.git?token=private",
        "HTTPS://example.invalid/repository.git",
        "https://example.invalid/repository%2egit",
        &"x".repeat(4097),
    ] {
        assert!(matches!(
            client
                .configure_history_remote(&history_identity("run-1"), "origin", url, None)
                .await
                .expect_err("remote URL"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    for revision in [0, i64::MAX as u64 + 1] {
        assert!(matches!(
            client
                .configure_history_remote(
                    &history_identity("run-1"),
                    "origin",
                    "file:///tmp/repository.git",
                    Some(revision),
                )
                .await
                .expect_err("remote revision"),
            ClientError::InvalidConfiguration(_)
        ));
        assert!(matches!(
            client
                .remove_history_remote(&history_identity("run-1"), "origin", revision)
                .await
                .expect_err("remote revision"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    let too_long_key = "x".repeat(129);
    for (idempotency_key, revision) in [
        (too_long_key.as_str(), 1),
        ("invalid/key", 1),
        ("invalid:key", 1),
        ("fetch-request-0001", 0),
        ("fetch-request-0001", i64::MAX as u64 + 1),
    ] {
        assert!(matches!(
            client
                .start_history_remote_fetch(
                    &history_identity("run-1"),
                    "origin",
                    RemoteFetchRequest {
                        idempotency_key: idempotency_key.into(),
                        branch: Some("main".into()),
                        prune: false,
                        expected_remote_revision: revision,
                    },
                )
                .await
                .expect_err("operation bounds"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    assert!(matches!(
        client
            .start_history_remote_push(
                &history_identity("run-1"),
                "origin",
                RemotePushRequest {
                    idempotency_key: "push-request-0001".into(),
                    branch: "main".into(),
                    expected_local_tip: "A".repeat(64),
                    expected_remote_tip: "b".repeat(64),
                    expected_remote_revision: 1,
                },
            )
            .await
            .expect_err("uppercase object ID"),
        ClientError::InvalidConfiguration(_)
    ));
    for limit in [0, 201] {
        assert!(matches!(
            client
                .list_history_remote_operations(&history_identity("run-1"), limit)
                .await
                .expect_err("operation limit"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    for operation_id in [
        "../operation",
        "11111111-2222-3333-4444-55555555555",
        "11111111-2222-3333-4444-55555555555g",
        "AAAAAAAA-BBBB-4CCC-8DDD-EEEEEEEEEEEE",
    ] {
        assert!(matches!(
            client
                .get_history_remote_operation(&history_identity("run-1"), operation_id)
                .await
                .expect_err("operation UUID"),
            ClientError::InvalidConfiguration(_)
        ));
    }
    assert!(server
        .received_requests()
        .await
        .expect("request log")
        .is_empty());
}

#[tokio::test]
async fn history_collections_are_bounded_before_crossing_the_client_boundary() {
    let server = MockServer::start().await;
    let oid = "a".repeat(64);
    let hash = "b".repeat(64);

    let mut overview_branches = vec![json!({"name": "main", "tip": oid})];
    overview_branches
        .extend((0..1024).map(|index| json!({"name": format!("b{index}"), "tip": oid})));
    mount_json(
        &server,
        "GET",
        "/runs/large-overview/history",
        json!({
            "run_id": "large-overview",
            "project": HISTORY_PROJECT,
            "generation": "ver-1",
            "active_branch": "main",
            "active_commit": oid,
            "authored_state_sha256": hash,
            "object_format": "sha256",
            "oid_length": 64,
            "sha256_enabled": true,
            "branches": overview_branches
        }),
    )
    .await;
    let commit = json!({
        "oid": oid,
        "parents": [],
        "branch": "main",
        "message": "bounded log entry",
        "committed_at": "2026-07-17T12:00:00Z",
        "authored_state_sha256": hash,
        "operation": "commit"
    });
    Mock::given(method("GET"))
        .and(path("/runs/large-log/history/log"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "large-log",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "branch": "main",
            "commits": vec![commit; 201]
        })))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/large-commit/history/commits/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        json!({
            "run_id": "large-commit",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "commit": oid,
            "parents": [],
            "operation": "commit",
            "authored_state_sha256": hash,
            "entity_count": 1025,
            "authored_entity_ids": [],
            "authored_entities": vec![json!({"id": "entity"}); 1025]
        }),
    )
    .await;
    let mut comparison = empty_comparison("large-compare", HISTORY_PROJECT, &oid, &oid);
    comparison["base_selector"] = json!({"kind": "branch", "value": "main"});
    comparison["head_selector"] = json!({"kind": "branch", "value": "review/a"});
    comparison["authored"]["added"] = json!(vec!["entity"; 1025]);
    Mock::given(method("GET"))
        .and(path("/runs/large-compare/history/compare"))
        .respond_with(ResponseTemplate::new(200).set_body_json(comparison))
        .expect(1)
        .mount(&server)
        .await;
    let mut preview = clean_merge_preview("large-merge", HISTORY_PROJECT, &oid, &oid);
    preview["ours_selector"] = json!({"kind": "branch", "value": "main"});
    preview["theirs_selector"] = json!({"kind": "branch", "value": "review/a"});
    preview["merged_entity_ids"] = json!(vec!["entity"; 1025]);
    Mock::given(method("POST"))
        .and(path("/runs/large-merge/history/merge-preview"))
        .respond_with(ResponseTemplate::new(200).set_body_json(preview))
        .expect(1)
        .mount(&server)
        .await;

    let remotes = (0..17)
        .map(|index| {
            json!({
                "name": format!("r{index}"),
                "transport": "file",
                "display_url": "provider-free remote",
                "authentication": "none",
                "capability": "available",
                "revision": 1
            })
        })
        .collect::<Vec<_>>();
    mount_json(
        &server,
        "GET",
        "/runs/large-remotes/history/remotes",
        json!({
            "run_id": "large-remotes",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remotes": remotes
        }),
    )
    .await;
    let statuses = (0..2049)
        .map(|index| remote_status("origin", &format!("b{index}"), &oid, &oid))
        .collect::<Vec<_>>();
    mount_json(
        &server,
        "GET",
        "/runs/large-statuses/history/remotes/origin/branches",
        json!({
            "run_id": "large-statuses",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "remote": "origin",
            "branches": statuses
        }),
    )
    .await;
    let mut operation = remote_operation(
        OPERATION_ID,
        "fetch",
        "origin",
        json!({
            "branch": "main",
            "prune": false,
            "expected_remote_revision": 1
        }),
        "succeeded",
    );
    operation["run_id"] = json!("large-operations");
    operation["project"] = json!(HISTORY_PROJECT);
    let operations = vec![operation; 257];
    Mock::given(method("GET"))
        .and(path("/runs/large-operations/history/remote-operations"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "large-operations",
            "project": HISTORY_PROJECT,
            "object_format": "sha256",
            "operations": operations
        })))
        .expect(1)
        .mount(&server)
        .await;

    let client = client(&server);
    let results = [
        (
            "overview branches",
            client.history_overview("large-overview").await.map(|_| ()),
        ),
        (
            "history log",
            client
                .history_log(&history_identity("large-log"), "main", 200)
                .await
                .map(|_| ()),
        ),
        (
            "commit entities",
            client
                .history_commit(&history_identity("large-commit"), &oid)
                .await
                .map(|_| ()),
        ),
        (
            "comparison entities",
            client
                .compare_history(&history_identity("large-compare"), "main", "review/a")
                .await
                .map(|_| ()),
        ),
        (
            "merge entities",
            client
                .preview_history_merge(&history_identity("large-merge"), "main", "review/a")
                .await
                .map(|_| ()),
        ),
        (
            "remote configurations",
            client
                .list_history_remotes(&history_identity("large-remotes"))
                .await
                .map(|_| ()),
        ),
        (
            "remote branch statuses",
            client
                .list_history_remote_branches(&history_identity("large-statuses"), "origin")
                .await
                .map(|_| ()),
        ),
        (
            "remote operations",
            client
                .list_history_remote_operations(&history_identity("large-operations"), 200)
                .await
                .map(|_| ()),
        ),
    ];
    for (label, result) in results {
        assert!(
            matches!(result, Err(ClientError::Decode { .. })),
            "oversized {label} crossed the client boundary: {result:?}"
        );
    }
    server.verify().await;
}

#[tokio::test]
async fn immutable_assets_are_typed_and_downloads_verify_the_advertised_hash() {
    let server = MockServer::start().await;
    let content = b"immutable artifact bytes";
    let hash = "4e5dd5cddfe6ca669736dac91231b75e7b7e7949f5152e9aaeb810cd2ede2076";
    mount_json(
        &server,
        "GET",
        "/runs/run-1/artifacts",
        json!({
            "generation": "ver-2",
            "artifacts": ["part #1.step", "part+v1.step"],
            "immutable_assets": [
                {
                    "name": "part #1.step",
                    "sha256": hash,
                    "url": format!(
                        "/runs/run-1/artifacts/part%20%231.step/sha256/{hash}"
                    )
                },
                {
                    "name": "part+v1.step",
                    "sha256": hash,
                    "url": format!(
                        "/runs/run-1/artifacts/part%2Bv1.step/sha256/{hash}"
                    )
                }
            ]
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path(format!(
            "/runs/run-1/artifacts/part%20%231.step/sha256/{hash}"
        )))
        .respond_with(ResponseTemplate::new(200).set_body_bytes(content.to_vec()))
        .expect(2)
        .mount(&server)
        .await;

    let asset_client = client(&server);
    let assets = asset_client
        .artifacts("run-1")
        .await
        .expect("artifact list");
    assert_eq!(assets.immutable_assets[0].sha256, hash);
    assert_eq!(assets.immutable_assets[1].name, "part+v1.step");
    assert_eq!(
        asset_client
            .immutable_artifact_bytes("run-1", &assets.immutable_assets[0])
            .await
            .expect("descriptor download"),
        content
    );
    assert_eq!(
        asset_client
            .artifact_bytes_by_sha256("run-1", "part #1.step", hash)
            .await
            .expect("hash-addressed download"),
        content
    );
    server.verify().await;

    let corrupt = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path(format!(
            "/runs/run-1/artifacts/part.step/sha256/{hash}"
        )))
        .respond_with(ResponseTemplate::new(200).set_body_bytes(b"wrong".to_vec()))
        .expect(1)
        .mount(&corrupt)
        .await;
    assert_eq!(
        client(&corrupt)
            .artifact_bytes_by_sha256("run-1", "part.step", hash)
            .await
            .expect_err("local hash mismatch"),
        ClientError::Decode {
            path: format!("/runs/run-1/artifacts/part.step/sha256/{hash}"),
            message: "immutable artifact bytes did not match their SHA-256".into()
        }
    );
    corrupt.verify().await;
}

#[tokio::test]
async fn status_errors_remain_structured_and_distinct() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/runs/missing"))
        .respond_with(ResponseTemplate::new(404).set_body_json(json!({"detail": "unknown run id"})))
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/busy/artifacts"))
        .respond_with(
            ResponseTemplate::new(409).set_body_json(json!({"detail": "run not finished"})),
        )
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/health"))
        .respond_with(
            ResponseTemplate::new(503).set_body_json(json!({"detail": {"code": "offline"}})),
        )
        .mount(&server)
        .await;
    let restore_oid = "a".repeat(64);
    Mock::given(method("POST"))
        .and(path("/runs/busy/history/restore"))
        .respond_with(ResponseTemplate::new(409).set_body_json(json!({
            "error": {
                "code": "idempotency_conflict",
                "message": "the idempotency key was already used"
            }
        })))
        .mount(&server)
        .await;
    let client = client(&server);

    match client.run("missing").await.expect_err("404") {
        ClientError::NotFound { envelope, .. } => {
            assert_eq!(envelope.detail, json!("unknown run id"));
        }
        error => panic!("unexpected 404 error: {error:?}"),
    }
    match client.artifacts("busy").await.expect_err("409") {
        ClientError::Conflict { envelope, .. } => {
            assert_eq!(envelope.detail, json!("run not finished"));
        }
        error => panic!("unexpected 409 error: {error:?}"),
    }
    match client.health().await.expect_err("503") {
        ClientError::Server {
            status, envelope, ..
        } => {
            assert_eq!(status, 503);
            assert_eq!(envelope.detail, json!({"code": "offline"}));
        }
        error => panic!("unexpected server error: {error:?}"),
    }
    match client
        .restore_history(&history_identity("busy"), &restore_oid, "restore/retry")
        .await
        .expect_err("structured 409")
    {
        ClientError::Conflict { envelope, .. } => {
            assert_eq!(envelope.code(), Some("idempotency_conflict"));
            assert_eq!(
                envelope.message(),
                Some("the idempotency key was already used")
            );
            assert!(envelope.extra.contains_key("error"));
        }
        error => panic!("unexpected structured conflict: {error:?}"),
    }
}

#[tokio::test]
async fn remote_history_errors_timeouts_and_json_body_limits_remain_typed() {
    let errors = MockServer::start().await;
    let local_tip = "a".repeat(64);
    let remote_tip = "b".repeat(64);
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/origin/push"))
        .respond_with(ResponseTemplate::new(409).set_body_json(json!({
            "detail": {
                "code": "stale_lease",
                "message": "the remote branch moved",
                "details": {"remote": "origin", "branch": "main"}
            }
        })))
        .expect(1)
        .mount(&errors)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/origin/fetch"))
        .respond_with(ResponseTemplate::new(503).set_body_json(json!({
            "detail": {
                "code": "authentication_required",
                "message": "noninteractive credentials are unavailable"
            }
        })))
        .expect(1)
        .mount(&errors)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-1/history/remotes/configure"))
        .respond_with(ResponseTemplate::new(422).set_body_json(json!({
            "detail": [{
                "type": "extra_forbidden",
                "loc": ["body", "unexpected"],
                "msg": "Extra inputs are not permitted"
            }]
        })))
        .expect(1)
        .mount(&errors)
        .await;
    let error_client = client(&errors);
    match error_client
        .start_history_remote_push(
            &history_identity(HISTORY_RUN),
            "origin",
            RemotePushRequest {
                idempotency_key: "push-request-0001".into(),
                branch: "main".into(),
                expected_local_tip: local_tip,
                expected_remote_tip: remote_tip,
                expected_remote_revision: 1,
            },
        )
        .await
        .expect_err("stale lease")
    {
        ClientError::Conflict { path, envelope } => {
            assert_eq!(path, "/runs/run-1/history/remotes/origin/push");
            assert_eq!(envelope.code(), Some("stale_lease"));
            assert_eq!(envelope.message(), Some("the remote branch moved"));
        }
        error => panic!("unexpected stale-lease error: {error:?}"),
    }
    match error_client
        .start_history_remote_fetch(
            &history_identity(HISTORY_RUN),
            "origin",
            RemoteFetchRequest {
                idempotency_key: "fetch-request-0001".into(),
                branch: None,
                prune: false,
                expected_remote_revision: 1,
            },
        )
        .await
        .expect_err("authentication unavailable")
    {
        ClientError::Server {
            status,
            path,
            envelope,
        } => {
            assert_eq!(status, 503);
            assert_eq!(path, "/runs/run-1/history/remotes/origin/fetch");
            assert_eq!(envelope.code(), Some("authentication_required"));
        }
        error => panic!("unexpected authentication error: {error:?}"),
    }
    match error_client
        .configure_history_remote(
            &history_identity(HISTORY_RUN),
            "origin",
            "file:///tmp/repository.git",
            None,
        )
        .await
        .expect_err("structured validation error")
    {
        ClientError::Rejected {
            status,
            path,
            envelope,
        } => {
            assert_eq!(status, 422);
            assert_eq!(path, "/runs/run-1/history/remotes/configure");
            assert!(envelope.detail.is_array());
        }
        error => panic!("unexpected validation error: {error:?}"),
    }
    errors.verify().await;

    let delayed = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/remotes"))
        .respond_with(
            ResponseTemplate::new(200)
                .set_delay(Duration::from_millis(100))
                .set_body_json(json!({
                    "run_id": HISTORY_RUN,
                    "project": HISTORY_PROJECT,
                    "object_format": "sha256",
                    "remotes": []
                })),
        )
        .expect(1)
        .mount(&delayed)
        .await;
    let timeout_client = LatticeClient::with_config(
        delayed.uri(),
        ClientConfig {
            connect_timeout: Duration::from_millis(20),
            request_timeout: Duration::from_millis(20),
            ..ClientConfig::default()
        },
    )
    .expect("timeout client");
    assert_eq!(
        timeout_client
            .list_history_remotes(&history_identity(HISTORY_RUN))
            .await
            .expect_err("remote timeout"),
        ClientError::Timeout {
            method: "GET".into(),
            path: "/runs/run-1/history/remotes".into()
        }
    );
    delayed.verify().await;

    let oversized = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/history/remotes"))
        .respond_with(ResponseTemplate::new(200).set_body_bytes(b"12345".to_vec()))
        .expect(1)
        .mount(&oversized)
        .await;
    let limited = LatticeClient::with_config(
        oversized.uri(),
        ClientConfig {
            json_response_limit: 4,
            ..ClientConfig::default()
        },
    )
    .expect("JSON-limited client");
    assert_eq!(
        limited
            .list_history_remotes(&history_identity(HISTORY_RUN))
            .await
            .expect_err("history JSON limit"),
        ClientError::ResponseTooLarge {
            path: "/runs/run-1/history/remotes".into(),
            limit_bytes: 4
        }
    );
    oversized.verify().await;

    let malformed = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path(format!(
            "/runs/run-1/history/remote-operations/{OPERATION_ID}"
        )))
        .respond_with(ResponseTemplate::new(200).set_body_string("{"))
        .expect(1)
        .mount(&malformed)
        .await;
    assert!(matches!(
        client(&malformed)
            .get_history_remote_operation(&history_identity(HISTORY_RUN), OPERATION_ID)
            .await
            .expect_err("malformed operation"),
        ClientError::Decode { .. }
    ));
    malformed.verify().await;
}

#[tokio::test]
async fn timeout_malformed_json_and_response_limit_are_distinct() {
    let delayed = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/health"))
        .respond_with(
            ResponseTemplate::new(200)
                .set_delay(Duration::from_millis(100))
                .set_body_json(json!({"status": "ok"})),
        )
        .mount(&delayed)
        .await;
    let timeout_client = LatticeClient::with_config(
        delayed.uri(),
        ClientConfig {
            connect_timeout: Duration::from_millis(20),
            request_timeout: Duration::from_millis(20),
            ..ClientConfig::default()
        },
    )
    .expect("timeout client");
    assert!(matches!(
        timeout_client.health().await.expect_err("timeout"),
        ClientError::Timeout { .. }
    ));

    let malformed = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/health"))
        .respond_with(ResponseTemplate::new(200).set_body_string("{"))
        .mount(&malformed)
        .await;
    assert!(matches!(
        client(&malformed).health().await.expect_err("decode"),
        ClientError::Decode { .. }
    ));

    let oversized = MockServer::start().await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/artifacts/large.stl"))
        .respond_with(ResponseTemplate::new(200).set_body_bytes(b"12345".to_vec()))
        .mount(&oversized)
        .await;
    let limited = LatticeClient::with_config(
        oversized.uri(),
        ClientConfig {
            artifact_response_limit: 4,
            ..ClientConfig::default()
        },
    )
    .expect("limited client");
    assert_eq!(
        limited
            .artifact_bytes("run-1", "large.stl")
            .await
            .expect_err("size limit"),
        ClientError::ResponseTooLarge {
            path: "/runs/run-1/artifacts/large.stl".into(),
            limit_bytes: 4,
        }
    );
}

#[tokio::test]
async fn unsafe_names_are_rejected_before_any_http_request() {
    let server = MockServer::start().await;
    let client = client(&server);
    for name in ["../secret", "nested/file.stl", "nested\\file.stl", ".", ""] {
        assert!(matches!(
            client
                .artifact_bytes("run-1", name)
                .await
                .expect_err("unsafe name"),
            ClientError::UnsafeArtifactName(_)
        ));
    }
    assert!(matches!(
        client.status("../run").await.expect_err("unsafe run"),
        ClientError::InvalidRunId(_)
    ));
    assert!(server
        .received_requests()
        .await
        .expect("request log")
        .is_empty());
}

#[tokio::test]
async fn safe_dynamic_names_are_percent_encoded_as_one_path_segment() {
    let server = MockServer::start().await;
    Mock::given(method("GET"))
        .respond_with(ResponseTemplate::new(200).set_body_bytes(b"mesh".to_vec()))
        .expect(1)
        .mount(&server)
        .await;
    assert_eq!(
        client(&server)
            .artifact_bytes("run-1", "mesh #1?.stl")
            .await
            .expect("encoded artifact"),
        b"mesh"
    );
    let requests = server.received_requests().await.expect("requests");
    assert_eq!(requests.len(), 1);
    assert!(requests[0]
        .url
        .as_str()
        .contains("/runs/run-1/artifacts/mesh%20%231%3F.stl"));
    server.verify().await;
}

#[test]
fn base_url_validation_rejects_unsafe_or_ambiguous_roots() {
    for url in [
        "file:///tmp/lattice",
        "http://user:password@localhost:8000",
        "http://localhost:8000?target=other",
        "http://localhost:8000/#fragment",
    ] {
        assert!(matches!(
            LatticeClient::new(url).expect_err("invalid base URL"),
            ClientError::InvalidBaseUrl(_)
        ));
    }
}
