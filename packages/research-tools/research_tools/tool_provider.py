"""Governed ToolRuntime adapters for the four research tools."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from typing import Any, Protocol

from tool_runtime import ToolDescriptor
from tool_runtime.contracts import NAMESPACE
from tool_runtime.registry import RegisteredTool

from .client import SafeResearchClient
from .contracts import CandidateFact, ReadDocument
from .facts import compare_sources, extract_candidate_facts

_ARTIFACT_ID = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class ResearchArtifactPublisher(Protocol):
    def publish_json(
        self,
        *,
        kind: str,
        value: object,
        generation: str,
    ) -> Any: ...


def _object(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


def _string(*, maximum: int = 4_000) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "maxLength": maximum}


def _array(items: dict[str, Any], *, minimum: int = 0, maximum: int = 25) -> dict[str, Any]:
    return {
        "type": "array",
        "items": items,
        "minItems": minimum,
        "maxItems": maximum,
    }


_SEARCH_ITEM = _object(
    {
        "query": _string(maximum=1_000),
        "title": _string(maximum=500),
        "canonical_url": _string(maximum=2_048),
        "domain": _string(maximum=255),
        "source": _string(maximum=500),
        "snippet": {"type": "string", "maxLength": 1_000},
        "publication_time": _string(maximum=160),
        "retrieval_time": _string(maximum=160),
        "content_hash": _string(maximum=64),
        "request_id": _string(maximum=160),
        "trust": {"type": "string", "enum": ["untrusted"]},
    },
    [
        "query",
        "title",
        "canonical_url",
        "domain",
        "source",
        "snippet",
        "retrieval_time",
        "content_hash",
        "request_id",
        "trust",
    ],
)

_CITATION = _object(
    {
        "citation_id": _string(maximum=64),
        "claim_id": _string(maximum=64),
        "canonical_url": _string(maximum=2_048),
        "domain": _string(maximum=255),
        "title": _string(maximum=500),
        "content_hash": _string(maximum=64),
        "request_id": _string(maximum=160),
        "retrieved_at": _string(maximum=160),
        "source_excerpt": _string(maximum=500),
    },
    [
        "citation_id",
        "claim_id",
        "canonical_url",
        "domain",
        "title",
        "content_hash",
        "request_id",
        "retrieved_at",
        "source_excerpt",
    ],
)

_FACT = _object(
    {
        "claim_id": _string(maximum=64),
        "claim": _string(maximum=2_000),
        "value": _string(maximum=160),
        "engineering_relevance": _string(maximum=500),
        "source_quality": _string(maximum=80),
        "geometrically_verified": {"type": "boolean", "enum": [False]},
        "status": {"type": "string", "enum": ["candidate"]},
        "citations": _array(_CITATION, minimum=1, maximum=8),
    },
    [
        "claim_id",
        "claim",
        "value",
        "engineering_relevance",
        "source_quality",
        "geometrically_verified",
        "status",
        "citations",
    ],
)

_ARTIFACT_INPUT = _object(
    {
        "id": _string(maximum=128),
        "sha256": _string(maximum=64),
    },
    ["id", "sha256"],
)


def _descriptors() -> tuple[ToolDescriptor, ...]:
    common = {"namespace": NAMESPACE, "version": "1.0.0", "capabilities": ("research.web",)}
    return (
        ToolDescriptor(
            **common,
            tool_number=101,
            tool_id="web.search",
            description="Search public web sources and return bounded untrusted provenance records",
            parameters=_object(
                {
                    "query": _string(maximum=1_000),
                    "count": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                ["query"],
            ),
            result=_object(
                {
                    "query": _string(maximum=1_000),
                    "request_id": _string(maximum=160),
                    "retrieval_time": _string(maximum=160),
                    "results": _array(_SEARCH_ITEM, maximum=10),
                },
                ["query", "request_id", "retrieval_time", "results"],
            ),
        ),
        ToolDescriptor(
            **common,
            tool_number=102,
            tool_id="web.read",
            description="Read one public HTTPS page into a bounded untrusted cited document",
            parameters=_object({"url": _string(maximum=2_048)}, ["url"]),
            result=_object(
                {
                    "document_id": _string(maximum=128),
                    "title": _string(maximum=500),
                    "canonical_url": _string(maximum=2_048),
                    "domain": _string(maximum=255),
                    "source": _string(maximum=500),
                    "excerpt": _string(maximum=4_000),
                    "mime_type": _string(maximum=120),
                    "publication_time": _string(maximum=160),
                    "retrieval_time": _string(maximum=160),
                    "content_hash": _string(maximum=64),
                    "request_id": _string(maximum=160),
                    "trust": {"type": "string", "enum": ["untrusted"]},
                },
                [
                    "document_id",
                    "title",
                    "canonical_url",
                    "domain",
                    "source",
                    "excerpt",
                    "mime_type",
                    "retrieval_time",
                    "content_hash",
                    "request_id",
                    "trust",
                ],
            ),
        ),
        ToolDescriptor(
            **common,
            tool_number=103,
            tool_id="research.extract_candidate_facts",
            description="Extract cited engineering candidate facts without verifying geometry",
            parameters=_object(
                {
                    "documents": _array(_ARTIFACT_INPUT, minimum=1, maximum=8),
                    "relevance_terms": _array(_string(maximum=160), maximum=16),
                    "preferred_domains": _array(_string(maximum=255), maximum=16),
                    "max_facts": {"type": "integer", "minimum": 1, "maximum": 25},
                },
                ["documents"],
            ),
            result=_object(
                {
                    "fact_set_id": _string(maximum=128),
                    "fact_count": {"type": "integer", "minimum": 0, "maximum": 25},
                    "facts": _array(_FACT, maximum=25),
                },
                ["fact_set_id", "fact_count", "facts"],
            ),
            risk="analysis",
        ),
        ToolDescriptor(
            **common,
            tool_number=104,
            tool_id="research.compare_sources",
            description="Compare candidate sources and surface agreement or required clarification",
            parameters=_object(
                {"fact_sets": _array(_ARTIFACT_INPUT, minimum=1, maximum=8)},
                ["fact_sets"],
            ),
            result=_object(
                {
                    "comparison_set_id": _string(maximum=128),
                    "comparisons": _array(
                        _object(
                            {
                                "claim": _string(maximum=2_000),
                                "status": _string(maximum=80),
                                "values": _array(_string(maximum=160), minimum=1, maximum=25),
                                "preferred_claim_ids": _array(
                                    _string(maximum=64), maximum=25
                                ),
                                "rationale": _string(maximum=500),
                                "citations": _array(_CITATION, minimum=1, maximum=64),
                            },
                            [
                                "claim",
                                "status",
                                "values",
                                "preferred_claim_ids",
                                "rationale",
                                "citations",
                            ],
                        ),
                        maximum=25,
                    ),
                },
                ["comparison_set_id", "comparisons"],
            ),
            risk="analysis",
        ),
    )


def _generation(invocation: Any) -> str:
    generation = getattr(invocation, "generation", None)
    if not isinstance(generation, str) or not generation:
        raise ValueError("research tool requires a runtime generation")
    checkpoint = getattr(invocation, "checkpoint", None)
    if callable(checkpoint):
        checkpoint()
    return generation


def _checkpoint(invocation: Any) -> None:
    checkpoint = getattr(invocation, "checkpoint", None)
    if callable(checkpoint):
        checkpoint()


def _artifact_mapping(
    ref: Any,
    *,
    expected_generation: str,
    expected_kind: str,
) -> dict[str, Any]:
    if hasattr(ref, "to_mapping"):
        value = ref.to_mapping()
    elif isinstance(ref, Mapping):
        value = dict(ref)
    else:
        raise ValueError("research publisher returned an invalid artifact reference")
    expected = {"id", "kind", "media_type", "sha256", "size_bytes", "generation"}
    if set(value) != expected:
        raise ValueError("research publisher returned an invalid artifact reference")
    if not isinstance(value["id"], str) or not _ARTIFACT_ID.fullmatch(value["id"]):
        raise ValueError("research publisher returned an invalid artifact ID")
    if value["kind"] != expected_kind or value["media_type"] != "application/json":
        raise ValueError("research publisher returned the wrong artifact contract")
    if value["generation"] != expected_generation:
        raise ValueError("research publisher returned a foreign-generation artifact")
    if not isinstance(value["sha256"], str) or not _SHA256.fullmatch(value["sha256"]):
        raise ValueError("research publisher returned an invalid artifact digest")
    if (
        isinstance(value["size_bytes"], bool)
        or not isinstance(value["size_bytes"], int)
        or not 0 <= value["size_bytes"] <= 64 * 1024 * 1024
    ):
        raise ValueError("research publisher returned an invalid artifact size")
    return value


def _input_artifact(value: Any) -> tuple[str, str]:
    if not isinstance(value, Mapping) or set(value) != {"id", "sha256"}:
        raise ValueError("research input artifact reference is invalid")
    artifact_id = value["id"]
    digest = value["sha256"]
    if not isinstance(artifact_id, str) or not _ARTIFACT_ID.fullmatch(artifact_id):
        raise ValueError("research input artifact ID is invalid")
    if not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ValueError("research input artifact digest is invalid")
    return artifact_id, digest


class ResearchToolProvider:
    """Stateful trusted adapter over safe research services and opaque artifacts."""

    def __init__(self, client: SafeResearchClient, publisher: ResearchArtifactPublisher) -> None:
        self.client = client
        self.publisher = publisher
        self._documents: dict[tuple[str, str], tuple[str, ReadDocument]] = {}
        self._fact_sets: dict[tuple[str, str], tuple[str, tuple[CandidateFact, ...]]] = {}

    @property
    def descriptors(self) -> tuple[ToolDescriptor, ...]:
        return _descriptors()

    def registered_tools(self) -> tuple[RegisteredTool, ...]:
        handlers = (
            self._search,
            self._read,
            self._extract_candidate_facts,
            self._compare_sources,
        )
        return tuple(
            RegisteredTool(descriptor, handler)
            for descriptor, handler in zip(self.descriptors, handlers, strict=True)
        )

    def _search(self, invocation: Mapping[str, Any]) -> dict[str, Any]:
        _generation(invocation)
        response = self.client.search(
            invocation["query"],
            count=invocation.get("count", 10),
            request_id=getattr(invocation, "call_id", None),
        )
        _checkpoint(invocation)
        output = response.to_dict()
        for result in output["results"]:
            result["snippet"] = result["snippet"][:1_000]
            if result["publication_time"] is None:
                result.pop("publication_time")
        return {"output": output}

    def _read(self, invocation: Mapping[str, Any]) -> dict[str, Any]:
        generation = _generation(invocation)
        document = self.client.read(
            invocation["url"],
            request_id=getattr(invocation, "call_id", None),
        )
        _checkpoint(invocation)
        ref = self.publisher.publish_json(
            kind="research_document",
            value=document.to_dict(),
            generation=generation,
        )
        _checkpoint(invocation)
        artifact = _artifact_mapping(
            ref,
            expected_generation=generation,
            expected_kind="research_document",
        )
        document_id = artifact["id"]
        state_key = (generation, document_id)
        _checkpoint(invocation)
        self._documents[state_key] = (artifact["sha256"], document)
        try:
            _checkpoint(invocation)
        except Exception:
            self._documents.pop(state_key, None)
            raise
        output = {
            "document_id": document_id,
            "title": document.title,
            "canonical_url": document.canonical_url,
            "domain": document.domain,
            "source": document.source,
            "excerpt": document.text[:4_000],
            "mime_type": document.mime_type,
            "publication_time": document.publication_time,
            "retrieval_time": document.retrieval_time,
            "content_hash": document.content_hash,
            "request_id": document.request_id,
            "trust": document.trust,
        }
        if output["publication_time"] is None:
            output.pop("publication_time")
        return {"output": output, "artifacts": [artifact]}

    def _extract_candidate_facts(self, invocation: Mapping[str, Any]) -> dict[str, Any]:
        generation = _generation(invocation)
        try:
            documents = []
            for item in invocation["documents"]:
                artifact_id, digest = _input_artifact(item)
                stored_digest, document = self._documents[(generation, artifact_id)]
                if stored_digest != digest:
                    raise ValueError("research document artifact hash does not match")
                documents.append(document)
        except KeyError as exc:
            raise ValueError("unknown research document artifact for this generation") from exc
        facts = extract_candidate_facts(
            documents,
            relevance_terms=invocation.get("relevance_terms", ()),
            preferred_domains=invocation.get("preferred_domains", ()),
            max_facts=invocation.get("max_facts", 25),
        )
        _checkpoint(invocation)
        fact_values = [fact.to_dict() for fact in facts]
        _checkpoint(invocation)
        ref = self.publisher.publish_json(
            kind="candidate_facts",
            value=fact_values,
            generation=generation,
        )
        _checkpoint(invocation)
        artifact = _artifact_mapping(
            ref,
            expected_generation=generation,
            expected_kind="candidate_facts",
        )
        fact_set_id = artifact["id"]
        state_key = (generation, fact_set_id)
        _checkpoint(invocation)
        self._fact_sets[state_key] = (artifact["sha256"], facts)
        try:
            _checkpoint(invocation)
        except Exception:
            self._fact_sets.pop(state_key, None)
            raise
        return {
            "output": {
                "fact_set_id": fact_set_id,
                "fact_count": len(facts),
                "facts": fact_values,
            },
            "artifacts": [artifact],
        }

    def _compare_sources(self, invocation: Mapping[str, Any]) -> dict[str, Any]:
        generation = _generation(invocation)
        try:
            facts_by_set = []
            for item in invocation["fact_sets"]:
                artifact_id, digest = _input_artifact(item)
                stored_digest, fact_set = self._fact_sets[(generation, artifact_id)]
                if stored_digest != digest:
                    raise ValueError("candidate-fact artifact hash does not match")
                facts_by_set.append(fact_set)
            facts = tuple(fact for fact_set in facts_by_set for fact in fact_set)
        except KeyError as exc:
            raise ValueError("unknown candidate-fact artifact for this generation") from exc
        comparisons = compare_sources(facts)
        _checkpoint(invocation)
        values = [comparison.to_dict() for comparison in comparisons]
        _checkpoint(invocation)
        ref = self.publisher.publish_json(
            kind="source_comparison",
            value=values,
            generation=generation,
        )
        _checkpoint(invocation)
        artifact = _artifact_mapping(
            ref,
            expected_generation=generation,
            expected_kind="source_comparison",
        )
        return {
            "output": {
                "comparison_set_id": artifact["id"],
                "comparisons": values,
            },
            "artifacts": [artifact],
        }


def canonical_payload_id(value: object) -> str:
    """Stable helper for fake publishers and downstream evidence adapters."""

    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
