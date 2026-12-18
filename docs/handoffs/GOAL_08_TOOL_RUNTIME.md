# Goal 8 handoff: governed tool runtime and engineering workspaces

## Completion status

**COMPLETE.** Goal 8 is implemented, committed, and verified on `main`.

- Baseline HEAD recorded before work: `1d228d47ae4851f3d64f2b59573fceba6d5547b0`.
- Integration sentinel: Goal 3. The scoped proof uses Goal 3 fixture descriptors for tools 1–36 and the real Goal 8 descriptors for tools 37–45.
- The shared checkout was already heavily dirty outside the owned paths. No reset, stash, clean, rebase, pull, push, worktree deletion, or broad stage was performed.
- All live provider keys were removed for verification. Tests used deterministic fake/recorded providers and made no live model, search, reader, or remote-render call.
- `uv.lock` was not committed. Goal 8 entries created incidentally by local `uv run` setup were removed while preserving every pre-existing and concurrent lockfile change.

## Delivered system

### Governed ToolRuntime

- Deterministic discovery in `lattice.cad_tools.v1`, with exact host-owned entry-point `name -> value` allowlisting before automatic provider code is loaded. Explicit trusted entry-point objects remain available for host composition.
- Strict, closed JSON-schema validation for descriptors, arguments, and results; semantic versions; one active tool per number; duplicate ID/version rejection; capability and context filtering.
- Model-visible schemas are restricted to an explicitly relevant subset. A bounded schema-free capability manifest supports discovery without dumping all schemas into a prompt.
- Per-round Router admission, call-ID binding, idempotency, cancellation checkpoints, per-tool timeout, transient-only retry classification, wall/round/call ceilings, approval and containment enforcement, and stale-generation suppression.
- Append-only, locked, `fsync`-backed JSONL audit whose records hash their predecessor. Audit records contain hashes and bounded metadata, not host artifact paths.
- Results expose only opaque artifact references: `id`, `kind`, `media_type`, `sha256`, `size_bytes`, and the exact invocation `generation`.
- The model cannot select Python/JavaScript imports, shell commands, filesystem paths, network targets, process arguments, postprocessor code, or arbitrary API/script execution.

### Model Router function calling

- `Router.call_tool_turn()` admits strict structured messages and context-filtered function descriptors, reserves budget durably for every model round, applies the secret guard, validates usage, normalizes streamed fragments, and rejects malformed arguments, unknown tools, duplicate/repeated call IDs, and excessive calls.
- Assistant tool calls and tool results remain bound by provider call ID across bounded rounds.
- `Router.call_external_provider()` is the required boundary for non-model provider operations. It applies strict-JSON and secret validation, durable admission, byte accounting/bounds, and hash-only started/succeeded/failed audit records. It reports zero external USD when the provider supplies no price instead of inventing token pricing.
- Z.AI function-call translation supports structured history and streamed tool-call fragments. Deterministic fake providers cover every test path.

### Trustworthy research

- Registered capability-gated tools: `web.search`, `web.read`, `research.extract_candidate_facts`, and `research.compare_sources`.
- The live `ZAIResearchProvider` requires both `ZAI_API_KEY` and a real governed `Router`; search, redirect verification, and reader transport cannot bypass Router governance.
- Reader policy requires public HTTPS at every DNS/redirect hop, a request-anchored verified redirect chain, supported text MIME, bounded bytes/text, bounded time, and script-free extraction. Private, loopback, link-local, metadata, file, and unsafe redirect destinations fail closed.
- Search metadata includes query, title, canonical URL, domain/source, snippet, optional publication time, retrieval time, content hash, and request ID.
- Retrieved material is always `untrusted`; extracted facts are `candidate`, claim-cited, and `geometrically_verified=false`. Conflicting datasheet values produce `conflict_requires_clarification` rather than silent selection.
- Official provider contracts used: Z.AI Web Search and Z.AI Web Reader. Tests inject fake transports and a fake resolver.

### Immutable engineering workspace core

- A content-addressed artifact store publishes atomically, refuses unsafe roots/symlinks, reads through one non-following file descriptor, verifies size and SHA-256 on the bytes actually consumed, and never exposes paths in model results.
- Static-stress, render, and CAM handlers checkpoint generation/cancellation before and after publication. Tests prove stale/cancelled work cannot publish a successful final result and path swaps cannot replace verified content.
- The contained executor accepts only fixed absolute host-owned argv, a private absolute workspace, and proven resource/no-network/filesystem-write enforcement. It owns process-group timeout/termination and bounded output.

## Tools 37–45

Every descriptor uses namespace `lattice.cad_tools.v1` and version `1.0.0`.

