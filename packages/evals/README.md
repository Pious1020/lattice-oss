# Evaluations

## ContextBench v1

ContextBench is the provider-free deterministic regression corpus for the
experimental ContextFish engine. Its actual fixture root is
`packages/evals/fixtures/contextbench/v1/`:

- `manifest.json` is the closed corpus index and acceptance contract;
- `PROVENANCE.json` records first-party clean-room provenance and the
  Stockfish architecture reference;
- `cases/<case-id>.json` contains the twelve public inputs; and
- `oracles/<case-id>.json` contains the twelve scoring-only answer keys.

There are no per-case directories and no `MANIFEST.json`. The manifest pins the
relative input/oracle path, role, byte length, and SHA-256 for every case. The
filesystem reader accepts only regular, non-symlink files at safe relative
paths. Fixture JSON must be canonical compact UTF-8 with sorted keys and one
terminal newline.

The twelve cases cover Git cold start, a failing-test root cause, merged/open
branch discrimination, stale handoff versus current truth, dependent cache
invalidation, keyword distractors, low-prior mandatory retention, competing
hypotheses with MultiPV, forcing quiescence, evidence-epoch repetition, exact
ledger reuse, and adversarial malformed/collision/injection metadata. The four
fixed baselines are `authority-first`, `shortest-first`, `task-keyword`, and
`transparent-greedy`.

Answer keys are isolated in two phases. The runner reads and validates the
manifest, provenance, and every public case; compiles and runs every requested
repetition; detaches all engine and baseline outputs; and computes the repeat
signatures. Only after the `engine_outputs_finalized` boundary does it open or
parse the first oracle. Tests instrument that boundary so an oracle read during
compilation or search fails.

The committed acceptance gates are:

- repeat-stable node-bounded outputs;
- ContextFish exact-success rate at least the `authority-first` rate;
- 100% mandatory and forcing retention;
- at least one exact win against `authority-first` attributed to an observed
  search mechanism (MultiPV, repetition, exact ledger reuse, or forcing
  quiescence);
- zero stale-cache acceptances and zero signature-only authoritative reuse; and
- pre-canceled search stops within its published node polling bound.

The report keeps several identities separate. `corpus_sha256` binds the corpus
ID and the entire validated manifest, including its fixture identities,
acceptance contract, baselines, and signature exclusions.
`manifest_contract_sha256` separately identifies the preregistered acceptance,
baseline, corpus/schema, and exclusion contract. `config_sha256` binds `repeat`
and `nodes`; each detached repetition receives a `repeat_signature`; and every
scored case publishes position, pack, and result SHA-256 values.
`stable_signature` hashes the stable report projection, including operation
counts, nodes, and exact TT counters but excluding report/sample wall-clock
milliseconds and host/path/timestamp data. A stable signature is reproducible
only for the same corpus, configuration, and engine behavior; it is not a
cross-configuration performance ID.

Run the Rust-owned benchmark and its isolation/manifest tests from the
repository root:

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  cargo run --release --locked --manifest-path crates/contextfish/Cargo.toml -- \
  bench --corpus packages/evals/fixtures/contextbench/v1 \
  --repeat 2 --nodes 4096
