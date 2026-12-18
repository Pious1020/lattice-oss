from pathlib import Path
import re

import pytest

from scripts.ci.supply_chain.generate_sbom import document, validate
from scripts.ci.supply_chain.provenance import hashes, parse_toolchain


ROOT = Path(__file__).parents[2]
WORKFLOW = ROOT / ".github/workflows/supply-chain.yml"


def test_supply_chain_actions_are_immutable_and_upload_is_short_lived():
    text = WORKFLOW.read_text()
    refs = re.findall(r"uses:\s+[^@]+@([0-9a-f]+)", text)
    assert refs and all(len(ref) == 40 for ref in refs)
    assert "retention-days: 7" in text


def test_supply_chain_has_read_only_permissions_and_explicit_runtime_bounds():
    text = WORKFLOW.read_text()
    assert "permissions:\n  contents: read" in text
    assert re.search(r"timeout-minutes:\s+[1-9][0-9]*", text)
    assert "concurrency:" in text
    assert "runner.temp" not in text.split("    steps:", maxsplit=1)[0]
    assert 'echo "CARGO_TARGET_DIR=$RUNNER_TEMP/lattice-cargo" >> "$GITHUB_ENV"' in text


def test_supply_chain_uses_locked_sync_and_pinned_audit_tools():
    text = WORKFLOW.read_text()
    assert "uv sync --locked" in text
    assert "uv export --locked --extra cad --all-packages" in text
    assert "--no-hashes" not in text
    assert '--requirement "$RUNNER_TEMP/python-lock.txt"' in text
    assert "--disable-pip" in text
    assert "uv pip install" in text
    assert "--require-hashes" in text
    assert "uv-tool.lock" in text
    assert "pip-audit-tool.lock" in text
    assert "cut -d' ' -f1-2" in text
    assert "cargo install cargo-audit --version 0.22.2 --locked" in text
    assert "cargo-audit --version" in text
    assert "cargo audit --file Cargo.lock --json" in text
    assert "UV_PYTHON: '3.12.12'" in text
    assert "RUSTUP_TOOLCHAIN: '1.88.0'" in text
    assert "SOURCE_DATE_EPOCH: '0'" not in text
    assert "git show -s --format=%ct HEAD" in text
    assert 'uv python find "$UV_PYTHON"' in text
    assert '"$RUNNER_TEMP/audit/bin/python" -c' in text


def test_uv_bootstrap_has_a_fully_hashed_lock():
    source = ROOT / "scripts/ci/supply_chain/uv-tool.in"
    lock = ROOT / "scripts/ci/supply_chain/uv-tool.lock"
    assert source.read_text() == "uv==0.10.2\n"
    text = lock.read_text()
    assert "uv==0.10.2" in text
    assert "--hash=sha256:" in text
    assert "--require-hashes --requirement scripts/ci/supply_chain/uv-tool.lock" in WORKFLOW.read_text()


def test_python_audit_tool_has_a_fully_hashed_transitive_lock():
    source = ROOT / "scripts/ci/supply_chain/pip-audit-tool.in"
    lock = ROOT / "scripts/ci/supply_chain/pip-audit-tool.lock"
    assert source.read_text() == "pip-audit==2.9.0\n"
    text = lock.read_text()
    assert "pip-audit==2.9.0" in text
    requirements = [
        line
        for line in text.splitlines()
        if line and not line[0].isspace() and not line.startswith("#")
    ]
    assert len(requirements) > 1
    assert all("==" in line and line.endswith("\\") for line in requirements)
    assert text.count("--hash=sha256:") >= len(requirements)


def test_python_build_backend_has_a_fully_hashed_audited_closure():
    source = ROOT / "scripts/ci/supply_chain/python-build-tool.in"
    lock = ROOT / "scripts/ci/supply_chain/python-build-tool.lock"
    assert source.read_text() == "hatchling==1.31.0\n"
    text = lock.read_text()
    assert "hatchling==1.31.0" in text
    assert "--hash=sha256:" in text
    workflow = WORKFLOW.read_text()
    assert "UV_BUILD_CONSTRAINT: scripts/ci/supply_chain/python-build-tool.lock" in workflow
    assert 'id: python_build_audit' in workflow
    assert 'steps.python_build_audit.outcome' in workflow
    assert "python-build.spdx.json" in workflow
    assert "--lockfile scripts/ci/supply_chain/python-build-tool.lock" in workflow


def test_rust_sbom_covers_the_full_locked_metadata_graph():
    text = WORKFLOW.read_text()
    assert "cargo metadata --locked --format-version 1 >" in text
    assert "cargo metadata --locked --format-version 1 --no-deps" not in text


