from pathlib import Path
import re


ROOT = Path(__file__).parents[2]
WORKFLOW = ROOT / ".github/workflows/native.yml"
SCRIPT = ROOT / "scripts/ci/native/run-native.sh"
VIEWPORT_SMOKE = ROOT / "scripts/ci/native/run-linked-viewport-smoke.sh"
VIEWPORT_SMOKE_SOURCE = ROOT / "apps/macos/swift/Tests/ViewportBridgeSmoke.swift"
UI_CAPTURE = ROOT / "apps/macos/scripts/capture-ui-fixture.sh"
UI_CAPTURE_SOURCE = ROOT / "apps/macos/swift/Sources/Views/Goal9Fixtures.swift"
AX_AUDIT = ROOT / "apps/macos/scripts/audit-ax-fixtures.sh"
FINAL_API_SMOKE = ROOT / "scripts/ci/native/run-final-api-smoke.sh"
FINAL_API_FIXTURE = (
    ROOT
    / "apps/macos/crates/lattice-swift-bridge/tests/final_api_smoke.rs"
)
HISTORY_SMOKE = ROOT / "scripts/ci/native/run-history-vertical-smoke.sh"
HISTORY_SMOKE_FIXTURE = (
    ROOT
    / "apps/macos/crates/lattice-swift-bridge/tests/history_vertical_smoke.rs"
)
GUARDED_CLEANUP_SCRIPTS = (
    ROOT / "apps/macos/scripts/package-app.sh",
    ROOT / "apps/macos/scripts/test-package-fixture.sh",
    ROOT / "apps/macos/scripts/test-swift.sh",
    HISTORY_SMOKE,
    VIEWPORT_SMOKE,
)


def test_native_workflow_is_immutable_and_least_privilege():
    text = WORKFLOW.read_text()
    refs = re.findall(r"uses:\s*[^@]+@([0-9a-fA-F]+)", text)
    assert refs and all(len(ref) == 40 for ref in refs)
    assert "persist-credentials: false" in text
    assert "permissions: {}" in text
    assert "contents: read" in text
    assert "runs-on: macos-26" in text
    assert "timeout-minutes:" in text
    assert "concurrency:" in text
    assert "RUSTUP_TOOLCHAIN: '1.88.0'" in text
    assert "/Applications/Xcode_26.3.app/Contents/Developer" in text
    assert "runner.temp" not in text.split("    steps:", maxsplit=1)[0]
    assert "      - name: Run native Rust, Swift, package, and localhost gates\n" in text
    assert "        shell: zsh {0}\n" in text
    assert "          CARGO_TARGET_DIR: ${{ runner.temp }}/lattice-cargo\n" in text
    assert "          TMPDIR: ${{ runner.temp }}\n" in text


def test_native_workflow_is_provider_free_and_truthful_about_ax():
    text = WORKFLOW.read_text()
    assert "${{ secrets." not in text
    assert "ZAI_API_KEY" not in text
    assert "ANTHROPIC_API_KEY" not in text
    assert "OPENAI_API_KEY" not in text
    assert "self-hosted" not in text
    assert "Accessibility not evaluated" in text
    assert "reports no AX result" in text


def test_native_gate_owns_required_commands_and_ephemeral_target():
    text = SCRIPT.read_text()
    assert "env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY" in text
    assert "CARGO_TARGET_DIR" in text and "RUNNER_TEMP" in text
    assert ".native-ci" not in text and "/tmp" in text
    assert "cargo fmt" in text and "--all --check" in text
    assert "cargo clippy" in text and "--workspace --all-targets" in text
    assert "-D warnings" in text
    assert "cargo test" in text and "--workspace --all-targets" in text
    assert text.count("--locked") >= 2
    assert "test-package-fixture.sh" in text
    assert "run-linked-viewport-smoke.sh" in text
    assert "run-final-api-smoke.sh" in text
    assert "run-history-vertical-smoke.sh" in text
    assert text.index("run-history-vertical-smoke.sh") < text.index(
        "run-linked-viewport-smoke.sh"
    )
    assert "LATTICE_HISTORY_STL_PATH" in text
    assert "lattice-native-history-evidence/restored.stl" in text
    assert "backend_owned_smoke" in text
    assert "final_api_smoke" in text
    assert "history_vertical_smoke" in text
    assert "viewport_smoke" in text
    assert "repository_hygiene.py" in text
    assert "--path apps/macos" in text
    assert "uv run pytest" not in text


