import {
  Component,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import { Canvas, useFrame } from '@react-three/fiber'
import { useGLTF } from '@react-three/drei'
import * as THREE from 'three'
import { gsap } from '../lib/gsapSetup'
import { setSectionProgress } from '../lib/progressBus'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'
import TiltCard from './TiltCard'
import TypeText from './TypeText'

// PRODUCT SHOWCASE — pinned scroll sequence. NASA's Saturn V (public
// domain, github.com/nasa/NASA-3D-Resources) rises up into frame, then
// converts into a wireframe CAD blueprint mid-scroll (the Jesko-Jets-style
// "vehicle becomes its own technical drawing" beat, done with a real
// material swap instead of a photo crossfade).
//
// One tall (300vh) section with a sticky full-screen stage — native scroll,
// no GSAP pin. A paused timeline's playhead is set from the section's live
// rect each frame. Beats (timeline positions 0..1):
//   a  0.00–0.18  rocket rises from below into the dashed HUD ring — this
//                 doubles as the section's entrance, so the pin never
//                 "cuts" in: content is already moving as it arrives
//   b  0.06–0.60  HUD ring fades in and slowly rotates; rocket spins
//   c  0.24–0.66  "Real parts." flies in from the right BEHIND the rocket,
//                 holds, then exits left
//   B  0.44–0.58  BLUEPRINT: materials crossfade to wireframe while a
//                 drafting grid fades in behind the model
//   d  0.62–0.74  scene fades out; flat card flips in (rotateY -90 → 0)
//   e  0.74–1.00  card row scrubs left across five real product captures,
//                 then drifts up/fades before the pin releases
//
// Carousel cards use fresh WindowServer captures from the packaged macOS app.
// Weak-GPU rules honored: transforms/opacity only,
// Canvas frameloop pauses via IntersectionObserver when offscreen.

const MODEL_URL = '/models/saturn-v.glb'

// Orientation/framing constants — tuned by eye in browser QA.
const ROCKET = {
  fit: 3.55, // world units the rocket's longest dimension is normalized to
  baseRotation: [0, 0, 0], // outer orientation fix if the GLB isn't Y-up
  startY: -2.35, // world Y the rocket rises from — nose already peeking up
  // over the bottom edge while the section is still scrolling in, so the
  // pipeline flows into this scene instead of cutting to an empty field
}

class ModelErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { failed: false }
  }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    // Model failing to load leaves the type/carousel beats intact — never
    // a crash or a blank pin.
    return this.state.failed ? null : this.props.children
  }
}

function Rocket({ poseRef, reducedMotion }) {
  const gltf = useGLTF(MODEL_URL)
  const { scene } = gltf
  const norm = useRef(null) // normalization wrapper — scene itself stays untouched
  const lift = useRef(null) // scroll-driven rise + spin
  const mats = useRef([])

  useLayoutEffect(() => {
    mats.current = []
    scene.traverse((o) => {
      if (o.isMesh) {
        if (!o.userData.retoned) {
          o.material = new THREE.MeshStandardMaterial({
            color: '#B5651D',
            roughness: 0.45,
            metalness: 0.6,
            transparent: true,
          })
          o.userData.retoned = true
        }
        mats.current.push(o.material)
      }
    })
    // Normalize on the WRAPPER group (never the scene) so re-runs
    // (StrictMode/HMR) stay idempotent — measuring an already-scaled scene
    // was the glove-sizing bug, don't repeat it.
    scene.updateMatrixWorld(true)
    const box = new THREE.Box3().setFromObject(scene)
    const center = box.getCenter(new THREE.Vector3())
    const dims = box.getSize(new THREE.Vector3())
    const maxDim = Math.max(dims.x, dims.y, dims.z) || 1
    const s = ROCKET.fit / maxDim
    const g = norm.current
    g.scale.setScalar(s)
    g.position.set(-center.x * s, -center.y * s, -center.z * s)
  }, [scene])

  useFrame((state) => {
    const pose = poseRef.current
    const l = lift.current
    if (!l) return
    const t = state.clock.elapsedTime
    l.position.y = pose.rocketY + (reducedMotion ? 0 : Math.sin(t * 0.7) * 0.05)
    l.rotation.y = pose.spin + (reducedMotion ? 0 : Math.sin(t * 0.3) * 0.05)
    // Blueprint crossfade: flip to wireframe mid-swap, masked by an
    // opacity dip (wireframe isn't tweenable, opacity is).
    const b = pose.blueprint
    const wire = b > 0.5
    const opacity = 1 - Math.sin(b * Math.PI) * 0.55
    for (const m of mats.current) {
      if (m.wireframe !== wire) m.wireframe = wire
      m.opacity = opacity
    }
  })

  return (
    <group rotation={ROCKET.baseRotation}>
      <group ref={lift}>
        <group ref={norm}>
          <primitive object={scene} />
        </group>
      </group>
    </group>
  )
}

