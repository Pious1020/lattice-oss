from __future__ import annotations

import pytest

from engineering_workspaces.cam import (
    Adaptive2DOperation,
    BoreOperation,
    CamValidationError,
    ContourOperation,
    CuttingParameters,
    DrillOperation,
    FaceOperation,
    HoleLocation,
    Pocket2DOperation,
    Tab,
    plan_operation,
    postprocess_plan,
    validate_safe_gcode,
)

from test_cam_models import make_workspace


PARAMETERS = CuttingParameters(10_000, 500, 100, "flood")


def representative_chain():
    workspace = make_workspace()
    pocket = plan_operation(
        workspace,
        Pocket2DOperation(
            "op.pocket",
            "tool.endmill.2mm",
            "region.main",
            4,
            3,
            PARAMETERS,
            stepdown_mm=0.5,
            stepover_mm=1,
            pattern="offset",
        ),
    )
    contour = plan_operation(
        workspace,
        ContourOperation(
            "op.contour",
            "tool.endmill.2mm",
            "region.main",
            4,
            2,
            PARAMETERS,
            side="outside",
            stepdown_mm=1,
        ),
        pocket,
    )
    drill = plan_operation(
        workspace,
        DrillOperation(
            "op.drill",
            "tool.drill.1mm",
            "region.main",
            4,
            0.5,
            PARAMETERS,
            holes=(HoleLocation("hole.a", (5, 5)), HoleLocation("hole.b", (15, 15))),
            cycle="drill",
        ),
        contour,
    )
    return workspace, drill


def test_representative_pocket_contour_drill_chain_is_deterministic_neutral_tpir() -> None:
    workspace, plan = representative_chain()
    _, repeated = representative_chain()
    assert plan.to_dict() == repeated.to_dict()
    assert [record.kind for record in plan.operations] == ["pocket_2d", "contour", "drill"]
    assert [motion.sequence for motion in plan.motions] == list(range(len(plan.motions)))
    assert {motion.kind for motion in plan.motions} >= {"rapid", "feed", "plunge"}
    assert plan.disposition.machine_ready is False
    assert workspace.source_geometry.sha256 in plan.source_digests
    gcode = postprocess_plan(plan, workspace.postprocessor)
    validate_safe_gcode(gcode)
    assert gcode == postprocess_plan(plan, workspace.postprocessor)
    assert b"APPROVAL=UNAPPROVED MACHINE_READY=FALSE" in gcode


def test_face_adaptive_and_bore_have_typed_deterministic_motion() -> None:
    workspace = make_workspace()
    operations = (
        FaceOperation(
            "op.face",
            "tool.endmill.2mm",
            "region.main",
            4,
            3.8,
            PARAMETERS,
            strategy="parallel",
            stepover_mm=1,
        ),
        Adaptive2DOperation(
            "op.adaptive",
            "tool.endmill.2mm",
            "region.main",
            4,
            3,
            PARAMETERS,
            optimal_load_mm=0.5,
            maximum_engagement_degrees=90,
            stepdown_mm=0.5,
            entry_strategy="ramp",
        ),
        BoreOperation(
            "op.bore",
            "tool.endmill.2mm",
            "region.main",
            4,
            2,
            PARAMETERS,
            holes=(HoleLocation("hole.bore", (6, 6)),),
            final_diameter_mm=4,
            pitch_mm=1,
            interpolation="helical",
        ),
    )
    kinds = []
    for operation in operations:
        plan = plan_operation(workspace, operation)
        kinds.append(plan.operations[0].kind)
        assert plan.motions
    assert kinds == ["face", "adaptive_2d", "bore"]


def test_adaptive_paths_respect_island_clearance_and_unknown_rest_ids_fail_closed() -> None:
    workspace = make_workspace(island=True)
    operation = Adaptive2DOperation(
        "op.adaptive",
        "tool.endmill.2mm",
        "region.main",
        4,
        3,
        PARAMETERS,
        optimal_load_mm=0.5,
        stepdown_mm=1,
    )
    plan = plan_operation(workspace, operation)
    cutting = [motion for motion in plan.motions if motion.kind != "rapid"]
    assert all(not (8 < motion.end_mm[0] < 12 and 8 < motion.end_mm[1] < 12) for motion in cutting)
    with pytest.raises(CamValidationError, match="rest machining"):
        plan_operation(
            workspace,
            Adaptive2DOperation(
                "op.rest",
                "tool.endmill.2mm",
                "region.main",
                4,
                3,
                PARAMETERS,
                optimal_load_mm=0.5,
                stepdown_mm=1,
                rest_from_operation_ids=("op.missing",),
            ),
        )


def test_pocket_islands_face_leads_and_contour_tabs_are_explicit_motion_phases() -> None:
    workspace = make_workspace(island=True)
    pocket = plan_operation(
        workspace,
        Pocket2DOperation(
            "op.island_pocket",
            "tool.endmill.2mm",
            "region.main",
            4,
            3,
            PARAMETERS,
            pattern="offset",
            stepdown_mm=1,
            stepover_mm=1,
        ),
    )
    assert all(
        not (8 < motion.end_mm[0] < 12 and 8 < motion.end_mm[1] < 12)
        for motion in pocket.motions
        if motion.kind != "rapid"
    )
    face = plan_operation(
        workspace,
        FaceOperation(
            "op.face_leads",
            "tool.endmill.2mm",
            "region.main",
            4,
            3.8,
            PARAMETERS,
            stepover_mm=1,
            lead_in_mm=1.5,
            lead_out_mm=2,
        ),
    )
    assert {motion.phase for motion in face.motions} >= {"lead_in", "lead_out"}
    contour = plan_operation(
        workspace,
        ContourOperation(
            "op.tabs",
            "tool.endmill.2mm",
            "region.main",
            4,
            1,
            PARAMETERS,
            side="outside",
            stepdown_mm=1,
            tabs=(Tab(0.25, 2, 1), Tab(0.75, 2, 1)),
        ),
    )
    assert any(motion.phase == "tab" and motion.end_mm[2] > 1 for motion in contour.motions)


def test_planner_rejects_declared_fixture_sweep_before_publishing_tpir() -> None:
    from dataclasses import replace

    from engineering_workspaces.cam import Bounds3D, Fixture
    from test_cam_models import digest

    workspace = make_workspace()
    workspace = replace(
        workspace,
        fixtures=(Fixture("fixture.blocking", Bounds3D((8, 8, 0), (12, 12, 20)), digest("blocking")),),
    )
    with pytest.raises(CamValidationError, match="fixture"):
        plan_operation(
            workspace,
            Pocket2DOperation(
                "op.blocked",
                "tool.endmill.2mm",
                "region.main",
                4,
                3,
                PARAMETERS,
                stepdown_mm=1,
                stepover_mm=1,
            ),
        )
