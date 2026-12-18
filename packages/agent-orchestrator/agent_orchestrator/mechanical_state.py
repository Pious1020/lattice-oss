"""Persistence bridge for safety-critical mechanical controller inputs."""

from __future__ import annotations

from bom import JointStack
from design_state import Component, Entity, JointStackEvidence


def persist_joint_stacks(
    entities: list[Entity], stacks: dict[str, JointStack]
) -> list[Entity]:
    """Attach trusted planner stack facts to fastener entities before commit."""

    persisted: list[Entity] = []
    for entity in entities:
        if not isinstance(entity, Component) or entity.kind != "fastener":
            persisted.append(entity)
            continue
        stack = stacks.get(entity.id)
        if stack is None or entity.fastener is None:
            raise ValueError(f"planner did not provide joint stack evidence for {entity.id}")
        target = (entity.fastener.nut_or_thread or {}).get("at_interface")
        if not target and entity.fastener.joins:
            # Captive nuts/T-nuts may be modeled as a stable target component
            # rather than a separate threaded Interface entity.
            target = entity.fastener.joins[-1]
        if not isinstance(target, str) or not target:
            raise ValueError(f"planner joint stack for {entity.id} has no stable thread target")
        evidence = JointStackEvidence(
            layers_mm=list(stack.layers_mm),
            thread_engagement_target_mm=stack.thread_engagement_target_mm,
            layer_entities=list(entity.fastener.joins),
            thread_target=target,
        )
        persisted.append(
            entity.model_copy(
                update={"fastener": entity.fastener.model_copy(update={"joint_stack": evidence})}
            )
        )
    return persisted


def joint_stacks_from_state(entities: list[Entity]) -> dict[str, JointStack]:
    """Losslessly reconstruct stacks, failing closed on missing evidence."""

    stacks: dict[str, JointStack] = {}
    for entity in entities:
        if not isinstance(entity, Component) or entity.kind != "fastener":
            continue
        evidence = entity.fastener.joint_stack if entity.fastener else None
        if evidence is None:
            raise ValueError(
                f"persisted joint stack evidence missing for {entity.id}; "
                "re-run the parent design with current mechanical-state persistence"
            )
        stacks[entity.id] = JointStack(
            layers_mm=list(evidence.layers_mm),
            thread_engagement_target_mm=evidence.thread_engagement_target_mm,
        )
    return stacks
