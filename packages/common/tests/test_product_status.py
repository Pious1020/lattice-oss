from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[3]
TOOL_PATH = ROOT / "docs/status/status_tool.py"
STATUS_PATH = ROOT / "docs/status/product-status.v1.json"
HISTORICAL_PATH = ROOT / "docs/evidence/historical/task10-20260715.v1.json"
DOWNSTREAM_SCHEMA_PATH = ROOT / "docs/evidence/schemas/downstream-evidence.v1.schema.json"


def _load_tool():
    spec = importlib.util.spec_from_file_location("lattice_status_tool", TOOL_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def test_status_and_generated_proof_are_current_and_deterministic():
    tool = _load_tool()
    first = tool.check_repository(ROOT)
    status = tool.load_json(STATUS_PATH)
    historical = tool.validate_status(status, repo=ROOT, verify_git=True)
    assert status["status_anchor"]["runtime_pathspecs"] == [
        ".github/workflows/native.yml",
        ".github/workflows/windows-desktop.yml",
        "apps/api",
        "apps/macos",
        "apps/signup",
        "apps/web",
        "apps/windows",
        "contracts",
        "crates",
        "docs/status/status_tool.py",
        "examples",
        "packages",
        "pyproject.toml",
        "scripts",
        "tests/ci_contracts/test_native_ci.py",
        "uv.lock",
    ]
    for evaluation in status["deterministic_evaluations"]:
        disposition = evaluation.get("refresh_disposition")
        if disposition is None:
            assert (
                evaluation["runtime_inventory_sha256"]
                == status["status_anchor"]["runtime_inventory_sha256"]
            )
            assert evaluation["source_commit"] == status["status_anchor"]["product_commit"]
        else:
            assert disposition["status"] == "not_attempted"
            assert disposition["target_product_commit"] == status["status_anchor"]["product_commit"]
    second = tool.render_report(status, historical)
    assert first == second
    assert tool.sha256_bytes(first.encode()) == tool.sha256_bytes(second.encode())


def test_current_proof_rejects_another_commit():
    tool = _load_tool()
    status = tool.load_json(STATUS_PATH)
    report = (ROOT / "PROOF_REPORT.md").read_text(encoding="utf-8")
    wrong = "0" * 40
    mutated = report.replace(status["status_anchor"]["product_commit"], wrong, 1)
    with pytest.raises(tool.StatusError, match="another commit"):
        tool.validate_report_text(mutated, status["status_anchor"]["product_commit"])


def test_status_refresh_is_read_only_and_deterministic():
    tool = _load_tool()
    status = tool.load_json(STATUS_PATH)
    before = STATUS_PATH.read_bytes()
    first = tool.refresh_status(status, ROOT)
    second = tool.refresh_status(status, ROOT)
    assert tool.canonical_json(first) == tool.canonical_json(second)
    assert STATUS_PATH.read_bytes() == before


def test_refresh_cannot_restamp_stored_pass_as_current(tmp_path: Path):
    tool = _load_tool()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "status-test@invalid.example")
    _git(tmp_path, "config", "user.name", "Status Test")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    measured_input = runtime / "measured.txt"
    measured_input.write_text("measured at commit one\n", encoding="utf-8")
    product = runtime / "product.txt"
    product.write_text("product version one\n", encoding="utf-8")
    _git(tmp_path, "add", "runtime/measured.txt", "runtime/product.txt")
    _git(tmp_path, "commit", "-q", "-m", "evaluated product")
    evaluated_commit = _git(tmp_path, "rev-parse", "HEAD")
    runtime_records, evaluated_inventory = tool.runtime_inventory(
        tmp_path,
        evaluated_commit,
        ["runtime"],
    )
    inputs = [record for record in runtime_records if record["path"] == "runtime/measured.txt"]
    result = {
        "commands": [{"command": "verify-product", "outcome": "pass"}],
        "status": "pass",
    }
    evaluation = {
        "id": "fixture-evaluation",
        "inputs": inputs,
        "input_set_sha256": tool.sha256_json(inputs),
        "name": "Fixture evaluation",
        "result": result,
        "result_sha256": tool.sha256_json(result),
        "runtime_inventory_sha256": evaluated_inventory,
        "source_commit": evaluated_commit,
    }
    status = {
        "status_anchor": {
            "product_commit": evaluated_commit,
            "runtime_inventory_sha256": evaluated_inventory,
            "runtime_pathspecs": ["runtime"],
        },
        "deterministic_evaluations": [evaluation],
        "historical_live_evidence": [],
    }

    product.write_text("product version two without rerunning evaluation\n", encoding="utf-8")
    _git(tmp_path, "add", "runtime/product.txt")
    _git(tmp_path, "commit", "-q", "-m", "new product without evaluation")
    target_commit = _git(tmp_path, "rev-parse", "HEAD")

    refreshed = tool.refresh_status(status, tmp_path)
    refreshed_evaluation = refreshed["deterministic_evaluations"][0]

    assert refreshed["status_anchor"]["product_commit"] == target_commit
    assert refreshed_evaluation["source_commit"] == evaluated_commit
    assert refreshed_evaluation["runtime_inventory_sha256"] == evaluated_inventory
    assert refreshed_evaluation["inputs"] == evaluation["inputs"]
    assert refreshed_evaluation["result"] == evaluation["result"]
    assert refreshed_evaluation["result_sha256"] == evaluation["result_sha256"]
    assert refreshed_evaluation["refresh_disposition"] == {
        "reason": (
            "status refresh did not rerun this evaluation or import a fresh "
            "execution receipt; the stored result remains historical"
        ),
        "status": "not_attempted",
        "target_product_commit": target_commit,
    }
    tool._validate_evaluation(refreshed, refreshed_evaluation, tmp_path)

    refreshed_again = tool.refresh_status(refreshed, tmp_path)
    assert (
        refreshed_again["deterministic_evaluations"][0]["refresh_disposition"]
        == refreshed_evaluation["refresh_disposition"]
    )

    identity_restamped = json.loads(json.dumps(refreshed))
    restamped_evaluation = identity_restamped["deterministic_evaluations"][0]
    restamped_evaluation["source_commit"] = target_commit
    restamped_evaluation["runtime_inventory_sha256"] = identity_restamped["status_anchor"][
        "runtime_inventory_sha256"
    ]
    refreshed_restamped = tool.refresh_status(identity_restamped, tmp_path)
    still_stale = refreshed_restamped["deterministic_evaluations"][0]
    assert still_stale["refresh_disposition"]["status"] == "not_attempted"
    tool._validate_evaluation(refreshed_restamped, still_stale, tmp_path)

    unstated_stale = dict(refreshed_evaluation)
    unstated_stale.pop("refresh_disposition")
    with pytest.raises(tool.StatusError, match="explicitly not_attempted"):
        tool._validate_evaluation(refreshed, unstated_stale, tmp_path)


