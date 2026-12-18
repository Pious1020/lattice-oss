use std::collections::BTreeMap;
use std::mem::size_of;

use bytemuck::{Pod, Zeroable};
use glam::{Mat4, Vec3};
use thiserror::Error;
use wgpu::util::DeviceExt as _;

use crate::mesh::GpuVertex;
use crate::{
    AdapterDiagnostics, DeviceHealth, DeviceHealthStatus, MeshId, PhysicalViewport, PreparedMesh,
    RenderTargetSpec, SceneError, ViewportSizeError,
};

const VIEWPORT_SHADER: &str = include_str!("shaders/viewport.wgsl");
const BACKGROUND_CLEAR: wgpu::Color = wgpu::Color {
    r: 0.035,
    g: 0.041,
    b: 0.050,
    a: 1.0,
};

#[derive(Clone, Copy, Debug)]
pub(crate) struct RenderCamera {
    pub view_projection: Mat4,
    pub eye_position: Vec3,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(crate) struct RenderMeshState {
    pub color: [f32; 4],
    pub selected: bool,
    pub wireframe: bool,
    pub visible: bool,
}

pub(crate) struct RenderMeshUpload<'a> {
    pub id: MeshId,
    pub mesh: &'a PreparedMesh,
    pub state: RenderMeshState,
}

pub(crate) struct StagedGpuScene {
    meshes: BTreeMap<MeshId, GpuMesh>,
}

/// Surface-free wgpu renderer used by the portable controller and egui adapter.
///
/// This type records commands into caller-owned targets. It never constructs a surface, submits a
/// command buffer, presents a frame, or installs device-global callbacks.
pub(crate) struct WgpuRenderer {
    target: RenderTargetSpec,
    diagnostics: AdapterDiagnostics,
    health: DeviceHealth,
    frame_uniform: wgpu::Buffer,
    frame_bind_group: wgpu::BindGroup,
    mesh_bind_group_layout: wgpu::BindGroupLayout,
    background_pipeline: wgpu::RenderPipeline,
    mesh_pipeline: wgpu::RenderPipeline,
    meshes: BTreeMap<MeshId, GpuMesh>,
    prepared_extent: Option<PhysicalViewport>,
    maximum_texture_dimension: u32,
}

