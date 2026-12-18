import json
from virtual_cad.viewer import render_viewer_html, write_viewer


def test_render_viewer_html():
    scene = {
        "scene_version": 1,
        "run": "test-run",
        "up": "z",
        "units": "mm",
        "nodes": [
            {
                "id": "node-1",
                "name": "Node One",
                "kind": "standard",
                "matrix": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 10, 20, 30, 1],
                "mesh": "meshes/node-1.stl",
                "bbox_mm": [10, 10, 10],
                "exploded": [5, 0, 0],
            },
            {
                "id": "node-2",
                "name": "Node Two",
                "kind": "reference",
                "matrix": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
                "mesh": "meshes/node-2.glb",
                "bbox_mm": [5, 5, 5],
            }
        ],
        "camera_presets": [
            {
                "name": "Front",
                "position": [100, 0, 0],
                "target": [0, 0, 0]
            }
        ],
        "markers": [],
        "failures": [
            {
                "type": "failed_check",
                "check": "chk-clash",
                "target": "node-1",
                "message": "Clash detected",
                "position": [10.0, 20.0, 30.0],
            }
        ],
    }

    html = render_viewer_html(scene, title="Lattice Custom Title")

    # Assertions
    # 1. Contains the scene json embedded in the script tag
    assert '<script type="application/json" id="scene">' in html
    assert "test-run" in html
    assert "node-1" in html
    assert "Node One" in html
    assert "meshes/node-1.stl" in html

    # 2. Contains the three.js script tags/CDN URLs
    assert "three@0.160.0" in html
    assert "STLLoader.js" in html
    assert "GLTFLoader.js" in html
    assert "OrbitControls.js" in html

    # 3. Contains marker/failure code references
    assert 'id="explode-slider"' in html
    assert 'id="camera-presets"' in html
    assert "GLTFLoader(" in html
    assert "toggle-markers" in html
    assert "failures" in html
    assert "failures-list" in html or "failuresList" in html
    assert "Lattice Custom Title" in html


def test_write_viewer(tmp_path):
    scene = {
        "scene_version": 1,
        "run": "test-run-write",
        "up": "z",
        "units": "mm",
        "nodes": [],
        "markers": [],
        "failures": [],
    }

    scene_file = tmp_path / "scene.json"
    scene_file.write_text(json.dumps(scene), encoding="utf-8")

    # Run write_viewer
    html_file = write_viewer(scene_file)

    # Assertions
    assert html_file.exists()
    assert html_file.name == "viewer.html"
    assert html_file.parent == tmp_path

    # Check contents
    content = html_file.read_text(encoding="utf-8")
    assert '<script type="application/json" id="scene">' in content
    assert "test-run-write" in content
