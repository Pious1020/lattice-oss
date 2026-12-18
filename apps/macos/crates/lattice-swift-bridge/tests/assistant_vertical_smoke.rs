use std::{
    ffi::{CStr, CString, c_char},
    io::{self, Read, Write},
    net::{TcpListener, TcpStream},
    ptr, thread,
    time::{Duration, Instant},
};

use lattice_swift_bridge::*;
use serde_json::{Value, json};

const BRIDGE_PROTOCOL_VERSION: u64 = 3;
const ASSISTANT_HTTP_PROTOCOL_VERSION: u64 = 1;
const WORKSPACE_ID: &str = "assistant-vertical-workspace";
const TURN_ID: &str = "turn-loopback";
const REQUEST_ID: &str = "assistant-turn-request";
const EVENT_TIMEOUT: Duration = Duration::from_secs(5);

#[test]
fn exported_bridge_completes_provider_free_assistant_vertical() {
    let (server, base_url) = FixtureServer::start();
    let base_url = CString::new(base_url).expect("loopback URL has no NUL");
    let mut error = ptr::null_mut();
    // SAFETY: The URL and writable error slot remain valid for this call; the returned handle is
    // uniquely owned by this test until the shutdown and destroy calls below.
    let runtime = unsafe {
        lattice_runtime_create_with_protocol(
            base_url.as_ptr(),
            BRIDGE_PROTOCOL_VERSION as u32,
            &mut error,
        )
    };
    assert!(
        !runtime.is_null(),
        "runtime creation failed: {}",
        take_error(error)
    );

    send_command(
        runtime,
        json!({
            "version": BRIDGE_PROTOCOL_VERSION,
            "workspace_id": WORKSPACE_ID,
            "request_id": "assistant-capabilities-request",
            "type": "assistant_get_capabilities",
            "payload": {}
        }),
    );
    let capability = wait_for_event(runtime, |event| event["type"] == "assistant_capabilities");
    assert_eq!(capability["version"], BRIDGE_PROTOCOL_VERSION);
    assert_eq!(capability["workspace_id"], WORKSPACE_ID);
    assert_eq!(capability["request_id"], "assistant-capabilities-request");
    assert_eq!(
        capability["payload"]["capabilities"]["protocol_version"],
        ASSISTANT_HTTP_PROTOCOL_VERSION
    );
    assert_eq!(
        capability["payload"]["capabilities"]["assistant"]["available"],
        true
    );
    assert_eq!(
        capability["payload"]["capabilities"]["assistant"]["generated_cad"]["available"],
        true
    );
    assert_eq!(
        capability["payload"]["capabilities"]["assistant"]["generated_cad"]["containment_available"],
        true
    );
    assert_eq!(
        capability["payload"]["capabilities"]["assistant"]["generated_cad"]["scope"],
        "project_local_generated_engineering_code"
    );
    assert_eq!(
        capability["payload"]["capabilities"]["assistant"]["generated_cad"]["future_execution_class"],
        "isolated-v2"
    );
    assert_eq!(
        capability["payload"]["capabilities"]["assistant"]["future_assistant_flag"],
        "preserved"
    );
    assert_eq!(capability["payload"]["backend_healthy"], true);

    send_command(
        runtime,
        json!({
            "version": BRIDGE_PROTOCOL_VERSION,
            "workspace_id": WORKSPACE_ID,
            "request_id": REQUEST_ID,
            "type": "assistant_start_turn",
            "payload": {
                "protocol_version": ASSISTANT_HTTP_PROTOCOL_VERSION,
                "idempotency_key": "assistant-idempotency-key",
                "workspace_id": WORKSPACE_ID,
                "project_id": "loopback-project",
                "conversation_id": "conversation-loopback",
                "message": "Build a deterministic loopback proof.",
                "mode": "autopilot",
                "attachments": [],
                "allow_web_search": false,
                "engineering_settings": null,
                "parent_generation": null,
                "parent_version": null
            }
        }),
    );

    let events = wait_for_events(runtime, 5, |event| {
        event["type"] == "assistant_frame" && event["payload"]["frame"]["type"] == "completed"
    });
    assert_eq!(
        events
            .iter()
            .map(|event| event["type"].as_str().unwrap_or_default())
            .collect::<Vec<_>>(),
        [
            "assistant_turn_admitted",
            "assistant_frame",
            "assistant_frame",
            "assistant_frame",
            "assistant_frame",
        ]
    );

    let admitted = &events[0];
    assert_eq!(admitted["version"], BRIDGE_PROTOCOL_VERSION);
    assert_eq!(admitted["workspace_id"], WORKSPACE_ID);
    assert_eq!(admitted["request_id"], REQUEST_ID);
    assert_eq!(
        admitted["payload"]["submission_id"],
        "assistant-idempotency-key"
    );
    assert_eq!(
        admitted["payload"]["conversation_id"],
        "conversation-loopback"
    );
    assert_eq!(admitted["payload"]["turn_id"], TURN_ID);

    let expected_frames = [
        (1, "accepted", json!({})),
        (2, "planning", json!({"delta": "Local planning complete."})),
        (
            3,
            "tool_progress",
            json!({"delta": "Loopback tool activity."}),
        ),
        (
            4,
            "completed",
            json!({"delta": "Deterministic completion."}),
        ),
    ];
    for (event, (sequence, event_type, data)) in events[1..].iter().zip(expected_frames) {
        assert_eq!(event["version"], BRIDGE_PROTOCOL_VERSION);
        assert_eq!(event["workspace_id"], WORKSPACE_ID);
        assert_eq!(event["request_id"], REQUEST_ID);
        let frame = &event["payload"]["frame"];
        assert_eq!(frame["protocol_version"], ASSISTANT_HTTP_PROTOCOL_VERSION);
        assert_eq!(frame["event_id"], format!("{TURN_ID}:{sequence:08}"));
        assert_eq!(frame["turn_id"], TURN_ID);
        assert_eq!(frame["sequence"], sequence);
        assert_eq!(frame["type"], event_type);
        assert_eq!(frame["created_at"], "2026-01-01T00:00:00Z");
        assert_eq!(frame["data"], data);
    }

    let mut error = ptr::null_mut();
    // SAFETY: `runtime` is live and uniquely owned; the error slot is writable for this call.
    assert!(
        unsafe { lattice_runtime_shutdown(runtime, 2_000, &mut error) },
        "shutdown failed: {}",
        take_error(error)
    );
    // SAFETY: `runtime` is the unique live handle and is destroyed exactly once here.
    unsafe { lattice_runtime_destroy(runtime) };

    server.join().expect("loopback fixture should complete");
}

