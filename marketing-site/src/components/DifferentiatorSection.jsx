import Reveal from './Reveal'

// Section 3 — the differentiator: deterministic verification, framed plainly.
// The "56 checks passed" line is REAL output (per spec — keep it). The three
// mono chips are confirmed positioning attributes, not invented check names.

export default function DifferentiatorSection({ sectionRef }) {
  return (
    <section
      id="verification"
      ref={sectionRef}
      className="grain relative flex min-h-screen items-center overflow-hidden bg-[var(--base-dark)] px-6 py-32 text-[var(--base)] lg:px-10"
    >
      <div className="relative z-10 mx-auto w-full max-w-5xl">
        <Reveal as="p" className="mono mb-5 text-xs uppercase tracking-[0.25em] text-[var(--accent)]">
          The differentiator
        </Reveal>
        <Reveal
          as="h2"
          delay={0.08}
          className="type-display mb-6 max-w-2xl text-4xl sm:text-5xl"
        >
          Independent geometry checking. Not &ldquo;trust the AI.&rdquo;
        </Reveal>
        <Reveal
          as="p"
          delay={0.16}
          className="type-body mb-16 max-w-xl text-base text-[var(--base)]/70"
        >
          Every output is verified by a non-AI, deterministic checker, the
          kind of pass/fail signal an engineer would trust from a real
          CAM/CAE tool, not another model&rsquo;s guess about its own work.
        </Reveal>

        {/* The check-result motif, given real visual weight */}
        <Reveal delay={0.2} className="border-t border-[var(--mid-warm)]/25 pt-10">
          <p className="mono mb-6 flex flex-wrap items-center gap-x-4 gap-y-2 text-xl text-[var(--base)] sm:text-2xl">
            <span className="inline-block h-2 w-2 rounded-full bg-[var(--accent)]" />
            56 checks passed · 0 errors · 1 warning
          </p>
          <div className="mono flex flex-wrap gap-x-8 gap-y-2 text-xs uppercase tracking-[0.2em] text-[var(--mid-warm)]">
            <span>deterministic</span>
            <span>reproducible</span>
            <span>independent of the model</span>
          </div>
        </Reveal>
      </div>
    </section>
  )
}
