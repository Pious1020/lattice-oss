from __future__ import annotations

import math
import shutil
from pathlib import Path
from typing import Any

import pytest

from engineering_workspaces.artifacts import ContentAddressedArtifactStore, ResolvedArtifact
from engineering_workspaces.contained_executor import CadRunnerContainedExecutor, ExecutionResult
from engineering_workspaces.static_stress.calculix_adapter import CalculixAdapter
from engineering_workspaces.static_stress.calculix_parser import (
    CalculixParseError,
    parse_calculix_outputs,
)
from engineering_workspaces.static_stress.cantilever_reference import (
    rectangular_cantilever_reference,
)
from engineering_workspaces.static_stress.capabilities import (
    StaticStressCapability,
    detect_static_stress_capability,
)
from engineering_workspaces.static_stress.contracts import StaticStressRequest
from engineering_workspaces.static_stress.deck import build_calculix_deck
from engineering_workspaces.static_stress.gmsh_adapter import GmshAdapter, MeshingError
from engineering_workspaces.static_stress.mesh import MeshError, parse_msh2
from engineering_workspaces.static_stress.tool import static_stress_descriptor
from engineering_workspaces.static_stress.workflow import StaticStressService
from tool_runtime.contracts import ToolResult


FIXTURES = Path(__file__).parents[1] / "fixtures" / "calculix"


class Invocation(dict[str, Any]):
    generation = "generation-1"

    def __init__(self, value: dict[str, Any]) -> None:
        super().__init__(value)
        self.checkpoint_count = 0

    def checkpoint(self) -> None:
        self.checkpoint_count += 1


class FixtureExecutor:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def run(
        self,
        argv,
        *,
        cwd: Path,
        timeout_s: float,
        max_output_bytes: int,
    ) -> ExecutionResult:
        del timeout_s, max_output_bytes
        command = tuple(argv)
        self.calls.append(command)
        if command[-1] == "-version":
            return ExecutionResult(0, "4.13.1\n", "", False, "fixture")
        if Path(command[0]).name == "gmsh":
            shutil.copyfile(FIXTURES / "tetra.msh", cwd / "mesh.msh")
            return ExecutionResult(0, "mesh complete", "", False, "fixture")
        shutil.copyfile(FIXTURES / "cantilever.frd", cwd / "analysis.frd")
        shutil.copyfile(FIXTURES / "cantilever.dat", cwd / "analysis.dat")
        shutil.copyfile(FIXTURES / "cantilever.sta", cwd / "analysis.sta")
        return ExecutionResult(0, "CalculiX Version 2.22\njob complete", "", False, "fixture")


class ResolverWithPoisonedPath:
    """Proves handlers consume resolver bytes, never the advisory path."""

    def __init__(self, store: ContentAddressedArtifactStore) -> None:
        self.store = store
        self.read_ids: list[str] = []

    def resolve(self, artifact_id: str, *, expected_sha256: str, generation: str):
        resolved = self.store.resolve(
            artifact_id,
            expected_sha256=expected_sha256,
            generation=generation,
        )
        return ResolvedArtifact(resolved.ref, Path("/resolver-path-must-never-be-opened"))

    def read_bytes(self, ref):
        self.read_ids.append(ref.id)
        return self.store.read_bytes(ref)


class CountingPublisher:
    def __init__(self, store: ContentAddressedArtifactStore) -> None:
        self.store = store
        self.count = 0

    def publish_bytes(self, **kwargs):
        reference = self.store.publish_bytes(**kwargs)
        self.count += 1
        return reference


class CancelAfterFirstPublication(Invocation):
    def __init__(self, value: dict[str, Any], publisher: CountingPublisher) -> None:
        super().__init__(value)
        self.publisher = publisher

    def checkpoint(self) -> None:
        super().checkpoint()
        if self.publisher.count >= 1:
            raise RuntimeError("fixture cancellation after first publication")


def _request(geometry_id: str, geometry_sha256: str, *, yield_strength: bool = True) -> dict[str, Any]:
    material: dict[str, Any] = {
        "name": "explicit-test-steel",
        "elastic_modulus_mpa": 210_000.0,
        "poisson_ratio": 0.3,
    }
    if yield_strength:
        material["yield_strength_mpa"] = 250.0
    return {
        "geometry_artifact_id": geometry_id,
        "geometry_artifact_sha256": geometry_sha256,
        "material": material,
        "constraints": [
            {
                "kind": "fixed",
                "selector": {
                    "kind": "plane",
                    "axis": "x",
                    "value_mm": 0.0,
                    "tolerance_mm": 1e-8,
                    "expected_min_faces": 1,
                    "expected_max_faces": 1,
                },
            }
        ],
        "loads": [
            {
                "kind": "force",
                "selector": {
                    "kind": "plane",
                    "axis": "z",
                    "value_mm": 0.0,
                    "tolerance_mm": 1e-8,
                    "expected_min_faces": 1,
                    "expected_max_faces": 1,
                },
                "vector": [0.0, -100.0, 0.0],
            }
        ],
        "mesh": {
            "maximum_element_size_mm": 5.0,
            "minimum_quality": 0.01,
            "maximum_nodes": 1000,
        },
    }


