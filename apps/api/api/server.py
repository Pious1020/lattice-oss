"""Authoritative single-worker entry point for the local Lattice API."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import uvicorn
from api.config import RuntimeConfig


def serve(
    application: Any,
    config: RuntimeConfig,
    *,
    runner: Callable[..., Any] = uvicorn.run,
) -> None:
    """Serve with the exact exposure settings validated by ``RuntimeConfig``.

    The file-backed runtime deliberately supports one API worker. Forwarded
    request metadata is disabled because it is never an authority for caller
    locality or authentication.
    """

    runner(
        application,
        host=config.bind_host,
        port=config.bind_port,
        workers=1,
        proxy_headers=False,
        forwarded_allow_ips="",
        server_header=False,
    )


def main() -> None:
    """Load the application and serve it from the validated bind address."""

    from api.bootstrap import application

    serve(application, RuntimeConfig.from_env())


if __name__ == "__main__":  # pragma: no cover - exercised through the console entry point
    main()
