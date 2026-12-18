from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys

from api.bootstrap import LazyLatticeApplication


REPO_ROOT = Path(__file__).resolve().parents[3]


def _request(app: LazyLatticeApplication, path: str) -> tuple[int, dict]:
    messages: list[dict] = []

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        messages.append(message)

    asyncio.run(
        app(
            {"type": "http", "method": "GET", "path": path, "headers": []},
            receive,
            send,
        )
    )
    status = messages[0]["status"]
    return status, json.loads(messages[-1]["body"])


def test_health_and_capabilities_are_lightweight_before_full_import() -> None:
    script = r'''
import asyncio
import json
import sys

from api.bootstrap import LazyLatticeApplication


def request(app, path):
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(
        app(
            {"type": "http", "method": "GET", "path": path, "headers": []},
            receive,
            send,
        )
    )
    return messages[0]["status"], json.loads(messages[-1]["body"])


assert "api.main" not in sys.modules
app = LazyLatticeApplication()
health_status, health = request(app, "/health")
capability_status, capabilities = request(app, "/assistant/capabilities")
print("LATTICE_BOOTSTRAP_RESULT=" + json.dumps({
    "health_status": health_status,
    "health": health,
    "capability_status": capability_status,
    "capabilities": capabilities,
    "main_imported": "api.main" in sys.modules,
}, sort_keys=True))
'''
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    payload = json.loads(
        next(
            line.removeprefix("LATTICE_BOOTSTRAP_RESULT=")
            for line in result.stdout.splitlines()
            if line.startswith("LATTICE_BOOTSTRAP_RESULT=")
        )
    )

    assert payload["health_status"] == payload["capability_status"] == 200
    assert payload["health"] == {
        "status": "ok",
        "service": "lattice-api",
        "startup": "loading",
    }
    assert payload["capabilities"]["assistant"]["reason_code"] == "startup_loading"
    assert payload["capabilities"]["research"] == {"search": False, "read": False}
    assert payload["main_imported"] is False


def test_non_bootstrap_route_has_bounded_terminal_state() -> None:
    status, payload = _request(LazyLatticeApplication(), "/runs")
    assert status == 503
    assert payload["detail"]["code"] == "startup_unavailable"
