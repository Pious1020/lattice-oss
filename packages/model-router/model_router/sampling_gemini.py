"""Governed sampling parameters for the Gemini generateContent API.

Gemini nests sampling under ``generationConfig`` rather than at the top level of
the request, so it cannot reuse ``with_sampling``: that helper merges into the
request root and raises on key overlap. The values themselves carry the same
intent as the Cerebras and Z.AI sets -- lowest available variance, not a
determinism guarantee. Provider batching, floating-point execution order, and
model revisions stay outside the router's control, so content-addressed replay
remains the reproducibility mechanism.

Gemini exposes no seed parameter on generateContent, so unlike Cerebras there is
nothing to pin beyond temperature and top_p. Do not invent one.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Final, Mapping

SamplingValue = int | float

GEMINI_SAMPLING_PARAMETERS: Final[Mapping[str, SamplingValue]] = MappingProxyType(
    {
        "temperature": 0.0,
        "topP": 1.0,
    }
)

# Gemini 3.x replaces the numeric ``thinkingBudget`` with a coarse
# ``thinkingLevel``. Only these values are accepted by the API; a bad string is
# a 400, so the client validates against this set before spending a call.
GEMINI_THINKING_LEVELS: Final[frozenset[str]] = frozenset({"low", "medium", "high"})


def normalized_thinking_level(value: object) -> str:
    """Validate and lower-case one thinking level, or raise.

    Takes ``object`` rather than ``str`` on purpose: this is a public boundary
    reached from environment variables and JSON config, where the declared type
    is a claim rather than a guarantee.
    """

    if not isinstance(value, str):
        raise TypeError("thinking_level must be a string")
    normalized = value.strip().lower()
    if normalized not in GEMINI_THINKING_LEVELS:
        raise ValueError(
            "thinking_level must be one of "
            f"{', '.join(sorted(GEMINI_THINKING_LEVELS))}; got {value!r}"
        )
    return normalized


def gemini_generation_config(
    *,
    max_output_tokens: int,
    thinking_level: str | None,
    response_mime_type: str | None = None,
) -> dict[str, object]:
    """Build one ``generationConfig`` with governed sampling already applied.

    ``thinking_level`` is passed through as ``thinkingConfig.thinkingLevel``. It
    is validated here rather than at the provider so an unsupported value costs
    nothing.
    """

    if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int):
        raise TypeError("max_output_tokens must be an int")
    if max_output_tokens <= 0:
        raise ValueError("max_output_tokens must be a positive integer")
    config: dict[str, object] = {
        "maxOutputTokens": max_output_tokens,
        **GEMINI_SAMPLING_PARAMETERS,
    }
    if thinking_level is not None:
        config["thinkingConfig"] = {
            "thinkingLevel": normalized_thinking_level(thinking_level)
        }
    if response_mime_type is not None:
        if not isinstance(response_mime_type, str) or not response_mime_type.strip():
            raise ValueError("response_mime_type must be non-empty text")
        config["responseMimeType"] = response_mime_type.strip()
    return config


__all__ = [
    "GEMINI_SAMPLING_PARAMETERS",
    "GEMINI_THINKING_LEVELS",
    "gemini_generation_config",
    "normalized_thinking_level",
]
