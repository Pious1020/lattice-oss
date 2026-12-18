from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from cad_feature_tools.domain_v1.analysis_contracts import ANALYSIS_PARAMETER_CONTRACTS
from cad_feature_tools.domain_v1.contracts import (
    DOMAIN_TOOL_IDS,
    DomainExecutionError,
    sha256_file,
)
from cad_feature_tools.domain_v1.frozen import load_operation_manifest, load_schema_bundle
from cad_feature_tools.domain_v1.provider import CadDomainProvider
from cad_feature_tools.domain_v1.runtime import build_runtime_records
from cad_feature_tools.domain_v1.schemas import input_schema
from cad_feature_tools.domain_v1.step_export import canonicalize_occt_step
from cad_feature_tools.schema_validation import SchemaValidationError, validate_schema
from tool_runtime.contracts import (
    ContractError as CanonicalContractError,
    validate_json as validate_canonical_json,
    validate_schema as validate_canonical_schema,
)


TOOL_NUMBERS = {tool_id: 46 + index for index, tool_id in enumerate(DOMAIN_TOOL_IDS)}

ANALYSIS_PARAMETERS = {
    "buckling": {
        "effective_length_factor": 1.0,
        "elastic_modulus_mpa": 69_000,
        "height": 10,
        "length": 500,
        "load_n": 1_000,
        "width": 20,
    },
    "drop_impact": {
        "contact_area": 400,
        "drop_height": 1_000,
        "gravity_m_s2": 9.80665,
        "mass_kg": 2.0,
        "stopping_distance": 10,
    },
    "fatigue": {
        "alternating_stress_mpa": 90,
        "basquin_exponent": 0.12,
        "endurance_limit_mpa": 160,
        "mean_stress_mpa": 30,
        "notch_factor": 1.2,
        "reference_cycles": 1_000_000,
        "ultimate_strength_mpa": 310,
    },
    "fluid_flow": {
        "density_kg_m3": 998,
        "hydraulic_diameter": 20,
        "length": 2_000,
        "roughness": 0.02,
        "viscosity_pa_s": 0.001,
        "volume_flow_m3_s": 0.0005,
    },
    "geometry_optimization": {
        "allowable_deflection": 2.0,
        "density_kg_m3": 2_700,
        "elastic_modulus_mpa": 69_000,
        "height_max": 60,
        "height_min": 20,
        "height_step": 5,
        "length": 300,
        "load_n": 100,
        "safety_factor": 1.5,
        "width_max": 40,
        "width_min": 10,
        "width_step": 5,
        "yield_strength_mpa": 193,
    },
    "kinematics": {
        "configuration": "open",
        "coupler": 90,
        "crank": 30,
        "ground": 100,
        "input_end_deg": 80,
        "input_start_deg": 20,
        "rocker": 70,
    },
    "modal": {
        "density_kg_m3": 2_700,
        "elastic_modulus_mpa": 69_000,
        "height": 4,
        "length": 220,
        "mode_count": 3,
        "width": 40,
    },
    "static_stress": {
        "elastic_modulus_mpa": 69_000,
        "height": 8,
        "length": 100,
        "load_n": 250,
        "poisson_ratio": 0.33,
        "width": 20,
        "yield_strength_mpa": 193,
    },
    "thermal": {
        "area": 400,
        "cold_temperature_c": 25,
        "conductivity_w_mk": 205,
        "contact_resistance_k_w": 0.02,
        "hot_temperature_c": 80,
        "length": 100,
    },
    "topology_optimization": {
        "elastic_modulus_mpa": 70_000,
        "filter_radius": 1.5,
        "load_n": 100,
        "max_iterations": 50,
        "nelx": 8,
        "nely": 4,
        "penalization": 3.0,
        "poisson_ratio": 0.3,
        "tolerance": 0.1,
        "volume_fraction": 0.5,
    },
}


class ArtifactIndex:
    def __init__(self) -> None:
        self.items: dict[str, dict[str, str]] = {}

    def add(self, result: dict[str, object]) -> None:
        for artifact in result["artifacts"]:
            assert isinstance(artifact, dict)
            self.items[str(artifact["artifact_id"])] = artifact

    def resolve(self, artifact_id: str, digest: str, media_type: str) -> Path:
        item = self.items[artifact_id]
        assert item["sha256"] == digest
        assert item["media_type"] == media_type
        return Path(item["path"])

    def binding(self, result: dict[str, object], artifact_type: str) -> dict[str, str]:
        for item in result["artifacts"]:
            if item["artifact_type"] == artifact_type:
                return {
                    "artifact_id": str(item["artifact_id"]),
                    "media_type": str(item["media_type"]),
                    "sha256": str(item["sha256"]),
                }
        raise AssertionError(f"missing artifact type {artifact_type!r}")


