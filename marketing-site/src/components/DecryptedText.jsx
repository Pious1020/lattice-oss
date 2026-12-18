import { useEffect, useRef, useState } from 'react'

// Adapted from react-bits' DecryptedText (vendored at
// .claude/skills/design-references/vendor/react-bits/.../DecryptedText.jsx).
// Changes from the original: framer-motion dependency removed (plain spans),
// hover/click/reverse paths stripped, and two trigger modes:
//   animateOn="mount" — fires immediately (the preloader path; the original
//     only exposes hover/click/view triggers).
//   animateOn="view"  — fires once when scrolled into view (IntersectionObserver),
//     matching sui.io's in-page scroll-triggered card labels. Until then the
//     text sits as a static scramble (it's below the viewport anyway).
// Sequential left-to-right reveal; unrevealed characters cycle through a
// numeric/hex/symbol-heavy charset so it reads as a terminal decryption
// readout, not gibberish letters (per the LOADING SCREEN spec).

const DEFAULT_CHARSET = '0123456789ABCDEF#*_>%<!'

function scramble(text, revealedCount, charset) {
  return text
    .split('')
    .map((char, i) => {
      if (char === ' ') return ' '
      if (i < revealedCount) return char
      return charset[Math.floor(Math.random() * charset.length)]
    })
    .join('')
}

export default function DecryptedText({
  text,
  speed = 34,
  characters = DEFAULT_CHARSET,
  className = '',
  encryptedClassName = '',
  parentClassName = '',
  reducedMotion = false,
  animateOn = 'mount', // 'mount' | 'view'
  onComplete,
}) {
  const [started, setStarted] = useState(animateOn === 'mount' || reducedMotion)
  const [revealed, setRevealed] = useState(reducedMotion ? text.length : 0)
  const [display, setDisplay] = useState(reducedMotion ? text : () => scramble(text, 0, characters))
  const rootRef = useRef(null)
  const onCompleteRef = useRef(onComplete)
  onCompleteRef.current = onComplete

  // View trigger — fire once on scroll-into-view, then disconnect.
  useEffect(() => {
    if (started || animateOn !== 'view') return
    const el = rootRef.current
    if (!el) return
    const io = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setStarted(true)
          io.disconnect()
        }
      },
      { threshold: 0.1 }
    )
    io.observe(el)
    return () => io.disconnect()
  }, [started, animateOn])

  useEffect(() => {
    if (reducedMotion) {
      // Reduced motion: final text shown immediately, no scramble.
      setDisplay(text)
      setRevealed(text.length)
      onCompleteRef.current?.()
      return
    }
    if (!started) return
    // Time-based, not tick-based: on a busy main thread (initial load,
    // GLB parse, shader compile) interval ticks fire late — deriving the
    // reveal from elapsed wall time keeps total duration on spec even when
    // frames drop, instead of stretching a ~700ms reveal into seconds.
    const start = performance.now()
    const duration = speed * text.length
    const id = setInterval(() => {
      const elapsed = performance.now() - start
      const count = Math.min(text.length, Math.max(1, Math.ceil((elapsed / duration) * text.length)))
      setRevealed(count)
      setDisplay(scramble(text, count, characters))
      if (count >= text.length) {
        clearInterval(id)
        onCompleteRef.current?.()
      }
    }, speed)
    return () => clearInterval(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [text, speed, characters, reducedMotion, started])

  return (
    <span
      ref={rootRef}
      className={parentClassName}
      style={{ display: 'inline-block', whiteSpace: 'pre-wrap' }}
    >
      {/* Screen readers get the real text, never the scramble */}
      <span className="sr-only">{text}</span>
      <span aria-hidden="true">
        {display.split('').map((char, i) => (
          <span key={i} className={i < revealed ? className : encryptedClassName}>
            {char}
          </span>
        ))}
      </span>
    </span>
  )
}
