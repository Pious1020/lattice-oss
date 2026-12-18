""""two M4 clearance holes" is not a measurement of two metres.

Measured 2026-08-05 on a ten-brief fleet of unseen part requests. This brief failed twice and
then stopped:

    a cable clamp: a semicircular saddle 40 mm wide with a 12 mm bore and two M4 clearance
    holes, overall 40 x 30 x 14 mm, machined from 6061-T6 aluminium

    attempt 1/5 failed (75.1s, repairable): generated-CAD planning reached a truthful
      capability limit: Dimensional requirement "two M" is not numerically parsed.
    attempt 2/5 failed (75.7s, repairable): ... same ...
    stopping: this failure repeated unchanged, so further attempts cannot produce new
      information

No geometry was ever authored. The run spent 150 seconds and produced nothing.

WHY
---
`_QUANTITY_UNIT` contains `m` for metres, and `_WORDED_QUANTITY` is a number-word followed by
a unit, guarded by `(?![A-Za-z])`. That guard stops a unit running into a following LETTER but
says nothing about a following DIGIT, so "two M4" matches with value "two" and unit "M",
leaving the 4 behind. The planner then raises an unresolved question about a dimensional
requirement it believes it found and cannot parse, and blocks.

M3, M4, M5, M6, M8 and M10 are among the most common tokens in mechanical part briefs, so this
is not an exotic input. `six through holes` and `four 6 mm mounting holes` in the same fleet
parse correctly; it is specifically a number-word directly followed by a metric fastener
designation that breaks.

The fix extends the existing guard to digits. That is the same guard, widened by one character
class -- not a new parser, and not a special case for fasteners.
"""

from __future__ import annotations

from design_planner.universal_planner import _QUANTITY, _WORDED_QUANTITY


def _worded(text: str) -> list[str]:
    return [match.group(0) for match in _WORDED_QUANTITY.finditer(text)]


def _numeric(text: str) -> list[str]:
    return [match.group(0).strip() for match in _QUANTITY.finditer(text)]


def test_a_worded_count_before_a_metric_fastener_is_not_a_dimension() -> None:
    """The exact phrase that killed the fleet run."""

    assert _worded("two M4 clearance holes") == [], (
        "'two M4' was read as a worded dimension of two metres, so the planner raises an "
        "unresolved question about a requirement that does not exist and refuses to author "
        "any geometry"
    )


def test_every_common_metric_fastener_size_is_immune() -> None:
    """M3 through M10 are ordinary vocabulary, not edge cases."""

    for size in ("M3", "M4", "M5", "M6", "M8", "M10"):
        text = f"four {size} mounting holes"
        assert _worded(text) == [], f"{text!r} parsed as a worded dimension: {_worded(text)!r}"


def test_the_whole_failing_brief_yields_no_unparsable_dimension() -> None:
    """End of the actual input, not a reduced fragment."""

    brief = (
        "a cable clamp: a semicircular saddle 40 mm wide with a 12 mm bore and two M4 "
        "clearance holes, overall 40 x 30 x 14 mm, machined from 6061-T6 aluminium"
    )
    assert _worded(brief) == [], f"worded matches survived: {_worded(brief)!r}"


def test_a_real_worded_measurement_still_parses() -> None:
    """THE NARROWNESS GUARD. Widening the lookahead must not silence genuine worded units.

    If this breaks, the fix has stopped the planner seeing dimensions that really are stated,
    which is a far worse failure than the one being fixed -- it would drop obligations rather
    than raise a false one.
    """

    assert _worded("a bar two metres long") or _worded("a bar two m long"), (
        "a genuine worded measurement is no longer recognised at all"
    )
    assert _worded("a plate ten mm thick") == ["ten mm"], (
        f"got {_worded('a plate ten mm thick')!r}"
    )


def test_numeric_quantities_are_unaffected() -> None:
    """The numeric path is the one that carries real dimensions; it must not move."""

    brief = "a saddle 40 mm wide with a 12 mm bore, overall 40 x 30 x 14 mm"
    assert _numeric(brief) == ["40 mm", "12 mm", "14 mm"], f"got {_numeric(brief)!r}"


def test_a_numeric_quantity_before_a_fastener_designation_is_also_immune() -> None:
    """The same guard exists on the numeric pattern and has the same hole."""

    assert _numeric("4 M4 screws") == [], (
        f"'4 M4 screws' produced a numeric dimension: {_numeric('4 M4 screws')!r}"
    )
