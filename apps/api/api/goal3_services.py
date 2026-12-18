"""Truthful adapters between the API transport and integrated Goal 2/Goal 8 services.

The API transport deliberately owns no model, tool, or provider implementation.
This module translates those already-governed services into its small injected
protocols without importing or constructing optional packages at module import.
Factories are lazy: composing services reads configuration only and performs no
model or research call.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import json
import math
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from urllib.parse import urlsplit

from api.assistant import (
    AssistantArtifactDownload,
    AssistantEventSink,
    AssistantEventType,
    CoordinatorAttachment,
    CoordinatorTurn,
)
from api.research import (
    ProviderSearchResponse,
    ProviderSearchResult,
    ResearchGateway,
)
from agent_orchestrator.cad_verification import (
    CANONICAL_VIEW_IDS,
    VerificationContractError,
    truthful_completion_report,
)

_LOGGER = logging.getLogger(__name__)

MAX_ADAPTER_TURNS = 2_048
MAX_COORDINATOR_EVENTS = 2_048
MAX_PUBLIC_IDS = 64
MAX_PUBLIC_MODEL_USAGE = 16
MAX_PUBLIC_PROGRESS_STEPS = MAX_COORDINATOR_EVENTS
MAX_PUBLIC_USD = 1_000_000.0
DEFAULT_CANCEL_WAIT_SECONDS = 8.0
_IDENTIFIER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@+-]{0,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_RENDERABLE_MEDIA = {"step": "model/step", "stl": "model/stl"}
_TURN_STATUS_PHASES = frozenset({"planning", "building", "verifying", "done", "failed"})
_MODEL_USAGE_FIELDS = frozenset(
    {
        "provider",
        "model_id",
        "purpose",
        "input_tokens",
        "output_tokens",
        "input_usd_per_mtok",
        "output_usd_per_mtok",
        "usd",
    }
)
_MODEL_USAGE_USD_ROUNDING_TOLERANCE = 5e-10
_LIVE_VERIFICATION_CONTRACT_VERSION = "lattice.cad-verification/2"


class Goal2Coordinator(Protocol):
    """The synchronous Goal 2 surface used by the adapter."""

    def start_turn(self, text: str, **kwargs: Any) -> object: ...

    def cancel_turn(self, turn_id: str) -> object: ...

    def replay_events(
        self,
        turn_id: str,
        *,
        after_event_id: str | int | None = None,
    ) -> Sequence[Mapping[str, Any]]: ...


class SafeSearchClient(Protocol):
    """The synchronous, bounded Goal 8 search client surface."""

    def search(
        self,
        query: str,
        *,
        count: int = 10,
        request_id: str | None = None,
    ) -> object: ...


CoordinatorFactory = Callable[[], Goal2Coordinator]
SearchClientFactory = Callable[[], SafeSearchClient]
CoordinatorKeyedFactory = Callable[[str, str], object]
SearchKeyedFactory = Callable[[str], object]
AttachmentMapper = Callable[[CoordinatorAttachment], Mapping[str, Any]]
SettingsFactory = Callable[[CoordinatorTurn], Mapping[str, Any]]


@dataclass(slots=True)
class _TurnTask:
    api_turn_id: str
    emit: AssistantEventSink
    done: threading.Event = field(default_factory=threading.Event)
    cancel_requested: threading.Event = field(default_factory=threading.Event)
    cancel_finished: threading.Event = field(default_factory=threading.Event)
    coordinator_turn_id: str | None = None
    coordinator_event_cursor: str | None = None
    total_steps: int = 0
    completed_steps: int = 0
    cancel_started: bool = False
    cancel_outcome: object | None = None
    cancel_error: Exception | None = None
    worker: threading.Thread | None = None


def _bounded_public_integer(
    value: object,
    *,
    minimum: int,
    maximum: int,
) -> int | None:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= maximum
    ):
        return None
    return value


def _bounded_nonnegative_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    if not math.isfinite(result) or not 0 <= result <= MAX_PUBLIC_USD:
        return None
    return result


def _bounded_usage_identity(value: object) -> str | None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or "\x00" in value
        or len(value.encode("utf-8")) > 128
    ):
        return None
    return value


def _bounded_model_usage(value: object) -> list[dict[str, Any]] | None:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PUBLIC_MODEL_USAGE:
        return None
    projected: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) != _MODEL_USAGE_FIELDS:
            return None
        provider = _bounded_usage_identity(item.get("provider"))
        model_id = _bounded_usage_identity(item.get("model_id"))
        purpose = _bounded_usage_identity(item.get("purpose"))
        input_tokens = _bounded_public_integer(
            item.get("input_tokens"),
            minimum=0,
            maximum=10**9,
        )
        output_tokens = _bounded_public_integer(
            item.get("output_tokens"),
            minimum=0,
            maximum=10**9,
        )
        input_rate = _bounded_nonnegative_number(item.get("input_usd_per_mtok"))
        output_rate = _bounded_nonnegative_number(item.get("output_usd_per_mtok"))
        advertised_usd = _bounded_nonnegative_number(item.get("usd"))
        if (
            provider is None
            or model_id is None
            or purpose is None
            or input_tokens is None
            or output_tokens is None
            or input_rate is None
            or output_rate is None
            or advertised_usd is None
        ):
            return None
        raw_computed_usd = (
            input_tokens * input_rate + output_tokens * output_rate
        ) / 1_000_000
        if not math.isfinite(raw_computed_usd) or raw_computed_usd > MAX_PUBLIC_USD:
            return None
        computed_usd = round(raw_computed_usd, 9)
        if not math.isclose(
            advertised_usd,
            computed_usd,
            rel_tol=0,
            abs_tol=_MODEL_USAGE_USD_ROUNDING_TOLERANCE,
        ):
            return None
        projected.append(
            {
                "provider": provider,
                "model_id": model_id,
                "purpose": purpose,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "input_usd_per_mtok": input_rate,
                "output_usd_per_mtok": output_rate,
                "usd": computed_usd,
            }
        )
    return projected


def _canonical_model_usage_total(model_usage: Sequence[Mapping[str, Any]]) -> float:
    raw_rows = (
        (
            item["input_tokens"] * item["input_usd_per_mtok"]
            + item["output_tokens"] * item["output_usd_per_mtok"]
        )
        / 1_000_000
        for item in model_usage
    )
    return round(sum(raw_rows), 9)


def _emit_turn_status(
    task: _TurnTask,
    *,
    phase: str,
    cost_usd: object | None = None,
    model_usage: object | None = None,
) -> None:
    """Emit a bounded ``turn_status`` event for the native status cluster.

    Carries real BuildPlan step progress (determinate progress bar + ETA) and, at
    completion, the real summed cost from the verification report. It never
    estimates: ``cost_usd`` / ``model_usage`` are omitted until actually reported,
    so the UI shows a cost only once real usage exists.
    """

    if phase not in _TURN_STATUS_PHASES:
        raise ValueError("turn status phase is invalid")
    completed_steps = _bounded_public_integer(
        task.completed_steps,
        minimum=0,
        maximum=MAX_PUBLIC_PROGRESS_STEPS,
    )
    total_steps = _bounded_public_integer(
        task.total_steps,
        minimum=0,
        maximum=MAX_PUBLIC_PROGRESS_STEPS,
    )
    if (
        completed_steps is None
        or total_steps is None
        or completed_steps > total_steps
    ):
        completed_steps = 0
        total_steps = 0
    status: dict[str, Any] = {
        "phase": phase,
        "completed_steps": completed_steps,
        "total_steps": total_steps,
    }
    projected_cost = _bounded_nonnegative_number(cost_usd)
    projected_usage = _bounded_model_usage(model_usage)
    if cost_usd is not None and model_usage is not None:
        # Mirror VerificationReport.total_cost_usd: sum the validated raw rows,
        # then round the total once. Summing the independently rounded public row
        # costs can drift at both six-decimal midpoints and extreme public bounds.
        if (
            projected_cost is None
            or projected_usage is None
            or not math.isclose(
                _canonical_model_usage_total(projected_usage),
                projected_cost,
                rel_tol=0,
                abs_tol=_MODEL_USAGE_USD_ROUNDING_TOLERANCE,
            )
        ):
            projected_cost = None
            projected_usage = None
    if projected_cost is not None:
        status["cost_usd"] = round(projected_cost, 6)
    if projected_usage is not None:
        status["model_usage"] = projected_usage
    task.emit(AssistantEventType.TURN_STATUS, status)


def _object_mapping(value: object, *, label: str) -> dict[str, Any]:
    if isinstance(value, Mapping):
        mapped = dict(value)
    elif callable(getattr(value, "to_dict", None)):
        mapped = value.to_dict()
    elif callable(getattr(value, "model_dump", None)):
        mapped = value.model_dump(mode="json")
    else:
        mapped = {
            name: getattr(value, name)
            for name in (
                "artifact_ids",
                "conversation_id",
                "evidence_ids",
                "generation",
                "question_ids",
                "status",
                "turn_id",
                "unmet_requirements",
                "validation_ids",
                "verification_report",
            )
            if hasattr(value, name)
        }
    if not isinstance(mapped, dict):
        raise TypeError(f"{label} must be an object")
    try:
        json.dumps(mapped, allow_nan=False, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise TypeError(f"{label} must contain bounded JSON") from exc
    return mapped


def _bounded_identifier(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not _IDENTIFIER.fullmatch(value)
        or len(value.encode("utf-8")) > 128
    ):
        raise ValueError(f"{label} is invalid")
    return value


def _bounded_identifier_count(value: object) -> int:
    if not isinstance(value, list) or len(value) > MAX_PUBLIC_PROGRESS_STEPS:
        return 0
    seen: set[str] = set()
    for item in value:
        try:
            identifier = _bounded_identifier(item, label="progress node identifier")
        except ValueError:
            return 0
        if identifier in seen:
            return 0
        seen.add(identifier)
    return len(value)


def _bounded_ids(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value[:MAX_PUBLIC_IDS]:
        try:
            identifier = _bounded_identifier(item, label="coordinator result identifier")
        except ValueError:
            continue
        if identifier not in result:
            result.append(identifier)
    return result


_UNMET_REQUIREMENT_CODES = frozenset(
    {
        "contradictory_spec",
        "helper_unimplemented",
        "invalid_feature",
        "missing_feature_node",
        "unsupported_feature",
    }
)


def _bounded_unmet_requirement_ids(value: object) -> list[str]:
    """Return raw requirement IDs only from complete, bounded unmet records."""

    if not isinstance(value, (list, tuple)) or not value or len(value) > MAX_PUBLIC_IDS:
        return []
    requirement_ids: list[str] = []
    for item in value:
        if not isinstance(item, Mapping) or set(item) != {
            "requirement_id",
            "code",
            "message",
            "node_ids",
        }:
            return []
        requirement_id = _safe_optional_id(item.get("requirement_id"))
        code = item.get("code")
        message = item.get("message")
        message = message.strip() if isinstance(message, str) else None
        node_ids = item.get("node_ids")
        if (
            requirement_id is None
            or code not in _UNMET_REQUIREMENT_CODES
            or not message
            or "\x00" in message
            or len(message) > 2_000
            or not isinstance(node_ids, (list, tuple))
            or len(node_ids) > 256
            or any(_safe_optional_id(node_id) is None for node_id in node_ids)
        ):
            return []
        if requirement_id not in requirement_ids:
            requirement_ids.append(requirement_id)
    return requirement_ids


def _live_verification_report(value: object):
    """Validate one report emitted by the current live coordinator producer."""

    version = value.get("contract_version") if isinstance(value, Mapping) else None
    if version != _LIVE_VERIFICATION_CONTRACT_VERSION:
        raise VerificationContractError(
            "Goal2AssistantAdapter rejected live coordinator producer report: "
            f"contract_version must be {_LIVE_VERIFICATION_CONTRACT_VERSION}, "
            f"got {version!r}"
        )
    return truthful_completion_report(value)


def _public_verification_failure_ids(missing_or_failed: Sequence[str]) -> list[str]:
    """Project canonical feature gaps to the raw IDs expected by native clients."""

    projected: list[str] = []
    for gap in missing_or_failed:
        public = gap
        if gap.startswith("feature:") and gap.endswith(":fail"):
            feature_id = gap.removeprefix("feature:").removesuffix(":fail")
            if _safe_optional_id(feature_id) is not None:
                public = feature_id
        if public not in projected:
            projected.append(public)
    return projected


def _default_attachment_mapping(attachment: CoordinatorAttachment) -> Mapping[str, Any]:
    ref = attachment.ref
    provenance: dict[str, Any] = {
        "kind": ref.kind,
        "source": "api_content_addressed_upload",
    }
    if attachment.untrusted_text is not None:
        provenance["untrusted_text_sha256"] = hashlib.sha256(
            attachment.untrusted_text.encode("utf-8")
        ).hexdigest()
    return {
        "id": ref.attachment_id,
        "name": ref.display_filename,
        "media_type": ref.media_type,
        "sha256": ref.sha256,
        "size_bytes": ref.size_bytes,
        "provenance": provenance,
    }


def _default_settings(turn: CoordinatorTurn) -> Mapping[str, Any]:
    return {
        "mode": turn.request.mode,
        "allow_research": turn.request.allow_web_search,
        # FullPlanAuthorer and the production Cerebras client both reserve
        # 8,192 completion tokens for whole-plan JSON. Supplying the older
        # coordinator default of 2,048 truncates multi-feature CAD plans.
        "max_tokens": 8_192,
        # The integrated registry contains 45 tools. Host composition may
        # narrow this with a trusted settings factory; client-provided
        # engineering settings are never treated as capability or approval
        # policy.
        "max_visible_tools": 45,
    }


def _conversation_id(turn: CoordinatorTurn) -> str:
    request = turn.request
    material = "\x1f".join(
        (
            request.workspace_id or "",
            request.project_id or "",
            request.conversation_id,
        )
    )
    return f"conv-{hashlib.sha256(material.encode('utf-8')).hexdigest()[:24]}"


class Goal2AssistantAdapter:
    """Run synchronous Goal 2 turns off-request with bounded cancellation truth.

    ``launch_turn`` returns after starting a daemon worker. The API/coordinator
    ID mapping is recorded as soon as Goal 2 returns its durable outcome.
    Cancellation never reports quiescence until the worker and any synchronous
    Goal 2 cancellation call have both returned. A timeout therefore remains a
    fail-closed cancellation error instead of a false ``canceled`` event.
    """

    def __init__(
        self,
        coordinator: Goal2Coordinator | None = None,
        *,
        coordinator_factory: CoordinatorFactory | None = None,
        attachment_mapper: AttachmentMapper = _default_attachment_mapping,
        settings_factory: SettingsFactory = _default_settings,
        cancel_wait_seconds: float = DEFAULT_CANCEL_WAIT_SECONDS,
        max_turn_records: int = MAX_ADAPTER_TURNS,
        generated_cad_configured: bool = False,
    ) -> None:
        if coordinator is None and coordinator_factory is None:
            raise ValueError("a Goal 2 coordinator or factory is required")
        if coordinator is not None and coordinator_factory is not None:
            raise ValueError("configure either a coordinator or a coordinator factory")
        if not callable(attachment_mapper) or not callable(settings_factory):
            raise TypeError("adapter mappers must be callable")
        if not isinstance(generated_cad_configured, bool):
            raise TypeError("generated_cad_configured must be boolean")
        if (
            isinstance(cancel_wait_seconds, bool)
            or not isinstance(cancel_wait_seconds, (int, float))
            or not 0 < cancel_wait_seconds <= 10
        ):
            raise ValueError("cancel_wait_seconds must be within 0..10")
        if (
            isinstance(max_turn_records, bool)
            or not isinstance(max_turn_records, int)
            or not 1 <= max_turn_records <= MAX_ADAPTER_TURNS
        ):
            raise ValueError("max_turn_records is outside its hard bound")
        self._coordinator_value = coordinator
        self._coordinator_factory = coordinator_factory
        self._attachment_mapper = attachment_mapper
        self._settings_factory = settings_factory
        self._cancel_wait_seconds = float(cancel_wait_seconds)
        self._max_turn_records = max_turn_records
        self._generated_cad_configured = generated_cad_configured
        self._lock = threading.RLock()
        self._factory_lock = threading.Lock()
        self._execution_lock = threading.Lock()
        self._tasks: OrderedDict[str, _TurnTask] = OrderedDict()
        self._coordinator_to_api: dict[str, str] = {}

    def launch_turn(self, turn: CoordinatorTurn, emit: AssistantEventSink) -> None:
        if not isinstance(turn, CoordinatorTurn):
            raise TypeError("turn must be an API CoordinatorTurn")
        if not callable(emit):
            raise TypeError("emit must be callable")
        with self._lock:
            if turn.turn_id in self._tasks:
                raise ValueError("API assistant turn was already launched")
            self._prune_finished_locked()
            if len(self._tasks) >= self._max_turn_records:
                raise RuntimeError("assistant adapter turn registry is full")
            task = _TurnTask(api_turn_id=turn.turn_id, emit=emit)
            worker = threading.Thread(
                target=self._run_turn,
                args=(task, turn),
                name=f"lattice-goal2-{turn.turn_id[:24]}",
                daemon=True,
            )
            task.worker = worker
            self._tasks[turn.turn_id] = task
        try:
            worker.start()
        except Exception:
            with self._lock:
                self._tasks.pop(turn.turn_id, None)
            raise

    def cancel_turn(self, api_turn_id: str) -> None:
        with self._lock:
            task = self._tasks.get(api_turn_id)
            if task is None:
                raise ValueError("API assistant turn is not owned by this adapter")
            task.cancel_requested.set()
            coordinator_turn_id = task.coordinator_turn_id
        if coordinator_turn_id is not None:
            self._start_cancel(task, coordinator_turn_id)
        deadline = time.monotonic() + self._cancel_wait_seconds
        if not task.done.wait(max(0.0, deadline - time.monotonic())):
            raise TimeoutError("Goal 2 turn did not become quiescent before the deadline")
        with self._lock:
            cancel_started = task.cancel_started
        if cancel_started and not task.cancel_finished.wait(
            max(0.0, deadline - time.monotonic())
        ):
            raise TimeoutError("Goal 2 cancellation did not finish before the deadline")
        if task.cancel_error is not None:
            raise RuntimeError("Goal 2 cancellation failed safely") from task.cancel_error

    def resume_clarification(
        self,
        api_turn_id: str,
        clarification_id: str,
        answer: Any,
        *,
        idempotency_scope: str,
        request_fingerprint: str,
    ) -> None:
        """Claim an answer durably, then resume Goal 2 off-request."""

        clarification_id = _bounded_identifier(
            clarification_id,
            label="clarification ID",
        )
        if not _SHA256.fullmatch(idempotency_scope) or not _SHA256.fullmatch(
            request_fingerprint
        ):
            raise ValueError("clarification idempotency binding is invalid")
        with self._lock:
            task = self._tasks.get(api_turn_id)
            if task is None or task.coordinator_turn_id is None:
                raise ValueError("API assistant turn has no resumable Goal 2 owner")
            if not task.done.is_set() or (
                task.worker is not None and task.worker.is_alive()
            ):
                raise RuntimeError("Goal 2 turn is still active")
            if task.cancel_requested.is_set():
                raise RuntimeError("Goal 2 turn is canceling")
            resume = getattr(self._coordinator(), "answer_clarification", None)
            if not callable(resume):
                raise RuntimeError("Goal 2 clarification resume is unavailable")
            task.emit(
                AssistantEventType.CLARIFICATION_SUBMITTED,
                {
                    "clarification_id": clarification_id,
                    "idempotency_scope": idempotency_scope,
                    "request_fingerprint": request_fingerprint,
                },
            )
            task.done.clear()
            worker = threading.Thread(
                target=self._run_clarification,
                args=(task, clarification_id, answer),
                name=f"lattice-goal2-clarify-{api_turn_id[:20]}",
                daemon=True,
            )
            task.worker = worker
        try:
            worker.start()
        except Exception:
            task.done.set()
            try:
                task.emit(
                    AssistantEventType.FAILED,
                    {
                        "code": "clarification_resume_failed",
                        "message": "The clarification could not be resumed safely.",
                    },
                )
            except Exception:
                pass
            raise

    def coordinator_turn_id(self, api_turn_id: str) -> str | None:
        """Return the durable Goal 2 ID associated with an API turn, if known."""

        with self._lock:
            task = self._tasks.get(api_turn_id)
            return None if task is None else task.coordinator_turn_id

    def api_turn_id(self, coordinator_turn_id: str) -> str | None:
        with self._lock:
            return self._coordinator_to_api.get(coordinator_turn_id)

    def artifact_references(self, api_turn_id: str) -> tuple[dict[str, Any], ...]:
        """Return bounded public renderable metadata for one API-owned turn."""

        coordinator_turn_id = self._coordinator_id_for_api_turn(api_turn_id)
        hook = getattr(self._coordinator(), "artifact_references", None)
        if hook is None:
            return ()
        if not callable(hook):
            raise TypeError("Goal 2 artifact reference hook is invalid")
        raw = hook(coordinator_turn_id)
        if not isinstance(raw, (list, tuple)) or len(raw) > MAX_PUBLIC_IDS:
            raise TypeError("Goal 2 artifact references are invalid")
        references: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw:
            reference = _renderable_artifact_reference(item)
            artifact_id = reference["artifact_id"]
            if artifact_id in seen:
                raise TypeError("Goal 2 artifact references contain duplicates")
            seen.add(artifact_id)
            references.append(reference)
        return tuple(references)

    def generated_cad_capability(self) -> Mapping[str, Any]:
        """Forward the bounded generated-CAD capability from Goal 2."""

        # Capability discovery must not defeat the adapter's lazy-composition
        # contract by constructing the full production coordinator (including
        # containment probes) before the first turn.  Once a turn has caused
        # construction, forward the coordinator's exact live capability.
        with self._factory_lock:
            coordinator = self._coordinator_value
        if coordinator is None:
            return {
                "available": False,
                "configured": self._generated_cad_configured,
                "containment_available": False,
                "experimental": False,
                "opt_in_prefix": None,
                "reason_code": (
                    "generated_cad_coordinator_not_initialized"
                    if self._generated_cad_configured
                    else "generated_engineering_workbench_disabled"
                ),
                "scope": "project_local_generated_engineering_code",
                "standard_fallback": True,
            }
        hook = getattr(coordinator, "generated_cad_capability", None)
        if not callable(hook):
            return {
                "available": False,
                "configured": False,
                "containment_available": False,
                "experimental": False,
                "opt_in_prefix": None,
                "reason_code": "generated_cad_adapters_unavailable",
                "scope": "project_local_generated_engineering_code",
                "standard_fallback": True,
            }
        value = hook()
        if not isinstance(value, Mapping):
            raise TypeError("Goal 2 generated-CAD capability is invalid")
        return value

    def read_artifact(
        self,
        api_turn_id: str,
        artifact_id: str,
        expected_sha256: str,
    ) -> AssistantArtifactDownload:
        """Read bytes only after API-turn, generation, and hash ownership checks."""

        reference = next(
            (
                item
                for item in self.artifact_references(api_turn_id)
                if item["artifact_id"] == artifact_id
                and item["sha256"] == expected_sha256
            ),
            None,
        )
        if reference is None:
            raise ValueError("assistant artifact is not owned by this API turn")
        coordinator_turn_id = self._coordinator_id_for_api_turn(api_turn_id)
        hook = getattr(self._coordinator(), "read_artifact", None)
        if not callable(hook):
            raise RuntimeError("Goal 2 artifact reader is unavailable")
        content = hook(
            coordinator_turn_id,
            artifact_id,
            expected_sha256,
            reference["generation"],
        )
        return AssistantArtifactDownload(content=content, **reference)

    def _coordinator_id_for_api_turn(self, api_turn_id: str) -> str:
        with self._lock:
            task = self._tasks.get(api_turn_id)
            coordinator_turn_id = None if task is None else task.coordinator_turn_id
        if coordinator_turn_id is None:
            raise ValueError("API assistant turn has no Goal 2 artifact owner")
        return coordinator_turn_id

    def _coordinator(self) -> Goal2Coordinator:
        with self._factory_lock:
            coordinator = self._coordinator_value
            if coordinator is None:
                factory = self._coordinator_factory
                assert factory is not None
                coordinator = factory()
                self._coordinator_value = coordinator
        for method in ("start_turn", "cancel_turn", "replay_events"):
            if not callable(getattr(coordinator, method, None)):
                raise TypeError(f"Goal 2 coordinator must expose {method}(...)")
        return coordinator

    def _run_turn(self, task: _TurnTask, turn: CoordinatorTurn) -> None:
        try:
            task.emit(AssistantEventType.PLANNING, {"phase": "intake_recorded"})
            attachments = [
                dict(self._attachment_mapper(attachment))
                for attachment in turn.attachments
            ]
            settings = dict(self._settings_factory(turn))
            facts = dict(turn.request.engineering_settings or {})
            start_kwargs = {
                "conversation_id": _conversation_id(turn),
                "attachments": attachments,
                "facts": facts,
                "settings": settings,
            }
            while not self._execution_lock.acquire(timeout=0.05):
                if task.cancel_requested.is_set():
                    task.emit(
                        AssistantEventType.CANCELED,
                        {"reason": "canceled_before_coordinator_start"},
                    )
                    return
            try:
                if task.cancel_requested.is_set():
                    task.emit(
                        AssistantEventType.CANCELED,
                        {"reason": "canceled_before_coordinator_start"},
                    )
                    return
                coordinator = self._coordinator()
                observed_start = getattr(coordinator, "start_turn_observed", None)
                if callable(observed_start):
                    outcome = observed_start(
                        turn.request.message,
                        on_turn_started=lambda turn_id: self._bind_coordinator_id(
                            task,
                            turn_id,
                        ),
                        **start_kwargs,
                    )
                else:
                    outcome = coordinator.start_turn(
                        turn.request.message,
                        **start_kwargs,
                    )
            finally:
                self._execution_lock.release()
            outcome_map = _object_mapping(outcome, label="Goal 2 turn outcome")
            coordinator_turn_id = _bounded_identifier(
                outcome_map.get("turn_id"),
                label="Goal 2 turn ID",
            )
            self._bind_coordinator_id(task, coordinator_turn_id)

            outcome_map = self._reconcile_cancellation(
                task,
                coordinator_turn_id,
                outcome_map,
            )

            events = coordinator.replay_events(coordinator_turn_id)
            if (
                isinstance(events, (str, bytes))
                or not isinstance(events, Sequence)
                or len(events) > MAX_COORDINATOR_EVENTS
            ):
                raise TypeError("Goal 2 replay returned an invalid event sequence")
            outcome_map = self._reconcile_cancellation(
                task,
                coordinator_turn_id,
                outcome_map,
            )
            for event in events:
                if task.cancel_requested.is_set():
                    outcome_map = self._reconcile_cancellation(
                        task,
                        coordinator_turn_id,
                        outcome_map,
                    )
                    break
                self._emit_replayed(task, event)
            task.coordinator_event_cursor = (
                _coordinator_cursor(events, outcome_map)
                or task.coordinator_event_cursor
            )
            with self._lock:
                canceled_before_terminal = task.cancel_requested.is_set()
                if not canceled_before_terminal:
                    self._emit_outcome(task, outcome_map)
            if canceled_before_terminal:
                outcome_map = self._reconcile_cancellation(
                    task,
                    coordinator_turn_id,
                    outcome_map,
                )
                with self._lock:
                    self._emit_outcome(task, outcome_map)
        except Exception as exc:
            # The generic message below is all the UI ever showed, and the real
            # exception was discarded entirely -- not even logged. A prompt that
            # failed here was indistinguishable from any other failure. Record
            # the actual cause before degrading to the safe message.
            _LOGGER.exception("integrated assistant coordinator failed: %r", exc)
            detail = f"{type(exc).__name__}: {exc}"[:400]
            try:
                task.emit(
                    AssistantEventType.FAILED,
                    {
                        "code": "coordinator_failed",
                        "message": "The integrated assistant failed safely.",
                        "detail": detail,
                    },
                )
            except Exception:
                pass
        finally:
            task.done.set()

    def _run_clarification(
        self,
        task: _TurnTask,
        clarification_id: str,
        answer: Any,
    ) -> None:
        try:
            while not self._execution_lock.acquire(timeout=0.05):
                if task.cancel_requested.is_set():
                    task.emit(
                        AssistantEventType.CANCELED,
                        {"reason": "canceled_before_clarification_resume"},
                    )
                    return
            try:
                if task.cancel_requested.is_set():
                    task.emit(
                        AssistantEventType.CANCELED,
                        {"reason": "canceled_before_clarification_resume"},
                    )
                    return
                coordinator = self._coordinator()
                resume = getattr(coordinator, "answer_clarification", None)
                if not callable(resume):
                    raise RuntimeError("Goal 2 clarification resume is unavailable")
                coordinator_turn_id = task.coordinator_turn_id
                assert coordinator_turn_id is not None
                outcome = resume(
                    coordinator_turn_id,
                    clarification_id,
                    answer,
                    provenance={"actor": "owner", "source": "native_assistant"},
                )
            finally:
                self._execution_lock.release()
            outcome_map = _object_mapping(
                outcome,
                label="Goal 2 clarification outcome",
            )
            returned_turn_id = _bounded_identifier(
                outcome_map.get("turn_id"),
                label="Goal 2 turn ID",
            )
            coordinator_turn_id = task.coordinator_turn_id
            if returned_turn_id != coordinator_turn_id:
                raise RuntimeError("Goal 2 changed turn identity while resuming")
            outcome_map = self._reconcile_cancellation(
                task,
                returned_turn_id,
                outcome_map,
            )
            events = self._coordinator().replay_events(
                returned_turn_id,
                after_event_id=task.coordinator_event_cursor,
            )
            if (
                isinstance(events, (str, bytes))
                or not isinstance(events, Sequence)
                or len(events) > MAX_COORDINATOR_EVENTS
            ):
                raise TypeError("Goal 2 replay returned an invalid event sequence")
            for event in events:
                if task.cancel_requested.is_set():
                    outcome_map = self._reconcile_cancellation(
                        task,
                        returned_turn_id,
                        outcome_map,
                    )
                    break
                self._emit_replayed(task, event)
            task.coordinator_event_cursor = (
                _coordinator_cursor(events, outcome_map)
                or task.coordinator_event_cursor
            )
            self._emit_outcome(task, outcome_map)
        except Exception:
            try:
                task.emit(
                    AssistantEventType.FAILED,
                    {
                        "code": "clarification_resume_failed",
                        "message": "The clarification could not be resumed safely.",
                    },
                )
            except Exception:
                pass
        finally:
            task.done.set()

    def _start_cancel(self, task: _TurnTask, coordinator_turn_id: str) -> None:
        with self._lock:
            if task.cancel_started:
                return
            task.cancel_started = True

        def invoke() -> None:
            try:
                task.cancel_outcome = _validated_cancellation_outcome(
                    self._coordinator().cancel_turn(coordinator_turn_id),
                    coordinator_turn_id=coordinator_turn_id,
                )
            except Exception as exc:
                task.cancel_error = exc
            finally:
                task.cancel_finished.set()

        threading.Thread(
            target=invoke,
            name=f"lattice-goal2-cancel-{task.api_turn_id[:16]}",
            daemon=True,
        ).start()

    def _reconcile_cancellation(
        self,
        task: _TurnTask,
        coordinator_turn_id: str,
        outcome: dict[str, Any],
    ) -> dict[str, Any]:
        if not task.cancel_requested.is_set():
            return outcome
        self._start_cancel(task, coordinator_turn_id)
        task.cancel_finished.wait()
        if task.cancel_error is not None:
            raise RuntimeError("Goal 2 cancellation failed safely")
        if task.cancel_outcome is None:
            return outcome
        return dict(task.cancel_outcome)

    def _bind_coordinator_id(self, task: _TurnTask, value: object) -> None:
        coordinator_turn_id = _bounded_identifier(value, label="Goal 2 turn ID")
        with self._lock:
            owner = self._coordinator_to_api.get(coordinator_turn_id)
            if owner is not None and owner != task.api_turn_id:
                raise RuntimeError("Goal 2 reused a turn ID across API turns")
            if (
                task.coordinator_turn_id is not None
                and task.coordinator_turn_id != coordinator_turn_id
            ):
                raise RuntimeError("Goal 2 changed the durable turn ID during execution")
            task.coordinator_turn_id = coordinator_turn_id
            self._coordinator_to_api[coordinator_turn_id] = task.api_turn_id
            cancel_requested = task.cancel_requested.is_set()
        if cancel_requested:
            self._start_cancel(task, coordinator_turn_id)
            task.cancel_finished.wait()
            if task.cancel_error is not None:
                raise RuntimeError("Goal 2 cancellation failed safely")

    @staticmethod
    def _emit_replayed(task: _TurnTask, value: object) -> None:
        if not isinstance(value, Mapping):
            raise TypeError("Goal 2 replay event must be an object")
        kind = value.get("kind")
        payload = value.get("payload")
        if not isinstance(kind, str) or not isinstance(payload, Mapping):
            raise TypeError("Goal 2 replay event has an invalid schema")

        event_type: AssistantEventType | None = None
        public: dict[str, Any] = {}
        if kind == "plan_created":
            event_type = AssistantEventType.PLANNING
            public = {
                "phase": "plan_created",
                "node_count": _bounded_identifier_count(payload.get("node_ids")),
            }
        elif kind == "build_plan_authored":
            event_type = AssistantEventType.PLANNING
            public = {
                "phase": "build_plan_authored",
                "feature_node_count": _bounded_public_integer(
                    payload.get("feature_node_count"),
                    minimum=0,
                    maximum=MAX_PUBLIC_PROGRESS_STEPS,
                ),
            }
        elif kind == "generated_cad_authored":
            event_type = AssistantEventType.PLANNING
            public = {
                "phase": "generated_cad_authored",
                "attempt": _bounded_public_integer(
                    payload.get("attempt"),
                    minimum=1,
                    maximum=10,
                ),
            }
        elif kind == "plan_execution_started":
            event_type = AssistantEventType.TOOL_STARTED
            public = {"phase": "plan_execution"}
        elif kind == "tool_call_started":
            event_type = AssistantEventType.TOOL_STARTED
            public = {
                "tool_id": _safe_optional_id(payload.get("tool_id")),
                "node_id": _safe_optional_id(payload.get("node_id")),
            }
        elif kind == "tool_call_completed":
            event_type = AssistantEventType.TOOL_FINISHED
            public = {
                "node_id": _safe_optional_id(payload.get("node_id")),
                "status": _safe_status(payload.get("status")),
                "artifact_ids": _bounded_ids(payload.get("artifact_ids")),
                "evidence_ids": _bounded_ids(payload.get("evidence_ids")),
            }
        elif kind == "tool_call_failed":
            event_type = AssistantEventType.TOOL_FINISHED
            public = {
                "node_id": _safe_optional_id(payload.get("node_id")),
                "status": "failed",
            }
        elif kind == "repair_requested":
            event_type = AssistantEventType.TOOL_PROGRESS
            attempt = payload.get("attempt")
            max_attempts = payload.get("max_attempts")
            public = {
                "phase": "repair_requested",
                "attempt": attempt
                if isinstance(attempt, int) and not isinstance(attempt, bool) and 1 <= attempt <= 10
                else None,
                "max_attempts": max_attempts
                if isinstance(max_attempts, int)
                and not isinstance(max_attempts, bool)
                and 1 <= max_attempts <= 10
                else None,
                "reason": _bounded_public_text(payload.get("reason"), max_bytes=500),
            }
        elif kind == "dfma_evaluated":
            event_type = AssistantEventType.VALIDATION
            public = {"validation_ids": _bounded_ids(payload.get("validation_ids"))}
        elif kind == "verification_progress":
            completed_views = _bounded_public_integer(
                payload.get("completed_views"),
                minimum=0,
                maximum=len(CANONICAL_VIEW_IDS),
            )
            total_views = _bounded_public_integer(
                payload.get("total_views"),
                minimum=len(CANONICAL_VIEW_IDS),
                maximum=len(CANONICAL_VIEW_IDS),
            )
            if (
                completed_views is not None
                and total_views is not None
                and completed_views <= total_views
            ):
                event_type = AssistantEventType.TOOL_PROGRESS
                view_id = payload.get("view_id")
                public = {
                    "phase": "verification_progress",
                    "completed_views": completed_views,
                    "total_views": total_views,
                    "iteration": _bounded_public_integer(
                        payload.get("iteration"),
                        minimum=1,
                        maximum=5,
                    ),
                    "view_id": view_id if view_id in CANONICAL_VIEW_IDS else None,
                }
        elif kind == "verification_completed":
            event_type = AssistantEventType.VALIDATION
            status = payload.get("status")
            public = {
                "phase": "verification_completed",
                "status": (
                    status
                    if isinstance(status, str) and status in {"pass", "fail"}
                    else None
                ),
                "iteration": _bounded_public_integer(
                    payload.get("iteration"),
                    minimum=1,
                    maximum=5,
                ),
                "missing_or_failed_count": _bounded_public_integer(
                    payload.get("missing_or_failed_count"),
                    minimum=0,
                    maximum=MAX_PUBLIC_PROGRESS_STEPS,
                ),
            }
        if event_type is not None:
            task.emit(event_type, {key: item for key, item in public.items() if item is not None})
        # Track one observable wrapper call for both authored CAD routes and
        # surface it as turn_status so the native status cluster shows a
        # determinate progress bar + ETA. Cost remains absent unless a
        # coordinator event explicitly carries settled usage.
        if kind == "plan_created":
            node_count = public.get("node_count", 0)
            task.total_steps = node_count if isinstance(node_count, int) and node_count > 0 else 0
            task.completed_steps = 0
            _emit_turn_status(task, phase="building")
        elif kind == "build_plan_authored":
            task.total_steps = 1
            task.completed_steps = 0
            _emit_turn_status(task, phase="building")
        elif kind == "generated_cad_authored":
            task.total_steps = 1
            task.completed_steps = 0
            _emit_turn_status(task, phase="building")
        elif kind == "tool_call_completed" and task.total_steps:
            task.completed_steps = min(task.completed_steps + 1, task.total_steps)
            _emit_turn_status(task, phase="building")
        elif kind == "verification_progress" and event_type is not None:
            task.completed_steps = public["completed_views"]
            task.total_steps = public["total_views"]
            _emit_turn_status(
                task,
                phase="verifying",
                cost_usd=payload.get("cost_usd") if "cost_usd" in payload else None,
                model_usage=(
                    payload.get("model_usage") if "model_usage" in payload else None
                ),
            )

    def _clarification_details(
        self,
        task: _TurnTask,
        outcome: Mapping[str, Any],
    ) -> list[dict[str, Any]]:
        question_ids = _bounded_ids(outcome.get("question_ids"))
        coordinator_turn_id = task.coordinator_turn_id
        hook = getattr(self._coordinator(), "clarification_questions", None)
        if callable(hook) and coordinator_turn_id is not None:
            raw = hook(coordinator_turn_id)
            if isinstance(raw, (list, tuple)) and len(raw) <= MAX_PUBLIC_IDS:
                details: list[dict[str, Any]] = []
                for item in raw:
                    if not isinstance(item, Mapping):
                        continue
                    clarification_id = _safe_optional_id(
                        item.get("clarification_id", item.get("question_id"))
                    )
                    if clarification_id not in question_ids:
                        continue
                    prompt = _bounded_public_text(item.get("prompt"), max_bytes=1_000)
                    if prompt is None:
                        continue
                    why_needed = _bounded_public_text(
                        item.get("why_needed"),
                        max_bytes=1_000,
                    )
                    options = _bounded_public_text_list(item.get("options"), limit=16)
                    accepted_units = _bounded_public_text_list(
                        item.get("accepted_units"),
                        limit=16,
                    )
                    details.append(
                        {
                            "clarification_id": clarification_id,
                            "prompt": prompt,
                            "why_needed": why_needed,
                            "options": options,
                            "accepted_units": accepted_units,
                            "input_kind": (
                                "choice"
                                if options
                                else "measurement"
                                if accepted_units
                                else "text"
                            ),
                        }
                    )
                if details:
                    return details
        return [
            {
                "clarification_id": question_id,
                "prompt": "Please provide the missing engineering detail.",
                "why_needed": None,
                "options": [],
                "accepted_units": [],
                "input_kind": "text",
            }
            for question_id in question_ids
        ]

    def _emit_outcome(self, task: _TurnTask, outcome: Mapping[str, Any]) -> None:
        status = outcome.get("status")
        generation = _safe_optional_id(outcome.get("generation"))
        artifact_ids = _bounded_ids(outcome.get("artifact_ids"))
        validation_ids = _bounded_ids(outcome.get("validation_ids"))
        evidence_ids = _bounded_ids(outcome.get("evidence_ids"))
        if status == "blocked":
            clarifications = self._clarification_details(task, outcome)
            task.emit(
                AssistantEventType.CLARIFICATION_REQUIRED,
                {
                    "clarification_ids": [
                        item["clarification_id"] for item in clarifications
                    ],
                    "clarifications": clarifications,
                    "message": "Additional information is required before execution can continue.",
                },
            )
            return
        if status == "canceled":
            task.emit(AssistantEventType.CANCELED, {"reason": "coordinator_confirmed"})
            return
        if status == "failed":
            raw_verification = outcome.get("verification_report")
            try:
                verification = _live_verification_report(raw_verification)
            except VerificationContractError as exc:
                if raw_verification is not None:
                    task.completed_steps = task.total_steps
                    _emit_turn_status(task, phase="failed")
                    task.emit(
                        AssistantEventType.FAILED,
                        {
                            "code": "verification_contract_invalid",
                            "message": str(exc)[:1_000],
                        },
                    )
                    return
                verification = None
            if verification is not None and not verification.success:
                verification_payload = verification.to_dict()
                public_missing = _public_verification_failure_ids(
                    verification.missing_or_failed
                )
                task.emit(
                    AssistantEventType.VALIDATION,
                    {
                        "validation_ids": validation_ids,
                        "evidence_ids": evidence_ids,
                        "verification_report": verification_payload,
                    },
                )
                task.completed_steps = task.total_steps
                _emit_turn_status(
                    task,
                    phase="failed",
                    cost_usd=verification_payload.get("total_cost_usd"),
                    model_usage=verification_payload.get("model_usage"),
                )
                missing = ", ".join(public_missing)
                task.emit(
                    AssistantEventType.FAILED,
                    {
                        "code": "verification_failed",
                        "message": f"CAD verification failed: {missing}",
                        "missing_or_failed": public_missing,
                    },
                )
                return
        if status in {"failed", "unsupported"}:
            unmet_requirement_ids = _bounded_unmet_requirement_ids(
                outcome.get("unmet_requirements")
            )
            if unmet_requirement_ids:
                task.completed_steps = task.total_steps
                _emit_turn_status(task, phase="failed")
                missing = ", ".join(unmet_requirement_ids)
                task.emit(
                    AssistantEventType.FAILED,
                    {
                        "code": "verification_failed",
                        "message": f"CAD completeness verification failed: {missing}",
                        "missing_or_failed": unmet_requirement_ids,
                    },
                )
                return
        if status == "completed":
            message = outcome.get("message")
            if (
                not isinstance(message, str)
                or not message.strip()
                or len(message.encode("utf-8")) > 1_000
            ):
                message = "The capability-driven engineering plan completed."
            renderable = self.artifact_references(task.api_turn_id)
            renderable_ids = {item["artifact_id"] for item in renderable}
            for artifact in renderable:
                task.emit(
                    AssistantEventType.ARTIFACT_READY,
                    {
                        **artifact,
                        "download_endpoint": (
                            f"assistant/turns/{task.api_turn_id}/artifacts/"
                            f"{artifact['artifact_id']}/sha256/{artifact['sha256']}"
                        ),
                    },
                )
            legacy_ids = [item for item in artifact_ids if item not in renderable_ids]
            if legacy_ids:
                task.emit(
                    AssistantEventType.ARTIFACT_READY,
                    {"artifact_ids": legacy_ids, "generation": generation},
                )
            raw_verification = outcome.get("verification_report")
            try:
                verification = _live_verification_report(raw_verification)
            except VerificationContractError as exc:
                if raw_verification is None:
                    code = "verification_not_run"
                    message = (
                        "The model was built, but the required visual and measured "
                        "verification did not run."
                    )
                else:
                    code = "verification_contract_invalid"
                    message = str(exc)[:1_000]
                task.emit(
                    AssistantEventType.FAILED,
                    {"code": code, "message": message},
                )
                return
            verification_payload = verification.to_dict()
            task.emit(
                AssistantEventType.VALIDATION,
                {
                    "validation_ids": validation_ids,
                    "evidence_ids": evidence_ids,
                    "verification_report": verification_payload,
                },
            )
            # Final turn_status with the real summed cost (both models) from the
            # verification report — this is the authoritative figure the status
            # cluster shows once the turn ends.
            task.completed_steps = task.total_steps
            _emit_turn_status(
                task,
                phase="done" if verification.success else "failed",
                cost_usd=verification_payload.get("total_cost_usd"),
                model_usage=verification_payload.get("model_usage"),
            )
            if not verification.success:
                public_missing = _public_verification_failure_ids(
                    verification.missing_or_failed
                )
                missing = ", ".join(public_missing)
                task.emit(
                    AssistantEventType.FAILED,
                    {
                        "code": "verification_failed",
                        "message": f"CAD verification failed: {missing}",
                        "missing_or_failed": public_missing,
                    },
                )
                return
            task.emit(
                AssistantEventType.COMPLETED,
                {
                    "generation": generation,
                    "artifact_ids": artifact_ids,
                    "validation_ids": validation_ids,
                    "message": message,
                    "verification_report": verification_payload,
                },
            )
            return
        terminal_usage = _bounded_model_usage(outcome.get("model_usage"))
        if status == "failed" and terminal_usage is not None:
            _emit_turn_status(
                task,
                phase="failed",
                cost_usd=_canonical_model_usage_total(terminal_usage),
                model_usage=terminal_usage,
            )
        code = {
            "rejected": "input_rejected",
            "unsupported": "unsupported_request",
            "failed": "coordinator_failed",
            "in_progress": "coordinator_incomplete",
            # A provider rate limit is infrastructure, not a rejected request.
            # It was previously unmapped, so the app reported the meaningless
            # "invalid_coordinator_outcome" and the user could not tell that
            # retrying would work.
            "provider_rate_limited": "provider_rate_limited",
            "provider_unavailable": "provider_unavailable",
        }.get(status, "invalid_coordinator_outcome")
        if code == "invalid_coordinator_outcome":
            # Reporting only "invalid" hides WHICH status the coordinator
            # actually returned, so the failure cannot be acted on.
            _LOGGER.error(
                "coordinator returned an unmapped outcome status: %r (keys=%r)",
                status,
                sorted(outcome.keys()) if isinstance(outcome, dict) else type(outcome).__name__,
            )
        task.emit(
            AssistantEventType.FAILED,
            {
                "code": code,
                "message": (
                    "The model provider is rate limited. Retry shortly."
                    if code == "provider_rate_limited"
                    else "The integrated assistant could not complete this turn."
                ),
                "detail": f"status={status!r}",
            },
        )

    def _prune_finished_locked(self) -> None:
        for api_turn_id, task in tuple(self._tasks.items()):
            if len(self._tasks) < self._max_turn_records:
                break
            if not task.done.is_set():
                continue
            self._tasks.pop(api_turn_id)
            if task.coordinator_turn_id is not None:
                self._coordinator_to_api.pop(task.coordinator_turn_id, None)


def _safe_optional_id(value: object) -> str | None:
    try:
        return _bounded_identifier(value, label="public coordinator identifier")
    except ValueError:
        return None


def _bounded_public_text(value: object, *, max_bytes: int) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    if (
        not normalized
        or "\x00" in normalized
        or len(normalized.encode("utf-8")) > max_bytes
    ):
        return None
    return normalized


def _bounded_public_text_list(value: object, *, limit: int) -> list[str]:
    if not isinstance(value, (list, tuple)) or len(value) > limit:
        return []
    result: list[str] = []
    for item in value:
        normalized = _bounded_public_text(item, max_bytes=256)
        if normalized is None or normalized in result:
            continue
        result.append(normalized)
    return result


def _coordinator_cursor(
    events: Sequence[Mapping[str, Any]],
    outcome: Mapping[str, Any],
) -> str | None:
    cursor = _safe_optional_id(outcome.get("event_cursor"))
    if cursor is not None:
        return cursor
    if not events:
        return None
    latest = events[-1].get("event_id")
    return _safe_optional_id(latest)


def _renderable_artifact_reference(value: object) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError("Goal 2 artifact reference must be an object")
    required = {
        "artifact_id",
        "kind",
        "media_type",
        "sha256",
        "size_bytes",
        "generation",
    }
    if set(value) != required:
        raise TypeError("Goal 2 artifact reference has an invalid schema")
    artifact_id = _bounded_identifier(value["artifact_id"], label="artifact ID")
    generation = _bounded_identifier(value["generation"], label="artifact generation")
    kind = value["kind"]
    media_type = value["media_type"]
    digest = value["sha256"]
    size = value["size_bytes"]
    if (
        kind not in _RENDERABLE_MEDIA
        or media_type != _RENDERABLE_MEDIA[kind]
        or not isinstance(digest, str)
        or not _SHA256.fullmatch(digest)
        or isinstance(size, bool)
        or not isinstance(size, int)
        or not 1 <= size <= 64 * 1024 * 1024
    ):
        raise TypeError("Goal 2 artifact reference binding is invalid")
    return {
        "artifact_id": artifact_id,
        "kind": kind,
        "media_type": media_type,
        "sha256": digest,
        "size_bytes": size,
        "generation": generation,
    }


def _validated_cancellation_outcome(
    value: object,
    *,
    coordinator_turn_id: str,
) -> dict[str, Any]:
    outcome = _object_mapping(value, label="Goal 2 cancellation outcome")
    returned_turn_id = _bounded_identifier(
        outcome.get("turn_id"),
        label="Goal 2 cancellation turn ID",
    )
    if returned_turn_id != coordinator_turn_id:
        raise RuntimeError("Goal 2 cancellation returned a different turn ID")
    if outcome.get("status") != "canceled":
        raise RuntimeError("Goal 2 cancellation did not return terminal canceled status")
    return outcome


def _safe_status(value: object) -> str:
    if isinstance(value, str) and value in {
        "canceled",
        "error",
        "execution_error",
        "fail",
        "failed",
        "not_evaluated",
        "pass",
        "passed",
        "unavailable",
    }:
        return value
    return "not_evaluated"


class ResearchReadUnavailable(RuntimeError):
    """Goal 8 reader lacks connected-peer/per-hop network attestations."""


class SafeResearchSearchAdapter:
    """Translate Goal 8's sync safe client into the API provider search contract."""

    search_available = True
    read_available = False

    def __init__(
        self,
        client: SafeSearchClient | None = None,
        *,
        client_factory: SearchClientFactory | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if client is None and client_factory is None:
            raise ValueError("a Goal 8 safe search client or factory is required")
        if client is not None and client_factory is not None:
            raise ValueError("configure either a search client or a client factory")
        self._client_value = client
        self._client_factory = client_factory
        self._factory_lock = threading.Lock()
        self._clock = clock or (lambda: datetime.now(UTC))

    async def search(
        self,
        query: str,
        count: int,
        domain_filters: tuple[str, ...],
        recency: str | None,
        request_id: str,
    ) -> ProviderSearchResponse:
        response = await asyncio.to_thread(
            self._client().search,
            query,
            count=count,
            request_id=request_id,
        )
        mapped = _object_mapping(response, label="Goal 8 search response")
        raw_results = mapped.get("results")
        if (
            isinstance(raw_results, (str, bytes))
            or not isinstance(raw_results, (list, tuple))
            or len(raw_results) > count
        ):
            raise TypeError("Goal 8 search results violated their bound")
        results: list[ProviderSearchResult] = []
        for raw in raw_results:
            item = _object_mapping(raw, label="Goal 8 search result")
            canonical_url = item.get("canonical_url")
            if not isinstance(canonical_url, str):
                raise TypeError("Goal 8 search result URL is invalid")
            host = (urlsplit(canonical_url).hostname or "").rstrip(".").casefold()
            if domain_filters and not any(
                host == domain or host.endswith(f".{domain}") for domain in domain_filters
            ):
                continue
            published = item.get("publication_time")
            if recency is not None and not _within_recency(
                published,
                recency,
                now=self._clock(),
            ):
                continue
            results.append(
                ProviderSearchResult(
                    title=_required_text(item.get("title"), "title"),
                    url=canonical_url,
                    canonical_url=canonical_url,
                    source=_optional_text(item.get("source")),
                    snippet=_optional_text(item.get("snippet")) or "",
                    publication_date=_optional_text(published),
                )
            )
        provider_payload = {
            "results": [
                {
                    "title": item.title,
                    "url": item.url,
                    "canonical_url": item.canonical_url,
                    "source": item.source,
                    "snippet": item.snippet,
                    "publication_date": item.publication_date,
                }
                for item in results
            ],
            "request_id": mapped.get("request_id"),
        }
        wire = json.dumps(
            provider_payload,
            allow_nan=False,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        response_request_id = mapped.get("request_id")
        return ProviderSearchResponse(
            tuple(results),
            len(wire),
            response_request_id if isinstance(response_request_id, str) else request_id,
        )

    async def read(self, _url: str, _request_id: str) -> object:
        raise ResearchReadUnavailable(
            "research read is unavailable without connected-peer and per-hop attestations"
        )

    def _client(self) -> SafeSearchClient:
        with self._factory_lock:
            client = self._client_value
            if client is None:
                factory = self._client_factory
                assert factory is not None
                client = factory()
                self._client_value = client
        if not callable(getattr(client, "search", None)):
            raise TypeError("Goal 8 safe search client must expose search(...)")
        return client


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise TypeError(f"Goal 8 search result {label} is invalid")
    return value


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("Goal 8 search metadata must be text")
    return value


def _within_recency(value: object, recency: str, *, now: datetime) -> bool:
    days = {"day": 1, "week": 7, "month": 31, "year": 366}
    if recency not in days or not isinstance(value, str):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed_date = date.fromisoformat(value)
        except ValueError:
            return False
        parsed = datetime.combine(parsed_date, datetime.min.time(), tzinfo=UTC)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    cutoff = now.astimezone(UTC) - timedelta(days=days[recency])
    return cutoff <= parsed.astimezone(UTC) <= now.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ComposedAssistantServices:
    coordinator: Goal2AssistantAdapter | None
    research_gateway: ResearchGateway
    configured_from_key: bool


def compose_default_services(
    *,
    environ: Mapping[str, str] | None = None,
    coordinator_factory: CoordinatorKeyedFactory | None = None,
    search_client_factory: SearchKeyedFactory | None = None,
) -> ComposedAssistantServices:
    """Compose lazy optional services from provider keys without live calls.

    The package-side factories are retained as closures and invoked only by the
    first assistant turn or search. Search requires ``ZAI_API_KEY``. Assistant
    composition requires both ``ZAI_API_KEY`` and ``CEREBRAS_API_KEY`` so code
    authoring can never silently fall back to the orchestration model.
    """

    source = os.environ if environ is None else environ
    zai_api_key = source.get("ZAI_API_KEY")
    if not isinstance(zai_api_key, str) or not zai_api_key.strip():
        return ComposedAssistantServices(None, ResearchGateway(), False)
    cerebras_api_key = source.get("CEREBRAS_API_KEY")
    has_code_writer = isinstance(cerebras_api_key, str) and bool(
        cerebras_api_key.strip()
    )
    coordinator = (
        Goal2AssistantAdapter(
            coordinator_factory=lambda: coordinator_factory(
                zai_api_key,
                cerebras_api_key,
            ),
            generated_cad_configured=source.get(
                "LATTICE_GENERATED_ENGINEERING_WORKBENCH",
                source.get("LATTICE_EXPERIMENTAL_GENERATED_CAD", "1"),
            ).strip().casefold()
            not in {"0", "false", "off"},
        )
        if coordinator_factory is not None and has_code_writer
        else None
    )
    provider = (
        SafeResearchSearchAdapter(
            client_factory=lambda: search_client_factory(zai_api_key),
        )
        if search_client_factory is not None
        else None
    )
    return ComposedAssistantServices(
        coordinator,
        ResearchGateway(provider),
        True,
    )


__all__ = [
    "ComposedAssistantServices",
    "Goal2AssistantAdapter",
    "ResearchReadUnavailable",
    "SafeResearchSearchAdapter",
    "compose_default_services",
]
