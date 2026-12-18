# Decision: external recipe ingestion remains blocked

- Date: 2026-07-12
- Status: blocked / no external-license conclusion
- Scope: the internal `packages/recipe-library` safety and storage slice

## Verified current facts

The current CAD source filter has a dedicated `untrusted_recipe` AST policy.
It is explicitly a narrow admission filter, not a security boundary. The
public `run_part_script(..., trust_mode="untrusted_recipe")` path returns a
containment failure before execution because a recipe must not build and
measure its own proof in one interpreter.

Every currently detected containment backend reports
`strong_untrusted=False`. The implemented macOS profile has broad dependency
reads, and the Linux seccomp path does not provide a complete untrusted
filesystem boundary. There is no proven split untrusted-build, frozen-export,
independent-import, measured-validation verifier in this repository today.

## Decision

Land only a local, feature-off recipe schema, deterministic store, structured
retrieval, quarantine/admission gate, measured-proof persistence, and
hand-authored fixtures. Do not execute recipes and do not add download,
external ingestion, redistribution, pipeline, router, or dataset tooling.

External dataset license, redistribution, and commercial-use terms have not
been verified here. This record makes no claim that Text-to-CadQuery, DeepCAD,
ABC, Fusion 360 Gallery, or any other corpus can be downloaded, ingested, or
redistributed by Lattice.

## Unblock conditions

External work remains blocked until all of the following have concrete,
reviewed evidence:

1. Dataset-specific license approval and an explicit redistribution decision.
2. Strong-untrusted host containment for the foreign build process.
3. A proven process split where the build process can emit only a hash-frozen
   geometry artifact and cannot participate in import, measurement, facts, or
   validation.
4. An independent import/measure verifier that cannot import recipe source and
   binds PASS evidence to exact inputs, script, geometry, facts, generation,
   license, and provenance.
5. Explicit feature enablement after those controls are present.

Until then, quarantine is the only honest default.
