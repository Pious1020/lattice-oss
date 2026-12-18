from __future__ import annotations

from typing import Literal

from design_state.models import Entity, Interface, PartSpec, Requirement, Mate, Component
from assembly_graph.patterns import expand_pattern


def _vec_approx_equal(v1: tuple[float, ...], v2: tuple[float, ...], tol: float = 1e-6) -> bool:
    if len(v1) != len(v2):
        return False
    return all(abs(a - b) <= tol for a, b in zip(v1, v2))


def compare_interface_sets(
    old: dict[str, Interface], new: dict[str, Interface]
) -> Literal["added", "removed", "geometry_changed", "unchanged"]:
    old_ids = set(old.keys())
    new_ids = set(new.keys())

    if new_ids - old_ids:
        return "added"
    if old_ids - new_ids:
        return "removed"

    for i_id in old_ids:
        o = old[i_id]
        n = new[i_id]

        o_pat = expand_pattern(o.spec)
        n_pat = expand_pattern(n.spec)
        if len(o_pat) != len(n_pat):
            return "geometry_changed"
        for p1, p2 in zip(o_pat, n_pat):
            if not _vec_approx_equal(p1, p2):
                return "geometry_changed"

        o_dia = o.spec.get("hole_dia_mm")
        n_dia = n.spec.get("hole_dia_mm")
        if o_dia != n_dia:
            if o_dia is None or n_dia is None or abs(float(o_dia) - float(n_dia)) > 1e-6:
                return "geometry_changed"

        o_orig = o.spec.get("origin_in_frame", (0.0, 0.0, 0.0))
        n_orig = n.spec.get("origin_in_frame", (0.0, 0.0, 0.0))
        if not _vec_approx_equal(o_orig, n_orig):
            return "geometry_changed"

        o_norm = o.spec.get("normal", (0.0, 0.0, 1.0))
        n_norm = n.spec.get("normal", (0.0, 0.0, 1.0))
        if not _vec_approx_equal(o_norm, n_norm):
            return "geometry_changed"

    return "unchanged"


def classify_change(old_entity: Entity, new_entity: Entity) -> Literal["param_only", "interface_affecting", "topology"]:
    if old_entity.type != new_entity.type or old_entity.id != new_entity.id:
        return "topology"

    if isinstance(old_entity, Mate) and isinstance(new_entity, Mate):
        if old_entity.a != new_entity.a or old_entity.b != new_entity.b or old_entity.kind != new_entity.kind:
            return "topology"

    if isinstance(old_entity, Interface) and isinstance(new_entity, Interface):
        if (
            old_entity.component != new_entity.component
            or old_entity.kind != new_entity.kind
            or old_entity.frame != new_entity.frame
            or old_entity.stable_key != new_entity.stable_key
        ):
            return "topology"
        cmp = compare_interface_sets({old_entity.id: old_entity}, {new_entity.id: new_entity})
        if (
            cmp == "geometry_changed"
            or old_entity.spec != new_entity.spec
            or old_entity.mates_with_kinds != new_entity.mates_with_kinds
        ):
            return "interface_affecting"

    if isinstance(old_entity, PartSpec) and isinstance(new_entity, PartSpec):
        if set(old_entity.must_satisfy_interfaces) != set(new_entity.must_satisfy_interfaces):
            return "interface_affecting"

    if isinstance(old_entity, Component) and isinstance(new_entity, Component):
        if old_entity.kind == "fastener" and new_entity.kind == "fastener":
            if old_entity.fastener and new_entity.fastener:
                if (
                    old_entity.fastener.thread != new_entity.fastener.thread
                    or old_entity.fastener.head_dia_mm != new_entity.fastener.head_dia_mm
                ):
                    return "interface_affecting"

    if isinstance(old_entity, Requirement) and isinstance(new_entity, Requirement):
        if old_entity.params != new_entity.params:
            return "param_only"

    return "param_only"


def classify_change_sets(old_entities: list[Entity], new_entities: list[Entity]) -> Literal["param_only", "interface_affecting", "topology"]:
    old_dict = {e.id: e for e in old_entities}
    new_dict = {e.id: e for e in new_entities}

    if set(old_dict.keys()) != set(new_dict.keys()):
        return "topology"

    worst: Literal["param_only", "interface_affecting", "topology"] = "param_only"
    for eid, old_e in old_dict.items():
        new_e = new_dict[eid]
        res = classify_change(old_e, new_e)
        if res == "topology":
            return "topology"
        if res == "interface_affecting":
            worst = "interface_affecting"
    return worst
