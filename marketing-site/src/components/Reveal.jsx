import { useLayoutEffect, useRef } from 'react'
import { gsap } from '../lib/gsapSetup'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'

// Scroll-enter reveal used across every section per SCROLL ANIMATION EMPHASIS:
// fade + slide up, once, triggered when the element reaches 86% viewport.
// Stagger multi-line content by giving siblings incremental `delay` values.
// Reduced motion: renders static, no animation registered at all.

export default function Reveal({
  as: Tag = 'div',
  delay = 0,
  y = 26,
  className = '',
  children,
  ...rest
}) {
  const ref = useRef(null)
  const reduced = usePrefersReducedMotion()

  useLayoutEffect(() => {
    if (reduced) return
    const ctx = gsap.context(() => {
      gsap.fromTo(
        ref.current,
        { autoAlpha: 0, y },
        {
          autoAlpha: 1,
          y: 0,
          duration: 0.9,
          ease: 'power3.out',
          delay,
          scrollTrigger: { trigger: ref.current, start: 'top 86%', once: true },
        }
      )
    })
    return () => ctx.revert()
  }, [reduced, delay, y])

  return (
    <Tag ref={ref} className={className} {...rest}>
      {children}
    </Tag>
  )
}
