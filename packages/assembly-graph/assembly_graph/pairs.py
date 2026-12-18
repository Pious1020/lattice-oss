"""Candidate interference pairs calculation based on AABB bounding box overlaps."""

from __future__ import annotations

from design_state import Component
from assembly_graph.transform import Pose


def aabb_overlap(
    a_min: tuple[float, float, float],
    a_max: tuple[float, float, float],
    b_min: tuple[float, float, float],
    b_max: tuple[float, float, float],
    margin: float,
) -> bool:
    """Check if two Axis-Aligned Bounding Boxes (AABBs), inflated by a margin, overlap.

    Parameters
    ----------
    a_min : tuple[float, float, float]
        Minimum coordinates of box A.
    a_max : tuple[float, float, float]
        Maximum coordinates of box A.
    b_min : tuple[float, float, float]
        Minimum coordinates of box B.
    b_max : tuple[float, float, float]
        Maximum coordinates of box B.
    margin : float
        The margin by which both bounding boxes are inflated.

    Returns
    -------
    bool
        True if the inflated bounding boxes overlap, False otherwise.
    """
    for i in range(3):
        a_low = a_min[i] - margin
        a_high = a_max[i] + margin
        b_low = b_min[i] - margin
        b_high = b_max[i] + margin

        if a_high < b_low or b_high < a_low:
            return False
    return True


def candidate_pairs(
    components: list[Component],
    poses: dict[str, Pose],
    margin_mm: float = 2.0,
) -> list[tuple[str, str]]:
    """Find pairs of components whose world-space AABBs overlap.

    Fasteners are skipped. AABBs are computed by transforming the 8 local
    corners of the bounding box (defined by `geometry.bbox_mm` symmetrically
    around the origin) by their respective world poses.

    Parameters
    ----------
    components : list[Component]
        The list of components to check.
    poses : dict[str, Pose]
        World poses for each component.
    margin_mm : float, default 2.0
        The margin to inflate AABBs for overlap checking.

    Returns
    -------
    list[tuple[str, str]]
        A list of overlapping component ID pairs, ordered deterministically.
        Each pair is a tuple (id1, id2) where id1 < id2.
    """
    # 1. Filter out fastener components and components without a bbox_mm or pose
    valid_components = []
    aabbs = {}

    for c in components:
        # Skip fastener components
        if c.kind == "fastener" or (hasattr(c, "fastener") and c.fastener is not None):
            continue

        if c.geometry is None or c.geometry.bbox_mm is None:
            continue

        pose = poses.get(c.id)
        if pose is None:
            continue

        # Get bounding box dimensions in local frame
        dx, dy, dz = c.geometry.bbox_mm

        # Local corners assuming box is centered at local origin:
        # [-dx/2, dx/2] x [-dy/2, dy/2] x [-dz/2, dz/2]
        hx, hy, hz = dx / 2.0, dy / 2.0, dz / 2.0
        local_corners = [
            (-hx, -hy, -hz),
            (-hx, -hy, hz),
            (-hx, hy, -hz),
            (-hx, hy, hz),
            (hx, -hy, -hz),
            (hx, -hy, hz),
            (hx, hy, -hz),
            (hx, hy, hz),
        ]

        # Transform all corners to world coordinates
        world_corners = [pose.apply(p) for p in local_corners]

        # Compute world-space AABB limits
        xs = [p[0] for p in world_corners]
        ys = [p[1] for p in world_corners]
        zs = [p[2] for p in world_corners]

        world_min = (min(xs), min(ys), min(zs))
        world_max = (max(xs), max(ys), max(zs))

        valid_components.append(c)
        aabbs[c.id] = (world_min, world_max)

    # 2. Find overlapping pairs
    pairs: list[tuple[str, str]] = []
    n = len(valid_components)
    for i in range(n):
        c1 = valid_components[i]
        min1, max1 = aabbs[c1.id]
        for j in range(i + 1, n):
            c2 = valid_components[j]
            min2, max2 = aabbs[c2.id]

            if aabb_overlap(min1, max1, min2, max2, margin_mm):
                # Ensure deterministic pair order (id1 < id2)
                id1, id2 = sorted([c1.id, c2.id])
                pairs.append((id1, id2))

    # 3. Sort pairs list deterministically
    pairs.sort()
    return pairs
