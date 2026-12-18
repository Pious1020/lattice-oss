"""Requirements connection graph generator."""

from typing import Any


def build_graph_from_requirements(
    requirements: list[dict[str, Any]], components: list[dict[str, Any]]
) -> dict[str, Any]:
    """Build an assembly connection graph mapping requirements and components.

    Parameters
    ----------
    requirements : list[dict]
        Flat list of requirement dicts, each having at least 'id', 'kind', and optional 'params'.
    components : list[dict]
        Flat list of component dicts, each having at least 'id', and optional 'interfaces' or 'params'.

    Returns
    -------
    dict
        Assembly connection graph dictionary containing:
        - 'requirements': dict mapping requirement ID to the raw requirement dict.
        - 'components': dict mapping component ID to the raw component dict.
        - 'connections': list of connection dicts, each showing which components are connected
                         and the requirement ID that defines the connection.
        - 'adjacency_list': dict mapping each component ID to a list of connected component IDs.
    """
    req_map = {r["id"]: r for r in requirements if "id" in r}
    comp_map = {c["id"]: c for c in components if "id" in c}

    connections = []
    adjacency: dict[str, list[str]] = {cid: [] for cid in comp_map}

    def add_connection(cid1: str, cid2: str, req_id: str, params: dict[str, Any]) -> None:
        if cid1 not in comp_map or cid2 not in comp_map:
            return
        # Avoid duplicate connections for the same requirement
        for conn in connections:
            if conn["requirement_id"] == req_id and set(conn["components"]) == {cid1, cid2}:
                return
        
        connections.append({
            "requirement_id": req_id,
            "components": [cid1, cid2],
            "params": params,
        })
        if cid2 not in adjacency[cid1]:
            adjacency[cid1].append(cid2)
        if cid1 not in adjacency[cid2]:
            adjacency[cid2].append(cid1)

    for req in requirements:
        req_id = req.get("id")
        if not req_id:
            continue
        params = req.get("params", {})
        
        # 1. Explicit connection by list of component IDs in params
        for key in ["components", "joins", "connected_to", "targets"]:
            if key in params and isinstance(params[key], list) and len(params[key]) >= 2:
                cids = params[key]
                for i in range(len(cids)):
                    for j in range(i + 1, len(cids)):
                        add_connection(cids[i], cids[j], req_id, params)

        # 2. Connection based on matching pitch or thread or other interface spec in params
        pitch = params.get("pitch_mm")
        thread = params.get("thread")
        
        matching_components = []
        for comp in components:
            comp_id = comp.get("id")
            if not comp_id:
                continue
            
            # Check if component interfaces match requirement parameters
            interfaces = comp.get("interfaces", [])
            for ifc in interfaces:
                if isinstance(ifc, dict):
                    ifc_spec = ifc.get("spec", {})
                    if pitch is not None and ifc_spec.get("pitch_mm") == pitch:
                        if comp_id not in matching_components:
                            matching_components.append(comp_id)
                        break
                    if thread is not None and ifc_spec.get("thread") == thread:
                        if comp_id not in matching_components:
                            matching_components.append(comp_id)
                        break
                elif isinstance(ifc, str):
                    pass
            
            # Direct check on component parameters/metadata if no interfaces
            comp_params = comp.get("params", {})
            if pitch is not None and comp_params.get("pitch_mm") == pitch:
                if comp_id not in matching_components:
                    matching_components.append(comp_id)
            elif thread is not None and comp_params.get("thread") == thread:
                if comp_id not in matching_components:
                    matching_components.append(comp_id)
                
        if len(matching_components) >= 2:
            for i in range(len(matching_components)):
                for j in range(i + 1, len(matching_components)):
                    add_connection(matching_components[i], matching_components[j], req_id, params)

    return {
        "requirements": req_map,
        "components": comp_map,
        "connections": connections,
        "adjacency_list": adjacency,
    }
