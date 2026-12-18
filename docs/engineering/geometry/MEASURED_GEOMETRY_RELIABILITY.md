# Measured geometry reliability contract

This document defines the Goal 5 boundary between design intent and mechanical
proof. A declared parameter says what was requested. It is not evidence that
the exported body contains that geometry. Mechanical pass claims require
measurements bound to the exact exported artifact bytes.

## Canonical evidence

`packages/geometry-evidence` owns the dependency-light, immutable
`geometry-evidence/v1` schema. A record includes:

- artifact ID, kind, byte size, and full SHA-256;
- generation, run, state version, and entity identity;
- measurement method, method version, and deterministic/exact/sampled kind;
- expected condition and independently observed value;
- units, tolerance, coverage, and uncertainty;
- topology references and applicability;
- `pass`, `fail`, `not_evaluated`, or `error`; and
- source/provenance identity, including external report identity when relevant.

Canonical JSON rejects duplicate keys, non-finite values, unknown fields and
versions, and mutable or unrepresentable values. The evidence digest is the
SHA-256 of the canonical JSON bytes. Frozen dataclasses and frozen JSON
containers prevent a caller from changing a validated record in place.

An applicable pass requires measured or measurement-derived observation,
proof-capable provenance, adequate coverage, known uncertainty, matching
units, and a satisfied condition after tolerance and uncertainty are applied.
Declared parameters, missing observations, failed measurement, unknown
uncertainty, or inadequate coverage cannot pass.

The stable Goal 2 adapters are:

- `to_goal2_evidence_reference`;
- `to_goal2_measured_evidence_record`;
- `to_goal2_validation_record`;
- `to_goal2_record`; and
- `to_legacy_validation_record` for compatibility-only validator consumers.

The legacy adapter preserves `not_evaluated` and converts measurement errors to
`execution_error`; it does not collapse either state into pass.

## Artifact intake, units, and bounds

The internal length unit is millimetres. Intake requires an explicit source
unit, converts inch values once using 25.4 mm/in, retains the original value and
conversion metadata, and rejects unitless, unsupported, non-finite, negative,
or already-normalized values. Tolerances are normalized through the same
boundary and cannot be converted twice.

STEP intake opens a bounded regular file without following a final symlink,
hashes and freezes its bytes in a private directory, imports the frozen copy,
and checks both the frozen and original identities after measurement. A changed
or unhashable source returns an error, never partial success.

OpenCascade measures both axis-aligned and oriented bounds. AABB records retain
canonical X/Y/Z dimensions. OBB records retain center, sorted principal sizes,
axes, method version, and uncertainty. Requirement comparison uses the bound
kind the requirement actually declares; merely having an OBB does not invent an
orientation requirement.

Aggregate bounds, volume, and center of mass cover every relevant solid in a
nested STEP compound. The first solid has no special authority.

## Bores, holes, and topology

Every accessible internal cylindrical BREP surface is inventoried with:

- radius and diameter;
- canonical axis and center;
- axial length/depth;
- through, blind, or closed end classification;
- circumferential-coverage state;
- stable solid ID and face references; and
- exact artifact SHA-256.

This intentionally separates `cylindrical_surfaces` from `holes`. A bore
interrupted by a clamp slit, keyway, cross-port, or modeled thread remains a
measured open cylindrical profile, but it is not promoted to a conventional
closed-profile hole. Complete holes additionally support coaxial segment
coalescing, distinct one-to-one probe assignment, countersink/counterbore
classification, expected placement, and pattern cardinality.

The classification is based on re-imported STEP/BREP. Declarations can prove a
mismatch, but they cannot prove a bore exists.

## Walls and clearances

Exact global wall passes are currently limited to shapes for which the BREP
method proves complete scope, including the supported six-face axis-aligned
solid case and complete all-solid sets of that case. General automatic
face-center sampling is explicitly incomplete and returns `not_evaluated`.

Configured critical zones use exact BREP line/face intersections with declared
zone ID, sample spacing, requested coverage, achieved coverage, method version,
and uncertainty. Complete critical-zone evidence can satisfy that named zone.
It cannot satisfy an undeclared global-minimum condition. Conversely, a real
measured thin wall is sufficient to fail even when broader pass coverage is
incomplete.

Assembly clearances and interference use the intended all-solid or explicit
subset policy. Pair coverage and the selected body IDs are evidence. Inadequate
pair or sampling coverage cannot pass.

