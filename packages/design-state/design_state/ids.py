"""Stable, human-readable entity IDs: type-prefixed slugs (ADR-006)."""

import re

PREFIXES = {
    "project": "prj",
    "requirement": "req",
    "component": "cmp",
    "interface": "ifc",
    "frame": "frm",
    "transform": "xf",
    "assembly_node": "asm",
    "mate": "mate",
    "part_spec": "spec",
    "bom_item": "bom",
    "validation_result": "vr",
    "design_run": "run",
    "version": "ver",
    "dirty_node": "dirty",
    "attempt": "att",
    "repair_action": "rep",
    "artifact": "art",
    "export_package": "pkg",
    "user_iteration": "uit",
    "assumption": "asu",
    "design_brief": "brf",
    "input_artifact": "inp",
    "clarification_question": "clq",
    "source_citation": "src",
    "component_catalog_candidate": "cand",
    "component_placement_plan": "plan",
    "conversation": "conv",
    "conversation_turn": "turn",
    "user_answer": "ans",
    "feature": "feat",
    "measured_evidence": "evd",
    "engineering_validation": "eval",
    "tool_plan": "tpl",
    "tool_call_record": "call",
    "dependency_graph_state": "dep",
    "approval_decision": "apv",
    "release_authorization": "rel",
    "release_authorization_withdrawal": "rwd",
    "competency_award": "caw",
    "competency_award_withdrawal": "cwd",
    "capability_state": "cap",
    "generation_record": "gen",
    "universal_project_state": "ups",
}

_ID_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)+$")


def check_id(entity_type: str, id_: str) -> str:
    prefix = PREFIXES[entity_type]
    if not id_.startswith(prefix + "-"):
        raise ValueError(f"id {id_!r} must start with {prefix!r}- for type {entity_type}")
    if not _ID_RE.match(id_):
        raise ValueError(f"id {id_!r} must be a lowercase dash-slug")
    return id_


def check_prefixed_id(prefix: str, id_: str) -> str:
    """Validate a canonical, type-prefixed stable identifier.

    Planner value objects are not all persisted entities, but their identifiers
    must obey the same content-independent grammar as entity IDs.  Keeping the
    primitive here avoids filename, display text, or prose becoming identity.
    """
    if not id_.startswith(prefix + "-"):
        raise ValueError(f"id {id_!r} must start with {prefix!r}-")
    if not _ID_RE.match(id_):
        raise ValueError(f"id {id_!r} must be a lowercase dash-slug")
    return id_
