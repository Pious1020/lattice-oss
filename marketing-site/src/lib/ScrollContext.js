import { createContext, useContext } from 'react'

// Provides Lenis-aware smooth scrolling to any component (CTAs, wordmark).
// Falls back to native scrollIntoView when Lenis isn't running (reduced motion).
export const ScrollContext = createContext({ scrollTo: () => {} })

export function useScrollTo() {
  return useContext(ScrollContext).scrollTo
}
