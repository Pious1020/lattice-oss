use std::{
    collections::VecDeque,
    sync::{Arc, Mutex},
    time::Duration,
};

use lattice_core::{
    ClientError, CoordinatorConfig, CoordinatorEvent, Edit, LatticeClient, RunCoordinator,
    SubmissionCommand,
};
use serde_json::{json, Map};
use wiremock::{
    matchers::{body_json, method, path, path_regex},
    Mock, MockServer, Request, Respond, ResponseTemplate,
};

#[derive(Clone)]
struct SequenceResponder {
    responses: Arc<Mutex<VecDeque<ResponseTemplate>>>,
    fallback: ResponseTemplate,
}

impl SequenceResponder {
    fn new(responses: Vec<ResponseTemplate>) -> Self {
        let fallback = responses
            .last()
            .expect("nonempty response sequence")
            .clone();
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

fn coordinator(server: &MockServer, poll_interval: Duration, retries: u32) -> RunCoordinator {
    let client = LatticeClient::new(server.uri()).expect("client");
    RunCoordinator::with_config(
        client,
        CoordinatorConfig {
            poll_interval,
            max_transient_get_retries: retries,
        },
    )
    .expect("coordinator")
}

fn general_command() -> SubmissionCommand {
    SubmissionCommand::General {
        text: "build a useful bracket".into(),
        params: Map::new(),
        input_artifacts: Vec::new(),
    }
}

async fn mount_submission(server: &MockServer, run_id: &str) {
    Mock::given(method("POST"))
        .and(path("/runs"))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({"run_id": run_id})))
        .expect(1)
        .mount(server)
        .await;
}

async fn mount_finished_resources(server: &MockServer, run_id: &str) {
    Mock::given(method("GET"))
        .and(path(format!("/runs/{run_id}")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": run_id,
            "example": "assembly_composer",
            "status": "finished",
            "passed": true,
            "partial": false,
            "generation": "ver-1"
        })))
        .expect(1)
        .mount(server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("/runs/{run_id}/artifacts")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "generation": "ver-1",
            "artifacts": ["part.stl", "package.zip"]
        })))
        .expect(1)
        .mount(server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("/runs/{run_id}/parts")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "generation": "ver-1",
            "parts": []
        })))
        .expect(1)
        .mount(server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("/runs/{run_id}/checks")))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "generation": "ver-1",
            "requirements": [],
            "results": []
        })))
        .expect(1)
        .mount(server)
        .await;
    Mock::given(method("GET"))
        .and(path(format!("/runs/{run_id}/report")))
        .respond_with(ResponseTemplate::new(200).set_body_string("# done"))
        .expect(1)
        .mount(server)
        .await;
}

async fn next_event(handle: &mut lattice_core::RunHandle) -> CoordinatorEvent {
    tokio::time::timeout(Duration::from_secs(2), handle.next_event())
        .await
        .expect("event timeout")
        .expect("event channel")
}

#[tokio::test]
async fn explicit_submission_polls_running_to_finished_and_fetches_ui_resources() {
    let server = MockServer::start().await;
    mount_submission(&server, "run-1").await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/status"))
        .respond_with(SequenceResponder::new(vec![
            ResponseTemplate::new(200)
                .set_body_json(json!({"id": "run-1", "status": "running", "passed": null})),
            ResponseTemplate::new(200).set_body_json(json!({
                "id": "run-1",
                "status": "finished",
                "passed": true,
                "tier": "mockup",
                "assumptions": ["nominal"],
                "partial": false,
                "parts": ["part"],
                "refusal": null
            })),
        ]))
        .expect(2)
        .mount(&server)
        .await;
    mount_finished_resources(&server, "run-1").await;

    let mut handle = coordinator(&server, Duration::from_millis(1), 2).submit(general_command());
    assert_eq!(next_event(&mut handle).await, CoordinatorEvent::Connecting);
    assert_eq!(
        next_event(&mut handle).await,
        CoordinatorEvent::Submitted {
            run_id: "run-1".into()
        }
    );
    assert_eq!(handle.run_id().as_deref(), Some("run-1"));
    let running = next_event(&mut handle).await;
    assert!(matches!(
        running,
        CoordinatorEvent::Status { ref status } if status.status.as_str() == "running"
    ));
    let terminal = next_event(&mut handle).await;
    assert!(matches!(
        terminal,
        CoordinatorEvent::Status { ref status } if status.status.as_str() == "finished"
    ));
    let finished = next_event(&mut handle).await;
    match finished {
        CoordinatorEvent::Finished { result } => {
            assert_eq!(result.run.passed, Some(true));
            assert_eq!(
                result.artifacts.expect("artifacts").artifacts,
                ["part.stl", "package.zip"]
            );
            assert!(result.parts.expect("parts").parts.is_empty());
            assert!(result.checks.expect("checks").results.is_empty());
            assert_eq!(result.report.expect("report"), "# done");
        }
        event => panic!("unexpected terminal event: {event:?}"),
    }
    handle.wait().await.expect("coordinator task");
    server.verify().await;
}

