from __future__ import annotations

import hashlib
import json

import pytest

from model_router.router import ProviderToolCall
from research_tools import SafeResearchClient
from research_tools.tool_provider import ResearchToolProvider
from tool_runtime.audit import ToolAudit
from tool_runtime.registry import ToolRegistry
from tool_runtime.runtime import ToolRuntime, ToolRuntimeError


def resolver(_host: str, _port: int) -> tuple[str, ...]:
    return ("8.8.8.8",)


class FixtureResearchProvider:
    def search(self, query: str, *, count: int, request_id: str):
        return {
            "id": request_id,
            "search_result": [
                {
                    "title": "Manufacturer datasheet",
                    "content": "Hole diameter is 4 mm.",
                    "link": "https://manufacturer.example/a",
                    "media": "Manufacturer",
                    "publish_date": "2026-01-01",
                }
            ][:count],
        }

    def read(self, url: str, *, request_id: str):
        diameter = "4 mm" if url.endswith("/a") else "5 mm"
        return {
            "request_id": request_id,
            "reader_result": {
                "title": "Manufacturer datasheet",
                "url": url,
                "redirect_chain": [url],
                "redirect_chain_verified": True,
                "content": f"Hole diameter is {diameter}.",
                "mime_type": "text/plain",
                "source": "Manufacturer",
                "publication_time": "2026-01-01",
            },
        }


class FixturePublisher:
    def __init__(self):
        self.values = {}

    def publish_json(self, *, kind, value, generation):
        content = (
            json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
        ).encode()
        digest = hashlib.sha256(content).hexdigest()
        artifact_id = f"artifact-{len(self.values) + 1:04d}"
        self.values[artifact_id] = value
        return {
            "id": artifact_id,
            "kind": kind,
            "media_type": "application/json",
            "sha256": digest,
            "size_bytes": len(content),
            "generation": generation,
        }


def _call(call_id: str, tool_id: str, arguments: dict) -> ProviderToolCall:
    return ProviderToolCall(call_id, tool_id, arguments, call_id)


def test_research_tools_register_as_context_filtered_service_descriptors(tmp_path) -> None:
    provider = ResearchToolProvider(
        SafeResearchClient(FixtureResearchProvider(), resolver=resolver),
        FixturePublisher(),
    )
    registry = ToolRegistry()
    for registered in provider.registered_tools():
        registry.register(registered.descriptor, registered.handler)

    assert registry.discover() == ()
    descriptors = registry.discover(["research.web"])
    assert [item.tool_number for item in descriptors] == [101, 102, 103, 104]
    assert [item.tool_id for item in descriptors] == [
        "web.search",
        "web.read",
        "research.extract_candidate_facts",
        "research.compare_sources",
    ]


def test_research_datasheet_chain_keeps_candidates_cited_and_requests_clarification(
    tmp_path,
) -> None:
    publisher = FixturePublisher()
    provider = ResearchToolProvider(
        SafeResearchClient(
            FixtureResearchProvider(),
            resolver=resolver,
            clock=lambda: "2026-07-15T12:00:00Z",
        ),
        publisher,
    )
    registry = ToolRegistry()
    for registered in provider.registered_tools():
        registry.register(registered.descriptor, registered.handler)
    runtime = ToolRuntime(
        registry,
        ToolAudit(tmp_path / "research-audit.jsonl"),
        generation_supplier=lambda: "ver-0001",
    )

    search = runtime.execute(
        _call("search-1", "web.search", {"query": "hole datasheet", "count": 5}),
        generation="ver-0001",
    )
    assert search.output["results"][0]["canonical_url"] == "https://manufacturer.example/a"
    assert search.output["results"][0]["trust"] == "untrusted"

    document_refs = []
    fact_set_refs = []
    for index, url in enumerate(
        ("https://manufacturer.example/a", "https://manufacturer.example/b"),
        start=1,
    ):
        read = runtime.execute(
            _call(f"read-{index}", "web.read", {"url": url}),
            generation="ver-0001",
        )
        assert set(read.artifacts[0]) == {
            "id",
            "kind",
            "media_type",
            "sha256",
            "size_bytes",
            "generation",
        }
        document_refs.append(
            {"id": read.artifacts[0]["id"], "sha256": read.artifacts[0]["sha256"]}
        )
        facts = runtime.execute(
            _call(
                f"facts-{index}",
                "research.extract_candidate_facts",
                {
                    "documents": [document_refs[-1]],
                    "relevance_terms": ["hole diameter"],
                    "preferred_domains": ["manufacturer.example"],
                },
            ),
            generation="ver-0001",
        )
        assert facts.output["facts"][0]["status"] == "candidate"
        assert facts.output["facts"][0]["geometrically_verified"] is False
        assert facts.output["facts"][0]["citations"][0]["canonical_url"] == url
        fact_set_refs.append(
            {"id": facts.artifacts[0]["id"], "sha256": facts.artifacts[0]["sha256"]}
        )

    comparison = runtime.execute(
        _call(
            "compare-1",
            "research.compare_sources",
            {"fact_sets": fact_set_refs},
        ),
        generation="ver-0001",
    )
    assert comparison.output["comparisons"][0]["status"] == "conflict_requires_clarification"
    assert comparison.output["comparisons"][0]["values"] == ["4 mm", "5 mm"]
    assert len(runtime.audit.entries()) == 12


def test_research_artifact_inputs_are_hash_and_generation_bound(tmp_path) -> None:
    publisher = FixturePublisher()
    provider = ResearchToolProvider(
        SafeResearchClient(FixtureResearchProvider(), resolver=resolver),
        publisher,
    )
    registry = ToolRegistry()
    for registered in provider.registered_tools():
        registry.register(registered.descriptor, registered.handler)
    current_generation = ["ver-0001"]
    runtime = ToolRuntime(
        registry,
        ToolAudit(tmp_path / "research-audit.jsonl"),
        generation_supplier=lambda: current_generation[0],
    )
    read = runtime.execute(
        _call("read-bound", "web.read", {"url": "https://manufacturer.example/a"}),
        generation="ver-0001",
    )
    bound_ref = {"id": read.artifacts[0]["id"], "sha256": read.artifacts[0]["sha256"]}

    with pytest.raises(ToolRuntimeError, match="failed"):
        runtime.execute(
            _call(
                "facts-bad-hash",
                "research.extract_candidate_facts",
                {"documents": [{**bound_ref, "sha256": "0" * 64}]},
            ),
            generation="ver-0001",
        )

    current_generation[0] = "ver-0002"
    with pytest.raises(ToolRuntimeError, match="failed"):
        runtime.execute(
            _call(
                "facts-stale-ref",
                "research.extract_candidate_facts",
                {"documents": [bound_ref]},
            ),
            generation="ver-0002",
        )
