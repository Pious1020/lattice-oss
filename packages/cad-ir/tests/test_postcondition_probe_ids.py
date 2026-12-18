from cad_ir import probes_from_postconditions


def test_probe_ids_are_stable_and_non_colliding_across_bore_and_material_checks():
    postconds = [
        {
            "kind": "bore_clear",
            "feature": "feat-a",
            "interface": "ifc-a",
            "origin": [0.0, 0.0, 0.0],
            "axis": [0, 0, 1],
            "dia_mm": 4.0,
        },
        {
            "kind": "material_present",
            "feature": "feat-a",
            "interface": "ifc-a",
            "origin": [1.0, 0.0, 0.0],
        },
        {
            "kind": "bore_clear",
            "feature": "feat-b",
            "interface": "ifc-b",
            "origin": [2.0, 0.0, 0.0],
            "axis": [0, 0, 1],
            "dia_mm": 2.0,
        },
        {
            "kind": "material_present",
            "feature": "feat-b",
            "interface": "ifc-b",
            "origin": [3.0, 0.0, 0.0],
        },
    ]

    first = probes_from_postconditions(postconds)
    second = probes_from_postconditions(postconds)

    ids = [probe["id"] for probe in first]
    # bore_clear probes use the shared per-interface counter (ifc-<n>); material_present
    # probes are keyed by feature id so they stay out of the interface-prefix match used
    # by chk-interfaces-realized (see probes_from_postconditions).
    assert ids == ["ifc-a-0", "feat-a", "ifc-b-0", "feat-b"]
    assert ids == [probe["id"] for probe in second]
    assert len(ids) == len(set(ids))
