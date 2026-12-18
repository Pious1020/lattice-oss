# Integration sentinel runbook

Use this runbook when one Codex goal or session is responsible for integrating
commits produced by other goals.

## Failure mode

Codex goal continuation is turn-driven. A filesystem change or new Git commit
does not enqueue a turn for a waiting goal. Marking the integration sentinel
`blocked` stops its automatic continuation, so a sentinel that is waiting for a
marker or commit can remain abandoned after that prerequisite lands. The marker
is evidence, not a callback.

## Assign wake-up ownership

Before producers start, name exactly one watcher: either the sentinel itself, a
parent agent, or a scheduled automation. Record:

- the sentinel session ID and integration ref;
- every required marker path and producer;
- the expected commit or the rule for reading it from the marker;
- the polling interval and deadline; and
- the manual resume command below.

The watcher owns polling and resumption until the sentinel completes or an
explicit handoff names a replacement. Do not mark a sentinel `blocked` merely
because a live dependency is progressing. Keep the goal active, do independent
work, or let the named parent/watch mechanism schedule another check. Reserve
`blocked` for a genuine impasse in which the same condition has repeated for at
least three consecutive goal turns and no meaningful progress is possible.
When the condition becomes true, the parent must explicitly send a follow-up
turn or run the manual resume command; the repository cannot do this itself.

Poll only the declared marker and commit conditions at a bounded interval; do
not use a busy loop, long shell `sleep`, or an unattended PTY. For each marker,
verify the equivalent of:

```bash
test -f <marker-path>
git ls-files --error-unmatch -- <marker-path>
git cat-file -e <integration-ref>:<marker-path>
git cat-file -e <producer-commit>^{commit}
git merge-base --is-ancestor <producer-commit> <integration-ref>
```

## Exact resume condition

Resume only when every required marker passes this checklist:

- the marker is tracked on the integration ref, not merely present as an
  untracked working-tree file;
- it declares completion and identifies the producer commit, or unambiguously
  defines it as the commit containing the marker;
- that commit exists and is reachable from the integration ref;
- it records the producer's owned paths, exact verification commands and
  results, and any unresolved integration notes;
- the producer has stopped or explicitly transferred ownership; and
- `git status --short` and `git diff --cached --name-only` show no conflicting
  staged work in paths the sentinel must integrate.

Unrelated dirty files may remain in the sentinel's dedicated worktree. Inventory and
preserve them, but never place another active agent in that mutable worktree or share its
Git index. Concurrent producers and sentinels use separate branches and worktrees under the
root `AGENTS.md` workflow.

From the repository root, manually resume a stopped sentinel with:

```bash
codex resume <SENTINEL_SESSION_ID> \
  'Resume the integration sentinel. All recorded prerequisite markers are tracked and their commits are reachable from the integration ref. Reinspect HEAD, status, the index, and the markers; then run the recorded integration gate. Preserve unrelated work and stage only explicit owned paths.'
```

The resumed sentinel must recheck the condition itself. The resume message is a
wake-up signal, not proof that the prerequisites are valid.

## Stale watcher and process cleanup

Before resuming, inspect any recorded watcher PID, lock, or session. Terminate
only a process that this orchestration started and that is proven stale:

```bash
ps -p <pid> -o pid=,ppid=,etime=,command=
kill <pid>
```

Remove a PID or lock file only after confirming its owner is gone. Do not use
broad `pkill`/`killall`, remove an unknown lock, or leave duplicate sentinels
running. If ownership is uncertain, stop and hand the evidence to the parent.

## If the sentinel already stopped

1. Reconstruct its session ID, objective, owned paths, markers, and integration
   gate from the parent or durable handoff.
2. Verify the exact resume condition and clean up only proven-stale watcher
   processes.
3. Run the manual resume command above.
4. If the session cannot be resumed, start one replacement sentinel from the
   original objective and handoff only after proving no live sentinel still owns
   the task. Record the replacement session ID and watcher owner.

Do not create or edit a producer marker to make recovery appear ready.

## Final sentinel checklist

Before marking the sentinel complete:

- recheck every marker and commit against the current integration ref;
- run and record the exact combined integration and lint gates;
- inspect the working tree and index, preserving unrelated changes;
- stage only explicit owned paths, for example
  `git add -- <path-one> <path-two>`, never `git add .` or `git add -A`;
- inspect `git diff --cached --name-only` before committing;
- record the integration commit and final test results in the handoff/marker;
  and
- stop the watcher and release only its known lock.

If a genuine blocker remains, report the exact missing condition, watcher
owner, session ID, and copy-ready resume command before marking the goal
`blocked`.
