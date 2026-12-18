from __future__ import annotations

from copy import deepcopy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tomllib
from typing import Any

import pytest

from scripts.ci.supply_chain.dependency_notices import (
    _archive_members,
    canonical_bytes,
    load_document,
    source_artifact_profile,
    validate_document,
)


ROOT = Path(__file__).parents[2]
PYTHON_LOCK = ROOT / "uv.lock"
RUST_LOCK = ROOT / "apps/macos/Cargo.lock"
PYTHON_NOTICES = ROOT / "docs/legal/PYTHON_THIRD_PARTY_LICENSES.json"
RUST_NOTICES = ROOT / "apps/macos/Resources/RUST_THIRD_PARTY_LICENSES.json"
CANONICAL_LICENSE_TEXTS = (
    ROOT / "scripts/ci/supply_chain/canonical_license_texts.v1.json"
)
PACKAGE_VALIDATOR = ROOT / "apps/macos/scripts/validate-package.sh"
PACKAGE_BUILDER = ROOT / "apps/macos/scripts/package-app.sh"
PACKAGE_FIXTURE = ROOT / "apps/macos/scripts/test-package-fixture.sh"
GENERATOR = ROOT / "scripts/ci/supply_chain/dependency_notices.py"
SUPPLY_CHAIN_WORKFLOW = ROOT / ".github/workflows/supply-chain.yml"
SHA256 = re.compile(r"[0-9a-f]{64}")
VERIFY_REGENERATION = (
    os.environ.get("LATTICE_VERIFY_DEPENDENCY_NOTICE_REGEN") == "1"
)

