// Lattice portable CAD viewport shader.
//
// Host layout contract (all offsets are bytes):
//   FrameUniform (group 0, binding 0, 160 bytes)
//     0   view_projection         mat4x4<f32>
//     64  inverse_view_projection mat4x4<f32>
//     128 camera_position         vec4<f32> (xyz used)
//     144 viewport                vec4<f32> (width_px, height_px, 1/width_px, 1/height_px)
//   MeshUniform (group 1, binding 0, 32 bytes)
//     0   base_color              vec4<f32> (linear RGBA)
//     16  flags                   vec4<f32> (selected, wireframe, reserved, reserved)

struct FrameUniform {
    view_projection: mat4x4<f32>,
    inverse_view_projection: mat4x4<f32>,
    camera_position: vec4<f32>,
    viewport: vec4<f32>,
};

struct MeshUniform {
    base_color: vec4<f32>,
    flags: vec4<f32>,
};

@group(0) @binding(0)
var<uniform> frame: FrameUniform;

@group(1) @binding(0)
var<uniform> mesh: MeshUniform;

struct FullscreenOutput {
    @builtin(position) clip_position: vec4<f32>,
    @location(0) ndc: vec2<f32>,
};

@vertex
fn fullscreen_vs(@builtin(vertex_index) vertex_index: u32) -> FullscreenOutput {
    var positions = array<vec2<f32>, 3>(
        vec2<f32>(-1.0, -1.0),
        vec2<f32>(3.0, -1.0),
        vec2<f32>(-1.0, 3.0),
    );

    var output: FullscreenOutput;
    output.ndc = positions[vertex_index];
    output.clip_position = vec4<f32>(output.ndc, 0.0, 1.0);
    return output;
}

fn world_from_clip(clip: vec4<f32>) -> vec3<f32> {
    let homogeneous = frame.inverse_view_projection * clip;
    let safe_w = select(-1.0e-6, 1.0e-6, homogeneous.w >= 0.0);
    let divisor = select(homogeneous.w, safe_w, abs(homogeneous.w) < 1.0e-6);
    return homogeneous.xyz / divisor;
}

fn grid_line(coordinate: vec2<f32>, spacing: f32, width_pixels: f32) -> f32 {
    let scaled = coordinate / spacing;
    let coordinate_width = max(fwidth(scaled), vec2<f32>(1.0e-5));
    let cell_distance = abs(fract(scaled - vec2<f32>(0.5)) - vec2<f32>(0.5));
    let pixel_distance = cell_distance / coordinate_width;
    let closest_line = min(pixel_distance.x, pixel_distance.y);
    return 1.0 - smoothstep(width_pixels, width_pixels + 1.0, closest_line);
}

@fragment
fn grid_fs(input: FullscreenOutput) -> @location(0) vec4<f32> {
    // WebGPU clip-space depth is [0, 1]. Reconstruct a world-space ray and
    // intersect it with the XY construction plane (Z-up world convention).
    let near_world = world_from_clip(vec4<f32>(input.ndc, 0.0, 1.0));
    let far_world = world_from_clip(vec4<f32>(input.ndc, 1.0, 1.0));
    let ray = far_world - near_world;
    let safe_ray_z = select(-1.0e-6, 1.0e-6, ray.z >= 0.0);
    let ray_z = select(ray.z, safe_ray_z, abs(ray.z) < 1.0e-6);
    let ray_distance = -near_world.z / ray_z;
    let plane_position = near_world + ray * ray_distance;

    // All derivative operations execute unconditionally. This keeps the
    // shader valid under WGSL derivative-uniformity rules at silhouettes and
    // near the grid horizon.
    let minor_grid = grid_line(plane_position.xy, 1.0, 0.55);
    let major_grid = grid_line(plane_position.xy, 10.0, 0.9);
    let x_axis_width = max(fwidth(plane_position.y), 1.0e-5);
    let y_axis_width = max(fwidth(plane_position.x), 1.0e-5);
    let x_axis = 1.0 - smoothstep(x_axis_width, x_axis_width * 2.5, abs(plane_position.y));
    let y_axis = 1.0 - smoothstep(y_axis_width, y_axis_width * 2.5, abs(plane_position.x));

    let ray_hits_plane =
        step(1.0e-5, abs(ray.z)) * step(0.0, ray_distance) * step(ray_distance, 1.0);
    let camera_distance = distance(frame.camera_position.xyz, plane_position);
    let distance_fade = 1.0 - smoothstep(80.0, 800.0, camera_distance);
    let grid_visibility = ray_hits_plane * distance_fade;

    let aspect = max(frame.viewport.x * frame.viewport.w, 1.0e-4);
    let vignette_position = vec2<f32>(input.ndc.x * aspect, input.ndc.y);
    let vignette = smoothstep(0.35, 1.65, length(vignette_position));
    let vertical_gradient = clamp(input.ndc.y * 0.5 + 0.5, 0.0, 1.0);
    var color = mix(vec3<f32>(0.035, 0.041, 0.050), vec3<f32>(0.075, 0.083, 0.095), vertical_gradient);
    color *= 1.0 - 0.18 * vignette;

    let minor_color = vec3<f32>(0.17, 0.19, 0.22);
    let major_color = vec3<f32>(0.26, 0.29, 0.33);
    color = mix(color, minor_color, minor_grid * grid_visibility * 0.42);
    color = mix(color, major_color, major_grid * grid_visibility * 0.72);
    color = mix(color, vec3<f32>(0.67, 0.20, 0.18), x_axis * grid_visibility * 0.72);
    color = mix(color, vec3<f32>(0.20, 0.55, 0.34), y_axis * grid_visibility * 0.72);
    return vec4<f32>(color, 1.0);
}

