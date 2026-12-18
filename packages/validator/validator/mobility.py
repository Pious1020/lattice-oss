"""Pure joint-graph mobility verification for mechanisms.

The planar calculation is the Kutzbach/Gruebler lower-pair form::

    M = 3 * (n - 1) - 2 * j1 - j2

``n`` includes the grounded frame.  This module models revolute and prismatic
joints, both of which are planar lower pairs, so ``j2`` is always zero.

For a generic spatial mechanism, revolute and prismatic joints each remove five
relative degrees of freedom, so the applicable form is::

    M = 6 * (n - 1) - 5 * j1

These counts require independent constraints.  A joint graph alone cannot
establish that for geometrically special arrangements (for example, parallel
links whose constraints are dependent).  Such input must be marked
``GEOMETRICALLY_SPECIAL`` or left ``UNKNOWN`` and is deliberately returned as
``not_verifiable`` instead of receiving a confidently wrong mobility number.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal


VerdictStatus = Literal[
    "verified_correct", "verified_wrong", "not_verifiable", "not_attempted"
]


class MotionModel(StrEnum):
    """The kinematic space in which the mechanism is intended to move."""

    PLANAR = "planar"
    SPATIAL = "spatial"


class JointType(StrEnum):
    """Lower-pair joint types present in a reciprocating engine."""

    REVOLUTE = "revolute"
    PRISMATIC = "prismatic"


class ConstraintIndependence(StrEnum):
    """Whether geometry establishes that graph constraints are independent."""

    INDEPENDENT = "independent"
    UNKNOWN = "unknown"
    GEOMETRICALLY_SPECIAL = "geometrically_special"


@dataclass(frozen=True, slots=True)
class Joint:
    """A lower-pair joint between two distinct links."""

    id: str
    kind: JointType
    link_a: str
    link_b: str


@dataclass(frozen=True, slots=True)
class MechanismGraph:
    """A grounded mechanism represented only by links and joints.

    ``constraint_independence`` defaults to ``UNKNOWN`` because joint topology
    does not encode joint axes, parallelism, or other geometric dependencies.
    Set it to ``INDEPENDENT`` only when the generic-count assumption is known
    to hold.  Use ``GEOMETRICALLY_SPECIAL`` for known dependent constraints.
    """

    links: tuple[str, ...]
    joints: tuple[Joint, ...]
    ground_link: str
    motion_model: MotionModel = MotionModel.PLANAR
    constraint_independence: ConstraintIndependence = ConstraintIndependence.UNKNOWN


@dataclass(frozen=True, slots=True)
class MobilityResult:
    """Formula evidence and a four-way verification verdict.

    ``assertions`` has the same per-assertion shape used by CAD verification:
    each entry carries a ``status`` plus expected and measured evidence.
    """

    status: VerdictStatus
    mobility: int | None
    expected_mobility: int | None
    formula: str | None
    link_count: int
    lower_pair_count: int
    higher_pair_count: int
    assertions: dict[str, dict[str, object]]
    reason: str | None = None


_FAIL_CLOSED_PRECEDENCE: tuple[VerdictStatus, ...] = (
    "verified_wrong",
    "not_attempted",
    "not_verifiable",
    "verified_correct",
)


def aggregate_verdicts(statuses: tuple[VerdictStatus, ...]) -> VerdictStatus:
    """Aggregate statuses with the established fail-closed precedence."""

    for status in _FAIL_CLOSED_PRECEDENCE:
        if status in statuses:
            return status
    return "not_attempted"


def verify_mobility(
    graph: MechanismGraph, expected_mobility: int | None
) -> MobilityResult:
    """Compute and assert the intended mobility for a grounded mechanism.

    A missing intended degree-of-freedom assertion is ``not_attempted``.  An
    invalid graph or a graph whose constraint independence is unknown is
    ``not_verifiable``.  A computed count that differs from the intent is
    ``verified_wrong`` -- including negative values, which signal an
    over-constrained generic mechanism.
    """

    link_count = len(graph.links)
    lower_pair_count = len(graph.joints)
    if (
        expected_mobility is not None
        and (
            not isinstance(expected_mobility, int)
            or isinstance(expected_mobility, bool)
            or expected_mobility < 0
        )
    ):
        return _unverifiable_result(
            graph,
            expected_mobility,
            link_count,
            lower_pair_count,
            "intended mobility must be a non-negative integer",
        )
    validation_reason = _graph_validation_reason(graph)
    if validation_reason is not None:
        return _unverifiable_result(
            graph,
            expected_mobility,
            link_count,
            lower_pair_count,
            validation_reason,
        )

    independence_reason = _independence_reason(graph.constraint_independence)
    if independence_reason is not None:
        return _unverifiable_result(
            graph,
            expected_mobility,
            link_count,
            lower_pair_count,
            independence_reason,
        )

    if expected_mobility is None:
        return calculate_mobility(graph)

    mobility, formula = _calculate_independent_mobility(graph)
    assertion_status: VerdictStatus = (
        "verified_correct" if mobility == expected_mobility else "verified_wrong"
    )
    reason = (
        None
        if assertion_status == "verified_correct"
        else (
            f"computed mobility {mobility} does not match intended mobility "
            f"{expected_mobility}"
        )
    )
    return MobilityResult(
        status=aggregate_verdicts((assertion_status,)),
        mobility=mobility,
        expected_mobility=expected_mobility,
        formula=formula,
        link_count=link_count,
        lower_pair_count=lower_pair_count,
        higher_pair_count=0,
        assertions={
            "mobility": {
                "status": assertion_status,
                "expected": expected_mobility,
                "measured": mobility,
                "formula": formula,
                "motion_model": graph.motion_model.value,
            }
        },
        reason=reason,
    )


def calculate_mobility(graph: MechanismGraph) -> MobilityResult:
    """Compute mobility without asserting an intended value.

    This is intentionally a ``not_attempted`` result for a trustworthy graph:
    no intended degree of freedom was supplied to verify.  Call
    :func:`verify_mobility` for a release verdict.
    """

    link_count = len(graph.links)
    lower_pair_count = len(graph.joints)
    validation_reason = _graph_validation_reason(graph)
    if validation_reason is not None:
        return _unverifiable_result(
            graph,
            None,
            link_count,
            lower_pair_count,
            validation_reason,
        )
    independence_reason = _independence_reason(graph.constraint_independence)
    if independence_reason is not None:
        return _unverifiable_result(
            graph,
            None,
            link_count,
            lower_pair_count,
            independence_reason,
        )

    mobility, formula = _calculate_independent_mobility(graph)
    return MobilityResult(
        status="not_attempted",
        mobility=mobility,
        expected_mobility=None,
        formula=formula,
        link_count=link_count,
        lower_pair_count=lower_pair_count,
        higher_pair_count=0,
        assertions={
            "mobility": {
                "status": "not_attempted",
                "expected": None,
                "measured": mobility,
                "formula": formula,
                "motion_model": graph.motion_model.value,
                "reason": "no intended mobility was supplied",
            }
        },
        reason="no intended mobility was supplied",
    )


def _calculate_independent_mobility(graph: MechanismGraph) -> tuple[int, str]:
    link_count = len(graph.links)
    lower_pair_count = len(graph.joints)
    if graph.motion_model is MotionModel.PLANAR:
        return (
            3 * (link_count - 1) - 2 * lower_pair_count,
            "M = 3(n - 1) - 2j1 - j2; j2 = 0 for revolute/prismatic lower pairs",
        )
    return (
        6 * (link_count - 1) - 5 * lower_pair_count,
        "M = 6(n - 1) - 5j1 for generic spatial revolute/prismatic lower pairs",
    )


def _graph_validation_reason(graph: MechanismGraph) -> str | None:
    if not isinstance(graph.motion_model, MotionModel):
        return "the graph has an unsupported motion model"
    if not isinstance(graph.constraint_independence, ConstraintIndependence):
        return "the graph has an unsupported constraint-independence declaration"
    if not graph.links:
        return "the graph has no links"
    if graph.ground_link not in graph.links:
        return "the grounded frame is not one of the graph links"
    if len(set(graph.links)) != len(graph.links):
        return "link identifiers must be unique"
    joint_ids = [joint.id for joint in graph.joints]
    if len(set(joint_ids)) != len(joint_ids):
        return "joint identifiers must be unique"
    link_ids = set(graph.links)
    for joint in graph.joints:
        if not joint.id:
            return "joint identifiers must be non-empty"
        if not isinstance(joint.kind, JointType):
            return f"joint {joint.id!r} has an unsupported joint type"
        if joint.link_a not in link_ids or joint.link_b not in link_ids:
            return f"joint {joint.id!r} references a link outside the graph"
        if joint.link_a == joint.link_b:
            return f"joint {joint.id!r} cannot join a link to itself"
    return None


def _independence_reason(independence: ConstraintIndependence) -> str | None:
    if independence is ConstraintIndependence.INDEPENDENT:
        return None
    if independence is ConstraintIndependence.GEOMETRICALLY_SPECIAL:
        return (
            "constraint independence is geometrically special; the Gruebler count "
            "is not trustworthy for dependent constraints such as parallel links"
        )
    return (
        "constraint independence is unknown; joint topology alone cannot rule out "
        "geometrically dependent constraints"
    )


def _unverifiable_result(
    graph: MechanismGraph,
    expected_mobility: int | None,
    link_count: int,
    lower_pair_count: int,
    reason: str,
) -> MobilityResult:
    return MobilityResult(
        status="not_verifiable",
        mobility=None,
        expected_mobility=expected_mobility,
        formula=None,
        link_count=link_count,
        lower_pair_count=lower_pair_count,
        higher_pair_count=0,
        assertions={
            "mobility": {
                "status": "not_verifiable",
                "expected": expected_mobility,
                "measured": None,
                "reason": reason,
            }
        },
        reason=reason,
    )
