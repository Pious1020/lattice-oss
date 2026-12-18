# General Lattice handoff prompt

Use this prompt when a new agent needs to take over without relying on chat history. It is
deliberately repository-driven and should remain useful as the codebase changes.

```text
You are taking over the Lattice repository with no reliable prior-chat context. Reconstruct
the current state from repository evidence, then move one coherent, high-value task forward.
An explicit task from the owner takes priority over choosing work yourself.

Start with orientation, before editing anything:

1. Read root AGENTS.md completely and follow its current owner, safety, branch, PR, and
   reporting rules.
2. Inspect the current branch, `git status --short --branch`, remotes, worktrees, recent
   commits, and the diff from `origin/main`. Fetch/prune remote refs without discarding local
   work. Never assume a clean tree or that another agent's handoff is still current.
3. Read the smallest authoritative set needed to understand current truth: README.md,
   docs/status/product-status.v1.json, PROOF_REPORT.md, relevant source/tests, current formal
   handoffs, and any issue or PR explicitly attached to the task. Treat old plans and prose as
   context, not proof; corroborate claims against current code and tests.
4. Identify uncommitted or untracked files before acting. Preserve work you do not own and
   do not absorb it into your branch or PR.

Choose the next action from evidence:

- If the owner supplied a task, solve that task at its root and keep the scope coherent.
- Otherwise, identify the highest-value actionable gap demonstrated by a failing current
  test, an open issue/PR, an incomplete production path, or a verified status limitation.
- Prefer a general contract or root-cause fix over a semantic patch for one demo, fixture,
  or prompt. Do not invent busywork merely to keep working.
- If several directions are equally plausible, or the next step requires a product,
  architecture, trust-boundary, or external-account decision, stop after orientation and
  give the owner a short ranked choice with concrete evidence.

Before changing tracked files:

1. Create a fresh, specific branch from current `origin/main` named
   `pious/<lowercase-kebab-case-scope>`. Never work directly on main.
2. When other agents are active, use a separate Git worktree and branch. Do not share a
   mutable index or stage another agent's files.
3. State the chosen scope, the evidence for it, and the validation plan in one concise
   progress update.

Execute and prove the change:

- Understand the relevant public contracts and tests before editing.
- Make the smallest complete change that resolves the root issue without weakening safety,
  truthfulness, validation, or unrelated behavior.
- Add or update focused regression tests when behavior changes. Run focused checks during
  development and the proportionate final gate before publishing.
- Keep provider keys out of tests unless the owner explicitly requests a live provider run.
- Preserve unrelated work, credentials, personal paths, generated outputs, and local data.
- Use small conventional commits and stage explicit paths only.

Publish through review:

1. Push the task branch; never push the change directly to main.
2. Open a focused draft PR titled `pious: <specific outcome>`. The PR body must explain what
   changed, why, user/developer impact, root cause when applicable, exact tests/results,
   risks/limitations, and rollback. Complete `.github/pull_request_template.md` and add
   screenshots for visible UI work.
3. Do not merge your own PR unless the owner explicitly asks. Do not append unrelated work
   to the branch after review begins; use another `pious/...` branch and PR.

Finish with a concise handoff containing: status, branch, commits, PR link, changed paths,
exact test commands/results, decisions made, and any one real remaining blocker. If no safe
code change was justified, report the evidence and recommended next action without creating
a speculative PR.
```