useGLTF.preload(MODEL_URL)

// Dashed-circle / crosshair HUD frame — SVG, mid-warm strokes with one small
// copper status dot (precision-instrument accent per the palette rules).
// Centered via inset+margin, NOT translate classes — GSAP owns this element's
// transform (rotate scrub) and would clobber a class-based translate.
function HudFrame({ innerRef, visible = false }) {
  return (
    <div
      ref={innerRef}
      aria-hidden="true"
      className="pointer-events-none absolute inset-0 m-auto h-[64vmin] w-[64vmin]"
      style={visible ? undefined : { opacity: 0, visibility: 'hidden' }}
    >
      <svg viewBox="0 0 400 400" className="h-full w-full">
        <circle
          cx="200"
          cy="200"
          r="178"
          fill="none"
          stroke="var(--mid-warm)"
          strokeWidth="1"
          strokeDasharray="2 7"
          opacity="0.8"
        />
        <circle cx="200" cy="200" r="150" fill="none" stroke="var(--mid-warm)" strokeWidth="0.5" opacity="0.35" />
        {/* Crosshair ticks at the cardinal points */}
        {[
          [200, 8, 200, 30],
          [200, 370, 200, 392],
          [8, 200, 30, 200],
          [370, 200, 392, 200],
        ].map(([x1, y1, x2, y2], i) => (
          <line key={i} x1={x1} y1={y1} x2={x2} y2={y2} stroke="var(--mid-warm)" strokeWidth="1" />
        ))}
        {/* Corner brackets */}
        <path d="M 52 68 L 52 52 L 68 52" fill="none" stroke="var(--mid-warm)" strokeWidth="1" />
        <path d="M 332 52 L 348 52 L 348 68" fill="none" stroke="var(--mid-warm)" strokeWidth="1" />
        <path d="M 348 332 L 348 348 L 332 348" fill="none" stroke="var(--mid-warm)" strokeWidth="1" />
        <path d="M 68 348 L 52 348 L 52 332" fill="none" stroke="var(--mid-warm)" strokeWidth="1" />
        {/* Copper status dot riding the dashed ring */}
        <circle cx="200" cy="22" r="3.5" fill="var(--accent)" />
      </svg>
    </div>
  )
}

const CARDS = [
  { label: 'Design Map', src: '/screenshots/design-map.png', fit: 'object-cover' },
  { label: 'CAD Stage', src: '/screenshots/cad-stage.png', fit: 'object-cover' },
  { label: 'Evidence panel', src: '/screenshots/evidence-panel.png', fit: 'object-cover' },
  { label: 'Forge + Chat', src: '/screenshots/forge-chat.png', fit: 'object-cover' },
  { label: 'STL output', src: '/screenshots/stl-output.png', fit: 'object-cover' },
]

