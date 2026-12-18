"""Measure production CAD reliability across checkable geometry archetypes.

The live driver deliberately uses ``build_production_coordinator`` rather than the
HTTP API. It preserves the production composition and shipped turn settings while
surfacing the exception that the API adapter intentionally redacts as
``coordinator_failed``. Imports are standard-library-only; provider credentials and
production modules are resolved only when a live trial is explicitly run.

Every trial gets a fresh production root. This is a measurement requirement, not
cleanup: the generated-CAD replay cache introduced in da0694c lives below that root,
so reusing it would make trials 2..N replay trial 1 instead of sampling the models.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import re
import statistics
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if __package__:
    from .cad_reliability_contracts import (
        score_structured_checks,
        validate_check_contract,
    )
else:
    from cad_reliability_contracts import (  # type: ignore[import-not-found]
        score_structured_checks,
        validate_check_contract,
    )

_SCHEMA_VERSION = 2
_LEGACY_SCHEMA_VERSION = 1
_ID = re.compile(r"^[a-z][a-z0-9-]{2,63}$")
_RATE_HEADER_LOG_ENV = "LATTICE_RELIABILITY_RATE_HEADER_LOG"
_TRIAL_ID_ENV = "LATTICE_RELIABILITY_TRIAL_ID"
_RATE_HEADER_NAMES = frozenset({"retry-after"})
_SHIPPED_MAX_TOKENS = 8_192
_SHIPPED_MAX_VISIBLE_TOOLS = 45

TrialExecutor = Callable[[Mapping[str, Any], int, str, Path], dict[str, Any]]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def load_briefs(path: Path) -> list[dict[str, Any]]:
    """Load and strictly validate the versioned archetype brief set."""

    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict) or set(value) != {"schema_version", "briefs"}:
        raise ValueError("brief file must contain only schema_version and briefs")
    schema_version = value["schema_version"]
    if schema_version not in {_LEGACY_SCHEMA_VERSION, _SCHEMA_VERSION}:
        raise ValueError("unsupported brief schema version")
    raw_briefs = value["briefs"]
    if not isinstance(raw_briefs, list) or not raw_briefs:
        raise ValueError("briefs must be a non-empty list")

    briefs: list[dict[str, Any]] = []
    seen: set[str] = set()
    required = {"id", "archetype", "brief", "exercises", "checkable"}
    optional: set[str] = set()
    if schema_version == _SCHEMA_VERSION:
        required.add("checks")
        optional.add("specification_decisions")
    for raw in raw_briefs:
        if (
            not isinstance(raw, dict)
            or not required <= set(raw)
            or not set(raw) <= required | optional
        ):
            raise ValueError(
                f"each brief must use the version-{schema_version} brief schema"
            )
        brief_id = raw["id"]
        archetype = raw["archetype"]
        text = raw["brief"]
        if not isinstance(brief_id, str) or _ID.fullmatch(brief_id) is None:
            raise ValueError("brief id is invalid")
        if brief_id in seen:
            raise ValueError(f"duplicate brief id: {brief_id}")
        if (
            not isinstance(archetype, str)
            or not archetype
            or len(archetype) > 128
            or not isinstance(text, str)
            or not text.strip()
            or len(text.encode("utf-8")) > 65_536
        ):
            raise ValueError(f"brief {brief_id} has invalid text metadata")
        for field in ("exercises", "checkable"):
            items = raw[field]
            if (
                not isinstance(items, list)
                or not items
                or len(items) > 32
                or any(not isinstance(item, str) or not item or len(item) > 512 for item in items)
            ):
                raise ValueError(f"brief {brief_id} has invalid {field}")
        decisions = raw.get("specification_decisions")
        if decisions is not None and (
            not isinstance(decisions, list)
            or not decisions
            or len(decisions) > 32
            or any(
                not isinstance(decision, dict)
                or set(decision) != {"parameter", "value", "source", "rationale"}
                or not isinstance(decision["parameter"], str)
                or _ID.fullmatch(decision["parameter"].replace("_", "-")) is None
                or not isinstance(decision["value"], str)
                or not decision["value"].strip()
                or len(decision["value"]) > 256
                or decision["source"]
                not in {"test_author", "derived_from_owner_brief", "owner_check"}
                or not isinstance(decision["rationale"], str)
                or not decision["rationale"].strip()
                or len(decision["rationale"]) > 512
                for decision in decisions
            )
        ):
            raise ValueError(f"brief {brief_id} has invalid specification decisions")
        normalized = dict(raw)
        if schema_version == _SCHEMA_VERSION:
            raw_checks = raw["checks"]
            if not isinstance(raw_checks, list) or not raw_checks or len(raw_checks) > 32:
                raise ValueError(f"brief {brief_id} has invalid structured checks")
            checks = [
                validate_check_contract(check, brief_id=brief_id)
                for check in raw_checks
            ]
            check_ids = [check["id"] for check in checks]
            if len(check_ids) != len(set(check_ids)):
                raise ValueError(f"brief {brief_id} has duplicate structured check IDs")
            normalized["checks"] = checks
        seen.add(brief_id)
        briefs.append(normalized)
    return briefs


def _provider_from_url(value: object) -> str:
    url = getattr(value, "full_url", value)
    host = urllib.parse.urlsplit(str(url)).hostname or "unknown"
    if host == "api.z.ai" or host.endswith(".z.ai"):
        return "zai"
    if host == "api.cerebras.ai" or host.endswith(".cerebras.ai"):
        return "cerebras"
    return host[:255]


def _rate_limit_headers(headers: object) -> dict[str, list[str]]:
    if headers is None:
        return {}
    items = getattr(headers, "items", None)
    if not callable(items):
        return {}
    captured: dict[str, list[str]] = {}
    for raw_name, raw_value in items():
        name = str(raw_name).strip().casefold()
        if (
            name not in _RATE_HEADER_NAMES
            and "ratelimit" not in name
            and "rate-limit" not in name
            and not name.startswith("x-rate")
        ):
            continue
        captured.setdefault(name, []).append(str(raw_value).strip()[:2_048])
    return captured


def _append_rate_observation(record: Mapping[str, Any]) -> None:
    raw_path = os.environ.get(_RATE_HEADER_LOG_ENV)
    if not raw_path:
        return
    path = Path(raw_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(dict(record), sort_keys=True, separators=(",", ":")) + "\n").encode()
    descriptor = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        view = memoryview(payload)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:
                raise OSError("short provider-header telemetry write")
            view = view[written:]
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _record_provider_response(
    request: object,
    *,
    status_code: int | None,
    headers: object = None,
    transport_error: str | None = None,
) -> None:
    record: dict[str, Any] = {
        "observed_at": _utc_now(),
        "trial_id": os.environ.get(_TRIAL_ID_ENV),
        "provider": _provider_from_url(request),
        "status_code": status_code,
        "rate_limit_headers": _rate_limit_headers(headers),
        "response_observed": status_code is not None,
    }
    if transport_error is not None:
        record["transport_error"] = transport_error
    _append_rate_observation(record)


@contextlib.contextmanager
def _capture_provider_headers() -> Iterator[None]:
    """Observe rate-limit headers without changing production response parsing."""

    original = urllib.request.urlopen

    def observed_urlopen(*args: Any, **kwargs: Any) -> Any:
        request = args[0] if args else kwargs.get("url")
        try:
            response = original(*args, **kwargs)
        except urllib.error.HTTPError as exc:
            _record_provider_response(
                request,
                status_code=exc.code,
                headers=exc.headers,
            )
            raise
        except Exception as exc:
            _record_provider_response(
                request,
                status_code=None,
                transport_error=type(exc).__name__,
            )
            raise
        _record_provider_response(
            request,
            status_code=getattr(response, "status", None) or response.getcode(),
            headers=getattr(response, "headers", None),
        )
        return response

    urllib.request.urlopen = observed_urlopen
    try:
        yield
    finally:
        urllib.request.urlopen = original


def _recording_zai_http_worker(
    sender: Any,
    request: dict[str, Any],
    deadline: float,
    configured_timeout_s: float,
) -> None:
    """Run the production Z.AI bounded worker with response-header observation."""

    from model_router.clients.zai_client import _bounded_http_worker

    with _capture_provider_headers():
        _bounded_http_worker(sender, request, deadline, configured_timeout_s)


def _recording_cerebras_http_worker(
    sender: Any,
    request: dict[str, Any],
    deadline: float,
    configured_timeout_s: float,
) -> None:
    """Run the production Cerebras bounded worker with header observation."""

    from model_router.clients.cerebras_client import _bounded_http_worker

    with _capture_provider_headers():
        _bounded_http_worker(sender, request, deadline, configured_timeout_s)


def _instrument_bounded_workers(coordinator: Any) -> dict[str, str]:
    """Install spawn-safe observers and return model-to-provider attribution."""

    from model_router.clients.cerebras_client import CerebrasModel
    from model_router.clients.zai_client import ZAIModel

    providers: dict[str, str] = {}
    for model in coordinator.router.models.values():
        model_id = str(getattr(model, "model_id", type(model).__name__))
        if isinstance(model, ZAIModel):
            model._http_worker = _recording_zai_http_worker
            providers[model_id] = "zai"
        elif isinstance(model, CerebrasModel):
            model._http_worker = _recording_cerebras_http_worker
            providers[model_id] = "cerebras"
    return providers


@contextlib.contextmanager
def _trial_environment(rate_log: Path, trial_id: str) -> Iterator[None]:
    previous = {
        _RATE_HEADER_LOG_ENV: os.environ.get(_RATE_HEADER_LOG_ENV),
        _TRIAL_ID_ENV: os.environ.get(_TRIAL_ID_ENV),
    }
    os.environ[_RATE_HEADER_LOG_ENV] = str(rate_log)
    os.environ[_TRIAL_ID_ENV] = trial_id
    try:
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSONL record at {path}:{line_number}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"non-object JSONL record at {path}:{line_number}")
        records.append(value)
    return records


def _model_usage(
    audit_entries: Sequence[Mapping[str, Any]],
    providers_by_model: Mapping[str, str],
) -> dict[str, Any]:
    calls: list[dict[str, Any]] = []
    input_tokens = 0
    output_tokens = 0
    cost_usd = 0.0
    started_calls = 0
    for entry in audit_entries:
        event = entry.get("event")
        if event == "started":
            started_calls += 1
        if event not in {"succeeded", "failed"}:
            continue
        model_id = str(entry.get("model_id", "unknown"))
        call = {
            "call_id": entry.get("call_id"),
            "event": event,
            "provider": providers_by_model.get(model_id, "unknown"),
            "model_id": model_id,
            "task": entry.get("task"),
            "tier": entry.get("tier"),
            "input_tokens": entry.get("in_tok", 0),
            "output_tokens": entry.get("out_tok", 0),
            "cost_usd": entry.get("usd", 0.0),
            "reserved_usd": entry.get("reserved_usd", 0.0),
        }
        if "error_type" in entry:
            call["error_type"] = entry["error_type"]
        calls.append(call)
        if event == "succeeded":
            input_tokens += int(entry.get("in_tok", 0))
            output_tokens += int(entry.get("out_tok", 0))
            cost_usd += float(entry.get("usd", 0.0))
    return {
        "started_calls": started_calls,
        "calls": calls,
        "totals": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "cost_usd": round(cost_usd, 9),
        },
    }


def _exception_details(exc: BaseException) -> dict[str, Any]:
    chain: list[dict[str, str]] = []
    current: BaseException | None = exc
    seen: set[int] = set()
    while current is not None and id(current) not in seen and len(chain) < 16:
        seen.add(id(current))
        chain.append(
            {
                "type": f"{type(current).__module__}.{type(current).__qualname__}",
                "message": str(current),
            }
        )
        current = current.__cause__ or current.__context__
    return {
        "type": f"{type(exc).__module__}.{type(exc).__qualname__}",
        "message": str(exc),
        "chain": chain,
        "traceback": "".join(traceback.format_exception(exc)),
    }


def execute_direct_trial(
    brief: Mapping[str, Any],
    trial_index: int,
    trial_id: str,
    trial_root: Path,
    *,
    mode: str = "autopilot",
    verify_entry_points: bool = True,
) -> dict[str, Any]:
    """Run one production-composed turn and retain unredacted local failure data."""

    from agent_orchestrator.production import build_production_coordinator

    zai_key = os.environ.get("ZAI_API_KEY")
    cerebras_key = os.environ.get("CEREBRAS_API_KEY")
    if not zai_key or not cerebras_key:
        raise RuntimeError("ZAI_API_KEY and CEREBRAS_API_KEY are required for live trials")

    rate_log = trial_root / "provider-rate-limits.jsonl"
    coordinator: Any | None = None
    providers_by_model: dict[str, str] = {}
    outcome_payload: dict[str, Any] | None = None
    failure: dict[str, Any] | None = None
    started = time.monotonic()
    try:
        coordinator = build_production_coordinator(
            zai_key,
            cerebras_key,
            root=trial_root,
            verify_entry_points=verify_entry_points,
        )
        providers_by_model = _instrument_bounded_workers(coordinator)
        with _trial_environment(rate_log, trial_id), _capture_provider_headers():
            outcome = coordinator.start_turn(
                str(brief["brief"]),
                conversation_id=f"conv-reliability-{trial_id}",
                settings={
                    "mode": mode,
                    "allow_research": False,
                    "max_tokens": _SHIPPED_MAX_TOKENS,
                    "max_visible_tools": _SHIPPED_MAX_VISIBLE_TOOLS,
                },
            )
        outcome_payload = outcome.to_dict()
    except Exception as exc:
        failure = _exception_details(exc)
    wall_time = time.monotonic() - started

    audit_entries: list[dict[str, Any]] = []
    budget_debit_usd = 0.0
    if coordinator is not None:
        audit_entries = _read_jsonl(Path(coordinator.router.audit.path))
        budget_debit_usd = float(coordinator.router.ledger.spent_usd)
    usage = _model_usage(audit_entries, providers_by_model)
    rate_observations = _read_jsonl(rate_log)
    response_observations = sum(
        item.get("response_observed") is True for item in rate_observations
    )
    started_calls = int(usage["started_calls"])
    telemetry_complete = started_calls == 0 or response_observations >= started_calls

    status = "exception" if outcome_payload is None else str(outcome_payload.get("status"))
    verification = (
        outcome_payload.get("verification_report") if outcome_payload is not None else None
    )
    verification_pass = (
        isinstance(verification, Mapping) and verification.get("status") == "pass"
    )
    boundary_passed = failure is None and status == "completed" and verification_pass
    structured_score = score_structured_checks(brief, verification)
    passed = boundary_passed and structured_score["passed"] is True
    if status == "provider_rate_limited":
        failure = {
            "type": "provider_rate_limited",
            "message": (
                outcome_payload.get("message", "provider rate-limit retries exhausted")
                if isinstance(outcome_payload, Mapping)
                else "provider rate-limit retries exhausted"
            ),
            "chain": [],
            "traceback": "",
        }
    elif not passed and failure is None:
        if status == "completed" and not isinstance(verification, Mapping):
            message = "turn completed without a verification report"
        elif status == "completed" and not verification_pass:
            message = (
                "turn completed with a non-passing verification report: "
                f"{verification.get('status')!r}"
            )
        elif status == "completed":
            incomplete = [
                check["id"]
                for check in structured_score["checks"]
                if check["status"] != "passed"
            ]
            message = "structured archetype checks did not pass: " + ", ".join(
                incomplete
            )
        else:
            message = "turn did not complete"
            if outcome_payload is not None and isinstance(
                outcome_payload.get("message"), str
            ):
                message = outcome_payload["message"]
        failure = {
            "type": "turn_outcome",
            "message": message,
            "chain": [],
            "traceback": "",
        }

    return {
        "schema_version": _SCHEMA_VERSION,
        "trial_id": trial_id,
        "brief_id": brief["id"],
        "archetype": brief["archetype"],
        "trial_index": trial_index,
        "passed": passed,
        "status": status,
        "wall_time_seconds": round(wall_time, 6),
        "failure": failure,
        "outcome": outcome_payload,
        "completion_boundary_passed": boundary_passed,
        "structured_score": structured_score,
        "model_usage": usage,
        "cost_usd": usage["totals"]["cost_usd"],
        "budget_debit_usd": round(budget_debit_usd, 9),
        "provider_rate_limits": rate_observations,
        "provider_rate_limit_telemetry_complete": telemetry_complete,
        "store_root": str(trial_root),
        "replay_cache_defeat": "fresh_production_store_root",
    }


def _nearest_rank(values: Sequence[float], percentile: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = max(0, math.ceil(percentile * len(ordered)) - 1)
    return ordered[index]


def summarize(results: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Build an aggregate that does not hide failures or missing telemetry."""

    groups: dict[str, list[Mapping[str, Any]]] = {}
    for result in results:
        groups.setdefault(str(result["archetype"]), []).append(result)

    def group_summary(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        durations = [float(item["wall_time_seconds"]) for item in items]
        passes = sum(item.get("passed") is True for item in items)
        provider_rate_limited = sum(
            isinstance(item.get("failure"), Mapping)
            and item["failure"].get("type") == "provider_rate_limited"
            for item in items
        )
        summary: dict[str, Any] = {
            "trials": len(items),
            "passes": passes,
            "failures": len(items) - passes - provider_rate_limited,
            "pass_rate": round(passes / len(items), 6) if items else None,
            "wall_time_seconds": {
                "mean": round(statistics.fmean(durations), 6) if durations else None,
                "p50": _nearest_rank(durations, 0.50),
                "p95": _nearest_rank(durations, 0.95),
            },
            "cost_usd": round(sum(float(item.get("cost_usd", 0.0)) for item in items), 9),
            "missing_rate_limit_telemetry": sum(
                item.get("provider_rate_limit_telemetry_complete") is not True
                for item in items
            ),
        }
        if provider_rate_limited:
            summary["provider_rate_limited"] = provider_rate_limited
            summary["product_failures"] = len(items) - passes - provider_rate_limited
        structured = [
            item["structured_score"]
            for item in items
            if isinstance(item.get("structured_score"), Mapping)
        ]
        if structured:
            summary["structured_checks"] = {
                status: sum(
                    int(score.get("summary", {}).get(status, 0))
                    for score in structured
                    if isinstance(score.get("summary"), Mapping)
                )
                for status in ("total", "passed", "failed", "not_covered")
            }
        return summary

    return {
        "overall": group_summary(results),
        "by_archetype": {
            archetype: group_summary(items) for archetype, items in sorted(groups.items())
        },
    }


def run_suite(
    briefs: Sequence[Mapping[str, Any]],
    *,
    trials: int,
    work_root: Path,
    executor: TrialExecutor,
) -> list[dict[str, Any]]:
    """Run sequential trials with an isolated store root for every sample."""

    if isinstance(trials, bool) or not isinstance(trials, int) or trials < 1:
        raise ValueError("trials must be a positive integer")
    work_root.mkdir(parents=True, exist_ok=True)
    results: list[dict[str, Any]] = []
    for brief in briefs:
        for trial_index in range(1, trials + 1):
            trial_id = f"{brief['id']}-{trial_index:03d}-{uuid.uuid4().hex[:12]}"
            trial_root = work_root / str(brief["id"]) / trial_id
            trial_root.mkdir(parents=True, exist_ok=False)
            results.append(executor(brief, trial_index, trial_id, trial_root))
    return results


def _write_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(dict(value), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _parser() -> argparse.ArgumentParser:
    default_briefs = Path(__file__).with_name("cad_reliability_archetypes.v2.json")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--briefs", type=Path, default=default_briefs)
    parser.add_argument("--trials", type=int, default=12)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work-root", type=Path)
    parser.add_argument("--mode", choices=("autopilot", "advanced"), default="autopilot")
    parser.add_argument(
        "--skip-entry-point-verification",
        action="store_true",
        help="Use only when the editable environment cannot expose installed entry points.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print the measurement plan without provider calls.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    briefs = load_briefs(args.briefs.resolve())
    output = args.output.expanduser().resolve()
    work_root = (
        args.work_root.expanduser().resolve()
        if args.work_root is not None
        else output.with_suffix("").with_name(output.stem + "-stores")
    )
    contracts = [
        check
        for brief in briefs
        for check in brief.get("checks", [])
        if isinstance(check, Mapping)
    ]
    plan = {
        "driver": "direct_production_coordinator",
        "brief_count": len(briefs),
        "trials_per_brief": args.trials,
        "total_trials": len(briefs) * args.trials,
        "structured_checks": {
            "total": len(contracts),
            "scoreable": sum(
                check.get("scoreability") == "scoreable" for check in contracts
            ),
            "unscoreable": sum(
                check.get("scoreability") == "unscoreable" for check in contracts
            ),
        },
        "work_root": str(work_root),
        "replay_cache_defeat": "fresh production store root per trial",
    }
    if args.dry_run:
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0

    def executor(
        brief: Mapping[str, Any],
        index: int,
        trial_id: str,
        root: Path,
    ) -> dict[str, Any]:
        return execute_direct_trial(
            brief,
            index,
            trial_id,
            root,
            mode=args.mode,
            verify_entry_points=not args.skip_entry_point_verification,
        )
    started_at = _utc_now()
    results = run_suite(
        briefs,
        trials=args.trials,
        work_root=work_root,
        executor=executor,
    )
    document = {
        "schema_version": _SCHEMA_VERSION,
        "measurement": {
            **plan,
            "started_at": started_at,
            "completed_at": _utc_now(),
            "briefs_file": str(args.briefs.resolve()),
            "mode": args.mode,
            "allow_web_search": False,
            "max_tokens": _SHIPPED_MAX_TOKENS,
            "max_visible_tools": _SHIPPED_MAX_VISIBLE_TOOLS,
        },
        "briefs": briefs,
        "results": results,
        "summary": summarize(results),
    }
    _write_json(output, document)
    print(json.dumps(document["summary"], indent=2, sort_keys=True))
    print(f"results: {output}", file=sys.stderr)
    return 0 if document["summary"]["overall"]["failures"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
