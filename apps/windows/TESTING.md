# Windows 11 x64 cofounder test checklist

Run this checklist on a physical, fully updated Windows 11 x64 system. CI's
`windows-2025` host proves MSVC build/test/package behavior on Windows Server;
it does not prove a Windows 11 desktop, GPU, file picker, Explorer, keyboard, or
accessibility experience.

Use `PASS`, `FAIL`, `BLOCKED`, or `NOT IMPLEMENTED` for every checkbox. Never
turn a skipped or unavailable behavior into a pass. Stop after a crash or data
loss, preserve the package and sanitized evidence, and report the first failing
step.

## Test record and preflight

- [ ] Record tester/date, Windows edition and OS build, x64 CPU, RAM, GPU and
  driver, monitors, scale factor(s), keyboard layout, and accessibility tools.
- [ ] Record the Actions run URL, artifact name `lattice-windows-dev-x64`, and
  all six values from `VERSION.txt`. Confirm `target=x86_64-pc-windows-msvc`,
  `profile=release`, and `kind=internal-development`.
- [ ] In that Actions run, confirm the complete viewport suite, callback
  contract, viewport Clippy, and `wgpu_offscreen --nocapture` steps passed.
  Record the backend and coarse device class printed by the offscreen smoke.
  That diagnostic comes from its independently requested native adapter; the
  callback step proves real egui-wgpu offscreen mechanics. Neither step launches
  an eframe window/surface, so do not count them as the presentation/DPI checks
  below.
- [ ] Extract into a new local directory. Confirm the package contains exactly
  `lattice-windows.exe`, `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`,
  `README.txt`, `PREREQUISITES.txt`, `Launch-Lattice.cmd`, `TESTING.md`, and
  `VERSION.txt`.
- [ ] Confirm the x64 Visual C++ Redistributable and current vendor GPU driver
  prerequisites. Do not install Python, Rust, or a provider credential to run
  the package.
- [ ] From PowerShell in the extracted directory, start a sanitized session log:

  ```powershell
  & .\Launch-Lattice.cmd 2>&1 |
    Tee-Object -FilePath (Join-Path $env:TEMP 'lattice-windows-session.log')
  ```

- [ ] Confirm one useful Lattice window opens without a console panic. Exercise
  100%, 150%, and (if available) 200% display scale. Text must remain legible;
  controls must not overlap or disappear without a named way to restore them.
- [ ] Launch once with `--fixture`. Confirm the permanent high-contrast
  `FIXTURE DATA - NOT BACKEND` banner, then close it. Do not use fixture results
  for the remaining backend or truth checks.

## Backend limitation and ownership

The repository-local Python API cannot yet start natively on Windows because
history/persistence uses POSIX `fcntl` and worker containment uses POSIX process
groups. This is a known prerequisite, not a successful local-start path.

- [ ] With nothing listening at the configured address, launch normally.
  Confirm startup remains responsive, makes no generation submission, and says
  that the backend is offline/unavailable without claiming a provider failure,
  an app-owned backend, or a successful connection.
- [ ] Start the tested API separately on a supported POSIX environment. If it
  runs in WSL/a container/on another host, explicitly forward or expose it to
  the configured address (`http://127.0.0.1:8000` by default). Record the API
  source commit, address, process/container identifier, and its sanitized log.
- [ ] Launch Lattice and confirm the connection label is **Connected - external
  backend**. Startup may health-check/list only; verify the backend received no
  Create, retry, refinement, assistant-send, or cancellation request.
- [ ] Close and reopen Lattice. Confirm the external backend has the same
  process/container identity and still answers health requests. Any app claim
  that this backend is app-owned, or any attempt to stop it, is a failure.
- [ ] Open the Windows CI log for the same commit and confirm
  `windows_job_is_kill_on_close_and_reaps_fast_descendant_tree` passed. This is
  the synthetic proof that a future app-owned Windows child and fast descendant
  are assigned to a kill-on-close Job Object and reaped; it does not erase the
  current Python startup limitation.

## Offline STL and project ownership

- [ ] Stop/disconnect the backend. Import a known-good, modest-size STL with
  **Import STL...**. Confirm it appears as one new local-only version, the Stage
  summary/geometry matches the file, and Evidence explicitly says no backend
  checks or package exist.
- [ ] Repeat by dragging a second valid STL onto the Stage. Confirm it is a
  single transactional replacement, not a partial mix of both models.
- [ ] Try an empty, malformed/truncated, and over-256-MiB `.stl`, then cancel a
  picker. Confirm the last valid model and selection remain unchanged and the
  error names the applicable limit or cause.
- [ ] While still offline, orbit, pan, zoom, Fit, Isometric, Front, Top, Right,
  selection, and Wireframe must act on the visible model without a network
  submission. Resize/minimize/restore and move between monitors/scales; the
  model must remain usable and correctly sized.
- [ ] In a parent-folder Explorer search, select two visibly distinct,
  known-good local STL files and drop them onto the Stage together in one
  gesture. Duplicate filenames from different folders are a useful identity
  probe. Confirm one transactional two-mesh scene, both render, and selecting
  each in turn reports the corresponding object. Keep one mesh selected, start
  a slower in-bounds valid replacement, then immediately supersede it with a
  malformed STL drop. Confirm the stale first replacement and failed second
  replacement leave both prior meshes and that exact selection unchanged.
- [ ] Save as a new `.latticewin` project. Confirm the extension is added, the
  file is valid bounded JSON, no sibling temporary file remains, and it contains
  no credential or attachment bytes. Close/reopen it and verify project name,
  local version, selection, pane sizes/visibility, Forge draft, camera, and
  wireframe restore without inventing backend evidence.
