import { useCallback, useEffect, useRef, useState } from 'react'
import Lenis from 'lenis'
import { gsap, ScrollTrigger } from './lib/gsapSetup'
import { SECTION_COUNT, setSectionProgress } from './lib/progressBus'
import { ScrollContext } from './lib/ScrollContext'
import { usePrefersReducedMotion } from './lib/useReducedMotion'
import Preloader from './components/Preloader'
import ScrollProgress from './components/ScrollProgress'
import Hero from './components/Hero'
import PipelineSection from './components/PipelineSection'
import ShowcaseSection from './components/ShowcaseSection'
import MomentumSection from './components/MomentumSection'
import MarketStatSection from './components/MarketStatSection'
import DownloadSection from './components/DownloadSection'
import Footer from './components/Footer'

// Section order (SECTION_COUNT lives in progressBus.js — single source):
// 0 hero · 1 pipeline · 2 showcase (pinned) · 3 momentum-1 ·
// 4 momentum-2 · 5 market-stat · 6 download.
// PINNED sections self-report progress through their own ScrollTrigger
// (pin spacers break rect math): the hero reports index 0, the showcase
// reports SHOWCASE_INDEX — the rect loop below skips both.
const SHOWCASE_INDEX = 2

// Gradient bridge between a light and a dark section, so background changes
// read as one continuous page instead of a hard cut between scenes. Pure CSS
// gradient: zero scroll-frame cost. MUST live at module scope — defining it
// inside App gives it a fresh identity per render, and React then remounts
// every bridge next to sections GSAP has re-parented into pin spacers, which
// crashes the commit (insertBefore on a moved node).
function Bridge({ from, to }) {
  // Eased multi-stop gradient in OKLab: a plain two-stop linear-gradient
  // bunches its perceived change at the light end and lands with a visible
  // band/seam at the dark section edge. The `grain` class matches the noise
  // texture the dark sections carry, so the boundary has no texture seam
  // either.
  const mix = (pct) => `color-mix(in oklab, var(${to}) ${pct}%, var(${from}))`
  return (
    <div
      aria-hidden="true"
      className="grain relative h-[36vh]"
      style={{
        background: `linear-gradient(to bottom, var(${from}) 0%, ${mix(9)} 22%, ${mix(
          32
        )} 44%, ${mix(62)} 66%, ${mix(88)} 84%, var(${to}) 100%)`,
      }}
    />
  )
}

