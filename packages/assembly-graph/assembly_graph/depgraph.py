"""Dependency graph + dirty downstream propagation (lattice_ops/ASSEMBLY_GRAPH.md).

Edges come from Entity.depends_on(): entity -> its upstream deps.
Dirty propagation walks the REVERSE edges: change X -> everything derived from X is dirty.
"""

from __future__ import annotations

from collections import defaultdict, deque

from design_state import DirtyNode, Entity


class DependencyGraph:
    def __init__(self, entities: list[Entity]):
        self.entities: dict[str, Entity] = {e.id: e for e in entities}
        self.upstream: dict[str, list[str]] = {}
        self.downstream: dict[str, list[str]] = defaultdict(list)
        for e in entities:
            deps = [d for d in e.depends_on() if d in self.entities]
            self.upstream[e.id] = deps
            for d in deps:
                self.downstream[d].append(e.id)

    def dirty_from(self, changed_id: str, state_version: str | None = None) -> list[DirtyNode]:
        """All downstream entities invalidated by a change, with causal paths, in BFS order."""
        if changed_id not in self.entities:
            raise KeyError(f"unknown entity {changed_id}")
        out: list[DirtyNode] = []
        paths: dict[str, list[str]] = {changed_id: [changed_id]}
        q = deque([changed_id])
        visited = {changed_id}
        n = 0
        while q:
            cur = q.popleft()
            for nxt in self.downstream.get(cur, []):
                if nxt in visited:
                    continue
                visited.add(nxt)
                paths[nxt] = paths[cur] + [nxt]
                out.append(
                    DirtyNode(
                        id=f"dirty-{changed_id}-{n:03d}",
                        entity=nxt,
                        reason={"changed": changed_id, "path": paths[nxt]},
                        state_version=state_version,
                    )
                )
                n += 1
                q.append(nxt)
        return out

    def topo_order(self, ids: set[str]) -> list[str]:
        """Topological order (upstream first) restricted to `ids`. Cheap Kahn's."""
        indeg = {i: 0 for i in ids}
        for i in ids:
            for d in self.upstream.get(i, []):
                if d in ids:
                    indeg[i] += 1
        q = deque(sorted(i for i, d in indeg.items() if d == 0))
        out = []
        while q:
            cur = q.popleft()
            out.append(cur)
            for nxt in self.downstream.get(cur, []):
                if nxt in ids:
                    indeg[nxt] -= 1
                    if indeg[nxt] == 0:
                        q.append(nxt)
        if len(out) != len(ids):
            raise ValueError("dependency cycle detected")
        return out

    def has_dirty_upstream(self, entity_id: str, pending_dirty: set[str]) -> bool:
        """True if any (transitive) upstream dependency is in the pending dirty set."""
        seen = set()
        q = deque(self.upstream.get(entity_id, []))
        while q:
            cur = q.popleft()
            if cur in seen:
                continue
            seen.add(cur)
            if cur in pending_dirty:
                return True
            q.extend(self.upstream.get(cur, []))
        return False
