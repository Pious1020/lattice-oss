"""Lazy CadQuery builders for the ten deterministic mechanical fixtures.

Importing this module does not import CadQuery.  ``build_mechanical_fixture``
does so only at execution time, writes real STEP files, and re-imports every
file before returning evidence about the resulting solids.
"""

from __future__ import annotations

import hashlib
import importlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .mechanical_cases import MechanicalCase, mechanical_case
from .taxonomy import FailureCode


@dataclass(frozen=True)
class ReimportedPart:
    name: str
    step_path: Path
    step_sha256: str
    solid_count: int
    all_solids_valid: bool
    aabb_mm: tuple[float, float, float]

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "step_path": str(self.step_path),
            "step_sha256": self.step_sha256,
            "solid_count": self.solid_count,
            "all_solids_valid": self.all_solids_valid,
            "aabb_mm": list(self.aabb_mm),
        }


@dataclass(frozen=True)
class BuiltMechanicalFixture:
    case_id: str
    fixture_schema_version: str
    source_spec_sha256: str
    mutation_id: str | None
    expected_failure: FailureCode | None
    parts: tuple[ReimportedPart, ...]

    @property
    def solid_count(self) -> int:
        return sum(part.solid_count for part in self.parts)

    def to_dict(self) -> dict[str, object]:
        return {
            "case_id": self.case_id,
            "fixture_schema_version": self.fixture_schema_version,
            "source_spec_sha256": self.source_spec_sha256,
            "mutation_id": self.mutation_id,
            "expected_failure": self.expected_failure.value if self.expected_failure else None,
            "solid_count": self.solid_count,
            "parts": [part.to_dict() for part in self.parts],
        }


def _axis_x_cylinder(
    cq: Any,
    diameter: float,
    length: float,
    *,
    x_start: float,
    y: float = 0.0,
    z: float = 0.0,
) -> Any:
    return (
        cq.Workplane("YZ")
        .center(y, z)
        .circle(diameter / 2.0)
        .extrude(length)
        .translate((x_start, 0.0, 0.0))
    )


def _axis_y_cylinder(
    cq: Any,
    diameter: float,
    length: float,
    *,
    x: float = 0.0,
    y: float = 0.0,
    z: float = 0.0,
) -> Any:
    return (
        cq.Workplane("XZ")
        .center(x, z)
        .circle(diameter / 2.0)
        .extrude(length, both=True)
        .translate((0.0, y, 0.0))
    )


def _axis_z_cylinder(
    cq: Any,
    diameter: float,
    height: float,
    *,
    x: float = 0.0,
    y: float = 0.0,
    z_start: float = 0.0,
) -> Any:
    return (
        cq.Workplane("XY")
        .center(x, y)
        .circle(diameter / 2.0)
        .extrude(height)
        .translate((0.0, 0.0, z_start))
    )


