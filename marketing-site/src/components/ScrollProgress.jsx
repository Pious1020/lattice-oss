import { useEffect, useRef } from 'react'
import { SECTION_COUNT, subscribeProgress } from '../lib/progressBus'

// Segmented scroll-progress bar per spec: thin (3px), fixed to the very top
// edge, one segment per top-level section (footer excluded), copper fill,
// mono "0X / 0Y" label. Wayfinding chrome only — writes straight to the DOM
// via the progress bus, zero React re-renders while scrolling.

export default function ScrollProgress() {
  const fillRefs = useRef([])
  const labelRef = useRef(null)
  const values = useRef(new Array(SECTION_COUNT).fill(0))

  useEffect(() => {
    return subscribeProgress((index, value) => {
      values.current[index] = value
      const fill = fillRefs.current[index]
      if (fill) fill.style.transform = `scaleX(${value})`
      // Active = the section currently mid-scroll; fall back to the last one
      // with any progress (e.g. resting at the very bottom, all at 1).
      // 0.995 threshold: rect-derived progress can hover at 0.999x forever
      // (float rounding at a pinned boundary), which would pin the label on
      // an already-finished section.
      let active = -1
      values.current.forEach((p, i) => {
        if (active === -1 && p > 0 && p < 0.995) active = i
      })
      if (active === -1) {
        values.current.forEach((p, i) => {
          if (p > 0) active = i
        })
        if (active === -1) active = 0
      }
      if (labelRef.current) {
        labelRef.current.textContent = `${String(active + 1).padStart(2, '0')} / ${String(
          SECTION_COUNT
        ).padStart(2, '0')}`
      }
    })
  }, [])

  return (
    <>
      <div
        aria-hidden="true"
        className="fixed inset-x-0 top-0 z-40 flex h-[3px] gap-[3px]"
      >
        {Array.from({ length: SECTION_COUNT }, (_, i) => (
          <div key={i} className="relative flex-1 overflow-hidden bg-[var(--mid-warm)]/25">
            <div
              ref={(el) => (fillRefs.current[i] = el)}
              className="absolute inset-0 origin-left bg-[var(--accent)]"
              style={{ transform: 'scaleX(0)' }}
            />
          </div>
        ))}
      </div>
      <span
        ref={labelRef}
        aria-hidden="true"
        className="mono fixed right-4 top-2.5 z-40 text-[10px] tracking-[0.2em] text-[var(--mid-warm)]"
      >
        01 / {String(SECTION_COUNT).padStart(2, '0')}
      </span>
    </>
  )
}
