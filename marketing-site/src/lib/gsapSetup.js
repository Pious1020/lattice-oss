// Single registration point for GSAP + ScrollTrigger — import from here,
// never from 'gsap' directly, so the plugin is registered exactly once.
import gsap from 'gsap'
import { ScrollTrigger } from 'gsap/ScrollTrigger'

gsap.registerPlugin(ScrollTrigger)

export { gsap, ScrollTrigger }