def _execute(
    provider: CadDomainProvider,
    *,
    tool_id: str,
    generation: str,
    plan: dict[str, object],
    inputs: list[dict[str, str]] | None = None,
    units: str = "mm",
) -> dict[str, object]:
    arguments = {
        "document_id": "domain-provider-test",
        "input_artifacts": inputs or [],
        "plan": plan,
        "schema_version": 1,
        "units": units,
    }
    validate_schema(arguments, input_schema(tool_id), path="arguments")
    result = provider.execute(
        {
            "arguments": arguments,
            "contract_version": "lattice.cad-domain-invocation.v1",
            "generation": generation,
            "request_id": f"request-{generation}",
            "tool_id": tool_id,
        }
    )
    assert result["status"] == "success", result["diagnostics"]
    assert result["authored_state_sha256"]
    assert result["artifacts"]
    return result


def _assert_closed_objects(schema: object, *, path: str = "$") -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            assert schema.get("additionalProperties") is False, path
        for key, value in schema.items():
            _assert_closed_objects(value, path=f"{path}.{key}")
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            _assert_closed_objects(value, path=f"{path}[{index}]")


def test_runtime_factory_reserves_46_through_53_and_publishes_closed_unique_schemas(
    tmp_path: Path,
) -> None:
    records = build_runtime_records(tool_numbers=TOOL_NUMBERS, artifact_root=tmp_path)
    frozen_schemas = load_schema_bundle()
    manifest = load_operation_manifest()

    assert [item.descriptor["tool_number"] for item in records] == list(range(46, 54))
    assert [item.descriptor["tool_id"] for item in records] == list(DOMAIN_TOOL_IDS)
    assert [item.descriptor["version"] for item in records] == [
        "1.0.0",
        "1.0.0",
        "1.0.0",
        "1.0.0",
        "1.0.0",
        "1.0.1",
        "1.0.0",
        "1.0.0",
    ]
    assert len({item.descriptor["schema_digest"] for item in records}) == 8
    assert manifest["status"] == "frozen"
    assert [item["tool_number"] for item in manifest["provider_tools"]] == list(range(46, 54))
    assert [item["tool_id"] for item in frozen_schemas["tools"]] == list(DOMAIN_TOOL_IDS)
    for record, frozen in zip(records, frozen_schemas["tools"], strict=True):
        mapping = record.canonical_mapping()
        assert mapping["contract_version"] == "lattice.tool-descriptor.v3"
        assert mapping["provider_id"] == "lattice.production-cad-kernel"
        _assert_closed_objects(mapping["input_schema"])
        assert frozen["arguments_schema"] == mapping["input_schema"]
        assert frozen["result_output_schema"] == mapping["output_schema"]
        assert frozen["schema_digest"] == mapping["schema_digest"]
        assert frozen["version"] == mapping["version"]

    invalid = {
        "document_id": "closed-schema",
        "plan": {"entities": [], "exports": ["svg"], "surprise": True},
        "schema_version": 1,
        "units": "mm",
    }
    with pytest.raises(SchemaValidationError, match="unsupported field"):
        validate_schema(invalid, input_schema("drafting.document"))


