import math

import pytest
from assembly_graph import Pose, quat_from_axis_angle, quat_multiply, quat_rotate


def test_exact_rotations_compose():
    q90 = quat_from_axis_angle((0, 0, 1), 90)
    q180 = quat_multiply(q90, q90)
    v = quat_rotate(q180, (1.0, 0.0, 0.0))
    assert v[0] == pytest.approx(-1.0)
    assert v[1] == pytest.approx(0.0, abs=1e-12)


def test_pose_compose_and_inverse_round_trip():
    a = Pose(t=(10, 0, 5), q=quat_from_axis_angle((0, 0, 1), 90))
    b = Pose(t=(1, 2, 3), q=quat_from_axis_angle((1, 0, 0), 45))
    ab = a.compose(b)
    p = (3.0, -2.0, 7.0)
    assert ab.apply(p) == pytest.approx(a.apply(b.apply(p)))
    ident = ab.compose(ab.inverse())
    assert ident.almost_equal(Pose())


def test_rotation_then_translation_order():
    # Pose applies rotation first, then translation
    pose = Pose(t=(100, 0, 0), q=quat_from_axis_angle((0, 0, 1), 90))
    assert pose.apply((1, 0, 0)) == pytest.approx((100, 1, 0))


def test_no_drift_over_many_compositions():
    q90 = quat_from_axis_angle((0, 0, 1), 90)
    pose = Pose()
    step = Pose(q=q90)
    for _ in range(360):  # 90 full turns
        pose = pose.compose(step)
    assert pose.almost_equal(Pose(), tol_rot=1e-9)
    n = math.sqrt(sum(c * c for c in pose.q))
    assert n == pytest.approx(1.0, abs=1e-12)