def test_spdx_generator_has_unique_ids_relationships_and_registry_dependencies(tmp_path):
    lock = tmp_path / "uv.lock"
    lock.write_text(
        'version = 1\n[[package]]\nname = "known-registry-dependency"\nversion = "1.2.3"\n'
    )
    result = document("python", lock)
    validate(result)
    assert result["spdxVersion"] == "SPDX-2.3"
    assert result["SPDXID"] == "SPDXRef-DOCUMENT"
    assert result["creationInfo"]["created"].endswith("Z")
    assert result["creationInfo"]["creators"]
    assert result["documentDescribes"]
    assert all(item["relationshipType"] == "DESCRIBES" for item in result["relationships"])
    assert not any(item["relationshipType"] == "DEPENDS_ON" for item in result["relationships"])
    assert any(p["name"] == "known-registry-dependency" for p in result["packages"])
    assert all(r["relatedSpdxElement"].startswith("SPDXRef-") for r in result["relationships"])


def test_python_spdx_binds_registry_source_hashes_and_dependency_edges(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    alpha_hash = "a" * 64
    beta_hash = "b" * 64
    lock = tmp_path / "uv.lock"
    lock.write_text(
        "version = 1\n"
        "[[package]]\n"
        'name = "alpha"\n'
        'version = "1.0.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        'dependencies = [{ name = "beta" }]\n'
        'sdist = { url = "https://files.pythonhosted.org/alpha.tar.gz", '
        f'hash = "sha256:{alpha_hash}" }}\n'
        "[[package]]\n"
        'name = "beta"\n'
        'version = "2.0.0"\n'
        'source = { registry = "https://pypi.org/simple" }\n'
        'sdist = { url = "https://files.pythonhosted.org/beta.tar.gz", '
        f'hash = "sha256:{beta_hash}" }}\n'
    )

    result = document("python", lock)
    validate(result)

    packages = {item["name"]: item for item in result["packages"]}
    assert packages["alpha"]["downloadLocation"].endswith("alpha.tar.gz")
    assert packages["alpha"]["checksums"] == [
        {"algorithm": "SHA256", "checksumValue": alpha_hash}
    ]
    assert packages["alpha"]["externalRefs"][0]["referenceLocator"] == (
        "pkg:pypi/alpha@1.0.0"
    )
    assert {
        (
            relation["spdxElementId"],
            relation["relatedSpdxElement"],
        )
        for relation in result["relationships"]
        if relation["relationshipType"] == "DEPENDS_ON"
    } == {(packages["alpha"]["SPDXID"], packages["beta"]["SPDXID"])}


def test_spdx_generator_reads_hash_locked_requirement_closures(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    lock = tmp_path / "build-tool.lock"
    lock.write_text(
        "# generated\n"
        "hatchling==1.31.0 \\\n"
        "    --hash=sha256:" + "a" * 64 + "\n"
        "packaging==26.2 \\\n"
        "    --hash=sha256:" + "b" * 64 + "\n"
    )
    result = document("python-build", lock)
    validate(result)
    assert [(item["name"], item["versionInfo"]) for item in result["packages"]] == [
        ("hatchling", "1.31.0"),
        ("packaging", "26.2"),
    ]
    assert all("Locked distribution checksums" in item["comment"] for item in result["packages"])


def test_rust_spdx_records_exact_metadata_dependency_edges(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    metadata = tmp_path / "metadata.json"
    root_id = "path+file:///checkout#app@0.1.0"
    serde_id = "registry+https://github.com/rust-lang/crates.io-index#serde@1.0.0"
    metadata.write_text(
        __import__("json").dumps(
            {
                "packages": [
                    {"id": root_id, "name": "app", "version": "0.1.0", "source": None},
                    {
                        "id": serde_id,
                        "name": "serde",
                        "version": "1.0.0",
                        "source": "registry+https://github.com/rust-lang/crates.io-index",
                    },
                ],
                "resolve": {
                    "nodes": [
                        {"id": root_id, "dependencies": [serde_id]},
                        {"id": serde_id, "dependencies": []},
                    ]
                },
            }
        )
    )

    result = document("rust", metadata)
    validate(result)
    packages = {item["name"]: item for item in result["packages"]}
    dependencies = [
        item for item in result["relationships"] if item["relationshipType"] == "DEPENDS_ON"
    ]
    assert dependencies == [
        {
            "spdxElementId": packages["app"]["SPDXID"],
            "relationshipType": "DEPENDS_ON",
            "relatedSpdxElement": packages["serde"]["SPDXID"],
        }
    ]
    assert packages["serde"]["downloadLocation"].startswith("https://")
    assert packages["serde"]["externalRefs"][0]["referenceLocator"] == (
        "pkg:cargo/serde@1.0.0"
    )


def test_rust_spdx_is_independent_of_checkout_specific_metadata_paths(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(
        '{"packages":[{"name":"serde","version":"1.0.0","manifest_path":"/one/Cargo.toml"}]}'
    )
    second.write_text(
        '{"packages":[{"name":"serde","version":"1.0.0","manifest_path":"/two/Cargo.toml"}]}'
    )
    assert document("rust", first) == document("rust", second)


def test_rust_spdx_is_independent_of_workspace_package_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    first = tmp_path / "first.json"
    second = tmp_path / "second.json"
    first.write_text(
        '{"packages":[{"id":"path+file:///one#app@0.1.0","name":"app",'
        '"version":"0.1.0","source":null}],"resolve":{"nodes":[]}}'
    )
    second.write_text(
        '{"packages":[{"id":"path+file:///two#app@0.1.0","name":"app",'
        '"version":"0.1.0","source":null}],"resolve":{"nodes":[]}}'
    )
    assert document("rust", first) == document("rust", second)


def test_spdx_namespace_changes_when_the_document_creation_epoch_changes(tmp_path, monkeypatch):
    lock = tmp_path / "uv.lock"
    lock.write_text('version = 1\n[[package]]\nname = "dependency"\nversion = "1"\n')
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    first = document("python", lock)
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "1")
    second = document("python", lock)
    assert first["documentNamespace"] != second["documentNamespace"]


def test_spdx_validation_rejects_missing_mandatory_fields(tmp_path, monkeypatch):
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    lock = tmp_path / "uv.lock"
    lock.write_text('version = 1\n[[package]]\nname = "dependency"\nversion = "1"\n')
    result = document("python", lock)
    del result["creationInfo"]["created"]
    with pytest.raises(ValueError, match="creation"):
        validate(result)


def test_provenance_collects_real_toolchain_versions():
    text = (ROOT / "scripts/ci/supply_chain/provenance.py").read_text()
    assert "version(sys.executable)" in text
    assert 'version("uv")' in text
    assert 'version("rustc")' in text
    assert 'version("cargo")' in text
    assert '"GITHUB_REPOSITORY"' in text
    assert '"GITHUB_RUN_ATTEMPT"' in text


def test_provenance_hashing_fails_closed_on_missing_input(tmp_path):
    with pytest.raises(FileNotFoundError):
        hashes([tmp_path / "missing.sbom"])


def test_provenance_toolchain_values_are_explicit_and_unique():
    assert parse_toolchain(["node=v24.5.0"]) == {"node": "v24.5.0"}
    with pytest.raises(ValueError, match="invalid toolchain"):
        parse_toolchain(["node=v24.5.0", "node=v24.5.1"])


def test_provider_secrets_are_not_present_and_javascript_is_lockfile_gated():
    text = WORKFLOW.read_text()
    assert "ZAI_API_KEY" not in text
    assert "ANTHROPIC_API_KEY" not in text
    assert "OPENAI_API_KEY" not in text
    assert "No committed JavaScript lockfile" in text
    assert "npm audit" in text
    assert "actions/setup-node@49933ea5288caeca8642d1e84afbd3f7d6820020" in text
    assert "node-version: 24.5.0" in text
    assert "Unsupported committed JavaScript lockfile" in text
    assert "steps.javascript-locks.outputs.npm == 'true'" in text
    assert "hashFiles(" not in text
    assert 'lockfile_args+=(--lockfile "$js_lock")' in text
    assert "pip-audit.json" in text
    assert "cargo-audit.json" in text
    assert "javascript-audits.list" in text
    assert "continue-on-error: true" in text
    assert "Enforce vulnerability audit results after evidence upload" in text


def test_provenance_explicitly_avoids_unearned_slsa_claims():
    text = (ROOT / "scripts/ci/supply_chain/provenance.py").read_text()
    assert "SLSA level not claimed" in text
    for field in (
        "commit",
        "runner",
        "toolchain",
        "commands",
        "lockfiles",
        "artifacts",
        "sboms",
        "auditReports",
    ):
        assert f'"{field}"' in text


def test_sbom_generator_is_deterministic_and_spdx_based():
    text = (ROOT / "scripts/ci/supply_chain/generate_sbom.py").read_text()
    assert "SPDX-2.3" in text
    assert "sorted" in text
    assert '"relationships"' in text