def test_analysis_descriptor_branches_exactly_match_and_enter_all_runtime_kinds(
    tmp_path: Path,
) -> None:
    schema = input_schema("analysis.engineering")
    validate_canonical_schema(schema)
    plan_schema = schema["properties"]["plan"]
    branches = {
        branch["properties"]["kind"]["const"]: branch
        for branch in plan_schema["oneOf"]
    }
    assert tuple(branches) == tuple(ANALYSIS_PARAMETER_CONTRACTS)
    assert plan_schema["additionalProperties"] is False

    provider = CadDomainProvider(artifact_root=tmp_path)
    for index, (kind, contract) in enumerate(ANALYSIS_PARAMETER_CONTRACTS.items()):
        parameter_schema = branches[kind]["properties"]["parameters"]
        admitted = set(contract.required) | set(contract.optional)
        assert parameter_schema["additionalProperties"] is False
        assert set(parameter_schema["properties"]) == admitted
        assert parameter_schema["required"] == list(contract.required)

        arguments = {
            "document_id": f"analysis-{kind}",
            "input_artifacts": [],
            "plan": {
                "field_samples": 13,
                "kind": kind,
                "name": f"Admission {kind}",
                "parameters": ANALYSIS_PARAMETERS[kind],
            },
            "schema_version": 1,
            "units": "mm",
        }
        validate_schema(arguments, schema, path="arguments")
        validate_canonical_json(arguments, schema)
        result = provider.execute(
            {
                "arguments": arguments,
                "contract_version": "lattice.cad-domain-invocation.v1",
                "generation": f"analysis-kind-{index}",
                "request_id": f"analysis-kind-{index}",
                "tool_id": "analysis.engineering",
            }
        )
        assert result["status"] == "success", (kind, result["diagnostics"])
        assert result["evidence"]["analysis_kind"] == kind

        for optional in contract.optional:
            without_optional = json.loads(json.dumps(arguments))
            del without_optional["plan"]["parameters"][optional]
            validate_schema(without_optional, schema, path="arguments")
            validate_canonical_json(without_optional, schema)
            optional_result = provider.execute(
                {
                    "arguments": without_optional,
                    "contract_version": "lattice.cad-domain-invocation.v1",
                    "generation": f"analysis-kind-{index}-without-{optional}",
                    "request_id": f"analysis-kind-{index}-without-{optional}",
                    "tool_id": "analysis.engineering",
                }
            )
            assert optional_result["status"] == "success", (
                kind,
                optional,
                optional_result["diagnostics"],
            )

        for required in contract.required:
            missing = json.loads(json.dumps(arguments))
            del missing["plan"]["parameters"][required]
            with pytest.raises(SchemaValidationError):
                validate_schema(missing, schema, path="arguments")
            with pytest.raises(CanonicalContractError):
                validate_canonical_json(missing, schema)

        foreign = json.loads(json.dumps(arguments))
        foreign["plan"]["parameters"]["base_radius"] = 1
        with pytest.raises(SchemaValidationError):
            validate_schema(foreign, schema, path="arguments")
        with pytest.raises(CanonicalContractError):
            validate_canonical_json(foreign, schema)


def test_analysis_thermal_density_is_descriptor_rejected_and_runtime_stays_closed(
    tmp_path: Path,
) -> None:
    arguments = {
        "document_id": "thermal-schema-mismatch-regression",
        "plan": {
            "field_samples": 13,
            "kind": "thermal",
            "parameters": {**ANALYSIS_PARAMETERS["thermal"], "density_kg_m3": 2_700},
        },
        "schema_version": 1,
        "units": "mm",
    }
    schema = input_schema("analysis.engineering")
    with pytest.raises(SchemaValidationError):
        validate_schema(arguments, schema, path="arguments")
    with pytest.raises(CanonicalContractError):
        validate_canonical_json(arguments, schema)

    result = CadDomainProvider(artifact_root=tmp_path).execute(
        {
            "arguments": arguments,
            "contract_version": "lattice.cad-domain-invocation.v1",
            "generation": "thermal-runtime-still-closed",
            "request_id": "thermal-runtime-still-closed",
            "tool_id": "analysis.engineering",
        }
    )
    assert result["status"] == "failure"
    assert result["diagnostics"][0] == {
        "code": "invalid_plan_schema",
        "message": "object contains an unsupported field",
        "path": "arguments.plan.parameters.density_kg_m3",
        "severity": "error",
    }


