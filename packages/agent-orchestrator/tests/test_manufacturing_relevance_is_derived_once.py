"""A record that declares a material is manufacturing-relevant everywhere, not in one place.

Measured 2026-08-05 on a live run. A brass knob brief built correct geometry and then refused:

    generated-CAD reached a truthful capability limit before publication: the brief states a
    material, process or manufacturing constraint that no mandatory requirement records, so no
    declaration exists to hold evidence against

That message is FALSE for that run. The retained canonical record carries

    mandatory      true
    declared       "brass"
    declared_kind  "material"

and the retained evidence document carries `material_family: brass`, `process: CNC` and three
`verified_correct` assertions under `declared_material_process`.

WHY IT REFUSED ANYWAY
---------------------
Manufacturing relevance was derived TWICE from different inputs:

    generated_cad.py ~9713   the evidence-document builder, which since earlier today accepts
                             a record carrying a structured material, process or treatment
                             declaration
    generated_cad.py ~10158  the publication check, which rebuilds the same set from
                             `_GeneratedRequirementScope.from_brief(record.original_wording)`
                             alone

The wording predicate keys on a PROCESS word. Measured: "Material shall be 8620 alloy steel."
and "Material shall be 6061-T6 aluminium." are both False, while "Machined block from 6061-T6
aluminium with overall dimensions ..." is True only because it contains "Machined". A brass knob
whose material clause carries no process word therefore produced an EMPTY id set at the second
site, and an empty set emits the message above.

This is the repository's signature defect: one fact derived twice, and the two derivations
disagree. It is also a defect I introduced the incomplete half of, by fixing the first site
earlier today and leaving the second.

The predicate is now named once and both sites call it, rather than a third copy being added.
The wording route is kept, because it is the only route for a record that describes a process
without a structured declaration, and a test below pins that it still works.
"""

from __future__ import annotations

import pytest

pytest.importorskip("cadquery")

from agent_orchestrator.generated_cad import _manufacturing_requirement_ids  # noqa: E402
from design_planner.universal_planner import (  # noqa: E402
    ProposedNode,
    ProposedTask,
    UniversalPlanProposal,
    _materialize_revision,
)

_MATERIAL_ONLY = "Material shall be brass."
_PROCESS_WORDING = "Machined block from 6061-T6 aluminium with overall dimensions 90 x 25 x 12 mm."
_NEITHER = "Six through holes arranged in a single row along the block length."


def _state(wording: str, nomination: dict):
    proposal = UniversalPlanProposal(
        summary="one part",
        nodes=[ProposedNode(key="project", node_type="project", name="Project")],
        requirements=[wording],
        tasks=[
            ProposedTask(
                key="verify",
                task_type="requirement_verification",
                target_node_keys=["project"],
                method="declared material review",
            )
        ],
        next_action="author part",
    )
    return _materialize_revision(
        "a knob machined from brass",
        proposal,
        created_at="2026-08-05T00:00:00Z",
        normalized_parameters=(),
        used_model=True,
        graph_authored_by_model=True,
        revision_id="revision-test",
        nominations={wording: nomination},
    )


def test_a_structured_declaration_makes_a_record_manufacturing_relevant() -> None:
    """The brass knob. Its wording carries no process word, and it declares a material."""

    state = _state(_MATERIAL_ONLY, {"kind": "material", "declared": "brass"})
    record = state.spec.requirements[0]
    assert record.declared == "brass" and record.declared_kind == "material"

    ids = _manufacturing_requirement_ids(state)
    assert record.id in ids, (
        "a mandatory record declaring brass was not counted as manufacturing-relevant, so the "
        "publication check finds an empty set and reports that no requirement records the "
        "material -- while that record, and a verified declaration for it, both exist"
    )


def test_the_wording_route_still_counts() -> None:
    """Pre-existing coverage. A process word alone must keep working."""

    state = _state(_PROCESS_WORDING, {})
    assert state.spec.requirements[0].id in _manufacturing_requirement_ids(state)


def test_a_record_that_is_neither_is_not_counted() -> None:
    """THE NARROWNESS GUARD. Counting everything would demand a declaration from a part that
    never claimed a material, which manufactures an obligation nobody stated."""

    state = _state(
        _NEITHER,
        {
            "kind": "feature_count",
            "declared": "",
            "comparison": "equals",
            "measurement": "hole_count",
            "path": "hole_count",
            "unit": "count",
            "value": 6.0,
            "tolerance_mm": 0.1,
        },
    )
    assert _manufacturing_requirement_ids(state) == frozenset()


def test_an_optional_record_is_never_counted() -> None:
    """Only mandatory records carry obligations; a demoted one must not resurrect as one."""

    state = _state(_MATERIAL_ONLY, {"kind": "material", "declared": "brass"})
    record = state.spec.requirements[0]
    demoted = record.model_copy(update={"mandatory": False})
    spec = state.spec.model_copy(update={"requirements": [demoted]})
    assert _manufacturing_requirement_ids(state.model_copy(update={"spec": spec})) == frozenset()