def test_native_lane_does_not_duplicate_existing_containment_suites():
    text = SCRIPT.read_text()
    assert "packages/cad-runner/tests" not in text
    assert text.count("cargo test") == 1


def test_linked_swift_viewport_smoke_builds_release_bridge_and_runs_strictly():
    text = VIEWPORT_SMOKE.read_text()
    source = VIEWPORT_SMOKE_SOURCE.read_text()
    assert "cargo build" in text and "--release" in text and "--locked" in text
    assert "ViewportBridgeSmoke.swift" in text
    assert "Goal9StateFixtureSuite.swift" in text
    assert "HistoryStateFixtureSuite.swift" in text
    assert "swift/Tests/*.swift" not in text
    assert "EngineeringProgramCapture.swift" not in text
    assert "LatticeApp.swift" in text
    assert "-warnings-as-errors" in text
    assert "-strict-concurrency=complete" in text
    assert "-warn-concurrency" in text
    assert "-llattice_swift_bridge" in text
    assert "@executable_path" in text
    assert "install -m 0755" in text
    assert "MTLCreateSystemDefaultDevice" in source
    assert "SKIP: linked Swift viewport runtime smoke (no Metal device)" in source
    assert source.index("Goal9StateFixtureSuite.run()") < source.index(
        "MTLCreateSystemDefaultDevice"
    )
    assert source.index("HistoryStateFixtureSuite.run()") < source.index(
        "MTLCreateSystemDefaultDevice"
    )
    assert "exit(69)" not in text
    assert (
        "env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \\\n"
        '  "${history_stl_environment[@]}" \\\n'
        '  "$smoke_binary"'
    ) in text


def test_ui_fixture_capture_is_in_process_and_permission_independent():
    script = UI_CAPTURE.read_text()
    source = UI_CAPTURE_SOURCE.read_text()

    assert "LATTICE_UI_CAPTURE_OUTPUT" in script
    assert "LATTICE_UI_CAPTURE_ACCESSIBILITY" in script
    assert "fixture app did not produce a screenshot" in script
    assert "fixture screenshot is not a PNG" in script
    assert "env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY" in script
    assert "screencapture" not in script
    assert "osascript" not in script
    assert "CGWindowList" not in script
    assert "CGWindowList" not in source
    assert "window.attachedSheet" in source
    assert "targetWindow.sheetParent ?? targetWindow" in source
    assert "SCShareableContent.currentProcess" in source
    assert "SCContentFilter(desktopIndependentWindow:" in source
    assert "SCScreenshotManager.captureImage" in source
    assert "bitmapImageRepForCachingDisplay" not in source
    assert "displayIgnoringOpacity" not in source
    assert "options: .atomic" in source


