"""User-iteration: apply a set of field edits to design-state entities.

`apply_user_iteration` is the single entry-point that:
1. Deep-copies entity data (never mutates inputs).
2. Applies each edit via dotted-path navigation + pydantic model_copy.
3. Builds a DependencyGraph over the *new* entities and computes dirty propagation
   for every changed entity.
4. Returns (new_entities, dirty, record) where record is a UserIteration entity.

Supported dotted-path prefixes
-------------------------------
- ``parameters.<path>``      – existing nested PartSpec.parameters dict path
- ``fastener.<attr>``         – Component.fastener (FastenerSpec) field
- ``height_evidence.<attr>``  – Component.height_evidence field
- ``spec.<path>``             – existing nested Interface.spec dict path
- Any top-level field name    – direct attribute on the entity model
"""

from __future__ import annotations

import copy
import math
from typing import Any

from design_state.models import DirtyNode, Entity, UserIteration
from assembly_graph.depgraph import DependencyGraph


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _get_nested(obj: Any, parts: list[str]) -> Any:
    """Walk a chain of attribute/dict accesses and return the leaf value."""
    for part in parts:
        if isinstance(obj, dict):
            if part not in obj:
                raise KeyError(part)
            obj = obj[part]
        else:
            if not hasattr(obj, part):
                raise AttributeError(part)
            obj = getattr(obj, part)
    return obj


def _field_parts(field: str) -> list[str]:
    """Parse and validate one supported dotted edit path."""
    if not isinstance(field, str) or not field:
        raise ValueError("edit field must be a non-empty dotted path")
    parts = field.split(".")
    if any(not part for part in parts):
        raise ValueError(f"invalid edit field path {field!r}: empty path segment")

    top = parts[0]
    if top in {"parameters", "spec"}:
        if len(parts) < 2:
            raise ValueError(f"edit field {field!r} must name a key below {top!r}")
    elif top in {"fastener", "height_evidence"}:
        if len(parts) != 2:
            raise ValueError(f"{top} edits must name exactly one model field")
    elif len(parts) != 1:
        raise ValueError(
            f"nested edit field {field!r} is only supported below 'parameters' or 'spec'"
        )
    return parts


def _updated_mapping(
    entity: Entity,
    field: str,
    top: str,
    path: list[str],
    new_value: Any,
) -> dict[str, Any]:
    """Deep-copy and update an existing dict leaf without creating schema."""
    if not hasattr(entity, top):
        raise ValueError(
            f"Entity {entity.id!r} (type={entity.type!r}) has no {top!r} field"
        )
    source = getattr(entity, top)
    if not isinstance(source, dict):
        raise ValueError(f"Entity {entity.id!r}: {top!r} is not an object")

    updated = copy.deepcopy(source)
    cursor = updated
    for segment in path[:-1]:
        if segment not in cursor:
            raise ValueError(f"Entity {entity.id!r}: edit path {field!r} has no key {segment!r}")
        child = cursor[segment]
        if not isinstance(child, dict):
            raise ValueError(
                f"Entity {entity.id!r}: edit path {field!r} traverses non-object key {segment!r}"
            )
        cursor = child

    leaf = path[-1]
    if leaf not in cursor:
        raise ValueError(f"Entity {entity.id!r}: edit path {field!r} has no key {leaf!r}")
    cursor[leaf] = copy.deepcopy(new_value)
    return updated


def _validated_entity_update(entity: Entity, update: dict[str, Any]) -> Entity:
    """Re-parse an edited entity so typed fields cannot bypass validation."""
    data = entity.model_dump(mode="python")
    data.update(update)
    try:
        return type(entity).model_validate(data)
    except ValueError as exc:
        raise ValueError(f"Entity {entity.id!r}: edited value is invalid: {exc}") from exc


