from __future__ import annotations

from engineering_workspaces.cam import evaluate_cam_dfm, simulate_plan

from test_cam_operations import representative_chain


def test_bounded_simulation_reports_removal_gouge_remainder_paths_time_and_replay() -> None:
    workspace, plan = representative_chain()
    checkpoints = []
    report = simulate_plan(workspace, plan, checkpoint=lambda: checkpoints.append(True))
    repeated = simulate_plan(workspace, plan)
    assert report.to_dict() == repeated.to_dict()
    assert report.grid_dimensions == (20, 20, 4)
    assert report.removed_voxels > 0
    assert report.gouged_target_voxels is not None
    assert report.gouged_target_voxels > 0
    assert report.remaining_stock_voxels is not None
    assert report.rapid_path_mm > 0
    assert report.feed_path_mm > 0
    assert report.plunge_path_mm > 0
    assert report.estimated_motion_time_s is not None
    assert report.estimated_motion_time_s > 0
    assert report.safe is False
    assert {issue.code for issue in report.issues} >= {"target_gouge"}
    assert checkpoints


def test_missing_target_is_preserved_as_not_evaluated_and_dfm_unknowns_are_not_fabricated() -> None:
    workspace, plan = representative_chain()
    from dataclasses import replace

    workspace = replace(workspace, target=None)
    # The plan is digest-bound, so create the same operations against the new workspace.
    from test_cam_operations import PARAMETERS
    from engineering_workspaces.cam import Pocket2DOperation, plan_operation

    plan = plan_operation(
        workspace,
        Pocket2DOperation(
            "op.pocket",
            "tool.endmill.2mm",
            "region.main",
            4,
            3,
            PARAMETERS,
            stepdown_mm=1,
            stepover_mm=1,
        ),
    )
    report = simulate_plan(workspace, plan)
    assert report.remaining_stock_voxels is None
    assert report.gouged_target_voxels is None
    assert any(issue.code == "target_unavailable" and issue.severity == "unknown" for issue in report.issues)
    dfm = evaluate_cam_dfm(workspace, plan, report)
    assert dfm.disposition.machine_ready is False
    assert any(item.status == "not_evaluated" for item in dfm.cam_findings)
    assert dfm.evaluator_result is None or any(
        item["status"] == "not_evaluated" for item in dfm.evaluator_result["findings"]
    )
