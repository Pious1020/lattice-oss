import { useLayoutEffect, useRef, useState } from 'react'
import { gsap, ScrollTrigger } from '../lib/gsapSetup'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'
import DecryptedText from './DecryptedText'
import Reveal from './Reveal'
import TiltCard from './TiltCard'

// Section 2 — "What it does", rebuilt as a Sui-style scroll TIMELINE:
// a vertical dotted line down the center that draws in as you scroll, a
// small square marker riding the scroll position, and numbered cards
// (01–06) alternating left/right of the line. Card titles/body resolve via
// the DecryptedText scramble (view-triggered, once), and each card carries
// a small isometric wireframe glyph — abstract line-art, not fake UI.
//
// Weak-GPU rules: the copper progress line is a scaleY scrub and the marker
// rides via translateY — transforms/opacity only, no layout/paint animation.
// The dotted track itself is static (faint), so no dash distortion.

const STEPS = [
  {
    n: '01',
    label: 'Spec',
    body: 'You describe the part in plain language: "mount a camera to a rail."',
    glyph: 'grid',
  },
  {
    n: '02',
    label: 'Generate',
    body: 'Lattice generates a parametric, multi-part assembly, not a single shape.',
    glyph: 'stack',
  },
  {
    n: '03',
    label: 'Sandbox',
    body: 'Generated build code executes in an isolated sandbox, never straight on your machine.',
    glyph: 'plane',
  },
  {
    n: '04',
    label: 'Check',
    body: 'An independent, deterministic geometry checker validates the result. Pass or fail, reproducible.',
    glyph: 'check',
  },
  {
    n: '05',
    label: 'Retry',
    body: 'Failures feed a bounded retry loop: a fixed number of attempts, not an endless spiral.',
    glyph: 'loop',
  },
  {
    n: '06',
    label: 'Output',
    body: 'Real STEP/STL files plus a BOM. Files you can machine, print, and build from.',
    glyph: 'output',
  },
]

// Small isometric wireframe glyphs, Sui-diagram flavored: 1px mid-warm
// strokes with a single copper accent line each. Hand-drawn isometric
// projection (30° axes), abstract on purpose.
function Glyph({ kind, drawn = false }) {
  const warm = 'var(--mid-warm)'
  const accent = 'var(--accent)'
  const common = { fill: 'none', strokeWidth: 1 }
  const ref = useRef(null)
  // Normalize every stroke to pathLength=1 so the CSS draw-in animation
  // (stroke-dashoffset 1 → 0, see .glyph-draw in index.css) works without
  // measuring real path lengths.
  useLayoutEffect(() => {
    ref.current?.querySelectorAll('path, ellipse').forEach((el) => {
      el.setAttribute('pathLength', '1')
    })
  }, [kind])
  return (
    <svg
      ref={ref}
      viewBox="0 0 120 96"
      className={`glyph-draw h-16 w-20 ${drawn ? 'drawn' : ''}`}
      aria-hidden="true"
    >
      {kind === 'grid' && (
        <g {...common} stroke={warm}>
          {/* grid cube — top face carries a 2x2 grid */}
          <path d="M 60 18 L 84 32 L 60 46 L 36 32 Z" />
          <path d="M 84 32 L 84 62 L 60 76 L 60 46 M 36 32 L 36 62 L 60 76" />
          <path d="M 48 25 L 72 39 M 72 25 L 48 39" stroke={warm} opacity="0.7" />
          <path d="M 60 18 L 60 46" stroke={accent} />
        </g>
      )}
      {kind === 'stack' && (
        <g {...common} stroke={warm}>
          {/* stacked boxes, offset */}
          <path d="M 52 58 L 76 72 L 52 86 L 28 72 Z M 28 72 L 28 60 L 52 74 L 52 86 M 76 72 L 76 60 L 52 74" />
          <path d="M 66 30 L 90 44 L 66 58 L 42 44 Z M 42 44 L 42 34 L 66 48 L 66 58 M 90 44 L 90 34 L 66 48" />
          <path d="M 66 30 L 66 20 L 90 34 L 90 44" stroke={accent} />
        </g>
      )}
      {kind === 'plane' && (
        <g {...common} stroke={warm}>
          {/* sandbox plane (dashed bounds) with a small cube inside */}
          <path d="M 60 34 L 104 58 L 60 82 L 16 58 Z" strokeDasharray="3 4" />
          <path d="M 60 42 L 74 50 L 60 58 L 46 50 Z M 46 50 L 46 60 L 60 68 L 60 58 M 74 50 L 74 60 L 60 68" />
          <path d="M 60 42 L 60 34" stroke={accent} />
        </g>
      )}
      {kind === 'check' && (
        <g {...common} stroke={warm}>
          {/* keyhole check — cube outline, checkmark cut into the top face */}
          <path d="M 60 18 L 88 34 L 88 64 L 60 80 L 32 64 L 32 34 Z" />
          <path d="M 60 18 L 60 48 M 60 48 L 88 34 M 60 48 L 32 34 M 60 48 L 60 80" opacity="0.5" />
          <path d="M 48 34 L 57 42 L 74 24" stroke={accent} strokeWidth="1.5" />
        </g>
      )}
      {kind === 'loop' && (
        <g {...common} stroke={warm}>
          {/* bounded retry loop — isometric ellipse arrow around a part */}
          <path d="M 60 44 L 72 51 L 60 58 L 48 51 Z" />
          <ellipse cx="60" cy="52" rx="34" ry="17" strokeDasharray="3 4" />
          <path d="M 26 52 A 34 17 0 0 1 60 35" stroke={accent} />
          <path d="M 56 30 L 60 35 L 54 38" stroke={accent} />
        </g>
      )}
      {kind === 'output' && (
        <g {...common} stroke={warm}>
          {/* output stack — flat exported layers + down arrow */}
          <path d="M 60 22 L 92 40 L 60 58 L 28 40 Z" />
          <path d="M 36 50 L 60 64 L 84 50" opacity="0.7" />
          <path d="M 44 60 L 60 70 L 76 60" opacity="0.45" />
          <path d="M 60 70 L 60 84 M 54 79 L 60 85 L 66 79" stroke={accent} />
        </g>
      )}
    </svg>
  )
}

