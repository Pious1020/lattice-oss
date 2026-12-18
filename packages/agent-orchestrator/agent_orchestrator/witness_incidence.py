"""Verifier-owned validation and incidence checks for construction witnesses.

A witness is a locator, never a result.  This module deliberately accepts the
brief-derived expectation separately from the generator-authored witness and
keeps all sampling density and sufficiency tolerances verifier-owned.

The sufficiency arguments implemented here are:

* ``swept_centerline``: length and topology are read from the curve only after
  normal sections prove that every sampled curve point is strictly in the void,
  is the centre of a circular passage at the brief-derived bore, and the local
  boundary is two-sided incident to that passage.  A curve merely drawn through
  or beside a passage therefore cannot certify its own length.  Sampling is
  adequate only when inferred local chord sag is below the incidence tolerance;
  verifier probes are then added adaptively so spacing is at most one quarter of
  the brief-derived bore.  Excessive sag or an unbounded probe count is
  ``could_not_verify``, not a defect finding.
* ``analytic_gear_flank_pitch_cylinder``: module, pressure angle, helix angle,
  and hand are accepted only after a verifier-generated, bounded involute flank
  patch is incident in both directions: master samples reach the boundary and
  every boundary sample in the patch envelope reaches the master.  A helix that
  happens to touch a non-involute flank fails the reverse direction.  The
  verifier evaluates true analytic midpoints between grid samples and requires
  their sag from the sample chords to be below boundary tolerance; a coarser grid
  is insufficient evidence and returns ``could_not_verify``.
* ``spiral_centerline_throat_section``: wrap radius is read from the curve only
  after opposed material-boundary probes prove that the curve is the medial path
  of the actual void along its full sampled length.  Throat area and cutwater
  clearance are measured from boundary-ray intersections in witness-located
  sections; no declared area or clearance exists in the witness contract.  The
  brief-derived impeller envelope is treated as a probe cylinder and certified
  only when radial boundary probes establish its full containment.  A spiral
  needs at least three points and inferred local chord sag below the monotonicity
  tolerance.  Throat area is measured at two ray densities and must
  converge within its area tolerance.  Either sampling failure is
  ``could_not_verify`` rather than ``verified_wrong``.

The strict ``lattice.construction-witness/1`` envelope contains
``artifact_sha256``, ``construction_record_sha256``, and ``witnesses``.  Every
position and curve point uses millimetres.  Gear radii and face width use
millimetres; pressure angle, helix angle, and tooth phase use degrees; direction
vectors are unitless and normalized by the verifier.  The three witness payloads
are defined by the matching dataclasses below.  Result fields, claim IDs,
expected dimensions, tolerances, and sufficiency-rule names are intentionally
not legal witness fields.

Replay admissibility is an input rather than being reimplemented here.  This
lets Stage 0 bind the construction record without coupling its replay paths to
these verifier-owned sufficiency rules.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast


WITNESS_CONTRACT_VERSION = "lattice.construction-witness/1"
MEASURED_METHOD_CLASS = "measured_from_solid"
CERTIFIED_METHOD_CLASS = "certified_by_replay_and_incidence"
METHOD_CLASS = CERTIFIED_METHOD_CLASS
_MAX_WITNESSES = 128
_MAX_CURVE_POINTS = 512
_MAX_COORDINATE_MM = 1.0e7
_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")

Vec3 = tuple[float, float, float]
VerdictStatus = Literal[
    "verified_correct",
    "verified_wrong",
    "not_attempted",
    "not_verifiable",
]


class WitnessContractError(ValueError):
    """A construction witness is malformed or not bound to the artifact."""


@dataclass(frozen=True, slots=True)
class Polyline:
    points_mm: tuple[Vec3, ...]

    @property
    def length_mm(self) -> float:
        return sum(
            _distance(first, second) for first, second in zip(self.points_mm, self.points_mm[1:])
        )


@dataclass(frozen=True, slots=True)
class SweptCenterlineWitness:
    witness_id: str
    curve: Polyline
    merge_point_mm: Vec3
    premerge_end_fraction: float


@dataclass(frozen=True, slots=True)
class AnalyticGearFlankWitness:
    witness_id: str
    origin_mm: Vec3
    axis: Vec3
    radial_reference: Vec3
    pitch_radius_mm: float
    normal_pressure_angle_deg: float
    helix_angle_deg: float
    hand: Literal["left", "right"]
    flank: Literal["drive", "coast"]
    tooth_phase_deg: float
    face_width_mm: float
    roll_range: tuple[float, float]


@dataclass(frozen=True, slots=True)
class ThroatSection:
    origin_mm: Vec3
    normal: Vec3
    radial_reference: Vec3


@dataclass(frozen=True, slots=True)
class SpiralCenterlineWitness:
    witness_id: str
    curve: Polyline
    axis_origin_mm: Vec3
    axis: Vec3
    passage_height_direction: Vec3
    throat: ThroatSection
    cutwater_direction: Vec3


Witness = SweptCenterlineWitness | AnalyticGearFlankWitness | SpiralCenterlineWitness


@dataclass(frozen=True, slots=True)
class WitnessManifest:
    artifact_sha256: str
    construction_record_sha256: str
    witnesses: tuple[Witness, ...]
    canonical_sha256: str


@dataclass(frozen=True, slots=True)
class IncidencePolicy:
    """Verifier-owned rules.  These values are intentionally absent from manifests."""

    boundary_tolerance_mm: float = 0.15
    centre_tolerance_mm: float = 0.15
    path_sample_count: int = 17
    maximum_path_sample_count: int = 1_024
    maximum_path_probe_spacing_to_bore_ratio: float = 0.25
    section_ray_count: int = 16
    gear_roll_sample_count: int = 17
    gear_axial_sample_count: int = 9
    gear_patch_band_mm: float = 1.0
    minimum_gear_roll_span: float = 0.30
    minimum_gear_axial_span_mm: float = 2.0
    throat_ray_count: int = 48

    def __post_init__(self) -> None:
        if (
            self.boundary_tolerance_mm <= 0.0
            or self.centre_tolerance_mm <= 0.0
            or self.path_sample_count < 3
            or self.maximum_path_sample_count < self.path_sample_count
            or not 0.0 < self.maximum_path_probe_spacing_to_bore_ratio <= 1.0
            or self.section_ray_count < 8
            or self.gear_roll_sample_count < 3
            or self.gear_axial_sample_count < 3
            or self.gear_patch_band_mm <= 0.0
            or self.minimum_gear_roll_span <= 0.0
            or self.minimum_gear_axial_span_mm <= 0.0
            or self.throat_ray_count < 16
        ):
            raise ValueError("incidence sufficiency rules are outside their safe bounds")


WitnessClaimKind = Literal[
    "swept_centerline",
    "runner_topology",
    "analytic_gear_flank_pitch_cylinder",
    "spiral_centerline_throat_section",
]


@dataclass(frozen=True, slots=True)
class WitnessClaim:
    """Verifier-authored claim binding; this never appears in generator output."""

    claim_id: str
    kind: WitnessClaimKind
    witness_ids: tuple[str, ...]
    expected: Mapping[str, Any]

    def __post_init__(self) -> None:
        if _ID.fullmatch(self.claim_id) is None:
            raise ValueError("witness claim identifier is invalid")
        if not self.witness_ids or any(_ID.fullmatch(item) is None for item in self.witness_ids):
            raise ValueError("witness claim references invalid witness identifiers")
        if self.kind != "runner_topology" and len(self.witness_ids) != 1:
            raise ValueError("non-topology witness claims require exactly one witness")


@dataclass(frozen=True, slots=True)
class IncidenceCheck:
    check_id: str
    status: VerdictStatus
    reason: str
    observed: Mapping[str, Any]
    method_class: str = METHOD_CLASS

    @property
    def claim_verdict(self) -> str:
        return "could_not_verify" if self.status == "not_verifiable" else self.status

    def to_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "claim_verdict": self.claim_verdict,
            "status": self.status,
            "reason": self.reason,
            "observed": dict(self.observed),
            "method_class": self.method_class,
        }


class BoundaryOracle(Protocol):
    """Read-only geometric queries against the independently imported solid."""

    def is_material(self, point_mm: Vec3) -> bool: ...

    def ray_boundary_distance_mm(
        self,
        origin_mm: Vec3,
        direction: Vec3,
        maximum_distance_mm: float,
    ) -> float | None: ...

    def distance_to_boundary_mm(self, point_mm: Vec3) -> float: ...

    def boundary_points_near(
        self,
        points_mm: Sequence[Vec3],
        radius_mm: float,
    ) -> Sequence[Vec3]: ...


@dataclass(frozen=True, slots=True)
class TriangleBoundaryOracle:
    """Bounded triangle-mesh implementation suitable for STEP tessellations."""

    vertices_mm: tuple[Vec3, ...]
    triangles: tuple[tuple[int, int, int], ...]

    def __post_init__(self) -> None:
        if not self.vertices_mm or not self.triangles:
            raise ValueError("triangle boundary cannot be empty")
        if len(self.vertices_mm) > 1_000_000 or len(self.triangles) > 2_000_000:
            raise ValueError("triangle boundary exceeds its resource bound")
        for triangle in self.triangles:
            if (
                len(set(triangle)) != 3
                or min(triangle) < 0
                or max(triangle) >= len(self.vertices_mm)
            ):
                raise ValueError("triangle boundary contains invalid indices")

    @classmethod
    def from_cadquery_shape(
        cls,
        shape: object,
        *,
        linear_tolerance_mm: float = 0.08,
        angular_tolerance: float = 0.15,
    ) -> TriangleBoundaryOracle:
        """Tessellate a CadQuery Shape, including production Compound values."""

        value_getter = getattr(shape, "val", None)
        candidate = value_getter() if callable(value_getter) else shape
        tessellate = getattr(candidate, "tessellate", None)
        if not callable(tessellate):
            raise TypeError("shape does not provide CadQuery tessellation")
        raw_vertices, raw_triangles = cast(
            tuple[Sequence[object], Sequence[Sequence[int]]],
            tessellate(linear_tolerance_mm, angular_tolerance),
        )
        vertices = tuple(_cadquery_vector(item) for item in raw_vertices)
        triangles = tuple(tuple(int(index) for index in item) for item in raw_triangles)
        return cls(vertices, triangles)  # type: ignore[arg-type]

    def is_material(self, point_mm: Vec3) -> bool:
        if self.distance_to_boundary_mm(point_mm) <= 1.0e-7:
            return True
        # A skew ray avoids the common vertex/edge degeneracy of axis-aligned rays.
        direction = _unit((1.0, 0.3713906763541037, 0.182736451928))
        intersections = []
        for triangle in self.triangles:
            distance = _ray_triangle_distance(
                point_mm,
                direction,
                *(self.vertices_mm[index] for index in triangle),
            )
            if distance is not None and distance > 1.0e-8:
                intersections.append(distance)
        intersections.sort()
        unique = []
        for distance in intersections:
            if not unique or abs(distance - unique[-1]) > 1.0e-7:
                unique.append(distance)
        return len(unique) % 2 == 1

    def ray_boundary_distance_mm(
        self,
        origin_mm: Vec3,
        direction: Vec3,
        maximum_distance_mm: float,
    ) -> float | None:
        unit = _unit(direction)
        nearest = math.inf
        for triangle in self.triangles:
            distance = _ray_triangle_distance(
                origin_mm,
                unit,
                *(self.vertices_mm[index] for index in triangle),
            )
            if distance is not None and 1.0e-8 < distance <= maximum_distance_mm:
                nearest = min(nearest, distance)
        return None if not math.isfinite(nearest) else nearest

    def distance_to_boundary_mm(self, point_mm: Vec3) -> float:
        return min(
            _point_triangle_distance(
                point_mm,
                *(self.vertices_mm[index] for index in triangle),
            )
            for triangle in self.triangles
        )

    def boundary_points_near(
        self,
        points_mm: Sequence[Vec3],
        radius_mm: float,
    ) -> Sequence[Vec3]:
        radius_squared = radius_mm * radius_mm
        samples: list[Vec3] = []
        for triangle in self.triangles:
            vertices = tuple(self.vertices_mm[index] for index in triangle)
            centroid = _scale(_add(_add(vertices[0], vertices[1]), vertices[2]), 1.0 / 3.0)
            for sample in (*vertices, centroid):
                if any(_distance_squared(sample, point) <= radius_squared for point in points_mm):
                    samples.append(sample)
            # Long ruled faces often have vertices only at their ends.  Add the
            # geometric projection of each probe so reverse incidence does not
            # depend on incidental tessellation vertex placement.
            for point in points_mm:
                closest = _closest_point_on_triangle(point, *vertices)
                if _distance_squared(closest, point) <= radius_squared:
                    samples.append(closest)
        return tuple(_deduplicate_points(samples, tolerance_mm=1.0e-7))


def validate_witness_manifest(
    raw: object,
    *,
    expected_artifact_sha256: str,
    expected_construction_record_sha256: str,
) -> WitnessManifest:
    """Validate strict, doubly hash-bound, locator-only witness data."""

    if not isinstance(raw, Mapping) or set(raw) != {
        "contract_version",
        "artifact_sha256",
        "construction_record_sha256",
        "witnesses",
    }:
        raise WitnessContractError("witness manifest fields do not match its contract")
    if raw.get("contract_version") != WITNESS_CONTRACT_VERSION:
        raise WitnessContractError("witness manifest contract is unsupported")
    artifact_sha256 = raw.get("artifact_sha256")
    if (
        not isinstance(artifact_sha256, str)
        or _SHA256.fullmatch(artifact_sha256) is None
        or artifact_sha256 != expected_artifact_sha256
    ):
        raise WitnessContractError("witness manifest is not bound to the STEP artifact")
    construction_record_sha256 = raw.get("construction_record_sha256")
    if (
        not isinstance(construction_record_sha256, str)
        or _SHA256.fullmatch(construction_record_sha256) is None
        or construction_record_sha256 != expected_construction_record_sha256
    ):
        raise WitnessContractError("witness manifest is not bound to the construction record")
    raw_witnesses = raw.get("witnesses")
    if (
        not isinstance(raw_witnesses, Sequence)
        or isinstance(raw_witnesses, (str, bytes, bytearray))
        or not 1 <= len(raw_witnesses) <= _MAX_WITNESSES
    ):
        raise WitnessContractError("witness manifest has an invalid witness collection")
    witnesses = tuple(_parse_witness(item) for item in raw_witnesses)
    ids = [item.witness_id for item in witnesses]
    if len(set(ids)) != len(ids):
        raise WitnessContractError("witness identifiers must be unique")
    canonical = _canonical_manifest_bytes(raw)
    return WitnessManifest(
        artifact_sha256=artifact_sha256,
        construction_record_sha256=construction_record_sha256,
        witnesses=witnesses,
        canonical_sha256=hashlib.sha256(canonical).hexdigest(),
    )


def witness_manifest_bytes(
    raw: object,
    *,
    expected_artifact_sha256: str,
    expected_construction_record_sha256: str,
) -> bytes:
    """Return the exact canonical payload to hash and publish as the artifact."""

    validate_witness_manifest(
        raw,
        expected_artifact_sha256=expected_artifact_sha256,
        expected_construction_record_sha256=expected_construction_record_sha256,
    )
    assert isinstance(raw, Mapping)
    return _canonical_manifest_bytes(raw)


def _canonical_manifest_bytes(raw: Mapping[object, object]) -> bytes:
    try:
        return (
            json.dumps(
                raw,
                allow_nan=False,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
            + b"\n"
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise WitnessContractError("witness manifest is not canonical JSON data") from exc


def _parse_witness(raw: object) -> Witness:
    if not isinstance(raw, Mapping):
        raise WitnessContractError("witness must be an object")
    witness_id = _witness_id(raw.get("id"))
    kind = raw.get("kind")
    if kind == "swept_centerline":
        expected = {
            "id",
            "kind",
            "curve",
            "merge_point_mm",
            "premerge_end_fraction",
        }
        if set(raw) != expected:
            raise WitnessContractError("swept centreline fields do not match its contract")
        fraction = _number(
            raw.get("premerge_end_fraction"),
            label="premerge end fraction",
            minimum=0.5,
            maximum=1.0,
        )
        return SweptCenterlineWitness(
            witness_id=witness_id,
            curve=_polyline(raw.get("curve")),
            merge_point_mm=_point(raw.get("merge_point_mm"), label="merge point"),
            premerge_end_fraction=fraction,
        )
    if kind == "analytic_gear_flank_pitch_cylinder":
        expected = {
            "id",
            "kind",
            "origin_mm",
            "axis",
            "radial_reference",
            "pitch_radius_mm",
            "normal_pressure_angle_deg",
            "helix_angle_deg",
            "hand",
            "flank",
            "tooth_phase_deg",
            "face_width_mm",
            "roll_range",
        }
        if set(raw) != expected:
            raise WitnessContractError("analytic gear witness fields do not match its contract")
        axis = _unit(_point(raw.get("axis"), label="gear axis"))
        radial = _orthogonal_unit(
            _point(raw.get("radial_reference"), label="gear radial reference"),
            axis,
            label="gear radial reference",
        )
        roll_range = _pair(raw.get("roll_range"), label="gear roll range")
        if roll_range[0] < 0.0 or roll_range[1] <= roll_range[0]:
            raise WitnessContractError("gear roll range must be increasing and non-negative")
        hand = raw.get("hand")
        flank = raw.get("flank")
        if hand not in {"left", "right"} or flank not in {"drive", "coast"}:
            raise WitnessContractError("gear hand or flank is invalid")
        return AnalyticGearFlankWitness(
            witness_id=witness_id,
            origin_mm=_point(raw.get("origin_mm"), label="gear origin"),
            axis=axis,
            radial_reference=radial,
            pitch_radius_mm=_number(
                raw.get("pitch_radius_mm"),
                label="pitch radius",
                minimum=0.01,
                maximum=_MAX_COORDINATE_MM,
            ),
            normal_pressure_angle_deg=_number(
                raw.get("normal_pressure_angle_deg"),
                label="pressure angle",
                minimum=1.0,
                maximum=45.0,
            ),
            helix_angle_deg=_number(
                raw.get("helix_angle_deg"),
                label="helix angle",
                minimum=0.0,
                maximum=60.0,
            ),
            hand=hand,
            flank=flank,
            tooth_phase_deg=_number(
                raw.get("tooth_phase_deg"),
                label="tooth phase",
                minimum=-360.0,
                maximum=360.0,
            ),
            face_width_mm=_number(
                raw.get("face_width_mm"),
                label="face width",
                minimum=0.01,
                maximum=_MAX_COORDINATE_MM,
            ),
            roll_range=roll_range,
        )
    if kind == "spiral_centerline_throat_section":
        expected = {
            "id",
            "kind",
            "curve",
            "axis_origin_mm",
            "axis",
            "passage_height_direction",
            "throat",
            "cutwater_direction",
        }
        if set(raw) != expected:
            raise WitnessContractError("spiral witness fields do not match its contract")
        axis = _unit(_point(raw.get("axis"), label="spiral axis"))
        height = _unit(
            _point(raw.get("passage_height_direction"), label="passage height direction")
        )
        if abs(_dot(height, axis)) < 0.5:
            raise WitnessContractError(
                "passage height direction must have a substantial axial component"
            )
        throat_raw = raw.get("throat")
        if not isinstance(throat_raw, Mapping) or set(throat_raw) != {
            "origin_mm",
            "normal",
            "radial_reference",
        }:
            raise WitnessContractError("throat section fields do not match its contract")
        throat_normal = _unit(_point(throat_raw.get("normal"), label="throat normal"))
        throat_radial = _orthogonal_unit(
            _point(throat_raw.get("radial_reference"), label="throat radial reference"),
            throat_normal,
            label="throat radial reference",
        )
        return SpiralCenterlineWitness(
            witness_id=witness_id,
            curve=_polyline(raw.get("curve")),
            axis_origin_mm=_point(raw.get("axis_origin_mm"), label="spiral axis origin"),
            axis=axis,
            passage_height_direction=height,
            throat=ThroatSection(
                origin_mm=_point(throat_raw.get("origin_mm"), label="throat origin"),
                normal=throat_normal,
                radial_reference=throat_radial,
            ),
            cutwater_direction=_orthogonal_unit(
                _point(raw.get("cutwater_direction"), label="cutwater direction"),
                axis,
                label="cutwater direction",
            ),
        )
    raise WitnessContractError("witness kind is unsupported")


class IncidenceChecker:
    """Apply verifier-owned sufficiency rules to one imported solid boundary."""

    def __init__(
        self,
        boundary: BoundaryOracle,
        *,
        replay_admissible: bool,
        policy: IncidencePolicy | None = None,
    ) -> None:
        self.boundary = boundary
        self.replay_admissible = replay_admissible
        self.policy = policy or IncidencePolicy()

    def verify_swept_centerline(
        self,
        witness: SweptCenterlineWitness,
        *,
        expected_bore_diameter_mm: float,
    ) -> IncidenceCheck:
        check_id = f"{witness.witness_id}:swept_centerline_incidence"
        if not self.replay_admissible:
            return _unverifiable(check_id, "construction replay is not admissible")
        bore = _positive_expectation(expected_bore_diameter_mm, "runner bore")
        radius = bore / 2.0
        maximum_sag = _polyline_max_chord_sag_mm(witness.curve)
        sag_limit = min(
            self.policy.boundary_tolerance_mm,
            self.policy.centre_tolerance_mm,
        )
        if maximum_sag > sag_limit:
            return _unverifiable(
                check_id,
                "centreline polyline is too coarse to establish the swept path",
                {
                    "maximum_chord_sag_mm": maximum_sag,
                    "maximum_allowed_chord_sag_mm": sag_limit,
                },
            )
        maximum_spacing = max(
            self.policy.boundary_tolerance_mm,
            bore * self.policy.maximum_path_probe_spacing_to_bore_ratio,
        )
        sample_count = max(
            self.policy.path_sample_count,
            math.ceil(witness.curve.length_mm * witness.premerge_end_fraction / maximum_spacing)
            - 1,
        )
        if sample_count > self.policy.maximum_path_sample_count:
            return _unverifiable(
                check_id,
                "swept path needs more incidence probes than the verifier bound allows",
                {
                    "required_path_sample_count": sample_count,
                    "maximum_path_sample_count": self.policy.maximum_path_sample_count,
                },
            )
        samples = _sample_polyline_with_tangents(
            witness.curve,
            sample_count,
            end_fraction=witness.premerge_end_fraction,
        )
        measured_diameters: list[float] = []
        reverse_samples = 0
        for point, tangent in samples:
            if self.boundary.is_material(point):
                return _wrong(
                    check_id,
                    "declared centreline enters solid material",
                    {"failure_location_mm": list(point)},
                )
            first, second = _normal_basis(tangent)
            distances: list[float] = []
            hit_points: list[Vec3] = []
            maximum = max(bore * 1.5, bore + self.policy.boundary_tolerance_mm)
            for index in range(self.policy.section_ray_count):
                angle = math.tau * index / self.policy.section_ray_count
                direction = _add(_scale(first, math.cos(angle)), _scale(second, math.sin(angle)))
                distance = self.boundary.ray_boundary_distance_mm(point, direction, maximum)
                if distance is None:
                    return _unverifiable(
                        check_id,
                        "a normal section does not close against the solid boundary",
                        {"failure_location_mm": list(point)},
                    )
                distances.append(distance)
                hit_points.append(_add(point, _scale(direction, distance)))
            max_error = max(abs(distance - radius) for distance in distances)
            if max_error > self.policy.boundary_tolerance_mm:
                return _wrong(
                    check_id,
                    "passage wanders from the declared centreline or has the wrong bore",
                    {
                        "failure_location_mm": list(point),
                        "maximum_radius_error_mm": max_error,
                    },
                )
            measured_diameters.append(2.0 * sum(distances) / len(distances))
            nearby = self.boundary.boundary_points_near(
                hit_points,
                max(self.policy.boundary_tolerance_mm * 2.0, 0.3),
            )
            if not nearby:
                return _unverifiable(
                    check_id,
                    "reverse boundary-to-section incidence has no local samples",
                    {"failure_location_mm": list(point)},
                )
            reverse_samples += len(nearby)
            for boundary_point in nearby:
                axial = _dot(_subtract(boundary_point, point), tangent)
                if abs(axial) > max(self.policy.boundary_tolerance_mm * 2.0, 0.3):
                    continue
                radial_distance = _norm(
                    _subtract(
                        _subtract(boundary_point, point),
                        _scale(tangent, axial),
                    )
                )
                if abs(radial_distance - radius) > self.policy.boundary_tolerance_mm:
                    return _wrong(
                        check_id,
                        "local boundary is outside the analytic passage envelope",
                        {"failure_location_mm": list(boundary_point)},
                    )
        return _correct(
            check_id,
            "curve is the measured centre of this circular void",
            {
                "centreline_length_mm": witness.curve.length_mm,
                "bore_diameters_mm": measured_diameters,
                "section_count": len(samples),
                "reverse_incidence_sample_count": reverse_samples,
            },
        )

    def verify_runner_topology(
        self,
        witnesses: Sequence[SweptCenterlineWitness],
        *,
        expected_bore_diameter_mm: float,
    ) -> IncidenceCheck:
        check_id = "runner_set:merge_topology_incidence"
        if not self.replay_admissible:
            return _unverifiable(check_id, "construction replay is not admissible")
        if len(witnesses) < 2:
            return _unverifiable(check_id, "runner topology needs at least two witnesses")
        bore = _positive_expectation(expected_bore_diameter_mm, "runner bore")
        child_checks = [
            self.verify_swept_centerline(item, expected_bore_diameter_mm=bore) for item in witnesses
        ]
        status = aggregate_verdict_status(item.status for item in child_checks)
        if status != "verified_correct":
            reason = next(item.reason for item in child_checks if item.status == status)
            return IncidenceCheck(
                check_id,
                status,
                reason,
                {"runner_checks": [item.to_dict() for item in child_checks]},
            )
        intersections: list[list[str]] = []
        radius = bore / 2.0
        for first_index, first in enumerate(witnesses):
            first_points = _polyline_prefix_points(
                first.curve,
                first.premerge_end_fraction,
            )
            for second in witnesses[first_index + 1 :]:
                second_points = _polyline_prefix_points(
                    second.curve,
                    second.premerge_end_fraction,
                )
                minimum = min(
                    _segment_segment_distance(a, b, c, d)
                    for a, b in zip(first_points, first_points[1:])
                    for c, d in zip(second_points, second_points[1:])
                )
                if minimum < 2.0 * radius - self.policy.boundary_tolerance_mm:
                    intersections.append([first.witness_id, second.witness_id])
        merge_points = [item.merge_point_mm for item in witnesses]
        merge_spread = max(
            _distance(first, second) for first in merge_points for second in merge_points
        )
        probe_directions = (
            (1.0, 0.0, 0.0),
            (-1.0, 0.0, 0.0),
            (0.0, 1.0, 0.0),
            (0.0, -1.0, 0.0),
            (0.0, 0.0, 1.0),
            (0.0, 0.0, -1.0),
        )
        for merge_point in merge_points:
            merge_hits = sum(
                self.boundary.ray_boundary_distance_mm(
                    merge_point,
                    direction,
                    bore * 4.0,
                )
                is not None
                for direction in probe_directions
            )
            if self.boundary.is_material(merge_point) or merge_hits < 4:
                return _wrong(
                    check_id,
                    "declared merge region is not an enclosed void in the solid",
                    {
                        "failure_location_mm": list(merge_point),
                        "enclosing_boundary_probe_count": merge_hits,
                    },
                )
        if intersections:
            return _wrong(
                check_id,
                "runner voids intersect before the declared merge boundary",
                {"premerge_runner_intersections": intersections},
            )
        if merge_spread > max(bore, self.policy.boundary_tolerance_mm * 4.0):
            return _wrong(
                check_id,
                "runner witnesses do not identify one bounded merge region",
                {"merge_point_spread_mm": merge_spread},
            )
        return _correct(
            check_id,
            "independently centred runner voids remain separate until one merge region",
            {
                "runner_count": len(witnesses),
                "runner_centerline_lengths_mm": [item.curve.length_mm for item in witnesses],
                "premerge_runner_intersections": [],
                "merge_point_spread_mm": merge_spread,
            },
        )

    def verify_gear_flank_geometry(
        self,
        witness: AnalyticGearFlankWitness,
    ) -> IncidenceCheck:
        """Establish one analytic member region before measuring tooth population."""

        check_id = f"{witness.witness_id}:gear_flank_incidence"
        if not self.replay_admissible:
            return _unverifiable(check_id, "construction replay is not admissible")
        roll_span = witness.roll_range[1] - witness.roll_range[0]
        if (
            roll_span < self.policy.minimum_gear_roll_span
            or witness.face_width_mm < self.policy.minimum_gear_axial_span_mm
        ):
            return _unverifiable(
                check_id,
                "analytic flank patch is too small to establish curvature and helix",
            )
        maximum_sampling_sag = _gear_surface_sampling_sag_mm(witness, self.policy)
        if maximum_sampling_sag > self.policy.boundary_tolerance_mm:
            return _unverifiable(
                check_id,
                "verifier gear sampling is too coarse for the incidence tolerance",
                {
                    "maximum_sampling_sag_mm": maximum_sampling_sag,
                    "maximum_allowed_sampling_sag_mm": self.policy.boundary_tolerance_mm,
                },
            )
        # A different but still sufficient witness for the same solid is valid
        # evidence, not a forgery. Hashes bind identity; only two-sided incidence
        # claims truth.
        master = _gear_surface_samples(witness, self.policy)
        maximum_master_error = max(self.boundary.distance_to_boundary_mm(point) for point in master)
        if maximum_master_error > self.policy.boundary_tolerance_mm:
            return _wrong(
                check_id,
                "analytic master flank is not incident to the solid boundary",
                {"maximum_master_to_boundary_error_mm": maximum_master_error},
            )
        boundary_points = self.boundary.boundary_points_near(
            master,
            self.policy.gear_patch_band_mm,
        )
        if len(boundary_points) < max(8, len(master) // 8):
            return _unverifiable(
                check_id,
                "reverse flank incidence has insufficient boundary samples",
                {"boundary_sample_count": len(boundary_points)},
            )
        maximum_reverse_error = max(
            min(_distance(point, sample) for sample in master) for point in boundary_points
        )
        sample_spacing = _gear_master_spacing(master, witness, self.policy)
        reverse_tolerance = self.policy.boundary_tolerance_mm + sample_spacing
        if maximum_reverse_error > reverse_tolerance:
            return _wrong(
                check_id,
                "boundary in the flank region is not the declared involute surface",
                {
                    "maximum_boundary_to_master_error_mm": maximum_reverse_error,
                    "reverse_tolerance_mm": reverse_tolerance,
                },
            )
        return _correct(
            check_id,
            "two-sided flank incidence establishes one analytic gear member region",
            {
                "pitch_diameter_mm": 2.0 * witness.pitch_radius_mm,
                "normal_pressure_angle_deg": witness.normal_pressure_angle_deg,
                "helix_angle_deg": witness.helix_angle_deg,
                "hand": witness.hand,
                "master_to_boundary_error_mm": maximum_master_error,
                "boundary_to_master_error_mm": maximum_reverse_error,
                "boundary_sample_count": len(boundary_points),
            },
        )

    def verify_gear_flank(
        self,
        witness: AnalyticGearFlankWitness,
        *,
        tooth_count: int,
    ) -> IncidenceCheck:
        if isinstance(tooth_count, bool) or not isinstance(tooth_count, int) or tooth_count < 3:
            raise ValueError("tooth_count must be verifier-measured and at least three")
        result = self.verify_gear_flank_geometry(witness)
        if result.status != "verified_correct":
            return result
        return _correct(
            result.check_id,
            "two-sided flank incidence plus solid tooth count establish the gear parameters",
            {
                **dict(result.observed),
                "module_from_pitch_diameter_mm": 2.0 * witness.pitch_radius_mm / tooth_count,
            },
        )

    def verify_spiral_passage(
        self,
        witness: SpiralCenterlineWitness,
        *,
        expected_throat_area_mm2: float,
        expected_impeller_envelope_diameter_mm: float,
    ) -> IncidenceCheck:
        check_id = f"{witness.witness_id}:spiral_passage_incidence"
        if not self.replay_admissible:
            return _unverifiable(check_id, "construction replay is not admissible")
        expected_area = _positive_expectation(expected_throat_area_mm2, "throat area")
        envelope = _positive_expectation(
            expected_impeller_envelope_diameter_mm,
            "impeller envelope",
        )
        maximum_sag = _polyline_max_chord_sag_mm(witness.curve)
        sag_limit = min(
            self.policy.boundary_tolerance_mm,
            self.policy.centre_tolerance_mm,
        )
        if len(witness.curve.points_mm) < 3 or maximum_sag > sag_limit:
            return _unverifiable(
                check_id,
                "spiral polyline is too coarse to establish wrap-radius monotonicity",
                {
                    "maximum_chord_sag_mm": maximum_sag,
                    "maximum_allowed_chord_sag_mm": sag_limit,
                    "polyline_point_count": len(witness.curve.points_mm),
                },
            )
        maximum_spacing = max(
            self.policy.boundary_tolerance_mm,
            envelope * self.policy.maximum_path_probe_spacing_to_bore_ratio,
        )
        sample_count = max(
            self.policy.path_sample_count,
            math.ceil(witness.curve.length_mm / maximum_spacing) - 1,
        )
        if sample_count > self.policy.maximum_path_sample_count:
            return _unverifiable(
                check_id,
                "spiral path needs more incidence probes than the verifier bound allows",
                {
                    "required_path_sample_count": sample_count,
                    "maximum_path_sample_count": self.policy.maximum_path_sample_count,
                },
            )
        samples = _sample_polyline_with_tangents(
            witness.curve,
            sample_count,
        )
        widths: list[float] = []
        heights: list[float] = []
        for point, tangent in samples:
            if self.boundary.is_material(point):
                return _wrong(
                    check_id,
                    "declared spiral centreline enters solid material",
                    {"failure_location_mm": list(point)},
                )
            across = _unit(_cross(witness.axis, tangent))
            height = witness.passage_height_direction
            maximum = max(envelope, math.sqrt(expected_area) * 8.0)
            distances = []
            for direction in (across, _scale(across, -1.0), height, _scale(height, -1.0)):
                distance = self.boundary.ray_boundary_distance_mm(point, direction, maximum)
                if distance is None:
                    return _unverifiable(
                        check_id,
                        "spiral path is not enclosed by the passage boundary",
                        {"failure_location_mm": list(point)},
                    )
                distances.append(distance)
            across_error = abs(distances[0] - distances[1])
            height_error = abs(distances[2] - distances[3])
            if max(across_error, height_error) > self.policy.centre_tolerance_mm:
                return _wrong(
                    check_id,
                    "declared spiral is not the medial centreline of this void",
                    {
                        "failure_location_mm": list(point),
                        "opposed_probe_error_mm": max(across_error, height_error),
                    },
                )
            widths.append(distances[0] + distances[1])
            heights.append(distances[2] + distances[3])
        sampled_points = [point for point, _ in samples]
        radii = [
            _distance_to_axis(point, witness.axis_origin_mm, witness.axis)
            for point in sampled_points
        ]
        wrap_angles = _unwrapped_axis_angles_deg(
            sampled_points,
            witness.axis_origin_mm,
            witness.axis,
        )
        angle_deltas = [second - first for first, second in zip(wrap_angles, wrap_angles[1:])]
        wrap_direction = 1.0 if sum(angle_deltas) >= 0.0 else -1.0
        ordered_wrap = abs(wrap_angles[-1] - wrap_angles[0]) >= 15.0 and all(
            wrap_direction * delta >= -0.5 for delta in angle_deltas
        )
        monotonic = ordered_wrap and all(
            second + self.policy.centre_tolerance_mm >= first
            for first, second in zip(radii, radii[1:])
        )
        throat_area = self._measure_throat_area(
            witness.throat,
            envelope,
            ray_count=self.policy.throat_ray_count,
        )
        refined_throat_area = self._measure_throat_area(
            witness.throat,
            envelope,
            ray_count=self.policy.throat_ray_count * 2,
        )
        if throat_area is None or refined_throat_area is None:
            return _unverifiable(check_id, "throat section is not a closed star-shaped void")
        area_tolerance = max(
            1.0, self.policy.boundary_tolerance_mm * math.sqrt(expected_area) * 4.0
        )
        throat_sampling_error = abs(refined_throat_area - throat_area)
        if throat_sampling_error > area_tolerance:
            return _unverifiable(
                check_id,
                "throat section sampling is too coarse for the area tolerance",
                {
                    "throat_area_sampling_error_mm2": throat_sampling_error,
                    "maximum_allowed_sampling_error_mm2": area_tolerance,
                },
            )
        throat_area = refined_throat_area
        envelope_basis_u = witness.cutwater_direction
        envelope_basis_v = _unit(_cross(witness.axis, envelope_basis_u))
        envelope_probe_distances: list[float] = []
        maximum_envelope_probe = max(
            envelope * 2.0,
            envelope + math.sqrt(expected_area) * 4.0,
        )
        for index in range(self.policy.throat_ray_count):
            angle = math.tau * index / self.policy.throat_ray_count
            direction = _add(
                _scale(envelope_basis_u, math.cos(angle)),
                _scale(envelope_basis_v, math.sin(angle)),
            )
            distance = self.boundary.ray_boundary_distance_mm(
                witness.axis_origin_mm,
                direction,
                maximum_envelope_probe,
            )
            if distance is None:
                return _unverifiable(
                    check_id,
                    "impeller-envelope probe does not close against the casing boundary",
                )
            envelope_probe_distances.append(distance)
        minimum_envelope_radius = min(envelope_probe_distances)
        if minimum_envelope_radius + self.policy.boundary_tolerance_mm < envelope / 2.0:
            return _wrong(
                check_id,
                "casing boundary intrudes into the brief-derived impeller envelope",
                {
                    "minimum_available_envelope_radius_mm": minimum_envelope_radius,
                    "required_envelope_radius_mm": envelope / 2.0,
                },
            )
        cutwater_distance = self.boundary.ray_boundary_distance_mm(
            witness.axis_origin_mm,
            witness.cutwater_direction,
            maximum_envelope_probe,
        )
        if cutwater_distance is None:
            return _unverifiable(check_id, "cutwater probe does not reach the solid boundary")
        clearance = cutwater_distance - envelope / 2.0
        if abs(throat_area - expected_area) > area_tolerance:
            return _wrong(
                check_id,
                "actual throat section area disagrees with the brief",
                {
                    "outlet_throat_area_mm2": throat_area,
                    "area_tolerance_mm2": area_tolerance,
                },
            )
        if not monotonic:
            return _wrong(
                check_id,
                "certified void centreline radius or angular order is not monotonic with wrap",
                {
                    "wrap_angles_deg": wrap_angles,
                    "radius_by_wrap_angle_mm": radii,
                },
            )
        if clearance < -self.policy.boundary_tolerance_mm:
            return _wrong(
                check_id,
                "cutwater intrudes into the impeller envelope",
                {"cutwater_clearance_mm": clearance},
            )
        return _correct(
            check_id,
            "medial-path incidence plus boundary sections establish the volute claims",
            {
                "wrap_angles_deg": wrap_angles,
                "radius_by_wrap_angle_mm": radii,
                "radius_monotonically_growing": True,
                "passage_widths_mm": widths,
                "passage_heights_mm": heights,
                "minimum_available_envelope_radius_mm": minimum_envelope_radius,
                "outlet_throat_area_mm2": throat_area,
                "cutwater_present": True,
                "cutwater_clearance_mm": clearance,
            },
        )

    def _measure_throat_area(
        self,
        throat: ThroatSection,
        impeller_envelope_diameter_mm: float,
        *,
        ray_count: int,
    ) -> float | None:
        first = throat.radial_reference
        second = _unit(_cross(throat.normal, first))
        maximum = max(impeller_envelope_diameter_mm, 1.0)
        points: list[tuple[float, float]] = []
        for index in range(ray_count):
            angle = math.tau * index / ray_count
            direction = _add(_scale(first, math.cos(angle)), _scale(second, math.sin(angle)))
            distance = self.boundary.ray_boundary_distance_mm(
                throat.origin_mm,
                direction,
                maximum,
            )
            if distance is None:
                return None
            points.append((distance * math.cos(angle), distance * math.sin(angle)))
        return (
            abs(
                sum(
                    first_point[0] * second_point[1] - second_point[0] * first_point[1]
                    for first_point, second_point in zip(
                        points, points[1:] + points[:1], strict=True
                    )
                )
            )
            / 2.0
        )


def verify_witness_incidence(
    solid: object,
    witnesses: object,
    sufficiency_rules: IncidencePolicy | None = None,
    *,
    claims: Sequence[WitnessClaim],
    expected_artifact_sha256: str,
    expected_construction_record_sha256: str,
    replay_admissible: bool,
) -> tuple[IncidenceCheck, ...]:
    """Verify brief-derived claims against a doubly bound witness artifact.

    Precedence is explicit: inadmissible replay and either hash-binding failure
    produce ``could_not_verify`` without running incidence; admissible replay plus
    failed incidence produces ``verified_wrong``; only admissible replay plus
    sufficient incidence produces ``verified_correct``.
    """

    claim_items = tuple(claims)
    if len({item.claim_id for item in claim_items}) != len(claim_items):
        raise ValueError("witness claim identifiers must be unique")
    if not replay_admissible:
        return tuple(
            _unverifiable(item.claim_id, "construction replay is not admissible")
            for item in claim_items
        )
    try:
        manifest = validate_witness_manifest(
            witnesses,
            expected_artifact_sha256=expected_artifact_sha256,
            expected_construction_record_sha256=expected_construction_record_sha256,
        )
    except WitnessContractError as exc:
        return tuple(
            _unverifiable(item.claim_id, f"witness artifact is inadmissible: {exc}")
            for item in claim_items
        )
    try:
        boundary = _coerce_boundary_oracle(solid)
    except (TypeError, ValueError) as exc:
        return tuple(
            _unverifiable(item.claim_id, f"solid boundary is unavailable: {exc}")
            for item in claim_items
        )
    checker = IncidenceChecker(
        boundary,
        replay_admissible=True,
        policy=sufficiency_rules,
    )
    by_id = {item.witness_id: item for item in manifest.witnesses}
    verdicts: list[IncidenceCheck] = []
    for claim in claim_items:
        selected = [by_id.get(witness_id) for witness_id in claim.witness_ids]
        if any(item is None for item in selected):
            verdicts.append(_unverifiable(claim.claim_id, "claim references a missing witness"))
            continue
        try:
            if claim.kind == "swept_centerline":
                witness = selected[0]
                if not isinstance(witness, SweptCenterlineWitness):
                    raise WitnessContractError("claim references the wrong witness kind")
                result = checker.verify_swept_centerline(
                    witness,
                    expected_bore_diameter_mm=_claim_number(
                        claim,
                        "bore_diameter_mm",
                    ),
                )
            elif claim.kind == "runner_topology":
                runner_witnesses = tuple(
                    item for item in selected if isinstance(item, SweptCenterlineWitness)
                )
                if len(runner_witnesses) != len(selected):
                    raise WitnessContractError("claim references the wrong witness kind")
                result = checker.verify_runner_topology(
                    runner_witnesses,
                    expected_bore_diameter_mm=_claim_number(
                        claim,
                        "bore_diameter_mm",
                    ),
                )
            elif claim.kind == "analytic_gear_flank_pitch_cylinder":
                witness = selected[0]
                if not isinstance(witness, AnalyticGearFlankWitness):
                    raise WitnessContractError("claim references the wrong witness kind")
                result = checker.verify_gear_flank(
                    witness,
                    tooth_count=_claim_integer(claim, "tooth_count", minimum=3),
                )
            elif claim.kind == "spiral_centerline_throat_section":
                witness = selected[0]
                if not isinstance(witness, SpiralCenterlineWitness):
                    raise WitnessContractError("claim references the wrong witness kind")
                result = checker.verify_spiral_passage(
                    witness,
                    expected_throat_area_mm2=_claim_number(
                        claim,
                        "throat_area_mm2",
                    ),
                    expected_impeller_envelope_diameter_mm=_claim_number(
                        claim,
                        "impeller_envelope_diameter_mm",
                    ),
                )
            else:
                raise WitnessContractError("claim kind is unsupported")
        except (TypeError, ValueError, WitnessContractError) as exc:
            verdicts.append(_unverifiable(claim.claim_id, f"claim could not be checked: {exc}"))
            continue
        verdicts.append(
            IncidenceCheck(
                claim.claim_id,
                result.status,
                result.reason,
                result.observed,
                result.method_class,
            )
        )
    return tuple(verdicts)


def _coerce_boundary_oracle(solid: object) -> BoundaryOracle:
    methods = (
        "is_material",
        "ray_boundary_distance_mm",
        "distance_to_boundary_mm",
        "boundary_points_near",
    )
    if all(callable(getattr(solid, method, None)) for method in methods):
        return cast(BoundaryOracle, solid)
    return TriangleBoundaryOracle.from_cadquery_shape(solid)


def _claim_number(claim: WitnessClaim, key: str) -> float:
    value = claim.expected.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a finite positive brief-derived number")
    result = float(value)
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError(f"{key} must be a finite positive brief-derived number")
    return result


def _claim_integer(claim: WitnessClaim, key: str, *, minimum: int) -> int:
    value = claim.expected.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{key} must be a brief-derived integer at least {minimum}")
    return value


def aggregate_verdict_status(statuses: Sequence[VerdictStatus] | Any) -> VerdictStatus:
    """Preserve ``wrong > not_attempted > not_verifiable > correct`` precedence."""

    values = tuple(statuses)
    for status in ("verified_wrong", "not_attempted", "not_verifiable"):
        if status in values:
            return status  # type: ignore[return-value]
    return "verified_correct"


def _gear_surface_samples(
    witness: AnalyticGearFlankWitness,
    policy: IncidencePolicy,
) -> tuple[Vec3, ...]:
    points: list[Vec3] = []
    for axial_index in range(policy.gear_axial_sample_count):
        axial = witness.face_width_mm * (axial_index / (policy.gear_axial_sample_count - 1) - 0.5)
        for roll_index in range(policy.gear_roll_sample_count):
            roll = witness.roll_range[0] + (
                witness.roll_range[1] - witness.roll_range[0]
            ) * roll_index / (policy.gear_roll_sample_count - 1)
            points.append(_gear_surface_point(witness, axial=axial, roll=roll))
    return tuple(points)


def _gear_surface_point(
    witness: AnalyticGearFlankWitness,
    *,
    axial: float,
    roll: float,
) -> Vec3:
    axis = witness.axis
    radial = witness.radial_reference
    tangent = _unit(_cross(axis, radial))
    normal_angle = math.radians(witness.normal_pressure_angle_deg)
    helix_angle = math.radians(witness.helix_angle_deg)
    transverse_angle = math.atan(math.tan(normal_angle) / max(math.cos(helix_angle), 1.0e-12))
    base_radius = witness.pitch_radius_mm * math.cos(transverse_angle)
    pitch_roll = math.tan(transverse_angle)
    flank_sign = 1.0 if witness.flank == "drive" else -1.0
    hand_sign = 1.0 if witness.hand == "right" else -1.0
    pitch_phase = math.radians(witness.tooth_phase_deg)
    base_phase = pitch_phase - flank_sign * (pitch_roll - math.atan(pitch_roll))
    twist = hand_sign * axial * math.tan(helix_angle) / witness.pitch_radius_mm
    radius = base_radius * math.sqrt(1.0 + roll * roll)
    theta = base_phase + flank_sign * (roll - math.atan(roll)) + twist
    radial_vector = _add(
        _scale(radial, math.cos(theta)),
        _scale(tangent, math.sin(theta)),
    )
    return _add(
        witness.origin_mm,
        _add(_scale(axis, axial), _scale(radial_vector, radius)),
    )


def _gear_surface_sampling_sag_mm(
    witness: AnalyticGearFlankWitness,
    policy: IncidencePolicy,
) -> float:
    maximum = 0.0
    axial_values = [
        witness.face_width_mm * (index / (policy.gear_axial_sample_count - 1) - 0.5)
        for index in range(policy.gear_axial_sample_count)
    ]
    roll_values = [
        witness.roll_range[0]
        + (witness.roll_range[1] - witness.roll_range[0])
        * index
        / (policy.gear_roll_sample_count - 1)
        for index in range(policy.gear_roll_sample_count)
    ]
    for axial in axial_values:
        for first_roll, second_roll in zip(roll_values, roll_values[1:]):
            first = _gear_surface_point(witness, axial=axial, roll=first_roll)
            second = _gear_surface_point(witness, axial=axial, roll=second_roll)
            midpoint = _gear_surface_point(
                witness,
                axial=axial,
                roll=(first_roll + second_roll) / 2.0,
            )
            maximum = max(maximum, _distance(midpoint, _scale(_add(first, second), 0.5)))
    for roll in roll_values:
        for first_axial, second_axial in zip(axial_values, axial_values[1:]):
            first = _gear_surface_point(witness, axial=first_axial, roll=roll)
            second = _gear_surface_point(witness, axial=second_axial, roll=roll)
            midpoint = _gear_surface_point(
                witness,
                axial=(first_axial + second_axial) / 2.0,
                roll=roll,
            )
            maximum = max(maximum, _distance(midpoint, _scale(_add(first, second), 0.5)))
    return maximum


def _gear_master_spacing(
    master: Sequence[Vec3],
    witness: AnalyticGearFlankWitness,
    policy: IncidencePolicy,
) -> float:
    axial_spacing = witness.face_width_mm / (policy.gear_axial_sample_count - 1)
    roll_spacing = max(
        _distance(master[index], master[index + 1])
        for index in range(policy.gear_roll_sample_count - 1)
    )
    return math.hypot(axial_spacing / 2.0, roll_spacing / 2.0)


def _sample_polyline_with_tangents(
    curve: Polyline,
    count: int,
    *,
    end_fraction: float = 1.0,
) -> tuple[tuple[Vec3, Vec3], ...]:
    fractions = [end_fraction * (index + 1) / (count + 1) for index in range(count)]
    samples = []
    for fraction in fractions:
        point, segment = _polyline_point(curve, fraction)
        tangent = _unit(_subtract(curve.points_mm[segment + 1], curve.points_mm[segment]))
        samples.append((point, tangent))
    return tuple(samples)


def _polyline_prefix_points(curve: Polyline, end_fraction: float) -> tuple[Vec3, ...]:
    end_point, end_segment = _polyline_point(curve, end_fraction)
    points = list(curve.points_mm[: end_segment + 1])
    if _distance(points[-1], end_point) > 1.0e-9:
        points.append(end_point)
    return tuple(points)


def _polyline_max_chord_sag_mm(curve: Polyline) -> float:
    """Infer the largest arc-to-chord gap from each consecutive point triple.

    Collinear triples describe straight segments and have zero sag.  For curved
    triples the circumcircle is the least-assumptive local interpolation available
    from the witness itself; if its chord sag exceeds the claim tolerance, the
    polyline cannot support curvature-sensitive claims.
    """

    maximum = 0.0
    for first, middle, last in zip(
        curve.points_mm,
        curve.points_mm[1:],
        curve.points_mm[2:],
    ):
        first_chord = _distance(first, middle)
        second_chord = _distance(middle, last)
        span = _distance(first, last)
        double_area = _norm(_cross(_subtract(middle, first), _subtract(last, first)))
        if double_area <= 1.0e-12:
            continue
        circumradius = first_chord * second_chord * span / (2.0 * double_area)
        for chord in (first_chord, second_chord):
            half_chord = min(chord / 2.0, circumradius)
            sag = circumradius - math.sqrt(
                max(0.0, circumradius * circumradius - half_chord * half_chord)
            )
            maximum = max(maximum, sag)
    return maximum


def _polyline_point(curve: Polyline, fraction: float) -> tuple[Vec3, int]:
    target = min(1.0, max(0.0, fraction)) * curve.length_mm
    consumed = 0.0
    for index, (first, second) in enumerate(zip(curve.points_mm, curve.points_mm[1:])):
        length = _distance(first, second)
        if consumed + length >= target or index == len(curve.points_mm) - 2:
            local = 0.0 if length == 0.0 else (target - consumed) / length
            return _add(first, _scale(_subtract(second, first), local)), index
        consumed += length
    raise AssertionError("validated polyline has at least one segment")


def _polyline(raw: object) -> Polyline:
    if not isinstance(raw, Mapping) or set(raw) != {"family", "points_mm"}:
        raise WitnessContractError("curve fields do not match its contract")
    if raw.get("family") != "polyline":
        raise WitnessContractError("only explicit polyline curves are supported")
    points_raw = raw.get("points_mm")
    if (
        not isinstance(points_raw, Sequence)
        or isinstance(points_raw, (str, bytes, bytearray))
        or not 2 <= len(points_raw) <= _MAX_CURVE_POINTS
    ):
        raise WitnessContractError("curve point collection is invalid")
    points = tuple(_point(item, label="curve point") for item in points_raw)
    if any(_distance(first, second) <= 1.0e-9 for first, second in zip(points, points[1:])):
        raise WitnessContractError("curve contains a zero-length segment")
    return Polyline(points)


def _witness_id(value: object) -> str:
    if not isinstance(value, str) or _ID.fullmatch(value) is None:
        raise WitnessContractError("witness identifier is invalid")
    return value


def _point(value: object, *, label: str) -> Vec3:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or len(value) != 3
    ):
        raise WitnessContractError(f"{label} must be a three-dimensional point")
    return tuple(
        _number(item, label=label, minimum=-_MAX_COORDINATE_MM, maximum=_MAX_COORDINATE_MM)
        for item in value
    )  # type: ignore[return-value]


def _pair(value: object, *, label: str) -> tuple[float, float]:
    if (
        not isinstance(value, Sequence)
        or isinstance(value, (str, bytes, bytearray))
        or len(value) != 2
    ):
        raise WitnessContractError(f"{label} must contain two numbers")
    return (
        _number(value[0], label=label, minimum=-_MAX_COORDINATE_MM, maximum=_MAX_COORDINATE_MM),
        _number(value[1], label=label, minimum=-_MAX_COORDINATE_MM, maximum=_MAX_COORDINATE_MM),
    )


def _number(
    value: object,
    *,
    label: str,
    minimum: float,
    maximum: float,
) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WitnessContractError(f"{label} must be finite")
    result = float(value)
    if not math.isfinite(result) or not minimum <= result <= maximum:
        raise WitnessContractError(f"{label} is outside its bound")
    return result


def _positive_expectation(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} expectation must be positive and finite")
    result = float(value)
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError(f"{label} expectation must be positive and finite")
    return result


def _orthogonal_unit(value: Vec3, axis: Vec3, *, label: str) -> Vec3:
    projected = _subtract(value, _scale(axis, _dot(value, axis)))
    if _norm(projected) <= 1.0e-9:
        raise WitnessContractError(f"{label} must be orthogonalizable")
    return _unit(projected)


def _normal_basis(tangent: Vec3) -> tuple[Vec3, Vec3]:
    reference = (0.0, 0.0, 1.0) if abs(tangent[2]) < 0.9 else (0.0, 1.0, 0.0)
    first = _unit(_cross(tangent, reference))
    return first, _unit(_cross(tangent, first))


def _distance_to_axis(point: Vec3, origin: Vec3, axis: Vec3) -> float:
    delta = _subtract(point, origin)
    return _norm(_subtract(delta, _scale(axis, _dot(delta, axis))))


def _unwrapped_axis_angles_deg(
    points: Sequence[Vec3],
    origin: Vec3,
    axis: Vec3,
) -> list[float]:
    first_delta = _subtract(points[0], origin)
    first_radial = _subtract(first_delta, _scale(axis, _dot(first_delta, axis)))
    reference = _unit(first_radial)
    tangent = _unit(_cross(axis, reference))
    raw = []
    for point in points:
        delta = _subtract(point, origin)
        radial = _subtract(delta, _scale(axis, _dot(delta, axis)))
        raw.append(math.degrees(math.atan2(_dot(radial, tangent), _dot(radial, reference))))
    unwrapped = [raw[0]]
    for angle in raw[1:]:
        candidate = angle
        while candidate - unwrapped[-1] > 180.0:
            candidate -= 360.0
        while candidate - unwrapped[-1] < -180.0:
            candidate += 360.0
        unwrapped.append(candidate)
    return unwrapped


def _cadquery_vector(value: object) -> Vec3:
    try:
        return (
            float(getattr(value, "x")),
            float(getattr(value, "y")),
            float(getattr(value, "z")),
        )
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("CadQuery tessellation returned an invalid vertex") from exc


def _correct(check_id: str, reason: str, observed: Mapping[str, Any]) -> IncidenceCheck:
    return IncidenceCheck(check_id, "verified_correct", reason, observed)


def _wrong(check_id: str, reason: str, observed: Mapping[str, Any]) -> IncidenceCheck:
    return IncidenceCheck(check_id, "verified_wrong", reason, observed)


def _unverifiable(
    check_id: str,
    reason: str,
    observed: Mapping[str, Any] | None = None,
) -> IncidenceCheck:
    return IncidenceCheck(check_id, "not_verifiable", reason, observed or {})


def _add(first: Vec3, second: Vec3) -> Vec3:
    return (first[0] + second[0], first[1] + second[1], first[2] + second[2])


def _subtract(first: Vec3, second: Vec3) -> Vec3:
    return (first[0] - second[0], first[1] - second[1], first[2] - second[2])


def _scale(value: Vec3, factor: float) -> Vec3:
    return (value[0] * factor, value[1] * factor, value[2] * factor)


def _dot(first: Vec3, second: Vec3) -> float:
    return first[0] * second[0] + first[1] * second[1] + first[2] * second[2]


def _cross(first: Vec3, second: Vec3) -> Vec3:
    return (
        first[1] * second[2] - first[2] * second[1],
        first[2] * second[0] - first[0] * second[2],
        first[0] * second[1] - first[1] * second[0],
    )


def _norm(value: Vec3) -> float:
    return math.sqrt(_dot(value, value))


def _unit(value: Vec3) -> Vec3:
    length = _norm(value)
    if not math.isfinite(length) or length <= 1.0e-12:
        raise WitnessContractError("direction vector must be non-zero")
    return _scale(value, 1.0 / length)


def _distance(first: Vec3, second: Vec3) -> float:
    return _norm(_subtract(first, second))


def _distance_squared(first: Vec3, second: Vec3) -> float:
    delta = _subtract(first, second)
    return _dot(delta, delta)


def _deduplicate_points(points: Sequence[Vec3], *, tolerance_mm: float) -> list[Vec3]:
    result: list[Vec3] = []
    tolerance_squared = tolerance_mm * tolerance_mm
    for point in points:
        if all(_distance_squared(point, existing) > tolerance_squared for existing in result):
            result.append(point)
    return result


def _segment_segment_distance(
    first_start: Vec3,
    first_end: Vec3,
    second_start: Vec3,
    second_end: Vec3,
) -> float:
    first_direction = _subtract(first_end, first_start)
    second_direction = _subtract(second_end, second_start)
    offset = _subtract(first_start, second_start)
    a = _dot(first_direction, first_direction)
    b = _dot(first_direction, second_direction)
    c = _dot(second_direction, second_direction)
    d = _dot(first_direction, offset)
    e = _dot(second_direction, offset)
    denominator = a * c - b * b
    first_numerator = 0.0
    first_denominator = denominator
    second_numerator = 0.0
    second_denominator = denominator
    if denominator <= 1.0e-12:
        first_denominator = 1.0
        second_numerator = e
        second_denominator = c
    else:
        first_numerator = b * e - c * d
        second_numerator = a * e - b * d
        if first_numerator < 0.0:
            first_numerator = 0.0
            second_numerator = e
            second_denominator = c
        elif first_numerator > first_denominator:
            first_numerator = first_denominator
            second_numerator = e + b
            second_denominator = c
    if second_numerator < 0.0:
        second_numerator = 0.0
        if -d < 0.0:
            first_numerator = 0.0
        elif -d > a:
            first_numerator = first_denominator
        else:
            first_numerator = -d
            first_denominator = a
    elif second_numerator > second_denominator:
        second_numerator = second_denominator
        if -d + b < 0.0:
            first_numerator = 0.0
        elif -d + b > a:
            first_numerator = first_denominator
        else:
            first_numerator = -d + b
            first_denominator = a
    first_fraction = 0.0 if abs(first_numerator) <= 1.0e-12 else first_numerator / first_denominator
    second_fraction = (
        0.0 if abs(second_numerator) <= 1.0e-12 else second_numerator / second_denominator
    )
    closest_offset = _add(
        offset,
        _subtract(
            _scale(first_direction, first_fraction),
            _scale(second_direction, second_fraction),
        ),
    )
    return _norm(closest_offset)


def _ray_triangle_distance(
    origin: Vec3,
    direction: Vec3,
    first: Vec3,
    second: Vec3,
    third: Vec3,
) -> float | None:
    edge_one = _subtract(second, first)
    edge_two = _subtract(third, first)
    cross = _cross(direction, edge_two)
    determinant = _dot(edge_one, cross)
    if abs(determinant) <= 1.0e-12:
        return None
    inverse = 1.0 / determinant
    offset = _subtract(origin, first)
    u = inverse * _dot(offset, cross)
    if u < -1.0e-10 or u > 1.0 + 1.0e-10:
        return None
    q = _cross(offset, edge_one)
    v = inverse * _dot(direction, q)
    if v < -1.0e-10 or u + v > 1.0 + 1.0e-10:
        return None
    distance = inverse * _dot(edge_two, q)
    return distance if distance >= 0.0 else None


def _point_triangle_distance(point: Vec3, a: Vec3, b: Vec3, c: Vec3) -> float:
    return _distance(point, _closest_point_on_triangle(point, a, b, c))


def _closest_point_on_triangle(point: Vec3, a: Vec3, b: Vec3, c: Vec3) -> Vec3:
    # Closest-point regions from Real-Time Collision Detection, Christer Ericson.
    ab = _subtract(b, a)
    ac = _subtract(c, a)
    ap = _subtract(point, a)
    d1 = _dot(ab, ap)
    d2 = _dot(ac, ap)
    if d1 <= 0.0 and d2 <= 0.0:
        return a
    bp = _subtract(point, b)
    d3 = _dot(ab, bp)
    d4 = _dot(ac, bp)
    if d3 >= 0.0 and d4 <= d3:
        return b
    vc = d1 * d4 - d3 * d2
    if vc <= 0.0 and d1 >= 0.0 and d3 <= 0.0:
        return _add(a, _scale(ab, d1 / (d1 - d3)))
    cp = _subtract(point, c)
    d5 = _dot(ab, cp)
    d6 = _dot(ac, cp)
    if d6 >= 0.0 and d5 <= d6:
        return c
    vb = d5 * d2 - d1 * d6
    if vb <= 0.0 and d2 >= 0.0 and d6 <= 0.0:
        return _add(a, _scale(ac, d2 / (d2 - d6)))
    va = d3 * d6 - d5 * d4
    if va <= 0.0 and d4 - d3 >= 0.0 and d5 - d6 >= 0.0:
        edge = _subtract(c, b)
        return _add(b, _scale(edge, (d4 - d3) / ((d4 - d3) + (d5 - d6))))
    denominator = 1.0 / (va + vb + vc)
    return _add(a, _add(_scale(ab, vb * denominator), _scale(ac, vc * denominator)))


__all__ = [
    "AnalyticGearFlankWitness",
    "BoundaryOracle",
    "CERTIFIED_METHOD_CLASS",
    "IncidenceCheck",
    "IncidenceChecker",
    "IncidencePolicy",
    "MEASURED_METHOD_CLASS",
    "METHOD_CLASS",
    "Polyline",
    "SpiralCenterlineWitness",
    "SweptCenterlineWitness",
    "ThroatSection",
    "TriangleBoundaryOracle",
    "WITNESS_CONTRACT_VERSION",
    "WitnessClaim",
    "WitnessClaimKind",
    "WitnessContractError",
    "WitnessManifest",
    "aggregate_verdict_status",
    "validate_witness_manifest",
    "verify_witness_incidence",
    "witness_manifest_bytes",
]
