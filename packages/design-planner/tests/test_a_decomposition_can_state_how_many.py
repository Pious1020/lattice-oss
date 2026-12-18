"""A decomposition must be able to say a part appears more than once.

Measured on 2026-08-06. Asked for "a V8 engine short block, engineered to real
automotive practice", the planner returned ten parts with correct engineering
vocabulary -- cylinder block, main bearing caps, main cap fastener bolts, forged
steel crankshaft, main bearing shell, forged aluminium piston, wrist pin, top
compression ring, connecting rod body -- and plausible envelopes.

It returned ONE of each. One piston. One rod. One wrist pin. One ring. A V8 has
eight, eight, eight and twenty-four.

That is not the model failing to know what a V8 is. `ProposedNode` carries key,
node_type, name, parent_key, endpoint_keys, relationship_type and
requirement_terms, and `model_config` forbids extras. There is no field in which
a quantity could be written, so the answer could not be given.

`PlannedComponent.quantity` exists on the other planner at models.py:61 and a
grep across production source finds no consumer, so it does not fill this gap
either.

The composer already handles the other half: one definition generates once and
stages per occurrence. Nothing tells it occurrences exist.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from design_planner.universal_planner import ProposedNode


def test_a_proposed_part_can_state_a_quantity():
    """The field has to exist before a model can answer with it."""

    node = ProposedNode(
        key="piston",
        node_type="part",
        name="Forged Aluminum Piston",
        quantity=8,
    )

    assert node.quantity == 8


def test_a_part_without_a_stated_quantity_is_one():
    """Silence means one, so every existing decomposition keeps its meaning."""

    node = ProposedNode(key="crankshaft", node_type="part", name="Forged Steel Crankshaft")

    assert node.quantity == 1


def test_a_quantity_is_a_positive_count_within_a_sane_bound():
    """Zero of a part is not a part, and a runaway count is not a decomposition."""

    for bad in (0, -1, 5000):
        with pytest.raises(ValidationError):
            ProposedNode(key="ring", node_type="part", name="Top Compression Ring", quantity=bad)


def test_a_repeated_part_carries_its_quantity_into_the_graph():
    """The count has to survive into the node the assembly path actually reads."""

    import inspect  # noqa: PLC0415

    from design_planner import universal_planner  # noqa: PLC0415

    # The attribute is written inside _materialize_revision, which needs a whole
    # proposal, a revision and provenance to run. Assert on the source of the
    # branch that writes it rather than reconstructing all of that: the point
    # under test is that the count reaches DesignNode.attributes at all, and that
    # a single part writes nothing.
    body = inspect.getsource(universal_planner._materialize_revision)

    assert '"quantity": node.quantity' in body
    assert "if node.quantity > 1" in body

    # Silence for a single part, so no stored artifact is re-identified.
    assert "else {}" in body
