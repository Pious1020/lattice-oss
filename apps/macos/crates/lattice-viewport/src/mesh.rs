use std::io::Cursor;
use std::mem::{offset_of, size_of};

use bytemuck::{Pod, Zeroable};
use glam::{DVec3, Vec3};

use crate::ViewportError;

pub const MAX_STL_BYTES: usize = 256 * 1024 * 1024;
/// Maximum UTF-8 bytes retained for one admitted mesh display name.
pub const MAX_MESH_DISPLAY_NAME_BYTES: usize = 256;
/// Maximum bytes accepted in one ASCII STL source line.
pub const MAX_ASCII_STL_LINE_BYTES: usize = 4_096;
pub(crate) const MAX_TRIANGLES: usize = 1_000_000;
pub const MAX_PREPARED_MESH_EXPANDED_BYTES: usize =
    MAX_TRIANGLES * 3 * std::mem::size_of::<GpuVertex>();

/// Vertex layout shared with `viewport.metal`.
#[derive(Clone, Copy, Debug, Pod, Zeroable)]
#[repr(C)]
pub(crate) struct GpuVertex {
    pub(crate) position: [f32; 4],
    pub(crate) normal: [f32; 4],
}

const _: () = assert!(size_of::<GpuVertex>() == 32);
const _: () = assert!(offset_of!(GpuVertex, position) == 0);
const _: () = assert!(offset_of!(GpuVertex, normal) == 16);

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct Bounds {
    pub(crate) min: Vec3,
    pub(crate) max: Vec3,
}

impl Bounds {
    pub(crate) fn center(self) -> Vec3 {
        ((self.min.as_dvec3() + self.max.as_dvec3()) * 0.5).as_vec3()
    }

    pub(crate) fn union(self, other: Self) -> Self {
        Self {
            min: self.min.min(other.min),
            max: self.max.max(other.max),
        }
    }

    pub(crate) fn radius_from(self, center: Vec3) -> Result<f32, ViewportError> {
        let center = center.as_dvec3();
        let mut radius_squared = 0.0_f64;
        for x in [f64::from(self.min.x), f64::from(self.max.x)] {
            for y in [f64::from(self.min.y), f64::from(self.max.y)] {
                for z in [f64::from(self.min.z), f64::from(self.max.z)] {
                    radius_squared =
                        radius_squared.max(DVec3::new(x, y, z).distance_squared(center));
                }
            }
        }
        finite_f32(radius_squared.sqrt(), "mesh radius")
    }

    #[cfg(any(target_os = "macos", test))]
    pub(crate) fn ray_distance(self, origin: Vec3, direction: Vec3) -> Option<f32> {
        let mut near = 0.0_f32;
        let mut far = f32::INFINITY;
        for axis in 0..3 {
            let origin_axis = origin[axis];
            let direction_axis = direction[axis];
            let min_axis = self.min[axis];
            let max_axis = self.max[axis];
            if direction_axis.abs() <= f32::EPSILON {
                if origin_axis < min_axis || origin_axis > max_axis {
                    return None;
                }
                continue;
            }
            let inverse = direction_axis.recip();
            let mut first = (min_axis - origin_axis) * inverse;
            let mut second = (max_axis - origin_axis) * inverse;
            if first > second {
                std::mem::swap(&mut first, &mut second);
            }
            near = near.max(first);
            far = far.min(second);
            if near > far {
                return None;
            }
        }
        (far >= 0.0).then_some(near.max(0.0))
    }
}

#[derive(Debug)]
pub(crate) struct ParsedMesh {
    pub(crate) vertices: Vec<GpuVertex>,
    pub(crate) bounds: Bounds,
    pub(crate) centroid: Vec3,
    pub(crate) radius: f32,
    pub(crate) triangle_count: usize,
}

/// CPU-only STL geometry prepared for bounded main-thread Metal insertion.
///
/// Preparing a mesh performs parsing, admission checks, and deterministic
/// normal generation, but creates no AppKit or Metal object. The value is
/// therefore safe to move from a background worker to the AppKit main thread.
pub struct PreparedMesh {
    pub(crate) display_name: String,
    parsed: ParsedMesh,
}