def test_provider_replay_is_deterministic_and_detects_artifact_tampering(tmp_path: Path) -> None:
    provider = CadDomainProvider(artifact_root=tmp_path)
    plan = {
        "entities": [{"id": "axis", "kind": "line", "start": [0, 0], "end": [20, 0]}],
        "exports": ["dxf", "svg"],
    }
    first = _execute(
        provider, tool_id="drafting.document", generation="replay-generation", plan=plan
    )
    replay = _execute(
        provider, tool_id="drafting.document", generation="replay-generation", plan=plan
    )
    assert first["authored_state_sha256"] == replay["authored_state_sha256"]
    assert first["artifacts"] == replay["artifacts"]
    assert replay["replayed"] is True

    svg = next(item for item in first["artifacts"] if item["artifact_type"] == "svg")
    Path(svg["path"]).write_text("tampered", encoding="utf-8")
    tampered = provider.execute(
        {
            "arguments": {
                "document_id": "domain-provider-test",
                "input_artifacts": [],
                "plan": plan,
                "schema_version": 1,
                "units": "mm",
            },
            "contract_version": "lattice.cad-domain-invocation.v1",
            "generation": "replay-generation",
            "request_id": "request-replay-tamper",
            "tool_id": "drafting.document",
        }
    )
    assert tampered["status"] == "failure"
    assert tampered["diagnostics"][0]["code"] == "replay_tamper"


def test_occt_step_metadata_normalization_preserves_exact_stable_bytes() -> None:
    first = b"""ISO-10303-21;
HEADER;
FILE_NAME('Open CASCADE Shape Model','2026-07-19T01:14:28',('Author'),('Open CASCADE'),'Open CASCADE STEP processor 7.9','Open CASCADE 7.9','Unknown');
ENDSEC;
DATA;
#7 = PRODUCT('Open CASCADE STEP translator 7.9 1','Open CASCADE STEP translator 7.9 1','',(#8));
#33 = PRODUCT('Open CASCADE STEP translator 7.9 1.1','Open CASCADE STEP translator 7.9 1.1','',(#34));
#99 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','=>[0:1:1:2]','',#5,#31,$);
ENDSEC;
END-ISO-10303-21;
"""
    second = b"""ISO-10303-21;
HEADER;
FILE_NAME('Open CASCADE Shape Model','2026-07-19T01:15:30',('Author'),('Open CASCADE'),'Open CASCADE STEP processor 7.9','Open CASCADE 7.9','Unknown');
ENDSEC;
DATA;
#7 = PRODUCT('Open CASCADE STEP translator 7.9 3','Open CASCADE STEP translator 7.9 3','',(#8));
#33 = PRODUCT('Open CASCADE STEP translator 7.9 3.1','Open CASCADE STEP translator 7.9 3.1','',(#34));
#99 = NEXT_ASSEMBLY_USAGE_OCCURRENCE('6','=>[0:1:3:2]','',#5,#31,$);
ENDSEC;
END-ISO-10303-21;
"""

    normalized = canonicalize_occt_step(first)

    assert normalized == canonicalize_occt_step(second)
    assert b"1970-01-01T00:00:00" in normalized
    assert normalized.count(b"Open CASCADE STEP translator 7.9 1") == 2
    assert normalized.count(b"Open CASCADE STEP translator 7.9 2") == 2
    assert b"Open CASCADE STEP translator 7.9 3" not in normalized
    assert b"NEXT_ASSEMBLY_USAGE_OCCURRENCE('1','',''" in normalized


