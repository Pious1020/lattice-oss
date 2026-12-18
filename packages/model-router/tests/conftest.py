"""Provider-free safety boundary for the model-router test package."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _remove_live_provider_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every model-router test hermetic even when the shell is keyed."""

    for name in (
        "ZAI_API_KEY",
        "CEREBRAS_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
