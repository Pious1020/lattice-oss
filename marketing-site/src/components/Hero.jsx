import {
  Component,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import { Canvas, useFrame, useThree } from '@react-three/fiber'
import { useGLTF } from '@react-three/drei'
import * as THREE from 'three'
import { gsap, ScrollTrigger } from '../lib/gsapSetup'
import { setSectionProgress } from '../lib/progressBus'
import { usePrefersReducedMotion } from '../lib/useReducedMotion'
import { useScrollTo } from '../lib/ScrollContext'
import SpecularButton from './SpecularButton'
import { TextEffect } from './TextEffect'
import TiltCard from './TiltCard'

// THE ONE SIGNATURE MOMENT — exploded-assembly hero.
// NASA's Robonaut 2 (public domain, 47 named mesh nodes — verified by parsing
// the GLB) starts scattered in 3D space and converges into the assembled
// robot as the user scrubs through the pinned hero. GSAP ScrollTrigger
// (pin + scrub) drives per-node position/rotation tweens from a deterministic
// scattered start back to each node's real loaded transform. Copper
// matte-metal treatment on the #14120F dark base.
//
// Accessibility/failure tiers:
//  - prefers-reduced-motion: static, already-assembled render, no pin/scrub.
//  - GLB fetch/parse failure: canvas unmounts, hero stays a fully-composed
//    typographic section on the dark base — never an empty viewport.

const MODEL_URL = '/models/robonaut2.glb'
const PART_COUNT = 47
const STAGGER_WINDOW = 0.5 // portion of the timeline over which parts start moving
const PART_DURATION = 0.55

// Deterministic PRNG so the scatter is identical every load (and across
// StrictMode re-mounts).
function mulberry32(seed) {
  let a = seed
  return function () {
    a |= 0
    a = (a + 0x6d2b79f5) | 0
    let t = Math.imul(a ^ (a >>> 15), 1 | a)
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296
  }
}

class ModelErrorBoundary extends Component {
  constructor(props) {
    super(props)
    this.state = { failed: false }
  }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  componentDidCatch(error) {
    this.props.onError?.(error)
  }
  render() {
    return this.state.failed ? null : this.props.children
  }
}

function RobonautAssembly({ sectionEl, reducedMotion, onAlignCount }) {
  const gltf = useGLTF(MODEL_URL)
  const { scene } = gltf
  const group = useRef(null)
  // Group rotation is tweened via this proxy so the scroll timeline and the
  // idle sway (useFrame) don't fight over the same property. The GLB's rest
  // orientation faces AWAY from camera (backpack forward); the final pose is
  // a 3/4 front view (π - 0.45) — the same angle NASA's own reference render
  // uses, because dead-on front flattens the bent elbows into what reads as
  // broken/detached arms.
  const FINAL_Y = Math.PI - 0.45
  const rotState = useRef({ y: reducedMotion ? FINAL_Y : FINAL_Y + 0.85 })
  const { size, viewport } = useThree()

  useLayoutEffect(() => {
    const g = group.current
    if (!g || !sectionEl) return

    const rand = mulberry32(47)

    // --- Copper matte-metal treatment (slight per-part tone/roughness
    // variation so 47 parts read as machined metal, not one flat orange) ---
    scene.traverse((o) => {
      if (o.isMesh) {
        if (!o.userData.copperized) {
          const tone = 0.72 + rand() * 0.5
          o.material = new THREE.MeshStandardMaterial({
            color: new THREE.Color('#B5651D').multiplyScalar(tone),
            roughness: 0.38 + rand() * 0.28,
            metalness: 0.6,
          })
          o.userData.copperized = true
        } else {
          rand() // keep the PRNG sequence stable across re-mounts
          rand()
        }
      }
    })

    // --- Normalize model scale/centering (units in the GLB are unknown) ---
    scene.updateMatrixWorld(true)
    const box = new THREE.Box3().setFromObject(scene)
    const center = box.getCenter(new THREE.Vector3())
    const dims = box.getSize(new THREE.Vector3())
    const maxDim = Math.max(dims.x, dims.y, dims.z) || 1
    const s = 3.4 / maxDim

    // --- Collect all 47 mesh nodes, largest first so big structural parts
    // land early and small parts (ear screws, handles) thread in last ---
    // three's GLTFLoader splits a multi-primitive node into several Mesh
    // children — animate the NODE, not the split meshes, so one physical
    // part never scatters into separate pieces and the count matches the
    // GLB's real 47 named nodes. The loader's parser.associations map ties
    // each scene object back to its glTF node index precisely (name lookup
    // won't work — the loader sanitizes the dotted "R2.x" names).
    const assoc = gltf.parser?.associations
    const nodeDefs = gltf.parser?.json?.nodes
    const parts = []
    if (assoc && nodeDefs) {
      scene.traverse((o) => {
        const a = assoc.get(o)
        if (a && a.nodes !== undefined && nodeDefs[a.nodes]?.mesh !== undefined) parts.push(o)
      })
    }
    if (parts.length === 0) {
      // Fallback if a future three version drops associations: per-mesh.
      scene.traverse((o) => {
        if (o.isMesh) parts.push(o)
      })
    }

    // The GLB ships one free-floating accessory ball that sits detached
    // below the feet even in NASA's own render — in our assembly it reads
    // as a part that failed to land. Identify it geometrically (the
    // lowest-hanging part by world position, provided it's small) and hide
    // it; node names in this GLB are unreliable.
    {
      const tmpBox = new THREE.Box3()
      const tmpCenter = new THREE.Vector3()
      const tmpSize = new THREE.Vector3()
      let lowest = null
      let lowestY = Infinity
      let maxVol = 0
      const vols = new Map()
      for (const p of parts) {
        tmpBox.setFromObject(p)
        tmpBox.getCenter(tmpCenter)
        tmpBox.getSize(tmpSize)
        const v = tmpSize.x * tmpSize.y * tmpSize.z
        vols.set(p, v)
        if (v > maxVol) maxVol = v
        if (tmpCenter.y < lowestY) {
          lowestY = tmpCenter.y
          lowest = p
        }
      }
      // Confirmed via diagnostics: the culprit is "R2Hips" — the source GLB
      // ships the hips node parked on the floor below the feet (y≈-0.08,
      // visible detached in NASA's own reference render too). The lowest-
      // small-part heuristic catches exactly it.
      if (lowest && vols.get(lowest) < maxVol * 0.05) {
        lowest.visible = false
        parts.splice(parts.indexOf(lowest), 1)
      }
    }
    const vol = new Map()
    const sizeTmp = new THREE.Vector3()
    parts.forEach((p) => {
      new THREE.Box3().setFromObject(p).getSize(sizeTmp)
      vol.set(p, sizeTmp.x * sizeTmp.y * sizeTmp.z || 0)
    })
    parts.sort((a, b) => vol.get(b) - vol.get(a))

    // --- Capture each node's real ("home") transform once; compute a
    // deterministic scattered start radiating outward from the model center ---
    const invParent = new THREE.Matrix4()
    const scatter = parts.map((p) => {
      if (!p.userData.home) {
        p.userData.home = { pos: p.position.clone(), rot: p.rotation.clone() }
      }
      const home = p.userData.home
      const worldPos = p.getWorldPosition(new THREE.Vector3())
      let dir = worldPos.sub(center)
      if (dir.lengthSq() < 1e-8) {
        dir = new THREE.Vector3(rand() - 0.5, rand() - 0.5, rand() - 0.5)
      }
      dir.normalize()
      // Direction into the node's parent space (parents can carry rotations)
      invParent.copy(p.parent.matrixWorld).invert()
      dir.transformDirection(invParent)
      const dist = maxDim * (0.55 + rand() * 0.85)
      return {
        part: p,
        home,
        pos: home.pos.clone().addScaledVector(dir, dist),
        rot: new THREE.Euler(
          home.rot.x + (rand() - 0.5) * 2.4,
          home.rot.y + (rand() - 0.5) * 2.4,
          home.rot.z + (rand() - 0.5) * 2.4,
          home.rot.order
        ),
      }
    })

    g.scale.setScalar(s)
    g.position.set(-center.x * s, -center.y * s, -center.z * s)

    if (reducedMotion) {
      // Static assembled render — make sure everything sits at home.
      scatter.forEach(({ part, home }) => {
        part.position.copy(home.pos)
        part.rotation.copy(home.rot)
      })
      onAlignCount?.(scatter.length, scatter.length)
      return
    }

    // --- Scattered start ---
    scatter.forEach(({ part, pos, rot }) => {
      part.position.copy(pos)
      part.rotation.copy(rot)
    })
    onAlignCount?.(0, scatter.length)

    // --- Pinned, scrubbed convergence timeline ---
    const doneTimes = scatter.map((_, i) => (i / scatter.length) * STAGGER_WINDOW + PART_DURATION)
    const totalDuration = STAGGER_WINDOW + PART_DURATION

    const tl = gsap.timeline({
      scrollTrigger: {
        trigger: sectionEl,
        start: 'top top',
        end: '+=180%',
        scrub: 0.65,
        pin: true,
        onUpdate: (self) => {
          setSectionProgress(0, self.progress)
          const t = self.progress * totalDuration + 1e-4
          let count = 0
          for (let i = 0; i < doneTimes.length; i++) if (doneTimes[i] <= t) count++
          onAlignCount?.(count, scatter.length)
        },
      },
      defaults: { ease: 'power2.inOut', duration: PART_DURATION },
    })

    scatter.forEach(({ part, home }, i) => {
      const at = (i / scatter.length) * STAGGER_WINDOW
      tl.to(part.position, { x: home.pos.x, y: home.pos.y, z: home.pos.z }, at)
      tl.to(part.rotation, { x: home.rot.x, y: home.rot.y, z: home.rot.z }, at)
    })
    // Whole assembly eases through a slow turn as it comes together, landing
    // on the 3/4 front view.
    tl.to(rotState.current, { y: FINAL_Y, duration: totalDuration, ease: 'power1.inOut' }, 0)

    ScrollTrigger.refresh()

    return () => {
      tl.scrollTrigger?.kill(true) // revert pin spacer + inline styles
      tl.kill()
      scatter.forEach(({ part, home }) => {
        part.position.copy(home.pos)
        part.rotation.copy(home.rot)
      })
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [scene, sectionEl, reducedMotion])

  // Gentle idle sway — ambient motion is allowed here (and only here): this
  // is the page's single signature moment.
  useFrame((state) => {
    if (!group.current) return
    const sway = reducedMotion ? 0 : Math.sin(state.clock.elapsedTime * 0.25) * 0.04
    group.current.rotation.y = rotState.current.y + sway
  })

  // Center of the right half of the viewport (the dead space beside the
  // copy column) — width/4 right of center puts the model at 75% across,
  // symmetric in that space at any aspect ratio.
  const offsetX = size.width >= 1024 ? viewport.width / 4 : 0

  return (
    <group position={[offsetX, 0, 0]}>
      <group ref={group}>
        <primitive object={scene} />
      </group>
    </group>
  )
}

useGLTF.preload(MODEL_URL)

export default function Hero({ sectionRefCb, ready }) {
  const reduced = usePrefersReducedMotion()
  const [failed, setFailed] = useState(false)
  const [sectionEl, setSectionEl] = useState(null)
  const [inView, setInView] = useState(true)
  const copyRef = useRef(null)
  const countRef = useRef(null)
  const scrollTo = useScrollTo()
  const sectionRefCbRef = useRef(sectionRefCb)
  sectionRefCbRef.current = sectionRefCb

  const setSectionRef = useCallback((el) => {
    if (el) setSectionEl(el)
    sectionRefCbRef.current?.(el)
  }, [])

  // Pause the WebGL frameloop entirely once the hero scrolls out of view —
  // an always-running full-viewport canvas taxes the main thread for the
  // whole page otherwise (this machine reports reduced rendering
  // performance, so the tax is real, not theoretical).
  useEffect(() => {
    if (!sectionEl) return
    const io = new IntersectionObserver(
      ([entry]) => setInView(entry.isIntersecting),
      { rootMargin: '15%' }
    )
    io.observe(sectionEl)
    return () => io.disconnect()
  }, [sectionEl])

  // Progress reporting when the scrubbed pin isn't running (reduced motion
  // or GLB failure): plain trigger, no pin.
  useEffect(() => {
    if (!sectionEl || !(failed || reduced)) return
    const st = ScrollTrigger.create({
      trigger: sectionEl,
      start: 'top top',
      end: 'bottom top',
      onUpdate: (self) => setSectionProgress(0, self.progress),
    })
    return () => st.kill()
  }, [sectionEl, failed, reduced])

  // Copy entrance once the preloader hands off.
  useEffect(() => {
    if (!ready || reduced) return
    const ctx = gsap.context(() => {
      gsap.fromTo(
        '[data-hero-reveal]',
        { autoAlpha: 0, y: 26 },
        { autoAlpha: 1, y: 0, duration: 0.9, stagger: 0.09, ease: 'power3.out', delay: 0.1 }
      )
    }, copyRef)
    return () => ctx.revert()
  }, [ready, reduced])

  const setAlignCount = (count, total = PART_COUNT) => {
    if (countRef.current) {
      countRef.current.textContent = `PARTS ALIGNED ${String(count).padStart(2, '0')} / ${total}`
    }
  }

  return (
    <section
      id="hero"
      ref={setSectionRef}
      className="grain relative min-h-screen overflow-hidden bg-[var(--base-dark)] text-[var(--base)]"
    >
      {/* R3F scene — full-bleed behind the copy */}
      {!failed && (
        <div className="absolute inset-0" aria-hidden="true">
          <ModelErrorBoundary onError={() => setFailed(true)}>
            <Canvas
              dpr={[1, 1.5]}
              camera={{ position: [0, 0.3, 7.2], fov: 36 }}
              frameloop={reduced ? 'demand' : inView ? 'always' : 'never'}
              gl={{ antialias: true, alpha: true }}
            >
              <hemisphereLight args={['#f7f5f2', '#14120f', 0.55]} />
              <directionalLight position={[4.5, 6, 5]} intensity={1.6} color="#ffe9d6" />
              <directionalLight position={[-6, 2.5, -4]} intensity={0.55} color="#b5651d" />
              <Suspense fallback={null}>
                {sectionEl && (
                  <RobonautAssembly
                    sectionEl={sectionEl}
                    reducedMotion={reduced}
                    onAlignCount={setAlignCount}
                  />
                )}
              </Suspense>
            </Canvas>
          </ModelErrorBoundary>
        </div>
      )}

      {/* Legibility scrim behind the copy */}
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-0 bg-gradient-to-r from-[var(--base-dark)]/85 via-[var(--base-dark)]/35 to-transparent"
      />

      {/* Copy */}
      <div
        ref={copyRef}
        className="relative z-10 mx-auto flex min-h-screen w-full max-w-6xl flex-col justify-center px-6 lg:px-10"
      >
        <div className="max-w-xl">
          {/* Per-word blur-in (motion-primitives' TextEffect, vendored at
              src/components/TextEffect.jsx) — gated on the same `ready`
              handoff as the rest of the hero copy, so it can't fire before
              the preloader clears. Reduced motion skips it entirely and
              renders plain static text instead of an animation that never
              completes. */}
          {reduced ? (
            <h1 className="type-display mb-7 text-5xl sm:text-6xl">
              Meet Lattice.
              <br />
              The future of CAD.
            </h1>
          ) : (
            // min-h reserves the two-line block's own height in em (scales
            // with the text-5xl/6xl breakpoints) so TextEffect mounting in
            // from nothing doesn't pop the layout when `ready` flips.
            <h1 className="type-display mb-7 min-h-[2em] text-5xl sm:text-6xl">
              <TextEffect as="span" per="word" preset="blur" trigger={ready} delay={0.1} className="block">
                Meet Lattice.
              </TextEffect>
              <TextEffect as="span" per="word" preset="blur" trigger={ready} delay={0.32} className="block">
                The future of CAD.
              </TextEffect>
            </h1>
          )}
          {reduced ? (
            <p className="type-body mb-10 max-w-lg text-lg text-[var(--base)]/75">
              Describe a part in plain language. Lattice builds it, and
              then proves it. Not another AI&rsquo;s guess.
            </p>
          ) : (
            <TextEffect
              as="p"
              per="word"
              preset="blur"
              trigger={ready}
              delay={0.6}
              className="type-body mb-10 block min-h-[3.5em] max-w-lg text-lg text-[var(--base)]/75 sm:min-h-[2.8em]"
            >
              Describe a part in plain language. Lattice builds it, and
              then proves it. Not another AI&rsquo;s guess.
            </TextEffect>
          )}
          <div data-hero-reveal className="flex flex-wrap items-center gap-7">
            {/* Specular shine + tilt-toward-cursor, same stack as every
                other CTA/tile on the site now. */}
            <TiltCard max={6} perspective={600}>
              <SpecularButton
                href="#download"
                onClick={(event) => {
                  event.preventDefault()
                  scrollTo('#download')
                }}
                radius={999}
                lineColor="#F7F5F2"
                baseColor="#B5651D"
                textColor="#F7F5F2"
                tint="#B5651D"
                tintOpacity={0.96}
                intensity={1.1}
                shineSize={14}
                className="glare-card text-sm font-medium"
              >
                Get Lattice
              </SpecularButton>
            </TiltCard>
            <a
              href="#pipeline"
              onClick={(event) => {
                event.preventDefault()
                scrollTo('#pipeline')
              }}
              className="link-wipe text-sm text-[var(--base)]/80"
            >
              See how Lattice works
            </a>
          </div>
        </div>
      </div>

      {/* Attribution (honesty label, do not remove entirely) */}
      <p className="mono absolute bottom-5 left-6 z-10 max-w-xs text-[11px] leading-relaxed text-[var(--mid-warm)] lg:left-10">
        Shown: NASA&rsquo;s Robonaut 2
      </p>

      {/* Live part-alignment readout, driven by the real scrub progress */}
      {!failed && (
        <p
          ref={countRef}
          aria-hidden="true"
          className="mono absolute bottom-5 right-6 z-10 text-[11px] tracking-[0.2em] text-[var(--mid-warm)] lg:right-10"
        >
          PARTS ALIGNED 00 / {PART_COUNT}
        </p>
      )}

      {/* Scroll affordance for the pinned section */}
      {!reduced && !failed && (
        <div
          aria-hidden="true"
          className="absolute bottom-5 left-1/2 z-10 hidden -translate-x-1/2 flex-col items-center gap-2 sm:flex"
        >
          <span className="mono text-[10px] tracking-[0.3em] text-[var(--mid-warm)]">SCROLL</span>
          <span className="h-8 w-px bg-[var(--mid-warm)]/50" />
        </div>
      )}
    </section>
  )
}
