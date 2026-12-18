document.documentElement.classList.remove('no-js');
document.documentElement.classList.add('js');

const API_BASE = '';
const MAX_INPUT_FILES = 8;
const MAX_INPUT_BYTES = 5 * 1024 * 1024;
// Bounded Raspberry Pi 5 demo defaults matching the deterministic /autofill
// mapping. Submission, terminal outcome, geometry, applicable checks, and
// package availability still come from the API. These values are not a
// current release, fit, physical-safety, or manufacturing claim.
const DEMO_BRIEF_TEXT = 'Raspberry Pi 5 enclosure — request accessible ports, a 40-pin GPIO opening, board standoffs, and measured opening checks where supported.';
const DEMO_PARAMS = {
    pcb_x_mm: 85,
    pcb_y_mm: 56,
    pcb_hole_pitch_x_mm: 58,
    pcb_hole_pitch_y_mm: 49,
    component_height_mm: 16.5,
    component_height_provenance: 'derived',
    component_min_clearance_mm: 2.0,
    fastener_thread: 'M3',
    fastener_fit: 'normal',
    standoff_height_mm: 5.0,
    wall_thickness_mm: 2.5,
    inner_clearance_mm: 16.0,
    cutouts: [
        {wall: '-y', center_u_mm: -9.0, center_z_mm: 11.0, width_mm: 7.0, height_mm: 4.0},
        {wall: '-y', center_u_mm: 11.0, center_z_mm: 11.0, width_mm: 9.0, height_mm: 5.0},
        {wall: '+x', center_u_mm: 0.0, center_z_mm: 12.0, width_mm: 14.0, height_mm: 7.0},
        {wall: '+y', center_u_mm: 0.0, center_z_mm: 12.0, width_mm: 16.0, height_mm: 13.0},
    ],
};
// Detailed presentation shells for the hardcoded Pi 5 demo. The committed
// assets use absolute world coordinates (base floor at z=0, lid nested on top)
// and are served statically from /assets. When the "Detailed
// render" toggle is explicitly enabled, these replace the measured shell for
// presentation only. The measured run geometry remains the default.
const PI_CASE_MESHES = {
    'cmp-enc-base': '/assets/pi5-case-base.stl',
    'cmp-enc-lid': '/assets/pi5-case-lid.stl',
};
const ADAPTER_DEMO_PARAMS = {
    size_mm: 56,
    thickness_mm: 5,
    source_pattern_pitch_mm: 31,
    target_pattern_pitch_mm: 20,
    source_hole_dia_mm: 3.4,
    target_hole_dia_mm: 3.4,
    center_pilot_dia_mm: 12,
    fillet_mm: 3,
    material: 'PETG',
};

let currentRunId = null;
let currentRun = null;
let currentPollTimer = null;
let scene, camera, renderer, animationId, controls;
let explodeParts = [];
let explodeFactor = 0.62;
let viewTarget = [0, 0, 0];
let viewRadius = 60;
let isoDir = [0.577, 0.577, 0.577];

// Snap the camera to a standard orientation looking at the assembly centre.
// dir is the unit direction from target to camera; up keeps the model upright.
function setView(dir, up) {
    if (!camera || !controls) return;
    camera.up.set(...up);
    camera.position.set(
        viewTarget[0] + dir[0] * viewRadius,
        viewTarget[1] + dir[1] * viewRadius,
        viewTarget[2] + dir[2] * viewRadius,
    );
    controls.target.set(...viewTarget);
    camera.lookAt(...viewTarget);
    controls.update();
}

function escapeHTML(str) {
    if (typeof str !== 'string') return String(str ?? '');
    return str
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#039;');
}

