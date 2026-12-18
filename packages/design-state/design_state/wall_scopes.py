"""Which wall-thickness measurement scopes constitute complete global coverage.

ONE DEFINITION FOR EVERY CONSUMER. `validator.checks` reads the set to decide whether a
wall measurement covered the whole solid; `validator.checks_fasteners` reads one member
because its own arithmetic is Z-specific. Before this module those were two separate copies,
which is how adding the X and Y scopes on 2026-08-05 silently made both under-credit a
complete measurement.

THE PRODUCER CANNOT IMPORT THIS, and that is not an oversight. `cad_runner.step_measurements`
mints these strings while running inside containment, where the sandbox has no `design_state`
-- importing it there fails with `ModuleNotFoundError: No module named 'design_state'`,
measured on 2026-08-05 when exactly that was tried. Its dependency list is minimal on purpose.
So the kernel keeps its own literals and the two sides are held in agreement by
`test_the_wall_scope_vocabulary_agrees_across_the_containment_boundary`, which runs outside
containment and can see both. Where a shared constant is impossible, a test that fails on
drift is the next best thing.

## What "exact global" means here

A scope is exact and global when its probe set is proven to cover the whole solid, so the
minimum it reports is the minimum for the PART rather than for a sampled region:

  complete_axis_aligned_box_face_centers
      a six-face, all-planar, axis-aligned solid filling its bounding box. Every face
      centre is probed and the geometry admits no thinner path between them.

  complete_axis_aligned_{z,x,y}_prismatic_boundary_pairs
      every boundary face is classified and every unordered pair is evaluated by exact
      line/face intersection. The three differ only in which coordinate axis the part's
      cylinders lie on; the completeness argument is identical and axis-free, which is why
      all three belong here and why a part's measurability must not depend on how it
      happens to sit in the assembly frame.

Scopes deliberately ABSENT from this set, because they are partial by construction:
`incomplete_automatic_face_centers`, `incomplete_configured_sampling`,
`incomplete_thickness_exceeded_envelope`, `configured_critical_zones`,
`missing_configured_solid_coverage`, and `all_solid_set_members`, which is an aggregate
whose members must each be checked against this set rather than trusted wholesale.
"""

from __future__ import annotations

from typing import Final

WALL_SCOPE_BOX_FACE_CENTERS: Final = "complete_axis_aligned_box_face_centers"
WALL_SCOPE_Z_PRISMATIC_PAIRS: Final = "complete_axis_aligned_z_prismatic_boundary_pairs"
WALL_SCOPE_X_PRISMATIC_PAIRS: Final = "complete_axis_aligned_x_prismatic_boundary_pairs"
WALL_SCOPE_Y_PRISMATIC_PAIRS: Final = "complete_axis_aligned_y_prismatic_boundary_pairs"
# A solid whose volume equals pi*r^2*h is the cylinder its faces describe, so its
# lateral through-material distance is the diameter at every point and its axial one
# is the height. There is no taper and no thinner edge, which is what makes face-centre
# sampling complete here rather than merely convenient.
WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER: Final = "exact_right_circular_cylinder"

# The aggregate scope for a multi-solid part. NOT exact-global on its own: each member
# summary carries its own scope and must be checked against `EXACT_GLOBAL_WALL_SCOPES`.
WALL_SCOPE_ALL_SOLID_SET_MEMBERS: Final = "all_solid_set_members"

EXACT_GLOBAL_WALL_SCOPES: Final[frozenset[str]] = frozenset(
    {
        WALL_SCOPE_BOX_FACE_CENTERS,
        WALL_SCOPE_Z_PRISMATIC_PAIRS,
        WALL_SCOPE_X_PRISMATIC_PAIRS,
        WALL_SCOPE_Y_PRISMATIC_PAIRS,
        WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER,
    }
)

__all__ = [
    "EXACT_GLOBAL_WALL_SCOPES",
    "WALL_SCOPE_ALL_SOLID_SET_MEMBERS",
    "WALL_SCOPE_BOX_FACE_CENTERS",
    "WALL_SCOPE_EXACT_RIGHT_CIRCULAR_CYLINDER",
    "WALL_SCOPE_X_PRISMATIC_PAIRS",
    "WALL_SCOPE_Y_PRISMATIC_PAIRS",
    "WALL_SCOPE_Z_PRISMATIC_PAIRS",
]
