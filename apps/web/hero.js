/*
 * hero.js — minimalist scroll-driven hero for the Lattice landing page.
 *
 * Renders a procedural electronics-enclosure assembly as a hidden-line
 * technical drawing (dark occluder solids + hairline edges, with the lid
 * picked out in the single brand accent) and drives its explode + camera
 * with scroll. This is explicitly an illustration: it presents no
 * measurements and claims no run result. It never touches the functional
 * workspace viewer (#canvas-container / app.js), which owns the real
 * server-published STL scene. If WebGL is unavailable the hero degrades
 * to its readable CSS-backed first frame.
 *
 * app.js owns every workspace control (including #autofill-btn); this file
 * only handles marketing-page presentation.
 */
document.documentElement.classList.remove('no-js');
document.documentElement.classList.add('js');

/* Render-vs-measured compare widget: a static illustration of the output
 * contract. It invents no product state. */
(function () {
    'use strict';
    const widget = document.getElementById('compare-widget');
    const range = document.getElementById('compare-range');
    if (!widget || !range) return;
    const over = widget.querySelector('.compare-over');
    const handle = widget.querySelector('.compare-handle');
    const paint = () => {
        const pct = Math.max(0, Math.min(100, Number(range.value) || 0));
        if (over) over.style.clipPath = `inset(0 ${(100 - pct).toFixed(1)}% 0 0)`;
        if (handle) handle.style.left = `${pct}%`;
    };
    range.addEventListener('input', paint);
    paint();
})();

/* Scroll-reveal for page-body sections. Runs regardless of WebGL support. */
(function () {
    'use strict';
    const targets = document.querySelectorAll('.reveal');
    if (!targets.length) return;
    const reduce = window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (reduce || !('IntersectionObserver' in window)) {
        targets.forEach(el => el.classList.add('is-visible'));
        return;
    }
    document.documentElement.classList.add('reveal-ready');
    const io = new IntersectionObserver((entries, obs) => {
        entries.forEach(entry => {
            if (entry.isIntersecting) {
                entry.target.classList.add('is-visible');
                obs.unobserve(entry.target);
            }
        });
    }, { threshold: 0.12, rootMargin: '0px 0px -8% 0px' });
    targets.forEach(el => io.observe(el));
})();

