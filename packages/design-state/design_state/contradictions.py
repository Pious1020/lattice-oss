import re

def detect_contradictions(reqs: list[dict]) -> list[dict]:
    conflicts = []
    
    def get_target(r):
        return r.get('target') or r.get('params', {}).get('target')
        
    by_target = {}
    for r in reqs:
        t = get_target(r)
        by_target.setdefault(t, []).append(r)
        
    # --- Check (1): min_clearance_mm vs envelope's smallest inner dimension ---
    for target, group in by_target.items():
        clearance_reqs = [r for r in group if r.get('kind') in ('material', 'clearance') and 'min_clearance_mm' in r.get('params', {})]
        geom_reqs = [r for r in group if r.get('kind') == 'geometric' and 'envelope_mm' in r.get('params', {})]
        
        for c_req in clearance_reqs:
            min_clearance = c_req['params']['min_clearance_mm']
            for g_req in geom_reqs:
                envelope = g_req['params']['envelope_mm']
                if envelope and isinstance(envelope, (list, tuple)):
                    smallest_dim = min(envelope)
                    if min_clearance > smallest_dim:
                        conflicts.append({
                            'kind': 'clearance_envelope_conflict',
                            'a': c_req,
                            'b': g_req,
                            'message': f"Required clearance ({min_clearance} mm) is greater than the envelope's smallest inner dimension ({smallest_dim} mm) for target '{target}'."
                        })

    # --- Check (2): fastener thread vs hole_dia_mm ---
    def parse_nominal(thread_val):
        if isinstance(thread_val, (int, float)):
            return float(thread_val)
        if isinstance(thread_val, str):
            match = re.search(r'[Mm](\d+(?:\.\d+)?)', thread_val)
            if match:
                return float(match.group(1))
            try:
                return float(thread_val)
            except ValueError:
                pass
        return None

    # Single req containing both
    for r in reqs:
        params = r.get('params', {})
        if 'thread' in params and 'hole_dia_mm' in params:
            nominal = parse_nominal(params['thread'])
            hole_dia = params['hole_dia_mm']
            if nominal is not None and hole_dia is not None:
                if hole_dia < nominal:
                    conflicts.append({
                        'kind': 'fastener_thread_conflict',
                        'a': r,
                        'b': r,
                        'message': f"Hole diameter ({hole_dia} mm) is smaller than nominal thread diameter ({nominal} mm)."
                    })

    # Separate reqs for the same target
    for target, group in by_target.items():
        thread_reqs = [r for r in group if 'thread' in r.get('params', {})]
        hole_reqs = [r for r in group if 'hole_dia_mm' in r.get('params', {})]
        for t_req in thread_reqs:
            nominal = parse_nominal(t_req['params']['thread'])
            if nominal is None:
                continue
            for h_req in hole_reqs:
                if t_req == h_req:
                    continue
                hole_dia = h_req['params']['hole_dia_mm']
                if hole_dia is not None and hole_dia < nominal:
                    conflicts.append({
                        'kind': 'fastener_thread_conflict',
                        'a': t_req,
                        'b': h_req,
                        'message': f"Hole diameter ({hole_dia} mm) specified in one requirement is smaller than nominal thread diameter ({nominal} mm) specified in another."
                    })

    # --- Check (3): different geometric envelopes for same target ---
    for target, group in by_target.items():
        geom_reqs = [r for r in group if r.get('kind') == 'geometric' and 'envelope_mm' in r.get('params', {})]
        for i in range(len(geom_reqs)):
            for j in range(i + 1, len(geom_reqs)):
                r1 = geom_reqs[i]
                r2 = geom_reqs[j]
                env1 = r1['params']['envelope_mm']
                env2 = r2['params']['envelope_mm']
                if env1 != env2:
                    conflicts.append({
                        'kind': 'envelope_mismatch',
                        'a': r1,
                        'b': r2,
                        'message': f"Target '{target}' has conflicting geometric envelopes: {env1} vs {env2}."
                    })

    return conflicts
