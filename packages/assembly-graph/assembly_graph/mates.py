"""Mate solver v0 (ADR-007): tree of mates, no general 6-DOF solving.

Each component is placed by exactly one mate chaining it to an already-placed
component. Solving a mate yields the pose of B's frame such that B's interface
coincides with A's interface (with offset/clocking params).

Interface placement inside its component frame comes from interface.spec:
  origin_in_frame: [x,y,z]  (default [0,0,0])
  normal: [x,y,z]           (default [0,0,1])
  clocking_ref: [x,y,z]     optional in-plane reference direction
"""

from __future__ import annotations

from design_state import Interface, Mate

from .transform import Pose, quat_between_vectors, quat_from_axis_angle

Vec3 = tuple[float, float, float]


def interface_pose_in_component(ifc: Interface) -> Pose:
    """Pose of the interface frame within its component's frame: origin at the
    pattern origin, +Z along the interface normal."""
    origin = tuple(ifc.spec.get("origin_in_frame", (0.0, 0.0, 0.0)))
    normal = tuple(ifc.spec.get("normal", (0.0, 0.0, 1.0)))
    return Pose(t=origin, q=quat_between_vectors((0.0, 0.0, 1.0), normal))


SOLVABLE_KINDS = {"hole_pattern_align", "plane_on_plane", "rail_grip", "fixed_offset", "concentric", "fastened"}


def solve_mate(
    mate: Mate,
    ifc_a: Interface,
    ifc_b: Interface,
    pose_a_component: Pose,
) -> Pose:
    """Return the world pose of B's component frame.

    The mate makes B's interface coincide with A's interface, mirrored:
    B's interface normal is anti-parallel to A's (surfaces facing each other),
    unless params["align_normals"] == 1 (parallel, e.g. rail_grip sliding fit).
    Params: offset_mm (along A's interface normal), clocking_deg (about the normal).

    **concentric** — aligns the z-axes of both interfaces (anti-parallel unless
    align_normals=1) and locks their XY origins together but does NOT constrain
    the axial offset.  ``axial_offset_mm`` (default 0) translates B along A's
    interface normal after alignment.

    **fastened** — identical placement math to hole_pattern_align (a fastened
    joint is a pattern-align + implied fasteners; dof_removed=6).
    """
    if mate.kind not in SOLVABLE_KINDS:
        raise ValueError(f"mate kind {mate.kind} not solvable in v0")

    # ------------------------------------------------------------------ concentric
    if mate.kind == "concentric":
        axial_offset = mate.params.get("axial_offset_mm", 0.0)
        clocking = mate.params.get("clocking_deg", 0.0)
        align = mate.params.get("align_normals", 0.0) == 1.0

        ifc_a_world = pose_a_component.compose(interface_pose_in_component(ifc_a))

        # B's z-axis anti-parallel to A's (coaxial, facing each other) unless
        # align_normals=1 (parallel, same direction).
        flip = Pose(q=(0.0, 1.0, 0.0, 0.0)) if not align else Pose()  # 180° about X
        clock = Pose(q=quat_from_axis_angle((0.0, 0.0, 1.0), clocking))
        # axial_offset_mm moves B along A's interface normal (no XY shift).
        lift = Pose(t=(0.0, 0.0, axial_offset))
        ifc_b_world = ifc_a_world.compose(lift).compose(clock).compose(flip)

        return ifc_b_world.compose(interface_pose_in_component(ifc_b).inverse())

    # ------------------------------------------------------------------ fastened
    # A fastened joint is placement-equivalent to hole_pattern_align: the
    # interface origins coincide (anti-parallel normals by default), with
    # optional offset_mm and clocking_deg.  The distinction (implied fasteners,
    # dof_removed=6) is semantic, not geometric — the solver treats them the same.
    # Fall through to the shared placement logic below.

    offset = mate.params.get("offset_mm", 0.0)
    clocking = mate.params.get("clocking_deg", 0.0)
    align = mate.params.get("align_normals", 0.0) == 1.0

    ifc_a_world = pose_a_component.compose(interface_pose_in_component(ifc_a))

    # Target pose of B's interface in world: at A's interface origin, offset
    # along A's normal; z-axis flipped unless align_normals.
    flip = Pose(q=(0.0, 1.0, 0.0, 0.0)) if not align else Pose()  # 180° about X
    clock = Pose(q=quat_from_axis_angle((0.0, 0.0, 1.0), clocking))
    lift = Pose(t=(0.0, 0.0, offset))
    ifc_b_world = ifc_a_world.compose(lift).compose(clock).compose(flip)

    return ifc_b_world.compose(interface_pose_in_component(ifc_b).inverse())


def solve_assembly(
    mates: list[Mate],
    interfaces: dict[str, Interface],
    root_component: str,
    root_pose: Pose = Pose(),
) -> dict[str, Pose]:
    """Solve component world poses from a tree of mates rooted at root_component.

    Convention: mate side `a` is the already-placed component, side `b` the one
    being placed. Returns {component_id: Pose}. Raises on re-placement
    (over-constraint) or unplaceable components (disconnected graph).
    """
    poses: dict[str, Pose] = {root_component: root_pose}
    pending = list(mates)
    progress = True
    while pending and progress:
        progress = False
        for m in pending[:]:
            if m.a.component in poses:
                if m.b.component in poses:
                    raise ValueError(
                        f"{m.id}: component {m.b.component} already placed (over-constrained; "
                        "extra mates must be checks, not placements)"
                    )
                poses[m.b.component] = solve_mate(
                    m, interfaces[m.a.interface], interfaces[m.b.interface],
                    poses[m.a.component],
                )
                pending.remove(m)
                progress = True
    if pending:
        unplaced = sorted({m.b.component for m in pending})
        raise ValueError(f"unplaceable components (no mate chain to root): {unplaced}")
    return poses
