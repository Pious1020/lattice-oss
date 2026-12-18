#!/usr/bin/env python3
"""Validate the current product-status source and render PROOF_REPORT.md."""

from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
STATUS_PATH = ROOT / "docs/status/product-status.v1.json"
PROOF_PATH = ROOT / "PROOF_REPORT.md"
CATEGORIES = {"supported", "experimental", "advisory_mockup", "unavailable", "future"}
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REPORT_ANCHOR_RE = re.compile(r"status-anchor: ([0-9a-f]{40})")
MAIN_ROUTE_RE = re.compile(r'^@app\.(get|post|put|patch|delete)\("([^"]+)"', re.MULTILINE)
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


class StatusError(ValueError):
    """Raised when status or proof data is inconsistent."""


def _display_path(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def _object_without_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise StatusError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=_object_without_duplicates
        )
    except (OSError, json.JSONDecodeError) as exc:
        raise StatusError(f"cannot read {_display_path(path)}: {exc}") from exc
    if not isinstance(value, dict):
        raise StatusError(f"{_display_path(path)} must contain one JSON object")
    return value


def canonical_json(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode()


def sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_bytes(canonical_json(value))


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=check,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def blob_at_commit(repo: Path, commit: str, path: str) -> bytes:
    try:
        return _git(repo, "show", f"{commit}:{path}").stdout
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode(errors="replace").strip()
        raise StatusError(f"cannot read {path} at {commit}: {detail}") from exc


def _cat_file_blobs(repo: Path, object_ids: list[bytes]) -> list[bytes]:
    if not object_ids:
        return []
    process = subprocess.run(
        ["git", "-C", str(repo), "cat-file", "--batch"],
        input=b"".join(object_id + b"\n" for object_id in object_ids),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if process.returncode != 0:
        raise StatusError(process.stderr.decode(errors="replace").strip() or "git cat-file failed")

    payload = process.stdout
    cursor = 0
    blobs: list[bytes] = []
    for expected in object_ids:
        header_end = payload.find(b"\n", cursor)
        if header_end < 0:
            raise StatusError("git cat-file returned a truncated header")
        fields = payload[cursor:header_end].split()
        if len(fields) != 3 or fields[0] != expected or fields[1] != b"blob":
            raise StatusError("git cat-file returned an unexpected runtime object")
        try:
            size = int(fields[2])
        except ValueError as exc:
            raise StatusError("git cat-file returned an invalid blob size") from exc
        start = header_end + 1
        end = start + size
        if end >= len(payload) or payload[end : end + 1] != b"\n":
            raise StatusError("git cat-file returned truncated runtime content")
        blobs.append(payload[start:end])
        cursor = end + 1
    if cursor != len(payload):
        raise StatusError("git cat-file returned trailing runtime content")
    return blobs


def runtime_inventory(
    repo: Path, commit: str, pathspecs: list[str]
) -> tuple[list[dict[str, str]], str]:
    listing = _git(repo, "ls-tree", "-r", "-z", commit, "--", *pathspecs).stdout
    entries: list[tuple[str, bytes]] = []
    for item in listing.split(b"\0"):
        if not item:
            continue
        try:
            metadata, path_bytes = item.split(b"\t", 1)
            _mode, kind, object_id = metadata.split()
        except ValueError as exc:
            raise StatusError("git ls-tree returned an invalid runtime entry") from exc
        if kind != b"blob":
            raise StatusError("runtime inventory contains a non-blob Git entry")
        entries.append((path_bytes.decode(), object_id))
    entries.sort(key=lambda item: item[0])
    blobs = _cat_file_blobs(repo, [object_id for _, object_id in entries])
    records = [
        {"path": path, "sha256": sha256_bytes(blob)}
        for (path, _object_id), blob in zip(entries, blobs, strict=True)
    ]
    return records, sha256_json(records)


def refresh_status(
    status: dict[str, Any], repo: Path = ROOT, commitish: str = "HEAD"
) -> dict[str, Any]:
    """Return a refreshed manifest without mutating the source file."""

    refreshed = copy.deepcopy(status)
    commit = _git(repo, "rev-parse", "--verify", f"{commitish}^{{commit}}").stdout.decode().strip()
    if not COMMIT_RE.fullmatch(commit):
        raise StatusError(f"cannot resolve a full product commit from {commitish!r}")
    anchor = refreshed["status_anchor"]
    anchor["product_commit"] = commit
    verify_anchor(repo, commit, anchor["runtime_pathspecs"])
    _, inventory_digest = runtime_inventory(repo, commit, anchor["runtime_pathspecs"])
    anchor["runtime_inventory_sha256"] = inventory_digest

    for evaluation in refreshed["deterministic_evaluations"]:
        reproduced = (
            evaluation.get("source_commit") == commit
            and evaluation.get("runtime_inventory_sha256") == inventory_digest
        )
        if reproduced and "refresh_disposition" not in evaluation:
            continue
        evaluation["refresh_disposition"] = {
            "reason": (
                "status refresh did not rerun this evaluation or import a fresh "
                "execution receipt; the stored result remains historical"
            ),
            "status": "not_attempted",
            "target_product_commit": commit,
        }

    for reference in refreshed["historical_live_evidence"]:
        reference["sha256"] = sha256_bytes((repo / reference["path"]).read_bytes())
    return refreshed


def verify_anchor(repo: Path, commit: str, pathspecs: list[str]) -> None:
    if not COMMIT_RE.fullmatch(commit):
        raise StatusError("status_anchor.product_commit must be a full 40-character commit")
    ancestor = _git(repo, "merge-base", "--is-ancestor", commit, "HEAD", check=False)
    if ancestor.returncode != 0:
        raise StatusError(f"product anchor {commit} is not an ancestor of HEAD")
    drift = _git(repo, "diff", "--quiet", f"{commit}..HEAD", "--", *pathspecs, check=False)
    if drift.returncode == 1:
        raise StatusError(
            "status-relevant committed runtime paths changed after the product anchor"
        )
    if drift.returncode != 0:
        raise StatusError(drift.stderr.decode(errors="replace").strip() or "git diff failed")
    working_tree = _git(
        repo,
        "status",
        "--porcelain=v1",
        "-z",
        "--untracked-files=all",
        "--",
        *pathspecs,
        check=False,
    )
    if working_tree.returncode != 0:
        raise StatusError(
            working_tree.stderr.decode(errors="replace").strip() or "git status failed"
        )
    if working_tree.stdout and _has_material_working_tree_drift(repo, pathspecs):
        raise StatusError(
            "status-relevant runtime paths have staged, unstaged, or untracked changes"
        )
    if not working_tree.stdout and _has_material_working_tree_drift(repo, pathspecs):
        raise StatusError(
            "status-relevant runtime paths differ byte-for-byte from the product commit"
        )


def _has_material_working_tree_drift(repo: Path, pathspecs: list[str]) -> bool:
    """Distinguish real drift from an attribute-only dirty false positive.

    A repository can acquire a text/eol attribute after a blob was committed.
    Git then reports the unchanged raw checkout as dirty because its clean
    filter would rewrite the bytes. We ignore only a regular file whose raw
    bytes and executable mode still match the exact ``HEAD`` tree entry. Staged,
    untracked, deleted, renamed, symlink, submodule, mode, and byte changes stay
    material.
    """

    staged = _git(
        repo,
        "diff",
        "--cached",
        "--quiet",
        "HEAD",
        "--",
        *pathspecs,
        check=False,
    )
    if staged.returncode != 0:
        return True
    untracked = _git(
        repo,
        "ls-files",
        "--others",
        "--exclude-standard",
        "-z",
        "--",
        *pathspecs,
    ).stdout
    if untracked:
        return True
    listing = _git(repo, "ls-tree", "-r", "-z", "HEAD", "--", *pathspecs).stdout
    entries: list[tuple[str, bytes, bytes]] = []
    for item in listing.split(b"\0"):
        if not item:
            continue
        try:
            metadata, path_bytes = item.split(b"\t", 1)
            mode, kind, object_id = metadata.split()
            relative = path_bytes.decode()
        except (UnicodeDecodeError, ValueError):
            return True
        if kind != b"blob" or mode not in {b"100644", b"100755"}:
            return True
        entries.append((relative, mode, object_id))
    try:
        blobs = _cat_file_blobs(repo, [object_id for _, _, object_id in entries])
    except StatusError:
        return True
    return any(
        not _matches_head_blob_exactly(repo, relative, mode, committed)
        for (relative, mode, _object_id), committed in zip(entries, blobs, strict=True)
    )


def _matches_head_blob_exactly(repo: Path, relative: str, mode: bytes, committed: bytes) -> bool:
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        return False
    candidate = repo.joinpath(*path.parts)
    try:
        info = candidate.lstat()
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    if bool(info.st_mode & 0o111) != (mode == b"100755"):
        return False
    try:
        current = candidate.read_bytes()
    except OSError:
        return False
    return current == committed


def _require_unique(items: list[dict[str, Any]], key: str, label: str) -> None:
    values = [item.get(key) for item in items]
    if any(not isinstance(value, str) or not value for value in values):
        raise StatusError(f"every {label} must have a nonempty {key}")
    if len(values) != len(set(values)):
        raise StatusError(f"duplicate {label} {key}")


def _validate_categorized(items: list[dict[str, Any]], label: str) -> None:
    for item in items:
        category = item.get("category")
        if category not in CATEGORIES:
            raise StatusError(f"{label} {item.get('id')} has invalid category {category!r}")
        if not isinstance(item.get("scope"), str) or not item["scope"]:
            raise StatusError(f"{label} {item.get('id')} needs an exact scope")
        if not isinstance(item.get("limitations"), list):
            raise StatusError(f"{label} {item.get('id')} needs a limitations list")
        if category in {"unavailable", "future"} and not item.get("disabled_reason"):
            raise StatusError(f"{label} {item.get('id')} needs a disabled reason")


def _validate_evaluation(status: dict[str, Any], evaluation: dict[str, Any], repo: Path) -> None:
    anchor = status["status_anchor"]["product_commit"]
    source_commit = evaluation.get("source_commit")
    runtime_digest = evaluation.get("runtime_inventory_sha256")
    if not isinstance(source_commit, str) or not COMMIT_RE.fullmatch(source_commit):
        raise StatusError(f"evaluation {evaluation.get('id')} has an invalid source commit")
    if not isinstance(runtime_digest, str) or not SHA256_RE.fullmatch(runtime_digest):
        raise StatusError(f"evaluation {evaluation.get('id')} has an invalid runtime inventory")

    current = source_commit == anchor and runtime_digest == status["status_anchor"].get(
        "runtime_inventory_sha256"
    )
    disposition = evaluation.get("refresh_disposition")
    if not current or disposition is not None:
        expected_disposition = {
            "reason",
            "status",
            "target_product_commit",
        }
        if (
            not isinstance(disposition, dict)
            or set(disposition) != expected_disposition
            or disposition.get("status") != "not_attempted"
            or disposition.get("target_product_commit") != anchor
            or not isinstance(disposition.get("reason"), str)
            or not disposition["reason"].strip()
        ):
            raise StatusError(
                f"stale evaluation {evaluation.get('id')} must be explicitly not_attempted"
            )
        ancestor = _git(
            repo,
            "merge-base",
            "--is-ancestor",
            source_commit,
            anchor,
            check=False,
        )
        if ancestor.returncode != 0:
            raise StatusError(
                f"stale evaluation {evaluation.get('id')} is not an ancestor of the anchor"
            )

    inputs = evaluation.get("inputs")
    if not isinstance(inputs, list) or not inputs:
        raise StatusError(f"evaluation {evaluation.get('id')} has no inputs")
    if inputs != sorted(inputs, key=lambda item: item.get("path", "")):
        raise StatusError(f"evaluation {evaluation.get('id')} inputs are not path-sorted")
    for record in inputs:
        path = record.get("path")
        digest = record.get("sha256")
        if not isinstance(path, str) or not SHA256_RE.fullmatch(str(digest)):
            raise StatusError(f"evaluation {evaluation.get('id')} has an invalid input record")
        actual = sha256_bytes(blob_at_commit(repo, source_commit, path))
        if digest != actual:
            raise StatusError(f"evaluation {evaluation.get('id')} input hash drift: {path}")
    if evaluation.get("input_set_sha256") != sha256_json(inputs):
        raise StatusError(f"evaluation {evaluation.get('id')} input-set hash drift")
    result = evaluation.get("result")
    if not isinstance(result, dict) or result.get("status") not in {"pass", "fail"}:
        raise StatusError(f"evaluation {evaluation.get('id')} has an invalid result")
    commands = result.get("commands")
    if not isinstance(commands, list) or not commands:
        raise StatusError(f"evaluation {evaluation.get('id')} has no commands")
    observations = result.get("report_observations", [])
    if not isinstance(observations, list) or any(
        not isinstance(observation, str) or not observation for observation in observations
    ):
        raise StatusError(f"evaluation {evaluation.get('id')} has invalid report observations")
    if evaluation.get("result_sha256") != sha256_json(result):
        raise StatusError(f"evaluation {evaluation.get('id')} result hash drift")


def _validate_documentation_contract(status: dict[str, Any], repo: Path, commit: str) -> None:
    contract = status.get("documentation_contract")
    if not isinstance(contract, dict):
        raise StatusError("documentation_contract is required")
    route_records = contract.get("api_routes")
    if not isinstance(route_records, list):
        raise StatusError("documentation_contract.api_routes must be a list")
    declared_routes = {
        (record.get("method"), record.get("path"))
        for record in route_records
        if isinstance(record, dict)
    }
    if len(declared_routes) != len(route_records):
        raise StatusError("documentation API routes must be unique method/path records")

    main = blob_at_commit(repo, commit, "apps/api/api/main.py").decode()
    assistant = blob_at_commit(repo, commit, "apps/api/api/assistant.py").decode()
    deep_research = blob_at_commit(repo, commit, "apps/api/api/deep_research.py").decode()
    implemented_routes = {(method.upper(), path) for method, path in MAIN_ROUTE_RE.findall(main)}
    implemented_routes.update(
        (method.upper(), f"/assistant{path}")
        for method, path in ASSISTANT_ROUTE_RE.findall(assistant)
    )
    implemented_routes.update(
        (method.upper(), f"/research/v1{path}")
        for method, path in DEEP_RESEARCH_ROUTE_RE.findall(deep_research)
    )
    for path in HISTORY_SOURCE_PATHS:
        history = blob_at_commit(repo, commit, path).decode()
        implemented_routes.update(
            (method.upper(), route) for method, route in HISTORY_ROUTE_RE.findall(history)
        )
    if declared_routes != implemented_routes:
        raise StatusError("documentation API routes differ from the anchored implementation")

    declared_settings = contract.get("settings_and_constants")
    if not isinstance(declared_settings, list) or declared_settings != sorted(
        set(declared_settings)
    ):
        raise StatusError("documented settings/constants must be sorted and unique")
    implemented_settings: set[str] = set()
    for path in CONFIG_SOURCE_PATHS:
        implemented_settings.update(SETTING_RE.findall(blob_at_commit(repo, commit, path).decode()))
    missing_settings = sorted(implemented_settings - set(declared_settings))
    if missing_settings:
        raise StatusError(
            "anchored settings/constants are undocumented: " + ", ".join(missing_settings)
        )


def _validate_current_live_evidence(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise StatusError("current_live_evidence must be an object")
    if value.get("records") != []:
        raise StatusError("no live provider output may be admitted without evidence import")
    state = value.get("state")
    reason = value.get("reason")
    incidents = value.get("excluded_incidents", [])
    if state not in {"none", "none_accepted"} or not isinstance(reason, str) or not reason:
        raise StatusError("current live evidence needs an explicit empty state and reason")
    if not isinstance(incidents, list):
        raise StatusError("excluded live incidents must be a list")
    if state == "none" and incidents:
        raise StatusError("an incident cannot be hidden behind the none state")
    if state == "none_accepted" and not incidents:
        raise StatusError("none_accepted requires at least one disclosed incident")
    incident_ids: set[str] = set()
    for incident in incidents:
        if not isinstance(incident, dict):
            raise StatusError("every excluded live incident must be an object")
        incident_id = incident.get("id")
        if not isinstance(incident_id, str) or not incident_id or incident_id in incident_ids:
            raise StatusError("excluded live incidents need unique nonempty ids")
        incident_ids.add(incident_id)
        if incident.get("authorization") != "not_authorized":
            raise StatusError("excluded live incident authorization must remain explicit")
        if incident.get("output_use") != "discarded_not_evidence":
            raise StatusError("excluded provider output may not be promoted to evidence")
        if not isinstance(incident.get("provider"), str) or not incident["provider"]:
            raise StatusError("excluded live incident needs a provider identity")
        calls = incident.get("call_count")
        if isinstance(calls, bool) or not isinstance(calls, int) or calls <= 0:
            raise StatusError("excluded live incident call_count must be positive")
        if not isinstance(incident.get("cause"), str) or not incident["cause"]:
            raise StatusError("excluded live incident needs a cause")
        reviewed = incident.get("reviewed_audit")
        if not isinstance(reviewed, dict):
            raise StatusError("excluded live incident needs reviewed audit facts")
        for field in ("input_tokens", "output_tokens"):
            count = reviewed.get(field)
            if isinstance(count, bool) or not isinstance(count, int) or count < 0:
                raise StatusError(f"reviewed audit {field} must be a nonnegative integer")
        estimate = reviewed.get("audited_cost_usd")
        if (
            isinstance(estimate, bool)
            or not isinstance(estimate, (int, float))
            or not math.isfinite(float(estimate))
            or estimate < 0
            or reviewed.get("cost_source") != "local_model_governance_audit"
        ):
            raise StatusError("reviewed audit cost must remain a labeled local estimate")
        unknown = incident.get("unknown_call")
        if (
            not isinstance(unknown, dict)
            or unknown.get("usage_and_cost") != "unknown"
            or not isinstance(unknown.get("reason"), str)
        ):
            raise StatusError("unknown incident usage may not be invented")
        artifacts = incident.get("audit_artifacts")
        if (
            not isinstance(artifacts, dict)
            or artifacts.get("state") != "unavailable"
            or not isinstance(artifacts.get("reason"), str)
        ):
            raise StatusError("audit artifact loss must remain explicit")
        exposure = incident.get("credential_exposure")
        if (
            not isinstance(exposure, dict)
            or exposure.get("state") != "exposed_in_internal_tool_transcript"
            or exposure.get("rotation_required") is not True
        ):
            raise StatusError("credential exposure must retain the rotation requirement")
        forbidden = {"api_key", "credential", "prompt", "response", "audit_path"}
        stack: list[Any] = [incident]
        while stack:
            item = stack.pop()
            if isinstance(item, dict):
                if forbidden.intersection(item):
                    raise StatusError("excluded incident contains forbidden sensitive fields")
                stack.extend(item.values())
            elif isinstance(item, list):
                stack.extend(item)
    return value


def validate_status(
    status: dict[str, Any], repo: Path = ROOT, verify_git: bool = True
) -> dict[str, dict[str, Any]]:
    if status.get("schema_version") != "1.0.0":
        raise StatusError("unsupported product-status schema version")
    definitions = status.get("category_definitions")
    if not isinstance(definitions, dict) or set(definitions) != CATEGORIES:
        raise StatusError("category definitions must be the closed five-state set")

    anchor = status.get("status_anchor")
    if not isinstance(anchor, dict):
        raise StatusError("status_anchor is required")
    commit = anchor.get("product_commit", "")
    pathspecs = anchor.get("runtime_pathspecs")
    if not isinstance(pathspecs, list) or not pathspecs or pathspecs != sorted(set(pathspecs)):
        raise StatusError("runtime_pathspecs must be a nonempty sorted unique list")
    required_paths = anchor.get("required_product_paths")
    if (
        not isinstance(required_paths, list)
        or not required_paths
        or required_paths != sorted(set(required_paths))
    ):
        raise StatusError("required_product_paths must be a nonempty sorted unique list")
    if verify_git:
        verify_anchor(repo, commit, pathspecs)
    inventory, inventory_digest = runtime_inventory(repo, commit, pathspecs)
    if anchor.get("runtime_inventory_sha256") != inventory_digest:
        raise StatusError("runtime inventory hash drift")
    inventory_paths = {item["path"] for item in inventory}
    missing_paths = sorted(set(required_paths) - inventory_paths)
    if missing_paths:
        raise StatusError(
            "claimed product paths are absent from the anchor: " + ", ".join(missing_paths)
        )
    _validate_documentation_contract(status, repo, commit)

    for key, label in (
        ("capabilities", "capability"),
        ("canonical_families", "family"),
        ("tool_capabilities", "tool capability"),
        ("proof_stages", "proof stage"),
    ):
        items = status.get(key)
        if not isinstance(items, list) or not items:
            raise StatusError(f"{key} must be a nonempty list")
        _require_unique(items, "id", label)
        _validate_categorized(items, label)

    evaluations = status.get("deterministic_evaluations")
    if not isinstance(evaluations, list) or not evaluations:
        raise StatusError("deterministic_evaluations must be a nonempty list")
    _require_unique(evaluations, "id", "deterministic evaluation")
    for evaluation in evaluations:
        _validate_evaluation(status, evaluation, repo)

    historical_records: dict[str, dict[str, Any]] = {}
    historical = status.get("historical_live_evidence")
    if not isinstance(historical, list) or not historical:
        raise StatusError("historical live evidence references are required")
    _require_unique(historical, "id", "historical evidence reference")
    for reference in historical:
        relative = reference.get("path")
        if (
            not isinstance(relative, str)
            or Path(relative).is_absolute()
            or ".." in Path(relative).parts
        ):
            raise StatusError("historical evidence path must be repository-relative")
        path = repo / relative
        payload = path.read_bytes()
        if reference.get("sha256") != sha256_bytes(payload):
            raise StatusError(f"historical evidence hash drift: {relative}")
        record = load_json(path)
        if record.get("evidence_id") != reference["id"] or record.get(
            "source_commit"
        ) != reference.get("source_commit"):
            raise StatusError(f"historical evidence identity drift: {relative}")
        source_record = record.get("source_record", {})
        source_commit = source_record.get("record_commit")
        source_path = source_record.get("path")
        if (
            not isinstance(source_commit, str)
            or not COMMIT_RE.fullmatch(source_commit)
            or not isinstance(source_path, str)
            or source_record.get("sha256")
            != sha256_bytes(blob_at_commit(repo, source_commit, source_path))
        ):
            raise StatusError(f"historical source-record hash drift: {relative}")
        historical_records[reference["id"]] = record

    _validate_current_live_evidence(status.get("current_live_evidence"))

    physical = status.get("physical_downstream_evidence")
    if not isinstance(physical, list) or len(physical) != 6:
        raise StatusError("all six downstream evidence classes must be represented")
    _require_unique(physical, "evidence_type", "downstream evidence class")
    for item in physical:
        if item.get("state") != "missing" or item.get("records") != []:
            raise StatusError(
                "missing downstream evidence may not be promoted without imported records"
            )

    release_gate = status.get("release_gate")
    if not isinstance(release_gate, dict) or release_gate.get("state") != "blocked":
        raise StatusError("release gate must remain blocked without downstream and human evidence")
    return historical_records


def _cell(value: Any) -> str:
    if isinstance(value, list):
        value = "; ".join(str(item) for item in value) if value else "None recorded"
    return str(value).replace("|", "\\|").replace("\n", " ")


def _render_excluded_incidents(current_live: dict[str, Any]) -> list[str]:
    incidents = current_live.get("excluded_incidents", [])
    if not incidents:
        return []
    lines = ["", "## Excluded live-call incidents", ""]
    for incident in incidents:
        reviewed = incident["reviewed_audit"]
        unknown = incident["unknown_call"]
        artifacts = incident["audit_artifacts"]
        exposure = incident["credential_exposure"]
        lines.extend(
            [
                (
                    f"- `{_cell(incident['id'])}`: {_cell(incident['call_count'])} "
                    f"unauthorized `{_cell(incident['provider'])}` calls; provider "
                    f"output was `{_cell(incident['output_use'])}`. {_cell(incident['cause'])}"
                ),
                (
                    f"- Reviewed audit facts: model `{_cell(reviewed.get('model'))}`, "
                    f"{_cell(reviewed['input_tokens'])} input and "
                    f"{_cell(reviewed['output_tokens'])} output tokens, local governance "
                    f"estimate USD {_cell(reviewed['audited_cost_usd'])}. The other "
                    f"call's usage and cost remain {_cell(unknown['usage_and_cost'])}."
                ),
                f"- Audit artifacts: **{_cell(artifacts['state']).upper()}** — {_cell(artifacts['reason'])}",
                (
                    f"- Credential exposure: `{_cell(exposure['state'])}` at "
                    f"`{_cell(exposure.get('occurred_at'))}`; repository credential "
                    f"findings: {_cell(exposure.get('repository_credential_findings'))}; "
                    f"rotation required: **{'YES' if exposure['rotation_required'] else 'NO'}**."
                ),
            ]
        )
    return lines


def render_report(status: dict[str, Any], historical_records: dict[str, dict[str, Any]]) -> str:
    anchor = status["status_anchor"]
    source_digest = sha256_bytes(STATUS_PATH.read_bytes())
    stale_evaluations = [
        evaluation
        for evaluation in status["deterministic_evaluations"]
        if evaluation.get("refresh_disposition") is not None
    ]
    evaluation_freshness = (
        f"{len(stale_evaluations)} of {len(status['deterministic_evaluations'])} "
        "stored evaluations are stale/not_attempted and do not count as current"
        if stale_evaluations
        else f"all {len(status['deterministic_evaluations'])} evaluations target the anchor"
    )
    lines = [
        "# Lattice anchored product proof",
        "",
        f"<!-- generated by docs/status/status_tool.py; status-anchor: {anchor['product_commit']}; status-source-sha256: {source_digest} -->",
        "",
        "This report is generated from [`docs/status/product-status.v1.json`](docs/status/product-status.v1.json). It describes the committed product/runtime snapshot at the exact anchor below. Later documentation-only commits are allowed only while the manifest's status-relevant runtime inventory remains unchanged.",
        "",
        "## Commit and release decision",
        "",
        f"- Product commit: `{anchor['product_commit']}`",
        f"- Runtime inventory SHA-256: `{anchor['runtime_inventory_sha256']}`",
        f"- Deterministic evaluation freshness: **{_cell(evaluation_freshness)}**",
        f"- Release gate: **{status['release_gate']['state'].upper()}** — {_cell(status['release_gate']['reason'])}",
        (
            "- Current live-model evidence: **none accepted** — "
            f"{_cell(status['current_live_evidence']['reason'])}"
        ),
    ]
    lines.extend(_render_excluded_incidents(status["current_live_evidence"]))
    lines.extend(
        [
            "",
            "## Proof-stage separation",
            "",
            "| Stage | Status | Exact scope | Evidence boundary |",
            "|---|---|---|---|",
        ]
    )
    for item in status["proof_stages"]:
        lines.append(
            f"| `{_cell(item['id'])}` | `{_cell(item['category'])}` | {_cell(item['scope'])} | {_cell(item['evidence_boundary'])} |"
        )

    lines.extend(
        [
            "",
            "## Current capabilities",
            "",
            "| Capability | Status | Exact scope | Main limitation |",
            "|---|---|---|---|",
        ]
    )
    for item in status["capabilities"]:
        limitation = item["limitations"][0] if item["limitations"] else "None recorded"
        lines.append(
            f"| {_cell(item['name'])} | `{_cell(item['category'])}` | {_cell(item['scope'])} | {_cell(limitation)} |"
        )

    lines.extend(
        [
            "",
            "## Canonical family status",
            "",
            "| Family | Canonical now | Status | Scope |",
            "|---|---:|---|---|",
        ]
    )
    for item in status["canonical_families"]:
        lines.append(
            f"| `{_cell(item['id'])}` | {'yes' if item['canonical'] else 'no'} | `{_cell(item['category'])}` | {_cell(item['scope'])} |"
        )

    lines.extend(
        [
            "",
            "## Tool/provider capability snapshot",
            "",
            "| Tool capability | Provider source | Status | Reason |",
            "|---|---|---|---|",
        ]
    )
    for item in status["tool_capabilities"]:
        lines.append(
            f"| {_cell(item['name'])} | `{_cell(item['provider'])}` | `{_cell(item['category'])}` | {_cell(item['scope'])} |"
        )

    lines.extend(["", "## Deterministic evaluation evidence", ""])
    for evaluation in status["deterministic_evaluations"]:
        disposition = evaluation.get("refresh_disposition")
        lines.extend(
            [
                f"### {_cell(evaluation['name'])}",
                "",
                f"- Source commit: `{evaluation['source_commit']}`",
                f"- Runtime inventory SHA-256: `{evaluation['runtime_inventory_sha256']}`",
                f"- Evaluation input-set SHA-256: `{evaluation['input_set_sha256']}`",
                f"- Result SHA-256: `{evaluation['result_sha256']}`",
            ]
        )
        if disposition is None:
            lines.append(f"- Current result: **{_cell(evaluation['result']['status']).upper()}**")
        else:
            lines.extend(
                [
                    "- Current result: **NOT_ATTEMPTED** — stored evaluation is stale",
                    (f"- Refresh disposition: {_cell(disposition['reason'])}"),
                    (
                        "- Historical stored result at its source commit: "
                        f"**{_cell(evaluation['result']['status']).upper()}**"
                    ),
                ]
            )
        lines.append("")
        for command in evaluation["result"]["commands"]:
            qualifier = "stored historical outcome" if disposition else "current outcome"
            lines.append(
                f"- `{command['command']}` — **{command['outcome'].upper()}** ({qualifier})"
            )
        for observation in evaluation["result"].get("report_observations", []):
            lines.append(f"- {_cell(observation)}")
        for statement in evaluation["result"].get("summary", []):
            lines.append(f"- Deterministic assertion: {_cell(statement)}")
        for key, label in (
            ("test_gate", "Test gate"),
            ("surface", "Versioned surface"),
            ("fixture_metrics", "Exact fixture metrics"),
            ("current_host_keyless_capabilities", "Current keyless host"),
        ):
            value = evaluation["result"].get(key)
            if value is not None:
                encoded = canonical_json(value).decode("utf-8").strip()
                lines.append(f"- {label}: `{_cell(encoded)}`")
        lines.append("")

    lines.extend(["", "## Historical live-model evidence (not current)", ""])
    for reference in status["historical_live_evidence"]:
        record = historical_records[reference["id"]]
        lines.extend(
            [
                f"The dated Task 10 observation belongs only to commit `{record['source_commit']}`, model `{record['model']}`, and its recorded scope. Its artifact root is not tracked, so it is not a current release gate.",
                "",
            ]
        )
        for scope in record["scopes"]:
            if scope["scope_id"] == "single-part-50":
                fraction = scope["pass_fraction"]
                lines.append(
                    f"- Single-part historical result: **{fraction['numerator']}/{fraction['denominator']} ({fraction['percent']:.1f}%)** measured-geometry passes; {scope['outcomes']['repairable']} repairable and {scope['outcomes']['failed']} failed."
                )
            else:
                lines.append(
                    f"- Anything-demo historical result: **{scope['mechanical_success']}/{scope['request_count']}** met that run's mechanical-success definition; {scope['partial']} were partial and {scope['refusal']} carried refusals. The sole result remained tier `{scope['successful_tier']}` and its interference check warned at {scope['assembly_interference_mm3']:.3f} mm³."
                )

    lines.extend(
        [
            "",
            "## Physical and downstream evidence",
            "",
            "| Evidence class | State | Import contract |",
            "|---|---|---|",
        ]
    )
    for item in status["physical_downstream_evidence"]:
        lines.append(
            f"| `{item['evidence_type']}` | **{item['state'].upper()}** | [`{item['schema']}`]({item['schema']}) |"
        )

    lines.extend(["", "## Known limitations", ""])
    lines.extend(f"- {_cell(item)}" for item in status["known_limitations"])
    lines.extend(["", "## Release blockers", ""])
    lines.extend(f"- {_cell(item)}" for item in status["release_gate"]["blockers"])
    lines.extend(
        [
            "",
            "A completed request is not automatically executable geometry; executable geometry is not automatically a measured pass; a measured part is not automatically an interference-free assembly; a generated package is not physical validation or human release. Timeout, refusal, unsupported scope, partial output, and error remain distinct terminal facts.",
            "",
        ]
    )
    return "\n".join(lines)


def validate_report_text(report: str, expected_anchor: str) -> None:
    match = REPORT_ANCHOR_RE.search(report)
    if not match or match.group(1) != expected_anchor:
        raise StatusError("current proof targets another commit")


def check_repository(repo: Path = ROOT) -> str:
    status = load_json(repo / STATUS_PATH.relative_to(ROOT))
    historical = validate_status(status, repo=repo, verify_git=True)
    rendered = render_report(status, historical)
    actual = (repo / PROOF_PATH.relative_to(ROOT)).read_text(encoding="utf-8")
    validate_report_text(actual, status["status_anchor"]["product_commit"])
    if actual != rendered:
        raise StatusError("PROOF_REPORT.md is not the deterministic rendering of product status")
    return rendered


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("check", "render", "refresh", "inventory"))
    parser.add_argument("--commit", default="HEAD", help="commitish used by refresh")
    parser.add_argument(
        "--write",
        action="store_true",
        help="write refresh/render output to its canonical tracked artifact",
    )
    args = parser.parse_args(argv)
    try:
        if args.write and args.command not in {"refresh", "render"}:
            raise StatusError("--write is supported only for refresh and render")
        status = load_json(STATUS_PATH)
        if args.command == "refresh":
            refreshed = refresh_status(status, commitish=args.commit)
            validate_status(refreshed)
            output = json.dumps(refreshed, ensure_ascii=False, indent=2) + "\n"
            if args.write:
                STATUS_PATH.write_text(output, encoding="utf-8")
                print(f"wrote {_display_path(STATUS_PATH)}")
            else:
                sys.stdout.write(output)
            return 0
        if args.command == "inventory":
            anchor = status["status_anchor"]
            _, digest = runtime_inventory(
                ROOT, anchor["product_commit"], anchor["runtime_pathspecs"]
            )
            print(digest)
            return 0
        historical = validate_status(status)
        rendered = render_report(status, historical)
        if args.command == "render":
            if args.write:
                PROOF_PATH.write_text(rendered, encoding="utf-8")
                print(f"wrote {_display_path(PROOF_PATH)}")
            else:
                sys.stdout.write(rendered)
            return 0
        actual = PROOF_PATH.read_text(encoding="utf-8")
        validate_report_text(actual, status["status_anchor"]["product_commit"])
        if actual != rendered:
            raise StatusError(
                "PROOF_REPORT.md is not the deterministic rendering of product status"
            )
        print("product status and proof report are current")
        return 0
    except (OSError, KeyError, StatusError, subprocess.CalledProcessError) as exc:
        print(f"status check failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