def test_accessibility_fixture_audit_launches_fresh_bundle_instances():
    text = AX_AUDIT.read_text()

    assert "open -n -F" not in text
    assert "NSWorkspace.OpenConfiguration()" in text
    assert "configuration.createsNewApplicationInstance = true" in text
    assert "configuration.addsToRecentItems = false" in text
    assert 'configuration.arguments = ["-ApplePersistenceIgnoreState", "YES"]' in text
    assert '"LATTICE_UI_FIXTURE": fixture' in text
    assert '"LATTICE_UI_APPEARANCE": appearance' in text
    assert '"LATTICE_AX_AUDIT_TOKEN": token' in text
    assert "NSWorkspace.shared.openApplication" in text
    assert "application.processIdentifier" in text
    assert 'current_pid=$(\n        launch_audit_process "$fixture"' in text
    assert 'pgrep -x "${executable:t}"' in text
    assert 'ps -p "$candidate" -o comm=' in text
    assert '[[ "$command_path" == "$executable" ]]' in text
    assert 'process_environment=$(ps eww -p "$candidate" -o command=' in text
    assert 'LATTICE_AX_AUDIT_TOKEN=$current_token' in text
    assert 'audit_process_pids()' in text
    assert text.count('if audit_process_matches "$candidate"; then') >= 3
    assert 'kill -TERM "$candidate"' in text
    assert 'kill -KILL "$candidate"' in text
    assert "role != (kAXMenuBarRole as String)" in text
    assert "AXUIElementCopyActionNames" in text
    assert (
        "set size of first window of "
        "(first application process whose unix id is targetPID)"
    ) in text


def test_native_scratch_cleanup_is_explicitly_guarded():
    for path in GUARDED_CLEANUP_SCRIPTS:
        text = path.read_text()
        assert "scripts/ci/safe_remove.py" in text, path
        assert "--target" in text and "--allowed-root" in text, path
        assert ">/dev/null" in text, path
        assert "trap cleanup EXIT" in text, path
        assert "local exit_status=$?" in text, path
        assert "trap - EXIT HUP INT TERM" in text, path
        assert 'exit "$exit_status"' in text, path
        assert "rm -rf" not in text, path
        assert "find -delete" not in text, path
        assert "git clean" not in text, path
        assert not re.search(r"(^|\\s)(export\\s+)?HOME=", text, re.MULTILINE), path


def test_final_native_smoke_drives_exported_bridge_against_actual_api():
    script = FINAL_API_SMOKE.read_text()
    fixture = FINAL_API_FIXTURE.read_text()

    assert "mktemp -d" in script
    assert "command -v uv" in script
    assert "python3 -m venv" in script
    assert "scripts/ci/supply_chain/uv-tool.lock" in script
    assert "--require-hashes" in script
    assert "--only-binary=:all:" in script
    assert "--no-deps" in script
    assert "LATTICE_RUNS_INDEX" in script
    assert 'listener.bind((host, 0))' in script
    assert "uvicorn.Server(config).run(sockets=[listener])" in script
    assert '"$uv_bin" run --isolated --locked --package lattice-api' in script
    assert "api.main import app" in script
    assert "os.setsid()" in script
    assert "os.killpg" in script
    assert "trap cleanup EXIT" in script
    assert "scripts/ci/safe_remove.py" in script
    assert "rm -rf" not in script
    assert "--test final_api_smoke" in script
    assert "--ignored" in script
    assert "ZAI_API_KEY" in script
    assert "ANTHROPIC_API_KEY" in script
    assert "OPENAI_API_KEY" in script
    assert "LATTICE_API_BEARER_TOKEN" in script
    assert "unset ZAI_API_KEY ANTHROPIC_API_KEY OPENAI_API_KEY" in script

    assert "#[ignore =" in fixture
    assert "LATTICE_FINAL_API_BASE_URL" in fixture
    assert "LatticeClient::new" in fixture
    assert 'Value::String("lattice-api".into())' in fixture
    assert "lattice_runtime_create" in fixture
    assert "lattice_runtime_send_json" in fixture
    assert "lattice_runtime_shutdown" in fixture
    assert 'payload["ownership"] == "external"' in fixture
    assert 'event["type"] == "runs_loaded"' in fixture


