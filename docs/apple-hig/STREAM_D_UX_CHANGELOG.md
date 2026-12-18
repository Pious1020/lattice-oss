# Stream D UI/UX changelog

This change is presentation-only. It does not change CAD authoring,
verification, kernel, model routing, or server truth. The macOS decisions use
the repository's `MACOS_DESIGN_REFERENCE.md` and Apple's current Human
Interface Guidelines; Windows uses the same brand tokens with familiar Fluent
desktop density, resizable panes, tooltips, and keyboard-accessible controls.

## Brand and visual system

- Added one native token layer per app for the exact marketing sources:
  `#F7F5F2`, `#14120F`, `#B5651D`, `#3B3530`, `#8A8175`, `#FFF4E8`, and
  `#FFE9D6`. Type, spacing, radii, borders, elevation, state colors, and motion
  durations now come from those layers. This implements HIG §9 consistency
  and the Color guidance to use color sparingly and consistently.
- The exact copper is used for focus, selection, progress, and primary action
  emphasis. Normal-size accent text uses an appearance-aware accessible
  companion; text on copper uses a dedicated near-black token with WCAG AA
  contrast. This implements HIG §§9–10 contrast and non-color state cues.
- Light and Dark appearances remain explicit in both token layers. macOS keeps
  native AppKit materials for navigation/control layers; Windows includes an
  in-app Light/Dark switch using the same semantic roles. This implements HIG
  §3 materials and §10 appearance acceptance criteria.

## macOS changes

| Surface | Change | HIG basis |
| --- | --- | --- |
| Project Hall | Rebuilt the launcher around three clear, descriptive choices and a calm Recent Projects area. Successful New, Import, Open, and recent-project choices dismiss the Hall. Reopen raises an existing document instead of placing a chooser over it. | §1 Purpose/Simplicity, §2 window anatomy, §4 file management, §8 modality |
| Document workspace | Preserved native split-view roles and made the viewport the dominant content layer. Removed duplicated camera commands plus redundant title/status toolbar items that collapsed into stray glass pills at practical window sizes. | §§2, 5, 6 |
| Viewport | Added one compact Fit / Standard View / Wireframe group over the Stage, disabled-state explanations, and a guiding empty state that teaches orbit, pan, zoom, local STL import, and the explicit Assistant path. | §5 pointing, feedback, discoverability; §6 command parity |
| Assistant | Rebuilt the inspector as a conversation-first surface with aligned message bubbles, compact prompt cards, one bordered composer, icon actions, a clear send affordance, and `/search`, `/attach`, and `/help` commands. `/search query` maps to the existing governed per-turn search permission and remains unavailable rather than faked when the runtime does not advertise typed search events. Clarifications retain a nonblank fallback and direct recovery wording. | §7 generative AI, §8 inline errors, §10 keyboard/VoiceOver |
| Turn status | Added a single cost / progress / ETA cluster. It is determinate only with a known step total, indeterminate otherwise, hedges ETA, uses tabular figures, respects Reduce Motion, and collapses to cost / elapsed / outcome on completion. | §7 truthful AI state, §8 progress indicators, §9 motion and numeric alignment |
| Inspectors | Kept native forms/lists while aligning the segmented tab control, role labels, values, empty states, dates, units, and monospaced measurements. | §§4, 7, 9 |
| Settings and Help | Added branded but native headers, aligned fields, semantic feedback, scannable task sections, and legible shortcut rows. | §§1, 6, 9, 10 |

### Turn-data wiring status

The status UI and GLM 5.2 cost calculation are **wired, pending real
usage/step data from Stream A.** The production contract leaves missing token,
step, and timing values unknown and displays `—` / `estimating…`; it never
invents spend or percentage. Deterministic fixtures supply a local presentation
feed so active, indeterminate, determinate, completion, failure, Light/Dark,
and Reduce Motion states are testable now. The calculation uses $1.20/Mtok
input plus $4.10/Mtok output and accepts an additive cost for other model
steps, such as vision inspection.

## Windows changes

- Replaced the blue/charcoal debug palette with a single light/dark brand
  token module and Fluent-like control metrics, warm surfaces, subtle borders,
  copper selection/progress, and semantic success/warning/failure colors.
- Renamed and reorganized the bottom area as Assistant with separate Design
  brief and Conversation columns, plain-language role/status labels, no raw
  epoch timestamps, a calm final status summary, and honest unknown active
  values.
- Shortened Git/run identifiers in the primary inspector and retained their
  exact values in tooltips, normalized dates, raised default text/control
  sizes, increased the Assistant pane's default breathing room, and added
  explanations to unavailable file, evidence, artifact, package, and viewport
  controls.
- Added deterministic dark workspace/history, light workspace, and light
  Settings snapshots plus accessibility-tree assertions.

These changes apply the macOS reference's cross-platform principles—purpose,
agency, responsibility, familiarity, flexibility, simplicity, and craft—using
Windows conventions instead of imitating AppKit.

## Screenshot proof

- macOS before: `apps/macos/proof/stream-d/before/macos/`
- macOS after: `apps/macos/proof/stream-d/after/macos/`
- Windows before: `apps/macos/proof/stream-d/before/windows/workspace.png`
- Windows after: `apps/macos/proof/stream-d/after/windows/` and the canonical
  deterministic snapshots in `apps/windows/tests/snapshots/`

The macOS set covers Project Hall, empty and active documents, the Design Map,
viewport, Assistant, Details/Evidence/History routes, Settings, Help,
attachments, search, clarification, active progress, success, warning,
offline, reconnect, stale-event, narrow-window, large-text, Light, Dark, and
history operation/conflict states.

The review follow-up adds `assistant-chat-redesign-dark.png`,
`assistant-conversation-dark.png`, and `assistant-slash-commands.png` to show
the conversation layout, message hierarchy, and slash-command menu directly.

## Validation record

- `apps/macos/scripts/test-swift.sh`: passed the state fixtures, assistant
  replay guards, and linked native Metal viewport smoke.
- `apps/macos/scripts/package-app.sh` and
  `apps/macos/scripts/scan-native-privacy.sh apps/macos/dist/Lattice.app`:
  passed package validation and the privacy scan.
- `apps/macos/scripts/audit-ax-fixtures.sh apps/macos/dist/Lattice.app
  apps/macos/proof/stream-d/after/accessibility-audit.txt`: passed all 12
  packaged-app accessibility fixtures. The audit output is retained beside the
  screenshot proof.
- `cargo test --manifest-path apps/windows/Cargo.toml --lib`: 109 passed,
  including both theme snapshots and the GLM 5.2 pricing assertion.
- `cargo clippy --manifest-path apps/windows/Cargo.toml --all-targets -- -D
  warnings`, `cargo fmt --manifest-path apps/windows/Cargo.toml -- --check`,
  and `uv run ruff check .`: passed.

The unscoped Windows `cargo test` also ran. Its 109 unit/UI tests passed; two of
13 untouched assistant runtime-contract tests failed. Both exact failures were
reproduced from a clean detached `origin/main` worktree, so this presentation
stream does not alter their protocol behavior or assertions.
