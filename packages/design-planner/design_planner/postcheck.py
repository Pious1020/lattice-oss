"""Deterministic fail-closed checks for model-authored design plans."""

from __future__ import annotations

import math
from pathlib import Path

from design_state import Envelope, FastenerSpec, check_integrity
from generation_loop import PartBrief
from recipe_library.fixtures.hardware import FASTENER_SPECS

from .models import DesignPlan


def postcheck_plan(plan: DesignPlan) -> list[str]:
    """Return deterministic consistency errors; an empty list means buildable."""
    errors: list[str] = []
    component_ids = {component.id for component in plan.components}
    if len(component_ids) != len(plan.components):
        errors.append("component IDs must be unique")
    if plan.brief.project != plan.project.id:
        errors.append(
            f"design brief references project {plan.brief.project}, not {plan.project.id}"
        )
    if set(plan.project.components) != component_ids:
        errors.append("project components must exactly match the planned component IDs")

    frame_ids = {frame.id for frame in plan.frames}
    if len(frame_ids) != len(plan.frames):
        errors.append("frame IDs must be unique")
    for component in plan.components:
        if component.frame is None or component.frame not in frame_ids:
            errors.append(f"component {component.id} must reference a declared frame")

    interface_ids: set[str] = set()
    mate_ids: set[str] = set()
    interfaces_by_component: dict[str, set[str]] = {
        component_id: set() for component_id in component_ids
    }
    relationship_fasteners: list[tuple[FastenerSpec, str]] = []
    for relationship in plan.interfaces:
        for side_name, interface in (("a", relationship.a), ("b", relationship.b)):
            if interface.id in interface_ids:
                errors.append(f"interface {interface.id} is declared more than once")
            interface_ids.add(interface.id)
            if interface.component not in component_ids:
                errors.append(
                    f"interface {interface.id} {side_name} references missing component "
                    f"{interface.component}"
                )
            else:
                interfaces_by_component[interface.component].add(interface.id)
            if interface.frame not in frame_ids:
                errors.append(
                    f"interface {interface.id} references missing frame {interface.frame}"
                )
        mate = relationship.mate
        if mate.id in mate_ids:
            errors.append(f"mate {mate.id} is declared more than once")
        mate_ids.add(mate.id)
        for side_name, side, interface in (
            ("a", mate.a, relationship.a),
            ("b", mate.b, relationship.b),
        ):
            if side.component not in component_ids:
                errors.append(
                    f"mate {mate.id} {side_name} references missing component {side.component}"
                )
            if side.interface != interface.id or side.component != interface.component:
                errors.append(f"mate {mate.id} {side_name} does not match its declared interface")
        if relationship.fastener is not None:
            _check_fastener(relationship.fastener, f"mate {mate.id}", errors)
            relationship_fasteners.append((relationship.fastener, f"mate {mate.id}"))

    for component in plan.components:
        expected_interfaces = interfaces_by_component[component.id]
        if set(component.interfaces) != expected_interfaces:
            errors.append(
                f"component {component.id} interfaces must exactly match its declared interfaces"
            )
    for fastener, label in relationship_fasteners:
        missing_joins = set(fastener.joins) - component_ids
        if missing_joins:
            errors.append(
                f"{label} fastener joins missing components: "
                + ", ".join(sorted(missing_joins))
            )
        missing_through = set(fastener.through_interfaces) - interface_ids
        if missing_through:
            errors.append(
                f"{label} fastener references missing interfaces: "
                + ", ".join(sorted(missing_through))
            )

    for component in plan.components:
        _check_envelope(
            component.approximate_envelope,
            f"component {component.id} approximate envelope",
            errors,
        )
        if component.fastener is not None:
            _check_fastener(component.fastener, f"component {component.id}", errors)

    briefs_by_id: dict[str, PartBrief] = {}
    for brief in plan.part_briefs:
        if brief.brief_id in briefs_by_id:
            errors.append(f"generation brief {brief.brief_id} is declared more than once")
        briefs_by_id[brief.brief_id] = brief
        if brief.output_root != Path("runs") or brief.recipe_db_path is not None:
            errors.append(
                f"generation brief {brief.brief_id} must not contain model-authored runtime paths"
            )

    generated_components = {
        component.id for component in plan.components if component.kind == "generated"
    }
    assigned_components: set[str] = set()
    assigned_briefs: set[str] = set()
    for component in plan.components:
        brief_id = component.generation_brief_id
        if component.kind == "generated" and brief_id is None:
            continue
        if brief_id is None:
            continue
        # A brief may be assigned to more than one component. That is the same part
        # appearing more than once in an assembly, not a planning error: the brief
        # is the definition and each component is an occurrence of it. The envelope
        # check below still runs per occurrence, so every occurrence must fit.
        assigned_briefs.add(brief_id)
        brief = briefs_by_id.get(brief_id)
        if brief is None:
            errors.append(
                f"component {component.id} references missing generation brief {brief_id}"
            )
            continue
        assigned_components.add(component.id)
        _check_brief_envelope(brief, component.approximate_envelope, errors)

    missing_briefs = generated_components - assigned_components
    if missing_briefs:
        errors.append(
            "generated components missing part briefs: " + ", ".join(sorted(missing_briefs))
        )
    unassigned_briefs = set(briefs_by_id) - assigned_briefs
    if unassigned_briefs:
        errors.append(
            "generation briefs not assigned to components: "
            + ", ".join(sorted(unassigned_briefs))
        )

    for pose in plan.assembly_pose_plan:
        if pose.mate_id not in mate_ids:
            errors.append(f"assembly pose references missing mate {pose.mate_id}")
        translation = pose.transform.translation_mm
        rotation = pose.transform.rotation_quat
        if not all(math.isfinite(value) for value in (*translation, *rotation)):
            errors.append(f"assembly pose {pose.mate_id} has non-finite transform")

    for assumption in plan.assumptions:
        unknown = set(assumption.affects) - (
            component_ids
            | interface_ids
            | mate_ids
            | {f"spec-{brief.brief_id}" for brief in plan.part_briefs}
        )
        if unknown:
            errors.append(
                f"assumption {assumption.id} affects unknown entities: "
                + ", ".join(sorted(unknown))
            )

    for issue in check_integrity(plan.state_entities()):
        errors.append(
            f"design_state {issue['severity']} for {issue['entity']}: {issue['message']}"
        )

    return errors


