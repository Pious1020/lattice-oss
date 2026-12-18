# Goal 04 handoff: truthful product status and web surfaces

## Status

`GOAL 04 COMPLETE`

Goal 4 now has one authoritative machine-readable product-status source, a
deterministically generated proof report, current owned documentation, a fully
local browser runtime, and a signup flow that reports success only after
readable durable-store confirmation.

No live model call or real signup submission was made. Nothing was pushed or
published externally.

## Baseline and integration anchor

- Discovery baseline: `1d228d47ae4851f3d64f2b59573fceba6d5547b0`
- Product/runtime anchor:
  `f16aeb57fa585c3f55dccb916d8dd74f1f7168e1`
- Anchor integration commit: `fix(integration): bind canonical CAD evidence`
- Status/proof refresh commit: `d5787a4`
- Runtime inventory SHA-256:
  `3870d5f71d0ac21315709d01fc87348d6ba8e68cc24bad2ecb8293aa242c1dc2`

The anchor is the latest commit touching the declared runtime path set. Goal 1
committed its hardened API runtime first; Goal 3 then committed the package/API
measurement repair at the anchor above. The shared checkout's unrelated
configuration, operations, lockfile, script, and untracked dirt was preserved.
No reset, stash, clean, rebase, pull, broad staging, or history rewrite was
used.

## Authoritative status and proof

The source of truth is
`docs/status/product-status.v1.json`, validated by
`docs/status/status_tool.py` and its versioned JSON schema.
`PROOF_REPORT.md` is the exact deterministic rendering of that source.

Current artifact hashes:

- Status manifest SHA-256:
  `fc633747299d36f64baa69acc2f7344b35e37f8ad28fa14eafc5413934654d1f`
- Generated proof SHA-256:
  `49240b19019d723fcc5421a9827de8099cc3091f8659b0d3a798a6822439097c`
- Goal 4 evaluation input-set SHA-256:
  `cdbb2eaa3ebc523442c0d0c88493b1caec86ec6b3eaffe6bd22a98d0a36879b5`
- Goal 4 evaluation result SHA-256:
  `54d6fe84a9a78ed3228d9747a12924943b077025bb35b0aaa1a899c5347ed1ab`
- Fixed mechanical evaluation input-set SHA-256:
  `79c0a58d427ad9de2b18d07c34af4826c8ee6dda53eb1d85afa8b6b610bcd4b7`
- Fixed mechanical evaluation result SHA-256:
  `d91e967136717f8607c04270c1a1747d8698eab2444591868df46cd8fdefb4d1`
- Historical Task 10 evidence SHA-256:
  `b2e381ac1dc089925434c106885111684af71b875fb3813d80c54c1683c552f7`

The validator enforces:

- exact full commit identity and runtime inventory;
- required claimed product paths;
- anchored API route equality;
- anchored settings/constants coverage;
- evaluation input/result hashes;
- historical source-record hashes;
- explicit absence of current live evidence;
- all six downstream evidence classes remaining missing;
- a blocked release gate without downstream and human evidence.

Proof stages remain separate: request completion, executable geometry, measured
geometry, assembly/interference, simulation, package generation, physical
validation, and human release. Timeout, refusal, unsupported scope, partial
output, execution error, and system error remain non-success terminal facts.

## Current claim boundary

- Supported: native macOS product surface, local browser companion, explicit
  request/outcome state, deterministic local contracts, hash-bound measurement
  evidence, fixed model-free mechanical evaluation, and bounded technical
  rendering.
- Experimental: canonical enclosure/adapter generation, measured packaging,
  host-dependent containment, governed tool providers, neutral CAM planning
  and voxel replay, and persistent human-only formal decisions.
- Advisory/mockup: the general brief front door and noncanonical families.
- Unavailable: configured signup storage, current live-model evidence, the
  default assistant coordinator/research provider, current solver-backed
  static stress, all physical/downstream evidence, and manufacturing release.
- Future: thermal, vibration, fatigue, and multiphysics simulation.

No arbitrary-CAD, manufacturer-ready, certified, physically validated, or
self-approved release claim is made.

The dated live-model observations remain historical context only:

- `22/50` measured-geometry passes belongs only to source commit
  `ebdb6f893299d53c9065abd0e6783366929a76ba`, model `glm-5.2`, and its original
  50-request scope.
- The anything demo produced `1/10` mechanical successes. Its sole success was
  still a mockup and retained a `460.379 mm3` interference warning.

No current live-model record exists for this anchor.

## Browser runtime