struct MeshVertexInput {
    @location(0) position: vec4<f32>,
    @location(1) normal: vec4<f32>,
};

struct MeshVertexOutput {
    @builtin(position) clip_position: vec4<f32>,
    @location(0) world_position: vec3<f32>,
    @location(1) world_normal: vec3<f32>,
    @location(2) barycentric: vec3<f32>,
};

fn barycentric_for_vertex(vertex_index: u32) -> vec3<f32> {
    switch vertex_index % 3u {
        case 0u: {
            return vec3<f32>(1.0, 0.0, 0.0);
        }
        case 1u: {
            return vec3<f32>(0.0, 1.0, 0.0);
        }
        default: {
            return vec3<f32>(0.0, 0.0, 1.0);
        }
    }
}

@vertex
fn mesh_vs(input: MeshVertexInput, @builtin(vertex_index) vertex_index: u32) -> MeshVertexOutput {
    var output: MeshVertexOutput;
    output.clip_position = frame.view_projection * input.position;
    output.world_position = input.position.xyz;
    output.world_normal = normalize(input.normal.xyz);
    output.barycentric = barycentric_for_vertex(vertex_index);
    return output;
}

@fragment
fn mesh_fs(input: MeshVertexOutput) -> @location(0) vec4<f32> {
    let normal = normalize(input.world_normal);
    let view_direction = normalize(frame.camera_position.xyz - input.world_position);
    let light_direction = normalize(vec3<f32>(0.38, -0.46, 0.80));
    let diffuse = max(dot(normal, light_direction), 0.0);
    let hemisphere = normal.z * 0.5 + 0.5;
    let rim = pow(1.0 - max(dot(normal, view_direction), 0.0), 2.5);

    let selected = clamp(mesh.flags.x, 0.0, 1.0);
    let wireframe = clamp(mesh.flags.y, 0.0, 1.0);
    let selected_fill = vec3<f32>(1.0, 0.53, 0.12);
    let base_color = mix(mesh.base_color.rgb, selected_fill, selected * 0.42);
    let illumination = 0.20 + 0.58 * diffuse + 0.18 * hemisphere;
    var color = base_color * illumination + vec3<f32>(0.13, 0.18, 0.22) * rim;

    // Compute derivatives for every fragment, before any flag-dependent
    // blending. This is the portable wireframe fallback and deliberately does
    // not depend on POLYGON_MODE_LINE or another optional device feature.
    let barycentric_width = max(fwidth(input.barycentric), vec3<f32>(1.0e-5));
    let edge_ramp = smoothstep(
        vec3<f32>(0.0),
        barycentric_width * mix(1.35, 2.35, selected),
        input.barycentric,
    );
    let edge = 1.0 - min(edge_ramp.x, min(edge_ramp.y, edge_ramp.z));
    let edge_enabled = max(wireframe, selected);
    let regular_edge_color = vec3<f32>(0.035, 0.045, 0.055);
    let selected_edge_color = vec3<f32>(1.0, 0.76, 0.20);
    let edge_color = mix(regular_edge_color, selected_edge_color, selected);
    color = mix(color, edge_color, edge * edge_enabled);

    // A real wireframe leaves triangle interiors untouched so the background and geometry behind
    // remain visible. The derivative work above is unconditional; this uniform branch only decides
    // whether to retain the already-computed edge coverage.
    if wireframe > 0.5 && edge < 0.18 {
        discard;
    }

    return vec4<f32>(color, mesh.base_color.a);
}