impl std::fmt::Debug for PreparedMesh {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("PreparedMesh")
            .field("display_name_bytes", &self.display_name.len())
            .field("triangle_count", &self.parsed.triangle_count)
            .field("expanded_byte_count", &self.expanded_byte_count())
            .field("bounds", &(self.parsed.bounds.min, self.parsed.bounds.max))
            .finish()
    }
}

impl PreparedMesh {
    pub(crate) fn parsed(&self) -> &ParsedMesh {
        &self.parsed
    }

    /// The copied, bounded display label used by scene/UI truth projection.
    #[must_use]
    pub fn display_name(&self) -> &str {
        &self.display_name
    }

    /// Number of nondegenerate triangles retained after admission.
    #[must_use]
    pub fn triangle_count(&self) -> usize {
        self.parsed.triangle_count
    }

    /// Expanded vertex storage retained by this prepared CPU mesh.
    #[must_use]
    pub fn expanded_byte_count(&self) -> usize {
        self.parsed.vertices.len() * std::mem::size_of::<GpuVertex>()
    }
}

/// Decode and admit an ASCII or binary STL without touching AppKit or Metal.
pub fn prepare_stl(
    display_name: impl Into<String>,
    bytes: &[u8],
) -> Result<PreparedMesh, ViewportError> {
    let display_name = display_name.into();
    if display_name.trim().is_empty() {
        return Err(ViewportError::EmptyDisplayName);
    }
    if display_name.len() > MAX_MESH_DISPLAY_NAME_BYTES {
        return Err(ViewportError::DisplayNameTooLong {
            actual: display_name.len(),
            maximum: MAX_MESH_DISPLAY_NAME_BYTES,
        });
    }
    Ok(PreparedMesh {
        display_name,
        parsed: parse_stl(bytes)?,
    })
}

pub(crate) fn parse_stl(bytes: &[u8]) -> Result<ParsedMesh, ViewportError> {
    parse_stl_with_triangle_limit(bytes, MAX_TRIANGLES)
}

fn parse_stl_with_triangle_limit(
    bytes: &[u8],
    maximum_triangles: usize,
) -> Result<ParsedMesh, ViewportError> {
    if bytes.is_empty() || bytes.iter().all(u8::is_ascii_whitespace) {
        return Err(ViewportError::EmptyStl);
    }
    if bytes.len() > MAX_STL_BYTES {
        return Err(ViewportError::StlTooLarge {
            actual: bytes.len(),
            maximum: MAX_STL_BYTES,
        });
    }
    preflight_binary_triangle_count(bytes)?;
    let exact_binary_count = exact_binary_triangle_count(bytes)?;
    if exact_binary_count.is_none() {
        preflight_ascii_line_lengths(bytes)?;
    }

    if exact_binary_count.is_none() && bytes.starts_with(b"solid ") {
        let mut cursor = Cursor::new(bytes);
        let triangles = stl_io::create_stl_reader(&mut cursor).map_err(bounded_stl_error)?;
        return admit_triangles(triangles, maximum_triangles);
    }

    let triangle_count = match exact_binary_count {
        Some(triangle_count) => triangle_count,
        None => binary_triangle_count(bytes)?,
    };
    let required_length = triangle_count
        .checked_mul(50)
        .and_then(|body| body.checked_add(84))
        .ok_or(ViewportError::ArithmeticOverflow("binary STL length"))?;
    if required_length > bytes.len() {
        return Err(ViewportError::InvalidStl(
            "the binary STL ended before its declared triangle count".into(),
        ));
    }
    let triangles = (0..triangle_count).map(|index| {
        let offset = 84 + index * 50;
        Ok(binary_triangle(&bytes[offset..offset + 50]))
    });
    admit_triangles(triangles, maximum_triangles)
}

