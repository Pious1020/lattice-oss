from __future__ import annotations

import asyncio
import base64
import hashlib
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.deep_research import (
    DeepResearchAPIError,
    DeepResearchTransport,
    MAX_RESEARCH_REQUEST_BYTES,
    PROTOCOL_VERSION,
)


def _request_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "protocol_version": PROTOCOL_VERSION,
        "idempotency_key": "research-request-0001",
        "workspace_id": "workspace-1",
        "mode": "deep_research",
        "question": "What does the authoritative evidence establish?",
        "freshness": "current",
        "allow_web_search": True,
        "allow_external_model": True,
        "allow_attachment_content_to_external_model": False,
        "domain_filters": ["example.org"],
        "known_url": None,
        "attachment": None,
        "budgets": {"max_search_queries": 4, "max_wall_seconds": 30},
    }
    body.update(overrides)
    return body


class _Backend:
    def __init__(self) -> None:
        self.starts: list[tuple[dict[str, Any], str, str]] = []
        self.calls: list[tuple[str, str, str]] = []
        self.requests: dict[tuple[str, str, str], tuple[str, str]] = {}

    def capabilities(self):
        return {
            "protocol_version": PROTOCOL_VERSION,
            "configured": True,
            "operational": True,
            "features": {
                "quick_search": True,
                "pdf_parsing": True,
                "ocr": False,
                "external_model": True,
                "durable_runs": True,
            },
            "limitations": ["OCR is not configured"],
        }

    def start(self, payload, *, principal_id, request_sha256):
        request = dict(payload)
        self.starts.append((request, principal_id, request_sha256))
        key = (principal_id, request["workspace_id"], request["idempotency_key"])
        prior = self.requests.get(key)
        if prior is not None and prior[0] != request_sha256:
            raise DeepResearchAPIError(
                code="idempotency_conflict",
                message="idempotency key is already bound to another request",
                status_code=409,
            )
        run_id = prior[1] if prior is not None else "research-run-1"
        self.requests[key] = (request_sha256, run_id)
        return {
            "protocol_version": PROTOCOL_VERSION,
            "run_id": run_id,
            "status": "created",
            "request_sha256": request_sha256,
        }

    def _record(self, operation: str, run_id: str, principal_id: str) -> None:
        if principal_id != "peer:testclient":
            raise DeepResearchAPIError(
                code="run_not_found",
                message="research run was not found",
                status_code=404,
            )
        self.calls.append((operation, run_id, principal_id))

    def projection(self, run_id, *, principal_id):
        self._record("projection", run_id, principal_id)
        return {
            "protocol_version": PROTOCOL_VERSION,
            "run_id": run_id,
            "status": "completed",
            "metrics": {"search_queries": 2, "documents": 1},
        }

    def public_events(self, run_id, *, principal_id, after, limit):
        self._record("events", run_id, principal_id)
        return {
            "run_id": run_id,
            "after": after,
            "next_cursor": after + 1,
            "events": [
                {
                    "sequence": after + 1,
                    "type": "document_parsed",
                    "data": {"page_count": 2},
                }
            ][:limit],
        }

    def cancel(self, run_id, *, principal_id):
        self._record("cancel", run_id, principal_id)
        return {"run_id": run_id, "status": "canceled"}

    def resume(self, run_id, *, principal_id):
        self._record("resume", run_id, principal_id)
        return {"run_id": run_id, "status": "created", "resume_epoch": 2}

    def report(self, run_id, *, principal_id):
        self._record("report", run_id, principal_id)
        markdown = "# Result\n\nA bounded claim.[^citation-1]\n"
        return {
            "markdown": markdown,
            "report_sha256": hashlib.sha256(markdown.encode()).hexdigest(),
        }

    def citations(self, run_id, *, principal_id):
        self._record("citations", run_id, principal_id)
        return {
            "run_id": run_id,
            "citations": [
                {
                    "citation_id": "citation-1",
                    "document_sha256": "a" * 64,
                    "page": 2,
                    "excerpt_sha256": "b" * 64,
                }
            ],
        }

    def documents(self, run_id, *, principal_id):
        self._record("documents", run_id, principal_id)
        return {
            "run_id": run_id,
            "documents": [
                {
                    "document_sha256": "a" * 64,
                    "trust": "untrusted",
                    "page_count": 2,
                }
            ],
        }