struct FixtureServer {
    thread: thread::JoinHandle<Result<(), String>>,
}

impl FixtureServer {
    fn start() -> (Self, String) {
        let listener = TcpListener::bind("127.0.0.1:0").expect("bind loopback fixture");
        listener
            .set_nonblocking(false)
            .expect("fixture listener should be blocking");
        let address = listener.local_addr().expect("fixture listener address");
        let thread = thread::spawn(move || serve(listener));
        (Self { thread }, format!("http://{address}"))
    }

    fn join(self) -> Result<(), String> {
        self.thread
            .join()
            .map_err(|_| "loopback fixture panicked".to_owned())?
    }
}

fn serve(listener: TcpListener) -> Result<(), String> {
    let (mut stream, _) = listener.accept().map_err(io_error)?;
    let request = read_request(&mut stream)?;
    expect_request(&request, "GET", "/assistant/capabilities", None)?;
    write_json(
        &mut stream,
        &json!({
            "protocol_version": ASSISTANT_HTTP_PROTOCOL_VERSION,
            "assistant": {
                "available": true,
                "reason_code": null,
                "display_name": "Loopback Assistant",
                "model_label": "deterministic-fixture",
                "modes": ["autopilot"],
                "replayable_events": true,
                "cancellation": true,
                "artifact_downloads": false,
                "clarification_resume": false,
                "history_run_binding": false,
                "generated_cad": {
                    "available": true,
                    "configured": true,
                    "containment_available": true,
                    "experimental": false,
                    "opt_in_prefix": null,
                    "reason_code": null,
                    "scope": "project_local_generated_engineering_code",
                    "standard_fallback": true,
                    "future_execution_class": "isolated-v2"
                },
                "future_assistant_flag": "preserved"
            },
            "research": {"search": false, "read": false},
            "attachments": {
                "upload": false,
                "content_addressed": false,
                "max_count_per_turn": null,
                "max_upload_bytes": null
            },
            "limits": {"message_bytes": 4096, "events_per_turn": 16, "research_results": 0}
        }),
    )?;

    let (mut stream, _) = listener.accept().map_err(io_error)?;
    let request = read_request(&mut stream)?;
    expect_request(&request, "GET", "/health", None)?;
    write_json(
        &mut stream,
        &json!({"status": "ok", "service": "loopback-assistant"}),
    )?;

    let (mut stream, _) = listener.accept().map_err(io_error)?;
    let request = read_request(&mut stream)?;
    expect_request(
        &request,
        "POST",
        "/assistant/turns",
        Some(ASSISTANT_HTTP_PROTOCOL_VERSION),
    )?;
    let body = request
        .body
        .as_ref()
        .ok_or_else(|| "turn request body missing".to_owned())?;
    if body["protocol_version"] != ASSISTANT_HTTP_PROTOCOL_VERSION
        || body["idempotency_key"] != "assistant-idempotency-key"
        || body["conversation_id"] != "conversation-loopback"
        || body["message"] != "Build a deterministic loopback proof."
        || body["mode"] != "autopilot"
        || body["allow_web_search"] != false
    {
        return Err("turn request did not match the deterministic contract".into());
    }
    write_json(
        &mut stream,
        &json!({
            "protocol_version": ASSISTANT_HTTP_PROTOCOL_VERSION,
            "turn_id": TURN_ID,
            "status": "in_progress",
            "created_at": "2026-01-01T00:00:00Z",
            "updated_at": "2026-01-01T00:00:00Z",
            "workspace_id": WORKSPACE_ID,
            "project_id": "loopback-project",
            "conversation_id": "conversation-loopback",
            "mode": "autopilot",
            "allow_web_search": false,
            "attachments": [],
            "parent_generation": null,
            "parent_version": null,
            "latest_sequence": 1,
            "latest_event_id": format!("{TURN_ID}:00000001")
        }),
    )?;

    let (mut stream, _) = listener.accept().map_err(io_error)?;
    let request = read_request(&mut stream)?;
    expect_request(
        &request,
        "GET",
        "/assistant/turns/turn-loopback/events",
        None,
    )?;
    if request
        .headers
        .iter()
        .any(|(name, _)| name == "last-event-id")
    {
        return Err("initial assistant stream unexpectedly carried a replay cursor".into());
    }
    write_sse(&mut stream)
}