export default function App() {
  const [loading, setLoading] = useState(true)
  const reduced = usePrefersReducedMotion()
  const sectionRefs = useRef([])
  const lenisRef = useRef(null)

  // Lenis smooth scroll, fed into ScrollTrigger.update() so the smooth
  // scroll and the scrubbed pinned timelines never fight (exact pattern from
  // cinematic-scroll-reference). Skipped entirely under reduced motion.
  useEffect(() => {
    if (reduced) return
    const lenis = new Lenis({ autoRaf: false })
    lenisRef.current = lenis
    lenis.on('scroll', ScrollTrigger.update)
    const raf = (time) => lenis.raf(time * 1000)
    gsap.ticker.add(raf)
    gsap.ticker.lagSmoothing(0)
    return () => {
      gsap.ticker.remove(raf)
      lenis.destroy()
      lenisRef.current = null
    }
  }, [reduced])

  // Lock scroll while the preloader runs; refresh trigger positions after
  // the handoff (the pinned sections' spacers change document height).
  useEffect(() => {
    document.body.style.overflow = loading ? 'hidden' : ''
    if (!loading) ScrollTrigger.refresh()
    return () => {
      document.body.style.overflow = ''
    }
  }, [loading])

  // Progress reporting for the non-pinned sections (1..N-1, minus the
  // showcase — pinned sections self-report; see note above). Measured from
  // live rects, not ScrollTriggers: the hero's pin spacer is inserted late
  // (after the GLB loads), and triggers created before it never re-measure
  // reliably — rects are always layout-true no matter when the spacer lands.
  useEffect(() => {
    let ticking = false
    const clamp01 = (v) => Math.min(1, Math.max(0, v))
    const compute = () => {
      ticking = false
      const vh = window.innerHeight
      for (let i = 1; i < SECTION_COUNT; i++) {
        if (i === SHOWCASE_INDEX) continue
        const el = sectionRefs.current[i]
        if (!el) continue
        const r = el.getBoundingClientRect()
        const p =
          i === SECTION_COUNT - 1
            ? clamp01((vh - r.top) / Math.max(1, r.height))
            : clamp01(-r.top / Math.max(1, r.height))
        setSectionProgress(i, p)
      }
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
  }, [])

  const scrollTo = useCallback(
    (target) => {
      const el = typeof target === 'string' ? document.querySelector(target) : target
      if (!el) return
      if (lenisRef.current) {
        lenisRef.current.scrollTo(el, { duration: 1.4 })
      } else {
        el.scrollIntoView({ behavior: reduced ? 'auto' : 'smooth' })
      }
    },
    [reduced]
  )

  const setRef = (i) => (el) => {
    sectionRefs.current[i] = el
  }

  return (
    <ScrollContext.Provider value={{ scrollTo }}>
      {loading && <Preloader onDone={() => setLoading(false)} />}

      <ScrollProgress />

      {/* Fixed wordmark — logo only, top-left, no menu (no nav bar by spec).
          TODO (Part B item 1): replace with the real wordmark SVG. */}
      <header>
        <a
          href="#hero"
          onClick={(event) => {
            event.preventDefault()
            scrollTo('#hero')
          }}
          aria-label="Lattice — back to top"
          className="fixed left-6 top-5 z-40 text-base font-medium tracking-tight text-[var(--mid-warm)] lg:left-10"
        >
          Lattice
        </a>
      </header>

      <main className="min-h-screen bg-[var(--base)] text-[var(--base-dark)]">
        {/* 1 — the signature moment */}
        <Hero sectionRefCb={setRef(0)} ready={!loading} />
        <Bridge from="--base-dark" to="--base" />

        {/* 2 — what it does (scroll timeline) */}
        <PipelineSection sectionRef={setRef(1)} />

        {/* 3 — product showcase (pinned scroll sequence, self-reports).
            Same light base as the pipeline above it, so no bridge needed:
            the rocket rises up into frame as its entrance instead. */}
        <ShowcaseSection sectionRef={setRef(SHOWCASE_INDEX)} index={SHOWCASE_INDEX} />

        {/* 4 — momentum beats (real screenshots pending, Part B item 6) */}
        <MomentumSection
          sectionRef={setRef(3)}
          id="momentum-1"
          eyebrow="CAD Stage"
          statement="Lattice changes the future of CAD."
          body="Assembly-level reasoning: multi-part fit, mates, and clearances from a plain-language brief. Not one shape at a time."
          screenshotLabel="Lattice CAD Stage showing pi5-case-base STL geometry"
          screenshotSrc="/screenshots/cad-stage.png"
        />
        <Bridge from="--base" to="--base-dark" />
        <MomentumSection
          sectionRef={setRef(4)}
          id="momentum-2"
          eyebrow="Evidence panel"
          statement="Trust the evidence, not the model."
          body="Results arrive with their check results attached: a deterministic pass/fail readout an engineer can actually inspect."
          screenshotLabel="Lattice Evidence panel for a finished pi5-case-base version"
          screenshotSrc="/screenshots/evidence-panel.png"
          dark
          flip
        />

        {/* 5 — market stat (cited) */}
        <MarketStatSection sectionRef={setRef(5)} />
        <Bridge from="--base-dark" to="--base" />

        {/* 6 — download + waitlist */}
        <DownloadSection sectionRef={setRef(6)} />
      </main>

      <Footer />
    </ScrollContext.Provider>
  )
}
