# Lattice interface concept — the claim ledger

Produced 2026-07-28. The organising idea the rest of the interface follows from.

## The reframe

**This is a metrology instrument, not a chat app.** The unit of the interface is
not the message and not the model — it is **the claim**.

- A brief decomposes into claims ("exducer Ø54 mm", "min wall ≥ 1.6 mm").
- Geometry is *evidence* attached to claims.
- A version is a *run* that produced a ledger of verdicts.
- The conversation is merely how claims get authored and disambiguated.

So the central document on screen is the **claim ledger**, and the 3D viewer is
its evidence pane — not the hero. The app is a lab notebook that writes test
reports, and a lab report that says "inconclusive" is professional, not
demoralising. That tone is what makes 0-of-6 survivable.

## Layout (Xcode grammar: navigator / editor / inspector)

```
┌ toolbar: [design name] [run chip] ───────────────────── [Export] ┐
├──────────────┬───────────────────────────────┬───────────────────┤
│ NAVIGATOR    │ LEDGER (the document)         │ INSPECTOR         │
│ tabs:        │ ⊗ min wall ≥1.6   0.14 mm  ←  │ evidence for the  │
│  Designs/    │ ● exducer Ø54     54.02 mm    │ selected claim:   │
│  Runs tree   │ ● backsweep 30°   29.7°       │ measurement, tool │
│  Conversation│ ◌ splitter pitch  no method   │ + version         │
│  Files       │ ○ hub fillet      —           │ sparkline across  │
│              ├───────────────────────────────┤ runs              │
│              │ 3D VIEWER (evidence view)     │ turbo_v7.step     │
│              │ sectioned at violation,       │ sha256 e3f1…      │
│              │ caliper callout "0.14 mm"     │                   │
└──────────────┴───────────────────────────────┴───────────────────┘
```

The conversation lives as a **navigator tab** — where Xcode 26 puts its
assistant — because the conversation is how you got here; the ledger and the
geometry are the work product.

**The killer interaction:** click a verdict row and the viewer flies to the
evidence — sections the part through the 0.14 mm blade and draws the caliper
annotation at the violating location. "Verified wrong" becomes the most
informative pixel in the app: the instrument worked, the part failed, here is
exactly where. Crisp, not alarmed — it just saved someone a scrapped billet.

## The verdict glyph system: solid means witnessed

Two visual axes that must never be conflated:

- **Fill = witnessed.** A filled glyph means the instrument produced a reading.
  Hollow means it did not.
- **Colour/mark = outcome.** Green check vs red cross, small glyphs only.

| verdict | glyph | fill | mark |
|---|---|---|---|
| verified correct | ● | filled | green check |
| **verified wrong** | ⊗ | **filled — it was witnessed** | red cross |
| could not verify | ◌ | hollow, dashed ring | neutral grey, **never a warning triangle** — it is an absence, not an error |
| not attempted | ○ | hollow, dimmer | none |

The eye learns in a day that solidity is earned and everything hollow is a
question. **This makes it structurally impossible to dress failure as success:
there is no state in the vocabulary that is both hollow and green.**

Copper stays out of verdicts entirely — it means selection / focus / your-turn,
the role Xcode gives blue.

**The summary is always four numbers, never collapsed:**
`3 verified · 1 wrong · 1 unverified · 1 not attempted`.
No percentage, no roll-up colour, no overall grade. A single green anything at
the top would launder the hollow rows beneath it.

## 1. Honest progress — count what is knowable, meter what kills runs

**a. The readback, within seconds.** Parsing the brief is real work product, so
show it. The ledger skeleton (all claims, all hollow) appears almost
immediately, letting the user catch misreadings *before* the expensive part. The
"volute" failure surfaces here as "1 term not in vocabulary" in 37 ms — that is a
feature. Display fast failure fast, proudly.

