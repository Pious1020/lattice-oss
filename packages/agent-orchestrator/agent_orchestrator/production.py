"""Trusted production composition for the universal engineering tool runtime."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from threading import Event, RLock
from typing import Any

from advanced_cad.runtime_provider import RuntimeProviderBridge, runtime_descriptor
from cad_feature_tools.provider import CadFeatureToolsProvider
from cad_runner.containment import (
    detect_capabilities,
    reset_generated_cad_probe_cache,
)
from engineering_workspaces.artifacts import ContentAddressedArtifactStore
from engineering_workspaces.cam import CamCatalog, CamToolService
from engineering_workspaces.contained_executor import CadRunnerContainedExecutor
from engineering_workspaces.provider import (
    EngineeringCapabilityUnavailable,
    build_engineering_tools,
    engineering_descriptors,
)
from engineering_workspaces.render_tool import RenderService, build_render_tool
from engineering_workspaces.static_stress import (
    StaticStressService,
    build_static_stress_tool,
    detect_static_stress_capability,
)
from engineering_workspaces.static_stress.calculix_adapter import CalculixAdapter
from engineering_workspaces.static_stress.gmsh_adapter import GmshAdapter
from model_router.clients.cerebras_client import CerebrasModel
from model_router.clients.zai_client import ZAIModel
from model_router.router import (
    Ledger,
    ProviderToolCall,
    Router,
    TIERS,
    authoring_model_id,
    build_authoring_model,
    build_text_model,
    resolved_authoring_provider,
    resolved_text_provider,
)
from research_tools.client import SafeResearchClient
from research_tools.provider import ZAIResearchProvider
from tool_runtime.audit import ToolAudit
from tool_runtime.contracts import NAMESPACE, ToolDescriptor, ToolResult
from tool_runtime.registry import RegisteredTool, ToolRegistry
from tool_runtime.runtime import RuntimeLimits, ToolRuntime

from .contextfish_shadow import (
    ContextFishShadowObserver,
    ContextFishSubprocessObserver,
)
from .coordinator import AssistantCoordinator
from .full_plan import FullPlanAuthorer, FullPlanExecutor
from .generated_cad import GeneratedCadExecutor
from .tool_discovery import CapabilityRegistry
from .universal_runtime import (
    ResearchEvidenceIntake,
    _ResearchEvidenceVerifier,
)
from .verification_adapters import (
    ArtifactMeasurementRunner,
    ArtifactViewportCapture,
    KernelMeasurementRunner,
    TechnicalViewportCapture,
    build_vision_inspector,
)


TRUSTED_CAD_ENTRY_POINTS: dict[str, str] = {
    "advanced_022_form_sculpt": "advanced_cad.runtime_provider:provide_022_form_sculpt",
    "advanced_023_edit_form": "advanced_cad.runtime_provider:provide_023_edit_form",
    "advanced_024_thicken": "advanced_cad.runtime_provider:provide_024_thicken",
    "advanced_025_patch": "advanced_cad.runtime_provider:provide_025_patch",
    "advanced_026_stitch": "advanced_cad.runtime_provider:provide_026_stitch",
    "advanced_027_joint": "advanced_cad.runtime_provider:provide_027_joint",
    "advanced_028_as_built_joint": ("advanced_cad.runtime_provider:provide_028_as_built_joint"),
    "advanced_029_drive_joints": "advanced_cad.runtime_provider:provide_029_drive_joints",
    "advanced_030_contact_sets": "advanced_cad.runtime_provider:provide_030_contact_sets",
    "advanced_031_measure": "advanced_cad.runtime_provider:provide_031_measure",
    "advanced_032_section_analysis": ("advanced_cad.runtime_provider:provide_032_section_analysis"),
    "advanced_033_interference": "advanced_cad.runtime_provider:provide_033_interference",
    "advanced_034_construct_plane": ("advanced_cad.runtime_provider:provide_034_construct_plane"),
    "advanced_035_construct_axis": ("advanced_cad.runtime_provider:provide_035_construct_axis"),
    "advanced_036_construct_point": ("advanced_cad.runtime_provider:provide_036_construct_point"),
    "feature_kernel": "cad_feature_tools.provider:create_provider",
}

CONTEXTFISH_MODE_ENV = "LATTICE_CONTEXTFISH_MODE"
CONTEXTFISH_BINARY_ENV = "LATTICE_CONTEXTFISH_BIN"
EXPERIMENTAL_GENERATED_CAD_ENV = "LATTICE_EXPERIMENTAL_GENERATED_CAD"
GENERATED_ENGINEERING_WORKBENCH_ENV = "LATTICE_GENERATED_ENGINEERING_WORKBENCH"
_RESEARCH_EVIDENCE_HMAC_KEY_ENV = "LATTICE_RESEARCH_EVIDENCE_HMAC_KEY"
# The generated-CAD probe spawns real sandboxed children, so it can fail
# transiently when the host is saturated (notably when the desktop app starts
# its backend while still compiling). A single failure would otherwise disable
# the feature for the whole process lifetime, so re-probe a bounded number of
# times before concluding the host genuinely lacks strong containment.
GENERATED_CAD_PROBE_ATTEMPTS = 3
GENERATED_CAD_PROBE_RETRY_DELAY_S = 1.0


def _probe_generated_cad_containment(
    *,
    attempts: int = GENERATED_CAD_PROBE_ATTEMPTS,
    delay_s: float = GENERATED_CAD_PROBE_RETRY_DELAY_S,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Probe strong generated-CAD containment, tolerating transient failures."""

    for attempt in range(1, attempts + 1):
        if detect_capabilities().strong_generated_cad:
            return True
        if attempt < attempts:
            # The probe memoizes its result, so clear it before re-probing.
            reset_generated_cad_probe_cache()
            sleep(delay_s)
    return False


