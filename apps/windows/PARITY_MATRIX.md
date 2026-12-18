# Windows desktop parity matrix

Behavioral authority: packaged macOS SwiftUI Studio plus public API and Rust
contract tests. "Implemented" is updated only when the linked Windows test or
manual gate exists; a visible placeholder never counts.

| Capability | Required Windows contract | Truth/staleness rule | Current evidence |
|---|---|---|---|
| Launch | Validate URL; health/start/list only; zero generation POST | External backend survives; owned tree only is reaped | Implemented; provider-free launch/shutdown contract test |
| Backend discovery | Exact loopback repository startup with structured args and actionable uv/Python/Git/repo errors | Never enable dev-uncontained or expose secrets | External attach implemented/tested; owned Job Object core test exists; native Python startup blocked by documented POSIX prerequisite |
| Project New/Open/Recent | One `.latticewin` v1 project; bounded atomic persistence; recent list | Never write incompatible `.latticeproject` | Implemented as documented single-window New/Open equivalent; persistence unit tests |
| Restore | Preserve project/run/version/selection, panes, Forge, useful paths, camera and wireframe | Fresh workspace identity; retry bytes are session-only | Implemented; round-trip, invalid-state, and interrupted-chat unit tests |
| Local STL | Bounded open/drop import while offline | Transactional replacement; prior valid scene survives | Implemented through bounded CPU preparation and the real transactional egui-wgpu Stage callback; native Windows surface smoke remains manual |
| Window layout | Design Map left, Stage center, Evidence right, persistent Forge/chat bottom | Adaptive hiding remains discoverable | Implemented; deterministic fixture snapshot |
| Forge draft | Persistent draft, starting point, attachment list, explicit Create | Draft clears only after matching acceptance | Implemented; reducer and localhost contract tests |
| Attachments | Validated docs, STEP/STL, images, project package; hash dedupe; 8 items/5 MiB each/20 MiB total | Bytes upload only on explicit Create/Send; errors remain visible | Implemented; policy, immutable-session-byte, Create, and assistant-upload tests |
| Assistant transcript | Roles, authoritative timestamps/status, scroll/windowing, compose, Send, Retry, Stop | No fabricated typing/percentages; cap transcript/events | Implemented; reducer, persistence, and SSE contract tests |
| Assistant capabilities | Discover provider/search/reader capability | Missing provider/search/reader is unavailable, not success | Implemented; capability parsing/reducer tests |
| Assistant SSE | Replay/reconnect by exact turn and monotonic sequence | Old workspace/turn/sequence cannot mutate current chat | Implemented; exact replay/reconnect and stale-sequence tests |
| Assistant artifacts | Verify exact active turn, transfer, bytes, size, hash and type; hand STL to Stage | Metadata-only/invalid/stale artifact cannot claim geometry | Implemented; verified STEP/STL localhost contract and stale-Stage reducer tests |
| Create | General and canonical enclosure/adapter submissions | Exactly one POST per accepted explicit intent | Implemented; zero-POST launch plus explicit-Create contract tests |
| Run watch | accepted/queued/running/recovering/terminal; reconnect/refresh | Monitoring failure means server may continue, not Failed | Implemented; reconnect/refresh/watcher identity tests |
| Run truth | Passed, Finished/no pass, Needs attention, Partial, Refused, Failed, Timeout, Unsupported, No model | Finished never implies passed; geometry/package/release remain distinct | Implemented; truth mapping unit tests and explicit UI labels |
| Retry identical | Session-only immutable accepted input/attachments | Explicit action only; no automatic retry | Implemented; immutable accepted-byte reducer/localhost tests |
| Stop Watching | Stop local watch | Zero POST and never claims cancellation | Implemented; deterministic watcher acknowledgement and contract tests |
| Refinement | Typed bool/number/string targets pinned to run+generation; explicit iterate | 409 preserves edits/reselects parent/reloads; no auto retry | Implemented; bound/type/parent-generation/409 tests |
| Design Map | Stable design/run/version/part/object/evidence/export selection and search | Every selection increments selection generation | Implemented; fixture UI and selection-staleness tests |
| Evidence | Independent parts, checks, report, artifacts, assumptions, refusal, errors and measurements | One failed projection does not erase valid siblings | Implemented; independent localhost resource projections |
| Artifact view/save | Bounded exact-byte transfer, transactional STL view, atomic native Save As, Reveal | Late selection cannot replace visible model or destination | Implemented; exact-byte, matching-transfer, and stale-selection tests |
| Package save | Remote registered version only; bounded exact-byte transfer and atomic save | Local-only and stale selection are unavailable | Implemented; exact-byte and matching-transfer tests |
| History overview | Show project, generation, active branch/commit, authored hash, object format/OID length and branches | Validate SHA-1 (40) versus SHA-256 (64) honestly | Implemented; typed core and localhost history tests |
| History log/branch | Typed bounded log and explicit branch creation/from commit | Preserve exact refs and structured conflicts | Implemented; typed history operation contract test |
| History commit/compare | Inspect commit; separate authored, derived, artifacts, measurements | Derived evidence is not authored truth | Implemented; typed history operation contract test |
| Merge preview | Preview base/ours/theirs, conflicts, invalidations | Preview never publishes; requires regeneration | Implemented; response is retained verbatim and regeneration is projected |
| Restore | Verified source commit/generation into fresh branch/run | Never rewind; old derived truth/approval remains invalid | Implemented; exact restore identity contract test |
| Viewport | Multi-mesh, selection, orbit/pan/zoom/fit, standard views, wireframe, resize/DPI, persistence | Producer contract; fixture is tests only; prior valid replacement | Integrated candidate passes the complete viewport, real callback, and native offscreen suites locally; Windows CI adapter evidence and manual app-surface smoke remain |
| Accessibility | Named panes/actions, keyboard equivalents, structured Stage summary, focusable controls | Disabled controls explain unavailable state | Implemented baseline; native Narrator/keyboard smoke remains manual |
| Fixture UI | Deterministic provider-free state and interactions on macOS | Permanent `FIXTURE DATA - NOT BACKEND` banner | Implemented; golden snapshot and fixture-state tests |
| Shutdown | Cancel local tasks, close workspace, bounded runtime stop | External backend survives; app-owned tree terminates/reaps | Implemented; provider-free survival test plus Windows Job Object test pending native CI execution |
| Windows package | x64 release executable, notices/licenses, prerequisites/readme, optional helper | Artifact is developer/internal, not production/release proof | Workflow/package scripts implemented; native CI artifact pending |

## Explicit non-parity and unavailable behavior

- Windows does not use macOS security-scoped bookmarks. It stores person-chosen
  paths and revalidates them before use.
- Windows does not claim macOS native package compatibility, full VoiceOver
  polish, physical validation, human release, browser fallback, object
  rename/delete, or object visibility editing because current product/API proof
  does not establish those contracts.
- Classic run cancellation is unavailable because no server run-cancel endpoint
  exists. Only assistant turns have a real cancel endpoint.
- Unsaved remote cache bytes are not promised across restart. A person must save
  an artifact to make that byte location durable.
- Native repository-local Python startup remains unavailable until its POSIX
  locking and worker process-group dependencies have an approved Windows
  implementation; the UI must say this rather than pretending a failed start is
  an offline-capable backend.
