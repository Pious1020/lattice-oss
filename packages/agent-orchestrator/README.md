# agent-orchestrator

Coordinates the design run state machine (intake -> layout -> part generation
-> validation -> repair -> export).

## Public Modules & Functions

- **`agent_orchestrator.controller`**: Drives a complete design run from input state.
  - `DesignRunController(...)`: `.execute()` orchestrates generation/repair iterations.
  - `RunResult`: Summary containing passed status, artifacts, and validation failures.
- **`agent_orchestrator.pipeline`**: Generic sequential stage orchestrator.
  - `Orchestrator(stages)`: Runs stages sequentially inside a `RunContext`.
- **`agent_orchestrator.promptgen`**: Prompt generation for generation and repair.
  - `cad_generation_prompt(spec, ifcs)`: Initial generation prompt.
  - `cad_repair_prompt(spec, code, errors)`: Repair prompt containing error logs.
- **`agent_orchestrator.cli`**: Core command-line endpoint (`lattice run`, `lattice api`).

## Usage

```python
from agent_orchestrator import DesignRunController

ctrl = DesignRunController(
    run_id="run-001", project_id="prj-cam-01", 
    entities=entities, out_dir="runs/run-001"
)
result = ctrl.execute()
```

## Experimental ContextFish shadow observation

ContextFish is wired here only as an advisory observer. It is default-off and
does not replace or edit the ordinary `ToolPlan`. The coordinator persists
`plan_created` first, runs bounded shadow analysis outside its state lock, and
may append one hash-chained `contextfish_shadow_compared` event. The event can
record agreement, recommended action IDs, threat IDs, bounded counters, exact
hashes, or a public diagnostic code. It is never copied into router messages or
used to control tool execution, repair, resume, validation, capabilities,
generation state, or final truth.

The only accepted mode values are:

- `LATTICE_CONTEXTFISH_MODE=off` (the default): no observer and no process;
- `LATTICE_CONTEXTFISH_MODE=shadow`: construct the lazy subprocess observer.

Shadow mode also requires `LATTICE_CONTEXTFISH_BIN` to be an absolute path.
Build the Rust executable and enable one local run with:

```sh
cargo build --release --manifest-path crates/contextfish/Cargo.toml
LATTICE_CONTEXTFISH_MODE=shadow \
LATTICE_CONTEXTFISH_BIN="$(pwd)/crates/contextfish/target/release/contextfish" \
uv run lattice api --port 8000
```

An unknown mode, missing binary setting, or relative binary setting is a
configuration error. Executable existence is checked lazily at observation
time; a missing or unstartable executable becomes an advisory `unavailable`
comparison instead of failing the baseline turn.

The adapter invokes `[absolute-binary, "cei"]` directly, never through a shell.
It sends the closed, body-free `contextfish-shadow-request.v1` snapshot after
an exact CEI hello, uses a minimal allowlisted environment, drains but does not
retain stderr, and bounds snapshot, line, aggregate output, node, action, soft
time, hard time, and cancellation work. Defaults are 4,096 nodes, 64 actions,
250 ms soft time, 1,000 ms hard time, a 256 KiB snapshot/request line, and 1 MiB
aggregate output. Missing, incompatible, malformed, oversized, timed-out, or
canceled analysis normalizes to a bounded audit state; the already durable
baseline continues unchanged. Late results are suppressed after cancellation
or a terminal transition.

The v1 selector/pipe transport is unsupported on Windows. It returns
`state=unsupported` with diagnostic `platform_pipe_io` before attempting to
spawn the configured binary; the baseline turn still proceeds. The standalone
Rust CLI can be used independently, but Windows shadow subprocess transport is
not claimed.

The production shadow compiler intentionally receives descriptor metadata and
hashes, not prompts, attachment bodies, tool arguments, or source bodies. Its
acquisition actions are forecastless and ranked by a deterministic metadata
prior; ContextFish does not fabricate predicted outcomes.

## Testing

```bash
uv run pytest packages/agent-orchestrator/tests -q
uv run pytest packages/agent-orchestrator/tests/test_contextfish_shadow.py -q
```
