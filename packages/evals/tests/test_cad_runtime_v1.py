from __future__ import annotations

from pathlib import Path

import pytest

from cad_feature_tools.domain_v1.contracts import DomainExecutionError
from evals.cad_runtime_v1 import _PublishingCADRuntime
from model_router.router import ProviderToolCall
from tool_runtime.audit import ToolAudit
from tool_runtime.contracts import NAMESPACE, ToolDescriptor
from tool_runtime.registry import ToolRegistry
from tool_runtime.runtime import ToolRuntime, ToolRuntimeError


def _thermal_with_foreign_density() -> dict[str, object]:
    return {
        "document_id": "thermal-publishing-diagnostic",
        "plan": {
            "field_samples": 13,
            "kind": "thermal",
            "parameters": {
                "area": 900.0,
                "cold_temperature_c": 25.0,
                "conductivity_w_mk": 167.0,
                "contact_resistance_k_w": 0.5,
                "density_kg_m3": 2_700.0,
                "hot_temperature_c": 85.0,
                "length": 30.0,
            },
        },
        "schema_version": 1,
        "units": "mm",
    }


def test_publishing_runtime_preserves_only_typed_provider_code_and_path(tmp_path: Path) -> None:
    publishing = _PublishingCADRuntime(
        provider_root=tmp_path / "provider",
        store=object(),
        ledger_root=tmp_path / "ledger",
    )
    arguments = _thermal_with_foreign_density()

    with pytest.raises(DomainExecutionError, match="^CAD provider rejected the call$") as direct:
        publishing._execute_provider(
            tool_id="analysis.engineering",
            call_id="publishing-direct",
            generation="publishing-direct",
            arguments=arguments,
        )
    assert direct.value.code == "invalid_plan_schema"
    assert direct.value.path == "arguments.plan.parameters.density_kg_m3"
    assert "unsupported" not in str(direct.value)

    descriptor = ToolDescriptor(
        namespace=NAMESPACE,
        tool_number=51,
        tool_id="analysis.engineering",
        version="1.0.1",
        description="Exercise the typed CAD publishing diagnostic boundary.",
        parameters={"additionalProperties": True, "properties": {}, "type": "object"},
        result={"additionalProperties": True, "properties": {}, "type": "object"},
    )
    registry = ToolRegistry()
    registry.register(
        descriptor,
        lambda invocation: publishing._execute_provider(
            tool_id="analysis.engineering",
            call_id=invocation.call_id,
            generation=invocation.generation,
            arguments=invocation.arguments,
        ),
    )
    audit = ToolAudit(tmp_path / "tool-audit.jsonl")
    runtime = ToolRuntime(
        registry,
        audit,
        generation_supplier=lambda: "publishing-runtime",
    )
    call = ProviderToolCall(
        "publishing-runtime-call",
        "analysis.engineering",
        arguments,
        "publishing-runtime-idempotency",
    )
    with pytest.raises(ToolRuntimeError, match="^tool execution failed$") as public:
        runtime.execute(call, generation="publishing-runtime")
    assert public.value.diagnostic_code == "invalid_plan_schema"
    assert public.value.diagnostic_path == "arguments.plan.parameters.density_kg_m3"
    assert "density_kg_m3" not in str(public.value)
    assert "unsupported" not in audit.path.read_text(encoding="utf-8")
