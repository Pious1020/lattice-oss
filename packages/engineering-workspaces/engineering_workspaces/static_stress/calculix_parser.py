"""Bounded parsing of CalculiX FRD/DAT/STA outputs."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .artifacts import EngineeringBoundaryError


MAX_SOLVER_FILE_BYTES = 64 * 1024 * 1024
MAX_FIELD_RECORDS = 2_000_000
MAX_VISUAL_RECORDS = 50_000
_NUMBER = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?")


class CalculixParseError(EngineeringBoundaryError):
    """CalculiX output is missing, nonconverged, or outside parser bounds."""


@dataclass(frozen=True)
class CalculixResults:
    converged: bool
    max_displacement_mm: float
    max_von_mises_stress_mpa: float
    max_principal_strain: float
    reaction_force_n: tuple[float, float, float]
    displacement_records: int
    stress_records: int
    strain_records: int
    visual_fields: dict[str, Any]

    def summary(self, *, yield_strength_mpa: float | None) -> dict[str, Any]:
        factor_of_safety = None
        if yield_strength_mpa is not None:
            if self.max_von_mises_stress_mpa <= 0.0:
                factor_of_safety = None
            else:
                factor_of_safety = yield_strength_mpa / self.max_von_mises_stress_mpa
        return {
            "converged": self.converged,
            "max_displacement_mm": self.max_displacement_mm,
            "max_von_mises_stress_mpa": self.max_von_mises_stress_mpa,
            "max_principal_strain": self.max_principal_strain,
            "reaction_force_n": list(self.reaction_force_n),
            "factor_of_safety": factor_of_safety,
            "factor_of_safety_basis": (
                None if yield_strength_mpa is None else "yield_strength_over_max_von_mises"
            ),
            "field_record_counts": {
                "displacement": self.displacement_records,
                "stress": self.stress_records,
                "strain": self.strain_records,
            },
        }


def parse_calculix_outputs(frd_path: Path, dat_path: Path, sta_path: Path) -> CalculixResults:
    status = _bounded_text(sta_path, "status")
    lowered = status.casefold()
    failure_tokens = ("not converged", "diverg", "failed", "error", "terminated")
    success_tokens = ("completed successfully", "analysis complete", "converged")
    if any(token in lowered for token in failure_tokens):
        raise CalculixParseError("CalculiX reported a nonconverged analysis")
    if not any(token in lowered for token in success_tokens) and not _completed_status_row(status):
        raise CalculixParseError("CalculiX status does not prove convergence")
    fields = _parse_frd(_bounded_text(frd_path, "FRD"))
    reactions = _parse_reactions(_bounded_text(dat_path, "DAT"))
    displacements = fields["displacement"]
    stresses = fields["stress"]
    strains = fields["strain"]
    if not displacements or not stresses or not strains or not reactions:
        raise CalculixParseError("CalculiX output lacks a required result field")

    max_displacement = max(_norm3(record[1]) for record in displacements)
    max_stress = max(_von_mises(record[1]) for record in stresses)
    max_strain = max(max(abs(item) for item in _principal_values(record[1])) for record in strains)
    reaction = tuple(sum(record[1][index] for record in reactions) for index in range(3))
    visual = {
        "units": {"position": "mm", "displacement": "mm", "stress": "MPa", "strain": "1"},
        "sampled": any(len(records) > MAX_VISUAL_RECORDS for records in fields.values()),
        "displacement": _sample_field(displacements),
        "von_mises_stress": [
            [record_id, _von_mises(values)]
            for record_id, values in _sample_records(stresses)
        ],
        "max_abs_principal_strain": [
            [record_id, max(abs(item) for item in _principal_values(values))]
            for record_id, values in _sample_records(strains)
        ],
    }
    return CalculixResults(
        converged=True,
        max_displacement_mm=max_displacement,
        max_von_mises_stress_mpa=max_stress,
        max_principal_strain=max_strain,
        reaction_force_n=(reaction[0], reaction[1], reaction[2]),
        displacement_records=len(displacements),
        stress_records=len(stresses),
        strain_records=len(strains),
        visual_fields=visual,
    )


def _bounded_text(path: Path, label: str) -> str:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise CalculixParseError(f"CalculiX {label} output is missing") from exc
    if size <= 0 or size > MAX_SOLVER_FILE_BYTES:
        raise CalculixParseError(f"CalculiX {label} output violates its byte bound")
    try:
        return path.read_text(encoding="ascii")
    except (OSError, UnicodeDecodeError) as exc:
        raise CalculixParseError(f"CalculiX {label} output is not bounded ASCII") from exc


def _completed_status_row(status: str) -> bool:
    """Accept a standard .sta final increment only when normalized step time reached 1."""

    if "summary of job information" not in status.casefold():
        return False
    records = []
    for line in status.splitlines():
        fields = _NUMBER.findall(line)
        if len(fields) < 5 or not line.lstrip()[:1].isdigit():
            continue
        try:
            values = [float(item.replace("D", "E").replace("d", "e")) for item in fields]
        except ValueError:
            continue
        records.append(values)
    return bool(records and records[-1][-1] >= 1.0 - 1e-9)


def _parse_frd(text: str) -> dict[str, list[tuple[int, tuple[float, ...]]]]:
    sections: dict[str, list[tuple[int, tuple[float, ...]]]] = {
        "displacement": [],
        "stress": [],
        "strain": [],
    }
    current: str | None = None
    widths = {"displacement": 3, "stress": 6, "strain": 6}
    for line in text.splitlines():
        upper = line.upper()
        if line.lstrip().startswith("-4"):
            if "DISP" in upper:
                current = "displacement"
            elif "STRESS" in upper:
                current = "stress"
            elif "TOSTRAIN" in upper or re.search(r"\bSTRAIN\b", upper):
                current = "strain"
            else:
                current = None
            if current is not None:
                # CalculiX can emit one block per increment. Only the final block
                # represents the completed static step.
                sections[current] = []
            continue
        if line.lstrip().startswith("-3"):
            current = None
            continue
        if current is None or not line.lstrip().startswith("-1"):
            continue
        values = _numbers_after_record_code(line)
        expected = widths[current]
        if len(values) < expected + 1:
            raise CalculixParseError(f"FRD {current} record is incomplete")
        record_id = int(values[0])
        components = tuple(values[1 : expected + 1])
        if record_id <= 0 or any(not math.isfinite(item) for item in components):
            raise CalculixParseError(f"FRD {current} record is invalid")
        sections[current].append((record_id, components))
        if sum(len(records) for records in sections.values()) > MAX_FIELD_RECORDS:
            raise CalculixParseError("FRD field record count exceeds its bound")
    return sections


def _numbers_after_record_code(line: str) -> list[float]:
    stripped = line.lstrip()
    if not stripped.startswith("-1"):
        return []
    payload = stripped[2:]
    try:
        return [float(item.replace("D", "E").replace("d", "e")) for item in _NUMBER.findall(payload)]
    except ValueError as exc:
        raise CalculixParseError("solver record contains an invalid number") from exc


def _parse_reactions(text: str) -> list[tuple[int, tuple[float, float, float]]]:
    result: list[tuple[int, tuple[float, float, float]]] = []
    active = False
    for line in text.splitlines():
        lowered = line.casefold()
        if "reaction forces" in lowered or ("forces (fx,fy,fz)" in lowered and "set" in lowered):
            # Keep only the final increment's print block.
            result = []
            active = True
            continue
        if not active:
            continue
        fields = line.split()
        if not fields:
            continue
        if len(fields) < 4:
            if result:
                active = False
            continue
        try:
            node_id = int(fields[0])
            values = tuple(float(item.replace("D", "E")) for item in fields[1:4])
        except ValueError:
            if result:
                active = False
            continue
        if node_id <= 0 or any(not math.isfinite(item) for item in values):
            raise CalculixParseError("DAT reaction record is invalid")
        result.append((node_id, (values[0], values[1], values[2])))
        if len(result) > MAX_FIELD_RECORDS:
            raise CalculixParseError("DAT reaction count exceeds its bound")
    return result


def _norm3(values: tuple[float, ...]) -> float:
    return math.sqrt(sum(item * item for item in values[:3]))


def _von_mises(values: tuple[float, ...]) -> float:
    xx, yy, zz, xy, yz, zx = values
    return math.sqrt(
        0.5 * ((xx - yy) ** 2 + (yy - zz) ** 2 + (zz - xx) ** 2)
        + 3.0 * (xy * xy + yz * yz + zx * zx)
    )


def _principal_values(values: tuple[float, ...]) -> tuple[float, float, float]:
    xx, yy, zz, xy, yz, zx = values
    mean = (xx + yy + zz) / 3.0
    a00, a11, a22 = xx - mean, yy - mean, zz - mean
    p2 = (a00 * a00 + a11 * a11 + a22 * a22 + 2.0 * (xy * xy + yz * yz + zx * zx)) / 6.0
    if p2 <= 1e-30:
        return mean, mean, mean
    p = math.sqrt(p2)
    b00, b11, b22 = a00 / p, a11 / p, a22 / p
    b01, b12, b02 = xy / p, yz / p, zx / p
    determinant = (
        b00 * b11 * b22
        + 2.0 * b01 * b12 * b02
        - b00 * b12 * b12
        - b11 * b02 * b02
        - b22 * b01 * b01
    )
    angle = math.acos(max(-1.0, min(1.0, determinant / 2.0))) / 3.0
    first = mean + 2.0 * p * math.cos(angle)
    third = mean + 2.0 * p * math.cos(angle + 2.0 * math.pi / 3.0)
    second = 3.0 * mean - first - third
    return first, second, third


def _sample_records(
    records: list[tuple[int, tuple[float, ...]]],
) -> list[tuple[int, tuple[float, ...]]]:
    if len(records) <= MAX_VISUAL_RECORDS:
        return records
    stride = math.ceil(len(records) / MAX_VISUAL_RECORDS)
    return records[::stride]


def _sample_field(records: list[tuple[int, tuple[float, ...]]]) -> list[list[Any]]:
    return [[record_id, list(values)] for record_id, values in _sample_records(records)]