fn admit_triangles(
    triangles: impl IntoIterator<Item = std::io::Result<stl_io::Triangle>>,
    maximum_triangles: usize,
) -> Result<ParsedMesh, ViewportError> {
    let mut vertices = Vec::new();
    let mut minimum = DVec3::splat(f64::INFINITY);
    let mut maximum = DVec3::splat(f64::NEG_INFINITY);
    let mut centroid_sum = DVec3::ZERO;
    let mut source_triangle_count = 0_usize;

    for triangle in triangles {
        let triangle = triangle.map_err(bounded_stl_error)?;
        let triangle_index = source_triangle_count;
        source_triangle_count = source_triangle_count
            .checked_add(1)
            .ok_or(ViewportError::ArithmeticOverflow("STL triangle count"))?;
        if source_triangle_count > maximum_triangles {
            return Err(ViewportError::TooManyTriangles {
                actual: source_triangle_count,
                maximum: maximum_triangles,
            });
        }
        let mut points = [DVec3::ZERO; 3];
        for (vertex_index, raw) in triangle.vertices.iter().enumerate() {
            if raw.0.iter().any(|value| !value.is_finite()) {
                return Err(ViewportError::NonFiniteCoordinate {
                    triangle: triangle_index,
                    vertex: vertex_index,
                });
            }
            points[vertex_index] =
                DVec3::new(f64::from(raw[0]), f64::from(raw[1]), f64::from(raw[2]));
        }

        let first_edge = points[1] - points[0];
        let second_edge = points[2] - points[0];
        let geometric_normal = first_edge.cross(second_edge);
        let normal_length_squared = geometric_normal.length_squared();
        let edge_scale = first_edge.length_squared() * second_edge.length_squared();
        if !normal_length_squared.is_finite() || !edge_scale.is_finite() {
            return Err(ViewportError::ArithmeticOverflow("face normal"));
        }
        if edge_scale == 0.0 || normal_length_squared <= edge_scale * 1.0e-24 {
            continue;
        }

        let normal = valid_file_normal(triangle.normal.0, geometric_normal)
            .unwrap_or_else(|| geometric_normal.normalize().as_vec3());
        for point in points {
            minimum = minimum.min(point);
            maximum = maximum.max(point);
            centroid_sum += point;
            vertices.push(GpuVertex {
                position: [point.x as f32, point.y as f32, point.z as f32, 1.0],
                normal: [normal.x, normal.y, normal.z, 0.0],
            });
        }
    }

    if source_triangle_count == 0 {
        return Err(ViewportError::NoTriangles);
    }
    if vertices.is_empty() {
        return Err(ViewportError::DegenerateMesh);
    }

    let vertex_count_u32 = u32::try_from(vertices.len())
        .map_err(|_| ViewportError::ArithmeticOverflow("centroid divisor"))?;
    let centroid = centroid_sum / f64::from(vertex_count_u32);
    let centroid = checked_vec3(centroid, "mesh centroid")?;
    let bounds = Bounds {
        min: checked_vec3(minimum, "minimum bounds")?,
        max: checked_vec3(maximum, "maximum bounds")?,
    };
    let mut radius_squared = 0.0_f64;
    for vertex in &vertices {
        let position = DVec3::new(
            f64::from(vertex.position[0]),
            f64::from(vertex.position[1]),
            f64::from(vertex.position[2]),
        );
        radius_squared = radius_squared.max(position.distance_squared(centroid.as_dvec3()));
    }
    let radius = finite_f32(radius_squared.sqrt(), "mesh radius")?;
    let triangle_count = vertices.len() / 3;

    Ok(ParsedMesh {
        vertices,
        bounds,
        centroid,
        radius,
        triangle_count,
    })
}

fn binary_triangle_count(bytes: &[u8]) -> Result<usize, ViewportError> {
    if bytes.len() < 84 {
        return Err(ViewportError::InvalidStl(
            "the STL has neither a valid ASCII header nor a complete binary header".into(),
        ));
    }
    Ok(u32::from_le_bytes(
        bytes[80..84]
            .try_into()
            .map_err(|_| ViewportError::InvalidStl("missing binary triangle count".into()))?,
    ) as usize)
}

fn exact_binary_triangle_count(bytes: &[u8]) -> Result<Option<usize>, ViewportError> {
    if bytes.len() < 84 {
        return Ok(None);
    }
    let triangle_count = binary_triangle_count(bytes)?;
    let expected_length = triangle_count
        .checked_mul(50)
        .and_then(|body| body.checked_add(84))
        .ok_or(ViewportError::ArithmeticOverflow("binary STL length"))?;
    Ok((expected_length == bytes.len()).then_some(triangle_count))
}

