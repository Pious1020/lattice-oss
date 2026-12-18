"""Rigid transforms: quaternion [w,x,y,z] + translation (mm). Pure Python (ADR-001).

Deterministic double-precision math; quaternions renormalized after composition
to prevent tolerance drift (see lattice_ops/ASSEMBLY_GRAPH.md).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

Vec3 = tuple[float, float, float]
Quat = tuple[float, float, float, float]

IDENTITY_QUAT: Quat = (1.0, 0.0, 0.0, 0.0)


def quat_normalize(q: Quat) -> Quat:
    n = math.sqrt(sum(c * c for c in q))
    if n == 0.0:
        raise ValueError("zero quaternion")
    return (q[0] / n, q[1] / n, q[2] / n, q[3] / n)


def quat_multiply(a: Quat, b: Quat) -> Quat:
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return quat_normalize((
        aw * bw - ax * bx - ay * by - az * bz,
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
    ))


def quat_conjugate(q: Quat) -> Quat:
    return (q[0], -q[1], -q[2], -q[3])


def quat_rotate(q: Quat, v: Vec3) -> Vec3:
    # v' = q * (0,v) * q~
    w, x, y, z = q
    vx, vy, vz = v
    # t = 2 * cross(q.xyz, v)
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (
        vx + w * tx + (y * tz - z * ty),
        vy + w * ty + (z * tx - x * tz),
        vz + w * tz + (x * ty - y * tx),
    )


def quat_from_axis_angle(axis: Vec3, angle_deg: float) -> Quat:
    n = math.sqrt(sum(c * c for c in axis))
    if n == 0.0:
        raise ValueError("zero axis")
    half = math.radians(angle_deg) / 2.0
    s = math.sin(half) / n
    return quat_normalize((math.cos(half), axis[0] * s, axis[1] * s, axis[2] * s))


def quat_between_vectors(a: Vec3, b: Vec3) -> Quat:
    """Shortest-arc rotation taking direction a to direction b."""
    an = math.sqrt(sum(c * c for c in a))
    bn = math.sqrt(sum(c * c for c in b))
    if an == 0.0 or bn == 0.0:
        raise ValueError("zero vector")
    a = (a[0] / an, a[1] / an, a[2] / an)
    b = (b[0] / bn, b[1] / bn, b[2] / bn)
    dot = a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    if dot > 1.0 - 1e-12:
        return IDENTITY_QUAT
    if dot < -1.0 + 1e-12:
        # opposite: rotate 180° about any axis perpendicular to a
        axis = (1.0, 0.0, 0.0) if abs(a[0]) < 0.9 else (0.0, 1.0, 0.0)
        cx = a[1] * axis[2] - a[2] * axis[1]
        cy = a[2] * axis[0] - a[0] * axis[2]
        cz = a[0] * axis[1] - a[1] * axis[0]
        return quat_normalize((0.0, cx, cy, cz))
    cx = a[1] * b[2] - a[2] * b[1]
    cy = a[2] * b[0] - a[0] * b[2]
    cz = a[0] * b[1] - a[1] * b[0]
    return quat_normalize((1.0 + dot, cx, cy, cz))


@dataclass(frozen=True)
class Pose:
    """Rigid transform: rotate by q, then translate by t. pose.apply(p) = q*p + t."""

    t: Vec3 = (0.0, 0.0, 0.0)
    q: Quat = IDENTITY_QUAT

    def apply(self, p: Vec3) -> Vec3:
        r = quat_rotate(self.q, p)
        return (r[0] + self.t[0], r[1] + self.t[1], r[2] + self.t[2])

    def rotate(self, v: Vec3) -> Vec3:
        return quat_rotate(self.q, v)

    def compose(self, other: Pose) -> Pose:
        """self ∘ other: apply `other` first, then `self`."""
        return Pose(t=self.apply(other.t), q=quat_multiply(self.q, other.q))

    def inverse(self) -> Pose:
        qc = quat_conjugate(self.q)
        ti = quat_rotate(qc, self.t)
        return Pose(t=(-ti[0], -ti[1], -ti[2]), q=qc)

    def almost_equal(self, other: Pose, tol_pos: float = 1e-4, tol_rot: float = 1e-6) -> bool:
        dp = max(abs(a - b) for a, b in zip(self.t, other.t))
        # q and -q are the same rotation
        dq = min(
            max(abs(a - b) for a, b in zip(self.q, other.q)),
            max(abs(a + b) for a, b in zip(self.q, other.q)),
        )
        return dp <= tol_pos and dq <= tol_rot


IDENTITY = Pose()
