"""Goal-3 sentinel fixtures, not proof of any real CAD provider integration."""

from __future__ import annotations

import hashlib

from model_router.router import ProviderToolCall
from tool_runtime.audit import ToolAudit
from tool_runtime.contracts import NAMESPACE, ToolDescriptor
from tool_runtime.registry import ToolRegistry
from tool_runtime.runtime import ToolRuntime


_GENERATION = "goal3-fixture-v1"


def _artifact(step: str) -> dict[str, object]:
    """Return a deterministic opaque, generation-bound fixture artifact."""

    return {
        "id": f"goal3-{step}-artifact",
        "kind": "goal3_fixture_cad",
        "media_type": "application/json",
        "sha256": hashlib.sha256(step.encode()).hexdigest(),
        "size_bytes": 64,
        "generation": _GENERATION,
    }


def _reference(artifact: dict[str, object]) -> dict[str, object]:
    return {key: artifact[key] for key in ("id", "sha256", "generation")}


_ARTIFACT_REFERENCE = {
    "type": "object",
    "properties": {
        "id": {"type": "string"},
        "sha256": {"type": "string"},
        "generation": {"type": "string"},
    },
    "required": ["id", "sha256", "generation"],
    "additionalProperties": False,
}


def _descriptor(
    number: int,
    tool_id: str,
    description: str,
    parameters: dict[str, object],
    result: dict[str, object],
) -> ToolDescriptor:
    return ToolDescriptor(
        namespace=NAMESPACE,
        tool_number=number,
        tool_id=tool_id,
        version="1.0.0",
        description=description,
        parameters=parameters,
        result=result,
    )


