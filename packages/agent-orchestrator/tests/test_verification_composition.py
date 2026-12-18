from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any


def _stub_vision_inspector() -> object:
    # Takes no credential: build_vision_inspector retired its api_key parameter when the
    # vision lane moved onto Router, which is what puts it under the durable budget.
    return object()


def _load_production_module() -> ModuleType:
    """Load composition before the verification-adapters branch is integrated."""

    adapter_path = Path(__file__).parents[1] / "agent_orchestrator" / "verification_adapters.py"
    if not adapter_path.is_file():
        adapters = ModuleType("agent_orchestrator.verification_adapters")
        adapters.KernelMeasurementRunner = type("KernelMeasurementRunner", (), {})
        adapters.TechnicalViewportCapture = type("TechnicalViewportCapture", (), {})
        adapters.build_vision_inspector = _stub_vision_inspector
        sys.modules[adapters.__name__] = adapters
    return importlib.import_module("agent_orchestrator.production")


def test_production_coordinator_wires_verification_without_live_calls(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    production = _load_production_module()
    monkeypatch.setenv(production.GENERATED_ENGINEERING_WORKBENCH_ENV, "0")
    calls: dict[str, Any] = {}
    capture = object()
    inspector = object()
    measurements = object()
    coordinator = object()
    router = object()
    artifact_store = object()
    stack = SimpleNamespace(
        capability_registry=object(),
        runtime=object(),
        artifact_store=artifact_store,
        host_capabilities=("cadquery",),
    )

    def build_tool_stack(
        root: Path,
        *,
        activate_production_engineering_tools: bool,
        cam_catalog: object | None,
        verify_entry_points: bool,
        containment_available: bool,
    ) -> object:
        calls["tool_stack"] = (
            root,
            activate_production_engineering_tools,
            cam_catalog,
            verify_entry_points,
            containment_available,
        )
        return stack

    def build_capture() -> object:
        calls["capture_count"] = calls.get("capture_count", 0) + 1
        return capture

    def build_measurements() -> object:
        calls["measurement_count"] = calls.get("measurement_count", 0) + 1
        return measurements

    def build_inspector() -> object:
        # No credential to record. The lane reads its key from the environment through
        # Router now, so there is no caller-supplied key to assert on.
        calls["vision_built"] = True
        return inspector

    def build_zai_model(*, model_id: str, api_key: str) -> object:
        calls.setdefault("zai_models", []).append((model_id, api_key))
        return object()

    def build_cerebras_model(*, model_id: str, api_key: str) -> object:
        calls["cerebras_model"] = (model_id, api_key)
        return object()

    def build_router(*, ledger: object, models: object) -> object:
        calls["router"] = (ledger, models)
        return router

    def build_coordinator(state_root: Path, **kwargs: Any) -> object:
        calls["coordinator"] = (state_root, kwargs)
        return coordinator

    monkeypatch.setattr(production, "build_production_tool_stack", build_tool_stack)
    monkeypatch.setattr(
        production,
        "detect_capabilities",
        lambda: SimpleNamespace(
            filesystem_write_enforced=False,
            network_enforced=False,
            resource_limits=False,
        ),
    )
    monkeypatch.setattr(production, "TechnicalViewportCapture", build_capture)
    monkeypatch.setattr(production, "KernelMeasurementRunner", build_measurements)
    monkeypatch.setattr(production, "build_vision_inspector", build_inspector)
    monkeypatch.setattr(production, "ZAIModel", build_zai_model)
    monkeypatch.setattr(production, "CerebrasModel", build_cerebras_model)
    monkeypatch.setattr(production, "Ledger", lambda **_kwargs: object())
    monkeypatch.setattr(production, "Router", build_router)
    monkeypatch.setattr(production, "FullPlanAuthorer", lambda _router: object())
    monkeypatch.setattr(
        production,
        "FullPlanExecutor",
        lambda _root, *, artifact_store: SimpleNamespace(artifact_store=artifact_store),
    )
    monkeypatch.setattr(production, "AssistantCoordinator", build_coordinator)

    dfma = ModuleType("dfma")
    dfma.DFMAEvaluator = lambda: object()
    monkeypatch.setitem(sys.modules, "dfma", dfma)

    runtime_root = tmp_path / "runtime"
    result = production.build_production_coordinator(
        "zai-fixture-placeholder",
        "cerebras-fixture-placeholder",
        root=runtime_root,
        verify_entry_points=False,
        shadow_observer=object(),
    )

    assert result is coordinator
    assert calls["tool_stack"] == (
        runtime_root.resolve() / "tools",
        True,
        None,
        False,
        False,
    )
    assert calls["capture_count"] == 1
    assert calls["measurement_count"] == 1
    # The vision lane no longer receives a caller-supplied key. It reads its credential
    # from the environment through Router, which is what brings it inside
    # LATTICE_MAX_RUN_COST_USD; asserting a key here would assert the retired contract.
    assert calls["vision_built"] is True
    state_root, coordinator_kwargs = calls["coordinator"]
    assert state_root == runtime_root.resolve() / "coordinator"
    assert coordinator_kwargs["verification_capture"] is capture
    assert coordinator_kwargs["verification_inspector"] is inspector
    assert coordinator_kwargs["verification_measurements"] is measurements
    assert coordinator_kwargs["generated_cad_executor"] is None
    assert coordinator_kwargs["generated_cad_capture"] is None
    assert coordinator_kwargs["generated_cad_measurements"] is None
    assert coordinator_kwargs["generated_cad_configured"] is False
    assert coordinator_kwargs["generated_cad_containment_available"] is False


def test_production_generated_cad_is_default_on_and_requires_strong_containment(
    tmp_path: Path,
    monkeypatch: Any,
) -> None:
    production = _load_production_module()
    monkeypatch.delenv(
        production.GENERATED_ENGINEERING_WORKBENCH_ENV,
        raising=False,
    )
    monkeypatch.delenv(production.EXPERIMENTAL_GENERATED_CAD_ENV, raising=False)
    calls: dict[str, Any] = {}
    artifact_store = object()
    stack = SimpleNamespace(
        capability_registry=object(),
        runtime=object(),
        artifact_store=artifact_store,
        host_capabilities=(),
    )
    router = object()
    generated_executor = object()
    generated_capture = object()
    generated_measurements = object()
    verification_inspector = object()

    monkeypatch.setattr(
        production,
        "build_production_tool_stack",
        lambda _root, *, activate_production_engineering_tools, cam_catalog, verify_entry_points, containment_available: (
            stack
        ),
    )
    monkeypatch.setattr(production, "TechnicalViewportCapture", lambda: object())
    monkeypatch.setattr(production, "KernelMeasurementRunner", lambda: object())
    monkeypatch.setattr(
        production,
        "build_vision_inspector",
        # No credential parameter: the vision factory retired it with the explicit-key path.
        lambda: verification_inspector,
    )
    monkeypatch.setattr(production, "ZAIModel", lambda **_kwargs: object())
    monkeypatch.setattr(production, "CerebrasModel", lambda **_kwargs: object())
    monkeypatch.setattr(production, "Ledger", lambda **_kwargs: object())
    monkeypatch.setattr(production, "Router", lambda **_kwargs: router)
    monkeypatch.setattr(production, "FullPlanAuthorer", lambda _router: object())
    monkeypatch.setattr(
        production,
        "FullPlanExecutor",
        lambda _root, *, artifact_store: object(),
    )
    monkeypatch.setattr(
        production,
        "detect_capabilities",
        lambda: SimpleNamespace(strong_generated_cad=True),
    )

    def build_generated_executor(
        root,
        *,
        artifact_store,
        router,
        verification_capture,
        verification_inspector,
        verification_measurements,
    ):
        calls["executor"] = (
            root,
            artifact_store,
            router,
            verification_capture,
            verification_inspector,
            verification_measurements,
        )
        return generated_executor

    monkeypatch.setattr(production, "GeneratedCadExecutor", build_generated_executor)
    monkeypatch.setattr(
        production,
        "ArtifactViewportCapture",
        lambda: generated_capture,
    )
    monkeypatch.setattr(
        production,
        "ArtifactMeasurementRunner",
        lambda: generated_measurements,
    )

    def build_coordinator(state_root: Path, **kwargs: Any) -> object:
        calls["coordinator"] = (state_root, kwargs)
        return object()

    monkeypatch.setattr(production, "AssistantCoordinator", build_coordinator)
    dfma = ModuleType("dfma")
    dfma.DFMAEvaluator = lambda: object()
    monkeypatch.setitem(sys.modules, "dfma", dfma)

    runtime_root = tmp_path / "runtime"
    production.build_production_coordinator(
        "zai-fixture-placeholder",
        "cerebras-fixture-placeholder",
        root=runtime_root,
        verify_entry_points=False,
        shadow_observer=object(),
    )

    assert calls["executor"] == (
        runtime_root.resolve() / "tools" / "generated-cad-work",
        artifact_store,
        router,
        generated_capture,
        verification_inspector,
        generated_measurements,
    )
    kwargs = calls["coordinator"][1]
    assert kwargs["generated_cad_executor"] is generated_executor
    assert kwargs["generated_cad_capture"] is generated_capture
    assert kwargs["generated_cad_measurements"] is generated_measurements
    assert kwargs["generated_cad_configured"] is True
    # Contract change: production now hands the coordinator the containment
    # PROBE rather than a decision resolved at startup. The probe spawns real
    # sandboxed children, so it fails while the host is saturated (the desktop
    # app starts this backend while still compiling itself) and a one-shot
    # decision disabled the feature for the whole session. Strong containment is
    # still mandatory -- the coordinator resolves the probe before any turn runs
    # and refuses when it does not prove out -- so this asserts the probe is
    # supplied and still reports True for this host.
    probe = kwargs["generated_cad_containment_available"]
    assert callable(probe)
    assert probe() is True
