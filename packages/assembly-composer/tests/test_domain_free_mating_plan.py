"""A mating plan must represent any assembly with running fits, not one engine.

The class previously required EXACTLY the four piston / liner / wrist-pin / crank
interfaces, so it could not describe a gearbox, a robot joint, or a bearing block --
the plan was a product family wearing a validator. Completeness is still enforced,
but against what a plan DECLARES it must cover.
"""

from __future__ import annotations

import pytest

from assembly_composer import MatingPlan, default_reciprocating_engine_mating_plan
from assembly_composer.engine_mating import InterfaceParameterBinding
from assembly_graph.fits import (
    CylindricalFitRequirement,
    HostOwnedSizeFact,
    iso_286_h7_g6,
)


def _pair(shaft, hole, *, ident, size):
    fact = HostOwnedSizeFact(
        id=f"fact-{ident}",
        shaft_component_id=shaft,
        shaft_parameter_key=f"{shaft}_diameter_mm",
        basic_size_mm=size,
    )
    requirement = CylindricalFitRequirement(
        id=f"fit-{ident}",
        host_fact_id=fact.id,
        hole_component_id=hole,
        hole_feature_id=f"{hole}-bore",
        shaft_component_id=shaft,
        shaft_feature_id=f"{shaft}-od",
        fit=iso_286_h7_g6(size),
        running_fit_required=True,
    )
    return fact, InterfaceParameterBinding(
        requirement=requirement, hole_parameter_key=f"{hole}_bore_mm"
    )


def _plan(pairs, *, declare=True):
    facts, bindings = [], []
    for index, (shaft, hole, size) in enumerate(pairs):
        fact, binding = _pair(shaft, hole, ident=index, size=size)
        facts.append(fact)
        bindings.append(binding)
    required = (
        frozenset(frozenset((shaft, hole)) for shaft, hole, _ in pairs)
        if declare
        else None
    )
    return MatingPlan(
        size_facts=tuple(facts),
        interfaces=tuple(bindings),
        required_pairs=required,
    )


def test_a_two_interface_gearbox_is_representable():
    """Nothing to do with engines, and previously impossible to express."""

    plan = _plan(
        [
            ("output_shaft", "output_bearing", 30.0),
            ("input_shaft", "input_bearing", 20.0),
        ]
    )
    assert len(plan.interfaces) == 2


def test_a_single_interface_robot_joint_is_representable():
    plan = _plan([("joint_pin", "link_bore", 12.0)])
    assert len(plan.interfaces) == 1


def test_a_seven_interface_assembly_is_representable():
    plan = _plan([(f"shaft_{n}", f"bore_{n}", 10.0 + n) for n in range(7)])
    assert len(plan.interfaces) == 7


def test_the_engine_preset_still_builds_and_still_declares_its_four():
    plan = default_reciprocating_engine_mating_plan()
    assert len(plan.interfaces) == 4
    assert plan.required_pairs is not None and len(plan.required_pairs) == 4


def test_a_plan_missing_an_interface_it_declared_is_rejected():
    """Completeness is still enforced -- a partial plan must not pass as a whole one."""

    facts, bindings = [], []
    for index, (shaft, hole, size) in enumerate(
        [("a_shaft", "a_bore", 10.0), ("b_shaft", "b_bore", 20.0)]
    ):
        fact, binding = _pair(shaft, hole, ident=index, size=size)
        facts.append(fact)
        bindings.append(binding)
    with pytest.raises(ValueError, match="does not cover the interfaces it declares"):
        MatingPlan(
            size_facts=tuple(facts),
            interfaces=tuple(bindings[:1]),
            required_pairs=frozenset(
                {frozenset(("a_shaft", "a_bore")), frozenset(("b_shaft", "b_bore"))}
            ),
        )


def test_the_rejection_names_what_is_missing():
    with pytest.raises(ValueError, match=r"missing=\[\('b_bore', 'b_shaft'\)\]"):
        _plan_missing()


def _plan_missing():
    fact, binding = _pair("a_shaft", "a_bore", ident=0, size=10.0)
    return MatingPlan(
        size_facts=(fact,),
        interfaces=(binding,),
        required_pairs=frozenset(
            {frozenset(("a_shaft", "a_bore")), frozenset(("b_shaft", "b_bore"))}
        ),
    )


def test_a_plan_that_declares_nothing_covers_what_it_contains():
    plan = _plan([("x_shaft", "x_bore", 15.0)], declare=False)
    assert plan.required_pairs is None


def test_structural_invariants_still_hold_and_are_domain_free():
    """Duplicate ids were never an engine question, and are still rejected."""

    fact, binding = _pair("s", "h", ident=0, size=10.0)
    with pytest.raises(ValueError, match="ids must be unique"):
        MatingPlan(size_facts=(fact, fact), interfaces=(binding,))


# --- The BOM had two more product-family locks: a five-part-name gate on the motion
# --- sweep, and a hardcoded 720 degrees. Both are now declared by the caller.


def test_the_motion_sweep_accepts_an_assembly_that_is_not_an_engine():
    """`engine_motion_step_paths` demanded exactly five engine part names, so no
    other mechanism could be swept for interference at all."""

    from assembly_composer.engine_bom import motion_step_paths

    class _Model:
        pass

    import assembly_composer.engine_bom as bom

    original = bom.assembly_step_paths_by_part
    bom.assembly_step_paths_by_part = lambda model, workspace_root=None: {
        "output_shaft": "/w/output_shaft.step",
        "pinion": "/w/pinion.step",
    }
    try:
        paths = motion_step_paths(_Model())
        assert set(paths) == {"output_shaft", "pinion"}
        # Completeness still enforceable when the caller declares it.
        with pytest.raises(ValueError, match="does not contain the parts it declares"):
            motion_step_paths(_Model(), required_part_ids=frozenset({"output_shaft"}))
    finally:
        bom.assembly_step_paths_by_part = original


def test_the_motion_cycle_is_declared_by_the_mechanism_not_inherited():
    """720 deg is a FOUR-STROKE fact -- two revolutions for one valve cycle. A plain
    rotating shaft needs 360; a robot joint needs its range of travel."""

    from assembly_composer.engine_bom import EngineBOMAssessment

    def _assessment(**kw):
        return EngineBOMAssessment(
            assembly_id="a", assembly_sha256="0" * 64,
            requirements=(), instances=(), **kw,
        )

    assert _assessment().required_motion_cycle_deg == 720.0
    assert _assessment(motion_cycle_deg=360.0).required_motion_cycle_deg == 360.0
    assert _assessment(motion_cycle_deg=95.0).required_motion_cycle_deg == 95.0


@pytest.mark.parametrize("bad", [0.0, -5.0, float("nan"), float("inf")])
def test_a_nonsense_motion_cycle_is_rejected_not_defaulted(bad):
    """Defaulting a bad declaration back to 720 would sweep the wrong range and
    report clearance nobody proved."""

    from assembly_composer.engine_bom import EngineBOMAssessment

    assessment = EngineBOMAssessment(
        assembly_id="a", assembly_sha256="0" * 64,
        requirements=(), instances=(), motion_cycle_deg=bad,
    )
    with pytest.raises(ValueError, match="positive number of degrees"):
        assessment.required_motion_cycle_deg
