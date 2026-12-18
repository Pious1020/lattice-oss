# ContextBench v1 methodology and results

Status: implemented deterministic regression corpus for the experimental
ContextFish engine.

ContextBench is a small, synthetic, provider-free suite designed to expose
stale reuse, lost authority, shallow greedy errors, unresolved forcing items,
duplicate work, repetition, and malformed metadata. It is not a claim of
statistical significance, broad model-quality improvement, or cross-machine
throughput.

## Corpus layout and integrity

The versioned root is `packages/evals/fixtures/contextbench/v1/`. Its committed
layout is:

```text
packages/evals/fixtures/contextbench/v1/
  manifest.json
  PROVENANCE.json
  cases/01-git-cold-start.json ... cases/12-adversarial-inputs.json
  oracles/01-git-cold-start.json ... oracles/12-adversarial-inputs.json
```

Each case is one public JSON file and each answer key is one separate oracle
JSON file; there are no per-case directories. The lowercase `manifest.json`
records the canonical role, relative path, byte length, and SHA-256 of every
case/oracle plus the provenance digest, baselines, signature exclusions, and
acceptance targets. `PROVENANCE.json` identifies a synthetic first-party,
provider-free producer and the clean-room architecture reference without
calling a Git object ID a content SHA-256.

The corpus identity hashes the entire validated manifest, so changing fixture
identities, acceptance targets, baselines, or signature exclusions changes the
corpus SHA-256. A separate manifest-contract SHA-256 identifies the
preregistered acceptance, baseline, corpus/schema, and exclusion fields.

The runner accepts only safe relative fixture paths and ordinary non-symlink
files. Every fixture must be canonical compact JSON: UTF-8, sorted object keys,
no duplicate keys or non-finite numbers, and exactly one terminal newline.
Length and SHA-256 must match the manifest before the fixture is used.

The public cases are:

1. `01-git-cold-start`: Git/status orientation;
2. `02-failing-test-root-cause`: select the failing assertion/root cause;
3. `03-merged-open-branch`: distinguish merged from open branch state;
4. `04-stale-handoff-current-truth`: prefer current source/test truth;
5. `05-dependent-cache-invalidation`: reject a stale dependent binding;
6. `06-keyword-distractors`: resist keyword-rich irrelevant items;
7. `07-low-prior-mandatory`: retain a low-score owner/safety constraint;
8. `08-competing-hypotheses-multipv`: return two distinct MultiPV roots;
9. `09-forcing-quiescence`: extend an unresolved forcing line;
10. `10-evidence-epoch-loop`: detect same-epoch no-progress repetition;
11. `11-ledger-duplicate-work`: reuse one exact provenance binding; and
12. `12-adversarial-inputs`: reject malformed, signature-collision, and
    instruction-injection metadata.

## Answer-key isolation

The benchmark runs in two explicit phases. First it reads the manifest and
provenance, validates all public cases, compiles every case, runs ContextFish
and all four baselines for every repetition, and detaches those outputs in
memory. It computes the repeat signatures before scoring. Then it calls the
single `BenchReader.engine_outputs_finalized` transition and only afterward
opens, parses, or passes the twelve oracle files to the scorer.

An instrumented reader test rejects any oracle access before that transition.
The ordinary filesystem reader additionally rejects symlinked fixtures. Thus
the oracle can score a frozen result but cannot influence compilation, action
generation, search, baselines, or the detached repeat signature.

## Fixed baselines and mechanisms

All policies receive the same public actions, descriptors, budgets, and stable
ID tie-breaks:

- `authority-first`: mandatory/authority metadata, then stable ID;
- `shortest-first`: minimum integer byte/token estimate, then stable ID;
- `task-keyword`: normalized public task tags against public item tags; and
- `transparent-greedy`: the public integer evaluator at one ply, without
  deeper search machinery.

The main twelve-case comparison uses deterministic acquisition search, a
per-case node/action budget, one-ply horizon, no wall-clock limit, and MultiPV 2
only for the competing-hypotheses case. Separate bounded probes ground the
reported mechanisms in actual engine/cache behavior: verification repetition,
quiescence depth 0 versus 4, an exact ledger hit, stale provenance rejection,
64-bit-signature collision rejection, TT reuse, and pre-canceled search. A
`search_attributed_win` counts only when a correct case beats
`authority-first`, its oracle attribution is eligible, and the mechanism has a
causal control/treatment result. MultiPV is causal only when the two-root
treatment is oracle-exact and the one-root control is both non-exact and
different. Quiescence uses the analogous depth-four treatment and depth-zero
control. The separate `quiescence_exercised` field records a real extension
even when it does not cause an oracle-exact win.

## Acceptance gates

The manifest fixes these gates:

- node-bounded detached outputs have identical repeat signatures;
- ContextFish exact-success fraction is at least `authority-first`;
- mandatory and forcing retention are both 100%;
- at least one exact win against `authority-first` is causally attributable to
  search, and at least one is a MultiPV control/treatment win;
- quiescence causal wins have an explicit minimum of zero: the exercised
  extension is reported, but is not post hoc credited as an exact improvement;
- required-threat coverage is 100%, and unsupported stale-forbidden selections
  are zero;
- stale-cache acceptance is zero;
- signature-only authoritative reuse is zero; and
- a token canceled before search stops within the published cancellation poll
  node bound.

`acceptance.overall` is the conjunction of those checks. A failed gate remains
visible in the report; the runner does not rewrite a baseline or oracle to make
the engine pass.

