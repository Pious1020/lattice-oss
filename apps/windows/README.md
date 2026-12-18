# Lattice for Windows

`apps/windows` is the internal native Windows desktop client. It is an all-Rust
`eframe` application targeting Windows 11 x64 with the MSVC Rust toolchain. The
developer artifact is not a signed installer or production-release claim.

## Build and run on Windows

Install Visual Studio 2022 Build Tools with **Desktop development with C++**, an
x64 MSVC toolset, and a Windows 11 SDK. Then, from the repository root in
PowerShell:

```powershell
rustup toolchain install 1.88.0-x86_64-pc-windows-msvc --profile minimal --component clippy,rustfmt
$env:RUSTUP_TOOLCHAIN = '1.88.0-x86_64-pc-windows-msvc'
cargo build --manifest-path apps/windows/Cargo.toml --release --locked
& .\apps\windows\target\release\lattice-windows.exe
```

The default backend address is `http://127.0.0.1:8000`. The current repository
Python API is not natively bootable on Windows: history locking imports POSIX
`fcntl`, and worker containment uses POSIX process groups. For connected tests,
start the API separately on a supported POSIX host, WSL, or container and expose
or forward it to the configured address. Treat it as external: the desktop app
must not claim ownership or terminate it. Local STL import works without a
backend.

`lattice-windows.exe --fixture` is only a deterministic UI aid. Its permanent
`FIXTURE DATA - NOT BACKEND` banner is intentional and it cannot prove API,
package, GPU, or product behavior.

## Local gates and package

CI uses GitHub's hosted Windows Server 2025 x64 image for real MSVC compilation.
Physical Windows 11 display, GPU, dialogs, accessibility, and lifecycle checks
remain the manual gate in [TESTING.md](TESTING.md).

```powershell
cargo fmt --manifest-path apps/windows/Cargo.toml --all -- --check
cargo clippy --manifest-path apps/windows/Cargo.toml --workspace --all-targets --all-features --locked -- -D warnings
cargo clippy --manifest-path apps/macos/Cargo.toml -p lattice-viewport --all-targets --all-features --locked -- -D warnings
cargo test --manifest-path apps/macos/Cargo.toml --locked -p lattice-viewport --all-targets --all-features
cargo test --manifest-path apps/macos/Cargo.toml --locked -p lattice-viewport --all-features --test egui_callback_contract
cargo test --manifest-path apps/macos/Cargo.toml -p lattice-viewport --test wgpu_offscreen --all-features --locked -- --nocapture
cargo test --manifest-path apps/windows/Cargo.toml --workspace --all-targets --all-features --locked
cargo test --manifest-path apps/macos/Cargo.toml --locked -p lattice-core backend::tests::windows_job_is_kill_on_close_and_reaps_fast_descendant_tree -- --exact --nocapture --test-threads=1

$output = Join-Path $env:TEMP "lattice-windows-dev-x64-$([guid]::NewGuid())"
& .\apps\windows\scripts\package.ps1 `
  -Executable .\apps\windows\target\release\lattice-windows.exe `
  -OutputDirectory $output
& .\apps\windows\scripts\validate-package.ps1 -PackageDirectory $output
```

The offscreen smoke independently requests a native `wgpu` adapter and prints
only bounded backend/device-class diagnostics. The egui callback test exercises
real egui-wgpu offscreen callback mechanics. Neither test launches the packaged
eframe window or proves Windows surface presentation, monitor DPI transitions,
or interactive recovery; those remain explicit physical-Windows checks in
[TESTING.md](TESTING.md).

The package is exact and flat: the release executable, `LICENSE`, `NOTICE`,
`THIRD_PARTY_NOTICES.md`, package `README.txt`, `PREREQUISITES.txt`,
`Launch-Lattice.cmd`, the cofounder `TESTING.md`, and a commit/version
`VERSION.txt`. CI uploads it as `lattice-windows-dev-x64` with 14-day retention
and fails on a missing or extra file.
