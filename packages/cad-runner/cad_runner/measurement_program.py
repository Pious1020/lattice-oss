"""Execute a model-authored measurement against a verified STEP artifact.

WHY THIS EXISTS
A fixed measurement catalogue cannot cover engineering. Gear pitch diameter, port
cross-sectional area, valve seat angle, spline fit -- there is no finite list. But a
model cannot be allowed to ASSERT that a part is correct either, because it cannot
measure anything; it would be grading its own homework.

So the model writes the MEASUREMENT and the kernel takes it. The program returns a
NUMBER, never a verdict. Whether that number satisfies a requirement is decided
outside, by the host, against a value stated before the artifact existed.

THE INFORMATION BARRIER IS THE WHOLE DESIGN
This module is handed the solids and the program. It is NOT handed the requirement,
the expected value, or the tolerance -- and it has no way to obtain them. A program
that does not know which answer would please cannot return that answer. Strip the
barrier and the mechanism becomes worthless, because a program could simply return
whatever number the requirement wanted. Anything added to the config here must be
checked against that: does it tell the program what the "right" answer is?

WHAT THIS IS NOT
The namespace restriction below is for a clear API, NOT for security. Model-authored
code is untrusted, and the trust boundary is the containment this module runs inside
-- the same boundary that already executes model-authored CadQuery to build parts.
Nothing here should be read as sandboxing.
"""

from __future__ import annotations

import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

MAX_PROGRAM_BYTES = 20_000
MEASUREMENT_PROTOCOL_VERSION = "lattice.measurement-program/v1"
# The callable a program must define. Fixed so the host never has to guess an entry
# point, and so a program cannot smuggle work in at import time and call it a
# measurement.
ENTRY_POINT = "measure"


class MeasurementProgramError(RuntimeError):
    """The program could not be admitted, executed, or believed."""


def _load_config(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise MeasurementProgramError("measurement config must be an object")
    required = {"program", "program_sha256", "step_path", "step_sha256"}
    if not required <= set(payload):
        raise MeasurementProgramError("measurement config is missing required fields")
    # A config carrying an expected value would defeat the information barrier this
    # module exists to maintain, so it is refused rather than ignored.
    forbidden = {
        "expected",
        "expected_value",
        "requirement",
        "requirement_id",
        "target",
        "tolerance",
        "tolerance_mm",
        "value",
    }
    present = forbidden & set(payload)
    if present:
        raise MeasurementProgramError(
            "measurement config carries the answer the program is meant to measure: "
            f"{sorted(present)}"
        )
    return payload


def _admit_program(source: str, expected_sha256: str) -> str:
    if not isinstance(source, str) or not source.strip():
        raise MeasurementProgramError("measurement program must be non-empty text")
    encoded = source.encode("utf-8")
    if len(encoded) > MAX_PROGRAM_BYTES:
        raise MeasurementProgramError(
            f"measurement program exceeds the {MAX_PROGRAM_BYTES}-byte limit"
        )
    actual = hashlib.sha256(encoded).hexdigest()
    if actual != expected_sha256:
        raise MeasurementProgramError(
            "measurement program does not match its declared hash"
        )
    return actual


def _load_solids(step_path: Path, expected_sha256: str) -> list[Any]:
    data = step_path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha256:
        raise MeasurementProgramError("STEP artifact does not match its declared hash")
    import cadquery as cq

    shape = cq.importers.importStep(str(step_path))
    solids = shape.val().Solids() if hasattr(shape, "val") else shape.Solids()
    if not solids:
        raise MeasurementProgramError("STEP artifact contains no solid bodies")
    return list(solids)


def run_program(source: str, solids: list[Any]) -> float:
    """Execute the program and return the single number it measured.

    The program is given the solids and nothing else. It must define `measure` and
    return one finite real number.
    """

    import cadquery as cq

    namespace: dict[str, Any] = {
        "__builtins__": __builtins__,
        "cq": cq,
        "cadquery": cq,
        "math": math,
    }
    try:
        exec(compile(source, "<measurement-program>", "exec"), namespace)
    except Exception as exc:  # noqa: BLE001 - any authoring error is a failed program
        raise MeasurementProgramError(
            f"measurement program failed to load: {type(exc).__name__}: {exc}"
        ) from exc
    entry = namespace.get(ENTRY_POINT)
    if not callable(entry):
        raise MeasurementProgramError(
            f"measurement program must define a callable {ENTRY_POINT}(solids)"
        )
    try:
        result = entry(solids)
    except Exception as exc:  # noqa: BLE001
        raise MeasurementProgramError(
            f"measurement program raised: {type(exc).__name__}: {exc}"
        ) from exc
    # bool is an int in Python. A flag is not a measurement, and admitting one would
    # let `True` satisfy a requirement for the value 1.
    if isinstance(result, bool) or not isinstance(result, (int, float)):
        raise MeasurementProgramError(
            f"measurement program returned {type(result).__name__}, not a number"
        )
    value = float(result)
    if not math.isfinite(value):
        raise MeasurementProgramError("measurement program returned a non-finite value")
    return value


def _measure(payload: dict[str, Any]) -> dict[str, Any]:
    program_sha256 = _admit_program(payload["program"], payload["program_sha256"])
    solids = _load_solids(Path(payload["step_path"]), payload["step_sha256"])
    value = run_program(payload["program"], solids)
    return {
        "kind": "model_authored_measurement",
        "protocol_version": MEASUREMENT_PROTOCOL_VERSION,
        "program_sha256": program_sha256,
        "step_sha256": payload["step_sha256"],
        "solid_count": len(solids),
        "value": value,
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: python -m cad_runner.measurement_program CONFIG.json")
    try:
        facts = _measure(_load_config(Path(sys.argv[1])))
        print(json.dumps({"status": "ok", "facts": facts}, allow_nan=False))
    except Exception as exc:  # noqa: BLE001 - the protocol reports, never crashes
        print(
            json.dumps(
                {
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:2_000],
                }
            )
        )
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