function CarouselCard({ label, src, fit, index }) {
  return (
    // TiltCard wraps the card ONLY: GSAP scrubs the track's x outside this
    // wrapper, the tilt rotates its own inner element — separate transforms,
    // no fighting. shrink-0 moves up so the flex track still can't squeeze it.
    <TiltCard className="shrink-0">
      <div
        className="relative aspect-[16/10] w-[72vw] shrink-0 overflow-hidden rounded-lg border border-[var(--mid-warm)]/35 bg-[var(--base-dark)] sm:w-[46vw] lg:w-[34vw]"
      >
        <img
          src={src}
          alt=""
          aria-hidden="true"
          loading="lazy"
          className="absolute inset-0 h-full w-full scale-110 object-cover opacity-40 blur-xl"
        />
        <img
          src={src}
          alt={`${label} in the Lattice macOS app`}
          loading="lazy"
          className={`absolute inset-0 h-full w-full ${fit}`}
        />
        <div className="absolute inset-0 flex flex-col justify-between bg-gradient-to-b from-black/45 via-transparent to-black/70 p-6 text-white">
          <p className="mono text-xs tracking-[0.2em] text-white/90">
            {String(index + 1).padStart(2, '0')}{' '}
            <span className="text-white/60">/ {String(CARDS.length).padStart(2, '0')}</span>
          </p>
          <div>
            <TypeText
              as="p"
              text={label}
              speed={46}
              className="text-lg"
              cursorClassName="text-[var(--accent)]"
              hideCursorOnDone
            />
            <p className="mono mt-1 text-[11px] leading-relaxed text-white/70">
              Real app capture · pi5-case-base.stl
            </p>
          </div>
        </div>
      </div>
    </TiltCard>
  )
}

function ShowcaseCanvas({ poseRef, reduced, inView, wrapRef }) {
  return (
    <div ref={wrapRef} className="absolute inset-0" aria-hidden="true">
      <Canvas
        dpr={[1, 1.5]}
        camera={{ position: [0, 0.35, 6.4], fov: 38 }}
        frameloop={reduced ? 'demand' : inView ? 'always' : 'never'}
        gl={{ antialias: true, alpha: true }}
      >
        <hemisphereLight args={['#f7f5f2', '#3b3530', 0.65]} />
        <directionalLight position={[4.5, 6, 5]} intensity={1.5} color="#fff4e8" />
        <directionalLight position={[-6, 2.5, -4]} intensity={0.5} color="#b5651d" />
        <Suspense fallback={null}>
          <ModelErrorBoundary>
            <Rocket poseRef={poseRef} reducedMotion={reduced} />
          </ModelErrorBoundary>
        </Suspense>
      </Canvas>
    </div>
  )
}

