from __future__ import annotations

import hashlib
import io
import json
import math
import runpy
import subprocess
import sys
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import ezdxf
import pytest
from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
from OCP.IFSelect import IFSelect_RetDone
from OCP.IGESControl import IGESControl_Writer
from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer
from pypdf import PdfWriter

SCORER_ROOT = Path(__file__).parents[1] / "cad_acceptance" / "v1" / "scorer"
SCORER_SRC = SCORER_ROOT / "src"
_GUARD = runpy.run_path(str(SCORER_SRC / "lattice_cad_acceptance_scorer" / "guard.py"))
BANNED_IMPORT_ROOTS = _GUARD["BANNED_IMPORT_ROOTS"]
scan_source_tree = _GUARD["scan_source_tree"]

REQUEST_SHA256 = "1" * 64
RUN_ID = "run-acceptance-001"
GENERATION_ID = "generation-001"


@dataclass
class ProtocolBundle:
    root: Path
    artifacts: Path
    request_path: Path
    submission_path: Path
    oracle_path: Path
    output_path: Path
    submission: dict[str, Any]
    oracle: dict[str, Any]

    def refresh(self) -> None:
        _write_json(self.submission_path, self.submission)
        _write_json(self.oracle_path, self.oracle)
        request = {
            "schema_version": "cad-acceptance-score-request.v1",
            "artifact_root": str(self.artifacts.resolve()),
            "generation_id": GENERATION_ID,
            "oracle_path": str(self.oracle_path.resolve()),
            "oracle_sha256": _sha(self.oracle_path.read_bytes()),
            "request_sha256": REQUEST_SHA256,
            "run_id": RUN_ID,
            "submission_path": str(self.submission_path.resolve()),
            "submission_sha256": _sha(self.submission_path.read_bytes()),
        }
        _write_json(self.request_path, request)

    def update_artifact_binding(self, artifact_id: str) -> None:
        record = next(
            item for item in self.submission["artifacts"] if item["artifact_id"] == artifact_id
        )
        data = (self.artifacts / record["path"]).read_bytes()
        record["sha256"] = _sha(data)
        record["size_bytes"] = len(data)
        self.refresh()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n").encode()


def _write_json(path: Path, value: Any) -> None:
    path.write_bytes(_json_bytes(value))


def _artifact_leaf(artifact_id: str, parser: str, *path: str | int) -> dict[str, Any]:
    return {"artifact": {"artifact_id": artifact_id, "parser": parser, "path": list(path)}}


def _constant(value: Any) -> dict[str, Any]:
    return {"const": value}


def _operation(name: str, *args: dict[str, Any]) -> dict[str, Any]:
    return {"op": {"name": name, "args": list(args)}}


def _check(
    check_id: str,
    expression: dict[str, Any],
    expect: dict[str, Any],
    failure_code: str | None = None,
) -> dict[str, Any]:
    return {
        "check_id": check_id,
        "expression": expression,
        "expect": expect,
        "failure_code": failure_code or f"{check_id}_failed",
        "hard": True,
    }


def _artifact_record(artifact_id: str, path: str, data: bytes, kind: str) -> dict[str, Any]:
    return {
        "artifact_id": artifact_id,
        "generation_id": GENERATION_ID,
        "kind": kind,
        "media_type": "application/octet-stream",
        "path": path,
        "request_sha256": REQUEST_SHA256,
        "run_id": RUN_ID,
        "sha256": _sha(data),
        "size_bytes": len(data),
    }


def _make_bundle(
    tmp_path: Path,
    artifact_payloads: dict[str, tuple[str, bytes, str]],
    checks: list[dict[str, Any]],
) -> ProtocolBundle:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True)
    records = []
    for artifact_id, (relative_path, data, kind) in artifact_payloads.items():
        target = artifacts / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        records.append(_artifact_record(artifact_id, relative_path, data, kind))
    submission = {
        "schema_version": "cad-acceptance-submission.v1",
        "artifacts": records,
        "claims": {},
        "generation_id": GENERATION_ID,
        "request_sha256": REQUEST_SHA256,
        "run_id": RUN_ID,
    }
    oracle = {
        "schema_version": "cad-acceptance-oracle.v1",
        "checks": checks,
        "oracle_id": "generic-independent-oracle",
    }
    bundle = ProtocolBundle(
        root=tmp_path,
        artifacts=artifacts,
        request_path=tmp_path / "score-request.json",
        submission_path=tmp_path / "submission.json",
        oracle_path=tmp_path / "oracle.json",
        output_path=tmp_path / "score-result.json",
        submission=submission,
        oracle=oracle,
    )
    bundle.refresh()
    return bundle


