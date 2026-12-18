from assembly_graph.requirements_graph import build_graph_from_requirements


def test_explicit_connections():
    requirements = [
        {
            "id": "req-1",
            "kind": "interface",
            "text": "Connect component A and B",
            "params": {"components": ["cmp-a", "cmp-b"]},
        }
    ]
    components = [
        {"id": "cmp-a", "name": "Component A"},
        {"id": "cmp-b", "name": "Component B"},
    ]

    graph = build_graph_from_requirements(requirements, components)

    assert "req-1" in graph["requirements"]
    assert "cmp-a" in graph["components"]
    assert "cmp-b" in graph["components"]
    assert len(graph["connections"]) == 1
    
    conn = graph["connections"][0]
    assert conn["requirement_id"] == "req-1"
    assert set(conn["components"]) == {"cmp-a", "cmp-b"}
    
    assert "cmp-b" in graph["adjacency_list"]["cmp-a"]
    assert "cmp-a" in graph["adjacency_list"]["cmp-b"]


def test_implicit_parameter_connections():
    requirements = [
        {
            "id": "req-nema-pattern",
            "kind": "interface",
            "text": "Adapter must carry the NEMA17 31mm bolt pattern",
            "params": {"pitch_mm": 31.0},
        }
    ]
    components = [
        {
            "id": "cmp-nema17",
            "name": "NEMA17 motor",
            "interfaces": [
                {
                    "id": "ifc-nema17-holes",
                    "spec": {"pitch_mm": 31.0},
                }
            ],
        },
        {
            "id": "cmp-adapter",
            "name": "Adapter plate",
            "interfaces": [
                {
                    "id": "ifc-adapter-holes",
                    "spec": {"pitch_mm": 31.0},
                }
            ],
        },
    ]

    graph = build_graph_from_requirements(requirements, components)

    assert len(graph["connections"]) == 1
    conn = graph["connections"][0]
    assert conn["requirement_id"] == "req-nema-pattern"
    assert set(conn["components"]) == {"cmp-nema17", "cmp-adapter"}
    
    assert "cmp-adapter" in graph["adjacency_list"]["cmp-nema17"]
    assert "cmp-nema17" in graph["adjacency_list"]["cmp-adapter"]


def test_no_connections():
    requirements = [
        {
            "id": "req-1",
            "kind": "aesthetic",
            "text": "Must be black",
            "params": {},
        }
    ]
    components = [
        {"id": "cmp-a", "name": "Component A"},
        {"id": "cmp-b", "name": "Component B"},
    ]

    graph = build_graph_from_requirements(requirements, components)
    assert len(graph["connections"]) == 0
    assert len(graph["adjacency_list"]["cmp-a"]) == 0
    assert len(graph["adjacency_list"]["cmp-b"]) == 0