_RESULT_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["success"]},
        "tool_id": {"type": "string", "minLength": 3, "maxLength": 128},
        "result_artifact_id": {"type": "string", "minLength": 3, "maxLength": 128},
        "artifact_count": {"type": "integer", "minimum": 1, "maximum": 32},
        "warnings": {
            "type": "array",
            "items": {"type": "string", "maxLength": 512},
            "maxItems": 64,
        },
    },
    "required": [
        "status",
        "tool_id",
        "result_artifact_id",
        "artifact_count",
        "warnings",
    ],
    "additionalProperties": False,
}
_PRIVATE_KEYS = frozenset({"path", "workspace"})
_SAFE_KIND = re.compile(r"^[a-z][a-z0-9_.-]{2,127}$")
_BOUNDED_MM = {
    "type": "number",
    "exclusiveMinimum": -1_000_001,
    "exclusiveMaximum": 1_000_001,
}
_POSITIVE_MM = {"type": "number", "exclusiveMinimum": 0, "maximum": 1_000_000}
_POINT_2D = {
    "type": "array",
    "prefixItems": [_BOUNDED_MM, _BOUNDED_MM],
    "minItems": 2,
    "maxItems": 2,
}
_INLINE_EXTRUDE_PROFILE = {
    "oneOf": [
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["type", "width_mm", "height_mm"],
            "properties": {
                "type": {"const": "rectangle"},
                "width_mm": _POSITIVE_MM,
                "height_mm": _POSITIVE_MM,
                "center_mm": _POINT_2D,
                "centered": {"type": "boolean"},
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["type", "radius_mm"],
            "properties": {
                "type": {"const": "circle"},
                "radius_mm": _POSITIVE_MM,
                "center_mm": _POINT_2D,
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["type", "points_mm", "closed"],
            "properties": {
                "type": {"const": "polygon"},
                "points_mm": {
                    "type": "array",
                    "items": _POINT_2D,
                    "minItems": 3,
                    "maxItems": 256,
                },
                "closed": {"const": True},
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["profile_id"],
            "properties": {
                "profile_id": {
                    "type": "string",
                    "pattern": "^[A-Za-z][A-Za-z0-9_.:-]{0,127}$",
                }
            },
        },
        {
            "type": "object",
            "additionalProperties": False,
            "required": ["sketch_id"],
            "properties": {
                "sketch_id": {
                    "type": "string",
                    "pattern": "^[A-Za-z][A-Za-z0-9_.:-]{0,127}$",
                }
            },
        },
    ],
}


@dataclass(frozen=True)
class ProductionToolAvailability:
    tool_number: int
    tool_id: str
    available: bool
    reason: str | None = None

    def as_mapping(self) -> dict[str, object]:
        return {
            "available": self.available,
            "reason": self.reason,
            "tool_id": self.tool_id,
            "tool_number": self.tool_number,
        }


@dataclass(frozen=True)
class ProductionToolStack:
    execution_registry: ToolRegistry
    capability_registry: CapabilityRegistry
    runtime: "GenerationBoundToolRuntime"
    artifact_store: ContentAddressedArtifactStore
    host_capabilities: tuple[str, ...]
    tool_availability: tuple[ProductionToolAvailability, ...]
    availability_manifest_path: Path
    research_evidence_intake: ResearchEvidenceIntake | None = None

    @property
    def genuinely_live_tool_count(self) -> int:
        return sum(item.available for item in self.tool_availability)

    @property
    def unavailable_tools(self) -> tuple[ProductionToolAvailability, ...]:
        return tuple(item for item in self.tool_availability if not item.available)


def _research_evidence_intake_from_environment() -> ResearchEvidenceIntake | None:
    """Load the verification-only research trust anchor at composition time."""

    encoded = os.environ.get(_RESEARCH_EVIDENCE_HMAC_KEY_ENV)
    if encoded is None:
        return None
    if re.fullmatch(r"[0-9A-Fa-f]{64}", encoded) is None:
        raise ValueError("configured research evidence verification key is invalid")
    return ResearchEvidenceIntake(_ResearchEvidenceVerifier(bytes.fromhex(encoded)))


class GenerationBoundToolRuntime:
    """Keep each immutable design generation bound for its entire tool call."""

    def __init__(
        self,
        registry: ToolRegistry,
        audit: ToolAudit,
        *,
        limits: RuntimeLimits | None = None,
        containment_available: bool = False,
    ) -> None:
        self.registry = registry
        self.audit = audit
        self.limits = limits
        self.containment_available = containment_available
        self._lock = RLock()
        self._by_generation: dict[str, ToolRuntime] = {}

    def execute(
        self,
        call: ProviderToolCall,
        *,
        generation: str,
        approved_tool_ids: frozenset[str] = frozenset(),
        cancelled: Event | None = None,
    ) -> ToolResult:
        with self._lock:
            runtime = self._by_generation.get(generation)
            if runtime is None:
                runtime = ToolRuntime(
                    self.registry,
                    self.audit,
                    generation_supplier=lambda current=generation: current,
                    limits=self.limits,
                    containment_available=self.containment_available,
                )
                self._by_generation[generation] = runtime
        return runtime.execute(
            call,
            generation=generation,
            approved_tool_ids=approved_tool_ids,
            cancelled=cancelled,
        )


class _ParametricRuntimeAdapter:
    def __init__(
        self,
        *,
        provider_root: Path,
        store: ContentAddressedArtifactStore,
    ) -> None:
        provider_root.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.root = provider_root.resolve(strict=True)
        self.provider = CadFeatureToolsProvider(artifact_root=self.root)
        self.store = store
        self._lock = RLock()
        self._descriptors = {item["tool_id"]: item for item in self.provider.descriptors()}

    def records(self) -> tuple[RegisteredTool, ...]:
        records: list[RegisteredTool] = []
        for raw in sorted(
            self._descriptors.values(),
            key=lambda item: (int(item["sequence"]), str(item["tool_id"])),
        ):
            parameters = deepcopy(raw["input_schema"]["properties"]["arguments"])
            if raw["tool_id"] == "solid.extrude":
                parameters["properties"]["profile"] = _INLINE_EXTRUDE_PROFILE
            for embedded_field in ("document", "plan"):
                embedded_schema = parameters["properties"].get(embedded_field)
                if isinstance(embedded_schema, dict):
                    # These are trusted in-repository IR payloads. The generic
                    # runtime otherwise treats a typed object with no declared
                    # properties as empty-only; the CAD provider performs the
                    # deeper stable-ID, collection, and selector validation.
                    embedded_schema["additionalProperties"] = True
            risk = (
                "analysis"
                if raw["risk_class"] in {"read", "analysis", "inspection_only"}
                else "mutation"
            )
            descriptor = ToolDescriptor(
                namespace=NAMESPACE,
                tool_number=int(raw["sequence"]),
                tool_id=str(raw["tool_id"]),
                version=str(raw["version"]),
                description=str(raw["description"]),
                parameters=parameters,
                result=_RESULT_SCHEMA,
                capabilities=tuple(sorted(set(raw["required_capabilities"]))),
                risk=risk,
                approval_required=False,
                containment="none",
                timeout_s=120.0,
                max_retries=0,
            )
            records.append(
                RegisteredTool(
                    descriptor,
                    lambda invocation, tool_id=descriptor.tool_id: self.execute(
                        tool_id, invocation
                    ),
                )
            )
        return tuple(records)

    def execute(self, tool_id: str, invocation: Any) -> dict[str, Any]:
        checkpoint = getattr(invocation, "checkpoint", None)
        if callable(checkpoint):
            checkpoint()
        arguments = getattr(invocation, "arguments", invocation)
        generation = str(getattr(invocation, "generation", "direct"))
        call_id = str(getattr(invocation, "call_id", f"direct-{tool_id}"))
        if not isinstance(arguments, Mapping):
            raise TypeError("parametric tool arguments must be a mapping")
        with self._lock:
            result = self.provider.execute(
                {
                    "arguments": dict(arguments),
                    "call_id": call_id,
                    "dry_run": False,
                    "generation": generation,
                    "tool_id": tool_id,
                    "tool_version": self._descriptors[tool_id]["version"],
                    "workspace": str(self.root),
                }
            )
            if result.get("status") != "success":
                error = result.get("error")
                code = error.get("code") if isinstance(error, Mapping) else "execution_error"
                raise RuntimeError(f"parametric tool rejected the call ({code})")
            references = self._publish_files(result, generation=generation)
            sanitized = _without_private_paths(result, private_root=self.root)
            result_ref = self.store.publish_json(
                kind="cad_feature_result",
                value=sanitized,
                generation=generation,
            )
            references.append(result_ref.to_mapping())
        if callable(checkpoint):
            checkpoint()
        warnings = result.get("warnings", ())
        return {
            "output": {
                "status": "success",
                "tool_id": tool_id,
                "result_artifact_id": result_ref.id,
                "artifact_count": len(references),
                "warnings": [
                    str(item)[:512]
                    for item in warnings
                    if isinstance(item, (str, int, float, bool))
                ][:64],
            },
            "artifacts": references,
            "events": [],
        }

    def _publish_files(
        self, result: Mapping[str, Any], *, generation: str
    ) -> list[dict[str, object]]:
        artifacts = result.get("artifacts")
        files = artifacts.get("files") if isinstance(artifacts, Mapping) else None
        if not isinstance(files, list):
            return []
        references: list[dict[str, object]] = []
        for raw in files:
            if not isinstance(raw, Mapping):
                raise RuntimeError("parametric provider returned an invalid artifact record")
            source = Path(str(raw.get("path", "")))
            resolved = source.resolve(strict=True)
            if self.root not in resolved.parents or resolved.is_symlink():
                raise RuntimeError("parametric provider artifact escaped its trusted root")
            kind = str(raw.get("artifact_type", "")).casefold().replace("-", "_")
            if not _SAFE_KIND.fullmatch(kind):
                raise RuntimeError("parametric provider returned an invalid artifact kind")
            expected = str(raw.get("sha256", "")).casefold()
            if hashlib.sha256(resolved.read_bytes()).hexdigest() != expected:
                raise RuntimeError("parametric provider artifact digest changed before publication")
            if resolved.stat().st_size != raw.get("size_bytes"):
                raise RuntimeError("parametric provider artifact size changed before publication")
            reference = self.store.import_file(
                resolved,
                kind=kind,
                media_type=_media_type(resolved),
                generation=generation,
                expected_sha256=expected,
                suffix=_artifact_suffix(resolved),
            )
            references.append(reference.to_mapping())
        return references


class _AdvancedRuntimeAdapter:
    def __init__(self) -> None:
        self._lock = RLock()
        self._bridges: dict[str, RuntimeProviderBridge] = {}

    def execute(self, tool_number: int, invocation: Any) -> dict[str, Any]:
        generation = str(getattr(invocation, "generation", "direct"))
        with self._lock:
            bridge = self._bridges.setdefault(generation, RuntimeProviderBridge())
        return bridge.execute(tool_number, invocation)


def verify_installed_cad_entry_points() -> None:
    selected = {
        str(item.name): str(item.value)
        for item in metadata.entry_points(group=NAMESPACE)
        if str(item.name) in TRUSTED_CAD_ENTRY_POINTS
    }
    if selected != TRUSTED_CAD_ENTRY_POINTS:
        raise RuntimeError("installed CAD providers do not match the trusted host allowlist")


def _engineering_unavailable_handler(
    tool_id: str,
    reason: str,
) -> Callable[[Any], dict[str, Any]]:
    if not reason.strip():
        raise ValueError("engineering tool unavailability requires a reason")

    def unavailable(_invocation: Any) -> dict[str, Any]:
        raise EngineeringCapabilityUnavailable(f"{tool_id} unavailable: {reason}")

    return unavailable


def _static_stress_service(
    store: ContentAddressedArtifactStore,
    *,
    containment_available: bool,
) -> tuple[StaticStressService | None, str | None]:
    capability = detect_static_stress_capability(
        containment_available=containment_available,
    )
    if not capability.available:
        return None, capability.reason or "static-stress capability probe rejected the host"
    executor = CadRunnerContainedExecutor()
    return (
        StaticStressService(
            resolver=store,
            publisher=store,
            gmsh=GmshAdapter(capability, executor),
            calculix=CalculixAdapter(capability, executor),
        ),
        None,
    )


def _compose_production_engineering_tools(
    store: ContentAddressedArtifactStore,
    *,
    containment_available: bool,
    cam_catalog: CamCatalog | None,
) -> tuple[
    tuple[RegisteredTool, ...],
    tuple[ProductionToolAvailability, ...],
]:
    descriptors = engineering_descriptors()
    stress_service, stress_reason = _static_stress_service(
        store,
        containment_available=containment_available,
    )
    render_service = RenderService(resolver=store, publisher=store)
    records_by_id: dict[str, RegisteredTool] = {
        "render.scene": build_render_tool(render_service),
    }
    unavailable_reasons: dict[str, str] = {}

    if cam_catalog is not None:
        cam_service = CamToolService(store, catalog=cam_catalog)
        composed = build_engineering_tools(
            render_service=render_service,
            cam_service=cam_service,
            static_stress_service=stress_service,
        )
        records_by_id.update({item.descriptor.tool_id: item for item in composed})
        if stress_service is None:
            records_by_id.pop("stress.static", None)
    else:
        for descriptor in descriptors:
            if descriptor.tool_id.startswith("cam."):
                unavailable_reasons[descriptor.tool_id] = (
                    "a real immutable host-owned CAM catalog was not configured"
                )

    if stress_service is not None:
        records_by_id["stress.static"] = build_static_stress_tool(stress_service)
    else:
        unavailable_reasons["stress.static"] = stress_reason or (
            "the static-stress capability probe rejected the host"
        )

    records: list[RegisteredTool] = []
    availability: list[ProductionToolAvailability] = []
    for descriptor in descriptors:
        record = records_by_id.get(descriptor.tool_id)
        reason = unavailable_reasons.get(descriptor.tool_id)
        if record is None:
            if reason is None:
                raise RuntimeError(
                    f"engineering tool {descriptor.tool_id} has neither a service nor a reason"
                )
            record = RegisteredTool(
                descriptor,
                _engineering_unavailable_handler(descriptor.tool_id, reason),
            )
        records.append(record)
        availability.append(
            ProductionToolAvailability(
                tool_number=descriptor.tool_number,
                tool_id=descriptor.tool_id,
                available=reason is None,
                reason=reason,
            )
        )
    return tuple(records), tuple(availability)


def _write_tool_availability_manifest(
    root: Path,
    availability: tuple[ProductionToolAvailability, ...],
) -> Path:
    path = root / "tool-availability.json"
    payload = {
        "genuinely_live_tool_count": sum(item.available for item in availability),
        "registered_tool_count": len(availability),
        "schema": "lattice.production-tool-availability/v1",
        "tools": [item.as_mapping() for item in availability],
    }
    encoded = (
        json.dumps(
            payload,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        + "\n"
    ).encode("utf-8")
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=root,
            prefix=".tool-availability.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(encoded)
            temporary.flush()
            os.fsync(temporary.fileno())
        temporary_path.chmod(0o600)
        os.replace(temporary_path, path)
    finally:
        if temporary_path is not None and temporary_path.exists():
            temporary_path.unlink()
    return path


def build_production_tool_stack(
    root: str | Path,
    *,
    engineering_tools: Iterable[RegisteredTool] | None = None,
    engineering_tool_availability: Iterable[ProductionToolAvailability] | None = None,
    activate_production_engineering_tools: bool = False,
    cam_catalog: CamCatalog | None = None,
    verify_entry_points: bool = True,
    containment_available: bool = False,
) -> ProductionToolStack:
    """Build one real descriptor/handler set for universal tools 1 through 45."""

    host_root = Path(root).expanduser()
    if not host_root.is_absolute():
        raise ValueError("production tool root must be absolute")
    host_root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if host_root.is_symlink():
        raise ValueError("production tool root must not be a symlink")
    if verify_entry_points:
        verify_installed_cad_entry_points()

    store = ContentAddressedArtifactStore(host_root / "artifacts")
    registry = ToolRegistry()
    parametric = _ParametricRuntimeAdapter(
        provider_root=host_root / "parametric-work",
        store=store,
    )
    for record in parametric.records():
        registry.register(record.descriptor, record.handler)

    advanced = _AdvancedRuntimeAdapter()
    for number in range(22, 37):
        descriptor = ToolDescriptor.from_mapping(runtime_descriptor(number))
        registry.register(
            descriptor,
            lambda invocation, tool_number=number: advanced.execute(tool_number, invocation),
        )

    if activate_production_engineering_tools and engineering_tools is not None:
        raise ValueError(
            "production engineering composition and injected engineering tools are mutually exclusive"
        )
    if activate_production_engineering_tools:
        records, engineering_availability = _compose_production_engineering_tools(
            store,
            containment_available=containment_available,
            cam_catalog=cam_catalog,
        )
    elif engineering_tools is not None:
        records = tuple(engineering_tools)
        if engineering_tool_availability is None:
            raise ValueError("injected engineering tools require explicit per-tool availability")
        engineering_availability = tuple(engineering_tool_availability)
    else:
        unavailable_reason = "production engineering service was not composed"
        engineering_availability = tuple(
            ProductionToolAvailability(
                tool_number=descriptor.tool_number,
                tool_id=descriptor.tool_id,
                available=False,
                reason=unavailable_reason,
            )
            for descriptor in engineering_descriptors()
        )
        records = tuple(
            RegisteredTool(
                descriptor,
                _engineering_unavailable_handler(
                    descriptor.tool_id,
                    unavailable_reason,
                ),
            )
            for descriptor in engineering_descriptors()
        )

    expected_engineering_ids = {descriptor.tool_id for descriptor in engineering_descriptors()}
    record_ids = {record.descriptor.tool_id for record in records}
    availability_by_id = {item.tool_id: item for item in engineering_availability}
    if (
        len(records) != 9
        or len(record_ids) != 9
        or record_ids != expected_engineering_ids
        or set(availability_by_id) != expected_engineering_ids
    ):
        raise RuntimeError(
            "production engineering composition must account for tools 37 through 45 exactly"
        )
    for record in records:
        status = availability_by_id[record.descriptor.tool_id]
        if status.tool_number != record.descriptor.tool_number or status.available is (
            status.reason is not None
        ):
            raise RuntimeError(
                "production engineering availability is inconsistent with its tool record"
            )
        registry.register(record.descriptor, record.handler)

    descriptors = registry.descriptors()
    if tuple(item.tool_number for item in descriptors) != tuple(range(1, 46)):
        raise RuntimeError("production tool registry is not exactly universal tools 1 through 45")
    capability_registry = CapabilityRegistry.from_runtime_descriptors(descriptors)
    audit = ToolAudit(host_root / "audit" / "tool-runtime.jsonl")
    runtime = GenerationBoundToolRuntime(
        registry,
        audit,
        containment_available=containment_available,
    )
    available_engineering_ids = {
        item.tool_id for item in engineering_availability if item.available
    }
    host_capabilities = tuple(
        sorted(
            {
                capability
                for descriptor in descriptors
                if descriptor.tool_number <= 21 or descriptor.tool_id in available_engineering_ids
                for capability in descriptor.capabilities
            }
        )
    )
    tool_availability = tuple(
        ProductionToolAvailability(
            tool_number=descriptor.tool_number,
            tool_id=descriptor.tool_id,
            available=True,
        )
        for descriptor in descriptors[:36]
    ) + tuple(sorted(engineering_availability, key=lambda item: item.tool_number))
    availability_path = _write_tool_availability_manifest(
        host_root,
        tool_availability,
    )
    return ProductionToolStack(
        execution_registry=registry,
        capability_registry=capability_registry,
        runtime=runtime,
        artifact_store=store,
        host_capabilities=host_capabilities,
        tool_availability=tool_availability,
        availability_manifest_path=availability_path,
        research_evidence_intake=_research_evidence_intake_from_environment(),
    )


def build_production_coordinator(
    zai_api_key: str,
    cerebras_api_key: str,
    *,
    root: str | Path | None = None,
    verify_entry_points: bool = True,
    shadow_observer: ContextFishShadowObserver | None = None,
    cam_catalog: CamCatalog | None = None,
) -> AssistantCoordinator:
    """Construct the live coordinator lazily without performing a model call."""

    zai_key = _operator_key(zai_api_key)
    cerebras_key = _operator_key(cerebras_api_key)
    host_root = Path(root).expanduser() if root is not None else default_production_root()
    host_root = host_root.resolve()
    containment = detect_capabilities()
    engineering_containment_available = bool(
        getattr(containment, "resource_limits", False)
        and getattr(containment, "network_enforced", False)
        and getattr(containment, "filesystem_write_enforced", False)
    )
    stack = build_production_tool_stack(
        host_root / "tools",
        activate_production_engineering_tools=True,
        cam_catalog=cam_catalog,
        verify_entry_points=verify_entry_points,
        containment_available=engineering_containment_available,
    )
    governance = host_root / "governance"
    governance.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Built through the router's per-role seams rather than pinned to one
    # provider. This previously constructed every tier as a ZAIModel and injected
    # it into Router(models=...), which pre-filled the cache so provider
    # selection never ran for the app path -- an unfunded Z.AI account then
    # failed every request with a healthy provider configured.
    #
    # Explicit keys are still honoured when the configured provider is the one
    # they belong to; otherwise the seam resolves the client from configuration.
    if resolved_text_provider() == "zai":
        models: dict[str, Any] = {
            tier: ZAIModel(model_id=model_id, api_key=zai_key)
            for tier, model_id in TIERS.items()
        }
    else:
        models = {tier: build_text_model(tier) for tier in TIERS}
    if resolved_authoring_provider() == "cerebras":
        models["authoring"] = CerebrasModel(
            model_id=authoring_model_id(),
            api_key=cerebras_key,
        )
    else:
        models["authoring"] = build_authoring_model()
    router = Router(
        ledger=Ledger(path=governance / "model-budget.json"),
        models=models,
    )
    from dfma import DFMAEvaluator

    resolved_shadow = (
        shadow_observer
        if shadow_observer is not None
        else _contextfish_observer_from_environment(host_root)
    )
    verification_capture = TechnicalViewportCapture()
    # No credential: the vision lane reads its key from the environment through Router,
    # which is what puts it under the durable budget. AGENTS.md requires keys from env
    # vars only, and Router cannot carry a caller-supplied one.
    verification_inspector = build_vision_inspector()
    verification_measurements = KernelMeasurementRunner()
    configured_value = os.environ.get(GENERATED_ENGINEERING_WORKBENCH_ENV)
    if configured_value is None:
        configured_value = os.environ.get(EXPERIMENTAL_GENERATED_CAD_ENV, "1")
    generated_cad_configured = configured_value.strip().casefold() not in {
        "0",
        "false",
        "off",
    }
    generated_cad_containment_available: bool | Callable[[], bool] = False
    generated_cad_executor = None
    generated_cad_capture = None
    generated_cad_measurements = None
    if generated_cad_configured:
        # Build the adapters now and hand the coordinator the PROBE itself
        # rather than a decision made here. The probe spawns real sandboxed
        # children, so it fails while the host is saturated -- notably when the
        # desktop app starts this backend while it is still compiling itself.
        # Resolving once at startup would disable generated CAD for the whole
        # session; the coordinator instead re-probes on demand and memoizes
        # only a successful proof, so a genuinely unsupported host still
        # reports unavailable.
        generated_cad_containment_available = _probe_generated_cad_containment
        generated_cad_capture = ArtifactViewportCapture()
        generated_cad_measurements = ArtifactMeasurementRunner()
        generated_cad_executor = GeneratedCadExecutor(
            host_root / "tools" / "generated-cad-work",
            artifact_store=stack.artifact_store,
            router=router,
            verification_capture=generated_cad_capture,
            verification_inspector=verification_inspector,
            verification_measurements=generated_cad_measurements,
        )

    return AssistantCoordinator(
        host_root / "coordinator",
        registry=stack.capability_registry,
        runtime=stack.runtime,
        router=router,
        dfma_evaluator=DFMAEvaluator(),
        artifact_reader=stack.artifact_store,
        shadow_observer=resolved_shadow,
        build_plan_authorer=FullPlanAuthorer(router),
        build_plan_executor=FullPlanExecutor(
            host_root / "tools" / "full-plan-work",
            artifact_store=stack.artifact_store,
        ),
        generated_cad_executor=generated_cad_executor,
        generated_cad_capture=generated_cad_capture,
        generated_cad_measurements=generated_cad_measurements,
        generated_cad_configured=generated_cad_configured,
        generated_cad_containment_available=(generated_cad_containment_available),
        verification_capture=verification_capture,
        verification_inspector=verification_inspector,
        verification_measurements=verification_measurements,
        host_capabilities=stack.host_capabilities,
    )


def build_production_search_client(
    api_key: str,
    *,
    root: str | Path | None = None,
) -> SafeResearchClient:
    """Construct governed public-web search; reader attestation remains separate."""

    key = _operator_key(api_key)
    host_root = Path(root).expanduser() if root is not None else default_production_root()
    governance = host_root.resolve() / "research-governance"
    governance.mkdir(parents=True, mode=0o700, exist_ok=True)
    router = Router(ledger=Ledger(path=governance / "model-budget.json"))
    provider = ZAIResearchProvider(router=router, api_key=key)
    return SafeResearchClient(provider)


def _without_private_paths(value: Any, *, private_root: Path) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _without_private_paths(item, private_root=private_root)
            for key, item in value.items()
            if str(key).casefold() not in _PRIVATE_KEYS
        }
    if isinstance(value, list):
        return [_without_private_paths(item, private_root=private_root) for item in value]
    if isinstance(value, tuple):
        return [_without_private_paths(item, private_root=private_root) for item in value]
    if isinstance(value, str):
        try:
            candidate = Path(value)
            if candidate.is_absolute() and (
                candidate == private_root or private_root in candidate.parents
            ):
                return "[private-artifact]"
        except (OSError, ValueError):
            pass
    return value


def _artifact_suffix(path: Path) -> str:
    suffix = path.suffix.casefold()
    if re.fullmatch(r"\.[a-z0-9]{1,12}", suffix):
        return suffix
    return ".bin"


def _media_type(path: Path) -> str:
    return {
        ".bin": "application/octet-stream",
        ".gltf": "model/gltf+json",
        ".json": "application/json",
        ".py": "text/x-python",
        ".step": "model/step",
        ".stl": "model/stl",
    }.get(path.suffix.casefold(), "application/octet-stream")


def default_production_root() -> Path:
    configured = os.environ.get("LATTICE_TOOL_RUNTIME_DIR")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / ".lattice" / "tool-runtime"


def _contextfish_observer_from_environment(
    host_root: Path,
) -> ContextFishShadowObserver | None:
    mode = os.environ.get(CONTEXTFISH_MODE_ENV, "off").strip().casefold()
    if mode == "off":
        return None
    if mode != "shadow":
        raise ValueError(f"{CONTEXTFISH_MODE_ENV} must be 'off' or 'shadow'")
    configured = os.environ.get(CONTEXTFISH_BINARY_ENV)
    if not configured:
        raise ValueError(
            f"{CONTEXTFISH_BINARY_ENV} is required when ContextFish shadow mode is enabled"
        )
    binary = Path(configured)
    if not binary.is_absolute():
        raise ValueError(f"{CONTEXTFISH_BINARY_ENV} must be an absolute path")
    return ContextFishSubprocessObserver(
        binary,
        working_directory=(host_root / "contextfish-shadow").resolve(),
    )


def _operator_key(value: str) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > 8_192:
        raise ValueError("production service key must be bounded non-empty text")
    return value


__all__ = [
    "CONTEXTFISH_BINARY_ENV",
    "CONTEXTFISH_MODE_ENV",
    "EXPERIMENTAL_GENERATED_CAD_ENV",
    "GENERATED_ENGINEERING_WORKBENCH_ENV",
    "GenerationBoundToolRuntime",
    "ProductionToolStack",
    "TRUSTED_CAD_ENTRY_POINTS",
    "build_production_coordinator",
    "build_production_search_client",
    "build_production_tool_stack",
    "default_production_root",
    "verify_installed_cad_entry_points",
]
