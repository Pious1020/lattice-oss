from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import re
import tarfile
import tomllib

import pytest

from scripts.ci.supply_chain.dependency_notices import (
    _parser,
    canonical_bytes,
    generate_document,
    validate_document,
)


ROOT = Path(__file__).parents[2]
WORKFLOW = ROOT / ".github/workflows/contextfish.yml"
CONTEXTFISH_MANIFEST = ROOT / "crates/contextfish/Cargo.toml"


def test_contextfish_workflow_is_immutable_least_privilege_and_bounded() -> None:
    text = WORKFLOW.read_text()
    refs = re.findall(r"uses:\s*[^@\s]+@([^\s#]+)", text)
    assert refs and all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in refs)
    assert text.count("persist-credentials: false") == text.count("actions/checkout@")
    assert "permissions: {}" in text
    assert text.count("permissions:\n      contents: read") == 3
    assert text.count("runs-on: ubuntu-24.04") == 3
    assert text.count("timeout-minutes:") == 3
    assert "concurrency:" in text
    assert "CARGO_TARGET_DIR: ${{ runner.temp }}" not in text
    assert text.count('echo "CARGO_TARGET_DIR=$RUNNER_TEMP/') == 2


def test_contextfish_rust_lane_is_exact_locked_and_warning_clean() -> None:
    text = WORKFLOW.read_text()
    assert "RUSTUP_TOOLCHAIN: '1.88.0'" in text
    assert "rustup toolchain install 1.88.0" in text
    assert "rustc 1.88.0 (6b00bc388 2025-06-23)" in text
    assert "cargo 1.88.0 (873a06493 2025-05-10)" in text
    assert "cargo fmt --manifest-path crates/contextfish/Cargo.toml --all -- --check" in text
    assert "cargo clippy --manifest-path crates/contextfish/Cargo.toml --locked" in text
    assert "--all-targets --all-features -- -D warnings" in text
    assert "cargo test --manifest-path crates/contextfish/Cargo.toml --locked" in text
    assert (
        "cargo test --manifest-path crates/contextfish/Cargo.toml --locked --doc"
        in text
    )


def test_contextbench_gate_is_node_bounded_repeated_and_runtime_independent() -> None:
    text = WORKFLOW.read_text()
    assert text.count("cargo run --release --locked") == 1
    assert "bench \\" in text
    assert "--corpus packages/evals/fixtures/contextbench/v1" in text
    assert "--repeat 2" in text
    assert "--nodes 4096" in text
    assert "contextbench-first.json contextbench-second.json" in text
    assert 'manifest["signature_excludes"]' in text
    assert "reports[0] == reports[1]" in text
    assert "contextbench_stable_sha256=" in text


def test_contextfish_python_lane_uses_exact_uv_and_scoped_contract_tests() -> None:
    text = WORKFLOW.read_text()
    assert "--require-hashes" in text
    assert "scripts/ci/supply_chain/uv-tool.lock" in text
    assert "UV_PYTHON: '3.12.12'" in text
    assert "uv sync --locked --all-packages" in text
    assert "packages/agent-orchestrator/tests/test_contextfish_shadow.py" in text
    assert "packages/evals/tests/test_contextbench.py" in text
    assert "tests/ci_contracts/test_contextfish_ci.py" in text


def test_contextfish_supply_chain_is_locked_evidenced_and_fail_closed() -> None:
    text = WORKFLOW.read_text()
    assert "cargo install cargo-audit --version 0.22.2 --locked" in text
    assert "cargo audit" in text and "--file crates/contextfish/Cargo.lock" in text
    assert "cargo metadata" in text and "--locked" in text
    assert "--no-deps" not in text
    assert text.count("generate_sbom.py") == 1
    assert "--ecosystem rust" in text and "--validate" in text
    assert "contextfish-first.spdx.json contextfish-second.spdx.json" in text
    assert "cmp -s" in text
    assert "continue-on-error: true" in text
    assert "if: ${{ always() }}" in text
    assert "steps.rust_audit.outcome" in text
    assert "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02" in text
    assert "if-no-files-found: error" in text
    assert "retention-days: 7" in text
    assert "cargo fetch --manifest-path crates/contextfish/Cargo.toml --locked" in text
    assert text.count("dependency_notices.py") == 2
    assert text.count("--lock-path crates/contextfish/Cargo.lock") == 2
    assert "--verify-sources" in text
    assert 'cmp -s "$first" "$second"' in text
    assert 'cmp -s "$first" crates/contextfish/THIRD_PARTY_LICENSES.json' in text
    assert "$RUNNER_TEMP/contextfish-supply-chain/THIRD_PARTY_LICENSES.json" in text


