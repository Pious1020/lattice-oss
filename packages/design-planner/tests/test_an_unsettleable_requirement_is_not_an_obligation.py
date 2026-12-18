"""A requirement nothing can ever settle must not be a mandatory obligation.

Measured 2026-08-05, running the goal's own capability test on an unseen brief:

    a hex key holder: a rectangular block with six through holes in a row along its
    length, overall 90 x 25 x 12 mm, machined from 6061-T6 aluminium

The geometry was built correctly and vision verification passed on iteration 1 of 4.
Publication then refused. The planner had produced three mandatory requirements, and the
third was:

    "Clearance fit between holder through holes and inserted hex keys."

No part of that sentence is in the brief. The planner inferred a functional guarantee from
the phrase "hex key holder", the record was stamped mandatory like every other, and the
verifier then correctly reported it as not verifiable from rendered geometry. A
geometrically correct part died on an obligation the system manufactured for itself.

`generated_cad.py:6139` already states the governing rule for a neighbouring case:

    AN INVENTED FACT MUST NOT BECOME AN OBLIGATION.

    P1.4 settled this for material: an unspecified material is omitted from the brief
    rather than invented, "so no obligation is manufactured about a fact the system made
    up". The same rule applies to a feature the allocator ASSUMED.

It is honoured for materials and for allocator-assumed features, and not here.

WHAT THE SIGNAL IS, AND WHAT IT IS NOT
--------------------------------------
Running the extractor live against that brief showed the model typing the third requirement
as `kind=behaviour`, `measurement=None`, `declared=''`. `RequirementKind` is a closed
eleven-value vocabulary the model selects from, described at `typed_requirements.py:674` as
"the seam that replaces word classification" -- the host does not decide what a requirement
is about, it checks the measurement the model nominated. So "no catalogue measurement can
settle this and nothing was declared either" is a structural fact the model computes, not a
prose classifier the host runs, and using it breaks no non-negotiable.

The same probe ruled out the obvious alternative. `TypedRequirement.source_text` is
documented as "the exact span of the brief this came from ... a requirement with no source
in the request is one the planner invented", but `extract_for_records` is passed only
`(id, wording)` pairs and never the brief, so the model copies the wording it was handed.
All three requirements reported a span absent from the brief, including the two genuine
ones. A containment check there would demote every requirement and gut the gate.

THE HAZARD THIS FILE EXISTS TO PIN
----------------------------------
`_nominate_measurements` fails open: any exception returns `{}` so that nomination can never
block planning. If "unsettleable" were inferred from a MISSING nomination, a single provider
outage would demote every requirement in the run at once and the publication gate would
collapse silently -- a far worse failure than the one being fixed.

So the fact must be carried POSITIVELY. `test_an_absent_nomination_still_yields_an_obligation`
is the safety property and matters more than the other two; it must keep passing forever.
"""

from __future__ import annotations

import pytest

from design_planner import UniversalPlanner
from design_planner.universal_planner import (
    ProposedNode,
    ProposedTask,
    UniversalPlanProposal,
    _materialize_revision,
)

_BEHAVIOUR = "Clearance fit between holder through holes and inserted hex keys."
_COUNT = "Six through holes arranged in a single row along the block length."


class _Model:
    """Only the attribute the nomination path gates on."""

    structured_output_version = 1


def _typed(*items):
    """A RequirementSet-shaped stand-in carrying exactly the fields read downstream."""

    class _Set:
        requirements = list(items)

    return _Set()


class _Item:
    def __init__(self, requirement_id, kind, measurement=None, declared=""):
        self.requirement_id = requirement_id
        self.kind = kind
        self.measurement = measurement
        self.declared = declared
        self.value = None
        self.comparison = "equals"
        self.axis = None

    def tolerance(self):
        return 0.1


def _proposal(*wordings):
    return UniversalPlanProposal(
        summary="one part",
        nodes=[ProposedNode(key="project", node_type="project", name="Project")],
        requirements=list(wordings),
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


def _state(*wordings, nominations):
    # The measured brief carries "overall 90 x 25 x 12 mm", which makes materialization
    # demand a model dimension assignment for every parsed quantity. That validation is a
    # different subject; stating the request without dimensions keeps these tests failing
    # for the reason they are about.
    return _materialize_revision(
        "a hex key holder: a rectangular block with through holes along its length, "
        "machined from aluminium",
        _proposal(*wordings),
        created_at="2026-08-05T00:00:00Z",
        normalized_parameters=(),
        used_model=True,
        graph_authored_by_model=True,
        revision_id="revision-test",
        nominations=nominations,
    )


def test_the_nomination_carries_that_nothing_can_settle_the_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The model typed it `behaviour` with no measurement and no declaration.

    That verdict is currently dropped: the nomination loop skips any item with neither a
    measurement nor a declared value, so the one fact saying this obligation can never be
    discharged never leaves the function.
    """

    monkeypatch.setattr(
        "design_planner.typed_requirements.extract_for_records",
        lambda model, records: _typed(_Item("w0", "behaviour")),
    )
    nominations = UniversalPlanner(model=_Model())._nominate_measurements([_BEHAVIOUR])

    assert _BEHAVIOUR in nominations, (
        "the model typed this requirement as settleable by nothing -- no catalogue "
        "measurement and no declaration -- and that verdict was discarded, so the "
        f"requirement reaches the stamp indistinguishable from any other. got {nominations!r}"
    )
    assert nominations[_BEHAVIOUR].get("kind") == "behaviour"


def test_a_requirement_nothing_can_settle_is_not_stamped_mandatory() -> None:
    """A mandatory requirement with no route to proof can only ever refuse the part."""

    state = _state(
        _BEHAVIOUR,
        nominations={_BEHAVIOUR: {"kind": "behaviour", "declared": ""}},
    )
    record = state.spec.requirements[0]

    assert record.acceptance_threshold is None, (
        "nothing was nominated to measure, so no threshold may be recorded"
    )
    assert record.declared is None, "nothing was declared, so no declaration may be recorded"
    assert not record.mandatory, (
        "a requirement the model typed as settleable by neither measurement nor "
        "declaration was stamped mandatory, so it blocks publication of every claim that "
        "WAS proven, while itself being unprovable by construction"
    )


def test_a_settleable_requirement_keeps_its_obligation() -> None:
    """The demotion must be narrow. A nominated measurement is still an obligation."""

    state = _state(
        _COUNT,
        nominations={
            _COUNT: {
                "kind": "feature_count",
                "declared": "",
                "comparison": "equals",
                "measurement": "hole_count",
                "path": "hole_count",
                "unit": "count",
                "value": 6.0,
                "tolerance_mm": 0.1,
            }
        },
    )
    record = state.spec.requirements[0]

    assert record.mandatory, (
        "a requirement with a nominated measurement lost its obligation; the demotion is "
        "too broad and has weakened the gate"
    )
    assert record.acceptance_threshold is not None


def test_an_absent_nomination_still_yields_an_obligation() -> None:
    """THE SAFETY PROPERTY. Absence is not evidence of unsettleability.

    `_nominate_measurements` returns `{}` on any exception so that nomination can never
    block planning. Inferring "nothing can settle this" from a missing entry would turn one
    provider outage into a silent, run-wide collapse of the publication gate.
    """

    state = _state(_COUNT, _BEHAVIOUR, nominations={})

    assert [record.mandatory for record in state.spec.requirements] == [True, True], (
        "requirements lost their obligations when the nomination step produced nothing. "
        "unsettleability is being inferred from ABSENCE, so any nomination failure now "
        "silently demotes every requirement in the run"
    )
