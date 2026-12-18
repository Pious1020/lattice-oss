import math
from itertools import combinations

import pytest
from assembly_graph.patterns import expand_pattern
from cad_generation import generate_script
from cad_ir import BasePlate, Hole, build_part_ir
from design_state import Component, Interface, Mate, PartSpec
from examples.adapter_plate.state_builder import (
    CAM_PITCH,
    CAM_TARGET_SIZE,
    CAM_TARGET_T,
    PLATE_SIZE,
    PLATE_T,
    build_state,
    hole_probes_for,
)


def test_static_adapter_rotates_target_into_eight_distinct_planned_holes():
    entities, _ = build_state()
    by_id = {entity.id: entity for entity in entities}
    source = by_id["ifc-adapter-nema-holes"]
    target = by_id["ifc-adapter-cam-inserts"]
    reference_target = by_id["ifc-cam-target-holes"]
    reference_component = by_id["cmp-cam-target"]
    camera_screws = by_id["cmp-screws-cam"]
    target_mate = by_id["mate-camtarget-to-adapter"]
    spec = by_id["spec-adapter"]
    target_spec = by_id["spec-cam-target"]
    assert isinstance(source, Interface)
    assert isinstance(target, Interface)
    assert isinstance(reference_target, Interface)
    assert isinstance(reference_component, Component)
    assert isinstance(camera_screws, Component)
    assert camera_screws.fastener is not None
    assert camera_screws.fastener.standard == "LATTICE-FASTENER-POLICY"
    assert isinstance(target_mate, Mate)
    assert isinstance(spec, PartSpec)
    assert isinstance(target_spec, PartSpec)
    assert reference_component.kind == "generated"
    assert target_spec.component == reference_component.id
    assert reference_component.geometry.bbox_mm == (
        CAM_TARGET_SIZE,
        CAM_TARGET_SIZE,
        CAM_TARGET_T,
    )

    source_points = expand_pattern(source.spec)
    target_points = expand_pattern(target.spec)
    assert target.spec["pattern"] == "points"
    assert len(source_points) == len(target_points) == 4
    assert len(set(source_points + target_points)) == 8

    target_distances = sorted(
        math.dist(first, second) for first, second in combinations(target_points, 2)
    )
    assert target_distances[:4] == pytest.approx([CAM_PITCH] * 4)
    assert target_distances[4:] == pytest.approx([CAM_PITCH * math.sqrt(2.0)] * 2)

    reference_points = expand_pattern(reference_target.spec)
    reference_half_x = reference_component.geometry.bbox_mm[0] / 2
    reference_half_y = reference_component.geometry.bbox_mm[1] / 2
    reference_hole_radius = reference_target.spec["hole_dia_mm"] / 2
    assert all(
        abs(x) + reference_hole_radius <= reference_half_x
        and abs(y) + reference_hole_radius <= reference_half_y
        for x, y in reference_points
    )
    assert target_mate.params["clocking_deg"] == 45.0
    assert reference_target.spec["installation_sequence"] == "preinstall_before_mating"
    assert source.spec["installation_sequence"] == "preinstall_before_mating"
    angle = math.radians(target_mate.params["clocking_deg"])
    rotated_reference_points = [
        (
            x * math.cos(angle) - y * math.sin(angle),
            x * math.sin(angle) + y * math.cos(angle),
        )
        for x, y in reference_points
    ]
    assert all(
        any(math.dist(rotated, planned) < 1e-9 for planned in target_points)
        for rotated in rotated_reference_points
    )

    probes = hole_probes_for(target)
    assert len(probes) == 4
    assert [(probe["origin"][0], probe["origin"][1]) for probe in probes] == target_points
    assert {probe["origin"][2] for probe in probes} == {PLATE_T / 2}

    interfaces = {
        entity.id: entity for entity in entities if isinstance(entity, Interface)
    }
    planned = build_part_ir(spec, interfaces)
    base = next(feature for feature in planned.features if isinstance(feature, BasePlate))
    assert (base.size_x_mm, base.size_y_mm, base.thickness_mm) == (
        PLATE_SIZE,
        PLATE_SIZE,
        PLATE_T,
    )
    planned_pattern_holes = [
        feature
        for feature in planned.features
        if isinstance(feature, Hole)
        and feature.provenance.interface
        in {"ifc-adapter-nema-holes", "ifc-adapter-cam-inserts"}
    ]
    assert len(planned_pattern_holes) == 8
    assert {hole.position for hole in planned_pattern_holes} == set(
        source_points + target_points
    )
    assert ".box(62, 62, 5" in generate_script(planned)
    assert spec.envelope_bbox_mm.min == (-31.0, -31.0, -0.1)
    assert spec.envelope_bbox_mm.max == (31.0, 31.0, 5.1)

    target_ir = build_part_ir(target_spec, interfaces)
    target_base = next(
        feature for feature in target_ir.features if isinstance(feature, BasePlate)
    )
    assert (
        target_base.size_x_mm,
        target_base.size_y_mm,
        target_base.thickness_mm,
    ) == (CAM_TARGET_SIZE, CAM_TARGET_SIZE, CAM_TARGET_T)
    target_holes = [
        feature
        for feature in target_ir.features
        if isinstance(feature, Hole)
        and feature.provenance.interface == "ifc-cam-target-holes"
    ]
    assert len(target_holes) == 4
    assert {hole.position for hole in target_holes} == set(reference_points)
