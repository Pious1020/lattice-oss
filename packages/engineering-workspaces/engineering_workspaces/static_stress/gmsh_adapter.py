"""Fixed-command Gmsh adapter; no model-provided process or path is accepted."""

from __future__ import annotations

import shutil
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .artifacts import ContainedExecutor, EngineeringBoundaryError, MAX_PROCESS_OUTPUT_BYTES
from .capabilities import StaticStressCapability
from .contracts import MeshSettings
from .mesh import TetraMesh, parse_msh2


class MeshingError(EngineeringBoundaryError):
    """Gmsh failed or returned an inadmissible tetrahedral mesh."""


@dataclass(frozen=True)
class MeshRun:
    mesh: TetraMesh
    mesh_path: Path
    backend_version: str


class GmshAdapter:
    def __init__(self, capability: StaticStressCapability, executor: ContainedExecutor) -> None:
        if not capability.available or capability.gmsh_binary is None:
            raise MeshingError(capability.reason or "Gmsh capability is unavailable")
        self.binary = capability.gmsh_binary
        self.executor = executor

    def mesh(
        self,
        geometry_path: Path,
        settings: MeshSettings,
        workspace: Path,
        *,
        checkpoint: Callable[[], None],
    ) -> MeshRun:
        checkpoint()
        if geometry_path.suffix.casefold() not in {".stl", ".step", ".stp", ".brep"}:
            raise MeshingError("Gmsh input must be STL, STEP, or BREP geometry")
        private_input = workspace / f"geometry{geometry_path.suffix.casefold()}"
        shutil.copyfile(geometry_path, private_input)
        geometry_script = workspace / "volume.geo"
        geometry_script.write_text(
            _geometry_script(private_input.name, settings.maximum_element_size_mm),
            encoding="ascii",
        )
        mesh_path = workspace / "mesh.msh"
        checkpoint()
        version_result = self.executor.run(
            (str(self.binary), "-version"),
            cwd=workspace,
            timeout_s=10.0,
            max_output_bytes=4096,
        )
        checkpoint()
        if version_result.returncode != 0 or version_result.timed_out or version_result.output_truncated:
            raise MeshingError("Gmsh version probe failed")
        version_text = version_result.stdout + version_result.stderr
        version_match = re.search(r"\b\d+(?:\.\d+){1,3}\b", version_text)
        if version_match is None:
            raise MeshingError("Gmsh version probe returned no version")
        argv = (
            str(self.binary),
            geometry_script.name,
            "-3",
            "-format",
            "msh2",
            "-o",
            mesh_path.name,
            "-v",
            "2",
        )
        checkpoint()
        result = self.executor.run(
            argv,
            cwd=workspace,
            timeout_s=120.0,
            max_output_bytes=MAX_PROCESS_OUTPUT_BYTES,
        )
        checkpoint()
        if len(result.stdout.encode()) + len(result.stderr.encode()) > MAX_PROCESS_OUTPUT_BYTES:
            raise MeshingError("Gmsh output exceeded its byte bound")
        if result.returncode != 0 or result.timed_out or result.output_truncated:
            raise MeshingError("Gmsh failed to produce a tetrahedral mesh")
        mesh = parse_msh2(mesh_path, maximum_nodes=settings.maximum_nodes)
        if mesh.stats.minimum_quality < settings.minimum_quality:
            raise MeshingError(
                "Gmsh mesh minimum quality is below the requested quality floor"
            )
        return MeshRun(mesh=mesh, mesh_path=mesh_path, backend_version=version_match.group(0))


def _geometry_script(filename: str, maximum_element_size_mm: float) -> str:
    if not filename or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789._-" for character in filename):
        raise MeshingError("private geometry filename is invalid")
    size = format(maximum_element_size_mm, ".12g")
    if filename.endswith(".stl"):
        factory = ""
        body = (
            f'Merge "{filename}";\n'
            "Surface Loop(1) = Surface{:};\n"
            "Volume(1) = {1};\n"
        )
    else:
        factory = 'SetFactory("OpenCASCADE");\n'
        body = f'Merge "{filename}";\n'
    return (
        f"{factory}"
        f"{body}"
        f"Mesh.CharacteristicLengthMax = {size};\n"
        "Mesh.ElementOrder = 1;\n"
        "Mesh.MshFileVersion = 2.2;\n"
        "Mesh.Binary = 0;\n"
        "Physical Volume(1) = Volume{:};\n"
    )
