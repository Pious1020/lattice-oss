#!/usr/bin/env python3
"""Render the Lattice app icon deterministically.

The mark is the product's own idea: a lattice of claims where **fill means
witnessed**. Eight nodes sit hollow; one is filled copper. That is the same
vocabulary the verdict ledger uses on screen (see
docs/design/interface-concept.md), so the icon states what the app is for
rather than decorating it.

Everything here is computed from constants — no hand-tuned bitmaps — so the
icon can be regenerated and diffed like source. Run:

    .venv/bin/python apps/macos/scripts/generate-app-icon.py

which writes AppIcon.iconset/ and Lattice.icns next to the packaging script.
"""

from __future__ import annotations

import math
import shutil
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw

# Rendered at 8x the largest target, then downsampled with LANCZOS. Pillow has
# no analytic antialiasing, so supersampling is what keeps the 16 px node ring
# from breaking up.
MASTER = 1024
SS = 8
CANVAS = MASTER * SS

# macOS icon grid: the squircle occupies 824/1024 of the tile, leaving the
# transparent margin the system expects for shadowing and alignment.
SQUIRCLE_FRACTION = 824 / 1024
SQUIRCLE_EXPONENT = 5.0  # superellipse power; ~5 matches the macOS shape

# Graphite body. Kept dark so the copper carries the icon, but deliberately
# lighter than a Dock/desktop dark background — an earlier pass sat at
# 0x30->0x15 and the tile disappeared against dark wallpapers.
BODY_TOP = (0x4A, 0x4C, 0x52)
BODY_BOTTOM = (0x24, 0x25, 0x29)
# A one-pixel-ish inner rim, brighter than the body, so the silhouette stays
# legible even where the background matches the body value.
BODY_RIM = (0x5C, 0x5F, 0x66)

# The measured accent. 0xF2913F scores 8.23:1 against near-black; the older
# 0xB5651D scored 4.48:1, below WCAG AA, and looked muddy at small sizes.
COPPER = (0xF2, 0x91, 0x3F)
COPPER_DEEP = (0xC2, 0x6A, 0x1B)

NODE_HOLLOW = (0xC9, 0xCC, 0xD2)
STRUT = (0x9A, 0xA0, 0xAA)
# Occluded edges sit only a little above the body — present, clearly recessed.
STRUT_HIDDEN = (0x44, 0x47, 0x4D)

ICNS_SIZES = [16, 32, 64, 128, 256, 512, 1024]


def superellipse_mask(size: int, exponent: float) -> Image.Image:
    """Filled superellipse |x|^n + |y|^n = 1, as an 8-bit alpha mask."""
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    half = size / 2.0
    # Walk the boundary in polar-ish steps and fill the resulting polygon.
    points: list[tuple[float, float]] = []
    steps = 2048
    for index in range(steps):
        theta = 2.0 * math.pi * index / steps
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        # Superellipse in parametric form.
        x = math.copysign(abs(cos_t) ** (2.0 / exponent), cos_t)
        y = math.copysign(abs(sin_t) ** (2.0 / exponent), sin_t)
        points.append((half + x * half, half + y * half))
    draw.polygon(points, fill=255)
    return mask


def vertical_gradient(size: int, top: tuple[int, int, int], bottom: tuple[int, int, int]) -> Image.Image:
    """A 1-pixel-wide gradient stretched to size — cheap and exact."""
    strip = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / max(size - 1, 1)
        strip.putpixel(
            (0, y),
            tuple(round(top[i] + (bottom[i] - top[i]) * t) for i in range(3)),
        )
    return strip.resize((size, size), Image.Resampling.BILINEAR)


