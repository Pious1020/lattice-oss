# Generated engineering workspace samples

These three samples are compact, provider-free inputs for
`GeneratedEngineeringWorkspace`. They describe compositional engineering systems,
not named-product generators, and contain only inspectable UTF-8 JSON and Markdown.

Each `sample.json` contains:

- strict workspace identity, DesignGraph-like intent, toolchain, prompts, and model route;
- deterministic source candidates and evidence records;
- canonical JSON artifact records whose SHA-256 hashes are bound into the workspace;
- optional checkpoints and project-scoped plugin registrations; and
- exact expected workspace, source, artifact, checkpoint, and export hashes.

`packages/engineering-workspaces/tests/test_sample_workspaces.py` materializes every
definition twice into fresh roots, reopens and verifies both workspaces, and checks the
committed hashes exactly. Generated source is persisted and parsed for inspection; the
sample test never executes it outside containment.

The samples are:

- `multi-body-calculations`: multiple independently regenerable bodies and pure calculation
  modules.
- `hierarchy-and-verification`: hierarchical assembly intent, interfaces, import provenance,
  manufacturing rules, and dimensional, visual, and interference evidence.
- `plugin-repair-and-resume`: a retained policy-rejected plugin candidate, one-file repair,
  project-scoped registration, checkpoint restore, and deterministic export.
