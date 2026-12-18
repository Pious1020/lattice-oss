"""Provider-owned registration records compatible with canonical tool descriptor v3."""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .contracts import DOMAIN_PROVIDER_ID, DOMAIN_TOOL_IDS, DOMAIN_TOOL_VERSIONS
from .provider import ArtifactResolver, CadDomainProvider
from .schemas import input_schema

_NAMESPACE = "lattice.cad_tools.v1"


@dataclass(frozen=True, slots=True)
class DomainRuntimeRecord:
    """One canonical descriptor and its trusted executable handler."""

    descriptor: Mapping[str, Any]
    handler: Callable[[Any], dict[str, Any]]

    def canonical_mapping(self) -> dict[str, Any]:
        return copy.deepcopy(dict(self.descriptor))


_METADATA: dict[str, dict[str, Any]] = {
    "drafting.document": {
        "description": "Create constrained 2D drafting state and independently parseable DXF/SVG artifacts.",
        "family": "drafting",
        "tags": ["constraints", "dxf", "entities", "layers", "svg"],
        "outputs": ["drafting_state", "dxf", "evidence", "svg"],
        "timeout": 45,
    },
    "solid.model": {
        "description": "Build parametric OpenCascade solids, semantic features, and verified STEP/STL exports.",
        "family": "solid",
        "tags": ["brep", "cadquery", "features", "parametric", "step"],
        "outputs": ["evidence", "solid_state", "step", "stl"],
        "timeout": 120,
    },
    "surface.model": {
        "description": "Build, sew, trim, offset, and assess exact or explicitly approximate surface models.",
        "family": "surface",
        "tags": ["brep", "continuity", "developability", "sewing", "surface"],
        "outputs": ["evidence", "step", "stl", "surface_state"],
        "timeout": 120,
    },
    "assembly.mechanism": {
        "description": "Solve typed mates and mechanisms with motion, DOF, collision, clearance, BOM, and STEP evidence.",
        "family": "assembly",
        "tags": ["bom", "collision", "kinematics", "mates", "motion"],
        "outputs": ["assembly_state", "bom", "evidence", "motion", "step"],
        "timeout": 180,
    },
    "drawing.detail": {
        "description": "Author linked technical drawings with views, dimensions, GD&T, revisions, and parseable vector outputs.",
        "family": "drawing",
        "tags": ["dimensions", "drawing", "gdt", "mbd", "pdf"],
        "outputs": ["drawing_state", "dxf", "evidence", "pdf", "svg"],
        "timeout": 90,
    },
    "analysis.engineering": {
        "description": "Run bounded engineering analyses with input identity, units, convergence, fields, and analytic checks.",
        "family": "analysis",
        "tags": ["convergence", "engineering", "fields", "solver", "units"],
        "outputs": ["analysis_input", "analysis_result", "evidence", "field"],
        "timeout": 240,
    },
    "sheet_metal.model": {
        "description": "Build constant-thickness folded sheet models and verified bend tables and flat patterns.",
        "family": "sheet_metal",
        "tags": ["bend", "developability", "dxf", "flat_pattern", "sheet_metal"],
        "outputs": ["bend_table", "evidence", "flat_pattern", "sheet_metal_state", "step"],
        "timeout": 180,
    },
    "data.exchange": {
        "description": "Safely import, export, clean, version-link, and package CAD artifacts with round-trip evidence.",
        "family": "data",
        "tags": ["exchange", "metadata", "packaging", "round_trip", "versioning"],
        "outputs": ["evidence", "exchange_state", "package", "step"],
        "timeout": 180,
    },
}


def build_runtime_records(
    *,
    tool_numbers: Mapping[str, int],
    artifact_root: str | Path,
    artifact_resolver: ArtifactResolver | None = None,
    proof_refs: tuple[str, ...] = (),
) -> tuple[DomainRuntimeRecord, ...]:
    """Return all eight installed records after strict global-number allocation."""

    if set(tool_numbers) != set(DOMAIN_TOOL_IDS):
        missing = sorted(set(DOMAIN_TOOL_IDS) - set(tool_numbers))
        extra = sorted(set(tool_numbers) - set(DOMAIN_TOOL_IDS))
        raise ValueError(
            f"tool_numbers must allocate exactly the domain tools; missing={missing}, extra={extra}"
        )
    numbers = tuple(tool_numbers[item] for item in DOMAIN_TOOL_IDS)
    if any(
        isinstance(item, bool) or not isinstance(item, int) or not 1 <= item <= 9_999
        for item in numbers
    ) or len(set(numbers)) != len(numbers):
        raise ValueError("tool numbers must be unique integers in 1..9999")
    provider = CadDomainProvider(
        artifact_root=artifact_root,
        artifact_resolver=artifact_resolver,
    )
    records = []
    for tool_id in DOMAIN_TOOL_IDS:
        descriptor = _descriptor(
            tool_id,
            tool_numbers[tool_id],
            proof_refs=proof_refs,
        )
        records.append(DomainRuntimeRecord(descriptor, provider.runtime_handler(tool_id)))
    return tuple(records)


