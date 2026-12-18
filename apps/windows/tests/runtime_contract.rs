use std::{
    collections::VecDeque,
    fs,
    sync::{Arc, Mutex},
    time::Duration,
};

use lattice_windows::ids::{
    ConversationId, ProjectId, RequestId, SelectionGeneration, SubmissionId, TransferId,
    WorkspaceId,
};
use lattice_windows::model::{
    ArtifactRecord, AttachmentState, BackendOwnershipState, ConnectionState, EditTargetDraft,
    EditValueType, ResourceState, RunTruth, RuntimeCommand, RuntimeEvent, StartingPoint,
    StudioMode, SubmissionSnapshot,
};
use lattice_windows::runtime::RuntimeBridge;
use ring::digest::{SHA256, digest};
use serde_json::{Value, json};
use tokio::time::timeout;
use wiremock::matchers::{body_partial_json, method, path, query_param};
use wiremock::{Mock, MockServer, Request, Respond, ResponseTemplate};

const EVENT_TIMEOUT: Duration = Duration::from_secs(4);
const ASCII_TRIANGLE: &[u8] = br#"solid triangle
facet normal 0 0 1
  outer loop
    vertex 0 0 0
    vertex 2 0 0
    vertex 0 2 0
  endloop
endfacet
endsolid triangle
"#;

#[derive(Clone)]
struct SequenceResponder {
    responses: Arc<Mutex<VecDeque<ResponseTemplate>>>,
    fallback: ResponseTemplate,
}

impl SequenceResponder {
    fn new(responses: Vec<ResponseTemplate>) -> Self {
        let fallback = responses.last().expect("response sequence").clone();
        Self {
            responses: Arc::new(Mutex::new(responses.into())),
            fallback,
        }
    }
}

