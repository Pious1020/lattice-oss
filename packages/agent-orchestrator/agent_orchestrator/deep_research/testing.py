"""Deterministic worker fakes for research orchestration tests and replay proof."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import (
    ResearchCapabilities,
    ResearchMessage,
    ResearchRequest,
    ResearchTask,
    WorkerResult,
)


ScriptStep = WorkerResult | Exception | Callable[..., WorkerResult]


@dataclass(frozen=True, slots=True)
class WorkerCall:
    task: ResearchTask
    request_sha256: str
    message_ids: tuple[str, ...]
    deadline: float
    cancel_token: Any


class ScriptedWorkerExecutor:
    """Thread-safe stage script that never performs a provider call."""

    def __init__(
        self,
        scripts: Mapping[str, ScriptStep | tuple[ScriptStep, ...]],
        *,
        capabilities: ResearchCapabilities | None = None,
    ) -> None:
        self._scripts = {
            stage: deque(step if isinstance(step, tuple) else (step,))
            for stage, step in scripts.items()
        }
        self._capabilities = capabilities or ResearchCapabilities()
        self._calls: list[WorkerCall] = []
        self._lock = threading.Lock()

    @property
    def calls(self) -> tuple[WorkerCall, ...]:
        with self._lock:
            return tuple(self._calls)

    def capabilities(self) -> ResearchCapabilities:
        return self._capabilities

    def execute(
        self,
        task: ResearchTask,
        *,
        request: ResearchRequest,
        messages: tuple[ResearchMessage, ...],
        cancel: Any,
        deadline: float,
    ) -> WorkerResult:
        from .contracts import sha256_json

        call = WorkerCall(
            task=task,
            request_sha256=sha256_json(request.to_dict()),
            message_ids=tuple(message.message_id for message in messages),
            deadline=deadline,
            cancel_token=cancel,
        )
        with self._lock:
            self._calls.append(call)
            queue = self._scripts.get(task.stage)
            if queue is None or not queue:
                raise AssertionError(f"no deterministic script remains for stage {task.stage}")
            step = queue.popleft()
        if isinstance(step, Exception):
            raise step
        if callable(step):
            result = step(
                task=task,
                request=request,
                messages=messages,
                cancel=cancel,
                deadline=deadline,
            )
        else:
            result = step
        if not isinstance(result, WorkerResult):
            raise TypeError("scripted research step did not return WorkerResult")
        return result


__all__ = ["ScriptStep", "ScriptedWorkerExecutor", "WorkerCall"]