def _client(backend=None, *, principal_resolver=None) -> TestClient:
    app = FastAPI()
    transport = DeepResearchTransport(
        backend=backend,
        principal_resolver=principal_resolver,
    )
    app.include_router(transport.router)
    return TestClient(app)


def test_keyless_transport_is_truthful_and_starts_no_work():
    client = _client()

    capabilities = client.get("/research/v1/capabilities")
    unavailable = client.post("/research/v1/runs", json=_request_body())

    assert capabilities.status_code == 200
    assert capabilities.json() == {
        "protocol_version": PROTOCOL_VERSION,
        "configured": False,
        "operational": False,
        "features": {
            "quick_search": False,
            "attested_https_read": False,
            "pdf_parsing": False,
            "ocr": False,
            "local_attachment_parsing": False,
            "external_model": False,
            "durable_runs": False,
        },
        "limitations": ["research backend is not configured"],
    }
    assert unavailable.status_code == 503
    assert unavailable.json()["error"]["code"] == "research_unavailable"
    assert unavailable.headers["cache-control"] == "no-store"


def test_start_is_accepted_with_peer_scope_and_canonical_request_hash():
    backend = _Backend()
    client = _client(backend)

    response = client.post("/research/v1/runs", json=_request_body())

    assert response.status_code == 202
    assert response.headers["location"] == "/research/v1/runs/research-run-1"
    assert response.json()["status"] == "created"
    request, principal, request_sha256 = backend.starts[0]
    assert principal == "peer:testclient"
    assert request["allow_web_search"] is True
    assert request["allow_attachment_content_to_external_model"] is False
    assert request_sha256 == response.json()["request_sha256"]
    assert len(request_sha256) == 64


def test_idempotency_is_scoped_and_conflicting_payload_fails():
    backend = _Backend()
    client = _client(backend)

    first = client.post("/research/v1/runs", json=_request_body())
    replay = client.post("/research/v1/runs", json=_request_body())
    conflict = client.post(
        "/research/v1/runs",
        json=_request_body(question="A different exact request"),
    )

    assert first.status_code == replay.status_code == 202
    assert first.json()["run_id"] == replay.json()["run_id"]
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "idempotency_conflict"


def test_request_schema_fails_closed_before_backend_work():
    backend = _Backend()
    client = _client(backend)

    unknown = client.post(
        "/research/v1/runs",
        json=_request_body(silent_network_enable=True),
    )
    coerced_permission = client.post(
        "/research/v1/runs",
        json=_request_body(allow_web_search="true"),
    )
    missing_url = client.post(
        "/research/v1/runs",
        json=_request_body(mode="document_read"),
    )
    excessive_budget = client.post(
        "/research/v1/runs",
        json=_request_body(budgets={"max_workers": 6}),
    )
    web_mode_without_permission = client.post(
        "/research/v1/runs",
        json=_request_body(allow_web_search=False),
    )
    unrelated_attachment_permission = client.post(
        "/research/v1/runs",
        json=_request_body(allow_attachment_content_to_external_model=True),
    )
    ambiguous_known_url = client.post(
        "/research/v1/runs",
        json=_request_body(
            mode="document_read",
            known_url="https://user@example.org/document.pdf",
        ),
    )

    assert {
        unknown.status_code,
        coerced_permission.status_code,
        missing_url.status_code,
        excessive_budget.status_code,
        web_mode_without_permission.status_code,
        unrelated_attachment_permission.status_code,
        ambiguous_known_url.status_code,
    } == {422}
    assert backend.starts == []


