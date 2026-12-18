# Capability planning and DFM/DFA analysis

## Universal capability planner

The advanced planner is additive to the existing planner. It does not classify a
brief into a small recipe-family list. A structured response instead describes:

- arbitrary components and features;
- parametric, freeform, hybrid, or reference-only modeling choices;
- tool nodes restricted to IDs 22 through 36;
- validated arguments and declared acyclic dependencies;
- attachment-preserving reference geometry;
- expected evidence and the registry's exact capability tier;
- focused clarification needs for interfaces, dimensions, materials, process,
  motion, loads, and tolerances.

All response models forbid extra fields. Tool arguments are validated against a
tool-specific Pydantic model, graph references and attachment bindings are
checked, and tool-node strings in arguments must be declared as dependencies.
Unknown IDs, dishonest tiers, invalid arguments, cycles, or fabricated attachment
bindings cause a validation retry and then fail closed. A refusal is valid only
when an operation is genuinely unavailable, not when the brief merely lacks
engineering facts. Tests use deterministic fake models; the implementation and
test gate make no live model calls.

## DFM/DFA source and policy

The analysis is grounded in the owner-supplied 15-page handout *Design For
Manufacturing/Assembly (DFM, DFA, DFMA)*. In particular, theoretical minimum
part count uses only the three Boothroyd-style separation questions documented
there:

1. Must the part move relative to the others?
2. Must it use a fundamentally different material?
3. Must it remain separate for assembly, service, or disassembly?

Quantities are included in actual and required-instance counts. Parts that fail
all three separation tests are reported together as a combination opportunity.
If any answer is absent, the minimum is `not_evaluated`; the analyzer does not
silently interpret missing data as `false`.

The same handout informed findings for variety reduction, fastener elimination
or capture, adjustments, self-location, lead-ins, access and visibility,
gravity/one-axis assembly, mistake proofing, handling and worker safety,
symmetry, connectors, and service/disassembly. Every pass or warning requires
complete explicit evidence for the applicable parts. Stable IDs do not stand in
for part-type evidence, and partial fastener or adjustment facts do not produce
a pass.

## Suitability and non-claims

Manual suitability uses evidenced access/visibility and worker safety. Robotic
suitability uses gripper, fixture, one-axis, and mistake-proofing evidence.
High-speed suitability additionally records production volume, but is explicitly
heuristic: the volume examples in the supplied notes are not universal cutoffs.

The analyzer never invents handling or insertion time, labor rate or cost,
supplier capability, or assembly efficiency. Missing physical or process facts
produce `not_evaluated`. When `packages/dfma` is importable, its public evaluator
is consumed as upstream evidence in addition to these assembly findings; an
optional-adapter failure cannot erase or weaken the local deterministic results.