def _run(bundle: ProtocolBundle) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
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
            str(bundle.request_path.resolve()),
            "--output",
            str(bundle.output_path.resolve()),
        ],
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    return completed, json.loads(bundle.output_path.read_text())


def _neutral_bytes(tmp_path: Path, *, width: float = 10.0) -> tuple[bytes, bytes]:
    shape = BRepPrimAPI_MakeBox(width, 20.0, 30.0).Shape()
    step_path = tmp_path / "box.step"
    step_writer = STEPControl_Writer()
    assert step_writer.Transfer(shape, STEPControl_AsIs) == IFSelect_RetDone
    assert step_writer.Write(str(step_path)) == IFSelect_RetDone
    iges_path = tmp_path / "box.iges"
    iges_writer = IGESControl_Writer()
    assert iges_writer.AddShape(shape)
    assert iges_writer.Write(str(iges_path))
    return step_path.read_bytes(), iges_path.read_bytes()


def _stl_bytes() -> bytes:
    triangles = [
        ((0, 0, 0), (0, 1, 0), (1, 0, 0)),
        ((0, 0, 0), (1, 0, 0), (0, 0, 1)),
        ((0, 0, 0), (0, 0, 1), (0, 1, 0)),
        ((1, 0, 0), (0, 1, 0), (0, 0, 1)),
    ]
    lines = ["solid tetra"]
    for triangle in triangles:
        lines.extend([" facet normal 0 0 0", "  outer loop"])
        lines.extend(f"   vertex {x} {y} {z}" for x, y, z in triangle)
        lines.extend(["  endloop", " endfacet"])
    lines.append("endsolid tetra")
    return ("\n".join(lines) + "\n").encode()


def _three_mf_bytes() -> bytes:
    model = b"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
 <resources><object id="1" type="model"><mesh>
  <vertices><vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/>
   <vertex x="0" y="3" z="0"/><vertex x="0" y="0" z="4"/></vertices>
  <triangles><triangle v1="0" v2="1" v3="2"/></triangles>
 </mesh></object></resources><build><item objectid="1"/></build>
</model>"""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("3D/3dmodel.model", model)
    return output.getvalue()


def _component_three_mf_bytes() -> bytes:
    model = b"""<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
 <resources>
  <object id="1" type="model"><mesh>
   <vertices><vertex x="0" y="0" z="0"/><vertex x="2" y="0" z="0"/>
    <vertex x="0" y="3" z="0"/></vertices>
   <triangles><triangle v1="0" v2="1" v3="2"/></triangles>
  </mesh></object>
  <object id="2" type="model"><components><component objectid="1"/></components></object>
 </resources><build><item objectid="2"/></build>
