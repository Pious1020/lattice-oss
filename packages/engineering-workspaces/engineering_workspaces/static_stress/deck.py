"""Deterministic CalculiX C3D4 input-deck construction."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .contracts import StaticStressRequest
from .mesh import BoundaryFace, MeshError, TetraMesh, Vector3


@dataclass(frozen=True)
class SelectionEvidence:
    label: str
    face_count: int
    node_count: int
    area_mm2: float

    def as_mapping(self) -> dict[str, str | int | float]:
        return {
            "label": self.label,
            "face_count": self.face_count,
            "node_count": self.node_count,
            "area_mm2": self.area_mm2,
        }


@dataclass(frozen=True)
class DeckBuild:
    text: str
    selections: tuple[SelectionEvidence, ...]
    applied_force_n: Vector3
    applied_body_force_n: Vector3
    support_applied_force_n: Vector3
    gravity_mm_s2: tuple[Vector3, ...]


def build_calculix_deck(mesh: TetraMesh, request: StaticStressRequest) -> DeckBuild:
    lines = ["** Lattice deterministic static-stress deck", "*NODE, NSET=NALL"]
    for node_id, point in sorted(mesh.nodes.items()):
        lines.append(f"{node_id},{_f(point[0])},{_f(point[1])},{_f(point[2])}")
    lines.append("*ELEMENT, TYPE=C3D4, ELSET=EALL")
    for element in sorted(mesh.elements, key=lambda item: item.element_id):
        lines.append(f"{element.element_id},{','.join(str(item) for item in element.nodes)}")
    lines.extend(
        [
            "*MATERIAL, NAME=MAT1",
            "*ELASTIC",
            f"{_f(request.material.elastic_modulus_mpa)},{_f(request.material.poisson_ratio)}",
        ]
    )
    if request.material.density_kg_m3 is not None:
        # CalculiX receives mm, N, s; its consistent mass unit is tonne.
        density_tonne_mm3 = request.material.density_kg_m3 * 1e-12
        lines.extend(["*DENSITY", _f(density_tonne_mm3)])
    lines.extend(["*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1", "", "*STEP, NLGEOM=NO", "*STATIC"])
    lines.append("0.1,1.0,1e-06,0.1")

    selections: list[SelectionEvidence] = []
    constrained_dofs: dict[tuple[int, int], float] = {}
    constraint_sets: list[tuple[str, tuple[int, ...]]] = []
    for index, constraint in enumerate(request.constraints, start=1):
        label = f"constraint_{index}"
        faces = mesh.select_faces(constraint.selector, label=label)
        node_ids = tuple(sorted({node_id for face in faces for node_id in face.nodes}))
        selections.append(_selection_evidence(label, faces, node_ids))
        set_name = f"BC{index}"
        constraint_sets.append((set_name, node_ids))
        for node_id in node_ids:
            for component, displacement in enumerate(constraint.components_mm, start=1):
                if displacement is None:
                    continue
                key = (node_id, component)
                previous = constrained_dofs.get(key)
                if previous is not None and previous != displacement:
                    raise MeshError("constraints prescribe conflicting displacement values")
                constrained_dofs[key] = displacement

    for name, node_ids in constraint_sets:
        lines.extend(_node_set(name, node_ids))
    constrained_nodes = tuple(sorted({node_id for node_id, _component in constrained_dofs}))
    lines.extend(_node_set("BCALL", constrained_nodes))
    lines.append("*BOUNDARY")
    for (node_id, component), displacement in sorted(constrained_dofs.items()):
        lines.append(f"{node_id},{component},{component},{_f(displacement)}")

    nodal_forces: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    gravity_vectors: list[Vector3] = []
    for index, load in enumerate(request.loads, start=1):
        label = f"load_{index}"
        if load.kind == "gravity":
            assert load.vector is not None
            gravity_vectors.append(load.vector)
            continue
        assert load.selector is not None
        faces = mesh.select_faces(load.selector, label=label)
        node_ids = tuple(sorted({node_id for face in faces for node_id in face.nodes}))
        selections.append(_selection_evidence(label, faces, node_ids))
        if load.kind == "force":
            assert load.vector is not None
            weights = _tributary_areas(faces)
            total_area = sum(weights.values())
            if total_area <= 0.0:
                raise MeshError("force selector has zero tributary area")
            for node_id, area in weights.items():
                for component in range(3):
                    nodal_forces[node_id][component] += load.vector[component] * area / total_area
        else:
            assert load.pressure_mpa is not None
            # Positive pressure acts inward. One MPa equals one N/mm^2.
            for face in faces:
                for node_id in face.nodes:
                    for component in range(3):
                        nodal_forces[node_id][component] += (
                            -load.pressure_mpa
                            * face.outward_normal[component]
                            * face.area_mm2
                            / 3.0
                        )

    if nodal_forces:
        lines.append("*CLOAD")
        for node_id, force in sorted(nodal_forces.items()):
            for component, value in enumerate(force, start=1):
                if abs(value) > 1e-15:
                    lines.append(f"{node_id},{component},{_f(value)}")
    if gravity_vectors:
        lines.append("*DLOAD")
        for vector in gravity_vectors:
            magnitude = sum(item * item for item in vector) ** 0.5
            if magnitude <= 0.0:
                continue
            direction = tuple(item / magnitude for item in vector)
            lines.append(
                f"EALL,GRAV,{_f(magnitude)},{_f(direction[0])},"
                f"{_f(direction[1])},{_f(direction[2])}"
            )

    body_forces: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0])
    if gravity_vectors:
        assert request.material.density_kg_m3 is not None
        density_tonne_mm3 = request.material.density_kg_m3 * 1e-12
        for element in mesh.elements:
            volume = _tet_volume(mesh, element.nodes)
            for node_id in element.nodes:
                for vector in gravity_vectors:
                    for component in range(3):
                        body_forces[node_id][component] += (
                            density_tonne_mm3 * volume * vector[component] / 4.0
                        )

    lines.extend(
        [
            "*NODE FILE, NSET=NALL",
            "U,RF",
            "*EL FILE, ELSET=EALL",
            "S,E",
            "*NODE PRINT, NSET=BCALL, TOTALS=YES",
            "U,RF",
            "*EL PRINT, ELSET=EALL",
            "S,E",
            "*END STEP",
            "",
        ]
    )
    applied = tuple(sum(value[index] for value in nodal_forces.values()) for index in range(3))
    applied_body = tuple(sum(value[index] for value in body_forces.values()) for index in range(3))
    support_applied = tuple(
        sum(nodal_forces[node_id][index] + body_forces[node_id][index] for node_id in constrained_nodes)
        for index in range(3)
    )
    return DeckBuild(
        text="\n".join(lines),
        selections=tuple(selections),
        applied_force_n=(applied[0], applied[1], applied[2]),
        applied_body_force_n=(applied_body[0], applied_body[1], applied_body[2]),
        support_applied_force_n=(
            support_applied[0],
            support_applied[1],
            support_applied[2],
        ),
        gravity_mm_s2=tuple(gravity_vectors),
    )


def _f(value: float) -> str:
    return format(value, ".12g")


def _node_set(name: str, node_ids: tuple[int, ...]) -> list[str]:
    result = [f"*NSET, NSET={name}"]
    for start in range(0, len(node_ids), 16):
        result.append(",".join(str(item) for item in node_ids[start : start + 16]))
    return result


def _selection_evidence(
    label: str, faces: tuple[BoundaryFace, ...], node_ids: tuple[int, ...]
) -> SelectionEvidence:
    return SelectionEvidence(
        label=label,
        face_count=len(faces),
        node_count=len(node_ids),
        area_mm2=sum(face.area_mm2 for face in faces),
    )


def _tributary_areas(faces: tuple[BoundaryFace, ...]) -> dict[int, float]:
    weights: dict[int, float] = defaultdict(float)
    for face in faces:
        for node_id in face.nodes:
            weights[node_id] += face.area_mm2 / 3.0
    return dict(weights)


def _tet_volume(mesh: TetraMesh, connectivity: tuple[int, int, int, int]) -> float:
    a, b, c, d = (mesh.nodes[node_id] for node_id in connectivity)
    ab = tuple(b[index] - a[index] for index in range(3))
    ac = tuple(c[index] - a[index] for index in range(3))
    ad = tuple(d[index] - a[index] for index in range(3))
    cross = (
        ac[1] * ad[2] - ac[2] * ad[1],
        ac[2] * ad[0] - ac[0] * ad[2],
        ac[0] * ad[1] - ac[1] * ad[0],
    )
    return abs(sum(ab[index] * cross[index] for index in range(3))) / 6.0