#[tokio::test]
async fn polling_rejects_status_for_a_different_run_before_emitting_it() {
    let server = MockServer::start().await;
    mount_submission(&server, "run-1").await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": "other-run",
            "status": "finished",
            "passed": true,
            "history_status": "recorded",
            "history_branch": "main",
            "history_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "history_object_format": "sha256"
        })))
        .expect(1)
        .mount(&server)
        .await;

    let mut handle = coordinator(&server, Duration::from_millis(1), 2).submit(general_command());
    assert_eq!(next_event(&mut handle).await, CoordinatorEvent::Connecting);
    assert_eq!(
        next_event(&mut handle).await,
        CoordinatorEvent::Submitted {
            run_id: "run-1".into()
        }
    );
    assert_eq!(
        next_event(&mut handle).await,
        CoordinatorEvent::Failed {
            run_id: Some("run-1".into()),
            error: lattice_core::CoordinatorError::Client(ClientError::RunIdMismatch {
                path: "/runs/run-1/status".into(),
            }),
        }
    );
    handle.wait().await.expect("coordinator task");
    server.verify().await;
}

#[tokio::test]
async fn terminal_fetch_rejects_run_record_for_a_different_run() {
    let server = MockServer::start().await;
    mount_submission(&server, "run-1").await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": "run-1",
            "status": "finished",
            "passed": true
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/run-1"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": "other-run",
            "status": "finished",
            "passed": true,
            "history_status": "recorded",
            "history_branch": "main",
            "history_commit": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            "history_object_format": "sha256"
        })))
        .expect(1)
        .mount(&server)
        .await;

    let mut handle = coordinator(&server, Duration::from_millis(1), 2).submit(general_command());
    assert_eq!(next_event(&mut handle).await, CoordinatorEvent::Connecting);
    assert!(matches!(
        next_event(&mut handle).await,
        CoordinatorEvent::Submitted { ref run_id } if run_id == "run-1"
    ));
    assert!(matches!(
        next_event(&mut handle).await,
        CoordinatorEvent::Status { ref status }
            if status.id == "run-1" && status.status.is_finished()
    ));
    assert_eq!(
        next_event(&mut handle).await,
        CoordinatorEvent::Failed {
            run_id: Some("run-1".into()),
            error: lattice_core::CoordinatorError::Client(ClientError::RunIdMismatch {
                path: "/runs/run-1".into(),
            }),
        }
    );
    handle.wait().await.expect("coordinator task");
    server.verify().await;
}

#[tokio::test]
async fn finished_partial_refusal_is_not_misreported_as_passed_geometry() {
    let server = MockServer::start().await;
    mount_submission(&server, "refusal-1").await;
    Mock::given(method("GET"))
        .and(path("/runs/refusal-1/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": "refusal-1",
            "status": "finished",
            "passed": false,
            "partial": true,
            "refusal": {"reason": "unsupported manufacturing request"}
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/refusal-1"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": "refusal-1",
            "example": "assembly_composer",
            "status": "finished",
            "passed": false,
            "partial": true,
            "parts": [{"name": "advisory only"}],
            "refusal": {"reason": "unsupported manufacturing request"}
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path_regex(
            r"^/runs/refusal-1/(artifacts|parts|checks|report)$",
        ))
        .respond_with(
            ResponseTemplate::new(409).set_body_json(json!({"detail": "no pinned generation"})),
        )
        .expect(4)
        .mount(&server)
        .await;

    let mut handle = coordinator(&server, Duration::from_millis(1), 1).submit(general_command());
    let finished = loop {
        if let CoordinatorEvent::Finished { result } = next_event(&mut handle).await {
            break result;
        }
    };
    assert_eq!(finished.status.passed, Some(false));
    assert_eq!(finished.status.partial, Some(true));
    assert_eq!(
        finished.run.refusal,
        Some(json!({"reason": "unsupported manufacturing request"}))
    );
    assert!(matches!(
        finished.artifacts,
        Err(ClientError::Conflict { .. })
    ));
    assert!(matches!(finished.parts, Err(ClientError::Conflict { .. })));
    assert!(matches!(finished.checks, Err(ClientError::Conflict { .. })));
    assert!(matches!(finished.report, Err(ClientError::Conflict { .. })));
    handle.wait().await.expect("coordinator task");
    server.verify().await;
}

#[tokio::test]
async fn local_cancellation_stops_polling_and_retains_server_run_id() {
    let server = MockServer::start().await;
    mount_submission(&server, "cancel-1").await;
    Mock::given(method("GET"))
        .and(path("/runs/cancel-1/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": "cancel-1",
            "status": "running"
        })))
        .expect(1)
        .mount(&server)
        .await;

    let mut handle = coordinator(&server, Duration::from_secs(30), 1).submit(general_command());
    while !matches!(
        next_event(&mut handle).await,
        CoordinatorEvent::Status { .. }
    ) {}
    handle.cancel_polling();
    assert_eq!(
        next_event(&mut handle).await,
        CoordinatorEvent::PollingCancelled {
            run_id: "cancel-1".into()
        }
    );
    assert_eq!(handle.run_id().as_deref(), Some("cancel-1"));
    handle.wait().await.expect("coordinator task");
    let requests = server.received_requests().await.expect("requests");
    assert_eq!(requests.len(), 2);
    assert_eq!(
        requests
            .iter()
            .filter(|request| request.method.as_str() == "POST")
            .count(),
        1
    );
    assert!(requests
        .iter()
        .all(|request| matches!(request.url.path(), "/runs" | "/runs/cancel-1/status")));
    server.verify().await;
}

