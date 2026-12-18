"""Bounded model-tool loop that executes only registry-owned callables."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
from threading import Event
from typing import Any

from model_router.router import ProviderToolCall

from .audit import ToolAudit
from .contracts import ContractError, ToolDescriptor, ToolResult, canonical_json, digest_json, validate_json
from .registry import ToolRegistry


_DIAGNOSTIC_CODE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_DIAGNOSTIC_PATH = re.compile(
    r"^\$?[A-Za-z_][A-Za-z0-9_-]*(?:\.[A-Za-z_][A-Za-z0-9_-]*|\[[0-9]{1,6}\])*$"
)


class ToolRuntimeError(RuntimeError):
    """Governed invocation failure with an optional bounded public diagnostic."""

    def __init__(
        self,
        message: str,
        *,
        diagnostic_code: object = None,
        diagnostic_path: object = None,
    ) -> None:
        code, path = _admit_public_diagnostic(diagnostic_code, diagnostic_path)
        self.diagnostic_code = code
        self.diagnostic_path = path
        super().__init__(message)


class ToolApprovalRequired(ToolRuntimeError):
    """A risk-classed tool lacks explicit human approval for this generation."""


class StaleGenerationError(ToolRuntimeError):
    """The design generation changed while the tool work was in flight."""


class ToolCancelledError(ToolRuntimeError):
    """The caller cancelled work before a tool could publish its result."""


@dataclass(frozen=True)
class ToolInvocation(Mapping[str, Any]):
    """Host-owned execution context passed to every trusted handler.

    It implements ``Mapping`` for compatibility with simple handlers while
    exposing cancellation and generation checkpoints to subprocess adapters.
    """

    arguments: dict[str, Any]
    generation: str
    call_id: str
    idempotency_key: str
    cancelled: Event
    caller_cancelled: Event
    generation_supplier: Callable[[], str]

    def __getitem__(self, key: str) -> Any:
        return self.arguments[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.arguments)

    def __len__(self) -> int:
        return len(self.arguments)

    def checkpoint(self) -> None:
        if self.cancelled.is_set() or self.caller_cancelled.is_set():
            raise ToolCancelledError("tool execution was cancelled")
        if self.generation_supplier() != self.generation:
            raise StaleGenerationError("tool execution generation became stale")


@dataclass(frozen=True)
class RuntimeLimits:
    max_tool_calls_per_turn: int = 8
    max_wall_time_s: float = 60.0
    max_rounds: int = 4

    def __post_init__(self) -> None:
        if not 0 <= self.max_tool_calls_per_turn <= 64:
            raise ValueError("max_tool_calls_per_turn must be between 0 and 64")
        if not 0 < self.max_wall_time_s <= 600:
            raise ValueError("max_wall_time_s must be between 0 and 600")
        if not 1 <= self.max_rounds <= 16:
            raise ValueError("max_rounds must be between 1 and 16")


def classify_retry(error: BaseException) -> bool:
    """Only transient transport/time failures are eligible for a bounded retry."""

    return isinstance(error, (ConnectionError, TimeoutError, FutureTimeout))


def _admit_public_diagnostic(code: object, path: object) -> tuple[str | None, str | None]:
    """Copy only a compact identifier and field/index path across the handler boundary."""

    if type(code) is not str or _DIAGNOSTIC_CODE.fullmatch(code) is None:
        return None, None
    admitted_path = (
        path
        if type(path) is str
        and len(path) <= 256
        and _DIAGNOSTIC_PATH.fullmatch(path) is not None
        else None
    )
    return code, admitted_path


def _extract_public_diagnostic(error: BaseException) -> tuple[str | None, str | None]:
    """Read only concrete exception attributes, without invoking subclass properties."""

    try:
        attributes = object.__getattribute__(error, "__dict__")
    except BaseException:
        return None, None
    if type(attributes) is not dict:
        return None, None
    return _admit_public_diagnostic(attributes.get("code"), attributes.get("path"))


class ToolRuntime:
    """Executes static descriptors through Router-mediated model tool turns."""

    def __init__(
        self,
        registry: ToolRegistry,
        audit: ToolAudit,
        *,
        generation_supplier: Callable[[], str],
        limits: RuntimeLimits | None = None,
        containment_available: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not callable(generation_supplier):
            raise TypeError("generation_supplier must be callable")
        self.registry = registry
        self.audit = audit
        self.generation_supplier = generation_supplier
        self.limits = limits or RuntimeLimits()
        self.containment_available = containment_available
        self.clock = clock
        self._idempotent: dict[str, tuple[str, ToolResult]] = {}

    def discover(
        self,
        capabilities: Iterable[str] = (),
        *,
        relevant_tool_ids: Iterable[str] | None = None,
    ) -> tuple[ToolDescriptor, ...]:
        return self.registry.discover(
            capabilities,
            relevant_tool_ids=relevant_tool_ids,
        )

    def list_capabilities(self, capabilities: Iterable[str] = ()) -> tuple[dict[str, Any], ...]:
        """Return a bounded schema-free manifest for discovery and routing."""

        return self.registry.capability_manifest(capabilities)

    def execute(
        self,
        call: ProviderToolCall,
        *,
        generation: str,
        approved_tool_ids: frozenset[str] = frozenset(),
        cancelled: Event | None = None,
    ) -> ToolResult:
        if not isinstance(generation, str) or not generation:
            raise ToolRuntimeError("tool execution requires a concrete generation")
        cancellation = cancelled or Event()
        if cancellation.is_set():
            raise ToolCancelledError("tool execution was cancelled")
        if self.generation_supplier() != generation:
            raise StaleGenerationError("tool execution generation is stale before start")
        registered = self.registry.resolve(call.tool_id)
        descriptor = registered.descriptor
        if descriptor.approval_required and descriptor.tool_id not in approved_tool_ids:
            raise ToolApprovalRequired(f"tool {descriptor.tool_id} requires human approval")
        if descriptor.containment == "contained" and not self.containment_available:
            raise ToolRuntimeError("tool requires unavailable strong containment")
        try:
            validate_json(call.arguments, descriptor.parameters)
        except ContractError as exc:
            raise ToolRuntimeError("tool arguments violate descriptor schema") from exc
        argument_hash = digest_json(call.arguments)
        cache_key = f"{generation}:{descriptor.tool_id}:{call.idempotency_key}"
        existing = self._idempotent.get(cache_key)
        if existing is not None:
            if existing[0] != argument_hash:
                raise ToolRuntimeError("idempotency key was reused with different arguments")
            self.audit.append(
                "idempotent_replay",
                {"tool_id": descriptor.tool_id, "generation": generation, "call_id": call.call_id,
                 "arguments_sha256": argument_hash},
            )
            return existing[1]
        self.audit.append(
            "started",
            {"tool_id": descriptor.tool_id, "generation": generation, "call_id": call.call_id,
             "arguments_sha256": argument_hash, "schema_sha256": descriptor.schema_digest},
        )
        attempts = 0
        while True:
            attempt_cancelled = Event()
            invocation = ToolInvocation(
                arguments=call.arguments,
                generation=generation,
                call_id=call.call_id,
                idempotency_key=call.idempotency_key,
                cancelled=attempt_cancelled,
                caller_cancelled=cancellation,
                generation_supplier=self.generation_supplier,
            )
            invocation.checkpoint()
            try:
                executor = ThreadPoolExecutor(max_workers=1)
                try:
                    future = executor.submit(registered.handler, invocation)
                    deadline = self.clock() + descriptor.timeout_s
                    while True:
                        try:
                            invocation.checkpoint()
                        except (ToolCancelledError, StaleGenerationError):
                            attempt_cancelled.set()
                            future.cancel()
                            raise
                        remaining = deadline - self.clock()
                        if remaining <= 0:
                            attempt_cancelled.set()
                            future.cancel()
                            raise FutureTimeout
                        try:
                            raw_result = future.result(timeout=min(0.05, remaining))
                            break
                        except FutureTimeout:
                            if self.clock() < deadline:
                                continue
                            attempt_cancelled.set()
                            future.cancel()
                            raise
                finally:
                    executor.shutdown(wait=False, cancel_futures=True)
                invocation.checkpoint()
                result = ToolResult.from_mapping(raw_result, descriptor, generation=generation)
                break
            except ToolCancelledError:
                self.audit.append(
                    "cancelled",
                    {
                        "tool_id": descriptor.tool_id,
                        "generation": generation,
                        "call_id": call.call_id,
                    },
                )
                raise
            except StaleGenerationError:
                self.audit.append(
                    "stale",
                    {
                        "tool_id": descriptor.tool_id,
                        "generation": generation,
                        "call_id": call.call_id,
                    },
                )
                raise
            except FutureTimeout:
                error: BaseException = TimeoutError("tool exceeded its descriptor timeout")
                retryable = True
            except Exception as exc:  # handler failures are classified, never exposed as success
                error = exc
                retryable = classify_retry(exc)
            if retryable and attempts < descriptor.max_retries:
                attempts += 1
                continue
            self.audit.append(
                "failed",
                {"tool_id": descriptor.tool_id, "generation": generation, "call_id": call.call_id,
                 "error_type": type(error).__name__, "attempts": attempts + 1},
            )
            diagnostic_code, diagnostic_path = _extract_public_diagnostic(error)
            raise ToolRuntimeError(
                "tool execution failed",
                diagnostic_code=diagnostic_code,
                diagnostic_path=diagnostic_path,
            )
        if self.generation_supplier() != generation:
            self.audit.append("stale", {"tool_id": descriptor.tool_id, "generation": generation,
                                        "call_id": call.call_id})
            raise StaleGenerationError("tool result is stale and was suppressed")
        result_hash = digest_json(result.as_mapping())
        self._idempotent[cache_key] = (argument_hash, result)
        self.audit.append(
            "succeeded",
            {"tool_id": descriptor.tool_id, "generation": generation, "call_id": call.call_id,
             "result_sha256": result_hash, "artifacts": len(result.artifacts), "events": len(result.events),
             "attempts": attempts + 1},
        )
        return result

    def run_turns(
        self,
        router: Any,
        *,
        task: str,
        messages: list[dict[str, Any]],
        generation: str,
        capabilities: Iterable[str] = (),
        relevant_tool_ids: Iterable[str] | None = None,
        approved_tool_ids: frozenset[str] = frozenset(),
        cancelled: Event | None = None,
        max_tokens: int = 2048,
        max_visible_tools: int = 16,
    ) -> list[dict[str, Any]]:
        """Run bounded model/tool rounds and bind every result to its call ID."""

        transcript = list(messages)
        visible = self.discover(
            capabilities,
            relevant_tool_ids=relevant_tool_ids,
        )
        descriptors = self.registry.model_descriptors(
            capabilities,
            relevant_tool_ids=relevant_tool_ids,
            max_descriptors=max_visible_tools,
        )
        allowed = {item.tool_id for item in visible}
        seen_call_ids: set[str] = set()
        started = self.clock()
        for round_index in range(self.limits.max_rounds):
            if cancelled is not None and cancelled.is_set():
                raise ToolRuntimeError("tool loop was cancelled")
            if self.clock() - started > self.limits.max_wall_time_s:
                raise ToolRuntimeError("tool loop exceeded maximum wall time")
            turn = router.call_tool_turn(
                task,
                transcript,
                descriptors,
                allowed_tool_ids=allowed,
                attempt=round_index,
                max_tokens=max_tokens,
                max_tool_calls=self.limits.max_tool_calls_per_turn,
            )
            duplicate = seen_call_ids.intersection(call.call_id for call in turn.tool_calls)
            if duplicate:
                raise ToolRuntimeError("provider repeated a tool call ID across rounds")
            seen_call_ids.update(call.call_id for call in turn.tool_calls)
            transcript.append(
                {"role": "assistant", "content": turn.content, "tool_calls": [
                    {"call_id": call.call_id, "tool_id": call.tool_id, "arguments": call.arguments}
                    for call in turn.tool_calls
                ]}
            )
            if not turn.tool_calls:
                return transcript
            for call in turn.tool_calls:
                if self.clock() - started > self.limits.max_wall_time_s:
                    raise ToolRuntimeError("tool loop exceeded maximum wall time")
                result = self.execute(
                    call, generation=generation, approved_tool_ids=approved_tool_ids, cancelled=cancelled
                )
                transcript.append(
                    {"role": "tool", "tool_call_id": call.call_id, "content": canonical_json(result.as_mapping())}
                )
        raise ToolRuntimeError("tool loop exceeded maximum model/tool rounds")