fn binary_triangle(bytes: &[u8]) -> stl_io::Triangle {
    let scalar = |offset: usize| {
        f32::from_le_bytes([
            bytes[offset],
            bytes[offset + 1],
            bytes[offset + 2],
            bytes[offset + 3],
        ])
    };
    stl_io::Triangle {
        normal: stl_io::Normal::new([scalar(0), scalar(4), scalar(8)]),
        vertices: [
            stl_io::Vertex::new([scalar(12), scalar(16), scalar(20)]),
            stl_io::Vertex::new([scalar(24), scalar(28), scalar(32)]),
            stl_io::Vertex::new([scalar(36), scalar(40), scalar(44)]),
        ],
    }
}

fn preflight_ascii_line_lengths(bytes: &[u8]) -> Result<(), ViewportError> {
    if !bytes.starts_with(b"solid ") {
        return Ok(());
    }
    let mut line_bytes = 0_usize;
    for byte in bytes {
        if *byte == b'\n' {
            line_bytes = 0;
        } else {
            line_bytes = line_bytes.saturating_add(1);
            if line_bytes > MAX_ASCII_STL_LINE_BYTES {
                return Err(ViewportError::InvalidStl(
                    "an ASCII STL source line exceeds the admission limit".into(),
                ));
            }
        }
    }
    Ok(())
}

fn bounded_stl_error(error: std::io::Error) -> ViewportError {
    let category = match error.kind() {
        std::io::ErrorKind::UnexpectedEof => "the STL ended before a complete triangle",
        std::io::ErrorKind::InvalidData => "the STL syntax or numeric data is invalid",
        _ => "the STL parser rejected the input",
    };
    ViewportError::InvalidStl(category.into())
}

#[cfg(any(target_os = "macos", test))]
pub(crate) fn combined_bounds<'a>(bounds: impl IntoIterator<Item = &'a Bounds>) -> Option<Bounds> {
    bounds.into_iter().copied().reduce(Bounds::union)
}

fn preflight_binary_triangle_count(bytes: &[u8]) -> Result<(), ViewportError> {
    if bytes.len() < 84 {
        return Ok(());
    }
    let count = u32::from_le_bytes(
        bytes[80..84]
            .try_into()
            .map_err(|_| ViewportError::InvalidStl("missing binary triangle count".into()))?,
    ) as usize;
    let expected_length = count
        .checked_mul(50)
        .and_then(|body| body.checked_add(84))
        .ok_or(ViewportError::ArithmeticOverflow("binary STL length"))?;
    let begins_as_ascii = bytes
        .iter()
        .copied()
        .skip_while(u8::is_ascii_whitespace)
        .take(5)
        .eq(b"solid".iter().copied());
    if (expected_length == bytes.len() || !begins_as_ascii) && count > MAX_TRIANGLES {
        return Err(ViewportError::TooManyTriangles {
            actual: count,
            maximum: MAX_TRIANGLES,
        });
    }
    Ok(())
}

fn valid_file_normal(raw: [f32; 3], geometric_normal: DVec3) -> Option<Vec3> {
    if raw.iter().any(|value| !value.is_finite()) {
        return None;
    }
    let normal = Vec3::from_array(raw);
    let length_squared = normal.length_squared();
    if !length_squared.is_finite() || length_squared <= 1.0e-20 {
        return None;
    }
    let normal = normal.normalize();
    let geometric_normal = geometric_normal.normalize().as_vec3();
    (normal.dot(geometric_normal).abs() >= 0.5).then_some(normal)
}

fn checked_vec3(value: DVec3, metric: &'static str) -> Result<Vec3, ViewportError> {
    Ok(Vec3::new(
        finite_f32(value.x, metric)?,
        finite_f32(value.y, metric)?,
        finite_f32(value.z, metric)?,
    ))
}

