use thiserror::Error;

/// Failures returned by STL admission and native Metal renderer setup.
#[derive(Debug, Error)]
pub enum ViewportError {
    #[error("the mesh display name must not be empty")]
    EmptyDisplayName,
    #[error("the mesh display name is {actual} UTF-8 bytes; the limit is {maximum} bytes")]
    DisplayNameTooLong { actual: usize, maximum: usize },
    #[error("the STL input is empty")]
    EmptyStl,
    #[error("the STL input is {actual} bytes; the limit is {maximum} bytes")]
    StlTooLarge { actual: usize, maximum: usize },
    #[error("the STL contains {actual} triangles; the limit is {maximum}")]
    TooManyTriangles { actual: usize, maximum: usize },
    #[error("the STL contains no triangles")]
    NoTriangles,
    #[error("invalid STL data: {0}")]
    InvalidStl(String),
    #[error("triangle {triangle} references missing vertex {vertex}")]
    InvalidVertexIndex { triangle: usize, vertex: usize },
    #[error("triangle {triangle}, vertex {vertex}, contains a nonfinite coordinate")]
    NonFiniteCoordinate { triangle: usize, vertex: usize },
    #[error("the STL contains no nondegenerate triangles")]
    DegenerateMesh,
    #[error("arithmetic overflow while calculating {0}")]
    ArithmeticOverflow(&'static str),
    #[error("mesh identifiers are exhausted")]
    MeshIdExhausted,
    #[error("Metal is unavailable on this Mac")]
    MetalUnavailable,
    #[error("Metal setup failed during {stage}: {message}")]
    MetalSetup {
        stage: &'static str,
        message: String,
    },
    #[error("Metal could not allocate {0}")]
    MetalAllocation(&'static str),
}
