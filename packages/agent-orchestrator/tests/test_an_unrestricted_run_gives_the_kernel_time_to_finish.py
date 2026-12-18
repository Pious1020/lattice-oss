"""A part that runs out of kernel time produces nothing, same as a routing refusal.

Measured 2026-08-06, run 20, verbatim:

    contained CAD execution failed (timeout/WallTimeout): containment wall limit exceeded
    (witnessed: parent deadline); configured_wall_seconds=120.0;
    observed_wall_seconds=120.02118170820177

120 seconds is the default on `contained_runner` in generated_cad. It was sized when parts
were boxes with holes. The same run measured:

    engine flywheel   317 faces, 306 planar, fill 0.503
    engine block       68 faces,  60 planar, fill 0.618

A 306-planar-face ring gear is a different amount of kernel work from a box, and the
authoring wall clock shows it -- the flywheel took 539s end to end. Rich geometry is the
whole point of an unrestricted run, and a 120-second cap refuses precisely the parts that
prove it works.

THIS IS THE SAME CLASS AS THE ROUTING GATE, WHICH IS WHY IT IS WORTH RAISING. Most refusals
in this pipeline happen after the solid exists -- the part is built, measured, its geometry
kept, and only publication is refused. A wall timeout is not that. The kernel is killed
mid-build, so there is no solid, no measurement and nothing retained. Only two things in
this pipeline have that property, and this is the second.

BOUNDED, NOT REMOVED. An unbounded contained execution is a hung run, not an unrestricted
one, and the containment deadline is what stops a runaway script holding a core forever.
Raised to a number a complex part can finish inside, still finite, still enforced by the
same parent deadline that produced the message above.

DEFAULT UNCHANGED. Without `LATTICE_UNRESTRICTED_ROUTING=1` a production run keeps 120s.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import contained_wall_seconds
from cad_runner.runner import MAX_GENERATED_TIMEOUT_S

# From the run 20 failure line above.
GOVERNED_DEFAULT = 120


def test_the_governed_default_is_unchanged(monkeypatch):
    """A production run keeps the wall it was sized for."""

    monkeypatch.delenv("LATTICE_UNRESTRICTED_ROUTING", raising=False)

    assert contained_wall_seconds() == GOVERNED_DEFAULT


def test_an_unrestricted_run_gets_room_for_a_complex_part(monkeypatch):
    """The flywheel took 539s end to end; 120s of kernel time is not enough."""

    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", "1")

    assert contained_wall_seconds() > GOVERNED_DEFAULT


def test_it_stays_finite(monkeypatch):
    """An unbounded contained execution is a hung run, not an unrestricted one."""

    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", "1")

    seconds = contained_wall_seconds()

    assert isinstance(seconds, int)
    # Bound READ from the containment layer, not repeated. I wrote 900 here once without
    # reading it, and the containment rejected every part:
    #   policy_error/InvalidConfig: timeout_s must be an integer from 1 to 600
    assert 0 < seconds <= MAX_GENERATED_TIMEOUT_S


@pytest.mark.parametrize("value", ["", "0", "no"])
def test_only_an_explicit_one_raises_it(monkeypatch, value):
    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", value)

    assert contained_wall_seconds() == GOVERNED_DEFAULT


def test_it_is_read_at_call_time(monkeypatch):
    """So a run is configured by its environment, not by import order."""

    monkeypatch.delenv("LATTICE_UNRESTRICTED_ROUTING", raising=False)
    assert contained_wall_seconds() == GOVERNED_DEFAULT
    monkeypatch.setenv("LATTICE_UNRESTRICTED_ROUTING", "1")
    assert contained_wall_seconds() > GOVERNED_DEFAULT
