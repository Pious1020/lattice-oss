"""Component library."""

import csv
import json
import math
from io import StringIO
from pathlib import Path
from typing import Any

from .models import Component, GeometryRef, Interface

_DATA_DIR = Path(__file__).parent / "library_data"


def list_components() -> list[str]:
    """Return keys of all components in the library."""
    if not _DATA_DIR.exists():
        return []
    return [p.stem for p in _DATA_DIR.glob("*.json")]


def load_component(key: str) -> dict[str, Any]:
    """Load a component's JSON definition."""
    path = _DATA_DIR / f"{key}.json"
    if not path.exists():
        raise KeyError(f"Component not found in library: {key}")
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def instantiate(key: str, component_id: str, frame_id: str) -> tuple[Component, list[Interface]]:
    """Instantiate a library component into a Component and its Interfaces."""
    data = load_component(key)

    comp = Component(
        id=component_id,
        name=data["name"],
        kind=data["kind"],
        frame=frame_id,
        source={"library": "lattice-std", "key": key},
    )

    if data.get("datasheet_url"):
        comp.source["datasheet_url"] = data["datasheet_url"]

    if "bbox_mm" in data and data["bbox_mm"]:
        comp.geometry = GeometryRef(kind="none", bbox_mm=tuple(data["bbox_mm"]))

    if "mass_g" in data and data["mass_g"] is not None:
        comp.mass_g = float(data["mass_g"])

    interfaces = []
    ifc_ids = []

    cmp_suffix = component_id[4:]

    for ifc_data in data.get("interfaces", []):
        ifc_name = ifc_data["name"]
        ifc_id = f"ifc-{cmp_suffix}-{ifc_name}"
        ifc_ids.append(ifc_id)

        interfaces.append(
            Interface(
                id=ifc_id,
                component=component_id,
                kind=ifc_data["kind"],
                frame=frame_id,
                spec=ifc_data.get("spec", {}),
                mates_with_kinds=ifc_data.get("mates_with_kinds", []),
                stable_key=f"{key}/{ifc_name}",
            )
        )

    comp.interfaces = ifc_ids
    return comp, interfaces


def parse_mounting_hole_csv(csv_text: str) -> dict[str, Any]:
    """Parse an ``x_mm,y_mm`` CSV into the engine's explicit-points pattern.

    Headers are optional, but every non-header row must contain exactly two
    numeric coordinates.  The result feeds ``assembly_graph.expand_pattern``
    directly, rather than inventing a second incompatible pattern convention.
    """
    points: list[list[float]] = []
    for row_number, row in enumerate(csv.reader(StringIO(csv_text)), start=1):
        cells = [cell.strip() for cell in row]
        if not any(cells):
            continue
        if len(cells) != 2:
            raise ValueError(f"row {row_number}: expected exactly x_mm,y_mm")
        try:
            x = float(cells[0])
            y = float(cells[1])
        except ValueError as exc:
            if not points and {cell.lower() for cell in cells} == {"x_mm", "y_mm"}:
                continue
            raise ValueError(f"row {row_number}: coordinates must be numeric") from exc
        if any(
            math.isclose(x, existing_x, abs_tol=1e-9)
            and math.isclose(y, existing_y, abs_tol=1e-9)
            for existing_x, existing_y in points
        ):
            raise ValueError(f"row {row_number}: duplicate coordinate {cells[0]},{cells[1]}")
        points.append([x, y])
    if not points:
        raise ValueError("CSV contains no mounting-hole coordinates")
    return {"pattern": "points", "points": points}


def resolution_record(key: str, component_id: str, frame_id: str) -> dict[str, Any]:
    """Return a minimal, serializable record for a component resolution."""
    comp, interfaces = instantiate(key, component_id, frame_id)
    return {
        "component": {
            "id": comp.id,
            "name": comp.name,
            "kind": comp.kind,
            "frame": comp.frame,
            "source": comp.source,
        },
        "interfaces": [
            {
                "id": ifc.id,
                "component": ifc.component,
                "kind": ifc.kind,
                "frame": ifc.frame,
                "stable_key": ifc.stable_key,
            }
            for ifc in interfaces
        ],
    }
