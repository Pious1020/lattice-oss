# Lattice Web SPA

A vanilla Single Page Application (SPA) for interacting with the Lattice API.
It is a companion to the primary native macOS app. It requires no build step,
uses system fonts, and loads its exact Three.js r128 runtime from committed
same-origin files covered by `vendor/manifest.json` and the local CSP.

## Features
- **Run Tab**: Submit a canonical design brief with bounded supporting files and inspect their persisted SHA-256 provenance.
- **Lifecycle**: View honest run state, validation evidence, exact generation lineage, dirty entities, rerun parts, and invalidated artifact classes.
- **Report Tab**: Renders markdown reports (`report.md` artifacts) generated during the run.
- **3D Tab**: Embeds a Three.js viewer to visualize the resulting STL meshes in 3D space.
- **BOM Tab**: Fetches and renders a tabular Bill of Materials (`bom.csv` artifacts).
- **Iterate**: Submit a structured edit against the selected run's server-pinned immutable generation.

## Exact Serve Steps

To serve the application locally:

1. **Start the API and mounted web app:** (From the repository root)
   ```bash
   uv run lattice api
   ```
   *The API will start at `http://127.0.0.1:8000`.*

2. **Open:** Navigate to [http://127.0.0.1:8000](http://127.0.0.1:8000) in your browser.

The browser uses same-origin API routes. Do not open `index.html` through
`file://` or a separate static server; those modes are intentionally not a
second frontend/API configuration surface.
