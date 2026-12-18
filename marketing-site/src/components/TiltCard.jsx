import { useEffect, useRef } from 'react'
import { gsap } from '../lib/gsapSetup'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'

// Cursor-driven perspective tilt (GSAP cursor-driven-perspective-tilt demo
// pattern): outer wrapper carries `perspective`, inner element rotates
// rotateX/rotateY toward the cursor via gsap.quickTo, snaps back once the
// pointer leaves its bounds. Event-driven only — no persistent rAF loop;
// GSAP's ticker runs solely while a quickTo tween is live, so the effect is
// inherently idle when the pointer isn't moving (weak-GPU rule).
//
// Listens on `window`, not the card itself, and re-checks the card's live
// rect on every move (like Magnet.jsx) rather than relying on
// pointerenter/pointerleave bound to the element. That matters for cards
// that fade/scroll into place: an element-scoped listener only starts
// working after the pointer generates a fresh move event *while already
// inside* the (now-visible) box, so a tile that scrolls into position
// under an already-stationary cursor — or one whose entrance animation is
// still resolving when the mouse first lands on it — stays inert until the
// user happens to jiggle the mouse again. A global listener re-measures
// the rect every move regardless of when the card actually became
// interactive, so it's correct the instant it's on screen.
//
// Fully inert on touch / coarse pointers ((hover:hover) and (pointer:fine))
// and under reduced motion: children render untouched, zero listeners.

export default function TiltCard({
  children,
  max = 7, // degrees at the card's edge
  perspective = 900,
  className = '',
  style,
}) {
  const wrapRef = useRef(null)
  const innerRef = useRef(null)
  const reduced = usePrefersReducedMotion()

  useEffect(() => {
    if (reduced) return
    if (!window.matchMedia('(hover: hover) and (pointer: fine)').matches) return
    const wrap = wrapRef.current
    const inner = innerRef.current
    if (!wrap || !inner) return

    // quickTo pre-builds the tween — each pointermove just retargets it.
    const rx = gsap.quickTo(inner, 'rotationX', { duration: 0.4, ease: 'power2.out' })
    const ry = gsap.quickTo(inner, 'rotationY', { duration: 0.4, ease: 'power2.out' })
    let inside = false

    const settle = () => {
      // Slightly longer, softer settle so the snap-back reads as a release,
      // not a spring recoil.
      gsap.to(inner, {
        rotationX: 0,
        rotationY: 0,
        duration: 0.55,
        ease: 'power3.out',
        overwrite: 'auto',
      })
    }

    const onMove = (e) => {
      const r = wrap.getBoundingClientRect()
      const within =
        e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom
      if (!within) {
        if (inside) {
          inside = false
          settle()
        }
        return
      }
      inside = true
      const nx = (e.clientX - r.left) / Math.max(1, r.width) - 0.5 // -0.5..0.5
      const ny = (e.clientY - r.top) / Math.max(1, r.height) - 0.5
      ry(nx * 2 * max)
      rx(-ny * 2 * max)
    }
    window.addEventListener('pointermove', onMove, { passive: true })
    return () => {
      window.removeEventListener('pointermove', onMove)
      gsap.killTweensOf(inner)
      gsap.set(inner, { rotationX: 0, rotationY: 0, clearProps: 'transform' })
    }
  }, [reduced, max])

  return (
    <div
      ref={wrapRef}
      className={className}
      style={{ perspective: `${perspective}px`, ...style }}
    >
      <div ref={innerRef} style={{ transformStyle: 'preserve-3d' }}>
        {children}
      </div>
    </div>
  )
}