def render_master(simplified: bool = False) -> Image.Image:
    """Render the icon.

    `simplified` drops the hidden edges and the vertex rings and fattens the
    struts. A twelve-edge wireframe carries far too much detail for a 16 or
    32 px tile — at 16 px the full drawing collapses into grey mush — so the
    small sizes get their own artwork, which is what Apple's own icons do.
    The silhouette and the copper vertex stay identical, so the two variants
    read as the same mark.
    """
    icon = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 0))

    # --- body -------------------------------------------------------------
    body_size = round(CANVAS * SQUIRCLE_FRACTION)
    body_offset = (CANVAS - body_size) // 2
    body_mask = superellipse_mask(body_size, SQUIRCLE_EXPONENT)
    body = vertical_gradient(body_size, BODY_TOP, BODY_BOTTOM).convert("RGBA")
    body.putalpha(body_mask)

    # Rim: a slightly smaller superellipse subtracted from the body silhouette
    # leaves a hairline of BODY_RIM around the edge. Drawing it as a mask
    # difference keeps the rim exactly parallel to the squircle, which an
    # outlined ellipse or a blurred copy would not.
    rim_inset = max(round(body_size * 0.006), 1)
    inner_mask = Image.new("L", (body_size, body_size), 0)
    inner_mask.paste(
        superellipse_mask(body_size - 2 * rim_inset, SQUIRCLE_EXPONENT),
        (rim_inset, rim_inset),
    )
    rim = Image.new("RGBA", (body_size, body_size), BODY_RIM + (255,))
    rim.putalpha(ImageChops.subtract(body_mask, inner_mask))
    body.alpha_composite(rim)

    icon.alpha_composite(body, (body_offset, body_offset))

    # --- lattice unit cell ------------------------------------------------
    # A wireframe cube, drawn the way a CAD viewport draws one: the three
    # edges meeting the far vertex are rendered as recessed hidden lines, the
    # nine visible edges bright. A true isometric view is avoided on purpose —
    # in isometric the hidden edges land exactly on the visible ones and the
    # result is the generic hexagon-with-a-Y package glyph. A dimetric view
    # keeps it legible as a solid.
    draw = ImageDraw.Draw(icon)

    yaw = math.radians(34.0)
    pitch = math.radians(21.0)
    scale = body_size * 0.208
    centre = CANVAS / 2.0

    corners = [(x, y, z) for x in (-1, 1) for y in (-1, 1) for z in (-1, 1)]

    def project(point: tuple[float, float, float]) -> tuple[float, float, float]:
        x, y, z = point
        xr = x * math.cos(yaw) + z * math.sin(yaw)
        zr = -x * math.sin(yaw) + z * math.cos(yaw)
        yr = y * math.cos(pitch) - zr * math.sin(pitch)
        depth = y * math.sin(pitch) + zr * math.cos(pitch)
        return (centre + xr * scale, centre - yr * scale, depth)

    projected = [project(corner) for corner in corners]
    # The single farthest vertex owns the three occluded edges.
    far_index = max(range(8), key=lambda i: projected[i][2])
    near_index = min(range(8), key=lambda i: projected[i][2])

    def differs_in_one_axis(a: int, b: int) -> bool:
        return bin(a ^ b).count("1") == 1

    edges = [(a, b) for a in range(8) for b in range(a + 1, 8) if differs_in_one_axis(a, b)]

    strut_width = round(body_size * (0.038 if simplified else 0.019))
    hidden_width = round(body_size * 0.013)

    if not simplified:
        # Hidden edges first, so a visible edge crossing one wins the pixel.
        for a, b in edges:
            if far_index in (a, b):
                draw.line(
                    [projected[a][:2], projected[b][:2]],
                    fill=STRUT_HIDDEN,
                    width=hidden_width,
                )
    for a, b in edges:
        if far_index not in (a, b):
            draw.line(
                [projected[a][:2], projected[b][:2]],
                fill=STRUT,
                width=strut_width,
                joint="curve",
            )

    node_radius = body_size * 0.034
    ring_width = round(body_size * 0.017)

    if not simplified:
        # Vertices: hollow rings everywhere the instrument has not read a value.
        for index, (x, y, _depth) in enumerate(projected):
            if index in (near_index, far_index):
                continue
            box = [x - node_radius, y - node_radius, x + node_radius, y + node_radius]
            draw.ellipse(box, fill=BODY_BOTTOM)
            draw.ellipse(box, outline=NODE_HOLLOW, width=ring_width)

        # The far vertex is hollow *and* recessed — it is behind the solid, so
        # the instrument could not read it. Same grammar as could-not-verify.
        fx, fy, _ = projected[far_index]
        fbox = [fx - node_radius, fy - node_radius, fx + node_radius, fy + node_radius]
        draw.ellipse(fbox, outline=STRUT_HIDDEN, width=hidden_width)

    # The witnessed vertex: nearest the viewer, filled copper, drawn last.
    # Fill = witnessed, exactly as the verdict ledger uses it.
    nx, ny, _ = projected[near_index]
    fill_radius = node_radius * (1.72 if simplified else 1.34)
    draw.ellipse(
        [nx - fill_radius, ny - fill_radius, nx + fill_radius, ny + fill_radius],
        fill=COPPER_DEEP,
    )
    inner = fill_radius * 0.74
    draw.ellipse([nx - inner, ny - inner, nx + inner, ny + inner], fill=COPPER)

    return icon.resize((MASTER, MASTER), Image.Resampling.LANCZOS)


def main() -> int:
    script_dir = Path(__file__).resolve().parent
    iconset = script_dir / "AppIcon.iconset"
    if iconset.exists():
        shutil.rmtree(iconset)
    iconset.mkdir(parents=True)

    master = render_master()
    small = render_master(simplified=True)
    master.save(script_dir / "AppIcon-master.png")
    small.save(script_dir / "AppIcon-master-small.png")

    # Below this the twelve-edge wireframe stops resolving, so the tile is
    # rendered from the simplified artwork instead. 32 px is the crossover:
    # the full drawing still holds there, 16 px does not.
    SIMPLIFIED_AT_OR_BELOW = 16

    def source_for(pixels: int) -> Image.Image:
        return small if pixels <= SIMPLIFIED_AT_OR_BELOW else master

    for size in ICNS_SIZES:
        if size <= 512:
            source_for(size).resize((size, size), Image.Resampling.LANCZOS).save(
                iconset / f"icon_{size}x{size}.png"
            )
        if size >= 32:
            half = size // 2
            # An @2x tile is drawn at `size` pixels but *displayed* at `half`
            # points, so legibility is governed by the point size, not the
            # pixel count. Pick the artwork from the point size.
            source_for(half).resize((size, size), Image.Resampling.LANCZOS).save(
                iconset / f"icon_{half}x{half}@2x.png"
            )

    icns = script_dir / "Lattice.icns"
    result = subprocess.run(
        ["iconutil", "--convert", "icns", "--output", str(icns), str(iconset)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stderr)
        return result.returncode

    print(f"wrote {icns} ({icns.stat().st_size} bytes)")
    print(f"wrote {iconset}/ ({len(list(iconset.iterdir()))} pngs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
