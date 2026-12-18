import { useCallback, useEffect, useRef, useState } from 'react'
import DecryptedText from './DecryptedText'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'

// Decrypt-text preloader per the LOADING SCREEN spec (pattern lifted from
// hirotos.com, see cinematic-scroll-reference). Near-black #14120F field,
// one honest status line decrypting left-to-right, ~1.4s total, then a
// fade handoff to the hero. The hex line below is decorative chrome only —
// random bytes that stop on load-complete, never a fabricated stat.

function HexTicker({ done }) {
  const ref = useRef(null)

  useEffect(() => {
    const el = ref.current
    if (!el) return
    if (done) {
      el.textContent = '>> LOAD COMPLETE'
      return
    }
    const id = setInterval(() => {
      const bytes = Array.from(
        { length: 8 },
        () => '0123456789ABCDEF'[Math.floor(Math.random() * 16)]
      ).join('')
      el.textContent = `>> 0x${bytes}`
    }, 48)
    return () => clearInterval(id)
  }, [done])

  return (
    <p
      ref={ref}
      aria-hidden="true"
      className="mono text-[11px] tracking-[0.25em] text-[var(--mid-warm)]"
    >
      {'>> 0x00000000'}
    </p>
  )
}

export default function Preloader({ onDone }) {
  const reduced = usePrefersReducedMotion()
  const [done, setDone] = useState(false)
  const [fading, setFading] = useState(false)
  const timers = useRef([])

  const handleComplete = useCallback(() => {
    setDone(true)
    timers.current.push(
      setTimeout(() => {
        setFading(true)
        timers.current.push(setTimeout(() => onDone(), 480))
      }, 320)
    )
  }, [onDone])

  useEffect(() => () => timers.current.forEach(clearTimeout), [])

  return (
    <div
      role="status"
      aria-label="Loading Lattice"
      className={`fixed inset-0 z-[100] flex flex-col items-center justify-center gap-5 bg-[#14120F] transition-opacity duration-500 ease-out ${
        fading ? 'pointer-events-none opacity-0' : 'opacity-100'
      }`}
    >
      <DecryptedText
        text="INITIALIZING LATTICE"
        speed={34}
        reducedMotion={reduced}
        onComplete={handleComplete}
        parentClassName="mono text-sm uppercase tracking-[0.35em] sm:text-base"
        className="text-[var(--base)]"
        encryptedClassName="text-[var(--mid-warm)]"
      />
      <HexTicker done={done} />
    </div>
  )
}
