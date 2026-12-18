// Tiny pub/sub for the segmented scroll-progress bar. Sections report their
// scroll-through progress (0..1) here; the bar writes straight to the DOM —
// no React re-renders on scroll.

// Hero → Pipeline → Showcase → Momentum-1 → Momentum-2 →
// Market-stat → Download+Waitlist (footer excluded per spec).
export const SECTION_COUNT = 7

const listeners = new Set()

export function setSectionProgress(index, value) {
  listeners.forEach((fn) => fn(index, value))
}

export function subscribeProgress(fn) {
  listeners.add(fn)
  return () => listeners.delete(fn)
}