def test_local_pdf_requires_canonical_bytes_and_exact_hash():
    backend = _Backend()
    client = _client(backend)
    pdf = b"%PDF-1.4\nfixture"
    attachment = {
        "filename": "fixture.pdf",
        "declared_media_type": "application/pdf",
        "content_base64": base64.b64encode(pdf).decode(),
        "content_sha256": hashlib.sha256(pdf).hexdigest(),
    }
    local = _request_body(
        mode="local_attachment",
        allow_web_search=False,
        allow_external_model=False,
        domain_filters=[],
        attachment=attachment,
    )

    accepted = client.post("/research/v1/runs", json=local)
    mismatched = dict(local)
    mismatched["idempotency_key"] = "research-request-0002"
    mismatched["attachment"] = {**attachment, "content_sha256": "0" * 64}
    rejected = client.post("/research/v1/runs", json=mismatched)

    assert accepted.status_code == 202
    assert backend.starts[0][0]["allow_web_search"] is False
    assert rejected.status_code == 422
    assert attachment["content_base64"] not in rejected.text
    assert attachment["content_sha256"] not in rejected.text
    assert len(backend.starts) == 1


def test_projection_replay_control_report_and_metadata_are_additive():
    backend = _Backend()
    client = _client(backend)
    prefix = "/research/v1/runs/research-run-1"

    projection = client.get(prefix)
    events = client.get(f"{prefix}/events?after=4&limit=1")
    canceled = client.post(f"{prefix}/cancel")
    resumed = client.post(f"{prefix}/resume")
    report = client.get(f"{prefix}/report")
    citations = client.get(f"{prefix}/citations")
    documents = client.get(f"{prefix}/documents")

    assert projection.json()["status"] == "completed"
    assert events.json()["events"][0]["sequence"] == 5
    assert canceled.json()["status"] == "canceled"
    assert resumed.status_code == 202
    assert resumed.json()["resume_epoch"] == 2
    assert report.status_code == 200
    assert report.headers["content-type"].startswith("text/markdown")
    assert report.headers["etag"].startswith('"sha256-')
    assert "bounded claim" in report.text
    assert citations.json()["citations"][0]["page"] == 2
    assert documents.json()["documents"][0]["trust"] == "untrusted"


def test_public_projection_rejects_paths_private_fields_and_exception_text():
    class UnsafeBackend(_Backend):
        def projection(self, run_id, *, principal_id):
            return {"run_id": run_id, "local_path": "/private/tmp/secret"}

        def documents(self, run_id, *, principal_id):
            raise RuntimeError("provider failed with sk-live-secret at /private/backend")

    client = _client(UnsafeBackend())

    private_projection = client.get("/research/v1/runs/research-run-1")
    provider_failure = client.get(
        "/research/v1/runs/research-run-1/documents"
    )

    assert private_projection.status_code == 500
    assert private_projection.json()["error"]["code"] == "invalid_backend_projection"
    assert "/private" not in private_projection.text
    assert provider_failure.status_code == 500
    assert "sk-live" not in provider_failure.text
    assert "/private" not in provider_failure.text


def test_run_identity_and_event_replay_bounds_are_enforced_at_transport():
    backend = _Backend()
    client = _client(backend)

    invalid_run = client.get("/research/v1/runs/not%20valid")
    negative_cursor = client.get(
        "/research/v1/runs/research-run-1/events?after=-1"
    )
    excessive_page = client.get(
        "/research/v1/runs/research-run-1/events?limit=257"
    )

    assert invalid_run.status_code == 404
    assert negative_cursor.status_code == 422
    assert excessive_page.status_code == 422
    assert backend.calls == []


def test_principal_resolver_is_trusted_and_never_taken_from_request_body():
    backend = _Backend()
    client = _client(backend, principal_resolver=lambda _request: "peer:trusted")

    response = client.post("/research/v1/runs", json=_request_body())

    assert response.status_code == 202
    assert backend.starts[0][1] == "peer:trusted"
    assert backend.starts[0][0]["workspace_id"] == "workspace-1"


def test_main_app_composes_additive_router_and_bounds_body_before_parsing():
    from api import main

    backend = _Backend()
    main.configure_deep_research_service(backend=backend)
    try:
        with TestClient(main.app) as client:
            capabilities = client.get("/research/v1/capabilities")
            oversized = client.post(
                "/research/v1/runs",
                content=b"{}",
                headers={
                    "Content-Type": "application/json",
                    "Content-Length": str(MAX_RESEARCH_REQUEST_BYTES + 1),
                },
            )
    finally:
        main.configure_deep_research_service()

    assert capabilities.status_code == 200
    assert capabilities.json()["operational"] is True
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "request_too_large"
    assert backend.starts == []


