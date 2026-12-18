"""Viewer HTML generator for Lattice scenes (T15).

Generates a standalone, beautiful HTML/JS file using Three.js to render
part meshes, bounding boxes, coordinate axes, and failure markers.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def render_viewer_html(scene: dict[str, Any], title: str = "Lattice preview") -> str:
    """Render a self-contained HTML page containing a Three.js viewer for the scene.

    The HTML page embeds the scene JSON inline, loads Three.js and OrbitControls
    from the unpkg CDN, aligns the Lattice Z-up coordinate system to the Three.js
    Y-up coordinate system (by rotating the scene -90 degrees about X), and visualizes
    all nodes (meshes or bounding boxes) and check failures.

    Note on Mesh Paths:
        The 'mesh' path (STL file path) in the scene data is expected to be relative
        to the location of the generated HTML file itself.

    Args:
        scene: The scene dictionary containing nodes, markers, and failures.
        title: The title of the generated HTML document.

    Returns:
        A string containing the complete, self-contained HTML page.
    """
    # Serialize the scene dict to a JSON string embedded in the HTML script tag
    scene_json = json.dumps(scene, indent=2)

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title}</title>
  <style>
    :root {{
      --bg-color: #0f0f11;
      --panel-bg: rgba(20, 20, 25, 0.85);
      --panel-border: rgba(255, 255, 255, 0.08);
      --text-color: #f4f4f5;
      --text-muted: #a1a1aa;
      --accent-color: #6366f1;
      --fail-color: #ef4444;
      --font-sans: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    }}
    
    body {{
      margin: 0;
      padding: 0;
      width: 100vw;
      height: 100vh;
      overflow: hidden;
      background-color: var(--bg-color);
      font-family: var(--font-sans);
      color: var(--text-color);
    }}

    #canvas-container {{
      width: 100%;
      height: 100%;
      position: absolute;
      top: 0;
      left: 0;
      z-index: 1;
    }}

    /* Sleek Side Panel */
    #ui-panel {{
      position: absolute;
      top: 20px;
      left: 20px;
      width: 320px;
      max-height: calc(100vh - 40px);
      background: var(--panel-bg);
      backdrop-filter: blur(16px);
      -webkit-backdrop-filter: blur(16px);
      border: 1px solid var(--panel-border);
      border-radius: 12px;
      z-index: 10;
      display: flex;
      flex-direction: column;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.5);
    }}

    .panel-header {{
      padding: 16px;
      border-bottom: 1px solid var(--panel-border);
    }}

    .panel-header h1 {{
      margin: 0 0 4px 0;
      font-size: 1.1rem;
      font-weight: 600;
      letter-spacing: -0.01em;
    }}

    .panel-header .meta {{
      font-size: 0.75rem;
      color: var(--text-muted);
    }}

    .panel-content {{
      padding: 16px;
      overflow-y: auto;
      flex: 1;
    }}

    .section-title {{
      font-size: 0.8rem;
      text-transform: uppercase;
      letter-spacing: 0.05em;
      color: var(--text-muted);
      margin: 0 0 8px 0;
      font-weight: 700;
    }}

    .node-list, .failure-list {{
      list-style: none;
      padding: 0;
      margin: 0 0 20px 0;
    }}

    .node-item {{
      font-size: 0.85rem;
      padding: 6px 8px;
      border-radius: 6px;
      margin-bottom: 4px;
      background: rgba(255, 255, 255, 0.02);
      border: 1px solid transparent;
      display: flex;
      justify-content: space-between;
      align-items: center;
    }}

    .node-item:hover {{
      background: rgba(255, 255, 255, 0.05);
      border-color: rgba(255, 255, 255, 0.05);
    }}

    .node-name {{
      font-weight: 500;
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
      max-width: 180px;
    }}

    .node-badge {{
      font-size: 0.7rem;
      padding: 2px 6px;
      border-radius: 4px;
      text-transform: uppercase;
      font-weight: 600;
    }}

    .badge-reference {{ background: rgba(59, 130, 246, 0.15); color: #60a5fa; }}
    .badge-generated {{ background: rgba(16, 185, 129, 0.15); color: #34d399; }}
    .badge-standard {{ background: rgba(139, 92, 246, 0.15); color: #a78bfa; }}
    .badge-fastener {{ background: rgba(245, 158, 11, 0.15); color: #fbbf24; }}

    .failure-item {{
      font-size: 0.85rem;
      padding: 10px;
      border-radius: 8px;
      margin-bottom: 8px;
      background: rgba(239, 68, 68, 0.08);
      border: 1px solid rgba(239, 68, 68, 0.2);
      cursor: pointer;
      transition: all 0.2s;
    }}

    .failure-item:hover {{
      background: rgba(239, 68, 68, 0.12);
      border-color: rgba(239, 68, 68, 0.4);
      transform: translateY(-1px);
    }}

    .failure-check {{
      font-weight: 600;
      color: #fca5a5;
      margin-bottom: 2px;
    }}

    .failure-msg {{
      font-size: 0.8rem;
      color: #fecaca;
    }}

    .failure-target {{
      font-size: 0.7rem;
      color: #ef4444;
      margin-top: 4px;
      font-family: monospace;
    }}

    /* Tooltip */
    #tooltip {{
      position: absolute;
      display: none;
      background: rgba(15, 23, 42, 0.95);
      color: #fff;
      padding: 8px 12px;
      border-radius: 6px;
      font-size: 0.8rem;
      pointer-events: none;
      z-index: 100;
      box-shadow: 0 4px 12px rgba(0,0,0,0.4);
      border: 1px solid rgba(255,255,255,0.1);
      max-width: 250px;
    }}

    .preset-btn {{
      background: rgba(255, 255, 255, 0.1);
      border: 1px solid rgba(255, 255, 255, 0.2);
      color: var(--text-color);
      padding: 4px 8px;
      border-radius: 4px;
      margin-right: 4px;
      margin-bottom: 4px;
      cursor: pointer;
      font-size: 0.75rem;
    }}

    .preset-btn:hover {{
      background: rgba(255, 255, 255, 0.2);
    }}

    .controls-group label {{
      display: block;
      font-size: 0.85rem;
      margin-bottom: 4px;
      cursor: pointer;
      color: var(--text-color);
    }}

    .controls-group input {{
      margin-right: 6px;
    }}
  </style>
  <script type="importmap">
    {{
      "imports": {{
        "three": "https://unpkg.com/three@0.160.0/build/three.module.js",
        "three/addons/": "https://unpkg.com/three@0.160.0/examples/jsm/"
      }}
    }}
  </script>
</head>
<body>
  <div id="canvas-container"></div>
  
  <div id="ui-panel">
    <div class="panel-header">
      <h1 id="panel-title">Lattice Scene</h1>
      <div class="meta" id="panel-meta">Run: - | Up: Z</div>
    </div>
    <div class="panel-content">
      <div class="section-title">View Controls</div>
      <div class="controls-group" id="view-controls" style="margin-bottom: 16px;">
        <label><input type="checkbox" id="toggle-markers" checked> Markers</label>
        <label><input type="checkbox" id="toggle-failures" checked> Failures</label>
        <label><input type="checkbox" id="toggle-bbox" checked> Bounding Boxes</label>
      </div>

      <div id="camera-presets-container" style="display: none; margin-bottom: 16px;">
        <div class="section-title">Camera Presets</div>
        <div id="camera-presets" class="presets-group"></div>
      </div>

      <div id="exploded-container" style="display: none; margin-bottom: 16px;">
        <div class="section-title">Exploded View</div>
        <input type="range" id="explode-slider" min="0" max="1" step="0.01" value="0" style="width: 100%;">
      </div>

      <div class="section-title">Failed Checks (<span id="fail-count">0</span>)</div>
      <ul class="failure-list" id="failures-list"></ul>
      
      <div class="section-title">Components (<span id="comp-count">0</span>)</div>
      <ul class="node-list" id="nodes-list"></ul>
    </div>
  </div>

  <div id="tooltip"></div>

  <script type="application/json" id="scene">
{scene_json}
  </script>

  <script type="module">
    import * as THREE from 'three';
    import {{ OrbitControls }} from 'three/addons/controls/OrbitControls.js';
    import {{ STLLoader }} from 'three/addons/loaders/STLLoader.js';
    import {{ GLTFLoader }} from 'three/addons/loaders/GLTFLoader.js';

    // Parse embedded scene data
    const sceneData = JSON.parse(document.getElementById('scene').textContent);
    
    // Set run metadata in UI
    document.getElementById('panel-title').textContent = sceneData.run ? `Lattice Run: ${{sceneData.run}}` : 'Lattice Scene';
    document.getElementById('panel-meta').textContent = `Up: ${{sceneData.up || 'Z'}} | Units: ${{sceneData.units || 'mm'}}`;

    // 1. Setup Three.js Scene, Camera, Renderer
    const container = document.getElementById('canvas-container');
    const scene = new THREE.Scene();
    scene.background = new THREE.Color(0x0f0f11);

    const camera = new THREE.PerspectiveCamera(45, window.innerWidth / window.innerHeight, 1, 10000);
    camera.position.set(200, 200, 300);

    const renderer = new THREE.WebGLRenderer({{ antialias: true }});
    renderer.setPixelRatio(window.devicePixelRatio);
    renderer.setSize(window.innerWidth, window.innerHeight);
    renderer.shadowMap.enabled = true;
    container.appendChild(renderer.domElement);

    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = true;
    controls.dampingFactor = 0.05;

    // 2. Lighting
    const ambientLight = new THREE.AmbientLight(0x777777);
    scene.add(ambientLight);

    const dirLight1 = new THREE.DirectionalLight(0xffffff, 0.8);
    dirLight1.position.set(1, 1, 1).normalize();
    scene.add(dirLight1);

    const dirLight2 = new THREE.DirectionalLight(0x555555, 0.4);
    dirLight2.position.set(-1, -1, -1).normalize();
    scene.add(dirLight2);

    // 3. Coordinate System Alignment (Lattice is Z-up, Three.js Y-up)
    // Create a container group for the Lattice components
    const latticeGroup = new THREE.Group();
    // Rotate the group by -90 degrees about X axis to make Z vertical
    latticeGroup.rotation.x = -Math.PI / 2;
    scene.add(latticeGroup);

    // Grid Helper (placed in the parent Three.js scene, representing Lattice XY plane)
    const gridHelper = new THREE.GridHelper(500, 50, 0x333338, 0x1a1a1d);
    scene.add(gridHelper);

    // Axes Helper inside latticeGroup so it aligns with Lattice coordinates:
    // Red = X, Green = Y, Blue = Z (which now points up!)
    const axesHelper = new THREE.AxesHelper(100);
    latticeGroup.add(axesHelper);

    // Group for markers to make raycasting easier
    const markersGroup = new THREE.Group();
    latticeGroup.add(markersGroup);

    const failuresGroup = new THREE.Group();
    latticeGroup.add(failuresGroup);

    const bboxGroup = new THREE.Group();
    latticeGroup.add(bboxGroup);

    // Layer toggles
    document.getElementById('toggle-markers').addEventListener('change', (e) => {{
      markersGroup.visible = e.target.checked;
    }});
    document.getElementById('toggle-failures').addEventListener('change', (e) => {{
      failuresGroup.visible = e.target.checked;
    }});
    document.getElementById('toggle-bbox').addEventListener('change', (e) => {{
      bboxGroup.visible = e.target.checked;
    }});

    // Keep track of loaded objects for auto-centering camera
    const boundingBoxes = [];
    const explodedMeshes = [];

    // Exploded View Setup
    let hasExploded = false;
    if (sceneData.nodes) {{
      hasExploded = sceneData.nodes.some(n => n.exploded);
    }}
    if (hasExploded) {{
      document.getElementById('exploded-container').style.display = 'block';
    }}
    
    document.getElementById('explode-slider').addEventListener('input', (e) => {{
      const val = parseFloat(e.target.value);
      explodedMeshes.forEach(obj => {{
        if (!obj.userData.originalMatrix) return;
        const mat = obj.userData.originalMatrix.clone();
        const pos = new THREE.Vector3();
        const quat = new THREE.Quaternion();
        const scale = new THREE.Vector3();
        mat.decompose(pos, quat, scale);
        
        const offset = obj.userData.explodedOffset.clone().multiplyScalar(val);
        pos.add(offset);
        
        mat.compose(pos, quat, scale);
        obj.matrix.copy(mat);
      }});
    }});

    // Camera Presets Setup
    if (sceneData.camera_presets && sceneData.camera_presets.length > 0) {{
      const presetsContainer = document.getElementById('camera-presets-container');
      presetsContainer.style.display = 'block';
      const presetsGroup = document.getElementById('camera-presets');
      
      sceneData.camera_presets.forEach(preset => {{
        const btn = document.createElement('button');
        btn.textContent = preset.name;
        btn.className = 'preset-btn';
        btn.addEventListener('click', () => {{
          const newCamPos = new THREE.Vector3().fromArray(preset.position);
          const newTarget = new THREE.Vector3().fromArray(preset.target);
          gsapToCamera(newCamPos, newTarget);
        }});
        presetsGroup.appendChild(btn);
      }});
    }}

    // 4. Render Nodes (Components)
    const stlLoader = new STLLoader();
    const gltfLoader = new GLTFLoader();
    const nodesList = document.getElementById('nodes-list');
    document.getElementById('comp-count').textContent = sceneData.nodes ? sceneData.nodes.length : 0;

    if (sceneData.nodes) {{
      sceneData.nodes.forEach(node => {{
        // UI Entry
        const li = document.createElement('li');
        li.className = 'node-item';
        
        const nameSpan = document.createElement('span');
        nameSpan.className = 'node-name';
        nameSpan.textContent = node.name || node.id;
        nameSpan.title = node.id;
        li.appendChild(nameSpan);

        const badge = document.createElement('span');
        badge.className = `node-badge badge-${{node.kind || 'standard'}}`;
        badge.textContent = node.kind || 'standard';
        li.appendChild(badge);
        
        nodesList.appendChild(li);

        // Load mesh if present, otherwise fallback to bounding box
        if (node.mesh) {{
          const isGlb = node.mesh.toLowerCase().endsWith('.glb');
          
          if (isGlb) {{
            gltfLoader.load(node.mesh, (gltf) => {{
              const mesh = gltf.scene;
              mesh.matrix.fromArray(node.matrix);
              mesh.matrixAutoUpdate = false;
              
              const box = new THREE.Box3();
              mesh.traverse((child) => {{
                if (child.isMesh) {{
                  child.material = new THREE.MeshStandardMaterial({{
                    color: node.kind === 'reference' ? 0x64748b : 0x4f46e5,
                    roughness: 0.4,
                    metalness: 0.1,
                    transparent: node.kind === 'reference',
                    opacity: node.kind === 'reference' ? 0.6 : 1.0
                  }});
                  if (child.geometry) {{
                    child.geometry.computeBoundingBox();
                  }}
                }}
              }});
              
              box.setFromObject(mesh);
              
              if (node.exploded) {{
                mesh.userData.originalMatrix = mesh.matrix.clone();
                mesh.userData.explodedOffset = new THREE.Vector3().fromArray(node.exploded);
                explodedMeshes.push(mesh);
              }}
              
              latticeGroup.add(mesh);
              boundingBoxes.push(box);
              adjustCamera();
            }}, undefined, (err) => {{
              console.error('Error loading GLB mesh for node', node.id, ':', err);
              renderFallbackBBox(node);
            }});
          }} else {{
            // STL paths in scene.json are relative to the HTML location
            stlLoader.load(node.mesh, (geometry) => {{
              geometry.computeBoundingBox();
              
              const material = new THREE.MeshStandardMaterial({{
                color: node.kind === 'reference' ? 0x64748b : 0x4f46e5,
                roughness: 0.4,
                metalness: 0.1,
                transparent: node.kind === 'reference',
                opacity: node.kind === 'reference' ? 0.6 : 1.0
              }});
              
              const mesh = new THREE.Mesh(geometry, material);
              mesh.matrix.fromArray(node.matrix);
              mesh.matrixAutoUpdate = false;
              
              if (node.exploded) {{
                mesh.userData.originalMatrix = mesh.matrix.clone();
                mesh.userData.explodedOffset = new THREE.Vector3().fromArray(node.exploded);
                explodedMeshes.push(mesh);
              }}

              latticeGroup.add(mesh);

              // Store bounding box in world coords
              const box = geometry.boundingBox.clone();
              box.applyMatrix4(mesh.matrix);
              boundingBoxes.push(box);
              adjustCamera();
            }}, undefined, (err) => {{
              console.error('Error loading STL mesh for node', node.id, ':', err);
              renderFallbackBBox(node);
            }});
          }}
        }} else {{
          renderFallbackBBox(node);
        }}
      }});
    }}

    function renderFallbackBBox(node) {{
      if (!node.bbox_mm) return;
      const [dx, dy, dz] = node.bbox_mm;
      const bboxMatrix = new THREE.Matrix4().fromArray(node.matrix);
      if (Array.isArray(node.bbox_center_mm) && node.bbox_center_mm.length === 3) {{
        bboxMatrix.multiply(
          new THREE.Matrix4().makeTranslation(...node.bbox_center_mm)
        );
      }}
      const geometry = new THREE.BoxGeometry(dx, dy, dz);
      
      // Wireframe
      const edges = new THREE.EdgesGeometry(geometry);
      const lineMaterial = new THREE.LineBasicMaterial({{
        color: node.kind === 'reference' ? 0x3b82f6 : 0xf59e0b,
        linewidth: 1
      }});
      const line = new THREE.LineSegments(edges, lineMaterial);
      line.matrix.copy(bboxMatrix);
      line.matrixAutoUpdate = false;
      bboxGroup.add(line);

      // Semi-transparent box
      const boxMaterial = new THREE.MeshBasicMaterial({{
        color: node.kind === 'reference' ? 0x3b82f6 : 0xf59e0b,
        transparent: true,
        opacity: 0.15,
        depthWrite: false
      }});
      const boxMesh = new THREE.Mesh(geometry, boxMaterial);
      boxMesh.matrix.copy(bboxMatrix);
      boxMesh.matrixAutoUpdate = false;
      
      if (node.exploded) {{
        const offset = new THREE.Vector3().fromArray(node.exploded);
        line.userData.originalMatrix = line.matrix.clone();
        line.userData.explodedOffset = offset;
        boxMesh.userData.originalMatrix = boxMesh.matrix.clone();
        boxMesh.userData.explodedOffset = offset;
        explodedMeshes.push(line, boxMesh);
      }}
      
      bboxGroup.add(boxMesh);

      // Bounding box for camera centering
      const box = new THREE.Box3().setFromObject(boxMesh);
      boundingBoxes.push(box);
      adjustCamera();
    }}

    // 5. Render Failures as Red Spheres
    const failuresList = document.getElementById('failures-list');
    const failMap = new Map();
    let failIdCounter = 0;

    if (sceneData.failures) {{
      document.getElementById('fail-count').textContent = sceneData.failures.length;
      sceneData.failures.forEach(fail => {{
        const failId = `fail-${{failIdCounter++}}`;
        
        // UI Entry
        const li = document.createElement('li');
        li.className = 'failure-item';
        li.dataset.failId = failId;
        
        const checkDiv = document.createElement('div');
        checkDiv.className = 'failure-check';
        checkDiv.textContent = fail.check;
        li.appendChild(checkDiv);

        const msgDiv = document.createElement('div');
        msgDiv.className = 'failure-msg';
        msgDiv.textContent = fail.message;
        li.appendChild(msgDiv);

        if (fail.target) {{
          const targetDiv = document.createElement('div');
          targetDiv.className = 'failure-target';
          targetDiv.textContent = `Target: ${{fail.target}}`;
          li.appendChild(targetDiv);
        }}
        
        failuresList.appendChild(li);

        // Add 3D Marker
        if (fail.position) {{
          const geometry = new THREE.SphereGeometry(4, 16, 16);
          const material = new THREE.MeshBasicMaterial({{ color: 0xef4444 }});
          const sphere = new THREE.Mesh(geometry, material);
          
          sphere.position.fromArray(fail.position);
          sphere.userData = {{
            type: 'failure',
            id: failId,
            tooltipText: `<strong>Failure: ${{fail.check}}</strong><br>${{fail.message}}<br><span style="color:#fca5a5;font-size:0.75rem">${{fail.target || ''}}</span>`
          }};
          
          failuresGroup.add(sphere);
          failMap.set(failId, sphere);

          // Add simple glow ring around failure marker
          const ringGeo = new THREE.RingGeometry(6, 8, 32);
          const ringMat = new THREE.MeshBasicMaterial({{ color: 0xef4444, side: THREE.DoubleSide, transparent: true, opacity: 0.7 }});
          const ring = new THREE.Mesh(ringGeo, ringMat);
          ring.position.fromArray(fail.position);
          failuresGroup.add(ring);
          
          // Make ring billboarded
          ring.userData = {{ isRing: true }};
        }}

        // Click UI list item -> zoom to marker
        li.addEventListener('click', () => {{
          const marker = failMap.get(failId);
          if (marker) {{
            const pos = marker.position.clone();
            pos.applyMatrix4(latticeGroup.matrix);
            
            // Fly camera to it
            const targetPos = pos.clone().add(new THREE.Vector3(50, 50, 50));
            gsapToCamera(targetPos, pos);
          }}
        }});
      }});
    }}

    // Animation helper for camera zoom (lerp over 30 frames)
    function gsapToCamera(newCamPos, newTarget) {{
      let progress = 0;
      const startCamPos = camera.position.clone();
      const startTarget = controls.target.clone();
      const duration = 30;
      
      function animateZoom() {{
        progress += 1;
        const t = progress / duration;
        const ease = t * (2 - t);
        
        camera.position.lerpVectors(startCamPos, newCamPos, ease);
        controls.target.lerpVectors(startTarget, newTarget, ease);
        
        if (progress < duration) {{
          requestAnimationFrame(animateZoom);
        }}
      }}
      animateZoom();
    }}

    // Render Generic Markers
    if (sceneData.markers) {{
      sceneData.markers.forEach(marker => {{
        if (marker.position) {{
          const geometry = new THREE.SphereGeometry(2, 16, 16);
          const material = new THREE.MeshBasicMaterial({{ color: 0x3b82f6 }});
          const sphere = new THREE.Mesh(geometry, material);
          sphere.position.fromArray(marker.position);
          sphere.userData = {{
            type: 'marker',
            tooltipText: `<strong>Marker</strong><br>${{marker.label || marker.id || ''}}`
          }};
          markersGroup.add(sphere);
        }}
      }});
    }}

    // Adjust camera to fit all loaded bounding boxes
    let cameraAdjusted = false;
    function adjustCamera() {{
      if (cameraAdjusted || boundingBoxes.length === 0) return;
      
      setTimeout(() => {{
        if (cameraAdjusted) return;
        
        const combinedBox = new THREE.Box3();
        boundingBoxes.forEach(box => combinedBox.union(box));
        
        if (combinedBox.isEmpty()) return;
        
        const sphere = new THREE.Sphere();
        combinedBox.getBoundingSphere(sphere);
        
        const center = sphere.center.clone().applyMatrix4(latticeGroup.matrix);
        const radius = sphere.radius;
        
        controls.target.copy(center);
        camera.position.set(center.x + radius * 2, center.y + radius * 2, center.z + radius * 2);
        camera.lookAt(center);
        
        camera.far = Math.max(1000, radius * 20);
        camera.updateProjectionMatrix();
        
        cameraAdjusted = true;
      }}, 100);
    }}

    // 6. Interaction & Tooltips
    const raycaster = new THREE.Raycaster();
    const mouse = new THREE.Vector2();
    const tooltip = document.getElementById('tooltip');

    window.addEventListener('mousemove', (event) => {{
      mouse.x = (event.clientX / window.innerWidth) * 2 - 1;
      mouse.y = -(event.clientY / window.innerHeight) * 2 + 1;
      
      tooltip.style.left = (event.clientX + 15) + 'px';
      tooltip.style.top = (event.clientY + 15) + 'px';
    }});

    // 7. Render Loop
    function animate() {{
      requestAnimationFrame(animate);
      
      controls.update();

      // Billboard the glowing rings
      failuresGroup.children.forEach(child => {{
        if (child.userData && child.userData.isRing) {{
          child.lookAt(camera.position);
        }}
      }});
      markersGroup.children.forEach(child => {{
        if (child.userData && child.userData.isRing) {{
          child.lookAt(camera.position);
        }}
      }});

      // Raycast for hover
      raycaster.setFromCamera(mouse, camera);
      const hoverTargets = [];
      if (markersGroup.visible) hoverTargets.push(...markersGroup.children);
      if (failuresGroup.visible) hoverTargets.push(...failuresGroup.children);
      
      const intersects = raycaster.intersectObjects(hoverTargets, true);
      
      let hovered = false;
      if (intersects.length > 0) {{
        const hit = intersects[0].object;
        if (hit.userData && hit.userData.tooltipText) {{
          tooltip.style.display = 'block';
          tooltip.innerHTML = hit.userData.tooltipText;
          document.body.style.cursor = 'pointer';
          hovered = true;
        }}
      }}
      
      if (!hovered) {{
        tooltip.style.display = 'none';
        document.body.style.cursor = 'default';
      }}

      renderer.render(scene, camera);
    }}
    
    animate();

    window.addEventListener('resize', () => {{
      camera.aspect = window.innerWidth / window.innerHeight;
      camera.updateProjectionMatrix();
      renderer.setSize(window.innerWidth, window.innerHeight);
    }});
  </script>
</body>
</html>
"""


def write_viewer(scene_path: Path) -> Path:
    """Read scene JSON and write a viewer HTML file beside it.

    Args:
        scene_path: The path to the scene.json file.

    Returns:
        The Path pointing to the newly created viewer.html file.
    """
    if not isinstance(scene_path, Path):
        scene_path = Path(scene_path)

    with scene_path.open("r", encoding="utf-8") as f:
        scene = json.load(f)

    # Derive a nice title from the run ID if available
    run_id = scene.get("run", "Scene")
    title = f"Lattice Preview - {run_id}"

    html_content = render_viewer_html(scene, title=title)

    viewer_path = scene_path.parent / "viewer.html"
    with viewer_path.open("w", encoding="utf-8") as f:
        f.write(html_content)

    return viewer_path
