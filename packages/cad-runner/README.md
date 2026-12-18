# cad-runner

Executes generated part scripts in sandboxed subprocesses to extract geometry facts, and runs assembly interference checks on STEP models.

## Public Modules & Functions

- **`cad_runner.runner`**: High-level subprocess runners and results interface.
  - `run_part_script(script, params, out_dir, name, hole_probes, timeout_s)`: Executes a CadQuery script, outputs STEP/STL geometry, and gathers volume/bounding-box/probe details.
  - `run_interference(pairs, timeout_s)`: Intersects stepped bodies to detect component clashes.
  - `CadResult`: Data structure containing execution status (`ok`, `exec_error`, etc.) and facts.

## Usage

```python
from cad_runner import run_part_script

res = run_part_script("script.py", {}, "out_dir")
if res.ok:
    print(res.facts["volume_mm3"])
```

## Containment contracts

`detect_capabilities()` measures execution boundaries; it never infers them from
the presence of a binary and never honors `LATTICE_DEV_UNCONTAINED=1` while
probing. On macOS, all strict modes launch the canonical active Python binary so
the kernel's executable check cannot be confused by a virtualenv symlink.

- `untrusted_recipe` admits the installed Python/CadQuery runtime and editable
  source-package roots. Its public `strong_untrusted` result is true only when
  the live SBPL adversary, the exact repository read-grant hardlink scan, and
  an actual parent-enforced memory kill all pass.
- `generated_cad` is a separate staged-input boundary. It admits the staged
  script/configuration, declared output, the exact `cad_runner` package, and
  installed interpreter/CadQuery roots—not the checkout. It denies network and
  DNS operations, arbitrary reads and writes, process creation, staged native
  code mapping, Mach/XPC lookup, POSIX shared memory, AppleEvents, IOKit user
  clients, cross-process inspection/signals, authorization, and preferences.
- `untrusted_document` independently admits only staged document/parser inputs
  plus the same interpreter closure. Recipe or generated-CAD success cannot
  make this capability true.

Darwin capability reports retain the individual probe fields
`darwin_recipe_profile_enforced`, `darwin_repository_hardlinks_safe`,
`darwin_document_profile_enforced`, `darwin_generated_profile_enforced`,
`darwin_generated_launch_enforced`, `darwin_memory_monitor_available`, and
`darwin_memory_limit_enforced`, so a combined result cannot hide its failing
boundary. The generated launch probe uses the same canonical interpreter,
outer bootstrap, isolated module rewrite, import manifest, automatic runtime
grant, and parent-side STEP/STL re-import as production. The current backend
requires `/usr/bin/sandbox-exec`; because Apple
marks that command-line interface deprecated, every supported host must pass the
live probes at startup. A missing/rejected profile, runtime alias, monitor
failure, or changed adversarial outcome fails closed with
`ContainmentUnavailable`. A private readiness pipe is signaled by the trusted
bootstrap after sandbox admission and limit setup, then closed before target
exec, so child-authored stderr cannot impersonate a launcher rejection.

Apple documents App Sandbox as a kernel-enforced least-privilege boundary and
requires embedded command-line tools to inherit the containing app's sandbox;
see [Configuring the macOS App Sandbox](https://developer.apple.com/documentation/xcode/configuring-the-macos-app-sandbox)
and [Protecting user data with App Sandbox](https://developer.apple.com/documentation/security/protecting-user-data-with-app-sandbox).
Those signed-app rules are the packaging direction for the native lane; they do
not substitute for the live local-worker proof above.

Strict launches set CPU, file-size, descriptor, wall-time, output-volume, and
cancellation limits before target code. macOS resident memory is polled through
the read-only `libproc` task-info API; capability discovery independently proves
an actual over-limit sandbox child is killed, and each live process group is
killed on excess or monitor loss. Existing hardlinks are rejected across every
non-system read or write grant; ignored build trees are irrelevant only when
absent from the SBPL read manifest.

## Testing

```bash
uv run pytest packages/cad-runner/tests -q
```
