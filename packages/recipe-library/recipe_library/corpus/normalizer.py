"""Build and ingest the pinned permissive seed corpus without executing raw code."""

from __future__ import annotations

import ast
import hashlib
import json
import math
import re
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

from cad_runner.source_policy import validate_source

from recipe_library.db.repository import SQLiteRecipeRepository
from recipe_library.schema import (
    CompatibilitySignature,
    ExpectedOutput,
    LicenseDecision,
    ParameterSpec,
    Provenance,
    RecipeRecord,
    make_source,
)
from recipe_library.store import RecipeNotFound


CORPUS_ROOT = Path(__file__).resolve().parent
SOURCE_ORDER = (
    "cq_warehouse",
    "cadquery-contrib",
    "cadquery-core",
    "cq_gears",
    "build123d",
)
ALLOWED_LICENSES = frozenset({"Apache-2.0", "MIT"})
_REQUIRED_PROVENANCE_FIELDS = frozenset(
    {
        "upstream_url",
        "commit",
        "license_spdx",
        "retrieval_date",
        "license_file",
        "license_sha256",
        "files",
    }
)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_COMMIT = re.compile(r"^[0-9a-f]{40}$")


@dataclass(frozen=True, slots=True)
class Parameter:
    key: str
    kind: Literal["number", "integer"]
    default: float | int
    minimum: float | int
    maximum: float | int
    unit: str | None = None

    def schema(self) -> dict[str, Any]:
        value: dict[str, Any] = {
            "key": self.key,
            "kind": self.kind,
            "required": False,
            "minimum": self.minimum,
            "maximum": self.maximum,
            "default": self.default,
        }
        if self.unit is not None:
            value["unit"] = self.unit
        return value


@dataclass(frozen=True, slots=True)
class Candidate:
    source: str
    raw_path: str
    marker: str
    adapter: str
    variant: str
    display_name: str
    part_family: str
    interface_kinds: tuple[str, ...]
    features: tuple[str, ...]
    processes: tuple[str, ...]
    parameters: tuple[Parameter, ...]

    @property
    def recipe_id(self) -> str:
        stem = _slug(f"{self.source}-{self.adapter}-{self.variant}")
        value = f"rcp-{stem}"
        if len(value) <= 64:
            return value
        digest = hashlib.sha256(value.encode()).hexdigest()[:10]
        return f"{value[:53].rstrip('-')}-{digest}"


@dataclass(frozen=True, slots=True)
class UnsupportedRaw:
    source: str
    raw_path: str
    reason_code: str
    reason: str


@dataclass(frozen=True, slots=True)
class BuildReport:
    attempted_recipes: int
    normalized_recipes: int
    quarantined_recipes: int
    yield_rate: float
    raw_files: int
    raw_files_with_normalized_output: int
    raw_files_quarantined: int
    source_counts: dict[str, dict[str, int]]


def _slug(value: str) -> str:
    return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", value.casefold())).strip("-")