NOTICE_CASES = (
    pytest.param("python", PYTHON_LOCK, PYTHON_NOTICES, 65, id="python"),
    pytest.param("rust", RUST_LOCK, RUST_NOTICES, 256, id="rust"),
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _package_license_binding(package: dict[str, Any]) -> str:
    return _sha256(
        canonical_bytes(
            {
                "name": package["name"],
                "version": package["version"],
                "source": package["source"],
                "declared_license": package["declared_license"],
                "metadata": package["metadata"],
                "license_text_sha256": package["license_text_sha256"],
                "license_text_evidence": package["license_text_evidence"],
            }
        )
    )


def _document_binding(document: dict[str, Any]) -> str:
    return _sha256(
        canonical_bytes(
            {
                key: value
                for key, value in document.items()
                if key != "content_sha256"
            }
        )
    )


def _rebind_document(document: dict[str, Any]) -> None:
    document["content_sha256"] = _document_binding(document)


def _rebind_package_and_document(
    document: dict[str, Any],
    package: dict[str, Any],
) -> None:
    package["license_evidence_sha256"] = _package_license_binding(package)
    _rebind_document(document)


def _source_key(source: object) -> str:
    return json.dumps(source, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _external_lock_packages(ecosystem: str, lock_path: Path) -> list[dict[str, Any]]:
    packages = tomllib.loads(lock_path.read_text())["package"]
    if ecosystem == "python":
        return [
            package
            for package in packages
            if isinstance(package.get("source"), dict)
            and isinstance(package["source"].get("registry"), str)
        ]
    return [
        package
        for package in packages
        if isinstance(package.get("source"), str)
        and package["source"].startswith("registry+")
    ]


def _identity(package: dict[str, Any]) -> tuple[str, str, str]:
    return (
        package["name"],
        package["version"],
        _source_key(package["source"]),
    )


def _locked_artifact_hashes(
    ecosystem: str, package: dict[str, Any]
) -> list[str]:
    if ecosystem == "rust":
        return [f"sha256:{package['checksum']}"]

    artifacts: list[dict[str, Any]] = []
    if isinstance(package.get("sdist"), dict):
        artifacts.append(package["sdist"])
    artifacts.extend(
        artifact
        for artifact in package.get("wheels", [])
        if isinstance(artifact, dict)
    )
    return sorted(
        {
            artifact["hash"].casefold()
            for artifact in artifacts
            if isinstance(artifact.get("hash"), str)
        }
    )


def _loaded_notice(
    ecosystem: str, notice_path: Path
) -> tuple[dict[str, Any], bytes]:
    raw = notice_path.read_bytes()
    document = load_document(notice_path)
    assert isinstance(document, dict)
    validate_document(
        document,
        expected_ecosystem=ecosystem,
        repository_root=ROOT,
    )
    return document, raw


@pytest.mark.parametrize(
    ("ecosystem", "lock_path", "notice_path", "expected_count"),
    NOTICE_CASES,
)
def test_committed_notices_exactly_cover_external_lock_packages(
    ecosystem: str,
    lock_path: Path,
    notice_path: Path,
    expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    locked = _external_lock_packages(ecosystem, lock_path)
    noticed = document["packages"]

    assert set(document) == {
        "content_sha256",
        "schema_version",
        "ecosystem",
        "lockfile",
        "package_count",
        "packages",
        "license_texts",
        "source_artifact_profile",
    }
    assert document["schema_version"] == 3
    assert SHA256.fullmatch(document["content_sha256"])
    assert document["ecosystem"] == ecosystem
    if ecosystem == "python":
        assert set(document["source_artifact_profile"]) == {
            "implementation",
            "kind",
            "machine",
            "platform",
            "soabi",
            "system",
            "version",
        }
        assert (
            document["source_artifact_profile"]["kind"]
            == "python-installed-artifacts"
        )
        assert all(
            document["source_artifact_profile"][key].strip()
            for key in (
                "implementation",
                "machine",
                "platform",
                "soabi",
                "system",
                "version",
            )
        )
    else:
        assert document["source_artifact_profile"] == {
            "kind": "cargo-registry-archives"
        }
    assert document["lockfile"] == {
        "path": lock_path.relative_to(ROOT).as_posix(),
        "sha256": _sha256(lock_path.read_bytes()),
    }
    assert len(locked) == expected_count
    assert document["package_count"] == expected_count
    assert len(noticed) == expected_count

    locked_identities = [_identity(package) for package in locked]
    noticed_identities = [_identity(package) for package in noticed]
    assert len(set(locked_identities)) == expected_count
    assert len(set(noticed_identities)) == expected_count
    assert set(noticed_identities) == set(locked_identities)

    locked_by_identity = {_identity(package): package for package in locked}
    for package in noticed:
        assert set(package) == {
            "name",
            "version",
            "source",
            "lock_record_sha256",
            "artifact_hashes",
            "declared_license",
            "metadata",
            "license_text_sha256",
            "license_text_evidence",
            "license_evidence_sha256",
        }
        raw_lock_record = locked_by_identity[_identity(package)]
        assert package["lock_record_sha256"] == _sha256(
            canonical_bytes(raw_lock_record)
        )
        assert package["artifact_hashes"] == _locked_artifact_hashes(
            ecosystem, raw_lock_record
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "expected_count"),
    NOTICE_CASES,
)
def test_every_package_has_auditable_license_metadata_and_text(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    texts = document["license_texts"]
    assert texts

    text_by_sha: dict[str, dict[str, str]] = {}
    for entry in texts:
        assert set(entry) == {"sha256", "text"}
        assert SHA256.fullmatch(entry["sha256"])
        assert entry["text"].strip()
        assert entry["sha256"] == _sha256(entry["text"].encode("utf-8"))
        assert entry["sha256"] not in text_by_sha
        text_by_sha[entry["sha256"]] = entry

    assert len(document["packages"]) == expected_count
    for package in document["packages"]:
        assert package["declared_license"].strip()
        assert set(package["metadata"]) == {"source", "sha256"}
        assert package["metadata"]["source"].strip()
        assert SHA256.fullmatch(package["metadata"]["sha256"])
        assert SHA256.fullmatch(package["license_evidence_sha256"])
        assert package["license_text_sha256"]
        assert len(package["license_text_sha256"]) == len(
            set(package["license_text_sha256"])
        )
        assert all(
            text_sha in text_by_sha for text_sha in package["license_text_sha256"]
        )
        assert package["license_text_evidence"]
        assert {
            evidence["sha256"] for evidence in package["license_text_evidence"]
        } == set(package["license_text_sha256"])
        for evidence in package["license_text_evidence"]:
            assert set(evidence) == {"sha256", "source", "source_sha256"}
            assert evidence["source"].strip()
            assert SHA256.fullmatch(evidence["source_sha256"])
        assert all(
            re.fullmatch(r"sha256:[0-9a-f]{64}", artifact_hash)
            for artifact_hash in package["artifact_hashes"]
        )


def test_python_license_file_metadata_preserves_nested_and_nonlicense_documents():
    document, _ = _loaded_notice("python", PYTHON_NOTICES)
    packages = {package["name"].casefold(): package for package in document["packages"]}

    numpy_sources = {
        evidence["source"].casefold()
        for evidence in packages["numpy"]["license_text_evidence"]
    }
    assert any("dragon4_license.txt" in source for source in numpy_sources)

    numba_sources = {
        evidence["source"].casefold()
        for evidence in packages["numba"]["license_text_evidence"]
    }
    assert any("licenses.third-party" in source for source in numba_sources)

    pygments_sources = {
        evidence["source"].casefold()
        for evidence in packages["pygments"]["license_text_evidence"]
    }
    assert any(source.endswith("/authors") for source in pygments_sources)


def test_rust_notices_preserve_package_authorship_and_copyright_documents():
    document, _ = _loaded_notice("rust", RUST_NOTICES)
    packages = {package["name"]: package for package in document["packages"]}
    all_sources = [
        evidence["source"]
        for package in document["packages"]
        for evidence in package["license_text_evidence"]
    ]

    assert any(
        source.endswith("/COPYRIGHT")
        for source in (
            evidence["source"]
            for evidence in packages["linux-raw-sys"]["license_text_evidence"]
        )
    )
    assert any(
        source.endswith("/AUTHORS")
        for source in (
            evidence["source"]
            for evidence in packages["r-efi"]["license_text_evidence"]
        )
    )
    assert not any(source.casefold().endswith("/copying.rs") for source in all_sources)


def test_rust_missing_notice_fallbacks_are_neutral_canonical_spdx_sources():
    document, raw = _loaded_notice("rust", RUST_NOTICES)
    packages = {package["name"]: package for package in document["packages"]}
    block_sources = [
        evidence["source"]
        for evidence in packages["block"]["license_text_evidence"]
    ]
    all_sources = [
        evidence["source"]
        for package in document["packages"]
        for evidence in package["license_text_evidence"]
    ]

    assert block_sources
    assert all(
        source.startswith("canonical-license-text:MIT@asset-v1/")
        for source in block_sources
    )
    assert not any("three-r128" in source.casefold() for source in all_sources)
    assert b"THREE-R128-LICENSE" not in raw
    assert not any("#fallback-for-" in source for source in all_sources)


def test_rust_cc0_fallback_uses_pinned_spdx_license_list_text():
    asset = load_document(CANONICAL_LICENSE_TEXTS)
    record = asset["licenses"]["CC0-1.0"]
    source_path = ROOT / record["path"]
    source_raw = source_path.read_bytes()
    digest = _sha256(source_raw)

    assert record == {
        "member": "CC0-1.0",
        "path": "scripts/ci/supply_chain/spdx_cc0_1_0_license.txt",
        "provenance": {
            "git_commit": "c4a7237ec8f4654e867546f9f409749300f1bf4c",
            "kind": "spdx-license-list-data-text",
            "repository": "https://github.com/spdx/license-list-data",
            "upstream_raw_sha256": digest,
            "version": "3.28.0",
        },
        "source_sha256": digest,
        "start_marker": "Creative Commons Legal Code",
        "text_sha256": digest,
    }

    document, _ = _loaded_notice("rust", RUST_NOTICES)
    package = next(
        package
        for package in document["packages"]
        if package["name"] == "hexf-parse"
    )
    assert package["version"] == "0.2.1"
    assert package["declared_license"] == "CC0-1.0"
    assert package["license_text_sha256"] == [digest]
    assert package["license_text_evidence"] == [
        {
            "sha256": digest,
            "source": "canonical-license-text:CC0-1.0@asset-v1/CC0-1.0",
            "source_sha256": digest,
        }
    ]
    assert {"sha256": digest, "text": source_raw.decode("utf-8")} in document[
        "license_texts"
    ]


def test_cargo_license_file_is_honored_without_prefix_matching_source_files(
    tmp_path: Path,
):
    archive_path = tmp_path / "fixture-crate-1.0.0.crate"
    entries = {
        "fixture-crate-1.0.0/Cargo.toml": (
            b'[package]\nname = "fixture-crate"\nversion = "1.0.0"\n'
            b'license = "MIT"\nlicense-file = "legal/TERMS.custom"\n'
        ),
        "fixture-crate-1.0.0/legal/TERMS.custom": b"fixture license text\n",
        "fixture-crate-1.0.0/src/copying.rs": b"pub fn copying() {}\n",
    }
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, payload in entries.items():
            member = tarfile.TarInfo(name)
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))

    _, _, manifest, license_files = _archive_members(
        archive_path,
        name="fixture-crate",
        version="1.0.0",
    )

    assert manifest["package"]["license-file"] == "legal/TERMS.custom"
    assert license_files == [
        (
            b"fixture license text\n",
            "cargo-crate:fixture-crate@1.0.0/legal/TERMS.custom",
        )
    ]


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_committed_notices_are_canonical_deterministic_and_checkout_neutral(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, raw = _loaded_notice(ecosystem, notice_path)
    assert raw == canonical_bytes(document)
    assert canonical_bytes(document) == canonical_bytes(deepcopy(document))

    text = raw.decode("utf-8")
    assert str(ROOT) not in text
    assert not re.search(r"/Users/[^/\s\"']+", text)
    assert not re.search(r"/home/[^/\s\"']+", text)
    assert not re.search(r"[A-Za-z]:\\\\Users\\\\[^\\\\\s\"']+", text)

    package_order = [
        (package["name"], package["version"], _source_key(package["source"]))
        for package in document["packages"]
    ]
    assert package_order == sorted(package_order)
    text_order = [entry["sha256"] for entry in document["license_texts"]]
    assert text_order == sorted(text_order)


def test_canonical_serializer_is_independent_of_mapping_insertion_order():
    first = {
        "schema_version": 1,
        "ecosystem": "fixture",
        "nested": {"z": 1, "a": ["stable", {"second": 2, "first": 1}]},
    }
    second = {
        "nested": {"a": ["stable", {"first": 1, "second": 2}], "z": 1},
        "ecosystem": "fixture",
        "schema_version": 1,
    }
    rendered = canonical_bytes(first)
    assert rendered == canonical_bytes(second)
    assert rendered.endswith(b"\n")
    assert json.loads(rendered) == first


def test_macos_package_validation_requires_the_authoritative_rust_notices():
    text = PACKAGE_VALIDATOR.read_text()
    assert (
        'dependency_licenses="$contents_dir/Resources/'
        'RUST_THIRD_PARTY_LICENSES.json"'
    ) in text
    assert (
        'source_dependency_licenses="$SCRIPT_DIR/../Resources/'
        'RUST_THIRD_PARTY_LICENSES.json"'
    ) in text
    assert '[[ -f "$source_dependency_licenses" ]]' in text
    assert '[[ -f "$dependency_licenses" ]]' in text
    assert '[[ -f "$dependency_notice_tool" ]]' in text
    assert 'python3 "$dependency_notice_tool" validate' in text
    assert "--ecosystem rust" in text
    assert "--verify-sources" in text
    assert 'cmp -s "$source_dependency_licenses" "$dependency_licenses"' in text

    builder = PACKAGE_BUILDER.read_text()
    fetch = builder.index("cargo fetch")
    rustc = builder.index("cargo rustc")
    source_verification = builder.index("--verify-sources")
    assert fetch < rustc < source_verification

    fetch_command = builder[fetch:rustc]
    assert "--manifest-path Cargo.toml" in fetch_command
    assert "--locked" in fetch_command

    rustc_command = builder[rustc:source_verification]
    assert "--manifest-path Cargo.toml" in rustc_command
    assert "--package lattice-swift-bridge" in rustc_command
    assert "--lib" in rustc_command
    assert "--release" in rustc_command
    assert "--locked" in rustc_command
    assert "authoritative Rust dependency license sources failed verification" in builder

    fixture = PACKAGE_FIXTURE.read_text()
    assert 'export CARGO_HOME="$fixture_root/cargo-home"' in fixture


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
@pytest.mark.skipif(
    not VERIFY_REGENERATION,
    reason=(
        "source regeneration runs after Python sync and Cargo fetch in the "
        "supply-chain workflow"
    ),
)
def test_generation_is_byte_deterministic_and_cli_validation_passes(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
    tmp_path: Path,
):
    first = tmp_path / f"{ecosystem}-first.json"
    second = tmp_path / f"{ecosystem}-second.json"
    for output in (first, second):
        subprocess.run(
            [
                sys.executable,
                str(GENERATOR),
                "generate",
                "--ecosystem",
                ecosystem,
                "--output",
                str(output),
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )

    assert first.read_bytes() == second.read_bytes()
    generated = load_document(first)
    committed = load_document(notice_path)
    profiles_match = (
        generated["source_artifact_profile"]
        == committed["source_artifact_profile"]
    )
    if ecosystem == "rust" or profiles_match:
        assert first.read_bytes() == notice_path.read_bytes()

    for output in (first, second, notice_path):
        subprocess.run(
            [
                sys.executable,
                str(GENERATOR),
                "validate",
                str(output),
                "--ecosystem",
                ecosystem,
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )
    source_verified = [first, second]
    if ecosystem == "rust" or profiles_match:
        source_verified.append(notice_path)
    for output in source_verified:
        subprocess.run(
            [
                sys.executable,
                str(GENERATOR),
                "validate",
                str(output),
                "--ecosystem",
                ecosystem,
                "--verify-sources",
            ],
            cwd=ROOT,
            check=True,
            capture_output=True,
            text=True,
        )


def test_current_source_artifact_profiles_are_explicit_and_stable():
    assert source_artifact_profile("rust") == {
        "kind": "cargo-registry-archives"
    }
    python_profile = source_artifact_profile("python")
    assert set(python_profile) == {
        "implementation",
        "kind",
        "machine",
        "platform",
        "soabi",
        "system",
        "version",
    }
    assert python_profile["kind"] == "python-installed-artifacts"
    assert all(
        python_profile[key].strip()
        for key in (
            "implementation",
            "machine",
            "platform",
            "soabi",
            "system",
            "version",
        )
    )


@pytest.mark.parametrize(
    ("ecosystem", "notice_path"),
    (("python", PYTHON_NOTICES), ("rust", RUST_NOTICES)),
)
def test_validator_rejects_semantically_invalid_rebound_artifact_profile(
    ecosystem: str,
    notice_path: Path,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    tampered = deepcopy(document)
    if ecosystem == "python":
        tampered["source_artifact_profile"]["platform"] = "/tmp/forged"
    else:
        tampered["source_artifact_profile"]["machine"] = "forged"
    _rebind_document(tampered)

    with pytest.raises(ValueError, match="artifact profile"):
        validate_document(
            tampered,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_cli_validation_needs_no_python_or_cargo_source_cache(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
    tmp_path: Path,
):
    empty_cargo_home = tmp_path / "cargo-home"
    empty_cargo_home.mkdir()
    subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "validate",
            str(notice_path),
            "--ecosystem",
            ecosystem,
        ],
        cwd=ROOT,
        env={**os.environ, "CARGO_HOME": str(empty_cargo_home)},
        check=True,
        capture_output=True,
        text=True,
    )


def test_rust_source_verification_fails_closed_without_cargo_archives(
    tmp_path: Path,
):
    empty_cargo_home = tmp_path / "empty-cargo-home"
    empty_cargo_home.mkdir()
    result = subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "validate",
            str(RUST_NOTICES),
            "--ecosystem",
            "rust",
            "--verify-sources",
        ],
        cwd=ROOT,
        env={**os.environ, "CARGO_HOME": str(empty_cargo_home)},
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "cached Cargo archive is missing" in result.stderr


def test_supply_chain_workflow_runs_source_regeneration_after_cargo_fetch():
    workflow = SUPPLY_CHAIN_WORKFLOW.read_text(encoding="utf-8")
    metadata_step = workflow.index("- name: Export Rust metadata")
    fetch_step = workflow.index(
        "- name: Fetch complete locked Rust dependency source set"
    )
    regeneration_step = workflow.index(
        "- name: Generate and validate runner-profile dependency license inventories"
    )
    fetch_block = workflow[fetch_step:regeneration_step]
    assert metadata_step < fetch_step < regeneration_step
    assert "cargo fetch --manifest-path Cargo.toml --locked" in fetch_block
    assert "--target" not in fetch_block
    assert "uv sync --locked --all-packages --extra cad" in workflow
    assert "python-third-party-licenses-repeat.json" in workflow
    assert "rust-third-party-licenses-repeat.json" in workflow
    assert 'cmp -s "$python_inventory" "$python_repeat"' in workflow
    assert 'cmp -s "$rust_inventory" "$rust_repeat"' in workflow
    assert (
        'cmp -s "$rust_inventory" '
        "apps/macos/Resources/RUST_THIRD_PARTY_LICENSES.json"
    ) in workflow
    assert (
        '--artifact "$RUNNER_TEMP/python-third-party-licenses.json"'
        in workflow
    )
    assert (
        '--artifact "$RUNNER_TEMP/rust-third-party-licenses.json"'
        in workflow
    )


def test_supply_chain_workflow_authenticates_macos_python_reference_profile():
    workflow = SUPPLY_CHAIN_WORKFLOW.read_text(encoding="utf-8")
    job = workflow[workflow.index("verify-macos-python-license-inventory:") :]

    assert "runs-on: macos-26" in job
    assert "timeout-minutes: 20" in job
    assert "permissions:\n      contents: read" in job
    assert "persist-credentials: false" in job
    assert "UV_PYTHON: '3.12.12'" in job
    assert "uv sync --locked --all-packages --extra cad" in job
    assert 'os.environ.get("RUNNER_ARCH") == "ARM64"' in job
    assert '"platform": sysconfig.get_platform()' in job
    assert '"soabi": str(sysconfig.get_config_var("SOABI"))' in job
    assert "python-third-party-licenses-first.json" in job
    assert "python-third-party-licenses-second.json" in job
    assert (
        'cmp -s "$output" docs/legal/PYTHON_THIRD_PARTY_LICENSES.json'
        in job
    )
    assert 'cmp -s "$first" "$second"' in job


@pytest.mark.parametrize(
    ("ecosystem", "lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_stale_lock_binding(
    ecosystem: str,
    lock_path: Path,
    notice_path: Path,
    _expected_count: int,
    tmp_path: Path,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    stale_lock = tmp_path / document["lockfile"]["path"]
    stale_lock.parent.mkdir(parents=True, exist_ok=True)
    stale_lock.write_bytes(lock_path.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="lock"):
        validate_document(
            document,
            expected_ecosystem=ecosystem,
            repository_root=tmp_path,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_tampered_license_text(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    tampered = deepcopy(document)
    tampered["license_texts"][0]["text"] += "\ntampered"
    with pytest.raises(ValueError, match="license text|sha256|hash"):
        validate_document(
            tampered,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_duplicate_package(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    duplicated = deepcopy(document)
    duplicated["packages"].append(deepcopy(duplicated["packages"][0]))
    duplicated["package_count"] += 1
    with pytest.raises(ValueError, match="duplicate"):
        validate_document(
            duplicated,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_missing_license_text_reference(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    missing = deepcopy(document)
    missing["packages"][0]["license_text_sha256"] = ["0" * 64]
    with pytest.raises(ValueError, match="license text|reference|missing"):
        validate_document(
            missing,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_declared_license_tampering_after_document_rebind(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    tampered = deepcopy(document)
    package = tampered["packages"][0]
    package["declared_license"] = f"({package['declared_license']}) OR MIT"
    _rebind_document(tampered)

    with pytest.raises(ValueError, match="license evidence hash drift"):
        validate_document(
            tampered,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_metadata_digest_tampering_after_document_rebind(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    tampered = deepcopy(document)
    tampered["packages"][0]["metadata"]["sha256"] = "0" * 64
    _rebind_document(tampered)

    with pytest.raises(ValueError, match="license evidence hash drift"):
        validate_document(
            tampered,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_swapped_valid_license_text_reference(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    tampered = deepcopy(document)
    package = tampered["packages"][0]
    current = set(package["license_text_sha256"])
    replacement = next(
        entry["sha256"]
        for entry in tampered["license_texts"]
        if entry["sha256"] not in current
    )
    package["license_text_sha256"][0] = replacement
    package["license_text_sha256"].sort()
    _rebind_package_and_document(tampered, package)

    with pytest.raises(ValueError, match="evidence does not match"):
        validate_document(
            tampered,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


@pytest.mark.parametrize(
    ("ecosystem", "_lock_path", "notice_path", "_expected_count"),
    NOTICE_CASES,
)
def test_validator_rejects_cross_package_license_evidence_source(
    ecosystem: str,
    _lock_path: Path,
    notice_path: Path,
    _expected_count: int,
):
    document, _ = _loaded_notice(ecosystem, notice_path)
    tampered = deepcopy(document)
    prefix = "python-dist:" if ecosystem == "python" else "cargo-crate:"
    candidates = [
        (package, evidence)
        for package in tampered["packages"]
        for evidence in package["license_text_evidence"]
        if evidence["source"].startswith(prefix)
    ]
    target_package, target_evidence = candidates[0]
    _, donor_evidence = next(
        (package, evidence)
        for package, evidence in candidates[1:]
        if package["name"] != target_package["name"]
    )
    target_evidence["source"] = donor_evidence["source"]
    target_evidence["source_sha256"] = donor_evidence["source_sha256"]
    target_package["license_text_evidence"].sort(
        key=lambda evidence: (
            evidence["sha256"],
            evidence["source"],
            evidence["source_sha256"],
        )
    )
    _rebind_package_and_document(tampered, target_package)

    with pytest.raises(ValueError, match="evidence source mismatch"):
        validate_document(
            tampered,
            expected_ecosystem=ecosystem,
            repository_root=ROOT,
        )


def test_validator_rejects_canonical_spdx_evidence_outside_declared_license():
    document, _ = _loaded_notice("rust", RUST_NOTICES)
    tampered = deepcopy(document)
    package = next(
        package
        for package in tampered["packages"]
        if any(
            evidence["source"].startswith("canonical-license-text:")
            for evidence in package["license_text_evidence"]
        )
    )
    package["declared_license"] = "BSD-3-Clause"
    _rebind_package_and_document(tampered, package)

    with pytest.raises(ValueError, match="outside the declared license"):
        validate_document(
            tampered,
            expected_ecosystem="rust",
            repository_root=ROOT,
        )


def test_validator_rejects_rebound_fake_canonical_spdx_evidence():
    document, _ = _loaded_notice("rust", RUST_NOTICES)
    tampered = deepcopy(document)
    package = next(
        package
        for package in tampered["packages"]
        if any(
            evidence["source"].startswith("canonical-license-text:")
            for evidence in package["license_text_evidence"]
        )
    )
    evidence = next(
        evidence
        for evidence in package["license_text_evidence"]
        if evidence["source"].startswith("canonical-license-text:")
    )
    old_digest = evidence["sha256"]
    fake_text = "This is not the MIT license.\n"
    fake_digest = _sha256(fake_text.encode("utf-8"))
    tampered["license_texts"].append({"sha256": fake_digest, "text": fake_text})
    tampered["license_texts"].sort(key=lambda entry: entry["sha256"])
    package["license_text_sha256"] = [
        fake_digest if digest == old_digest else digest
        for digest in package["license_text_sha256"]
    ]
    package["license_text_sha256"].sort()
    evidence["sha256"] = fake_digest
    evidence["source"] = "canonical-license-text:MIT@asset-v1/fake"
    evidence["source_sha256"] = "0" * 64
    package["license_text_evidence"].sort(
        key=lambda item: (
            item["sha256"],
            item["source"],
            item["source_sha256"],
        )
    )
    _rebind_package_and_document(tampered, package)

    with pytest.raises(ValueError, match="does not match its asset"):
        validate_document(
            tampered,
            expected_ecosystem="rust",
            repository_root=ROOT,
        )


@pytest.mark.skipif(
    not VERIFY_REGENERATION,
    reason="source authentication requires fetched checksum-verified Cargo archives",
)
def test_source_verification_rejects_self_consistent_forged_rust_metadata_and_text(
    tmp_path: Path,
):
    document, _ = _loaded_notice("rust", RUST_NOTICES)
    forged = deepcopy(document)
    package = next(
        package
        for package in forged["packages"]
        if len(package["license_text_evidence"]) == 1
        and package["license_text_evidence"][0]["source"].startswith(
            f"cargo-crate:{package['name']}@{package['version']}/"
        )
    )
    evidence = package["license_text_evidence"][0]
    old_digest = evidence["sha256"]
    fake_text = "Forged but internally hash-consistent license terms.\n"
    fake_digest = _sha256(fake_text.encode("utf-8"))
    forged["license_texts"].append(
        {"sha256": fake_digest, "text": fake_text}
    )
    forged["license_texts"].sort(key=lambda entry: entry["sha256"])
    package["metadata"]["sha256"] = "1" * 64
    package["license_text_sha256"] = [
        fake_digest if digest == old_digest else digest
        for digest in package["license_text_sha256"]
    ]
    package["license_text_sha256"].sort()
    evidence["sha256"] = fake_digest
    evidence["source_sha256"] = "2" * 64
    _rebind_package_and_document(forged, package)

    validate_document(
        forged,
        expected_ecosystem="rust",
        repository_root=ROOT,
    )
    forged_path = tmp_path / "forged-rust-notices.json"
    forged_path.write_bytes(canonical_bytes(forged))
    subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "validate",
            str(forged_path),
            "--ecosystem",
            "rust",
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    verified = subprocess.run(
        [
            sys.executable,
            str(GENERATOR),
            "validate",
            str(forged_path),
            "--ecosystem",
            "rust",
            "--verify-sources",
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert verified.returncode != 0
    assert "source verification failed" in verified.stderr