#[tokio::test]
async fn history_branch_iteration_is_additive_and_polls_the_returned_child() {
    let server = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/runs/parent-1/iterate"))
        .and(body_json(json!({
            "edits": [{
                "entity": "spec-shell",
                "field": "spec.mount_y",
                "new": 14.0
            }],
            "parent_generation": "ver-2",
            "history_branch": "mounting/right"
        })))
        .respond_with(ResponseTemplate::new(202).set_body_json(json!({
            "run_id": "child-1",
            "parent": "parent-1",
            "parent_generation": "ver-2",
            "history_branch": "mounting/right"
        })))
        .expect(1)
        .mount(&server)
        .await;
    Mock::given(method("GET"))
        .and(path("/runs/child-1/status"))
        .respond_with(ResponseTemplate::new(200).set_body_json(json!({
            "id": "child-1",
            "status": "running"
        })))
        .expect(1)
        .mount(&server)
        .await;

    let command = SubmissionCommand::IterateOnHistoryBranch {
        parent_run_id: "parent-1".into(),
        parent_generation: Some("ver-2".into()),
        history_branch: "mounting/right".into(),
        edits: vec![Edit {
            entity: "spec-shell".into(),
            field: "spec.mount_y".into(),
            new_value: json!(14.0),
        }],
    };
    let mut handle = coordinator(&server, Duration::from_secs(30), 1).submit(command);
    assert_eq!(next_event(&mut handle).await, CoordinatorEvent::Connecting);
    assert_eq!(
        next_event(&mut handle).await,
        CoordinatorEvent::Submitted {
            run_id: "child-1".into()
        }
    );
    assert!(matches!(
        next_event(&mut handle).await,
        CoordinatorEvent::Status { ref status } if status.id == "child-1"
    ));
    handle.cancel_polling();
    assert_eq!(
        next_event(&mut handle).await,
        CoordinatorEvent::PollingCancelled {
            run_id: "child-1".into()
        }
    );
    handle.wait().await.expect("coordinator task");
    server.verify().await;
}

#[tokio::test]
async fn transient_get_is_bounded_but_post_is_never_retried() {
    let server = MockServer::start().await;
    mount_submission(&server, "retry-1").await;
    Mock::given(method("GET"))
        .and(path("/runs/retry-1/status"))
        .respond_with(SequenceResponder::new(vec![
            ResponseTemplate::new(503).set_body_json(json!({"detail": "warming"})),
            ResponseTemplate::new(200).set_body_json(json!({
                "id": "retry-1",
                "status": "finished",
                "passed": true
            })),
        ]))
        .expect(2)
        .mount(&server)
        .await;
    mount_finished_resources(&server, "retry-1").await;
    let mut handle = coordinator(&server, Duration::from_millis(1), 1).submit(general_command());
    let mut saw_retry = false;
    loop {
        match next_event(&mut handle).await {
            CoordinatorEvent::TransientRetry { attempt: 1, .. } => saw_retry = true,
            CoordinatorEvent::Finished { .. } => break,
            _ => {}
        }
    }
    assert!(saw_retry);
    handle.wait().await.expect("coordinator task");
    server.verify().await;

    let rejected = MockServer::start().await;
    Mock::given(method("POST"))
        .and(path("/runs"))
        .respond_with(ResponseTemplate::new(503).set_body_json(json!({"detail": "unavailable"})))
        .expect(1)
        .mount(&rejected)
        .await;
    let mut handle = coordinator(&rejected, Duration::from_millis(1), 10).submit(general_command());
    loop {
        if let CoordinatorEvent::Failed { run_id, error } = next_event(&mut handle).await {
            assert_eq!(run_id, None);
            assert!(matches!(
                error,
                lattice_core::CoordinatorError::Client(ClientError::Server { status: 503, .. })
            ));
            break;
        }
    }
    handle.wait().await.expect("coordinator task");
    rejected.verify().await;
}
