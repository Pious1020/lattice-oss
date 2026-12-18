"""A record that declares a material must transport manufacturing evidence.

Measured 2026-08-05. Two correct parts published `acknowledged_requirement_gaps:
NOT_ATTEMPTED` with the reason "no hash-bound declared manufacturing evidence was transported":

    a drive shaft ... turned from 8620 alloy steel      expected material:alloy, material:steel
    a bushing ... turned from 304 stainless steel       expected material:stainless, material:steel

The obligations came from the BRIEF. `derive_acknowledged_gap_requirements` reads the brief and
raises `material:alloy` and `material:steel`. The evidence document that would discharge them is
built from a DIFFERENT source: `_declared_manufacturing_evidence_document` collects reports only
for mandatory records whose `original_wording` trips
`_GeneratedRequirementScope.manufacturing_required`, and returns None when that list is empty.

Measured directly against the real predicate:

    "Material shall be 8620 alloy steel."                       manufacturing_required False
    "Shaft shall be turned from 8620 alloy steel."              manufacturing_required False
    "Material shall be 6061-T6 aluminium."                      manufacturing_required False
    "Machined block from 6061-T6 aluminium with overall ..."    manufacturing_required True

The predicate keys on the PROCESS word. A hex-key-holder brief only produced evidence because
its bundled requirement wording happened to contain "Machined"; the same brief phrased as
"Material shall be 6061-T6 aluminium" would not have. So one derivation says the part makes a
material claim and the other says there is no manufacturing record to build, and a part in that
gap can never discharge an obligation it was given. That is this repository's signature bug
class: one fact derived twice, and the two derivations disagree.

The rule this pins: a record carrying a STRUCTURED material, process or treatment declaration is
manufacturing-relevant by construction, whatever words its wording happens to use. That is not a
second copy of the fact -- it reads the declaration the planner already extracted, rather than
re-deciding from prose.

The wording-based predicate stays. It is the only route for records that describe a process
without a structured declaration, and removing it would drop coverage that exists today.
"""

from __future__ import annotations

import pytest

pytest.importorskip("cadquery")

from agent_orchestrator.generated_cad import (
    GeneratedCadExecutor,
    _GeneratedRequirementScope,
)
from design_planner.universal_planner import (
    ProposedNode,
    ProposedTask,
    UniversalPlanProposal,
    _materialize_revision,
)

_MATERIAL_ONLY = "Material shall be 8620 alloy steel."
_BRIEF = "a drive shaft turned from 8620 alloy steel"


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
        _BRIEF,
        proposal,
        created_at="2026-08-05T00:00:00Z",
        normalized_parameters=(),
        used_model=True,
        graph_authored_by_model=True,
        revision_id="revision-test",
        nominations={wording: nomination},
    )


def test_the_wording_predicate_really_does_miss_this() -> None:
    """Pins the premise. If this ever becomes True the test below proves nothing."""

    assert not _GeneratedRequirementScope.from_brief(
        _MATERIAL_ONLY, complete_brief=False
    ).manufacturing_required


def test_a_structured_material_declaration_produces_a_document() -> None:
    """The defect: obligations raised from the brief, nothing built to discharge them."""

    state = _state(
        _MATERIAL_ONLY, {"kind": "material", "declared": "8620 alloy steel"}
    )
    record = state.spec.requirements[0]
    assert record.declared == "8620 alloy steel", "fixture did not carry a declaration"
    assert record.declared_kind == "material"

    document = GeneratedCadExecutor._declared_manufacturing_evidence_document(
        state, declaration_context=_BRIEF
    )
    assert document is not None, (
        "a mandatory record declaring a material transported no manufacturing evidence, so "
        "the material obligations the brief raised can never be discharged and the part "
        "publishes with an uncreditable claim"
    )
    assert document.get("records"), f"document carries no records: {document!r}"


def test_a_record_with_no_declaration_and_no_process_wording_builds_nothing() -> None:
    """THE NARROWNESS GUARD. Manufacturing evidence must not be manufactured for a part that
    declares nothing -- inventing an empty declaration is worse than having none."""

    wording = "Overall dimensions 20 x 20 x 110 mm."
    state = _state(
        wording,
        {
            "kind": "overall_dimension",
            "declared": "",
            "comparison": "equals",
            "measurement": "overall_size_z",
            "path": "bounding_box_mm.z_size",
            "unit": "mm",
            "value": 110.0,
            "tolerance_mm": 0.1,
        },
    )
    document = GeneratedCadExecutor._declared_manufacturing_evidence_document(
        state, declaration_context=_BRIEF
    )
    assert document is None, (
        f"evidence was built for a record that declares nothing: {document!r}"
    )


def test_a_process_wording_without_a_structured_declaration_still_works() -> None:
    """Existing coverage must not be traded away for the new route."""

    wording = "Machined block from 6061-T6 aluminium with overall dimensions 90 x 25 x 12 mm."
    assert _GeneratedRequirementScope.from_brief(
        wording, complete_brief=False
    ).manufacturing_required
    state = _state(wording, {})
    document = GeneratedCadExecutor._declared_manufacturing_evidence_document(
        state, declaration_context="a block machined from 6061-T6 aluminium"
    )
    assert document is not None, "the pre-existing wording route stopped producing evidence"