def _check_brief_envelope(
    brief: PartBrief,
    envelope: Envelope,
    errors: list[str],
) -> None:
    extents = tuple(
        upper - lower for lower, upper in zip(envelope.min, envelope.max, strict=True)
    )
    assertions = {assertion.fact: assertion for assertion in brief.assertions}
    for fact, extent in zip(
        ("bbox_size_x_mm", "bbox_size_y_mm", "bbox_size_z_mm"),
        extents,
        strict=True,
    ):
        assertion = assertions.get(fact)
        if assertion is None or assertion.operator != "within":
            errors.append(
                f"generation brief {brief.brief_id} requires a within assertion for {fact}"
            )
            continue
        if abs(assertion.expected - extent) > assertion.tolerance:
            errors.append(
                f"generation brief {brief.brief_id} {fact} does not agree with its "
                "component envelope"
            )


def _check_envelope(envelope: Envelope, label: str, errors: list[str]) -> None:
    minimum = envelope.min
    maximum = envelope.max
    values = (*minimum, *maximum)
    if not all(math.isfinite(value) for value in values):
        errors.append(f"{label} must contain only finite values")
    extents = tuple(upper - lower for lower, upper in zip(minimum, maximum, strict=True))
    if any(math.isfinite(extent) and extent <= 0 for extent in extents):
        errors.append(f"{label} must have positive X, Y, and Z extents")
    if any(math.isfinite(extent) and extent > 2_000.0 for extent in extents):
        errors.append(f"{label} exceeds the planner's bounded 2000 mm part scope")


def _check_fastener(spec: FastenerSpec, label: str, errors: list[str]) -> None:
    if spec.thread not in FASTENER_SPECS:
        supported = ", ".join(FASTENER_SPECS)
        errors.append(
            f"{label} uses unsupported fastener {spec.thread!r}; hardware table has {supported}"
        )
    if not math.isfinite(spec.length_mm) or spec.length_mm <= 0:
        errors.append(f"{label} fastener length must be finite and positive")