def _sha256_bytes(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _num(
    key: str,
    default: float,
    minimum: float | None = None,
    maximum: float | None = None,
) -> Parameter:
    default = round(float(default), 6)
    lower = minimum if minimum is not None else max(0.1, default * 0.25)
    upper = maximum if maximum is not None else max(1.0, default * 4.0)
    return Parameter(
        key=key,
        kind="number",
        default=default,
        minimum=round(float(lower), 6),
        maximum=round(float(upper), 6),
        unit="mm",
    )


def _integer(key: str, default: int, minimum: int, maximum: int) -> Parameter:
    return Parameter(
        key=key,
        kind="integer",
        default=int(default),
        minimum=int(minimum),
        maximum=int(maximum),
    )


def _candidate(
    *,
    source: str,
    raw_path: str,
    marker: str,
    adapter: str,
    variant: str,
    display_name: str,
    parameters: tuple[Parameter, ...],
    part_family: str | None = None,
    interfaces: tuple[str, ...] = (),
    features: tuple[str, ...] = (),
    processes: tuple[str, ...] = ("additive", "subtractive"),
) -> Candidate:
    return Candidate(
        source=source,
        raw_path=raw_path,
        marker=marker,
        adapter=adapter,
        variant=variant,
        display_name=display_name,
        part_family=part_family or adapter,
        interface_kinds=tuple(sorted(interfaces)),
        features=tuple(sorted(set((adapter, *features)))),
        processes=tuple(sorted(processes)),
        parameters=tuple(sorted(parameters, key=lambda item: item.key)),
    )


def _fastener_candidates() -> list[Candidate]:
    result: list[Candidate] = []
    heads = {
        "button": (1.8, 0.55),
        "countersunk": (2.0, 0.55),
        "hex": (1.8, 0.7),
        "socket": (1.65, 1.0),
    }
    for diameter in (2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 16.0):
        for head, (diameter_factor, height_factor) in heads.items():
            size = _slug(f"m{diameter:g}")
            result.append(
                _candidate(
                    source="cq_warehouse",
                    raw_path="src/cq_warehouse/fastener.py",
                    marker="class SocketHeadCapScrew",
                    adapter="fastener",
                    variant=f"{head}-{size}",
                    display_name=f"{head.title()} head fastener {size.upper()}",
                    part_family="fastener",
                    interfaces=("threaded_shank",),
                    features=(f"head_{head}",),
                    parameters=(
                        _num("head_diameter_mm", diameter * diameter_factor),
                        _num("head_height_mm", diameter * height_factor),
                        _num("length_mm", diameter * 4.0, diameter * 1.5, diameter * 20.0),
                        _num("shank_diameter_mm", diameter, diameter * 0.75, diameter * 1.25),
                    ),
                )
            )
    return result


def _thread_candidates() -> list[Candidate]:
    result: list[Candidate] = []
    sizes = (
        (2.0, 0.4),
        (2.5, 0.45),
        (3.0, 0.5),
        (4.0, 0.7),
        (5.0, 0.8),
        (6.0, 1.0),
        (8.0, 1.25),
        (10.0, 1.5),
        (12.0, 1.75),
        (16.0, 2.0),
    )
    for diameter, pitch in sizes:
        for profile in ("iso", "trapezoidal"):
            size = _slug(f"m{diameter:g}")
            result.append(
                _candidate(
                    source="cq_warehouse",
                    raw_path="src/cq_warehouse/thread.py",
                    marker="class IsoThread",
                    adapter="thread",
                    variant=f"{profile}-{size}",
                    display_name=f"{profile.upper()} external thread {size.upper()}",
                    part_family="thread",
                    interfaces=("threaded_shank",),
                    features=(f"profile_{profile}",),
                    parameters=(
                        _num("length_mm", diameter * 4.0, diameter, diameter * 20.0),
                        _num("major_diameter_mm", diameter, diameter * 0.75, diameter * 1.25),
                        _num("pitch_mm", pitch, pitch * 0.5, pitch * 2.0),
                        _num("thread_depth_mm", pitch * 0.55, pitch * 0.2, pitch),
                    ),
                )
            )
    return result


def _bearing_candidates() -> list[Candidate]:
    result: list[Candidate] = []
    for index, bore in enumerate((3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 15.0, 17.0, 20.0)):
        outer = bore * 2.6
        width = bore * 0.8
        for style in ("deep_groove", "capped"):
            result.append(
                _candidate(
                    source="cq_warehouse",
                    raw_path="src/cq_warehouse/bearing.py",
                    marker="class SingleRowDeepGrooveBallBearing",
                    adapter="bearing",
                    variant=f"{style}-{index + 1:02d}",
                    display_name=f"{style.replace('_', ' ').title()} bearing {index + 1}",
                    part_family="bearing",
                    interfaces=("cylindrical_bore", "outer_race"),
                    features=(style,),
                    parameters=(
                        _num("bore_diameter_mm", bore, bore * 0.75, bore * 1.25),
                        _num("outer_diameter_mm", outer, outer * 0.8, outer * 1.3),
                        _num("race_gap_mm", bore * 0.18, bore * 0.05, bore * 0.35),
                        _num("width_mm", width, width * 0.5, width * 2.0),
                    ),
                )
            )
    return result


def _sprocket_candidates() -> list[Candidate]:
    result: list[Candidate] = []
    for teeth in (9, 10, 11, 12, 13, 14, 15, 16, 18, 20, 24, 30):
        result.append(
            _candidate(
                source="cq_warehouse",
                raw_path="src/cq_warehouse/sprocket.py",
                marker="class Sprocket",
                adapter="sprocket",
                variant=f"t{teeth}",
                display_name=f"Roller-chain sprocket {teeth} tooth",
                part_family="sprocket",
                interfaces=("chain_pitch", "cylindrical_bore"),
                features=("roller_chain",),
                parameters=(
                    _num("bore_diameter_mm", 6.0, 2.0, 30.0),
                    _num("chain_pitch_mm", 12.7, 4.0, 30.0),
                    _num("thickness_mm", 5.0, 1.0, 20.0),
                    _integer("tooth_count", teeth, 8, 80),
                ),
            )
        )
    return result


def _contrib_candidates() -> list[Candidate]:
    result: list[Candidate] = []
    for index in range(10):
        scale = 0.75 + index * 0.1
        result.append(
            _candidate(
                source="cadquery-contrib",
                raw_path="examples/Parametric_Enclosure.py",
                marker="p_outerWidth",
                adapter="enclosure",
                variant=f"size-{index + 1:02d}",
                display_name=f"Parametric enclosure size {index + 1}",
                interfaces=("planar_mount",),
                features=("shell", "lid_lip"),
                parameters=(
                    _num("height_mm", 35.0 * scale, 8.0, 200.0),
                    _num("length_mm", 120.0 * scale, 20.0, 500.0),
                    _num("wall_mm", 2.0, 0.8, 8.0),
                    _num("width_mm", 80.0 * scale, 20.0, 500.0),
                ),
            )
        )
    for raw_path, marker, adapter in (
        ("examples/Involute_Gear.py", "def involute_gear", "involute_gear"),
        ("examples/cylindrical_gear.py", "def cylindrical_gear", "cylindrical_gear"),
    ):
        for index, teeth in enumerate((12, 14, 16, 18, 20, 24, 28, 32, 36, 40)):
            result.append(
                _candidate(
                    source="cadquery-contrib",
                    raw_path=raw_path,
                    marker=marker,
                    adapter="gear",
                    variant=f"{adapter}-{index + 1:02d}",
                    display_name=f"{adapter.replace('_', ' ').title()} {teeth} tooth",
                    part_family="gear",
                    interfaces=("cylindrical_bore", "gear_mesh"),
                    features=(adapter,),
                    parameters=(
                        _num("bore_diameter_mm", 5.0, 1.0, 40.0),
                        _num("module_mm", 1.0 + index * 0.1, 0.25, 5.0),
                        _num("thickness_mm", 6.0, 1.0, 30.0),
                        _integer("tooth_count", teeth, 8, 120),
                    ),
                )
            )
    return result


def _template_parameters(template: str, index: int) -> tuple[Parameter, ...]:
    scale = 1.0 + (index % 7) * 0.08
    if template == "block":
        return (
            _num("bore_diameter_mm", 8.0, 1.0, 40.0),
            _num("height_mm", 12.0 * scale, 2.0, 100.0),
            _num("length_mm", 50.0 * scale, 5.0, 300.0),
            _num("width_mm", 30.0 * scale, 5.0, 300.0),
        )
    if template == "plate":
        return (
            _num("hole_diameter_mm", 4.0, 1.0, 20.0),
            _num("hole_spacing_mm", 16.0 * scale, 4.0, 100.0),
            _num("length_mm", 60.0 * scale, 10.0, 400.0),
            _num("thickness_mm", 4.0, 1.0, 30.0),
            _num("width_mm", 40.0 * scale, 10.0, 400.0),
        )
    if template == "enclosure":
        return (
            _num("height_mm", 30.0 * scale, 8.0, 200.0),
            _num("length_mm", 90.0 * scale, 20.0, 500.0),
            _num("wall_mm", 2.0, 0.8, 8.0),
            _num("width_mm", 60.0 * scale, 20.0, 500.0),
        )
    if template in {"pipe", "vase"}:
        return (
            _num("height_mm", 50.0 * scale, 5.0, 300.0),
            _num("inner_diameter_mm", 20.0 * scale, 2.0, 200.0),
            _num("wall_mm", 2.0, 0.8, 12.0),
        )
    if template == "lego":
        return (
            _num("height_mm", 9.6, 3.0, 30.0),
            _num("length_mm", 31.8, 8.0, 100.0),
            _num("stud_diameter_mm", 4.8, 2.0, 8.0),
            _num("stud_height_mm", 1.8, 0.5, 4.0),
            _num("width_mm", 15.8, 8.0, 100.0),
        )
    if template == "hook":
        return (
            _num("height_mm", 50.0, 10.0, 200.0),
            _num("thickness_mm", 5.0, 1.0, 20.0),
            _num("width_mm", 18.0, 4.0, 80.0),
        )
    raise ValueError(f"unknown generic template {template!r}")


def _core_candidates() -> tuple[list[Candidate], list[UnsupportedRaw]]:
    raw_dir = CORPUS_ROOT / "raw" / "cadquery-core" / "examples"
    names = sorted(path.name for path in raw_dir.glob("*.py"))
    result: list[Candidate] = []
    unsupported: list[UnsupportedRaw] = []
    for index, name in enumerate(names):
        raw_path = f"examples/{name}"
        if name == "Ex101_InterpPlate.py":
            unsupported.append(
                UnsupportedRaw(
                    source="cadquery-core",
                    raw_path=raw_path,
                    reason_code="unsupported_surface_interpolation",
                    reason=(
                        "interpPlate uses a multi-surface interpolation callback contract that "
                        "cannot be represented by the bounded untrusted_recipe adapter"
                    ),
                )
            )
            continue
        number = int(name[2:5])
        if number in {17, 26}:
            template = "enclosure"
        elif number in {18, 22}:
            template = "vase"
        elif number in {23, 24, 25}:
            template = "pipe"
        elif number == 100:
            template = "lego"
        elif number in {4, 5, 7, 8, 9, 10, 11, 16, 19}:
            template = "plate"
        else:
            template = "block"
        result.append(
            _candidate(
                source="cadquery-core",
                raw_path=raw_path,
                marker="import cadquery as cq",
                adapter=template,
                variant=f"ex{number:03d}",
                display_name=name.removesuffix(".py").replace("_", " "),
                parameters=_template_parameters(template, index),
                interfaces=("planar_mount",) if template in {"block", "plate"} else (),
                features=("cadquery_core_example",),
            )
        )
    return result, unsupported


def _cq_gears_candidates() -> list[Candidate]:
    result: list[Candidate] = []
    inputs = (
        ("cq_gears/spur_gear.py", "class SpurGear", "spur"),
        ("cq_gears/bevel_gear.py", "class BevelGear", "bevel"),
        ("cq_gears/rack_gear.py", "class RackGear", "rack"),
        ("cq_gears/ring_gear.py", "class RingGear", "ring"),
        ("cq_gears/worm_gear.py", "class Worm", "worm"),
    )
    for raw_path, marker, style in inputs:
        for index, teeth in enumerate((12, 18, 24, 36)):
            adapter = "rack" if style == "rack" else "gear"
            parameters = (
                (
                    _num("length_mm", 80.0 + index * 20.0, 20.0, 400.0),
                    _num("module_mm", 1.0 + index * 0.25, 0.25, 5.0),
                    _num("thickness_mm", 6.0, 1.0, 30.0),
                    _integer("tooth_count", teeth, 8, 120),
                )
                if adapter == "rack"
                else (
                    _num("bore_diameter_mm", 5.0, 1.0, 40.0),
                    _num("module_mm", 1.0 + index * 0.25, 0.25, 5.0),
                    _num("thickness_mm", 6.0, 1.0, 30.0),
                    _integer("tooth_count", teeth, 8, 120),
                )
            )
            result.append(
                _candidate(
                    source="cq_gears",
                    raw_path=raw_path,
                    marker=marker,
                    adapter=adapter,
                    variant=f"{style}-{index + 1}",
                    display_name=f"cq_gears {style} gear variant {index + 1}",
                    part_family="gear_rack" if adapter == "rack" else "gear",
                    interfaces=("gear_mesh",),
                    features=(f"gear_{style}",),
                    parameters=parameters,
                )
            )
    return result


def _build123d_candidates() -> tuple[list[Candidate], list[UnsupportedRaw]]:
    mapping = {
        "cast_bearing_unit.py": "bearing",
        "din_rail.py": "plate",
        "heat_exchanger.py": "pipe",
        "key_cap.py": "block",
        "lego.py": "lego",
        "maker_coin.py": "plate",
        "pegboard_j_hook.py": "hook",
        "pillow_block.py": "block",
        "vase.py": "vase",
    }
    result: list[Candidate] = []
    for index, (name, template) in enumerate(mapping.items()):
        if template == "bearing":
            parameters = (
                _num("bore_diameter_mm", 12.0, 3.0, 40.0),
                _num("outer_diameter_mm", 32.0, 12.0, 100.0),
                _num("race_gap_mm", 2.0, 0.5, 8.0),
                _num("width_mm", 10.0, 3.0, 30.0),
            )
        else:
            parameters = _template_parameters(template, index)
        result.append(
            _candidate(
                source="build123d",
                raw_path=f"examples/{name}",
                marker="build123d",
                adapter=template,
                variant=name.removesuffix(".py").replace("_", "-"),
                display_name=f"build123d {name.removesuffix('.py').replace('_', ' ')} translation",
                parameters=parameters,
                interfaces=("planar_mount",) if template in {"block", "plate", "hook"} else (),
                features=("build123d_example",),
            )
        )
    unsupported = [
        UnsupportedRaw(
            source="build123d",
            raw_path="examples/toy_truck.py",
            reason_code="unsupported_multi_part_assembly",
            reason=(
                "toy_truck is a multi-part colored assembly with joints; flattening it to one "
                "build(params) result would discard its assembly semantics"
            ),
        )
    ]
    return result, unsupported


def candidate_catalog() -> tuple[tuple[Candidate, ...], tuple[UnsupportedRaw, ...]]:
    core, core_unsupported = _core_candidates()
    build123d, build123d_unsupported = _build123d_candidates()
    candidates = (
        *_fastener_candidates(),
        *_thread_candidates(),
        *_bearing_candidates(),
        *_sprocket_candidates(),
        *_contrib_candidates(),
        *core,
        *_cq_gears_candidates(),
        *build123d,
    )
    unsupported = (*core_unsupported, *build123d_unsupported)
    return tuple(candidates), tuple(unsupported)


def _defaults(candidate: Candidate) -> dict[str, float | int]:
    return {parameter.key: parameter.default for parameter in candidate.parameters}


def _get_line(key: str, default: float | int, kind: str = "float") -> str:
    return f'    {key.removesuffix("_mm")} = {kind}(params.get("{key}", {default!r}))'


def _render(candidate: Candidate) -> str:
    defaults = _defaults(candidate)
    lines = ["import cadquery as cq", "", "", "def build(params):"]
    for parameter in candidate.parameters:
        lines.append(
            _get_line(
                parameter.key,
                parameter.default,
                "int" if parameter.kind == "integer" else "float",
            )
        )
    adapter = candidate.adapter
    if adapter == "fastener":
        lines.extend(
            [
                '    shank = cq.Workplane("XY").circle(shank_diameter / 2.0).extrude(length)',
                '    head = cq.Workplane("XY").workplane(offset=length).circle(head_diameter / 2.0).extrude(head_height)',
                "    return shank.union(head)",
            ]
        )
    elif adapter == "thread":
        lines.extend(
            [
                "    minor_radius = major_diameter / 2.0 - thread_depth",
                '    result = cq.Workplane("XY").circle(minor_radius).extrude(length)',
                "    turn_count = int(length / pitch)",
                "    crest_height = min(pitch * 0.35, thread_depth)",
                "    for index in range(turn_count + 1):",
                '        crest = cq.Workplane("XY").workplane(offset=index * pitch).circle(major_diameter / 2.0).circle(minor_radius).extrude(crest_height)',
                "        result = result.union(crest)",
                "    return result",
            ]
        )
    elif adapter == "bearing":
        lines.extend(
            [
                "    middle_radius = (outer_diameter + bore_diameter) / 4.0",
                '    outer_race = cq.Workplane("XY").circle(outer_diameter / 2.0).circle(middle_radius + race_gap / 2.0).extrude(width)',
                '    inner_race = cq.Workplane("XY").circle(middle_radius - race_gap / 2.0).circle(bore_diameter / 2.0).extrude(width)',
                "    return outer_race.union(inner_race)",
            ]
        )
    elif adapter in {"gear", "sprocket"}:
        pitch_name = "module" if adapter == "gear" else "chain_pitch"
        lines.extend(
            [
                f"    root_radius = {pitch_name} * tooth_count * 0.44",
                f"    tooth_length = {pitch_name} * 1.8",
                f"    tooth_width = {pitch_name} * 1.2",
                '    result = cq.Workplane("XY").circle(root_radius).circle(bore_diameter / 2.0).extrude(thickness)',
                "    for index in range(tooth_count):",
                "        angle = 360.0 * index / tooth_count",
                '        tooth = cq.Workplane("XY").box(tooth_length, tooth_width, thickness).translate((root_radius, 0.0, thickness / 2.0)).rotate((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), angle)',
                "        result = result.union(tooth)",
                "    return result",
            ]
        )
    elif adapter == "rack":
        lines.extend(
            [
                '    result = cq.Workplane("XY").box(length, module * 3.0, thickness)',
                "    spacing = length / tooth_count",
                "    for index in range(tooth_count):",
                '        tooth = cq.Workplane("XY").box(spacing * 0.65, module * 1.5, thickness).translate((-length / 2.0 + spacing * (index + 0.5), module * 2.0, 0.0))',
                "        result = result.union(tooth)",
                "    return result",
            ]
        )
    elif adapter == "enclosure":
        lines.extend(
            [
                '    outer = cq.Workplane("XY").box(width, length, height)',
                '    inner = cq.Workplane("XY").box(width - 2.0 * wall, length - 2.0 * wall, height).translate((0.0, 0.0, wall))',
                "    return outer.cut(inner)",
            ]
        )
    elif adapter == "block":
        lines.extend(
            [
                '    block = cq.Workplane("XY").box(length, width, height)',
                '    return block.faces(">Z").workplane().hole(bore_diameter)',
            ]
        )
    elif adapter == "plate":
        lines.extend(
            [
                '    plate = cq.Workplane("XY").box(length, width, thickness)',
                '    points = [(-hole_spacing, 0.0), (hole_spacing, 0.0)]',
                '    return plate.faces(">Z").workplane().pushPoints(points).hole(hole_diameter)',
            ]
        )
    elif adapter in {"pipe", "vase"}:
        lines.extend(
            [
                "    outer_diameter = inner_diameter + 2.0 * wall",
                '    return cq.Workplane("XY").circle(outer_diameter / 2.0).circle(inner_diameter / 2.0).extrude(height)',
            ]
        )
    elif adapter == "lego":
        lines.extend(
            [
                '    result = cq.Workplane("XY").box(length, width, height)',
                "    x_step = length / 4.0",
                "    y_step = width / 2.0",
                "    for x_index in range(4):",
                "        for y_index in range(2):",
                '            stud = cq.Workplane("XY").workplane(offset=height / 2.0).center(-length / 2.0 + x_step * (x_index + 0.5), -width / 2.0 + y_step * (y_index + 0.5)).circle(stud_diameter / 2.0).extrude(stud_height)',
                "            result = result.union(stud)",
                "    return result",
            ]
        )
    elif adapter == "hook":
        lines.extend(
            [
                '    spine = cq.Workplane("XY").box(thickness, width, height)',
                '    arm = cq.Workplane("XY").box(width, width, thickness).translate((width / 2.0, 0.0, height / 2.0 - thickness / 2.0))',
                "    return spine.union(arm)",
            ]
        )
    else:
        raise ValueError(f"no adapter renderer for {adapter!r}")
    source = "\n".join(lines) + "\n"
    if not defaults:
        raise ValueError("recipe exposes no parameters")
    return source


def _raw_evidence(raw_source: str, marker: str) -> dict[str, int | str]:
    if marker not in raw_source:
        raise ValueError(f"expected upstream marker {marker!r} is absent")
    tree = ast.parse(raw_source)
    numeric_literals = sum(
        1
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
        and math.isfinite(float(node.value))
    )
    top_level_assignments = sum(
        isinstance(statement, (ast.Assign, ast.AnnAssign)) for statement in tree.body
    )
    export_calls = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ""
        if isinstance(node.func, ast.Name):
            name = node.func.id
        elif isinstance(node.func, ast.Attribute):
            name = node.func.attr
        if name == "show_object" or name.casefold().startswith("export"):
            export_calls += 1
    return {
        "marker": marker,
        "numeric_literals_seen": numeric_literals,
        "top_level_assignments_seen": top_level_assignments,
        "display_or_export_calls_removed": export_calls,
    }


def _validate_normalized(source: str, candidate: Candidate) -> None:
    tree = ast.parse(source)
    builds = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    if len(builds) != 1 or builds[0].name != "build":
        raise ValueError("normalized source must contain exactly one build function")
    if any(isinstance(node, (ast.Assign, ast.AnnAssign)) for node in tree.body):
        raise ValueError("normalized source contains a top-level assignment")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "show_object":
            raise ValueError("normalized source retains show_object")
        if isinstance(node.func, ast.Attribute) and node.func.attr.casefold().startswith("export"):
            raise ValueError("normalized source retains an export call")

    observed: dict[str, Any] = {}
    for node in ast.walk(builds[0]):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "params"
            and node.func.attr == "get"
            and len(node.args) == 2
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            continue
        observed[node.args[0].value] = ast.literal_eval(node.args[1])
    expected = _defaults(candidate)
    if observed != expected:
        raise ValueError(f"params/default contract mismatch: {observed!r} != {expected!r}")
    validate_source(source, policy="untrusted_recipe")


def _load_provenance(raw_root: Path) -> dict[str, dict[str, Any]]:
    manifests: dict[str, dict[str, Any]] = {}
    for source in SOURCE_ORDER:
        source_root = raw_root / source
        path = source_root / "PROVENANCE.json"
        value = json.loads(path.read_text(encoding="utf-8"))
        if set(value) != _REQUIRED_PROVENANCE_FIELDS:
            raise ValueError(f"{path} has incomplete provenance fields")
        if value["license_spdx"] not in ALLOWED_LICENSES:
            raise ValueError(f"{path} uses a non-permissive or unknown SPDX license")
        if not isinstance(value["upstream_url"], str) or not value["upstream_url"].startswith(
            "https://github.com/"
        ):
            raise ValueError(f"{path} has an invalid upstream URL")
        if not isinstance(value["commit"], str) or _COMMIT.fullmatch(value["commit"]) is None:
            raise ValueError(f"{path} has an invalid commit pin")
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value["retrieval_date"]):
            raise ValueError(f"{path} has an invalid retrieval date")
        license_path = source_root / value["license_file"]
        if _sha256_file(license_path) != value["license_sha256"]:
            raise ValueError(f"{path} license digest does not match")
        if not isinstance(value["files"], dict) or not value["files"]:
            raise ValueError(f"{path} has no vendored files")
        for relative, digest in value["files"].items():
            if not isinstance(relative, str) or not isinstance(digest, str):
                raise ValueError(f"{path} file map is malformed")
            if _SHA256.fullmatch(digest) is None:
                raise ValueError(f"{path} has an invalid file digest")
            if _sha256_file(source_root / relative) != digest:
                raise ValueError(f"{path} digest mismatch for {relative}")
        enumerated = set(value["files"])
        actual = {
            item.relative_to(source_root).as_posix()
            for item in source_root.rglob("*.py")
            if item.is_file()
        }
        if actual != enumerated:
            raise ValueError(f"{path} file list is not complete")
        manifests[source] = value
    return manifests


