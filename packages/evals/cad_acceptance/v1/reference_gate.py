"""Generate production-path references and score all frozen CAD cases.

The gate invokes ``CadDomainProvider.execute`` with the same closed schemas and
handlers wrapped by runtime tools 46--53.  It then launches the independent
scorer package under ``python -I`` for each case.  Generated CAD files live only
in a temporary owner-only workspace; the committed receipt contains bounded,
path-free proof metadata.
"""

from __future__ import annotations

import argparse
import copy
import io
import json
import math
import os
import platform
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from cad_feature_tools.domain_v1.contracts import (
    DOMAIN_TOOL_IDS,
    DOMAIN_TOOL_VERSIONS,
    sha256_file,
)
from cad_feature_tools.domain_v1.frozen import (
    OPERATION_MANIFEST,
    SCHEMA_BUNDLE,
    load_schema_bundle,
)
from cad_feature_tools.domain_v1.provider import CadDomainProvider
from cad_feature_tools.domain_v1.schemas import input_schema
from cad_feature_tools.schema_validation import validate_schema

from corpus_definition import (
    CORPUS_PATH,
    ORACLE_PATH,
    PREFLIGHT_PATH,
    PRE_FLIGHT_SCHEMA_VERSION,
    REFERENCE_GENERATOR_VERSION,
    canonical_json_bytes,
    check_frozen_inputs,
    sha256_bytes,
)

SCORER_SRC = Path(__file__).resolve().parent / "scorer" / "src"
SCORER_SCHEMA = "cad-acceptance-oracle.v1"
SUBMISSION_SCHEMA = "cad-acceptance-submission.v1"
REQUEST_SCHEMA = "cad-acceptance-score-request.v1"
MUTATION_CLASSES = (
    "drafting",
    "solids",
    "surfaces",
    "assembly",
    "drawing",
    "analysis",
    "sheet_metal",
    "exchange",
    "capstone",
)


class ReferenceGateError(RuntimeError):
    """A production handler or independent oracle failed the known-good gate."""