def test_backend_lifecycle_is_optional_and_deadline_bounded():
    class LifecycleBackend(_Backend):
        def __init__(self) -> None:
            super().__init__()
            self.lifecycle: list[object] = []

        async def startup(self):
            self.lifecycle.append("startup")

        async def shutdown(self, *, deadline_seconds):
            self.lifecycle.append(("shutdown", deadline_seconds))

    backend = LifecycleBackend()
    transport = DeepResearchTransport(backend=backend)

    asyncio.run(transport.startup())
    asyncio.run(transport.shutdown(deadline_seconds=2.5))

    assert backend.lifecycle == ["startup", ("shutdown", 2.5)]


def test_standalone_router_enforces_body_limit_before_framework_parsing():
    backend = _Backend()
    client = _client(backend)

    response = client.post(
        "/research/v1/runs",
        content=b"{}",
        headers={
            "Content-Type": "application/json",
            "Content-Length": str(MAX_RESEARCH_REQUEST_BYTES + 1),
        },
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"
    assert backend.starts == []


def test_public_endpoints_reject_fields_outside_their_allowlisted_dto():
    class ExtraFieldBackend(_Backend):
        def __init__(self, target: str) -> None:
            super().__init__()
            self.target = target

        def capabilities(self):
            response = super().capabilities()
            if self.target == "capabilities":
                response["backend_trace"] = "opaque-secret-value"
            return response

        def start(self, payload, *, principal_id, request_sha256):
            response = super().start(
                payload,
                principal_id=principal_id,
                request_sha256=request_sha256,
            )
            if self.target == "start":
                response["backend_trace"] = "opaque-secret-value"
            return response

        def projection(self, run_id, *, principal_id):
            response = super().projection(run_id, principal_id=principal_id)
            if self.target == "projection":
                response["backend_trace"] = "opaque-secret-value"
            return response

        def public_events(self, run_id, *, principal_id, after, limit):
            response = super().public_events(
                run_id,
                principal_id=principal_id,
                after=after,
                limit=limit,
            )
            if self.target == "events":
                response["backend_trace"] = "opaque-secret-value"
            return response

        def cancel(self, run_id, *, principal_id):
            response = super().cancel(run_id, principal_id=principal_id)
            if self.target == "cancel":
                response["backend_trace"] = "opaque-secret-value"
            return response

        def resume(self, run_id, *, principal_id):
            response = super().resume(run_id, principal_id=principal_id)
            if self.target == "resume":
                response["backend_trace"] = "opaque-secret-value"
            return response

        def report(self, run_id, *, principal_id):
            response = super().report(run_id, principal_id=principal_id)
            if self.target == "report":
                response["backend_trace"] = "opaque-secret-value"
            return response

        def citations(self, run_id, *, principal_id):
            response = super().citations(run_id, principal_id=principal_id)
            if self.target == "citations":
                response["citations"][0]["excerpt"] = "opaque-secret-value"
            return response

        def documents(self, run_id, *, principal_id):
            response = super().documents(run_id, principal_id=principal_id)
            if self.target == "documents":
                response["documents"][0]["pages"] = ["opaque-secret-value"]
            return response

    cases = {
        "capabilities": ("get", "/research/v1/capabilities", None),
        "start": ("post", "/research/v1/runs", _request_body()),
        "projection": ("get", "/research/v1/runs/research-run-1", None),
        "events": (
            "get",
            "/research/v1/runs/research-run-1/events?after=0&limit=1",
            None,
        ),
        "cancel": ("post", "/research/v1/runs/research-run-1/cancel", None),
        "resume": ("post", "/research/v1/runs/research-run-1/resume", None),
        "report": ("get", "/research/v1/runs/research-run-1/report", None),
        "citations": ("get", "/research/v1/runs/research-run-1/citations", None),
        "documents": ("get", "/research/v1/runs/research-run-1/documents", None),
    }

    for target, (method, path, payload) in cases.items():
        client = _client(ExtraFieldBackend(target))
        response = client.request(method, path, json=payload)

        assert response.status_code == 500, target
        assert response.json()["error"]["code"] == "invalid_backend_projection"
        assert "opaque-secret-value" not in response.text


@pytest.mark.parametrize(
    "variant",
    [
        "too_many",
        "wrong_after",
        "wrong_cursor",
        "non_monotonic",
        "unknown_type",
        "wrong_event_run",
        "disallowed_data",
    ],
)
def test_event_pages_enforce_count_cursor_sequence_type_and_run_invariants(variant):
    class InvalidEventBackend(_Backend):
        def public_events(self, run_id, *, principal_id, after, limit):
            self._record("events", run_id, principal_id)
            events = [
                {
                    "sequence": after + 1,
                    "type": "document_parsed",
                    "data": {"page_count": 2},
                }
            ]
            response = {
                "run_id": run_id,
                "after": after,
                "next_cursor": after + 1,
                "events": events,
            }
            if variant == "too_many":
                response["events"] = [
                    *events,
                    {
                        "sequence": after + 2,
                        "type": "source_found",
                        "data": {"count": 1},
                    },
                ]
                response["next_cursor"] = after + 2
            elif variant == "wrong_after":
                response["after"] = after + 1
            elif variant == "wrong_cursor":
                response["next_cursor"] = after + 2
            elif variant == "non_monotonic":
                response["events"] = [
                    {
                        "sequence": after + 2,
                        "type": "source_found",
                        "data": {"count": 1},
                    },
                    *events,
                ]
            elif variant == "unknown_type":
                response["events"][0]["type"] = "provider_debug_trace"
            elif variant == "wrong_event_run":
                response["events"][0]["run_id"] = "research-run-other"
            elif variant == "disallowed_data":
                response["events"][0]["data"] = {
                    "excerpt": "provider-private-excerpt"
                }
            return response

    client = _client(InvalidEventBackend())
    limit = 1 if variant == "too_many" else 10
    response = client.get(
        f"/research/v1/runs/research-run-1/events?after=4&limit={limit}"
    )

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "invalid_backend_projection"
    assert "provider-private" not in response.text


def test_endpoint_responses_are_bound_to_requested_run_and_request_hash():
    class WrongBindingBackend(_Backend):
        def __init__(self, target: str) -> None:
            super().__init__()
            self.target = target

        def start(self, payload, *, principal_id, request_sha256):
            response = super().start(
                payload,
                principal_id=principal_id,
                request_sha256=request_sha256,
            )
            if self.target == "start":
                response["request_sha256"] = "0" * 64
            return response

        def projection(self, run_id, *, principal_id):
            response = super().projection(run_id, principal_id=principal_id)
            if self.target == "projection":
                response["run_id"] = "research-run-other"
            return response

        def public_events(self, run_id, *, principal_id, after, limit):
            response = super().public_events(
                run_id,
                principal_id=principal_id,
                after=after,
                limit=limit,
            )
            if self.target == "events":
                response["run_id"] = "research-run-other"
            return response

        def cancel(self, run_id, *, principal_id):
            response = super().cancel(run_id, principal_id=principal_id)
            if self.target == "cancel":
                response["run_id"] = "research-run-other"
            return response

        def resume(self, run_id, *, principal_id):
            response = super().resume(run_id, principal_id=principal_id)
            if self.target == "resume":
                response["run_id"] = "research-run-other"
            return response

        def report(self, run_id, *, principal_id):
            response = super().report(run_id, principal_id=principal_id)
            if self.target == "report":
                response["run_id"] = "research-run-other"
            return response

        def citations(self, run_id, *, principal_id):
            response = super().citations(run_id, principal_id=principal_id)
            if self.target == "citations":
                response["run_id"] = "research-run-other"
            return response

        def documents(self, run_id, *, principal_id):
            response = super().documents(run_id, principal_id=principal_id)
            if self.target == "documents":
                response["run_id"] = "research-run-other"
            return response

    cases = {
        "start": ("post", "/research/v1/runs", _request_body()),
        "projection": ("get", "/research/v1/runs/research-run-1", None),
        "events": ("get", "/research/v1/runs/research-run-1/events", None),
        "cancel": ("post", "/research/v1/runs/research-run-1/cancel", None),
        "resume": ("post", "/research/v1/runs/research-run-1/resume", None),
        "report": ("get", "/research/v1/runs/research-run-1/report", None),
        "citations": ("get", "/research/v1/runs/research-run-1/citations", None),
        "documents": ("get", "/research/v1/runs/research-run-1/documents", None),
    }

    for target, (method, path, payload) in cases.items():
        response = _client(WrongBindingBackend(target)).request(
            method, path, json=payload
        )

        assert response.status_code == 500, target
        assert response.json()["error"]["code"] == "invalid_backend_projection"


def test_report_requires_terminal_projection_and_matching_terminal_hash():
    class NonTerminalBackend(_Backend):
        def __init__(self) -> None:
            super().__init__()
            self.report_called = False

        def projection(self, run_id, *, principal_id):
            response = super().projection(run_id, principal_id=principal_id)
            response["status"] = "researching"
            return response

        def report(self, run_id, *, principal_id):
            self.report_called = True
            return super().report(run_id, principal_id=principal_id)

    class MismatchedHashBackend(_Backend):
        def projection(self, run_id, *, principal_id):
            response = super().projection(run_id, principal_id=principal_id)
            response["report_sha256"] = "c" * 64
            return response

    nonterminal_backend = NonTerminalBackend()
    nonterminal = _client(nonterminal_backend).get(
        "/research/v1/runs/research-run-1/report"
    )
    mismatched = _client(MismatchedHashBackend()).get(
        "/research/v1/runs/research-run-1/report"
    )

    assert nonterminal.status_code == 409
    assert nonterminal.json()["error"] == {
        "code": "report_unavailable",
        "message": "research report is not available",
        "retryable": False,
    }
    assert nonterminal_backend.report_called is False
    assert mismatched.status_code == 500
    assert mismatched.json()["error"]["code"] == "invalid_backend_projection"


def test_backend_errors_are_mapped_to_fixed_safe_public_errors():
    class LeakyKnownErrorBackend(_Backend):
        def projection(self, run_id, *, principal_id):
            raise DeepResearchAPIError(
                code="run_not_found",
                message="sk-live-secret at /private/backend/private.txt",
                status_code=418,
                retryable=True,
                run_id="sk-live-secret",
                diagnostics={"provider_body": "opaque-provider-response"},
            )

    class LeakyUnknownErrorBackend(_Backend):
        def documents(self, run_id, *, principal_id):
            raise DeepResearchAPIError(
                code="provider_secret_error",
                message="sk-live-secret at /private/backend/private.txt",
                status_code=451,
                retryable=True,
                run_id="sk-live-secret",
            )

    known = _client(LeakyKnownErrorBackend()).get(
        "/research/v1/runs/research-run-1"
    )
    unknown = _client(LeakyUnknownErrorBackend()).get(
        "/research/v1/runs/research-run-1/documents"
    )

    assert known.status_code == 404
    assert known.json()["error"] == {
        "code": "run_not_found",
        "message": "research run was not found",
        "retryable": False,
    }
    assert unknown.status_code == 500
    assert unknown.json()["error"] == {
        "code": "research_operation_failed",
        "message": "research operation failed safely",
        "retryable": False,
    }
    for response in (known, unknown):
        assert "sk-live" not in response.text
        assert "/private" not in response.text
        assert "provider-response" not in response.text


def test_bridge_mapped_core_report_citation_document_and_event_shapes_are_allowed():
    class CoreMappedBackend(_Backend):
        def public_events(self, run_id, *, principal_id, after, limit):
            self._record("events", run_id, principal_id)
            return {
                "protocol_version": PROTOCOL_VERSION,
                "run_id": run_id,
                "after": after,
                "next_cursor": after + 1,
                "has_more": False,
                "events": [
                    {
                        "protocol_id": PROTOCOL_VERSION,
                        "event_id": "event-5",
                        "sequence": after + 1,
                        "run_id": run_id,
                        "epoch": 1,
                        "type": "task_assigned",
                        "created_at": "2026-07-18T12:00:00Z",
                        "data": {
                            "task_id": "task-1",
                            "stage": "planning",
                            "role": "strategist",
                            "depth": 0,
                            "input_message_count": 0,
                        },
                    }
                ][:limit],
            }

        def citations(self, run_id, *, principal_id):
            self._record("citations", run_id, principal_id)
            return {
                "protocol_version": PROTOCOL_VERSION,
                "run_id": run_id,
                "citations": [
                    {
                        "citation_id": "citation-1",
                        "evidence_id": "evidence-1",
                        "document_id": "document-1",
                        "document_sha256": "a" * 64,
                        "extraction_sha256": "b" * 64,
                        "page_number": 2,
                        "page_text_sha256": "c" * 64,
                        "chunk_id": "chunk-1",
                        "chunk_sha256": "d" * 64,
                        "start_offset": 3,
                        "end_offset": 9,
                        "excerpt_sha256": "e" * 64,
                    }
                ],
            }

        def documents(self, run_id, *, principal_id):
            self._record("documents", run_id, principal_id)
            return {
                "protocol_version": PROTOCOL_VERSION,
                "run_id": run_id,
                "documents": [
                    {
                        "document_id": "document-1",
                        "source_id": "source-1",
                        "canonical_url": "https://example.org/source.pdf",
                        "document_sha256": "a" * 64,
                        "extraction_sha256": "b" * 64,
                        "media_type": "application/pdf",
                        "parser_id": "parser-1",
                        "parser_version": "1.0",
                        "parser_policy_version": "lattice.document-parse/v1",
                        "page_count": 2,
                        "retrieved_at": "2026-07-18T12:00:00Z",
                        "trust": "untrusted",
                    }
                ],
            }

        def report(self, run_id, *, principal_id):
            self._record("report", run_id, principal_id)
            markdown = "# Bound report\n"
            return {
                "protocol_version": PROTOCOL_VERSION,
                "run_id": run_id,
                "status": "completed",
                "markdown": markdown,
                "markdown_sha256": hashlib.sha256(markdown.encode()).hexdigest(),
                "claim_ids": ["claim-1"],
                "citation_ids": ["citation-1"],
                "source_ids": ["source-1"],
                "conflict_ids": [],
                "gap_ids": [],
                "limitation_codes": [],
            }

    client = _client(CoreMappedBackend())
    prefix = "/research/v1/runs/research-run-1"

    events = client.get(f"{prefix}/events?after=4&limit=10")
    citations = client.get(f"{prefix}/citations")
    documents = client.get(f"{prefix}/documents")
    report = client.get(f"{prefix}/report")

    assert events.status_code == 200
    assert events.json()["events"][0]["event_id"] == "event-5"
    assert citations.status_code == 200
    assert citations.json()["citations"][0]["page_number"] == 2
    assert documents.status_code == 200
    assert documents.json()["documents"][0]["document_id"] == "document-1"
    assert report.status_code == 200
    assert report.headers["etag"].startswith('"sha256-')


def test_plural_citation_bindings_and_distinct_acquisitions_of_same_bytes_are_allowed():
    class SharedBytesBackend(_Backend):
        def citations(self, run_id, *, principal_id):
            self._record("citations", run_id, principal_id)
            return {
                "run_id": run_id,
                "citations": [
                    {
                        "citation_id": "citation-shared-bytes",
                        "evidence_id": "evidence-a",
                        "document_id": "document-a",
                        "evidence_ids": ["evidence-a", "evidence-b"],
                        "document_ids": ["document-a", "document-b"],
                        "document_sha256": "a" * 64,
                        "extraction_sha256": "b" * 64,
                        "page_number": 1,
                        "page_text_sha256": "c" * 64,
                        "chunk_id": "chunk-shared",
                        "chunk_sha256": "d" * 64,
                        "start_offset": 0,
                        "end_offset": 8,
                        "excerpt_sha256": "e" * 64,
                    }
                ],
            }

        def documents(self, run_id, *, principal_id):
            self._record("documents", run_id, principal_id)
            common = {
                "document_sha256": "a" * 64,
                "extraction_sha256": "b" * 64,
                "media_type": "application/pdf",
                "parser_id": "parser-1",
                "parser_version": "1.0",
                "parser_policy_version": "policy-1",
                "page_count": 1,
                "trust": "untrusted",
            }
            return {
                "run_id": run_id,
                "documents": [
                    {
                        **common,
                        "document_id": "document-a",
                        "source_id": "source-a",
                        "canonical_url": "https://a.example/shared.pdf",
                    },
                    {
                        **common,
                        "document_id": "document-b",
                        "source_id": "source-b",
                        "canonical_url": "https://b.example/shared.pdf",
                    },
                ],
            }

    client = _client(SharedBytesBackend())
    prefix = "/research/v1/runs/research-run-1"

    citations = client.get(f"{prefix}/citations")
    documents = client.get(f"{prefix}/documents")

    assert citations.status_code == 200
    assert citations.json()["citations"][0]["evidence_ids"] == [
        "evidence-a",
        "evidence-b",
    ]
    assert citations.json()["citations"][0]["document_ids"] == [
        "document-a",
        "document-b",
    ]
    assert documents.status_code == 200
    assert [item["document_id"] for item in documents.json()["documents"]] == [
        "document-a",
        "document-b",
    ]
    assert {
        item["document_sha256"] for item in documents.json()["documents"]
    } == {"a" * 64}


@pytest.mark.parametrize(
    "variant",
    ["duplicate_evidence", "oversized_bindings", "singular_disagreement"],
)
def test_plural_citation_bindings_remain_bounded_unique_and_consistent(variant):
    class InvalidPluralBindingBackend(_Backend):
        def citations(self, run_id, *, principal_id):
            self._record("citations", run_id, principal_id)
            evidence_ids = ["evidence-a", "evidence-b"]
            document_ids = ["document-a", "document-b"]
            citation = {
                "citation_id": "citation-shared-bytes",
                "evidence_ids": evidence_ids,
                "document_ids": document_ids,
                "document_sha256": "a" * 64,
                "extraction_sha256": "b" * 64,
                "page_number": 1,
                "page_text_sha256": "c" * 64,
                "chunk_id": "chunk-shared",
                "chunk_sha256": "d" * 64,
                "start_offset": 0,
                "end_offset": 8,
                "excerpt_sha256": "e" * 64,
            }
            if variant == "duplicate_evidence":
                citation["evidence_ids"] = ["evidence-a", "evidence-a"]
            elif variant == "oversized_bindings":
                citation["evidence_ids"] = [
                    f"evidence-{index}" for index in range(65)
                ]
                citation["document_ids"] = [
                    f"document-{index}" for index in range(65)
                ]
            elif variant == "singular_disagreement":
                citation["evidence_id"] = "evidence-other"
                citation["document_id"] = "document-a"
            return {"run_id": run_id, "citations": [citation]}

    response = _client(InvalidPluralBindingBackend()).get(
        "/research/v1/runs/research-run-1/citations"
    )

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "invalid_backend_projection"


def test_document_metadata_rejects_duplicate_acquisition_identity_not_shared_bytes():
    class DuplicateDocumentIDBackend(_Backend):
        def documents(self, run_id, *, principal_id):
            self._record("documents", run_id, principal_id)
            return {
                "run_id": run_id,
                "documents": [
                    {
                        "document_id": "document-duplicate",
                        "source_id": "source-a",
                        "canonical_url": "https://a.example/first.pdf",
                        "document_sha256": "a" * 64,
                        "extraction_sha256": "b" * 64,
                        "media_type": "application/pdf",
                        "parser_id": "parser-1",
                        "parser_version": "1.0",
                        "parser_policy_version": "policy-1",
                        "page_count": 1,
                        "trust": "untrusted",
                    },
                    {
                        "document_id": "document-duplicate",
                        "source_id": "source-b",
                        "canonical_url": "https://b.example/second.pdf",
                        "document_sha256": "f" * 64,
                        "extraction_sha256": "e" * 64,
                        "media_type": "application/pdf",
                        "parser_id": "parser-1",
                        "parser_version": "1.0",
                        "parser_policy_version": "policy-1",
                        "page_count": 1,
                        "trust": "untrusted",
                    },
                ],
            }

    response = _client(DuplicateDocumentIDBackend()).get(
        "/research/v1/runs/research-run-1/documents"
    )

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "invalid_backend_projection"
