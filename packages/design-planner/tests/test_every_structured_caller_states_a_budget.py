"""No caller may inherit the 32,768 default in silence.

That default has now cost three runs, each found separately instead of by looking once:

    1a16b68b  placement, 341-piece V8   truncated at output_tokens=32753
    402eec0b7 placement again, 163      truncated at output_tokens=21898 on a budget I set
    6fbd837f7 allocation, 23 designs    truncated at output_tokens=32753, no part built

Each time the fix was local and the same defect stayed loaded elsewhere. This test is the
sweep that should have been done the first time: every `complete_structured` call in the
planner must pass a budget, so a new caller cannot quietly inherit a limit nobody chose.

`typed_requirements` has the two that remained after allocation was fixed -- requirement
extraction from a brief, and extraction over a record listing. Both grow with how much the
brief says, and neither stated anything.
"""

from __future__ import annotations

import inspect
import re

import pytest

from design_planner import dimensional_allocation, spatial_placement, typed_requirements

MODULES = (dimensional_allocation, spatial_placement, typed_requirements)

# `complete_structured(prompt, schema)` with exactly two arguments and nothing else.
_UNBUDGETED = re.compile(r"complete_structured\(\s*prompt\s*,\s*schema\s*\)")


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_no_structured_call_inherits_the_default(module):
    """A budget the caller did not choose is a limit nobody measured."""

    source = inspect.getsource(module)
    offenders = _UNBUDGETED.findall(source)

    assert not offenders, (
        f"{module.__name__} calls complete_structured without a budget "
        f"{len(offenders)} time(s), inheriting 32,768"
    )


def test_the_planner_still_has_structured_callers_to_check():
    """A regex that matches nothing proves nothing.

    If the call shape is renamed this test would pass while checking air, so it asserts
    the callers still exist before asserting they are budgeted.
    """

    total = sum(
        inspect.getsource(module).count("complete_structured(") for module in MODULES
    )

    assert total >= 4, f"expected the known structured callers, found {total}"


# --- reading source is not enough, and this file proved it ---------------------


@pytest.mark.parametrize("module", MODULES, ids=lambda m: m.__name__.rsplit(".", 1)[-1])
def test_every_name_the_budget_calls_use_actually_exists(module):
    """A regex over source cannot see a NameError. This file shipped one.

    Measured 2026-08-06, minutes after the tests above went green: both budgeted calls in
    `typed_requirements` referenced `_EXTRACTION_OUTPUT_TOKENS` and the constant was never
    defined -- the edit that added it did not match its anchor. Source said "budgeted",
    import said `AttributeError`, and the sweep above passed on the text.

    A test that cannot fail verifies nothing. This one resolves the name through the
    imported module, so a missing constant is an error rather than a passing string match.
    """

    source = inspect.getsource(module)
    for name in set(re.findall(r"complete_structured\([^)]*?,\s*([A-Za-z_][A-Za-z0-9_]*)\s*\)", source)):
        if name in {"schema", "prompt"}:
            continue
        resolved = getattr(module, name, None)
        if resolved is None:
            # A local variable, not a module constant: it must be assigned in the module.
            assert re.search(rf"^\s*{re.escape(name)}\s*=", source, re.M), (
                f"{module.__name__} passes {name!r} as a budget and never defines it"
            )
        else:
            assert isinstance(resolved, int) and resolved > 0, (
                f"{module.__name__}.{name} is not a positive token budget: {resolved!r}"
            )
