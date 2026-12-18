from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

from fastapi import FastAPI

from api.config import RuntimeConfig
from api.server import serve


def test_server_uses_validated_listener_and_disables_forwarded_trust() -> None:
    application = FastAPI()
    config = RuntimeConfig(bind_host="127.0.0.1", bind_port=8765)
    calls: list[tuple[Any, dict[str, Any]]] = []

    def runner(app: Any, **options: Any) -> None:
        calls.append((app, options))

    serve(application, config, runner=runner)

    assert calls == [
        (
            application,
            {
                "host": "127.0.0.1",
                "port": 8765,
                "workers": 1,
                "proxy_headers": False,
                "forwarded_allow_ips": "",
                "server_header": False,
            },
        )
    ]


def test_configured_cors_is_exact_on_the_mounted_application(tmp_path: Path) -> None:
    script = """
import json
from fastapi.testclient import TestClient
from api.main import app, _synchronous_test_execution_enabled

with TestClient(app) as client:
    allowed = client.options(
        "/health",
        headers={
            "Origin": "https://allowed.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    denied = client.options(
        "/health",
        headers={
            "Origin": "https://sub.allowed.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    oversized_auth = client.options(
        "/health",
        headers={
            "Origin": "https://allowed.example",
            "Access-Control-Request-Method": "GET",
            "Authorization": "Bearer " + "x" * 600,
        },
    )
    allowed_get = client.get(
        "/health",
        headers={
            "Origin": "https://allowed.example",
            "Authorization": "Bearer 0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ._~-",
        },
    )
    denied_get = client.get(
        "/health",
        headers={
            "Origin": "https://sub.allowed.example",
            "Authorization": "Bearer 0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ._~-",
        },
    )
print(json.dumps({
    "allowed_status": allowed.status_code,
    "allowed_origin": allowed.headers.get("access-control-allow-origin"),
    "denied_status": denied.status_code,
    "denied_origin": denied.headers.get("access-control-allow-origin"),
    "oversized_auth_status": oversized_auth.status_code,
    "oversized_auth_detail": oversized_auth.json().get("detail"),
    "allowed_get_origin": allowed_get.headers.get("access-control-allow-origin"),
    "denied_get_origin": denied_get.headers.get("access-control-allow-origin"),
    "environment_sync_enabled": _synchronous_test_execution_enabled(),
}))
"""
    env = os.environ.copy()
    for name in ("ZAI_API_KEY", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
        env.pop(name, None)
    env.update(
        {
            "LATTICE_API_BIND_HOST": "0.0.0.0",
            "LATTICE_API_BEARER_TOKEN": (
                "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ._~-"
            ),
            "LATTICE_API_CORS_ORIGINS": "https://allowed.example",
            "LATTICE_API_SYNC": "1",
            "LATTICE_MODEL_GOVERNANCE_DIR": str(tmp_path / "governance"),
            "LATTICE_RUNS_INDEX": str(tmp_path / "runs" / "index.json"),
        }
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[3],
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    payload = json.loads(completed.stdout.strip().splitlines()[-1])

    assert payload == {
        "allowed_status": 200,
        "allowed_origin": "https://allowed.example",
        "denied_status": 401,
        "denied_origin": None,
        "oversized_auth_status": 401,
        "oversized_auth_detail": "authentication required",
        "allowed_get_origin": "https://allowed.example",
        "denied_get_origin": None,
        "environment_sync_enabled": False,
    }
