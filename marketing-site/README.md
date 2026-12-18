# Lattice marketing site

A prototype marketing/landing site for Lattice (domain: `latticecad.com`),
built with React + Vite + Tailwind v4, GSAP/ScrollTrigger, Lenis, and
react-three-fiber. Drafted via Claude Code from a detailed brand/content
spec (palette, typography, content-honesty rules) rather than freehand, then
iterated live against a running dev server.

## Run it

```
npm install
npm run dev
```

## Status / what's real vs. placeholder

- Hero section: the exploded-assembly scroll animation currently uses
  **NASA's Robonaut 2 model** (public domain) as a stand-in for a real
  Lattice-generated part, because the Onshape GLTF export pipeline was
  unreachable (persistent WAF block) during this build. It is explicitly
  labeled on-screen ("Shown: NASA's Robonaut 2") and must **not** be
  presented as Lattice's own output. Swap in a real generated-and-verified
  assembly (e.g. the `examples/electronics_enclosure` GLBs already in this
  repo) when the export path is working again.
- "56 checks passed · 0 errors · 1 warning" is the real result logged for
  the `electronics_enclosure` run.
- The $21.73B market-size stat is a real cited figure (The Business
  Research Company's CAD Software Global Market Report, 2026 projection) —
  see the linked source on that section; don't restyle the number without
  checking the source again.
- **Waitlist form**: not wired to a real endpoint yet (`FORMSPREE_ENDPOINT`
  in `src/components/DownloadSection.jsx` is empty — it shows an honest
  "not wired up yet" state rather than a fake success). Note this
  duplicates functionality already in `apps/signup/` — worth deciding
  whether the marketing site should point at that instead of standing up a
  separate Formspree form.
- Download buttons use placeholder hrefs (`#download-mac` /
  `#download-windows`) — no real release URLs yet.
- Wordmark/logo: still a plain text mark, no SVG logotype. A 24-concept
  logo-direction collection is in
  [this Canva folder](https://www.canva.com/folder/FAHPz3cF5nc) pending a
  pick.
- Social cards use the real CAD Stage capture, and a minimal favicon is in
  place. Replace both when the final logo direction is chosen.

## `/admin` — gated download page

`/admin` is a login-gated page holding the macOS app download. It is a separate
root in `src/admin/AdminGate.jsx`, picked in `src/main.jsx` by pathname (no
router dependency); `vercel.json` rewrites `/admin` to `index.html` and marks it
`noindex`.

The check runs **server-side** in `api/admin-auth.js`, a Vercel serverless
function. The credential is not in the client bundle: the browser posts
username/password and gets the release URL back only on success. Configuration
is documented in `.env.example` — username, a hex SHA-256 of the password (never
plaintext), and the artifact URL. Each has a working default in the function, and
a set-but-malformed value fails closed.

**This gate only exists where the serverless function runs.** On Vercel it does.
On a static-only host `/api/admin-auth` never answers, and the page says so
rather than pretending to have verified anything — it does not fall back to a
client-side check.

**The macOS download is not live.** `LATTICE_MACOS_DOWNLOAD_URL` is unset, so the
page shows an explicit "not published yet" state instead of a dead link. Set that
env var to a signed, notarized artifact to turn the link on.

## Full build spec

The complete master prompt this was built from (brand system, content-
honesty rules, structure, animation spec) lives outside this repo for now:
`Lattice Website - Fable 5 Master Prompt.md`. Ask the site owner for a copy
if you need that context to continue this.
