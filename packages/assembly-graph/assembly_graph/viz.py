"""Mermaid visualization generators for dependency graph and frame tree."""

from __future__ import annotations

from design_state import Entity, Frame


def _escape_id(id_: str) -> str:
    """Escape ID for use in Mermaid. Dashes are OK in quotes."""
    return f'"{id_}"'


def _get_entity_label(entity: Entity) -> str:
    """Extract a friendly label for the entity, falling back to ID."""
    # Check common fields for different entity types
    if hasattr(entity, "name") and getattr(entity, "name"):
        return str(getattr(entity, "name"))
    if hasattr(entity, "stable_key") and getattr(entity, "stable_key"):
        return str(getattr(entity, "stable_key"))
    if hasattr(entity, "description") and getattr(entity, "description"):
        return str(getattr(entity, "description"))
    if hasattr(entity, "kind") and getattr(entity, "kind"):
        return str(getattr(entity, "kind"))
    return entity.id


def dep_graph_mermaid(entities: list[Entity]) -> str:
    """Generate a Mermaid "graph TD" representation of the dependency graph.
    
    Nodes are styled with specific shapes depending on their ID prefix:
      - cmp (Component): stadium ([label])
      - ifc (Interface): hexagon {{label}}
      - spec (Part Spec): subroutine [[label]]
      - mate (Mate): circle ((label))
      - other: rectangle [label]
    """
    if not entities:
        return "graph TD"

    lines = ["graph TD"]
    entity_ids = {e.id for e in entities}
    
    # 1. Define nodes
    nodes_code = []
    for e in entities:
        escaped_id = _escape_id(e.id)
        label = _get_entity_label(e)
        # Escape any double quotes inside the label to prevent breaking Mermaid syntax
        safe_label = label.replace('"', '\\"')
        
        # Check prefix
        if e.id.startswith("cmp-"):
            shape = '(["' + safe_label + '"])'
        elif e.id.startswith("ifc-"):
            shape = '{{"' + safe_label + '"}}'
        elif e.id.startswith("spec-"):
            shape = '[["' + safe_label + '"]]'
        elif e.id.startswith("mate-"):
            shape = '(("' + safe_label + '"))'
        else:
            shape = '["' + safe_label + '"]'
            
        nodes_code.append(f"    {escaped_id}{shape}")
        
    # Sort nodes for deterministic output
    nodes_code.sort()
    lines.extend(nodes_code)

    # 2. Define edges
    edges_code = []
    for e in entities:
        escaped_id = _escape_id(e.id)
        for dep_id in e.depends_on():
            if dep_id in entity_ids:
                escaped_dep_id = _escape_id(dep_id)
                # Edges from depends_on: entity -> its upstream dependencies
                edges_code.append(f"    {escaped_id} --> {escaped_dep_id}")
                
    # Sort edges for deterministic output
    edges_code.sort()
    lines.extend(edges_code)

    return "\n".join(lines)


def frame_tree_mermaid(entities: list[Entity]) -> str:
    """Generate a Mermaid representation of the parent -> child frame tree.
    
    Only considers Frame entities. Edges point from parent -> child.
    If a frame has transform_to_parent, it is shown as an edge label.
    """
    if not entities:
        return "graph TD"

    frames = [e for e in entities if isinstance(e, Frame)]
    if not frames:
        return "graph TD"

    lines = ["graph TD"]
    
    # 1. Define nodes for frames
    nodes_code = []
    for f in frames:
        escaped_id = _escape_id(f.id)
        label = f.name if f.name else f.id
        safe_label = label.replace('"', '\\"')
        nodes_code.append(f'    {escaped_id}["{safe_label}"]')
        
    nodes_code.sort()
    lines.extend(nodes_code)

    # 2. Define edges parent -> child
    edges_code = []
    frame_ids = {f.id for f in frames}
    for f in frames:
        if f.parent and f.parent in frame_ids:
            parent_escaped = _escape_id(f.parent)
            child_escaped = _escape_id(f.id)
            
            if f.transform_to_parent:
                lbl = f.transform_to_parent
                # If the transform entity is available, we could enrich the label,
                # but standard transform ID is clean and expected.
                # Let's escape the label safely for mermaid.
                safe_lbl = lbl.replace('"', '\\"')
                edges_code.append(f'    {parent_escaped} -->|"{safe_lbl}"| {child_escaped}')
            else:
                edges_code.append(f"    {parent_escaped} --> {child_escaped}")
                
    edges_code.sort()
    lines.extend(edges_code)

    return "\n".join(lines)