def test_report_never_presents_a_stale_pass_as_current():
    tool = _load_tool()
    status = tool.load_json(STATUS_PATH)
    evaluation = status["deterministic_evaluations"][0]
    evaluation["refresh_disposition"] = {
        "reason": "fixture did not rerun the stored result",
        "status": "not_attempted",
        "target_product_commit": status["status_anchor"]["product_commit"],
    }
    historical = {
        reference["id"]: tool.load_json(ROOT / reference["path"])
        for reference in status["historical_live_evidence"]
    }

    report = tool.render_report(status, historical)
    start = report.index(f"### {evaluation['name']}")
    end = report.find("\n### ", start + 4)
    section = report[start:] if end < 0 else report[start:end]

    assert "Current result: **NOT_ATTEMPTED**" in section
    assert "Historical stored result at its source commit: **PASS**" in section
    assert "Current result: **PASS**" not in section


def test_anchor_allows_docs_descendants_but_rejects_runtime_drift(tmp_path: Path):
    tool = _load_tool()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "status-test@invalid.example")
    _git(tmp_path, "config", "user.name", "Status Test")
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    runtime = runtime_dir / "state.txt"
    docs = tmp_path / "docs.md"
    runtime.write_text("v1\n", encoding="utf-8")
    docs.write_text("docs v1\n", encoding="utf-8")
    _git(tmp_path, "add", "runtime/state.txt", "docs.md")
    _git(tmp_path, "commit", "-q", "-m", "anchor")
    anchor = _git(tmp_path, "rev-parse", "HEAD")
    records, digest = tool.runtime_inventory(tmp_path, anchor, ["runtime"])
    assert records == [{"path": "runtime/state.txt", "sha256": tool.sha256_bytes(b"v1\n")}]
    assert digest == tool.sha256_json(records)

    docs.write_text("docs v2\n", encoding="utf-8")
    _git(tmp_path, "add", "docs.md")
    _git(tmp_path, "commit", "-q", "-m", "docs")
    tool.verify_anchor(tmp_path, anchor, ["runtime"])

    docs.write_text("docs working-tree change\n", encoding="utf-8")
    tool.verify_anchor(tmp_path, anchor, ["runtime"])

    runtime.write_text("unstaged runtime drift\n", encoding="utf-8")
    with pytest.raises(tool.StatusError, match="staged, unstaged, or untracked"):
        tool.verify_anchor(tmp_path, anchor, ["runtime"])
    _git(tmp_path, "restore", "runtime/state.txt")

    runtime.write_text("staged runtime drift\n", encoding="utf-8")
    _git(tmp_path, "add", "runtime/state.txt")
    with pytest.raises(tool.StatusError, match="staged, unstaged, or untracked"):
        tool.verify_anchor(tmp_path, anchor, ["runtime"])
    _git(tmp_path, "restore", "--staged", "runtime/state.txt")
    _git(tmp_path, "restore", "runtime/state.txt")

    untracked = runtime_dir / "untracked.txt"
    untracked.write_text("untracked runtime drift\n", encoding="utf-8")
    with pytest.raises(tool.StatusError, match="staged, unstaged, or untracked"):
        tool.verify_anchor(tmp_path, anchor, ["runtime"])
    untracked.unlink()

    runtime.write_text("v2\n", encoding="utf-8")
    _git(tmp_path, "add", "runtime/state.txt")
    _git(tmp_path, "commit", "-q", "-m", "runtime drift")
    with pytest.raises(tool.StatusError, match="runtime paths changed"):
        tool.verify_anchor(tmp_path, anchor, ["runtime"])


