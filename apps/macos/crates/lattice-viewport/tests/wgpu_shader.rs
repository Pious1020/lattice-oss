const VIEWPORT_SHADER: &str = include_str!("../src/shaders/viewport.wgsl");

#[test]
fn runtime_wgsl_parses_and_validates_with_naga_27() {
    for entry_point in ["fullscreen_vs", "grid_fs", "mesh_vs", "mesh_fs"] {
        assert!(
            VIEWPORT_SHADER.contains(&format!("fn {entry_point}(")),
            "runtime shader must retain the {entry_point} entry point"
        );
    }

    let module = naga::front::wgsl::parse_str(VIEWPORT_SHADER)
        .unwrap_or_else(|error| panic!("runtime viewport WGSL did not parse: {error}"));
    let mut validator = naga::valid::Validator::new(
        naga::valid::ValidationFlags::all(),
        naga::valid::Capabilities::default(),
    );
    validator
        .validate(&module)
        .unwrap_or_else(|error| panic!("runtime viewport WGSL did not validate: {error}"));

    let names: Vec<&str> = module
        .entry_points
        .iter()
        .map(|entry_point| entry_point.name.as_str())
        .collect();
    assert_eq!(names, ["fullscreen_vs", "grid_fs", "mesh_vs", "mesh_fs"]);
}

#[test]
fn host_uniform_layout_contract_is_documented_in_the_runtime_shader() {
    assert!(VIEWPORT_SHADER.contains("FrameUniform (group 0, binding 0, 160 bytes)"));
    assert!(VIEWPORT_SHADER.contains("MeshUniform (group 1, binding 0, 32 bytes)"));
    assert!(VIEWPORT_SHADER.contains("view_projection: mat4x4<f32>"));
    assert!(VIEWPORT_SHADER.contains("inverse_view_projection: mat4x4<f32>"));
    assert!(VIEWPORT_SHADER.contains("camera_position: vec4<f32>"));
    assert!(VIEWPORT_SHADER.contains("viewport: vec4<f32>"));
    assert!(VIEWPORT_SHADER.contains("base_color: vec4<f32>"));
    assert!(VIEWPORT_SHADER.contains("flags: vec4<f32>"));
}