export default function ShowcaseSection({ sectionRef, index }) {
  const reduced = usePrefersReducedMotion()
  const [sectionEl, setSectionEl] = useState(null)
  const [inView, setInView] = useState(false)
  const poseRef = useRef({ rocketY: ROCKET.startY, spin: 0, blueprint: 0 })
  const canvasWrapRef = useRef(null)
  const hudRef = useRef(null)
  const gridRef = useRef(null)
  const headlineRef = useRef(null)
  const carouselWrapRef = useRef(null)
  const trackRef = useRef(null)
  const sectionRefCbRef = useRef(sectionRef)
  sectionRefCbRef.current = sectionRef

  const setRef = useCallback((el) => {
    if (el) setSectionEl(el)
    sectionRefCbRef.current?.(el)
  }, [])

  // Pause the WebGL frameloop when the section is offscreen — required on
  // this machine (weak GPU), same pattern as Hero.jsx.
  useEffect(() => {
    if (!sectionEl) return
    const io = new IntersectionObserver(([entry]) => setInView(entry.isIntersecting), {
      rootMargin: '15%',
    })
    io.observe(sectionEl)
    return () => io.disconnect()
  }, [sectionEl])

  // NO GSAP PIN. The section is a tall (300vh) normal-flow block with a
  // sticky full-screen stage inside it — visually identical to a pin, but
  // native scrolling end to end: no pin spacers re-parenting DOM (source of
  // the bleed-through, stale-trigger, and "teleported to a new page" issues),
  // and the sections above/below flow into it seamlessly. The beat timeline
  // is built PAUSED and its playhead is set directly from the section's
  // live rect each scroll frame.
  useLayoutEffect(() => {
    if (!sectionEl || reduced) return
    const pose = poseRef.current
    let tl
    const ctx = gsap.context(() => {
      const track = trackRef.current
      tl = gsap.timeline({ paused: true, defaults: { ease: 'none' } })

      // a — the rocket rises from below into frame: the section's entrance
      // is motion already underway, not a scene cut. Slower rise = more of
      // the pin spent visibly "arriving," less like a teleport.
      tl.to(pose, { rocketY: 0, duration: 0.26, ease: 'power1.out' }, 0)

      // b — HUD frame fades in and slowly rotates like an instrument dial.
      tl.fromTo(hudRef.current, { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.09 }, 0.08)
      tl.fromTo(hudRef.current, { rotate: 0 }, { rotate: 60, duration: 0.52 }, 0.08)

      // Slow rocket spin, scrubbed across the scene beats.
      tl.to(pose, { spin: Math.PI * 1.6, duration: 0.62 }, 0)

      // B — BLUEPRINT: materials crossfade to wireframe while the drafting
      // grid fades in behind the model.
      tl.to(pose, { blueprint: 1, duration: 0.14 }, 0.44)
      tl.fromTo(gridRef.current, { autoAlpha: 0 }, { autoAlpha: 1, duration: 0.1 }, 0.44)

      // c — oversized display text flies in from the right, holds, exits left.
      tl.fromTo(
        headlineRef.current,
        { x: () => window.innerWidth },
        { x: 0, duration: 0.2, ease: 'power1.out' },
        0.24
      )
      tl.to(
        headlineRef.current,
        { x: () => -window.innerWidth * 1.2, duration: 0.16, ease: 'power1.in' },
        0.5
      )

      // d — scene fades out; flat card (carousel at its first card) flips in.
      tl.to(hudRef.current, { autoAlpha: 0, duration: 0.08 }, 0.6)
      tl.to(gridRef.current, { autoAlpha: 0, duration: 0.08 }, 0.6)
      tl.to(canvasWrapRef.current, { autoAlpha: 0, duration: 0.1 }, 0.62)
      tl.fromTo(
        carouselWrapRef.current,
        { autoAlpha: 0, rotateY: -90 },
        { autoAlpha: 1, rotateY: 0, duration: 0.12, ease: 'power1.out' },
        0.62
      )

      // e — the card row scrubs left with the remaining scroll.
      tl.to(
        track,
        {
          x: () => -(track.scrollWidth - (track.parentElement?.clientWidth ?? 0)),
          duration: 0.23,
        },
        0.74
      )
      // Soft exit right at the end: cards drift up and fade just before the
      // sticky stage releases — no dead scroll on an empty field.
      tl.to(
        carouselWrapRef.current,
        { autoAlpha: 0, y: -48, duration: 0.03, ease: 'power1.in' },
        0.97
      )
    }, sectionEl)

    // Drive the playhead from the live rect: progress = how far the tall
    // section has scrolled while its sticky stage is latched. Layout-true
    // at all times, no trigger positions to go stale.
    let ticking = false
    const clamp01 = (v) => Math.min(1, Math.max(0, v))
    const compute = () => {
      ticking = false
      const r = sectionEl.getBoundingClientRect()
      const p = clamp01(-r.top / Math.max(1, r.height - window.innerHeight))
      tl?.progress(p)
      setSectionProgress(index, p)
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
      ctx.revert()
    }
  }, [sectionEl, reduced, index])

  // Reduced motion: plain progress reporting from the same rect math, so
  // the progress bar contract still holds.
  useEffect(() => {
    if (!sectionEl || !reduced) return
    let ticking = false
    const clamp01 = (v) => Math.min(1, Math.max(0, v))
    const compute = () => {
      ticking = false
      const r = sectionEl.getBoundingClientRect()
      setSectionProgress(index, clamp01(-r.top / Math.max(1, r.height)))
    }
    const onScroll = () => {
      if (!ticking) {
        ticking = true
        requestAnimationFrame(compute)
      }
    }
    compute()
    window.addEventListener('scroll', onScroll, { passive: true })
    return () => window.removeEventListener('scroll', onScroll)
  }, [sectionEl, reduced, index])

  /* ---------- Reduced motion: static composed frame, no pin ---------- */
  if (reduced) {
    return (
      <section
        id="showcase"
        ref={setRef}
        className="bg-[var(--base)] px-6 py-32 text-[var(--base-dark)] lg:px-10"
      >
        <div className="mx-auto w-full max-w-6xl">
          <p className="mono mb-5 text-xs uppercase tracking-[0.25em] text-[var(--accent)]">
            Showcase
          </p>
          <h2 className="type-display mb-10 text-5xl sm:text-7xl">Real parts.</h2>
          <div className="relative mb-6 h-[60vh] overflow-hidden rounded-lg border border-[var(--mid-warm)]/25">
            <ShowcaseCanvas poseRef={poseRef} reduced inView={inView} wrapRef={canvasWrapRef} />
            <HudFrame innerRef={hudRef} visible />
          </div>
          <p className="mono mb-12 text-[11px] leading-relaxed text-[var(--mid-warm)]">
            Shown: NASA&rsquo;s Saturn V
          </p>
          <div className="flex gap-6 overflow-x-auto pb-4">
            {CARDS.map((c, i) => (
              <CarouselCard key={c.label} {...c} index={i} />
            ))}
          </div>
        </div>
      </section>
    )
  }

  /* ---------- Full sequence: tall section + sticky stage (no pin) ---------- */
  return (
    <section
      id="showcase"
      ref={setRef}
      // Taller section = more physical scroll per unit of timeline progress
      // (less sensitive/twitchy), most noticeable on the card-scrub tail
      // (beats d/e) since that's the segment users spend the most scroll
      // time actively looking at.
      className="relative h-[400vh] bg-[var(--base)] text-[var(--base-dark)]"
    >
      <div className="sticky top-0 h-screen overflow-hidden">
      {/* c — oversized display text, BEHIND the 3D canvas (earlier sibling,
          both positioned) so the rocket passes in front of it */}
      <div className="pointer-events-none absolute inset-0 flex items-center overflow-hidden">
        <h2
          ref={headlineRef}
          className="type-display whitespace-nowrap pl-[6vw] text-[clamp(4rem,14vw,13rem)]"
          style={{ transform: 'translateX(100vw)' }}
        >
          Real parts.
        </h2>
      </div>

      {/* Drafting grid — fades in during the blueprint beat; sits above the
          headline but behind the transparent canvas */}
      <div
        ref={gridRef}
        aria-hidden="true"
        className="pointer-events-none absolute inset-0"
        style={{
          opacity: 0,
          visibility: 'hidden',
          backgroundImage:
            'repeating-linear-gradient(to right, color-mix(in srgb, var(--mid-warm) 28%, transparent) 0 1px, transparent 1px 44px), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--mid-warm) 28%, transparent) 0 1px, transparent 1px 44px), repeating-linear-gradient(to right, color-mix(in srgb, var(--accent) 30%, transparent) 0 1px, transparent 1px 220px), repeating-linear-gradient(to bottom, color-mix(in srgb, var(--accent) 30%, transparent) 0 1px, transparent 1px 220px)',
        }}
      />

      {/* 3D scene: NASA's Saturn V (paints over headline + grid) */}
      <ShowcaseCanvas poseRef={poseRef} reduced={false} inView={inView} wrapRef={canvasWrapRef} />

      {/* Dashed-circle/crosshair HUD frame (fades in via timeline) */}
      <HudFrame innerRef={hudRef} />

      {/* Attribution (honesty label) */}
      <p className="mono absolute bottom-5 left-6 z-10 text-[11px] leading-relaxed text-[var(--mid-warm)] lg:left-10">
        Shown: NASA&rsquo;s Saturn V
      </p>

      {/* d/e — flat card that flips in, then scrubs as a carousel */}
      <div
        className="absolute inset-0 z-20 flex items-center overflow-hidden"
        style={{ perspective: '1400px' }}
      >
        <div
          ref={carouselWrapRef}
          className="w-full"
          style={{ opacity: 0, visibility: 'hidden' }}
        >
          <div ref={trackRef} className="flex w-max items-center gap-6 pl-[14vw] pr-[10vw]">
            {CARDS.map((c, i) => (
              <CarouselCard key={c.label} {...c} index={i} />
            ))}
          </div>
        </div>
      </div>
      </div>
    </section>
  )
}