def test_cantilever_reference_has_expected_closed_form_values_and_no_solver_role() -> None:
    reference = rectangular_cantilever_reference(
        length_mm=100.0,
        width_mm=10.0,
        height_mm=10.0,
        elastic_modulus_mpa=210_000.0,
        end_load_n=100.0,
        yield_strength_mpa=250.0,
    )

    assert reference.tip_displacement_mm == pytest.approx(0.190476190476)
    assert reference.root_bending_stress_mpa == pytest.approx(60.0)
    assert reference.reaction_force_n == 100.0
    assert reference.reaction_moment_n_mm == 10_000.0
    assert reference.factor_of_safety == pytest.approx(4.1666666667)


def test_recorded_format_solver_fixture_parses_all_required_fields(tmp_path) -> None:
    frd = tmp_path / "fixture.frd"
    dat = tmp_path / "fixture.dat"
    sta = tmp_path / "fixture.sta"
    shutil.copyfile(FIXTURES / "cantilever.frd", frd)
    shutil.copyfile(FIXTURES / "cantilever.dat", dat)
    shutil.copyfile(FIXTURES / "cantilever.sta", sta)

    parsed = parse_calculix_outputs(frd, dat, sta)

    assert parsed.converged is True
    assert parsed.max_displacement_mm == pytest.approx(0.1904762)
    assert parsed.max_von_mises_stress_mpa == pytest.approx(60.0)
    assert parsed.max_principal_strain == pytest.approx(2.857143e-4)
    assert parsed.reaction_force_n == pytest.approx((0.0, 100.0, 0.0))
    assert parsed.summary(yield_strength_mpa=None)["factor_of_safety"] is None
    assert parsed.summary(yield_strength_mpa=250.0)["factor_of_safety"] == pytest.approx(
        250.0 / 60.0
    )


def test_parser_rejects_nonconvergence_even_when_result_fields_exist(tmp_path) -> None:
    paths = {}
    for suffix in ("frd", "dat", "sta"):
        path = tmp_path / f"analysis.{suffix}"
        shutil.copyfile(FIXTURES / f"cantilever.{suffix}", path)
        paths[suffix] = path
    paths["sta"].write_text("ANALYSIS NOT CONVERGED\n", encoding="ascii")

    with pytest.raises(CalculixParseError, match="nonconverged"):
        parse_calculix_outputs(paths["frd"], paths["dat"], paths["sta"])


def test_parser_uses_only_the_final_completed_increment(tmp_path) -> None:
    frd_text = (FIXTURES / "cantilever.frd").read_text(encoding="ascii")
    dat_text = (FIXTURES / "cantilever.dat").read_text(encoding="ascii")
    frd = tmp_path / "analysis.frd"
    dat = tmp_path / "analysis.dat"
    sta = tmp_path / "analysis.sta"
    frd.write_text(frd_text.replace("6.000000E+01", "6.000000E+02") + frd_text, encoding="ascii")
    dat.write_text(dat_text.replace("1.000000E+02", "1.000000E+03") + dat_text, encoding="ascii")
    shutil.copyfile(FIXTURES / "cantilever.sta", sta)

    parsed = parse_calculix_outputs(frd, dat, sta)

    assert parsed.max_von_mises_stress_mpa == pytest.approx(60.0)
    assert parsed.reaction_force_n == pytest.approx((0.0, 100.0, 0.0))


def test_msh_parser_orients_tetra_and_enforces_selector_cardinality(tmp_path) -> None:
    mesh_path = tmp_path / "mesh.msh"
    text = (FIXTURES / "tetra.msh").read_text(encoding="ascii").replace(
        "1 2 3 4", "2 1 3 4"
    )
    mesh_path.write_text(text, encoding="ascii")
    mesh = parse_msh2(mesh_path, maximum_nodes=100)
    request = StaticStressRequest.from_mapping(_request("artifact-geometry", "0" * 64))

    assert mesh.stats.node_count == 4
    assert mesh.stats.element_count == 1
    assert mesh.stats.boundary_face_count == 4
    assert mesh.stats.minimum_tet_volume_mm3 == pytest.approx(1.0 / 6.0)
    faces = mesh.select_faces(request.constraints[0].selector, label="fixed")
    assert len(faces) == 1

    bad = _request("artifact-geometry", "0" * 64)
    bad["constraints"][0]["selector"]["expected_min_faces"] = 2
    bad["constraints"][0]["selector"]["expected_max_faces"] = 2
    selector = StaticStressRequest.from_mapping(bad).constraints[0].selector
    with pytest.raises(MeshError, match="selected 1 faces"):
        mesh.select_faces(selector, label="ambiguous")


