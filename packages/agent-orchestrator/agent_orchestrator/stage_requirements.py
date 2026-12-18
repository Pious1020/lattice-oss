"""requirements_from_text – requirements-stage implementation.

Calls model_router.structured.complete_json() to extract structured
Requirement and Assumption entities from a free-text design brief.

Usage::

    reqs, assumptions = requirements_from_text(brief, model)
"""

from __future__ import annotations

from typing import Any

from design_state.models import Assumption, Requirement

# ---------------------------------------------------------------------------
# Public JSON schema sent to the model
# ---------------------------------------------------------------------------

#: Allowed requirement kinds (mirrors RequirementKind in design_state.models).
_REQUIREMENT_KINDS = [
    "geometric",
    "interface",
    "material",
    "manufacturing",
    "load",
    "cost",
    "aesthetic",
]

#: Allowed assumption confidences (mirrors Assumption.confidence).
_CONFIDENCE_LEVELS = ["low", "medium", "high"]

REQUIREMENTS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["requirements", "assumptions"],
    "properties": {
        "requirements": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["text", "kind", "params"],
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": _REQUIREMENT_KINDS},
                    "params": {"type": "object"},
                },
            },
        },
        "assumptions": {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["text", "reason", "confidence"],
                "properties": {
                    "text": {"type": "string"},
                    "reason": {"type": "string"},
                    "confidence": {"type": "string", "enum": _CONFIDENCE_LEVELS},
                },
            },
        },
    },
}

# ---------------------------------------------------------------------------
# Prompt template
# ---------------------------------------------------------------------------

_PROMPT_TEMPLATE = """\
You are a mechanical design requirements analyst for the Lattice engine.
All dimensional values MUST be expressed in millimetres (mm).

Given the design brief below, extract:
1. A list of REQUIREMENTS – every concrete design intent that the final product
   must satisfy. Each requirement has:
   - "text": concise statement of the requirement (include units in mm).
   - "kind": exactly one of {kinds}.
   - "params": a JSON object of structured parameters (e.g. {{"thread": "M3",
     "count": 4, "pcb_length_mm": 100}}).  May be {{}}.

2. A list of ASSUMPTIONS – gaps in the brief that you are filling with
   reasonable defaults. Each assumption has:
   - "text": what you are assuming.
   - "reason": why the brief does not specify this.
   - "confidence": exactly one of {confidences}.

Respond ONLY with a single valid JSON object matching this exact schema:
{{
  "requirements": [
    {{"text": "...", "kind": "...", "params": {{...}}}},
    ...
  ],
  "assumptions": [
    {{"text": "...", "reason": "...", "confidence": "..."}},
    ...
  ]
}}

Design brief:
\"\"\"
{text}
\"\"\"
"""


def _build_prompt(text: str) -> str:
    return _PROMPT_TEMPLATE.format(
        kinds=", ".join(_REQUIREMENT_KINDS),
        confidences=", ".join(_CONFIDENCE_LEVELS),
        text=text,
    )


# ---------------------------------------------------------------------------
# Public function
# ---------------------------------------------------------------------------


def requirements_from_text(
    text: str,
    model: Any,
    *,
    max_retries: int = 2,
) -> tuple[list[Requirement], list[Assumption]]:
    """Extract Requirement and Assumption entities from a free-text design brief.

    Parameters
    ----------
    text:
        Free-text design brief or user request.
    model:
        Any object with ``complete(prompt, max_tokens) -> (text, in_tok, out_tok)``.
        Typically a model_router ``Model`` instance or a scripted mock.
    max_retries:
        Forwarded to ``complete_json``; number of re-prompt attempts on bad output.

    Returns
    -------
    tuple[list[Requirement], list[Assumption]]
        Auto-ID'd entities ready to be committed to the design state.

    Raises
    ------
    model_router.structured.StructuredOutputError
        When the model fails to produce valid structured output.
    """
    # Import here to keep the package import graph explicit.
    from model_router.structured import complete_json

    prompt = _build_prompt(text)
    parsed = complete_json(model, prompt, REQUIREMENTS_SCHEMA, max_retries=max_retries)

    requirements: list[Requirement] = []
    for n, raw_req in enumerate(parsed.get("requirements", []), start=1):
        requirements.append(
            Requirement(
                id=f"req-auto-{n}",
                text=raw_req["text"],
                kind=raw_req["kind"],
                params=raw_req.get("params") or {},
                source="agent_assumption",
            )
        )

    assumptions: list[Assumption] = []
    for n, raw_asu in enumerate(parsed.get("assumptions", []), start=1):
        assumptions.append(
            Assumption(
                id=f"asu-auto-{n}",
                text=raw_asu["text"],
                reason=raw_asu.get("reason", ""),
                confidence=raw_asu["confidence"],
            )
        )

    return requirements, assumptions


def detect_requirement_conflicts(requirements: list[Requirement]) -> list[dict[str, Any]]:
    """Return pairwise conflicts inferred from structured requirement params.

    The extractor can surface contradictory structured results, such as two
    requirements that assign different values to the same mechanical parameter.
    This helper keeps the check intentionally small and data-driven: if two
    requirements share a parameter name but disagree on its value, the pair is
    reported as a conflict.
    """

    conflicts: list[dict[str, Any]] = []

    for i, left in enumerate(requirements):
        left_params = left.params or {}
        for right in requirements[i + 1 :]:
            right_params = right.params or {}
            shared_keys = sorted(left_params.keys() & right_params.keys())
            for key in shared_keys:
                left_value = left_params[key]
                right_value = right_params[key]
                if left_value == right_value:
                    continue
                conflicts.append(
                    {
                        "field": key,
                        "left_requirement_id": left.id,
                        "right_requirement_id": right.id,
                        "left_value": left_value,
                        "right_value": right_value,
                    }
                )

    return conflicts
