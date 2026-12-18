# Truthful five-minute demo

This demo shows the current bounded product without a provider call or a
physical/manufacturing claim.

## 0:00–0:45 — State the boundary

Open [PROOF_REPORT.md](../PROOF_REPORT.md) and say:

> Lattice separates request completion, executable geometry, measured checks,
> assembly checks, packaging, physical evidence, and human release. Today the
> native application and local software contracts are real. Canonical template
> generation is experimental; the general front door is advisory/mockup; no
> current physical or manufacturing approval exists.

Do not present the dated Task 10 percentages as current performance.

## 0:45–1:45 — Open the canonical native app

On macOS 26:

```sh
apps/macos/scripts/run-app.sh
```

This packages and launches the SwiftUI `Lattice.app` from the repository cwd,
so the Rust bridge can discover the local API when it needs to start it. Show
Project Hall, a project window, the Design Map, native Metal Stage, and the
Assistant/Details/Evidence/History inspector. Point out that the Assistant has
one shared composer and the canvas is a real native Metal
viewport and that no run is submitted merely by launching the app.

For a Finder launch, first start the API separately or save its URL in Settings;
Finder does not inherit this launcher’s repository cwd or shell environment.
No API key is needed by either launch path.

If native build prerequisites are unavailable, use the browser companion and
say explicitly that it is secondary:

```sh
uv run lattice api --port 8000
```

Then open `http://127.0.0.1:8000/`. The browser's assembly backdrop and any
opt-in detailed render remain labeled illustrative.

## 1:45–3:00 — Run a deterministic bounded example

```sh
uv run lattice run examples/camera_mount
```

Show the exact emitted run directory. Inspect `artifacts/report.md` and the
available STEP/STL files. Explain:

- command/request completion is one fact;
- a registered STEP/STL artifact establishes executable geometry;
- measured probe facts plus passing applicable checks establish a measured
  geometry pass;
- assembly/interference status is independent;
- a package is only a digital bundle.

Do not quote a fixed check count; render the report produced by this run.

## 3:00–4:15 — Show API truth

```sh
curl -s http://127.0.0.1:8000/health
curl -s http://127.0.0.1:8000/runs
```

For a selected run, show:

```sh
curl -s http://127.0.0.1:8000/runs/RUN_ID/status
curl -s http://127.0.0.1:8000/runs/RUN_ID/checks
curl -s http://127.0.0.1:8000/runs/RUN_ID/artifacts
```

Replace `RUN_ID` with the returned identifier. Explain that `finished` may
still be partial, refused, failed, or missing geometry, and that the UI reads
those fields before enabling downloads.

## 4:15–5:00 — Close on evidence, not a slogan

Show the machine-readable source:

```sh
python3 docs/status/status_tool.py check
```

Point out that current live-model evidence is empty and every downstream
evidence class is marked missing. The accepted import schema binds a future
print, CMM, supplier, CAD-review, load-test, or manufacturing-approval record
to exact generation and artifact hashes. The software cannot self-approve it.
