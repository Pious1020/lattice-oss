# lattice-design-intent

A curated, cited design-knowledge layer with qualitative rubrics and deterministic engineering
checks. Rubric text is deliberately short or distilled; the package does not reproduce proprietary
guides wholesale. Local NASA and MIL reference PDFs contain only the pages used by the rules.

```python
from design_intent import build_critic_prompt, evaluate_rules, load_rubric

rubric = load_rubric()  # or load_rubric("rams")
findings = evaluate_rules(
    {
        "process": "FDM",
        "minimum_wall_mm": 1.8,
        "minimum_ligament_mm": 1.6,
        "maximum_unsupported_overhang_deg_from_vertical": 40,
        "minimum_hole_diameter_mm": 2.2,
        "maximum_absolute_hole_diameter_error_mm": 0.15,
        "fastener_clearance_holes": [
            {"id": "m3-a", "size": "M3", "fit": "normal", "diameter_mm": 3.4}
        ],
        "fastener_engagements": [
            {"id": "nut-a", "kind": "nut", "size": "M3", "protrusion_mm": 1.0}
        ],
        "ergonomic_clearances": [
            {"id": "button-a", "kind": "finger_access", "handwear": "bare", "diameter_mm": 32}
        ],
    }
)
prompt = build_critic_prompt({"minimum_wall_mm": 1.8}, rubric)
```

`evaluate_rules()` returns `design_state.ValidationResult` objects. Missing fact families produce
`skip` findings; soft-rule violations produce `warn`; hard-rule violations produce `fail`. ISO 273
diameters and metric thread pitches are imported at evaluation time from
`recipe_library.fixtures.hardware.get_fastener_dimensions()` so this package cannot drift into a
second fastener table.

FDM thresholds are conservative baseline defaults. Printer, material, orientation, layer height,
nozzle, and calibration can justify a validated override; the stored citations explicitly describe
that process dependence. All linear facts are millimetres, and overhang angles are from vertical.