cargo test --locked --manifest-path crates/contextfish/Cargo.toml bench::tests
uv run pytest -q packages/evals/tests/test_contextbench.py
```

For the pinned `--repeat 2 --nodes 4096` release run, the corpus SHA-256 is
`d611b79488c7a22a68831778e869bda3f0ecc68df234d2d7190604b0ab5e50f7`,
the manifest-contract SHA-256 is
`bfe2f4bd15d5083d605080a90f93048ac77bc9b0a26d97712221f7b175eeeb37`,
and the configuration SHA-256 is
`c54def0e1029e7c9fb390023917dfb5a5143ca04d171dbc6bad1d9c0247bae15`.
The two detached repeat signatures are both
`a8c2b53db694b3fc609708065aeff81cc15612e734f793ffd3e0e4512fcb1038`,
and the stable report signature is
`aad5357caadb1f20fed52ef30250bebae5116f747a52e6a35e01241d5c346a1c`.
Two independent invocations, after removing only the manifest-declared
unstable fields, produce the same normalized report SHA-256:
`42bfffa41d8942babc798084b4bf954c074a538dd461d188c700dc0139865c35`.

All acceptance gates pass: 12/12 exact action sets, 17/17 mandatory items, 9/9
forcing items, 9/9 required threats, 16/20 relevant items, zero irrelevant
items, and zero unsupported stale-forbidden selections. One exact win is
search-attributed and causally isolated to MultiPV. The forcing probe observes
a real quiescence-depth extension, but it does not produce an oracle-exact
causal win, so the report credits quiescence with zero exact improvements. The
fixed baselines score 10/12 (`authority-first`), 7/12 (`shortest-first`), 10/12
(`task-keyword`), and 11/12 (`transparent-greedy`). The run also records one
exact ledger reuse, five stale rejections, one signature-collision rejection,
one loop detection, zero stale-cache acceptances, and zero signature-only
authoritative reuse.

The exact-digest TT performance sample is supported by real search counters: 9
probes, 5 stores, 4 hits, 5 misses, zero collisions, 14 probe/store operations,
and 13 nodes. These bounded counts are stable report data; host timings remain
diagnostic and are not acceptance gates.

The benchmark measures bounded operation/node counts and diagnostic wall time
for compilation, search, full identity/evaluator recomputation, observed
outcome apply/revert, cancellation, MultiPV, TT probe/store, and the full
twelve-case run. Timings vary by host and are not acceptance gates. See
[`docs/engineering/contextfish/CONTEXTBENCH.md`](../../docs/engineering/contextfish/CONTEXTBENCH.md)
for the methodology and recorded reference run.

## Deterministic mechanical suite

`evals.mechanical_cases` defines the immutable `goal5-mechanical-v1`
population: clamp, bracket, standoff, enclosure, adapter, shaft/hub, manifold,
hinge, threaded cap, and a multi-solid reference assembly. Every case has a
real CadQuery builder, one deterministic negative mutation, exact measurement
expectations, and explicit applicability for these independent lifecycle
claims:

`executable`, `measured`, `mechanical`, `assembly`, `packaged`, `physical`, and
`released`.

`evals.fixtures.build_mechanical_fixture` exports real STEP, re-imports every
solid, checks validity, and records runtime SHA-256 identities. The stable
fixture identity hashes the immutable source specification rather than STEP
bytes, whose headers can vary across exporter versions.

`evals.mechanical_evaluator.execute_mechanical_evaluation` is the proof path.
It independently measures those STEP files through the cad-runner BREP adapter,
evaluates every declared condition, runs complete pairwise assembly checks,
and publishes a verified hash-closed fixture package for passing baselines.
Thread pitch is derived from bounded helical void sampling; interrupted bores
remain measured cylindrical profiles without being promoted to conventional
closed-profile holes. The compatibility lifecycle constructors do not execute
fixtures and must not be used as proof. No path invokes a model or external
service.

`evals.lifecycle.aggregate_evaluations` takes its baseline and mutation
denominators from that registry. Missing, disabled, `not_evaluated`, and error
cases remain visible. Baseline, mutation, and legacy break-mode results have
separate populations, and a zero denominator has a null rate.

Physical inspection and release remain `not_evaluated`: the model-free suite
does not invent print, CMM, load, supplier, or release evidence.

## Legacy release suite

The release registry runs three canonical product-family fixtures:

- Pi HQ camera mount on 2020 rail (canonical state fixture)
- NEMA17-to-camera adapter plate (canonical state fixture)
- electronics enclosure from a real `DesignBrief`, including USB-C,
  ventilation, component-height evidence, and an approved hash-pinned STEP
  reference

Runnable does not mean mechanically passing. Each runnable fixture declares an
`expected_pass` contract. The Pi HQ camera mount and NEMA17-to-camera adapter
are `enabled-pass` fixtures after their measured geometry and fastener
contracts were repaired. The camera result additionally requires the exact
catalog STEP source bytes, four matched `ifc-picam-holes` probes,
`chk-reference-geometry`, and `chk-hole-dia` to agree on their hash-bound
evidence before it can be recorded as passing. The enclosure remains an
`enabled-gap`; its current product-standard or measurement gaps stay in the
denominator rather than being converted into skips or nominal passes. Other
request variants remain visible as **disabled** with an explicit reason. The
bracket is covered by the model-free mechanical suite; it is not advertised as
a supported legacy product adapter.

Each run uses a fresh directory and writes a KPI result that identifies the
exact request, run id, immutable generation manifest, registered artifact
hashes, exact registered CAD facts, and validation evidence ownership.
Break-mode results use a distinct `[break]` identity and must prove that a
hard, geometry-backed product check triggered the recorded repair. Repairing
the injected mutation does not erase unrelated baseline gaps.

There is intentionally no snapshot gate: the suite never generates the
baseline it is supposed to test. Regression authority comes from the explicit
geometry/reference/evidence contracts below; exact facts remain available in
the ignored run and result output for review or a future independently approved
committed-baseline workflow.

```bash
# Show enabled and disabled targets, including disabled reasons.
uv run python -m evals.run --list

# Run every enabled target plus declared break/repair cases.
uv run python -m evals.run --suite release

# Authoritative package tests used by CI.
uv run pytest -q packages/evals/tests
uv run ruff check packages/evals
```

Runtime outputs are written beneath `packages/evals/runs/` and
`packages/evals/results/`; they are local evidence, not source files.
