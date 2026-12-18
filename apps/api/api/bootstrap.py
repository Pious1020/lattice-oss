"""Lightweight ASGI bootstrap that exposes health while the full API imports."""

from __future__ import annotations

import asyncio
import importlib
import json
from typing import Any


class LazyLatticeApplication:
    """Start accepting health traffic before optional engineering stacks load."""

    def __init__(self) -> None:
        self._inner: Any = None
        self._inner_ready = asyncio.Event()
        self._load_error: str | None = None
        self._loader: asyncio.Task[None] | None = None
        self._inner_lifespan: asyncio.Task[None] | None = None
        self._inner_receive: asyncio.Queue[dict[str, Any]] | None = None

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] == "lifespan":
            await self._lifespan(scope, receive, send)
            return
        path = scope.get("path", "")
        if path == "/health":
            await self._json(
                send,
                200,
                {
                    "status": "ok",
                    "service": "lattice-api",
                    "startup": (
                        "ready"
                        if self._inner_ready.is_set()
                        else "failed"
                        if self._load_error
                        else "loading"
                    ),
                },
            )
            return
        if path == "/assistant/capabilities" and not self._inner_ready.is_set():
            await self._json(
                send,
                200,
                {
                    "protocol_version": 1,
                    "assistant": {
                        "available": False,
                        "reason_code": (
                            "startup_failed" if self._load_error else "startup_loading"
                        ),
                        "display_name": "Engineering assistant",
                        "modes": ["autopilot", "advanced"],
                        "replayable_events": True,
                        "cancellation": False,
                        "artifact_downloads": False,
                        "clarification_resume": False,
                    },
                    "research": {"search": False, "read": False},
                    "attachments": {"upload": False, "content_addressed": True},
                    "limits": {},
                },
            )
            return
        if not self._inner_ready.is_set():
            await self._json(
                send,
                503,
                {
                    "detail": {
                        "code": "startup_unavailable",
                        "message": (
                            "API startup failed" if self._load_error else "API is still starting"
                        ),
                    }
                },
                headers=[(b"retry-after", b"1")],
            )
            return
        await self._inner(scope, receive, send)

    async def _lifespan(self, scope, receive, send) -> None:
        while True:
            message = await receive()
            if message["type"] == "lifespan.startup":
                self._loader = asyncio.create_task(self._load_inner(scope))
                await send({"type": "lifespan.startup.complete"})
            elif message["type"] == "lifespan.shutdown":
                if self._inner_receive is not None:
                    await self._inner_receive.put({"type": "lifespan.shutdown"})
                if self._inner_lifespan is not None:
                    await self._inner_lifespan
                if self._loader is not None and not self._loader.done():
                    self._loader.cancel()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def _load_inner(self, scope) -> None:
        try:
            module = await asyncio.to_thread(importlib.import_module, "api.main")
            inner = module.app
            inner_receive: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
            startup_result = asyncio.Event()
            startup_error: list[str] = []

            async def receive() -> dict[str, Any]:
                return await inner_receive.get()

            async def send(message: dict[str, Any]) -> None:
                if message["type"] == "lifespan.startup.complete":
                    startup_result.set()
                elif message["type"] == "lifespan.startup.failed":
                    startup_error.append(str(message.get("message", "startup failed")))
                    startup_result.set()

            self._inner_receive = inner_receive
            self._inner_lifespan = asyncio.create_task(inner(scope, receive, send))
            await inner_receive.put({"type": "lifespan.startup"})
            await startup_result.wait()
            if startup_error:
                raise RuntimeError(startup_error[0])
            self._inner = inner
            self._inner_ready.set()
        except Exception as exc:
            self._load_error = type(exc).__name__

    @staticmethod
    async def _json(
        send,
        status: int,
        payload: dict[str, Any],
        *,
        headers: list[tuple[bytes, bytes]] | None = None,
    ) -> None:
        body = json.dumps(payload, separators=(",", ":")).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"cache-control", b"no-store"),
                    *(headers or []),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


application = LazyLatticeApplication()
