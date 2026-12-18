use std::process::Command;

#[test]
fn exported_bridge_viewport_smoke_runs_on_a_process_main_thread() {
    let output = Command::new(env!("CARGO_BIN_EXE_lattice-swift-bridge-viewport-smoke"))
        .env_remove("ZAI_API_KEY")
        .output()
        .expect("viewport smoke helper should launch");
    assert!(
        output.status.success(),
        "viewport smoke helper failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout = String::from_utf8_lossy(&output.stdout);
    for marker in [
        "prepared ASCII STL off-main",
        "prepared binary STL off-main",
        "malformed STL rejected",
    ] {
        assert!(
            stdout.contains(marker),
            "missing smoke marker {marker:?}: {stdout}"
        );
    }
    if stdout.contains("SKIP:") {
        assert!(
            stdout.contains("SKIP: no Metal device")
                || stdout.contains("SKIP: native Metal viewport requires macOS"),
            "unexpected skip output: {stdout}"
        );
        return;
    }
    for marker in [
        "created main-thread viewport and native NSView",
        "inserted prepared mesh",
        "fit all four standard views and toggled wireframe",
        "camera commands, persistence, callbacks, selection, and redraw passed",
        "transactional replacement rollback preserved prior scene",
        "destroyed viewport",
    ] {
        assert!(
            stdout.contains(marker),
            "missing smoke marker {marker:?}: {stdout}"
        );
    }
}