| # | Tool ID | Capability | Risk | Containment | Timeout | Contract and evidence |
| ---: | --- | --- | --- | --- | ---: | --- |
| 37 | `stress.static` | `fea.gmsh_calculix` | analysis | contained | 300 s | Real Gmsh tetrahedral mesh plus CalculiX solve; explicit material, geometric selectors, fixed/displacement constraints, forces/pressure/gravity, mesh quality, displacement/stress/strain/reactions/convergence, conditional factor of safety, and eight hash-bound artifacts. |
| 38 | `render.scene` | `render.technical` | analysis | none | 120 s | Deterministic offline CPU technical PNG from hash-bound STL/local PNG decals, explicit material/light/environment/camera, transparency, framing/nonempty validation, and scene provenance. |
| 39 | `cam.face` | `cam.neutral_planning` | manufacturing | none | 120 s | Parallel/zigzag passes, stepover, allowance, and safe lead-in/out. |
| 40 | `cam.adaptive_2d` | `cam.neutral_planning` | manufacturing | none | 120 s | Bounded engagement, ramp/helix entry, stepdown/optimal load, islands/fixtures, and explicit rest references. |
| 41 | `cam.pocket_2d` | `cam.neutral_planning` | manufacturing | none | 120 s | Islands, offset/spiral paths, depth levels, finish allowance/pass. |
| 42 | `cam.contour` | `cam.neutral_planning` | manufacturing | none | 120 s | Inside/outside computer compensation, leads, tabs, multiple depths, finish allowance/pass. |
| 43 | `cam.bore` | `cam.neutral_planning` | manufacturing | none | 120 s | Circular/helical interpolation, diameter/depth/pitch, allowance, finish pass, and tool suitability. |
| 44 | `cam.drill` | `cam.neutral_planning` | manufacturing | none | 120 s | Spot/drill/peck/tap/ream cycles only when machine/post support them, deterministic ordering, retracts, and safe neutral post output. |
| 45 | `cam.simulate` | `cam.voxel_simulation` | analysis | none | 300 s | Deterministic bounded voxel replay with stock removal, cutter/holder/fixture collision, gouge/remainder, rapid/feed/plunge distinction, envelope/retract checks, path/time assumptions, JSON evidence, and local SVG. |

Tool 37 publishes results, visual fields, evidence, mesh, solver deck, FRD, DAT, and STA artifacts. Tool 38 publishes technical PNG plus scene provenance. Tools 39–44 publish canonical neutral TPIR plus statically allowlisted neutral G-code. Tool 45 publishes canonical simulation JSON plus deterministic script-free SVG.

CAM planning descriptors do not require preapproval merely to create planning evidence. Their result schema permanently requires `approval_state=unapproved` and `machine_ready=false`; the workspace also records `human_manufacturing_approval_required=true`. G-code existence and a clean simulation are not manufacturing approval, machine readiness, or safety certification. A separate human-owned promotion/execution boundary is intentionally absent.

## Tool-loop and data limits

| Boundary | Default | Hard/configured bound |
| --- | ---: | ---: |
| Model tool calls per turn | 8 | 0–64 |
| Model/tool rounds | 4 | 1–16 |
| Whole loop wall time | 60 s | greater than 0, at most 600 s |
| Model-visible tool schemas | 16 | 1–64; caller must narrow context if exceeded |
| Descriptor timeout | 10 s | greater than 0, at most 300 s |
| Descriptor retries | 0 | 0–2; only connection/timeout failures are retryable |
| Tool result envelope | — | 65,536 bytes |
| Artifact/event refs per result | — | 32 artifacts / 64 events |
| Individual artifact | — | 64 MiB |
| External provider request/response | — | 65,536-byte request / at most 2,000,000-byte response |
| Research query/results | 1,000 chars / 20 | at most 50 results by policy; tool schema exposes at most 10 |
| Reader document | 1,000,000 bytes / 250,000 chars | hard provider ceiling 2,000,000 bytes; at most 5 redirects |
| CAM plan | — | 64 operations / 100,000 motions |
| CAM fixtures/tools/holes | — | 128 / 128 / 1,024 |
| CAM simulation grid | — | 2,000,000 voxels |

The generic runtime timeout regains control and suppresses stale output, but cannot safely terminate arbitrary in-process code. Any handler that launches a solver must own its contained subprocess/process group and honor cancellation; the supplied static-stress adapter does so.

## Provider and capability contracts