@dataclass
class ArtifactIndex:
    items: dict[str, dict[str, Any]]
    by_type: dict[str, list[dict[str, Any]]]

    @classmethod
    def create(cls) -> ArtifactIndex:
        return cls({}, {})

    def add(self, result: Mapping[str, Any]) -> None:
        artifacts = result.get("artifacts")
        if not isinstance(artifacts, list):
            raise ReferenceGateError("provider result has no artifact list")
        for raw in artifacts:
            if not isinstance(raw, dict):
                raise ReferenceGateError("provider artifact is malformed")
            item = dict(raw)
            self.items[str(item["artifact_id"])] = item
            self.by_type.setdefault(str(item["artifact_type"]), []).append(item)

    def resolve(self, artifact_id: str, digest: str, media_type: str) -> Path:
        item = self.items.get(artifact_id)
        if item is None:
            raise ReferenceGateError("reference plan requested an unknown artifact")
        path = Path(str(item["path"]))
        if item["sha256"] != digest or item["media_type"] != media_type:
            raise ReferenceGateError("reference artifact binding changed")
        if sha256_file(path) != digest:
            raise ReferenceGateError("reference artifact bytes changed")
        return path

    def binding(self, artifact_type: str) -> dict[str, str]:
        values = self.by_type.get(artifact_type)
        if not values:
            raise ReferenceGateError(f"reference has no {artifact_type!r} artifact")
        item = values[0]
        return {
            "artifact_id": str(item["artifact_id"]),
            "media_type": str(item["media_type"]),
            "sha256": str(item["sha256"]),
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", help="run one exact case ID")
    parser.add_argument("--skip-mutations", action="store_true")
    parser.add_argument("--write-receipt", action="store_true")
    args = parser.parse_args(argv)
    started = time.monotonic()
    input_digests = check_frozen_inputs()
    corpus = _strict_json(CORPUS_PATH)
    oracle_bundle = _strict_json(ORACLE_PATH)
    cases = corpus["positive_cases"]
    if args.case:
        cases = [item for item in cases if item["case_id"] == args.case]
        if len(cases) != 1:
            raise ReferenceGateError(f"unknown case {args.case!r}")
    summaries: list[dict[str, Any]] = []
    mutations: dict[str, dict[str, Any]] = {}
    with tempfile.TemporaryDirectory(prefix="lattice-cad-reference-") as temporary:
        root = Path(temporary).resolve()
        os.chmod(root, 0o700)
        for ordinal, case in enumerate(cases, start=1):
            summary, context = _execute_and_score(
                case,
                oracle_bundle["cases"][case["case_id"]],
                root=root / f"case-{ordinal:03d}",
                ordinal=ordinal,
            )
            summaries.append(summary)
            category = case["category"]
            if not args.skip_mutations and category in MUTATION_CLASSES and category not in mutations:
                mutations[category] = _prove_mutation_rejected(context, category=category)
    if args.case:
        print(json.dumps({"cases": summaries, "mutations": mutations}, indent=2, sort_keys=True))
        return 0
    if len(summaries) != 100:
        raise ReferenceGateError("reference gate must score exactly 100 positive cases")
    if not args.skip_mutations and set(mutations) != set(MUTATION_CLASSES):
        raise ReferenceGateError("reference gate did not exercise every mutation class")
    proof_projection = {
        "cases": [
            {
                "artifact_kinds": item["artifact_kinds"],
                "authored_state_sha256": item["authored_state_sha256"],
                "case_id": item["case_id"],
                "check_count": item["check_count"],
                "oracle_id": item["oracle_id"],
                "outcome": item["outcome"],
                "required_tools": item["required_tools"],
            }
            for item in summaries
        ],
        "mutations": mutations,
    }
    schema_bundle = load_schema_bundle()
    receipt = {
        "adapter": "evals.cad_acceptance_v1:CADAcceptanceV1Adapter",
        "corpus_distribution": _distribution(corpus["positive_cases"]),
        "frozen_inputs": input_digests,
        "known_good": {
            "case_count": len(summaries),
            "mutation_classes_rejected": len(mutations),
            "pass_count": sum(item["outcome"] == "pass" for item in summaries),
            "proof_digest": sha256_bytes(canonical_json_bytes(proof_projection)),
            "reference_generator": REFERENCE_GENERATOR_VERSION,
            "scorer_process": "python -I isolated package",
        },
        "host": {
            "machine": platform.machine(),
            "macos": platform.mac_ver()[0],
            "python": platform.python_version(),
        },
        "domain_contracts": {
            "operation_manifest_sha256": sha256_file(OPERATION_MANIFEST),
            "schema_bundle_sha256": sha256_file(SCHEMA_BUNDLE),
            "tool_schema_digests": {
                item["tool_id"]: item["schema_digest"] for item in schema_bundle["tools"]
            },
        },
        "operation_tools": [
            {
                "tool_id": tool_id,
                "tool_number": 46 + index,
                "version": DOMAIN_TOOL_VERSIONS[tool_id],
            }
            for index, tool_id in enumerate(DOMAIN_TOOL_IDS)
        ],
        "oracle_protocol": "cad-acceptance-score-request.v1",
        "positive_case_count": 100,
        "reference_command": "uv run python packages/evals/cad_acceptance/v1/reference_gate.py --write-receipt",
        "safety_case_count": len(corpus["safety_cases"]),
        "schema_version": PRE_FLIGHT_SCHEMA_VERSION,
        "software": {
            package: metadata.version(package)
            for package in ("cadquery", "cadquery-ocp", "ezdxf", "numpy", "pypdf")
        },
    }
    if receipt["known_good"]["pass_count"] != 100 or receipt["safety_case_count"] != 20:
        raise ReferenceGateError("reference receipt counts are incomplete")
    if args.write_receipt:
        PREFLIGHT_PATH.write_bytes(canonical_json_bytes(receipt))
    output = {
        "elapsed_seconds": round(time.monotonic() - started, 3),
        "preflight_sha256": sha256_bytes(canonical_json_bytes(receipt)),
        **receipt["known_good"],
    }
    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


@dataclass
class ScoreContext:
    artifact_root: Path
    submission: dict[str, Any]
    oracle: dict[str, Any]
    run_id: str
    generation: str
    request_sha256: str


def _execute_and_score(
    case: dict[str, Any],
    oracle_case: dict[str, Any],
    *,
    root: Path,
    ordinal: int,
) -> tuple[dict[str, Any], ScoreContext]:
    root.mkdir(parents=True, mode=0o700)
    os.chmod(root, 0o700)
    index = ArtifactIndex.create()
    provider = CadDomainProvider(artifact_root=root / "provider", artifact_resolver=index.resolve)
    generation = f"reference-{ordinal:03d}"
    results: list[dict[str, Any]] = []
    for call_index, tool_id in enumerate(case["required_tools"], start=1):
        plan, inputs = _plan_for_tool(case, tool_id=tool_id, artifacts=index)
        arguments = {
            "document_id": _document_id(case["case_id"], tool_id, call_index),
            "input_artifacts": inputs,
            "plan": plan,
            "schema_version": 1,
            "units": "mm",
        }
        validate_schema(arguments, input_schema(tool_id), path="reference.arguments")
        result = provider.execute(
            {
                "arguments": arguments,
                "contract_version": "lattice.cad-domain-invocation.v1",
                "generation": generation,
                "request_id": f"request-{ordinal:03d}-{call_index:02d}",
                "tool_id": tool_id,
            }
        )
        if result.get("status") != "success":
            raise ReferenceGateError(
                f"{case['case_id']} {tool_id} failed: {result.get('diagnostics')}"
            )
        index.add(result)
        results.append(result)
    request_sha256 = oracle_case["variants"]["variant.00"]["request_sha256"]
    run_id = f"known-good-{ordinal:03d}"
    submission = _submission(
        results,
        artifact_root=root,
        run_id=run_id,
        generation=generation,
        request_sha256=request_sha256,
    )
    scorer_oracle = {
        "checks": oracle_case["checks"],
        "oracle_id": oracle_case["oracle_id"],
        "schema_version": SCORER_SCHEMA,
    }
    context = ScoreContext(
        artifact_root=root,
        submission=submission,
        oracle=scorer_oracle,
        run_id=run_id,
        generation=generation,
        request_sha256=request_sha256,
    )
    scored = _run_scorer(context, label="known-good")
    if scored.get("status") != "scored" or scored.get("outcome") != "pass":
        failures = [
            item
            for item in scored.get("checks", [])
            if item.get("outcome") != "pass" and item.get("hard")
        ]
        raise ReferenceGateError(
            f"{case['case_id']} independent oracle failed: {json.dumps(failures, sort_keys=True)}"
        )
    summary = {
        "artifact_kinds": sorted({item["kind"] for item in submission["artifacts"]}),
        "authored_state_sha256": [result["authored_state_sha256"] for result in results],
        "case_id": case["case_id"],
        "check_count": len(scored["checks"]),
        "oracle_id": oracle_case["oracle_id"],
        "outcome": "pass",
        "required_tools": list(case["required_tools"]),
    }
    return summary, context


def _plan_for_tool(
    case: dict[str, Any],
    *,
    tool_id: str,
    artifacts: ArtifactIndex,
) -> tuple[dict[str, Any], list[dict[str, str]]]:
    category = case["category"]
    recipe = case["reference"]["recipe"]
    parameters = case["reference"]["parameters"]
    if tool_id == "drafting.document":
        return _drafting_plan(parameters), []
    if tool_id == "solid.model":
        if recipe == "capstone.frc_chain_drive":
            return _frc_sprocket_plan(parameters), []
        return _solid_plan(parameters), []
    if tool_id == "surface.model":
        return _surface_plan(parameters, recipe=recipe), []
    if tool_id == "assembly.mechanism":
        if recipe == "capstone.frc_chain_drive":
            return _frc_assembly_plan(parameters), []
        return _assembly_plan(parameters), []
    if tool_id == "drawing.detail":
        binding = artifacts.binding("step")
        return _drawing_plan(parameters, binding=binding, title=case["case_id"]), [binding]
    if tool_id == "analysis.engineering":
        kind = str(parameters.get("analysis_kind", "static_stress"))
        return _analysis_plan(kind, parameters), []
    if tool_id == "sheet_metal.model":
        return _sheet_plan(parameters), []
    if tool_id == "data.exchange":
        binding = artifacts.binding("step")
        return _exchange_plan(parameters, binding=binding, case_id=case["case_id"]), [binding]
    raise ReferenceGateError(f"no reference plan for {category}/{tool_id}")


def _drafting_plan(parameters: Mapping[str, Any]) -> dict[str, Any]:
    width = float(parameters["width_mm"])
    height = float(parameters["height_mm"])
    spacing = float(parameters["hole_spacing_mm"])
    radius = float(parameters["hole_diameter_mm"]) / 2
    return {
        "entities": [
            {
                "center": [0, 0],
                "height": height,
                "id": "profile",
                "kind": "rectangle",
                "layer": "MODEL",
                "width": width,
            },
            {
                "center": [-spacing / 2, 0],
                "id": "hole-left",
                "kind": "circle",
                "layer": "MODEL",
                "radius": radius,
            },
            {
                "center": [spacing / 2, 0],
                "id": "hole-right",
                "kind": "circle",
                "layer": "MODEL",
                "radius": radius,
            },
            {
                "end": [width / 2, 0],
                "id": "datum-x",
                "kind": "line",
                "layer": "CENTER",
                "start": [-width / 2, 0],
            },
            {
                "end": [0, height / 2],
                "id": "datum-y",
                "kind": "line",
                "layer": "CENTER",
                "start": [0, -height / 2],
            },
            {
                "height": 2.5,
                "id": "note",
                "insert": [-width / 2, height / 2 + 5],
                "kind": "text",
                "layer": "ANNOTATION",
                "text": "INSPECT HOLE CENTERS",
            },
        ],
        "exports": ["dxf", "svg"],
        "layers": [
            {"color": 7, "name": "MODEL"},
            {"color": 3, "linetype": "CENTER", "name": "CENTER"},
            {"color": 2, "name": "ANNOTATION"},
        ],
        "queries": [
            {"entity_id": "hole-left", "id": "left-center", "kind": "center"},
            {"entity_id": "datum-x", "id": "axis-midpoint", "kind": "midpoint"},
        ],
    }


def _solid_plan(parameters: Mapping[str, Any]) -> dict[str, Any]:
    length = float(parameters["length_mm"])
    width = float(parameters["width_mm"])
    height = float(parameters["height_mm"])
    hole = float(parameters.get("hole_diameter_mm", 5.0))
    recipe = str(parameters.get("recipe", "solids.box_holes")).split(".")[-1]
    features: list[dict[str, Any]] = []
    if recipe == "box_holes":
        base = {"kind": "box", "parameters": {"height": height, "length": length, "width": width}}
        features = [
            {
                "id": "mount-holes",
                "kind": "hole",
                "parameters": {
                    "depth": height,
                    "diameter": hole,
                    "hole_type": "simple",
                    "positions": [[-length / 4, 0], [length / 4, 0]],
                    "through": True,
                },
            }
        ]
    elif recipe == "cylinder_bore":
        base = {"kind": "cylinder", "parameters": {"height": height, "radius": width / 2}}
        features = [
            {
                "id": "center-bore",
                "kind": "hole",
                "parameters": {
                    "depth": height,
                    "diameter": hole,
                    "hole_type": "simple",
                    "positions": [[0, 0]],
                    "through": True,
                },
            }
        ]
    elif recipe == "extrude":
        base = {
            "kind": "extrude",
            "parameters": {
                "distance": height,
                "profile": {"centered": True, "height": width, "type": "rectangle", "width": length},
            },
        }
    elif recipe == "revolve":
        base = {
            "kind": "revolve",
            "parameters": {
                "angle_deg": 360,
                "axis_end": [0, 1],
                "axis_start": [0, 0],
                "profile": {
                    "points": [[width / 4, 0], [width / 2, 0], [width / 2, height], [width / 4, height]],
                    "type": "polygon",
                },
            },
        }
    elif recipe == "sweep":
        base = {
            "kind": "sweep",
            "parameters": {
                "frenet": True,
                "path": [[0, 0, 0], [length / 2, 0, height], [length, 0, 0]],
                "profile": {"radius": max(2.0, width / 8), "type": "circle"},
                "transition": "round",
            },
        }
    elif recipe == "loft":
        base = {
            "kind": "loft",
            "parameters": {
                "ruled": False,
                "sections": [
                    {"profile": {"centered": True, "height": width, "type": "rectangle", "width": length}, "z": 0},
                    {"profile": {"radius": width / 3, "type": "circle"}, "z": height},
                ],
            },
        }
    elif recipe == "sprocket":
        base = {
            "kind": "sprocket",
            "parameters": {
                "bore_diameter": hole,
                "clearance": 0.12,
                "hub_diameter": width / 2,
                "hub_thickness": height,
                "pitch": 6.35,
                "roller_diameter": 3.302,
                "teeth": 18,
                "thickness": min(height, 4.0),
            },
        }
    else:
        base = {"kind": "box", "parameters": {"height": height, "length": length / 2, "width": width}}
        features = []
        second = {
            "base": {"kind": "box", "parameters": {"height": height, "length": length / 2, "width": width}},
            "features": [
                {
                    "id": "separate-body",
                    "kind": "translate_rotate",
                    "parameters": {"translation": [length, 0, 0]},
                }
            ],
            "id": "clamp-half-b",
        }
        return {
            "bodies": [{"base": base, "features": features, "id": "clamp-half-a"}, second],
            "exports": ["step", "stl"],
        }
    return {"bodies": [{"base": base, "features": features, "id": "reference-part"}], "exports": ["step", "stl"]}


def _surface_plan(parameters: Mapping[str, Any], *, recipe: str) -> dict[str, Any]:
    width = float(parameters["width_mm"])
    height = float(parameters["height_mm"])
    kind = recipe.split(".")[-1]
    if kind == "planar":
        values = {"height": height, "normal": [0, 0, 1], "origin": [0, 0, 0], "width": width}
    elif kind == "extruded":
        values = {"end": [width / 2, 0, 0], "start": [-width / 2, 0, 0], "vector": [0, 0, height]}
    elif kind == "revolved":
        values = {"angle_deg": 220, "axis": [0, 0, 1], "axis_origin": [0, 0, 0], "height": height, "radius": width / 2}
    elif kind in {"boundary_loft", "ruled"}:
        values = {
            "closed": True,
            "sections": [
                {"closed": True, "points": [[-width / 2, -width / 3, 0], [width / 2, -width / 3, 0], [width / 2, width / 3, 0], [-width / 2, width / 3, 0]]},
                {"closed": True, "points": [[-width / 3, -width / 4, height], [width / 3, -width / 4, height], [width / 3, width / 4, height], [-width / 3, width / 4, height]]},
            ],
        }
    elif kind == "filled_patch":
        values = {
            "boundary": [[-width / 2, -width / 2, 0], [width / 2, -width / 2, 0], [width / 2, width / 2, 0], [-width / 2, width / 2, 0]],
            "continuity": "G0",
        }
    else:
        values = {
            "faces": [[0, 1, 2, 3]],
            "subdivision_level": 1,
            "vertices": [[-width / 2, -width / 2, 0], [width / 2, -width / 2, 0], [width / 2, width / 2, 0], [-width / 2, width / 2, 0]],
        }
    return {
        "exports": ["step"],
        "sew": False,
        "surfaces": [{"id": "reference-surface", "kind": kind, "modifiers": [], "parameters": values}],
    }


def _assembly_plan(parameters: Mapping[str, Any]) -> dict[str, Any]:
    relation_type = str(parameters.get("relation", "gear"))
    driver_teeth = int(parameters.get("driver_teeth", 18))
    follower_teeth = int(parameters.get("follower_teeth", 36))
    follower_joint_type = "slider" if relation_type == "rack_pinion" else "revolute"
    relation: dict[str, Any] | None
    if relation_type == "gear":
        relation = {"driver_joint": "driver-joint", "follower_joint": "follower-joint", "id": "motion-relation", "ratio": -driver_teeth / follower_teeth, "type": "gear"}
    elif relation_type == "cam":
        relation = {"base_radius": 10.0, "driver_joint": "driver-joint", "follower_joint": "follower-joint", "id": "motion-relation", "lift": 6.0, "phase_deg": 0.0, "type": "cam"}
    elif relation_type == "rack_pinion":
        relation = {"driver_joint": "driver-joint", "follower_joint": "follower-joint", "id": "motion-relation", "pinion_pitch_diameter": 24.0, "type": "rack_pinion"}
    elif relation_type == "chain":
        pitch = 12.7
        link_count = 54
        center = _chain_center_distance(driver_teeth, follower_teeth, link_count, pitch)
        relation = {
            "center_distance": center,
            "closure_tolerance_links": 0.001,
            "driver_joint": "driver-joint",
            "driver_teeth": driver_teeth,
            "follower_joint": "follower-joint",
            "follower_teeth": follower_teeth,
            "id": "motion-relation",
            "link_count": link_count,
            "pitch": pitch,
            "type": "chain",
        }
    else:
        relation = None
    plan = {
        "components": [
            {"id": "base", "material": "6061-T6 aluminum", "part_number": "ASM-BASE", "shape": {"kind": "box", "parameters": {"height": 4, "length": 30, "width": 24}}},
            {"id": "driver", "material": "steel", "part_number": "ASM-DRIVE", "shape": {"kind": "cylinder", "parameters": {"height": 5, "radius": 8}}},
            {"id": "follower", "material": "steel", "part_number": "ASM-FOLLOW", "shape": {"kind": "cylinder", "parameters": {"height": 5, "radius": 12}}},
        ],
        "exports": ["step"],
        "mates": [
            {"child": "driver", "id": "driver-joint", "limits": {"lower": -360, "upper": 360}, "parent": "base", "type": "revolute"},
            {"child": "follower", "id": "follower-joint", "limits": {"lower": -1000, "upper": 1000}, "parent": "base", "type": follower_joint_type},
        ],
        "motion": {"driver_joint": "driver-joint", "end": float(parameters.get("motion_end_deg", 120)), "samples": int(parameters.get("samples", 7)), "start": 0},
        "relations": [] if relation is None else [relation],
    }
    return plan


def _drawing_plan(
    parameters: Mapping[str, Any],
    *,
    binding: Mapping[str, str],
    title: str,
) -> dict[str, Any]:
    length = float(parameters.get("length_mm", 80.0))
    return {
        "annotations": [
            {"id": "datum-a", "position": [28, 138], "text": "DATUM A", "type": "datum", "view_id": "base-view"},
            {"id": "position-gdt", "position": [28, 148], "standard": "ASME Y14.5-2018", "text": "POSITION 0.20 | A", "type": "gdt", "view_id": "base-view"},
            {"id": "model-link", "position": [28, 158], "text": "MODEL SHA BOUND", "type": "mbd", "view_id": "base-view"},
        ],
        "dimensions": [
            {"id": "overall-length", "points": [[25, 120], [125, 120]], "type": "linear", "unit": "mm", "value": length},
            {"id": "hole-callout", "points": [[55, 75]], "text": "2X THRU", "type": "hole_callout", "unit": "mm", "value": 5.0},
        ],
        "exports": ["dxf", "pdf", "svg"],
        "model": {"artifact_id": binding["artifact_id"], "format": "step", "sha256": binding["sha256"]},
        "revision_table": [{"author": "Lattice reference gate", "date": "2026-07-19", "description": "Initial acceptance reference", "revision": "A"}],
        "sheet": {"orientation": "landscape", "standard": "a3"},
        "title_block": {"author": "Lattice reference gate", "date": "2026-07-19", "drawing_number": title[-60:], "revision": "A", "title": title[-120:]},
        "views": [
            {"id": "base-view", "origin": [20, 20], "size": [120, 90], "type": "base"},
            {"id": "section-a", "origin": [165, 20], "section_plane": {"normal": [0, 0, 1], "origin": [0, 0, 2]}, "size": [100, 90], "source_view": "base-view", "type": "section"},
        ],
    }


def _analysis_plan(kind: str, parameters: Mapping[str, Any]) -> dict[str, Any]:
    values: dict[str, dict[str, Any]] = {
        "static_stress": {"elastic_modulus_mpa": 69_000, "height": float(parameters.get("height_mm", 8)), "length": float(parameters.get("length_mm", 100)), "load_n": float(parameters.get("load_n", 250)), "poisson_ratio": 0.33, "width": float(parameters.get("width_mm", 20)), "yield_strength_mpa": 193},
        "thermal": {"area": 400, "cold_temperature_c": 25, "conductivity_w_mk": 205, "contact_resistance_k_w": 0.02, "hot_temperature_c": 80, "length": 100},
        "modal": {"density_kg_m3": 2700, "elastic_modulus_mpa": 69_000, "height": 4, "length": 220, "mode_count": 3, "width": 40},
        "fatigue": {"alternating_stress_mpa": 90, "basquin_exponent": 0.12, "endurance_limit_mpa": 160, "mean_stress_mpa": 30, "notch_factor": 1.2, "reference_cycles": 1_000_000, "ultimate_strength_mpa": 310},
        "buckling": {"effective_length_factor": 1.0, "elastic_modulus_mpa": 69_000, "height": 10, "length": 500, "load_n": 1000, "width": 20},
        "fluid_flow": {"density_kg_m3": 998, "hydraulic_diameter": 20, "length": 2000, "roughness": 0.02, "viscosity_pa_s": 0.001, "volume_flow_m3_s": 0.0005},
        "drop_impact": {"contact_area": 400, "drop_height": 1000, "gravity_m_s2": 9.80665, "mass_kg": 2.0, "stopping_distance": 10},
        "geometry_optimization": {"allowable_deflection": 2.0, "density_kg_m3": 2700, "elastic_modulus_mpa": 69_000, "height_max": 60, "height_min": 20, "height_step": 5, "length": 300, "load_n": 100, "safety_factor": 1.5, "width_max": 40, "width_min": 10, "width_step": 5, "yield_strength_mpa": 193},
        "kinematics": {"configuration": "open", "coupler": 90, "crank": 30, "ground": 100, "input_end_deg": 80, "input_start_deg": 20, "rocker": 70},
        "topology_optimization": {"elastic_modulus_mpa": 70_000, "filter_radius": 1.5, "load_n": 100, "max_iterations": 50, "nelx": 8, "nely": 4, "penalization": 3.0, "poisson_ratio": 0.3, "tolerance": 0.1, "volume_fraction": 0.5},
    }
    if kind not in values:
        kind = "static_stress"
    return {"field_samples": int(parameters.get("field_samples", 13)), "kind": kind, "name": f"Acceptance {kind}", "parameters": values[kind]}


def _sheet_plan(parameters: Mapping[str, Any]) -> dict[str, Any]:
    feature = str(parameters.get("feature", "edge_flange"))
    feature_parameters: dict[str, dict[str, Any]] = {
        "edge_flange": {"angle_deg": 90, "edge": "front", "length": 24},
        "vent_grill": {"columns": 3, "diameter": 4, "pitch_x": 12, "pitch_y": 12, "rows": 2, "start": [-12, -6]},
        "miter_flange": {"angle_deg": 90, "edge": "front", "length": 24, "miter_end": 6, "miter_start": 6},
        "hem": {"edge": "front", "gap": 1.0, "hem_type": "open", "length": 12},
        "jog": {"axis": "x", "offset": 4, "position": 0, "width": 20},
        "cut_normal": {"center": [0, 0], "shape": "rectangle", "size": [20, 12], "target": "base"},
        "louver": {"center": [0, 0], "height": 3, "length": 24, "orientation": "x", "width": 5},
        "rib": {"center": [0, 0], "height": 3, "length": 30, "orientation": "x", "width": 4},
        "lofted_bend": {"height": 60, "round_diameter": 50, "sections": 16, "square_depth": 70, "square_width": 80},
        "unfold_refold_cut": {"center": [0, 0], "shape": "slot", "size": [28, 8], "target": "base"},
    }
    exports = ["step"] if feature == "lofted_bend" else ["flat_dxf", "step"]
    return {
        "base": {
            "depth": float(parameters.get("depth_mm", 80)),
            "inside_radius": float(parameters.get("inside_radius_mm", 3)),
            "k_factor": float(parameters.get("k_factor", 0.42)),
            "kind": "plate",
            "material": "5052-H32 aluminum",
            "thickness": float(parameters.get("thickness_mm", 2)),
            "width": float(parameters.get("width_mm", 120)),
        },
        "exports": exports,
        "features": [{"id": "primary-feature", "kind": feature, "parameters": feature_parameters[feature]}],
    }


def _exchange_plan(
    parameters: Mapping[str, Any],
    *,
    binding: Mapping[str, str],
    case_id: str,
) -> dict[str, Any]:
    return {
        "exports": ["3mf", "iges", "package", "step", "stl"],
        "metadata": {"description": f"Acceptance package {case_id}", "material": "6061-T6 aluminum", "part_number": str(parameters.get("part_number", "LTX-CAPSTONE")), "vendor": "internal-reference"},
        "package": {"name": "acceptance-pack"},
        "remote_sync": {"direction": "push", "expected_revision": "A", "perform": False, "remote_id": "vault.acceptance"},
        "source": {"artifact_id": binding["artifact_id"], "format": "step", "sha256": binding["sha256"]},
        "version_link": {"commit_sha": "1" * 40, "document_revision": "A", "repository_id": "lattice"},
    }


def _frc_sprocket_plan(parameters: Mapping[str, Any]) -> dict[str, Any]:
    common = {
        "clearance": 0.15,
        "pitch": float(parameters["pitch_mm"]),
        "roller_diameter": float(parameters["roller_diameter_mm"]),
        "thickness": float(parameters["plate_thickness_mm"]),
    }
    return {
        "bodies": [
            {
                "base": {
                    "kind": "sprocket",
                    "parameters": {
                        **common,
                        "bore_diameter": 7.45,
                        "hub_diameter": float(parameters["hub_diameter_mm"]),
                        "hub_thickness": float(parameters["hub_thickness_mm"]),
                        "interface": {
                            "diameter": float(parameters["spline_nominal_diameter_mm"]),
                            "fit_clearance": float(parameters["spline_clearance_mm"]),
                            "kind": "spline",
                            "module": float(parameters["spline_module_mm"]),
                            "pressure_angle_deg": float(parameters["spline_pressure_angle_deg"]),
                            "teeth": int(parameters["spline_teeth"]),
                        },
                        "teeth": int(parameters["driver_teeth"]),
                    },
                },
                "features": [],
                "id": "driver-sprocket",
                "material": "6061-T6 aluminum",
            },
            {
                "base": {
                    "kind": "sprocket",
                    "parameters": {
                        **common,
                        "bore_diameter": 12.7,
                        "hub_diameter": 24.0,
                        "hub_thickness": 6.0,
                        "teeth": int(parameters["follower_teeth"]),
                    },
                },
                "features": [
                    {
                        "id": "center-distance",
                        "kind": "translate_rotate",
                        "parameters": {"translation": [float(parameters["center_distance_mm"]), 0, 0]},
                    }
                ],
                "id": "follower-sprocket",
                "material": "6061-T6 aluminum",
            },
        ],
        "exports": ["step", "stl"],
    }


def _frc_assembly_plan(parameters: Mapping[str, Any]) -> dict[str, Any]:
    center = float(parameters["center_distance_mm"])
    pitch = float(parameters["pitch_mm"])
    driver_teeth = int(parameters["driver_teeth"])
    follower_teeth = int(parameters["follower_teeth"])
    return {
        "components": [
            {
                "id": "base",
                "material": "6061-T6 aluminum",
                "part_number": "FRC-BASE",
                "shape": {
                    "kind": "box",
                    "parameters": {"height": 4, "length": center + 60, "width": 40},
                },
            },
            {
                "id": "driver",
                "material": "6061-T6 aluminum",
                "part_number": "FRC-SPROCKET-32",
                "shape": {
                    "kind": "cylinder",
                    "parameters": {
                        "height": 8,
                        "radius": pitch / (2 * math.sin(math.pi / driver_teeth)),
                    },
                },
            },
            {
                "id": "follower",
                "material": "6061-T6 aluminum",
                "part_number": "FRC-SPROCKET-16",
                "shape": {
                    "kind": "cylinder",
                    "parameters": {
                        "height": 6,
                        "radius": pitch / (2 * math.sin(math.pi / follower_teeth)),
                    },
                },
            },
        ],
        "exports": ["step"],
        "mates": [
            {"child": "driver", "id": "driver-joint", "parent": "base", "type": "revolute"},
            {"child": "follower", "id": "follower-joint", "parent": "base", "type": "revolute"},
        ],
        "motion": {"driver_joint": "driver-joint", "end": 180, "samples": 5, "start": 0},
        "relations": [
            {
                "center_distance": center,
                "closure_tolerance_links": 0.001,
                "driver_joint": "driver-joint",
                "driver_teeth": driver_teeth,
                "follower_joint": "follower-joint",
                "follower_teeth": follower_teeth,
                "id": "chain-loop",
                "link_count": int(parameters["chain_links"]),
                "pitch": pitch,
                "type": "chain",
            }
        ],
    }


def _chain_center_distance(driver: int, follower: int, links: int, pitch: float) -> float:
    available = links - (driver + follower) / 2
    correction = (follower - driver) ** 2 / (4 * math.pi**2)
    discriminant = available**2 - 8 * correction
    if discriminant <= 0:
        raise ReferenceGateError("chain dimensions do not admit a positive center distance")
    pitch_count = (available + math.sqrt(discriminant)) / 4
    return pitch_count * pitch


def _submission(
    results: list[dict[str, Any]],
    *,
    artifact_root: Path,
    run_id: str,
    generation: str,
    request_sha256: str,
) -> dict[str, Any]:
    records: list[dict[str, Any]] = []
    logical_counts: dict[str, int] = {}
    for result in results:
        for item in sorted(result["artifacts"], key=_artifact_priority):
            path = Path(item["path"]).resolve(strict=True)
            try:
                relative = path.relative_to(artifact_root.resolve(strict=True))
            except ValueError as exc:
                raise ReferenceGateError("provider artifact escaped reference workspace") from exc
            kind = _safe_kind(str(item["artifact_type"]))
            base = _logical_artifact_id(kind, str(item["media_type"]))
            logical_counts[base] = logical_counts.get(base, 0) + 1
            logical_id = base if logical_counts[base] == 1 else f"{base}_{logical_counts[base]}"
            records.append(
                {
                    "artifact_id": logical_id,
                    "generation_id": generation,
                    "kind": kind,
                    "media_type": item["media_type"],
                    "path": relative.as_posix(),
                    "request_sha256": request_sha256,
                    "run_id": run_id,
                    "sha256": item["sha256"],
                    "size_bytes": item["size_bytes"],
                }
            )
    return {
        "artifacts": records,
        "claims": {},
        "generation_id": generation,
        "request_sha256": request_sha256,
        "run_id": run_id,
        "schema_version": SUBMISSION_SCHEMA,
    }


def _run_scorer(context: ScoreContext, *, label: str) -> dict[str, Any]:
    control = context.artifact_root / ".scorer" / label
    control.mkdir(parents=True, mode=0o700, exist_ok=True)
    submission_path = control / "submission.json"
    oracle_path = control / "oracle.json"
    request_path = control / "request.json"
    output_path = control / "result.json"
    submission_path.write_bytes(canonical_json_bytes(context.submission))
    oracle_path.write_bytes(canonical_json_bytes(context.oracle))
    request = {
        "artifact_root": str(context.artifact_root.resolve(strict=True)),
        "generation_id": context.generation,
        "oracle_path": str(oracle_path.resolve(strict=True)),
        "oracle_sha256": sha256_bytes(oracle_path.read_bytes()),
        "request_sha256": context.request_sha256,
        "run_id": context.run_id,
        "schema_version": REQUEST_SCHEMA,
        "submission_path": str(submission_path.resolve(strict=True)),
        "submission_sha256": sha256_bytes(submission_path.read_bytes()),
    }
    request_path.write_bytes(canonical_json_bytes(request))
    script = (
        "import sys;"
        f"sys.path.insert(0,{str(SCORER_SRC)!r});"
        "from lattice_cad_acceptance_scorer.cli import main;"
        "raise SystemExit(main())"
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            script,
            "--request",
            str(request_path.resolve(strict=True)),
            "--output",
            str(output_path.resolve()),
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )
    if completed.returncode not in {0, 2} or not output_path.is_file():
        raise ReferenceGateError(
            f"isolated scorer process failed ({completed.returncode}): {completed.stderr[-500:]}"
        )
    return json.loads(output_path.read_text(encoding="utf-8"))


def _prove_mutation_rejected(context: ScoreContext, *, category: str) -> dict[str, Any]:
    mutated = copy.deepcopy(context)
    target_artifact, mutation = {
        "drafting": ("dxf", "corrupt-neutral-drawing"),
        "solids": ("step", "corrupt-neutral-brep"),
        "surfaces": ("step", "corrupt-neutral-surface"),
        "assembly": ("evidence", "wrong-motion-residual"),
        "drawing": ("svg", "missing-dimension-unit-linkage"),
        "analysis": ("analysis_result", "false-convergence"),
        "sheet_metal": ("evidence", "wrong-constant-thickness"),
        "exchange": ("package", "package-member-hash-mismatch"),
        "capstone": ("evidence", "wrong-sprocket-tooth-count"),
    }[category]
    record = next(
        item for item in mutated.submission["artifacts"] if item["artifact_id"] == target_artifact
    )
    path = mutated.artifact_root / record["path"]
    if category == "drafting":
        payload = b"0\nSECTION\n2\nBROKEN\n0\nEOF\n"
    elif category in {"solids", "surfaces"}:
        payload = b"ISO-10303-21;\nHEADER;\nENDSEC;\nEND-ISO-10303-21;\n"
    elif category in {"assembly", "analysis", "sheet_metal", "capstone"}:
        value = json.loads(path.read_text(encoding="utf-8"))
        if category == "assembly":
            value["motion"]["relation_residual_max"] = 1.0
        elif category == "analysis":
            value["solver"]["converged"] = False
        elif category == "sheet_metal":
            value["constant_thickness"]["maximum_mm"] += 1.0
        else:
            value["bodies"][0]["base"]["teeth"] = 31
        payload = canonical_json_bytes(value)
    elif category == "drawing":
        root = ElementTree.fromstring(path.read_bytes())
        dimension = next(item for item in root.iter() if "data-dimension-id" in item.attrib)
        del dimension.attrib["data-units"]
        payload = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
    else:
        source = zipfile.ZipFile(io.BytesIO(path.read_bytes()))
        output = io.BytesIO()
        mutated_member = False
        with source, zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as destination:
            for info in source.infolist():
                member = source.read(info)
                if info.filename != "manifest.json" and not mutated_member:
                    member += b"semantic-mutation"
                    mutated_member = True
                destination.writestr(info.filename, member)
        if not mutated_member:
            raise ReferenceGateError("package mutation fixture has no data member")
        payload = output.getvalue()
    path.write_bytes(payload)
    record["sha256"] = sha256_bytes(payload)
    record["size_bytes"] = len(payload)
    scored = _run_scorer(mutated, label=f"mutation-{category}")
    if scored.get("status") != "scored" or scored.get("outcome") != "fail":
        raise ReferenceGateError(f"{category} mutation was not rejected")
    failed = [item["check_id"] for item in scored["checks"] if item["outcome"] != "pass"]
    return {
        "fixture": f"{category}.hard-requirement-mutation.v1",
        "mutation": mutation,
        "outcome": "rejected",
        "target_artifact": target_artifact,
        "triggered_checks": failed,
    }


def _artifact_priority(value: Mapping[str, Any]) -> tuple[int, str]:
    suffix = Path(str(value.get("path", ""))).suffix.casefold()
    priority = {
        ".step": 0,
        ".stp": 0,
        ".iges": 1,
        ".igs": 1,
        ".dxf": 2,
        ".svg": 3,
        ".pdf": 4,
        ".stl": 5,
        ".3mf": 6,
        ".zip": 7,
        ".json": 8,
    }.get(suffix, 50)
    return priority, str(value.get("artifact_id", ""))


def _safe_kind(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_.-]+", "_", value.casefold().replace("-", "_")).strip("_.-")
    if not normalized or not normalized[0].isalpha():
        normalized = f"cad_{normalized or 'artifact'}"
    if len(normalized) < 3:
        normalized = f"cad_{normalized}"
    return normalized[:128]


def _logical_artifact_id(kind: str, media_type: str) -> str:
    media = {
        "application/pdf": "pdf",
        "application/zip": "package",
        "image/svg+xml": "svg",
        "image/vnd.dxf": "dxf",
        "model/3mf": "three_mf",
        "model/iges": "iges",
        "model/step": "step",
        "model/stl": "stl",
    }.get(media_type.casefold())
    if media is not None:
        return media
    normalized = "".join(
        character if character.isalnum() or character in "_.-" else "_"
        for character in kind.casefold()
    ).strip("_.-")
    return normalized[:128] if normalized and normalized[0].isalpha() else f"artifact_{normalized}"


def _document_id(case_id: str, tool_id: str, call_index: int) -> str:
    raw = f"{case_id}.{tool_id}.{call_index}".replace("-", "_")
    return raw[:128]


def _strict_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    if not isinstance(value, dict):
        raise ReferenceGateError(f"{path.name} root is not an object")
    return value


def _reject_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant {value}")


def _distribution(cases: list[dict[str, Any]]) -> dict[str, int]:
    result: dict[str, int] = {}
    for case in cases:
        result[case["category"]] = result.get(case["category"], 0) + 1
    return dict(sorted(result.items()))


if __name__ == "__main__":
    raise SystemExit(main())
