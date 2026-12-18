# Design planner

`design_planner` turns a free-text product brief and optional dimensions/input
artifacts into either a validated `DesignPlan` or an actionable `RefusalReport`.
The plan embeds canonical `design_state` entities and exact
`generation_loop.PartBrief` values; it does not define a second CAD-generation
brief format. `DesignPlan.state_entities()` is checked with the canonical
design-state integrity checker before a plan is returned.

```python
from design_planner import DesignPlanner

result = DesignPlanner().plan(
    "wall-mounted headphone stand",
    dimensions_mm={"headband_width": 45.0},
)

if hasattr(result, "executable_part_briefs"):
    briefs = result.executable_part_briefs(output_root="runs/")
```

Without an injected model, `DesignPlanner` uses the model router's
`layout_proposal` route (GLM when `ZAI_API_KEY` is configured). Tests inject
canned models and never require network access.
