# Run reproducibility contract

`POST /runs` content-addresses every brief request with
`lattice.run-reproducibility/1`. This identity is not a hash of the prompt alone.
It includes:

- the NFKC-normalized, whitespace-collapsed prompt;
- canonical structured parameters, input-artifact hashes and provenance, and
  reference-geometry bindings;
- provider, model ID/version, and client implementation;
- system-prompt and tool-schema hashes;
- sampling parameters and retry policy;
- the declared deployment revision plus a hash manifest of output-affecting
  source files; and
- the CadQuery and OpenCascade package versions.

The first request receives a new run ID. A concurrent request with the exact
identity reuses the in-flight run. Once a successful run has sealed its plan,
source bindings, immutable state generation, raw artifact hashes, and semantic
geometry digest, a later request in the same access scope returns that sealed
run without executing the planner or contacting a model provider. Failed,
unsealed, missing, or artifact-tampered runs are never replayed.

Changing any identity input creates a fresh run. This includes changing the
prompt's semantic text, structured parameters, model/provider/version, prompt
or tool contract, sampling policy, code revision, or CAD kernel version.
`Idempotency-Key` remains a transport-level retry mechanism and is not a
substitute for this product identity. Its request fingerprint is bound to the
product identity, so reusing a transport key after a model, code, kernel, or
input change conflicts instead of silently returning stale output.

## Geometry digest

Original STEP bytes and their raw SHA-256 bindings are retained. OpenCascade's
wall-clock timestamp in the ISO-10303-21 `FILE_NAME` header is replaced only in
the separate reproducibility digest. All other STEP header fields and all DATA
geometry remain strict. STL, GLB, and DXF geometry remain byte-strict.

The raw artifact manifest seals custody and file integrity. The separately
published `reproducibility_output_sha256` is the semantic geometry claim and is
computed only from geometry-artifact reproducibility hashes, not package,
report, or export-container metadata.

## Limits

The contract guarantees replay only for the exact identity, within the same
access scope, after successful seal revalidation. It does **not** guarantee
fresh cross-machine regeneration, cross-OpenCascade-version regeneration, or
byte-identical STEP export metadata. A deployment must use immutable source
files for the lifetime of the API process; the loaded source revision is cached
at first use and included in the identity.
