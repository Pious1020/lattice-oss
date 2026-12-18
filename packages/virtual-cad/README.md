# virtual-cad

Builds human-readable 3D scene preview JSON from design state and exports interactive three.js-powered HTML viewers.

## Public Modules & Functions

- **`virtual_cad.scene`**: Constructs scene metadata containing posed meshes, markers, and fails.
  - `build_scene(run_id, entities, poses, store, rundir, results)`: Generates preview scene dict.
  - `SCENE_VERSION`: Int version of the scene format.
- **`virtual_cad.viewer`**: HTML viewer code generation.
  - `render_viewer_html(scene, title)`: Embeds three.js viewer and scene into a single HTML string.
  - `write_viewer(scene_file_path)`: Resolves and writes a self-contained `viewer.html` next to `scene.json`.

## Usage

```python
from virtual_cad.scene import build_scene
from virtual_cad.viewer import write_viewer
from common.rundir import RunDir

scene = build_scene("run-001", entities, poses, store, RunDir("runs/run-001"), results)
```

## Testing

```bash
uv run pytest packages/virtual-cad/tests -q
```
