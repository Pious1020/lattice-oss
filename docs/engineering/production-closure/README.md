# Universal engineering production closure

This directory is the durable, fail-closed control surface for the owner’s
production-closure mission. It is not a completion report.

## Current truth

- The canonical owner brief is bound by full-document SHA-256
  `3caa054de471b0ee7f4e558226954c8b724b3a76a3c4b828050cebb797ca71e8`.
- Mission scope starts at source line 3. The workspace-location preface is
  intentionally outside product scope so no personal filesystem path is retained.
- The ledger contains 408 exact source blocks across 24 sections. Their line-bound
  text reconstructs scope SHA-256
  `0707ed9525c87ef19a415354dd3b2c66bb1e42b8d8866b893c461177b262ec03`.
- All 408 clauses start at `represented`; all 408 remain incomplete.
- Three clauses carry the same proven external commercial blocker: GitHub Actions
  cannot start until repository billing or spending configuration is corrected.
- Their two shared evidence IDs resolve to the original baseline observation
  and a fresh production-closure-head observation of the same external failure;
  duplicate clause references do not manufacture extra evidence.
- No other clause is labeled externally blocked. In particular, unimplemented
  software work is not relabeled as specialist, physical, or human work.
- Four section rollups reference retained author-controlled local execution
  receipts for partial implementation work. They remain `represented` because
  their broader dependent clauses and independent/live evidence are incomplete.

The machine-readable authority is
`scope-closure-ledger.v1.json`, validated by
`contracts/scope-closure-ledger.v1.schema.json` and the
`design_state.ScopeClosureLedger` runtime model. A caller cannot store `complete`
or `supported`. Completion is reconstructed from ordered evidence states,
dependency closure, exact references, external blockers, and content-bound
receipts. Every evidence ID must resolve through the ledger’s artifact catalog,
and receipt hashes must match those catalog artifacts in exact order.

## Regeneration

Use the original owner brief without copying its local path into the repository:

```bash
uv run --package lattice-api python \
  scripts/generate_scope_closure_ledger.py <owner-brief.txt> \
  --timestamp 2026-07-27T03:05:24Z
```

The generator rejects CRLF input, missing nonblank lines, source-range overlap,
hash drift, unstable IDs, dependency cycles, and noncanonical evidence promotion.
It only emits `represented` clauses. Promotion is a separate reviewed operation
and requires exact execution evidence plus a completion receipt.

Regenerate the JSON Schema after contract changes:

```bash
uv run --package lattice-api python scripts/generate_scope_closure_contract.py
```

Validate the ledger and its derived decision:

```bash
uv run --package lattice-api python -c \
  'from pathlib import Path; from design_state import load_scope_closure_ledger; p=Path("docs/engineering/production-closure/scope-closure-ledger.v1.json"); d=load_scope_closure_ledger(p).reconstruct_completion(); print(d.model_dump_json(indent=2))'
```

## Promotion rule

A clause may advance only when its production entry point, repository-relative
code/schema/UI/test/artifact/document references, execution evidence, required
independent actor, and applicable live/physical/authority evidence are present.
The receipt must bind the exact source clause, repository remote and commit,
repository tree, program, configuration, toolchain, evidence IDs, evidence hashes,
and independent actor. Dependencies must already reconstruct as complete.

External blockers are not receipts and never complete a clause.
