"""Compressed prompt construction for CAD generation/repair (token-efficiency rules).

The CAD Generation Agent receives ONE part's contract — never the project. The
compressor turns a PartSpec + its interfaces into a minimal deterministic text
block; templates wrap it with the invariant coding contract. Repair prompts
carry only the failing checks with measured numbers.
"""

from __future__ import annotations

from design_state import Interface, PartSpec, ValidationResult

CONTRACT = """\
Write a Python CadQuery script for ONE part. Rules:
- define exactly: def build(params): returning a cq.Workplane with a single solid
- units mm; part modeled in its LOCAL frame (origin/orientation per interface specs below)
- every dimension that appears in PARAMS or INTERFACES must come from params/spec — no magic numbers
- realize EVERY interface exactly at its stated coordinates; holes at pattern positions with stated diameters
- no imports besides cadquery; no file I/O, no network, no prints
- geometry must stay inside the ENVELOPE box
Output ONLY the Python code, no prose."""


def compress_spec(spec: PartSpec, interfaces: dict[str, Interface]) -> str:
    lines = [f"PART: {spec.component} — {spec.description}",
             f"PROCESS: {spec.process}  MATERIAL: {spec.material or 'any'}"]
    if spec.envelope_bbox_mm:
        e = spec.envelope_bbox_mm
        lines.append(f"ENVELOPE: min{tuple(e.min)} max{tuple(e.max)}")
    lines.append("PARAMS: " + ", ".join(f"{k}={v:g}" for k, v in sorted(spec.parameters.items())))
    lines.append("INTERFACES (must realize exactly):")
    for ifc_id in spec.must_satisfy_interfaces:
        ifc = interfaces[ifc_id]
        s = ifc.spec
        keep = {k: s[k] for k in ("pattern", "nx", "ny", "n", "dx_mm", "dy_mm", "pitch_mm",
                                  "hole_dia_mm", "depth_mm", "origin_in_frame", "normal")
                if k in s}
        lines.append(f"- {ifc_id} [{ifc.kind}]: {keep}")
    return "\n".join(lines)


def cad_generation_prompt(spec: PartSpec, interfaces: dict[str, Interface]) -> str:
    return f"{CONTRACT}\n\n{compress_spec(spec, interfaces)}"


def cad_repair_prompt(spec: PartSpec, interfaces: dict[str, Interface],
                      code: str, failures: list[ValidationResult]) -> str:
    """Only failing checks, with measured values and suggested fixes — never full state."""
    fail_lines = []
    for f in failures:
        line = f"- {f.check} FAIL: {f.message}"
        if f.measured:
            line += f"  measured={f.measured}"
        if f.suggested_fix:
            line += f"  fix_hint: {f.suggested_fix}"
        fail_lines.append(line)
    return (
        f"{CONTRACT}\n\n{compress_spec(spec, interfaces)}\n\n"
        f"The previous script FAILED validation:\n" + "\n".join(fail_lines) +
        "\n\nPrevious script:\n```python\n" + code + "\n```\n"
        "Fix ONLY what the failing checks require. Change the code, not the contract. "
        "Output ONLY the corrected Python code."
    )