(function () {
    'use strict';

    const canvas = document.getElementById('hero-canvas');
    const stage = document.getElementById('hero-stage');
    const heroSection = stage && stage.closest ? stage.closest('.hero') : null;

    // The readable HTML/CSS first frame is the default. Only a working WebGL
    // enhancement opts into the tall scroll stage.
    function markFlat() {
        if (canvas) canvas.classList.add('is-fallback');
        if (heroSection) heroSection.classList.remove('hero--enhanced');
    }

    if (!canvas || !stage || typeof THREE === 'undefined') {
        markFlat();
        return;
    }

    const reduceMotion = window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const scrollStory = !reduceMotion && (!window.matchMedia
        || window.matchMedia('(min-width: 601px) and (min-height: 700px)').matches);

    const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
    const smoothstep = (edge0, edge1, x) => {
        const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
        return t * t * (3 - 2 * t);
    };
    const lerp = (a, b, t) => a + (b - a) * t;

    let renderer;
    try {
        renderer = new THREE.WebGLRenderer({
            canvas,
            antialias: true,
            alpha: true,
            powerPreference: 'high-performance',
        });
    } catch (_error) {
        markFlat();
        return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    if (heroSection && scrollStory) heroSection.classList.add('hero--enhanced');

    const scene = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 4000);
    camera.up.set(0, 0, 1); // model is authored Z-up

    // --- hidden-line drawing materials --------------------------------------
    // Each solid gets a canvas-colored occluder (so nearer parts hide the
    // lines of farther ones) plus hairline edges. One accent, spent once.
    const BG = 0x0b0b0c;
    const occluderMat = new THREE.MeshBasicMaterial({
        color: BG,
        polygonOffset: true,
        polygonOffsetFactor: 1,
        polygonOffsetUnits: 1,
    });
    const lineMat = (color, opacity) => new THREE.LineBasicMaterial({
        color,
        transparent: true,
        opacity,
    });
    const inkPrimary = lineMat(0xbdbdc4, 0.6);   // outer shell linework
    const inkSecondary = lineMat(0x8a8a93, 0.38); // internals
    const inkFaint = lineMat(0x6c6c75, 0.28);     // small fittings
    const inkAccent = lineMat(0xff5a1f, 0.9);     // the lid

    // A solid drawn as edges + occluder. threshold keeps curved silhouettes
    // clean (cylinders show rims, not tessellation).
    const draw = (geometry, ink, x, y, z, rotX) => {
        const group = new THREE.Group();
        const occluder = new THREE.Mesh(geometry, occluderMat);
        const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry, 14), ink);
        group.add(occluder, edges);
        if (rotX) group.rotation.x = rotX;
        group.position.set(x || 0, y || 0, z || 0);
        return group;
    };
    const box = (w, d, h, ink, x, y, z) => draw(new THREE.BoxGeometry(w, d, h), ink, x, y, z);

    // --- assembly ------------------------------------------------------------
    // Authored around the origin; Z is up. Each part group carries an explode
    // vector applied along +Z on scroll.
    const assembly = new THREE.Group();
    const parts = [];
    const addPart = (group, explodeZ) => {
        group.userData.explodeZ = explodeZ;
        parts.push(group);
        assembly.add(group);
    };

    const OUT_W = 60, OUT_D = 44, WALL = 2, WALL_H = 16;

    // Base tray: floor + four walls.
    const base = new THREE.Group();
    base.add(box(OUT_W, OUT_D, WALL, inkPrimary, 0, 0, WALL / 2));
    base.add(box(OUT_W, WALL, WALL_H, inkPrimary, 0, (OUT_D - WALL) / 2, WALL + WALL_H / 2));
    base.add(box(OUT_W, WALL, WALL_H, inkPrimary, 0, -(OUT_D - WALL) / 2, WALL + WALL_H / 2));
    base.add(box(WALL, OUT_D, WALL_H, inkPrimary, (OUT_W - WALL) / 2, 0, WALL + WALL_H / 2));
    base.add(box(WALL, OUT_D, WALL_H, inkPrimary, -(OUT_W - WALL) / 2, 0, WALL + WALL_H / 2));
    addPart(base, 0);

    // Standoffs at the four corners.
    const standoffs = new THREE.Group();
    const soGeom = new THREE.CylinderGeometry(2.4, 2.4, 6, 20);
    [[20, 14], [-20, 14], [20, -14], [-20, -14]].forEach(([x, y]) => {
        standoffs.add(draw(soGeom, inkFaint, x, y, WALL + 3, Math.PI / 2));
    });
    addPart(standoffs, 7);

    // PCB with seated components (moves as one unit).
    const pcb = new THREE.Group();
    const PCB_Z = WALL + 6 + 0.8;
    pcb.add(box(50, 36, 1.6, inkSecondary, 0, 0, PCB_Z));
    pcb.add(box(11, 11, 3, inkSecondary, 8, 5, PCB_Z + 2.3));    // MCU
    pcb.add(box(7, 15, 2.4, inkFaint, -13, -5, PCB_Z + 2));       // regulator
    pcb.add(box(9, 7.5, 4, inkSecondary, 26, -6, PCB_Z + 2.8));   // USB-C
    pcb.add(box(2.4, 20, 3, inkFaint, -20, 6, PCB_Z + 2.3));      // pin header
    for (let i = 0; i < 5; i++) {
        pcb.add(box(2, 2, 1.4, inkFaint, 18, -12 + i * 3, PCB_Z + 1.3));
    }
    addPart(pcb, 18);

    // Vented lid — the accent part.
    const lid = new THREE.Group();
    lid.add(box(OUT_W, OUT_D, WALL, inkAccent, 0, 0, WALL + WALL_H + WALL / 2));
    for (let i = 0; i < 4; i++) {
        lid.add(box(1.6, 18, 0.8, inkAccent, -12 + i * 8, 0, WALL + WALL_H + WALL + 0.1));
    }
    addPart(lid, 38);

    // Centre the assembly on the camera target.
    assembly.position.set(0, 0, -11);
    scene.add(assembly);

    // A very faint reference grid on the ground plane for depth.
    const grid = new THREE.GridHelper(360, 24, 0x232327, 0x161619);
    grid.rotation.x = Math.PI / 2;
    grid.position.z = -11.5;
    grid.material.transparent = true;
    grid.material.opacity = 0.5;
    scene.add(grid);

    // --- captions (scroll "acts") --------------------------------------------
    const acts = Array.prototype.slice.call(stage.querySelectorAll('[data-act]'));
    const actBand = {
        1: [-0.10, 0.00, 0.18, 0.28],
        2: [0.30, 0.40, 0.58, 0.70],
        3: [0.70, 0.80, 1.01, 1.10],
    };
    function setActAvailable(el, available) {
        el.toggleAttribute('inert', !available);
        el.setAttribute('aria-hidden', String(!available));
        el.querySelectorAll('a[href], button, input, select, textarea, [tabindex]').forEach(node => {
            if (!available) {
                if (!node.hasAttribute('data-hero-tabindex')) {
                    node.setAttribute('data-hero-tabindex', node.getAttribute('tabindex') || '');
                }
                node.setAttribute('tabindex', '-1');
                return;
            }
            if (!node.hasAttribute('data-hero-tabindex')) return;
            const previous = node.getAttribute('data-hero-tabindex');
            if (previous) node.setAttribute('tabindex', previous);
            else node.removeAttribute('tabindex');
            node.removeAttribute('data-hero-tabindex');
        });
    }
    function paintCaptions(p) {
        acts.forEach(el => {
            const band = actBand[el.getAttribute('data-act')];
            if (!band) return;
            const inOp = smoothstep(band[0], band[1], p);
            const outOp = 1 - smoothstep(band[2], band[3], p);
            const op = clamp(Math.min(inOp, outOp), 0, 1);
            el.style.opacity = op.toFixed(3);
            el.style.transform = `translate3d(0, ${((1 - op) * 18).toFixed(1)}px, 0)`;
            const available = op > 0.55;
            el.style.pointerEvents = available ? 'auto' : 'none';
            setActAvailable(el, available);
        });
    }

    // --- render loop ----------------------------------------------------------
    let width = 1, height = 1;
    function resize() {
        width = canvas.clientWidth || stage.clientWidth || 1;
        height = canvas.clientHeight || stage.clientHeight || 1;
        renderer.setSize(width, height, false);
        camera.aspect = width / height;
        camera.updateProjectionMatrix();
    }

    let progress = 0;
    function computeProgress() {
        const total = stage.parentElement
            ? stage.parentElement.offsetHeight - window.innerHeight
            : 1;
        const scrolled = -(stage.parentElement
            ? stage.parentElement.getBoundingClientRect().top
            : 0);
        progress = clamp(scrolled / Math.max(total, 1), 0, 1);
    }

    function applyFrame(time) {
        const explode = smoothstep(0.06, 0.62, progress);
        for (const part of parts) {
            part.position.z = part.userData.explodeZ * explode;
        }
        // Turntable driven by scroll, plus a barely-there idle drift.
        const idle = reduceMotion ? 0 : time * 0.00004;
        assembly.rotation.z = -0.55 + progress * 2.0 + idle;

        // Slow pull-back + rise through the scroll.
        const radius = lerp(98, 124, progress);
        const elev = lerp(44, 72, smoothstep(0, 1, progress));
        camera.position.set(radius * 0.66, -radius * 0.7, elev);
        camera.lookAt(0, 0, lerp(2, 7, explode));

        renderer.render(scene, camera);
    }

    let rafId = null;
    let visible = true;
    function loop(t) {
        rafId = null;
        applyFrame(t || 0);
        if (visible && !reduceMotion) rafId = requestAnimationFrame(loop);
    }
    function requestFrame() {
        if (rafId == null && visible) rafId = requestAnimationFrame(loop);
    }

    function onScroll() {
        computeProgress();
        paintCaptions(progress);
        requestFrame();
    }

    // Pause the loop when the hero is off-screen (battery / perf).
    if ('IntersectionObserver' in window) {
        const io = new IntersectionObserver(entries => {
            visible = entries[0].isIntersecting;
            if (visible && !reduceMotion) requestFrame();
        }, { threshold: 0 });
        io.observe(stage);
    }

    if (scrollStory) {
        window.addEventListener('scroll', onScroll, { passive: true });
    }
    window.addEventListener('resize', () => {
        resize();
        if (scrollStory) onScroll();
        else applyFrame(0);
    });

    resize();
    if (!scrollStory) {
        progress = 0;
        paintCaptions(0);
        if (reduceMotion) applyFrame(0);
        else requestFrame();
    } else {
        computeProgress();
        paintCaptions(progress);
        requestFrame();
    }
})();
