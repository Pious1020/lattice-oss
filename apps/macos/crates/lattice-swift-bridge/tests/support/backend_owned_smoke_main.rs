use std::{
    ffi::{CStr, CString, c_char},
    net::TcpListener,
    ptr, thread,
    time::{Duration, Instant},
};

use lattice_swift_bridge::*;
use serde_json::Value;

fn main() {
    if let Err(error) = run() {
        eprintln!("backend-owned smoke error: {error}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), String> {
    preflight_port()?;
    println!("preflight: port 8000 is free");

    let base_url = CString::new("http://127.0.0.1:8000").expect("static URL has no NUL");
    let mut error = ptr::null_mut();
    // SAFETY: The URL and writable error slot remain valid for this call; the returned handle is
    // uniquely owned by this process until its one destroy below.
    let runtime = unsafe { lattice_runtime_create(base_url.as_ptr(), &mut error) };
    if runtime.is_null() {
        return Err(format!("runtime creation failed: {}", take_error(error)));
    }
    println!("created inert runtime");

    let result = run_with_runtime(runtime);
    // SAFETY: `runtime` is the unique live handle and is destroyed exactly once here.
    unsafe { lattice_runtime_destroy(runtime) };
    println!("destroyed runtime");
    result
}

fn run_with_runtime(runtime: *mut LatticeRuntime) -> Result<(), String> {
    let launch = CString::new(
        r#"{"version":1,"workspace_id":"backend-smoke","request_id":"launch","type":"launch","payload":{}}"#,
    )
    .expect("static launch JSON has no NUL");
    let mut error = ptr::null_mut();
    // SAFETY: `runtime` is live and the JSON/error pointers are valid for this call.
    if !unsafe { lattice_runtime_send_json(runtime, launch.as_ptr(), &mut error) } {
        return Err(format!("launch failed: {}", take_error(error)));
    }
    println!("sent launch");

    let deadline = Instant::now() + Duration::from_secs(15);
    let mut backend_seen = false;
    let mut runs_seen = false;
    while Instant::now() < deadline && !(backend_seen && runs_seen) {
        let events = drain_events(runtime)?;
        for event in events {
            if event["type"] == "backend_status" {
                let payload = &event["payload"];
                if payload["ownership"] == "owned"
                    && payload["started_by_app"] == true
                    && payload["healthy"] == true
                {
                    backend_seen = true;
                    println!("backend_status ownership=owned started_by_app=true");
                } else {
                    return Err(format!("unexpected backend_status event: {event}"));
                }
            } else if event["type"] == "runs_loaded" {
                let runs = event["payload"]["runs"]["runs"]
                    .as_array()
                    .ok_or_else(|| format!("runs_loaded payload is malformed: {event}"))?;
                if !runs.is_empty() {
                    return Err(format!("runs_loaded was not empty: {event}"));
                }
                runs_seen = true;
                println!("runs_loaded runs=0");
            }
        }
        if !(backend_seen && runs_seen) {
            thread::sleep(Duration::from_millis(25));
        }
    }
    if !(backend_seen && runs_seen) {
        return Err("timed out waiting for backend_status and runs_loaded".into());
    }

    let mut error = ptr::null_mut();
    // SAFETY: `runtime` is live, uniquely owned, and the error slot is writable.
    if !unsafe { lattice_runtime_shutdown(runtime, 5_000, &mut error) } {
        return Err(format!("runtime shutdown failed: {}", take_error(error)));
    }
    println!("shutdown complete");
    wait_for_bindable_port()
}

fn preflight_port() -> Result<(), String> {
    TcpListener::bind("127.0.0.1:8000")
        .map(drop)
        .map_err(|error| {
            format!(
                "BLOCKED: port 8000 is occupied; refusing to touch an external service ({error})"
            )
        })
}

fn wait_for_bindable_port() -> Result<(), String> {
    let deadline = Instant::now() + Duration::from_secs(5);
    loop {
        match TcpListener::bind("127.0.0.1:8000") {
            Ok(listener) => {
                drop(listener);
                println!("port 8000 is bindable again");
                return Ok(());
            }
            Err(error) if Instant::now() < deadline => {
                let _ = error;
                thread::sleep(Duration::from_millis(25));
            }
            Err(error) => return Err(format!("port 8000 did not become bindable: {error}")),
        }
    }
}

fn drain_events(runtime: *mut LatticeRuntime) -> Result<Vec<Value>, String> {
    // SAFETY: `runtime` is live and the returned string is an owned ABI allocation.
    let events = unsafe { lattice_runtime_drain_events_json(runtime) };
    if events.is_null() {
        return Err("event drain returned null".into());
    }
    // SAFETY: The pointer is a valid NUL-terminated owned string until freed below.
    let text = unsafe { CStr::from_ptr(events) }
        .to_string_lossy()
        .into_owned();
    // SAFETY: `events` is the unique owned string returned by the ABI.
    unsafe { lattice_string_free(events) };
    serde_json::from_str(&text).map_err(|error| format!("invalid event JSON: {error}: {text}"))
}

fn take_error(error: *mut c_char) -> String {
    if error.is_null() {
        return "no error".into();
    }
    // SAFETY: Error strings are owned, NUL-terminated ABI allocations.
    let message = unsafe { CStr::from_ptr(error) }
        .to_string_lossy()
        .into_owned();
    // SAFETY: `error` is the unique owned string returned by this ABI.
    unsafe { lattice_string_free(error) };
    message
}
