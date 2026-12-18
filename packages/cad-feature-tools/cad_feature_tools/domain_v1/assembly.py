"""Typed assembly and mechanism execution backed by exact rigid transforms."""

from __future__ import annotations

import csv
import io
import math
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from .contracts import (
    Diagnostic,
    DomainExecutionError,
    HandlerOutput,
    require_closed,
    require_enum,
    require_id,
    require_integer,
    require_mapping,
    require_number,
    require_sha256,
    require_vector,
    sha256_file,
)
from .step_export import export_deterministic_step
from .workspace import DomainWorkspace

_MATE_TYPES = {
    "concentric",
    "flush",
    "parallel",
    "prismatic",
    "revolute",
    "rigid",
    "slider",
}
_RELATION_TYPES = {"cam", "chain", "gear", "rack_pinion"}


def execute(
    plan: Mapping[str, Any],
    workspace: DomainWorkspace,
    *,
    units: str,
    input_artifacts: Sequence[Mapping[str, str]] = (),
    artifact_resolver: Callable[[str, str, str], Path] | None = None,
) -> HandlerOutput:
    """Solve an assembly, sample declared motion, and publish geometric proof."""

    from assembly_graph import (
        AssemblyKinematics,
        ComponentDefinition,
    )

    raw = require_mapping(plan, path="arguments.plan")
    require_closed(
        raw,
        required={"components", "exports", "mates"},
        optional={"contact_pairs", "exploded", "motion", "relations"},
        path="arguments.plan",
    )
    scale = 25.4 if units == "inch" else 1.0
    artifact_bindings = {item["artifact_id"]: dict(item) for item in input_artifacts}
    component_records, shapes = _components(
        raw["components"],
        scale=scale,
        artifact_bindings=artifact_bindings,
        artifact_resolver=artifact_resolver,
    )
    mate_records, joints, interfaces = _mates(raw["mates"], shapes, scale=scale)
    relations = _relations(raw.get("relations", []), joints, scale=scale)
    exports = _exports(raw["exports"])
    kinematics = AssemblyKinematics(
        [
            ComponentDefinition(
                id=item["id"],
                initial_pose=item["initial_pose"],
                name=item["name"],
            )
            for item in component_records
        ],
        joints,
        interfaces=interfaces,
        position_tolerance_mm=1e-6,
        rotation_tolerance_deg=1e-6,
    )
    initial = kinematics.solve(strict=True)
    dof = kinematics.degrees_of_freedom()
    motion = _motion(
        raw.get("motion"),
        kinematics=kinematics,
        joints=joints,
        relations=relations,
        scale=scale,
    )
    pose_samples = motion["samples"] or [_pose_sample(initial, 0, 0.0, 0.0)]
    contacts = _contacts(
        raw.get("contact_pairs", []),
        shapes=shapes,
        samples=pose_samples,
        scale=scale,
    )
    current_shapes = _located_shapes(shapes, initial.poses)
    mass_properties = _mass_properties(component_records, shapes, initial.poses)
    exploded = _exploded(
        raw.get("exploded"),
        component_records=component_records,
        poses=initial.poses,
        scale=scale,
    )
    state = {
        "components": [_component_state(item) for item in component_records],
        "contact_pairs": _plain_sequence(raw.get("contact_pairs", []), "contact_pairs", 128),
        "exploded": exploded["state"],
        "mates": mate_records,
        "relations": relations,
        "schema_version": "assembly-mechanism-plan.v1",
        "units": units,
    }
    workspace.write_json("assembly-state.json", "assembly-state", state)
    workspace.write_json("motion.json", "motion", motion)
    workspace.write_text(
        "bom.csv",
        "bom",
        _bom_csv(component_records),
        media_type="text/csv",
    )
    if "step" in exports:
        path = workspace.add_file("assembly.step", "step", media_type="model/step")
        _export_step(current_shapes, path)
        _verify_step(path, expected_solids=sum(len(shape.Solids()) for shape in shapes.values()))
    if "exploded_step" in exports:
        path = workspace.add_file(
            "assembly-exploded.step", "exploded-step", media_type="model/step"
        )
        _export_step(_located_shapes(shapes, exploded["poses"]), path)
        _verify_step(path, expected_solids=sum(len(shape.Solids()) for shape in shapes.values()))
    evidence = {
        "center_of_gravity_mm": mass_properties["center_of_gravity_mm"],
        "component_count": len(component_records),
        "constraint_residuals": {
            "loop_count": len(initial.loop_inconsistencies),
            "maximum_rotation_deg": 0.0,
            "maximum_translation_mm": 0.0,
            "status": "satisfied",
        },
        "contact": contacts,
        "degrees_of_freedom": {
            "basis": dof.basis,
            "by_joint": dict(dof.by_joint),
            "closed_loop_edges": list(dof.closed_loop_edges),
            "fixed_components": list(dof.fixed_components),
            "moving_components": list(dof.moving_components),
            "status": dof.status,
            "total": dof.total,
        },
        "exports": exports,
        "mass_g": mass_properties["mass_g"],
        "mate_count": len(joints),
        "motion": {
            "analysis_class": "kinematic_only",
            "driver_joint": motion["driver_joint"],
            "relation_residual_max": motion["relation_residual_max"],
            "sample_count": len(pose_samples),
        },
        "relations": relations,
        "transforms": {
            component_id: _pose_mapping(pose)
            for component_id, pose in sorted(initial.poses.items())
        },
        "units": units,
    }
    workspace.write_json("assembly-evidence.json", "evidence", evidence)
    return HandlerOutput(
        evidence=evidence,
        diagnostics=[
            Diagnostic(
                "assembly.kinematic_scope",
                "info",
                "Motion samples prove rigid kinematics and contact geometry, not forces or dynamics.",
            )
        ],
    )


