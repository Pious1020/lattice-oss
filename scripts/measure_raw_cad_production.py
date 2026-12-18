#!/usr/bin/env python
"""Measure one-pass raw model-authored CAD success through the production executor.

This benchmark deliberately disables recipe selection while retaining the exact
``GeneratedCadExecutor.execute() -> _execute_locked()`` transaction.  It does so
with a transparent router proxy whose type is not recipe-selection-enabled; all
model calls still delegate to the real production ``Router``.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import dataclasses
import hashlib
import inspect
import json
import math
import os
import re
import subprocess
import sys
import threading
import time
import traceback
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scipy.stats import beta

from agent_orchestrator.generated_cad import GeneratedCadExecutor, GeneratedCadRequest
from agent_orchestrator.verification_adapters import (
    ArtifactMeasurementRunner,
    ArtifactViewportCapture,
    build_vision_inspector,
)
from engineering_workspaces.artifacts import ContentAddressedArtifactStore
from model_router.router import Ledger, Router
from recipe_library.selection import build_selection_task


BRIEFS: tuple[dict[str, str], ...] = (
    {
        "id": "flanged-bearing-housing",
        "group": "existing-benchmark-comparator",
        "brief": (
            "A flanged cylindrical bearing housing with a 62 mm through bore, "
            "100 mm outside flange diameter, 70 mm body diameter, four 10 mm "
            "flange bolt holes on an 85 mm bolt circle, and a 55 mm axial length; "
            "CNC machined from aluminium billet; overall 100 x 100 x 55 mm."
        ),
    },
    {
        "id": "closed-pump-impeller",
        "group": "existing-benchmark-comparator",
        "brief": (
            "A closed centrifugal pump impeller with an 80 mm outside diameter, "
            "20 mm hub bore, six backward-swept blades enclosed between front and "
            "back shrouds, and 18 mm axial width; machined from stainless steel; "
            "overall 80 x 80 x 18 mm."
        ),
    },
    {
        "id": "intake-manifold-runner",
        "group": "existing-benchmark-comparator",
        "brief": (
            "A hollow intake-manifold runner with a 42 mm circular inlet, 34 mm "
            "circular outlet, smooth 70 degree bend, 3 mm wall thickness, and "
            "integral flange pads at both ends; machined from aluminium; overall "
            "180 x 100 x 75 mm."
        ),
    },
    {
        "id": "keyed-stepped-shaft",
        "group": "existing-benchmark-comparator",
        "brief": (
            "A coaxial stepped drive shaft with a 25 mm diameter by 45 mm left "
            "journal, 35 mm diameter by 70 mm centre section, 20 mm diameter by "
            "35 mm right journal, and a 6 mm wide axial keyway in the centre "
            "section; turned and milled from alloy steel; overall 150 x 35 x 35 mm."
        ),
    },
    {
        "id": "robot-chassis-plate",
        "group": "cross-domain",
        "brief": (
            "A flat robot chassis plate, 240 x 180 x 4 mm, with 15 mm corner "
            "radii, four 6 mm wheel-module mounting holes near each long edge, a "
            "central 80 x 50 mm rectangular electronics access cutout with 8 mm "
            "corner radii, and six 4 mm controller mounting holes; laser-cut from "
            "aluminium sheet; overall 240 x 180 x 4 mm."
        ),
    },
    {
        "id": "gearbox-housing",
        "group": "cross-domain",
        "brief": (
            "A one-piece open-top gearbox housing with 8 mm walls, a 10 mm floor, "
            "two aligned 42 mm bearing bores through the opposite end walls, four "
            "8 mm base mounting holes, and 6 mm outer edge fillets; cast aluminium "
            "then machined; overall 140 x 100 x 85 mm."
        ),
    },
    {
        "id": "timing-pulley",
        "group": "cross-domain",
        "brief": (
            "A timing-belt pulley with 36 evenly spaced axial tooth grooves around "
            "a 60 mm outside tooth diameter, a 16 mm through bore with a 5 mm "
            "keyway, 20 mm toothed face width, and two 2 mm thick retaining flanges "
            "of 64 mm diameter; machined from aluminium; overall 64 x 64 x 24 mm."
        ),
    },
    {
        "id": "linkage-arm",
        "group": "cross-domain",
        "brief": (
            "A single-piece linkage arm with two circular end bosses on 120 mm "
            "centres, both bosses 32 mm outside diameter and 12 mm thick, a 12 mm "
            "bore at one end, a 20 mm bore at the other, and a tapered 14 mm wide "
            "web joining them; machined from aluminium; overall 152 x 32 x 12 mm."
        ),
    },
    {
        "id": "bolt-circle-mounting-plate",
        "group": "cross-domain",
        "brief": (
            "A circular equipment mounting plate with a 120 mm outside diameter, "
            "50 mm central through bore, six 9 mm through holes equally spaced on "
            "a 92 mm bolt circle, and 2 mm chamfers on both outside edges; machined "
            "from mild steel; overall 120 x 120 x 10 mm."
        ),
    },
    {
        "id": "flanged-shaft-coupling-half",
        "group": "simple-unseen",
        "brief": (
            "One half of a flanged shaft coupling: a 90 mm diameter by 12 mm thick "
            "flange, a concentric 44 mm diameter hub extending the total axial "
            "length to 50 mm, a 25 mm through bore with a 7 mm keyway, and six 9 mm "
            "through holes on a 70 mm bolt circle; machined from steel; overall "
            "90 x 90 x 50 mm."
        ),
    },
    {
        "id": "pillow-bearing-block",
        "group": "simple-unseen",
        "brief": (
            "A one-piece pillow bearing block with a 120 x 50 x 12 mm base, two "
            "10 mm base mounting holes on 90 mm centres, a central vertical bearing "
            "boss 60 mm outside diameter and 30 mm thick, and a 30 mm horizontal "
            "through bore; cast iron; overall 120 x 50 x 72 mm."
        ),
    },
    {
        "id": "comb-cable-guide",
        "group": "simple-unseen",
        "brief": (
            "A one-piece comb cable guide with an 80 x 24 x 6 mm base, four 6 mm "
            "wide vertical fingers rising 28 mm above the base, three open-top "
            "14 mm wide cable slots between the fingers, rounded 3 mm finger tips, "
            "and two 5 mm mounting holes through the base; moulded nylon; overall "
            "80 x 24 x 34 mm."
        ),
    },
)

# Cheap reclassification of the historical 0/12 from the retained terminal table
# in LOOP_STATE.md:11479-11492. The original run artifacts are not present, so
# this is explicitly an evidence-table re-derivation rather than a rerun.
HISTORICAL_ZERO_OF_TWELVE_RECLASSIFICATION: dict[str, Any] = {
    "source": "LOOP_STATE.md:11479-11492",
    "original_raw_exit_histogram": {"0": 0, "1": 12},
    "reclassified_failure_histogram": {
        "geometry": 4,
        "planner/capability": 5,
        "infrastructure": 2,
        "verification-path": 1,
    },
    "known_infrastructure": [
        "bracket: unindexed vision-failure receipt path",
        "flanged housing: containment-backed STEP/STL binding",
    ],
    "corrected_successes": 0,
    "corrected_exact_denominator": 10,
    "corrected_p_raw": 0.0,
    "caveat": (
        "Approximate reclassification from retained terminal labels only; original "
        "artifacts are unavailable. The impeller billet/not_verifiable terminal is "
        "classified verification-path, and explicit admission failures are planner/capability."
    ),
}


class RawAuthoringRouter:
    """Delegate model calls without opting into production recipe selection.

    ``GeneratedCadExecutor._route_recipe_selection`` enables recipe selection
    only for the concrete production Router type (or a router explicitly bearing
    the governed selector marker). This proxy bears neither while delegating all
    authoring and audit behavior to the real Router.
    """

    def __init__(self, delegate: Router) -> None:
        self._delegate = delegate

    def __getattr__(self, name: str) -> Any:
        return getattr(self._delegate, name)


_WRITE_LOCK = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _jsonable(child) for key, child in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(child) for child in value]
    if dataclasses.is_dataclass(value):
        return _jsonable(dataclasses.asdict(value))
    to_mapping = getattr(value, "to_mapping", None)
    if callable(to_mapping):
        return _jsonable(to_mapping())
    raw = getattr(value, "__dict__", None)
    if isinstance(raw, dict):
        return _jsonable(raw)
    return repr(value)[:2_000]


def _exception_chain(exc: BaseException) -> list[dict[str, str]]:
    chain: list[dict[str, str]] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(chain) < 12:
        seen.add(id(current))
        chain.append(
            {
                "module": type(current).__module__,
                "type": type(current).__name__,
                "message": str(current)[:8_000],
            }
        )
        current = current.__cause__ or current.__context__
    return chain


def _usage_records(exc: BaseException) -> list[Any]:
    return _jsonable(getattr(exc, "model_usage", ()))


def _failure_text(exc: BaseException, chain: Sequence[Mapping[str, str]]) -> str:
    return "\n".join(
        [str(exc), *(f"{item['module']}.{item['type']}: {item['message']}" for item in chain)]
    ).casefold()


def _classify_failure(
    exc: BaseException,
    chain: Sequence[Mapping[str, str]],
    report: Mapping[str, Any] | None,
) -> tuple[str, str]:
    """Classify only terminal outcomes into the benchmark's four classes."""

    text = _failure_text(exc, chain)
    chain_types = {item["type"].casefold() for item in chain}
    provider_rate_limited = any(
        getattr(item, "provider_rate_limited", False) is True
        for item in _walk_exception_objects(exc)
    )
    infrastructure_markers = (
        "http 429",
        "status 429",
        "ratelimit",
        "rate limit",
        "zainetworkerror",
        "connectionerror",
        "connecttimeout",
        "readtimeout",
        "transport error",
        "provider transport",
        "network error",
        "network unavailable",
        "vision provider",
        "zairesponsecontenterror",
        "deadline elapsed",
        "timed out",
        "timeout exceeded",
        "containmentunavailable",
        "containment_error",
        "containment error",
        "hardlink preflight",
        "hardlink",
        "st_nlink",
        "strong containment is unavailable",
        "requires unavailable strong containment",
        "containment backend is unavailable",
        "sandbox-exec is unavailable",
        "containment-backed step/stl binding",
    )
    if (
        provider_rate_limited
        or any("networkerror" in item or "connectionerror" in item for item in chain_types)
        or any(marker in text for marker in infrastructure_markers)
    ):
        return (
            "infrastructure",
            "provider, transport, deadline, or containment failure prevented a geometry verdict",
        )

    # Publication capability limits are verification-path failures even though
    # the executor truthfully packages them in a CapabilityLimitResult. In
    # particular, material/treatment assertions must never become geometry
    # failures merely because they cannot be established from visible shape.
    verification_path_markers = (
        "canonical export binding is invalid",
        "canonical stl evidence is invalid",
        "canonical requirement verification bindings changed identity",
        "replay digest mismatch",
        "reproducibility proof",
        "construction record",
        "publication gate",
        "before publication",
        "publication-capability-limit",
        "diag-publication-",
        "mandatory assertion",
        "material:",
        "treatment:",
        "artifact changed after",
        "artifact escaped",
        "workspace contains an unindexed path",
        "workspace integrity",
        "verification contract derivation failed",
        "verification adapters are incomplete",
        "publication requires independent canonical",
        "retained source is not bound",
        "executed source differs from the governed",
        "governed patchbundle",
        "tool hash",
    )
    if any(marker in text for marker in verification_path_markers):
        return "verification-path", "canonical binding, replay, workspace, or publication path failed"

    capability_limit = getattr(exc, "capability_limit", None)
    planner_markers = (
        "planning reached a truthful capability limit",
        "repair reached a truthful capability limit",
        "persisted repair budget",
        "repair budget",
        "capability limit",
        "unresolved question",
        "specification conflict",
        "source policy rejected all",
    )
    if isinstance(capability_limit, Mapping) or any(marker in text for marker in planner_markers):
        return "planner/capability", "executor reported an explicit planning or capability limit"

    if report is not None:
        return "geometry", "independent verification report rejected the authored geometry"

    authored_geometry_markers = (
        "generated part did not pass deterministic generation checks",
        "generated-cad authoring produced no executed source",
        "generated source",
        "cadquery",
        "exec_error",
        "driver reported an error",
        "captured exception",
        "source policy",
        "step failed contained single-solid canonicalization",
        "non-manifold",
        "not watertight",
        "invalid solid",
        "omitted source, step, or stl",
    )
    if any(marker in text for marker in authored_geometry_markers):
        return "geometry", "model-authored CAD/source failed execution or deterministic geometry checks"

    return "verification-path", "unclassified executor failure outside an observed geometry verdict"