impl WgpuRenderer {
    pub(crate) fn new(
        adapter: &wgpu::Adapter,
        device: &wgpu::Device,
        target: RenderTargetSpec,
        health: DeviceHealth,
    ) -> Result<Self, WgpuViewportError> {
        validate_target(adapter, device, target)?;
        ensure_health_status(&health, "viewport pipeline creation")?;

        // Error scopes are a single global LIFO stack shared by every clone of a wgpu Device.
        // Using private scopes here could therefore pop or capture a concurrent host scope. The
        // descriptors below are fully prevalidated, and the host-owned uncaptured-error callback
        // feeds DeviceHealth instead. Health is checked again after synchronous creation.
        let resources = {
            let shader = device.create_shader_module(wgpu::ShaderModuleDescriptor {
                label: Some("lattice viewport WGSL"),
                source: wgpu::ShaderSource::Wgsl(VIEWPORT_SHADER.into()),
            });
            let frame_bind_group_layout =
                device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                    label: Some("lattice viewport frame bind group layout"),
                    entries: &[wgpu::BindGroupLayoutEntry {
                        binding: 0,
                        visibility: wgpu::ShaderStages::VERTEX_FRAGMENT,
                        ty: wgpu::BindingType::Buffer {
                            ty: wgpu::BufferBindingType::Uniform,
                            has_dynamic_offset: false,
                            min_binding_size: wgpu::BufferSize::new(
                                size_of::<FrameUniform>() as u64
                            ),
                        },
                        count: None,
                    }],
                });
            let mesh_bind_group_layout =
                device.create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                    label: Some("lattice viewport mesh bind group layout"),
                    entries: &[wgpu::BindGroupLayoutEntry {
                        binding: 0,
                        visibility: wgpu::ShaderStages::FRAGMENT,
                        ty: wgpu::BindingType::Buffer {
                            ty: wgpu::BufferBindingType::Uniform,
                            has_dynamic_offset: false,
                            min_binding_size: wgpu::BufferSize::new(size_of::<MeshUniform>() as u64),
                        },
                        count: None,
                    }],
                });
            let frame_uniform = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("lattice viewport frame uniform"),
                contents: bytemuck::bytes_of(&FrameUniform::default()),
                usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
            });
            let frame_bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("lattice viewport frame bind group"),
                layout: &frame_bind_group_layout,
                entries: &[wgpu::BindGroupEntry {
                    binding: 0,
                    resource: frame_uniform.as_entire_binding(),
                }],
            });
            let pipeline_layout = device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
                label: Some("lattice viewport pipeline layout"),
                bind_group_layouts: &[&frame_bind_group_layout, &mesh_bind_group_layout],
                push_constant_ranges: &[],
            });
            let background_layout =
                device.create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
                    label: Some("lattice viewport background pipeline layout"),
                    bind_group_layouts: &[&frame_bind_group_layout],
                    push_constant_ranges: &[],
                });
            let background_pipeline =
                device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                    label: Some("lattice viewport background pipeline"),
                    layout: Some(&background_layout),
                    vertex: wgpu::VertexState {
                        module: &shader,
                        entry_point: Some("fullscreen_vs"),
                        compilation_options: wgpu::PipelineCompilationOptions::default(),
                        buffers: &[],
                    },
                    primitive: wgpu::PrimitiveState {
                        topology: wgpu::PrimitiveTopology::TriangleList,
                        strip_index_format: None,
                        front_face: wgpu::FrontFace::Ccw,
                        cull_mode: None,
                        unclipped_depth: false,
                        polygon_mode: wgpu::PolygonMode::Fill,
                        conservative: false,
                    },
                    depth_stencil: Some(wgpu::DepthStencilState {
                        format: target.depth_format,
                        depth_write_enabled: false,
                        depth_compare: wgpu::CompareFunction::Always,
                        stencil: wgpu::StencilState::default(),
                        bias: wgpu::DepthBiasState::default(),
                    }),
                    multisample: wgpu::MultisampleState {
                        count: target.sample_count,
                        mask: !0,
                        alpha_to_coverage_enabled: false,
                    },
                    fragment: Some(wgpu::FragmentState {
                        module: &shader,
                        entry_point: Some("grid_fs"),
                        compilation_options: wgpu::PipelineCompilationOptions::default(),
                        targets: &[Some(wgpu::ColorTargetState {
                            format: target.color_format,
                            blend: None,
                            write_mask: wgpu::ColorWrites::ALL,
                        })],
                    }),
                    multiview: None,
                    cache: None,
                });
            let mesh_pipeline = device.create_render_pipeline(&wgpu::RenderPipelineDescriptor {
                label: Some("lattice viewport mesh pipeline"),
                layout: Some(&pipeline_layout),
                vertex: wgpu::VertexState {
                    module: &shader,
                    entry_point: Some("mesh_vs"),
                    compilation_options: wgpu::PipelineCompilationOptions::default(),
                    buffers: &[wgpu::VertexBufferLayout {
                        array_stride: size_of::<GpuVertex>() as u64,
                        step_mode: wgpu::VertexStepMode::Vertex,
                        attributes: &[
                            wgpu::VertexAttribute {
                                format: wgpu::VertexFormat::Float32x4,
                                offset: 0,
                                shader_location: 0,
                            },
                            wgpu::VertexAttribute {
                                format: wgpu::VertexFormat::Float32x4,
                                offset: 16,
                                shader_location: 1,
                            },
                        ],
                    }],
                },
                primitive: wgpu::PrimitiveState {
                    topology: wgpu::PrimitiveTopology::TriangleList,
                    strip_index_format: None,
                    front_face: wgpu::FrontFace::Ccw,
                    // STL winding is not a reliable product invariant. Render both sides and use
                    // admitted normals for lighting rather than dropping valid faces.
                    cull_mode: None,
                    unclipped_depth: false,
                    polygon_mode: wgpu::PolygonMode::Fill,
                    conservative: false,
                },
                depth_stencil: Some(wgpu::DepthStencilState {
                    format: target.depth_format,
                    depth_write_enabled: true,
                    depth_compare: wgpu::CompareFunction::LessEqual,
                    stencil: wgpu::StencilState::default(),
                    bias: wgpu::DepthBiasState::default(),
                }),
                multisample: wgpu::MultisampleState {
                    count: target.sample_count,
                    mask: !0,
                    alpha_to_coverage_enabled: false,
                },
                fragment: Some(wgpu::FragmentState {
                    module: &shader,
                    entry_point: Some("mesh_fs"),
                    compilation_options: wgpu::PipelineCompilationOptions::default(),
                    targets: &[Some(wgpu::ColorTargetState {
                        format: target.color_format,
                        blend: None,
                        write_mask: wgpu::ColorWrites::ALL,
                    })],
                }),
                multiview: None,
                cache: None,
            });
            PipelineResources {
                frame_uniform,
                frame_bind_group,
                mesh_bind_group_layout,
                background_pipeline,
                mesh_pipeline,
            }
        };
        poll_and_check_health(device, &health, "viewport pipeline creation")?;

        Ok(Self {
            target,
            diagnostics: AdapterDiagnostics::from_info(&adapter.get_info()),
            health,
            frame_uniform: resources.frame_uniform,
            frame_bind_group: resources.frame_bind_group,
            mesh_bind_group_layout: resources.mesh_bind_group_layout,
            background_pipeline: resources.background_pipeline,
            mesh_pipeline: resources.mesh_pipeline,
            meshes: BTreeMap::new(),
            prepared_extent: None,
            maximum_texture_dimension: device.limits().max_texture_dimension_2d,
        })
    }

    pub(crate) fn diagnostics(&self) -> &AdapterDiagnostics {
        &self.diagnostics
    }

    pub(crate) fn target_spec(&self) -> RenderTargetSpec {
        self.target
    }

    pub(crate) fn stage_scene<'a>(
        &self,
        device: &wgpu::Device,
        uploads: impl IntoIterator<Item = RenderMeshUpload<'a>>,
    ) -> Result<StagedGpuScene, WgpuViewportError> {
        self.ensure_healthy("mesh resource staging")?;
        let maximum = device.limits().max_buffer_size;
        let uploads = uploads.into_iter().collect::<Vec<_>>();
        for upload in &uploads {
            let bytes = u64::try_from(upload.mesh.expanded_byte_count())
                .map_err(|_| WgpuViewportError::ArithmeticOverflow("expanded mesh byte count"))?;
            if bytes == 0 || bytes > maximum {
                return Err(WgpuViewportError::MeshBufferTooLarge {
                    mesh: upload.id,
                    actual: bytes,
                    maximum,
                });
            }
            u32::try_from(upload.mesh.parsed().vertices.len())
                .map_err(|_| WgpuViewportError::ArithmeticOverflow("wgpu mesh vertex count"))?;
        }

        let meshes = uploads
            .into_iter()
            .map(|upload| {
                let vertex_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("lattice viewport mesh vertices"),
                    contents: bytemuck::cast_slice(&upload.mesh.parsed().vertices),
                    usage: wgpu::BufferUsages::VERTEX,
                });
                let uniform = MeshUniform::from(upload.state);
                let uniform_buffer = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("lattice viewport mesh uniform"),
                    contents: bytemuck::bytes_of(&uniform),
                    usage: wgpu::BufferUsages::UNIFORM | wgpu::BufferUsages::COPY_DST,
                });
                let bind_group = device.create_bind_group(&wgpu::BindGroupDescriptor {
                    label: Some("lattice viewport mesh bind group"),
                    layout: &self.mesh_bind_group_layout,
                    entries: &[wgpu::BindGroupEntry {
                        binding: 0,
                        resource: uniform_buffer.as_entire_binding(),
                    }],
                });
                (
                    upload.id,
                    GpuMesh {
                        vertex_buffer,
                        vertex_count: upload.mesh.parsed().vertices.len() as u32,
                        uniform_buffer,
                        bind_group,
                        state: upload.state,
                    },
                )
            })
            .collect();
        poll_and_check_health(device, &self.health, "mesh resource staging")?;
        Ok(StagedGpuScene { meshes })
    }

    pub(crate) fn commit_scene(&mut self, staged: StagedGpuScene) {
        self.meshes = staged.meshes;
    }

    pub(crate) fn update_mesh_state(
        &mut self,
        queue: &wgpu::Queue,
        id: MeshId,
        state: RenderMeshState,
    ) -> Result<(), WgpuViewportError> {
        self.ensure_healthy("mesh state update")?;
        let mesh = self
            .meshes
            .get_mut(&id)
            .ok_or(WgpuViewportError::MissingGpuMesh(id))?;
        if mesh.state != state {
            queue.write_buffer(
                &mesh.uniform_buffer,
                0,
                bytemuck::bytes_of(&MeshUniform::from(state)),
            );
            ensure_health_status(&self.health, "mesh-state uniform upload")?;
            mesh.state = state;
        }
        Ok(())
    }

    pub(crate) fn prepare_frame(
        &mut self,
        queue: &wgpu::Queue,
        camera: RenderCamera,
        viewport: PhysicalViewport,
    ) -> Result<WgpuFrameStatus, WgpuViewportError> {
        let preflight = self.preflight_frame(viewport)?;
        if preflight == WgpuFrameStatus::SuspendedZeroSize {
            self.prepared_extent = None;
            return Ok(preflight);
        }
        let inverse = camera.view_projection.inverse();
        if !camera.view_projection.is_finite()
            || !inverse.is_finite()
            || !camera.eye_position.is_finite()
        {
            return Err(WgpuViewportError::InvalidCameraMatrices);
        }
        let width = viewport.width() as f32;
        let height = viewport.height() as f32;
        let uniform = FrameUniform {
            view_projection: camera.view_projection.to_cols_array_2d(),
            inverse_view_projection: inverse.to_cols_array_2d(),
            camera_position: camera.eye_position.extend(1.0).to_array(),
            viewport: [width, height, width.recip(), height.recip()],
        };
        queue.write_buffer(&self.frame_uniform, 0, bytemuck::bytes_of(&uniform));
        self.ensure_healthy("frame uniform upload")?;
        self.prepared_extent = Some(viewport);
        Ok(WgpuFrameStatus::Ready)
    }

    pub(crate) fn preflight_frame(
        &self,
        viewport: PhysicalViewport,
    ) -> Result<WgpuFrameStatus, WgpuViewportError> {
        self.ensure_healthy("frame preparation")?;
        if viewport.is_suspended() {
            return Ok(WgpuFrameStatus::SuspendedZeroSize);
        }
        if viewport.width() > self.maximum_texture_dimension
            || viewport.height() > self.maximum_texture_dimension
        {
            return Err(WgpuViewportError::TargetTooLarge {
                width: viewport.width(),
                height: viewport.height(),
                maximum: self.maximum_texture_dimension,
            });
        }
        Ok(WgpuFrameStatus::Ready)
    }

    pub(crate) fn suspend_frame(&mut self) -> WgpuFrameStatus {
        self.prepared_extent = None;
        WgpuFrameStatus::SuspendedZeroSize
    }

    pub(crate) fn paint_into_pass(
        &self,
        pass: &mut wgpu::RenderPass<'_>,
    ) -> Result<WgpuFrameStatus, WgpuViewportError> {
        self.ensure_healthy("render-pass recording")?;
        if self.prepared_extent.is_none() {
            return Ok(WgpuFrameStatus::SuspendedZeroSize);
        }
        pass.set_pipeline(&self.background_pipeline);
        pass.set_bind_group(0, &self.frame_bind_group, &[]);
        pass.draw(0..3, 0..1);

        pass.set_pipeline(&self.mesh_pipeline);
        pass.set_bind_group(0, &self.frame_bind_group, &[]);
        for mesh in self.meshes.values().filter(|mesh| mesh.state.visible) {
            pass.set_bind_group(1, &mesh.bind_group, &[]);
            pass.set_vertex_buffer(0, mesh.vertex_buffer.slice(..));
            pass.draw(0..mesh.vertex_count, 0..1);
        }
        Ok(WgpuFrameStatus::Ready)
    }

    pub(crate) fn render_to_view(
        &self,
        encoder: &mut wgpu::CommandEncoder,
        target: WgpuRenderTarget<'_>,
    ) -> Result<WgpuFrameStatus, WgpuViewportError> {
        self.ensure_healthy("direct render-target recording")?;
        if target.viewport.is_suspended() || self.prepared_extent.is_none() {
            return Ok(WgpuFrameStatus::SuspendedZeroSize);
        }
        if self.prepared_extent != Some(target.viewport) {
            return Err(WgpuViewportError::RenderTargetViewportMismatch {
                expected: self.prepared_extent,
                actual: target.viewport,
            });
        }
        self.validate_render_target(&target)?;
        let color_view = target
            .color
            .create_view(&wgpu::TextureViewDescriptor::default());
        let resolve_view = target
            .resolve
            .map(|texture| texture.create_view(&wgpu::TextureViewDescriptor::default()));
        let depth_view = target
            .depth
            .create_view(&wgpu::TextureViewDescriptor::default());
        let mut pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("lattice viewport offscreen render pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &color_view,
                resolve_target: resolve_view.as_ref(),
                ops: wgpu::Operations {
                    load: wgpu::LoadOp::Clear(BACKGROUND_CLEAR),
                    store: wgpu::StoreOp::Store,
                },
                depth_slice: None,
            })],
            depth_stencil_attachment: Some(wgpu::RenderPassDepthStencilAttachment {
                view: &depth_view,
                depth_ops: Some(wgpu::Operations {
                    load: wgpu::LoadOp::Clear(1.0),
                    store: wgpu::StoreOp::Store,
                }),
                stencil_ops: None,
            }),
            timestamp_writes: None,
            occlusion_query_set: None,
        });
        pass.set_viewport(
            0.0,
            0.0,
            target.viewport.width() as f32,
            target.viewport.height() as f32,
            0.0,
            1.0,
        );
        pass.set_scissor_rect(0, 0, target.viewport.width(), target.viewport.height());
        self.paint_into_pass(&mut pass)
    }

    fn validate_render_target(
        &self,
        target: &WgpuRenderTarget<'_>,
    ) -> Result<(), WgpuViewportError> {
        if target.spec != self.target {
            return Err(WgpuViewportError::RenderTargetSpecMismatch {
                expected: self.target,
                actual: target.spec,
            });
        }
        let resolve_supplied = target.resolve.is_some();
        let resolve_required = target.spec.sample_count > 1;
        if resolve_supplied != resolve_required {
            return Err(WgpuViewportError::RenderTargetResolveMismatch {
                sample_count: target.spec.sample_count,
                resolve_supplied,
            });
        }
        validate_target_texture(
            "color",
            target.color,
            target.viewport,
            target.spec.color_format,
            target.spec.sample_count,
        )?;
        validate_target_texture(
            "depth",
            target.depth,
            target.viewport,
            target.spec.depth_format,
            target.spec.sample_count,
        )?;
        if let Some(resolve) = target.resolve {
            validate_target_texture(
                "resolve",
                resolve,
                target.viewport,
                target.spec.color_format,
                1,
            )?;
        }
        Ok(())
    }

    fn ensure_healthy(&self, stage: &'static str) -> Result<(), WgpuViewportError> {
        ensure_health_status(&self.health, stage)
    }
}

