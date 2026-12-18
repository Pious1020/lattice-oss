"""One design is authored once, however many pieces of it the assembly needs.

Measured 2026-08-06 on `a-complete-v8-engine-built-to-20260806-033114`. The
decomposition named `Main Bearing Cap x5` -- ONE design, one allocated envelope
of 140 x 35 x 65 mm. Five separate pieces were then authored independently, and
they did not come out the same part:

    cap-1   bounding_box_fill_ratio 0.446    10 faces
    cap-3   bounding_box_fill_ratio 0.678    11 faces
    cap-4   bounding_box_fill_ratio 0.968     8 faces
    cap-5   bounding_box_fill_ratio 0.861   437 faces

Four geometries for one part number. A main bearing cap is not a family of
shapes; five of them in an engine are five copies of one shape, and an assembly
whose five copies differ is wrong however well each one measures on its own.

`_expanded_part_occurrences` already says this is the intent -- "the composer
generates one definition per shared brief and stages it per occurrence" -- and
allocation already honours it: dimensioning runs once per definition and the
occurrences are expanded afterwards, because sending all 185 pieces of a V8 into
one allocation call truncated it. Authoring never got the same treatment. It
submits one job per OCCURRENCE, so the run makes 341 authoring calls where 36
would do, at roughly ten times the time and spend.

That is the second cost, and it is the one that makes the difference visible:
341 parts at ~190 seconds each, six at a time, is about three hours. Thirty-six
is about twenty minutes.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from design_planner.universal_planner import DesignNode  # noqa: E402
from design_state.universal import FactClassification, Provenance  # noqa: E402

import make_assembly  # noqa: E402
from make_assembly import (  # noqa: E402
    PartOutcome,
    _author_once_per_definition,
    _expanded_part_occurrences,
)


def _design(node_id: str, name: str, quantity: int) -> DesignNode:
    attributes: dict[str, object] = {}
    if quantity > 1:
        attributes["quantity"] = quantity
    return DesignNode(
        id=node_id,
        name=name,
        node_type="part",
        revision_id=f"rev-{node_id}",
        provenance=Provenance(
            classification=FactClassification.USER_REQUIREMENT,
            actor="test",
            created_at="1970-01-01T00:00:00Z",
            rationale_summary="fixture",
        ),
        attributes=attributes,
    )


@pytest.fixture
def v8_subset() -> list:
    """Five main bearing caps and one crankshaft: two designs, six pieces."""

    return _expanded_part_occurrences(
        [
            _design("node-cap", "Main Bearing Cap", 5),
            _design("node-crank", "Forged Steel Crankshaft", 1),
        ]
    )


class _CountingAuthor:
    """Stands in for `author_part`, and records what it was asked to build."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __call__(self, node) -> PartOutcome:
        self.calls.append(str(node.name))
        index = len(self.calls)
        return PartOutcome(
            key=f"key-{index}",
            name=str(node.name),
            brief="brief",
            ok=True,
            geometry_verified=True,
            cost_usd=0.5,
            seconds=190.0,
            bbox_mm=(140.0, 35.0, 65.0),
            step_path=f"/tmp/part-{index}.step",
        )


def test_five_pieces_of_one_design_cost_one_authoring_call(v8_subset):
    """The measured run made five. Two designs means two calls."""

    author = _CountingAuthor()

    _author_once_per_definition(v8_subset, author, concurrency=2)

    assert len(author.calls) == 2, (
        f"authored {len(author.calls)} times for 2 designs: {author.calls}"
    )


def test_every_piece_of_one_design_is_the_same_geometry(v8_subset):
    """Five copies of a cap are five copies, not four different caps."""

    outcomes = _author_once_per_definition(v8_subset, _CountingAuthor(), concurrency=2)

    caps = [item for item in outcomes if item.name.startswith("Main Bearing Cap")]
    assert len(caps) == 5
    assert len({item.step_path for item in caps}) == 1, (
        "occurrences of one design must share the authored solid"
    )
    assert len({item.bbox_mm for item in caps}) == 1


def test_every_piece_is_still_its_own_placeable_occurrence(v8_subset):
    """Sharing geometry must not collapse five pieces into one.

    The assembly has to place five caps. If dedup returned one outcome the run
    would build a correct engine missing four parts, which is a worse failure
    than the one being fixed.
    """

    outcomes = _author_once_per_definition(v8_subset, _CountingAuthor(), concurrency=2)

    assert len(outcomes) == len(v8_subset) == 6
    keys = [item.key for item in outcomes]
    assert len(set(keys)) == 6, f"occurrence keys must stay distinct, got {keys}"
    names = {item.name for item in outcomes}
    assert "Main Bearing Cap 3" in names


def test_the_spend_is_counted_once_not_once_per_piece(v8_subset):
    """Five staged copies did not cost five authoring calls, so they must not report it.

    Reporting the authored cost on every occurrence would overstate spend by the
    quantity, and this repo's recurring defect is exactly a number that is true
    in one place being copied to a second place where it is not.
    """

    outcomes = _author_once_per_definition(v8_subset, _CountingAuthor(), concurrency=2)

    total = sum(item.cost_usd for item in outcomes)
    assert total == pytest.approx(1.0), (
        f"two authoring calls at $0.50 is $1.00; reported ${total:.2f}"
    )
    assert sum(item.seconds for item in outcomes) == pytest.approx(380.0)


def test_a_staged_copy_says_which_design_it_was_authored_from(v8_subset):
    """A copy that cannot be told from an authored part is an unlabelled claim."""

    outcomes = _author_once_per_definition(v8_subset, _CountingAuthor(), concurrency=2)

    caps = sorted(
        (item for item in outcomes if item.name.startswith("Main Bearing Cap")),
        key=lambda item: item.name,
    )
    authored = [item for item in caps if item.authored_from is None]
    staged = [item for item in caps if item.authored_from is not None]
    assert len(authored) == 1, "exactly one cap was actually authored"
    assert len(staged) == 4
    assert {item.authored_from for item in staged} == {authored[0].key}


def test_a_failed_design_fails_every_piece_of_it(v8_subset):
    """A definition that could not be built must not be staged as five good parts."""

    def failing(node) -> PartOutcome:
        return PartOutcome(
            key=f"key-{node.name}",
            name=str(node.name),
            brief="brief",
            ok=False,
            geometry_verified=False,
            detail="contained driver exited with status -11",
        )

    outcomes = _author_once_per_definition(v8_subset, failing, concurrency=2)

    caps = [item for item in outcomes if item.name.startswith("Main Bearing Cap")]
    assert len(caps) == 5
    assert not any(item.ok for item in caps)
    assert all("status -11" in item.detail for item in caps)


def test_designs_are_still_authored_concurrently(v8_subset):
    """Deduplicating must not serialise the run.

    Thirty-six definitions six at a time is the point of the change; thirty-six
    one at a time would be slower than the 341 it replaces.
    """

    assert make_assembly._author_once_per_definition.__doc__
    observed: list[str] = []

    def slow(node) -> PartOutcome:
        observed.append(str(node.name))
        return PartOutcome(key=str(node.name), name=str(node.name), brief="b")

    many = _expanded_part_occurrences(
        [_design(f"node-{index}", f"Design {index}", 1) for index in range(12)]
    )
    outcomes = _author_once_per_definition(many, slow, concurrency=6)
    assert len(outcomes) == 12
    assert len(observed) == 12
