from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from urllib.parse import unquote


ROOT = Path(__file__).resolve().parents[3]
STATUS_PATH = ROOT / "docs/status/product-status.v1.json"
PRIMARY_DOCS = [
    ROOT / "README.md",
    ROOT / "PROOF_REPORT.md",
    ROOT / ".env.example",
    ROOT / "docs/api.md",
    ROOT / "docs/security.md",
    ROOT / "docs/RUNBOOK.md",
    ROOT / "docs/demo.md",
    ROOT / "docs/troubleshooting.md",
    ROOT / "apps/web/README.md",
    ROOT / "apps/signup/README.md",
]
HANDOFF_PATH = ROOT / "docs/handoffs/GOAL_04_PRODUCT_WEB.md"
MARKDOWN_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
ROUTE_RE = re.compile(r'^@app\.(get|post|put|patch|delete)\("([^"]+)"', re.MULTILINE)
ASSISTANT_ROUTE_RE = re.compile(
    r'^\s*@self\.router\.(get|post|put|patch|delete)\(\s*"([^"]+)"',
    re.MULTILINE,
)
DEEP_RESEARCH_ROUTE_RE = ASSISTANT_ROUTE_RE
HISTORY_ROUTE_RE = re.compile(
    r'^\s*@router\.(get|post|put|patch|delete)\(\s*"([^"]+)"',
    re.MULTILINE,
)
HISTORY_SOURCE_PATHS = (
    "apps/api/api/history.py",
    "apps/api/api/history_remote.py",
)
SETTING_RE = re.compile(
    r"\b(?:ZAI_[A-Z0-9_]+|CEREBRAS_[A-Z0-9_]+|LATTICE_[A-Z0-9_]+|"
    r"AUTOFILL_PDF_(?:CPU|TIMEOUT)_SECONDS|DEFAULT_TIMEOUT_S)\b"
)
CONFIG_SOURCE_PATHS = (
    "apps/api/api/config.py",
    "apps/api/api/deep_research_backend.py",
    "apps/api/api/goal3_services.py",
    "apps/api/api/main.py",
    "packages/agent-orchestrator/agent_orchestrator/contextfish_shadow.py",
    "packages/agent-orchestrator/agent_orchestrator/deep_research/production.py",
    "packages/agent-orchestrator/agent_orchestrator/production.py",
    "packages/cad-runner/cad_runner/containment.py",
    "packages/cad-runner/cad_runner/runner.py",
    "packages/common/common/settings.py",
    "packages/model-router/model_router/clients/zai_client.py",
    "packages/model-router/model_router/governance.py",
    "packages/model-router/model_router/router.py",
    "packages/recipe-library/recipe_library/learning.py",
)
RISKY_CLAIM_RE = re.compile(
    r"\b(arbitrary[ -]CAD|manufacturer[ -]ready|manufacturing[ -]ready|production[ -]ready|"
    r"release[ -]ready|certified|physically validated|proven design|validated design|guaranteed)\b",
    re.IGNORECASE,
)
NEGATION_RE = re.compile(r"\b(no|not|never|without|unavailable|unsupported|does not|cannot)\b", re.IGNORECASE)
PERSONAL_PATH_RE = re.compile(
    "(?:"
    + re.escape("/" + "Users/")
    + "|/"
    + r"home/[^/<\s]+/"
    + "|"
    + r"[A-Za-z]:\\U"
    + r"sers\\)"
)


def _owned_text_paths() -> list[Path]:
    paths = list(PRIMARY_DOCS)
    if HANDOFF_PATH.exists():
        paths.append(HANDOFF_PATH)
    for directory in (ROOT / "docs/status", ROOT / "docs/evidence"):
        paths.extend(path for path in directory.rglob("*") if path.suffix in {".md", ".json"})
    return sorted(set(paths))