fn finite_f32(value: f64, metric: &'static str) -> Result<f32, ViewportError> {
    if !value.is_finite() || value.abs() > f64::from(f32::MAX) {
        return Err(ViewportError::ArithmeticOverflow(metric));
    }
    Ok(value as f32)
}

#[cfg(test)]
mod tests {
    use super::*;

    const ASCII_TRIANGLE: &[u8] = br#"solid triangle
facet normal 0 0 1
  outer loop
    vertex 0 0 0
    vertex 2 0 0
    vertex 0 2 0
  endloop
endfacet
endsolid triangle
"#;

    #[test]
    fn parses_ascii_and_metrics() {
        let mesh = parse_stl(ASCII_TRIANGLE).expect("ASCII STL should parse");
        assert_eq!(mesh.triangle_count, 1);
        assert_eq!(mesh.vertices.len(), 3);
        assert_eq!(mesh.bounds.min, Vec3::ZERO);
        assert_eq!(mesh.bounds.max, Vec3::new(2.0, 2.0, 0.0));
        assert!(
            mesh.centroid
                .abs_diff_eq(Vec3::new(2.0 / 3.0, 2.0 / 3.0, 0.0), 1.0e-6)
        );
        assert!((mesh.radius - 1.490_712).abs() < 1.0e-5);
        assert_eq!(mesh.vertices[0].normal, [0.0, 0.0, 1.0, 0.0]);
    }

    #[test]
    fn prepared_mesh_is_cpu_only_send_data() {
        fn assert_send<T: Send>() {}
        assert_send::<PreparedMesh>();

        let prepared = std::thread::spawn(|| prepare_stl("triangle.stl", ASCII_TRIANGLE))
            .join()
            .expect("preparation thread")
            .expect("prepared mesh");
        assert_eq!(prepared.display_name(), "triangle.stl");
        assert_eq!(prepared.triangle_count(), 1);
        assert!(matches!(
            prepare_stl("  ", ASCII_TRIANGLE),
            Err(ViewportError::EmptyDisplayName)
        ));
    }

    #[test]
    fn display_name_retention_is_bounded_in_utf8_bytes() {
        let accepted = "x".repeat(MAX_MESH_DISPLAY_NAME_BYTES);
        assert!(prepare_stl(accepted, ASCII_TRIANGLE).is_ok());

        let rejected = "é".repeat(MAX_MESH_DISPLAY_NAME_BYTES / 2 + 1);
        assert_eq!(rejected.len(), MAX_MESH_DISPLAY_NAME_BYTES + 2);
        assert!(matches!(
            prepare_stl(rejected, ASCII_TRIANGLE),
            Err(ViewportError::DisplayNameTooLong {
                actual,
                maximum: MAX_MESH_DISPLAY_NAME_BYTES,
            }) if actual == MAX_MESH_DISPLAY_NAME_BYTES + 2
        ));
    }

    #[test]
    fn streaming_ascii_admission_stops_at_the_triangle_limit() {
        const FACET: &str = "facet normal 0 0 1\n  outer loop\n    vertex 0 0 0\n    vertex 1 0 0\n    vertex 0 1 0\n  endloop\nendfacet\n";
        let source = format!("solid bounded\n{FACET}{FACET}{FACET}endsolid bounded\n");
        assert!(matches!(
            parse_stl_with_triangle_limit(source.as_bytes(), 2),
            Err(ViewportError::TooManyTriangles {
                actual: 3,
                maximum: 2,
            })
        ));
    }

    #[test]
    fn oversized_ascii_lines_are_rejected_with_a_bounded_message() {
        let source = format!(
            "solid bounded\n{}\nendsolid bounded\n",
            "private-token".repeat(MAX_ASCII_STL_LINE_BYTES / 4)
        );
        let error = parse_stl(source.as_bytes()).expect_err("oversized line must be rejected");
        let shown = error.to_string();
        assert!(matches!(error, ViewportError::InvalidStl(_)));
        assert!(shown.len() < 128);
        assert!(!shown.contains("private-tokenprivate-token"));
    }

    #[test]
    fn parses_binary_and_calculates_invalid_normal() {
        let mesh = parse_stl(&binary_triangle([1.0, 0.0, 0.0])).expect("binary STL should parse");
        assert_eq!(mesh.triangle_count, 1);
        assert_eq!(mesh.vertices[0].normal, [0.0, 0.0, 1.0, 0.0]);
    }

