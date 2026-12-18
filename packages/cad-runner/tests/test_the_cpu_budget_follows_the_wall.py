"""A part is killed at 120 CPU seconds inside a 600 second wall.

Measured 2026-08-06 on the first bolt authored after the threaded-fastener exemplar landed.
The model did exactly what the new example teaches -- `polygon(6, across_corners)` for real
across-flats, `cq.Wire.makeHelix` and `.sweep(..., isFrenet=True)` for the thread -- and the
run reported:

    [FAIL] M6 x 1.0 Hex Head Bolt  281s
      contained CAD execution failed (exec_error/CpuLimitExceeded): containment cpu limit
      exceeded (witnessed: SIGXCPU); configured_cpu_seconds=120.0; observed_cpu_seconds=119.0

The part is correct. Executed outside containment it returns one solid, 42 faces
{PLANE 12, CYLINDER 27, BSPLINE 3} -- the three BSPLINE surfaces are the thread -- with a
bbox of 11.6 x 11.6 x 29.0 mm. It costs 1.5 CPU seconds to build and 0.0 to write STEP.
Tessellating the helical thread for STL costs 28.4. Containment then adds interpreter start,
the cadquery/OCP import, and the measurement pass on top of that.

THIS IS THE SAME BUG AS `_UNRESTRICTED_CONTAINED_WALL_SECONDS = 900` ABOVE
`MAX_GENERATED_TIMEOUT_S = 600`, one field over. "How long may this run" is written twice --
once by the caller as `timeout_s`, once by `ResourceLimits.cpu_seconds` -- and the two copies
drifted, so raising the wall to 600 bought nothing and the real ceiling stayed 120 with no
caller able to see it. `cpu_seconds: int = 120` is a default no caller in the repository
overrides.

The fence itself is not the problem and is not being removed. A CPU cap is what stops runaway
model code from pinning a core forever, and something must still kill it. What must stop is
the cap silently contradicting the budget the caller already chose. Deriving it -- the CPU
ceiling is never below the wall the caller asked for -- keeps every existing bound (the wall
still terminates, the address space, file size, open files and process count are untouched)
and removes the second copy of the fact.

Note the units are honestly different: `timeout_s` is wall time and `cpu_seconds` is CPU time,
so this is a floor and not an equality. A process cannot burn more CPU seconds than it has
wall seconds on one core, which is what makes the wall a sound floor for the CPU cap.
"""

from __future__ import annotations

from cad_runner.containment import DEFAULT_LIMITS, resolved_cpu_seconds


def test_a_wall_longer_than_the_cpu_cap_raises_the_cap():
    """The defect: a 600 second wall still died at 120 CPU seconds."""

    assert resolved_cpu_seconds(DEFAULT_LIMITS, timeout_s=600.0) >= 600


def test_the_bolt_that_failed_would_now_have_room():
    """281 wall seconds observed, killed at 119 CPU. It needs more than 120."""

    assert resolved_cpu_seconds(DEFAULT_LIMITS, timeout_s=600.0) > 120


def test_a_short_wall_does_not_lower_the_cap():
    """Deriving must only ever raise. A 5 second wall must not cap CPU at 5."""

    assert resolved_cpu_seconds(DEFAULT_LIMITS, timeout_s=5.0) == DEFAULT_LIMITS.cpu_seconds


def test_an_explicit_cap_is_honoured_exactly():
    """A caller that chose a CPU budget keeps it, above or below its wall.

    A cap tighter than the wall is deliberate: containment reports "burned a core" and
    "hung" as two different failures, and a CPU limit below the wall is what separates
    them. `test_cpu_rlimit_is_distinguished_from_an_external_sigkill` in test_containment
    depends on exactly that, and an earlier version of this change broke it.
    """

    from dataclasses import replace

    assert resolved_cpu_seconds(replace(DEFAULT_LIMITS, cpu_seconds=1800), timeout_s=600.0) == 1800
    assert resolved_cpu_seconds(replace(DEFAULT_LIMITS, cpu_seconds=3), timeout_s=10.0) == 3


def test_the_result_is_a_whole_number_of_seconds():
    """setrlimit takes an integer; a float wall must round up, not truncate to below it."""

    value = resolved_cpu_seconds(DEFAULT_LIMITS, timeout_s=600.4)

    assert isinstance(value, int)
    assert value >= 601


def test_there_is_still_a_cap():
    """Removing the bound entirely would let runaway model code pin a core forever."""

    assert resolved_cpu_seconds(DEFAULT_LIMITS, timeout_s=600.0) < float("inf")
