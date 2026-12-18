// One-shot generator for the scroll-scrubbed image sequence placeholder.
// Run: node scripts/gen-sequence.mjs
//
// Emits 36 SVG frames (public/sequence/frame-000.svg … frame-035.svg): a
// copper (#B5651D) isometric wireframe cube rotated N*10° about its vertical
// axis, transparent background. Honest placeholder — real product footage
// replaces these frames 1:1 (same naming) when it exists.
//
// SVGs carry explicit width/height so canvas drawImage gets an intrinsic
// size in every browser.

import { mkdirSync, writeFileSync } from 'node:fs'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const OUT_DIR = join(dirname(fileURLToPath(import.meta.url)), '..', 'public', 'sequence')
const FRAMES = 36
const SIZE = 800 // px, square
const ACCENT = '#B5651D'

// Unit cube vertices (±1)
const VERTS = []
for (const x of [-1, 1])
  for (const y of [-1, 1]) for (const z of [-1, 1]) VERTS.push([x, y, z])

// 12 edges: vertex index pairs differing in exactly one coordinate
const EDGES = []
for (let a = 0; a < 8; a++) {
  for (let b = a + 1; b < 8; b++) {
    const diff =
      (VERTS[a][0] !== VERTS[b][0]) + (VERTS[a][1] !== VERTS[b][1]) + (VERTS[a][2] !== VERTS[b][2])
    if (diff === 1) EDGES.push([a, b])
  }
}

const TILT = Math.atan(1 / Math.sqrt(2)) // ~35.264° — true isometric

function project(v, theta) {
  const [x, y, z] = v
  // Spin about Y
  const x1 = x * Math.cos(theta) + z * Math.sin(theta)
  const z1 = -x * Math.sin(theta) + z * Math.cos(theta)
  // Isometric tilt about X
  const y2 = y * Math.cos(TILT) - z1 * Math.sin(TILT)
  const z2 = y * Math.sin(TILT) + z1 * Math.cos(TILT)
  // Orthographic: drop depth, keep it for the depth cue
  const s = SIZE * 0.21 // cube diagonal ~1.732 stays well inside the frame
  return [SIZE / 2 + x1 * s, SIZE / 2 - y2 * s, z2]
}

function frameSVG(theta) {
  const pts = VERTS.map((v) => project(v, theta))
  // Sort edges back-to-front by midpoint depth so the paint order is stable
  const lines = EDGES.map(([a, b]) => {
    const [x1, y1, za] = pts[a]
    const [x2, y2, zb] = pts[b]
    return { x1, y1, x2, y2, depth: (za + zb) / 2 }
  }).sort((p, q) => p.depth - q.depth)

  const body = lines
    .map((l) => {
      // Depth cue: rear edges thinner + fainter, front edges full copper
      const front = l.depth > 0
      const w = front ? 3 : 1.6
      const o = front ? 0.95 : 0.38
      return `  <line x1="${l.x1.toFixed(1)}" y1="${l.y1.toFixed(1)}" x2="${l.x2.toFixed(1)}" y2="${l.y2.toFixed(1)}" stroke="${ACCENT}" stroke-width="${w}" opacity="${o}" stroke-linecap="round"/>`
    })
    .join('\n')

  const dots = pts
    .filter((p) => p[2] > 0)
    .map((p) => `  <circle cx="${p[0].toFixed(1)}" cy="${p[1].toFixed(1)}" r="4" fill="${ACCENT}"/>`)
    .join('\n')

  return `<svg xmlns="http://www.w3.org/2000/svg" width="${SIZE}" height="${SIZE}" viewBox="0 0 ${SIZE} ${SIZE}">\n${body}\n${dots}\n</svg>\n`
}

mkdirSync(OUT_DIR, { recursive: true })
for (let i = 0; i < FRAMES; i++) {
  const theta = (i * 10 * Math.PI) / 180
  const name = `frame-${String(i).padStart(3, '0')}.svg`
  writeFileSync(join(OUT_DIR, name), frameSVG(theta))
}
console.log(`Wrote ${FRAMES} frames to ${OUT_DIR}`)