- [ ] Create **New**, then reopen the saved project. Confirm the workspace
  changes while the persisted project identity and authored local state remain
  stable. Windows must not overwrite or masquerade as a macOS
  `.latticeproject` package.

## Create, attachments, chat, refine, and retry

Reconnect the external test backend and retain its request log. Use unique text
for each explicit intent so submissions can be counted exactly.

- [ ] Enter a general brief, add one supported small attachment, then add the
  same bytes again under another name. Confirm hash deduplication and that no
  attachment bytes upload before an explicit **Create** or chat **Send**.
- [ ] Exercise the exact attachment limits: at most 8 items, 5 MiB per item, and
  20 MiB total, plus unsupported-type and unsafe-name rejection. Rejection must
  preserve the accepted draft/attachments, name the limit, and make no request.
  Do not place private data in fixtures.
- [ ] Click **Create** once. Confirm exactly one accepted submission/request,
  correct brief/starting point/attachment bytes, and one new run. The draft may
  clear only after matching acceptance; double-clicking or repainting must not
  duplicate the request.
- [ ] While a run is accepted/queued/running, close/reopen a pane, resize, and
  select an older version. Late events may update their matching run/cache but
  must not replace the current selection, Stage model, or draft.
- [ ] Send one chat message with and without an attachment. Confirm the
  transcript preserves user/assistant/system roles, authoritative status and
  ordering, and that capability/provider/search/reader absence is shown as
  unavailable rather than success. Reconnect/replay must not duplicate events;
  the persisted transcript remains bounded to 2,000 messages.
- [ ] Start an assistant turn and press **Stop** once. Confirm one real assistant
  cancellation request and an honest terminal/uncertain result. This must not
  imply classic run cancellation. **Stop Watching** on a classic run must stop
  local observation, send no cancellation POST, and say the server may continue.
- [ ] Apply one typed boolean, number, and string refinement to the exact
  selected run/generation. Confirm each changes only after an explicit action.
  Exercise a stale/409 parent: preserve edits, reselect/reload the parent, and
  make no automatic retry.
- [ ] After one accepted Create, use **Retry identical**. Compare the backend
  capture: brief, starting point, and accepted attachment bytes must be exact;
  only IDs/timestamps may differ. Restart the app and confirm session-only retry
  bytes are no longer promised.

## Run truth, evidence, history, save, and reveal

- [ ] For prepared backend scenarios, record the exact displayed state for
  Passed, Finished without pass, Needs attention, Partial, Refused, Failed,
  Timeout, Unsupported, No model, and monitoring/recovery failure. Finished
  must never imply Passed; geometry, checks, package, physical validation, and
  human release must remain separate claims.
- [ ] Independently fail parts, checks, report, artifacts, package, and history
  requests one at a time. A failed or unavailable projection must retain valid
  siblings and show its own sanitized reason; no blank pane counts as truth.
- [ ] Switch quickly between two runs while delayed evidence/artifact responses
  arrive. Verify run, generation, transfer, and selection identity prevent stale
  data or bytes from becoming visible/savable.
- [ ] Inspect History overview/log/branches/commit/compare/merge preview. Record
  active branch and commit, object format and exact 40- or 64-hex OID length,
  authored-state hash, conflicts, and `requires regeneration`. Derived evidence
  must not be presented as authored state; preview must not publish a merge.
- [ ] Create one valid branch from an explicitly selected commit, then try an
  invalid/conflicting name. The successful branch must use the exact requested
  base; rejection must be structured, preserve current history, and not retry.
- [ ] Restore a known commit. Confirm it creates a fresh branch/run rather than
  rewinding history and marks old geometry/evidence/approval invalid until
  regenerated.
- [ ] Save a known remote STL/artifact to a new destination. Hash the source and
  saved bytes with `Get-FileHash -Algorithm SHA256`; they must match. Cancel and
  overwrite/error paths must not leave partial destination or sibling temp files.
- [ ] Use **Reveal** on the saved file. Explorer must select that exact file (not
  merely open an unrelated directory). Reveal must remain unavailable for an
  unsaved cache entry and must never claim that bytes were saved when they were
  not.

## Accessibility and shutdown

- [ ] Navigate without a mouse through New/Open/Save/Import, Design Map, CAD
  Stage, Evidence tabs, Forge/chat, pane Hide/Show, viewport controls, and every
  enabled action. Focus must be visible; disabled actions must expose an
  understandable unavailable reason.
- [ ] With Windows Narrator, confirm the window, named panes, connection/truth
  status, primary controls, selected version, transcript roles, and structured
  Stage mesh/triangle summary are announced meaningfully. Record any unlabeled
  or unreachable control exactly.
- [ ] Close Lattice while idle, during polling, during an assistant stream, and
  during a transfer (fresh launch each time). The window and
  `lattice-windows.exe` must exit promptly, no crash/panic appears, external
  backend identity survives, and no partial save or orphan owned process remains.
- [ ] Reopen the saved project after each forced timing case. It must either show
  the last complete atomic state or an actionable recovery error, never silently
  publish partial/corrupt state or call an interrupted run Passed.

## Required report

Attach one concise report containing:

- the preflight machine/build record and each checkbox result;
- exact reproduction steps, expected result, actual label/message, and whether
  the issue reproduces after a clean restart;
- artifact `VERSION.txt`, relevant project/run/generation/turn IDs, backend
  source commit/address/ownership, request counts, and hashes where applicable;
- screenshots for layout/truth issues and sanitized app/backend/Actions logs;
- confirmation that logs were reviewed for credentials, private paths, and
  private design content before sharing; and
- a final truth statement: **developer smoke only** or the exact blocker. Never
  report this checklist as production release, physical validation, or human
  approval.