function TimelineCard({ step, side, row, reduced }) {
  const ref = useRef(null)
  const [drawn, setDrawn] = useState(reduced)

  // Tile fades up (opacity + y, quick back.out) as the marker passes — once.
  // The glyph starts its stroke draw-in on the same trigger.
  useLayoutEffect(() => {
    if (reduced) return
    const el = ref.current
    const ctx = gsap.context(() => {
      gsap.set(el, { autoAlpha: 0, y: 34 })
      ScrollTrigger.create({
        trigger: el,
        start: 'top 78%',
        once: true,
        onEnter: () => {
          gsap.to(el, { autoAlpha: 1, y: 0, duration: 0.55, ease: 'back.out(1.6)' })
          setDrawn(true)
        },
      })
    })
    return () => ctx.revert()
  }, [reduced])

  return (
    <div
      ref={ref}
      style={{ gridRow: row }}
      className={`col-start-1 py-2 pl-10 md:pl-0 ${
        side === 'left' ? 'md:col-start-1 md:pr-16' : 'md:col-start-2 md:pl-16'
      }`}
    >
      {/* Tile around each step (Sui-style bordered card). TiltCard sits
          INSIDE the entrance-animated wrapper — GSAP owns the outer div's
          transform (fade-up), the tilt owns its own inner element, so the
          two never fight over one transform. */}
      <TiltCard className={`w-full max-w-md ${side === 'left' ? 'md:ml-auto' : ''}`}>
        <div className="w-full border border-[var(--mid-warm)]/35 bg-[var(--base)] p-6 text-left">
          <Glyph kind={step.glyph} drawn={drawn} />
          <p className="mono mb-3 mt-2">
            <span className="inline-block border border-[var(--mid-warm)]/40 px-2 py-0.5 text-xs tracking-[0.2em] text-[var(--accent)]">
              {step.n}
            </span>
            <span className="mono ml-2 text-xs tracking-[0.2em] text-[var(--mid-warm)]">/ 06</span>
          </p>
          <h3 className="mb-2 text-lg">
            <DecryptedText text={step.label} animateOn="view" speed={40} reducedMotion={reduced} encryptedClassName="text-[var(--mid-warm)]" />
          </h3>
          <p className="type-body max-w-sm text-sm text-[var(--mid-dark)]">
            <DecryptedText text={step.body} animateOn="view" speed={9} reducedMotion={reduced} encryptedClassName="text-[var(--mid-warm)]" />
          </p>
        </div>
      </TiltCard>
    </div>
  )
}

