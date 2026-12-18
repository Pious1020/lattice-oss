"""LLM-backed structured design planner with fail-closed validation."""

from __future__ import annotations

from typing import Any

from model_router.router import Model, Router
from model_router.structured import StructuredOutputError, complete_json
from design_state import InputArtifact
from pydantic import ValidationError

from .models import (
    PlannerResponse,
    PlanningRequest,
    PlanResult,
    RefusalReport,
)
from .postcheck import postcheck_plan
from .prompts import build_prompt

MAX_OUTPUT_TOKENS = 8192


class _RouterModel:
    """Expose Router.call through the model-router structured-output protocol."""

    def __init__(self, router: Router) -> None:
        self.router = router

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        text = self.router.call(
            "layout_proposal", prompt, max_tokens=max(MAX_OUTPUT_TOKENS, max_tokens)
        )
        # Router already records real token counts in its ledger.
        return text, 0, 0


class _OutputBudgetModel:
    """Give injected model fakes and GLM enough room for the full state graph."""

    def __init__(self, model: Model) -> None:
        self.model = model

    def complete(self, prompt: str, max_tokens: int) -> tuple[str, int, int]:
        return self.model.complete(prompt, max_tokens=max(MAX_OUTPUT_TOKENS, max_tokens))


class DesignPlanner:
    """Turn a free-text product request into a validated plan or refusal report."""

    def __init__(self, *, model: Model | None = None, router: Router | None = None) -> None:
        if model is not None and router is not None:
            raise ValueError("pass model or router, not both")
        if model is not None:
            self._model: Any = _OutputBudgetModel(model)
        else:
            self._model = _RouterModel(router or Router())

    def plan(
        self,
        brief: str | PlanningRequest,
        *,
        dimensions_mm: dict[str, float] | None = None,
        artifacts: list[InputArtifact] | None = None,
    ) -> PlanResult:
        """Return a plan or actionable refusal; model/validation failures never escape."""
        try:
            request = (
                brief
                if isinstance(brief, PlanningRequest)
                else PlanningRequest(
                    brief=brief,
                    dimensions_mm=dimensions_mm or {},
                    artifacts=artifacts or [],
                )
            )
        except ValidationError as exc:
            return _refusal(str(brief), "The planning request is invalid.", [str(exc)])

        preflight = _preflight_refusal(request.brief)
        if preflight is not None:
            return preflight

        correction: str | None = None
        for _attempt in range(2):
            prompt = build_prompt(request, correction)
            try:
                raw = complete_json(
                    self._model,
                    prompt,
                    _wire_schema(),
                    max_retries=0,
                )
                response = PlannerResponse.model_validate(raw)
            except (StructuredOutputError, ValidationError, TypeError, ValueError) as exc:
                correction = str(exc)
                continue
            except Exception as exc:  # model transports must degrade to a stable result
                return _refusal(
                    request.brief,
                    "The planner model was unavailable.",
                    [f"{type(exc).__name__}: {exc}"],
                    questions=["Would you like to retry the planning model?"],
                )

            if response.result_type == "refusal":
                return response.refusal  # type: ignore[return-value]

            plan = response.plan
            assert plan is not None
            errors = postcheck_plan(plan)
            if errors:
                return _refusal(
                    request.brief,
                    "The proposed plan failed deterministic buildability checks.",
                    errors,
                    questions=[
                        "Can you confirm the missing component/interface dimensions and hardware?"
                    ],
                )
            return plan

        return _refusal(
            request.brief,
            "The planner could not produce schema-valid design state after one retry.",
            [correction or "unknown structured-output failure"],
            questions=["Can you provide the critical overall dimensions and attachment method?"],
        )


def plan_design(
    brief: str,
    *,
    dimensions_mm: dict[str, float] | None = None,
    artifacts: list[InputArtifact] | None = None,
    model: Model | None = None,
    router: Router | None = None,
) -> PlanResult:
    """Functional entry point for callers that do not need a reusable planner."""
    return DesignPlanner(model=model, router=router).plan(
        brief, dimensions_mm=dimensions_mm, artifacts=artifacts
    )


def _wire_schema() -> dict[str, Any]:
    """Use the same complete schema shown to the model for wire validation."""

    return PlannerResponse.model_json_schema()


def _preflight_refusal(brief: str) -> RefusalReport | None:
    normalized = " ".join(brief.casefold().split())
    if "perpetual motion" in normalized:
        return RefusalReport(
            brief=brief,
            reasons=["Perpetual motion conflicts with conservation of energy."],
            ambiguous=["No physically realizable energy source or bounded mechanism is specified."],
            questions=[
                "Should this instead be a demonstrator of stored-energy or low-friction motion?"
            ],
            suggested_scope="A finite-duration kinetic demonstrator with a declared energy source.",
        )
    building_scale = "build me a house" in normalized or normalized in {
        "house",
        "design a house",
        "build a house",
    }
    if building_scale:
        return RefusalReport(
            brief=brief,
            reasons=[
                "A habitable building is outside this bounded mechanical-part planner's scope."
            ],
            ambiguous=[
                "Site, code jurisdiction, loads, utilities, materials, and scale are missing."
            ],
            questions=["Would a non-structural tabletop architectural model meet your intent?"],
            suggested_scope="A desktop-scale, non-structural architectural model under 300 mm.",
        )
    return None


def _refusal(
    brief: str,
    reason: str,
    errors: list[str],
    *,
    questions: list[str] | None = None,
) -> RefusalReport:
    return RefusalReport(
        brief=brief,
        reasons=[reason],
        ambiguous=["A schema-valid, deterministically buildable plan was not established."],
        questions=questions
        or ["Can you provide the missing dimensions and intended attachment method?"],
        validation_errors=errors,
    )
