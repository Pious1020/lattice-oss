"""Unrestricted mode: a routing refusal must never stop a part being BUILT.

Owner directive 2026-08-06, verbatim: "just fucking remove the gates, take them all out, let
it run unrestricted".

WHAT ACTUALLY STOPS A PART FROM EXISTING. Most refusals in this pipeline happen AFTER the
solid is built: the part is authored, measured, its geometry recorded, and then publication
is refused -- that is the `[geom]` state at make_assembly.py:2613, and those parts keep their
STEP and their measurements. Recipe selection is different. It raises
`GeneratedCadExecutionError(repairable=False)` BEFORE any authoring, so the part is never
written, never measured, and leaves nothing behind.

Measured across three V8 runs, every part lost this way:

    run 16   8 x covered_recipe_not_selected + 6 x missing_parameter   0 solids from 14
    run 17   3 x missing_parameter                                     0 solids from 3
    run 18   2 x missing_parameter                                     0 solids from 2

So this is the only gate whose removal changes what gets BUILT. Removing it is what
"unrestricted" means in practice.

WHAT THIS DOES NOT PRETEND. Raw authoring is a real route, not a bypass: the source is still
written under the untrusted policy, still executed in OS containment, still measured by the
kernel, and still faces the publication gate. Nothing is marked proven that was not proven.
What changes is that a part the ROUTER could not place is authored from scratch instead of
being abandoned.

DEFAULT OFF. Without `LATTICE_UNRESTRICTED_ROUTING=1` the governed behaviour is byte for
byte what it was, because a production run should still be told that its recipe library
could not cover a brief.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import unrestricted_routing


def test_it_is_off_unless_asked_for(monkeypatch):
    """A production run keeps every refusal it had."""

    monkeypatch.delenv("LATTICE_UNRESTRICTED_ROUTING", raising=False)

    assert unrestricted_routing() is False


def test_the_switch_turns_it_on(monkeypatch):
    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", "1")

    assert unrestricted_routing() is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", " "])
def test_only_an_explicit_one_enables_it(monkeypatch, value):
    """An unrestricted run is a deliberate act, not a typo in an environment file."""

    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", value)

    assert unrestricted_routing() is False


def test_the_switch_is_read_at_call_time(monkeypatch):
    """Read per call, not captured at import, so a run can be configured without a reload."""

    monkeypatch.delenv("LATTICE_UNRESTRICTED_ROUTING", raising=False)
    assert unrestricted_routing() is False
    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", "1")
    assert unrestricted_routing() is True
