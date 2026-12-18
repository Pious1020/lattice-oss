"""AssemblyGraph facade: wraps FrameTree, DependencyGraph, and the mate solver.

Pure wrapper – no new algorithms. All heavy lifting is delegated to:
  - assembly_graph.frames.FrameTree
  - assembly_graph.depgraph.DependencyGraph
  - assembly_graph.mates.solve_assembly / interface_pose_in_component
"""

from __future__ import annotations

from design_state import Component, DirtyNode, Entity, Interface, Mate

from .depgraph import DependencyGraph
from .frames import FrameTree
from .mates import interface_pose_in_component, solve_assembly
from .transform import Pose


class AssemblyGraph:
    """Single entry-point for assembly queries.

    Parameters
    ----------
    entities:
        Flat list of all design-state entities that make up the assembly
        (Components, Interfaces, Mates, Frames, Transforms, …).
    """

    def __init__(self, entities: list[Entity]) -> None:
        self._entities = entities

        # Typed indexes
        self.components: dict[str, Component] = {
            e.id: e for e in entities if isinstance(e, Component)
        }
        self.interfaces: dict[str, Interface] = {
            e.id: e for e in entities if isinstance(e, Interface)
        }
        self.mates: dict[str, Mate] = {e.id: e for e in entities if isinstance(e, Mate)}

        # Sub-structures
        self._frame_tree = FrameTree(entities)
        self._dep_graph = DependencyGraph(entities)

        # Solve cache – populated lazily by solve()
        self._poses: dict[str, Pose] | None = None
        self._solved_root: str | None = None  # root used for cached result

    # ------------------------------------------------------------------
    # Solving
    # ------------------------------------------------------------------

    def solve(self, root_component: str | None = None) -> dict[str, Pose]:
        """Compute world poses for every component.

        The root component is the one whose world pose is the identity (origin).
        When *root_component* is ``None`` the root is auto-detected as the
        component that appears on the ``a`` side of a mate but never on the ``b``
        side (i.e. it is never placed by a mate, it is the anchor).

        The result is cached; call :meth:`mark_dirty` to invalidate.
        """
        if root_component is None:
            b_components: set[str] = {m.b.component for m in self.mates.values()}
            a_only = [
                cid for cid in self.components
                if cid not in b_components
                and any(m.a.component == cid for m in self.mates.values())
            ]
            if not a_only:
                # Fallback: no mates at all – single component or empty; use any component.
                candidates = list(self.components)
                if not candidates:
                    self._poses = {}
                    self._solved_root = None
                    return self._poses
                root_component = candidates[0]
            elif len(a_only) == 1:
                root_component = a_only[0]
            else:
                raise ValueError(
                    f"Cannot auto-detect root component: multiple candidates {a_only}. "
                    "Pass root_component explicitly."
                )

        # Return cached result when the root is unchanged and cache is valid.
        if self._poses is not None and self._solved_root == root_component:
            return self._poses

        self._poses = solve_assembly(
            list(self.mates.values()),
            self.interfaces,
            root_component,
        )
        self._solved_root = root_component
        return self._poses

    # ------------------------------------------------------------------
    # Transform queries (require prior solve)
    # ------------------------------------------------------------------

    def world_transform(self, component_id: str) -> Pose:
        """Return the cached world pose for *component_id*.

        Raises :exc:`RuntimeError` if :meth:`solve` has not been called yet, and
        :exc:`KeyError` if *component_id* is not in the solve result.
        """
        if self._poses is None:
            raise RuntimeError(
                "Assembly has not been solved yet. Call solve() before querying transforms."
            )
        if component_id not in self._poses:
            raise KeyError(f"Component {component_id!r} not found in solve result.")
        return self._poses[component_id]

    def relative_transform(self, a_id: str, b_id: str) -> Pose:
        """Return the pose of B expressed in A's frame: inv(world_a) ∘ world_b."""
        world_a = self.world_transform(a_id)
        world_b = self.world_transform(b_id)
        return world_a.inverse().compose(world_b)

    # ------------------------------------------------------------------
    # Dependency / dirty propagation
    # ------------------------------------------------------------------

    def dependents_of(self, entity_id: str) -> list[str]:
        """Transitive downstream dependents of *entity_id* (BFS order, IDs only)."""
        dirty_nodes = self._dep_graph.dirty_from(entity_id)
        return [d.entity for d in dirty_nodes]

    def mark_dirty(self, entity_id: str) -> list[DirtyNode]:
        """Return all downstream dirty nodes caused by a change to *entity_id*.

        Also invalidates the cached solve result so that the next call to
        :meth:`solve` re-computes transforms.
        """
        self._poses = None
        self._solved_root = None
        return self._dep_graph.dirty_from(entity_id)

    def rebuild_order(self, ids: set[str]) -> list[str]:
        """Topological order (upstream first) for the given set of entity IDs."""
        return self._dep_graph.topo_order(ids)

    # ------------------------------------------------------------------
    # Interface queries
    # ------------------------------------------------------------------

    def interface_world_pose(self, interface_id: str) -> Pose:
        """World pose of an interface: world pose of its component ∘ interface-in-component."""
        ifc = self.interfaces[interface_id]
        comp_world = self.world_transform(ifc.component)
        return comp_world.compose(interface_pose_in_component(ifc))