## Fastener contract

The immutable BOM catalog covers M2, M2.5, M3, M4, M5, M6, M8, M10, and M12,
plus representative UNC and UNF sizes. It records pitch, supported hands and
classes, close/normal/loose clearance, tapping drill, counterbore,
countersink, head envelope, tool envelope, and engagement policy.

Normative metadata is kept separate from Lattice manufacturing policy. The
catalog links the official publisher records for
[ISO 273](https://www.iso.org/standard/4183.html),
[ISO 261](https://www.iso.org/standard/4165.html),
[ISO 262](https://www.iso.org/standard/85105.html),
[ISO 4762](https://www.iso.org/standard/34460.html),
[ISO 965-1](https://www.iso.org/standard/87889.html),
[ISO 7380-1](https://www.iso.org/standard/78699.html), and
[ASME B1.1](https://www.asme.org/codes-standards/find-codes-standards/b1-1-unified-inch-screw-threads-un-unr-thread-form).
Policy-derived tap drills, process allowances, recess allowances, and driver
envelopes are labeled as policy rather than attributed to a normative table.

Selection is exact. Unsupported size, standard, head, fit, class, or hand is a
typed error. The selector never substitutes a different screw. Validator passes
require measured STEP bore/recess geometry for the exact selected fastener;
declared compatibility and declared head/tool clearance are not measured proof.

## Multi-solid references and export

Reference ingestion recursively preserves every valid solid from nested
compounds, rejects free/invalid topology, and records stable source-derived
solid IDs, topology paths, transforms, volume, AABB, OBB, and duplicate
candidates. A duplicate candidate is never silently discarded.

Posed reference export, interference, collision inspection, and assembly STEP
export operate on the complete solid set. Assembly export re-imports the result
and verifies solid count, validity, aggregate volume, AABB, OBB, source hashes,
per-solid transforms, and publication bytes before returning evidence. Output
publication is no-overwrite and same-filesystem; a failed verification removes
only the newly created output.

Package-builder schema v4 and the Onshape package/receipt contracts carry
hash-bound geometry and assembly evidence plus explicit lifecycle state.
Onshape package input is frozen through no-follow regular-file reads. A package
is verified in a staged sibling file and hard-linked into a non-existing final
path, so a failed build cannot overwrite the last-known-good package.

## Lifecycle convergence

The validator derives these independent states without semantic promotion:

1. executable;
2. measured;
3. mechanically passing;
4. assembly passing;
5. packaged;
6. physically validated; and
7. released.

A later artifact does not backfill an earlier state. Packaging does not imply
mechanical, assembly, physical, or release success. Release evidence conflicts
with any incomplete prerequisite instead of rewriting that prerequisite.

## Deterministic mechanical evaluation

The fixed `goal5-mechanical-v1` population contains ten enabled families:
clamp, bracket, standoff, enclosure, adapter, shaft/hub, manifold, hinge,
threaded cap, and multi-solid reference assembly. Each baseline and mutation is
built with real CadQuery geometry, exported to STEP, independently re-imported,
measured, and evaluated without a model or network call.

Every baseline measurement row is produced from its STEP artifact. Every
negative mutation changes real geometry and must trigger its declared stable
failure code. Baseline, mutation, and legacy break populations are separate;
their denominators come from the registry. Missing, disabled, errored, and
`not_evaluated` rows remain in the declared population.

Passing baselines receive a deterministic, hash-closed fixture package. Failed
or mutated geometry is not promoted to packaged. Physical and release stages
remain `not_evaluated`.

The modeled thread fixture uses bounded two-phase material sampling at 0.05 mm
resolution to measure pitch and handedness. That method declares its resolution
and uncertainty; it is a deterministic evaluation fixture, not a claim of a
general-purpose production thread metrology system.

## Physical evidence boundary

`import_external_inspection` admits print, CMM, load-test, and supplier records
only when schema validation passes, nonempty report bytes match the report
artifact hash and size, the record names a specimen or lot, and it binds the
exact inspected design-artifact SHA-256. The importer records coverage,
uncertainty, inspector, method, timestamp, and topology references.

No payload is normal absence and returns `not_evaluated`. A malformed supplied
payload is an error. Neither case blocks executable geometry, and neither can be
invented into physical validation or release.