- **Registry:** provider handlers are host-owned callables. Automatic global discovery requires an exact allowlist before import; unknown, missing, duplicate, or mismatched providers fail closed.
- **Router:** every model round and external research operation is durably admitted and audited. No provider call is authorized outside Router.
- **Research:** live search/reader requires `ZAI_API_KEY`, public network access, DNS resolution, and the documented Z.AI endpoints. Default provider timeout is 20 seconds and response size is capped at 2 MB. Keyless construction fails before network access.
- **Static stress:** capability requires absolute host-owned `gmsh` and `ccx`/`calculix` executables plus proven containment with resource limits, network enforcement, and filesystem-write enforcement. This host lacked both binaries, so the real solver smoke truthfully skipped; deterministic solver fixtures and the independent analytical oracle passed. Install/check guidance is in `docs/cad-tools/workspaces/static-stress.md`.
- **Render:** `render.technical` needs no external binary, GPU, browser, or network. The optional photoreal capability is not implemented and fails explicitly; technical rendering is never relabeled as photoreal.
- **CAM:** `cam.neutral_planning` and `cam.voxel_simulation` need no executable or arbitrary plugin. Host composition must inject an immutable catalog whose machine, material, tool, and postprocessor IDs, versions, and full digests match exactly. The initial postprocessor is code-owned and allowlisted. Unknown definitions or unsafe motion fail closed.
- **DFM:** `lattice-dfma` is a declared engineering-workspaces dependency. Only explicit material, tolerance, represented operation/setup, standard-tool, and matching simulation facts are passed. Missing facts stay `not_evaluated`; unavailable integration and execution errors remain distinct. Shop capability, feeds/speeds, cost, worker safety, complete setup count, assembly effects, and approval are not inferred.

## Representative chain proofs

- Research datasheet -> two hash-bound documents -> cited candidate dimensions -> conflicting `4 mm`/`5 mm` values -> clarification required: `packages/research-tools/tests/test_tool_provider.py`.
- Sketch -> extrude -> holes -> measure, and assembly -> drive -> interference, using Goal 3 sentinel fixture providers and generation/hash-bound artifacts: `packages/tool-runtime/tests/test_representative_chains.py`.
- Part -> real-backend static-stress fixture -> parsed results/evidence, plus independent `100 x 10 x 10 mm`, `100 N` cantilever oracle (`0.190476 mm`, `60 MPa`, `100 N`, `10000 N.mm`, FoS `4.1667`): `packages/engineering-workspaces/tests/static_stress/test_static_stress.py`.
- Model -> deterministic technical render -> validated PNG and provenance: `packages/engineering-workspaces/tests/test_render_tool.py`.
- Part/stock -> pocket -> contour -> drill -> neutral TPIR/G-code -> runtime simulation -> JSON/SVG evidence: `packages/engineering-workspaces/tests/test_cam_operations.py` and `test_cam_provider.py`.
- Goal 3 fixture descriptors 1–36 plus real engineering descriptors 37–45 -> exactly one versioned descriptor per number 1–45: `packages/engineering-workspaces/tests/test_provider.py`.

## Verification

The exact gates ran from a committed `git archive` at `/tmp/lattice-goal08-verify.iPX8WE`, isolating verification from the shared dirty checkout and forbidden `uv.lock` mutation.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-08-cargo \
  LATTICE_MODEL_GOVERNANCE_DIR=/tmp/lattice-goal-08-governance \
  uv run ruff check \
  packages/model-router packages/virtual-cad \
  packages/tool-runtime packages/research-tools \
  packages/engineering-workspaces
```

Result: exit 0, `All checks passed!`.

```sh
env -u ZAI_API_KEY -u ANTHROPIC_API_KEY -u OPENAI_API_KEY \
  CARGO_TARGET_DIR=/tmp/lattice-goal-08-cargo \
  LATTICE_MODEL_GOVERNANCE_DIR=/tmp/lattice-goal-08-governance \
  uv run pytest -q \
  packages/model-router packages/virtual-cad \
  packages/tool-runtime packages/research-tools \
  packages/engineering-workspaces
```

Result: exit 0; 218 passed, 1 skipped. The skip is only the capability-gated live solver smoke: `missing required executable(s): gmsh, ccx/calculix`.

The keyless suite includes an explicit assertion that a missing research key fails before `urllib.request.urlopen`, and all provider paths use injected fake transports. The universal registry and every representative chain above passed in the same gate.

## Goal 8 commits

- `3429a1e` `feat(research): add cited web search and reader`
- `7a91f25` `feat(tools): add governed function execution runtime`
- `fd4c07b` `feat(research): register governed research tools`
- `f5d741b` `fix(tools): harden provider and artifact boundaries`
- `180039e` `feat(workspaces): add governed artifact and containment core`
- `13ffa2a` `fix(research): govern providers and bind evidence`
- `a5a0fa7` `chore: restore research commit scope`
- `faf3c15` `test(tools): prove representative fixture chains`
- `a68d80f` `feat(simulation): add static stress solver adapter`
- `2eb5c5a` `feat(render): add material and lighting pipeline`
- `4f0b9b3` `fix(workspaces): tighten artifact and capability reads`
- `e7634e7` `feat(cam): add machining operations and stock simulation`
- `979e179` `feat(workspaces): compose engineering tool provider`
- `47aef1c` `docs(router): document governed provider calls`
- Handoff: the commit containing this file.

Scope-repair note: `13ffa2a` accidentally included already-staged concurrent assembly files. `a5a0fa7` immediately restored the commit to Goal 8 research scope through a normal reversible commit, without rewriting history, and restored the concurrent bytes for their owner; they later landed independently as `586a62c`. Final Goal 8 owned paths and index are clean.

GOAL 08 COMPLETE
