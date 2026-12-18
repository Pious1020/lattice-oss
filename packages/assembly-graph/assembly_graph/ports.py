"""Typed part ports, deterministic port mates, and compatibility verification.

Ports are construction witnesses bound to one part artifact. Their incidence is
measured separately from assembly compatibility so a generator declaration can
never certify itself merely by agreeing with another declaration.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from enum import StrEnum
from importlib import import_module
from pathlib import Path
from typing import Literal

from .provenance import EvidenceScope
from .transform import IDENTITY, Pose
from .verdicts import AssemblyVerdict, VerdictStatus

Vec3 = tuple[float, float, float]
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MAX_PART_ARTIFACT_BYTES = 64 * 1024 * 1024


def _finite_positive(value: float, name: str) -> None:
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{name} must be finite and positive")


def _midpoint(a: Vec3, b: Vec3) -> Vec3:
    return tuple((left + right) / 2.0 for left, right in zip(a, b))  # type: ignore[return-value]


def _distance(a: Vec3, b: Vec3) -> float:
    return math.sqrt(sum((left - right) ** 2 for left, right in zip(a, b)))


def _axis_error_deg(a: Vec3, b: Vec3, *, antiparallel: bool = False) -> float:
    dot = min(1.0, max(-1.0, sum(left * right for left, right in zip(a, b))))
    target_dot = -dot if antiparallel else abs(dot)
    return math.degrees(math.acos(min(1.0, max(-1.0, target_dot))))


class PortKind(StrEnum):
    CYLINDRICAL_FIT = "cylindrical_fit"
    PLANAR_FACE = "planar_face"
    BOLT_CIRCLE = "bolt_circle"
    SPLINE = "spline"
    GEAR_MESH = "gear_mesh"


@dataclass(frozen=True, slots=True)
class CylindricalFitSpec:
    diameter_mm: float
    engagement_length_mm: float
    role: Literal["shaft", "bore"]

    def __post_init__(self) -> None:
        _finite_positive(self.diameter_mm, "cylindrical-fit diameter")
        _finite_positive(self.engagement_length_mm, "cylindrical-fit engagement length")
        if self.role not in {"shaft", "bore"}:
            raise ValueError("cylindrical-fit role must be shaft or bore")


@dataclass(frozen=True, slots=True)
class PlanarFaceSpec:
    witness_radius_mm: float

    def __post_init__(self) -> None:
        _finite_positive(self.witness_radius_mm, "planar-face witness radius")


@dataclass(frozen=True, slots=True)
class BoltCircleSpec:
    count: int
    hole_diameter_mm: float
    pcd_mm: float
    engagement_length_mm: float

    def __post_init__(self) -> None:
        if isinstance(self.count, bool) or self.count < 2:
            raise ValueError("bolt-circle count must be at least two")
        _finite_positive(self.hole_diameter_mm, "bolt-circle hole diameter")
        _finite_positive(self.pcd_mm, "bolt-circle PCD")
        _finite_positive(self.engagement_length_mm, "bolt-circle engagement length")


@dataclass(frozen=True, slots=True)
class SplineSpec:
    tooth_count: int
    module_mm: float
    pressure_angle_deg: float
    engagement_length_mm: float
    role: Literal["internal", "external"]

    def __post_init__(self) -> None:
        if isinstance(self.tooth_count, bool) or self.tooth_count < 3:
            raise ValueError("spline tooth count must be at least three")
        _finite_positive(self.module_mm, "spline module")
        _finite_positive(self.pressure_angle_deg, "spline pressure angle")
        _finite_positive(self.engagement_length_mm, "spline engagement length")
        if self.role not in {"internal", "external"}:
            raise ValueError("spline role must be internal or external")


@dataclass(frozen=True, slots=True)
class GearMeshSpec:
    tooth_count: int
    module_mm: float
    pressure_angle_deg: float
    helix_angle_deg: float
    hand: Literal["left", "right"]
    role: Literal["external", "internal"]
    face_width_mm: float

    def __post_init__(self) -> None:
        if isinstance(self.tooth_count, bool) or self.tooth_count < 3:
            raise ValueError("gear tooth count must be at least three")
        _finite_positive(self.module_mm, "gear module")
        _finite_positive(self.pressure_angle_deg, "gear pressure angle")
        _finite_positive(abs(self.helix_angle_deg), "gear helix angle")
        _finite_positive(self.face_width_mm, "gear face width")
        if self.hand not in {"left", "right"}:
            raise ValueError("gear hand must be left or right")
        if self.role not in {"external", "internal"}:
            raise ValueError("gear role must be external or internal")

    @property
    def pitch_diameter_mm(self) -> float:
        return self.tooth_count * self.module_mm


PortSpec = CylindricalFitSpec | PlanarFaceSpec | BoltCircleSpec | SplineSpec | GearMeshSpec
_SPEC_KINDS: dict[type[PortSpec], PortKind] = {
    CylindricalFitSpec: PortKind.CYLINDRICAL_FIT,
    PlanarFaceSpec: PortKind.PLANAR_FACE,
    BoltCircleSpec: PortKind.BOLT_CIRCLE,
    SplineSpec: PortKind.SPLINE,
    GearMeshSpec: PortKind.GEAR_MESH,
}


@dataclass(frozen=True, slots=True)
class AssemblyPart:
    id: str
    artifact_sha256: str
    body_id: str | None = None
    artifact_path: str | None = None

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError("assembly part id must not be empty")
        if not _SHA256.fullmatch(self.artifact_sha256):
            raise ValueError("assembly part artifact_sha256 must be lowercase hexadecimal")
        if self.artifact_path is not None and not self.artifact_path:
            raise ValueError("assembly part artifact_path must not be empty")


@dataclass(frozen=True, slots=True)
class Port:
    id: str
    component_id: str
    spec: PortSpec
    pose: Pose = IDENTITY
    witness_id: str | None = None

    def __post_init__(self) -> None:
        if not self.id or not self.component_id:
            raise ValueError("port id and component id must not be empty")
        if self.witness_id is None:
            object.__setattr__(self, "witness_id", f"witness-{self.id}")

    @property
    def kind(self) -> PortKind:
        return _SPEC_KINDS[type(self.spec)]


def port_contract_sha256(port: Port) -> str:
    """Bind incidence to the exact witness, spec, and local placement checked."""

    payload = {
        "component_id": port.component_id,
        "id": port.id,
        "kind": port.kind.value,
        "pose": {"q": list(port.pose.q), "t": list(port.pose.t)},
        "spec": asdict(port.spec),
        "witness_id": port.witness_id,
    }
    encoded = json.dumps(
        payload,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class PortIncidenceEvidence:
    """Verifier-authored evidence binding one port witness to its own solid."""

    port_id: str
    component_id: str
    artifact_sha256: str
    port_contract_sha256: str
    status: VerdictStatus | str
    reason: str
    maximum_deviation_mm: float | None = None
    witness_location_mm: Vec3 | None = None
    method_class: str = "certified_by_replay_and_incidence"

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", VerdictStatus(self.status))
        if not self.port_id or not self.component_id or not self.reason:
            raise ValueError("port incidence evidence fields must not be empty")
        if not _SHA256.fullmatch(self.artifact_sha256):
            raise ValueError("incidence artifact_sha256 must be lowercase hexadecimal")
        if not _SHA256.fullmatch(self.port_contract_sha256):
            raise ValueError("incidence port_contract_sha256 must be lowercase hexadecimal")
        if self.maximum_deviation_mm is not None and (
            not math.isfinite(self.maximum_deviation_mm) or self.maximum_deviation_mm < 0.0
        ):
            raise ValueError("incidence deviation must be finite and non-negative")


class PortMateKind(StrEnum):
    COINCIDENT = "coincident"
    CONCENTRIC = "concentric"
    PLANAR = "planar"
    BOLT_CIRCLE = "bolt_circle"
    SPLINE = "spline"
    GEAR_MESH = "gear_mesh"


@dataclass(frozen=True, slots=True)
class PortMate:
    id: str
    a_port: str
    b_port: str
    kind: PortMateKind | str
    places_component: bool = True
    center_distance_mm: float | None = None
    azimuth_deg: float = 0.0
    axial_offset_mm: float = 0.0
    clocking_deg: float = 0.0

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", PortMateKind(self.kind))
        if not self.id or not self.a_port or not self.b_port:
            raise ValueError("port mate id and endpoints must not be empty")
        if self.a_port == self.b_port:
            raise ValueError("a port cannot mate to itself")
        for value in (self.azimuth_deg, self.axial_offset_mm, self.clocking_deg):
            if not math.isfinite(value):
                raise ValueError("port mate placement values must be finite")
        if self.center_distance_mm is not None:
            _finite_positive(self.center_distance_mm, "mate center distance")
        if self.kind is PortMateKind.GEAR_MESH and self.center_distance_mm is None:
            raise ValueError("gear mesh placement requires an explicit center distance")


@dataclass(frozen=True, slots=True)
class PortCompatibilityPolicy:
    dimensional_tolerance_mm: float = 0.01
    angular_tolerance_deg: float = 0.01

    def __post_init__(self) -> None:
        if self.dimensional_tolerance_mm < 0.0 or self.angular_tolerance_deg < 0.0:
            raise ValueError("port compatibility tolerances must be non-negative")


def port_pose_in_world(port: Port, component_pose: Pose) -> Pose:
    return component_pose.compose(port.pose)


def _placement_relation(mate: PortMate) -> Pose:
    angle = math.radians(mate.azimuth_deg)
    radial = mate.center_distance_mm or 0.0
    translation = (
        radial * math.cos(angle),
        radial * math.sin(angle),
        mate.axial_offset_mm,
    )
    if mate.kind is PortMateKind.PLANAR:
        rotation = Pose(q=(0.0, 1.0, 0.0, 0.0))
    else:
        rotation = IDENTITY
    if mate.clocking_deg:
        from .transform import quat_from_axis_angle

        rotation = Pose(q=quat_from_axis_angle((0.0, 0.0, 1.0), mate.clocking_deg)).compose(
            rotation
        )
    return Pose(t=translation).compose(rotation)


def solve_port_assembly(
    parts: Sequence[AssemblyPart],
    ports: Sequence[Port],
    mates: Sequence[PortMate],
    root_component: str,
    root_pose: Pose = IDENTITY,
) -> Mapping[str, Pose]:
    """Pose a mate tree deterministically; check-only mates never place bodies."""

    part_ids = {part.id for part in parts}
    if len(part_ids) != len(parts):
        raise ValueError("assembly part ids must be unique")
    if root_component not in part_ids:
        raise KeyError(f"unknown root component {root_component!r}")
    by_port = {port.id: port for port in ports}
    if len(by_port) != len(ports):
        raise ValueError("assembly port ids must be unique")
    for port in ports:
        if port.component_id not in part_ids:
            raise KeyError(f"{port.id}: unknown component {port.component_id!r}")
    placement_mates = sorted(
        (mate for mate in mates if mate.places_component), key=lambda item: item.id
    )
    poses: dict[str, Pose] = {root_component: root_pose}
    pending = list(placement_mates)
    while pending:
        progressed = False
        for mate in pending[:]:
            try:
                port_a = by_port[mate.a_port]
                port_b = by_port[mate.b_port]
            except KeyError as exc:
                raise KeyError(f"{mate.id}: unknown port {exc.args[0]!r}") from exc
            if port_a.component_id not in poses:
                continue
            if port_b.component_id in poses:
                raise ValueError(
                    f"{mate.id}: component {port_b.component_id} already placed; "
                    "additional mates must set places_component=False"
                )
            world_a = port_pose_in_world(port_a, poses[port_a.component_id])
            world_b = world_a.compose(_placement_relation(mate))
            poses[port_b.component_id] = world_b.compose(port_b.pose.inverse())
            pending.remove(mate)
            progressed = True
        if not progressed:
            unresolved = sorted(by_port[item.b_port].component_id for item in pending)
            raise ValueError(f"unplaceable components (no mate chain to root): {unresolved}")
    missing = sorted(part_ids - set(poses))
    if missing:
        raise ValueError(f"assembly contains unplaced components: {missing}")
    return dict(sorted(poses.items()))


def _artifact_digest(path: Path) -> str:
    before = path.lstat()
    if (
        not stat.S_ISREG(before.st_mode)
        or path.is_symlink()
        or not 0 < before.st_size <= _MAX_PART_ARTIFACT_BYTES
    ):
        raise ValueError("part artifact must be a bounded regular file")
    payload = path.read_bytes()
    after = path.lstat()
    identity = (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
    if identity != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
        raise ValueError("part artifact changed while it was read")
    return hashlib.sha256(payload).hexdigest()


def _artifact_problem(part: AssemblyPart) -> str | None:
    if part.artifact_path is None:
        return f"component {part.id} has no imported part artifact"
    raw_path = Path(part.artifact_path)
    if not raw_path.is_absolute():
        return f"component {part.id} artifact path is not absolute"
    try:
        path = raw_path.resolve(strict=True)
        if path != raw_path:
            return f"component {part.id} artifact path traverses a symlink"
        if _artifact_digest(path) != part.artifact_sha256:
            return f"component {part.id} artifact hash does not match its imported file"
        cq = import_module("cadquery")
        imported = cq.importers.importStep(str(path))
        solids = imported.solids().vals()
        if not solids or any(not solid.isValid() for solid in solids):
            return f"component {part.id} artifact did not import as valid solid geometry"
        if _artifact_digest(path) != part.artifact_sha256:
            return f"component {part.id} artifact changed while it was imported"
    except (ImportError, OSError, RuntimeError, ValueError):
        return f"component {part.id} artifact could not be independently imported"
    return None


def _incidence_problem(
    port: Port,
    part: AssemblyPart,
    evidence: PortIncidenceEvidence | None,
) -> str | None:
    artifact_problem = _artifact_problem(part)
    if artifact_problem is not None:
        return artifact_problem
    if evidence is None:
        return f"port {port.id} incidence was not attempted"
    if evidence.port_id != port.id or evidence.component_id != port.component_id:
        return f"port {port.id} incidence evidence names another port or component"
    if evidence.artifact_sha256 != part.artifact_sha256:
        return f"port {port.id} incidence evidence is not bound to its part artifact"
    if evidence.port_contract_sha256 != port_contract_sha256(port):
        return f"port {port.id} incidence evidence is stale for its witness, spec, or pose"
    status = VerdictStatus(evidence.status)
    if status is not VerdictStatus.VERIFIED_CORRECT:
        return f"port {port.id} incidence is {status.value}: {evidence.reason}"
    return None


def _gear_compatibility(
    a: GearMeshSpec,
    b: GearMeshSpec,
    actual_distance: float,
    policy: PortCompatibilityPolicy,
) -> tuple[list[str], Mapping[str, object]]:
    problems: list[str] = []
    if abs(a.module_mm - b.module_mm) > policy.dimensional_tolerance_mm:
        problems.append(f"modules differ ({a.module_mm:g} vs {b.module_mm:g} mm)")
    if abs(a.pressure_angle_deg - b.pressure_angle_deg) > policy.angular_tolerance_deg:
        problems.append(
            f"pressure angles differ ({a.pressure_angle_deg:g} vs {b.pressure_angle_deg:g} deg)"
        )
    if abs(abs(a.helix_angle_deg) - abs(b.helix_angle_deg)) > policy.angular_tolerance_deg:
        problems.append(
            f"absolute helix angles differ ({abs(a.helix_angle_deg):g} vs "
            f"{abs(b.helix_angle_deg):g} deg)"
        )
    internal_count = int(a.role == "internal") + int(b.role == "internal")
    if internal_count > 1:
        problems.append("two internal gears cannot form this mesh")
    expected_same_hand = internal_count == 1
    hands_compatible = (a.hand == b.hand) if expected_same_hand else (a.hand != b.hand)
    if not hands_compatible:
        relationship = "same" if expected_same_hand else "opposite"
        problems.append(
            f"incompatible gear hands ({a.hand}/{b.hand}; {relationship} hands required)"
        )
    if internal_count == 1:
        expected_distance = abs(a.pitch_diameter_mm - b.pitch_diameter_mm) / 2.0
    else:
        expected_distance = (a.pitch_diameter_mm + b.pitch_diameter_mm) / 2.0
    if abs(actual_distance - expected_distance) > policy.dimensional_tolerance_mm:
        problems.append(
            f"center distance {actual_distance:.6g} mm, expected {expected_distance:.6g} mm"
        )
    return problems, {
        "actual_center_distance_mm": actual_distance,
        "expected_center_distance_mm": expected_distance,
        "module_pair_mm": [a.module_mm, b.module_mm],
        "pressure_angle_pair_deg": [a.pressure_angle_deg, b.pressure_angle_deg],
        "hand_pair": [a.hand, b.hand],
        "mesh_type": "internal" if internal_count == 1 else "external",
    }


def verify_port_mate(
    mate: PortMate,
    ports: Mapping[str, Port],
    parts: Mapping[str, AssemblyPart],
    poses: Mapping[str, Pose],
    incidence: Mapping[str, PortIncidenceEvidence],
    policy: PortCompatibilityPolicy = PortCompatibilityPolicy(),
) -> AssemblyVerdict:
    port_a = ports[mate.a_port]
    port_b = ports[mate.b_port]
    part_a = parts[port_a.component_id]
    part_b = parts[port_b.component_id]
    world_a = port_pose_in_world(port_a, poses[port_a.component_id])
    world_b = port_pose_in_world(port_b, poses[port_b.component_id])
    axis_a = world_a.rotate((0.0, 0.0, 1.0))
    axis_b = world_b.rotate((0.0, 0.0, 1.0))
    location = _midpoint(world_a.t, world_b.t)
    pair = (port_a.component_id, port_b.component_id)
    incidence_problems = [
        problem
        for problem in (
            _incidence_problem(port_a, part_a, incidence.get(port_a.id)),
            _incidence_problem(port_b, part_b, incidence.get(port_b.id)),
        )
        if problem is not None
    ]
    if incidence_problems:
        return AssemblyVerdict(
            check_id=f"port-compatibility:{mate.id}",
            category="port_compatibility",
            status=VerdictStatus.NOT_VERIFIABLE,
            reason="; ".join(incidence_problems),
            pair=pair,
            location_mm=location,
            observed={"ports": [port_a.id, port_b.id]},
            method_class="certified_by_replay_and_incidence",
            evidence_scope=EvidenceScope.ARTIFACT_CERTIFIED_DECLARATION,
        )

    problems: list[str] = []
    observed: Mapping[str, object] = {"ports": [port_a.id, port_b.id]}
    if mate.kind is PortMateKind.GEAR_MESH:
        if not isinstance(port_a.spec, GearMeshSpec) or not isinstance(port_b.spec, GearMeshSpec):
            problems.append("gear_mesh mate requires two gear-mesh ports")
        else:
            problems, observed = _gear_compatibility(
                port_a.spec, port_b.spec, _distance(world_a.t, world_b.t), policy
            )
    elif mate.kind is PortMateKind.BOLT_CIRCLE:
        if not isinstance(port_a.spec, BoltCircleSpec) or not isinstance(
            port_b.spec, BoltCircleSpec
        ):
            problems.append("bolt_circle mate requires two bolt-circle ports")
        else:
            if port_a.spec.count != port_b.spec.count:
                problems.append(f"bolt counts differ ({port_a.spec.count} vs {port_b.spec.count})")
            if abs(port_a.spec.pcd_mm - port_b.spec.pcd_mm) > policy.dimensional_tolerance_mm:
                problems.append(
                    f"PCDs differ ({port_a.spec.pcd_mm:g} vs {port_b.spec.pcd_mm:g} mm)"
                )
            if (
                abs(port_a.spec.hole_diameter_mm - port_b.spec.hole_diameter_mm)
                > policy.dimensional_tolerance_mm
            ):
                problems.append(
                    f"bolt-hole diameters differ ({port_a.spec.hole_diameter_mm:g} vs "
                    f"{port_b.spec.hole_diameter_mm:g} mm)"
                )
            observed = {
                "count_pair": [port_a.spec.count, port_b.spec.count],
                "pcd_pair_mm": [port_a.spec.pcd_mm, port_b.spec.pcd_mm],
                "hole_diameter_pair_mm": [
                    port_a.spec.hole_diameter_mm,
                    port_b.spec.hole_diameter_mm,
                ],
            }
    elif mate.kind is PortMateKind.SPLINE:
        if not isinstance(port_a.spec, SplineSpec) or not isinstance(port_b.spec, SplineSpec):
            problems.append("spline mate requires two spline ports")
        else:
            if port_a.spec.role == port_b.spec.role:
                problems.append("spline requires one internal and one external port")
            if port_a.spec.tooth_count != port_b.spec.tooth_count:
                problems.append("spline tooth counts differ")
            if abs(port_a.spec.module_mm - port_b.spec.module_mm) > policy.dimensional_tolerance_mm:
                problems.append("spline modules differ")
            observed = {
                "tooth_count_pair": [port_a.spec.tooth_count, port_b.spec.tooth_count],
                "module_pair_mm": [port_a.spec.module_mm, port_b.spec.module_mm],
                "role_pair": [port_a.spec.role, port_b.spec.role],
            }
    elif mate.kind is PortMateKind.CONCENTRIC:
        if not isinstance(port_a.spec, CylindricalFitSpec) or not isinstance(
            port_b.spec, CylindricalFitSpec
        ):
            problems.append("concentric mate requires two cylindrical-fit ports")
        else:
            if port_a.spec.role == port_b.spec.role:
                problems.append("cylindrical fit requires one shaft and one bore")
            if (
                abs(port_a.spec.diameter_mm - port_b.spec.diameter_mm)
                > policy.dimensional_tolerance_mm
            ):
                problems.append(
                    f"fit diameters differ ({port_a.spec.diameter_mm:g} vs "
                    f"{port_b.spec.diameter_mm:g} mm)"
                )
            observed = {
                "diameter_pair_mm": [port_a.spec.diameter_mm, port_b.spec.diameter_mm],
                "axis_separation_mm": _distance(world_a.t, world_b.t),
            }
    elif mate.kind is PortMateKind.PLANAR:
        if not isinstance(port_a.spec, PlanarFaceSpec) or not isinstance(
            port_b.spec, PlanarFaceSpec
        ):
            problems.append("planar mate requires two planar-face ports")
    elif port_a.kind != port_b.kind:
        problems.append(f"port kinds differ ({port_a.kind.value} vs {port_b.kind.value})")

    axis_error = _axis_error_deg(
        axis_a,
        axis_b,
        antiparallel=mate.kind is PortMateKind.PLANAR,
    )
    if axis_error > policy.angular_tolerance_deg:
        relationship = "opposed" if mate.kind is PortMateKind.PLANAR else "parallel"
        problems.append(f"posed port axes are not {relationship} ({axis_error:.6g} deg error)")
    origin_separation = _distance(world_a.t, world_b.t)
    if (
        mate.kind
        in {
            PortMateKind.COINCIDENT,
            PortMateKind.CONCENTRIC,
            PortMateKind.PLANAR,
            PortMateKind.BOLT_CIRCLE,
            PortMateKind.SPLINE,
        }
        and origin_separation > policy.dimensional_tolerance_mm
    ):
        problems.append(f"posed port origins differ by {origin_separation:.6g} mm")

    status = VerdictStatus.VERIFIED_WRONG if problems else VerdictStatus.VERIFIED_CORRECT
    reason = "; ".join(problems) if problems else "typed ports are compatible in the posed assembly"
    return AssemblyVerdict(
        check_id=f"port-compatibility:{mate.id}",
        category="port_compatibility",
        status=status,
        reason=reason,
        pair=pair,
        location_mm=location,
        observed=observed,
        method_class="certified_by_replay_and_incidence",
        evidence_scope=EvidenceScope.ARTIFACT_CERTIFIED_DECLARATION,
    )


def verify_all_port_mates(
    mates: Sequence[PortMate],
    ports: Sequence[Port],
    parts: Sequence[AssemblyPart],
    poses: Mapping[str, Pose],
    incidence: Sequence[PortIncidenceEvidence],
    policy: PortCompatibilityPolicy = PortCompatibilityPolicy(),
) -> tuple[AssemblyVerdict, ...]:
    by_port = {port.id: port for port in ports}
    by_part = {part.id: part for part in parts}
    by_evidence = {item.port_id: item for item in incidence}
    if len(by_port) != len(ports):
        raise ValueError("assembly verification port ids must be unique")
    if len(by_part) != len(parts):
        raise ValueError("assembly verification part ids must be unique")
    if len(by_evidence) != len(incidence):
        raise ValueError("assembly verification incidence port ids must be unique")
    mate_ids = [mate.id for mate in mates]
    if len(mate_ids) != len(set(mate_ids)):
        raise ValueError("assembly verification mate ids must be unique")
    return tuple(
        verify_port_mate(mate, by_port, by_part, poses, by_evidence, policy)
        for mate in sorted(mates, key=lambda item: item.id)
    )


__all__ = [
    "AssemblyPart",
    "BoltCircleSpec",
    "CylindricalFitSpec",
    "GearMeshSpec",
    "PlanarFaceSpec",
    "Port",
    "PortCompatibilityPolicy",
    "PortIncidenceEvidence",
    "PortKind",
    "PortMate",
    "PortMateKind",
    "SplineSpec",
    "port_contract_sha256",
    "port_pose_in_world",
    "solve_port_assembly",
    "verify_all_port_mates",
    "verify_port_mate",
]
