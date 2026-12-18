"""Every material basis the allocator can emit must be representable downstream.

Measured 2026-08-06, an enclosure run, one part lost outright:

    [FAIL] Circuit Board Payload  113s  $0.0000
    ValidationError: 1 validation error for MaterialProcessRecord
    material_basis
      Input should be 'stated', 'derived' or 'assumed'
      [type=literal_error, input_value='unspecified', input_type=str]

Two copies of one vocabulary, drifted:

    dimensional_allocation.MaterialBasis   stated, assumed, unspecified
    MaterialProcessRecord.material_basis   stated, derived, assumed

`unspecified` crashes, and `derived` is never produced by the allocator. The value
travels dimensional_allocation.py:295 -> allocation_provenance (:1058) ->
generated_cad.py:6569, which passes it straight into the record.

MAPPING `unspecified` TO `None` WOULD BE WRONG, which is why this is a type change
rather than a translation at the boundary. The record documents `None` as "material
remains a stated obligation unless the allocator explicitly says assumed", while the
allocator documents `unspecified` as "no material was named or selected ... this
state suppresses the material clause instead of turning an invented fact into a
requirement". Collapsing the second into the first turns "nobody named a material"
into "a material was stated", which is the invented fact both comments exist to
prevent.

This is the repo's most-found bug class: one fact written twice and allowed to drift.
The test asserts the two spellings of it agree, so the next value added to either
fails here rather than in a run.
"""

from __future__ import annotations

import typing

import pytest

from design_planner.dimensional_allocation import MaterialBasis
from design_state.universal import (
    FactClassification,
    MaterialProcessRecord,
    Provenance,
)


def _provenance() -> Provenance:
    return Provenance(
        classification=FactClassification.USER_REQUIREMENT,
        actor="test",
        created_at="1970-01-01T00:00:00Z",
        rationale_summary="fixture",
    )


def _literal_values(annotation: object) -> set[str]:
    """The strings a Literal (possibly inside `X | None`) accepts."""

    found: set[str] = set()
    if typing.get_origin(annotation) is typing.Literal:
        return {str(value) for value in typing.get_args(annotation)}
    for argument in typing.get_args(annotation):
        found |= _literal_values(argument)
    return found


ALLOCATOR_VALUES = _literal_values(MaterialBasis)
RECORD_VALUES = _literal_values(
    MaterialProcessRecord.model_fields["material_basis"].annotation
)


def test_the_allocator_can_actually_say_unspecified():
    """The measured crash, as a test.

    `unspecified` is the value the allocation prompt explicitly instructs the model
    to use when the request names no material.
    """

    record = MaterialProcessRecord(
        id="mpr-1", material_basis="unspecified", provenance=_provenance()
    )

    assert record.material_basis == "unspecified"


@pytest.mark.parametrize("value", sorted(ALLOCATOR_VALUES))
def test_every_basis_the_allocator_emits_is_representable(value):
    """One vocabulary, whatever else changes about it."""

    assert value in RECORD_VALUES, (
        f"the allocator can emit {value!r} and the record cannot hold it"
    )


def test_unspecified_is_not_silently_the_same_as_absent():
    """`None` and `unspecified` mean different things and must stay distinguishable.

    None: no basis was recorded, so material stays a stated obligation.
    unspecified: no material was named, so there is no obligation to state.
    """

    absent = MaterialProcessRecord(id="mpr-1", provenance=_provenance())
    unspecified = MaterialProcessRecord(
        id="mpr-2", material_basis="unspecified", provenance=_provenance()
    )

    assert absent.material_basis is None
    assert unspecified.material_basis == "unspecified"
    assert absent.material_basis != unspecified.material_basis


def test_the_suppression_rule_reads_the_same_spelling_it_is_given():
    """The one consumer that branches on this value uses the same string.

    `dimensional_allocation.py:916` suppresses the material clause on
    `== "unspecified"`. If the record normalised the value to anything else, that
    branch would stop firing and an unnamed material would become a claim.
    """

    from design_planner.dimensional_allocation import (
        AllocatedDimension,
        AllocatedPart,
        allocation_provenance,
    )

    part = AllocatedPart(
        part_key="subject",
        part_name="Subject",
        dimensions=[
            AllocatedDimension(
                axis=axis, value_mm=10.0, basis="stated", derivation=f"{axis} stated"
            )
            for axis in "xyz"
        ],
        geometric_description="rectangular block",
        manufacturing_process="machined",
        manufacturing_process_basis="stated",
        manufacturing_process_derivation="stated in the brief",
        material="unspecified",
        material_basis="unspecified",
        material_derivation="the request names no material",
    )

    provenance = allocation_provenance(part)

    assert provenance["material_basis"] == "unspecified"
    # And it survives the trip into the record the executor builds from it.
    record = MaterialProcessRecord(
        id="mpr-3",
        material_basis=provenance["material_basis"],
        provenance=_provenance(),
    )
    assert record.material_basis == "unspecified"