    #[test]
    fn exact_length_binary_stl_wins_over_an_ascii_looking_header() {
        let mut source = binary_triangle([0.0, 0.0, 1.0]);
        source[..6].copy_from_slice(b"solid ");

        let mesh = parse_stl(&source).expect("exact-length binary STL should parse");
        assert_eq!(mesh.triangle_count, 1);
    }

    #[test]
    fn rejects_empty_invalid_nonfinite_and_degenerate_inputs() {
        assert!(matches!(parse_stl(b" \n\t"), Err(ViewportError::EmptyStl)));
        assert!(matches!(
            parse_stl(b"this is not an STL"),
            Err(ViewportError::InvalidStl(_))
        ));

        let mut nonfinite = binary_triangle([0.0, 0.0, 1.0]);
        nonfinite[96..100].copy_from_slice(&f32::NAN.to_le_bytes());
        assert!(matches!(
            parse_stl(&nonfinite),
            Err(ViewportError::NonFiniteCoordinate { .. })
        ));

        let degenerate = b"solid line\nfacet normal 0 0 0\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 2 0 0\nendloop\nendfacet\nendsolid line";
        assert!(matches!(
            parse_stl(degenerate),
            Err(ViewportError::DegenerateMesh)
        ));
    }

    #[test]
    fn rejects_unreasonable_binary_count_before_parsing() {
        let mut bytes = vec![0_u8; 84];
        bytes[80..84].copy_from_slice(&((MAX_TRIANGLES as u32) + 1).to_le_bytes());
        assert!(matches!(
            parse_stl(&bytes),
            Err(ViewportError::TooManyTriangles { .. })
        ));
    }

    #[test]
    fn rejects_metric_overflow() {
        let maximum = f32::MAX;
        let bytes = binary_triangle_with_vertices(
            [0.0, 0.0, 0.0],
            [
                [-maximum, 0.0, 0.0],
                [maximum, 0.0, 0.0],
                [0.0, maximum, 0.0],
            ],
        );
        assert!(matches!(
            parse_stl(&bytes),
            Err(ViewportError::ArithmeticOverflow(_))
        ));
    }

    #[test]
    fn combines_bounds_and_intersects_rays() {
        let first = Bounds {
            min: Vec3::new(-1.0, -2.0, 0.0),
            max: Vec3::new(1.0, 2.0, 3.0),
        };
        let second = Bounds {
            min: Vec3::new(10.0, -1.0, -4.0),
            max: Vec3::new(12.0, 1.0, 2.0),
        };
        assert_eq!(
            combined_bounds([&first, &second]),
            Some(Bounds {
                min: Vec3::new(-1.0, -2.0, -4.0),
                max: Vec3::new(12.0, 2.0, 3.0),
            })
        );
        assert_eq!(
            first.ray_distance(Vec3::new(0.0, -5.0, 1.0), Vec3::Y),
            Some(3.0)
        );
        assert_eq!(first.ray_distance(Vec3::new(5.0, -5.0, 1.0), Vec3::Y), None);
    }

    #[test]
    fn shader_layout_is_locked() {
        assert_eq!(size_of::<GpuVertex>(), 32);
        assert_eq!(offset_of!(GpuVertex, normal), 16);
    }

    fn binary_triangle(normal: [f32; 3]) -> Vec<u8> {
        binary_triangle_with_vertices(normal, [[0.0, 0.0, 0.0], [2.0, 0.0, 0.0], [0.0, 2.0, 0.0]])
    }

    fn binary_triangle_with_vertices(normal: [f32; 3], vertices: [[f32; 3]; 3]) -> Vec<u8> {
        let mut bytes = vec![0_u8; 80];
        bytes.extend_from_slice(&1_u32.to_le_bytes());
        for value in normal.into_iter().chain(vertices.into_iter().flatten()) {
            bytes.extend_from_slice(&value.to_le_bytes());
        }
        bytes.extend_from_slice(&0_u16.to_le_bytes());
        bytes
    }
}