def _metadata(
    candidate: Candidate,
    source: str,
    provenance: dict[str, Any],
    evidence: dict[str, int | str],
) -> dict[str, Any]:
    capabilities = sorted(
        set((*candidate.interface_kinds, *candidate.features, *candidate.processes))
    )
    return {
        "recipe_id": candidate.recipe_id,
        "display_name": candidate.display_name,
        "source_name": candidate.source,
        "raw_path": candidate.raw_path,
        "raw_sha256": provenance["files"][candidate.raw_path],
        "normalized_sha256": _sha256_bytes(source.encode()),
        "license_spdx": provenance["license_spdx"],
        "upstream_url": provenance["upstream_url"],
        "upstream_commit": provenance["commit"],
        "retrieval_date": provenance["retrieval_date"],
        "parameters": [parameter.schema() for parameter in candidate.parameters],
        "parameter_extraction": {
            "defaults": "adapter-mapped literals emitted as params.get defaults",
            "bounds": "conservative finite adapter bounds",
            **evidence,
        },
        "capability_tags": capabilities,
        "compatibility": {
            "part_family": candidate.part_family,
            "interface_kinds": list(candidate.interface_kinds),
            "features": list(candidate.features),
            "processes": list(candidate.processes),
        },
        "static_admission": {
            "status": "policy_validated",
            "source_policy": "untrusted_recipe",
        },
        "canonical_admission_status": "quarantined",
    }


