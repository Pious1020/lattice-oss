from pathlib import Path
import re


def test_web_contract_static():
    index_path = Path(__file__).resolve().parents[3] / "apps" / "web" / "index.html"
    app_js_path = Path(__file__).resolve().parents[3] / "apps" / "web" / "app.js"
    assert index_path.exists(), "index.html does not exist"
    assert app_js_path.exists(), "app.js does not exist"

    index = index_path.read_text(encoding="utf-8")
    content = app_js_path.read_text(encoding="utf-8")

    # 1. Escape report/BOM values check
    assert "function escapeHTML" in content, "escapeHTML function is not defined"

    # Verify that parseMarkdown and parseCSV use escapeHTML on their inputs
    assert re.search(
        r"function\s+parseMarkdown\s*\([^)]*\)\s*\{\s*let\s+\w+\s*=\s*escapeHTML", content
    ), "parseMarkdown must escape input before parsing"
    assert re.search(
        r"function\s+parseCSV\s*\([^)]*\)\s*\{\s*let\s+\w+\s*=\s*escapeHTML", content
    ), "parseCSV must escape input before parsing"

    # Check that innerHTML assignment is present
    assert "report-content" in content
    assert "bom-content" in content

    # 2. Iterate JSON request structure and JSON/number parsing check
    assert "edits" in content, "Iteration payload should contain 'edits'"
    assert "JSON.parse(" in content, "Should parse iteration value as JSON/number"

    # Check that body includes edits with entity, field, new
    assert (
        re.search(r"entity\s*:\s*entity", content) or '"entity"' in content or "'entity'" in content
    )
    assert re.search(r"field\s*:\s*field", content) or '"field"' in content or "'field'" in content
    assert re.search(r"new\s*:", content) or '"new"' in content or "'new'" in content

    # 3. Scene nodes and mesh/pose consumption check
    assert "sceneData.nodes" in content, "init3D should consume sceneData.nodes"
    assert "m.mesh" in content or "n.mesh" in content, "init3D should handle node mesh"
    assert "matrix" in content or "pose" in content, "init3D should handle node pose/matrix"

    # 4. Requirements-evidence panel wiring: consume /checks and surface the
    # measured cutout opening from the executed probe, not a declared parameter.
    assert "/checks" in content, "app.js must fetch the /checks evidence endpoint"
    assert "renderEvidence" in content, "app.js must render the requirements-evidence panel"
    assert "probe_results" in content, "evidence panel must read measured probe results"
    assert (
        "intersection_mm3" in content
    ), "evidence panel must surface the measured cutout intersection volume"

    # 5. Parts & materials panel: distinguish printed parts (with CAD) from
    # bought parts (with a vendor), consuming the /parts projection.
    assert "/parts" in content, "app.js must fetch the /parts projection"
    assert "renderParts" in content, "app.js must render the parts & materials panel"
    assert "disposition" in content, "parts panel must distinguish print vs buy"

    # 6. The real browser front door must be able to submit both canonical
    # families and an explicitly approved PCB STEP binding. Kind is derived
    # from the allowed suffix per file, so mixed CSV+STEP uploads do not share
    # a false browser-only type.
    assert "product_family: productFamily" in content
    assert "electronics_enclosure" in content and "adapter_plate" in content
    assert "function inputKindForFilename" in content
    assert "board_outline" in content and "reference_step" in content
    assert "reference_geometry: referenceGeometry" in content
    assert "reference-approval" in content
    assert "source_datum: {id: 'dat-step-origin', kind: 'step_origin'}" in content
    assert "target_component: 'cmp-pcb'" in content
    assert "target_frame: 'frm-pcb'" in content
    assert "target_interface: 'ifc-pcb-holes'" in content

    # 7. The hand-authored detailed presentation is opt-in and disclosed.
    # The published run mesh must remain the viewer's default source of truth.
    detailed_toggle = re.search(r'<input\s+id="detailed-pcb"[^>]*>', index)
    assert detailed_toggle, "Detailed render toggle is missing"
    assert "checked" not in detailed_toggle.group(0), "Detailed render must default OFF"
    assert "Illustrative render &mdash; not measured geometry" in index
    assert "illustrative-render-warning" in index
    assert "updateDetailedRenderDisclosure" in content
    assert "warning.classList.toggle('hidden', !checkbox.checked)" in content
    assert "const detailedCaseUrl = (detailRenderOn && piBrief)" in content
    assert "|| `${API_BASE}/runs/${runId}/artifacts/" in content
