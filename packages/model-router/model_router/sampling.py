"""Explicit low-variance sampling parameters for provider requests.

These settings reduce fresh-generation variance; they do not make provider output
byte-deterministic. Provider batching, floating-point execution, and model updates
remain outside the router's control, so content-addressed replay is still the
reproducibility guarantee for previously authored requests.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Final, Mapping

SamplingValue = int | float

CEREBRAS_SAMPLING_PARAMETERS: Final[Mapping[str, SamplingValue]] = MappingProxyType(
    {
        "temperature": 0.0,
        "top_p": 1.0,
        "seed": 0,
    }
)

# Z.AI's chat-completions API accepts temperature and top_p, but does not expose
# a documented seed parameter. Do not send an unsupported OpenAI extension.
ZAI_SAMPLING_PARAMETERS: Final[Mapping[str, SamplingValue]] = MappingProxyType(
    {
        "temperature": 0.0,
        "top_p": 1.0,
    }
)


def with_sampling(
    payload: dict[str, object],
    parameters: Mapping[str, SamplingValue],
) -> dict[str, object]:
    """Return a request payload with centrally governed sampling parameters."""

    overlap = payload.keys() & parameters.keys()
    if overlap:
        names = ", ".join(sorted(overlap))
        raise ValueError(f"request payload overrides governed sampling parameters: {names}")
    return {**payload, **parameters}


__all__ = [
    "CEREBRAS_SAMPLING_PARAMETERS",
    "ZAI_SAMPLING_PARAMETERS",
    "with_sampling",
]
