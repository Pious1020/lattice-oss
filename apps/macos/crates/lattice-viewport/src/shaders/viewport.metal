#include <metal_stdlib>
using namespace metal;

struct Vertex {
    float4 position;
    float4 normal;
};

struct DrawUniforms {
    float4x4 view_projection;
    float4 color;
    float4 camera_position_and_kind;
};

static_assert(sizeof(Vertex) == 32, "Rust and Metal Vertex layouts must match");
static_assert(sizeof(DrawUniforms) == 96, "Rust and Metal uniform layouts must match");

struct VertexOut {
    float4 position [[position]];
    float3 world_position;
    float3 normal;
};

vertex VertexOut viewport_vertex(
    const device Vertex *vertices [[buffer(0)]],
    constant DrawUniforms &uniforms [[buffer(1)]],
    uint vertex_id [[vertex_id]])
{
    Vertex vertex_value = vertices[vertex_id];
    VertexOut output;
    output.position = uniforms.view_projection * vertex_value.position;
    output.world_position = vertex_value.position.xyz;
    output.normal = vertex_value.normal.xyz;
    return output;
}

fragment float4 viewport_fragment(
    VertexOut input [[stage_in]],
    constant DrawUniforms &uniforms [[buffer(1)]])
{
    if (uniforms.camera_position_and_kind.w > 0.5) {
        return uniforms.color;
    }

    float3 normal = normalize(input.normal);
    float3 key_direction = normalize(float3(-0.45, -0.55, 0.70));
    float3 fill_direction = normalize(float3(0.70, 0.20, 0.35));
    float3 view_direction = normalize(uniforms.camera_position_and_kind.xyz - input.world_position);
    float key = max(dot(normal, key_direction), 0.0);
    float fill = max(dot(normal, fill_direction), 0.0);
    float rim = pow(1.0 - max(dot(normal, view_direction), 0.0), 2.0);
    float lighting = 0.30 + 0.50 * key + 0.13 * fill + 0.12 * rim;
    return float4(uniforms.color.rgb * lighting, uniforms.color.a);
}
