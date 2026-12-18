#![cfg(target_os = "macos")]

use std::process::Command;

#[test]
fn constructs_native_renderer_on_a_process_main_thread() {
    let output = Command::new(env!("CARGO_BIN_EXE_lattice-viewport-metal-smoke"))
        .env_remove("ZAI_API_KEY")
        .output()
        .expect("smoke helper should launch");
    assert!(
        output.status.success(),
        "smoke helper failed: {}",
        String::from_utf8_lossy(&output.stderr)
    );
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(
        stdout.contains("Metal viewport constructed") || stdout.contains("SKIP: no Metal device"),
        "unexpected smoke helper output: {stdout}"
    );
}
