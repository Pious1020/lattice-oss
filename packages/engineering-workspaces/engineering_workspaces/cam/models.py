"""Immutable, deterministic contracts for the bounded 2.5D CAM workspace.

The module is intentionally self-contained.  It contains no CAD-kernel, network,
filesystem, or process execution hooks.  Every manufacturing result is permanently
unapproved; a separate human-owned release boundary would be required to promote it.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, field
from types import MappingProxyType
from typing import Any, Literal, Mapping, TypeAlias

Vec2: TypeAlias = tuple[float, float]
Vec3: TypeAlias = tuple[float, float, float]
Quat: TypeAlias = tuple[float, float, float, float]

MAX_OPERATIONS = 64
MAX_MOTIONS = 100_000
MAX_REGION_POINTS = 2_048
MAX_HOLES = 1_024
MAX_FIXTURES = 128
MAX_TOOLS = 128
MAX_VOXELS = 2_000_000
COORDINATE_CONVENTION = "right-handed-z-up"
LENGTH_UNIT = "mm"

_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class CamValidationError(ValueError):
    """A CAM entity or operation violates the closed engineering contract."""


def canonical_json(value: Any) -> str:
    """Serialize strict JSON deterministically."""

    try:
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise CamValidationError("CAM value must be strict JSON") from exc


def digest_data(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _finite(value: Any, field_name: str, *, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CamValidationError(f"{field_name} must be a finite number")
    number = float(value)
    if not math.isfinite(number) or (minimum is not None and number < minimum):
        raise CamValidationError(f"{field_name} must be finite and >= {minimum}")
    return number


def _positive(value: Any, field_name: str) -> float:
    number = _finite(value, field_name)
    if number <= 0.0:
        raise CamValidationError(f"{field_name} must be positive")
    return number


def _identifier(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value) or ".." in value:
        raise CamValidationError(f"{field_name} must be a bounded opaque identifier")
    return value


def _version(value: Any, field_name: str) -> str:
    if (
        not isinstance(value, str)
        or not 1 <= len(value) <= 128
        or not value[0].isalnum()
        or any(character not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_.:-+" for character in value)
        or ".." in value
    ):
        raise CamValidationError(f"{field_name} must be bounded version text")
    return value


def _sha256(value: Any, field_name: str) -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise CamValidationError(f"{field_name} must be a lowercase full SHA-256")
    return value


def _vec2(value: Any, field_name: str) -> Vec2:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise CamValidationError(f"{field_name} must contain two coordinates")
    return (_finite(value[0], field_name), _finite(value[1], field_name))


def _vec3(value: Any, field_name: str) -> Vec3:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise CamValidationError(f"{field_name} must contain three coordinates")
    return tuple(_finite(item, field_name) for item in value)  # type: ignore[return-value]


def _quat(value: Any, field_name: str) -> Quat:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise CamValidationError(f"{field_name} must contain four coordinates")
    result = tuple(_finite(item, field_name) for item in value)
    norm = math.sqrt(sum(item * item for item in result))
    if abs(norm - 1.0) > 1.0e-6:
        raise CamValidationError(f"{field_name} must be a unit quaternion")
    return result  # type: ignore[return-value]


def _strict_keys(value: Mapping[str, Any], allowed: set[str], field_name: str) -> None:
    extra = set(value) - allowed
    if extra:
        raise CamValidationError(f"{field_name} has unsupported fields: {sorted(extra)!r}")


def _polygon_area(loop: tuple[Vec2, ...]) -> float:
    return 0.5 * sum(
        left[0] * right[1] - right[0] * left[1]
        for left, right in zip(loop, (*loop[1:], loop[0]), strict=True)
    )


def _loop_edges(loop: tuple[Vec2, ...]) -> tuple[tuple[Vec2, Vec2], ...]:
    return tuple(zip(loop, (*loop[1:], loop[0]), strict=True))


def _orientation(left: Vec2, middle: Vec2, right: Vec2) -> float:
    return (middle[0] - left[0]) * (right[1] - left[1]) - (
        middle[1] - left[1]
    ) * (right[0] - left[0])


def _on_segment(point: Vec2, left: Vec2, right: Vec2) -> bool:
    return (
        min(left[0], right[0]) - 1e-12 <= point[0] <= max(left[0], right[0]) + 1e-12
        and min(left[1], right[1]) - 1e-12 <= point[1] <= max(left[1], right[1]) + 1e-12
        and abs(_orientation(left, right, point)) <= 1e-12
    )


def _segments_intersect(a: Vec2, b: Vec2, c: Vec2, d: Vec2) -> bool:
    orientations = (
        _orientation(a, b, c),
        _orientation(a, b, d),
        _orientation(c, d, a),
        _orientation(c, d, b),
    )
    if orientations[0] * orientations[1] < -1e-24 and orientations[2] * orientations[3] < -1e-24:
        return True
    return (
        (abs(orientations[0]) <= 1e-12 and _on_segment(c, a, b))
        or (abs(orientations[1]) <= 1e-12 and _on_segment(d, a, b))
        or (abs(orientations[2]) <= 1e-12 and _on_segment(a, c, d))
        or (abs(orientations[3]) <= 1e-12 and _on_segment(b, c, d))
    )


def _simple_loop(loop: tuple[Vec2, ...]) -> bool:
    edges = _loop_edges(loop)
    for first_index, (a, b) in enumerate(edges):
        for second_index, (c, d) in enumerate(edges[first_index + 1 :], first_index + 1):
            adjacent = second_index in {first_index + 1, (first_index - 1) % len(edges)}
            if not adjacent and _segments_intersect(a, b, c, d):
                return False
    return True


def _inside_loop(point: Vec2, loop: tuple[Vec2, ...]) -> bool:
    x, y = point
    inside = False
    for left, right in _loop_edges(loop):
        if _on_segment(point, left, right):
            return False
        if (left[1] > y) != (right[1] > y):
            crossing = (right[0] - left[0]) * (y - left[1]) / (right[1] - left[1]) + left[0]
            if x < crossing:
                inside = not inside
    return inside


def model_data(value: Any) -> Any:
    """Return JSON data for a frozen model without embedding implementation objects."""

    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "__dataclass_fields__"):
        return asdict(value)
    return value


def _freeze_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return MappingProxyType({str(key): _freeze_json(item) for key, item in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


@dataclass(frozen=True, slots=True)
class ManufacturingDisposition:
    approval_state: Literal["unapproved"] = "unapproved"
    machine_ready: Literal[False] = False
    human_manufacturing_approval_required: Literal[True] = True

    def __post_init__(self) -> None:
        if (
            self.approval_state != "unapproved"
            or self.machine_ready is not False
            or self.human_manufacturing_approval_required is not True
        ):
            raise CamValidationError("CAM disposition is permanently unapproved and not machine-ready")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ArtifactBinding:
    id: str
    kind: str
    sha256: str
    size_bytes: int
    generation: str
    coordinate_convention: Literal["right-handed-z-up"] = COORDINATE_CONVENTION

    def __post_init__(self) -> None:
        _identifier(self.id, "artifact id")
        _identifier(self.kind, "artifact kind")
        _sha256(self.sha256, "artifact sha256")
        _identifier(self.generation, "artifact generation")
        if self.coordinate_convention != COORDINATE_CONVENTION:
            raise CamValidationError("artifact coordinate convention must be right-handed Z-up")
        if isinstance(self.size_bytes, bool) or not 0 < self.size_bytes <= 64 * 1024 * 1024:
            raise CamValidationError("artifact size_bytes must be within 1..64 MiB")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> ArtifactBinding:
        _strict_keys(
            value,
            {"id", "kind", "sha256", "size_bytes", "generation", "coordinate_convention"},
            "artifact binding",
        )
        return cls(**dict(value))


@dataclass(frozen=True, slots=True)
class Bounds3D:
    minimum_mm: Vec3
    maximum_mm: Vec3

    def __post_init__(self) -> None:
        object.__setattr__(self, "minimum_mm", _vec3(self.minimum_mm, "bounds minimum"))
        object.__setattr__(self, "maximum_mm", _vec3(self.maximum_mm, "bounds maximum"))
        if any(high <= low for low, high in zip(self.minimum_mm, self.maximum_mm, strict=True)):
            raise CamValidationError("bounds maximum must exceed minimum on every axis")

    @property
    def dimensions_mm(self) -> Vec3:
        return tuple(
            high - low for low, high in zip(self.minimum_mm, self.maximum_mm, strict=True)
        )  # type: ignore[return-value]

    def contains(self, point: Vec3, tolerance_mm: float = 0.0) -> bool:
        return all(
            low - tolerance_mm <= item <= high + tolerance_mm
            for item, low, high in zip(point, self.minimum_mm, self.maximum_mm, strict=True)
        )

    def to_dict(self) -> dict[str, Any]:
        return {"minimum_mm": list(self.minimum_mm), "maximum_mm": list(self.maximum_mm)}

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> Bounds3D:
        _strict_keys(value, {"minimum_mm", "maximum_mm"}, "bounds")
        return cls(_vec3(value["minimum_mm"], "minimum_mm"), _vec3(value["maximum_mm"], "maximum_mm"))


@dataclass(frozen=True, slots=True)
class FrameTransform:
    id: str
    translation_mm: Vec3 = (0.0, 0.0, 0.0)
    rotation_quat_wxyz: Quat = (1.0, 0.0, 0.0, 0.0)

    def __post_init__(self) -> None:
        _identifier(self.id, "frame id")
        object.__setattr__(self, "translation_mm", _vec3(self.translation_mm, "translation_mm"))
        object.__setattr__(
            self,
            "rotation_quat_wxyz",
            _quat(self.rotation_quat_wxyz, "rotation_quat_wxyz"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "translation_mm": list(self.translation_mm),
            "rotation_quat_wxyz": list(self.rotation_quat_wxyz),
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> FrameTransform:
        _strict_keys(value, {"id", "translation_mm", "rotation_quat_wxyz"}, "frame")
        return cls(
            id=value["id"],
            translation_mm=_vec3(value.get("translation_mm", (0, 0, 0)), "translation_mm"),
            rotation_quat_wxyz=_quat(
                value.get("rotation_quat_wxyz", (1, 0, 0, 0)), "rotation_quat_wxyz"
            ),
        )


@dataclass(frozen=True, slots=True)
class MachineDefinition:
    id: str
    version: str
    digest: str
    axis_limits_mm: Bounds3D
    spindle_rpm_min: float
    spindle_rpm_max: float
    max_feed_mm_min: float
    rapid_mm_min: float
    coolant_modes: tuple[Literal["off", "flood", "mist", "through"], ...] = ("off",)
    supported_cycles: tuple[str, ...] = ("spot", "drill", "peck")

    def __post_init__(self) -> None:
        object.__setattr__(self, "coolant_modes", tuple(self.coolant_modes))
        object.__setattr__(self, "supported_cycles", tuple(self.supported_cycles))
        _identifier(self.id, "machine id")
        if not isinstance(self.axis_limits_mm, Bounds3D):
            raise CamValidationError("machine axis limits must be typed bounds")
        _version(self.version, "machine version")
        _sha256(self.digest, "machine digest")
        minimum = _finite(self.spindle_rpm_min, "spindle_rpm_min", minimum=0.0)
        maximum = _positive(self.spindle_rpm_max, "spindle_rpm_max")
        if maximum < minimum:
            raise CamValidationError("machine spindle range is inverted")
        _positive(self.max_feed_mm_min, "max_feed_mm_min")
        _positive(self.rapid_mm_min, "rapid_mm_min")
        if not self.coolant_modes or tuple(sorted(set(self.coolant_modes))) != self.coolant_modes:
            raise CamValidationError("machine coolant modes must be unique and sorted")
        allowed = {"off", "flood", "mist", "through"}
        if set(self.coolant_modes) - allowed:
            raise CamValidationError("machine has an unsupported coolant mode")
        if tuple(sorted(set(self.supported_cycles))) != self.supported_cycles:
            raise CamValidationError("machine supported cycles must be unique and sorted")
        if any(not isinstance(item, str) or not item for item in self.supported_cycles):
            raise CamValidationError("machine supported cycles must be non-empty text")

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "axis_limits_mm": self.axis_limits_mm.to_dict(),
            "coolant_modes": list(self.coolant_modes),
            "supported_cycles": list(self.supported_cycles),
        }


@dataclass(frozen=True, slots=True)
class MaterialFact:
    id: str
    version: str
    digest: str
    standard: bool | None = None
    provenance: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "provenance", tuple(self.provenance))
        _identifier(self.id, "material id")
        _version(self.version, "material version")
        _sha256(self.digest, "material digest")
        if self.standard is not None and not isinstance(self.standard, bool):
            raise CamValidationError("material standard must be boolean or unknown")
        if any(not isinstance(item, str) or not item for item in self.provenance):
            raise CamValidationError("material provenance must contain non-empty references")

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "provenance": list(self.provenance)}


@dataclass(frozen=True, slots=True)
class BoxStock:
    id: str
    bounds_wcs_mm: Bounds3D
    material_id: str
    digest: str

    def __post_init__(self) -> None:
        _identifier(self.id, "stock id")
        if not isinstance(self.bounds_wcs_mm, Bounds3D):
            raise CamValidationError("stock bounds must be typed bounds")
        _identifier(self.material_id, "stock material id")
        _sha256(self.digest, "stock digest")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "bounds_wcs_mm": self.bounds_wcs_mm.to_dict(),
            "material_id": self.material_id,
            "digest": self.digest,
        }


@dataclass(frozen=True, slots=True)
class Fixture:
    id: str
    bounds_wcs_mm: Bounds3D
    digest: str

    def __post_init__(self) -> None:
        _identifier(self.id, "fixture id")
        if not isinstance(self.bounds_wcs_mm, Bounds3D):
            raise CamValidationError("fixture bounds must be typed bounds")
        _sha256(self.digest, "fixture digest")

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "bounds_wcs_mm": self.bounds_wcs_mm.to_dict(), "digest": self.digest}


@dataclass(frozen=True, slots=True)
class HolderSection:
    offset_from_tip_mm: float
    length_mm: float
    diameter_mm: float

    def __post_init__(self) -> None:
        _finite(self.offset_from_tip_mm, "holder offset", minimum=0.0)
        _positive(self.length_mm, "holder length")
        _positive(self.diameter_mm, "holder diameter")


ToolKind = Literal["flat_end_mill", "drill", "spot_drill", "reamer", "tap"]


@dataclass(frozen=True, slots=True)
class CuttingTool:
    id: str
    version: str
    digest: str
    kind: ToolKind
    diameter_mm: float
    flute_length_mm: float
    overall_length_mm: float
    stickout_mm: float
    flute_count: int
    shank_diameter_mm: float
    holder_sections: tuple[HolderSection, ...]
    supported_operations: tuple[str, ...]
    standard: bool | None = None
    point_angle_deg: float | None = None
    corner_radius_mm: float = 0.0
    provenance: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "holder_sections", tuple(self.holder_sections))
        object.__setattr__(self, "supported_operations", tuple(self.supported_operations))
        object.__setattr__(self, "provenance", tuple(self.provenance))
        _identifier(self.id, "tool id")
        _version(self.version, "tool version")
        _sha256(self.digest, "tool digest")
        if self.kind not in {"flat_end_mill", "drill", "spot_drill", "reamer", "tap"}:
            raise CamValidationError("tool kind is unsupported")
        if any(not isinstance(section, HolderSection) for section in self.holder_sections):
            raise CamValidationError("tool holder representation is invalid")
        diameter = _positive(self.diameter_mm, "tool diameter")
        flute = _positive(self.flute_length_mm, "tool flute length")
        overall = _positive(self.overall_length_mm, "tool overall length")
        stickout = _positive(self.stickout_mm, "tool stickout")
        _positive(self.shank_diameter_mm, "tool shank diameter")
        if not flute <= stickout <= overall:
            raise CamValidationError("tool must satisfy flute_length <= stickout <= overall_length")
        if isinstance(self.flute_count, bool) or not 1 <= self.flute_count <= 64:
            raise CamValidationError("tool flute_count must be within 1..64")
        radius = _finite(self.corner_radius_mm, "corner radius", minimum=0.0)
        if radius > diameter / 2.0:
            raise CamValidationError("tool corner radius exceeds its radius")
        if self.kind in {"drill", "spot_drill"}:
            if self.point_angle_deg is None or not 1.0 <= _finite(
                self.point_angle_deg, "point angle"
            ) < 180.0:
                raise CamValidationError("drill tools require a point angle within 1..180 degrees")
        elif self.point_angle_deg is not None:
            raise CamValidationError("point angle applies only to drill and spot-drill tools")
        if not self.holder_sections:
            raise CamValidationError("tool requires an explicit holder representation")
        if tuple(sorted(self.holder_sections, key=lambda item: item.offset_from_tip_mm)) != (
            self.holder_sections
        ):
            raise CamValidationError("tool holder sections must be ordered from the tool tip")
        previous_end = stickout
        for section in self.holder_sections:
            if section.offset_from_tip_mm < previous_end - 1e-12:
                raise CamValidationError("tool holder sections overlap or begin below stickout")
            if section.offset_from_tip_mm + section.length_mm > overall + 1e-12:
                raise CamValidationError("tool holder section exceeds overall tool length")
            previous_end = section.offset_from_tip_mm + section.length_mm
        if not self.supported_operations or tuple(sorted(set(self.supported_operations))) != self.supported_operations:
            raise CamValidationError("tool supported_operations must be unique and sorted")
        if self.standard is not None and not isinstance(self.standard, bool):
            raise CamValidationError("tool standard must be boolean or unknown")

    @property
    def radius_mm(self) -> float:
        return self.diameter_mm / 2.0

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "holder_sections": [asdict(section) for section in self.holder_sections],
            "supported_operations": list(self.supported_operations),
            "provenance": list(self.provenance),
        }


@dataclass(frozen=True, slots=True)
class CuttingParameters:
    spindle_rpm: float
    cutting_feed_mm_min: float
    plunge_feed_mm_min: float
    coolant: Literal["off", "flood", "mist", "through"] = "off"

    def __post_init__(self) -> None:
        _positive(self.spindle_rpm, "spindle_rpm")
        _positive(self.cutting_feed_mm_min, "cutting_feed_mm_min")
        _positive(self.plunge_feed_mm_min, "plunge_feed_mm_min")
        if self.coolant not in {"off", "flood", "mist", "through"}:
            raise CamValidationError("cutting coolant mode is unsupported")


@dataclass(frozen=True, slots=True)
class HeightPolicy:
    stock_top_z_mm: float
    retract_z_mm: float
    safe_z_mm: float

    def __post_init__(self) -> None:
        top = _finite(self.stock_top_z_mm, "stock_top_z_mm")
        retract = _finite(self.retract_z_mm, "retract_z_mm")
        safe = _finite(self.safe_z_mm, "safe_z_mm")
        if not safe >= retract >= top:
            raise CamValidationError("height policy must satisfy safe_z >= retract_z >= stock_top_z")


@dataclass(frozen=True, slots=True)
class TolerancePolicy:
    path_tolerance_mm: float
    simulation_resolution_mm: float
    finish_allowance_mm: float = 0.0

    def __post_init__(self) -> None:
        _positive(self.path_tolerance_mm, "path_tolerance_mm")
        _positive(self.simulation_resolution_mm, "simulation_resolution_mm")
        _finite(self.finish_allowance_mm, "finish_allowance_mm", minimum=0.0)


@dataclass(frozen=True, slots=True)
class PostprocessorDefinition:
    id: str
    version: str
    digest: str
    dialect: Literal["lattice-neutral-gcode-v1"] = "lattice-neutral-gcode-v1"
    supported_motion: tuple[str, ...] = ("arc", "feed", "helix", "plunge", "rapid")
    supported_cycles: tuple[str, ...] = ("drill", "peck", "spot")
    metric_only: Literal[True] = True
    absolute_only: Literal[True] = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "supported_motion", tuple(self.supported_motion))
        object.__setattr__(self, "supported_cycles", tuple(self.supported_cycles))
        _identifier(self.id, "postprocessor id")
        _version(self.version, "postprocessor version")
        _sha256(self.digest, "postprocessor digest")
        if (
            self.dialect != "lattice-neutral-gcode-v1"
            or self.metric_only is not True
            or self.absolute_only is not True
        ):
            raise CamValidationError("postprocessor must use the metric absolute neutral dialect")
        if tuple(sorted(set(self.supported_motion))) != self.supported_motion:
            raise CamValidationError("postprocessor motion capabilities must be sorted and unique")
        if tuple(sorted(set(self.supported_cycles))) != self.supported_cycles:
            raise CamValidationError("postprocessor cycle capabilities must be sorted and unique")

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "supported_motion": list(self.supported_motion),
            "supported_cycles": list(self.supported_cycles),
        }


@dataclass(frozen=True, slots=True)
class CamCatalog:
    """Immutable host-owned definitions resolved by exact ID/version/digest."""

    machines: tuple[MachineDefinition, ...]
    tools: tuple[CuttingTool, ...]
    materials: tuple[MaterialFact, ...]
    postprocessors: tuple[PostprocessorDefinition, ...]

    def __post_init__(self) -> None:
        for name in ("machines", "tools", "materials", "postprocessors"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
        for entries, label, expected in (
            (self.machines, "machine", MachineDefinition),
            (self.tools, "tool", CuttingTool),
            (self.materials, "material", MaterialFact),
            (self.postprocessors, "postprocessor", PostprocessorDefinition),
        ):
            if not entries or len(entries) > 1_024:
                raise CamValidationError(f"CAM {label} catalog must contain 1..1024 entries")
            if any(not isinstance(entry, expected) for entry in entries):
                raise CamValidationError(f"CAM {label} catalog contains an invalid entry")
            keys = [(entry.id, entry.version) for entry in entries]
            if len(set(keys)) != len(keys):
                raise CamValidationError(f"CAM {label} catalog contains a duplicate version")

    @staticmethod
    def _resolve(entries: tuple[Any, ...], identifier: str, version: str, digest: str, label: str) -> Any:
        _identifier(identifier, f"{label} catalog id")
        _version(version, f"{label} catalog version")
        _sha256(digest, f"{label} catalog digest")
        for entry in entries:
            if entry.id == identifier and entry.version == version and entry.digest == digest:
                return entry
        raise CamValidationError(f"unknown or digest-mismatched CAM {label} definition")

    def resolve_machine(self, identifier: str, version: str, digest: str) -> MachineDefinition:
        return self._resolve(self.machines, identifier, version, digest, "machine")

    def resolve_tool(self, identifier: str, version: str, digest: str) -> CuttingTool:
        return self._resolve(self.tools, identifier, version, digest, "tool")

    def resolve_material(self, identifier: str, version: str, digest: str) -> MaterialFact:
        return self._resolve(self.materials, identifier, version, digest, "material")

    def resolve_postprocessor(
        self, identifier: str, version: str, digest: str
    ) -> PostprocessorDefinition:
        return self._resolve(self.postprocessors, identifier, version, digest, "postprocessor")

    @property
    def digest(self) -> str:
        return digest_data(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "machines": [entry.to_dict() for entry in self.machines],
            "tools": [entry.to_dict() for entry in self.tools],
            "materials": [entry.to_dict() for entry in self.materials],
            "postprocessors": [entry.to_dict() for entry in self.postprocessors],
        }


@dataclass(frozen=True, slots=True)
class MachiningRegion:
    id: str
    source_artifact_id: str
    source_sha256: str
    frame_id: str
    plane_origin_mm: Vec3
    plane_normal: Vec3
    x_axis: Vec3
    outer_loop_uv_mm: tuple[Vec2, ...]
    island_loops_uv_mm: tuple[tuple[Vec2, ...], ...] = ()
    measurement_digest: str = ""

    def __post_init__(self) -> None:
        _identifier(self.id, "region id")
        _identifier(self.source_artifact_id, "region source artifact id")
        _sha256(self.source_sha256, "region source sha256")
        _identifier(self.frame_id, "region frame id")
        object.__setattr__(self, "plane_origin_mm", _vec3(self.plane_origin_mm, "plane origin"))
        normal = _vec3(self.plane_normal, "plane normal")
        x_axis = _vec3(self.x_axis, "plane x axis")
        normal_length = math.sqrt(sum(item * item for item in normal))
        x_length = math.sqrt(sum(item * item for item in x_axis))
        if abs(normal_length - 1.0) > 1e-6 or abs(x_length - 1.0) > 1e-6:
            raise CamValidationError("region plane axes must be unit vectors")
        if abs(sum(left * right for left, right in zip(normal, x_axis, strict=True))) > 1e-6:
            raise CamValidationError("region plane axes must be perpendicular")
        object.__setattr__(self, "plane_normal", normal)
        object.__setattr__(self, "x_axis", x_axis)
        raw_loops = (self.outer_loop_uv_mm, *self.island_loops_uv_mm)
        normalized: list[tuple[Vec2, ...]] = []
        for raw_loop in raw_loops:
            loop = tuple(_vec2(point, "region point") for point in raw_loop)
            if len(loop) > 3 and loop[0] == loop[-1]:
                loop = loop[:-1]
            normalized.append(loop)
        normalized_loops = tuple(normalized)
        if not normalized_loops or not 3 <= len(normalized_loops[0]) <= MAX_REGION_POINTS:
            raise CamValidationError("region outer loop has an invalid point count")
        if sum(len(loop) for loop in normalized_loops) > MAX_REGION_POINTS:
            raise CamValidationError("region loops exceed the point bound")
        if any(
            len(loop) < 3
            or len(set(loop)) != len(loop)
            or abs(_polygon_area(loop)) <= 1e-12
            or not _simple_loop(loop)
            for loop in normalized_loops
        ):
            raise CamValidationError("region loops must be non-degenerate polygons")
        outer = normalized_loops[0]
        islands = normalized_loops[1:]
        for island in islands:
            if not all(_inside_loop(point, outer) for point in island):
                raise CamValidationError("region island must be strictly inside the outer loop")
            if any(
                _segments_intersect(a, b, c, d)
                for a, b in _loop_edges(outer)
                for c, d in _loop_edges(island)
            ):
                raise CamValidationError("region island intersects the outer loop")
        for index, island in enumerate(islands):
            for other in islands[index + 1 :]:
                if (
                    any(
                        _segments_intersect(a, b, c, d)
                        for a, b in _loop_edges(island)
                        for c, d in _loop_edges(other)
                    )
                    or _inside_loop(island[0], other)
                    or _inside_loop(other[0], island)
                ):
                    raise CamValidationError("region islands intersect or overlap")
        object.__setattr__(self, "outer_loop_uv_mm", normalized_loops[0])
        object.__setattr__(self, "island_loops_uv_mm", normalized_loops[1:])
        if not self.measurement_digest:
            digest = digest_data(
                {
                    "source_sha256": self.source_sha256,
                    "frame_id": self.frame_id,
                    "plane_origin_mm": self.plane_origin_mm,
                    "plane_normal": self.plane_normal,
                    "x_axis": self.x_axis,
                    "outer_loop_uv_mm": self.outer_loop_uv_mm,
                    "island_loops_uv_mm": self.island_loops_uv_mm,
                }
            )
            object.__setattr__(self, "measurement_digest", digest)
        else:
            _sha256(self.measurement_digest, "region measurement digest")

    @property
    def bounds_uv_mm(self) -> tuple[float, float, float, float]:
        xs = [point[0] for point in self.outer_loop_uv_mm]
        ys = [point[1] for point in self.outer_loop_uv_mm]
        return min(xs), min(ys), max(xs), max(ys)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "source_artifact_id": self.source_artifact_id,
            "source_sha256": self.source_sha256,
            "frame_id": self.frame_id,
            "plane_origin_mm": list(self.plane_origin_mm),
            "plane_normal": list(self.plane_normal),
            "x_axis": list(self.x_axis),
            "outer_loop_uv_mm": [list(point) for point in self.outer_loop_uv_mm],
            "island_loops_uv_mm": [
                [list(point) for point in loop] for loop in self.island_loops_uv_mm
            ],
            "measurement_digest": self.measurement_digest,
        }


@dataclass(frozen=True, slots=True)
class TargetDefinition:
    """A declared voxelizable target: occupied boxes minus explicit void boxes."""

    id: str
    digest: str
    occupied_boxes_wcs_mm: tuple[Bounds3D, ...]
    void_boxes_wcs_mm: tuple[Bounds3D, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "occupied_boxes_wcs_mm", tuple(self.occupied_boxes_wcs_mm))
        object.__setattr__(self, "void_boxes_wcs_mm", tuple(self.void_boxes_wcs_mm))
        _identifier(self.id, "target id")
        _sha256(self.digest, "target digest")
        if not self.occupied_boxes_wcs_mm or len(self.occupied_boxes_wcs_mm) > 1_024:
            raise CamValidationError("target requires 1..1024 occupied boxes")
        if any(
            not isinstance(box, Bounds3D)
            for box in (*self.occupied_boxes_wcs_mm, *self.void_boxes_wcs_mm)
        ):
            raise CamValidationError("target boxes must be typed bounds")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "digest": self.digest,
            "occupied_boxes_wcs_mm": [box.to_dict() for box in self.occupied_boxes_wcs_mm],
            "void_boxes_wcs_mm": [box.to_dict() for box in self.void_boxes_wcs_mm],
        }


@dataclass(frozen=True, slots=True)
class CamWorkspace:
    id: str
    generation: str
    source_geometry: ArtifactBinding
    machine: MachineDefinition
    stock: BoxStock
    wcs: FrameTransform
    fixtures: tuple[Fixture, ...]
    tools: tuple[CuttingTool, ...]
    material: MaterialFact
    postprocessor: PostprocessorDefinition
    regions: tuple[MachiningRegion, ...]
    heights: HeightPolicy
    tolerances: TolerancePolicy
    target: TargetDefinition | None = None
    process_capability_tolerance_mm: float | None = None
    functional_tolerance_plus_mm: float | None = None
    functional_tolerance_minus_mm: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "fixtures", tuple(self.fixtures))
        object.__setattr__(self, "tools", tuple(self.tools))
        object.__setattr__(self, "regions", tuple(self.regions))
        _identifier(self.id, "workspace id")
        _identifier(self.generation, "workspace generation")
        for value, expected, label in (
            (self.source_geometry, ArtifactBinding, "source geometry"),
            (self.machine, MachineDefinition, "machine"),
            (self.stock, BoxStock, "stock"),
            (self.wcs, FrameTransform, "WCS"),
            (self.material, MaterialFact, "material"),
            (self.postprocessor, PostprocessorDefinition, "postprocessor"),
            (self.heights, HeightPolicy, "height policy"),
            (self.tolerances, TolerancePolicy, "tolerance policy"),
        ):
            if not isinstance(value, expected):
                raise CamValidationError(f"workspace {label} must be a typed CAM fact")
        if self.target is not None and not isinstance(self.target, TargetDefinition):
            raise CamValidationError("workspace target must be a typed target fact")
        if self.source_geometry.generation != self.generation:
            raise CamValidationError("workspace source generation is stale")
        if self.stock.material_id != self.material.id:
            raise CamValidationError("workspace stock material does not match material fact")
        if len(self.fixtures) > MAX_FIXTURES or not 1 <= len(self.tools) <= MAX_TOOLS:
            raise CamValidationError("workspace fixture/tool collection exceeds bounds")
        if any(not isinstance(item, Fixture) for item in self.fixtures):
            raise CamValidationError("workspace fixtures must be typed fixture facts")
        if any(not isinstance(item, CuttingTool) for item in self.tools):
            raise CamValidationError("workspace tools must be typed cutting-tool facts")
        if any(not isinstance(item, MachiningRegion) for item in self.regions):
            raise CamValidationError("workspace regions must be typed measured regions")
        for values, label in (
            (self.fixtures, "fixture"),
            (self.tools, "tool"),
            (self.regions, "region"),
        ):
            identifiers = [item.id for item in values]
            if len(set(identifiers)) != len(identifiers):
                raise CamValidationError(f"workspace has duplicate {label} ids")
        if not self.regions:
            raise CamValidationError("workspace requires at least one measured machining region")
        if any(
            region.source_artifact_id != self.source_geometry.id
            or region.source_sha256 != self.source_geometry.sha256
            for region in self.regions
        ):
            raise CamValidationError("workspace region is not bound to the selected source artifact")
        if any(region.frame_id != self.wcs.id for region in self.regions):
            raise CamValidationError("workspace region frame does not match the selected WCS")
        if self.target is not None:
            tolerance = self.tolerances.path_tolerance_mm
            stock_bounds = self.stock.bounds_wcs_mm
            for box in (*self.target.occupied_boxes_wcs_mm, *self.target.void_boxes_wcs_mm):
                if not stock_bounds.contains(box.minimum_mm, tolerance) or not stock_bounds.contains(
                    box.maximum_mm, tolerance
                ):
                    raise CamValidationError("workspace target extends outside declared stock")
        for optional, name in (
            (self.process_capability_tolerance_mm, "process capability"),
            (self.functional_tolerance_plus_mm, "functional plus tolerance"),
            (self.functional_tolerance_minus_mm, "functional minus tolerance"),
        ):
            if optional is not None:
                _finite(optional, name, minimum=0.0)
        stock_top = self.stock.bounds_wcs_mm.maximum_mm[2]
        if abs(stock_top - self.heights.stock_top_z_mm) > self.tolerances.path_tolerance_mm:
            raise CamValidationError("height policy stock top does not match stock bounds")

    @property
    def digest(self) -> str:
        return digest_data(self.to_dict())

    def tool(self, tool_id: str) -> CuttingTool:
        for tool in self.tools:
            if tool.id == tool_id:
                return tool
        raise CamValidationError("unknown cutting tool")

    def region(self, region_id: str) -> MachiningRegion:
        for region in self.regions:
            if region.id == region_id:
                return region
        raise CamValidationError("unknown machining region")

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "generation": self.generation,
            "source_geometry": self.source_geometry.to_dict(),
            "machine": self.machine.to_dict(),
            "stock": self.stock.to_dict(),
            "wcs": self.wcs.to_dict(),
            "fixtures": [item.to_dict() for item in self.fixtures],
            "tools": [item.to_dict() for item in self.tools],
            "material": self.material.to_dict(),
            "postprocessor": self.postprocessor.to_dict(),
            "regions": [item.to_dict() for item in self.regions],
            "heights": asdict(self.heights),
            "tolerances": asdict(self.tolerances),
            "target": None if self.target is None else self.target.to_dict(),
            "process_capability_tolerance_mm": self.process_capability_tolerance_mm,
            "functional_tolerance_plus_mm": self.functional_tolerance_plus_mm,
            "functional_tolerance_minus_mm": self.functional_tolerance_minus_mm,
        }


@dataclass(frozen=True, slots=True)
class OperationBase:
    operation_id: str
    tool_id: str
    region_id: str
    top_z_mm: float
    bottom_z_mm: float
    parameters: CuttingParameters

    def __post_init__(self) -> None:
        _identifier(self.operation_id, "operation id")
        _identifier(self.tool_id, "operation tool id")
        _identifier(self.region_id, "operation region id")
        if not isinstance(self.parameters, CuttingParameters):
            raise CamValidationError("operation cutting parameters must be typed")
        top = _finite(self.top_z_mm, "operation top_z_mm")
        bottom = _finite(self.bottom_z_mm, "operation bottom_z_mm")
        if bottom >= top:
            raise CamValidationError("operation bottom_z_mm must be below top_z_mm")


@dataclass(frozen=True, slots=True)
class FaceOperation(OperationBase):
    kind: Literal["face"] = "face"
    strategy: Literal["parallel", "zigzag"] = "zigzag"
    stepover_mm: float = 1.0
    stock_allowance_mm: float = 0.0
    lead_in_mm: float = 1.0
    lead_out_mm: float = 1.0

    def __post_init__(self) -> None:
        OperationBase.__post_init__(self)
        if self.kind != "face" or self.strategy not in {"parallel", "zigzag"}:
            raise CamValidationError("face operation kind or strategy is unsupported")
        _positive(self.stepover_mm, "face stepover")
        _finite(self.stock_allowance_mm, "face stock allowance", minimum=0.0)
        _positive(self.lead_in_mm, "face lead in")
        _positive(self.lead_out_mm, "face lead out")


@dataclass(frozen=True, slots=True)
class Adaptive2DOperation(OperationBase):
    kind: Literal["adaptive_2d"] = "adaptive_2d"
    optimal_load_mm: float = 1.0
    maximum_engagement_degrees: float = 90.0
    stepdown_mm: float = 1.0
    entry_strategy: Literal["helix", "ramp"] = "ramp"
    rest_from_operation_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        OperationBase.__post_init__(self)
        object.__setattr__(self, "rest_from_operation_ids", tuple(self.rest_from_operation_ids))
        if self.kind != "adaptive_2d" or self.entry_strategy not in {"helix", "ramp"}:
            raise CamValidationError("adaptive operation kind or entry strategy is unsupported")
        _positive(self.optimal_load_mm, "adaptive optimal load")
        engagement = _finite(self.maximum_engagement_degrees, "maximum engagement")
        if not 0.0 < engagement <= 180.0:
            raise CamValidationError("adaptive maximum engagement must be within 0..180")
        _positive(self.stepdown_mm, "adaptive stepdown")
        if len(set(self.rest_from_operation_ids)) != len(self.rest_from_operation_ids):
            raise CamValidationError("adaptive rest operation ids must be unique")
        for identifier in self.rest_from_operation_ids:
            _identifier(identifier, "rest operation id")


@dataclass(frozen=True, slots=True)
class Pocket2DOperation(OperationBase):
    kind: Literal["pocket_2d"] = "pocket_2d"
    pattern: Literal["offset", "spiral"] = "offset"
    stepdown_mm: float = 1.0
    stepover_mm: float = 1.0
    finish_allowance_mm: float = 0.0
    finish_pass: bool = True

    def __post_init__(self) -> None:
        OperationBase.__post_init__(self)
        if self.kind != "pocket_2d" or self.pattern not in {"offset", "spiral"}:
            raise CamValidationError("pocket operation kind or pattern is unsupported")
        _positive(self.stepdown_mm, "pocket stepdown")
        _positive(self.stepover_mm, "pocket stepover")
        _finite(self.finish_allowance_mm, "pocket finish allowance", minimum=0.0)
        if not isinstance(self.finish_pass, bool):
            raise CamValidationError("pocket finish_pass must be boolean")


@dataclass(frozen=True, slots=True)
class Tab:
    fraction: float
    width_mm: float
    height_mm: float

    def __post_init__(self) -> None:
        fraction = _finite(self.fraction, "tab fraction")
        if not 0.0 <= fraction < 1.0:
            raise CamValidationError("tab fraction must be within [0, 1)")
        _positive(self.width_mm, "tab width")
        _positive(self.height_mm, "tab height")


@dataclass(frozen=True, slots=True)
class ContourOperation(OperationBase):
    kind: Literal["contour"] = "contour"
    side: Literal["inside", "outside"] = "outside"
    compensation: Literal["computer", "controller"] = "computer"
    stepdown_mm: float = 1.0
    finish_allowance_mm: float = 0.0
    finish_pass: bool = True
    lead_in_mm: float = 1.0
    lead_out_mm: float = 1.0
    tabs: tuple[Tab, ...] = ()

    def __post_init__(self) -> None:
        OperationBase.__post_init__(self)
        object.__setattr__(self, "tabs", tuple(self.tabs))
        if (
            self.kind != "contour"
            or self.side not in {"inside", "outside"}
            or self.compensation not in {"computer", "controller"}
        ):
            raise CamValidationError("contour kind, side, or compensation is unsupported")
        _positive(self.stepdown_mm, "contour stepdown")
        _finite(self.finish_allowance_mm, "contour finish allowance", minimum=0.0)
        _positive(self.lead_in_mm, "contour lead in")
        _positive(self.lead_out_mm, "contour lead out")
        if not isinstance(self.finish_pass, bool):
            raise CamValidationError("contour finish_pass must be boolean")
        if len(self.tabs) > 128:
            raise CamValidationError("contour tab count exceeds bound")
        if any(not isinstance(tab, Tab) for tab in self.tabs):
            raise CamValidationError("contour tabs must be typed tab facts")


@dataclass(frozen=True, slots=True)
class HoleLocation:
    id: str
    center_uv_mm: Vec2

    def __post_init__(self) -> None:
        _identifier(self.id, "hole id")
        object.__setattr__(self, "center_uv_mm", _vec2(self.center_uv_mm, "hole center"))


@dataclass(frozen=True, slots=True)
class BoreOperation(OperationBase):
    kind: Literal["bore"] = "bore"
    holes: tuple[HoleLocation, ...] = ()
    final_diameter_mm: float = 1.0
    interpolation: Literal["helical", "circular"] = "helical"
    pitch_mm: float = 1.0
    finish_allowance_mm: float = 0.0
    finish_pass: bool = True

    def __post_init__(self) -> None:
        OperationBase.__post_init__(self)
        object.__setattr__(self, "holes", tuple(self.holes))
        if self.kind != "bore" or self.interpolation not in {"helical", "circular"}:
            raise CamValidationError("bore kind or interpolation is unsupported")
        if not 1 <= len(self.holes) <= MAX_HOLES:
            raise CamValidationError("bore requires a bounded non-empty hole list")
        if any(not isinstance(hole, HoleLocation) for hole in self.holes):
            raise CamValidationError("bore holes must be typed hole locations")
        if len({hole.id for hole in self.holes}) != len(self.holes):
            raise CamValidationError("bore hole ids must be unique")
        _positive(self.final_diameter_mm, "bore final diameter")
        _positive(self.pitch_mm, "bore pitch")
        _finite(self.finish_allowance_mm, "bore finish allowance", minimum=0.0)
        if not isinstance(self.finish_pass, bool):
            raise CamValidationError("bore finish_pass must be boolean")


@dataclass(frozen=True, slots=True)
class DrillOperation(OperationBase):
    kind: Literal["drill"] = "drill"
    holes: tuple[HoleLocation, ...] = ()
    cycle: Literal["spot", "drill", "peck", "tap", "ream"] = "drill"
    ordering: Literal["input", "lexicographic", "nearest"] = "lexicographic"
    peck_depth_mm: float | None = None
    full_retract_each_peck: bool = True

    def __post_init__(self) -> None:
        OperationBase.__post_init__(self)
        object.__setattr__(self, "holes", tuple(self.holes))
        if (
            self.kind != "drill"
            or self.cycle not in {"spot", "drill", "peck", "tap", "ream"}
            or self.ordering not in {"input", "lexicographic", "nearest"}
        ):
            raise CamValidationError("drill kind, cycle, or ordering is unsupported")
        if not 1 <= len(self.holes) <= MAX_HOLES:
            raise CamValidationError("drill requires a bounded non-empty hole list")
        if any(not isinstance(hole, HoleLocation) for hole in self.holes):
            raise CamValidationError("drill holes must be typed hole locations")
        if len({hole.id for hole in self.holes}) != len(self.holes):
            raise CamValidationError("drill hole ids must be unique")
        if self.cycle == "peck":
            if self.peck_depth_mm is None:
                raise CamValidationError("peck drilling requires peck_depth_mm")
            _positive(self.peck_depth_mm, "peck depth")
        elif self.peck_depth_mm is not None:
            raise CamValidationError("peck_depth_mm applies only to peck drilling")
        if not isinstance(self.full_retract_each_peck, bool):
            raise CamValidationError("full_retract_each_peck must be boolean")


Operation: TypeAlias = (
    FaceOperation
    | Adaptive2DOperation
    | Pocket2DOperation
    | ContourOperation
    | BoreOperation
    | DrillOperation
)


MotionKind = Literal["rapid", "feed", "plunge", "arc", "helix"]


@dataclass(frozen=True, slots=True)
class Motion:
    sequence: int
    kind: MotionKind
    operation_id: str
    tool_id: str
    start_mm: Vec3
    end_mm: Vec3
    feed_mm_min: float | None = None
    center_mm: Vec3 | None = None
    clockwise: bool | None = None
    turns: float = 0.0
    phase: str = "rough"

    def __post_init__(self) -> None:
        if isinstance(self.sequence, bool) or not 0 <= self.sequence < MAX_MOTIONS:
            raise CamValidationError("motion sequence is outside the bound")
        _identifier(self.operation_id, "motion operation id")
        _identifier(self.tool_id, "motion tool id")
        if self.kind not in {"rapid", "feed", "plunge", "arc", "helix"}:
            raise CamValidationError("motion kind is unsupported")
        _identifier(self.phase, "motion phase")
        object.__setattr__(self, "start_mm", _vec3(self.start_mm, "motion start"))
        object.__setattr__(self, "end_mm", _vec3(self.end_mm, "motion end"))
        if self.kind == "rapid":
            if self.feed_mm_min is not None:
                raise CamValidationError("rapid motion must not carry a feed rate")
        elif self.feed_mm_min is None:
            raise CamValidationError("cutting motion requires an explicit feed rate")
        else:
            _positive(self.feed_mm_min, "motion feed")
        if self.kind in {"arc", "helix"}:
            if self.center_mm is None or self.clockwise is None:
                raise CamValidationError("arc/helix requires center and direction")
            object.__setattr__(self, "center_mm", _vec3(self.center_mm, "motion center"))
            _positive(self.turns, "arc/helix turns")
            start_radius = math.dist(self.start_mm[:2], self.center_mm[:2])
            end_radius = math.dist(self.end_mm[:2], self.center_mm[:2])
            if start_radius <= 1e-12 or abs(start_radius - end_radius) > 1e-6:
                raise CamValidationError("arc/helix start and end must share a non-zero radius")
        elif self.center_mm is not None or self.clockwise is not None or self.turns != 0.0:
            raise CamValidationError("linear motion must not carry arc metadata")

    def to_dict(self) -> dict[str, Any]:
        return {
            "sequence": self.sequence,
            "kind": self.kind,
            "operation_id": self.operation_id,
            "tool_id": self.tool_id,
            "start_mm": list(self.start_mm),
            "end_mm": list(self.end_mm),
            "feed_mm_min": self.feed_mm_min,
            "center_mm": None if self.center_mm is None else list(self.center_mm),
            "clockwise": self.clockwise,
            "turns": self.turns,
            "phase": self.phase,
        }


@dataclass(frozen=True, slots=True)
class OperationRecord:
    id: str
    kind: str
    tool_id: str
    region_id: str
    order: int
    digest: str
    parameters: Mapping[str, Any]

    def __post_init__(self) -> None:
        _identifier(self.id, "operation record id")
        _identifier(self.kind, "operation record kind")
        _identifier(self.tool_id, "operation record tool id")
        _identifier(self.region_id, "operation record region id")
        if isinstance(self.order, bool) or not 0 <= self.order < MAX_OPERATIONS:
            raise CamValidationError("operation order is outside the bound")
        _sha256(self.digest, "operation record digest")
        canonical_json(self.parameters)
        object.__setattr__(self, "parameters", _freeze_json(self.parameters))

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "tool_id": self.tool_id,
            "region_id": self.region_id,
            "order": self.order,
            "digest": self.digest,
            "parameters": _thaw_json(self.parameters),
        }


@dataclass(frozen=True, slots=True)
class ToolpathPlan:
    schema_version: Literal[1]
    workspace_id: str
    workspace_digest: str
    generation: str
    operations: tuple[OperationRecord, ...]
    motions: tuple[Motion, ...]
    source_digests: tuple[str, ...]
    assumptions: tuple[str, ...]
    disposition: ManufacturingDisposition = field(default_factory=ManufacturingDisposition)

    def __post_init__(self) -> None:
        object.__setattr__(self, "operations", tuple(self.operations))
        object.__setattr__(self, "motions", tuple(self.motions))
        object.__setattr__(self, "source_digests", tuple(self.source_digests))
        object.__setattr__(self, "assumptions", tuple(self.assumptions))
        if self.schema_version != 1:
            raise CamValidationError("unsupported CAM plan schema version")
        if not isinstance(self.disposition, ManufacturingDisposition):
            raise CamValidationError("plan disposition must be the immutable CAM disposition")
        _identifier(self.workspace_id, "plan workspace id")
        _sha256(self.workspace_digest, "plan workspace digest")
        _identifier(self.generation, "plan generation")
        if len(self.operations) > MAX_OPERATIONS or len(self.motions) > MAX_MOTIONS:
            raise CamValidationError("plan exceeds operation or motion bounds")
        if any(not isinstance(item, OperationRecord) for item in self.operations):
            raise CamValidationError("plan operations must be typed records")
        if any(not isinstance(item, Motion) for item in self.motions):
            raise CamValidationError("plan motions must be typed motion records")
        if any(not isinstance(item, str) or not item for item in self.assumptions):
            raise CamValidationError("plan assumptions must be non-empty text")
        if [item.order for item in self.operations] != list(range(len(self.operations))):
            raise CamValidationError("plan operation order must be contiguous and explicit")
        if len({item.id for item in self.operations}) != len(self.operations):
            raise CamValidationError("plan operation ids must be unique")
        if [item.sequence for item in self.motions] != list(range(len(self.motions))):
            raise CamValidationError("plan motion sequence must be contiguous")
        operation_ids = {item.id for item in self.operations}
        if any(motion.operation_id not in operation_ids for motion in self.motions):
            raise CamValidationError("plan motion references an unknown operation")
        for digest in self.source_digests:
            _sha256(digest, "plan source digest")

    @property
    def sha256(self) -> str:
        return digest_data(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "workspace_id": self.workspace_id,
            "workspace_digest": self.workspace_digest,
            "generation": self.generation,
            "operations": [item.to_dict() for item in self.operations],
            "motions": [item.to_dict() for item in self.motions],
            "source_digests": list(self.source_digests),
            "assumptions": list(self.assumptions),
            "disposition": self.disposition.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class SimulationIssue:
    code: str
    severity: Literal["hard", "warning", "unknown"]
    message: str
    motion_sequence: int | None = None
    entity_id: str | None = None
    position_mm: Vec3 | None = None

    def __post_init__(self) -> None:
        _identifier(self.code, "simulation issue code")
        if self.severity not in {"hard", "warning", "unknown"}:
            raise CamValidationError("simulation issue severity is unsupported")
        if not isinstance(self.message, str) or not 1 <= len(self.message) <= 1_000:
            raise CamValidationError("simulation issue message must be bounded")
        if self.position_mm is not None:
            object.__setattr__(self, "position_mm", _vec3(self.position_mm, "issue position"))
        if self.motion_sequence is not None and (
            isinstance(self.motion_sequence, bool)
            or not 0 <= self.motion_sequence < MAX_MOTIONS
        ):
            raise CamValidationError("simulation issue motion sequence is outside the bound")
        if self.entity_id is not None:
            _identifier(self.entity_id, "simulation issue entity id")

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "position_mm": None if self.position_mm is None else list(self.position_mm),
        }


@dataclass(frozen=True, slots=True)
class SimulationReport:
    schema_version: Literal[1]
    workspace_id: str
    workspace_digest: str
    plan_sha256: str
    generation: str
    resolution_mm: float
    grid_dimensions: tuple[int, int, int]
    initial_stock_voxels: int
    removed_voxels: int
    remaining_stock_voxels: int | None
    gouged_target_voxels: int | None
    volume_error_bound_mm3: float
    rapid_path_mm: float
    feed_path_mm: float
    plunge_path_mm: float
    estimated_motion_time_s: float | None
    assumptions: tuple[str, ...]
    issues: tuple[SimulationIssue, ...]
    replay_digest: str
    disposition: ManufacturingDisposition = field(default_factory=ManufacturingDisposition)

    def __post_init__(self) -> None:
        object.__setattr__(self, "grid_dimensions", tuple(self.grid_dimensions))
        object.__setattr__(self, "assumptions", tuple(self.assumptions))
        object.__setattr__(self, "issues", tuple(self.issues))
        if self.schema_version != 1:
            raise CamValidationError("unsupported CAM simulation schema version")
        if not isinstance(self.disposition, ManufacturingDisposition):
            raise CamValidationError("simulation disposition must be the immutable CAM disposition")
        _identifier(self.workspace_id, "simulation workspace id")
        _sha256(self.workspace_digest, "simulation workspace digest")
        _sha256(self.plan_sha256, "simulation plan digest")
        _identifier(self.generation, "simulation generation")
        _positive(self.resolution_mm, "simulation resolution")
        if any(isinstance(item, bool) or item <= 0 for item in self.grid_dimensions):
            raise CamValidationError("simulation grid dimensions must be positive integers")
        if math.prod(self.grid_dimensions) > MAX_VOXELS:
            raise CamValidationError("simulation grid exceeds voxel bound")
        for value, name, allow_none in (
            (self.initial_stock_voxels, "initial stock voxels", False),
            (self.removed_voxels, "removed voxels", False),
            (self.remaining_stock_voxels, "remaining stock voxels", True),
            (self.gouged_target_voxels, "gouged target voxels", True),
        ):
            if value is None and allow_none:
                continue
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise CamValidationError(f"simulation {name} must be a non-negative integer")
        for value, name in (
            (self.volume_error_bound_mm3, "volume error bound"),
            (self.rapid_path_mm, "rapid path"),
            (self.feed_path_mm, "feed path"),
            (self.plunge_path_mm, "plunge path"),
        ):
            _finite(value, name, minimum=0.0)
        if self.estimated_motion_time_s is not None:
            _finite(self.estimated_motion_time_s, "estimated motion time", minimum=0.0)
        if any(not isinstance(item, str) or not item for item in self.assumptions):
            raise CamValidationError("simulation assumptions must be non-empty text")
        if any(not isinstance(item, SimulationIssue) for item in self.issues):
            raise CamValidationError("simulation issues must be typed issue records")
        _sha256(self.replay_digest, "simulation replay digest")

    @property
    def safe(self) -> bool:
        return not any(issue.severity in {"hard", "unknown"} for issue in self.issues)

    @property
    def sha256(self) -> str:
        return digest_data(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "workspace_id": self.workspace_id,
            "workspace_digest": self.workspace_digest,
            "plan_sha256": self.plan_sha256,
            "generation": self.generation,
            "resolution_mm": self.resolution_mm,
            "grid_dimensions": list(self.grid_dimensions),
            "initial_stock_voxels": self.initial_stock_voxels,
            "removed_voxels": self.removed_voxels,
            "remaining_stock_voxels": self.remaining_stock_voxels,
            "gouged_target_voxels": self.gouged_target_voxels,
            "volume_error_bound_mm3": self.volume_error_bound_mm3,
            "rapid_path_mm": self.rapid_path_mm,
            "feed_path_mm": self.feed_path_mm,
            "plunge_path_mm": self.plunge_path_mm,
            "estimated_motion_time_s": self.estimated_motion_time_s,
            "assumptions": list(self.assumptions),
            "issues": [item.to_dict() for item in self.issues],
            "safe": self.safe,
            "replay_digest": self.replay_digest,
            "disposition": self.disposition.to_dict(),
        }
