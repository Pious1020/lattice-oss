# Render workspace (tool 38)

`render.scene` provides a deterministic offline technical renderer for CAD
evidence and design review. The technical path is a dependency-free CPU
rasterizer; it does not use a browser, GPU driver, remote asset, CDN, or network
request at render time.

## Scene contract

Each component supplies:

- an opaque STL artifact ID and full SHA-256 binding for the invocation generation;
- base color in normalized RGB;
- roughness, metallic fraction, and opacity;
- optional uniform scale, XYZ rotation, and translation in mm.

Lighting uses directional lights with a direction from the surface toward the
light, normalized RGB color, and illuminance in lux. Environment fill also uses
illuminance in lux and an RGB color. These values drive deterministic diffuse and
roughness/metalness-aware specular shading; they are meaningful scene controls,
not a claim that the preview is a calibrated radiometric simulation.

The camera is explicit perspective (focal length and sensor width) or
orthographic (view width). Position, target, up vector, and near plane are all in
the request. The renderer rejects a scene if any component crosses the near
plane, falls outside the complete-scene safety margin, or occupies too little of
the frame. Output dimensions are bounded to 32–2048 pixels on each axis.

Opaque and transparent backgrounds are supported. Component transparency is
composited deterministically after opaque z-buffer rendering.

## Local decals

Decals are PNG artifacts resolved through the same ID + SHA-256 + generation
boundary. URLs, paths, and remote fetches are rejected. Decal PNGs are bounded,
CRC-checked, non-interlaced 8-bit RGB/RGBA images at no more than 4096 pixels per
axis. A decal declares a component index plus component-local origin, U axis, V
axis, and opacity. Those vectors form the rendered decal plane.

## Determinism and provenance

The renderer performs stable triangle ordering, CPU projection, z-buffering,
shading, alpha compositing, and PNG encoding. PNG output has fixed IHDR/IDAT/IEND
chunks, fixed scanline filtering, no timestamp or ancillary metadata, and a
stable compression level. Identical scene and artifact bytes produce identical
PNG bytes regardless of temporary or artifact-store directory.

Before publication the handler decodes its own PNG and verifies dimensions. It
also requires nonempty geometry pixels and valid camera framing. The scene
provenance artifact includes:

- renderer name/version and deterministic/no-network declarations;
- the complete strict-JSON scene and its SHA-256;
- opaque input IDs, types, sizes, and hashes;
- output PNG hash, dimensions, nonempty pixel count, framing bounds, triangle
  count, and transparency mode.

Only opaque artifact references are returned; provenance contains no host path.
The handler checkpoints cancellation/generation state during artifact resolution,
triangle processing, pixel rasterization, and publication.

## Photoreal capability

`photoreal` is a separate optional capability and is currently unavailable in
this provider. Asking for it fails explicitly. The technical renderer is never
reported as a photoreal result and is never used as a silent fallback.
