"""Tool 37 descriptor and injected handler construction."""

from __future__ import annotations

from typing import Any

from tool_runtime.contracts import NAMESPACE, ToolDescriptor
from tool_runtime.registry import RegisteredTool

from .workflow import StaticStressService


def static_stress_descriptor() -> ToolDescriptor:
    selector = {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "enum": ["plane", "box"]},
            "axis": {"type": "string", "enum": ["x", "y", "z"]},
            "value_mm": {"type": "number"},
            "tolerance_mm": {"type": "number", "minimum": 0.0, "maximum": 1000.0},
            "minimum_mm": {
                "type": "array",
                "items": {"type": "number"},
                "minItems": 3,
                "maxItems": 3,
            },
            "maximum_mm": {
                "type": "array",
                "items": {"type": "number"},
                "minItems": 3,
                "maxItems": 3,
            },
            "expected_min_faces": {"type": "integer", "minimum": 1, "maximum": 1000000},
            "expected_max_faces": {"type": "integer", "minimum": 1, "maximum": 1000000},
        },
        "required": ["kind", "expected_min_faces", "expected_max_faces"],
        "additionalProperties": False,
    }
    parameters: dict[str, Any] = {
        "type": "object",
        "properties": {
            "geometry_artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "geometry_artifact_sha256": {
                "type": "string",
                "minLength": 64,
                "maxLength": 64,
            },
            "material": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "minLength": 1, "maxLength": 120},
                    "elastic_modulus_mpa": {"type": "number", "minimum": 0.000001},
                    "poisson_ratio": {"type": "number", "minimum": 0.0, "maximum": 0.4999},
                    "yield_strength_mpa": {"type": "number", "minimum": 0.000001},
                    "density_kg_m3": {"type": "number", "minimum": 0.000001},
                },
                "required": ["name", "elastic_modulus_mpa", "poisson_ratio"],
                "additionalProperties": False,
            },
            "constraints": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["fixed", "displacement"]},
                        "selector": selector,
                        "components_mm": {
                            "type": "object",
                            "properties": {
                                "x": {"type": "number"},
                                "y": {"type": "number"},
                                "z": {"type": "number"},
                            },
                            "additionalProperties": False,
                        },
                    },
                    "required": ["kind", "selector"],
                    "additionalProperties": False,
                },
                "minItems": 1,
                "maxItems": 32,
            },
            "loads": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": ["force", "pressure", "gravity"]},
                        "selector": selector,
                        "vector": {
                            "type": "array",
                            "items": {"type": "number"},
                            "minItems": 3,
                            "maxItems": 3,
                        },
                        "pressure_mpa": {"type": "number", "minimum": 0.0},
                    },
                    "required": ["kind"],
                    "additionalProperties": False,
                },
                "minItems": 1,
                "maxItems": 64,
            },
            "mesh": {
                "type": "object",
                "properties": {
                    "maximum_element_size_mm": {"type": "number", "minimum": 0.000001},
                    "minimum_quality": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                    "maximum_nodes": {"type": "integer", "minimum": 4, "maximum": 2000000},
                },
                "required": ["maximum_element_size_mm"],
                "additionalProperties": False,
            },
        },
        "required": [
            "geometry_artifact_id",
            "geometry_artifact_sha256",
            "material",
            "constraints",
            "loads",
            "mesh",
        ],
        "additionalProperties": False,
    }
    result = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["completed"]},
            "backend": {"type": "string", "enum": ["gmsh-calculix"]},
            "converged": {"type": "boolean"},
            "max_displacement_mm": {"type": "number", "minimum": 0.0},
            "max_von_mises_stress_mpa": {"type": "number", "minimum": 0.0},
            "max_principal_strain": {"type": "number", "minimum": 0.0},
            "factor_of_safety_available": {"type": "boolean"},
            "factor_of_safety": {"type": "number", "minimum": 0.0},
            "results_artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "visual_fields_artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "evidence_artifact_id": {"type": "string", "minLength": 1, "maxLength": 256},
            "mesh_node_count": {"type": "integer", "minimum": 4},
            "mesh_element_count": {"type": "integer", "minimum": 1},
            "mesh_minimum_quality": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        },
        "required": [
            "status",
            "backend",
            "converged",
            "max_displacement_mm",
            "max_von_mises_stress_mpa",
            "max_principal_strain",
            "factor_of_safety_available",
            "results_artifact_id",
            "visual_fields_artifact_id",
            "evidence_artifact_id",
            "mesh_node_count",
            "mesh_element_count",
            "mesh_minimum_quality",
        ],
        "additionalProperties": False,
    }
    return ToolDescriptor(
        namespace=NAMESPACE,
        tool_number=37,
        tool_id="stress.static",
        version="1.0.0",
        description=(
            "Run a real contained Gmsh/CalculiX static stress analysis from an opaque "
            "geometry artifact with explicit material, selections, loads, and mesh controls."
        ),
        parameters=parameters,
        result=result,
        capabilities=("fea.gmsh_calculix",),
        risk="analysis",
        containment="contained",
        timeout_s=300.0,
        max_retries=0,
    )


def build_static_stress_tool(service: StaticStressService) -> RegisteredTool:
    return RegisteredTool(static_stress_descriptor(), service.handle)
