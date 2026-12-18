"""A requirement stating a dimension AND a material must carry both onto its record.

Measured 2026-08-05. A drive shaft brief, "a plain cylindrical shaft 20 mm diameter and 110 mm
long, overall 20 x 20 x 110 mm, turned from 8620 alloy steel", built correct geometry and then
reported `acknowledged_requirement_gaps: NOT_ATTEMPTED` with the reason "no hash-bound declared
manufacturing evidence was transported". No declaration document existed at all.

Traced with $0 probes against the real functions:

    _extract_declaration(shaft brief, declared_material=None)
        -> material_family=None                     (prose alone does not recognise "8620 alloy steel")
    _extract_declaration(shaft brief, declared_material="8620 alloy steel")
        -> material_family='alloy steel', alloy='8620'

So the shaft depends entirely on the STRUCTURED declaration reaching the extractor. The
threading is correct and already present: `generated_cad.py:3720-3736` passes
`declared_material` whenever the record carries `declared_kind == "material"`. What was missing
is that the record carried no declaration at all.

The cause was the extraction prompt, not the schema. `RECORD_EXTRACTION_PROMPT` types
requirements whose ids are FIXED, so a bundled clause cannot be split into two records, and the
prompt described `declared` only under the material/process/treatment kinds. Faced with
"Machined block from 6061-T6 aluminium with overall dimensions 90 x 25 x 12 mm", the model
chose `kind=overall_dimension`, nominated `overall_size_x`, and returned `declared=''`. The
alloy was simply lost.

(An earlier note in OVERNIGHT_PLAN.md claimed the prompt and schema contradicted each other,
citing "emit one record for EACH". That instruction belongs to `EXTRACTION_PROMPT`, the free
path where the model assigns its own ids and duplicates are not an issue. There is no
contradiction on the fixed-id path. The correction is recorded here so the wrong reading does
not outlive it.)

`TypedRequirement` has always carried `measurement` and `declared` as independent fields, and
the host has always written `acceptance_threshold` and `declared` from independent expressions
over the same nomination. Only the instruction was missing. Measured after the prompt change:

    "Plain cylindrical shaft 20 mm diameter and 110 mm long, turned from 8620 alloy steel."
        measurement overall_size_z   declared '8620 alloy steel'
    "Machined block from 6061-T6 aluminium with overall dimensions 90 x 25 x 12 mm."
        measurement overall_size_x   declared '6061-T6 aluminium'

This file pins the HOST half, which is deterministic: given a nomination carrying both, the
record must carry both. The model half is verified by live run, since a prompt cannot be held
by an offline gate.
"""

from __future__ import annotations

from design_planner.universal_planner import (
    ProposedNode,
    ProposedTask,
    UniversalPlanProposal,
    _materialize_revision,
)

_BUNDLED = "Plain cylindrical shaft turned from 8620 alloy steel."


def _state(nomination: dict):
    proposal = UniversalPlanProposal(
        summary="one part",
        nodes=[ProposedNode(key="project", node_type="project", name="Project")],
        requirements=[_BUNDLED],
        tasks=[
            ProposedTask(
                key="verify",
                task_type="requirement_verification",
                target_node_keys=["project"],
                method="measurement",
            )
        ],
        next_action="author part",
    )
    return _materialize_revision(
        "a drive shaft turned from 8620 alloy steel",
        proposal,
        created_at="2026-08-05T00:00:00Z",
        normalized_parameters=(),
        used_model=True,
        graph_authored_by_model=True,
        revision_id="revision-test",
        nominations={_BUNDLED: nomination},
    )


def test_a_nomination_that_measures_and_declares_yields_both() -> None:
    """The record must not have to choose."""

    record = _state(
        {
            "kind": "overall_dimension",
            "declared": "8620 alloy steel",
            "declared_kind": "material",
            "comparison": "equals",
            "measurement": "overall_size_z",
            "path": "bounding_box_mm.z_size",
            "unit": "mm",
            "value": 110.0,
            "tolerance_mm": 0.1,
        }
    ).spec.requirements[0]

    assert record.acceptance_threshold is not None, "the nominated measurement was dropped"
    assert record.acceptance_threshold.get("measurement") == "overall_size_z"
    assert record.declared == "8620 alloy steel", (
        "the record measures its dimension but declares no material, so nothing downstream "
        "can transport a declaration and the part cannot credit what it is made from"
    )
    # `kind` describes the MEASUREMENT. Both consumers of a declaration require its own
    # kind, so recording `overall_dimension` here would carry the alloy and then ignore it.
    assert record.declared_kind == "material", (
        f"the declaration's kind was recorded as {record.declared_kind!r}, which describes "
        "the measurement rather than what was declared"
    )
    assert record.mandatory, "a settleable requirement must keep its obligation"


def test_a_declaration_without_a_measurement_still_works() -> None:
    """The pre-existing material-only shape must not regress."""

    record = _state({"kind": "material", "declared": "8620 alloy steel"}).spec.requirements[0]

    assert record.acceptance_threshold is None
    assert record.declared == "8620 alloy steel"
    assert record.declared_kind == "material"


def test_a_measurement_without_a_declaration_declares_nothing() -> None:
    """An absent declaration must stay absent rather than becoming an empty string.

    A material the brief never stated must not be invented, and an empty-string declaration
    would read as a declaration that exists and says nothing.
    """

    record = _state(
        {
            "kind": "overall_dimension",
            "declared": "",
            "comparison": "equals",
            "measurement": "overall_size_z",
            "path": "bounding_box_mm.z_size",
            "unit": "mm",
            "value": 110.0,
            "tolerance_mm": 0.1,
        }
    ).spec.requirements[0]

    assert record.acceptance_threshold is not None
    assert record.declared is None, f"got {record.declared!r} rather than an absent declaration"
    assert record.declared_kind is None