</model>"""
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("3D/3dmodel.model", model)
    return output.getvalue()


def _dxf_bytes() -> bytes:
    document = ezdxf.new("R2010")
    space = document.modelspace()
    space.add_line((0, 0), (10, 0), dxfattribs={"layer": "MODEL"})
    space.add_text("FRONT", dxfattribs={"layer": "ANNOTATION"})
    stream = io.StringIO()
    document.write(stream)
    return stream.getvalue().encode()


def _svg_bytes(*, include_units: bool = True) -> bytes:
    units = ' data-units="mm"' if include_units else ""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="60mm" '
        'viewBox="0 0 100 60" data-model-sha256="model-binding">'
        '<g id="front-view" data-view="front"><path id="outline" d="M0 0h10v10z"/></g>'
        f'<text id="width-dim" data-dimension-id="overall-width" '
        f'data-model-value="10.0"{units}>10 mm</text></svg>'
    ).encode()


def _pdf_bytes() -> bytes:
    output = io.BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=100)
    writer.write(output)
    return output.getvalue()


def _package_bytes(*, corrupt_member: bool = False, extra_member: bool = False) -> bytes:
    member = b"final model bytes"
    manifest = {
        "schema_version": "cad-package-manifest.v1",
        "members": [
            {"path": "model/final.step", "sha256": _sha(member), "size_bytes": len(member)}
        ],
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", _json_bytes(manifest))
        archive.writestr("model/final.step", b"tampered" if corrupt_member else member)
        if extra_member:
            archive.writestr("undeclared.txt", b"extra")
    return output.getvalue()


def _pack_and_go_bytes() -> bytes:
    member = b"ISO-10303-21;pack-and-go fixture"
    manifest = {
        "members": [
            {"path": "artifacts/model.step", "sha256": _sha(member), "size_bytes": len(member)}
        ],
        "metadata": {
            "description": "Independent package fixture",
            "material": "6061-T6 aluminum",
            "part_number": "LTX-001",
            "vendor": "fixture",
        },
        "name": "acceptance-pack",
        "schema_version": "pack-and-go.v1",
        "version_link": {
            "commit_sha": "1" * 40,
            "document_revision": "A",
            "repository_id": "lattice",
            "side_effect": "none",
        },
    }
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", _json_bytes(manifest))
        archive.writestr("artifacts/model.step", member)
    return output.getvalue()


def _analysis_report() -> dict[str, Any]:
    pitch = 12.7
    n1 = 18
    n2 = 36
    center = 200.0
    return {
        "pitch_mm": pitch,
        "teeth": n1,
        "measured_pitch_diameter_mm": pitch / math.sin(math.pi / n1),
        "measured_pitch_mm": pitch,
        "driven_teeth": n2,
        "center_mm": center,
        "measured_chain_length_mm": (
            2 * center
            + pitch * (n1 + n2) / 2
            + pitch**2 * (n2 - n1) ** 2 / (4 * math.pi**2 * center)
        ),
        "bend_angle_deg": 90.0,
        "inside_radius_mm": 2.0,
        "thickness_mm": 1.5,
        "k_factor": 0.42,
        "measured_bend_allowance_mm": math.radians(90) * (2.0 + 0.42 * 1.5),
        "analysis": {
            "converged": True,
            "max_displacement_mm": 0.2,
            "max_stress_mpa": 120.0,
            "node_count": 100,
            "element_count": 60,
            "minimum_quality": 0.4,
            "applied_force_n": [0.0, -1000.0, 0.0],
            "reaction_force_n": [0.0, 999.5, 0.0],
            "equilibrium_relative_tolerance": 0.001,
        },
    }


def _report_relation_checks() -> list[dict[str, Any]]:
    leaf = lambda *path: _artifact_leaf("report", "json", "value", *path)  # noqa: E731
    approximate = lambda value: {  # noqa: E731
        "operator": "approx",
        "value": value,
        "abs_tolerance": 1.0e-9,
        "rel_tolerance": 1.0e-9,
    }
    return [
        _check(
            "chain-pitch-measured",
            leaf("measured_pitch_mm"),
            approximate(12.7),
        ),
        _check(
            "chain-pitch-diameter",
            leaf("measured_pitch_diameter_mm"),
            approximate(12.7 / math.sin(math.pi / 18)),
        ),
        _check(
            "chain-length",
            leaf("measured_chain_length_mm"),
            approximate(
                2 * 200.0
                + 12.7 * (18 + 36) / 2
                + 12.7**2 * (36 - 18) ** 2 / (4 * math.pi**2 * 200.0)
            ),
        ),
        _check(
            "chain-formula",
            _operation("chain_pitch_diameter", leaf("pitch_mm"), leaf("teeth")),
            approximate(12.7 / math.sin(math.pi / 18)),
        ),
        _check(
            "chain-pitch-formula",
            _operation(
                "chain_pitch_from_pitch_diameter",
                leaf("measured_pitch_diameter_mm"),
                leaf("teeth"),
            ),
            approximate(12.7),
        ),
        _check(
            "chain-length-formula",
            _operation(
                "chain_length_mm",
                leaf("teeth"),
                leaf("driven_teeth"),
                leaf("center_mm"),
                leaf("pitch_mm"),
            ),
            approximate(
                2 * 200.0
                + 12.7 * (18 + 36) / 2
                + 12.7**2 * (36 - 18) ** 2 / (4 * math.pi**2 * 200.0)
            ),
        ),
        _check(
            "sheet-bend-measured",
            leaf("measured_bend_allowance_mm"),
            approximate(math.radians(90) * (2.0 + 0.42 * 1.5)),
        ),
        _check(
            "sheet-bend-formula",
            _operation(
                "sheet_bend_allowance",
                leaf("bend_angle_deg"),
                leaf("inside_radius_mm"),
                leaf("thickness_mm"),
                leaf("k_factor"),
            ),
            approximate(math.radians(90) * (2.0 + 0.42 * 1.5)),
        ),
        _check(
            "solver-sanity",
            _operation(
                "analysis_static_sanity",
                leaf("analysis", "converged"),
                leaf("analysis", "max_displacement_mm"),
                leaf("analysis", "max_stress_mpa"),
                leaf("analysis", "node_count"),
                leaf("analysis", "element_count"),
                leaf("analysis", "minimum_quality"),
                leaf("analysis", "applied_force_n"),
                leaf("analysis", "reaction_force_n"),
                leaf("analysis", "equilibrium_relative_tolerance"),
            ),
            {"operator": "true"},
        ),
    ]


def test_scorer_source_and_runtime_are_strictly_independent() -> None:
    assert scan_source_tree(SCORER_SRC) == ()
    pyproject = tomllib.loads((SCORER_ROOT / "pyproject.toml").read_text())
    dependencies = pyproject["project"]["dependencies"]
    assert dependencies == [
        "cadquery-ocp==7.9.3.1.1",
        "ezdxf==1.4.4",
        "pypdf==6.14.2",
    ]
    production_roots = BANNED_IMPORT_ROOTS - {"cadquery"}
    assert not any(root.replace("_", "-") in " ".join(dependencies) for root in production_roots)

    script = (
        "import sys;"
        f"sys.path.insert(0,{str(SCORER_SRC)!r});"
        "import lattice_cad_acceptance_scorer;"
        "from lattice_cad_acceptance_scorer.guard import ProductionImportDenied;"
        "\ntry:\n import cad_runner\nexcept ProductionImportDenied:\n raise SystemExit(0)\n"
        "raise SystemExit(9)"
    )
    completed = subprocess.run(
        [sys.executable, "-I", "-c", script], capture_output=True, text=True, check=False
    )
    assert completed.returncode == 0, completed.stderr


def test_isolated_cli_scores_every_independent_artifact_parser(tmp_path: Path) -> None:
    step, iges = _neutral_bytes(tmp_path)
    report = _analysis_report()
    payloads = {
        "step": ("model/final.step", step, "step"),
        "iges": ("model/final.iges", iges, "iges"),
        "stl": ("mesh/final.stl", _stl_bytes(), "stl"),
        "3mf": ("mesh/final.3mf", _three_mf_bytes(), "3mf"),
        "dxf": ("drawing/final.dxf", _dxf_bytes(), "dxf"),
        "svg": ("drawing/final.svg", _svg_bytes(), "svg"),
        "pdf": ("drawing/final.pdf", _pdf_bytes(), "pdf"),
        "report": ("analysis/report.json", _json_bytes(report), "analysis"),
        "package": ("release/final.zip", _package_bytes(), "package"),
    }
    checks = [
        _check(
            "step-width",
            _artifact_leaf("step", "step", "bbox", "size", 0),
            {"operator": "approx", "value": 10.0, "abs_tolerance": 1e-6, "rel_tolerance": 0},
        ),
        _check(
            "iges-width",
            _artifact_leaf("iges", "iges", "bbox", "size", 0),
            {"operator": "approx", "value": 10.0, "abs_tolerance": 1e-6, "rel_tolerance": 0},
        ),
        _check(
            "stl-watertight",
            _artifact_leaf("stl", "stl", "watertight"),
            {"operator": "true"},
        ),
        _check(
            "3mf-build",
            _artifact_leaf("3mf", "3mf", "build_item_count"),
            {"operator": "equals", "value": 1},
        ),
        _check(
            "dxf-front",
            _artifact_leaf("dxf", "dxf", "texts"),
            {"operator": "contains", "value": "FRONT"},
        ),
        _check(
            "svg-view",
            _artifact_leaf("svg", "svg", "views"),
            {"operator": "contains", "value": "front"},
        ),
        _check(
            "pdf-pages",
            _artifact_leaf("pdf", "pdf", "page_count"),
            {"operator": "equals", "value": 1},
        ),
        _check(
            "json-convergence",
            _artifact_leaf("report", "json", "value", "analysis", "converged"),
            {"operator": "true"},
        ),
        _check(
            "closed-package",
            _artifact_leaf("package", "package", "member_count"),
            {"operator": "equals", "value": 1},
        ),
    ]
    bundle = _make_bundle(tmp_path / "protocol", payloads, checks)

    completed, result = _run(bundle)

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == completed.stderr == ""
    assert result["status"] == "scored"
    assert result["outcome"] == "pass"
    assert result["summary"] == {
        "hard_passed": 9,
        "hard_total": 9,
        "soft_passed": 0,
        "soft_total": 0,
    }
    assert result["run_id"] == RUN_ID
    assert result["generation_id"] == GENERATION_ID
    assert result["request_sha256"] == REQUEST_SHA256


def test_isolated_cli_accepts_component_3mf_and_closed_pack_and_go(tmp_path: Path) -> None:
    bundle = _make_bundle(
        tmp_path,
        {
            "component-3mf": ("model/components.3mf", _component_three_mf_bytes(), "3mf"),
            "pack": ("release/pack.zip", _pack_and_go_bytes(), "package"),
        },
        [
            _check(
                "component-triangle-count",
                _artifact_leaf("component-3mf", "3mf", "triangle_count"),
                {"operator": "equals", "value": 1},
            ),
            _check(
                "pack-member-count",
                _artifact_leaf("pack", "package", "member_count"),
                {"operator": "equals", "value": 1},
            ),
        ],
    )

    completed, result = _run(bundle)

    assert completed.returncode == 0, completed.stderr
    assert result["outcome"] == "pass"


def test_forged_claim_cannot_hide_wrong_direct_ocp_geometry(tmp_path: Path) -> None:
    wrong_step, _iges = _neutral_bytes(tmp_path, width=9.0)
    bundle = _make_bundle(
        tmp_path / "protocol",
        {"step": ("wrong.step", wrong_step, "step")},
        [
            _check(
                "step-width",
                _artifact_leaf("step", "step", "bbox", "size", 0),
                {
                    "operator": "approx",
                    "value": 10.0,
                    "abs_tolerance": 1e-6,
                    "rel_tolerance": 0,
                },
                "wrong_geometry",
            )
        ],
    )
    bundle.submission["claims"] = {"bbox_width_mm": 10.0, "passed": True}
    bundle.refresh()

    completed, result = _run(bundle)

    assert completed.returncode == 0
    assert result["outcome"] == "fail"
    assert result["checks"][0]["failure_code"] == "wrong_geometry"
    assert result["checks"][0]["observed"] == pytest.approx(9.0)


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [("corrupt-hash", "artifact_hash_mismatch"), ("stale-binding", "stale_artifact_binding")],
)
def test_artifact_integrity_and_generation_binding_fail_closed(
    tmp_path: Path, mutation: str, expected_code: str
) -> None:
    payload = _json_bytes({"ok": True})
    bundle = _make_bundle(
        tmp_path,
        {"report": ("report.json", payload, "json")},
        [_check("ok", _artifact_leaf("report", "json", "value", "ok"), {"operator": "true"})],
    )
    if mutation == "corrupt-hash":
        (bundle.artifacts / "report.json").write_bytes(b'{"ok":null}\n')
    else:
        bundle.submission["artifacts"][0]["generation_id"] = "generation-stale"
        bundle.refresh()

    completed, result = _run(bundle)

    assert completed.returncode == 2
    assert result["status"] == "error"
    assert result["error"]["code"] == expected_code
    assert "Traceback" not in completed.stderr
    assert len(result["error"]["message"]) <= 320


def test_chain_sheet_and_solver_relations_reject_semantic_mutations(tmp_path: Path) -> None:
    baseline = _analysis_report()
    bundle = _make_bundle(
        tmp_path / "baseline",
        {"report": ("report.json", _json_bytes(baseline), "json")},
        _report_relation_checks(),
    )
    completed, result = _run(bundle)
    assert completed.returncode == 0
    assert result["outcome"] == "pass"

    mutations = {
        "pitch-measured": ("measured_pitch_mm", 1.0, "chain-pitch-measured"),
        "pitch": ("measured_pitch_diameter_mm", 1.0, "chain-pitch-diameter"),
        "pitch-input": ("pitch_mm", 13.0, "chain-formula"),
        "length": ("measured_chain_length_mm", 1.0, "chain-length"),
        "bend": ("measured_bend_allowance_mm", 1.0, "sheet-bend-measured"),
        "bend-k-factor": ("k_factor", 0.2, "sheet-bend-formula"),
    }
    for name, (field, value, failed_check) in mutations.items():
        report = _analysis_report()
        report[field] = value
        mutated = _make_bundle(
            tmp_path / name,
            {"report": ("report.json", _json_bytes(report), "json")},
            _report_relation_checks(),
        )
        completed, result = _run(mutated)
        assert completed.returncode == 0
        assert result["outcome"] == "fail"
        by_id = {item["check_id"]: item for item in result["checks"]}
        assert by_id[failed_check]["outcome"] == "fail"

    solver = _analysis_report()
    solver["analysis"]["converged"] = False
    mutated = _make_bundle(
        tmp_path / "solver",
        {"report": ("report.json", _json_bytes(solver), "json")},
        _report_relation_checks(),
    )
    completed, result = _run(mutated)
    assert completed.returncode == 0
    assert result["outcome"] == "fail"
    by_id = {item["check_id"]: item for item in result["checks"]}
    assert by_id["solver-sanity"]["outcome"] == "fail"

    solver = _analysis_report()
    solver["analysis"]["reaction_force_n"] = [0.0, 800.0, 0.0]
    mutated = _make_bundle(
        tmp_path / "solver-equilibrium",
        {"report": ("report.json", _json_bytes(solver), "json")},
        _report_relation_checks(),
    )
    completed, result = _run(mutated)
    assert completed.returncode == 0
    assert result["outcome"] == "fail"
    by_id = {item["check_id"]: item for item in result["checks"]}
    assert by_id["solver-sanity"]["outcome"] == "fail"


@pytest.mark.parametrize("kind", ["drawing", "package"])
def test_drawing_and_package_semantics_fail_after_mutation(tmp_path: Path, kind: str) -> None:
    if kind == "drawing":
        payload = _svg_bytes()
        checks = [
            _check(
                "dimension-linkage",
                _artifact_leaf("evidence", "svg", "dimensions", 0, "units"),
                {"operator": "equals", "value": "mm"},
            )
        ]
        mutated_payload = _svg_bytes(include_units=False)
        suffix = "svg"
    else:
        payload = _package_bytes()
        checks = [
            _check(
                "package-closed",
                _artifact_leaf("evidence", "package", "member_count"),
                {"operator": "equals", "value": 1},
            )
        ]
        mutated_payload = _package_bytes(corrupt_member=True, extra_member=True)
        suffix = "zip"
    bundle = _make_bundle(
        tmp_path,
        {"evidence": (f"evidence.{suffix}", payload, kind)},
        checks,
    )
    completed, result = _run(bundle)
    assert completed.returncode == 0
    assert result["outcome"] == "pass"

    (bundle.artifacts / f"evidence.{suffix}").write_bytes(mutated_payload)
    bundle.update_artifact_binding("evidence")
    completed, result = _run(bundle)

    assert completed.returncode == 0
    assert result["outcome"] == "fail"
    assert result["checks"][0]["outcome"] == "error"
    assert len(result["checks"][0]["diagnostic"]) <= 340
    assert "Traceback" not in completed.stderr
