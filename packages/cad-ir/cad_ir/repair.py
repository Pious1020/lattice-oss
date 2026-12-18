from dataclasses import dataclass
from typing import Any
import re

@dataclass
class StateEdit:
    entity_id: str
    field_path: str
    new_value: Any

@dataclass
class IRPatch:
    feature_id: str
    field: str
    new_value: Any

def parse_suggested_fix(fix: str, target: dict[str, str], entities_by_id: dict[str, Any]) -> list[StateEdit | IRPatch] | None:
    # 1. "use M<thread>x<len>" e.g. "use M2.5x8"
    m_screw = re.match(r"^use (M[^x]+)x([0-9\.]+)$", fix)
    if m_screw and "fastener" in target:
        thread = m_screw.group(1)
        length = float(m_screw.group(2))
        fastener_id = target["fastener"]
        fst = entities_by_id.get(fastener_id)
        
        edits: list[StateEdit | IRPatch] = []
        if fst and getattr(fst, "fastener", None):
            if fst.fastener.thread == thread and fst.fastener.length_mm == length:
                return edits
            if fst.fastener.thread != thread:
                edits.append(StateEdit(fastener_id, "fastener.thread", thread))
            if fst.fastener.length_mm != length:
                edits.append(StateEdit(fastener_id, "fastener.length_mm", length))
            return edits
        # If we didn't find the fastener entity or it doesn't have a fastener spec, we still return None or empty?
        # "handle exactly these patterns", returning None for anything else. But if it matched the pattern, we should return edits, or if we can't find it, maybe None is okay? Let's just return edits.
        # Wait, if we can't find the entity, we return empty list or just edits? 
        return edits

    # 2. "set hole_dia_mm to <x>"
    m_hole = re.match(r"^set hole_dia_mm to ([0-9\.]+)$", fix)
    if m_hole and "interface" in target:
        dia = float(m_hole.group(1))
        interface_id = target["interface"]
        ifc = entities_by_id.get(interface_id)
        if ifc and getattr(ifc, "spec", None) and ifc.spec.get("hole_dia_mm") == dia:
            return []
        return [StateEdit(interface_id, "spec.hole_dia_mm", dia)]

    # 3. "increase to >= <x>mm"
    m_wall = re.match(r"^increase to >= ([0-9\.]+)mm$", fix)
    if m_wall and ("part_spec" in target or "component" in target):
        x = float(m_wall.group(1))
        target_id = target.get("part_spec") or target.get("component")
        ent = entities_by_id.get(target_id)
        
        edits = []
        if ent and getattr(ent, "parameters", None):
            for k, v in ent.parameters.items():
                if ("wall" in k or "thickness" in k) and isinstance(v, (int, float)) and v < x:
                    edits.append(StateEdit(target_id, f"parameters.{k}", x))
        return edits

    # 4. anything else -> None
    return None

def apply_state_edit(entity: Any, edit: StateEdit) -> Any:
    parts = edit.field_path.split(".")

    def _update(current: Any, path_parts: list[str]) -> Any:
        key = path_parts[0]
        if len(path_parts) == 1:
            if isinstance(current, dict):
                if key not in current:
                    raise ValueError(f"Unknown path part: {key} in {edit.field_path}")
                new_dict = current.copy()
                new_dict[key] = edit.new_value
                return new_dict
            elif hasattr(current, "model_copy"):
                if key not in type(current).model_fields:
                    raise ValueError(f"Unknown path part: {key} in {edit.field_path}")
                return current.model_copy(update={key: edit.new_value})
            else:
                raise ValueError(f"Cannot update type {type(current)} for path part {key}")
        else:
            if isinstance(current, dict):
                if key not in current:
                    raise ValueError(f"Unknown path part: {key} in {edit.field_path}")
                new_dict = current.copy()
                new_dict[key] = _update(current[key], path_parts[1:])
                return new_dict
            elif hasattr(current, "model_copy"):
                if key not in type(current).model_fields:
                    raise ValueError(f"Unknown path part: {key} in {edit.field_path}")
                child = getattr(current, key)
                if child is None:
                    raise ValueError(f"Encountered None at path part: {key}")
                new_child = _update(child, path_parts[1:])
                return current.model_copy(update={key: new_child})
            else:
                raise ValueError(f"Cannot traverse type {type(current)} for path part {key}")

    return _update(entity, parts)
