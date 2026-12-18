"""Structured-output planner for arbitrary advanced-CAD capability graphs."""

from __future__ import annotations

import json
from typing import Any

from model_router.router import Model, Router
from model_router.structured import StructuredOutputError, complete_json
from pydantic import ValidationError

from .capabilities import CAPABILITY_REGISTRY, CapabilityPlanningResponse
from .models import PlanningRequest
from .planner import _OutputBudgetModel, _RouterModel


CAPABILITY_SYSTEM_INSTRUCTIONS = """You are Lattice's advanced CAD capability planner.
Return exactly one JSON object matching CapabilityPlanningResponse. Decompose any mechanical brief
into components, features, and an acyclic tool-node DAG. This is capability planning, not recipe-family
classification. Tool IDs are restricted to the supplied registry. Copy attachments exactly from the
request and reference their IDs/selectors; never invent attachment contents. Choose parametric,
freeform, hybrid, or reference_only per feature. Use the registry's exact capability tier and valid
argument schema. Ask focused clarification questions for missing interfaces, dimensions, materials,
process, motion, loads, and tolerances. A question may block a node; do not fabricate its answer.
Return refusal only when the requested operation itself is unavailable from every registered tool,
not merely because evidence is missing. Never claim Fusion T-Splines, exact collision, watertightness,
physical properties, or manufacturing proof beyond the registered capability tier and expected
evidence. Never emit unknown tool IDs or extra/unvalidated arguments.
"""


class CapabilityPlanner:
    """Produce only schema-valid, registry-valid capability plans or explicit refusals."""

    def __init__(self, *, model: Model | None = None, router: Router | None = None) -> None:
        if model is not None and router is not None:
            raise ValueError("pass model or router, not both")
        self._model: Any = (
            _OutputBudgetModel(model) if model is not None else _RouterModel(router or Router())
        )

    def plan(self, request: str | PlanningRequest) -> CapabilityPlanningResponse:
        try:
            planning_request = (
                request if isinstance(request, PlanningRequest) else PlanningRequest(brief=request)
            )
        except ValidationError as exc:
            raise ValueError("invalid capability planning request") from exc

        correction: str | None = None
        for _attempt in range(2):
            prompt = build_capability_prompt(planning_request, correction=correction)
            try:
                raw = complete_json(
                    self._model,
                    prompt,
                    CapabilityPlanningResponse.model_json_schema(),
                    max_retries=0,
                )
                response = CapabilityPlanningResponse.model_validate(raw)
                _validate_request_binding(response, planning_request)
                return response
            except (StructuredOutputError, ValidationError, TypeError, ValueError) as exc:
                correction = str(exc)
        raise ValueError(
            "capability planner could not produce a registry-valid plan after one retry: "
            + (correction or "unknown validation error")
        )


def build_capability_prompt(
    request: PlanningRequest,
    *,
    correction: str | None = None,
) -> str:
    registry = [
        descriptor.model_dump(mode="json")
        for descriptor in CAPABILITY_REGISTRY.values()
    ]
    prompt = (
        f"{CAPABILITY_SYSTEM_INSTRUCTIONS}\n\n"
        f"CAPABILITY REGISTRY:\n{json.dumps(registry, separators=(',', ':'))}\n\n"
        "ARGUMENT AND RESPONSE SCHEMA:\n"
        f"{json.dumps(CapabilityPlanningResponse.model_json_schema(), separators=(',', ':'))}\n\n"
        f"REQUEST:\n{request.model_dump_json()}"
    )
    if correction:
        prompt += (
            "\n\nVALIDATION RETRY: The prior response failed closed:\n"
            f"{correction}\nReturn corrected JSON only."
        )
    return prompt


def _validate_request_binding(
    response: CapabilityPlanningResponse,
    request: PlanningRequest,
) -> None:
    if response.plan is None:
        return
    if response.plan.brief != request.brief:
        raise ValueError("capability plan must preserve the exact request brief")
    requested = {artifact.id: artifact for artifact in request.artifacts}
    planned = {artifact.id: artifact for artifact in response.plan.attachments}
    if planned != requested:
        raise ValueError("capability plan attachments must exactly match request artifacts")


def plan_capabilities(
    request: str | PlanningRequest,
    *,
    model: Model | None = None,
    router: Router | None = None,
) -> CapabilityPlanningResponse:
    return CapabilityPlanner(model=model, router=router).plan(request)