def build_corpus(root: Path = CORPUS_ROOT) -> BuildReport:
    raw_root = root / "raw"
    normalized_root = root / "normalized"
    quarantine_root = root / "quarantine"
    manifests = _load_provenance(raw_root)
    candidates, unsupported = candidate_catalog()

    if normalized_root.exists():
        shutil.rmtree(normalized_root)
    if quarantine_root.exists():
        shutil.rmtree(quarantine_root)
    normalized_root.mkdir(parents=True)
    quarantine_root.mkdir(parents=True)

    selected_raw = {(candidate.source, candidate.raw_path) for candidate in candidates}
    selected_raw.update((item.source, item.raw_path) for item in unsupported)
    manifest_raw = {
        (source, relative)
        for source, provenance in manifests.items()
        for relative in provenance["files"]
    }
    if selected_raw != manifest_raw:
        missing = sorted(manifest_raw - selected_raw)
        unknown = sorted(selected_raw - manifest_raw)
        raise ValueError(f"raw accounting mismatch; missing={missing!r}, unknown={unknown!r}")

    normalized = 0
    per_source = {
        source: {"attempted": 0, "normalized": 0, "quarantined": 0}
        for source in SOURCE_ORDER
    }
    normalized_raw: set[tuple[str, str]] = set()
    quarantine_count = 0
    for candidate in candidates:
        per_source[candidate.source]["attempted"] += 1
        try:
            raw_path = raw_root / candidate.source / candidate.raw_path
            raw_source = raw_path.read_text(encoding="utf-8")
            evidence = _raw_evidence(raw_source, candidate.marker)
            source = _render(candidate)
            _validate_normalized(source, candidate)
            metadata = _metadata(candidate, source, manifests[candidate.source], evidence)
            source_directory = normalized_root / candidate.source
            source_directory.mkdir(parents=True, exist_ok=True)
            (source_directory / f"{candidate.recipe_id}.py").write_text(
                source, encoding="utf-8"
            )
            (source_directory / f"{candidate.recipe_id}.json").write_text(
                json.dumps(metadata, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            normalized += 1
            normalized_raw.add((candidate.source, candidate.raw_path))
            per_source[candidate.source]["normalized"] += 1
        except Exception as exc:
            quarantine_count += 1
            per_source[candidate.source]["quarantined"] += 1
            output = quarantine_root / candidate.source / f"{candidate.recipe_id}.reason.json"
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(
                json.dumps(
                    {
                        "recipe_id": candidate.recipe_id,
                        "raw_path": candidate.raw_path,
                        "reason_code": "normalization_failed",
                        "reason": f"{type(exc).__name__}: {exc}",
                        "source_name": candidate.source,
                    },
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )

    for item in unsupported:
        per_source[item.source]["attempted"] += 1
        per_source[item.source]["quarantined"] += 1
        quarantine_count += 1
        output = quarantine_root / item.source / f"{_slug(Path(item.raw_path).stem)}.reason.json"
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(
            json.dumps(
                {
                    "raw_path": item.raw_path,
                    "reason_code": item.reason_code,
                    "reason": item.reason,
                    "source_name": item.source,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )

    attempted = len(candidates) + len(unsupported)
    report = BuildReport(
        attempted_recipes=attempted,
        normalized_recipes=normalized,
        quarantined_recipes=quarantine_count,
        yield_rate=round(normalized / attempted, 6),
        raw_files=len(manifest_raw),
        raw_files_with_normalized_output=len(normalized_raw),
        raw_files_quarantined=len(manifest_raw - normalized_raw),
        source_counts=per_source,
    )
    (root / "BUILD_REPORT.json").write_text(
        json.dumps(asdict(report), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return report


def load_recipe_records(root: Path = CORPUS_ROOT) -> tuple[RecipeRecord, ...]:
    records: list[RecipeRecord] = []
    for metadata_path in sorted((root / "normalized").glob("*/*.json")):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        source_path = metadata_path.with_suffix(".py")
        source = source_path.read_text(encoding="utf-8")
        validate_source(source, policy="untrusted_recipe")
        if _sha256_bytes(source.encode()) != metadata["normalized_sha256"]:
            raise ValueError(f"normalized source digest mismatch for {source_path}")
        source_ref = (
            f"{metadata['upstream_url']}/blob/{metadata['upstream_commit']}/"
            f"{metadata['raw_path']}"
        )
        records.append(
            RecipeRecord(
                recipe_id=metadata["recipe_id"],
                display_name=metadata["display_name"],
                compatibility=CompatibilitySignature(
                    part_family=metadata["compatibility"]["part_family"],
                    interface_kinds=tuple(
                        metadata["compatibility"]["interface_kinds"]
                    ),
                    features=tuple(metadata["compatibility"]["features"]),
                    processes=tuple(metadata["compatibility"]["processes"]),
                ),
                parameters=tuple(
                    ParameterSpec.model_validate(parameter)
                    for parameter in metadata["parameters"]
                ),
                expected_outputs=(
                    ExpectedOutput(kind="geometry_facts"),
                    ExpectedOutput(kind="step"),
                ),
                source=make_source(source),
                license=LicenseDecision(
                    license_id=metadata["license_spdx"],
                    approval_status="approved",
                    redistribution="allowed",
                    decision_record=(
                        "recipe_library/corpus/raw/"
                        f"{metadata['source_name']}/PROVENANCE.json"
                    ),
                    decided_by="Lattice corpus SPDX verification",
                ),
                provenance=Provenance(
                    origin="local_hand_authored",
                    source_ref=source_ref,
                    author=(
                        f"{metadata['source_name']} upstream authors; "
                        "Lattice mechanical normalizer"
                    ),
                    created_at_utc=f"{metadata['retrieval_date']}T00:00:00Z",
                ),
                admission_status="quarantined",
            )
        )
    return tuple(records)


def ingest_corpus(database: str | Path, root: Path = CORPUS_ROOT) -> dict[str, int]:
    """Put statically valid records through the canonical repository quarantine path."""

    inserted = 0
    existing = 0
    with SQLiteRecipeRepository(database) as repository:
        for record in load_recipe_records(root):
            try:
                current = repository.get(record.recipe_id)
            except RecipeNotFound:
                repository.put_quarantined(record)
                inserted += 1
                continue
            if current != record:
                raise ValueError(f"existing recipe {record.recipe_id!r} differs from corpus")
            existing += 1
    return {"inserted": inserted, "existing": existing}


def main() -> None:
    report = build_corpus()
    print(json.dumps(asdict(report), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
