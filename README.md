# Lattice

Lattice is a local-first mechanical design system. It turns a design request into structured design state, executable CAD, measured software checks and export artifacts, and it records every outcome honestly: partial results, refusals, unsupported requests, timeouts and errors are kept rather than hidden.

The primary interface is a native SwiftUI macOS app backed by a Rust runtime and a Rust-owned Metal viewport. A smaller browser companion submits requests to the API and lets you inspect evidence. Nothing in the app depends on remote scripts, fonts or rendering services.

## How it works

1. **Request to typed state.** A design request becomes a typed, validated specification (Pydantic models served by a FastAPI service in `apps/api`).
2. **State to CAD.** The specification compiles into parametric CadQuery/OpenCASCADE geometry (`packages/cad-generation`, `packages/cad-ir`, `packages/cad-runner`), with isolated worker processes.
3. **Measurement, not assertion.** Generated geometry is measured (walls, envelopes, placements, assemblies) and the measurements are bound by hash to the exact artifacts they describe (`packages/geometry-evidence`, `packages/validator`).
4. **Rendering.** The Rust viewport renders with Metal and wgpu/WGSL, prepares STL meshes off the UI thread, and uses bounded Tokio queues for backpressure.
5. **History.** Authored design state is versioned with a Git-native design history: branch, commit, compare, merge preview and restore.

A finished request does not automatically mean geometry exists, geometry does not automatically mean a measured pass, and a package is not physical validation. Lattice keeps those distinctions explicit.

## Repository layout

| Path | Contents |
| --- | --- |
| `apps/api` | FastAPI service and browser companion |
| `apps/macos` | SwiftUI macOS app, Rust bridge and Metal viewport |
| `apps/windows` | Internal Windows desktop build (experimental) |
| `apps/web`, `marketing-site` | Web companion and marketing site |
| `packages/*` | Python packages: CAD generation and IR, design planning, assembly graph, BOM, DFMA checks, engineering math and references, evaluations, model routing |
| `crates/contextfish` | ContextFish, an experimental Rust context-selection engine |
| `examples` | Deterministic example designs |
| `docs` | Architecture, API contract, security model, runbook and status |

## Product status

The machine-readable status in [docs/status/product-status.v1.json](docs/status/product-status.v1.json) is authoritative; [PROOF_REPORT.md](PROOF_REPORT.md) is generated from it.

- **Supported:** the native macOS app, the local-only browser runtime, explicit request and outcome state, deterministic technical rendering, hash-bound measurement evidence, and bounded deterministic local contracts.
- **Experimental:** the `electronics_enclosure` and `adapter_plate` templates; measured geometry and packaging; a registry of engineering tools; provider-keyed assistant coordination; web search and PDF-aware deep research; a capability-gated static-stress adapter; the internal Windows desktop build; Git-native design history and synchronization; ContextFish (off by default).
- **Advisory/mockup:** the general brief front door and noncanonical design families.
- **Unavailable:** a configured signup store, current live-model evidence, OCR, physical or downstream validation evidence, solver-backed simulation results and manufacturing approval.
- **Future:** thermal, vibration, fatigue and multiphysics simulation.

## Quick start

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```sh
uv sync --extra cad --all-packages
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY uv run pytest -q
uv run lattice run examples/camera_mount
```

The deterministic example and test paths need no model provider key. Optional live generation, assistant coordination, web search and model-backed research use `ZAI_API_KEY` through `packages/model-router`. Provider clients are created lazily, so importing the API never calls a provider, and a missing key never blocks deterministic use.

### Local API and browser companion

```sh
uv run lattice api --port 8000
```

The API serves the browser companion at `http://127.0.0.1:8000/` and binds to loopback by default. The HTTP contract is in [docs/api.md](docs/api.md). Exposing it beyond loopback requires the authentication and CORS settings described in [docs/security.md](docs/security.md).

### Native macOS app

On macOS 26 with the matching SDK:

```sh
apps/macos/scripts/run-app.sh
```

This packages `Lattice.app` and runs its binary with the repository root as the working directory, so the Rust bridge can find the local API. When launched from Finder, either start the API separately or save its URL in the app's Settings. The app never stores or needs an API key. See [apps/macos/README.md](apps/macos/README.md) for the full build and packaging guide.

### ContextFish

ContextFish is a clean-room Rust engine for deterministic context selection. It compiles a bounded, hash-bound frontier, runs node-bounded verification or acquisition search, and returns action IDs with trace metadata. It never calls a provider or tool, never mutates a plan and never grants approval. The Python integration only records a shadow comparison, and only when `LATTICE_CONTEXTFISH_MODE=shadow` and an absolute `LATTICE_CONTEXTFISH_BIN` are set.

```sh
cargo build --release --locked --manifest-path crates/contextfish/Cargo.toml
cargo test --locked --manifest-path crates/contextfish/Cargo.toml --all-targets --all-features
```

See the [crate guide](crates/contextfish/README.md), [architecture](docs/engineering/contextfish/ARCHITECTURE.md) and [ContextBench methodology](docs/engineering/contextfish/CONTEXTBENCH.md).

## Testing and CI

GitHub Actions runs Ruff and the Python test suite in lanes (`scripts/ci/python_test_lanes.py`), along with the ContextFish crate, the native macOS build and supply-chain checks. Workflows are in `.github/workflows`.

## Boundaries

- Recipe retrieval and selection are off by default and need explicit enablement.
- ContextFish shadow mode is advisory. It is not policy and not evidence.
- `LATTICE_DEV_UNCONTAINED=1` is a single-user local-development escape hatch, not a production setting.
- No print, CMM, supplier, downstream CAD, load-test or human approval records exist.

See [docs/RUNBOOK.md](docs/RUNBOOK.md) for operation, [docs/demo.md](docs/demo.md) for a demo walkthrough and [docs/troubleshooting.md](docs/troubleshooting.md) for common failures.

## License

Licensed under the [Apache License 2.0](LICENSE). Vendored recipe examples keep their upstream licenses; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
