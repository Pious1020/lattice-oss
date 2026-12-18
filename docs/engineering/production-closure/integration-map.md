# Exact stacked integration map

Audit date: 2026-07-26

Repository: `Pious1020/lattice`

Disposition: integration input only; not released product truth

## Verified primary lineage

Every edge below passed an exact `git merge-base --is-ancestor` check after
`git fetch origin --prune --tags`.

| PR | Exact base | Exact head | Commits | Disposition |
|---:|---|---|---:|---|
| 64 | `e87a0e8539f25d340cd36f1278676cd5272d8721` (`main`) | `bb42b1d39388d73472773b53246a5de88a93203c` (`integration/cad-finish`) | 105 | Retain as the strict stack root. |
| 66 | `bb42b1d39388d73472773b53246a5de88a93203c` | `31335d0d3222b0541940a158b7283b66458e13bd` (`pious/experimental-generated-cad`) | 11 | Retain unique implementation; later #71 semantics supersede its envelope-only route. |
| 70 | `31335d0d3222b0541940a158b7283b66458e13bd` | `aa4a21ec259da54378b3500eaf0c20e728c9f9e5` (`pious/universal-engineering-agent`) | 7 | Retain as a strict ancestor, with corrective commits required. |
| 71 | `aa4a21ec259da54378b3500eaf0c20e728c9f9e5` | `58fff451134c963b65cbfae120be0810d2f86bb9` (`pious/universal-code-cad-workbench`) | 44 | Retain as a strict ancestor, with corrective commits required. |
| 72 | `58fff451134c963b65cbfae120be0810d2f86bb9` | `3f84b534bfe7dca772a53cbdf8d76d212ede7938` (`pious/universal-mechanical-engineer`) | 26 | Newest coherent descendant and closure baseline. |

There is no reviewed descendant: PRs #64, #66, #70, #71, and #72 each have
zero submitted reviews and zero review threads. #64 is non-draft; #66, #70,
#71, and #72 are drafts. The repository has no release tags or GitHub releases.

The closure branch is based on exact #72 head
`3f84b534bfe7dca772a53cbdf8d76d212ede7938` because the owner explicitly
required the newest coherent stack descendant when no reviewed descendant exists.

## Duplicated side PRs

`git cherry` and stable patch comparison show that these side heads are already
represented by commits retained in #66. They must not be cherry-picked again.

| Side PR/head | Retained #66 commit | Stable patch identity | Disposition |
|---|---|---|---|
| #65 `7130411` | `feba646` | `856b4680…` | Omit duplicate; preserve #66 copy. |
| #67 `9b4de52` | `eb0e4d0` | `de5a305a…` | Omit duplicate; preserve #66 copy. |
| #68 `fe64527` | `41dd9d9` | `c0f69516…` | Omit duplicate; preserve #66 copy. |
| #69 `ace8c0c` | `cdc99b7` | `10e4559b…` | Omit duplicate; preserve #66 copy. |

All named local #72 workstream heads (`ume-state-contracts`, `ume-runtime`,
`ume-api`, `ume-ui-evals`, `ume-lifecycle-truth`,
`ume-capability-trust-root`, and `fix-stale-lifecycle-receipts`) are
patch-equivalent to commits already present at #72. They are provenance inputs,
not additional integration candidates.

## Remote check truth

Ten required GitHub Actions jobs on every audited stack head terminated before
running any step. Each had no runner and carried the same account-payment or
spending-limit annotation. This is an external commercial infrastructure blocker,
not a passing or failing code execution result. Vercel preview checks are green
where present but are not substitutes for the required Python, native, containment,
security, solver, Windows, packaging, or supply-chain jobs.

The baseline blocker is GitHub check run `89835663917`. A fresh run on closure
head `3d4e810ce99aed9d65cc12b522f409b53ea63123` reproduced the same condition:
all ten required jobs failed with no runner and zero steps. The exact current
sample is check run `89877277877`. The responsible external action is to restore
account payment/spending permission and rerun all ten required jobs. Merge
remains blocked until those exact jobs execute and pass.

## Audited corrective work retained in scope

The following counterexamples persist at the #72 baseline and must be fixed rather
than documented away:

- selected claim evidence is not required to belong to the selecting claim;
- carried-forward evidence is not bound to the target revision or real
  applicability fingerprints;
- `APPROVED`/`RELEASED` durable state can exist without canonical human gate
  decisions, while lifecycle stages 14/15 have no approval reconciliation path;
- the Python lifecycle and acquired-capability vocabularies disagree with the
  Rust/Swift production UI vocabulary;
- empty or malformed model proposals can create vacuous requirements or escape the
  planner repair boundary;
- image inspection can bypass nested task validation, pass on empty observations,
  or reference observations as nonexistent evidence;
- planner/vision provenance hard-codes provider and model identities;
- generated-CAD Darwin retry does not clear the outer profile-validation cache;
- `allow_no_assertions` accepts coercible values and is absent from canonical brief
  provenance;
- capability-package ancestor symlinks and path-based reads leave a traversal/race
  boundary;
- evaluator-store hard-link publication has a crash-durability denial-of-service
  window;
- competency 3/4 assertions do not authenticate independent assessors; and
- several “independent” calculation checks repeat the implementation algebra.

These findings are represented as known counterexamples in the Scope Closure
Ledger. None is a completion receipt.

## Existing proof/status anchors

At the #72 baseline:

- product anchor:
  `801545f3f51ead99272dadadf59b781097cf404f`;
- runtime inventory SHA-256:
  `3586dc1ca803fed35bbce4eab856ef6b0b0f80a0e505cfec23179c7a9318675d`;
- status manifest SHA-256:
  `94b13e293b5d893ea90e37e6cc6f9161406eadf3661323fb017c76c460d31c67`;
- rendered proof report SHA-256:
  `b2012554ef1e83e1b13d381503f644c3927010a82122fb4f0081d0faf044b561`;
- product state: `experimental`; release gate: `blocked`.

Any runtime correction invalidates those final proof/status anchors. They must be
regenerated only after corrective implementation and validation.