- Google Fonts and runtime CDN imports were removed.
- The browser uses system fonts and a locally vendored Three.js r128 runtime.
- Exact runtime hashes and MIT license metadata are committed in the vendor
  manifest.
- The CSP is restrictive and local-compatible.
- Tests reject remote scripts, styles, fonts, runtimes, and dynamic remote
  injection.
- The browser remains a companion; the native macOS app is the primary product
  surface.

## Signup contract

- The page defaults to unavailable and contains no hardcoded production Apps
  Script endpoint.
- The client uses a configurable same-origin handler with readable CORS-mode
  responses; `no-cors` is absent.
- Success requires a bounded valid response with `accepted` or `duplicate`
  status and a request ID.
- Timeout, abort, double-submit suppression, accessible focus/status, 429
  handling, malformed/opaque responses, and streaming byte limits are covered.
- The handler normalizes and bounds input, supports a honeypot and rate-limit
  hook, requires a storage adapter, and confirms durable storage before
  success.
- Storage failure remains a visible failure. Tests never log or transmit an
  email address.

## Documentation and downstream evidence

Owned documentation now describes the native-first product, current API and
assistant surfaces, immutable hash-addressed artifacts, `/autofill` security,
recovery, `ZAI_API_KEY`, deterministic key-free operation, current containment
settings, the local-only `LATTICE_DEV_UNCONTAINED` escape hatch, and
default-off recipe behavior.

`docs/evidence/schemas/downstream-evidence.v1.schema.json` defines import
records for:

1. print/manufacturing trials;
2. CMM/inspection;
3. supplier acceptance;
4. downstream CAD review;
5. load tests;
6. manufacturing approval.

Every record binds generation and artifact hashes. All six classes are
currently `missing` with empty record lists; no evidence was fabricated or
self-approved. The release gate therefore remains `blocked`.

## Determinism proof

The status refresh was run twice against the exact anchor. Both outputs had
SHA-256:

`8bb3b2ffd029e67649f98e7c533e23318d1681534b76648fcced479b34af1d95`

The proof render was run twice. Both outputs had SHA-256:

`49240b19019d723fcc5421a9827de8099cc3091f8659b0d3a798a6822439097c`

`python3 docs/status/status_tool.py check` passed before and after the
documentation-only refresh commit.

## Exact Goal 4 verification

```text
node --check apps/web/app.js apps/web/hero.js apps/signup/script.js
```

Result: exit 0.

```text
node --test apps/web/**/*.test.* apps/signup/**/*.test.*
```

Result: exit 0; 10 passed, 0 failed.

```text
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run ruff check packages/common
```

Result: exit 0; `All checks passed!`

```text
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run pytest -q packages/common apps/api/tests/test_web_contract.py
```

Result: exit 0; 53 passed. One expected duplicate-ZIP-member warning remains
from the safe-ZIP adversarial fixture.

Additional final checks:

```text
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run ruff check docs/status/status_tool.py packages/common

git diff --check
python3 docs/status/status_tool.py check
```

All exited 0.

Goal 3 owns the final repository-wide integration suite.

## Goal 4 commits

- `3ee325f` — `fix(web): remove runtime CDN dependencies`
- `7a8bac4` — `fix(signup): require confirmed acceptance`
- `73402bb` — `fix(common): report active live-generation key`
- `01e6049` — `fix(web): qualify product evidence claims`
- `de88f1f` — `docs(web): clarify offline and signup deployment`
- `ff650b7` — `fix(web): narrow public capability claims`
- `407bd6c` — `test(web): reject arbitrary remote runtimes`
- `8f96418` — `test(docs): prevent product-claim drift`
- `0525267` — `feat(status): add authoritative product capability manifest`
- `a99b0e6` — `fix(signup): bound chunked confirmation responses`
- `d5787a4` — `docs(status): refresh integrated product anchor`
- final handoff marker — the commit containing this file

## Integration-sentinel instruction

Goal 3 must retain the required-path, route/settings, and anchor-drift checks.
If Goal 3 commits any status-relevant runtime path after
`f16aeb57fa585c3f55dccb916d8dd74f1f7168e1`, the status checker is expected to
fail. Refresh the status and proof against the final runtime commit as a
narrow integration update before the global suite; do not relax or bypass the
checks.

## Rollback

All changes are normal Git commits, local files, additive schemas, or
deterministic documentation. No migration, owner-data deletion, external
publication, or history rewrite occurred.

Rollback uses ordinary revert commits in reverse order, starting with the
commit containing this handoff and then `d5787a4` through `3ee325f`. Do not
reset or clean the shared branch.

## Final marker

`GOAL 04 COMPLETE`
