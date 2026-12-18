LATTICE WINDOWS - INTERNAL DEVELOPER BUILD

This package is for development and cofounder evaluation. It is not a signed,
installed, production, physically validated, or human-approved release.

Read PREREQUISITES.txt first. Then run Launch-Lattice.cmd from a terminal so
startup and shutdown diagnostics remain visible. The helper passes every
argument through to lattice-windows.exe. VERSION.txt records the exact source
commit, package version, target, profile, and package kind.

The default API address is http://127.0.0.1:8000. At this baseline the
repository Python API cannot be started natively by the Windows app because
its locking and worker-process code still requires POSIX. Start that backend
separately on a supported POSIX environment and expose or forward it to the
configured address. It is an external backend and must survive app shutdown.
No backend is needed to import and inspect a local STL offline.

Use --fixture only for deterministic layout inspection. The permanent
"FIXTURE DATA - NOT BACKEND" banner means fixture content is not backend,
Windows GPU, package, or product-truth evidence.

Follow the packaged TESTING.md for the complete Windows 11 x64 cofounder
checklist. Report exact labels and sanitized logs; never include credentials or
private design contents in a bug report.