_SKETCH = _descriptor(
    1,
    "goal3.fixture.sketch",
    "Goal-3 sentinel fixture: create a deterministic sketch artifact.",
    {
        "type": "object",
        "properties": {"profile": {"type": "string"}},
        "required": ["profile"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {"artifact": _ARTIFACT_REFERENCE},
        "required": ["artifact"],
        "additionalProperties": False,
    },
)
_EXTRUDE = _descriptor(
    2,
    "goal3.fixture.extrude",
    "Goal-3 sentinel fixture: extrude a referenced sketch artifact.",
    {
        "type": "object",
        "properties": {
            "sketch": _ARTIFACT_REFERENCE,
            "distance_mm": {"type": "number"},
        },
        "required": ["sketch", "distance_mm"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {"artifact": _ARTIFACT_REFERENCE},
        "required": ["artifact"],
        "additionalProperties": False,
    },
)
_HOLES = _descriptor(
    3,
    "goal3.fixture.holes",
    "Goal-3 sentinel fixture: add holes to a referenced solid artifact.",
    {
        "type": "object",
        "properties": {
            "solid": _ARTIFACT_REFERENCE,
            "count": {"type": "integer"},
        },
        "required": ["solid", "count"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {"artifact": _ARTIFACT_REFERENCE},
        "required": ["artifact"],
        "additionalProperties": False,
    },
)
_MEASURE = _descriptor(
    4,
    "goal3.fixture.measure",
    "Goal-3 sentinel fixture: measure a referenced perforated solid.",
    {
        "type": "object",
        "properties": {"solid": _ARTIFACT_REFERENCE},
        "required": ["solid"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {"volume_mm3": {"type": "number"}},
        "required": ["volume_mm3"],
        "additionalProperties": False,
    },
)
_ASSEMBLY = _descriptor(
    5,
    "goal3.fixture.assembly",
    "Goal-3 sentinel fixture: create a deterministic assembly artifact.",
    {
        "type": "object",
        "properties": {"components": {"type": "integer"}},
        "required": ["components"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {"artifact": _ARTIFACT_REFERENCE},
        "required": ["artifact"],
        "additionalProperties": False,
    },
)
_DRIVE = _descriptor(
    6,
    "goal3.fixture.drive",
    "Goal-3 sentinel fixture: drive a referenced assembly artifact.",
    {
        "type": "object",
        "properties": {
            "assembly": _ARTIFACT_REFERENCE,
            "position_mm": {"type": "number"},
        },
        "required": ["assembly", "position_mm"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {"artifact": _ARTIFACT_REFERENCE},
        "required": ["artifact"],
        "additionalProperties": False,
    },
)
_INTERFERENCE = _descriptor(
    7,
    "goal3.fixture.interference",
    "Goal-3 sentinel fixture: inspect a driven assembly for interference.",
    {
        "type": "object",
        "properties": {"assembly": _ARTIFACT_REFERENCE},
        "required": ["assembly"],
        "additionalProperties": False,
    },
    {
        "type": "object",
        "properties": {"interference_count": {"type": "integer"}},
        "required": ["interference_count"],
        "additionalProperties": False,
    },
)


def _fixture_runtime(tmp_path) -> ToolRuntime:
    """Build host-owned deterministic Goal-3 sentinel handlers."""

    registry = ToolRegistry()
    sketch = _artifact("sketch")
    extrude = _artifact("extrude")
    holes = _artifact("holes")
    assembly = _artifact("assembly")
    driven = _artifact("driven")

    def require_reference(invocation, field: str, expected: dict[str, object]) -> None:
        if invocation[field] != expected:
            raise AssertionError(f"fixture received an unexpected {field} artifact")

    def sketch_handler(invocation):
        if invocation["profile"] != "plate":
            raise AssertionError("fixture received an unexpected sketch profile")
        return {"output": {"artifact": _reference(sketch)}, "artifacts": [sketch]}

    def extrude_handler(invocation):
        require_reference(invocation, "sketch", _reference(sketch))
        if invocation["distance_mm"] != 12:
            raise AssertionError("fixture received an unexpected extrusion distance")
        return {"output": {"artifact": _reference(extrude)}, "artifacts": [extrude]}

    def holes_handler(invocation):
        require_reference(invocation, "solid", _reference(extrude))
        if invocation["count"] != 4:
            raise AssertionError("fixture received an unexpected hole count")
        return {"output": {"artifact": _reference(holes)}, "artifacts": [holes]}

    def measure_handler(invocation):
        require_reference(invocation, "solid", _reference(holes))
        return {"output": {"volume_mm3": 1152}}

    def assembly_handler(invocation):
        if invocation["components"] != 2:
            raise AssertionError("fixture received an unexpected component count")
        return {"output": {"artifact": _reference(assembly)}, "artifacts": [assembly]}

    def drive_handler(invocation):
        require_reference(invocation, "assembly", _reference(assembly))
        if invocation["position_mm"] != 8:
            raise AssertionError("fixture received an unexpected drive position")
        return {"output": {"artifact": _reference(driven)}, "artifacts": [driven]}

    def interference_handler(invocation):
        require_reference(invocation, "assembly", _reference(driven))
        return {"output": {"interference_count": 0}}

    registry.register(_SKETCH, sketch_handler)
    registry.register(_EXTRUDE, extrude_handler)
    registry.register(_HOLES, holes_handler)
    registry.register(_MEASURE, measure_handler)
    registry.register(_ASSEMBLY, assembly_handler)
    registry.register(_DRIVE, drive_handler)
    registry.register(_INTERFERENCE, interference_handler)
    return ToolRuntime(
        registry,
        ToolAudit(tmp_path / "goal3-sentinel-audit.jsonl"),
        generation_supplier=lambda: _GENERATION,
    )


def _execute(runtime: ToolRuntime, ordinal: int, tool_id: str, arguments: dict[str, object]):
    return runtime.execute(
        ProviderToolCall(f"goal3-call-{ordinal}", tool_id, arguments, f"goal3-idem-{ordinal}"),
        generation=_GENERATION,
    )


def test_goal_3_sentinel_fixture_sketch_extrude_holes_measure_chain(tmp_path) -> None:
    """Goal-3 sentinel fixture only: prove a governed artifact-bound part chain."""

    runtime = _fixture_runtime(tmp_path)
    sketch = _execute(runtime, 1, _SKETCH.tool_id, {"profile": "plate"})
    extrude = _execute(
        runtime,
        2,
        _EXTRUDE.tool_id,
        {"sketch": sketch.output["artifact"], "distance_mm": 12},
    )
    holes = _execute(
        runtime,
        3,
        _HOLES.tool_id,
        {"solid": extrude.output["artifact"], "count": 4},
    )
    measurement = _execute(runtime, 4, _MEASURE.tool_id, {"solid": holes.output["artifact"]})

    assert sketch.artifacts[0]["generation"] == _GENERATION
    assert extrude.output["artifact"] == _reference(_artifact("extrude"))
    assert holes.artifacts[0]["sha256"] == _artifact("holes")["sha256"]
    assert measurement.output == {"volume_mm3": 1152}


def test_goal_3_sentinel_fixture_assembly_drive_interference_chain(tmp_path) -> None:
    """Goal-3 sentinel fixture only: prove a governed artifact-bound assembly chain."""

    runtime = _fixture_runtime(tmp_path)
    assembly = _execute(runtime, 1, _ASSEMBLY.tool_id, {"components": 2})
    driven = _execute(
        runtime,
        2,
        _DRIVE.tool_id,
        {"assembly": assembly.output["artifact"], "position_mm": 8},
    )
    interference = _execute(
        runtime,
        3,
        _INTERFERENCE.tool_id,
        {"assembly": driven.output["artifact"]},
    )

    assert assembly.artifacts[0]["generation"] == _GENERATION
    assert driven.output["artifact"] == _reference(_artifact("driven"))
    assert interference.output == {"interference_count": 0}
