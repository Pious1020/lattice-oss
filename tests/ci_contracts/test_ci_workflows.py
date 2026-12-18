from __future__ import annotations

import importlib.util
import ast
from pathlib import Path
import re

import pytest


ROOT = Path(__file__).parents[2]
WORKFLOWS = ROOT / ".github/workflows"


def _load_lane_module():
    path = ROOT / "scripts/ci/python_test_lanes.py"
    spec = importlib.util.spec_from_file_location("python_test_lanes", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_all_workflow_actions_are_immutable_and_checkout_is_noncredentialed():
    for workflow in WORKFLOWS.glob("*.yml"):
        text = workflow.read_text()
        refs = re.findall(r"uses:\s*[^@\s]+@([^\s#]+)", text)
        assert all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in refs), workflow
        if "actions/checkout@" in text:
            assert text.count("persist-credentials: false") == text.count("actions/checkout@"), (
                workflow
            )


def test_workflows_have_permissions_concurrency_runners_and_timeouts():
    for workflow in WORKFLOWS.glob("*.yml"):
        text = workflow.read_text()
        assert re.search(r"^permissions:", text, re.MULTILINE), workflow
        assert re.search(r"^concurrency:", text, re.MULTILINE), workflow
        job_count = len(re.findall(r"^    runs-on:", text, re.MULTILINE))
        assert job_count > 0, workflow
        assert text.count("timeout-minutes:") == job_count, workflow


def test_every_workflow_uv_sync_is_locked():
    for workflow in WORKFLOWS.glob("*.yml"):
        for line in workflow.read_text().splitlines():
            if "uv sync" in line:
                assert "--locked" in line, (workflow, line)


def test_push_and_pull_request_events_do_not_duplicate_feature_branch_runs():
    for name in ("ci.yml", "native.yml", "supply-chain.yml"):
        text = (WORKFLOWS / name).read_text()
        assert "push:\n    branches: [main]" in text
        assert "pull_request:" in text


def test_provider_secrets_are_absent_from_build_and_test_workflows():
    for name in ("ci.yml", "native.yml", "supply-chain.yml"):
        text = (WORKFLOWS / name).read_text()
        assert "${{ secrets." not in text
        for key in ("ZAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            assert key not in text




def test_python_workflow_has_required_nonduplicative_lanes():
    text = (WORKFLOWS / "ci.yml").read_text()
    expected_jobs = {
        "fast-python-schema",
        "api-recovery-security-api-a",
        "api-recovery-security-api-b",
        "api-recovery-security-orchestration-a",
        "api-recovery-security-orchestration-b",
        "api-recovery-security-orchestration-c",
        "deterministic-release",
        "cadquery-opencascade",
        "linux-containment",
        "darwin-containment",
    }
    for job in expected_jobs:
        assert re.search(rf"^  {job}:$", text, re.MULTILINE)
    invocations = re.findall(r"python_test_lanes\.py run ([a-z-]+)(?: --platform ([a-z]+))?", text)
    assert invocations.count(("fast", "")) == 1
    for lane in (
        "api-security-api-a",
        "api-security-api-b",
        "api-security-orchestration-a",
        "api-security-orchestration-b",
        "api-security-orchestration-c",
    ):
        assert invocations.count((lane, "")) == 1
    assert invocations.count(("deterministic-release", "")) == 1
    assert invocations.count(("cad-integration", "")) == 1
    assert invocations.count(("containment", "linux")) == 1
    assert invocations.count(("containment", "darwin")) == 1
    assert "uv run pytest -q" not in text


def test_tracked_pytests_form_one_logical_partition():
    lanes = _load_lane_module()
    files = lanes.tracked_test_files()
    lanes.validate_partition(files)
    assigned = {path: lane for lane in lanes.LANES for path in lanes.lane_files(lane, files=files)}
    assert len(assigned) == len(files)
    previous_api_security = {
        path
        for path in files
        if path.parts[:2] == ("apps", "api")
        or (
            len(path.parts) > 1
            and path.parts[0] == "packages"
            and path.parts[1] in lanes.API_SECURITY_PACKAGES
        )
    }
    split_api_security = set().union(
        *(
            set(lanes.lane_files(lane, files=files))
            for lane in lanes.LANES
            if lane.startswith("api-security-")
        )
    )
    assert split_api_security == previous_api_security
    for lane in lanes.LANES:
        if lane.startswith("api-security-"):
            basenames = [path.name for path in lanes.lane_files(lane, files=files)]
            assert len(basenames) == len(set(basenames))
    assert lanes.DARWIN_CONTAINMENT_FILES <= set(lanes.lane_files("containment"))
    assert set(lanes.lane_files("containment", platform="darwin")) <= set(
        lanes.lane_files("containment")
    )
    assert lanes.PurePosixPath("packages/cad-runner/tests/test_source_policy.py") not in set(
        lanes.lane_files("containment", platform="darwin")
    )
    source = (ROOT / "scripts/ci/python_test_lanes.py").read_text()
    assert '"not darwin"' in source
    assert '"darwin"' in source


def test_api_lane_partition_rejects_duplicate_pytest_basenames():
    lanes = _load_lane_module()
    files = (
        *lanes.tracked_test_files(),
        lanes.PurePosixPath("apps/api/tests/collision-a/test_collision.py"),
        lanes.PurePosixPath("apps/api/tests/collision-b/test_collision.py"),
    )
    with pytest.raises(RuntimeError, match="duplicate pytest basenames"):
        lanes.validate_partition(files)


def test_darwin_named_containment_cases_live_only_in_the_platform_split_file():
    lanes = _load_lane_module()
    for path in lanes.CONTAINMENT_FILES:
        tree = ast.parse((ROOT / path).read_text())
        darwin_tests = {
            node.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
            and "darwin" in node.name.lower()
        }
        if darwin_tests:
            assert path in lanes.DARWIN_CONTAINMENT_FILES, (path, sorted(darwin_tests))


def test_new_cad_and_runtime_packages_are_in_semantic_lanes():
    lanes = _load_lane_module()
    for package in (
        "advanced-cad",
        "cad-feature-tools",
        "engineering-workspaces",
        "geometry-evidence",
    ):
        assert package in lanes.CAD_PACKAGES
    for package in ("research-tools", "tool-runtime"):
        assert package in lanes.API_SECURITY_PACKAGES
    assert (
        'path.name.endswith("_test.py")' in (ROOT / "scripts/ci/python_test_lanes.py").read_text()
    )