function parseMarkdown(md) {
    let escaped = escapeHTML(md || '');
    let html = escaped
        .replace(/^### (.*$)/gim, '<h3>$1</h3>')
        .replace(/^## (.*$)/gim, '<h2>$1</h2>')
        .replace(/^# (.*$)/gim, '<h1>$1</h1>')
        .replace(/\*\*(.*?)\*\*/gim, '<strong>$1</strong>')
        .replace(/\n$/gim, '<br />');

    if (html.includes('|')) {
        let lines = html.split('\n');
        let inTable = false;
        html = lines.map(line => {
            if (line.trim().startsWith('|')) {
                let cells = line.split('|').filter(cell => cell.trim() !== '');
                let row = cells.map(cell => `<td>${cell.trim()}</td>`).join('');
                if (line.includes('---')) return '';
                if (!inTable) {
                    inTable = true;
                    return `<table><tr>${row.replace(/<td>/g, '<th>').replace(/<\/td>/g, '</th>')}</tr>`;
                }
                return `<tr>${row}</tr>`;
            }
            const end = inTable ? '</table>' : '';
            inTable = false;
            return end + line;
        }).join('\n');
        if (inTable) html += '</table>';
    }
    return html;
}

function parseCSV(csv) {
    let escaped = escapeHTML(csv || '');
    let lines = escaped.split('\n').filter(line => line.trim());
    if (lines.length === 0) return '';
    let headers = lines[0].split(',').map(header => header.trim());
    let html = '<table><thead><tr>' + headers.map(header => `<th>${header}</th>`).join('') + '</tr></thead><tbody>';
    for (let i = 1; i < lines.length; i++) {
        let cells = lines[i].split(',').map(cell => cell.trim());
        html += '<tr>' + cells.map(cell => `<td>${cell}</td>`).join('') + '</tr>';
    }
    return html + '</tbody></table>';
}

function serverMessage(payload, status) {
    if (payload && typeof payload.detail === 'string') return payload.detail;
    if (payload && Array.isArray(payload.detail)) {
        return payload.detail.map(item => {
            const location = Array.isArray(item.loc) ? item.loc.join('.') : 'request';
            return `${location}: ${item.msg || 'invalid value'}`;
        }).join('; ');
    }
    if (payload && typeof payload.error === 'string') return payload.error;
    return `Request failed with HTTP ${status}`;
}

async function requireResponse(url, options) {
    const response = await fetch(`${API_BASE}${url}`, options);
    if (!response.ok) {
        let payload = null;
        try {
            payload = await response.clone().json();
        } catch (_error) {
            payload = null;
        }
        const error = new Error(serverMessage(payload, response.status));
        error.status = response.status;
        throw error;
    }
    return response;
}

async function requestJSON(url, options) {
    const response = await requireResponse(url, options);
    return response.json();
}

async function requestScene(runId) {
    try {
        return await requestJSON(`/runs/${runId}/scene`);
    } catch (error) {
        if (error && error.status === 404) return undefined;
        throw error;
    }
}

function showError(element, error) {
    element.textContent = error instanceof Error ? error.message : String(error);
    element.classList.remove('hidden');
}

function hideError(element) {
    element.textContent = '';
    element.classList.add('hidden');
}

function activateTab(tabId) {
    document.querySelectorAll('.tab-btn').forEach(button => {
        const active = button.getAttribute('data-tab') === tabId;
        button.classList.toggle('active', active);
        button.setAttribute('aria-selected', String(active));
    });
    document.querySelectorAll('.tab-content').forEach(section => {
        const active = section.id === `tab-${tabId}`;
        section.classList.toggle('hidden', !active);
        section.setAttribute('aria-hidden', String(!active));
    });
}

function stopScene() {
    if (animationId) cancelAnimationFrame(animationId);
    animationId = null;
    if (controls) controls.dispose();
    controls = null;
    explodeParts = [];
    if (renderer) renderer.dispose();
    renderer = null;
    scene = null;
    camera = null;
}

// Reposition every loaded part between its assembled pose and its exploded
// offset. factor 0 = fully assembled, 1 = the scene's published explode.
function applyExplode(factor) {
    explodeFactor = factor;
    for (const part of explodeParts) {
        part.mesh.position.copy(part.base).addScaledVector(part.offset, factor);
    }
}

function updateDetailedRenderDisclosure() {
    const checkbox = document.getElementById('detailed-pcb');
    const warning = document.getElementById('illustrative-render-warning');
    if (!checkbox || !warning) return;
    warning.classList.toggle('hidden', !checkbox.checked);
}

function resetOutputSurfaces(ownerText = 'No current run output loaded.') {
    if (currentPollTimer) clearTimeout(currentPollTimer);
    currentPollTimer = null;
    stopScene();

    document.getElementById('run-results').classList.add('hidden');
    document.getElementById('iterate-section').classList.add('hidden');
    document.getElementById('failures-section').classList.add('hidden');
    document.getElementById('evidence-section').classList.add('hidden');
    document.querySelector('#evidence-table tbody').replaceChildren();
    document.getElementById('parts-section').classList.add('hidden');
    document.querySelector('#parts-table tbody').replaceChildren();
    document.getElementById('lineage-section').classList.add('hidden');
    document.getElementById('package-btn').classList.add('hidden');
    document.getElementById('artifacts-list').innerHTML = '<li>No artifacts loaded.</li>';
    document.getElementById('inputs-table-body').innerHTML = '<tr><td colspan="4">No inputs loaded.</td></tr>';
    document.getElementById('report-content').textContent = 'No report loaded.';
    document.getElementById('bom-content').textContent = 'No BOM loaded.';
    document.getElementById('canvas-container').innerHTML = '<div class="empty-output"><span>03</span><p>No scene loaded. Run or reopen a successful generation to inspect its published geometry.</p></div>';
    document.getElementById('report-owner').textContent = ownerText;
    document.getElementById('bom-owner').textContent = ownerText;
    document.getElementById('scene-owner').textContent = ownerText;
    document.getElementById('state-pre').textContent = '';
    document.getElementById('checks-pre').textContent = '';
    document.getElementById('lineage-pre').textContent = '';
    document.getElementById('edit-target').innerHTML = '<option value="">No edit targets loaded.</option>';
    document.getElementById('iter-entity').value = '';
    document.getElementById('iter-field').value = '';
    document.getElementById('iter-value').value = '';
    document.getElementById('confirm-iteration').checked = false;
    hideError(document.getElementById('iterate-error'));
    document.getElementById('passed-badge').classList.add('hidden');
    renderRunMeta({});
    updatePipeline(null, null);
    activateTab('run');
}

function parseObject(text, label) {
    let value;
    try {
        value = JSON.parse(text || '{}');
    } catch (error) {
        throw new Error(`${label} must be valid JSON: ${error.message}`);
    }
    if (!value || Array.isArray(value) || typeof value !== 'object') {
        throw new Error(`${label} must be a JSON object`);
    }
    return value;
}

function fileBase64(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onerror = () => reject(new Error(`Could not read ${file.name}`));
        reader.onload = () => {
            const encoded = String(reader.result).split(',', 2)[1];
            if (!encoded) reject(new Error(`Could not encode ${file.name}`));
            else resolve(encoded);
        };
        reader.readAsDataURL(file);
    });
}

function inputKindForFilename(filename) {
    const lower = filename.toLocaleLowerCase('en-US');
    if (lower.endsWith('.csv')) return 'board_outline';
    if (lower.endsWith('.step') || lower.endsWith('.stp')) return 'reference_step';
    if (lower.endsWith('.pdf') || lower.endsWith('.txt') || lower.endsWith('.md') || lower.endsWith('.json')) return 'supporting_document';
    throw new Error(`${filename} must use .csv, .step, .stp, .pdf, .txt, .md, or .json`);
}

async function buildInputBundle(productFamily) {
    const files = Array.from(document.getElementById('input-artifacts').files || []);
    if (files.length > MAX_INPUT_FILES) {
        throw new Error(`Select at most ${MAX_INPUT_FILES} input artifacts`);
    }
    const oversized = files.find(file => file.size > MAX_INPUT_BYTES);
    if (oversized) {
        throw new Error(`${oversized.name} exceeds the 5 MiB input limit`);
    }
    if (productFamily !== 'electronics_enclosure' && files.length) {
        throw new Error('Supporting board/STEP inputs are currently supported for electronics enclosures only');
    }
    const provenance = parseObject(
        document.getElementById('artifact-provenance').value,
        'Input provenance',
    );
    const classified = files.map(file => ({file, kind: inputKindForFilename(file.name)}));
    const referenceFiles = classified.filter(item => item.kind === 'reference_step');
    if (referenceFiles.length > 1) {
        throw new Error('Attach at most one approved PCB STEP reference per enclosure run');
    }
    if (referenceFiles.length && !document.getElementById('reference-approval').checked) {
        throw new Error('Approve the attached STEP reference binding before submission');
    }
    const inputArtifacts = await Promise.all(classified.map(async ({file, kind}) => ({
        filename: file.name,
        kind,
        content_base64: await fileBase64(file),
        provenance: {...provenance},
    })));
    const referenceGeometry = referenceFiles.map(({file}) => ({
        filename: file.name,
        approval: 'user_approved',
        source_datum: {id: 'dat-step-origin', kind: 'step_origin'},
        target_component: 'cmp-pcb',
        target_frame: 'frm-pcb',
        target_interface: 'ifc-pcb-holes',
        translation_mm: [0, 0, 0],
        rotation_quat_wxyz: [1, 0, 0, 0],
        units: 'mm',
        coordinate_convention: 'right-handed-z-up',
    }));
    return {inputArtifacts, referenceGeometry};
}

function renderRunMeta(run) {
    document.getElementById('run-id').textContent = run.id || currentRunId || '—';
    document.getElementById('generation-id').textContent = run.generation || '—';
    document.getElementById('parent-run-id').textContent = run.parent || '—';
    document.getElementById('parent-generation-id').textContent = run.parent_generation || '—';
}

function updatePipeline(state, status) {
    const stages = ['CREATED', 'ASSEMBLY_PLANNED', 'CAD_EXECUTED', 'VALIDATED', 'PACKAGED'];
    const aliases = {
        REQUIREMENTS_PARSED: 'CREATED',
        COMPONENTS_RESOLVED: 'CREATED',
        CAD_IR_CREATED: 'ASSEMBLY_PLANNED',
        CAD_GENERATED: 'ASSEMBLY_PLANNED',
        REPAIRING: 'CAD_EXECUTED',
        PASSED: 'VALIDATED',
        FAILED: 'VALIDATED',
    };
    const normalized = aliases[state] || state || (status === 'running' ? 'CREATED' : null);
    const activeIndex = stages.indexOf(normalized);
    document.querySelectorAll('#pipeline-state li').forEach((item, index) => {
        item.classList.toggle('complete', activeIndex >= 0 && index < activeIndex);
        item.classList.toggle('active', activeIndex === index);
    });
}

function renderFailures(failures) {
    const section = document.getElementById('failures-section');
    const body = document.querySelector('#failures-table tbody');
    body.replaceChildren();
    if (!Array.isArray(failures) || failures.length === 0) {
        section.classList.add('hidden');
        return;
    }
    failures.forEach(failure => {
        const row = document.createElement('tr');
        const check = document.createElement('td');
        const message = document.createElement('td');
        check.textContent = failure.check || 'unknown check';
        message.textContent = failure.message || 'No failure message was recorded.';
        row.append(check, message);
        body.appendChild(row);
    });
    section.classList.remove('hidden');
}

function formatCutoutOpening(probe) {
    const width = probe.required_width_mm;
    const height = probe.required_height_mm;
    const volume = probe.intersection_mm3;
    const dims = (typeof width === 'number' && typeof height === 'number')
        ? `${width.toFixed(2)}×${height.toFixed(2)} mm`
        : 'unknown size';
    const volumeText = (typeof volume === 'number')
        ? `${volume.toFixed(3)} mm³ obstructing`
        : 'no measured volume';
    const verdict = probe.clear ? 'opening clear' : 'opening obstructed';
    const wallText = probe.wall ? ` on wall ${probe.wall}` : '';
    return `required opening ${dims}${wallText} — measured ${volumeText} (${verdict})`;
}

function formatVentPattern(probe) {
    const count = probe.measured_count ?? 0;
    const expected = probe.expected_count ?? '?';
    const area = typeof probe.measured_open_area_mm2 === 'number'
        ? `${probe.measured_open_area_mm2.toFixed(2)} mm²`
        : 'unknown area';
    const ligament = typeof probe.ligament_lower_bound_mm === 'number'
        ? `${probe.ligament_lower_bound_mm.toFixed(2)} mm ligament`
        : 'unmeasured ligament';
    return `${count}/${expected} executed openings · ${area} open · ${ligament}`;
}

function formatHeightEnvelope(measured) {
    const actual = measured.actual_clearance_mm;
    const required = measured.required_clearance_mm;
    if (typeof actual !== 'number' || typeof required !== 'number') {
        return 'height evidence is incomplete';
    }
    return `${actual.toFixed(2)} mm measured clearance · ${required.toFixed(2)} mm required · ${measured.height_provenance || 'unknown'} height source`;
}

function describeEvidence(item) {
    const measured = item.measured || {};
    const probes = measured.probe_results;
    if (measured.kind === 'cutout_open' && Array.isArray(probes) && probes.length) {
        return `${item.check} [${item.status}]: ${formatCutoutOpening(probes[0])}`;
    }
    if (measured.kind === 'vent_pattern_open' && Array.isArray(probes) && probes.length) {
        return `${item.check} [${item.status}]: ${formatVentPattern(probes[0])}`;
    }
    if (measured.kind === 'component_height_clearance') {
        return `${item.check} [${item.status}]: ${formatHeightEnvelope(measured)}`;
    }
    const base = `${item.check} [${item.status}]`;
    return item.message ? `${base}: ${item.message}` : base;
}

function renderEvidence(body) {
    const section = document.getElementById('evidence-section');
    const tbody = document.querySelector('#evidence-table tbody');
    tbody.replaceChildren();
    const requirements = (body && Array.isArray(body.requirements)) ? body.requirements : [];
    if (!requirements.length) {
        section.classList.add('hidden');
        return;
    }
    requirements.forEach(req => {
        const row = document.createElement('tr');

        const reqCell = document.createElement('td');
        const text = document.createElement('div');
        text.textContent = req.text || req.id;
        const id = document.createElement('code');
        id.className = 'evidence-req-id';
        id.textContent = req.id;
        reqCell.append(text, id);

        const statusCell = document.createElement('td');
        const badge = document.createElement('span');
        badge.className = `badge evidence-status status-${req.status}`;
        badge.textContent = req.status;
        statusCell.appendChild(badge);

        const evidenceCell = document.createElement('td');
        if (!Array.isArray(req.evidence) || req.evidence.length === 0) {
            evidenceCell.textContent = 'No measured evidence is linked to this requirement yet.';
        } else {
            const list = document.createElement('ul');
            list.className = 'evidence-list';
            req.evidence.forEach(item => {
                const entry = document.createElement('li');
                const description = document.createElement('span');
                description.textContent = describeEvidence(item);
                const meta = document.createElement('span');
                meta.className = 'evidence-meta';
                const hashes = Array.isArray(item.evidence)
                    ? item.evidence
                        .filter(ref => ref && ref.kind === 'artifact' && ref.sha256)
                        .map(ref => `${ref.artifact_kind}:${ref.sha256.slice(0, 12)}`)
                    : [];
                meta.textContent = [item.producer, item.generation, ...hashes]
                    .filter(Boolean)
                    .join(' · ');
                entry.append(description, meta);
                list.appendChild(entry);
            });
            evidenceCell.appendChild(list);
        }

        row.append(reqCell, statusCell, evidenceCell);
        tbody.appendChild(row);
    });
    section.classList.remove('hidden');
}

function renderRunDetails(run) {
    currentRun = run;
    renderRunMeta(run);
    updatePipeline(run.state, run.status);
    document.getElementById('state-pre').textContent = run.state || 'N/A';
    document.getElementById('checks-pre').textContent = run.checks
        ? JSON.stringify(run.checks, null, 2)
        : 'No checks summary was recorded.';
    renderFailures(run.failures);

    const badge = document.getElementById('passed-badge');
    if (typeof run.passed === 'boolean') {
        const tier = typeof run.tier === 'string' && run.tier.length > 0
            ? run.tier
            : null;
        const proven = tier === 'proven';
        if (run.passed && proven) {
            badge.textContent = 'Validation passed';
        } else if (run.passed) {
            badge.textContent = `${tier || 'Unverified'} — requirements not verified`;
        } else {
            badge.textContent = tier
                ? `${tier} — validation failed`
                : 'Validation failed';
        }
        badge.classList.toggle('failed', !run.passed);
        badge.classList.toggle('neutral', run.passed && !proven);
        badge.classList.remove('hidden');
    }

    const lineage = {
        parent_run: run.parent || null,
        selected_parent_generation: run.parent_generation || null,
        child_generation: run.parent ? run.generation || null : null,
        dirty_entities: run.dirty || [],
        rerun_parts: run.reran_parts || [],
        invalidated_artifact_classes: run.invalidated_artifacts || [],
    };
    const hasLineage = Boolean(run.parent || lineage.dirty_entities.length || lineage.rerun_parts.length);
    document.getElementById('lineage-pre').textContent = JSON.stringify(lineage, null, 2);
    document.getElementById('lineage-section').classList.toggle('hidden', !hasLineage);

    document.getElementById('run-results').classList.remove('hidden');
    const iterateSection = document.getElementById('iterate-section');
    if (run.generation) {
        document.getElementById('iterate-generation').textContent = run.generation;
        iterateSection.classList.remove('hidden');
    } else {
        iterateSection.classList.add('hidden');
    }
}

async function loadInputs(runId) {
    const data = await requestJSON(`/runs/${runId}/inputs`);
    if (runId !== currentRunId) return;
    if (currentRun && data.generation !== currentRun.generation) {
        throw new Error('Input generation does not match the current run');
    }
    const body = document.getElementById('inputs-table-body');
    body.replaceChildren();
    if (!data.inputs || data.inputs.length === 0) {
        body.innerHTML = '<tr><td colspan="4">No input artifacts were attached.</td></tr>';
        return;
    }
    data.inputs.forEach(input => {
        const row = document.createElement('tr');
        const nameCell = document.createElement('td');
        const link = document.createElement('a');
        link.href = `${API_BASE}/runs/${runId}/inputs/${encodeURIComponent(input.filename)}`;
        link.textContent = input.filename;
        link.download = input.filename;
        nameCell.appendChild(link);
        const kindCell = document.createElement('td');
        kindCell.textContent = input.kind;
        const shaCell = document.createElement('td');
        const sha = document.createElement('code');
        sha.textContent = input.sha256;
        shaCell.appendChild(sha);
        const provenanceCell = document.createElement('td');
        provenanceCell.textContent = JSON.stringify(input.provenance);
        row.append(nameCell, kindCell, shaCell, provenanceCell);
        body.appendChild(row);
    });
}

async function loadArtifacts(runId) {
    const data = await requestJSON(`/runs/${runId}/artifacts`);
    if (runId !== currentRunId) return;
    if (currentRun && data.generation !== currentRun.generation) {
        throw new Error('Artifact generation does not match the current run');
    }
    const list = document.getElementById('artifacts-list');
    list.replaceChildren();
    if (!data.artifacts || data.artifacts.length === 0) {
        list.innerHTML = '<li>No artifacts were published.</li>';
        return;
    }
    data.artifacts.forEach(name => {
        const item = document.createElement('li');
        const link = document.createElement('a');
        link.href = `${API_BASE}/runs/${runId}/artifacts/${encodeURIComponent(name)}`;
        link.textContent = name;
        link.download = name;
        item.appendChild(link);
        list.appendChild(item);
    });
}

function applySelectedEditTarget() {
    const select = document.getElementById('edit-target');
    const option = select.options[select.selectedIndex];
    if (!option || !option.dataset.entity) return;
    document.getElementById('iter-entity').value = option.dataset.entity;
    document.getElementById('iter-field').value = option.dataset.field;
    document.getElementById('iter-value').value = option.dataset.value;
}

async function loadEditTargets(runId) {
    const data = await requestJSON(`/runs/${runId}/edit-targets`);
    if (runId !== currentRunId) return;
    if (!currentRun || data.generation !== currentRun.generation) {
        throw new Error('Edit-target generation does not match the current run');
    }
    const select = document.getElementById('edit-target');
    select.replaceChildren();
    if (!data.targets || data.targets.length === 0) {
        const option = document.createElement('option');
        option.textContent = 'No scalar parameters are editable in this generation.';
        option.value = '';
        select.appendChild(option);
        select.disabled = true;
        return;
    }
    data.targets.forEach((target, index) => {
        const option = document.createElement('option');
        option.value = String(index);
        option.textContent = `${target.label} — ${target.field} (current: ${JSON.stringify(target.value)})`;
        option.dataset.entity = target.entity;
        option.dataset.field = target.field;
        option.dataset.value = JSON.stringify(target.value);
        select.appendChild(option);
    });
    select.disabled = false;
    select.selectedIndex = 0;
    applySelectedEditTarget();
}

function renderParts(runId, data) {
    const section = document.getElementById('parts-section');
    const tbody = document.querySelector('#parts-table tbody');
    tbody.replaceChildren();
    const parts = (data && Array.isArray(data.parts)) ? data.parts : [];
    if (!parts.length) {
        section.classList.add('hidden');
        return;
    }
    parts.forEach(part => {
        const row = document.createElement('tr');

        const nameCell = document.createElement('td');
        const name = document.createElement('div');
        name.textContent = part.name || part.id;
        const id = document.createElement('code');
        id.className = 'evidence-req-id';
        id.textContent = part.id;
        nameCell.append(name, id);

        const typeCell = document.createElement('td');
        const badge = document.createElement('span');
        badge.className = `badge part-type type-${part.disposition}`;
        badge.textContent = part.disposition;
        typeCell.appendChild(badge);

        const qtyCell = document.createElement('td');
        qtyCell.textContent = String(part.qty);

        const detailCell = document.createElement('td');
        if (part.disposition === 'print') {
            if (part.material) {
                const mat = document.createElement('div');
                mat.textContent = `Material: ${part.material}`;
                detailCell.appendChild(mat);
            }
            if (Array.isArray(part.cad) && part.cad.length) {
                const cad = document.createElement('div');
                cad.className = 'part-cad';
                part.cad.forEach(fileName => {
                    const link = document.createElement('a');
                    link.href = `${API_BASE}/runs/${runId}/artifacts/${encodeURIComponent(fileName)}`;
                    link.textContent = fileName;
                    link.download = fileName;
                    cad.appendChild(link);
                });
                detailCell.appendChild(cad);
            }
        } else if (part.disposition === 'buy') {
            if (part.spec) {
                const spec = document.createElement('div');
                spec.textContent = part.spec;
                detailCell.appendChild(spec);
            }
            const vendorText = [part.vendor, part.mpn].filter(Boolean).join(' · ');
            if (vendorText) {
                const vendor = document.createElement('div');
                vendor.textContent = vendorText;
                detailCell.appendChild(vendor);
            }
        } else {
            detailCell.textContent = 'Provided as a reference input.';
        }

        row.append(nameCell, typeCell, qtyCell, detailCell);
        tbody.appendChild(row);
    });
    section.classList.remove('hidden');
}

async function loadParts(runId) {
    const data = await requestJSON(`/runs/${runId}/parts`);
    if (runId !== currentRunId) return;
    if (currentRun && data.generation !== currentRun.generation) {
        throw new Error('Parts generation does not match the current run');
    }
    renderParts(runId, data);
}

async function loadEvidence(runId) {
    const data = await requestJSON(`/runs/${runId}/checks`);
    if (runId !== currentRunId) return;
    if (currentRun && data.generation !== currentRun.generation) {
        throw new Error('Evidence generation does not match the current run');
    }
    renderEvidence(data);
}

async function loadReport(runId) {
    const response = await requireResponse(`/runs/${runId}/report`);
    const report = await response.text();
    if (runId !== currentRunId) return;
    document.getElementById('report-content').innerHTML = parseMarkdown(report);
    document.getElementById('report-owner').textContent = `Report owned by run ${runId}`;
}

async function loadBOM(runId) {
    const response = await requireResponse(`/runs/${runId}/artifacts/bom.csv`);
    const bom = await response.text();
    if (runId !== currentRunId) return;
    document.getElementById('bom-content').innerHTML = parseCSV(bom);
    document.getElementById('bom-owner').textContent = `BOM owned by run ${runId}`;
}

function sceneOwnerCaption(runId, run) {
    if (run && run.passed === false) {
        return `Scene owned by run ${runId}. Geometry displayed; validation failed.`;
    }
    const requirementsVerified = run
        && run.passed === true
        && run.tier === 'proven';
    return requirementsVerified
        ? `Scene owned by run ${runId}`
        : `Scene owned by run ${runId}. Geometry displayed; requirements were not verified.`;
}

async function init3D(runId, sceneData) {
    if (typeof THREE === 'undefined') throw new Error('Three.js did not load');
    if (sceneData === undefined) sceneData = await requestJSON(`/runs/${runId}/scene`);
    if (runId !== currentRunId) return;

    const container = document.getElementById('canvas-container');
    stopScene();
    container.innerHTML = '';
    scene = new THREE.Scene();
    scene.background = new THREE.Color(0x171b18);
    camera = new THREE.PerspectiveCamera(38, container.clientWidth / container.clientHeight || 1, 0.1, 2000);
    camera.up.set(0, 0, 1); // Set camera Z-up to match model coordinate space
    const preset = sceneData.camera_presets && sceneData.camera_presets.iso;
    const cameraPosition = preset && preset.position ? preset.position : [120, 120, 100];
    const cameraTarget = preset && preset.target ? preset.target : [0, 0, 10];
    camera.position.set(...cameraPosition);
    camera.lookAt(...cameraTarget);
    // Remember the framing so the view-preset buttons can snap back to it.
    viewTarget = cameraTarget;
    const isoOffset = [
        cameraPosition[0] - cameraTarget[0],
        cameraPosition[1] - cameraTarget[1],
        cameraPosition[2] - cameraTarget[2],
    ];
    viewRadius = Math.hypot(...isoOffset) || 60;
    isoDir = viewRadius ? isoOffset.map(v => v / viewRadius) : [0.577, 0.577, 0.577];
    renderer = new THREE.WebGLRenderer({ antialias: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.setSize(container.clientWidth || 800, container.clientHeight || 500);
    container.appendChild(renderer.domElement);

    // Drag to orbit, wheel to zoom, and right-drag to pan. These controls are
    // scoped to the real scene canvas; standard-view buttons remain keyboard
    // accessible outside the pointer interaction.
    const reducedMotion = window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    explodeParts = [];
    if (typeof THREE.OrbitControls === 'function') {
        controls = new THREE.OrbitControls(camera, renderer.domElement);
        controls.target.set(...cameraTarget);
        controls.enableDamping = !reducedMotion;
        controls.dampingFactor = 0.08;
        controls.rotateSpeed = 0.9;
        controls.zoomSpeed = 0.9;
        controls.enableZoom = true;
        controls.update();
        renderer.domElement.style.touchAction = 'pan-y';
    }
    const animate = () => {
        animationId = requestAnimationFrame(animate);
        if (controls) controls.update();
        if (renderer && scene && camera) renderer.render(scene, camera);
    };
    animate();
    const keyLight = new THREE.DirectionalLight(0xfff8e8, 1.15);
    keyLight.position.set(70, -40, 110);
    const fillLight = new THREE.HemisphereLight(0xb9d6cc, 0x282b28, 0.75);
    const grid = new THREE.GridHelper(180, 18, 0x526158, 0x303732);
    grid.rotation.x = Math.PI / 2;
    grid.position.z = -0.25;
    scene.add(keyLight, fillLight, grid);

    const nodes = Array.isArray(sceneData.nodes)
        ? sceneData.nodes
        : Array.isArray(sceneData.meshes)
            ? sceneData.meshes
            : [];
    const loader = new THREE.STLLoader();
    const colors = [0xc56b47, 0x6c9b8d, 0xd3c7a9, 0x8b928c];
    nodes.forEach((m, index) => {
        let stlName = m.mesh || m.file || m.stl;
        if (typeof stlName !== 'string') {
            if (!Array.isArray(m.bbox_mm) || m.bbox_mm.length !== 3) return;
            
            let mesh;
            const detailedPcbCheckbox = document.getElementById('detailed-pcb');
            const isDetailedPcb = detailedPcbCheckbox && detailedPcbCheckbox.checked;
            
            if (m.kind === 'reference' && isDetailedPcb) {
                const group = new THREE.Group();
                const [W, L, H] = m.bbox_mm;
                const topZ = H / 2;
                
                const briefText = (document.getElementById('brief-text').value || '').toLowerCase();
                const isPi = briefText.includes('pi') || (W >= 80 && W <= 90 && L >= 50 && L <= 60);
                
                if (isPi) {
                    // --- Detailed Raspberry Pi 5 Board Layout ---
                    
                    // 1. Dark Green PCB Substrate
                    const boardGeo = new THREE.BoxGeometry(W, L, H);
                    const boardMat = new THREE.MeshStandardMaterial({
                        color: 0x113e21, // Pi green
                        roughness: 0.6,
                        metalness: 0.05
                    });
                    const boardMesh = new THREE.Mesh(boardGeo, boardMat);
                    group.add(boardMesh);
                    
                    // 2. CPU (BCM2712 - Silver metal heat spreader)
                    const cpuW = 15;
                    const cpuL = 15;
                    const cpuH = 2.0;
                    const cpuGeo = new THREE.BoxGeometry(cpuW, cpuL, cpuH);
                    const cpuMat = new THREE.MeshStandardMaterial({
                        color: 0xe0e0e0, // Metal
                        roughness: 0.3,
                        metalness: 0.85
                    });
                    const cpuMesh = new THREE.Mesh(cpuGeo, cpuMat);
                    cpuMesh.position.set(-10, 6, topZ + cpuH / 2);
                    group.add(cpuMesh);
                    
                    // 3. RAM Chip (Black plastic square next to CPU)
                    const ramW = 10;
                    const ramL = 10;
                    const ramH = 1.0;
                    const ramGeo = new THREE.BoxGeometry(ramW, ramL, ramH);
                    const ramMat = new THREE.MeshStandardMaterial({
                        color: 0x1c1c1c,
                        roughness: 0.8,
                        metalness: 0.1
                    });
                    const ramMesh = new THREE.Mesh(ramGeo, ramMat);
                    ramMesh.position.set(10, 6, topZ + ramH / 2);
                    group.add(ramMesh);
                    
                    // 4. USB-C Power Connector (Silver port on bottom edge)
                    const usbcW = 9;
                    const usbcL = 8;
                    const usbcH = 3.2;
                    const usbcGeo = new THREE.BoxGeometry(usbcW, usbcL, usbcH);
                    const usbcMat = new THREE.MeshStandardMaterial({
                        color: 0xd6d6d6,
                        roughness: 0.25,
                        metalness: 0.9
                    });
                    const usbcMesh = new THREE.Mesh(usbcGeo, usbcMat);
                    usbcMesh.position.set(-24, -L / 2 + usbcL / 2 - 1, topZ + usbcH / 2);
                    group.add(usbcMesh);
                    
                    // 5. Dual Micro-HDMI Connectors (Silver ports on bottom edge)
                    const hdmiW = 7;
                    const hdmiL = 6;
                    const hdmiH = 3.0;
                    const hdmiGeo = new THREE.BoxGeometry(hdmiW, hdmiL, hdmiH);
                    const hdmiMat = new THREE.MeshStandardMaterial({
                        color: 0xd6d6d6,
                        roughness: 0.25,
                        metalness: 0.9
                    });
                    
                    const hdmi1 = new THREE.Mesh(hdmiGeo, hdmiMat);
                    hdmi1.position.set(-6, -L / 2 + hdmiL / 2 - 1, topZ + hdmiH / 2);
                    group.add(hdmi1);
                    
                    const hdmi2 = new THREE.Mesh(hdmiGeo, hdmiMat);
                    hdmi2.position.set(8, -L / 2 + hdmiL / 2 - 1, topZ + hdmiH / 2);
                    group.add(hdmi2);
                    
                    // 6. Double Stacked USB Ports (Right edge)
                    const usbW = 16;
                    const usbL = 14;
                    const usbH = 15.0;
                    const usbGeo = new THREE.BoxGeometry(usbW, usbL, usbH);
                    
                    const usbBlueMat = new THREE.MeshStandardMaterial({
                        color: 0x2d68c4, // USB 3.0 Blue inside
                        roughness: 0.3,
                        metalness: 0.7
                    });
                    const usbBlackMat = new THREE.MeshStandardMaterial({
                        color: 0x4a4a4a, // USB 2.0 Black inside
                        roughness: 0.4,
                        metalness: 0.6
                    });
                    
                    // USB 3.0 Stack (blue port outlines)
                    const usb3 = new THREE.Mesh(usbGeo, usbBlueMat);
                    usb3.position.set(W / 2 - usbW / 2 + 1, -12, topZ + usbH / 2);
                    group.add(usb3);
                    
                    // USB 2.0 Stack (black port outlines)
                    const usb2 = new THREE.Mesh(usbGeo, usbBlackMat);
                    usb2.position.set(W / 2 - usbW / 2 + 1, 6, topZ + usbH / 2);
                    group.add(usb2);
                    
                    // 7. Ethernet Port (Silver RJ45 connector, right edge)
                    const ethW = 20;
                    const ethL = 16;
                    const ethH = 13.5;
                    const ethGeo = new THREE.BoxGeometry(ethW, ethL, ethH);
                    const ethMat = new THREE.MeshStandardMaterial({
                        color: 0xc0c0c0,
                        roughness: 0.2,
                        metalness: 0.95
                    });
                    const ethMesh = new THREE.Mesh(ethGeo, ethMat);
                    ethMesh.position.set(W / 2 - ethW / 2 + 1, 21, topZ + ethH / 2);
                    group.add(ethMesh);
                    
                    // 8. 40-Pin GPIO Header (Black bar along top edge + pins)
                    const gpioW = 51;
                    const gpioL = 5;
                    const gpioH = 5.0;
                    const gpioGeo = new THREE.BoxGeometry(gpioW, gpioL, gpioH);
                    const gpioMat = new THREE.MeshStandardMaterial({
                        color: 0x151515,
                        roughness: 0.7,
                        metalness: 0.1
                    });
                    const gpioMesh = new THREE.Mesh(gpioGeo, gpioMat);
                    gpioMesh.position.set(10, L / 2 - gpioL / 2 - 2, topZ + gpioH / 2);
                    group.add(gpioMesh);
                    
                    // 40 tiny Gold Pins
                    const pinGeo = new THREE.CylinderGeometry(0.3, 0.3, 8.0, 6);
                    const pinMat = new THREE.MeshStandardMaterial({
                        color: 0xd4af37, // Gold
                        roughness: 0.2,
                        metalness: 0.8
                    });
                    const pinGroup = new THREE.Group();
                    for (let c = 0; c < 20; c++) {
                        const px = 10 - gpioW / 2 + 4 + (c * 2.54);
                        // Row 1 pin
                        const pin1 = new THREE.Mesh(pinGeo, pinMat);
                        pin1.rotation.x = Math.PI / 2;
                        pin1.position.set(px, L / 2 - 3.5, topZ + 4.0);
                        pinGroup.add(pin1);
                        // Row 2 pin
                        const pin2 = new THREE.Mesh(pinGeo, pinMat);
                        pin2.rotation.x = Math.PI / 2;
                        pin2.position.set(px, L / 2 - 5.5, topZ + 4.0);
                        pinGroup.add(pin2);
                    }
                    group.add(pinGroup);
                    
                    // 9. Standard Raspberry Pi 4-hole mounting holes
                    const holeDia = 2.75;
                    const padOD = 5.5;
                    const padH = H + 0.04;
                    // Standard Pi mounting hole positions relative to center:
                    // 58mm X pitch, 49mm Y pitch
                    const corners = [
                        [-29, -24.5],
                        [-29, 24.5],
                        [29, -24.5],
                        [29, 24.5]
                    ];
                    
                    corners.forEach(([cx, cy]) => {
                        const ringGeo = new THREE.CylinderGeometry(padOD / 2, padOD / 2, padH, 12);
                        const ringMat = new THREE.MeshStandardMaterial({
                            color: 0xd4af37, // Gold pads
                            roughness: 0.3,
                            metalness: 0.8
                        });
                        const ringMesh = new THREE.Mesh(ringGeo, ringMat);
                        ringMesh.rotation.x = Math.PI / 2;
                        ringMesh.position.set(cx, cy, 0);
                        group.add(ringMesh);
                        
                        const innerGeo = new THREE.CylinderGeometry(holeDia / 2, holeDia / 2, padH + 0.1, 12);
                        const innerMat = new THREE.MeshBasicMaterial({ color: 0x171b18 });
                        const innerMesh = new THREE.Mesh(innerGeo, innerMat);
                        innerMesh.rotation.x = Math.PI / 2;
                        innerMesh.position.set(cx, cy, 0);
                        group.add(innerMesh);
                    });
                } else {
                    // --- Generic PCB Layout ---
                    
                    // 1. Green FR4 Substrate
                    const boardGeo = new THREE.BoxGeometry(W, L, H);
                    const boardMat = new THREE.MeshStandardMaterial({
                        color: 0x1a4a2c, // Premium dark green
                        roughness: 0.55,
                        metalness: 0.1
                    });
                    const boardMesh = new THREE.Mesh(boardGeo, boardMat);
                    group.add(boardMesh);
                    
                    // 2. Large Processor Chip (dark gray CPU in the center-left)
                    const chipW = Math.min(W * 0.28, 22);
                    const chipL = Math.min(L * 0.28, 22);
                    const chipH = 1.6;
                    const chipGeo = new THREE.BoxGeometry(chipW, chipL, chipH);
                    const chipMat = new THREE.MeshStandardMaterial({
                        color: 0x222222,
                        roughness: 0.8,
                        metalness: 0.2
                    });
                    const chipMesh = new THREE.Mesh(chipGeo, chipMat);
                    chipMesh.position.set(-W * 0.15, L * 0.12, topZ + chipH / 2);
                    group.add(chipMesh);
                    
                    // 3. Small Memory Chips (black rectangles)
                    const memW = Math.min(W * 0.14, 11);
                    const memL = Math.min(L * 0.2, 15);
                    const memH = 0.9;
                    const memGeo = new THREE.BoxGeometry(memW, memL, memH);
                    const memMat = new THREE.MeshStandardMaterial({
                        color: 0x111111,
                        roughness: 0.75,
                        metalness: 0.1
                    });
                    const memMesh = new THREE.Mesh(memGeo, memMat);
                    memMesh.position.set(-W * 0.15, -L * 0.18, topZ + memH / 2);
                    group.add(memMesh);
                    
                    // 4. USB Ports / Connectors (silver block on the right edge)
                    const connW = Math.min(W * 0.18, 11);
                    const connL = Math.min(L * 0.24, 15);
                    const connH = Math.min(L * 0.16, 11);
                    const connGeo = new THREE.BoxGeometry(connW, connL, connH);
                    const connMat = new THREE.MeshStandardMaterial({
                        color: 0xc4c4c4,
                        roughness: 0.25,
                        metalness: 0.85
                    });
                    const connMesh = new THREE.Mesh(connGeo, connMat);
                    connMesh.position.set(W / 2 - connW / 2, -L * 0.18, topZ + connH / 2);
                    group.add(connMesh);
                    
                    // 5. Gold Mounting Holes / Pads (at the corners)
                    const holePitchX = W * 0.84;
                    const holePitchY = L * 0.82;
                    const holeDia = 3.2;
                    const padOD = 5.8;
                    const padH = H + 0.04;
                    
                    const corners = [
                        [-holePitchX / 2, -holePitchY / 2],
                        [-holePitchX / 2, holePitchY / 2],
                        [holePitchX / 2, -holePitchY / 2],
                        [holePitchX / 2, holePitchY / 2]
                    ];
                    
                    corners.forEach(([cx, cy]) => {
                        const ringGeo = new THREE.CylinderGeometry(padOD / 2, padOD / 2, padH, 12);
                        const ringMat = new THREE.MeshStandardMaterial({
                            color: 0xd4af37, // Gold / brass
                            roughness: 0.35,
                            metalness: 0.75
                        });
                        const ringMesh = new THREE.Mesh(ringGeo, ringMat);
                        ringMesh.rotation.x = Math.PI / 2;
                        ringMesh.position.set(cx, cy, 0);
                        group.add(ringMesh);
                        
                        const innerGeo = new THREE.CylinderGeometry(holeDia / 2, holeDia / 2, padH + 0.1, 12);
                        const innerMat = new THREE.MeshBasicMaterial({ color: 0x171b18 });
                        const innerMesh = new THREE.Mesh(innerGeo, innerMat);
                        innerMesh.rotation.x = Math.PI / 2;
                        innerMesh.position.set(cx, cy, 0);
                        group.add(innerMesh);
                    });
                }
                
                mesh = group;
            } else {
                const geometry = new THREE.BoxGeometry(...m.bbox_mm);
                const material = new THREE.MeshStandardMaterial({
                    color: m.kind === 'reference' ? 0x648fba : colors[index % colors.length],
                    roughness: 0.72,
                    metalness: 0.04,
                    transparent: true,
                    opacity: m.kind === 'reference' ? 0.58 : 0.72,
                });
                mesh = new THREE.Mesh(geometry, material);
            }
            
            const matrix = m.matrix
                ? new THREE.Matrix4().fromArray(m.matrix)
                : new THREE.Matrix4();
            if (Array.isArray(m.bbox_center_mm) && m.bbox_center_mm.length === 3) {
                matrix.multiply(new THREE.Matrix4().makeTranslation(...m.bbox_center_mm));
            }
            matrix.decompose(mesh.position, mesh.quaternion, mesh.scale);
            const offset = (Array.isArray(m.exploded) && m.exploded.length === 3)
                ? new THREE.Vector3(...m.exploded)
                : new THREE.Vector3();
            explodeParts.push({ mesh, base: mesh.position.clone(), offset });
            mesh.position.addScaledVector(offset, explodeFactor);
            scene.add(mesh);
            return;
        }
        stlName = stlName.split('/').pop();
        if (!stlName.endsWith('.stl')) stlName += '.stl';
        // Pi demo: when "Detailed render" is on, swap the plain measured shell
        // for the hardcoded detailed case STL. The detailed STL is authored in
        // absolute world coordinates, so we place it raw and skip the pipeline
        // node matrix (which was fitted to the plain shell).
        const detailPcbBox = document.getElementById('detailed-pcb');
        const detailRenderOn = detailPcbBox && detailPcbBox.checked;
        const piBrief = (document.getElementById('brief-text').value || '').toLowerCase().includes('pi');
        const detailedCaseUrl = (detailRenderOn && piBrief) ? PI_CASE_MESHES[m.id] : null;
        const meshUrl = detailedCaseUrl
            || `${API_BASE}/runs/${runId}/artifacts/${encodeURIComponent(stlName)}`;
        loader.load(meshUrl, geometry => {
            if (runId !== currentRunId || !scene) return;
            geometry.computeVertexNormals();
            const material = new THREE.MeshStandardMaterial({
                color: detailedCaseUrl ? 0x9aa0a8 : colors[index % colors.length],
                roughness: detailedCaseUrl ? 0.5 : 0.66,
                metalness: detailedCaseUrl ? 0.22 : 0.08,
            });
            const mesh = new THREE.Mesh(geometry, material);
            if (detailedCaseUrl) {
                // absolute-coordinate shell — identity placement
            } else if (m.matrix) {
                const matrix = new THREE.Matrix4().fromArray(m.matrix);
                matrix.decompose(mesh.position, mesh.quaternion, mesh.scale);
            } else if (m.pose) {
                if (m.pose.position) mesh.position.set(...m.pose.position);
                if (m.pose.quaternion) {
                    mesh.quaternion.set(
                        m.pose.quaternion[1],
                        m.pose.quaternion[2],
                        m.pose.quaternion[3],
                        m.pose.quaternion[0],
                    );
                }
            }
            const offset = (Array.isArray(m.exploded) && m.exploded.length === 3)
                ? new THREE.Vector3(...m.exploded)
                : new THREE.Vector3();
            explodeParts.push({ mesh, base: mesh.position.clone(), offset });
            mesh.position.addScaledVector(offset, explodeFactor);
            scene.add(mesh);
        }, undefined, () => {
            if (runId === currentRunId) {
                showError(
                    document.getElementById('error-message'),
                    `The owned mesh ${stlName} could not be rendered.`,
                );
            }
        });
    });

    document.getElementById('scene-owner').textContent = sceneOwnerCaption(runId, currentRun);
    renderer.render(scene, camera);
}

async function loadScene(runId) {
    const sceneData = await requestScene(runId);
    if (runId !== currentRunId) return;
    if (sceneData === undefined) {
        document.getElementById('canvas-container').innerHTML = '<div class="empty-output"><span>!</span><p>No scene is published for a failed generation. Inspect its measured evidence and create a corrected child.</p></div>';
        document.getElementById('scene-owner').textContent = `Failed run ${runId} has no released scene.`;
        return;
    }
    await init3D(runId, sceneData);
}

async function loadOwnedOutputs(runId) {
    const loaders = [loadInputs, loadArtifacts, loadParts, loadEvidence, loadEditTargets, loadReport, loadBOM, loadScene];
    const results = await Promise.allSettled(loaders.map(loader => loader(runId)));
    if (runId !== currentRunId) return;
    const failures = results
        .filter(result => result.status === 'rejected')
        .map(result => result.reason.message || String(result.reason));
    if (failures.length) {
        showError(document.getElementById('error-message'), `Some outputs could not be loaded: ${failures.join('; ')}`);
    }
}

async function fetchRunDetails(runId) {
    const run = await requestJSON(`/runs/${runId}`);
    if (runId !== currentRunId) return;
    document.getElementById('status-text').textContent = run.status;
    renderRunMeta(run);
    if (run.status === 'error' || run.status === 'blocked') {
        showError(
            document.getElementById('error-message'),
            run.error || run.blocked_reason || 'The run stopped without an actionable message.',
        );
        setRunButtonsDisabled(false);
        refreshRecentRuns();
        return;
    }
    renderRunDetails(run);
    if (run.package) {
        const packageButton = document.getElementById('package-btn');
        packageButton.href = `${API_BASE}/runs/${runId}/package`;
        packageButton.classList.remove('hidden');
    }
    await loadOwnedOutputs(runId);
    setRunButtonsDisabled(false);
    refreshRecentRuns();
}

async function loadRecentRuns() {
    const data = await requestJSON('/runs?limit=12');
    const list = document.getElementById('recent-runs-list');
    list.replaceChildren();
    if (!data.runs || data.runs.length === 0) {
        list.innerHTML = '<li>No persisted runs yet.</li>';
        return;
    }
    data.runs.forEach(run => {
        const item = document.createElement('li');
        const summary = document.createElement('span');
        summary.textContent = [run.id, run.example, run.status].filter(Boolean).join(' — ');
        const open = document.createElement('button');
        open.type = 'button';
        open.className = 'button-secondary';
        open.textContent = 'Open';
        open.addEventListener('click', () => beginRun(run.id));
        item.append(summary, open);
        list.appendChild(item);
    });
}

function refreshRecentRuns() {
    const list = document.getElementById('recent-runs-list');
    list.replaceChildren();
    const loading = document.createElement('li');
    loading.className = 'skeleton-row';
    loading.textContent = 'Loading persisted runs…';
    list.appendChild(loading);
    list.setAttribute('aria-busy', 'true');
    loadRecentRuns().catch(error => {
        list.replaceChildren();
        const item = document.createElement('li');
        item.className = 'run-list-error';
        const message = error instanceof Error ? error.message : String(error);
        item.textContent = `Persisted runs are unavailable: ${message}. Use Refresh to retry.`;
        list.appendChild(item);
    }).finally(() => list.setAttribute('aria-busy', 'false'));
}

function scrollToWorkspace() {
    const reduceMotion = window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    document.getElementById('workspace').scrollIntoView({behavior: reduceMotion ? 'auto' : 'smooth'});
}

function pollStatus(runId) {
    const poll = async () => {
        try {
            const status = await requestJSON(`/runs/${runId}/status`);
            if (runId !== currentRunId) return;
            document.getElementById('status-text').textContent = status.status;
            renderRunMeta({...status, id: runId});
            updatePipeline(status.state, status.status);
            if (['finished', 'error', 'blocked'].includes(status.status)) {
                await fetchRunDetails(runId);
                return;
            }
            currentPollTimer = setTimeout(poll, 1000);
        } catch (error) {
            if (runId !== currentRunId) return;
            showError(document.getElementById('error-message'), error);
            document.getElementById('status-text').textContent = 'status unavailable';
            setRunButtonsDisabled(false);
        }
    };
    poll();
}

function beginRun(runId, initial = {}) {
    currentRunId = runId;
    currentRun = null;
    resetOutputSurfaces(`Output pending for run ${runId}; prior run content has been cleared.`);
    document.getElementById('status-section').classList.remove('hidden');
    document.getElementById('status-text').textContent = 'running';
    updatePipeline(null, 'running');
    hideError(document.getElementById('error-message'));
    renderRunMeta({id: runId, ...initial});
    pollStatus(runId);
}

function setRunButtonsDisabled(disabled) {
    document.getElementById('run-btn').disabled = disabled;
    document.getElementById('demo-btn').disabled = disabled;
}

async function submitRunPayload(payload) {
    hideError(document.getElementById('error-message'));
    document.getElementById('status-section').classList.remove('hidden');
    currentRunId = null;
    currentRun = null;
    resetOutputSurfaces('New run is being submitted; prior run content has been cleared.');
    document.getElementById('status-text').textContent = 'submitting';
    setRunButtonsDisabled(true);
    try {
        const created = await requestJSON('/runs', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify(payload),
        });
        beginRun(created.run_id);
    } catch (error) {
        document.getElementById('status-text').textContent = 'not started';
        showError(document.getElementById('error-message'), error);
        setRunButtonsDisabled(false);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    document.getElementById('brief-params').value = JSON.stringify(DEMO_PARAMS, null, 2);
    document.getElementById('view-workspace-btn').addEventListener('click', event => {
        event.preventDefault();
        scrollToWorkspace();
    });
    document.getElementById('demo-btn').addEventListener('click', async () => {
        document.getElementById('product-family').value = 'electronics_enclosure';
        document.getElementById('brief-text').value = DEMO_BRIEF_TEXT;
        document.getElementById('brief-params').value = JSON.stringify(DEMO_PARAMS, null, 2);
        scrollToWorkspace();
        await submitRunPayload({
            brief: {
                product_family: 'electronics_enclosure',
                text: DEMO_BRIEF_TEXT,
                params: {...DEMO_PARAMS},
            },
        });
    });
    document.getElementById('product-family').addEventListener('change', event => {
        const adapter = event.target.value === 'adapter_plate';
        document.getElementById('brief-text').value = adapter
            ? 'Adapter plate joining two explicit four-hole mounting patterns around a center pilot'
            : DEMO_BRIEF_TEXT;
        document.getElementById('brief-params').value = JSON.stringify(
            adapter ? ADAPTER_DEMO_PARAMS : DEMO_PARAMS,
            null,
            2,
        );
    });
    document.querySelectorAll('.tab-btn').forEach(button => {
        button.addEventListener('click', () => {
            const tabId = button.getAttribute('data-tab');
            activateTab(tabId);
            if (tabId === '3d' && renderer) {
                const container = document.getElementById('canvas-container');
                renderer.setSize(container.clientWidth, container.clientHeight);
                camera.aspect = container.clientWidth / container.clientHeight || 1;
                camera.updateProjectionMatrix();
                renderer.render(scene, camera);
            }
        });
    });

    const VIEWS = {
        iso: () => setView(isoDir, [0, 0, 1]),
        front: () => setView([0, -1, 0], [0, 0, 1]),
        top: () => setView([0, 0, 1], [0, 1, 0]),
        right: () => setView([1, 0, 0], [0, 0, 1]),
    };
    document.querySelectorAll('.view-btn').forEach(button => {
        button.addEventListener('click', () => {
            const view = VIEWS[button.getAttribute('data-view')];
            if (view) view();
        });
    });

    const explodeRange = document.getElementById('explode-range');
    if (explodeRange) {
        const readout = document.getElementById('explode-readout');
        explodeRange.addEventListener('input', () => {
            const factor = Number(explodeRange.value) / 100;
            applyExplode(factor);
            if (readout) readout.textContent = `${factor.toFixed(2)}×`;
        });
    }

    const fileInput = document.getElementById('input-artifacts');
    fileInput.addEventListener('change', () => {
        const list = document.getElementById('selected-files');
        list.replaceChildren();
        const files = Array.from(fileInput.files || []);
        if (!files.length) {
            list.innerHTML = '<li>No files selected.</li>';
            return;
        }
        files.forEach(file => {
            const item = document.createElement('li');
            item.textContent = `${file.name} — ${file.size.toLocaleString()} bytes`;
            list.appendChild(item);
        });
    });

    document.getElementById('refresh-runs').addEventListener('click', refreshRecentRuns);
    refreshRecentRuns();

    document.getElementById('brief-form').addEventListener('submit', async event => {
        event.preventDefault();
        try {
            const params = parseObject(document.getElementById('brief-params').value, 'Brief parameters');
            const productFamily = document.getElementById('product-family').value;
            const {inputArtifacts, referenceGeometry} = await buildInputBundle(productFamily);
            const payload = {
                brief: {
                    product_family: productFamily,
                    text: document.getElementById('brief-text').value.trim(),
                    params,
                    input_artifacts: inputArtifacts,
                    reference_geometry: referenceGeometry,
                },
            };
            if (!payload.brief.text) throw new Error('Design brief text is required');
            await submitRunPayload(payload);
        } catch (error) {
            document.getElementById('status-text').textContent = 'not started';
            showError(document.getElementById('error-message'), error);
            setRunButtonsDisabled(false);
        }
    });

    const iterateButton = document.getElementById('iterate-btn');
    document.getElementById('edit-target').addEventListener('change', applySelectedEditTarget);
    iterateButton.addEventListener('click', async () => {
        const iterateError = document.getElementById('iterate-error');
        hideError(iterateError);
        if (!currentRun || !currentRunId || !currentRun.generation) {
            showError(iterateError, 'Select a finished run with a pinned generation first.');
            return;
        }
        if (!document.getElementById('confirm-iteration').checked) {
            showError(iterateError, 'Confirm creation of a child generation before submitting.');
            return;
        }
        const parent = currentRun;
        const parentId = currentRunId;
        const entity = document.getElementById('iter-entity').value.trim();
        const field = document.getElementById('iter-field').value.trim();
        const rawValue = document.getElementById('iter-value').value;
        if (!entity || !field || !rawValue.trim()) {
            showError(iterateError, 'Entity ID, field path, and new value are all required.');
            return;
        }
        let parsedValue;
        try {
            parsedValue = JSON.parse(rawValue);
        } catch (_error) {
            parsedValue = rawValue;
        }

        iterateButton.disabled = true;
        document.getElementById('status-text').textContent = 'submitting iteration';
        try {
            const created = await requestJSON(`/runs/${parentId}/iterate`, {
                method: 'POST',
                headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({
                    parent_generation: parent.generation,
                    edits: [{entity: entity, field: field, new: parsedValue}],
                }),
            });
            beginRun(created.run_id, {
                parent: created.parent || parentId,
                parent_generation: created.parent_generation || parent.generation,
            });
            document.getElementById('confirm-iteration').checked = false;
        } catch (error) {
            document.getElementById('status-text').textContent = parent.status;
            showError(iterateError, error);
            showError(document.getElementById('error-message'), error);
        } finally {
            iterateButton.disabled = false;
        }
    });

    const autofillBtn = document.getElementById('autofill-btn');
    if (autofillBtn) {
        autofillBtn.addEventListener('click', async () => {
            const briefText = document.getElementById('brief-text').value.trim();
            const productFamily = document.getElementById('product-family').value;
            if (!briefText) {
                alert('Please enter a design brief first.');
                return;
            }
            autofillBtn.disabled = true;
            autofillBtn.textContent = 'Autofilling...';
            try {
                let inputArtifacts = [];
                try {
                    const bundle = await buildInputBundle(productFamily);
                    inputArtifacts = bundle.inputArtifacts || [];
                } catch (e) {
                    console.warn('Skipping file context in autofill:', e.message);
                }

                const res = await requestJSON('/autofill', {
                    method: 'POST',
                    headers: {'Content-Type': 'application/json'},
                    body: JSON.stringify({ 
                        product_family: productFamily, 
                        text: briefText,
                        input_artifacts: inputArtifacts
                    }),
                });
                if (res && res.parameters) {
                    document.getElementById('brief-params').value = JSON.stringify(res.parameters, null, 4);
                    // Collapse the parameter menu on success
                    const paramsDisclosure = document.getElementById('params-disclosure');
                    if (paramsDisclosure) {
                        paramsDisclosure.open = false;
                    }
                } else {
                    alert('Could not extract parameters from the brief.');
                }
            } catch (e) {
                alert(`Error: ${e.message}`);
            } finally {
                autofillBtn.disabled = false;
                autofillBtn.textContent = 'Autofill parameters';
            }
        });
    }

    const detailedPcbCheckbox = document.getElementById('detailed-pcb');
    if (detailedPcbCheckbox) {
        detailedPcbCheckbox.addEventListener('change', () => {
            updateDetailedRenderDisclosure();
            if (currentRunId) {
                init3D(currentRunId);
            }
        });
        updateDetailedRenderDisclosure();
    }
});
