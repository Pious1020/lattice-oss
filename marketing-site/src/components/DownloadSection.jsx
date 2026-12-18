import { useState } from 'react'
import Reveal from './Reveal'
import SideRays from './SideRays'
import SpecularButton from './SpecularButton'
import TiltCard from './TiltCard'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'

// Section 5 — waitlist. A Formspree-backed email capture. Framed as
// updates/access-news — the product exists, this is not a "coming soon" form.

const FORMSPREE_ENDPOINT = 'https://formspree.io/f/xpqvrnvz'

function WaitlistForm() {
  const [email, setEmail] = useState('')
  const [status, setStatus] = useState('idle') // idle | sending | done | todo | error

  const onSubmit = async (e) => {
    e.preventDefault()
    if (!email) return
    if (!FORMSPREE_ENDPOINT) {
      // Honest placeholder state — no fabricated endpoint, no fake success.
      setStatus('todo')
      return
    }
    setStatus('sending')
    try {
      const res = await fetch(FORMSPREE_ENDPOINT, {
        method: 'POST',
        headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
        body: JSON.stringify({ email }),
      })
      setStatus(res.ok ? 'done' : 'error')
    } catch {
      setStatus('error')
    }
  }

  if (status === 'done') {
    return (
      <p className="mono text-sm text-[var(--mid-dark)]">
        Thanks, you&rsquo;re on the list.
      </p>
    )
  }

  return (
    <div className="flex w-full max-w-md flex-col items-center gap-3">
      <form onSubmit={onSubmit} className="flex w-full gap-2">
        <label htmlFor="waitlist-email" className="sr-only">
          Email address
        </label>
        <input
          id="waitlist-email"
          type="email"
          required
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          placeholder="you@example.com"
          className="mono w-full rounded-full border border-[var(--mid-warm)]/40 bg-transparent px-5 py-2.5 text-sm text-[var(--base-dark)] outline-none placeholder:text-[var(--mid-warm)] focus:border-[var(--accent)]"
        />
        <TiltCard max={6} perspective={600}>
          <SpecularButton
            type="submit"
            disabled={status === 'sending'}
            radius={999}
            lineColor="#B5651D"
            baseColor="#F7F5F2"
            textColor="#14120F"
            tint="#F7F5F2"
            tintOpacity={0}
            intensity={1}
            shineSize={14}
            className="whitespace-nowrap text-sm font-medium disabled:opacity-50"
            style={{ border: '1px solid color-mix(in srgb, var(--mid-dark) 50%, transparent)' }}
          >
            {status === 'sending' ? 'Sending…' : 'Join waitlist'}
          </SpecularButton>
        </TiltCard>
      </form>
      {status === 'todo' && (
        <p className="mono text-xs text-[var(--mid-warm)]">
          Waitlist isn&rsquo;t wired up yet. Formspree form ID pending (site TODO).
        </p>
      )}
      {status === 'error' && (
        <p className="mono text-xs text-[var(--accent)]">
          Something went wrong. Please try again.
        </p>
      )}
    </div>
  )
}

export default function DownloadSection({ sectionRef }) {
  const reduced = usePrefersReducedMotion()

  return (
    <section
      id="download"
      ref={sectionRef}
      className="relative flex min-h-screen flex-col items-center justify-center overflow-hidden bg-[var(--base)] px-6 py-32 text-center text-[var(--base-dark)]"
    >
      {/* Warm side-rays wash behind the closing CTA (react-bits SideRays,
          ogl shader — has its own IntersectionObserver gate). Kept subtle:
          low intensity/opacity so it reads as light, not a laser show. */}
      {!reduced && (
        <div aria-hidden="true" className="pointer-events-none absolute inset-0 opacity-40">
          <SideRays
            rayColor1="#B5651D"
            rayColor2="#8A8175"
            intensity={1.1}
            spread={2.4}
            origin="top-right"
            saturation={1}
            blend={0.55}
            falloff={1.9}
            speed={1.4}
          />
        </div>
      )}

      <Reveal as="p" className="relative z-10 mono mb-5 text-xs uppercase tracking-[0.25em] text-[var(--accent)]">
        Access
      </Reveal>
      <Reveal as="h2" delay={0.08} className="type-display mb-6 max-w-2xl text-4xl sm:text-5xl">
        Get Lattice.
      </Reveal>
      <Reveal as="p" delay={0.16} className="type-body mb-12 max-w-md text-base text-[var(--mid-dark)]">
        Leave an email and we&rsquo;ll let you know about updates and access.
      </Reveal>

      <Reveal delay={0.22} className="flex w-full flex-col items-center">
        <WaitlistForm />
      </Reveal>
    </section>
  )
}
