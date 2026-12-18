from __future__ import annotations

import hashlib
from dataclasses import FrozenInstanceError

import pytest

from engineering_workspaces.cam import (
    ArtifactBinding,
    Bounds3D,
    BoxStock,
    CamCatalog,
    CamValidationError,
    CamWorkspace,
    CuttingTool,
    Fixture,
    FrameTransform,
    HeightPolicy,
    HolderSection,
    MachineDefinition,
    MachiningRegion,
    ManufacturingDisposition,
    MaterialFact,
    TargetDefinition,
    TolerancePolicy,
    builtin_postprocessor,
)


def digest(label: str) -> str:
    return hashlib.sha256(label.encode()).hexdigest()


def make_workspace(*, target: bool = True, island: bool = False) -> CamWorkspace:
    generation = "gen-0001"
    source_sha = digest("source-geometry")
    holder = (HolderSection(offset_from_tip_mm=12, length_mm=8, diameter_mm=8),)
    endmill = CuttingTool(
        id="tool.endmill.2mm",
        version="v1",
        digest=digest("tool-endmill"),
        kind="flat_end_mill",
        diameter_mm=2,
        flute_length_mm=8,
        overall_length_mm=30,
        stickout_mm=12,
        flute_count=2,
        shank_diameter_mm=2,
        holder_sections=holder,
        supported_operations=("adaptive_2d", "bore", "contour", "face", "pocket_2d"),
        standard=True,
    )
    drill = CuttingTool(
        id="tool.drill.1mm",
        version="v1",
        digest=digest("tool-drill"),
        kind="drill",
        diameter_mm=1,
        flute_length_mm=8,
        overall_length_mm=30,
        stickout_mm=12,
        flute_count=2,
        shank_diameter_mm=1,
        holder_sections=holder,
        supported_operations=("drill",),
        standard=True,
        point_angle_deg=118,
    )
    region = MachiningRegion(
        id="region.main",
        source_artifact_id="geometry.main",
        source_sha256=source_sha,
        frame_id="wcs.main",
        plane_origin_mm=(0, 0, 4),
        plane_normal=(0, 0, 1),
        x_axis=(1, 0, 0),
        outer_loop_uv_mm=((0, 0), (20, 0), (20, 20), (0, 20)),
        island_loops_uv_mm=(((8, 8), (12, 8), (12, 12), (8, 12)),) if island else (),
    )
    target_definition = (
        TargetDefinition(
            id="target.nominal",
            digest=digest("target"),
            occupied_boxes_wcs_mm=(Bounds3D((0, 0, 0), (20, 20, 3)),),
        )
        if target
        else None
    )
    return CamWorkspace(
        id="workspace.cam",
        generation=generation,
        source_geometry=ArtifactBinding(
            id="geometry.main",
            kind="step_geometry",
            sha256=source_sha,
            size_bytes=128,
            generation=generation,
        ),
        machine=MachineDefinition(
            id="machine.three_axis",
            version="v1",
            digest=digest("machine"),
            axis_limits_mm=Bounds3D((-50, -50, -20), (100, 100, 100)),
            spindle_rpm_min=100,
            spindle_rpm_max=24_000,
            max_feed_mm_min=5_000,
            rapid_mm_min=10_000,
            coolant_modes=("flood", "off"),
            supported_cycles=("drill", "peck", "spot"),
        ),
        stock=BoxStock(
            id="stock.main",
            bounds_wcs_mm=Bounds3D((0, 0, 0), (20, 20, 4)),
            material_id="material.aluminum",
            digest=digest("stock"),
        ),
        wcs=FrameTransform("wcs.main"),
        fixtures=(Fixture("fixture.remote", Bounds3D((35, 0, 0), (40, 5, 20)), digest("fixture")),),
        tools=(endmill, drill),
        material=MaterialFact(
            "material.aluminum", "v1", digest("material"), standard=True
        ),
        postprocessor=builtin_postprocessor(),
        regions=(region,),
        heights=HeightPolicy(stock_top_z_mm=4, retract_z_mm=6, safe_z_mm=10),
        tolerances=TolerancePolicy(path_tolerance_mm=0.05, simulation_resolution_mm=1),
        target=target_definition,
        process_capability_tolerance_mm=0.1,
        functional_tolerance_plus_mm=0.1,
        functional_tolerance_minus_mm=0.1,
    )


def make_catalog(workspace: CamWorkspace) -> CamCatalog:
    return CamCatalog(
        machines=(workspace.machine,),
        tools=workspace.tools,
        materials=(workspace.material,),
        postprocessors=(workspace.postprocessor,),
    )


def test_cam_workspace_is_immutable_hash_bound_and_explicitly_unapproved() -> None:
    workspace = make_workspace()
    assert workspace.digest == workspace.digest
    assert workspace.region("region.main").source_sha256 == workspace.source_geometry.sha256
    assert ManufacturingDisposition().to_dict() == {
        "approval_state": "unapproved",
        "machine_ready": False,
        "human_manufacturing_approval_required": True,
    }
    with pytest.raises(FrozenInstanceError):
        workspace.id = "changed"  # type: ignore[misc]


def test_immutable_catalog_resolves_only_exact_versioned_digests() -> None:
    workspace = make_workspace()
    catalog = make_catalog(workspace)
    assert (
        catalog.resolve_machine(
            workspace.machine.id,
            workspace.machine.version,
            workspace.machine.digest,
        )
        == workspace.machine
    )
    with pytest.raises(CamValidationError, match="unknown or digest-mismatched"):
        catalog.resolve_tool(
            workspace.tools[0].id,
            workspace.tools[0].version,
            digest("wrong-tool"),
        )


def test_workspace_rejects_stale_region_and_nonopaque_artifact_identifiers() -> None:
    from dataclasses import replace

    workspace = make_workspace()
    stale = MachiningRegion(
        id="region.stale",
        source_artifact_id="geometry.main",
        source_sha256=digest("different"),
        frame_id="wcs.main",
        plane_origin_mm=(0, 0, 4),
        plane_normal=(0, 0, 1),
        x_axis=(1, 0, 0),
        outer_loop_uv_mm=((0, 0), (20, 0), (20, 20), (0, 20)),
    )
    with pytest.raises(CamValidationError, match="region is not bound"):
        from engineering_workspaces.cam import CuttingParameters, FaceOperation, plan_operation

        plan_operation(
            replace(workspace, regions=(stale,)),
            FaceOperation(
                "op.face",
                "tool.endmill.2mm",
                "region.stale",
                4,
                3.5,
                CuttingParameters(10_000, 500, 100),
            ),
        )
    with pytest.raises(CamValidationError, match="opaque"):
        ArtifactBinding("/tmp/result", "step", digest("x"), 10, "gen")