struct HttpRequest {
    method: String,
    path: String,
    headers: Vec<(String, String)>,
    body: Option<Value>,
}

fn read_request(stream: &mut TcpStream) -> Result<HttpRequest, String> {
    stream
        .set_read_timeout(Some(EVENT_TIMEOUT))
        .map_err(io_error)?;
    let mut bytes = Vec::new();
    let header_end = loop {
        let mut chunk = [0_u8; 4096];
        let read = stream.read(&mut chunk).map_err(io_error)?;
        if read == 0 {
            return Err("fixture request ended before headers".into());
        }
        bytes.extend_from_slice(&chunk[..read]);
        if let Some(end) = bytes.windows(4).position(|window| window == b"\r\n\r\n") {
            break end + 4;
        }
        if bytes.len() > 128 * 1024 {
            return Err("fixture request headers exceeded bound".into());
        }
    };
    let header_text = std::str::from_utf8(&bytes[..header_end]).map_err(|_| "invalid headers")?;
    let mut lines = header_text.split("\r\n");
    let request_line = lines
        .next()
        .ok_or_else(|| "fixture request line missing".to_owned())?;
    let mut request_parts = request_line.split_whitespace();
    let method = request_parts.next().unwrap_or_default().to_owned();
    let path = request_parts.next().unwrap_or_default().to_owned();
    let headers = lines
        .filter_map(|line| line.split_once(':'))
        .map(|(name, value)| (name.to_ascii_lowercase(), value.trim().to_owned()))
        .collect::<Vec<_>>();
    let content_length = headers
        .iter()
        .find(|(name, _)| name == "content-length")
        .map(|(_, value)| {
            value
                .parse::<usize>()
                .map_err(|_| "invalid content length".to_owned())
        })
        .transpose()?
        .unwrap_or(0);
    while bytes.len() < header_end + content_length {
        let mut chunk = [0_u8; 4096];
        let read = stream.read(&mut chunk).map_err(io_error)?;
        if read == 0 {
            return Err("fixture request ended before body".into());
        }
        bytes.extend_from_slice(&chunk[..read]);
    }
    let body = (content_length > 0)
        .then(|| {
            serde_json::from_slice(&bytes[header_end..header_end + content_length])
                .map_err(|_| "fixture request body was not valid JSON".to_owned())
        })
        .transpose()?;
    Ok(HttpRequest {
        method,
        path,
        headers,
        body,
    })
}

fn expect_request(
    request: &HttpRequest,
    method: &str,
    path: &str,
    assistant_protocol_version: Option<u64>,
) -> Result<(), String> {
    if request.method != method || request.path != path {
        return Err(format!(
            "unexpected fixture request route: {} {}",
            request.method, request.path
        ));
    }
    if let Some(version) = assistant_protocol_version {
        let body = request
            .body
            .as_ref()
            .ok_or_else(|| "expected JSON request body".to_owned())?;
        if body["protocol_version"] != version {
            return Err("unexpected assistant HTTP protocol version".into());
        }
    }
    Ok(())
}

