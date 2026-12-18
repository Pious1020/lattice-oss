import { useLayoutEffect, useRef } from 'react'
import { gsap } from '../lib/gsapSetup'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'
import ScrollSequence from './ScrollSequence'
import TiltCard from './TiltCard'
import TypeText from './TypeText'

// Momentum sections — full-screen declarative beats, each paired with a real
// screenshot slot. Copy loads in with the site's terminal register (typed
// eyebrow, decrypted statement/body — same animators the pipeline cards use,
// consistency over novelty). The screenshot slot either shows the
// blur-to-sharp placeholder (aircenter.space treatment) or, with the
// `sequence` prop, the scroll-scrubbed wireframe image sequence.

function ScreenshotPlaceholder({ label }) {
  return (
    <div className="flex aspect-[16/10] w-full items-center justify-center rounded-lg border border-dashed border-[var(--mid-warm)]/40 bg-[var(--mid-warm)]/[0.08]">
      <p className="mono px-6 text-center text-xs leading-relaxed text-[var(--mid-warm)]">
        [ real screenshot goes here: {label} ]
        <br />
        placeholder only (see Part B item 6)
      </p>
    </div>
  )
}

function Screenshot({ src, label, fit = 'cover', twin = false }) {
  if (!src) return <ScreenshotPlaceholder label={label} />
  return (
    <img
      src={src}
      alt={twin ? '' : label}
      aria-hidden={twin ? 'true' : undefined}
      loading="lazy"
      draggable="false"
      className={
        twin
          ? 'absolute inset-0 h-full w-full rounded-lg object-cover'
          : `relative block aspect-[16/10] w-full rounded-lg ${
              fit === 'contain' ? 'object-contain' : 'object-cover'
            }`
      }
    />
  )
}

export default function MomentumSection({
  sectionRef,
  id,
  eyebrow,
  statement,
  body,
  screenshotLabel,
  screenshotSrc,
  screenshotFit = 'cover',
  dark = false,
  flip = false,
  sequence = false,
}) {
  const imageRef = useRef(null)
  const blurRef = useRef(null)
  const reduced = usePrefersReducedMotion()

  // Blur-to-sharp reveal, scrubbed against scroll-entry (aircenter.space).
  // Implemented as a STATIC-blurred overlay whose opacity scrubs to 0 —
  // never animate filter: blur() itself; per-frame filter rasterization
  // froze the renderer outright on a weak-GPU machine during QA. Opacity
  // composites on the GPU from a cached layer; visually equivalent.
  // Skipped entirely in sequence mode (the canvas scrubs its own frames —
  // stacking a blurred twin on top of it would be motion on motion).
  useLayoutEffect(() => {
    if (sequence) return
    if (reduced) {
      if (blurRef.current) blurRef.current.style.opacity = '0'
      return
    }
    const ctx = gsap.context(() => {
      gsap.set(blurRef.current, { willChange: 'opacity' })
      gsap.fromTo(
        blurRef.current,
        { opacity: 1 },
        {
          opacity: 0,
          ease: 'none',
          scrollTrigger: {
            trigger: imageRef.current,
            start: 'top 95%',
            end: 'top 45%',
            scrub: true,
          },
        }
      )
    })
    return () => ctx.revert()
  }, [reduced, sequence])

  return (
    <section
      id={id}
      ref={sectionRef}
      className={`flex min-h-[85vh] items-center px-6 py-24 lg:px-10 ${
        dark
          ? 'grain relative overflow-hidden bg-[var(--base-dark)] text-[var(--base)]'
          : 'bg-[var(--base)] text-[var(--base-dark)]'
      }`}
    >
      <div className="relative z-10 mx-auto grid w-full max-w-6xl items-center gap-14 lg:grid-cols-2">
        <div className={flip ? 'lg:order-2' : ''}>
          {/* Typed entrances (view-triggered, once) — the exact animation
              the market-stat lead-in ("The CAD industry is valued at",
              TypeText @40ms/char) uses, tuned ~0.1s longer per review
              feedback: statement at 37ms/char ≈ lead-in duration + 0.1s. */}
          <TypeText
            as="p"
            text={eyebrow}
            speed={40}
            hideCursorOnDone
            reducedMotion={reduced}
            className="mono mb-5 text-xs uppercase tracking-[0.25em] text-[var(--accent)]"
          />
          <h2 className="type-display mb-7 text-4xl sm:text-5xl lg:text-6xl">
            <TypeText
              text={statement}
              speed={37}
              hideCursorOnDone
              reducedMotion={reduced}
              cursorClassName="text-[var(--accent)]"
            />
          </h2>
          <p
            className={`type-body max-w-md text-base ${
              dark ? 'text-[var(--base)]/70' : 'text-[var(--mid-dark)]'
            }`}
          >
            <TypeText
              text={body}
              speed={12}
              hideCursorOnDone
              reducedMotion={reduced}
              cursorClassName="text-[var(--accent)]"
            />
          </p>
        </div>
        {/* Cursor tilt wraps the WHOLE visual stack (placeholder + blurred
            twin move as one — their alignment never breaks), composed outside
            the glare-card so hover sweep, tilt, and scroll scrub each own a
            separate element's transform. */}
        <TiltCard className={flip ? 'lg:order-1' : ''}>
          {sequence ? (
            <div ref={imageRef} className="glare-card relative overflow-hidden rounded-lg">
              <ScrollSequence />
            </div>
          ) : (
            <div ref={imageRef} className="glare-card relative overflow-hidden rounded-lg">
              {screenshotFit === 'contain' && (
                <img
                  src={screenshotSrc}
                  alt=""
                  aria-hidden="true"
                  loading="lazy"
                  className="absolute inset-0 h-full w-full scale-110 object-cover opacity-35 blur-xl"
                />
              )}
              <Screenshot src={screenshotSrc} label={screenshotLabel} fit={screenshotFit} />
              {/* Static-blurred twin — opacity-scrubbed to 0 as the sharp copy
                  "comes into focus." Swap in the real screenshot in BOTH layers. */}
              <div
                ref={blurRef}
                aria-hidden="true"
                className="pointer-events-none absolute inset-0"
                style={{ filter: 'blur(14px)', transform: 'scale(1.03)' }}
              >
                <Screenshot src={screenshotSrc} label={screenshotLabel} fit={screenshotFit} twin />
              </div>
            </div>
          )}
        </TiltCard>
      </div>
    </section>
  )
}
