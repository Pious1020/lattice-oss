# Lattice Performance Smoke Tests

This directory contains timed smoke tests designed to verify that the core operations of the Lattice mechanical design-run engine perform within acceptable limits.

## Scope & Intent

These tests are **smoke bounds, not micro-benchmarks**. Their primary purpose is to catch severe performance regressions (e.g. infinite loops, exponential complexity bugs, or major database I/O overhead) in the CI pipeline.

To prevent CI flakiness, the performance thresholds are set generously:
- **1k Pose Compositions**: `< 0.5s` (typical: `< 0.005s`)
- **DependencyGraph Build & Dirty Propagation** (500 synthetic entities): `< 1.0s` (typical: `< 0.05s`)
- **StateStore Save and Load** (300 entities): `< 3.0s` (typical: `< 0.2s`)
- **Assembly Solving** (20-mate chain): `< 0.5s` (typical: `< 0.02s`)

## How to Run

Execute the performance smoke tests using `pytest` from the workspace root:

```bash
uv run pytest tests/perf/test_perf_smoke.py -q
```

To view the stdout timings during execution, you can run:

```bash
uv run pytest tests/perf/test_perf_smoke.py -s
```

## How to Extend

If you introduce new core computation paths or operations (e.g., new constraint types or CAD IR generation cache hits), you should add corresponding timed smoke tests to [test_perf_smoke.py](test_perf_smoke.py).

When adding new tests:
1. Use `time.monotonic()` to measure elapsed wall-clock time.
2. Print the measured duration to stdout in the format: `[PERF] <description> took: <time>s`.
3. Assert against a generous threshold (e.g. 5x-10x the typical local run time) to avoid CI flakes.
