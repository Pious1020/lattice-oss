# Third-party and vendored notices

The repository's own materials are covered by the conservative no-grant
notice in [LICENSE](LICENSE).  The following recipe corpus snapshots are
third-party materials and retain their upstream terms.  Do not treat the
repository license as a relicensing of these files.

| Snapshot | Upstream | Commit | License | Preserved files |
| --- | --- | --- | --- | --- |
| build123d | https://github.com/gumyr/build123d | `72cecc0f8950507e6cf4d150b0413ca4c7561d6d` | Apache-2.0 | `raw/build123d/LICENSE`, `raw/build123d/NOTICE`, `raw/build123d/PROVENANCE.json` |
| cadquery-contrib | https://github.com/CadQuery/cadquery-contrib | `06b5e50a87fcf6808859f33d84e224fce675f8d7` | MIT | `raw/cadquery-contrib/LICENSE`, `raw/cadquery-contrib/PROVENANCE.json` |
| cadquery-core | https://github.com/CadQuery/cadquery | `3e34909cee8e595b4ff69b5350a0f90f9e6466c4` | Apache-2.0 | `raw/cadquery-core/LICENSE`, `raw/cadquery-core/PROVENANCE.json` |
| cq_gears | https://github.com/meadiode/cq_gears | `e73874cf17a25447a99b1e7c22a4d5af38560e9c` | Apache-2.0 | `raw/cq_gears/LICENSE`, `raw/cq_gears/PROVENANCE.json` |
| cq_warehouse | https://github.com/gumyr/cq_warehouse | `daa46507ecc429c0e2dce11d9d5ffd09b12a42af` | Apache-2.0 | `raw/cq_warehouse/LICENSE`, `raw/cq_warehouse/PROVENANCE.json` |

The browser surface also vendors the following upstream distribution. Its
license text and integrity manifest remain adjacent to the vendored files.

| Distribution | Upstream | Version | License | Preserved files |
| --- | --- | --- | --- | --- |
| three.js, STLLoader, and OrbitControls | https://github.com/mrdoob/three.js/tree/r128 | `0.128.0` (`r128`) | MIT | `apps/web/vendor/THREE-R128-LICENSE.txt`, `apps/web/vendor/manifest.json` |

## Locked dependency license inventories

The lock-bound third-party dependency inventories retain the discovered license
metadata and license texts for the source-artifact profile recorded inside each
JSON document:

| Ecosystem | Lockfile | External packages | Repository reference inventory |
| --- | --- | ---: | --- |
| Python | `uv.lock` | 65 | [`docs/legal/PYTHON_THIRD_PARTY_LICENSES.json`](docs/legal/PYTHON_THIRD_PARTY_LICENSES.json) |
| Rust / native application | `apps/macos/Cargo.lock` | 256 | [`apps/macos/Resources/RUST_THIRD_PARTY_LICENSES.json`](apps/macos/Resources/RUST_THIRD_PARTY_LICENSES.json) |

Each inventory binds its lockfile, package records, distribution or crate
artifacts, source metadata, artifact profile, and deduplicated license texts by
SHA-256. Python license files come from the wheels installed for the recorded
interpreter, operating system, and machine profile. Another supported platform
can select a different wheel for the same locked distribution and can therefore
have different notice bytes; cross-platform byte identity is not claimed.

Supply-chain CI installs the locked runner profile with
`uv sync --locked --all-packages --extra cad`. After Cargo metadata has fetched
the locked Rust sources, CI generates and validates fresh Python and Rust
inventories under the runner's temporary directory. Those exact runner-profile
inventories are hashed into build provenance and uploaded with the other
supply-chain evidence. A separate macOS 26 arm64 job verifies that the committed
Python reference inventory is reproducible for its recorded profile.

The Rust inventory is also packaged verbatim in
`Lattice.app/Contents/Resources/RUST_THIRD_PARTY_LICENSES.json`.

The `PROVENANCE.json` files are authoritative for retrieval dates, per-file
SHA-256 digests, upstream URLs, and the exact license-file digest.  Additional
third-party dependencies are governed by the locked inventories above; this
document does not grant rights beyond their upstream terms.
