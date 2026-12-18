from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest

from model_router.router import ProviderToolCall
from tool_runtime.runtime import ToolRuntimeError

from agent_orchestrator.production import (
    TRUSTED_CAD_ENTRY_POINTS,
    build_production_coordinator,
    build_production_search_client,
    build_production_tool_stack,
)


def test_real_production_registry_is_exactly_universal_tools_1_through_45(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("LATTICE_RESEARCH_EVIDENCE_HMAC_KEY", raising=False)
    stack = build_production_tool_stack(
        tmp_path,
        verify_entry_points=False,
    )

    descriptors = stack.execution_registry.descriptors()
    assert [item.tool_number for item in descriptors] == list(range(1, 46))
    assert descriptors[0].tool_id == "sketch.line"
    assert descriptors[20].tool_id == "solid.pattern"
    assert descriptors[21].tool_id == "advanced_cad.form_sculpt"
    assert descriptors[-1].tool_id == "cam.simulate"
    assert len(TRUSTED_CAD_ENTRY_POINTS) == 16
    assert stack.research_evidence_intake is None

    for descriptor in descriptors:
        orchestration = stack.capability_registry.get(descriptor.tool_id)
        assert orchestration.sequence == descriptor.tool_number
        assert orchestration.version == descriptor.version
        assert orchestration.input_schema == descriptor.parameters
        assert orchestration.output_schema == descriptor.result


def test_research_intake_uses_only_the_production_environment_trust_anchor(
    tmp_path,
    monkeypatch,
) -> None:
    monkeypatch.setenv(
        "LATTICE_RESEARCH_EVIDENCE_HMAC_KEY",
        (b"k" * 32).hex(),
    )
    stack = build_production_tool_stack(
        tmp_path / "configured",
        verify_entry_points=False,
    )

    assert stack.research_evidence_intake is not None
    assert not hasattr(stack.research_evidence_intake, "issue")

    monkeypatch.setenv("LATTICE_RESEARCH_EVIDENCE_HMAC_KEY", "not-a-key")
    with pytest.raises(ValueError, match="verification key is invalid"):
        build_production_tool_stack(
            tmp_path / "invalid",
            verify_entry_points=False,
        )


def test_parametric_tool_executes_and_republishes_only_opaque_artifacts(tmp_path) -> None:
    stack = build_production_tool_stack(
        tmp_path,
        verify_entry_points=False,
    )
    result = stack.runtime.execute(
        ProviderToolCall(
            call_id="line-call",
            tool_id="sketch.line",
            arguments={"start": [0.0, 0.0], "end": [10.0, 0.0]},
            idempotency_key="line-once",
        ),
        generation="generation-one",
    )

    assert result.output["status"] == "success"
    assert result.output["artifact_count"] == 1
    assert len(result.artifacts) == 1
    assert all(
        set(item)
        == {
            "id",
            "kind",
            "media_type",
            "sha256",
            "size_bytes",
            "generation",
        }
        for item in result.artifacts
    )
    assert "path" not in repr(result.as_mapping()).casefold()


def test_headphone_clamp_polygon_reaches_provider_and_publishes_step_stl(
    tmp_path,
) -> None:
    stack = build_production_tool_stack(
        tmp_path,
        verify_entry_points=False,
    )
    # The two horizontal arms leave exactly 76.2 mm (3 in) between their
    # inner faces, while the long back/hook region hangs below the desk.
    profile = {
        "type": "polygon",
        "points_mm": [
            [-20.0, 0.0],
            [90.0, 0.0],
            [90.0, 10.0],
            [0.0, 10.0],
            [0.0, 86.2],
            [90.0, 86.2],
            [90.0, 96.2],
            [-20.0, 96.2],
            [-20.0, 200.0],
            [-60.0, 200.0],
            [-60.0, 190.0],
            [-30.0, 190.0],
            [-30.0, -10.0],
            [-20.0, -10.0],
        ],
        "closed": True,
    }
    result = stack.runtime.execute(
        ProviderToolCall(
            call_id="headphone-clamp-solid",
            tool_id="solid.extrude",
            arguments={"profile": profile, "distance": 30.0},
            idempotency_key="headphone-clamp-solid-once",
        ),
        generation="generation-headphone-clamp",
    )

    renderable = [item for item in result.artifacts if item["kind"] in {"step", "stl"}]
    assert {item["kind"] for item in renderable} == {"step", "stl"}
    for item in renderable:
        resolved = stack.artifact_store.resolve(
            item["id"],
            expected_sha256=item["sha256"],
            generation="generation-headphone-clamp",
        )
        content = stack.artifact_store.read_bytes(resolved.ref)
        assert content
        assert len(content) == item["size_bytes"]
        assert hashlib.sha256(content).hexdigest() == item["sha256"]
        assert "path" not in item


def test_parametric_runtime_accepts_provider_validated_embedded_document(tmp_path) -> None:
    stack = build_production_tool_stack(
        tmp_path,
        verify_entry_points=False,
    )
    result = stack.runtime.execute(
        ProviderToolCall(
            call_id="existing-document-extrude",
            tool_id="solid.extrude",
            arguments={
                "document": {
                    "document_id": "document-existing",
                    "schema_version": 1,
                    "features": [],
                },
                "profile": {
                    "type": "rectangle",
                    "width_mm": 10.0,
                    "height_mm": 5.0,
                },
                "distance": 3.0,
                "feature_id": "feature-two",
            },
            idempotency_key="existing-document-extrude-once",
        ),
        generation="generation-existing-document",
    )

    assert result.output["status"] == "success"
    assert {item["kind"] for item in result.artifacts} >= {"step", "stl"}


def test_inline_extrude_profile_schema_stays_closed_and_bounded(tmp_path) -> None:
    stack = build_production_tool_stack(
        tmp_path,
        verify_entry_points=False,
    )
    with pytest.raises(ToolRuntimeError, match="arguments violate"):
        stack.runtime.execute(
            ProviderToolCall(
                call_id="unsafe-inline-profile",
                tool_id="solid.extrude",
                arguments={
                    "profile": {
                        "type": "rectangle",
                        "width_mm": 40.0,
                        "height_mm": 6.0,
                        "host_path": "/private/forbidden",
                    },
                    "distance": 25.0,
                },
                idempotency_key="unsafe-inline-profile-once",
            ),
            generation="generation-unsafe-profile",
        )


def test_engineering_tools_are_registered_but_capability_gated_by_default(
    tmp_path,
) -> None:
    stack = build_production_tool_stack(
        tmp_path,
        verify_entry_points=False,
    )

    assert [
        item.tool_number for item in stack.execution_registry.discover(stack.host_capabilities)
    ] == list(range(1, 37))
    manifest = stack.execution_registry.capability_manifest()
    assert [item["tool_number"] for item in manifest] == list(range(1, 46))
    assert all(item["available"] is False for item in manifest[36:])


def test_live_service_factories_are_lazy_and_use_environment_credentials(
    tmp_path,
    monkeypatch,
) -> None:
    """The production factories stay lazy, and the coordinator's vision lane uses its
    environment credential.

    The coordinator and search fixture arguments remain so their construction and policy checks
    stay covered; they are not vision credentials. The previous assertion that the vision factory
    accepted an explicit operator key was retired by the owner's decision on 2026-08-05: the
    vision lane moved onto the configured Gemini credential. AGENTS.md:82 requires model API calls
    to go through packages/model-router with keys from environment variables only.
    """
    from agent_orchestrator import production

    monkeypatch.setenv("LATTICE_TEXT_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "gemini-fixture-placeholder")
    monkeypatch.setenv("LATTICE_AUTHORING_PROVIDER", "gemini")
    monkeypatch.setenv(production.GENERATED_ENGINEERING_WORKBENCH_ENV, "0")
    monkeypatch.delenv("ZAI_API_KEY", raising=False)

    def fail_if_model_called(*_args: object, **_kwargs: object) -> None:
        pytest.fail("a production factory made a model call while being constructed")

    for method_name in (
        "call",
        "call_with_usage",
        "call_with_usage_bounded",
        "call_multimodal_with_usage_bounded",
        "call_external_provider",
        "call_tool_turn",
    ):
        monkeypatch.setattr(production.Router, method_name, fail_if_model_called)

    monkeypatch.setattr(
        production,
        "detect_capabilities",
        lambda: SimpleNamespace(
            filesystem_write_enforced=False,
            network_enforced=False,
            resource_limits=False,
        ),
    )

    vision_factory_calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    real_vision_factory = production.build_vision_inspector

    def build_environment_backed_inspector(*args: object, **kwargs: object):
        vision_factory_calls.append((args, kwargs))
        return real_vision_factory()

    monkeypatch.setattr(
        production,
        "build_vision_inspector",
        build_environment_backed_inspector,
    )

    coordinator = build_production_coordinator(
        "zai-fixture-placeholder",
        "cerebras-fixture-placeholder",
        root=tmp_path / "coordinator-runtime",
        verify_entry_points=False,
    )
    search = build_production_search_client(
        "zai-fixture-placeholder",
        root=tmp_path / "search-runtime",
    )

    assert vision_factory_calls == [((), {})]
    assert coordinator.verification_inspector.model is None
    assert coordinator.verification_inspector._router is not None
    assert coordinator.verification_inspector.model_id == "gemini-3.6-flash"
    assert coordinator.host_capabilities == (
        "cadquery",
        "geometry_evidence_v1",
        "opencascade",
        "parametric_ir_v2",
        "render.technical",
    )
    assert search.policy.max_results == 20


def test_generated_cad_probe_retries_past_a_transient_failure(monkeypatch) -> None:
    """A load-induced probe failure must not disable generated CAD for the process.

    The underlying probes memoize their result, so production re-probes a
    bounded number of times (clearing the memo first) before concluding the
    host genuinely lacks strong containment.
    """
    from agent_orchestrator import production

    results = iter([False, True])
    resets: list[int] = []
    sleeps: list[float] = []

    monkeypatch.setattr(
        production,
        "detect_capabilities",
        lambda: SimpleNamespace(strong_generated_cad=next(results)),
    )
    monkeypatch.setattr(production, "reset_generated_cad_probe_cache", lambda: resets.append(1))

    assert production._probe_generated_cad_containment(sleep=sleeps.append) is True
    # It cleared the memoized failure once and re-probed rather than caching it.
    assert resets == [1]
    assert sleeps == [production.GENERATED_CAD_PROBE_RETRY_DELAY_S]


def test_generated_cad_probe_gives_up_when_containment_is_truly_absent(
    monkeypatch,
) -> None:
    from agent_orchestrator import production

    calls: list[int] = []

    def _detect() -> SimpleNamespace:
        calls.append(1)
        return SimpleNamespace(strong_generated_cad=False)

    monkeypatch.setattr(production, "detect_capabilities", _detect)
    monkeypatch.setattr(production, "reset_generated_cad_probe_cache", lambda: None)

    assert production._probe_generated_cad_containment(sleep=lambda _s: None) is False
    assert len(calls) == production.GENERATED_CAD_PROBE_ATTEMPTS


def test_coordinator_reprobes_containment_instead_of_deciding_once(tmp_path) -> None:
    """A probe that fails once must not disable generated CAD for the session.

    The desktop app starts this backend while it is still compiling itself, so
    the first probe can fail under load. The coordinator takes the probe itself
    and re-resolves it, memoizing only a success.
    """
    from agent_orchestrator.coordinator import AssistantCoordinator

    outcomes = iter([False, True])
    coordinator = AssistantCoordinator.__new__(AssistantCoordinator)
    coordinator._generated_cad_containment_probe = lambda: next(outcomes)
    coordinator._generated_cad_containment_proven = False

    # First query fails, the next re-probes and proves out, then it stays proven
    # without probing again (the iterator would be exhausted otherwise).
    assert coordinator.generated_cad_containment_available is False
    assert coordinator.generated_cad_containment_available is True
    assert coordinator.generated_cad_containment_available is True


def test_generated_cad_capability_stays_unavailable_without_proven_containment() -> None:
    """Handing the coordinator a probe must not weaken the containment gate.

    The executor is now constructed whenever the experiment is configured, so
    the guarantee that generated code never runs uncontained rests on the
    capability gate that every generated-CAD turn consults first.
    """
    from agent_orchestrator.coordinator import AssistantCoordinator

    coordinator = AssistantCoordinator.__new__(AssistantCoordinator)
    coordinator._generated_cad_containment_probe = lambda: False
    coordinator._generated_cad_containment_proven = False
    coordinator.generated_cad_configured = True
    coordinator.generated_cad_executor = object()
    coordinator.generated_cad_capture = object()
    coordinator.generated_cad_measurements = object()
    coordinator.verification_inspector = object()

    capability = coordinator.generated_cad_capability()

    assert capability["available"] is False
    assert capability["containment_available"] is False
    assert capability["reason_code"] == "generated_cad_containment_unavailable"
