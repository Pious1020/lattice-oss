# CAD finish bounded live proof report

## Result and claim boundary

**PASS for the two bounded local live workflows described here.** On 2026-07-22,
one packaged native Lattice application built from source commit
`202b2bc8c0c54a8be3dfbb00d89f0cd174ce3139` submitted the exact mounting-plate
and shelf-bracket briefs below to a loopback API. Both advanced-mode turns
authored complete BuildPlans, executed real CadQuery/OpenCascade geometry,
published content-addressed STEP and non-trivial STL artifacts, passed the
`lattice.cad-verification/1` truth gate on iteration 1, projected token-derived
cost in the terminal public event, and appeared as **Passed** with loaded
geometry in the native Metal stage.

The plate needed two internal authoring attempts: the first candidate failed
BuildPlan authoring and the second succeeded. Its terminal report includes the
usage and cost of both authoring calls plus vision inspection. The bracket used
one authoring call and one vision call.

This is evidence for exactly those two owner-authorized, provider-backed,
digital CAD/native turns at the named source anchor. It is not a breadth or
reliability rate, cross-environment guarantee, physical validation,
manufacturing approval, notarization result, or product-release decision.

`$PROOF_ROOT` below is a logical name for the retained local proof bundle. It
replaces the machine-specific absolute directory. Repository paths are relative
to the source anchor unless prefixed with `$PROOF_ROOT`.

## Frozen source, evidence, and package identity

### Source and sealed manifests

| Fact | Exact value |
|---|---|
| Runtime/source commit | `202b2bc8c0c54a8be3dfbb00d89f0cd174ce3139` |
| Source tree | `30ed08e10398df859553349aa4caa23d9cdd9478` |
| Commit time | `2026-07-22T10:01:50-05:00` |
| Commit subject | `Merge pull request #61 from Pious1020/pious/fix-retried-live-cost-projection` |
| Evidence manifest | `$PROOF_ROOT/evidence/SHA256SUMS`; 81 files; SHA-256 `327196629a7a4d0e3e8113ae7ae5a3413cb59ffd5ce463f190c0475ef85086f7` |
| Evidence verification | `VERIFIED 81`; every entry is `OK` in `$PROOF_ROOT/evidence/SHA256SUMS.verify` |
| Helper manifest | `$PROOF_ROOT/helpers/SHA256SUMS`; 13 files; SHA-256 `07ac454289a8163b0f802c436881f9593c46b1c4dd43c0404071953158b43d22` |
| Helper verification | `VERIFIED 13`; every entry is `OK` in `$PROOF_ROOT/helpers/SHA256SUMS.verify` |
| Proof summary | `lattice.cad-release-proof.v1`; runtime anchor matches the source commit |

The evidence tree contains the final public turn index, public SSE captures,
internal turn state, hash-chained journals, independent validation outputs,
downloaded STEP/STL bytes, native cache inventories, AX dumps, screenshots,
package/security outputs, and names-only environment inventories. The sealed
reporting evidence does not contain provider response bodies or credential
values.

### Packaged native application

The same package was used for both turns without rebuilding.

| Component | Identity |
|---|---|
| Bundle | `com.lattice.cad`, version `0.1.0` build `1`, arm64, ad-hoc signed |
| Code directory | CDHash `a0024a16af5a508999814761667c314e8fe45e91`; `codesign --verify --deep --strict` reported valid on disk and satisfying its designated requirement |
| Main executable | 7,271,168 bytes; SHA-256 `c1a4126b58c73f0f6996a7d9b3d6d3b35cbc55f059a4a17ddf5c7a68561d8726` |
| Swift bridge | 5,905,248 bytes; SHA-256 `d38262b79c79ae2907a30c6456d8007e2e4a025debb385e4ddf489a1a10fd36d` |
| `Info.plist` | 2,793 bytes; SHA-256 `033e875e332542dd8b69beb1ae955f8e5209604bf0b2f64971c90523bea4da0a` |
| Packaging checks | Bundle validation passed; the native privacy scan found no personal paths, credential-shaped values, or web-presentation dependencies |

## Process separation and secret handling

The build and both runtime processes were deliberately isolated by environment:

| Process | Captured facts |
|---|---|
| Build | `LATTICE_DEV_UNCONTAINED`, `ZAI_API_KEY`, `CEREBRAS_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and `LATTICE_API_BEARER_TOKEN` were all absent. |
| API | PID `53395`; bound only to `127.0.0.1:8765`; exactly 17 environment names; provider credentials were available only here. |
| Native app | PID `48675`; launched with `env -i`; exactly five environment names; no provider credential name or value; only the loopback API URL. |

The names-only captures are retained as `api-environment-names.json` and
`app-environment-names.json`. The native five were `CFFIXED_USER_HOME`, `LANG`,
`LATTICE_API_BASE_URL`, `PATH`, and `TMPDIR`. `LATTICE_DEV_UNCONTAINED` was
absent from the build, API, and native app.

The final recursive secret scan covered 810 regular files under the evidence,
API, tool-runtime, research, native-home, app-temporary, packaged-app, and helper
trees. It found zero configured-secret matches, credential-shaped tokens,
private-key headers, scan errors, or symlinks. A separate included-tree audit
also reported zero symlinks.

## Containment result and the live execution boundary

Direct `detect_capabilities()` at the runtime anchor, with provider keys and
`LATTICE_DEV_UNCONTAINED` absent, returned:

- backend `darwin-sandbox` on Darwin;
- `strong_untrusted=true`, `strong_generated_cad=true`, and
  `strong_untrusted_document=true`;
- enforced network and filesystem-write controls;
- enforced generated-launch, generated-profile, document-profile, recipe-profile,
  memory-limit, and repository-hardlink probes;
- resource limits and the memory monitor available; process-limit enforcement
  was `false` and is not claimed.

Separately, the provider-free canonical Darwin containment lane
`scripts/ci/python_test_lanes.py run containment --platform darwin` reached 100%
with 115 pass markers, one skip marker, and no failure. Its environment also had
all provider keys and `LATTICE_DEV_UNCONTAINED` absent.

Those checks establish the host capability result and the separate canonical
containment lane. They do **not** mean these two live turns traversed the
`generated_cad` subprocess boundary. Both generated workspaces record
`source_kind=trusted_feature_kernel_replay`, feature-kernel protocol `1`, and
kernel `1.2.0`: the service replayed validated feature nodes in-process. It did
not execute model-authored Python through the generated-CAD subprocess for
these turns.

## Exact briefs and identities

Plate:

> Create a 120×90×5 mm rectangular mounting plate with four corner M4 holes

Bracket:

> Design a wall-mount shelf bracket in millimeters: a 100 mm wide by 60 mm tall
> by 6 mm thick rectangular back plate with four 6.5 mm through-holes, each hole
> center 10 mm from its nearest two edges. Add a centered horizontal shelf 80 mm
> wide by 30 mm deep by 6 mm thick projecting from the front, plus two triangular
> gussets between shelf and back plate. Produce verified STEP and STL geometry.

The final public index contains exactly these two turns. Each brief was
submitted once from the native UI; both requests were `advanced`, had no
attachments, set `allow_web_search=false`, and had null parent generation and
version.

| Fact | Plate | Bracket |
|---|---|---|
| Public turn | `ae80d9ff0d374358ba361392694a2c15` | `4e1ef17a0d10499a9757ed5b0ecf4b92` |
| Public lifetime (UTC) | `2026-07-22T15:14:27.008Z` → `2026-07-22T15:14:42.780Z` | `2026-07-22T15:16:51.782Z` → `2026-07-22T15:17:08.665Z` |
| Workspace / project | `77C488BC-89D1-4B6A-9EB0-5D888CD9D258` | `8DE9E3E3-E268-45EF-8325-126610E908F3` |
| Public conversation | `2D183031-646E-4754-A493-20801A3DDC10` | `535C1B79-91ED-4E20-89ED-6989A5C0FC7C` |
| Internal conversation | `conv-a2f31d3069d9c88622cd2162` | `conv-844042e8cccbea5cef7d3b90` |
| Internal user turn | `turn-ee643245ba5e4ddeaf9aa11a297562c5` | `turn-4448767425a94876bd218cf764d6a63a` |
| Internal assistant turn | `turn-f724119a28ec47b1a2c44dc206b46a12` | `turn-9802f92a02ab4390919868dbda596199` |
| Logical generation | `gen-2b6a0bb463244156b86878015607353a` | `gen-3d56c4d5965d46aeb53ad5465c262608` |
| Executor workspace generation | `gen-full-plan-70158e6097c20fe4e87a41a6f10b45d7e58f0861` | `gen-full-plan-cf30597f6a79f69f851002439ddf15128fa9cdbd` |
| Tool plan / node | `tpl-9e5a4fa5754dca99a479` / `node-9e5a4fa5754dca99a479` | `tpl-44ca18d53b25abcc0ffb` / `node-44ca18d53b25abcc0ffb` |
| Tool call | `call-d08f01f5478e7e11f579` | `call-5c2911340bee5ae5a686` |
| BuildPlan ID | `build-plan-plate-corner-hole` | `build-plan-wall-mount-shelf-bracket-example` |
| BuildPlan SHA-256 | `aef36e2a123376689f6cd024e0e1e1fc5872c4718797674d2dff2cc1500a2358` | `61fdb54e4ba0213a8416ea9061a513755812b455b962ce5d80aa8bd13d508621` |
| Request SHA-256 in plan | `95da0da99d5d2c589915a52a68a041be0c2a919561a11c8f70991a3e2aff6c5b` | `f4d0c6b7eaa32f05cce269f3da23d537873aeb3b9ba525c955550fe609d40d54` |
| Verification report SHA-256 | `78d28f39363cf4a0c62698e17677466a81b24dfeec10a45c1331851a281fdc22` | `5a41381a83284f5da854a8445514525539462c15b60b40afdbfeca2c9ace6115` |

The BuildPlan hashes are over canonical sorted compact UTF-8 JSON and match the
runtime publication provenance and independent validators, not a raw provider
response.

## Authoring attempts and durable journals

The plate journal records `build_plan_authoring_failed` at sequence 2 with
`attempt=1` and `error_type=BuildPlanAuthoringError`, followed by
`build_plan_authored` at sequence 3. The first provider call itself completed
and consumed tokens; its candidate failed BuildPlan authoring/admission. The
second provider call authored the accepted two-node plan. The bracket authored
its accepted five-node plan on its only attempt.

| Fact | Plate | Bracket |
|---|---:|---:|
| Native submissions | 1 | 1 |
| Authoring attempts / outcome | 2 / failed, succeeded | 1 / succeeded |
| Verification iterations | 1 | 1 |
| Journal events | 9 | 8 |
| Journal SHA-256 | `038a4daad2a0f3c13dc528e26438cf620da82308d3910a8196d515b388c6b0d2` | `30f11dfa31a6d9554bb48e804e75e3c9302bac6b0346bb7055ff7d40beb6d9e5` |
| Final journal event/hash | `evt-000009` / `760e6d30d511990fba7d07b441a8f42ec0950f736a3d14c96620913738299954` | `evt-000008` / `b5bcf0f4fb95042b50ec40af9967cb1c7dfc762d8934117961896fa61725dd67` |

The independent validator recomputed every journal hash from canonical JSON,
checked each `previous_hash`, event ID, and sequence, and confirmed terminal
`turn_completed`. Both chains start from 64 zeroes.

## Requested-feature coverage and kernel execution

Every requested feature mapped to executed nodes, every checklist entry was
`present`, every feature completed successfully, and both plans had
`unmet_requirements=[]`.

| Brief | Requested feature | Minimum | Executed node(s) and exact operation |
|---|---|---:|---|
| Plate | `plate-body` | 1 | `plate-body`: new `solid.extrude`, 120 × 90 mm rectangle, 5 mm |
| Plate | `plate-openings` | 4 | `plate-openings`: subtract `solid.hole`, four 4.5 mm clearance through-holes at `[-57,-42]`, `[57,-42]`, `[-57,42]`, `[57,42]` mm |
| Bracket | `bracket-body` | 1 | `bracket-back`: new 100 × 60 × 6 mm `solid.extrude`; `bracket-shelf`: additive 80 × 30 × 6 mm `solid.extrude` |
| Bracket | `bracket-mounting-holes` | 4 | one subtract `solid.hole` node with four 6.5 mm drilled through-holes at x/z `±40` / `10,50` mm |
| Bracket | `bracket-reinforcement` | 2 | `bracket-gusset-left` and `bracket-gusset-right`: two additive triangular `solid.extrude` nodes |

For each part, compilation passed `artifact_manifest_integrity`,
`gltf_mesh_integrity`, `shape_sanity`, `step_reimport`, and
`stl_mesh_integrity`. The package used CadQuery `2.8.0` and OCP `7.9.3.1`.

## Public protocol and truth gate

Each turn has 15 contiguous, unique public events: acceptance and intake,
authored-plan status, tool start/pass, verification, STEP/STL and remaining
artifacts, the full report and terminal cost, then completion.

The saved SSE stream matches the final index. Neither turn contains a search or
citation event, search/citation payload key, clarification, cancellation, or
public failure. The internal plate authoring retry is preserved in its durable
journal and final usage rows rather than represented as a second public turn.

| Truth-gate fact | Plate | Bracket |
|---|---|---|
| Contract / status | `lattice.cad-verification/1` / `pass` | `lattice.cad-verification/1` / `pass` |
| Truthful recomputation | success | success |
| Iteration | 1 of 3 | 1 of 3 |
| Required features | `plate-body`, `plate-openings` | `bracket-body`, `bracket-mounting-holes`, `bracket-reinforcement` |
| Required checks | `overall_envelope`, `hole_diameter` | `hole_diameter` |
| Missing or failed | `[]` | `[]` |
| Rendered views | seven canonical IDs in order; seven unique hashes | seven canonical IDs in order; seven unique hashes |

### Executed measured checks

| Brief / check | Method | Expected | Actual | Result |
|---|---|---|---|---|
| Plate `overall_envelope` | `opencascade_brep_bounding_box` | `[120,90,5]` mm, tolerance 0.1 mm | `[120,90,5]` mm; min `[-60,-45,0]`, max `[60,45,5]` | pass |
| Plate `hole_diameter` | `cadquery_brep_measurement` | feature `plate-openings`, minimum count 4 | count 4; four 4.5 mm diameters; centers `[-57,-42,2.5]`, `[57,-42,2.5]`, `[-57,42,2.5]`, `[57,42,2.5]` mm | pass |
| Bracket `hole_diameter` | `cadquery_brep_measurement` | feature `bracket-mounting-holes`, minimum 4, 6.5 mm ±0.1 mm | count 4; four 6.5 mm diameters; centers `[-40,-3,10]`, `[40,-3,10]`, `[-40,-3,50]`, `[40,-3,50]` mm | pass |

`KernelMeasurementRunner` bound both retained artifact identities, re-imported
the STEP, and re-ran every advertised measurement. Its actual values and method
IDs matched the reports exactly. `validate_attempt.py` separately parsed and
validated the STL.

### Seven canonical rendered views

All entries are `image/png`; values are exact byte count / SHA-256.

| View | Plate | Bracket |
|---|---|---|
| `iso` | 2,264 / `1d9fd58221dc3217e7f4d07478f31f5c9f15ce64916db0911bf4f1d64ce87e4d` | 2,351 / `0d5ca686a8f47f61cdf23c8c6a968c921fbe820ba5c567efdfcf770cde54c245` |
| `front` | 712 / `a7aee361d92e826b50f609d89fac197560fd65ffe9d18417c8ece11445c11be3` | 1,474 / `d1607a6c1705545dc5d6e8003bf5b92995768033f3f124a2437e042c80a709e9` |
| `back` | 713 / `65eb46944ecc0ca51f8743759745c856d7be9834a796172495a6dc2818d10c2a` | 1,564 / `5ddaa6c2a021de100106899a14cbb24ab1a058c24498d638a8c6c2547860b2bb` |
| `left` | 714 / `ed4292da2c6f047c25e96a276e39d99bcabdc6ca4466f0136db1271ff6896dd3` | 1,289 / `def4653590e7912aace545f8f4605d65adfa7a9b5a4782fe8cbdc20023c5c2de` |
| `right` | 708 / `05c8691848058060ee2dfee7e780cb5a0c37cbf6ea696982e80181f66e1f7e8d` | 1,289 / `d457cde7a292c8fe0d1e2540c8e7015bb74aaa1d01522f14fe3aa4ffefaa33e8` |
| `top` | 1,354 / `7488a83ed70ba80b11f761881aeab9f95a1573564fd2cd4b77b15b566e816cfc` | 1,138 / `36a6fec43d730064d9f5b3ffc33f8feeff945cbd4555a87ee6d3308c04a63c5f` |
| `bottom` | 882 / `e771124415edd4eccc155c2c656a003d7380c8a6b1a681e4749a0ae28a0beebf` | 816 / `1b7d4390943f034e3f678ef67a5e4497bbe1e31d9ad84611c9024bd613198e8f` |

## Geometry artifacts and independent BRep proof

| Artifact | Public / store ID | Generation | Bytes | SHA-256 | Independent geometry result |
|---|---|---|---:|---|---|
| Plate STEP | `art-874b3dbb79c0ca6ce84b` / `artifact-f559fcbc81b0f3762db283f1` | `gen-2b6a0bb463244156b86878015607353a` | 34,559 | `c027bedf5a9571f3c04efeaa06b18bb476b740558ac5f75e90d5269a2cc1d97c` | one solid; 120 × 90 × 5 mm |
| Plate STL | `art-9fad5631bc6cc8156f0b` / `artifact-0556720ce7250b5cddb88da7` | `gen-2b6a0bb463244156b86878015607353a` | 203,084 | `484b9ca3a783fef5dbfef0e0adcb5655ca81fd78204f2e88415e8e4d2a6e115d` | binary STL; 4,060 triangles |
| Bracket STEP | `art-bd862e61e65ca863b874` / `artifact-10628c5301459c940abf595a` | `gen-3d56c4d5965d46aeb53ad5465c262608` | 72,283 | `7e5791029d4e2123ca589366085da34652c481097c9a46beff8b5f4c91a2bf18` | one solid; 100 × 36 × 60 mm assembly bounds |
| Bracket STL | `art-ee5cc146f81ff63dc31c` / `artifact-ada43ff5e19650a9e7252088` | `gen-3d56c4d5965d46aeb53ad5465c262608` | 205,084 | `cd79a3beffb9c81b860c6e1f3b9483334684ad4c353d817a4a79b7d4f8e5ceeb` | binary STL; 4,100 triangles |

Every download returned `200`, the exact content type and length, an immutable
one-year private cache policy, `nosniff`, a SHA-bound ETag, and the matching
generation header. Public events, internal artifact records, HTTP headers,
downloaded bytes, and native-cache copies agree on identity.

The compiler measured the plate as a valid 1-solid/10-face BRep with volume
`53,681.91374382403 mm³`; its manifold STL has 6,090 manifold edges and a
`0.000000614136` mesh/BRep volume-delta fraction. It measured the bracket as a
valid 1-solid/22-face BRep with volume `55,003.606262314985 mm³`; its manifold
STL has 6,150 manifold edges and a `0.00000150107` volume-delta fraction.

A separate canonical CadQuery reconstruction of the bracket encoded the exact
100 × 60 × 6 mm back plate, four 6.5 mm holes at the specified 10 mm offsets,
80 × 30 × 6 mm shelf, and two triangular gussets. The downloaded STEP and
canonical BRep had identical bounds `[-50,-6,0]` / `[50,30,60]` mm, one solid,
zero missing volume, zero extra volume, and absolute volume delta
`8.731149137020111e-11 mm³`, below the `0.0001 mm³` tolerance. This is a
zero-symmetric-difference result within the stated numerical tolerance, not a
visual-only bracket assertion.

## Model usage, billing rows, and terminal cost

The canonical verification reports retain raw token counts, pinned rates, and
recomputed cost for every model use, including the plate candidate that failed
BuildPlan admission.

| Brief / purpose | Provider / model | Call identity | Input / output tokens | Input / output USD per MTok | Cost USD |
|---|---|---|---:|---:|---:|
| Plate authoring attempt 1, candidate rejected | Cerebras / `gpt-oss-120b` | `783b9ab6326b4313bc8c45fd55499104` | 2,614 / 1,360 | 0.35 / 0.75 | 0.0019349 |
| Plate authoring attempt 2, accepted | Cerebras / `gpt-oss-120b` | `2f421d9ec887477693f1365bf76e5963` | 2,777 / 1,252 | 0.35 / 0.75 | 0.00191095 |
| Plate vision inspection | Z.AI / `glm-5v-turbo` | not exposed by provider adapter | 647 / 644 | 1.2 / 4.1 | 0.0034168 |
| Bracket authoring | Cerebras / `gpt-oss-120b` | `69d1b9fc6b974bcea159d87ff7345730` | 3,281 / 1,642 | 0.35 / 0.75 | 0.00237985 |
| Bracket vision inspection | Z.AI / `glm-5v-turbo` | not exposed by provider adapter | 732 / 1,085 | 1.2 / 4.1 | 0.0053269 |

| Total | Plate | Bracket | Combined |
|---|---:|---:|---:|
| Input tokens | 6,038 | 4,013 | 10,051 |
| Output tokens | 3,256 | 2,727 | 5,983 |
| Canonical report cost | 0.00726265 USD | 0.00770675 USD | 0.01496940 USD |
| Terminal `turn_status.cost_usd` | 0.007263 USD | 0.007707 USD | — |

The terminal projection contains the complete ordered usage rows and rounds the
raw report sum to six decimal places. Both native cards therefore displayed
`$0.01`; neither displayed an unknown-cost placeholder.

`model-calls-final.jsonl` is a separate budget/governance ledger. Its
deliberately conservative indicative `mid` tariff records `spent_nanos=89826002`
with no outstanding reservation. That amount is not provider billing truth and
does not contradict the pinned provider-rate totals above.

## Native window and cache proof

| Brief | Screenshot identity | Native result |
|---|---|---|
| Plate | `$PROOF_ROOT/evidence/plate-native-window.png`; 3,184 × 2,064; 1,264,252 bytes; SHA-256 `13569685d7e9e9f27047b2c0374103a57fc6356249c3747384a5bd6f75bb5ad3` | Visible four-hole plate; one version marked Passed; STEP 35 KB and STL 203 KB cached; assistant Done with `$0.01`. |
| Bracket | `$PROOF_ROOT/evidence/bracket-native-window.png`; 3,184 × 2,064; 1,308,778 bytes; SHA-256 `58065701aca261dbc86da6df4a4858e564cc8302108a63de38d734fc7afe79b0` | Visible back plate, four holes, projecting shelf and gusset geometry; one version marked Passed; STEP 72 KB and STL 205 KB cached; assistant Done with `$0.01`. |

The isolated native transfer cache was empty before the plate. The plate added
exactly one STEP and one STL whose sizes and hashes equal the HTTP artifacts.
The bracket then added exactly two new files with its STEP/STL identities while
preserving the plate pair. No extra or mismatched transfer appeared.

The post-turn AX dumps expose the exact briefs, one Passed version, cached STEP
and STL exports, `Assistant ready · Engineering assistant`, and terminal
`Validation completed`. The captures came from the packaged native app, not a
browser surface.

## Independent checks retained in the seal

- The exact-tree manifest verifier passed all 81 evidence files and all 13
  helpers; it rejects symlinks, tampering, missing entries, and extras.
- `lattice-final-proof-assertions.py` passed both turns: completed status,
  exact brief, advanced mode, one public submission, contiguous SSE/index
  events, no web/search/citation data, passing report, seven ordered unique
  views, and exact terminal cost/usage recomputation.
- `lattice-native-cache-proof.py` proved exact HTTP/native cache byte identity
  for each turn and the two-file bracket delta.
- `validate_attempt.py` independently validated each public turn against its
  internal state, hash chain, STEP, and STL.
- `validate_bracket_geometry.py` independently rebuilt the canonical bracket
  and proved the bounded BRep symmetric difference above.
- Bundle validation, strict code-sign verification, the native privacy scan,
  STEP re-import, STL binary-length/non-triviality checks, five compiler checks
  per part, direct host capability detection, and the canonical Darwin
  containment lane passed.
- `secret-scan.json` reports status `clean`, zero findings, and zero scan errors.

## Limitations and retained proof boundary

- The sample is exactly one plate and one bracket. It supplies no denominator
  for a live success rate and cannot establish reliability across arbitrary
  briefs, model outputs, hosts, or time.
- The live turns used trusted feature-kernel replay. The separately passing
  strong-host and canonical-containment checks do not prove that these turns ran
  model-authored code through the `generated_cad` subprocess.
- This is one local arm64 macOS package with an ad-hoc signature. It establishes
  no Windows, other-machine, distribution-signing, notarization, or shared-host
  result.
- Verification was digital and turn-scoped. No material/process evidence,
  simulation, physical test, manufacturing plan, or human release approval was
  supplied; no such lifecycle tier is promoted. Report `evidence_ids` and
  `validation_ids` are empty, so the claim rests on the turn-level report,
  measured checks, artifact re-import, hash identity, and independent BRep.
- Raw provider bodies, credential values, and the 14 technical-view PNG
  payloads were intentionally not retained; their usage metadata and view
  hashes remain in the canonical reports. Automatic API run retention was also
  disabled (`runs-index-final.json` is `{}`). Durability therefore depends on
  retaining `$PROOF_ROOT` under the two manifest integrity roots above.

The durable claim is tied to the runtime source commit and sealed evidence
identities above. Later documentation or status commits do not broaden it.
