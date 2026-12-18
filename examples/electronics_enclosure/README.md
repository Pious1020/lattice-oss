# Electronics enclosure

A deterministic, two-part PETG/FDM enclosure for a generic 60 × 40 mm PCB. It produces
an open-top base, four PCB heat-set-insert standoffs, four independent lid heat-set-insert
bosses, and a removable screw-down lid. The generated CAD, STEP/STL exports, BOM,
validation report, replayable state, and package archive are written below `runs/run-001/`.

Run it with:

```bash
uv run python examples/electronics_enclosure/run.py
uv run python examples/electronics_enclosure/run.py --break
```

The fault-injected run deliberately removes the lid holes. Lattice records the failed
attempt, rebuilds from the canonical design state, validates the repaired part, and packages
the resulting assembly.

This example does not yet model a USB-C cutout, ventilation, a component-height envelope,
or snap fits; those belong to the north-star enclosure path rather than this generic fixture.