def test_all_eight_families_produce_real_hash_bound_artifacts(tmp_path: Path) -> None:
    index = ArtifactIndex()
    provider = CadDomainProvider(artifact_root=tmp_path, artifact_resolver=index.resolve)

    drafting = _execute(
        provider,
        tool_id="drafting.document",
        generation="family-drafting",
        plan={
            "entities": [
                {"id": "datum", "kind": "line", "start": [0, 0], "end": [40, 0]},
                {"id": "bore", "kind": "circle", "center": [20, 10], "radius": 4},
                {
                    "id": "note",
                    "kind": "text",
                    "insert": [2, 16],
                    "text": "DATUM A",
                    "height": 2.5,
                },
            ],
            "exports": ["dxf", "svg"],
            "queries": [{"id": "bore-center", "kind": "center", "entity_id": "bore"}],
        },
    )
    index.add(drafting)
    assert drafting["evidence"]["entity_type_counts"] == {"circle": 1, "line": 1, "text": 1}

    solid = _execute(
        provider,
        tool_id="solid.model",
        generation="family-solid",
        plan={
            "bodies": [
                {
                    "id": "bracket",
                    "base": {
                        "kind": "box",
                        "parameters": {"length": 50, "width": 30, "height": 10},
                    },
                    "features": [
                        {
                            "id": "mount-holes",
                            "kind": "hole",
                            "parameters": {
                                "depth": 10,
                                "diameter": 5,
                                "hole_type": "simple",
                                "positions": [[-15, 0], [15, 0]],
                                "through": True,
                            },
                        },
                        {
                            "id": "mirror-body",
                            "kind": "mirror",
                            "parameters": {"plane": "YZ", "union": False},
                        },
                    ],
                }
            ],
            "exports": ["step", "stl"],
        },
    )
    index.add(solid)
    assert solid["evidence"]["solid_count"] == 2
    assert solid["evidence"]["roundtrip"]["step_reimport"] == "passed"

    surface = _execute(
        provider,
        tool_id="surface.model",
        generation="family-surface",
        plan={
            "surfaces": [
                {
                    "id": "duct-skin",
                    "kind": "boundary_loft",
                    "parameters": {
                        "sections": [
                            {
                                "closed": True,
                                "points": [[-10, -8, 0], [10, -8, 0], [10, 8, 0], [-10, 8, 0]],
                            },
                            {
                                "closed": True,
                                "points": [[-6, -6, 20], [6, -6, 20], [6, 6, 20], [-6, 6, 20]],
                            },
                        ]
                    },
                    "modifiers": [
                        {
                            "id": "offset-proof",
                            "kind": "offset",
                            "parameters": {"distance": 1.5, "normal": [0, 0, 1]},
                        }
                    ],
                }
            ],
            "exports": ["step"],
            "sew": False,
        },
    )
    index.add(surface)
    assert surface["evidence"]["surface_count"] == 1

    assembly = _execute(
        provider,
        tool_id="assembly.mechanism",
        generation="family-assembly",
        plan={
            "components": [
                {
                    "id": "base",
                    "shape": {
                        "kind": "box",
                        "parameters": {"length": 12, "width": 12, "height": 3},
                    },
                },
                {
                    "id": "driver",
                    "initial_pose": {"translation": [0, 0, 10]},
                    "shape": {"kind": "cylinder", "parameters": {"radius": 3, "height": 2}},
                },
                {
                    "id": "follower",
                    "initial_pose": {"translation": [20, 0, 10]},
                    "shape": {"kind": "cylinder", "parameters": {"radius": 5, "height": 2}},
                },
            ],
            "mates": [
                {
                    "id": "driver-joint",
                    "type": "revolute",
                    "parent": "base",
                    "child": "driver",
                    "limits": {"lower": -360, "upper": 360},
                },
                {
                    "id": "follower-joint",
                    "type": "revolute",
                    "parent": "base",
                    "child": "follower",
                    "limits": {"lower": -360, "upper": 360},
                },
            ],
            "relations": [
                {
                    "id": "chain-ratio",
                    "type": "chain",
                    "driver_joint": "driver-joint",
                    "follower_joint": "follower-joint",
                    "driver_teeth": 15,
                    "follower_teeth": 30,
                    "pitch": 12.7,
                    "link_count": 54,
                    "center_distance": 197.70015925471577,
                    "closure_tolerance_links": 0.001,
                }
            ],
            "motion": {"driver_joint": "driver-joint", "start": 0, "end": 180, "samples": 5},
            "exploded": {
                "vectors": [
                    {"component_id": "driver", "vector": [0, 0, 12]},
                    {"component_id": "follower", "vector": [0, 0, 20]},
                ]
            },
            "exports": ["exploded_step", "step"],
        },
    )
    index.add(assembly)
    assert assembly["evidence"]["motion"]["sample_count"] == 5
    assert assembly["evidence"]["motion"]["relation_residual_max"] == 0

    step_binding = index.binding(solid, "step")
    drawing = _execute(
        provider,
        tool_id="drawing.detail",
        generation="family-drawing",
        inputs=[step_binding],
        plan={
            "model": {
                "artifact_id": step_binding["artifact_id"],
                "format": "step",
                "sha256": step_binding["sha256"],
            },
            "sheet": {"standard": "a3", "orientation": "landscape"},
            "title_block": {
                "author": "Lattice test",
                "date": "2026-07-19",
                "drawing_number": "BRACKET-001",
                "revision": "A",
                "title": "Mirrored mounting bracket",
            },
            "views": [
                {"id": "base-view", "type": "base", "origin": [20, 20], "size": [120, 90]},
                {
                    "id": "section-a",
                    "type": "section",
                    "origin": [160, 20],
                    "size": [100, 90],
                    "source_view": "base-view",
                    "section_plane": {"origin": [0, 0, 5], "normal": [0, 0, 1]},
                },
            ],
            "dimensions": [
                {"id": "overall", "type": "linear", "points": [[25, 120], [125, 120]], "value": 50}
            ],
            "annotations": [
                {
                    "id": "gdt-position",
                    "type": "gdt",
                    "view_id": "base-view",
                    "position": [30, 135],
                    "text": "POSITION 0.20 | A",
                    "standard": "ASME Y14.5-2018",
                },
                {
                    "id": "mbd-link",
                    "type": "mbd",
                    "view_id": "base-view",
                    "position": [30, 145],
                    "text": "MODEL SHA BOUND",
                },
            ],
            "revision_table": [
                {
                    "author": "Lattice test",
                    "date": "2026-07-19",
                    "description": "Initial",
                    "revision": "A",
                }
            ],
            "exports": ["dxf", "pdf", "svg"],
        },
    )
    index.add(drawing)
    assert drawing["evidence"]["structured_semantics"] == {
        "gdt": True,
        "mbd": True,
        "revision_table": True,
        "title_block": True,
    }

    analysis = _execute(
        provider,
        tool_id="analysis.engineering",
        generation="family-analysis",
        plan={
            "kind": "static_stress",
            "name": "Cantilever proof",
            "field_samples": 21,
            "parameters": {
                "elastic_modulus_mpa": 69_000,
                "height": 8,
                "length": 100,
                "load_n": 250,
                "poisson_ratio": 0.33,
                "width": 20,
                "yield_strength_mpa": 193,
            },
        },
    )
    index.add(analysis)
    assert analysis["evidence"]["convergence"]["passed"] is True
    assert analysis["evidence"]["solver"]["exit_code"] == 0

    sheet = _execute(
        provider,
        tool_id="sheet_metal.model",
        generation="family-sheet",
        plan={
            "base": {
                "depth": 80,
                "inside_radius": 3,
                "k_factor": 0.42,
                "kind": "plate",
                "material": "5052-H32 aluminum",
                "thickness": 2,
                "width": 120,
            },
            "features": [
                {
                    "id": "front-miter",
                    "kind": "miter_flange",
                    "parameters": {
                        "angle_deg": 90,
                        "edge": "front",
                        "length": 25,
                        "miter_end": 8,
                        "miter_start": 8,
                    },
                },
                {
                    "id": "vent-grid",
                    "kind": "vent_grill",
                    "parameters": {
                        "columns": 3,
                        "diameter": 4,
                        "pitch_x": 12,
                        "pitch_y": 12,
                        "rows": 2,
                        "start": [-12, -6],
                    },
                },
            ],
            "exports": ["flat_dxf", "step"],
        },
    )
    index.add(sheet)
    assert sheet["evidence"]["developability"]["status"] == "developable"
    assert sheet["evidence"]["refold_consistency"]["status"] == "bounded"

    exchange = _execute(
        provider,
        tool_id="data.exchange",
        generation="family-exchange",
        inputs=[step_binding],
        plan={
            "source": {
                "artifact_id": step_binding["artifact_id"],
                "format": "step",
                "sha256": step_binding["sha256"],
            },
            "exports": ["3mf", "iges", "package", "step", "stl"],
            "metadata": {
                "description": "Hash-bound bracket exchange",
                "material": "6061-T6 aluminum",
                "part_number": "BRACKET-001",
                "vendor": "internal",
            },
            "package": {"name": "bracket-pack"},
            "remote_sync": {
                "direction": "push",
                "expected_revision": "A",
                "perform": False,
                "remote_id": "vault.bracket",
            },
            "version_link": {
                "commit_sha": "1" * 40,
                "document_revision": "A",
                "repository_id": "lattice",
            },
        },
    )
    index.add(exchange)
    assert exchange["evidence"]["package"]["status"] == "passed"
    assert exchange["evidence"]["safe_parsing"] == {
        "embedded_code_executed": False,
        "hooks_executed": False,
        "macros_executed": False,
    }

    for result in (drafting, solid, surface, assembly, drawing, analysis, sheet, exchange):
        for artifact in result["artifacts"]:
            path = Path(artifact["path"])
            assert path.is_file()
            assert not path.is_symlink()
            assert sha256_file(path) == artifact["sha256"]
            if artifact["artifact_type"] == "step":
                from OCP.IFSelect import IFSelect_RetDone
                from OCP.STEPControl import STEPControl_Reader

                step_bytes = path.read_bytes()
                assert canonicalize_occt_step(step_bytes) == step_bytes
                reader = STEPControl_Reader()
                assert reader.ReadFile(str(path)) == IFSelect_RetDone
                assert reader.TransferRoots() > 0
                assert not reader.OneShape().IsNull()


