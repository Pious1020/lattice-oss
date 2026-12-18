from validator.mobility import (
    ConstraintIndependence,
    Joint,
    JointType,
    MechanismGraph,
    MotionModel,
    aggregate_verdicts,
    calculate_mobility,
    verify_mobility,
)


def _slider_crank(*, joints: tuple[Joint, ...] | None = None) -> MechanismGraph:
    return MechanismGraph(
        links=("frame", "crank", "rod", "piston"),
        joints=joints
        or (
            Joint("main-journal", JointType.REVOLUTE, "frame", "crank"),
            Joint("big-end", JointType.REVOLUTE, "crank", "rod"),
            Joint("wrist-pin", JointType.REVOLUTE, "rod", "piston"),
            Joint("cylinder-bore", JointType.PRISMATIC, "frame", "piston"),
        ),
        ground_link="frame",
        motion_model=MotionModel.PLANAR,
        constraint_independence=ConstraintIndependence.INDEPENDENT,
    )


def test_correct_slider_crank_is_exactly_one_dof() -> None:
    result = verify_mobility(_slider_crank(), expected_mobility=1)

    assert result.status == "verified_correct"
    assert result.mobility == 1
    assert result.lower_pair_count == 4
    assert result.higher_pair_count == 0
    assert result.assertions["mobility"]["status"] == "verified_correct"


def test_extra_lower_pair_catches_over_constrained_slider_crank() -> None:
    graph = _slider_crank(
        joints=(
            Joint("main-journal", JointType.REVOLUTE, "frame", "crank"),
            Joint("big-end", JointType.REVOLUTE, "crank", "rod"),
            Joint("wrist-pin", JointType.REVOLUTE, "rod", "piston"),
            Joint("cylinder-bore", JointType.PRISMATIC, "frame", "piston"),
            Joint("locking-joint", JointType.REVOLUTE, "frame", "rod"),
        )
    )

    result = verify_mobility(graph, expected_mobility=1)

    assert result.status == "verified_wrong"
    assert result.mobility == -1
    assert result.mobility != 1


def test_missing_wrist_pin_catches_under_constrained_slider_crank() -> None:
    graph = _slider_crank(
        joints=(
            Joint("main-journal", JointType.REVOLUTE, "frame", "crank"),
            Joint("big-end", JointType.REVOLUTE, "crank", "rod"),
            Joint("cylinder-bore", JointType.PRISMATIC, "frame", "piston"),
        )
    )

    result = verify_mobility(graph, expected_mobility=1)

    assert result.status == "verified_wrong"
    assert result.mobility == 3
    assert result.mobility != 1


def test_spatial_generic_revolute_shaft_has_one_dof() -> None:
    graph = MechanismGraph(
        links=("frame", "shaft"),
        joints=(Joint("shaft-bearing", JointType.REVOLUTE, "frame", "shaft"),),
        ground_link="frame",
        motion_model=MotionModel.SPATIAL,
        constraint_independence=ConstraintIndependence.INDEPENDENT,
    )

    result = verify_mobility(graph, expected_mobility=1)

    assert result.status == "verified_correct"
    assert result.mobility == 1
    assert result.formula == "M = 6(n - 1) - 5j1 for generic spatial revolute/prismatic lower pairs"


def test_special_parallel_link_geometry_is_not_verifiable() -> None:
    graph = MechanismGraph(
        links=("frame", "left-link", "right-link", "platform"),
        joints=(
            Joint("left-base", JointType.REVOLUTE, "frame", "left-link"),
            Joint("left-platform", JointType.REVOLUTE, "left-link", "platform"),
            Joint("right-base", JointType.REVOLUTE, "frame", "right-link"),
            Joint("right-platform", JointType.REVOLUTE, "right-link", "platform"),
        ),
        ground_link="frame",
        motion_model=MotionModel.PLANAR,
        constraint_independence=ConstraintIndependence.GEOMETRICALLY_SPECIAL,
    )

    result = verify_mobility(graph, expected_mobility=1)

    assert result.status == "not_verifiable"
    assert result.mobility is None
    assert result.reason is not None
    assert "parallel links" in result.reason


def test_unknown_constraint_independence_fails_closed() -> None:
    graph = MechanismGraph(
        links=("frame", "shaft"),
        joints=(Joint("shaft-bearing", JointType.REVOLUTE, "frame", "shaft"),),
        ground_link="frame",
    )

    result = verify_mobility(graph, expected_mobility=1)

    assert result.status == "not_verifiable"
    assert result.mobility is None


def test_calculate_reports_count_without_claiming_verification() -> None:
    result = calculate_mobility(_slider_crank())

    assert result.status == "not_attempted"
    assert result.mobility == 1
    assert result.expected_mobility is None


def test_verdict_aggregation_is_fail_closed() -> None:
    assert aggregate_verdicts(("verified_correct", "not_verifiable")) == "not_verifiable"
    assert aggregate_verdicts(("not_verifiable", "not_attempted")) == "not_attempted"
    assert aggregate_verdicts(("not_attempted", "verified_wrong")) == "verified_wrong"