def test_contextfish_workflow_is_provider_free() -> None:
    text = WORKFLOW.read_text()
    assert "${{ secrets." not in text
    assert "self-hosted" not in text


@pytest.mark.skipif(
    not CONTEXTFISH_MANIFEST.is_file(),
    reason="ContextFish crate is integrated from its parallel implementation lane",
)
def test_contextfish_manifest_is_private_licensed_and_dependency_minimal() -> None:
    manifest = tomllib.loads(CONTEXTFISH_MANIFEST.read_text())
    package = manifest["package"]
    assert package["publish"] is False
    assert package["license-file"] == "../../LICENSE"
    assert set(manifest["dependencies"]) == {"serde", "serde_json", "sha2"}
    assert not manifest.get("dev-dependencies")


def _write_fake_crate_archive(cargo_home: Path) -> tuple[str, str, str]:
    name = "contextfish-notice-fixture"
    version = "1.2.3"
    cache = cargo_home / "registry/cache/test-index"
    cache.mkdir(parents=True)
    archive_path = cache / f"{name}-{version}.crate"
    members = {
        f"{name}-{version}/Cargo.toml": (
            f'[package]\nname = "{name}"\nversion = "{version}"\n'
            'license = "MIT"\nlicense-file = "LICENSE"\n'
        ).encode(),
        f"{name}-{version}/LICENSE": b"MIT fixture license text\n",
    }
    with tarfile.open(archive_path, "w:gz") as archive:
        for member_name, payload in sorted(members.items()):
            info = tarfile.TarInfo(member_name)
            info.size = len(payload)
            info.mtime = 0
            info.mode = 0o644
            archive.addfile(info, io.BytesIO(payload))
    return name, version, hashlib.sha256(archive_path.read_bytes()).hexdigest()


def test_explicit_rust_notice_lock_is_recorded_validated_and_deterministic(
    tmp_path: Path, monkeypatch
) -> None:
    cargo_home = tmp_path / "cargo-home"
    name, version, checksum = _write_fake_crate_archive(cargo_home)
    monkeypatch.setenv("CARGO_HOME", str(cargo_home))
    lock_relative = Path("crates/contextfish/Cargo.lock")
    lock = tmp_path / lock_relative
    lock.parent.mkdir(parents=True)
    lock.write_text(
        "version = 3\n\n"
        "[[package]]\n"
        f'name = "{name}"\n'
        f'version = "{version}"\n'
        'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
        f'checksum = "{checksum}"\n'
    )

    first = generate_document(
        "rust", repository_root=tmp_path, lock_path=lock_relative
    )
    second = generate_document(
        "rust", repository_root=tmp_path, lock_path=lock_relative
    )

    assert canonical_bytes(first) == canonical_bytes(second)
    assert first["lockfile"] == {
        "path": lock_relative.as_posix(),
        "sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
    }
    validate_document(
        first,
        expected_ecosystem="rust",
        repository_root=tmp_path,
        lock_path=lock_relative,
    )
    forged = json.loads(json.dumps(first))
    forged["lockfile"]["path"] = "apps/macos/Cargo.lock"
    with pytest.raises(ValueError, match="lock path"):
        validate_document(
            forged,
            expected_ecosystem="rust",
            repository_root=tmp_path,
            lock_path=lock_relative,
        )


def test_notice_cli_accepts_only_explicit_repository_relative_lock_paths(
    tmp_path: Path,
) -> None:
    parsed = _parser().parse_args(
        [
            "generate",
            "--ecosystem",
            "rust",
            "--lock-path",
            "crates/contextfish/Cargo.lock",
            "--output",
            "notice.json",
        ]
    )
    assert parsed.lock_path == Path("crates/contextfish/Cargo.lock")
    for unsafe in (Path("../Cargo.lock"), (tmp_path / "Cargo.lock").resolve()):
        with pytest.raises(ValueError, match="repository-relative"):
            generate_document("rust", repository_root=tmp_path, lock_path=unsafe)