def test_runtime_handler_returns_only_opaque_artifact_references(tmp_path: Path) -> None:
    record = build_runtime_records(tool_numbers=TOOL_NUMBERS, artifact_root=tmp_path)[0]
    arguments = {
        "document_id": "runtime-envelope",
        "input_artifacts": [],
        "plan": {
            "entities": [{"id": "line-one", "kind": "line", "start": [0, 0], "end": [10, 0]}],
            "exports": ["svg"],
        },
        "schema_version": 1,
        "units": "mm",
    }
    raw = record.handler(
        SimpleNamespace(
            arguments=arguments,
            call_id="runtime-call",
            checkpoint=lambda: None,
            generation="runtime-generation",
        )
    )
    validate_schema(raw["output"], record.descriptor["output_schema"], path="result.output")
    assert {item["kind"] for item in raw["events"]} == {
        "artifact_sha256",
        "authored_state_hash",
        "independent_reimport",
    }
    assert {item["sha256"] for item in raw["events"]} <= {
        item["sha256"] for item in raw["artifacts"]
    }
    assert raw["artifacts"]
    for artifact in raw["artifacts"]:
        assert set(artifact) == {"generation", "id", "kind", "media_type", "sha256", "size_bytes"}
        assert "path" not in json.dumps(artifact)
        assert artifact["generation"] == "runtime-generation"