## Deterministic identities

The report deliberately separates:

- `corpus_sha256`: the entire validated manifest, including fixture identities,
  acceptance, baselines, and signature exclusions;
- `manifest_contract_sha256`: the acceptance, baseline, corpus/schema, and
  signature-exclusion contract;
- `config_sha256`: the requested `repeat` and `nodes` values;
- `repeat_signatures`: SHA-256 of each repetition's detached, pre-oracle engine
  and baseline outputs;
- per-case `position_sha256`, `pack_sha256`, and `result_sha256`; and
- `stable_signature`: SHA-256 of the scored stable report projection.

The stable projection includes corpus/config identities, repeat signatures,
cases, baseline/engine metrics, acceptance, and bounded performance operation
counts/nodes/notes. It excludes the report and sample `wall_clock_ms` values.
Host paths are never part of `BenchConfig` serialization. The manifest also
declares host/start/finish/wall-clock fields excluded. Consequently wall-clock
variation does not change the signature, while any stable corpus,
configuration, result, metric, or operation-count change does.

## Run and verify

From the repository root:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  cargo run --release --locked --manifest-path crates/contextfish/Cargo.toml -- \
  bench --corpus packages/evals/fixtures/contextbench/v1 \
  --repeat 2 --nodes 4096
cargo test --locked --manifest-path crates/contextfish/Cargo.toml bench::tests
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  uv run pytest -q packages/evals/tests/test_contextbench.py
```

The JSON report is written to stdout. Preserve it as data if comparing runs;
do not compare wall-clock fields as deterministic evidence.

## Performance measurements and limitations

The report records diagnostic wall time plus deterministic operation/node
counts for board compilation, acquisition search, full identity/evaluator
recomputation, exact observed-outcome application/revert, MultiPV 1 and 2, TT
probe/store, cancellation polling, and the complete twelve-case run. The
separate `incremental_identity` benchmark distinguishes advisory 64-bit delta
work from authoritative canonical SHA-256 recomputation.

Timings depend on CPU, OS, build profile, load, and Rust toolchain and are not
acceptance gates or cross-host promises. Canonical SHA-256 remains a full
recomputation and can dominate transition cost. The corpus contains only twelve
synthetic tasks, one fixed evaluator/policy, no provider calls, and no literal
Stockfish negative control. It proves deterministic regression behavior for
these fixtures, not general agent quality.

## Clean-room provenance

The public algorithm/architecture reference is official Stockfish `sf_18` at
commit `cb3d4ee9b47d0c5aae855b12379378ea1439675c`. ContextFish is independently
implemented over its own semantic state and evaluator. The suite does not build,
run, link, bundle, or compare against Stockfish, and the repository contains no
literal Stockfish sidecar.

## Recorded reference run

The exact reference report values below are produced by the explicit
`--repeat 2 --nodes 4096` command above and are meaningful only for the pinned
corpus and current engine behavior. Wall-clock values are intentionally not
recorded here.

<!-- CONTEXTBENCH_REFERENCE_RESULTS -->

- Corpus SHA-256:
  `d611b79488c7a22a68831778e869bda3f0ecc68df234d2d7190604b0ab5e50f7`
- Manifest-contract SHA-256:
  `bfe2f4bd15d5083d605080a90f93048ac77bc9b0a26d97712221f7b175eeeb37`
- Config SHA-256 (`repeat=2`, `nodes=4096`):
  `c54def0e1029e7c9fb390023917dfb5a5143ca04d171dbc6bad1d9c0247bae15`
- Both repeat signatures:
  `a8c2b53db694b3fc609708065aeff81cc15612e734f793ffd3e0e4512fcb1038`
- Stable report signature (identical in two independent invocations):
  `aad5357caadb1f20fed52ef30250bebae5116f747a52e6a35e01241d5c346a1c`
- Normalized complete-report SHA-256 (both independent invocations, after
  removing only the manifest-declared unstable fields):
  `42bfffa41d8942babc798084b4bf954c074a538dd461d188c700dc0139865c35`
- Repeat-stable: `true`; acceptance overall: `true`.

ContextFish selected the exact oracle action set in 12/12 cases. The fixed
baseline exact-success counts were authority-first 10/12, shortest-first 7/12,
task-keyword 10/12, and transparent-greedy 11/12. Mandatory retention was
17/17, forcing retention 9/9, relevant selection 16/20, and irrelevant
selections zero. Required-threat coverage was 9/9, with zero unsupported
stale-forbidden selections. The run recorded one search-attributed exact win,
causally isolated to MultiPV. Quiescence depth changed the forcing-line search
as designed, but produced zero oracle-exact causal wins and is not credited as
an improvement. The ledger recorded one exact reuse, five stale rejections, one
signature-collision rejection, one repetition detection, nine threat
detections, zero stale-cache acceptances, and zero signature-only reuse.

The stable operation counts were 24 case compilations, 50 repeated search
nodes, 32 full identity/evaluator measurement iterations (96 operations), 32
observed-outcome identity iterations, 64 apply/revert operations, MultiPV 1 and
2 samples at three nodes each, and 24 full-case operations totaling 50 repeated
search nodes. The real exact-digest TT sample recorded 9 probes, 5 stores, 4
hits, 5 misses, zero collisions, 14 probe/store operations, and 13 nodes. These
counts are part of the stable projection; their host-dependent wall-clock
durations are not.