def _failure_subtype(
    failure_class: str,
    exc: BaseException,
    chain: Sequence[Mapping[str, str]],
    report: Mapping[str, Any] | None,
) -> str:
    text = _failure_text(exc, chain)
    if failure_class == "infrastructure":
        if any(
            marker in text
            for marker in (
                "containmentunavailable",
                "containment_error",
                "containment error",
                "hardlink",
                "st_nlink",
                "strong containment",
                "sandbox-exec",
                "containment-backed",
            )
        ):
            return "containment"
        if any(marker in text for marker in ("429", "ratelimit", "rate limit")):
            return "provider-rate-limit"
        if any(marker in text for marker in ("zairesponsecontenterror", "vision provider")):
            return "vision-provider-protocol"
        if any(marker in text for marker in ("deadline", "timed out", "timeout")):
            return "deadline"
        return "provider-transport"
    if failure_class == "verification-path":
        if any(
            marker in text
            for marker in (
                "before publication",
                "publication-capability-limit",
                "diag-publication-",
                "mandatory assertion",
                "material:",
                "treatment:",
            )
        ):
            return "publication-gate"
        if "replay" in text or "reproducibility" in text or "construction record" in text:
            return "replay-reproducibility"
        if "workspace" in text or "unindexed" in text:
            return "workspace-integrity"
        if "binding" in text or "canonical" in text:
            return "canonical-binding"
        return "verification-other"
    if failure_class == "planner/capability":
        if "source policy rejected all" in text:
            return "authoring-source-policy"
        if "planning" in text or "unresolved" in text or "conflict" in text:
            return "planning"
        if "budget" in text:
            return "repair-budget"
        return "capability-limit"
    if report is not None:
        failed = _failed_report_items(report)
        if failed["failed_checks"]:
            return "measured-geometry"
        if failed["failed_features"]:
            return "visual-geometry"
    if any(marker in text for marker in ("cadquery", "exec_error", "captured exception")):
        return "cad-authoring-execution"
    if any(marker in text for marker in ("watertight", "non-manifold", "invalid solid")):
        return "solid-validity"
    return "geometry-other"