def test_frc_sprocket_and_56_link_loop_use_measured_public_runtime_geometry(
    tmp_path: Path,
) -> None:
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.STEPControl import STEPControl_Reader

    records = build_runtime_records(tool_numbers=TOOL_NUMBERS, artifact_root=tmp_path)
    solid_record = records[1]
    assembly_record = records[3]
    sprocket_arguments = {
        "document_id": "frc-kraken-sprocket",
        "input_artifacts": [],
        "plan": {
            "bodies": [
                {
                    "id": "driver-sprocket",
                    "base": {
                        "kind": "sprocket",
                        "parameters": {
                            "bore_diameter": 7.45,
                            "clearance": 0.15,
                            "hub_diameter": 24.0,
                            "hub_thickness": 8.0,
                            "interface": {
                                "diameter": 8.0,
                                "fit_clearance": 0.15,
                                "kind": "spline",
                                "module": 0.5,
                                "pressure_angle_deg": 30.0,
                                "teeth": 15,
                            },
                            "pitch": 6.35,
                            "roller_diameter": 3.302,
                            "teeth": 32,
                            "thickness": 3.0,
                        },
                    },
                    "features": [],
                }
            ],
            "exports": ["step"],
        },
        "schema_version": 1,
        "units": "mm",
    }
    solid_raw = solid_record.handler(
        SimpleNamespace(
            arguments=sprocket_arguments,
            call_id="frc-sprocket-call",
            checkpoint=lambda: None,
            generation="frc-sprocket-generation",
        )
    )
    assert len(json.dumps(solid_raw, sort_keys=True, separators=(",", ":")).encode()) < 65_536
    solid_manifest_path = next(
        (tmp_path / "frc-sprocket-generation").rglob("result.json")
    )
    solid_manifest = json.loads(solid_manifest_path.read_text(encoding="utf-8"))
    base = solid_manifest["evidence"]["bodies"][0]["base"]
    assert base["teeth"] == 32
    assert base["pitch_mm"] == pytest.approx(6.35)
    assert base["pitch_diameter_mm"] == pytest.approx(64.784587457352)
    assert base["interface"] == {
        "fit_clearance_mm": 0.15,
        "kind": "spline",
        "major_diameter_mm": 8.15,
        "maximum_diameter_mm": 8.15,
        "minor_diameter_mm": 7.6,
        "module_mm": 0.5,
        "nominal_diameter_mm": 8.0,
        "pressure_angle_deg": 30.0,
        "profile": "bounded_analytic_internal_spline",
        "teeth": 15,
    }
    step_path = Path(
        next(item["path"] for item in solid_manifest["artifacts"] if item["artifact_type"] == "step")
    )
    reader = STEPControl_Reader()
    assert reader.ReadFile(str(step_path)) == IFSelect_RetDone
    assert reader.TransferRoots() > 0
    assert not reader.OneShape().IsNull()

    center_distance = 100.29649735408172
    loop_plan = {
        "components": [
            {
                "id": "base",
                "shape": {
                    "kind": "box",
                    "parameters": {"height": 3, "length": 20, "width": 20},
                },
            },
            {
                "id": "driver",
                "shape": {"kind": "cylinder", "parameters": {"height": 3, "radius": 10}},
            },
            {
                "id": "follower",
                "initial_pose": {"translation": [center_distance, 0, 0]},
                "shape": {"kind": "cylinder", "parameters": {"height": 3, "radius": 6}},
            },
        ],
        "exports": ["step"],
        "mates": [
            {"child": "driver", "id": "driver-joint", "parent": "base", "type": "revolute"},
            {
                "child": "follower",
                "id": "follower-joint",
                "parent": "base",
                "type": "revolute",
            },
        ],
        "motion": {"driver_joint": "driver-joint", "end": 180, "samples": 5, "start": 0},
        "relations": [
            {
                "center_distance": center_distance,
                "closure_tolerance_links": 0.001,
                "driver_joint": "driver-joint",
                "driver_teeth": 32,
                "follower_joint": "follower-joint",
                "follower_teeth": 16,
                "id": "chain-loop",
                "link_count": 56,
                "pitch": 6.35,
                "type": "chain",
            }
        ],
    }
    assembly_arguments = {
        "document_id": "frc-56-link-loop",
        "input_artifacts": [],
        "plan": loop_plan,
        "schema_version": 1,
        "units": "mm",
    }
    assembly_record.handler(
        SimpleNamespace(
            arguments=assembly_arguments,
            call_id="frc-loop-call",
            checkpoint=lambda: None,
            generation="frc-loop-generation",
        )
    )
    assembly_manifest_path = next((tmp_path / "frc-loop-generation").rglob("result.json"))
    assembly_manifest = json.loads(assembly_manifest_path.read_text(encoding="utf-8"))
    relation = assembly_manifest["evidence"]["relations"][0]
    assert relation["link_count"] == 56
    assert relation["analytic_link_count"] == pytest.approx(56.0)
    assert relation["closed_loop_length_mm"] == pytest.approx(355.6)
    assert relation["link_count_error"] < 0.001

    broken = json.loads(json.dumps(assembly_arguments))
    broken["plan"]["relations"][0]["link_count"] = 55
    with pytest.raises(DomainExecutionError, match="chain link count"):
        assembly_record.handler(
            SimpleNamespace(
                arguments=broken,
                call_id="frc-loop-broken",
                checkpoint=lambda: None,
                generation="frc-loop-broken-generation",
            )
        )


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (
            {
                "contract_version": "lattice.cad-domain-invocation.v1",
                "generation": "../escape",
                "request_id": "unsafe-generation",
                "tool_id": "drafting.document",
                "arguments": {
                    "document_id": "safety",
                    "plan": {"entities": [], "exports": ["svg"]},
                    "schema_version": 1,
                    "units": "mm",
                },
            },
            "invalid_generation",
        ),
        (
            {
                "contract_version": "lattice.cad-domain-invocation.v1",
                "generation": "safe-generation",
                "request_id": "unsafe-number",
                "tool_id": "solid.model",
                "arguments": {
                    "document_id": "safety",
                    "plan": {
                        "bodies": [
                            {
                                "id": "bad",
                                "base": {
                                    "kind": "box",
                                    "parameters": {"length": float("nan"), "width": 1, "height": 1},
                                },
                            }
                        ],
                        "exports": ["step"],
                    },
                    "schema_version": 1,
                    "units": "mm",
                },
            },
            "non_finite_number",
        ),
    ],
)
def test_common_safety_admission_is_typed(
    tmp_path: Path, call: dict[str, object], code: str
) -> None:
    result = CadDomainProvider(artifact_root=tmp_path).execute(call)
    assert result["status"] == "failure"
    assert result["diagnostics"][0]["code"] == code
