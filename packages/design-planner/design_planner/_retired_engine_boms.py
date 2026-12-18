"""Retired hardcoded engine BOMs. TEST FIXTURE — never a production path.

Underscore-prefixed and excluded from the package's public surface. It lives inside
the package only so tests in OTHER packages can import it: the turbojet coverage
report's tests need a 24-part turbojet plan, and that plan no longer exists in
production. Nothing here is reachable from `design_planner`'s exports.


These 346 lines were production code in ``design_planner.universal_planner``
until 2026-07-29. Two regexes -- one for "four-stroke engine", one for turbojets --
matched a brief and returned a pre-written bill of materials, and every other
request fell through to a single "Custom component" part.

They were removed for two reasons, and the second is the stronger one:

1. They capped the product at two families. A "universal" planner that only
   decomposes what somebody already typed out is not universal.

2. **They MASKED model failures.** When the model's graph call failed on a
   four-stroke brief, the regex silently substituted this 11-part BOM and the run
   looked successful. A measurement scored 1/4 for multi-part decomposition on
   exactly that basis -- the "success" was this file, not the model. Any
   historical decomposition number taken through this path is suspect for the
   same reason.

They survive here as a floor. The model must independently produce at least this
coverage; if it regresses below what a regex could do, a test fails. That is the
only legitimate remaining use for a hardcoded BOM.

Measured at removal (gemini-3.6-flash, thinking=high, production planner):
four-stroke -> 14 model-authored parts including piston rings, wrist pin and rod
cap, none of which appear below.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from design_planner.universal_planner import (  # noqa: TID252
    ProposedNode,
    ProposedTask,
    UniversalPlanProposal,
    _requirement_clauses,
)


@dataclass(frozen=True)
class _BOMComponent:
    key: str
    name: str
    requirement_terms: tuple[str, ...]


@dataclass(frozen=True)
class _BOMInterface:
    key: str
    name: str
    endpoint_a: str
    endpoint_b: str
    relationship_type: str


@dataclass(frozen=True)
class _EngineBOM:
    system_name: str
    components: tuple[_BOMComponent, ...]
    interfaces: tuple[_BOMInterface, ...]


_FOUR_STROKE_ENGINE = re.compile(
    r"\b(?:single[- ]cylinder\s+)?four[- ]stroke\s+(?:internal[- ]combustion\s+)?engine\b",
    re.IGNORECASE,
)
_TURBINE_ENGINE = re.compile(
    r"\b(?:turbojet|turbofan|turboprop|single[- ]spool)\b",
    re.IGNORECASE,
)


def _four_stroke_bom() -> _EngineBOM:
    components = (
        _BOMComponent("cylinder", "Cylinder", ("single-cylinder", "bore", "stroke")),
        _BOMComponent("piston", "Piston", ("piston", "bore")),
        _BOMComponent("connecting-rod", "Connecting rod", ("connecting rod",)),
        _BOMComponent("crankshaft", "Crankshaft", ("crankshaft", "stroke")),
        _BOMComponent("poppet-valve-1", "Poppet valve 1", ("poppet valves",)),
        _BOMComponent("poppet-valve-2", "Poppet valve 2", ("poppet valves",)),
        _BOMComponent("camshaft", "Camshaft", ("camshaft",)),
        _BOMComponent("cylinder-head", "Cylinder head", ("cylinder head",)),
        _BOMComponent("crankcase", "Crankcase", ("crankcase",)),
        _BOMComponent("bearing-set", "Bearing set", ("bearing", "bearings")),
        _BOMComponent("flywheel", "Flywheel", ("flywheel",)),
    )
    interfaces = (
        _BOMInterface(
            "cylinder-piston", "Cylinder to piston", "cylinder", "piston", "reciprocating_clearance"
        ),
        _BOMInterface(
            "piston-rod", "Piston to connecting rod", "piston", "connecting-rod", "pinned_joint"
        ),
        _BOMInterface(
            "rod-crank",
            "Connecting rod to crankshaft",
            "connecting-rod",
            "crankshaft",
            "journal_joint",
        ),
        _BOMInterface(
            "crank-bearings",
            "Crankshaft to bearings",
            "crankshaft",
            "bearing-set",
            "journal_support",
        ),
        _BOMInterface(
            "bearings-case", "Bearings to crankcase", "bearing-set", "crankcase", "bearing_seat"
        ),
        _BOMInterface(
            "crank-flywheel",
            "Crankshaft to flywheel",
            "crankshaft",
            "flywheel",
            "torque_transmitting_mount",
        ),
        _BOMInterface(
            "valve-1-head",
            "Poppet valve 1 to cylinder head",
            "poppet-valve-1",
            "cylinder-head",
            "reciprocating_guide",
        ),
        _BOMInterface(
            "valve-2-head",
            "Poppet valve 2 to cylinder head",
            "poppet-valve-2",
            "cylinder-head",
            "reciprocating_guide",
        ),
        _BOMInterface(
            "cam-valve-1", "Camshaft to poppet valve 1", "camshaft", "poppet-valve-1", "cam_contact"
        ),
        _BOMInterface(
            "cam-valve-2", "Camshaft to poppet valve 2", "camshaft", "poppet-valve-2", "cam_contact"
        ),
        _BOMInterface(
            "cam-crank", "Camshaft to crankshaft", "camshaft", "crankshaft", "timing_relationship"
        ),
        _BOMInterface(
            "head-cylinder",
            "Cylinder head to cylinder",
            "cylinder-head",
            "cylinder",
            "sealed_joint",
        ),
        _BOMInterface(
            "cylinder-case", "Cylinder to crankcase", "cylinder", "crankcase", "structural_mount"
        ),
    )
    return _EngineBOM("Single-cylinder four-stroke engine", components, interfaces)


def _stage_count(request: str, stage_kind: str) -> int:
    pattern = re.compile(
        rf"\b(?P<count>\d{{1,2}})[- ]stage\s+(?:axial\s+)?{stage_kind}\b",
        re.IGNORECASE,
    )
    match = pattern.search(request)
    if match is None:
        return 1
    return min(max(int(match.group("count")), 1), 20)


def _turbojet_bom(request: str) -> _EngineBOM:
    compressor_stages = _stage_count(request, "compressor")
    turbine_stages = _stage_count(request, "turbine")
    components: list[_BOMComponent] = []
    interfaces: list[_BOMInterface] = []
    for index in range(1, compressor_stages + 1):
        rotor = f"compressor-rotor-{index}"
        stator = f"compressor-stator-{index}"
        components.extend(
            (
                _BOMComponent(
                    rotor,
                    f"Compressor rotor stage {index}",
                    ("compressor", "compressor stage", "axial compressor"),
                ),
                _BOMComponent(
                    stator,
                    f"Compressor stator stage {index}",
                    ("compressor", "compressor stage", "axial compressor"),
                ),
            )
        )
        interfaces.extend(
            (
                _BOMInterface(
                    f"compressor-stage-{index}",
                    f"Compressor rotor to stator stage {index}",
                    rotor,
                    stator,
                    "rotor_stator_stage_pair",
                ),
                _BOMInterface(
                    f"compressor-rotor-shaft-{index}",
                    f"Compressor rotor stage {index} to shaft",
                    rotor,
                    "shaft",
                    "rotates_with",
                ),
                _BOMInterface(
                    f"compressor-stator-casing-{index}",
                    f"Compressor stator stage {index} to casing",
                    stator,
                    "casing",
                    "stationary_support",
                ),
            )
        )
    components.append(
        _BOMComponent("combustor", "Annular combustor", ("annular combustor", "combustor"))
    )
    for index in range(1, turbine_stages + 1):
        rotor = f"turbine-rotor-{index}"
        stator = f"turbine-stator-{index}"
        components.extend(
            (
                _BOMComponent(rotor, f"Turbine rotor stage {index}", ("turbine",)),
                _BOMComponent(stator, f"Turbine stator stage {index}", ("turbine",)),
            )
        )
        interfaces.extend(
            (
                _BOMInterface(
                    f"turbine-stage-{index}",
                    f"Turbine rotor to stator stage {index}",
                    rotor,
                    stator,
                    "rotor_stator_stage_pair",
                ),
                _BOMInterface(
                    f"turbine-rotor-shaft-{index}",
                    f"Turbine rotor stage {index} to shaft",
                    rotor,
                    "shaft",
                    "rotates_with",
                ),
                _BOMInterface(
                    f"turbine-stator-casing-{index}",
                    f"Turbine stator stage {index} to casing",
                    stator,
                    "casing",
                    "stationary_support",
                ),
            )
        )
    components.extend(
        (
            _BOMComponent("shaft", "Shaft", ("shaft", "single-spool")),
            _BOMComponent("bearing-set", "Bearing set", ("bearing", "bearings")),
            _BOMComponent("casing", "Casing", ("casing", "overall diameter", "length")),
        )
    )
    interfaces.extend(
        (
            _BOMInterface(
                "combustor-casing",
                "Annular combustor to casing",
                "combustor",
                "casing",
                "contained_mount",
            ),
            _BOMInterface(
                "shaft-bearings",
                "Shaft to bearings",
                "shaft",
                "bearing-set",
                "journal_support",
            ),
            _BOMInterface(
                "bearings-casing",
                "Bearings to casing",
                "bearing-set",
                "casing",
                "bearing_seat",
            ),
        )
    )
    return _EngineBOM("Single-spool turbojet", tuple(components), tuple(interfaces))


def _engine_bom(request: str) -> _EngineBOM | None:
    if _FOUR_STROKE_ENGINE.search(request):
        return _four_stroke_bom()
    if _TURBINE_ENGINE.search(request):
        return _turbojet_bom(request)
    return None


def _bom_proposal(request: str, bom: _EngineBOM) -> UniversalPlanProposal:
    subject = " ".join(request.split()[:8]).rstrip(".,:;")
    nodes = [
        ProposedNode(key="project", node_type="project", name=subject),
        ProposedNode(key="system", node_type="system", name=bom.system_name, parent_key="project"),
        ProposedNode(
            key="assembly",
            node_type="assembly",
            name="Engine assembly",
            parent_key="system",
        ),
    ]
    nodes.extend(
        ProposedNode(
            key=component.key,
            node_type="part",
            name=component.name,
            parent_key="assembly",
            requirement_terms=list(component.requirement_terms),
        )
        for component in bom.components
    )
    nodes.extend(
        ProposedNode(
            key=f"interface-{interface.key}",
            node_type="interface",
            name=interface.name,
            parent_key="assembly",
            endpoint_keys=[interface.endpoint_a, interface.endpoint_b],
            relationship_type=interface.relationship_type,
        )
        for interface in bom.interfaces
    )
    tasks = [
        ProposedTask(
            key="research",
            task_type="research",
            target_node_keys=["project"],
            method="authoritative engine architecture source review",
        ),
        ProposedTask(
            key="calculate",
            task_type="calculation",
            target_node_keys=["assembly"],
            dependencies=["research"],
            method="unit-safe component and interface calculation",
        ),
    ]
    inspection_keys: list[str] = []
    for component in bom.components:
        geometry_key = f"geometry-{component.key}"
        inspection_key = f"inspect-{component.key}"
        tasks.extend(
            (
                ProposedTask(
                    key=geometry_key,
                    task_type="geometry_generation",
                    target_node_keys=[component.key],
                    dependencies=["calculate"],
                    method="executable parametric or generated CAD",
                ),
                ProposedTask(
                    key=inspection_key,
                    task_type="geometry_inspection",
                    target_node_keys=[component.key],
                    dependencies=[geometry_key],
                    method="deterministic component geometry inspection",
                ),
            )
        )
        inspection_keys.append(inspection_key)
    tasks.append(
        ProposedTask(
            key="verify",
            task_type="requirement_verification",
            target_node_keys=["project"],
            dependencies=inspection_keys,
            method="criterion-to-evidence evaluation",
        )
    )
    return UniversalPlanProposal(
        summary=f"Component BOM for {bom.system_name}",
        nodes=nodes,
        requirements=_requirement_clauses(request),
        tasks=tasks,
        blocking_questions=[
            "What measured datums, fits, clearances, and tolerances define each listed component relationship?"
        ],
        assumptions=[
            "Component relationships are functional allocations only; interface geometry and fit remain not verifiable until measured."
        ],
        next_action="Resolve interface metrology, then author and inspect each component independently.",
    )


def turbojet_project_state(
    request: str = (
        "Design a single-spool turbojet with a two-stage axial compressor, an "
        "annular combustor, a two-stage axial turbine, an overall diameter of "
        "400 mm and a length of 1200 mm."
    ),
    *,
    created_at: str = "2026-07-28T00:00:00Z",
):
    """Materialise the retired turbojet BOM as a project state.

    For tests that need the 24-part turbojet plan the production planner no longer
    produces. Kept so the coverage report stays exercisable against a known BOM
    without a hardcoded BOM existing in production.
    """

    from design_planner.universal_planner import _materialize

    return _materialize(
        request,
        _bom_proposal(request, _turbojet_bom(request)),
        created_at=created_at,
        normalized_parameters=(),
        used_model=False,
    )