def _walk_exception_objects(exc: BaseException) -> list[BaseException]:
    values: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(values) < 12:
        seen.add(id(current))
        values.append(current)
        current = current.__cause__ or current.__context__
    return values


def _failed_report_items(report: Mapping[str, Any] | None) -> dict[str, list[dict[str, Any]]]:
    failed_features: list[dict[str, Any]] = []
    failed_checks: list[dict[str, Any]] = []
    if isinstance(report, Mapping):
        for item in report.get("feature_inspections") or []:
            if isinstance(item, Mapping) and item.get("status") != "pass":
                failed_features.append(_jsonable(dict(item)))
        for item in report.get("measured_checks") or []:
            if isinstance(item, Mapping) and item.get("status") != "pass":
                failed_checks.append(_jsonable(dict(item)))
    return {"failed_features": failed_features, "failed_checks": failed_checks}


def _repair_assessment(
    failure_class: str,
    exc: BaseException,
    report: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if failure_class != "geometry":
        return None
    failed = _failed_report_items(report)
    feedback: list[str] = []
    numeric_feedback = False
    for item in failed["failed_features"]:
        note = str(item.get("note") or "").strip()
        feedback.append(f"feature {item.get('feature_id')}: {note or item.get('status')}")
        numeric_feedback = numeric_feedback or bool(re.search(r"\d", note))
    for item in failed["failed_checks"]:
        message = str(item.get("message") or "").strip()
        expected = item.get("expected")
        actual = item.get("actual")
        feedback.append(
            f"check {item.get('check_id')}: {message}; expected={expected!r}; actual={actual!r}"
        )
        numeric_feedback = numeric_feedback or actual not in (None, {}, [])
    if numeric_feedback:
        actionability = "high"
    elif feedback:
        actionability = "moderate"
    else:
        message = str(exc)
        if re.search(r"\d", message) and any(
            token in message.casefold()
            for token in ("measured", "expected", "tolerance", "minimum", "maximum")
        ):
            actionability = "high"
        elif any(token in message.casefold() for token in ("error", "failed", "invalid")):
            actionability = "moderate"
        else:
            actionability = "low"
        feedback = [message[:2_000]]
    repairable = bool(getattr(exc, "repairable", True))
    plausible = repairable and actionability in {"high", "moderate"}
    return {
        "executor_marked_repairable": repairable,
        "verification_iteration": report.get("iteration") if isinstance(report, Mapping) else None,
        "verification_max_iterations": (
            report.get("max_iterations") if isinstance(report, Mapping) else None
        ),
        "feedback_observations_available_to_repair": feedback,
        "feedback_actionability": actionability,
        "plausibly_repairable": plausible,
        "basis": (
            "specific failed features/checks or execution diagnostics were available"
            if plausible
            else "feedback was absent/generic or the executor marked the failure non-repairable"
        ),
        **failed,
    }


def _method_sha256(method: Any) -> str:
    return hashlib.sha256(inspect.getsource(method).encode("utf-8")).hexdigest()


def _tree_sha256(roots: Sequence[Path]) -> str:
    digest = hashlib.sha256()
    for root in sorted(roots):
        for path in sorted(root.rglob("*.py")):
            digest.update(str(path.relative_to(root.parent)).encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
    return digest.hexdigest()


def _git(repo_root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    return completed.stdout.strip()


def _recipe_overlap(brief: str) -> list[str]:
    task = build_selection_task(brief)
    words = tuple(re.findall(r"[a-z0-9]+", brief.casefold()))
    padded = " " + " ".join(words) + " "
    return sorted(
        entry.part_family
        for entry in task.catalog
        if entry.selectable
        and " " + " ".join(re.findall(r"[a-z0-9]+", entry.part_family.casefold())) + " "
        in padded
    )


def _clopper_pearson(successes: int, denominator: int, confidence: float = 0.95) -> dict[str, Any]:
    if denominator == 0:
        return {"method": "Clopper-Pearson exact", "confidence": confidence, "lower": None, "upper": None}
    alpha = 1.0 - confidence
    lower = 0.0 if successes == 0 else float(beta.ppf(alpha / 2.0, successes, denominator - successes + 1))
    upper = 1.0 if successes == denominator else float(beta.ppf(1.0 - alpha / 2.0, successes + 1, denominator - successes))
    return {
        "method": "Clopper-Pearson exact",
        "confidence": confidence,
        "lower": lower,
        "upper": upper,
    }


def _planner_cause(record: Mapping[str, Any]) -> str | None:
    if record.get("failure_class") != "planner/capability":
        return None
    exception = record.get("exception")
    message = (
        str(exception.get("message", "")).casefold()
        if isinstance(exception, Mapping)
        else ""
    )
    if "source policy rejected all" in message:
        return "authoring-source-policy-exhausted"
    conflict = "no overlapping feasible value" in message
    unclassified = "has no classified role" in message
    if conflict and unclassified:
        return "dimension-role-conflict-plus-unclassified-role"
    if conflict:
        return "dimension-role-conflict"
    if unclassified:
        return "unclassified-dimension-role"
    return "other-capability-limit"


def _summarize(records: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    ordered = sorted(records, key=lambda item: str(item["brief_id"]))
    histogram = Counter(
        str(item["failure_class"])
        for item in ordered
        if item.get("failure_class") is not None
    )
    subtype_histogram = Counter(
        str(item["failure_subtype"])
        for item in ordered
        if item.get("failure_subtype") is not None
    )
    raw_exit_histogram = Counter(str(item["raw_exit_code"]) for item in ordered)
    classified_outcomes = Counter(str(item["outcome"]) for item in ordered)
    planner_causes = Counter(
        cause for item in ordered if (cause := _planner_cause(item)) is not None
    )
    successes = sum(item.get("outcome") == "success" for item in ordered)
    infrastructure = histogram.get("infrastructure", 0)
    denominator = len(ordered) - infrastructure
    return {
        "scheduled_briefs": len(BRIEFS),
        "completed_briefs": len(ordered),
        "successes": successes,
        "not_attempted_infrastructure": infrastructure,
        "exact_denominator": denominator,
        "p_raw": (None if denominator == 0 else successes / denominator),
        "confidence_interval": _clopper_pearson(successes, denominator),
        "raw_exit_code_histogram": dict(sorted(raw_exit_histogram.items())),
        "raw_exit_code_definition": "0=execute returned; 1=execute raised (before classification)",
        "classified_outcome_histogram": dict(sorted(classified_outcomes.items())),
        "failure_histogram": dict(sorted(histogram.items())),
        "failure_subtype_histogram": dict(sorted(subtype_histogram.items())),
        "planner_cause_histogram": dict(sorted(planner_causes.items())),
        "planner_cause_by_brief": {
            str(item["brief_id"]): cause
            for item in ordered
            if (cause := _planner_cause(item)) is not None
        },
        "publication_gate_blockers": subtype_histogram.get("publication-gate", 0),
        "geometry_repair_tractability": {
            "geometry_failures": histogram.get("geometry", 0),
            "plausibly_repairable": sum(
                bool((item.get("repair_assessment") or {}).get("plausibly_repairable"))
                for item in ordered
                if item.get("failure_class") == "geometry"
            ),
            "not_plausibly_repairable": sum(
                not bool((item.get("repair_assessment") or {}).get("plausibly_repairable"))
                for item in ordered
                if item.get("failure_class") == "geometry"
            ),
        },
    }


def _run_one(
    item: Mapping[str, str],
    *,
    executor: GeneratedCadExecutor,
    measurement_id: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    brief_id = item["id"]
    request = GeneratedCadRequest.from_text(item["brief"])
    started_at = _utc_now()
    start = time.monotonic()
    generation = f"raw-measure-{measurement_id}-{brief_id}"
    execution_id = f"raw-measure-{measurement_id}-{brief_id}-a1"
    try:
        result = executor.execute(
            request.to_payload(),
            generation=generation,
            execution_id=execution_id,
            prior_failure="",
            deadline=time.monotonic() + timeout_seconds,
        )
        usage = _jsonable(
            result.get("output", {})
            .get("execution_provenance", {})
            .get("model_usage", [])
        )
        return {
            "brief_id": brief_id,
            "group": item["group"],
            "brief": item["brief"],
            "overall_size_mm": request.overall_size_mm,
            "request_sha256": request.request_sha256,
            "generation": generation,
            "execution_id": execution_id,
            "execute_calls": 1,
            "started_at": started_at,
            "finished_at": _utc_now(),
            "duration_seconds": round(time.monotonic() - start, 3),
            "raw_exit_code": 0,
            "outcome": "success",
            "counts_in_denominator": True,
            "failure_class": None,
            "failure_subtype": None,
            "classification_basis": None,
            "model_usage": usage,
            "recipe_selection_usage_detected": any(
                isinstance(record, Mapping)
                and record.get("purpose") == "generated_cad_recipe_selection"
                for record in usage
            ),
            "verification_report": _jsonable(result.get("output", {}).get("verification_report")),
            "repair_assessment": None,
            "result": _jsonable(result),
        }
    except BaseException as exc:  # preserve every production-path terminal outcome
        chain = _exception_chain(exc)
        report = getattr(exc, "verification_report", None)
        report_mapping = dict(report) if isinstance(report, Mapping) else None
        failure_class, basis = _classify_failure(exc, chain, report_mapping)
        failure_subtype = _failure_subtype(failure_class, exc, chain, report_mapping)
        usage = _usage_records(exc)
        infrastructure = failure_class == "infrastructure"
        return {
            "brief_id": brief_id,
            "group": item["group"],
            "brief": item["brief"],
            "overall_size_mm": request.overall_size_mm,
            "request_sha256": request.request_sha256,
            "generation": generation,
            "execution_id": execution_id,
            "execute_calls": 1,
            "started_at": started_at,
            "finished_at": _utc_now(),
            "duration_seconds": round(time.monotonic() - start, 3),
            "raw_exit_code": 1,
            "outcome": "not_attempted" if infrastructure else "failure",
            "counts_in_denominator": not infrastructure,
            "failure_class": failure_class,
            "failure_subtype": failure_subtype,
            "classification_basis": basis,
            "exception": {
                "type": type(exc).__name__,
                "module": type(exc).__module__,
                "message": str(exc),
                "chain": chain,
                "traceback": "".join(traceback.format_exception(exc))[-20_000:],
                "repairable": getattr(exc, "repairable", None),
                "capability_limit": _jsonable(getattr(exc, "capability_limit", None)),
            },
            "model_usage": usage,
            "recipe_selection_usage_detected": any(
                isinstance(record, Mapping)
                and record.get("purpose") == "generated_cad_recipe_selection"
                for record in usage
            ),
            "verification_report": _jsonable(report_mapping),
            "repair_assessment": _repair_assessment(
                failure_class,
                exc,
                report_mapping,
            ),
        }


def _write_report(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".partial")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, required=True)
    parser.add_argument("--max-workers", type=int, default=5)
    parser.add_argument("--timeout-seconds", type=float, default=300.0)
    args = parser.parse_args()
    if not 1 <= args.max_workers <= 5:
        parser.error("--max-workers must be between 1 and 5")
    if not math.isfinite(args.timeout_seconds) or args.timeout_seconds <= 0:
        parser.error("--timeout-seconds must be positive and finite")
    if not os.environ.get("ZAI_API_KEY"):
        parser.error("ZAI_API_KEY is required for the production vision path")
    if not os.environ.get("CEREBRAS_API_KEY"):
        parser.error("CEREBRAS_API_KEY is required for production authoring")

    repo_root = Path(__file__).resolve().parents[1]
    work_root = args.work_root.resolve()
    work_root.mkdir(parents=True, exist_ok=False)
    output = args.output.resolve()
    measurement_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    package_roots = (
        repo_root / "packages" / "agent-orchestrator",
        repo_root / "packages" / "cad-runner",
        repo_root / "packages" / "model-router",
        repo_root / "packages" / "recipe-library",
    )
    source_fingerprint_start = _tree_sha256(package_roots)

    overlaps = {item["id"]: _recipe_overlap(item["brief"]) for item in BRIEFS}
    if any(overlaps.values()):
        raise SystemExit(f"brief set overlaps selectable recipe families: {overlaps}")

    real_router = Router(ledger=Ledger(path=work_root / "ledger.json"))
    raw_router = RawAuthoringRouter(real_router)
    executor = GeneratedCadExecutor(
        work_root / "executor",
        artifact_store=ContentAddressedArtifactStore(work_root / "artifacts"),
        router=raw_router,
        verification_capture=ArtifactViewportCapture(),
        verification_inspector=build_vision_inspector(),
        verification_measurements=ArtifactMeasurementRunner(),
    )

    report: dict[str, Any] = {
        "schema_version": "lattice.raw-cad-production-measurement/1",
        "measurement_id": measurement_id,
        "started_at": _utc_now(),
        "finished_at": None,
        "status": "running",
        "scope": {
            "authoring": "raw model-authored CadQuery only",
            "recipe_selection": "disabled by non-governed transparent Router proxy",
            "recipe_composition": "not used",
            "passes_per_brief": 1,
            "outer_retries": 0,
            "production_internal_verification_repair_iterations": executor.verification_max_iterations,
            "production_call_path": [
                "agent_orchestrator.generated_cad.GeneratedCadExecutor.execute",
                "agent_orchestrator.generated_cad.GeneratedCadExecutor._execute_locked",
            ],
            "infrastructure_outcomes": "reported as not_attempted and excluded from denominator",
        },
        "execution_proof": {
            "executor_runtime_type": f"{type(executor).__module__}.{type(executor).__qualname__}",
            "execute_source_sha256": _method_sha256(GeneratedCadExecutor.execute),
            "execute_locked_source_sha256": _method_sha256(GeneratedCadExecutor._execute_locked),
            "raw_router_runtime_type": f"{type(raw_router).__module__}.{type(raw_router).__qualname__}",
            "delegate_router_runtime_type": f"{type(real_router).__module__}.{type(real_router).__qualname__}",
            "recipe_family_overlap_by_brief": overlaps,
        },
        "environment": {
            "python": sys.version,
            "platform": sys.platform,
            "git_head": _git(repo_root, "rev-parse", "HEAD"),
            "git_branch": _git(repo_root, "branch", "--show-current"),
            "git_status_porcelain_sha256": hashlib.sha256(
                _git(repo_root, "status", "--porcelain=v1").encode("utf-8")
            ).hexdigest(),
            "production_source_tree_sha256_start": source_fingerprint_start,
            "production_source_tree_sha256_end": None,
            "production_source_changed_during_measurement": None,
            "lattice_dev_uncontained": os.environ.get("LATTICE_DEV_UNCONTAINED") == "1",
            "api_keys_present": {"cerebras": True, "zai": True},
        },
        "briefs": list(BRIEFS),
        "historical_zero_of_twelve_reclassification": {
            **HISTORICAL_ZERO_OF_TWELVE_RECLASSIFICATION,
            "confidence_interval": _clopper_pearson(0, 10),
        },
        "records": [],
        "summary": _summarize([]),
    }
    _write_report(output, report)

    completed: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.max_workers) as pool:
        futures = {
            pool.submit(
                _run_one,
                item,
                executor=executor,
                measurement_id=measurement_id,
                timeout_seconds=args.timeout_seconds,
            ): item["id"]
            for item in BRIEFS
        }
        for future in concurrent.futures.as_completed(futures):
            record = future.result()
            completed.append(record)
            print(
                f"[{len(completed):02d}/{len(BRIEFS)}] {record['brief_id']}: "
                f"{record['outcome']}"
                + (f" ({record['failure_class']})" if record["failure_class"] else ""),
                flush=True,
            )
            with _WRITE_LOCK:
                report["records"] = sorted(completed, key=lambda row: row["brief_id"])
                report["summary"] = _summarize(completed)
                _write_report(output, report)

    source_fingerprint_end = _tree_sha256(package_roots)
    report["finished_at"] = _utc_now()
    source_changed = source_fingerprint_start != source_fingerprint_end
    report["status"] = "provisional-source-changed" if source_changed else "complete"
    report["measurement_validity"] = {
        "reportable_as_current": not source_changed,
        "source_stable": not source_changed,
        "warning": (
            "Production Python sources changed during execution; this is a start-snapshot "
            "diagnostic only and p_raw must not be quoted as the current rate. Re-run "
            "once the production tree is stable."
            if source_changed
            else None
        ),
    }
    report["records"] = sorted(completed, key=lambda row: row["brief_id"])
    report["summary"] = _summarize(completed)
    report["environment"]["production_source_tree_sha256_end"] = source_fingerprint_end
    report["environment"]["production_source_changed_during_measurement"] = source_changed
    recipe_usage = [
        row["brief_id"] for row in completed if row.get("recipe_selection_usage_detected")
    ]
    report["execution_proof"]["recipe_selection_usage_detected_briefs"] = recipe_usage
    report["execution_proof"]["raw_authoring_assertion_passed"] = not recipe_usage
    _write_report(output, report)

    summary = report["summary"]
    ci = summary["confidence_interval"]
    print(
        "p_raw = "
        f"{summary['p_raw']:.3f} ({summary['successes']}/{summary['exact_denominator']}), "
        f"95% exact CI [{ci['lower']:.3f}, {ci['upper']:.3f}]"
        if summary["p_raw"] is not None
        else "p_raw is undefined (zero attempted denominator)",
        flush=True,
    )
    print(f"failure histogram: {summary['failure_histogram']}", flush=True)
    print(f"report: {output}", flush=True)
    if source_changed:
        print(
            "INVALID AS CURRENT: production sources changed during measurement; "
            "stabilize and re-run.",
            file=sys.stderr,
            flush=True,
        )
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
