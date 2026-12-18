import { useEffect, useRef, useState } from 'react'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'
import DecryptedText from './DecryptedText'
import SideRays from './SideRays'
import TypeText from './TypeText'

// Market-stat beat — dark full-screen section between momentum-2 and
// Download. Sequence on scroll-enter:
//   1. typewriter types the lead-in
//   2. big mono count-up to $21.73B (rAF, eased, tabular-nums)
//   3. "We're here to disrupt it." resolves via decrypt
//
// CONTENT HONESTY: $21.73B is a REAL cited figure — The Business Research
// Company's CAD Software Global Market Report projects $20.3B (2025) →
// $21.73B (2026). The number, the "2026 projection" label, and the linked
// source line below must stay exactly consistent — do not round it, restyle
// it into "22B", or drop the year.

const STAT_VALUE = 21.73 // USD billions, 2026 projection (see source below)
const SOURCE_URL =
  'https://www.thebusinessresearchcompany.com/report/computer-aided-design-cad-software-global-market-report'
const COUNT_MS = 1800

function easeOutCubic(t) {
  return 1 - Math.pow(1 - t, 3)
}

export default function MarketStatSection({ sectionRef }) {
  const reduced = usePrefersReducedMotion()
  // phase: 0 = waiting for view, 1 = typing, 2 = counting, 3 = punchline
  const [phase, setPhase] = useState(reduced ? 3 : 0)
  const rootRef = useRef(null)
  const numRef = useRef(null)

  const setRefs = (el) => {
    rootRef.current = el
    sectionRef?.(el)
  }

  // Kick the sequence once on scroll-enter.
  useEffect(() => {
    if (reduced || phase !== 0) return
    const el = rootRef.current
    if (!el) return
    const io = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setPhase(1)
          io.disconnect()
        }
      },
      { threshold: 0.4 }
    )
    io.observe(el)
    return () => io.disconnect()
  }, [reduced, phase])

  // Count-up — rAF writing straight to the DOM node (no re-renders), eased.
  useEffect(() => {
    if (phase !== 2) return
    const node = numRef.current
    if (!node) return
    let raf
    const start = performance.now()
    const tick = (now) => {
      const t = Math.min(1, (now - start) / COUNT_MS)
      const v = STAT_VALUE * easeOutCubic(t)
      node.textContent = `$${v.toFixed(2)}B`
      if (t < 1) {
        raf = requestAnimationFrame(tick)
      } else {
        setPhase(3)
      }
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [phase])

  return (
    <section
      id="market"
      ref={setRefs}
      className="grain relative flex min-h-screen items-center overflow-hidden bg-[#14120F] px-6 py-32 text-[var(--base)] lg:px-10"
    >
      {/* Same SideRays instrument as Download, tuned differently (opposite
          corner, tighter spread, lower intensity) so the two dark-section
          treatments don't read as a copy-paste of each other. */}
      {!reduced && (
        <div aria-hidden="true" className="pointer-events-none absolute inset-0 opacity-30">
          <SideRays
            rayColor1="#B5651D"
            rayColor2="#3B3530"
            intensity={0.85}
            spread={1.6}
            origin="bottom-left"
            saturation={1.1}
            blend={0.6}
            falloff={2.1}
            speed={1.1}
          />
        </div>
      )}

      <div className="relative z-10 mx-auto flex w-full max-w-4xl flex-col items-center text-center">
        {/* 1 — typewriter lead-in */}
        <div className="mb-8 min-h-[1.5em]">
          {reduced ? (
            <p className="mono text-sm uppercase tracking-[0.25em] text-[var(--base)]/70 sm:text-base">
              The CAD industry is valued at
            </p>
          ) : (
            phase >= 1 && (
              <TypeText
                as="p"
                text="The CAD industry is valued at"
                speed={40}
                startOnVisible={false}
                hideCursorOnDone
                reducedMotion={false}
                onComplete={() => setPhase((p) => (p < 2 ? 2 : p))}
                className="mono text-sm uppercase tracking-[0.25em] text-[var(--base)]/70 sm:text-base"
                cursorClassName="text-[var(--accent)]"
              />
            )
          )}
        </div>

        {/* 2 — the count-up. The "2026 projection" chip label was pulled
            per review feedback; the year still lives in the citation link
            below so the number stays traceable to its source. */}
        <div className="mb-3">
          <p
            ref={numRef}
            className="mono text-7xl tracking-[-0.02em] text-[var(--base)] sm:text-8xl lg:text-9xl"
            style={{ fontVariantNumeric: 'tabular-nums' }}
          >
            {reduced ? `$${STAT_VALUE.toFixed(2)}B` : '$0.00B'}
          </p>
        </div>

        {/* 3 — the punchline (decrypt, or static under reduced motion) */}
        {/* min-height reserved in the display size's own em so the decrypt
            appearing at phase 3 never shifts the layout below it */}
        <div className="mb-14 mt-10 min-h-[1.1em] text-4xl sm:text-6xl">
          {phase >= 3 && (
            <h2 className="type-display text-4xl sm:text-6xl">
              <DecryptedText
                text="We're here to disrupt it."
                speed={26}
                reducedMotion={reduced}
                encryptedClassName="text-[var(--mid-warm)]"
              />
            </h2>
          )}
        </div>

        {/* REQUIRED citation — keep number/label/source exactly consistent */}
        <p className="mono text-xs leading-relaxed text-[var(--mid-warm)]">
          Source:{' '}
          <a
            href={SOURCE_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="link-wipe text-[var(--base)]/70"
          >
            The Business Research Company, CAD Software Global Market Report
            (2026 projection)
          </a>
        </p>
      </div>
    </section>
  )
}
