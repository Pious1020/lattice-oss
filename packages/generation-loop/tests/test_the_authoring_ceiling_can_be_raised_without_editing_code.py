"""The authoring token ceiling is one fact, and only one of its two copies can be raised.

Measured 2026-08-05 on an unseen brief:

    "a threaded standoff: a hexagonal bar 12 mm across flats and 30 mm long with a 5 mm
     through bore, overall 12 x 12 x 30 mm, turned from 303 stainless steel"

    attempt 1/5 failed (159.4s): GeminiTruncatedResponseError: output was truncated ...
      after 1561 characters of partial output (output_tokens=16380)
    attempt 2/5 ... 1707 characters (output_tokens=16380)
    attempt 3/5 ... 1647 characters (output_tokens=16380)
    attempt 4/5 ... 1530 characters (output_tokens=16379)
    attempt 5/5 ... 1433 characters (output_tokens=16380)
    FAILED after 5 attempts (599.7s)

Five attempts, every one stopped at the same ceiling with roughly 1,500 characters emitted.
Reasoning consumed the budget before the source was written. The provider's own error names the
remedy: "Raise max_tokens or lower thinking_level."

The remedy exists and this path cannot reach it.

    generated_cad.py:293-296   GENERATED_CAD_DEFAULT_COMPLETION_TOKENS reads
                               LATTICE_AUTHORING_MAX_TOKENS, defaulting to 16_384
    engine.py:62               CAD_AUTHORING_MAX_TOKENS = 16_384, hardcoded

`generated_cad.py:290-292` states the intent outright: the ceiling stays configurable "so a
model whose need is genuinely larger can be given room via LATTICE_AUTHORING_MAX_TOKENS without
editing code." The authoring call that actually ran is the one that ignores it.

So the same number is written twice, one copy is adjustable and the other is not, and the run
that needed the adjustment used the frozen copy. Raising the environment variable would have
changed nothing, which is the worst kind of escape hatch: one that appears to exist.

This does NOT raise the default. The default stays 16_384 and stays a ceiling rather than an
expectation -- settled authoring calls are observed around 4k total tokens, and a larger
allowance costs nothing when it is not used. What changes is that the two copies become one
fact, readable at call time so a run can be given room without a code edit.
"""

from __future__ import annotations

import pytest

from generation_loop.engine import cad_authoring_max_tokens


def test_the_default_is_unchanged() -> None:
    """The measured failure is not evidence that 16384 is the wrong default. It is evidence
    that the ceiling was unreachable. Changing both at once would confuse the two."""

    assert cad_authoring_max_tokens() == 16_384


def test_the_environment_can_raise_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole point of the variable, on the path that needed it."""

    monkeypatch.setenv("LATTICE_AUTHORING_MAX_TOKENS", "32768")
    assert cad_authoring_max_tokens() == 32_768


def test_it_reads_the_same_variable_as_the_other_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """One fact. If these two ever disagree again, a raised ceiling silently does nothing on
    whichever path is frozen."""

    from agent_orchestrator import generated_cad

    monkeypatch.setenv("LATTICE_AUTHORING_MAX_TOKENS", "24576")
    assert cad_authoring_max_tokens() == 24_576
    assert (
        int(__import__("os").environ["LATTICE_AUTHORING_MAX_TOKENS"])
        <= generated_cad.GENERATED_CAD_MAX_COMPLETION_TOKENS
    ), "the fixture value must sit under the hard cap or this test proves nothing"


def test_it_is_read_at_call_time_not_import_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """A module constant frozen at import cannot be set by a run that has already started.

    This is why it is a function rather than a constant: the value must follow the process
    that is actually authoring, not the one that happened to import first.
    """

    monkeypatch.setenv("LATTICE_AUTHORING_MAX_TOKENS", "20000")
    first = cad_authoring_max_tokens()
    monkeypatch.setenv("LATTICE_AUTHORING_MAX_TOKENS", "30000")
    second = cad_authoring_max_tokens()
    assert (first, second) == (20_000, 30_000)


@pytest.mark.parametrize("value", ["0", "-1", "not-a-number", ""])
def test_an_unusable_value_falls_back_rather_than_crashing_a_run(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A typo in an environment variable must not take down an authoring run that would
    otherwise have worked. Fall back to the default and keep going."""

    monkeypatch.setenv("LATTICE_AUTHORING_MAX_TOKENS", value)
    assert cad_authoring_max_tokens() == 16_384
