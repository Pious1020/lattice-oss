use std::{
    env,
    ffi::{CStr, CString, c_char},
    ptr, thread,
    time::{Duration, Instant},
};

use lattice_core::LatticeClient;
use lattice_swift_bridge::*;
use serde_json::Value;

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
#[ignore = "run by scripts/ci/native/run-final-api-smoke.sh against the actual API"]
async fn exported_bridge_reaches_actual_api() {
    for key in ["ZAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"] {
        assert!(
            env::var_os(key).is_none(),
            "{key} must be absent from the final native API smoke"
        );
    }

    let base_url =
        env::var("LATTICE_FINAL_API_BASE_URL").expect("final API smoke base URL is required");
    assert!(
        base_url.starts_with("http://127.0.0.1:"),
        "final API smoke must use an IPv4 loopback URL"
    );

    assert_actual_api(&base_url).await;
    drive_exported_bridge(&base_url).expect("exported bridge should reach the actual API");
    assert_actual_api(&base_url).await;
    println!("actual_api_survived_native_shutdown service=lattice-api");
}

async fn assert_actual_api(base_url: &str) {
    let client = LatticeClient::new(base_url).expect("valid final API URL");
    let health = client.health().await.expect("actual API health response");
    assert_eq!(health.status, "ok");
    assert_eq!(
        health.extra.get("service"),
        Some(&Value::String("lattice-api".into())),
        "health metadata must identify the actual Lattice API"
    );
    assert!(
        client
            .list_runs()
            .await
            .expect("actual API run listing")
            .runs
            .is_empty(),
        "isolated final API state must begin empty"
    );
    println!("actual_api_verified service=lattice-api runs=0");
}

fn drive_exported_bridge(base_url: &str) -> Result<(), String> {
    let base_url = CString::new(base_url).map_err(|error| error.to_string())?;
    let mut error = ptr::null_mut();
    // SAFETY: The URL and writable error slot remain valid for this call; the returned handle is
    // uniquely owned until the one destroy below.
    let runtime = unsafe { lattice_runtime_create(base_url.as_ptr(), &mut error) };
    if runtime.is_null() {
        return Err(format!("runtime creation failed: {}", take_error(error)));
    }

    let result = drive_live_runtime(runtime);
    // SAFETY: `runtime` is the unique live handle and is destroyed exactly once here.
    unsafe { lattice_runtime_destroy(runtime) };
    result
}

fn drive_live_runtime(runtime: *mut LatticeRuntime) -> Result<(), String> {
    let launch = CString::new(
        r#"{"version":1,"workspace_id":"final-api-smoke","request_id":"launch","type":"launch","payload":{}}"#,
    )
    .expect("static launch JSON has no NUL");
    let mut error = ptr::null_mut();
    // SAFETY: `runtime` is live and the JSON/error pointers are valid for this call.
    if !unsafe { lattice_runtime_send_json(runtime, launch.as_ptr(), &mut error) } {
        return Err(format!("launch failed: {}", take_error(error)));
    }

    let deadline = Instant::now() + Duration::from_secs(15);
    let mut backend_seen = false;
    let mut runs_seen = false;
    while Instant::now() < deadline && !(backend_seen && runs_seen) {
        for event in drain_events(runtime)? {
            if event["type"] == "backend_status" {
                let payload = &event["payload"];
                if payload["healthy"] == true
                    && payload["ownership"] == "external"
                    && payload["started_by_app"] == false
                {
                    backend_seen = true;
                    println!("bridge_backend_status ownership=external started_by_app=false");
                } else {
                    return Err(format!("unexpected backend_status event: {event}"));
                }
            } else if event["type"] == "runs_loaded" {
                let runs = event["payload"]["runs"]["runs"]
                    .as_array()
                    .ok_or_else(|| format!("runs_loaded payload is malformed: {event}"))?;
                if !runs.is_empty() {
                    return Err(format!("isolated API returned unexpected runs: {event}"));
                }
                runs_seen = true;
                println!("bridge_runs_loaded runs=0");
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
    println!("bridge_shutdown_complete");
    Ok(())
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
    // SAFETY: `error` is the unique owned string returned by the ABI.
    unsafe { lattice_string_free(error) };
    message
}