/// Caller-owned color/depth textures and declared metadata for direct surface-free rendering.
///
/// `color`, `resolve`, `depth`, and the command encoder passed to
/// [`crate::WgpuViewport::render_to_view`] must all come from the same `wgpu::Device` retained by
/// that viewport. Wgpu does not expose a stable public device identity for these handles, so this
/// ownership invariant cannot be checked here. The renderer creates default whole-texture views and
/// checks backing format, dimension, extent, mip/layer count, attachment usage, sample count,
/// resolve presence, and prepared viewport metadata before recording a render pass.
pub struct WgpuRenderTarget<'a> {
    color: &'a wgpu::Texture,
    resolve: Option<&'a wgpu::Texture>,
    depth: &'a wgpu::Texture,
    viewport: PhysicalViewport,
    spec: RenderTargetSpec,
}

impl<'a> WgpuRenderTarget<'a> {
    #[must_use]
    pub const fn new(
        color: &'a wgpu::Texture,
        resolve: Option<&'a wgpu::Texture>,
        depth: &'a wgpu::Texture,
        viewport: PhysicalViewport,
        spec: RenderTargetSpec,
    ) -> Self {
        Self {
            color,
            resolve,
            depth,
            viewport,
            spec,
        }
    }

    #[must_use]
    pub const fn viewport(&self) -> PhysicalViewport {
        self.viewport
    }

