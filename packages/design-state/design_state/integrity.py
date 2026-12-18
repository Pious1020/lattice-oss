"""Design state integrity checks."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from design_state.models import (
    Component,
    Entity,
    Interface,
    Mate,
    PartSpec,
    Requirement,
    ValidationResult,
)


def check_integrity(entities: list[Entity]) -> list[dict[str, Any]]:
    """Verify semantic integrity of the design state entities.

    Checks:
    1. Every ID referenced by any entity.depends_on() exists (error).
    2. Every PartSpec.must_satisfy_interfaces ID exists and its Interface.component == spec.component (error).
    3. Every fastener through_interfaces exists (error).
    4. Every Mate side interface belongs to the side's component (error).
    5. Component.interfaces IDs exist and point back (warn).
    6. Component.interfaces frame consistency (error).
    7. Duplicate IDs (error).

    Returns:
        A list of issues, each:
        {"severity": "error" | "warn", "entity": str, "message": str}
    """
    issues: list[dict[str, Any]] = []

    # Map ID -> list of entities with that ID to identify duplicates and look up targets
    id_to_entities: dict[str, list[Entity]] = defaultdict(list)
    for entity in entities:
        id_to_entities[entity.id].append(entity)

    # Check (7): Duplicate IDs
    for entity_id, elist in id_to_entities.items():
        if len(elist) > 1:
            issues.append({
                "severity": "error",
                "entity": entity_id,
                "message": f"Duplicate entity ID '{entity_id}' found ({len(elist)} occurrences)",
            })

    # Run remaining integrity checks
    for entity in entities:
        # Check (1): Dependencies exist
        for dep_id in entity.depends_on():
            if dep_id not in id_to_entities:
                issues.append({
                    "severity": "error",
                    "entity": entity.id,
                    "message": f"Entity '{entity.id}' depends on non-existent entity '{dep_id}'",
                })

        # Check (2): PartSpec interface consistency
        if isinstance(entity, PartSpec):
            for ifc_id in entity.must_satisfy_interfaces:
                if ifc_id not in id_to_entities:
                    issues.append({
                        "severity": "error",
                        "entity": entity.id,
                        "message": (
                            f"PartSpec '{entity.id}' must_satisfy_interfaces references "
                            f"non-existent interface '{ifc_id}'"
                        ),
                    })
                else:
                    ifc_entity = id_to_entities[ifc_id][0]
                    if not isinstance(ifc_entity, Interface):
                        issues.append({
                            "severity": "error",
                            "entity": entity.id,
                            "message": (
                                f"PartSpec '{entity.id}' must_satisfy_interfaces references "
                                f"entity '{ifc_id}' which is not an Interface (got {ifc_entity.type})"
                            ),
                        })
                    else:
                        if ifc_entity.component != entity.component:
                            issues.append({
                                "severity": "error",
                                "entity": entity.id,
                                "message": (
                                    f"PartSpec '{entity.id}' references interface '{ifc_id}' "
                                    f"belonging to component '{ifc_entity.component}', but part spec "
                                    f"is for component '{entity.component}'"
                                ),
                            })

        # Check (3): Fastener through_interfaces existence
        if isinstance(entity, Component) and entity.fastener is not None:
            for ifc_id in entity.fastener.through_interfaces:
                if ifc_id not in id_to_entities:
                    issues.append({
                        "severity": "error",
                        "entity": entity.id,
                        "message": (
                            f"Component '{entity.id}' fastener spec references "
                            f"non-existent through_interface '{ifc_id}'"
                        ),
                    })
                else:
                    ifc_entity = id_to_entities[ifc_id][0]
                    if not isinstance(ifc_entity, Interface):
                        issues.append({
                            "severity": "error",
                            "entity": entity.id,
                            "message": (
                                f"Component '{entity.id}' fastener spec references "
                                f"through_interface '{ifc_id}' which is not an Interface "
                                f"(got {ifc_entity.type})"
                            ),
                        })

        # Check (4): Mate side interface belongs to the side's component
        if isinstance(entity, Mate):
            for side_name, side in [("a", entity.a), ("b", entity.b)]:
                ifc_id = side.interface
                comp_id = side.component

                if ifc_id not in id_to_entities:
                    issues.append({
                        "severity": "error",
                        "entity": entity.id,
                        "message": (
                            f"Mate '{entity.id}' side {side_name} references "
                            f"non-existent interface '{ifc_id}'"
                        ),
                    })
                else:
                    ifc_entity = id_to_entities[ifc_id][0]
                    if not isinstance(ifc_entity, Interface):
                        issues.append({
                            "severity": "error",
                            "entity": entity.id,
                            "message": (
                                f"Mate '{entity.id}' side {side_name} interface '{ifc_id}' "
                                f"is not an Interface (got {ifc_entity.type})"
                            ),
                        })
                    else:
                        if ifc_entity.component != comp_id:
                            issues.append({
                                "severity": "error",
                                "entity": entity.id,
                                "message": (
                                    f"Mate '{entity.id}' side {side_name} interface '{ifc_id}' "
                                    f"belongs to component '{ifc_entity.component}', but side "
                                    f"component is '{comp_id}'"
                                ),
                            })

        # Check (5): Component.interfaces exist and point back
        if isinstance(entity, Component):
            for ifc_id in entity.interfaces:
                if ifc_id not in id_to_entities:
                    issues.append({
                        "severity": "warn",
                        "entity": entity.id,
                        "message": (
                            f"Component '{entity.id}' interfaces list contains "
                            f"non-existent interface '{ifc_id}'"
                        ),
                    })
                else:
                    ifc_entity = id_to_entities[ifc_id][0]
                    if not isinstance(ifc_entity, Interface):
                        issues.append({
                            "severity": "warn",
                            "entity": entity.id,
                            "message": (
                                f"Component '{entity.id}' interface '{ifc_id}' "
                                f"is not an Interface (got {ifc_entity.type})"
                            ),
                        })
                    elif ifc_entity.component != entity.id:
                        issues.append({
                            "severity": "warn",
                            "entity": entity.id,
                            "message": (
                                f"Component '{entity.id}' interface '{ifc_id}' "
                                f"does not point back to component (points to '{ifc_entity.component}')"
                            ),
                        })
                    elif ifc_entity.frame != entity.frame:
                        issues.append({
                            "severity": "error",
                            "entity": entity.id,
                            "message": (
                                f"Component '{entity.id}' interface '{ifc_id}' "
                                f"has frame '{ifc_entity.frame}', but component frame is '{entity.frame}'"
                            ),
                        })

        # Check: ValidationResult target requirement/interface trace integrity
        if isinstance(entity, ValidationResult):
            for target_type, target_id in entity.target.items():
                if target_id in id_to_entities:
                    target_entity = id_to_entities[target_id][0]
                    if target_type == "requirement" and not isinstance(target_entity, Requirement):
                        issues.append({
                            "severity": "error",
                            "entity": entity.id,
                            "message": (
                                f"ValidationResult '{entity.id}' target 'requirement' references "
                                f"entity '{target_id}' which is not a Requirement (got {target_entity.type})"
                            ),
                        })
                    elif target_type == "interface" and not isinstance(target_entity, Interface):
                        issues.append({
                            "severity": "error",
                            "entity": entity.id,
                            "message": (
                                f"ValidationResult '{entity.id}' target 'interface' references "
                                f"entity '{target_id}' which is not an Interface (got {target_entity.type})"
                            ),
                        })
                    elif target_type == "component" and not isinstance(target_entity, Component):
                        issues.append({
                            "severity": "error",
                            "entity": entity.id,
                            "message": (
                                f"ValidationResult '{entity.id}' target 'component' references "
                                f"entity '{target_id}' which is not a Component (got {target_entity.type})"
                            ),
                        })

    return issues
