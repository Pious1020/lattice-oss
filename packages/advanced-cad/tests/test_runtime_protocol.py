from __future__ import annotations

import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from advanced_cad.runtime_provider import (
    RUNTIME_DESCRIPTORS,
    provide_024_thicken,
    provide_025_patch,
    runtime_bridge,
)


REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
TOOL_RUNTIME_ROOT = REPOSITORY_ROOT / "packages" / "tool-runtime"
if TOOL_RUNTIME_ROOT.is_dir() and str(TOOL_RUNTIME_ROOT) not in sys.path:
    sys.path.insert(0, str(TOOL_RUNTIME_ROOT))

from tool_runtime.contracts import ToolDescriptor, ToolResult  # noqa: E402


@dataclass
class Invocation:
    arguments: dict[str, Any]
    generation: str
    call_id: str
    checkpoints: int = 0

    def checkpoint(self) -> None:
        self.checkpoints += 1


def test_goal6_accepts_every_runtime_descriptor_and_entry_point_is_declared() -> None:
    descriptors = tuple(ToolDescriptor.from_mapping(value) for value in RUNTIME_DESCRIPTORS)
    assert tuple(item.tool_number for item in descriptors) == tuple(range(22, 37))
    assert len({item.tool_id for item in descriptors}) == 15
    assert all(item.namespace == "lattice.cad_tools.v1" for item in descriptors)

    pyproject = tomllib.loads((REPOSITORY_ROOT / "packages" / "advanced-cad" / "pyproject.toml").read_text())
    entry_points = pyproject["project"]["entry-points"]["lattice.cad_tools.v1"]
    assert len(entry_points) == 15
    assert tuple(sorted(entry_points)) == tuple(
        f"advanced_{number:03d}_{descriptor.tool_id.removeprefix('advanced_cad.')}"
        for number, descriptor in zip(range(22, 37), descriptors, strict=True)
    )


def test_goal6_handler_envelope_preserves_generation_local_dag_bindings() -> None:
    runtime_bridge.reset()
    patch_descriptor, patch_handler = provide_025_patch()
    patch_call = Invocation(
        {
            "boundary_refs": ["inline-loop"],
            "boundary": [[0, 0, 0], [10, 0, 0], [10, 10, 0], [0, 10, 0]],
            "continuity": "position",
        },
        generation="generation-a",
        call_id="patch-call",
    )
    patch_result = patch_handler(patch_call)
    ToolResult.from_mapping(
        patch_result,
        ToolDescriptor.from_mapping(patch_descriptor),
        generation="generation-a",
    )

    thicken_descriptor, thicken_handler = provide_024_thicken()
    thicken_call = Invocation(
        {
            "surface_node_id": "patch-call",
            "thickness_mm": 2.0,
            "direction": "two_sided",
        },
        generation="generation-a",
        call_id="thicken-call",
    )
    thickened = thicken_handler(thicken_call)
    validated = ToolResult.from_mapping(
        thickened,
        ToolDescriptor.from_mapping(thicken_descriptor),
        generation="generation-a",
    )

    assert validated.output["status"] == "success"
    assert validated.output["result"]["topology"]["free_edges"] == []
    assert validated.output["result"]["conversion"]["closed_valid"] is True
    assert patch_call.checkpoints == 2
    assert thicken_call.checkpoints == 2

    runtime_bridge.reset()
