# Geometry Evidence v1

`geometry_evidence` is Lattice's dependency-light boundary for immutable,
hash-bound engineering measurements. It separates what was designed from what
was actually observed and rejects records that would turn missing, declared,
errored, under-covered, or uncertainty-unknown data into a pass.

## Public contract

The stable exports live in `geometry_evidence.__init__`:

- `MeasurementEvidence` and its frozen supporting schemas;
- `canonical_json_bytes(...)`, `digest_sha256(...)`,
  `evidence_from_dict(...)`, and `evidence_from_json(...)`;
- `to_goal2_evidence_reference(...)`,
  `to_goal2_measured_evidence_record(...)`, and
  `to_goal2_validation_record(...)` for Goal 2's concrete entities, plus
  `to_engineering_state_record(...)` / `to_goal2_record(...)` for a compact
  state-boundary record;
- `to_legacy_validation_record(...)` for existing validator-shaped consumers;
- `import_external_inspection(...)` for print, CMM, load-test, and supplier
  evidence.

The canonical schema version is `geometry-evidence/v1`. Canonical JSON uses
sorted object keys, UTF-8, finite JSON numbers, and no insignificant whitespace.
The evidence digest is SHA-256 over those exact bytes. Unknown schema versions,
unknown fields during decoding, duplicate JSON keys, non-finite values, and
mutable/unrepresentable values are rejected.

## Truth rules

An evaluated result (`pass` or `fail`) requires all of the following:

1. exact artifact identity and SHA-256;
2. generation and entity identity;
3. an applicable expected condition and a measured or measurement-derived
   observation with matching units;
4. proof-capable provenance;
5. adequate coverage; and
6. known uncertainty.

Built-in numeric conditions are checked conservatively using the full declared
uncertainty bound. A declared parameter can be retained only as
`not_evaluated`; it cannot satisfy a measured check. Missing observations and
measurement errors likewise cannot pass.

External physical evidence is imported only when the supplied nonempty report
bytes match the report artifact's SHA-256 (and byte size, when declared), the
inspection identifies a physical specimen or lot, and it names the exact
inspected design-artifact hash. A missing inspection payload is normal and
becomes `not_evaluated`. A present but malformed payload raises an error rather
than being disguised as absence. Import validation proves schema, byte binding,
and provenance continuity; it does not independently certify the lab's claim.

## Workspace integration

This directory has package-local project metadata and participates in the root
workspace. Run its standalone gate with:

```sh
uv run pytest -q packages/geometry-evidence
```

Package tests add this source root to `sys.path`, ensuring they do not silently
depend on an older installed copy. Goal 2 can declare
`lattice-geometry-evidence` as a workspace dependency and consume the stable
`geometry_evidence` import without depending on CAD-kernel internals.
