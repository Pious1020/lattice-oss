"""The unreachable-module count is a ratchet: it may fall, never rise.

WHY THIS FILE EXISTS

This repository's demonstrated failure mode is beautiful, tested, unused machinery.
`scripts/unreachable_modules.py` measures it by walking the transitive import closure from
the entrypoints that actually ship. Without a consumer that script would itself become an
instance of the thing it measures, so this pins its result.

Measured 2026-08-06: 317 modules are unreachable even when every file in `scripts/` is
treated as a root, and 357 are unreachable from declared entrypoints alone. The 40 in
between are reachable only by running a script by hand.

The ceiling is deliberately the measured value, not a target. Lowering it is the work;
raising it means a module was added that nothing can reach, and that is what fails here.

THE 2026-08-04 FIGURES WERE 548 AND 591, and the drop is not work -- it is the removal of
231 corpus recipes that were never modules at all. They are read by path and never
imported, so they could not acquire a caller however much of the real backlog got cleared.
See `test_a_recipe_is_data_not_an_unreachable_module`. A third of what this ratchet was
guarding could not move, which is why it is re-measured here rather than raised by 7 to
admit the seven authored exemplars that first exposed it.
"""

from __future__ import annotations

import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))

from unreachable_modules import analyse  # noqa: E402

# Measured 2026-08-06, corpus data excluded. Ratchet downward only.
UNREACHABLE_FROM_DECLARED_ENTRYPOINTS = 357
UNREACHABLE_INCLUDING_SCRIPTS = 317


def test_no_new_module_becomes_unreachable_from_declared_entrypoints() -> None:
    _, _, unreachable = analyse(include_scripts=False)

    assert len(unreachable) <= UNREACHABLE_FROM_DECLARED_ENTRYPOINTS


def test_no_new_module_becomes_unreachable_from_any_root() -> None:
    _, _, unreachable = analyse(include_scripts=True)

    assert len(unreachable) <= UNREACHABLE_INCLUDING_SCRIPTS


def test_the_two_modules_measured_to_have_no_live_caller_are_reported() -> None:
    """Guard against a vacuous gate.

    An earlier version expanded every package to all its submodules, which marked
    `assembly_graph.stack_up` reachable. A count that cannot see the two modules this repo
    already knows are unwired is measuring nothing.
    """

    _, _, unreachable = analyse(include_scripts=False)

    assert "agent_orchestrator.capability_acquisition" in unreachable
    assert "assembly_graph.stack_up" in unreachable


def test_modules_known_to_execute_are_not_reported_unreachable() -> None:
    """The other direction. `dimensional_allocation` is imported only by the repo-root
    `make_assembly.py`, which the fleet bench drives; omitting repo-root modules reported a
    module dead while 483 measured solids carried allocations it had validated."""

    _, _, unreachable = analyse(include_scripts=True)

    for name in (
        "cad_runner.step_measurements",
        "agent_orchestrator.generated_cad",
        "design_planner.dimensional_allocation",
        "agent_orchestrator.coordinator",
    ):
        assert name not in unreachable, name