    #[must_use]
    pub const fn spec(&self) -> RenderTargetSpec {
        self.spec
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WgpuFrameStatus {
    Ready,
    SuspendedZeroSize,
}

#[derive(Debug, Error)]
pub enum WgpuViewportError {
    #[error(transparent)]
    Scene(#[from] SceneError),
    #[error(transparent)]
    ViewportSize(#[from] ViewportSizeError),
    #[error("the wgpu color format {0:?} is not a device-enabled float render attachment")]
    UnsupportedColorFormat(wgpu::TextureFormat),
    #[error("the wgpu depth format {0:?} is unsupported; use Depth24Plus or Depth32Float")]
    UnsupportedDepthFormat(wgpu::TextureFormat),
    #[error("sample count {sample_count} is unsupported for {format:?}")]
    UnsupportedSampleCount {
        format: wgpu::TextureFormat,
        sample_count: u32,
    },
    #[error("the device uniform binding limit is {actual} bytes; the viewport needs {required}")]
    UniformBindingLimit { actual: u32, required: u32 },
    #[error("the device limit {limit} is {actual}; the viewport needs at least {required}")]
    InsufficientDeviceLimit {
        limit: &'static str,
        actual: u64,
        required: u64,
    },
    #[error("mesh {mesh:?} needs a {actual}-byte vertex buffer; the device limit is {maximum}")]
    MeshBufferTooLarge {
        mesh: MeshId,
        actual: u64,
        maximum: u64,
    },
    #[error("arithmetic overflow while calculating {0}")]
    ArithmeticOverflow(&'static str),
    #[error("wgpu rejected {stage} during validation")]
    Validation { stage: &'static str },
    #[error("wgpu ran out of memory during {stage}")]
    OutOfMemory { stage: &'static str },
    #[error("wgpu reported an internal failure during {stage}")]
    Internal { stage: &'static str },
    #[error("the shared graphics device is unavailable ({status:?}); host action: {recovery:?}")]
    DeviceUnavailable {
        status: DeviceHealthStatus,
        recovery: crate::GraphicsRecovery,
    },
    #[error("the shared graphics device has already been destroyed")]
    DeviceDestroyed,
    #[error("the camera produced nonfinite render matrices")]
    InvalidCameraMatrices,
    #[error("logical viewport metrics do not match the supplied physical viewport")]
    ViewportMetricsMismatch,
    #[error("render-target metadata {actual:?} does not match viewport pipelines {expected:?}")]
    RenderTargetSpecMismatch {
        expected: RenderTargetSpec,
        actual: RenderTargetSpec,
    },
    #[error(
        "sample count {sample_count} is incompatible with resolve-target presence {resolve_supplied}"
    )]
    RenderTargetResolveMismatch {
        sample_count: u32,
        resolve_supplied: bool,
    },
    #[error("the {attachment} render-target texture does not match its declared descriptor")]
    RenderTargetAttachmentMismatch { attachment: &'static str },
    #[error("render target viewport {actual:?} does not match prepared viewport {expected:?}")]
    RenderTargetViewportMismatch {
        expected: Option<PhysicalViewport>,
        actual: PhysicalViewport,
    },
    #[error("the {width}x{height} render target exceeds the device dimension limit {maximum}")]
    TargetTooLarge {
        width: u32,
        height: u32,
        maximum: u32,
    },
    #[error("GPU resources for mesh {0:?} are not present")]
    MissingGpuMesh(MeshId),
}

fn validate_target_texture(
    attachment: &'static str,
    texture: &wgpu::Texture,
    viewport: PhysicalViewport,
    format: wgpu::TextureFormat,
    sample_count: u32,
) -> Result<(), WgpuViewportError> {
    let valid = texture.width() == viewport.width()
        && texture.height() == viewport.height()
        && texture.depth_or_array_layers() == 1
        && texture.mip_level_count() == 1
        && texture.dimension() == wgpu::TextureDimension::D2
        && texture.format() == format
        && texture.sample_count() == sample_count
        && texture
            .usage()
            .contains(wgpu::TextureUsages::RENDER_ATTACHMENT);
    if valid {
        Ok(())
    } else {
        Err(WgpuViewportError::RenderTargetAttachmentMismatch { attachment })
    }
}

impl WgpuViewportError {
    /// Whether the host must stop retrying until graphics state is rebuilt or the app exits.
    #[must_use]
    pub fn is_fatal(&self) -> bool {
        matches!(
            self,
            Self::Validation { .. }
                | Self::OutOfMemory { .. }
                | Self::Internal { .. }
                | Self::DeviceUnavailable { .. }
                | Self::DeviceDestroyed
        )
    }

    pub(crate) fn prevents_rendering_prior_scene(&self) -> bool {
        matches!(
            self,
            Self::Validation { .. }
                | Self::OutOfMemory { .. }
                | Self::Internal { .. }
                | Self::DeviceUnavailable { .. }
                | Self::DeviceDestroyed
        )
    }
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Pod, Zeroable)]
struct FrameUniform {
    view_projection: [[f32; 4]; 4],
    inverse_view_projection: [[f32; 4]; 4],
    camera_position: [f32; 4],
    viewport: [f32; 4],
}

impl Default for FrameUniform {
    fn default() -> Self {
        Self {
            view_projection: Mat4::IDENTITY.to_cols_array_2d(),
            inverse_view_projection: Mat4::IDENTITY.to_cols_array_2d(),
            camera_position: [0.0, 0.0, 1.0, 1.0],
            viewport: [1.0, 1.0, 1.0, 1.0],
        }
    }
}

#[repr(C)]
#[derive(Clone, Copy, Debug, Pod, Zeroable)]
struct MeshUniform {
    base_color: [f32; 4],
    flags: [f32; 4],
}

impl From<RenderMeshState> for MeshUniform {
    fn from(state: RenderMeshState) -> Self {
        Self {
            base_color: state.color,
            flags: [
                state.selected as u8 as f32,
                state.wireframe as u8 as f32,
                0.0,
                0.0,
            ],
        }
    }
}

struct PipelineResources {
    frame_uniform: wgpu::Buffer,
    frame_bind_group: wgpu::BindGroup,
    mesh_bind_group_layout: wgpu::BindGroupLayout,
    background_pipeline: wgpu::RenderPipeline,
    mesh_pipeline: wgpu::RenderPipeline,
}

struct GpuMesh {
    vertex_buffer: wgpu::Buffer,
    vertex_count: u32,
    uniform_buffer: wgpu::Buffer,
    bind_group: wgpu::BindGroup,
    state: RenderMeshState,
}

fn validate_target(
    adapter: &wgpu::Adapter,
    device: &wgpu::Device,
    target: RenderTargetSpec,
) -> Result<(), WgpuViewportError> {
    let color_features = enabled_format_features(adapter, device, target.color_format);
    if !color_features
        .allowed_usages
        .contains(wgpu::TextureUsages::RENDER_ATTACHMENT)
        || !device
            .features()
            .contains(target.color_format.required_features())
        || !matches!(
            target
                .color_format
                .sample_type(None, Some(device.features())),
            Some(wgpu::TextureSampleType::Float { .. })
        )
    {
        return Err(WgpuViewportError::UnsupportedColorFormat(
            target.color_format,
        ));
    }
    if target.sample_count > 1
        && !color_features
            .flags
            .contains(wgpu::TextureFormatFeatureFlags::MULTISAMPLE_RESOLVE)
    {
        return Err(WgpuViewportError::UnsupportedSampleCount {
            format: target.color_format,
            sample_count: target.sample_count,
        });
    }
    if !matches!(
        target.depth_format,
        wgpu::TextureFormat::Depth24Plus | wgpu::TextureFormat::Depth32Float
    ) {
        return Err(WgpuViewportError::UnsupportedDepthFormat(
            target.depth_format,
        ));
    }
    let depth_features = enabled_format_features(adapter, device, target.depth_format);
    if !depth_features
        .allowed_usages
        .contains(wgpu::TextureUsages::RENDER_ATTACHMENT)
        || !device
            .features()
            .contains(target.depth_format.required_features())
    {
        return Err(WgpuViewportError::UnsupportedDepthFormat(
            target.depth_format,
        ));
    }
    for (format, features) in [
        (target.color_format, color_features.flags),
        (target.depth_format, depth_features.flags),
    ] {
        if !features.sample_count_supported(target.sample_count) {
            return Err(WgpuViewportError::UnsupportedSampleCount {
                format,
                sample_count: target.sample_count,
            });
        }
    }
    let required = size_of::<FrameUniform>() as u32;
    let actual = device.limits().max_uniform_buffer_binding_size;
    if actual < required {
        return Err(WgpuViewportError::UniformBindingLimit { actual, required });
    }
    validate_required_limits(device, target)?;
    Ok(())
}

fn enabled_format_features(
    adapter: &wgpu::Adapter,
    device: &wgpu::Device,
    format: wgpu::TextureFormat,
) -> wgpu::TextureFormatFeatures {
    let uses_adapter_features = device
        .features()
        .contains(wgpu::Features::TEXTURE_ADAPTER_SPECIFIC_FORMAT_FEATURES);
    let downlevel = !adapter
        .get_downlevel_capabilities()
        .flags
        .contains(wgpu::DownlevelFlags::WEBGPU_TEXTURE_FORMAT_SUPPORT);
    if uses_adapter_features || downlevel {
        adapter.get_texture_format_features(format)
    } else {
        format.guaranteed_format_features(device.features())
    }
}

fn validate_required_limits(
    device: &wgpu::Device,
    target: RenderTargetSpec,
) -> Result<(), WgpuViewportError> {
    let limits = device.limits();
    for (limit, actual, required) in [
        ("max_bind_groups", u64::from(limits.max_bind_groups), 2),
        (
            "max_bindings_per_bind_group",
            u64::from(limits.max_bindings_per_bind_group),
            1,
        ),
        (
            "max_uniform_buffers_per_shader_stage",
            u64::from(limits.max_uniform_buffers_per_shader_stage),
            2,
        ),
        (
            "max_vertex_buffers",
            u64::from(limits.max_vertex_buffers),
            1,
        ),
        (
            "max_vertex_attributes",
            u64::from(limits.max_vertex_attributes),
            2,
        ),
        (
            "max_vertex_buffer_array_stride",
            u64::from(limits.max_vertex_buffer_array_stride),
            size_of::<GpuVertex>() as u64,
        ),
        (
            "max_inter_stage_shader_components",
            u64::from(limits.max_inter_stage_shader_components),
            9,
        ),
        (
            "max_color_attachments",
            u64::from(limits.max_color_attachments),
            1,
        ),
        (
            "max_color_attachment_bytes_per_sample",
            u64::from(limits.max_color_attachment_bytes_per_sample),
            u64::from(target.color_format.target_pixel_byte_cost().unwrap_or(0)),
        ),
        (
            "max_buffer_size",
            limits.max_buffer_size,
            size_of::<FrameUniform>() as u64,
        ),
    ] {
        if actual < required {
            return Err(WgpuViewportError::InsufficientDeviceLimit {
                limit,
                actual,
                required,
            });
        }
    }
    Ok(())
}

fn poll_and_check_health(
    device: &wgpu::Device,
    health: &DeviceHealth,
    stage: &'static str,
) -> Result<(), WgpuViewportError> {
    // Native backends deliver synchronous creation errors immediately, while a non-blocking poll
    // also dispatches any callback that was queued by the backend. Submission/presentation remain
    // caller-owned.
    let _poll_result = device.poll(wgpu::PollType::Poll);
    ensure_health_status(health, stage)
}

fn ensure_health_status(
    health: &DeviceHealth,
    stage: &'static str,
) -> Result<(), WgpuViewportError> {
    let status = health.status();
    match status {
        DeviceHealthStatus::Healthy => Ok(()),
        DeviceHealthStatus::Destroyed => Err(WgpuViewportError::DeviceDestroyed),
        DeviceHealthStatus::Validation => Err(WgpuViewportError::Validation { stage }),
        DeviceHealthStatus::Internal => Err(WgpuViewportError::Internal { stage }),
        DeviceHealthStatus::Lost => Err(WgpuViewportError::DeviceUnavailable {
            status,
            recovery: crate::GraphicsRecovery::RebuildGraphics,
        }),
        DeviceHealthStatus::OutOfMemory => Err(WgpuViewportError::OutOfMemory { stage }),
    }
}

const _: () = assert!(size_of::<FrameUniform>() == 160);
const _: () = assert!(size_of::<MeshUniform>() == 32);

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shader_uniform_layouts_match_the_wgsl_contract() {
        assert_eq!(size_of::<FrameUniform>(), 160);
        assert_eq!(size_of::<MeshUniform>(), 32);
    }

    #[test]
    fn mesh_flags_are_exact_and_deterministic() {
        let uniform = MeshUniform::from(RenderMeshState {
            color: [0.1, 0.2, 0.3, 1.0],
            selected: true,
            wireframe: false,
            visible: false,
        });
        assert_eq!(uniform.base_color, [0.1, 0.2, 0.3, 1.0]);
        assert_eq!(uniform.flags, [1.0, 0.0, 0.0, 0.0]);
    }

    #[test]
    fn device_failures_stop_retries_on_the_current_graphics_state() {
        assert!(WgpuViewportError::DeviceDestroyed.is_fatal());
        assert!(
            WgpuViewportError::DeviceUnavailable {
                status: DeviceHealthStatus::Lost,
                recovery: crate::GraphicsRecovery::RebuildGraphics,
            }
            .is_fatal()
        );
        assert!(!WgpuViewportError::ViewportMetricsMismatch.is_fatal());
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn creates_real_metal_pipelines_without_optional_features() {
        let instance = wgpu::Instance::new(&wgpu::InstanceDescriptor {
            backends: wgpu::Backends::METAL,
            ..Default::default()
        });
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::LowPower,
            force_fallback_adapter: false,
            compatible_surface: None,
        }))
        .expect("a real Metal adapter is required for the macOS pipeline smoke test");
        let (device, _queue) =
            pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
                label: Some("lattice viewport pipeline smoke"),
                required_features: wgpu::Features::empty(),
                required_limits: wgpu::Limits::default(),
                experimental_features: wgpu::ExperimentalFeatures::disabled(),
                memory_hints: wgpu::MemoryHints::MemoryUsage,
                trace: wgpu::Trace::Off,
            }))
            .expect("request a feature-minimal Metal device");
        let health = DeviceHealth::default();
        device.on_uncaptured_error(health.uncaptured_error_handler(|| {}));
        device.set_device_lost_callback(health.device_lost_callback(|| {}));
        let renderer = WgpuRenderer::new(
            &adapter,
            &device,
            RenderTargetSpec::eframe(wgpu::TextureFormat::Rgba8Unorm),
            health,
        )
        .expect("create validated viewport pipelines");
        assert_eq!(
            renderer.diagnostics().backend,
            crate::GraphicsBackend::Metal
        );
        assert_eq!(renderer.target_spec().sample_count, 1);
        assert_eq!(
            crate::WireframeStrategy::BarycentricShader.required_device_features(),
            wgpu::Features::empty()
        );
        assert!(matches!(
            WgpuRenderer::new(
                &adapter,
                &device,
                RenderTargetSpec {
                    color_format: wgpu::TextureFormat::Rgba8Uint,
                    depth_format: wgpu::TextureFormat::Depth24Plus,
                    sample_count: 1,
                },
                DeviceHealth::default(),
            ),
            Err(WgpuViewportError::UnsupportedColorFormat(
                wgpu::TextureFormat::Rgba8Uint
            ))
        ));
        assert!(matches!(
            WgpuRenderer::new(
                &adapter,
                &device,
                RenderTargetSpec {
                    color_format: wgpu::TextureFormat::R32Float,
                    depth_format: wgpu::TextureFormat::Depth24Plus,
                    sample_count: 4,
                },
                DeviceHealth::default(),
            ),
            Err(WgpuViewportError::UnsupportedSampleCount {
                format: wgpu::TextureFormat::R32Float,
                sample_count: 4,
            })
        ));
    }
}