def _components(
    value: Any,
    *,
    scale: float,
    artifact_bindings: Mapping[str, Mapping[str, str]],
    artifact_resolver: Callable[[str, str, str], Path] | None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from assembly_graph import ComponentDefinition

    items = _plain_sequence(value, "components", 128)
    if not items:
        raise DomainExecutionError("assembly_components", "assembly requires components")
    records: list[dict[str, Any]] = []
    shapes: dict[str, Any] = {}
    seen: set[str] = set()
    for index, source in enumerate(items):
        path = f"arguments.plan.components[{index}]"
        item = require_mapping(source, path=path)
        require_closed(
            item,
            required={"id", "shape"},
            optional={
                "density_g_cm3",
                "initial_pose",
                "material",
                "name",
                "part_number",
                "subassembly_id",
                "vendor",
            },
            path=path,
        )
        identifier = require_id(item["id"], path=f"{path}.id")
        if identifier in seen:
            raise DomainExecutionError("duplicate_component", f"duplicate component {identifier!r}")
        seen.add(identifier)
        shape_record, shape = _component_shape(
            item["shape"],
            scale=scale,
            artifact_bindings=artifact_bindings,
            artifact_resolver=artifact_resolver,
            path=f"{path}.shape",
        )
        if not shape.isValid() or not shape.Solids():
            raise DomainExecutionError("invalid_component", f"{identifier} is not a valid solid")
        pose = _pose(item.get("initial_pose", {}), scale=scale, path=f"{path}.initial_pose")
        # Exercise the shared type contract at admission rather than after kernel work.
        ComponentDefinition(identifier, pose)
        record = {
            "density_g_cm3": require_number(
                item.get("density_g_cm3", 1.0),
                path=f"{path}.density_g_cm3",
                minimum=0.0,
                maximum=30.0,
                strict_minimum=True,
            ),
            "id": identifier,
            "initial_pose": pose,
            "material": _bounded_optional(item.get("material")),
            "name": _bounded_optional(item.get("name")) or identifier,
            "part_number": _bounded_optional(item.get("part_number")) or identifier,
            "shape": shape_record,
            "subassembly_id": _bounded_optional(item.get("subassembly_id")),
            "vendor": _bounded_optional(item.get("vendor")),
        }
        records.append(record)
        shapes[identifier] = shape
    return records, shapes


def _component_shape(
    value: Any,
    *,
    scale: float,
    artifact_bindings: Mapping[str, Mapping[str, str]],
    artifact_resolver: Callable[[str, str, str], Path] | None,
    path: str,
) -> tuple[dict[str, Any], Any]:
    import cadquery as cq

    item = require_mapping(value, path=path)
    require_closed(item, required={"kind", "parameters"}, path=path)
    kind = require_enum(item["kind"], {"box", "cylinder", "import"}, path=f"{path}.kind")
    parameters = require_mapping(item["parameters"], path=f"{path}.parameters")
    if kind == "box":
        require_closed(
            parameters, required={"length", "width", "height"}, path=f"{path}.parameters"
        )
        length, width, height = (
            _positive(parameters[name], f"{path}.parameters.{name}") * scale
            for name in ("length", "width", "height")
        )
        shape = cq.Workplane("XY").box(length, width, height, centered=(True, True, False)).val()
    elif kind == "cylinder":
        require_closed(parameters, required={"radius", "height"}, path=f"{path}.parameters")
        radius = _positive(parameters["radius"], f"{path}.parameters.radius") * scale
        height = _positive(parameters["height"], f"{path}.parameters.height") * scale
        shape = cq.Solid.makeCylinder(radius, height)
    else:
        require_closed(
            parameters,
            required={"artifact_id", "format", "sha256"},
            path=f"{path}.parameters",
        )
        artifact_id = require_id(parameters["artifact_id"], path=f"{path}.artifact_id")
        expected = require_sha256(parameters["sha256"], path=f"{path}.sha256")
        format_name = require_enum(parameters["format"], {"iges", "step"}, path=f"{path}.format")
        binding = artifact_bindings.get(artifact_id)
        if binding is None or binding["sha256"] != expected or artifact_resolver is None:
            raise DomainExecutionError(
                "import_binding", "component import lacks a matching admitted artifact"
            )
        source = artifact_resolver(artifact_id, expected, binding["media_type"])
        if source.is_symlink() or not source.is_file() or sha256_file(source) != expected:
            raise DomainExecutionError("import_binding", "resolved component artifact changed")
        shape = (
            cq.importers.importStep(str(source)).val()
            if format_name == "step"
            else _read_iges(source)
        )
    return {"kind": kind, "parameters": parameters}, shape


def _read_iges(path: Path) -> Any:
    import cadquery as cq
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.IGESControl import IGESControl_Reader

    reader = IGESControl_Reader()
    if reader.ReadFile(str(path)) != IFSelect_RetDone:
        raise DomainExecutionError("import_binding", "IGES reader rejected the component")
    reader.TransferRoots()
    return cq.Shape(reader.OneShape())


def _mates(
    value: Any,
    shapes: Mapping[str, Any],
    *,
    scale: float,
) -> tuple[list[dict[str, Any]], list[Any], list[Any]]:
    from assembly_graph import JointDefinition, JointInterface, JointLimits

    records: list[dict[str, Any]] = []
    joints: list[Any] = []
    interfaces: list[Any] = []
    seen: set[str] = set()
    for index, source in enumerate(_plain_sequence(value, "mates", 256)):
        path = f"arguments.plan.mates[{index}]"
        item = require_mapping(source, path=path)
        require_closed(
            item,
            required={"child", "id", "parent", "type"},
            optional={
                "as_built",
                "axis",
                "child_frame",
                "initial_position",
                "limits",
                "motion_kind",
                "parent_frame",
                "reference_position",
            },
            path=path,
        )
        identifier = require_id(item["id"], path=f"{path}.id")
        if identifier in seen:
            raise DomainExecutionError("duplicate_mate", f"duplicate mate {identifier!r}")
        seen.add(identifier)
        parent = require_id(item["parent"], path=f"{path}.parent")
        child = require_id(item["child"], path=f"{path}.child")
        if parent not in shapes or child not in shapes:
            raise DomainExecutionError(
                "mate_component", f"{identifier} references a missing component"
            )
        mate_type = require_enum(item["type"], _MATE_TYPES, path=f"{path}.type")
        default_motion = "revolute" if mate_type == "concentric" else mate_type
        if default_motion == "slider":
            default_motion = "prismatic"
        elif default_motion in {"flush", "parallel"}:
            default_motion = "rigid"
        motion_kind = require_enum(
            item.get("motion_kind", default_motion),
            {"prismatic", "revolute", "rigid"},
            path=f"{path}.motion_kind",
        )
        axis = tuple(require_vector(item.get("axis", [0, 0, 1]), path=f"{path}.axis", size=3))
        parent_interface = f"{identifier}.parent"
        child_interface = f"{identifier}.child"
        interfaces.extend(
            [
                JointInterface(
                    parent_interface,
                    parent,
                    pose=_pose(
                        item.get("parent_frame", {}), scale=scale, path=f"{path}.parent_frame"
                    ),
                ),
                JointInterface(
                    child_interface,
                    child,
                    pose=_pose(
                        item.get("child_frame", {}), scale=scale, path=f"{path}.child_frame"
                    ),
                ),
            ]
        )
        coordinate_scale = scale if motion_kind == "prismatic" else 1.0
        limits_source = require_mapping(item.get("limits", {}), path=f"{path}.limits")
        require_closed(
            limits_source, required=set(), optional={"lower", "upper"}, path=f"{path}.limits"
        )
        lower = (
            require_number(limits_source["lower"], path=f"{path}.limits.lower") * coordinate_scale
            if "lower" in limits_source
            else None
        )
        upper = (
            require_number(limits_source["upper"], path=f"{path}.limits.upper") * coordinate_scale
            if "upper" in limits_source
            else None
        )
        initial = (
            require_number(item.get("initial_position", 0), path=f"{path}.initial_position")
            * coordinate_scale
        )
        reference = (
            require_number(item.get("reference_position", 0), path=f"{path}.reference_position")
            * coordinate_scale
        )
        joint = JointDefinition(
            identifier,
            parent,
            child,
            motion_kind,
            parent_interface=parent_interface,
            child_interface=child_interface,
            axis=axis,
            limits=JointLimits(lower, upper),
            initial_position=initial,
            reference_position=reference,
            as_built=bool(item.get("as_built", False)),
        )
        joints.append(joint)
        records.append(
            {
                "axis": list(axis),
                "child": child,
                "child_frame": _pose_mapping(interfaces[-1].pose),
                "id": identifier,
                "initial_position": initial,
                "limits": {"lower": lower, "upper": upper},
                "motion_kind": motion_kind,
                "parent": parent,
                "parent_frame": _pose_mapping(interfaces[-2].pose),
                "semantic_type": mate_type,
            }
        )
    return records, joints, interfaces


def _relations(value: Any, joints: Sequence[Any], *, scale: float) -> list[dict[str, Any]]:
    by_id = {joint.id: joint for joint in joints}
    records: list[dict[str, Any]] = []
    for index, source in enumerate(_plain_sequence(value, "relations", 128)):
        path = f"arguments.plan.relations[{index}]"
        item = require_mapping(source, path=path)
        require_closed(
            item,
            required={"driver_joint", "follower_joint", "id", "type"},
            optional={
                "base_radius",
                "center_distance",
                "closure_tolerance_links",
                "driver_teeth",
                "follower_teeth",
                "link_count",
                "lift",
                "offset",
                "phase_deg",
                "pitch",
                "pinion_pitch_diameter",
                "ratio",
            },
            path=path,
        )
        relation_type = require_enum(item["type"], _RELATION_TYPES, path=f"{path}.type")
        driver = require_id(item["driver_joint"], path=f"{path}.driver_joint")
        follower = require_id(item["follower_joint"], path=f"{path}.follower_joint")
        if driver not in by_id or follower not in by_id or driver == follower:
            raise DomainExecutionError("relation_joint", "relation joints are missing or identical")
        record: dict[str, Any] = {
            "driver_joint": driver,
            "follower_joint": follower,
            "id": require_id(item["id"], path=f"{path}.id"),
            "offset": require_number(item.get("offset", 0), path=f"{path}.offset"),
            "type": relation_type,
        }
        if relation_type == "gear":
            record["ratio"] = require_number(
                item["ratio"], path=f"{path}.ratio", minimum=-1000, maximum=1000
            )
        elif relation_type == "chain":
            record["driver_teeth"] = require_integer(
                item["driver_teeth"], path=f"{path}.driver_teeth", minimum=3, maximum=1000
            )
            record["follower_teeth"] = require_integer(
                item["follower_teeth"], path=f"{path}.follower_teeth", minimum=3, maximum=1000
            )
            record["pitch_mm"] = _positive(item["pitch"], f"{path}.pitch") * scale
            record["link_count"] = require_integer(
                item["link_count"], path=f"{path}.link_count", minimum=4, maximum=10_000
            )
            record["center_distance_mm"] = (
                _positive(item["center_distance"], f"{path}.center_distance") * scale
            )
            record["closure_tolerance_links"] = require_number(
                item.get("closure_tolerance_links", 0.05),
                path=f"{path}.closure_tolerance_links",
                minimum=0,
                maximum=0.5,
            )
            pitch_count = record["center_distance_mm"] / record["pitch_mm"]
            tooth_delta = record["follower_teeth"] - record["driver_teeth"]
            analytic_links = (
                2 * pitch_count
                + (record["driver_teeth"] + record["follower_teeth"]) / 2
                + tooth_delta**2 / (4 * math.pi**2 * pitch_count)
            )
            record["analytic_link_count"] = analytic_links
            record["link_count_error"] = abs(analytic_links - record["link_count"])
            record["closed_loop_length_mm"] = record["link_count"] * record["pitch_mm"]
            record["analytic_chain_length_mm"] = analytic_links * record["pitch_mm"]
            record["driver_pitch_diameter_mm"] = record["pitch_mm"] / math.sin(
                math.pi / record["driver_teeth"]
            )
            record["follower_pitch_diameter_mm"] = record["pitch_mm"] / math.sin(
                math.pi / record["follower_teeth"]
            )
            if record["link_count_error"] > record["closure_tolerance_links"]:
                raise DomainExecutionError(
                    "chain_closure",
                    "chain link count, pitch, tooth counts, and center distance do not close",
                    path=path,
                )
        elif relation_type == "rack_pinion":
            record["pinion_pitch_diameter_mm"] = (
                _positive(item["pinion_pitch_diameter"], f"{path}.pinion_pitch_diameter") * scale
            )
            record["offset"] *= scale
        else:
            record["base_radius_mm"] = (
                require_number(item.get("base_radius", 0), path=f"{path}.base_radius", minimum=0)
                * scale
            )
            record["lift_mm"] = _positive(item["lift"], f"{path}.lift") * scale
            record["phase_deg"] = require_number(
                item.get("phase_deg", 0), path=f"{path}.phase_deg", minimum=-36000, maximum=36000
            )
            record["offset"] *= scale
        records.append(record)
    if len({item["id"] for item in records}) != len(records):
        raise DomainExecutionError("duplicate_relation", "relation IDs must be unique")
    return records


def _motion(
    value: Any,
    *,
    kinematics: Any,
    joints: Sequence[Any],
    relations: Sequence[Mapping[str, Any]],
    scale: float,
) -> dict[str, Any]:
    if value is None:
        return {
            "analysis_class": "kinematic_only",
            "driver_joint": None,
            "duration_s": 0.0,
            "relation_residual_max": 0.0,
            "samples": [],
        }
    item = require_mapping(value, path="arguments.plan.motion")
    require_closed(
        item,
        required={"driver_joint", "end", "samples", "start"},
        optional={"duration_s"},
        path="arguments.plan.motion",
    )
    by_id = {joint.id: joint for joint in joints}
    driver = require_id(item["driver_joint"], path="arguments.plan.motion.driver_joint")
    if driver not in by_id or by_id[driver].kind.value == "rigid":
        raise DomainExecutionError("motion_driver", "motion driver must be a movable joint")
    coordinate_scale = scale if by_id[driver].kind.value == "prismatic" else 1.0
    start = require_number(item["start"], path="arguments.plan.motion.start") * coordinate_scale
    end = require_number(item["end"], path="arguments.plan.motion.end") * coordinate_scale
    count = require_integer(
        item["samples"], path="arguments.plan.motion.samples", minimum=2, maximum=121
    )
    duration = require_number(
        item.get("duration_s", 1.0),
        path="arguments.plan.motion.duration_s",
        minimum=0,
        maximum=3600,
    )
    samples: list[dict[str, Any]] = []
    maximum_residual = 0.0
    for index in range(count):
        fraction = index / (count - 1)
        driver_value = start + fraction * (end - start)
        positions = dict(kinematics.joint_positions)
        positions[driver] = driver_value
        expected: dict[str, float] = {}
        for relation in relations:
            if relation["driver_joint"] not in positions:
                continue
            follower_value = _relation_value(relation, positions[relation["driver_joint"]])
            positions[relation["follower_joint"]] = follower_value
            expected[relation["follower_joint"]] = follower_value
        solved = kinematics.solve(positions, strict=True)
        residual = max(
            (
                abs(solved.joint_positions[joint_id] - target)
                for joint_id, target in expected.items()
            ),
            default=0.0,
        )
        maximum_residual = max(maximum_residual, residual)
        samples.append(_pose_sample(solved, index, duration * fraction, driver_value))
    return {
        "analysis_class": "kinematic_only",
        "driver_joint": driver,
        "duration_s": duration,
        "relation_residual_max": maximum_residual,
        "samples": samples,
    }


def _relation_value(relation: Mapping[str, Any], driver: float) -> float:
    relation_type = relation["type"]
    offset = float(relation["offset"])
    if relation_type == "gear":
        return offset + driver * float(relation["ratio"])
    if relation_type == "chain":
        return offset + driver * float(relation["driver_teeth"]) / float(relation["follower_teeth"])
    if relation_type == "rack_pinion":
        return offset + driver * math.pi * float(relation["pinion_pitch_diameter_mm"]) / 360.0
    angle = math.radians(driver + float(relation["phase_deg"]))
    return (
        offset
        + float(relation["base_radius_mm"])
        + 0.5 * float(relation["lift_mm"]) * (1.0 - math.cos(angle))
    )


def _contacts(
    value: Any,
    *,
    shapes: Mapping[str, Any],
    samples: Sequence[Mapping[str, Any]],
    scale: float,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for index, source in enumerate(_plain_sequence(value, "contact_pairs", 128)):
        path = f"arguments.plan.contact_pairs[{index}]"
        item = require_mapping(source, path=path)
        require_closed(
            item,
            required={"first", "id", "minimum_clearance", "second"},
            path=path,
        )
        first = require_id(item["first"], path=f"{path}.first")
        second = require_id(item["second"], path=f"{path}.second")
        if first not in shapes or second not in shapes or first == second:
            raise DomainExecutionError("contact_component", "contact pair components are invalid")
        required = (
            require_number(item["minimum_clearance"], path=f"{path}.minimum_clearance", minimum=0)
            * scale
        )
        clearances: list[float] = []
        interferences: list[float] = []
        for sample in samples:
            first_shape = shapes[first].located(_location_from_mapping(sample["poses"][first]))
            second_shape = shapes[second].located(_location_from_mapping(sample["poses"][second]))
            intersection = first_shape.intersect(second_shape)
            volume = max(0.0, float(intersection.Volume()))
            distance = 0.0 if volume > 1e-9 else float(first_shape.distance(second_shape))
            clearances.append(distance)
            interferences.append(volume)
        minimum = min(clearances)
        maximum_interference = max(interferences)
        result.append(
            {
                "first": first,
                "id": require_id(item["id"], path=f"{path}.id"),
                "maximum_interference_mm3": maximum_interference,
                "minimum_clearance_mm": minimum,
                "required_clearance_mm": required,
                "second": second,
                "status": "pass"
                if maximum_interference <= 1e-9 and minimum + 1e-9 >= required
                else "fail",
            }
        )
    return result


def _exploded(
    value: Any,
    *,
    component_records: Sequence[Mapping[str, Any]],
    poses: Mapping[str, Any],
    scale: float,
) -> dict[str, Any]:
    from assembly_graph import Pose

    if value is None:
        return {"poses": dict(poses), "state": {"enabled": False, "vectors_mm": {}}}
    item = require_mapping(value, path="arguments.plan.exploded")
    require_closed(item, required={"vectors"}, path="arguments.plan.exploded")
    component_ids = {record["id"] for record in component_records}
    vectors: dict[str, tuple[float, ...]] = {}
    for index, source in enumerate(_plain_sequence(item["vectors"], "exploded.vectors", 128)):
        record = require_mapping(source, path=f"arguments.plan.exploded.vectors[{index}]")
        require_closed(
            record,
            required={"component_id", "vector"},
            path=f"arguments.plan.exploded.vectors[{index}]",
        )
        component_id = require_id(
            record["component_id"],
            path=f"arguments.plan.exploded.vectors[{index}].component_id",
        )
        if component_id not in component_ids or component_id in vectors:
            raise DomainExecutionError(
                "exploded_component", "exploded vector references a missing or duplicate component"
            )
        vectors[component_id] = tuple(
            component * scale
            for component in require_vector(
                record["vector"],
                path=f"arguments.plan.exploded.vectors[{index}].vector",
                size=3,
            )
        )
    exploded_poses = {
        component_id: Pose(
            t=tuple(
                pose.t[index] + vectors.get(component_id, (0.0, 0.0, 0.0))[index]
                for index in range(3)
            ),
            q=pose.q,
        )
        for component_id, pose in poses.items()
    }
    return {
        "poses": exploded_poses,
        "state": {
            "enabled": True,
            "vectors_mm": {key: list(value) for key, value in sorted(vectors.items())},
        },
    }


def _mass_properties(
    records: Sequence[Mapping[str, Any]],
    shapes: Mapping[str, Any],
    poses: Mapping[str, Any],
) -> dict[str, Any]:
    masses: list[float] = []
    centers: list[tuple[float, float, float]] = []
    for item in records:
        shape = shapes[item["id"]]
        mass = float(shape.Volume()) / 1000.0 * float(item["density_g_cm3"])
        local = shape.Center()
        center = poses[item["id"]].apply((float(local.x), float(local.y), float(local.z)))
        masses.append(mass)
        centers.append(center)
    total = sum(masses)
    if total <= 0.0:
        raise DomainExecutionError("assembly_mass", "assembly mass must be positive")
    cog = [
        sum(mass * center[index] for mass, center in zip(masses, centers)) / total
        for index in range(3)
    ]
    return {"center_of_gravity_mm": cog, "mass_g": total}


def _located_shapes(shapes: Mapping[str, Any], poses: Mapping[str, Any]) -> list[Any]:
    return [shapes[key].located(_location(poses[key])) for key in sorted(shapes)]


def _export_step(shapes: Sequence[Any], path: Path) -> None:
    import cadquery as cq

    compound = cq.Compound.makeCompound(list(shapes))
    export_deterministic_step(compound, path)
    if not path.is_file() or path.stat().st_size <= 0:
        raise DomainExecutionError("assembly_export", "STEP export was not produced")


def _verify_step(path: Path, *, expected_solids: int) -> None:
    import cadquery as cq

    imported = cq.importers.importStep(str(path)).val()
    if not imported.isValid() or len(imported.Solids()) != expected_solids:
        raise DomainExecutionError("assembly_roundtrip", "STEP solid count or validity changed")


def _bom_csv(records: Sequence[Mapping[str, Any]]) -> str:
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(
        stream,
        fieldnames=[
            "component_id",
            "part_number",
            "name",
            "material",
            "vendor",
            "subassembly_id",
            "quantity",
        ],
        lineterminator="\n",
    )
    writer.writeheader()
    for item in sorted(records, key=lambda record: record["id"]):
        writer.writerow(
            {
                "component_id": item["id"],
                "material": item["material"] or "",
                "name": item["name"],
                "part_number": item["part_number"],
                "quantity": 1,
                "subassembly_id": item["subassembly_id"] or "",
                "vendor": item["vendor"] or "",
            }
        )
    return stream.getvalue()


def _pose(value: Any, *, scale: float, path: str) -> Any:
    from assembly_graph import Pose, quat_from_axis_angle

    item = require_mapping(value, path=path)
    require_closed(item, required=set(), optional={"rotation", "translation"}, path=path)
    translation = tuple(
        coordinate * scale
        for coordinate in require_vector(
            item.get("translation", [0, 0, 0]), path=f"{path}.translation", size=3
        )
    )
    rotation = require_mapping(item.get("rotation", {}), path=f"{path}.rotation")
    require_closed(
        rotation, required=set(), optional={"angle_deg", "axis"}, path=f"{path}.rotation"
    )
    angle = require_number(
        rotation.get("angle_deg", 0),
        path=f"{path}.rotation.angle_deg",
        minimum=-36000,
        maximum=36000,
    )
    axis = tuple(
        require_vector(rotation.get("axis", [0, 0, 1]), path=f"{path}.rotation.axis", size=3)
    )
    try:
        quaternion = quat_from_axis_angle(axis, angle) if angle else (1.0, 0.0, 0.0, 0.0)
    except ValueError as exc:
        raise DomainExecutionError("pose_axis", "rotation axis must be non-zero") from exc
    return Pose(t=translation, q=quaternion)


def _location(pose: Any) -> Any:
    import cadquery as cq
    from OCP.gp import gp_Quaternion, gp_Trsf

    transform = gp_Trsf()
    transform.SetRotation(gp_Quaternion(pose.q[1], pose.q[2], pose.q[3], pose.q[0]))
    transform.SetTranslationPart(cq.Vector(*pose.t).wrapped)
    return cq.Location(transform)


def _location_from_mapping(value: Mapping[str, Any]) -> Any:
    from assembly_graph import Pose

    return _location(Pose(t=tuple(value["translation_mm"]), q=tuple(value["quaternion_wxyz"])))


def _pose_mapping(pose: Any) -> dict[str, Any]:
    return {"quaternion_wxyz": list(pose.q), "translation_mm": list(pose.t)}


def _pose_sample(result: Any, index: int, time_s: float, parameter: float) -> dict[str, Any]:
    return {
        "index": index,
        "joint_positions": dict(result.joint_positions),
        "parameter": parameter,
        "poses": {key: _pose_mapping(value) for key, value in sorted(result.poses.items())},
        "time_s": time_s,
    }


def _component_state(item: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **{key: value for key, value in item.items() if key != "initial_pose"},
        "initial_pose": _pose_mapping(item["initial_pose"]),
    }


def _plain_sequence(value: Any, path: str, maximum: int) -> list[Any]:
    if not isinstance(value, list) or len(value) > maximum:
        raise DomainExecutionError("invalid_array", f"{path} must be a bounded array", path=path)
    return value


def _exports(value: Any) -> list[str]:
    exports = _plain_sequence(value, "exports", 8)
    if any(item not in {"exploded_step", "step"} for item in exports) or len(set(exports)) != len(
        exports
    ):
        raise DomainExecutionError("assembly_exports", "assembly exports are invalid")
    return sorted(exports)


def _positive(value: Any, path: str) -> float:
    return require_number(value, path=path, minimum=0, strict_minimum=True)


def _bounded_optional(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > 256:
        raise DomainExecutionError("assembly_metadata", "component metadata must be bounded text")
    return value.strip()