export default function PipelineSection({ sectionRef }) {
  const reduced = usePrefersReducedMotion()
  const timelineRef = useRef(null)
  const lineRef = useRef(null)
  const markerRef = useRef(null)

  // The copper line "draws" with scroll and the square marker rides its tip.
  // Driven from live rects every scroll frame (rAF-throttled, direct DOM
  // writes) instead of a ScrollTrigger scrub: pinned sections above insert
  // spacers late, and scrub triggers created against stale positions were
  // finishing the draw mid-timeline. Rects can't go stale.
  useLayoutEffect(() => {
    if (reduced) {
      // Static: line fully drawn, marker parked at the end.
      if (lineRef.current) lineRef.current.style.transform = 'scaleY(1)'
      return
    }
    const wrap = timelineRef.current
    const line = lineRef.current
    const marker = markerRef.current
    if (!wrap || !line || !marker) return
    let ticking = false
    const clamp01 = (v) => Math.min(1, Math.max(0, v))
    const compute = () => {
      ticking = false
      const r = wrap.getBoundingClientRect()
      // Two-point mapping: starts when the timeline's TOP crosses 78% of
      // the viewport, completes the moment its BOTTOM enters the viewport —
      // the draw visibly reaches step 06 while you're still reading the
      // timeline, never after it's gone.
      const a0 = window.innerHeight * 0.78
      const a1 = window.innerHeight * 1.0
      const p = clamp01((a0 - r.top) / Math.max(1, r.height - (a0 - a1)))
      line.style.transform = `scaleY(${p})`
      marker.style.transform = `translateY(${p * (r.height - 12)}px)`
    }
    const onScroll = () => {
      if (!ticking) {
        ticking = true
        requestAnimationFrame(compute)
      }
    }
    compute()
    window.addEventListener('scroll', onScroll, { passive: true })
    window.addEventListener('resize', onScroll)
    return () => {
      window.removeEventListener('scroll', onScroll)
      window.removeEventListener('resize', onScroll)
    }
  }, [reduced])

  return (
    <section
      id="pipeline"
      ref={sectionRef}
      className="bg-[var(--base)] px-6 pt-32 pb-24 text-[var(--base-dark)] lg:px-10"
    >
      <div className="mx-auto w-full max-w-5xl">
        <Reveal as="p" className="mono mb-5 text-xs uppercase tracking-[0.25em] text-[var(--accent)]">
          What it does
        </Reveal>
        <Reveal as="h2" delay={0.08} className="type-display mb-6 max-w-2xl text-4xl sm:text-5xl">
          From brief to verified part.
        </Reveal>
        <Reveal
          as="p"
          delay={0.16}
          className="type-body mb-20 max-w-xl text-base text-[var(--mid-dark)]"
        >
          Every run walks the same pipeline, and nothing reaches you until
          the geometry check says it holds together.
        </Reveal>

        {/* The timeline */}
        <div ref={timelineRef} className="relative">
          {/* Static dotted track — faint, full height. Left-aligned on
              mobile, centered from md up. */}
          <div
            aria-hidden="true"
            className="absolute bottom-0 top-0 left-[5px] w-px md:left-1/2 md:-ml-px"
            style={{
              backgroundImage:
                'repeating-linear-gradient(to bottom, color-mix(in srgb, var(--mid-warm) 45%, transparent) 0 3px, transparent 3px 9px)',
            }}
          />
          {/* Copper progress line — solid, scaleY-scrubbed (origin top). */}
          <div
            ref={lineRef}
            aria-hidden="true"
            className="absolute bottom-0 top-0 left-[5px] w-px bg-[var(--accent)] md:left-1/2 md:-ml-px"
            style={{ transform: 'scaleY(0)', transformOrigin: 'top center' }}
          />
          {/* Square marker riding the line (Sui's square rider, made
              prominent: filled copper with a soft halo). */}
          <div
            ref={markerRef}
            aria-hidden="true"
            className="absolute top-0 left-[5px] -ml-[7px] z-10 h-3.5 w-3.5 bg-[var(--accent)] md:left-1/2 md:-ml-[7px]"
            style={{
              boxShadow:
                '0 0 0 4px var(--base), 0 0 0 5px color-mix(in srgb, var(--accent) 45%, transparent), 0 0 18px color-mix(in srgb, var(--accent) 55%, transparent)',
            }}
          />

          <div className="grid grid-cols-1 gap-y-14 md:grid-cols-2 md:gap-y-20">
            {STEPS.map((step, i) => (
              <TimelineCard
                key={step.n}
                step={step}
                side={i % 2 === 0 ? 'left' : 'right'}
                row={i + 1}
                reduced={reduced}
              />
            ))}
          </div>
        </div>

      </div>
    </section>
  )
}
