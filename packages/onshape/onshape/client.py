"""Onshape integration (mock transport until MB-02 provides API keys).

Real API: https://onshape-public.github.io/docs/ — API-key auth (dev account),
create document + import STEP is the v0 surface. The transport is injected so
everything above it is testable today.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .manifest import DEFAULT_UNITS, build_import_receipt


class Transport(Protocol):
    def request(self, method: str, path: str, **kwargs) -> dict[str, Any]: ...


class MockTransport:
    """Records calls; fabricates plausible responses. Swap for HttpTransport at MB-02."""

    def __init__(self):
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, path: str, **kwargs) -> dict[str, Any]:
        self.calls.append((method, path, kwargs))
        if path == "/documents" and method == "POST":
            return {"id": "mockdoc123", "name": kwargs["json"]["name"],
                    "href": "https://cad.onshape.com/documents/mockdoc123"}
        if "translations" in path:
            return {"id": "mocktrans1", "requestState": "DONE"}
        return {}


@dataclass
class OnshapeClient:
    transport: Transport = field(default_factory=MockTransport)
    base_url: str = field(default_factory=lambda: os.environ.get(
        "ONSHAPE_BASE_URL", "https://cad.onshape.com"))

    @property
    def is_mock(self) -> bool:
        return isinstance(self.transport, MockTransport)

    def create_document(self, name: str) -> dict[str, Any]:
        return self.transport.request("POST", "/documents", json={"name": name})

    def import_step(self, document_id: str, step_path: str | Path) -> dict[str, Any]:
        step_path = Path(step_path)
        if not step_path.exists():
            raise FileNotFoundError(step_path)
        return self.transport.request(
            "POST", f"/documents/{document_id}/workspaces/main/translations",
            files={"file": step_path.name},
        )

    def push_package(
        self,
        name: str,
        step_paths: list[str | Path],
        *,
        units: str = DEFAULT_UNITS,
    ) -> dict[str, Any]:
        """Push every supplied STEP and return a hash-bound import receipt."""
        doc = self.create_document(name)
        results = [self.import_step(doc["id"], p) for p in step_paths]
        receipt = build_import_receipt(
            doc,
            step_paths,
            results,
            units=units,
            mock=self.is_mock,
        )
        return {
            "document": doc,
            "imports": results,
            "mock": self.is_mock,
            "receipt": receipt,
        }