fn write_json(stream: &mut TcpStream, value: &Value) -> Result<(), String> {
    let body =
        serde_json::to_vec(value).map_err(|_| "fixture JSON serialization failed".to_owned())?;
    write_response(stream, "application/json", &body)
}

fn write_sse(stream: &mut TcpStream) -> Result<(), String> {
    let frames = [
        (1, "accepted", json!({})),
        (2, "planning", json!({"delta": "Local planning complete."})),
        (
            3,
            "tool_progress",
            json!({"delta": "Loopback tool activity."}),
        ),
        (
            4,
            "completed",
            json!({"delta": "Deterministic completion."}),
        ),
    ];
    let mut body = String::new();
    for (sequence, event_type, data) in frames {
        body.push_str(&format!(
            "id: {TURN_ID}:{sequence:08}\ndata: {}\n\n",
            serde_json::to_string(&json!({
                "protocol_version": ASSISTANT_HTTP_PROTOCOL_VERSION,
                "event_id": format!("{TURN_ID}:{sequence:08}"),
                "turn_id": TURN_ID,
                "sequence": sequence,
                "type": event_type,
                "created_at": "2026-01-01T00:00:00Z",
                "data": data
            }))
            .map_err(|_| "fixture SSE serialization failed".to_owned())?
        ));
    }
    write_response(stream, "text/event-stream", body.as_bytes())
}

fn write_response(stream: &mut TcpStream, content_type: &str, body: &[u8]) -> Result<(), String> {
    write!(
        stream,
        "HTTP/1.1 200 OK\r\ncontent-type: {content_type}\r\ncontent-length: {}\r\nconnection: close\r\n\r\n",
        body.len()
    )
    .map_err(io_error)?;
    stream.write_all(body).map_err(io_error)?;
    stream.flush().map_err(io_error)
}

fn send_command(runtime: *mut LatticeRuntime, command: Value) {
    let command = CString::new(command.to_string()).expect("command JSON has no NUL");
    let mut error = ptr::null_mut();
    // SAFETY: `runtime` is live; the command and writable error slot remain valid for this call.
    assert!(
        unsafe { lattice_runtime_send_json(runtime, command.as_ptr(), &mut error) },
        "send failed: {}",
        take_error(error)
    );
}

fn wait_for_event(runtime: *mut LatticeRuntime, predicate: impl Fn(&Value) -> bool) -> Value {
    let deadline = Instant::now() + EVENT_TIMEOUT;
    while Instant::now() < deadline {
        for event in drain_events(runtime) {
            if predicate(&event) {
                return event;
            }
        }
        thread::sleep(Duration::from_millis(5));
    }
    panic!("timed out waiting for bridge event")
}

fn wait_for_events(
    runtime: *mut LatticeRuntime,
    count: usize,
    terminal: impl Fn(&Value) -> bool,
) -> Vec<Value> {
    let deadline = Instant::now() + EVENT_TIMEOUT;
    let mut events = Vec::new();
    while Instant::now() < deadline {
        events.extend(drain_events(runtime));
        if events.len() >= count && events.iter().any(&terminal) {
            return events;
        }
        thread::sleep(Duration::from_millis(5));
    }
    panic!("timed out waiting for assistant event sequence")
}

fn drain_events(runtime: *mut LatticeRuntime) -> Vec<Value> {
    // SAFETY: `runtime` is live and the returned JSON string is an owned ABI allocation.
    let events = unsafe { lattice_runtime_drain_events_json(runtime) };
    assert!(!events.is_null(), "bridge event drain returned null");
    // SAFETY: `events` is a valid NUL-terminated owned string until freed below.
    let text = unsafe { CStr::from_ptr(events) }
        .to_string_lossy()
        .into_owned();
    // SAFETY: `events` is the unique owned string returned by the ABI.
    unsafe { lattice_string_free(events) };
    serde_json::from_str(&text).expect("bridge event drain should be valid JSON")
}

fn take_error(error: *mut c_char) -> String {
    if error.is_null() {
        return "no error".into();
    }
    // SAFETY: Error strings are owned, NUL-terminated ABI allocations.
    let message = unsafe { CStr::from_ptr(error) }
        .to_string_lossy()
        .into_owned();
    // SAFETY: `error` is the unique owned string returned by the ABI.
    unsafe { lattice_string_free(error) };
    message
}

fn io_error(error: io::Error) -> String {
    format!("fixture I/O error: {error}")
}