def _build_clamp(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    bore_diameter = 11.5 if mutation_id == "undersize-main-bore" else 12.0
    body = cq.Workplane("XY").box(36.0, 30.0, 18.0)
    main_bore = cq.Workplane("XY").circle(bore_diameter / 2.0).extrude(20.0, both=True)
    slit = cq.Workplane("XY").box(2.0, 12.0, 20.0).translate((0.0, 9.0, 0.0))
    pinch = _axis_x_cylinder(cq, 4.5, 38.0, x_start=-19.0, y=10.0)
    return (("clamp", body.cut(main_bore).cut(slit).cut(pinch)),)


def _build_bracket(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    base = cq.Workplane("XY").box(50.0, 30.0, 5.0).translate((0.0, 0.0, 2.5))
    upright = cq.Workplane("XY").box(50.0, 5.0, 35.0).translate((0.0, -12.5, 17.5))
    bracket = base.union(upright)
    base_hole_x = 16.0 if mutation_id == "shift-base-hole" else 15.0
    base_hole = _axis_z_cylinder(cq, 4.5, 7.0, x=base_hole_x, y=5.0, z_start=-1.0)
    upright_hole = _axis_y_cylinder(cq, 4.5, 32.0, x=-15.0, z=20.0)
    return (("bracket", bracket.cut(base_hole).cut(upright_hole)),)


def _build_standoff(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    body = cq.Workplane("XY").circle(4.0).extrude(15.0)
    if mutation_id == "blind-bore":
        bore = _axis_z_cylinder(cq, 3.4, 13.0, z_start=3.0)
    else:
        bore = _axis_z_cylinder(cq, 3.4, 17.0, z_start=-1.0)
    return (("standoff", body.cut(bore)),)


def _build_enclosure(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    outer = cq.Workplane("XY").box(80.0, 60.0, 24.0).translate((0.0, 0.0, 12.0))
    inner = cq.Workplane("XY").box(76.0, 56.0, 22.2).translate((0.0, 0.0, 13.1))
    enclosure = outer.cut(inner)
    boss_positions = ((-30.0, -20.0), (-30.0, 20.0), (30.0, -20.0), (30.0, 20.0))
    for x, y in boss_positions:
        boss = _axis_z_cylinder(cq, 8.0, 6.0, x=x, y=y, z_start=2.0)
        enclosure = enclosure.union(boss)
    for x, y in boss_positions:
        bore = _axis_z_cylinder(cq, 4.0, 9.0, x=x, y=y, z_start=-0.5)
        enclosure = enclosure.cut(bore)
    if mutation_id != "blocked-connector":
        connector = (
            cq.Workplane("XY")
            .box(4.0, 12.0, 6.0)
            .translate((40.0, 0.0, 10.0))
        )
        enclosure = enclosure.cut(connector)
    return (("enclosure", enclosure),)


def _build_adapter(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    adapter = cq.Workplane("XY").box(60.0, 60.0, 5.0).translate((0.0, 0.0, 2.5))
    adapter = adapter.cut(_axis_z_cylinder(cq, 22.0, 7.0, z_start=-1.0))
    for x in (-15.5, 15.5):
        for y in (-15.5, 15.5):
            adapter = adapter.cut(_axis_z_cylinder(cq, 3.4, 7.0, x=x, y=y, z_start=-1.0))
    target_positions = [(-10.0, -10.0), (-10.0, 10.0), (10.0, -10.0), (10.0, 10.0)]
    if mutation_id == "shift-target-pattern":
        target_positions[-1] = (10.5, 10.0)
    for x, y in target_positions:
        adapter = adapter.cut(_axis_z_cylinder(cq, 2.9, 7.0, x=x, y=y, z_start=-1.0))
    return (("adapter", adapter),)


def _build_shaft_hub(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    shaft_diameter = 10.8 if mutation_id == "loose-shaft-fit" else 10.0
    hub = cq.Workplane("XY").circle(15.0).extrude(20.0)
    hub = hub.cut(_axis_z_cylinder(cq, shaft_diameter, 22.0, z_start=-1.0))
    set_screw_pilot = _axis_x_cylinder(cq, 3.3, 16.0, x_start=0.0, z=12.0)
    # The outer keyway floor is 1.5 mm beyond the nominal 5 mm bore radius.
    # Extend the cutter inward to the chord at the two 3 mm-wide corners so
    # the exported BREP contains full-width side faces, not a tangent sliver.
    chord_y = (5.0**2 - 1.5**2) ** 0.5
    outer_y = 5.0 + 1.5
    keyway = (
        cq.Workplane("XY")
        .box(3.0, outer_y - chord_y, 22.0)
        .translate((0.0, (outer_y + chord_y) / 2.0, 10.0))
    )
    return (("shaft-hub", hub.cut(set_screw_pilot).cut(keyway)),)


def _build_manifold(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    manifold = cq.Workplane("XY").box(60.0, 30.0, 20.0).translate((0.0, 0.0, 10.0))
    main = _axis_x_cylinder(cq, 8.0, 62.0, x_start=-31.0, z=10.0)
    manifold = manifold.cut(main)
    for x in (-20.0, 0.0, 20.0):
        if mutation_id == "disconnected-port" and x == 20.0:
            port = _axis_z_cylinder(cq, 5.0, 6.0, x=x, z_start=15.0)
        else:
            port = _axis_z_cylinder(cq, 5.0, 12.0, x=x, z_start=9.0)
        manifold = manifold.cut(port)
    return (("manifold", manifold),)


def _hinge_leaf_a(cq: Any) -> Any:
    # Keep the leaf clear of the opposing knuckles.  Local webs overlap only
    # this leaf's alternating knuckle segments, making one valid solid without
    # introducing the interference caused by a full-width centerline plate.
    leaf = cq.Workplane("XY").box(40.0, 15.95, 2.0).translate((0.0, -11.025, 0.0))
    for x_start, length in ((-20.0, 15.0), (5.0, 15.0)):
        leaf = leaf.union(_axis_x_cylinder(cq, 6.0, length, x_start=x_start))
        leaf = leaf.union(
            cq.Workplane("XY")
            .box(length, 0.11, 2.0)
            .translate((x_start + length / 2.0, -3.045, 0.0))
        )
        leaf = leaf.cut(_axis_x_cylinder(cq, 3.4, length + 0.2, x_start=x_start - 0.1))
    return leaf


def _hinge_leaf_b(cq: Any, *, axis_offset: float) -> Any:
    leaf = cq.Workplane("XY").box(40.0, 15.95, 2.0).translate(
        (0.0, 11.025 + axis_offset, 0.0)
    )
    leaf = leaf.union(_axis_x_cylinder(cq, 6.0, 10.0, x_start=-5.0, y=axis_offset))
    leaf = leaf.union(
        cq.Workplane("XY")
        .box(10.0, 0.11, 2.0)
        .translate((0.0, 3.045 + axis_offset, 0.0))
    )
    return leaf.cut(
        _axis_x_cylinder(cq, 3.4, 10.2, x_start=-5.1, y=axis_offset)
    )


def _build_hinge(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    axis_offset = 0.4 if mutation_id == "offset-knuckle-axis" else 0.0
    pin = _axis_x_cylinder(cq, 3.0, 40.0, x_start=-20.0)
    return (
        ("leaf-a", _hinge_leaf_a(cq)),
        ("leaf-b", _hinge_leaf_b(cq, axis_offset=axis_offset)),
        ("pin", pin),
    )


def _build_threaded_cap(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    pitch = 2.5 if mutation_id == "wrong-thread-pitch" else 2.0
    cap = cq.Workplane("XY").circle(16.0).extrude(18.0)
    cavity = _axis_z_cylinder(cq, 24.0, 14.2, z_start=4.0)
    cap = cap.cut(cavity)
    helix = cq.Wire.makeHelix(pitch, 12.0, 12.0, center=(0.0, 0.0, 4.5))
    groove_profile = cq.Workplane("XZ").center(12.0, 4.5).circle(0.45)
    helical_groove = groove_profile.sweep(helix, isFrenet=True)
    return (("threaded-cap", cap.cut(helical_groove)),)


def _build_multi_solid(cq: Any, mutation_id: str | None) -> tuple[tuple[str, Any], ...]:
    board = cq.Workplane("XY").box(40.0, 30.0, 2.0).translate((0.0, 0.0, 1.0)).val()
    connector = (
        cq.Workplane("XY").box(10.0, 10.0, 8.0).translate((12.0, 0.0, 6.0)).val()
    )
    sensor = cq.Workplane("XY").box(8.0, 8.0, 5.0).translate((-10.0, 5.0, 4.5)).val()
    children = [connector, sensor]
    if mutation_id == "duplicate-solid":
        children.append(connector)
    nested = cq.Compound.makeCompound(children)
    assembly = cq.Compound.makeCompound([board, nested])
    return (("reference-assembly", assembly),)


_BUILDERS: dict[str, Callable[[Any, str | None], tuple[tuple[str, Any], ...]]] = {
    "clamp": _build_clamp,
    "bracket": _build_bracket,
    "standoff": _build_standoff,
    "enclosure": _build_enclosure,
    "adapter": _build_adapter,
    "shaft-hub": _build_shaft_hub,
    "manifold": _build_manifold,
    "hinge": _build_hinge,
    "threaded-cap": _build_threaded_cap,
    "multi-solid-reference-assembly": _build_multi_solid,
}


def _mutation(case: MechanicalCase, mutation_id: str | None) -> FailureCode | None:
    if mutation_id is None:
        return None
    try:
        return next(
            item.expected_failure for item in case.mutations if item.id == mutation_id
        )
    except StopIteration as exc:
        raise KeyError(f"{case.id}: unknown mutation {mutation_id!r}") from exc


def _reimported_part(cq: Any, name: str, shape: Any, output_dir: Path) -> ReimportedPart:
    step_path = output_dir / f"{name}.step"
    if step_path.exists():
        raise FileExistsError(f"refusing to overwrite fixture artifact: {step_path}")
    cq.exporters.export(shape, str(step_path), exportType="STEP")
    step_bytes = step_path.read_bytes()
    if not step_bytes:
        raise RuntimeError(f"CadQuery exported an empty STEP file: {step_path}")
    imported = cq.importers.importStep(str(step_path))
    solids = imported.solids().vals()
    if not solids:
        raise RuntimeError(f"STEP re-import produced no solids: {step_path}")
    boxes = [solid.BoundingBox() for solid in solids]
    x_min = min(box.xmin for box in boxes)
    x_max = max(box.xmax for box in boxes)
    y_min = min(box.ymin for box in boxes)
    y_max = max(box.ymax for box in boxes)
    z_min = min(box.zmin for box in boxes)
    z_max = max(box.zmax for box in boxes)
    return ReimportedPart(
        name=name,
        step_path=step_path,
        step_sha256=hashlib.sha256(step_bytes).hexdigest(),
        solid_count=len(solids),
        all_solids_valid=all(solid.isValid() for solid in solids),
        aabb_mm=(
            round(x_max - x_min, 6),
            round(y_max - y_min, 6),
            round(z_max - z_min, 6),
        ),
    )


def build_mechanical_fixture(
    case_id: str,
    output_dir: Path,
    *,
    mutation_id: str | None = None,
) -> BuiltMechanicalFixture:
    """Build, export, and re-import one deterministic real-CAD fixture.

    No models, credentials, subprocesses, or external services are consulted.
    STEP file hashes are recorded as runtime artifact identities; the stable
    rebuild identity is ``source_spec_sha256`` because STEP headers may vary by
    exporter version.
    """

    case = mechanical_case(case_id)
    expected_failure = _mutation(case, mutation_id)
    try:
        cq = importlib.import_module("cadquery")
    except ImportError as exc:
        raise RuntimeError(
            "CadQuery is required only when materializing mechanical fixtures"
        ) from exc
    try:
        builder = _BUILDERS[case.builder]
    except KeyError as exc:
        raise RuntimeError(f"{case.id}: no registered fixture builder {case.builder!r}") from exc

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    built_parts = builder(cq, mutation_id)
    names = tuple(name for name, _shape in built_parts)
    if names != case.expected_part_names:
        raise RuntimeError(
            f"{case.id}: builder emitted parts {names!r}, expected {case.expected_part_names!r}"
        )
    parts = tuple(
        _reimported_part(cq, name, shape, output_dir) for name, shape in built_parts
    )
    return BuiltMechanicalFixture(
        case_id=case.id,
        fixture_schema_version=case.fixture_schema_version,
        source_spec_sha256=case.spec_sha256,
        mutation_id=mutation_id,
        expected_failure=expected_failure,
        parts=parts,
    )