def test_anchor_allows_only_byte_exact_attribute_normalization_drift(tmp_path: Path):
    tool = _load_tool()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "status-test@invalid.example")
    _git(tmp_path, "config", "user.name", "Status Test")
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    runtime = runtime_dir / "legacy.txt"
    runtime.write_bytes(b"legacy\r\n")
    _git(tmp_path, "add", "runtime/legacy.txt")
    _git(tmp_path, "commit", "-q", "-m", "legacy bytes")
    attributes = tmp_path / ".gitattributes"
    attributes.write_text("runtime/legacy.txt text eol=lf\n", encoding="utf-8")
    _git(tmp_path, "add", ".gitattributes")
    _git(tmp_path, "commit", "-q", "-m", "add normalization rule")
    anchor = _git(tmp_path, "rev-parse", "HEAD")

    assert runtime.read_bytes() == b"legacy\r\n"
    assert _git(tmp_path, "status", "--porcelain=v1", "--", "runtime")
    tool.verify_anchor(tmp_path, anchor, ["runtime"])

    runtime.write_bytes(b"changed\r\n")
    with pytest.raises(tool.StatusError, match="staged, unstaged, or untracked"):
        tool.verify_anchor(tmp_path, anchor, ["runtime"])


def test_anchor_rejects_raw_drift_even_if_git_status_is_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    tool = _load_tool()
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "status-test@invalid.example")
    _git(tmp_path, "config", "user.name", "Status Test")
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir()
    runtime = runtime_dir / "normalized.txt"
    attributes = tmp_path / ".gitattributes"
    attributes.write_text("runtime/normalized.txt text eol=lf\n", encoding="utf-8")
    runtime.write_bytes(b"canonical\n")
    _git(tmp_path, "add", ".gitattributes", "runtime/normalized.txt")
    _git(tmp_path, "commit", "-q", "-m", "canonical runtime")
    anchor = _git(tmp_path, "rev-parse", "HEAD")

    runtime.write_bytes(b"canonical\r\n")
    original_git = tool._git

    def clean_status(repo: Path, *args: str, **kwargs):
        if args and args[0] == "status":
            return subprocess.CompletedProcess(args=args, returncode=0, stdout=b"", stderr=b"")
        return original_git(repo, *args, **kwargs)

    monkeypatch.setattr(tool, "_git", clean_status)
    with pytest.raises(tool.StatusError, match="differ byte-for-byte"):
        tool.verify_anchor(tmp_path, anchor, ["runtime"])


def test_historical_results_stay_dated_and_separate():
    status = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    historical = json.loads(HISTORICAL_PATH.read_text(encoding="utf-8"))
    assert status["current_live_evidence"]["records"] == []
    assert historical["source_commit"] == "ebdb6f893299d53c9065abd0e6783366929a76ba"
    single_part, anything = historical["scopes"]
    assert single_part["pass_fraction"] == {"numerator": 22, "denominator": 50, "percent": 44.0}
    assert anything["mechanical_success"] == 1
    assert anything["request_count"] == 10
    assert anything["successful_tier"] == "mockup"
    assert historical["source_record"]["record_commit"] == (
        "de24e2428a46ee6ea952748db2b02cc3adc87d14"
    )
    assert "runs/index.json" not in STATUS_PATH.read_text(encoding="utf-8")


def test_downstream_schema_binds_every_record_to_generation_and_artifact_hashes():
    schema = json.loads(DOWNSTREAM_SCHEMA_PATH.read_text(encoding="utf-8"))
    expected = {
        "print_manufacturing_trial",
        "cmm_inspection",
        "supplier_acceptance",
        "downstream_cad_review",
        "load_test",
        "manufacturing_approval",
    }
    assert set(schema["properties"]["evidence_type"]["enum"]) == expected
    assert set(schema["properties"]["generation_binding"]["required"]) >= {
        "generation_id",
        "source_commit",
        "canonical_input_sha256",
    }
    assert set(schema["properties"]["artifact_bindings"]["items"]["required"]) >= {
        "name",
        "bytes",
        "sha256",
    }
    assert schema["allOf"][0]["then"]["required"] == ["approval"]
