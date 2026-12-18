import { useEffect, useRef, useState } from 'react'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'

// Scroll-scrubbed image sequence (GSAP image-sequence demo technique, driven
// by the same live-rect math the rest of this site uses instead of a
// ScrollTrigger): numbered frames preloaded as Image objects, a canvas draws
// the frame matching the component's travel through the viewport.
//
// Frames are the generated copper wireframe-cube placeholders in
// /sequence/ (see scripts/gen-sequence.mjs) — real product footage replaces
// them 1:1 later.
//
// Weak-GPU rules honored:
//   - rAF-throttled scroll listener, detached entirely while offscreen
//     (IntersectionObserver, same pattern as ShowcaseSection).
//   - Idle-skip: only redraws when the frame INDEX changes, not every frame.
//   - Reduced motion: one static frame, no scroll listener at all.

const FRAME_COUNT = 36
const framePath = (i) => `/sequence/frame-${String(i).padStart(3, '0')}.svg`

export default function ScrollSequence({ className = '' }) {
  const reduced = usePrefersReducedMotion()
  const wrapRef = useRef(null)
  const canvasRef = useRef(null)
  const imagesRef = useRef([])
  const drawnIndexRef = useRef(-1)
  const [ready, setReady] = useState(false)
  const [inView, setInView] = useState(false)

  // Preload all frames once.
  useEffect(() => {
    let loaded = 0
    let cancelled = false
    imagesRef.current = Array.from({ length: FRAME_COUNT }, (_, i) => {
      const img = new Image()
      img.onload = () => {
        loaded += 1
        if (!cancelled && loaded === FRAME_COUNT) setReady(true)
      }
      img.src = framePath(i)
      return img
    })
    return () => {
      cancelled = true
    }
  }, [])

  // Visibility gate — no scroll work, no drawing while offscreen.
  useEffect(() => {
    const el = wrapRef.current
    if (!el) return
    const io = new IntersectionObserver(([entry]) => setInView(entry.isIntersecting), {
      rootMargin: '10%',
    })
    io.observe(el)
    return () => io.disconnect()
  }, [])

  // Size the canvas to its box (dpr-capped), then drive the frame index from
  // the live rect: progress = travel of this element from entering the
  // viewport bottom to leaving the top — same clamp01 family as the rest of
  // the site, self-contained so it works in any host section.
  useEffect(() => {
    const wrap = wrapRef.current
    const canvas = canvasRef.current
    if (!wrap || !canvas || !ready) return
    const ctx = canvas.getContext('2d')
    const dpr = Math.min(window.devicePixelRatio || 1, 1.5)

    const draw = (index) => {
      const img = imagesRef.current[index]
      if (!img || !img.complete) return
      const w = canvas.width
      const h = canvas.height
      ctx.clearRect(0, 0, w, h)
      // Contain-fit, centered
      const s = Math.min(w / img.width, h / img.height)
      const dw = img.width * s
      const dh = img.height * s
      ctx.drawImage(img, (w - dw) / 2, (h - dh) / 2, dw, dh)
      drawnIndexRef.current = index
    }

    const resize = () => {
      const r = wrap.getBoundingClientRect()
      canvas.width = Math.max(1, Math.round(r.width * dpr))
      canvas.height = Math.max(1, Math.round(r.height * dpr))
      // Force a redraw at the current index after the backing store reset
      const idx = drawnIndexRef.current
      drawnIndexRef.current = -1
      draw(Math.max(0, idx))
    }
    const ro = new ResizeObserver(resize)
    ro.observe(wrap)
    resize()

    if (reduced) {
      // Static: a single legible three-quarter frame, no scroll listener.
      draw(4)
      return () => ro.disconnect()
    }
    if (!inView) {
      return () => ro.disconnect()
    }

    const clamp01 = (v) => Math.min(1, Math.max(0, v))
    let ticking = false
    const compute = () => {
      ticking = false
      const r = wrap.getBoundingClientRect()
      const vh = window.innerHeight
      // Travel through the viewport: 0 as the top edge enters at the bottom,
      // 1 as the bottom edge exits at the top.
      const p = clamp01((vh - r.top) / Math.max(1, vh + r.height))
      const index = Math.min(FRAME_COUNT - 1, Math.floor(p * FRAME_COUNT))
      // Idle-skip: same frame -> no draw call.
      if (index !== drawnIndexRef.current) draw(index)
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
      ro.disconnect()
    }
  }, [ready, inView, reduced])

  return (
    <div className={className}>
      <div
        ref={wrapRef}
        className="flex aspect-[16/10] w-full items-center justify-center rounded-lg border border-[var(--mid-warm)]/25 bg-[var(--mid-warm)]/[0.06]"
      >
        <canvas ref={canvasRef} className="h-full w-full" aria-hidden="true" />
      </div>
      <p className="mono mt-3 text-[11px] leading-relaxed text-[var(--mid-warm)]">
        placeholder sequence: real product footage TBD
      </p>
    </div>
  )
}
