# Lattice recipe library (safe internal slice)

This package stores bounded, immutable CadQuery recipe hypotheses and provides
an inert AST adaptation API. It does not download datasets or execute recipes.

`recipe_library.adapt_recipe` accepts only source already admitted by
`cad_runner`'s `untrusted_recipe` policy. It substitutes restricted literal and
hardware-resolved values inside the recipe's single `build(params)` body, can
append policy-approved rotation and translation operations to returned geometry,
then parses and policy-checks the generated source again. It never imports or
executes the recipe. Error-wrapper injection, recipe-controlled filesystem
exports, and 3D mirror injection are rejected because those constructs are not
admitted by the current untrusted policy.

Retrieval defaults off. Admission always applies `cad_runner`'s
`untrusted_recipe` source policy to the immutable original and, when adaptation
is used, callers pass `adapted_source` to `RecipeAdmissionGate.evaluate` for a
second gate on the exact generated program. Admission additionally requires an
approved license, approved redistribution, explicit enablement,
strong-untrusted containment, and a source-bound split build/import/measure
verifier attestation. The current CAD runner advertises no such strong-untrusted
backend, so the real host gate remains closed.

The learning write accepts only exact canonical inputs, the exact immutable
script, frozen STEP bytes, measured facts, geometry-required PASS evidence, and
a generation manifest binding those artifacts to current license and
provenance records. Hand-authored fixtures remain quarantined.