**b. During generation: budgets, not progress.** The system does not know how far
along it is, but it knows exactly what it is spending — and budget exhaustion
(CPU kill, rate limit) is a real observed failure mode. Show the real
constraints: `elapsed 4:12 · CPU budget 61% · 1,204 kernel ops`, plus an
Xcode-build-log-style line for the current operation ("lofting splitter blade 7
of 11…"), expandable to a full log. **A count that only goes up is honest; a bar
that fills is a lie.** Optionally a tick-mark histogram of durations for similar
briefs — "similar runs: 40 s – 9 m; some never finish" — grim, true, and far
better than dead air.

**c. During measurement: the ledger IS the progress bar.** Here a determinate
fraction genuinely exists — claims attempted of claims total. A strip of N
segments, one per claim, each going hollow→solid as verdicts land. Whatever is
still hollow at the end is the honest residue. **Progress display and result
display are the same object**; nothing is thrown away when it finishes.

**The run chip** in the toolbar carries state throughout: `Working` (subtle
motion) → `Waiting on you` (still, copper) → `Report` / `Declined` / `Aborted`.
**Motion means the machine holds the token; stillness plus copper means you do.**

## 2. Failure as the main event — three outcome documents, one page style

Identical chrome, same paper, same typography. None of them a red banner.

- **Report** — the ledger. Rows ordered **unwitnessed-first**; the headline is the
  count of *not-verified-correct* ("5 of 9 unwitnessed"), because implied
  confidence is the failure mode of every other CAD tool and we lead with its
  opposite. Measured values monospace with spec and delta:
  `0.14 mm  (spec ≥ 1.6, −1.46)`.
- **Declined** — a reasoned refusal. Specific reason ("'volute' is not in my
  geometry vocabulary"), the explicit sentence **"Nothing was generated; nothing
  is claimed,"** and what would unblock it. Files into history like any result.
- **Aborted** — infrastructure failure, honest about whose fault it is: "The
  provider rate-limited us. Nothing was produced; your brief is intact; retrying
  costs you nothing." Distinct from Declined because it carries **no judgment
  about the brief**.

A CPU kill, a vocabulary gap, and a thin blade are three different kinds of
truth. Mushing them into one error style teaches users the app cries wolf.

## 3. Uploads — only the bytes get a bar; the hash is the identity

Verification binds evidence to file hashes, so **the hash is the file's visible
identity from the first second**, not plumbing revealed later.

Drag anywhere → the *content layer* shows the drop affordance (glass never dims;
controls float, content receives) → card appears instantly. Byte transfer is the
one genuinely determinate step in the product, so it gets **the product's only
determinate progress bar** — real bars only where reality is measurable. Then a
truthful stage list using the same hollow→solid glyphs as the ledger:
`received → hashed (e3f1c2…) → parsed → measured`. If parsing dies the card
persists as `received, unparsed` — still attachable, and the system visibly
refuses to make claims about its geometry. Thereafter the file is a chip
(`housing.step · e3f1…`) that can be @-mentioned and appears verbatim in evidence
footers, so the thing you dragged in and the thing a verdict cites are
recognisably the same object.

## 4. Trust at a glance — the scoreboard, bound and dated

```
turbo_v7.step · sha256 e3f1c2…9a · measured 21 Jul 2026
█ █ █ ▓ ░ ░ ░ ░ ░   3 verified · 1 wrong · 3 unverified · 2 not attempted
```

The most important thing on screen is **the binding**: these verdicts, this exact
file, this date.

The most dangerous state is not "5 unverified" — the app already says that
loudly. It is **stale evidence**: geometry re-exported or edited after
measurement. The moment the artifact hash no longer matches, **every verdict
visibly decays** — struck through, desaturated, badged "evidence predates this
file" — with one action: Re-measure. Verdicts must behave like they are *about a
file*, not about a design in the abstract. That is the difference between a test
report and a vibe.

## 5. The blocking question — composer takeover, stillness, no default

1. **The composer transforms.** The question is not a bubble scrolling away in
   the transcript; it takes over the input area, pinned, answer field where the
   prompt field was. You cannot address the app without addressing the question —
   which is exactly the semantics of "blocking".
2. **Stillness signals the token holder.** All working motion stops; the run chip
   flips to `Waiting on you · asked 2 m ago`, copper focus ring on the field. The
   elapsed time makes clear the clock stopped for a reason rather than hanging.
3. **Show the fork, not just the question.** "Is the 54 mm exducer measured at
   blade tip or hub?" plus one line of consequence — "these produce different
   shroud contours" — ideally two thumbnail sketches. A question with a visible
   stake reads as diligence; a bare question reads as pedantry.
4. **No preselected option, ever.** Radio choices plus free text, none
   highlighted. **A default is an assumption wearing a checkbox**, and this
   product's brand is that it does not assume.

## 6. Versions — compare ledgers, not thumbnails

History is a tree of runs, but each node's label **is its scoreboard strip** — you
scan the tree and see integrity trending, not timestamps. Compare mode aligns two
runs' claims and renders verdict deltas:
`backsweep: ◌ → ●` · `min wall: ⊗ → ⊗ (0.14 → 0.9 mm, still short)`.

That last form matters: showing measured-value movement inside a still-red
verdict is what makes iterating on a failing part feel like progress **without
ever calling it success**. Geometry diff is secondary — two turbine wheels look
identical at glance distance; two ledgers never do.

## Caveat carried forward

The claim→3D evidence flight (sectioning at the violation with a caliper
callout) assumes the measurement pipeline records **locations**, not just
scalars. If it emits only numbers today, the ledger design stands alone and the
viewer link degrades to a camera bookmark — but **recording the violation locus
is worth demanding from the pipeline**, because it is the single richest thing
this interface can show.
