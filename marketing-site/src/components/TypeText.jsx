import { useEffect, useRef, useState } from 'react'

// Adapted from react-bits' TextType (vendored at
// .claude/skills/design-references/vendor/react-bits/src/content/TextAnimations/TextType/TextType.jsx).
// Stripped for this site: no loop/delete/multi-sentence cycling, no gsap
// cursor tween (a CSS keyframe blink is enough and cheaper), types ONCE on
// scroll-into-view. Blinking BLOCK cursor per the terminal register the rest
// of the site's mono motif already uses. Accent copy only — headlines and
// primary body stay static-readable.
//
// Reduced motion: full text immediately, static cursor (no blink — the
// keyframe is gated behind a media query in index.css).

export default function TypeText({
  text,
  as: Tag = 'span',
  speed = 42, // ms per character
  initialDelay = 0,
  className = '',
  cursorClassName = '',
  hideCursorOnDone = false,
  reducedMotion = false,
  startOnVisible = true,
  onComplete,
}) {
  const [started, setStarted] = useState(!startOnVisible || reducedMotion)
  const [count, setCount] = useState(reducedMotion ? text.length : 0)
  const rootRef = useRef(null)
  const onCompleteRef = useRef(onComplete)
  onCompleteRef.current = onComplete

  useEffect(() => {
    if (started || !startOnVisible) return
    const el = rootRef.current
    if (!el) return
    const io = new IntersectionObserver(
      ([entry]) => {
        if (entry.isIntersecting) {
          setStarted(true)
          io.disconnect()
        }
      },
      { threshold: 0.2 }
    )
    io.observe(el)
    return () => io.disconnect()
  }, [started, startOnVisible])

  useEffect(() => {
    if (reducedMotion) {
      setCount(text.length)
      onCompleteRef.current?.()
      return
    }
    if (!started) return
    // Time-based (like DecryptedText): late ticks on a busy main thread
    // advance by elapsed wall time instead of stretching the animation.
    let id
    const begin = () => {
      const start = performance.now()
      const duration = speed * text.length
      id = setInterval(() => {
        const elapsed = performance.now() - start
        const n = Math.min(text.length, Math.max(1, Math.ceil((elapsed / duration) * text.length)))
        setCount(n)
        if (n >= text.length) {
          clearInterval(id)
          onCompleteRef.current?.()
        }
      }, speed)
    }
    const delayId = setTimeout(begin, initialDelay)
    return () => {
      clearTimeout(delayId)
      clearInterval(id)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [started, text, speed, initialDelay, reducedMotion])

  const done = count >= text.length

  return (
    <Tag ref={rootRef} className={className}>
      {/* Screen readers get the full text immediately */}
      <span className="sr-only">{text}</span>
      <span aria-hidden="true">{text.slice(0, count)}</span>
      {!(hideCursorOnDone && done) && (
        <span
          aria-hidden="true"
          className={`type-cursor ${cursorClassName}`}
          style={{ animationPlayState: reducedMotion ? 'paused' : undefined }}
        />
      )}
    </Tag>
  )
}
