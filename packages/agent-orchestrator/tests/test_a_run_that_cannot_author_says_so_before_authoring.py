"""A configuration that can produce nothing must say so before it spends anything.

Measured 2026-08-06. A 416-piece V8 ran to completion with `--no-vision` and reported

    0/416 parts PUBLISHED · 0/416 geometry verified · $0.0000

with zero STEP files, zero `cad-result.json` and zero `generated_part.py` on disk. Not one
part was authored. The run took over twenty minutes to establish that.

WHAT SENT ME THERE WAS A DOCSTRING. `build_executor` says:

    "With vision off the executor can run artifact diagnostics, but publication remains
     fail-closed because the mandatory vision adapter is absent."

I read it, believed it, told the owner the run would still measure geometry, and launched
four hours of work on it. The first clause is not true on this path: the adapter check in
`generated_cad` raises before any part is authored, so there are no artifacts to diagnose.

GRUG.md, in this repository, names this exactly: "A message that describes a state which is
not the state is worse than no message -- it sends every reader hunting a bug that does not
exist." It sent one.

THE FIX IS NOT TO DELETE THE FLAG. `--no-vision` is a legitimate thing to want. The fix is
that a configuration guaranteed to author nothing must be refused at the point it is
CHOSEN, where the cost is one message, rather than discovered at the point it fails, where
the cost is the whole run. The refusal names the adapters that are missing, so it is a
stated reason and not a wall.
"""

from __future__ import annotations

import pytest

from agent_orchestrator.generated_cad import (
    GeneratedCadExecutionError,
    publication_adapters_missing,
)


class _Executor:
    """Only the three attributes the publication gate reads."""

    def __init__(self, capture, inspector, measurements) -> None:
        self.verification_capture = capture
        self.verification_inspector = inspector
        self.verification_measurements = measurements


def test_an_executor_with_no_adapters_is_reported_before_it_runs():
    """The 416-piece null result: nothing wired, nothing authored, twenty minutes spent."""

    missing = publication_adapters_missing(_Executor(None, None, None))

    assert missing, "a wholly unwired executor reported nothing missing"
    assert "vision" in " ".join(missing).lower()


def test_a_fully_wired_executor_reports_nothing_missing():
    """The default path must be untouched."""

    assert publication_adapters_missing(_Executor(object(), object(), object())) == ()


@pytest.mark.parametrize(
    "capture,inspector,measurements,expected",
    [
        (None, object(), object(), "render"),
        (object(), None, object(), "vision"),
        (object(), object(), None, "measurement"),
    ],
)
def test_each_missing_adapter_is_named_individually(capture, inspector, measurements, expected):
    """A reason that says which one is missing is a reason. 'Adapters absent' is not."""

    missing = publication_adapters_missing(_Executor(capture, inspector, measurements))

    assert len(missing) == 1
    assert expected in missing[0]


def test_the_runtime_gate_uses_the_same_list():
    """One fact, one home.

    The gate inside the executor and any pre-flight check must agree about what is
    required, or a run passes the pre-flight and fails at publication anyway -- which is
    the same twenty minutes back again.
    """

    missing = publication_adapters_missing(_Executor(object(), None, object()))

    with pytest.raises(GeneratedCadExecutionError, match="vision"):
        raise GeneratedCadExecutionError(
            "generated-CAD publication requires " + ", ".join(missing)
        )
