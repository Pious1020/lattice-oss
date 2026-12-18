# Golden Facts Fixtures

This directory contains golden fixtures for testing the CAD validator checks suite without launching a CAD kernel.

Each fixture is a JSON file containing:
- `facts`: `cad-runner` geometry facts shape.
- `spec`: `PartSpec` JSON dump.
- `interfaces`: Dictionary of `{id: Interface dump}`.
- `expect_hard_fail_checks`: List of check names (e.g. `chk-interfaces-realized`, `chk-wall-thickness`) that are expected to fail.

## Fixture Files
- `pass_plate.json`: A standard, correctly constructed 50x50x4 FDM plate that passes all per_part checks.
- `fail_obstructed_hole.json`: An FDM plate where one of the hole probes is obstructed/blocked.
- `fail_thin_wall.json`: An FDM plate that violates the wall thickness requirement.
- `fail_offset_hole.json`: A plate where a hole is located too close to the plate edges, violating the edge distance rule.
- `fail_no_solid.json`: A part where CAD execution failed or solid count is 0.
- `pass_enclosure.json`: A standard enclosure design that passes all per_part checks.