def _apply_edit(entity: Entity, field: str, new_value: Any) -> Entity:
    """Return a new entity with ``field`` set to ``new_value``.

    Supports:
    - ``parameters.<path>`` → existing nested PartSpec.parameters dict patch
    - ``fastener.<attr>``   → Component.fastener FastenerSpec field patch
    - ``height_evidence.<attr>`` → Component height-evidence field patch
    - ``spec.<path>``       → existing nested Interface.spec dict patch
    - ``<top_level>``       → direct field on entity

    Raises ValueError for unknown paths.
    """
    parts = _field_parts(field)
    top = parts[0]

    if top == "parameters":
        params = _updated_mapping(entity, field, top, parts[1:], new_value)
        return _validated_entity_update(entity, {"parameters": params})

    elif top in {"fastener", "height_evidence"}:
        # Component fastener/height evidence are typed Pydantic sub-models.
        if not hasattr(entity, top) or getattr(entity, top) is None:
            raise ValueError(
                f"Entity {entity.id!r} (type={entity.type!r}) has no {top!r} spec"
            )
        attr = parts[1]
        nested = getattr(entity, top)
        if not hasattr(nested, attr):
            raise ValueError(
                f"Entity {entity.id!r}: {type(nested).__name__} has no field {attr!r}"
            )
        nested_data = nested.model_dump(mode="python")
        nested_data[attr] = copy.deepcopy(new_value)
        try:
            new_nested = type(nested).model_validate(nested_data)
        except ValueError as exc:
            raise ValueError(
                f"Entity {entity.id!r}: edited {top} value is invalid: {exc}"
            ) from exc
        return _validated_entity_update(entity, {top: new_nested})

    elif top == "spec":
        spec = _updated_mapping(entity, field, top, parts[1:], new_value)
        if entity.type == "interface" and entity.kind == "clearance_envelope":
            raise ValueError(
                f"Entity {entity.id!r}: clearance contract fields are derived from the brief; "
                "edit the component height evidence instead"
            )
        if (
            entity.type == "interface"
            and entity.kind == "slot"
            and entity.spec.get("pattern_kind") == "vent_slots"
        ):
            editable = {
                "count",
                "slot_width_mm",
                "slot_height_mm",
                "spacing_mm",
                "center_u_mm",
                "center_z_mm",
            }
            if len(parts) != 2 or parts[1] not in editable:
                raise ValueError(
                    f"Entity {entity.id!r}: vent edit must target one of "
                    f"{sorted(editable)}; wall and keepout proof require replanning"
                )
            count_raw = spec.get("count")
            if (
                isinstance(count_raw, bool)
                or not isinstance(count_raw, int)
                or count_raw <= 0
            ):
                raise ValueError(f"Entity {entity.id!r}: vent count must be a positive integer")
            numeric_keys = (
                "slot_width_mm",
                "slot_height_mm",
                "spacing_mm",
                "center_u_mm",
                "center_z_mm",
            )
            values: dict[str, float] = {}
            for key in numeric_keys:
                raw = spec.get(key)
                if isinstance(raw, bool) or not isinstance(raw, (int, float)):
                    raise ValueError(f"Entity {entity.id!r}: vent {key} must be numeric")
                value = float(raw)
                if not math.isfinite(value):
                    raise ValueError(f"Entity {entity.id!r}: vent {key} must be finite")
                values[key] = value
            if (
                values["slot_width_mm"] <= 0
                or values["slot_height_mm"] <= 0
                or values["spacing_mm"] < 0
            ):
                raise ValueError(
                    f"Entity {entity.id!r}: vent dimensions must be positive and spacing non-negative"
                )
            count = count_raw
            pitch = values["slot_width_mm"] + values["spacing_mm"]
            spec["slots"] = [
                {
                    "id": f"vent-slot-{entity.id}-{index}",
                    "center_u_mm": values["center_u_mm"]
                    + (index - (count - 1) / 2) * pitch,
                    "center_z_mm": values["center_z_mm"],
                    "width_mm": values["slot_width_mm"],
                    "height_mm": values["slot_height_mm"],
                    "corner_radius_mm": 0.0,
                }
                for index in range(count)
            ]
        return _validated_entity_update(entity, {"spec": spec})

    else:
        # Top-level field
        if not hasattr(entity, top):
            raise ValueError(
                f"Entity {entity.id!r} (type={entity.type!r}) has no field {top!r}"
            )
        return _validated_entity_update(entity, {top: copy.deepcopy(new_value)})


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------


def apply_user_iteration(
    entities: list[Entity],
    edits: list[dict],
    iteration_id: str,
    request_text: str = "",
) -> tuple[list[Entity], list[DirtyNode], UserIteration]:
    """Apply ``edits`` to ``entities`` and return (new_entities, dirty, record).

    Parameters
    ----------
    entities:
        Current design state – never mutated.
    edits:
        Each edit is a dict with keys ``entity`` (str id), ``field`` (dotted
        path), and ``new`` (new value).  Old values are inferred automatically.
    iteration_id:
        ID for the resulting :class:`~design_state.models.UserIteration` entity.
        Must match the ``uit-`` prefix pattern.
    request_text:
        Free-text description of the change (stored on the record).

    Returns
    -------
    new_entities:
        Deep-copied entity list with all edits applied.
    dirty:
        Union of dirty downstream nodes for every edited entity, de-duplicated
        (first occurrence in BFS order wins).
    record:
        A :class:`~design_state.models.UserIteration` entity capturing old+new
        values for each edit.

    Raises
    ------
    ValueError
        If an edit references an unknown entity ID or an unknown field path.
    """
    # -- 1. deep-copy entity data so inputs are never mutated ----------------
    entity_map: dict[str, Entity] = {}
    for e in entities:
        raw = copy.deepcopy(e.model_dump())
        # Re-parse through pydantic to get a fresh model instance
        entity_map[e.id] = type(e).model_validate(raw)

    # -- 2. apply edits, collecting old values --------------------------------
    recorded_edits: list[dict[str, Any]] = []
    changed_ids: list[str] = []

    for edit in edits:
        eid = edit["entity"]
        field = edit["field"]
        new_val = edit["new"]

        if eid not in entity_map:
            raise ValueError(f"Unknown entity id {eid!r} in edit")

        current = entity_map[eid]

        # Retrieve old value for the record
        parts = _field_parts(field)
        try:
            old_val = copy.deepcopy(_get_nested(current, parts))
        except (KeyError, AttributeError) as exc:
            missing = exc.args[0] if exc.args else str(exc)
            raise ValueError(
                f"Entity {eid!r}: edit path {field!r} has no field or key {missing!r}"
            ) from exc

        # Apply the edit
        updated = _apply_edit(current, field, new_val)
        entity_map[eid] = updated

        recorded_edits.append({"entity": eid, "field": field, "old": old_val, "new": new_val})
        changed_ids.append(eid)

    # -- 3. build dependency graph over new entities and compute dirty --------
    new_entities = list(entity_map.values())
    graph = DependencyGraph(new_entities)

    seen_dirty: dict[str, DirtyNode] = {}  # entity id → first DirtyNode (de-dup)
    for cid in changed_ids:
        for dn in graph.dirty_from(cid):
            if dn.entity not in seen_dirty:
                seen_dirty[dn.entity] = dn

    dirty: list[DirtyNode] = list(seen_dirty.values())

    # -- 4. detect the project id (best-effort) -------------------------------
    project_id = "prj-unknown"
    for e in new_entities:
        if e.type == "project":
            project_id = e.id
            break

    # -- 5. build the UserIteration record ------------------------------------
    record = UserIteration(
        id=iteration_id,
        project=project_id,
        request_text=request_text,
        edits=recorded_edits,
    )

    return new_entities, dirty, record