def _load_status_tool():
    path = ROOT / "docs/status/status_tool.py"
    spec = importlib.util.spec_from_file_location("lattice_status_tool_hygiene", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_owned_docs_have_no_personal_absolute_paths_or_percentage_headlines():
    for path in _owned_text_paths():
        text = path.read_text(encoding="utf-8")
        assert not PERSONAL_PATH_RE.search(text), path
        assert not re.search(r"^#{1,6}\s+.*\d+(?:\.\d+)?%", text, re.MULTILINE), path


def test_owned_docs_do_not_make_unsupported_release_claims():
    failures = []
    for path in _owned_text_paths():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if RISKY_CLAIM_RE.search(line) and not NEGATION_RE.search(line):
                failures.append(f"{path.relative_to(ROOT)}:{number}: {line.strip()}")
    assert not failures, "\n".join(failures)


def test_public_copy_keeps_scope_and_non_success_outcomes_explicit():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    web = (ROOT / "apps/web/index.html").read_text(encoding="utf-8")
    signup = (ROOT / "apps/signup/index.html").read_text(encoding="utf-8")

    for category in ("Supported", "Experimental", "Advisory/mockup", "Unavailable", "Future"):
        assert f"**{category}:**" in readme
    assert "measured software checks" in readme
    assert "supported bounded template" in web
    assert "non-success outcomes" in web
    assert "SUPPORTED TEMPLATE" in signup
    assert all(outcome in signup for outcome in ("advisory", "partial", "unsupported", "error"))
    assert "proves every requirement" not in web
    assert "GET CAD WITH MEASURED CHECKS" not in signup


def test_owned_markdown_relative_links_exist():
    failures = []
    markdown = [path for path in _owned_text_paths() if path.suffix == ".md"]
    for path in markdown:
        for raw in MARKDOWN_LINK_RE.findall(path.read_text(encoding="utf-8")):
            target = raw.strip().strip("<>").split(maxsplit=1)[0]
            if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                continue
            relative = unquote(target.split("#", 1)[0])
            resolved = (path.parent / relative).resolve()
            try:
                resolved.relative_to(ROOT)
            except ValueError:
                failures.append(f"{path.relative_to(ROOT)}: escapes repository: {target}")
                continue
            if not resolved.exists():
                failures.append(f"{path.relative_to(ROOT)}: missing {target}")
    assert not failures, "\n".join(failures)


def test_api_routes_and_settings_are_documented_from_status_contract():
    status = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
    contract = status["documentation_contract"]
    main_source = (ROOT / "apps/api/api/main.py").read_text(encoding="utf-8")
    implemented = {(method.upper(), path) for method, path in ROUTE_RE.findall(main_source)}
    assistant_source = (ROOT / "apps/api/api/assistant.py").read_text(encoding="utf-8")
    implemented.update(
        (method.upper(), f"/assistant{path}")
        for method, path in ASSISTANT_ROUTE_RE.findall(assistant_source)
    )
    deep_research_source = (ROOT / "apps/api/api/deep_research.py").read_text(
        encoding="utf-8"
    )
    implemented.update(
        (method.upper(), f"/research/v1{path}")
        for method, path in DEEP_RESEARCH_ROUTE_RE.findall(deep_research_source)
    )
    for source_path in HISTORY_SOURCE_PATHS:
        history_source = (ROOT / source_path).read_text(encoding="utf-8")
        implemented.update(
            (method.upper(), path)
            for method, path in HISTORY_ROUTE_RE.findall(history_source)
        )
    remote_source = (ROOT / "apps/api/api/history_remote.py").read_text(
        encoding="utf-8"
    )
    remote_routes = {
        (method.upper(), path)
        for method, path in HISTORY_ROUTE_RE.findall(remote_source)
    }
    assert len(remote_routes) == 15
    assert remote_routes <= implemented
    assert "app.include_router(history_remote_router)" in main_source
    declared = {(item["method"], item["path"]) for item in contract["api_routes"]}
    assert declared == implemented

    api_docs = (ROOT / "docs/api.md").read_text(encoding="utf-8")
    for method, path in sorted(declared):
        assert f"{method} {path}" in api_docs

    owned_docs = "\n".join(path.read_text(encoding="utf-8") for path in PRIMARY_DOCS)
    for setting in contract["settings_and_constants"]:
        assert setting in owned_docs, f"undocumented setting/constant: {setting}"

    current_settings = set().union(
        *(
            SETTING_RE.findall((ROOT / path).read_text(encoding="utf-8"))
            for path in CONFIG_SOURCE_PATHS
        )
    )
    assert current_settings <= set(contract["settings_and_constants"])
    assert "there is no `CAD_RUNNER_TIMEOUT_SECONDS` environment setting" in owned_docs
    assert "configure `CAD_RUNNER_TIMEOUT_SECONDS`" not in owned_docs


def test_status_tool_setting_discovery_matches_hygiene_sources():
    status_tool = _load_status_tool()
    assert status_tool.CONFIG_SOURCE_PATHS == CONFIG_SOURCE_PATHS
    assert status_tool.HISTORY_SOURCE_PATHS == HISTORY_SOURCE_PATHS

    expected_settings = {
        "apps/api/api/goal3_services.py": "ZAI_API_KEY",
        "packages/agent-orchestrator/agent_orchestrator/deep_research/production.py": (
            "LATTICE_RESEARCH_RUNTIME_DIR"
        ),
        "packages/agent-orchestrator/agent_orchestrator/production.py": (
            "LATTICE_TOOL_RUNTIME_DIR"
        ),
        "packages/model-router/model_router/clients/zai_client.py": "ZAI_TIMEOUT_S",
    }
    for path, setting in expected_settings.items():
        source = (ROOT / path).read_text(encoding="utf-8")
        assert setting in SETTING_RE.findall(source)
        assert setting in status_tool.SETTING_RE.findall(source)


def test_recipe_default_and_local_escape_hatch_are_documented_truthfully():
    admission = (ROOT / "packages/recipe-library/recipe_library/admission.py").read_text(encoding="utf-8")
    security = (ROOT / "docs/security.md").read_text(encoding="utf-8")
    assert "enabled: bool = False" in admission
    assert "default-off" in security
    assert "LATTICE_DEV_UNCONTAINED" in security
    assert re.search(r"local\s+development", security)


def test_timeout_constants_match_the_documented_values():
    docs = "\n".join(path.read_text(encoding="utf-8") for path in PRIMARY_DOCS)
    sources = {
        "DEFAULT_TIMEOUT_S": ROOT / "packages/cad-runner/cad_runner/runner.py",
        "AUTOFILL_PDF_TIMEOUT_SECONDS": ROOT / "apps/api/api/main.py",
        "AUTOFILL_PDF_CPU_SECONDS": ROOT / "apps/api/api/main.py",
    }
    for name, path in sources.items():
        source = path.read_text(encoding="utf-8")
        match = re.search(rf"^{name}\s*=\s*(\d+(?:\.\d+)?)\s*$", source, re.MULTILINE)
        assert match, f"missing code constant: {name}"
        assert f"{name} = {match.group(1)}" in docs