def test_native_history_vertical_is_provider_free_isolated_and_evidence_backed():
    script = HISTORY_SMOKE.read_text()
    fixture = HISTORY_SMOKE_FIXTURE.read_text()

    assert 'listener.bind((host, 0))' in script
    assert "uvicorn.Server(config).run(sockets=[listener])" in script
    assert 'host = "127.0.0.1"' in script
    assert 'base_url="http://127.0.0.1:$port"' in script
    assert "HTTP_PROXY=http://127.0.0.1:9" in script
    assert "HTTPS_PROXY=http://127.0.0.1:9" in script
    assert "ALL_PROXY=http://127.0.0.1:9" in script
    assert "NO_PROXY=127.0.0.1,localhost" in script
    assert 'command -v uv' in script
    assert "requires a prepared uv installation" not in script
    assert "python3 -m venv" in script
    assert "pip install" in script
    assert "scripts/ci/supply_chain/uv-tool.lock" in script
    assert "--require-hashes" in script
    assert "--only-binary=:all:" in script
    assert "--no-deps" in script
    assert "[[ ! -x /usr/bin/sandbox-exec ]]" in script
    assert '(deny network-outbound (require-not (remote ip "localhost:*")))' in script
    assert '("192.0.2.1", 9)' in script
    assert "except PermissionError" in script
    assert "errno.EACCES, errno.EPERM" in script
    assert script.count('/usr/bin/sandbox-exec -f "$sandbox_profile"') >= 2
    assert (
        "python3 -c \\\n"
        "  'import os, sys; os.setsid(); os.execvp(sys.argv[1], sys.argv[1:])' \\\n"
        '  "$uv_bin" run --isolated --locked --package lattice-api python -c '
    ) in script
    assert (
        "no_proxy=127.0.0.1,localhost \\\n"
        '  /usr/bin/sandbox-exec -f "$sandbox_profile" \\\n'
        '  "$uv_bin" run --isolated --locked --package lattice-api \\\n'
        "  cargo test \\\n"
    ) in script
    assert script.count("UV_OFFLINE=1") == 2
    assert script.count("CARGO_NET_OFFLINE=true") == 2
    assert script.count("GIT_ALLOW_PROTOCOL=file") == 2
    assert 'egress_guard="$egress_guard_root/sitecustomize.py"' in script
    assert "API process intentionally stays outside this proof's outer sandbox-exec" in script
    assert "generated CAD applies CAD Runner's own nested macOS sandbox" in script
    assert "fails closed for normal Python socket APIs" in script
    assert "socket._lattice_no_public_network = True" in script
    assert "sys.addaudithook(_audit)" in script
    assert "socket.socket.connect = _connect" in script
    assert "socket.socket.connect_ex = _connect_ex" in script
    assert "socket.socket.send = _send" in script
    assert "socket.socket.sendall = _sendall" in script
    assert "socket.socket.sendto = _sendto" in script
    assert "socket.socket.sendmsg = _sendmsg" in script
    assert "socket.socket.sendfile = _sendfile" in script
    assert "_require_connected_loopback" in script
    assert "socket.getaddrinfo = _getaddrinfo" in script
    assert "socket.gethostbyname = _gethostbyname" in script
    assert "socket.gethostbyname_ex = _gethostbyname_ex" in script
    assert "socket.gethostbyaddr = _gethostbyaddr" in script
    assert "socket.getnameinfo = _getnameinfo" in script
    for resolver in (
        "getaddrinfo",
        "gethostbyname",
        "gethostbyname_ex",
        "gethostbyaddr",
        "getnameinfo",
    ):
        assert f'("{resolver}", lambda:' in script
    assert 'datagram.sendto(b"guard-preflight", ("192.0.2.1", 9))' in script
    assert (
        'datagram.sendmsg([b"guard-preflight"], [], 0, ("192.0.2.1", 9))'
        in script
    )
    assert 'PYTHONPATH="$egress_guard_root"' in script
    assert 'LATTICE_EGRESS_GUARD_JOURNAL="$egress_guard_journal"' in script
    assert 'assert len(set(lines)) >= 4' in script
    assert "for _ in {1..350}" in script
    assert script.count('api_is_healthy "$port"') >= 2
    assert script.rindex('api_is_healthy "$port"') > script.index(
        "--test history_vertical_smoke"
    )
    assert "external API stopped serving loopback health" in script
    for variable in (
        "ZAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "LATTICE_API_BEARER_TOKEN",
        "LATTICE_API_SYNC",
        "LATTICE_DEMO",
    ):
        assert f"-u {variable}" in script
        assert f'"{variable}"' in fixture

    for variable in (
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
    ):
        assert variable in script
        assert f'"{variable}"' in fixture
    assert "GIT_CONFIG_KEY_*" in script
    assert "GIT_CONFIG_VALUE_*" in script
    assert 'key.starts_with("GIT_CONFIG_KEY_")' in fixture
    assert 'key.starts_with("GIT_CONFIG_VALUE_")' in fixture

    assert "LATTICE_RUNS_INDEX" in script
    assert "LATTICE_HISTORY_REQUEST_JOURNAL" in script
    assert "LATTICE_HISTORY_REMOTE_ROOT" in script
    assert "LATTICE_HISTORY_LOCAL_STORAGE_ROOT" in script
    assert "LATTICE_HISTORY_EVIDENCE_DIR" in script
    assert "lattice-native-history-evidence" in script
    assert "restored.stl" in script
    assert "history-transcript.json" in script
    assert "scripts/ci/safe_remove.py" in script
    assert "rm -rf" not in script
    assert "find -delete" not in script
    assert "git clean" not in script

    assert "lattice_runtime_create_with_protocol(base_url.as_ptr(), 3" in fixture
    assert "assert_no_automatic_mutation" in fixture
    assert 'entry["method"], "POST"' in fixture
    assert "runtime navigation issued an automatic POST" in fixture
    assert 'path.contains("/sync")' in fixture
    remote_configure = fixture.index('"remote-configure-0001"')
    reopen_shutdown = fixture.index("bridge.shutdown();", remote_configure)
    reopen_launch = fixture.index('"reopen-launch-0001"', reopen_shutdown)
    reopen_navigation = fixture.index('"reopen-remotes-0001"', reopen_launch)
    reopen_assertion = fixture.index("assert_no_automatic_mutation", reopen_navigation)
    first_publish = fixture.index('"remote-publish-0001"')
    assert remote_configure < reopen_shutdown < reopen_launch
    assert reopen_launch < reopen_navigation < reopen_assertion < first_publish
    assert '"history_list_remotes"' in fixture[reopen_launch:first_publish]
    assert 'starts_with("http://127.0.0.1:")' in fixture
    assert 'format!("file://{path}")' in fixture
    assert '"history_start_remote_operation"' in fixture
    assert '"publish"' in fixture
    assert '"fetch"' in fixture
    assert '"push"' in fixture
    assert '"pull"' in fixture
    assert '"diverged"' in fixture
    assert '"history_merge_preview"' in fixture
    assert '"history_restore"' in fixture
    iteration = fixture.index('"local-iterate-0001"')
    restore = fixture.index('"restore-request-0001"')
    assert iteration < restore
    assert '"history_branch": ITERATION_BRANCH' in fixture[iteration:restore]
    assert 'assert_number_edit_value(persisted_target, 1.9)' in fixture
    assert 'assert_number_edit_value(restored_target, 2.0)' in fixture
    assert '"local-targets-after-restore-0001"' in fixture
    assert 'assert_number_edit_value(local_target_after_restore, 1.9)' in fixture
    restore_block = fixture[restore : fixture.index('"restored-watch-0001"')]
    assert '"run_id": local_run' in restore_block
    assert '"commit": baseline_commit' in restore_block
    assert '["result", "context_run"]), local_run' in restore_block
    assert '["result", "source_run"]), seed_run' in restore_block
    assert fixture.count('"restore": {') == 1
    assert 'transcript["restore"]["context_run"]' in fixture
    assert 'transcript["restore"]["source_run"]' in fixture
    assert 'transcript["restore"]["source_commit"]' in fixture
    assert "lattice_runtime_take_transfer" in fixture
    assert 'join("restored.stl")' in fixture
    assert 'join("history-transcript.json")' in fixture
    assert "MAX_TRANSCRIPT_BYTES" in fixture
    assert "assert_transcript_safe" in fixture