def test_deck_distributes_total_force_and_emits_explicit_units_contract(tmp_path) -> None:
    mesh_path = tmp_path / "mesh.msh"
    shutil.copyfile(FIXTURES / "tetra.msh", mesh_path)
    mesh = parse_msh2(mesh_path, maximum_nodes=100)
    request = StaticStressRequest.from_mapping(_request("artifact-geometry", "0" * 64))

    deck = build_calculix_deck(mesh, request)

    assert deck.applied_force_n == pytest.approx((0.0, -100.0, 0.0))
    assert "*ELEMENT, TYPE=C3D4, ELSET=EALL" in deck.text
    assert "*NODE FILE, NSET=NALL" in deck.text
    assert "*NODE PRINT, NSET=BCALL, TOTALS=YES" in deck.text
    assert "210000,0.3" in deck.text
    assert all(math.isfinite(item) for item in deck.applied_force_n)


def test_capability_absence_fails_before_any_executor_call() -> None:
    capability = detect_static_stress_capability(
        containment_available=True,
        which=lambda _name: None,
    )
    calls = []

    assert capability.available is False
    with pytest.raises(MeshingError, match="missing required executable"):
        GmshAdapter(capability, calls)  # type: ignore[arg-type]
    assert calls == []


def test_full_workflow_requires_fresh_contained_solver_outputs_and_publishes_evidence(
    tmp_path,
) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    geometry = store.publish_bytes(
        kind="stl",
        media_type="model/stl",
        content=(FIXTURES / "tetra.stl").read_bytes(),
        generation="generation-1",
        suffix=".stl",
    )
    invocation = Invocation(_request(geometry.id, geometry.sha256))
    executor = FixtureExecutor()
    resolver = ResolverWithPoisonedPath(store)
    capability = StaticStressCapability(
        available=True,
        gmsh_binary=Path("/fixture/gmsh"),
        calculix_binary=Path("/fixture/ccx"),
        reason=None,
    )
    service = StaticStressService(
        resolver=resolver,
        publisher=store,
        gmsh=GmshAdapter(capability, executor),
        calculix=CalculixAdapter(capability, executor),
    )

    raw_result = service.handle(invocation)
    result = ToolResult.from_mapping(
        raw_result,
        static_stress_descriptor(),
        generation="generation-1",
    )

    assert result.output["converged"] is True
    assert result.output["factor_of_safety"] == pytest.approx(250.0 / 60.0)
    assert len(result.artifacts) == 8
    assert [Path(call[0]).name for call in executor.calls] == ["gmsh", "gmsh", "ccx"]
    assert invocation.checkpoint_count >= 10
    assert resolver.read_ids == [geometry.id]
    assert all("path" not in artifact for artifact in result.artifacts)


def test_static_stress_cancellation_stops_before_a_second_publication(tmp_path) -> None:
    store = ContentAddressedArtifactStore(tmp_path / "artifacts")
    geometry = store.publish_bytes(
        kind="stl",
        media_type="model/stl",
        content=(FIXTURES / "tetra.stl").read_bytes(),
        generation="generation-1",
        suffix=".stl",
    )
    publisher = CountingPublisher(store)
    invocation = CancelAfterFirstPublication(
        _request(geometry.id, geometry.sha256),
        publisher,
    )
    executor = FixtureExecutor()
    capability = StaticStressCapability(
        available=True,
        gmsh_binary=Path("/fixture/gmsh"),
        calculix_binary=Path("/fixture/ccx"),
        reason=None,
    )
    service = StaticStressService(
        resolver=store,
        publisher=publisher,
        gmsh=GmshAdapter(capability, executor),
        calculix=CalculixAdapter(capability, executor),
    )

    with pytest.raises(RuntimeError, match="cancellation after first publication"):
        service.handle(invocation)

    assert publisher.count == 1


def test_real_solver_smoke_is_capability_gated(tmp_path) -> None:
    executor = CadRunnerContainedExecutor()
    containment = executor.capability()
    capability = detect_static_stress_capability(
        containment_available=bool(containment["available"])
    )
    if not capability.available:
        pytest.skip(capability.reason)
    store = ContentAddressedArtifactStore(tmp_path / "live-artifacts")
    geometry = store.publish_bytes(
        kind="stl",
        media_type="model/stl",
        content=(FIXTURES / "tetra.stl").read_bytes(),
        generation="generation-1",
        suffix=".stl",
    )
    request = _request(geometry.id, geometry.sha256)
    request["constraints"][0]["selector"]["expected_max_faces"] = 10_000
    request["loads"][0]["selector"]["expected_max_faces"] = 10_000
    request["mesh"]["maximum_element_size_mm"] = 0.35
    request["mesh"]["minimum_quality"] = 0.001
    service = StaticStressService(
        resolver=store,
        publisher=store,
        gmsh=GmshAdapter(capability, executor),
        calculix=CalculixAdapter(capability, executor),
    )

    result = service.handle(Invocation(request))

    assert result["output"]["converged"] is True
    assert result["output"]["max_displacement_mm"] > 0.0