def _descriptor(tool_id: str, tool_number: int, *, proof_refs: tuple[str, ...]) -> dict[str, Any]:
    metadata = _METADATA[tool_id]
    parameters_schema = input_schema(tool_id)
    output_schema = _output_schema()
    schema_digest = _digest({"parameters": parameters_schema, "result": output_schema})
    return {
        "artifacts": {
            "input_state_types": ["cad_authored_state"],
            "input_types": ["cad_artifact"],
            "output_state_types": ["cad_authored_state", "cad_derived_evidence"],
            "output_types": metadata["outputs"],
        },
        "availability": {
            "handler_state": "installed",
            "operational_state": "proven" if proof_refs else "unproven",
            "proof_refs": sorted(set(proof_refs)),
            "reason_code": "known_good_gate" if proof_refs else "operational_proof_pending",
        },
        "contract_version": "lattice.tool-descriptor.v3",
        "description": metadata["description"],
        "execution": {
            "cancellation": "cooperative",
            "cost_class": "medium",
            "idempotency": "generation_key",
            "latency_class": "long" if metadata["timeout"] > 120 else "short",
            "max_retries": 1,
            "quiescence_required": True,
            "resource_class": "host_cad_kernel",
            "retry": "durable_idempotent",
            "timeout_seconds": metadata["timeout"],
        },
        "governance": {
            "approval": "none",
            "containment": "cooperative",
            "host_capabilities": ["cadquery.2_8", "ocp.7_9"],
            "preconditions": ["generation_current", "private_artifact_root"],
            "risk": "medium",
            "runtime_risk_class": "mutation",
            "side_effect": "artifact_write",
            "trust": "trusted_host",
        },
        "input_schema": parameters_schema,
        "lifecycle": {
            "deprecated": False,
            "migration": None,
            "replacement_tool_id": None,
        },
        "namespace": _NAMESPACE,
        "output_schema": output_schema,
        "provider_id": DOMAIN_PROVIDER_ID,
        "schema_digest": schema_digest,
        "selection": {
            "category": metadata["family"],
            "family": metadata["family"],
            "summary": metadata["description"],
            "tags": metadata["tags"],
        },
        "tool_id": tool_id,
        "tool_number": tool_number,
        "verification": {
            "oracle_classes": ["independent_artifact_oracle", "mutation_discrimination"],
            "required_evidence": ["artifact_sha256", "authored_state_hash", "independent_reimport"],
            "validator_classes": ["artifact_binding", "domain_invariant", "schema"],
        },
        "version": DOMAIN_TOOL_VERSIONS[tool_id],
        "workflow": {
            "closure_hints": [],
            "mandatory_companions": [],
            "mutually_exclusive": [],
            "prerequisites": [],
            "successors": [],
        },
    }


def _output_schema() -> dict[str, Any]:
    return {
        "additionalProperties": False,
        "properties": {
            "artifact_count": {"maximum": 32, "minimum": 0, "type": "integer"},
            "authored_state_sha256": {"pattern": "^[a-f0-9]{64}$", "type": "string"},
            "replayed": {"type": "boolean"},
            "result_artifact_id": {
                "type": ["null", "string"],
                "maxLength": 128,
                "pattern": "^[a-z][a-z0-9_.-]{2,127}$",
            },
            "status": {"const": "success"},
            "tool_id": {"enum": list(DOMAIN_TOOL_IDS), "type": "string"},
            "warning_codes": {
                "items": {"maxLength": 80, "type": "string"},
                "maxItems": 64,
                "type": "array",
            },
        },
        "required": [
            "artifact_count",
            "authored_state_sha256",
            "replayed",
            "result_artifact_id",
            "status",
            "tool_id",
            "warning_codes",
        ],
        "type": "object",
    }


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