impl Respond for SequenceResponder {
    fn respond(&self, _request: &Request) -> ResponseTemplate {
        self.responses
            .lock()
            .unwrap_or_else(|poisoned| poisoned.into_inner())
            .pop_front()
            .unwrap_or_else(|| self.fallback.clone())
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

async fn wait_for_event(
    bridge: &RuntimeBridge,
    description: &str,
    mut matches: impl FnMut(&RuntimeEvent) -> bool,
) -> RuntimeEvent {
    timeout(EVENT_TIMEOUT, async {
        loop {
            for event in bridge.drain() {
                if matches(&event) {
                    return event;
                }
                if let RuntimeEvent::Failed {
                    operation, message, ..
                } = event
                {
                    panic!(
                        "unexpected runtime failure during {description}: {operation}: {message}"
                    );
                }
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .unwrap_or_else(|_| panic!("timed out waiting for {description}"))
}

fn send(bridge: &RuntimeBridge, command: RuntimeCommand) {
    bridge.send(command).expect("runtime command accepted");
}

fn sha256_hex(bytes: &[u8]) -> String {
    digest(&SHA256, bytes)
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn assert_provider_free(requests: &[wiremock::Request]) {
    for request in requests {
        assert!(
            !request.headers.contains_key("authorization"),
            "runtime sent an authorization credential to the contract server"
        );
        assert!(
            !request.headers.contains_key("x-api-key"),
            "runtime sent an API-key credential to the contract server"
        );
        assert!(
            !request.url.path().contains("provider") && !request.url.path().contains("model"),
            "runtime unexpectedly called a provider/model route: {}",
            request.url.path()
        );
    }
}

async fn launch_external_bridge(
    server: &MockServer,
    workspace_id: &WorkspaceId,
    request_id: &RequestId,
) -> RuntimeBridge {
    let bridge = RuntimeBridge::start(egui::Context::default()).expect("start runtime bridge");
    send(
        &bridge,
        RuntimeCommand::Launch {
            workspace_id: workspace_id.clone(),
            request_id: request_id.clone(),
            base_url: server.uri(),
        },
    );
    let runs = wait_for_event(&bridge, "external backend launch", |event| {
        matches!(
            event,
            RuntimeEvent::RunsLoaded {
                workspace_id: event_workspace,
                request_id: event_request,
                ..
            } if event_workspace == workspace_id && event_request == request_id
        )
    })
    .await;
    assert!(matches!(runs, RuntimeEvent::RunsLoaded { .. }));
    bridge
}

async fn wait_for_accepted_and_status(
    bridge: &RuntimeBridge,
    request_id: &RequestId,
    submission_id: &SubmissionId,
    expected_run_id: &str,
) -> RunTruth {
    timeout(EVENT_TIMEOUT, async {
        let mut accepted = false;
        let mut truth = None;
        loop {
            for event in bridge.drain() {
                match event {
                    RuntimeEvent::RunAccepted {
                        request_id: event_request,
                        submission_id: event_submission,
                        run_id,
                        ..
                    } if event_request == *request_id
                        && event_submission == *submission_id
                        && run_id == expected_run_id =>
                    {
                        accepted = true;
                    }
                    RuntimeEvent::RunStatus {
                        request_id: event_request,
                        submission_id: Some(event_submission),
                        run_id,
                        truth: event_truth,
                        ..
                    } if event_request == *request_id
                        && event_submission == *submission_id
                        && run_id == expected_run_id =>
                    {
                        truth = Some(event_truth);
                    }
                    RuntimeEvent::Failed {
                        operation, message, ..
                    } => panic!(
                        "unexpected runtime failure while waiting for {expected_run_id}: {operation}: {message}"
                    ),
                    _ => {}
                }
            }
            if accepted && let Some(truth) = truth {
                return truth;
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .unwrap_or_else(|_| panic!("timed out waiting for acceptance and status of {expected_run_id}"))
}

#[tokio::test]
async fn public_runtime_bridge_obeys_the_provider_free_http_contract() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-runtime-contract").expect("workspace id");
    let project_id = ProjectId::parse("prj-runtime-contract").expect("project id");
    let conversation_id = ConversationId::parse("con-runtime-contract").expect("conversation id");
    let selection_generation = SelectionGeneration::default();

    Mock::given(method("GET"))
        .and(path("/health"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({"status": "ok"})))
        .expect(2)
        .mount(&server)
        .await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;
    mount_json(
        &server,
        "GET",
        "/assistant/capabilities",
        json!({
            "protocol_version": 1,
            "assistant": {"available": false},
            "research": {"search": false, "read": false},
            "attachments": {"upload": false}
        }),
    )
    .await;

    Mock::given(method("POST"))
        .and(path("/runs"))
        .and(body_partial_json(json!({
            "brief": {"text": "make the explicit contract run"}
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id": "run-explicit"})))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-explicit/status",
        json!({
            "id": "run-explicit",
            "status": "running",
            "generation": "gen-explicit"
        }),
    )
    .await;

    mount_json(
        &server,
        "GET",
        "/runs/run-resources",
        json!({
            "id": "run-resources",
            "status": "finished",
            "generation": "gen-selected"
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-resources/parts",
        json!({"generation": "gen-selected", "parts": []}),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-resources/checks",
        json!({"generation": "gen-stale", "requirements": [], "results": []}),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-resources/report"))
        .respond_with(ResponseTemplate::new(200).set_body_string("# Contract report"))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-resources/artifacts",
        json!({
            "generation": "gen-selected",
            "artifacts": [],
            "immutable_assets": []
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-resources/edit-targets",
        json!({"generation": "gen-selected", "targets": []}),
    )
    .await;

    let active_oid = "a".repeat(64);
    let parent_oid = "b".repeat(64);
    let authored_hash = "c".repeat(64);
    mount_json(
        &server,
        "GET",
        "/runs/run-history/history",
        json!({
            "run_id": "run-history",
            "project": "prj-history-contract",
            "generation": "gen-selected",
            "active_branch": "main",
            "active_commit": active_oid,
            "authored_state_sha256": authored_hash,
            "object_format": "sha256",
            "oid_length": 64,
            "sha256_enabled": true,
            "branches": [{"name": "main", "tip": active_oid}]
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-history/history/log"))
        .and(query_param("branch", "main"))
        .and(query_param("limit", "50"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "run-history",
            "project": "prj-history-contract",
            "object_format": "sha256",
            "branch": "main",
            "commits": [{
                "oid": active_oid,
                "parents": [parent_oid],
                "branch": "main",
                "message": "Record the selected generation",
                "committed_at": "2026-07-17T12:00:00Z",
                "source_generation": "gen-selected",
                "authored_state_sha256": authored_hash,
                "operation": "commit"
            }]
        })))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-history-stale/history",
        json!({
            "run_id": "run-history-stale",
            "project": "prj-history-contract",
            "generation": "gen-stale",
            "active_branch": "main",
            "active_commit": active_oid,
            "authored_state_sha256": authored_hash,
            "object_format": "sha256",
            "oid_length": 64,
            "sha256_enabled": true,
            "branches": [{"name": "main", "tip": active_oid}]
        }),
    )
    .await;

    let mismatch_request = RequestId::parse("req-assistant-mismatch").expect("mismatch request id");
    Mock::given(method("POST"))
        .and(path("/assistant/turns"))
        .and(body_partial_json(json!({
            "idempotency_key": mismatch_request.as_str(),
            "message": "exercise identity mismatch"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "protocol_version": 1,
            "turn_id": "turn-mismatch",
            "status": "accepted",
            "created_at": "2026-07-17T12:00:00Z",
            "updated_at": "2026-07-17T12:00:00Z",
            "workspace_id": workspace_id.as_str(),
            "project_id": "prj-wrong-project",
            "conversation_id": conversation_id.as_str(),
            "mode": "autopilot",
            "allow_web_search": false,
            "attachments": [],
            "parent_generation": null,
            "parent_version": null,
            "latest_sequence": 13,
            "latest_event_id": "turn-mismatch:00000013"
        })))
        .expect(1)
        .mount(&server)
        .await;

    let matching_request = RequestId::parse("req-assistant-matching").expect("matching request id");
    Mock::given(method("POST"))
        .and(path("/assistant/turns"))
        .and(body_partial_json(json!({
            "idempotency_key": matching_request.as_str(),
            "message": "exercise matching event stream"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "protocol_version": 1,
            "turn_id": "turn-contract",
            "status": "accepted",
            "created_at": "2026-07-17T12:00:00Z",
            "updated_at": "2026-07-17T12:00:00Z",
            "workspace_id": workspace_id.as_str(),
            "project_id": project_id.as_str(),
            "conversation_id": conversation_id.as_str(),
            "mode": "autopilot",
            "allow_web_search": false,
            "attachments": [],
            "parent_generation": null,
            "parent_version": null,
            "latest_sequence": 1,
            "latest_event_id": "turn-contract:00000001"
        })))
        .expect(1)
        .mount(&server)
        .await;
    let accepted_frame = json!({
        "protocol_version": 1,
        "event_id": "turn-contract:00000001",
        "turn_id": "turn-contract",
        "sequence": 1,
        "type": "accepted",
        "created_at": "2026-07-17T12:00:01Z",
        "data": {}
    });
    let completed_frame = json!({
        "protocol_version": 1,
        "event_id": "turn-contract:00000002",
        "turn_id": "turn-contract",
        "sequence": 2,
        "type": "completed",
        "created_at": "2026-07-17T12:00:02Z",
        "data": {}
    });
    let event_stream = format!(
        "id: turn-contract:00000001\ndata: {accepted_frame}\n\nid: turn-contract:00000002\ndata: {completed_frame}\n\n"
    );
    Mock::given(method("GET"))
        .and(path("/assistant/turns/turn-contract/events"))
        .respond_with(ResponseTemplate::new(200).set_body_raw(event_stream, "text/event-stream"))
        .expect(1)
        .mount(&server)
        .await;

    let bridge = RuntimeBridge::start(egui::Context::default()).expect("start runtime bridge");
    let launch_request = RequestId::parse("req-launch-contract").expect("launch request id");
    send(
        &bridge,
        RuntimeCommand::Launch {
            workspace_id: workspace_id.clone(),
            request_id: launch_request.clone(),
            base_url: server.uri(),
        },
    );

    let connection = wait_for_event(&bridge, "external connection", |event| {
        matches!(
            event,
            RuntimeEvent::Connection { request_id, .. } if request_id == &launch_request
        )
    })
    .await;
    assert!(matches!(
        connection,
        RuntimeEvent::Connection {
            workspace_id: event_workspace,
            request_id: event_request,
            state: ConnectionState::Ready {
                ownership: BackendOwnershipState::External
            }
        } if event_workspace == workspace_id && event_request == launch_request
    ));
    let runs = wait_for_event(&bridge, "launch run list", |event| {
        matches!(
            event,
            RuntimeEvent::RunsLoaded { request_id, .. } if request_id == &launch_request
        )
    })
    .await;
    assert!(matches!(
        runs,
        RuntimeEvent::RunsLoaded { runs, .. } if runs.is_empty()
    ));
    let launch_requests = server
        .received_requests()
        .await
        .expect("launch request log");
    assert_eq!(launch_requests.len(), 2);
    assert!(
        launch_requests
            .iter()
            .all(|request| request.method == "GET")
    );
    assert!(
        launch_requests
            .iter()
            .any(|request| request.url.path() == "/health")
    );
    assert!(
        launch_requests
            .iter()
            .any(|request| request.url.path() == "/runs")
    );

    let create_request = RequestId::parse("req-create-contract").expect("create request id");
    let submission_id = SubmissionId::parse("sub-create-contract").expect("submission identity");
    send(
        &bridge,
        RuntimeCommand::CreateRun {
            workspace_id: workspace_id.clone(),
            request_id: create_request.clone(),
            submission_id: submission_id.clone(),
            snapshot: SubmissionSnapshot {
                text: "make the explicit contract run".to_owned(),
                starting_point: StartingPoint::General,
                attachments: Vec::new(),
            },
        },
    );
    let accepted = wait_for_event(&bridge, "accepted explicit run", |event| {
        matches!(
            event,
            RuntimeEvent::RunAccepted { request_id, .. } if request_id == &create_request
        )
    })
    .await;
    assert!(matches!(
        accepted,
        RuntimeEvent::RunAccepted {
            workspace_id: event_workspace,
            request_id: event_request,
            submission_id: event_submission,
            run_id
        } if event_workspace == workspace_id
            && event_request == create_request
            && event_submission == submission_id
            && run_id == "run-explicit"
    ));
    let running = wait_for_event(&bridge, "running explicit run", |event| {
        matches!(
            event,
            RuntimeEvent::RunStatus { request_id, .. } if request_id == &create_request
        )
    })
    .await;
    assert!(matches!(
        running,
        RuntimeEvent::RunStatus {
            run_id,
            generation: Some(generation),
            truth: RunTruth::Running,
            ..
        } if run_id == "run-explicit" && generation == "gen-explicit"
    ));

    send(
        &bridge,
        RuntimeCommand::StopWatching {
            workspace_id: workspace_id.clone(),
            run_id: "run-explicit".to_owned(),
        },
    );
    let watch_stopped = wait_for_event(&bridge, "local watcher stop", |event| {
        matches!(
            event,
            RuntimeEvent::WatchStopped { run_id, .. } if run_id == "run-explicit"
        )
    })
    .await;
    assert!(matches!(
        watch_stopped,
        RuntimeEvent::WatchStopped {
            workspace_id: event_workspace,
            run_id,
            was_active: true,
        } if event_workspace == workspace_id && run_id == "run-explicit"
    ));
    let capability_request =
        RequestId::parse("req-assistant-capability").expect("capability request id");
    send(
        &bridge,
        RuntimeCommand::LoadAssistantCapabilities {
            workspace_id: workspace_id.clone(),
            request_id: capability_request.clone(),
        },
    );
    let capability = wait_for_event(&bridge, "unavailable assistant capability", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantCapabilitiesLoaded { request_id, .. }
                if request_id == &capability_request
        )
    })
    .await;
    match capability {
        RuntimeEvent::AssistantCapabilitiesLoaded {
            workspace_id: event_workspace,
            capability: ResourceState::Ready(capability),
            ..
        } => {
            assert_eq!(event_workspace, workspace_id);
            assert!(!capability.provider_available);
            assert!(!capability.search_available);
            assert!(!capability.reader_available);
            assert!(capability.detail.contains("assistant unavailable"));
        }
        event => panic!("unexpected capability event: {event:?}"),
    }
    let after_stop = server
        .received_requests()
        .await
        .expect("stop-watching request log");
    assert!(
        !after_stop
            .iter()
            .any(|request| request.url.path().ends_with("/cancel"))
    );

    let resources_request = RequestId::parse("req-run-resources").expect("resources request id");
    send(
        &bridge,
        RuntimeCommand::LoadRunResources {
            workspace_id: workspace_id.clone(),
            request_id: resources_request.clone(),
            selection_generation,
            run_id: "run-resources".to_owned(),
            generation: "gen-selected".to_owned(),
        },
    );
    let resources = wait_for_event(&bridge, "independent run resources", |event| {
        matches!(
            event,
            RuntimeEvent::RunResourcesLoaded { request_id, .. }
                if request_id == &resources_request
        )
    })
    .await;
    match resources {
        RuntimeEvent::RunResourcesLoaded {
            workspace_id: event_workspace,
            request_id: event_request,
            selection_generation: event_selection,
            run_id,
            generation,
            run: ResourceState::Ready(run),
            parts: ResourceState::Ready(parts),
            checks: ResourceState::Failed(checks_error),
            report: ResourceState::Ready(report),
            artifacts: ResourceState::Ready(artifacts),
            edit_targets: ResourceState::Ready(edit_targets),
        } => {
            assert_eq!(event_workspace, workspace_id);
            assert_eq!(event_request, resources_request);
            assert_eq!(event_selection, selection_generation);
            assert_eq!(run_id, "run-resources");
            assert_eq!(generation, "gen-selected");
            assert_eq!(run["id"], "run-resources");
            assert_eq!(parts["generation"], "gen-selected");
            assert_eq!(
                checks_error,
                "checks generation did not match the selection"
            );
            assert_eq!(report, "# Contract report");
            assert!(artifacts.is_empty());
            assert!(edit_targets.is_empty());
        }
        event => panic!("unexpected resources event: {event:?}"),
    }

    let history_request = RequestId::parse("req-history-selected").expect("history request id");
    send(
        &bridge,
        RuntimeCommand::LoadHistory {
            workspace_id: workspace_id.clone(),
            request_id: history_request.clone(),
            selection_generation,
            run_id: "run-history".to_owned(),
            generation: "gen-selected".to_owned(),
        },
    );
    let history = wait_for_event(&bridge, "history overview and log", |event| {
        matches!(
            event,
            RuntimeEvent::HistoryLoaded { request_id, .. } if request_id == &history_request
        )
    })
    .await;
    match history {
        RuntimeEvent::HistoryLoaded {
            workspace_id: event_workspace,
            selection_generation: event_selection,
            run_id,
            generation,
            history: ResourceState::Ready(history),
            ..
        } => {
            assert_eq!(event_workspace, workspace_id);
            assert_eq!(event_selection, selection_generation);
            assert_eq!(run_id, "run-history");
            assert_eq!(generation, "gen-selected");
            assert_eq!(history.project, "prj-history-contract");
            assert_eq!(history.generation, "gen-selected");
            assert_eq!(history.active_branch, "main");
            assert_eq!(history.object_format, "sha256");
            assert_eq!(history.log.len(), 1);
            assert_eq!(
                history.log[0].source_generation.as_deref(),
                Some("gen-selected")
            );
            assert_eq!(history.detail, "History overview and log loaded");
        }
        event => panic!("unexpected history event: {event:?}"),
    }

    let stale_history_request =
        RequestId::parse("req-history-stale").expect("stale history request id");
    send(
        &bridge,
        RuntimeCommand::LoadHistory {
            workspace_id: workspace_id.clone(),
            request_id: stale_history_request.clone(),
            selection_generation,
            run_id: "run-history-stale".to_owned(),
            generation: "gen-selected".to_owned(),
        },
    );
    let stale_history = wait_for_event(&bridge, "stale history rejection", |event| {
        matches!(
            event,
            RuntimeEvent::HistoryLoaded { request_id, .. }
                if request_id == &stale_history_request
        )
    })
    .await;
    assert!(matches!(
        stale_history,
        RuntimeEvent::HistoryLoaded {
            run_id,
            generation,
            history: ResourceState::Failed(message),
            ..
        } if run_id == "run-history-stale"
            && generation == "gen-selected"
            && message == "design-history generation did not match the selection"
    ));

    send(
        &bridge,
        RuntimeCommand::SendAssistant {
            workspace_id: workspace_id.clone(),
            request_id: mismatch_request.clone(),
            selection_generation,
            project_id: project_id.clone(),
            conversation_id: conversation_id.clone(),
            message: "exercise identity mismatch".to_owned(),
            mode: StudioMode::Autopilot,
            attachments: Vec::new(),
            allow_web_search: false,
            parent_run_id: None,
            parent_generation: None,
        },
    );
    let mismatch = wait_for_event(&bridge, "assistant identity mismatch", |event| {
        matches!(
            event,
            RuntimeEvent::Failed { request_id, .. } if request_id == &mismatch_request
        )
    })
    .await;
    assert!(matches!(
        mismatch,
        RuntimeEvent::Failed {
            workspace_id: event_workspace,
            operation,
            message,
            ..
        } if event_workspace == workspace_id
            && operation == "Start assistant turn"
            && message.contains("identity did not match")
    ));

    send(
        &bridge,
        RuntimeCommand::SendAssistant {
            workspace_id: workspace_id.clone(),
            request_id: matching_request.clone(),
            selection_generation,
            project_id: project_id.clone(),
            conversation_id: conversation_id.clone(),
            message: "exercise matching event stream".to_owned(),
            mode: StudioMode::Autopilot,
            attachments: Vec::new(),
            allow_web_search: false,
            parent_run_id: None,
            parent_generation: None,
        },
    );
    let turn_started = wait_for_event(&bridge, "matching assistant turn", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantTurnStarted { request_id, .. }
                if request_id == &matching_request
        )
    })
    .await;
    assert!(matches!(
        turn_started,
        RuntimeEvent::AssistantTurnStarted {
            workspace_id: event_workspace,
            turn_id,
            ..
        } if event_workspace == workspace_id && turn_id.as_str() == "turn-contract"
    ));
    let accepted_frame = wait_for_event(&bridge, "accepted assistant frame", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantFrame { event_type, .. } if event_type == "accepted"
        ) || matches!(event, RuntimeEvent::AssistantError { .. })
    })
    .await;
    match accepted_frame {
        RuntimeEvent::AssistantFrame {
            workspace_id: event_workspace,
            turn_id,
            sequence: 1,
            data,
            ..
        } if event_workspace == workspace_id
            && turn_id.as_str() == "turn-contract"
            && data.is_empty() => {}
        event => panic!("unexpected accepted assistant event: {event:?}"),
    }
    let completed_frame = wait_for_event(&bridge, "completed assistant frame", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantFrame { event_type, .. } if event_type == "completed"
        )
    })
    .await;
    assert!(matches!(
        completed_frame,
        RuntimeEvent::AssistantFrame {
            workspace_id: event_workspace,
            turn_id,
            sequence: 2,
            data,
            ..
        } if event_workspace == workspace_id
            && turn_id.as_str() == "turn-contract"
            && data.is_empty()
    ));

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);

    lattice_core::LatticeClient::new(server.uri())
        .expect("external health client")
        .health()
        .await
        .expect("external backend remains healthy after RuntimeBridge shutdown");

    let requests = server.received_requests().await.expect("final request log");
    assert_provider_free(&requests);
    let post_paths = requests
        .iter()
        .filter(|request| request.method == "POST")
        .map(|request| request.url.path())
        .collect::<Vec<_>>();
    assert_eq!(
        post_paths,
        vec!["/runs", "/assistant/turns", "/assistant/turns"]
    );
    assert!(
        !requests
            .iter()
            .any(|request| request.url.path().ends_with("/cancel"))
    );
    assert!(
        !requests
            .iter()
            .any(|request| request.url.path() == "/assistant/turns/turn-mismatch/events")
    );
    assert!(
        !requests
            .iter()
            .any(|request| request.url.path() == "/runs/run-history-stale/history/log")
    );
    server.verify().await;
}

#[tokio::test]
async fn local_stl_preparation_works_without_any_backend_connection() {
    let directory = tempfile::tempdir().expect("temporary STL directory");
    let stl_path = directory.path().join("offline-triangle.stl");
    fs::write(&stl_path, ASCII_TRIANGLE).expect("write local STL fixture");

    let workspace_id = WorkspaceId::parse("ws-local-stl").expect("workspace id");
    let request_id = RequestId::parse("req-local-stl").expect("request id");
    let selection_generation = SelectionGeneration::default();
    let bridge = RuntimeBridge::start(egui::Context::default()).expect("start runtime bridge");
    send(
        &bridge,
        RuntimeCommand::ImportLocalStl {
            workspace_id: workspace_id.clone(),
            request_id: request_id.clone(),
            selection_generation,
            path: stl_path.clone(),
            replacement_token: None,
        },
    );

    let prepared = wait_for_event(&bridge, "offline STL preparation", |event| {
        matches!(
            event,
            RuntimeEvent::LocalStlPrepared {
                request_id: event_request,
                ..
            } if event_request == &request_id
        )
    })
    .await;
    assert!(matches!(
        prepared,
        RuntimeEvent::LocalStlPrepared {
            workspace_id: event_workspace,
            request_id: event_request,
            selection_generation: event_selection,
            path,
            display_name,
            triangle_count: 1,
            ..
        } if event_workspace == workspace_id
            && event_request == request_id
            && event_selection == selection_generation
            && path == stl_path
            && display_name == "offline-triangle.stl"
    ));

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
}

#[tokio::test]
async fn watch_run_reconnects_to_terminal_truth_and_refreshes_the_run_list() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-watch-contract").expect("workspace id");
    let launch_request = RequestId::parse("req-watch-launch").expect("launch request id");

    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    Mock::given(method("GET"))
        .and(path("/runs"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "runs": [{
                "id": "run-reconnect",
                "example": "Reconnect contract",
                "status": "finished",
                "generation": "gen-terminal"
            }]
        })))
        .expect(2)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-reconnect/status",
        json!({
            "id": "run-reconnect",
            "status": "finished",
            "generation": "gen-terminal"
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-reconnect",
        json!({
            "id": "run-reconnect",
            "example": "Reconnect contract",
            "status": "finished",
            "generation": "gen-terminal",
            "partial": false
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-reconnect/artifacts",
        json!({
            "generation": "gen-terminal",
            "artifacts": [],
            "immutable_assets": []
        }),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-reconnect/parts",
        json!({"generation": "gen-terminal", "parts": []}),
    )
    .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-reconnect/checks",
        json!({"generation": "gen-terminal", "requirements": [], "results": []}),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-reconnect/report"))
        .respond_with(ResponseTemplate::new(200).set_body_string("# reconnected"))
        .expect(1)
        .mount(&server)
        .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    let watch_request = RequestId::parse("req-watch-existing").expect("watch request id");
    send(
        &bridge,
        RuntimeCommand::WatchRun {
            workspace_id: workspace_id.clone(),
            request_id: watch_request.clone(),
            run_id: "run-reconnect".to_owned(),
        },
    );

    timeout(EVENT_TIMEOUT, async {
        loop {
            for event in bridge.drain() {
                match event {
                    RuntimeEvent::RunStatus {
                        workspace_id: event_workspace,
                        request_id: event_request,
                        submission_id: None,
                        run_id,
                        generation: Some(generation),
                        truth: RunTruth::NoModel,
                        detail: None,
                    } if event_workspace == workspace_id
                        && event_request == watch_request
                        && run_id == "run-reconnect"
                        && generation == "gen-terminal" =>
                    {
                        return;
                    }
                    RuntimeEvent::RunStatus {
                        workspace_id: event_workspace,
                        request_id: event_request,
                        run_id,
                        generation: Some(generation),
                        truth,
                        ..
                    } if event_workspace == workspace_id
                        && event_request == watch_request
                        && run_id == "run-reconnect"
                        && generation == "gen-terminal" =>
                    {
                        panic!("terminal truth was published before artifact inspection: {truth:?}")
                    }
                    RuntimeEvent::Failed {
                        operation, message, ..
                    } => panic!("watch failed unexpectedly: {operation}: {message}"),
                    _ => {}
                }
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("watch reaches authoritative terminal status and finished-resource truth");

    let refresh_request = RequestId::parse("req-watch-refresh").expect("refresh request id");
    send(
        &bridge,
        RuntimeCommand::RefreshRuns {
            workspace_id: workspace_id.clone(),
            request_id: refresh_request.clone(),
        },
    );
    let refreshed = wait_for_event(&bridge, "run-list refresh after reconnect", |event| {
        matches!(
            event,
            RuntimeEvent::RunsLoaded {
                request_id: event_request,
                ..
            } if event_request == &refresh_request
        )
    })
    .await;
    match refreshed {
        RuntimeEvent::RunsLoaded {
            workspace_id: event_workspace,
            runs,
            ..
        } => {
            assert_eq!(event_workspace, workspace_id);
            assert_eq!(runs.len(), 1);
            assert_eq!(runs[0].run_id, "run-reconnect");
            assert_eq!(runs[0].generation.as_deref(), Some("gen-terminal"));
            assert_eq!(runs[0].truth, RunTruth::FinishedWithoutPass);
        }
        event => panic!("unexpected refresh event: {event:?}"),
    }

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server.received_requests().await.expect("watch request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn watch_run_keeps_finished_truth_when_detail_enrichment_fails() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-watch-finished-enrichment").expect("workspace id");
    let launch_request =
        RequestId::parse("req-watch-finished-enrichment-launch").expect("launch request");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;
    mount_json(
        &server,
        "GET",
        "/runs/run-watch-finished-enrichment/status",
        json!({
            "id": "run-watch-finished-enrichment",
            "status": "finished",
            "passed": true,
            "generation": "gen-watch-finished-enrichment"
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-watch-finished-enrichment"))
        .respond_with(
            ResponseTemplate::new(503)
                .set_body_json(json!({"detail": "run detail service unavailable"})),
        )
        .expect(1)
        .mount(&server)
        .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    let request_id = RequestId::parse("req-watch-finished-enrichment").expect("watch request id");
    send(
        &bridge,
        RuntimeCommand::WatchRun {
            workspace_id: workspace_id.clone(),
            request_id: request_id.clone(),
            run_id: "run-watch-finished-enrichment".to_owned(),
        },
    );

    timeout(EVENT_TIMEOUT, async {
        loop {
            for event in bridge.drain() {
                match event {
                    RuntimeEvent::RunStatus {
                        request_id: event_request,
                        submission_id: None,
                        run_id,
                        generation: Some(generation),
                        truth: RunTruth::Passed,
                        detail: Some(detail),
                        ..
                    } if event_request == request_id
                        && run_id == "run-watch-finished-enrichment"
                        && generation == "gen-watch-finished-enrichment"
                        && detail.contains("run detail enrichment failed") =>
                    {
                        assert!(detail.chars().count() <= 1_024);
                        return;
                    }
                    RuntimeEvent::RunStatus {
                        request_id: event_request,
                        truth: RunTruth::WatchingStopped,
                        ..
                    } if event_request == request_id => {
                        panic!("known finished truth regressed to WatchingStopped")
                    }
                    RuntimeEvent::Failed {
                        request_id: event_request,
                        operation,
                        message,
                        ..
                    } if event_request == request_id => {
                        panic!("known terminal watch failed: {operation}: {message}")
                    }
                    _ => {}
                }
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("watch publishes cached finished truth after enrichment failure");

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("watch enrichment-failure request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn watch_run_distinguishes_authoritative_terminal_error_from_transport_loss() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-watch-errors").expect("workspace id");
    let launch_request = RequestId::parse("req-watch-errors-launch").expect("launch request");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;
    mount_json(
        &server,
        "GET",
        "/runs/run-terminal-timeout/status",
        json!({
            "id": "run-terminal-timeout",
            "status": "error",
            "generation": "gen-timeout",
            "error": {"code": "timeout", "message": "bounded execution timed out"}
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-transport-loss/status"))
        .respond_with(
            ResponseTemplate::new(404)
                .set_body_json(json!({"detail": "run status route unavailable"})),
        )
        .expect(1)
        .mount(&server)
        .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    let terminal_request = RequestId::parse("req-watch-terminal-timeout").expect("request id");
    send(
        &bridge,
        RuntimeCommand::WatchRun {
            workspace_id: workspace_id.clone(),
            request_id: terminal_request.clone(),
            run_id: "run-terminal-timeout".to_owned(),
        },
    );
    let terminal = wait_for_event(&bridge, "authoritative terminal timeout", |event| {
        matches!(
            event,
            RuntimeEvent::RunStatus {
                request_id,
                run_id,
                truth: RunTruth::Timeout,
                detail: Some(detail),
                ..
            } if request_id == &terminal_request
                && run_id == "run-terminal-timeout"
                && detail.contains("bounded execution timed out")
        )
    })
    .await;
    assert!(matches!(
        terminal,
        RuntimeEvent::RunStatus {
            truth: RunTruth::Timeout,
            detail: Some(detail),
            ..
        } if detail.contains("timeout")
    ));

    let transport_request = RequestId::parse("req-watch-transport-loss").expect("request id");
    send(
        &bridge,
        RuntimeCommand::WatchRun {
            workspace_id: workspace_id.clone(),
            request_id: transport_request.clone(),
            run_id: "run-transport-loss".to_owned(),
        },
    );
    let transport = wait_for_event(&bridge, "watch transport loss", |event| {
        matches!(
            event,
            RuntimeEvent::Failed {
                request_id,
                operation,
                ..
            } if request_id == &transport_request && operation == "Watch existing run"
        )
    })
    .await;
    assert!(matches!(
        transport,
        RuntimeEvent::Failed {
            operation,
            ..
        } if operation == "Watch existing run"
    ));

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("watch error request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn create_run_preserves_authoritative_terminal_error_truth_and_detail() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-create-terminal-error").expect("workspace id");
    let launch_request = RequestId::parse("req-create-error-launch").expect("launch request");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;
    Mock::given(method("POST"))
        .and(path("/runs"))
        .and(body_partial_json(json!({
            "brief": {"text": "exercise terminal unsupported truth"}
        })))
        .respond_with(
            ResponseTemplate::new(202).set_body_json(json!({"run_id": "run-create-unsupported"})),
        )
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-create-unsupported/status",
        json!({
            "id": "run-create-unsupported",
            "status": "error",
            "generation": "gen-unsupported",
            "error": {
                "code": "unsupported",
                "message": "requested operation is not supported"
            }
        }),
    )
    .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    let request_id = RequestId::parse("req-create-unsupported").expect("request id");
    let submission_id = SubmissionId::parse("sub-create-unsupported").expect("submission identity");
    send(
        &bridge,
        RuntimeCommand::CreateRun {
            workspace_id: workspace_id.clone(),
            request_id: request_id.clone(),
            submission_id: submission_id.clone(),
            snapshot: SubmissionSnapshot {
                text: "exercise terminal unsupported truth".to_owned(),
                starting_point: StartingPoint::General,
                attachments: Vec::new(),
            },
        },
    );

    timeout(EVENT_TIMEOUT, async {
        let mut accepted = false;
        loop {
            for event in bridge.drain() {
                match event {
                    RuntimeEvent::RunAccepted {
                        request_id: event_request,
                        submission_id: event_submission,
                        run_id,
                        ..
                    } if event_request == request_id
                        && event_submission == submission_id
                        && run_id == "run-create-unsupported" =>
                    {
                        accepted = true;
                    }
                    RuntimeEvent::RunStatus {
                        request_id: event_request,
                        submission_id: Some(event_submission),
                        run_id,
                        truth: RunTruth::Unsupported,
                        detail: Some(detail),
                        ..
                    } if event_request == request_id
                        && event_submission == submission_id
                        && run_id == "run-create-unsupported"
                        && detail.contains("requested operation is not supported") =>
                    {
                        assert!(
                            accepted,
                            "acceptance must precede terminal submission truth"
                        );
                        return;
                    }
                    RuntimeEvent::Failed {
                        operation, message, ..
                    } => panic!("submission lost typed terminal truth: {operation}: {message}"),
                    _ => {}
                }
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("submission publishes authoritative terminal truth and detail");

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("submission error request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn create_run_keeps_finished_truth_when_detail_enrichment_fails() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-create-finished-enrichment").expect("workspace id");
    let launch_request =
        RequestId::parse("req-create-finished-enrichment-launch").expect("launch request");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;
    Mock::given(method("POST"))
        .and(path("/runs"))
        .and(body_partial_json(json!({
            "brief": {"text": "exercise finished enrichment failure"}
        })))
        .respond_with(
            ResponseTemplate::new(202)
                .set_body_json(json!({"run_id": "run-create-finished-enrichment"})),
        )
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-create-finished-enrichment/status",
        json!({
            "id": "run-create-finished-enrichment",
            "status": "finished",
            "passed": true,
            "generation": "gen-create-finished-enrichment"
        }),
    )
    .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-create-finished-enrichment"))
        .respond_with(
            ResponseTemplate::new(503)
                .set_body_json(json!({"detail": "run detail service unavailable"})),
        )
        .expect(1)
        .mount(&server)
        .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    let request_id = RequestId::parse("req-create-finished-enrichment").expect("request id");
    let submission_id =
        SubmissionId::parse("sub-create-finished-enrichment").expect("submission identity");
    send(
        &bridge,
        RuntimeCommand::CreateRun {
            workspace_id: workspace_id.clone(),
            request_id: request_id.clone(),
            submission_id: submission_id.clone(),
            snapshot: SubmissionSnapshot {
                text: "exercise finished enrichment failure".to_owned(),
                starting_point: StartingPoint::General,
                attachments: Vec::new(),
            },
        },
    );

    timeout(EVENT_TIMEOUT, async {
        let mut accepted = false;
        loop {
            for event in bridge.drain() {
                match event {
                    RuntimeEvent::RunAccepted {
                        request_id: event_request,
                        submission_id: event_submission,
                        run_id,
                        ..
                    } if event_request == request_id
                        && event_submission == submission_id
                        && run_id == "run-create-finished-enrichment" =>
                    {
                        accepted = true;
                    }
                    RuntimeEvent::RunStatus {
                        request_id: event_request,
                        submission_id: Some(event_submission),
                        run_id,
                        generation: Some(generation),
                        truth: RunTruth::Passed,
                        detail: Some(detail),
                        ..
                    } if event_request == request_id
                        && event_submission == submission_id
                        && run_id == "run-create-finished-enrichment"
                        && generation == "gen-create-finished-enrichment"
                        && detail.contains("run detail enrichment failed") =>
                    {
                        assert!(accepted, "acceptance must precede terminal truth");
                        assert!(detail.chars().count() <= 1_024);
                        return;
                    }
                    RuntimeEvent::RunStatus {
                        request_id: event_request,
                        truth: RunTruth::WatchingStopped,
                        ..
                    } if event_request == request_id => {
                        panic!("known finished truth regressed to WatchingStopped")
                    }
                    RuntimeEvent::Failed {
                        request_id: event_request,
                        operation,
                        message,
                        ..
                    } if event_request == request_id => {
                        panic!("known terminal create failed: {operation}: {message}")
                    }
                    _ => {}
                }
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("create publishes cached finished truth after enrichment failure");

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("create enrichment-failure request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn accepted_create_transport_loss_stops_watching_without_claiming_server_failure() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-create-watch-loss").expect("workspace id");
    let launch_request = RequestId::parse("req-create-watch-loss-launch").expect("launch request");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;
    Mock::given(method("POST"))
        .and(path("/runs"))
        .and(body_partial_json(json!({
            "brief": {"text": "exercise accepted polling loss"}
        })))
        .respond_with(
            ResponseTemplate::new(202).set_body_json(json!({"run_id": "run-create-watch-loss"})),
        )
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-create-watch-loss/status"))
        .respond_with(
            ResponseTemplate::new(404)
                .set_body_json(json!({"detail": "status polling route unavailable"})),
        )
        .expect(1)
        .mount(&server)
        .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    let request_id = RequestId::parse("req-create-watch-loss").expect("request id");
    let submission_id = SubmissionId::parse("sub-create-watch-loss").expect("submission identity");
    send(
        &bridge,
        RuntimeCommand::CreateRun {
            workspace_id: workspace_id.clone(),
            request_id: request_id.clone(),
            submission_id: submission_id.clone(),
            snapshot: SubmissionSnapshot {
                text: "exercise accepted polling loss".to_owned(),
                starting_point: StartingPoint::General,
                attachments: Vec::new(),
            },
        },
    );

    timeout(EVENT_TIMEOUT, async {
        let mut accepted = false;
        loop {
            for event in bridge.drain() {
                match event {
                    RuntimeEvent::RunAccepted {
                        request_id: event_request,
                        submission_id: event_submission,
                        run_id,
                        ..
                    } if event_request == request_id
                        && event_submission == submission_id
                        && run_id == "run-create-watch-loss" =>
                    {
                        accepted = true;
                    }
                    RuntimeEvent::RunStatus {
                        request_id: event_request,
                        submission_id: Some(event_submission),
                        run_id,
                        truth: RunTruth::WatchingStopped,
                        detail: Some(detail),
                        ..
                    } if event_request == request_id
                        && event_submission == submission_id
                        && run_id == "run-create-watch-loss"
                        && detail.contains("server may continue") =>
                    {
                        assert!(accepted, "acceptance must precede local watcher loss");
                        return;
                    }
                    RuntimeEvent::RunStatus {
                        truth: RunTruth::Failed,
                        ..
                    } => panic!("transport loss was mislabeled as authoritative server failure"),
                    RuntimeEvent::Failed {
                        operation, message, ..
                    } => panic!(
                        "accepted watcher loss used pre-accept failure: {operation}: {message}"
                    ),
                    _ => {}
                }
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("accepted submission publishes local watcher loss");

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("accepted watcher-loss request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn artifact_and_package_downloads_preserve_exact_server_bytes() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-transfer-contract").expect("workspace id");
    let launch_request = RequestId::parse("req-transfer-launch").expect("launch request id");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;

    let artifact_bytes = b"exact STEP artifact bytes\r\n\0\xff".to_vec();
    let artifact_hash = sha256_hex(&artifact_bytes);
    Mock::given(method("GET"))
        .and(path(format!(
            "/runs/run-transfer/artifacts/exact.step/sha256/{artifact_hash}"
        )))
        .respond_with(
            ResponseTemplate::new(200)
                .set_body_raw(artifact_bytes.clone(), "application/octet-stream"),
        )
        .expect(1)
        .mount(&server)
        .await;
    let package_bytes = b"PK\x03\x04exact package bytes\0\xff".to_vec();
    Mock::given(method("GET"))
        .and(path("/runs/run-transfer/package"))
        .respond_with(
            ResponseTemplate::new(200)
                .set_body_raw(package_bytes.clone(), "application/octet-stream"),
        )
        .expect(1)
        .mount(&server)
        .await;

    let directory = tempfile::tempdir().expect("temporary download directory");
    let artifact_path = directory.path().join("exact.step");
    let package_path = directory.path().join("run-transfer.latticeproject");
    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    let selection_generation = SelectionGeneration::default();

    let artifact_request = RequestId::parse("req-transfer-artifact").expect("artifact request id");
    let artifact_transfer =
        TransferId::parse("xfer-transfer-artifact").expect("artifact transfer id");
    send(
        &bridge,
        RuntimeCommand::DownloadArtifact {
            workspace_id: workspace_id.clone(),
            request_id: artifact_request.clone(),
            transfer_id: artifact_transfer.clone(),
            selection_generation,
            run_id: "run-transfer".to_owned(),
            generation: "gen-transfer".to_owned(),
            artifact: ArtifactRecord {
                name: "exact.step".to_owned(),
                size_bytes: Some(artifact_bytes.len() as u64),
                sha256: Some(artifact_hash),
                immutable_url: None,
                saved_path: None,
            },
            destination: Some(artifact_path.clone()),
            load_in_stage: false,
            replacement_token: None,
        },
    );
    let artifact_saved = wait_for_event(&bridge, "exact artifact save", |event| {
        matches!(
            event,
            RuntimeEvent::ArtifactSaved {
                request_id: event_request,
                ..
            } if event_request == &artifact_request
        )
    })
    .await;
    assert!(matches!(
        artifact_saved,
        RuntimeEvent::ArtifactSaved {
            workspace_id: event_workspace,
            transfer_id: event_transfer,
            selection_generation: event_selection,
            run_id,
            generation,
            name,
            output,
            ..
        } if event_workspace == workspace_id
            && event_transfer == artifact_transfer
            && event_selection == selection_generation
            && run_id == "run-transfer"
            && generation == "gen-transfer"
            && name == "exact.step"
            && output.path == artifact_path
            && output.exact_bytes_preserved
            && output.digest_verified
    ));
    assert_eq!(
        fs::read(&artifact_path).expect("read saved artifact"),
        artifact_bytes
    );

    let package_request = RequestId::parse("req-transfer-package").expect("package request id");
    let package_transfer = TransferId::parse("xfer-transfer-package").expect("package transfer id");
    send(
        &bridge,
        RuntimeCommand::DownloadPackage {
            workspace_id: workspace_id.clone(),
            request_id: package_request.clone(),
            transfer_id: package_transfer.clone(),
            selection_generation,
            run_id: "run-transfer".to_owned(),
            generation: "gen-transfer".to_owned(),
            destination: package_path.clone(),
        },
    );
    let package_saved = wait_for_event(&bridge, "exact package save", |event| {
        matches!(
            event,
            RuntimeEvent::PackageSaved {
                request_id: event_request,
                ..
            } if event_request == &package_request
        )
    })
    .await;
    assert!(matches!(
        package_saved,
        RuntimeEvent::PackageSaved {
            workspace_id: event_workspace,
            transfer_id: event_transfer,
            selection_generation: event_selection,
            run_id,
            generation,
            output,
            ..
        } if event_workspace == workspace_id
            && event_transfer == package_transfer
            && event_selection == selection_generation
            && run_id == "run-transfer"
            && generation == "gen-transfer"
            && output.path == package_path
            && output.exact_bytes_preserved
            && !output.digest_verified
    ));
    assert_eq!(
        fs::read(&package_path).expect("read saved package"),
        package_bytes
    );

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("transfer request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn prepared_attachment_is_submitted_verbatim_and_refinement_keeps_exact_parent_generation() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-input-contract").expect("workspace id");
    let launch_request = RequestId::parse("req-input-launch").expect("launch request id");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;

    let attachment_bytes = b"attachment contract\n";
    Mock::given(method("POST"))
        .and(path("/runs"))
        .and(body_partial_json(json!({
            "brief": {
                "text": "create from the prepared attachment",
                "input_artifacts": [{
                    "filename": "contract-notes.md",
                    "kind": "document",
                    "content_base64": "YXR0YWNobWVudCBjb250cmFjdAo=",
                    "provenance": {}
                }]
            }
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id": "run-attachment"})))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-attachment/status",
        json!({
            "id": "run-attachment",
            "status": "running",
            "generation": "gen-attachment"
        }),
    )
    .await;

    Mock::given(method("POST"))
        .and(path("/runs/run-parent/iterate"))
        .and(body_partial_json(json!({
            "parent_generation": "gen-parent-exact",
            "edits": [{"entity": "part-1", "field": "width", "new": 42.5}]
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "run-refined",
            "parent": "run-parent",
            "parent_generation": "gen-parent-exact"
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-refined/status"))
        .respond_with(
            ResponseTemplate::new(404)
                .set_body_json(json!({"detail": "refined run polling route unavailable"})),
        )
        .expect(1)
        .mount(&server)
        .await;

    let directory = tempfile::tempdir().expect("temporary attachment directory");
    let attachment_path = directory.path().join("contract-notes.md");
    fs::write(&attachment_path, attachment_bytes).expect("write attachment fixture");
    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;

    let attachment_request =
        RequestId::parse("req-input-attachment").expect("attachment request id");
    send(
        &bridge,
        RuntimeCommand::AddAttachment {
            workspace_id: workspace_id.clone(),
            request_id: attachment_request.clone(),
            path: attachment_path.clone(),
        },
    );
    let prepared = wait_for_event(&bridge, "attachment preparation", |event| {
        matches!(
            event,
            RuntimeEvent::AttachmentPrepared {
                request_id: event_request,
                ..
            } if event_request == &attachment_request
        )
    })
    .await;
    let attachment = match prepared {
        RuntimeEvent::AttachmentPrepared {
            workspace_id: event_workspace,
            attachment,
            ..
        } => {
            assert_eq!(event_workspace, workspace_id);
            assert_eq!(attachment.path, attachment_path);
            assert_eq!(attachment.display_name, "contract-notes.md");
            assert_eq!(attachment.kind, "document");
            assert_eq!(attachment.size_bytes, attachment_bytes.len() as u64);
            assert_eq!(attachment.sha256, sha256_hex(attachment_bytes));
            assert_eq!(attachment.state, AttachmentState::Pending);
            assert_eq!(attachment.session_bytes, attachment_bytes);
            attachment
        }
        event => panic!("unexpected attachment event: {event:?}"),
    };
    fs::write(&attachment_path, b"mutated after acceptance\n")
        .expect("mutate source after attachment preparation");

    let create_request = RequestId::parse("req-input-create").expect("create request id");
    let create_submission = SubmissionId::parse("sub-input-create").expect("create submission id");
    send(
        &bridge,
        RuntimeCommand::CreateRun {
            workspace_id: workspace_id.clone(),
            request_id: create_request.clone(),
            submission_id: create_submission.clone(),
            snapshot: SubmissionSnapshot {
                text: "create from the prepared attachment".to_owned(),
                starting_point: StartingPoint::General,
                attachments: vec![attachment],
            },
        },
    );
    assert_eq!(
        wait_for_accepted_and_status(
            &bridge,
            &create_request,
            &create_submission,
            "run-attachment"
        )
        .await,
        RunTruth::Running
    );
    send(
        &bridge,
        RuntimeCommand::StopWatching {
            workspace_id: workspace_id.clone(),
            run_id: "run-attachment".to_owned(),
        },
    );

    let refine_request = RequestId::parse("req-input-refine").expect("refine request id");
    let refine_submission = SubmissionId::parse("sub-input-refine").expect("refine submission id");
    send(
        &bridge,
        RuntimeCommand::RefineRun {
            workspace_id: workspace_id.clone(),
            request_id: refine_request.clone(),
            submission_id: refine_submission.clone(),
            parent_run_id: "run-parent".to_owned(),
            parent_generation: "gen-parent-exact".to_owned(),
            history_branch: None,
            edits: vec![EditTargetDraft {
                entity: "part-1".to_owned(),
                field: "width".to_owned(),
                original: json!(40.0),
                edited: json!(42.5),
                value_type: EditValueType::Number,
            }],
        },
    );
    let refined_accepted = wait_for_event(&bridge, "accepted refined run", |event| {
        matches!(
            event,
            RuntimeEvent::RunAccepted {
                request_id,
                submission_id,
                run_id,
                ..
            } if request_id == &refine_request
                && submission_id == &refine_submission
                && run_id == "run-refined"
        )
    })
    .await;
    assert!(matches!(refined_accepted, RuntimeEvent::RunAccepted { .. }));
    let refined_watch_loss = wait_for_event(&bridge, "refined run polling loss", |event| {
        matches!(
            event,
            RuntimeEvent::RunStatus {
                request_id,
                submission_id: Some(submission_id),
                run_id,
                truth: RunTruth::WatchingStopped,
                detail: Some(detail),
                ..
            } if request_id == &refine_request
                && submission_id == &refine_submission
                && run_id == "run-refined"
                && detail.contains("server may continue")
        )
    })
    .await;
    assert!(matches!(
        refined_watch_loss,
        RuntimeEvent::RunStatus {
            truth: RunTruth::WatchingStopped,
            ..
        }
    ));

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("input and refinement request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn typed_history_operations_preserve_branch_commit_and_restore_identity() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-history-ops").expect("workspace id");
    let launch_request = RequestId::parse("req-history-ops-launch").expect("launch request id");
    let selection_generation = SelectionGeneration::default();
    let base_oid = "a".repeat(64);
    let head_oid = "b".repeat(64);
    let merge_base_oid = "c".repeat(64);
    let authored_hash = "d".repeat(64);

    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;
    Mock::given(method("GET"))
        .and(path("/runs/run-history-ops/history"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "run-history-ops",
            "project": "prj-history-contract",
            "generation": "gen-history",
            "active_branch": "main",
            "active_commit": base_oid,
            "authored_state_sha256": authored_hash,
            "object_format": "sha256",
            "oid_length": 64,
            "sha256_enabled": true,
            "branches": [{"name": "main", "tip": base_oid}]
        })))
        .expect(5)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-history-ops/history/branches"))
        .and(body_partial_json(json!({
            "name": "feature",
            "from_commit": base_oid
        })))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "name": "feature",
            "tip": base_oid,
            "run_id": "run-history-ops",
            "project": "prj-history-contract",
            "object_format": "sha256"
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!(
            "/runs/run-history-ops/history/commits/{base_oid}"
        )))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "commit": base_oid,
            "parents": [head_oid],
            "run_id": "run-history-ops",
            "project": "prj-history-contract",
            "object_format": "sha256",
            "operation": "commit",
            "source_generation": "gen-history",
            "authored_state_sha256": authored_hash,
            "entity_count": 1,
            "authored_entity_ids": ["part-1"],
            "artifact_pointers": [],
            "input_artifact_pointers": []
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-history-ops/history/compare"))
        .and(query_param("base", "main"))
        .and(query_param("head", "feature"))
        .and(query_param("base_kind", "branch"))
        .and(query_param("head_kind", "branch"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "run-history-ops",
            "project": "prj-history-contract",
            "object_format": "sha256",
            "base_selector": {"kind": "branch", "value": "main"},
            "head_selector": {"kind": "branch", "value": "feature"},
            "base_oid": base_oid,
            "head_oid": head_oid,
            "merge_bases": [merge_base_oid],
            "authored_state_changed": true,
            "authored": {"added": [], "removed": [], "changed": []},
            "derived": {"added": [], "removed": [], "changed": []},
            "artifact_changes": [],
            "measurement_changes": []
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-history-ops/history/merge-preview"))
        .and(body_partial_json(json!({
            "ours": "main",
            "theirs": "feature",
            "ours_kind": "branch",
            "theirs_kind": "branch"
        })))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "run_id": "run-history-ops",
            "project": "prj-history-contract",
            "object_format": "sha256",
            "ours_selector": {"kind": "branch", "value": "main"},
            "theirs_selector": {"kind": "branch", "value": "feature"},
            "base_commit": merge_base_oid,
            "ours_commit": base_oid,
            "theirs_commit": head_oid,
            "clean": true,
            "conflicts": [],
            "merged_entity_ids": ["part-1"],
            "authored_state_sha256": authored_hash,
            "invalidated_entities": ["part-1"],
            "requires_regeneration": true
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/runs/run-history-ops/history/restore"))
        .and(body_partial_json(json!({
            "commit": base_oid,
            "branch": "feature"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "run-history-restored",
            "context_run": "run-history-ops",
            "source_run": "run-history-source",
            "source_commit": base_oid,
            "branch": "feature",
            "requires_regeneration": true,
            "project": "prj-history-contract",
            "object_format": "sha256"
        })))
        .expect(1)
        .mount(&server)
        .await;
    mount_json(
        &server,
        "GET",
        "/runs/run-history-restored/status",
        json!({
            "id": "run-history-restored",
            "status": "running",
            "generation": "gen-history-restored"
        }),
    )
    .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;

    let branch_request = RequestId::parse("req-history-branch").expect("branch request id");
    send(
        &bridge,
        RuntimeCommand::CreateHistoryBranch {
            workspace_id: workspace_id.clone(),
            request_id: branch_request.clone(),
            selection_generation,
            run_id: "run-history-ops".to_owned(),
            name: "feature".to_owned(),
            from_commit: Some(base_oid.clone()),
        },
    );
    let branch = wait_for_event(&bridge, "history branch creation", |event| {
        matches!(
            event,
            RuntimeEvent::HistoryBranchCreated {
                request_id: event_request,
                ..
            } if event_request == &branch_request
        )
    })
    .await;
    assert!(matches!(
        branch,
        RuntimeEvent::HistoryBranchCreated {
            workspace_id: event_workspace,
            selection_generation: event_selection,
            run_id,
            branch,
            ..
        } if event_workspace == workspace_id
            && event_selection == selection_generation
            && run_id == "run-history-ops"
            && branch.name == "feature"
            && branch.tip == base_oid
    ));

    let inspect_request = RequestId::parse("req-history-inspect").expect("inspect request id");
    send(
        &bridge,
        RuntimeCommand::InspectHistoryCommit {
            workspace_id: workspace_id.clone(),
            request_id: inspect_request.clone(),
            selection_generation,
            run_id: "run-history-ops".to_owned(),
            commit: base_oid.clone(),
        },
    );
    let inspected = wait_for_event(&bridge, "history commit inspection", |event| {
        matches!(
            event,
            RuntimeEvent::HistoryCommitLoaded {
                request_id: event_request,
                ..
            } if event_request == &inspect_request
        )
    })
    .await;
    assert!(matches!(
        inspected,
        RuntimeEvent::HistoryCommitLoaded {
            workspace_id: event_workspace,
            selection_generation: event_selection,
            run_id,
            commit,
            ..
        } if event_workspace == workspace_id
            && event_selection == selection_generation
            && run_id == "run-history-ops"
            && commit["commit"] == base_oid
            && commit["source_generation"] == "gen-history"
    ));

    let compare_request = RequestId::parse("req-history-compare").expect("compare request id");
    send(
        &bridge,
        RuntimeCommand::CompareHistory {
            workspace_id: workspace_id.clone(),
            request_id: compare_request.clone(),
            selection_generation,
            run_id: "run-history-ops".to_owned(),
            base: "main".to_owned(),
            head: "feature".to_owned(),
        },
    );
    let compared = wait_for_event(&bridge, "history comparison", |event| {
        matches!(
            event,
            RuntimeEvent::HistoryComparisonLoaded {
                request_id: event_request,
                ..
            } if event_request == &compare_request
        )
    })
    .await;
    assert!(matches!(
        compared,
        RuntimeEvent::HistoryComparisonLoaded {
            workspace_id: event_workspace,
            run_id,
            comparison,
            ..
        } if event_workspace == workspace_id
            && run_id == "run-history-ops"
            && comparison["base_oid"] == base_oid
            && comparison["head_oid"] == head_oid
            && comparison["authored_state_changed"] == true
    ));

    let merge_request = RequestId::parse("req-history-merge").expect("merge request id");
    send(
        &bridge,
        RuntimeCommand::PreviewHistoryMerge {
            workspace_id: workspace_id.clone(),
            request_id: merge_request.clone(),
            selection_generation,
            run_id: "run-history-ops".to_owned(),
            ours: "main".to_owned(),
            theirs: "feature".to_owned(),
        },
    );
    let previewed = wait_for_event(&bridge, "history merge preview", |event| {
        matches!(
            event,
            RuntimeEvent::HistoryMergePreviewLoaded {
                request_id: event_request,
                ..
            } if event_request == &merge_request
        )
    })
    .await;
    assert!(matches!(
        previewed,
        RuntimeEvent::HistoryMergePreviewLoaded {
            workspace_id: event_workspace,
            run_id,
            preview,
            ..
        } if event_workspace == workspace_id
            && run_id == "run-history-ops"
            && preview["clean"] == true
            && preview["requires_regeneration"] == true
            && preview["authored_state_sha256"] == authored_hash
    ));

    let restore_request = RequestId::parse("req-history-restore").expect("restore request id");
    let restore_submission =
        SubmissionId::parse("sub-history-restore").expect("restore submission id");
    send(
        &bridge,
        RuntimeCommand::RestoreHistory {
            workspace_id: workspace_id.clone(),
            request_id: restore_request.clone(),
            submission_id: restore_submission.clone(),
            selection_generation,
            run_id: "run-history-ops".to_owned(),
            commit: base_oid,
            branch: "feature".to_owned(),
        },
    );
    assert_eq!(
        wait_for_accepted_and_status(
            &bridge,
            &restore_request,
            &restore_submission,
            "run-history-restored"
        )
        .await,
        RunTruth::Running
    );
    send(
        &bridge,
        RuntimeCommand::StopWatching {
            workspace_id: workspace_id.clone(),
            run_id: "run-history-restored".to_owned(),
        },
    );

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("history operations request log");
    assert_provider_free(&requests);
    server.verify().await;
}

#[tokio::test]
async fn assistant_upload_replay_and_verified_step_stl_artifacts_are_identity_bound() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-assistant-artifacts").expect("workspace id");
    let launch_request = RequestId::parse("req-assistant-launch").expect("launch request id");
    let project_id = ProjectId::parse("prj-assistant-artifacts").expect("project id");
    let conversation_id =
        ConversationId::parse("con-assistant-artifacts").expect("conversation id");
    let selection_generation = SelectionGeneration::default();
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;

    let directory = tempfile::tempdir().expect("assistant contract directory");
    let attachment_bytes = b"assistant attachment bytes\n";
    let attachment_hash = sha256_hex(attachment_bytes);
    let attachment_path = directory.path().join("assistant-notes.md");
    fs::write(&attachment_path, attachment_bytes).expect("write assistant attachment");
    Mock::given(method("POST"))
        .and(path("/assistant/attachments"))
        .and(query_param("filename", "assistant-notes.md"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "protocol_version": 1,
            "attachment_id": attachment_hash.clone(),
            "sha256": attachment_hash.clone(),
            "display_filename": "assistant-notes.md",
            "media_type": "text/markdown",
            "size_bytes": attachment_bytes.len(),
            "kind": "document",
            "deduplicated": false
        })))
        .expect(1)
        .mount(&server)
        .await;

    let turn_request = RequestId::parse("req-assistant-artifacts").expect("turn request id");
    Mock::given(method("POST"))
        .and(path("/assistant/turns"))
        .and(body_partial_json(json!({
            "idempotency_key": turn_request.as_str(),
            "workspace_id": workspace_id.as_str(),
            "project_id": project_id.as_str(),
            "conversation_id": conversation_id.as_str(),
            "message": "verify both generated formats",
            "mode": "advanced",
            "attachments": [{
                "attachment_id": attachment_hash.clone(),
                "sha256": attachment_hash.clone(),
                "display_filename": "assistant-notes.md",
                "media_type": "text/markdown",
                "size_bytes": attachment_bytes.len(),
                "kind": "document"
            }],
            "allow_web_search": false,
            "parent_generation": "gen-parent",
            "parent_version": "run-parent"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "protocol_version": 1,
            "turn_id": "turn-assistant-artifacts",
            "status": "completed",
            "created_at": "2026-07-17T12:00:00Z",
            "updated_at": "2026-07-17T12:00:00Z",
            "workspace_id": workspace_id.as_str(),
            "project_id": project_id.as_str(),
            "conversation_id": conversation_id.as_str(),
            "mode": "advanced",
            "allow_web_search": false,
            "attachments": [{
                "attachment_id": attachment_hash.clone(),
                "sha256": attachment_hash.clone(),
                "display_filename": "assistant-notes.md",
                "media_type": "text/markdown",
                "size_bytes": attachment_bytes.len(),
                "kind": "document"
            }],
            "parent_generation": "gen-parent",
            "parent_version": "run-parent",
            "latest_sequence": 4,
            "latest_event_id": "turn-assistant-artifacts:00000004"
        })))
        .expect(1)
        .mount(&server)
        .await;

    let step_bytes = b"ISO-10303-21;\nEND-ISO-10303-21;\n";
    let step_hash = sha256_hex(step_bytes);
    let stl_hash = sha256_hex(ASCII_TRIANGLE);
    let artifact_frame = |sequence: u64, artifact_id: &str, kind: &str, hash: &str, size| {
        json!({
            "protocol_version": 1,
            "event_id": format!("turn-assistant-artifacts:{sequence:08}"),
            "turn_id": "turn-assistant-artifacts",
            "sequence": sequence,
            "type": "artifact_ready",
            "created_at": "2026-07-17T12:00:01Z",
            "data": {
                "artifact_id": artifact_id,
                "kind": kind,
                "media_type": format!("model/{kind}"),
                "sha256": hash,
                "size_bytes": size,
                "generation": "gen-assistant",
                "download_endpoint": format!(
                    "assistant/turns/turn-assistant-artifacts/artifacts/{artifact_id}/sha256/{hash}"
                )
            }
        })
    };
    let accepted = json!({
        "protocol_version": 1,
        "event_id": "turn-assistant-artifacts:00000001",
        "turn_id": "turn-assistant-artifacts",
        "sequence": 1,
        "type": "accepted",
        "created_at": "2026-07-17T12:00:01Z",
        "data": {}
    });
    let step_frame = artifact_frame(2, "artifact-step", "step", &step_hash, step_bytes.len());
    let stl_frame = artifact_frame(3, "artifact-stl", "stl", &stl_hash, ASCII_TRIANGLE.len());
    let completed = json!({
        "protocol_version": 1,
        "event_id": "turn-assistant-artifacts:00000004",
        "turn_id": "turn-assistant-artifacts",
        "sequence": 4,
        "type": "completed",
        "created_at": "2026-07-17T12:00:02Z",
        "data": {}
    });
    let first_stream = format!(
        "id: turn-assistant-artifacts:00000001\ndata: {accepted}\n\nid: turn-assistant-artifacts:00000002\ndata: {step_frame}\n\n"
    );
    let replay_stream = format!(
        "id: turn-assistant-artifacts:00000003\ndata: {stl_frame}\n\nid: turn-assistant-artifacts:00000004\ndata: {completed}\n\n"
    );
    Mock::given(method("GET"))
        .and(path("/assistant/turns/turn-assistant-artifacts/events"))
        .respond_with(SequenceResponder::new(vec![
            ResponseTemplate::new(200).set_body_raw(first_stream, "text/event-stream"),
            ResponseTemplate::new(200).set_body_raw(replay_stream, "text/event-stream"),
        ]))
        .expect(2)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!(
            "/assistant/turns/turn-assistant-artifacts/artifacts/artifact-step/sha256/{step_hash}"
        )))
        .respond_with(
            ResponseTemplate::new(200)
                .insert_header("content-type", "model/step")
                .insert_header("etag", format!("\"sha256-{step_hash}\""))
                .insert_header("x-lattice-artifact-generation", "gen-assistant")
                .set_body_bytes(step_bytes),
        )
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!(
            "/assistant/turns/turn-assistant-artifacts/artifacts/artifact-stl/sha256/{stl_hash}"
        )))
        .respond_with(
            ResponseTemplate::new(200)
                .insert_header("content-type", "model/stl")
                .insert_header("etag", format!("\"sha256-{stl_hash}\""))
                .insert_header("x-lattice-artifact-generation", "gen-assistant")
                .set_body_bytes(ASCII_TRIANGLE),
        )
        .expect(1)
        .mount(&server)
        .await;

    let bridge = RuntimeBridge::start_with_cache_root(
        egui::Context::default(),
        directory.path().join("cache"),
    )
    .expect("start isolated assistant runtime");
    send(
        &bridge,
        RuntimeCommand::Launch {
            workspace_id: workspace_id.clone(),
            request_id: launch_request.clone(),
            base_url: server.uri(),
        },
    );
    wait_for_event(&bridge, "assistant fixture launch", |event| {
        matches!(
            event,
            RuntimeEvent::RunsLoaded { request_id, .. } if request_id == &launch_request
        )
    })
    .await;
    let attachment_request =
        RequestId::parse("req-assistant-attachment").expect("attachment request id");
    send(
        &bridge,
        RuntimeCommand::AddAttachment {
            workspace_id: workspace_id.clone(),
            request_id: attachment_request.clone(),
            path: attachment_path,
        },
    );
    let attachment = match wait_for_event(&bridge, "assistant attachment", |event| {
        matches!(
            event,
            RuntimeEvent::AttachmentPrepared { request_id, .. } if request_id == &attachment_request
        )
    })
    .await
    {
        RuntimeEvent::AttachmentPrepared { attachment, .. } => attachment,
        event => panic!("unexpected assistant attachment event: {event:?}"),
    };
    send(
        &bridge,
        RuntimeCommand::SendAssistant {
            workspace_id: workspace_id.clone(),
            request_id: turn_request.clone(),
            selection_generation,
            project_id,
            conversation_id,
            message: "verify both generated formats".to_owned(),
            mode: StudioMode::Advanced,
            attachments: vec![attachment],
            allow_web_search: false,
            parent_run_id: Some("run-parent".to_owned()),
            parent_generation: Some("gen-parent".to_owned()),
        },
    );
    let mut turn_started = false;
    let mut accepted_replayed = false;
    let mut step_command = None;
    let mut stl_command = None;
    let mut terminal_replayed = false;
    timeout(EVENT_TIMEOUT, async {
        while !turn_started
            || !accepted_replayed
            || step_command.is_none()
            || stl_command.is_none()
            || !terminal_replayed
        {
            for event in bridge.drain() {
                match event {
                    RuntimeEvent::AssistantTurnStarted { request_id, .. }
                        if request_id == turn_request =>
                    {
                        turn_started = true;
                    }
                    RuntimeEvent::AssistantFrame {
                        event_type,
                        sequence: 1,
                        ..
                    } if event_type == "accepted" => accepted_replayed = true,
                    RuntimeEvent::AssistantArtifactAnnounced {
                        workspace_id,
                        turn_id,
                        sequence,
                        selection_generation,
                        metadata,
                    } => {
                        let kind = metadata
                            .get("kind")
                            .and_then(Value::as_str)
                            .map(str::to_owned);
                        let command = RuntimeCommand::PrepareAssistantArtifact {
                            workspace_id,
                            turn_id,
                            sequence,
                            selection_generation,
                            metadata,
                            replacement_token: None,
                        };
                        match kind.as_deref() {
                            Some("step") => step_command = Some(command),
                            Some("stl") => stl_command = Some(command),
                            _ => panic!("unexpected announced assistant artifact kind"),
                        }
                    }
                    RuntimeEvent::AssistantFrame {
                        event_type,
                        sequence: 4,
                        ..
                    } if event_type == "completed" => terminal_replayed = true,
                    RuntimeEvent::Failed {
                        operation, message, ..
                    } => panic!(
                        "unexpected runtime failure during assistant artifact handshake: {operation}: {message}"
                    ),
                    _ => {}
                }
            }
            tokio::task::yield_now().await;
        }
    })
    .await
    .expect("assistant artifact announcements and terminal replay");
    send(
        &bridge,
        step_command.expect("STEP artifact preparation command"),
    );
    send(
        &bridge,
        stl_command.expect("STL artifact preparation command"),
    );
    let step = wait_for_event(&bridge, "verified assistant STEP", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantArtifactPrepared { kind, .. } if kind == "step"
        )
    })
    .await;
    assert!(matches!(
        step,
        RuntimeEvent::AssistantArtifactPrepared {
            workspace_id: event_workspace,
            selection_generation: event_selection,
            kind,
            generation,
            path,
            triangle_count: None,
            size_bytes,
            sha256,
            ..
        } if event_workspace == workspace_id
            && event_selection == selection_generation
            && kind == "step"
            && generation == "gen-assistant"
            && size_bytes == step_bytes.len() as u64
            && sha256 == step_hash
            && fs::read(&path).expect("read verified STEP") == step_bytes
    ));
    let stl = wait_for_event(&bridge, "verified assistant STL", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantArtifactPrepared { kind, .. } if kind == "stl"
        )
    })
    .await;
    assert!(matches!(
        stl,
        RuntimeEvent::AssistantArtifactPrepared {
            workspace_id: event_workspace,
            selection_generation: event_selection,
            kind,
            generation,
            path,
            triangle_count: Some(1),
            size_bytes,
            sha256,
            ..
        } if event_workspace == workspace_id
            && event_selection == selection_generation
            && kind == "stl"
            && generation == "gen-assistant"
            && size_bytes == ASCII_TRIANGLE.len() as u64
            && sha256 == stl_hash
            && fs::read(&path).expect("read verified STL") == ASCII_TRIANGLE
    ));
    assert!(accepted_replayed);
    assert!(terminal_replayed);

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("assistant artifact request log");
    assert_provider_free(&requests);
    let upload = requests
        .iter()
        .find(|request| request.url.path() == "/assistant/attachments")
        .expect("assistant upload request");
    assert_eq!(upload.body.as_slice(), attachment_bytes);
    assert_eq!(
        upload
            .headers
            .get("content-type")
            .and_then(|value| value.to_str().ok()),
        Some("text/markdown")
    );
    let replay_requests = requests
        .iter()
        .filter(|request| request.url.path() == "/assistant/turns/turn-assistant-artifacts/events")
        .collect::<Vec<_>>();
    assert_eq!(replay_requests.len(), 2);
    assert!(
        replay_requests[0].headers.get("last-event-id").is_none(),
        "a fresh local transcript must replay from the beginning even when the start response reports completed server events"
    );
    assert_eq!(
        replay_requests[1]
            .headers
            .get("last-event-id")
            .and_then(|value| value.to_str().ok()),
        Some("turn-assistant-artifacts:00000002")
    );
    server.verify().await;
}

#[tokio::test]
async fn assistant_cancel_uses_the_real_endpoint_and_requires_matching_terminal_identity() {
    let server = MockServer::start().await;
    let workspace_id = WorkspaceId::parse("ws-assistant-cancel").expect("workspace id");
    let project_id = ProjectId::parse("prj-assistant-cancel").expect("project id");
    let conversation_id = ConversationId::parse("con-assistant-cancel").expect("conversation id");
    let launch_request = RequestId::parse("req-cancel-launch").expect("launch request id");
    mount_json(&server, "GET", "/health", json!({"status": "ok"})).await;
    mount_json(&server, "GET", "/runs", json!({"runs": []})).await;

    let turn_request = RequestId::parse("req-cancel-turn").expect("turn request id");
    let turn_status = |status: &str, latest_sequence: u64| {
        json!({
            "protocol_version": 1,
            "turn_id": "turn-assistant-cancel",
            "status": status,
            "created_at": "2026-07-17T12:00:00Z",
            "updated_at": "2026-07-17T12:00:01Z",
            "workspace_id": workspace_id.as_str(),
            "project_id": project_id.as_str(),
            "conversation_id": conversation_id.as_str(),
            "mode": "autopilot",
            "allow_web_search": false,
            "attachments": [],
            "parent_generation": null,
            "parent_version": null,
            "latest_sequence": latest_sequence,
            "latest_event_id": format!("turn-assistant-cancel:{latest_sequence:08}")
        })
    };
    Mock::given(method("POST"))
        .and(path("/assistant/turns"))
        .respond_with(ResponseTemplate::new(202).set_body_json(turn_status("accepted", 1)))
        .expect(1)
        .mount(&server)
        .await;
    let accepted = json!({
        "protocol_version": 1,
        "event_id": "turn-assistant-cancel:00000001",
        "turn_id": "turn-assistant-cancel",
        "sequence": 1,
        "type": "accepted",
        "created_at": "2026-07-17T12:00:00Z",
        "data": {}
    });
    Mock::given(method("GET"))
        .and(path("/assistant/turns/turn-assistant-cancel/events"))
        .respond_with(ResponseTemplate::new(200).set_body_raw(
            format!("id: turn-assistant-cancel:00000001\ndata: {accepted}\n\n"),
            "text/event-stream",
        ))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("POST"))
        .and(path("/assistant/turns/turn-assistant-cancel/cancel"))
        .respond_with(ResponseTemplate::new(200).set_body_json(turn_status("canceled", 2)))
        .expect(1)
        .mount(&server)
        .await;

    let bridge = launch_external_bridge(&server, &workspace_id, &launch_request).await;
    send(
        &bridge,
        RuntimeCommand::SendAssistant {
            workspace_id: workspace_id.clone(),
            request_id: turn_request.clone(),
            selection_generation: SelectionGeneration::default(),
            project_id,
            conversation_id,
            message: "cancel this explicit turn".to_owned(),
            mode: StudioMode::Autopilot,
            attachments: Vec::new(),
            allow_web_search: false,
            parent_run_id: None,
            parent_generation: None,
        },
    );
    let turn_id = match wait_for_event(&bridge, "cancelable assistant turn", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantTurnStarted { request_id, .. } if request_id == &turn_request
        )
    })
    .await
    {
        RuntimeEvent::AssistantTurnStarted { turn_id, .. } => turn_id,
        event => panic!("unexpected assistant start event: {event:?}"),
    };
    let accepted_frame = wait_for_event(&bridge, "live assistant stream before cancel", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantFrame {
                turn_id: event_turn,
                sequence: 1,
                event_type,
                ..
            } if event_turn == &turn_id && event_type == "accepted"
        )
    })
    .await;
    assert!(matches!(
        accepted_frame,
        RuntimeEvent::AssistantFrame {
            turn_id: event_turn,
            sequence: 1,
            event_type,
            ..
        } if event_turn == turn_id && event_type == "accepted"
    ));
    let cancel_request = RequestId::parse("req-cancel-command").expect("cancel request id");
    send(
        &bridge,
        RuntimeCommand::CancelAssistant {
            workspace_id: workspace_id.clone(),
            request_id: cancel_request.clone(),
            turn_id: turn_id.clone(),
        },
    );
    let acknowledged = wait_for_event(&bridge, "assistant cancel acknowledgement", |event| {
        matches!(
            event,
            RuntimeEvent::AssistantCancelAcknowledged { request_id, .. }
                if request_id == &cancel_request
        )
    })
    .await;
    assert!(matches!(
        acknowledged,
        RuntimeEvent::AssistantCancelAcknowledged {
            workspace_id: event_workspace,
            turn_id: event_turn,
            status,
            ..
        } if event_workspace == workspace_id && event_turn == turn_id && status == "canceled"
    ));

    send(&bridge, RuntimeCommand::Shutdown);
    drop(bridge);
    let requests = server
        .received_requests()
        .await
        .expect("assistant cancellation request log");
    assert_provider_free(&requests);
    assert_eq!(
        requests
            .iter()
            .filter(|request| {
                request.url.path() == "/assistant/turns/turn-assistant-cancel/cancel"
            })
            .count(),
        1
    );
    server.verify().await;
}
