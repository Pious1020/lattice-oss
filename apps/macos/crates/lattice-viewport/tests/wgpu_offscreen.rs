#![cfg(any(target_os = "macos", target_os = "windows"))]

use std::fs;
use std::path::PathBuf;
use std::sync::mpsc;

use lattice_viewport::{
    AdapterDiagnostics, CameraState, DeviceHealth, MAX_SCENE_MESHES, MeshId, PhysicalViewport,
    RenderTargetSpec, ReplacementCameraPolicy, ReplacementOutcome, ReplacementQueueOutcome,
    SceneError, ViewportMetrics, WgpuFrameStatus, WgpuRenderTarget, WgpuViewport,
    WgpuViewportError, prepare_stl,
};

const BASE_STL: &[u8] = include_bytes!("../../../../web/assets/pi5-case-base.stl");
const LID_STL: &[u8] = include_bytes!("../../../../web/assets/pi5-case-lid.stl");
const COLOR_FORMAT: wgpu::TextureFormat = wgpu::TextureFormat::Rgba8Unorm;
const DEPTH_FORMAT: wgpu::TextureFormat = wgpu::TextureFormat::Depth32Float;
const PIXELS_PER_POINT: f32 = 1.0;
const MINIMAL_STL: &[u8] = br#"solid triangle
facet normal 0 0 1
  outer loop
    vertex 0 0 0
    vertex 1 0 0
    vertex 0 1 0
  endloop
endfacet
endsolid triangle
"#;

const fn target_spec() -> RenderTargetSpec {
    RenderTargetSpec {
        color_format: COLOR_FORMAT,
        depth_format: DEPTH_FORMAT,
        sample_count: 1,
    }
}

#[test]
fn real_surface_free_renderer_preserves_scene_truth_across_frame_paths() {
    let gpu = TestGpu::request();

    let mut viewport = WgpuViewport::new(
        &gpu.adapter,
        &gpu.device,
        &gpu.queue,
        target_spec(),
        gpu.health.clone(),
    )
    .expect("construct the feature-minimal surface-free viewport");
    assert_eq!(
        viewport.diagnostics(),
        &AdapterDiagnostics::from_info(&gpu.adapter.get_info())
    );

    let first = Extent::new(512, 384);
    let initial = prepare(&mut viewport, first);
    assert_eq!(initial.frame, WgpuFrameStatus::Ready);
    assert!(initial.replacement.is_none());
    assert_direct_target_metadata_is_rejected_before_recording(&viewport, &gpu, first);

    let base = prepare_stl("pi5-case-base.stl", BASE_STL)
        .expect("admit the committed Raspberry Pi 5 case base fixture");
    let lid = prepare_stl("pi5-case-lid.stl", LID_STL)
        .expect("admit the committed Raspberry Pi 5 case lid fixture");
    assert!(base.triangle_count() > 100);
    assert!(lid.triangle_count() > 100);
    assert!(base.triangle_count() + lid.triangle_count() > 1_000);

    let token = viewport.begin_replacement().expect("begin fitted scene");
    assert_eq!(
        viewport.queue_replacement(token, [base, lid], ReplacementCameraPolicy::Fit),
        ReplacementQueueOutcome::Queued
    );
    let before_pending_suspend = scene_snapshot(&viewport);
    let camera_before_pending_suspend = viewport.camera_state();

    let oversized_width = gpu
        .device
        .limits()
        .max_texture_dimension_2d
        .checked_add(1)
        .expect("test device texture dimension has headroom");
    assert!(oversized_width < 1_000_000);
    let oversized_error = viewport
        .prepare(
            ViewportMetrics::new(
                oversized_width as f32,
                first.height as f32,
                PIXELS_PER_POINT,
            )
            .unwrap(),
            PhysicalViewport::new(oversized_width, first.height, PIXELS_PER_POINT).unwrap(),
        )
        .expect_err("oversized frame is rejected before consuming a queued replacement");
    assert!(matches!(
        oversized_error,
        WgpuViewportError::TargetTooLarge {
            width,
            maximum,
            ..
        } if width == oversized_width && maximum == gpu.device.limits().max_texture_dimension_2d
    ));
    assert_eq!(scene_snapshot(&viewport), before_pending_suspend);
    assert_eq!(viewport.camera_state(), camera_before_pending_suspend);

    let pending_suspend = viewport
        .prepare(
            ViewportMetrics::new(0.0, first.height as f32, PIXELS_PER_POINT).unwrap(),
            PhysicalViewport::new(0, first.height, PIXELS_PER_POINT).unwrap(),
        )
        .expect("an asymmetric zero extent suspends without consuming pending work");
    assert_eq!(pending_suspend.frame, WgpuFrameStatus::SuspendedZeroSize);
    assert!(pending_suspend.replacement.is_none());
    assert_eq!(scene_snapshot(&viewport), before_pending_suspend);
    assert_eq!(viewport.camera_state(), camera_before_pending_suspend);

    let loaded = prepare(&mut viewport, first);
    assert_eq!(loaded.frame, WgpuFrameStatus::Ready);
    assert!(matches!(
        loaded.replacement,
        Some(Ok(ReplacementOutcome::Applied))
    ));
    assert_eq!(viewport.mesh_count(), 2);
    let ids = viewport.meshes().map(|mesh| mesh.id()).collect::<Vec<_>>();
    assert_eq!(ids.len(), 2);
    assert_ne!(ids[0], ids[1]);

    // The already-applied token is stale. Reject it before even polling a potentially expensive
    // producer iterator, rather than deferring stale detection until the next frame.
    let stale_pulls = std::cell::Cell::new(0_usize);
    let stale_values = std::iter::from_fn(|| {
        stale_pulls.set(stale_pulls.get() + 1);
        Some(prepare_stl("must-not-be-polled.stl", MINIMAL_STL).unwrap())
    });
    assert_eq!(
        viewport.queue_replacement(token, stale_values, ReplacementCameraPolicy::PreserveExact,),
        ReplacementQueueOutcome::Stale
    );
    assert_eq!(stale_pulls.get(), 0);

    // A rejected newer batch consumes only the first out-of-bounds item and preserves the prior
    // queued work. Beginning the newer generation makes that prior work stale, so observing Stale
    // during prepare proves the pending batch itself was retained transactionally.
    let snapshot_before_rejected_queue = scene_snapshot(&viewport);
    let pending_token = viewport
        .begin_replacement()
        .expect("begin pending batch retained across rejection");
    let pending_mesh =
        prepare_stl("retained-pending.stl", MINIMAL_STL).expect("admit pending test triangle");
    assert_eq!(
        viewport.queue_replacement(
            pending_token,
            [pending_mesh],
            ReplacementCameraPolicy::PreserveExact,
        ),
        ReplacementQueueOutcome::Queued
    );
    let rejected_token = viewport
        .begin_replacement()
        .expect("begin bounded rejected batch");
    let pulls = std::cell::Cell::new(0_usize);
    let unbounded = std::iter::from_fn(|| {
        let index = pulls.get();
        pulls.set(index + 1);
        Some(
            prepare_stl(format!("bounded-{index}.stl"), MINIMAL_STL)
                .expect("admit bounded iterator triangle"),
        )
    });
    assert_eq!(
        viewport.queue_replacement(
            rejected_token,
            unbounded,
            ReplacementCameraPolicy::PreserveExact,
        ),
        ReplacementQueueOutcome::TooManyMeshes {
            actual: MAX_SCENE_MESHES + 1,
            maximum: MAX_SCENE_MESHES,
        }
    );
    assert_eq!(pulls.get(), MAX_SCENE_MESHES + 1);
    let retained = prepare(&mut viewport, first);
    assert!(matches!(
        retained.replacement,
        Some(Ok(ReplacementOutcome::Stale))
    ));
    assert_eq!(scene_snapshot(&viewport), snapshot_before_rejected_queue);

    // Render a background reference without changing the fitted camera. This distinguishes actual
    // mesh coverage from the camera-dependent construction grid.
    for id in &ids {
        assert!(viewport.set_mesh_visible(*id, false));
    }
    assert_eq!(prepare(&mut viewport, first).frame, WgpuFrameStatus::Ready);
    let background = render_capture(&viewport, &gpu, first);
    assert_eq!(background.status, WgpuFrameStatus::Ready);

    for id in &ids {
        assert!(viewport.set_mesh_visible(*id, true));
    }
    assert_eq!(prepare(&mut viewport, first).frame, WgpuFrameStatus::Ready);
    let filled = render_capture(&viewport, &gpu, first);
    assert_eq!(filled.status, WgpuFrameStatus::Ready);
    let geometry_pixels = materially_changed_pixels(&background.rgba, &filled.rgba);
    assert_bounded_change(
        "filled two-part scene versus background",
        geometry_pixels,
        first,
    );
    if let Some(depth) = &filled.depth {
        assert_geometry_depth(depth, first);
    } else {
        eprintln!("Depth32Float COPY_SRC is unavailable; depth readback assertion skipped");
    }

    assert!(viewport.select_mesh(Some(ids[1]), false));
    assert_eq!(prepare(&mut viewport, first).frame, WgpuFrameStatus::Ready);
    let selected = render_capture(&viewport, &gpu, first);
    assert_eq!(selected.status, WgpuFrameStatus::Ready);
    let selected_pixels = materially_changed_pixels(&filled.rgba, &selected.rgba);
    assert_bounded_change("singular selection highlight", selected_pixels, first);
    write_selection_evidence(&selected, first);

    assert!(viewport.set_wireframe(true));
    assert_eq!(prepare(&mut viewport, first).frame, WgpuFrameStatus::Ready);
    let wireframe = render_capture(&viewport, &gpu, first);
    assert_eq!(wireframe.status, WgpuFrameStatus::Ready);
    let wireframe_pixels = materially_changed_pixels(&selected.rgba, &wireframe.rgba);
    assert_bounded_change("portable barycentric wireframe", wireframe_pixels, first);

    // A second nonzero extent exercises uniform updates and caller-owned attachment replacement.
    assert!(viewport.set_wireframe(false));
    let second = Extent::new(420, 300);
    assert_eq!(prepare(&mut viewport, second).frame, WgpuFrameStatus::Ready);
    for id in &ids {
        assert!(viewport.set_mesh_visible(*id, false));
    }
    assert_eq!(prepare(&mut viewport, second).frame, WgpuFrameStatus::Ready);
    let resized_background = render_capture(&viewport, &gpu, second);
    for id in &ids {
        assert!(viewport.set_mesh_visible(*id, true));
    }
    assert_eq!(prepare(&mut viewport, second).frame, WgpuFrameStatus::Ready);
    let resized_scene = render_capture(&viewport, &gpu, second);
    assert_eq!(resized_scene.status, WgpuFrameStatus::Ready);
    assert_bounded_change(
        "resized two-part scene versus background",
        materially_changed_pixels(&resized_background.rgba, &resized_scene.rgba),
        second,
    );

    // Minimize/suspend without changing the live meshes, selection, or exact public camera pose.
    let before_zero = scene_snapshot(&viewport);
    let camera_before_zero = viewport.camera_state();
    let zero_metrics = ViewportMetrics::new(0.0, 0.0, PIXELS_PER_POINT)
        .expect("zero logical extent is a valid suspended state");
    let zero_physical = PhysicalViewport::new(0, 0, PIXELS_PER_POINT)
        .expect("zero physical extent is a valid suspended state");
    let suspended = viewport
        .prepare(zero_metrics, zero_physical)
        .expect("suspending does not allocate or render");
    assert_eq!(suspended.frame, WgpuFrameStatus::SuspendedZeroSize);
    assert_eq!(scene_snapshot(&viewport), before_zero);
    assert_eq!(viewport.camera_state(), camera_before_zero);
    assert_eq!(
        render_suspended_status(&viewport, &gpu, zero_physical),
        WgpuFrameStatus::SuspendedZeroSize
    );

    // Restoring the same nonzero extent must draw the exact prior live scene again.
    assert_eq!(prepare(&mut viewport, second).frame, WgpuFrameStatus::Ready);
    let restored = render_capture(&viewport, &gpu, second);
    assert_eq!(restored.status, WgpuFrameStatus::Ready);
    assert_eq!(
        materially_changed_pixels(&resized_scene.rgba, &restored.rgba),
        0,
        "suspend/restore at the same extent changed deterministic output"
    );

    // Invalid explicit-camera admission is a transactional replacement failure. The error is
    // reported with a ready frame, and the prior scene remains drawable byte-for-byte.
    let before_invalid = scene_snapshot(&viewport);
    let camera_before_invalid = viewport.camera_state();
    let invalid_camera = CameraState {
        version: 0,
        ..camera_before_invalid
    };
    let invalid_token = viewport
        .begin_replacement()
        .expect("begin invalid-camera replacement");
    let invalid_candidate = prepare_stl("invalid-camera-candidate.stl", BASE_STL)
        .expect("candidate geometry itself is valid");
    assert_eq!(
        viewport.queue_replacement(
            invalid_token,
            [invalid_candidate],
            ReplacementCameraPolicy::Explicit(invalid_camera),
        ),
        ReplacementQueueOutcome::Queued
    );
    let invalid = prepare(&mut viewport, second);
    assert_eq!(invalid.frame, WgpuFrameStatus::Ready);
    assert!(matches!(
        invalid.replacement,
        Some(Err(WgpuViewportError::Scene(
            SceneError::InvalidCameraState
        )))
    ));
    assert_eq!(scene_snapshot(&viewport), before_invalid);
    assert_eq!(viewport.camera_state(), camera_before_invalid);
    let after_invalid = render_capture(&viewport, &gpu, second);
    assert_eq!(after_invalid.status, WgpuFrameStatus::Ready);
    assert_eq!(
        materially_changed_pixels(&restored.rgba, &after_invalid.rgba),
        0,
        "failed explicit-camera replacement disturbed the prior rendered scene"
    );

    // A superseded token is rejected before replacement planning or GPU staging, even when its
    // camera policy would fail validation if evaluated.
    let stale_token = viewport
        .begin_replacement()
        .expect("begin stale generation");
    let stale_candidate = prepare_stl("stale-candidate.stl", LID_STL)
        .expect("stale candidate geometry itself is valid");
    assert_eq!(
        viewport.queue_replacement(
            stale_token,
            [stale_candidate],
            ReplacementCameraPolicy::Explicit(CameraState {
                version: 0,
                ..camera_before_invalid
            }),
        ),
        ReplacementQueueOutcome::Queued
    );
    let _newer_token = viewport
        .begin_replacement()
        .expect("supersede queued generation");
    let stale = prepare(&mut viewport, second);
    assert_eq!(stale.frame, WgpuFrameStatus::Ready);
    assert!(matches!(
        stale.replacement,
        Some(Ok(ReplacementOutcome::Stale))
    ));
    assert_eq!(scene_snapshot(&viewport), before_invalid);
    assert_eq!(viewport.camera_state(), camera_before_invalid);
    let after_stale = render_capture(&viewport, &gpu, second);
    assert_eq!(after_stale.status, WgpuFrameStatus::Ready);
    assert_eq!(
        materially_changed_pixels(&restored.rgba, &after_stale.rgba),
        0,
        "stale replacement disturbed the prior rendered scene"
    );
}

struct TestGpu {
    _instance: wgpu::Instance,
    adapter: wgpu::Adapter,
    device: wgpu::Device,
    queue: wgpu::Queue,
    health: DeviceHealth,
    depth_copy_supported: bool,
}

impl TestGpu {
    fn request() -> Self {
        let backends = requested_backends();
        let instance = wgpu::Instance::new(&wgpu::InstanceDescriptor {
            backends,
            ..Default::default()
        });
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::LowPower,
            force_fallback_adapter: false,
            compatible_surface: None,
        }))
        .expect("a real in-scope GPU adapter is required for the offscreen viewport smoke");
        let info = adapter.get_info();
        assert_ne!(info.backend, wgpu::Backend::Noop);
        assert_backend_is_in_scope(info.backend);
        eprintln!(
            "viewport adapter diagnostics: {:?}",
            AdapterDiagnostics::from_info(&info)
        );

        let (device, queue) = pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
            label: Some("lattice viewport offscreen smoke"),
            required_features: wgpu::Features::empty(),
            required_limits: wgpu::Limits::default(),
            experimental_features: wgpu::ExperimentalFeatures::disabled(),
            memory_hints: wgpu::MemoryHints::MemoryUsage,
            trace: wgpu::Trace::Off,
        }))
        .expect("request a feature-empty/default-limits device from the real adapter");
        let health = DeviceHealth::default();
        device.on_uncaptured_error(health.uncaptured_error_handler(|| {}));
        device.set_device_lost_callback(health.device_lost_callback(|| {}));
        let depth_copy_supported = adapter
            .get_texture_format_features(DEPTH_FORMAT)
            .allowed_usages
            .contains(wgpu::TextureUsages::COPY_SRC);
        Self {
            _instance: instance,
            adapter,
            device,
            queue,
            health,
            depth_copy_supported,
        }
    }
}

#[cfg(target_os = "macos")]
fn requested_backends() -> wgpu::Backends {
    wgpu::Backends::METAL
}

#[cfg(target_os = "windows")]
fn requested_backends() -> wgpu::Backends {
    wgpu::Backends::DX12 | wgpu::Backends::VULKAN
}

#[cfg(target_os = "macos")]
fn assert_backend_is_in_scope(backend: wgpu::Backend) {
    assert_eq!(backend, wgpu::Backend::Metal);
}

#[cfg(target_os = "windows")]
fn assert_backend_is_in_scope(backend: wgpu::Backend) {
    assert!(matches!(
        backend,
        wgpu::Backend::Dx12 | wgpu::Backend::Vulkan
    ));
}

#[derive(Clone, Copy)]
struct Extent {
    width: u32,
    height: u32,
}

impl Extent {
    const fn new(width: u32, height: u32) -> Self {
        Self { width, height }
    }

    fn metrics(self) -> ViewportMetrics {
        ViewportMetrics::new(
            self.width as f32 / PIXELS_PER_POINT,
            self.height as f32 / PIXELS_PER_POINT,
            PIXELS_PER_POINT,
        )
        .expect("test extent is valid logical viewport metadata")
    }

    fn physical(self) -> PhysicalViewport {
        PhysicalViewport::new(self.width, self.height, PIXELS_PER_POINT)
            .expect("test extent is valid physical viewport metadata")
    }

    fn pixel_count(self) -> usize {
        self.width as usize * self.height as usize
    }
}

fn prepare(viewport: &mut WgpuViewport, extent: Extent) -> lattice_viewport::WgpuPrepareOutcome {
    viewport
        .prepare(extent.metrics(), extent.physical())
        .expect("prepare renderer state for a healthy nonzero frame")
}

fn assert_direct_target_metadata_is_rejected_before_recording(
    viewport: &WgpuViewport,
    gpu: &TestGpu,
    extent: Extent,
) {
    let color = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice viewport target-contract color"),
        size: wgpu::Extent3d {
            width: extent.width,
            height: extent.height,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: COLOR_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let depth = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice viewport target-contract depth"),
        size: color.size(),
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: DEPTH_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let mut encoder = gpu
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor {
            label: Some("lattice viewport target-contract encoder"),
        });

    let wrong_spec = RenderTargetSpec {
        depth_format: wgpu::TextureFormat::Depth24Plus,
        ..target_spec()
    };
    let error = viewport
        .render_to_view(
            &mut encoder,
            WgpuRenderTarget::new(&color, None, &depth, extent.physical(), wrong_spec),
        )
        .expect_err("declared depth mismatch must be rejected");
    assert!(matches!(
        error,
        WgpuViewportError::RenderTargetSpecMismatch { .. }
    ));

    let wrong_extent = PhysicalViewport::new(
        extent.width.checked_add(1).expect("test width increment"),
        extent.height,
        PIXELS_PER_POINT,
    )
    .expect("mismatched test extent is valid metadata");
    let error = viewport
        .render_to_view(
            &mut encoder,
            WgpuRenderTarget::new(&color, None, &depth, wrong_extent, target_spec()),
        )
        .expect_err("declared extent mismatch must be rejected");
    assert!(matches!(
        error,
        WgpuViewportError::RenderTargetViewportMismatch { .. }
    ));

    let wrong_color = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice viewport target-contract wrong backing extent"),
        size: wgpu::Extent3d {
            width: extent.width - 1,
            height: extent.height,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: COLOR_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let error = viewport
        .render_to_view(
            &mut encoder,
            WgpuRenderTarget::new(&wrong_color, None, &depth, extent.physical(), target_spec()),
        )
        .expect_err("actual backing extent mismatch must be rejected before recording");
    assert!(matches!(
        error,
        WgpuViewportError::RenderTargetAttachmentMismatch {
            attachment: "color"
        }
    ));

    let error = viewport
        .render_to_view(
            &mut encoder,
            WgpuRenderTarget::new(
                &color,
                Some(&color),
                &depth,
                extent.physical(),
                target_spec(),
            ),
        )
        .expect_err("single-sample resolve target must be rejected");
    assert!(matches!(
        error,
        WgpuViewportError::RenderTargetResolveMismatch {
            sample_count: 1,
            resolve_supplied: true,
        }
    ));
}

struct Capture {
    status: WgpuFrameStatus,
    rgba: Vec<u8>,
    depth: Option<Vec<f32>>,
}

fn render_capture(viewport: &WgpuViewport, gpu: &TestGpu, extent: Extent) -> Capture {
    assert!(extent.width > 0 && extent.height > 0);
    let color = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice viewport offscreen color"),
        size: wgpu::Extent3d {
            width: extent.width,
            height: extent.height,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: COLOR_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
        view_formats: &[],
    });
    let depth_usage = wgpu::TextureUsages::RENDER_ATTACHMENT
        | if gpu.depth_copy_supported {
            wgpu::TextureUsages::COPY_SRC
        } else {
            wgpu::TextureUsages::empty()
        };
    let depth = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice viewport offscreen depth"),
        size: wgpu::Extent3d {
            width: extent.width,
            height: extent.height,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: DEPTH_FORMAT,
        usage: depth_usage,
        view_formats: &[],
    });
    let mut encoder = gpu
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor {
            label: Some("lattice viewport offscreen encoder"),
        });
    let status = viewport
        .render_to_view(
            &mut encoder,
            WgpuRenderTarget::new(&color, None, &depth, extent.physical(), target_spec()),
        )
        .expect("record the surface-free viewport into caller-owned targets");

    let color_layout = ReadbackLayout::new(extent.width, extent.height, 4);
    let color_buffer = create_readback_buffer(&gpu.device, color_layout, "color");
    encoder.copy_texture_to_buffer(
        color.as_image_copy(),
        wgpu::TexelCopyBufferInfo {
            buffer: &color_buffer,
            layout: color_layout.copy_layout(),
        },
        color.size(),
    );

    let depth_readback = gpu.depth_copy_supported.then(|| {
        let layout = ReadbackLayout::new(extent.width, extent.height, 4);
        let buffer = create_readback_buffer(&gpu.device, layout, "depth");
        encoder.copy_texture_to_buffer(
            wgpu::TexelCopyTextureInfo {
                texture: &depth,
                mip_level: 0,
                origin: wgpu::Origin3d::ZERO,
                aspect: wgpu::TextureAspect::DepthOnly,
            },
            wgpu::TexelCopyBufferInfo {
                buffer: &buffer,
                layout: layout.copy_layout(),
            },
            depth.size(),
        );
        (buffer, layout)
    });

    gpu.queue.submit([encoder.finish()]);
    let rgba = map_readbacks(
        &gpu.device,
        &color_buffer,
        color_layout,
        depth_readback.as_ref(),
    );
    let depth = depth_readback
        .as_ref()
        .map(|(buffer, layout)| decode_depth(read_mapped(buffer, *layout)));
    color_buffer.unmap();
    if let Some((buffer, _)) = &depth_readback {
        buffer.unmap();
    }

    Capture {
        status,
        rgba,
        depth,
    }
}

fn render_suspended_status(
    viewport: &WgpuViewport,
    gpu: &TestGpu,
    suspended: PhysicalViewport,
) -> WgpuFrameStatus {
    let color = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice viewport suspended sentinel color"),
        size: wgpu::Extent3d {
            width: 1,
            height: 1,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: COLOR_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let depth = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice viewport suspended sentinel depth"),
        size: wgpu::Extent3d {
            width: 1,
            height: 1,
            depth_or_array_layers: 1,
        },
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: DEPTH_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let mut encoder = gpu
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor {
            label: Some("lattice viewport suspended sentinel encoder"),
        });
    viewport
        .render_to_view(
            &mut encoder,
            WgpuRenderTarget::new(&color, None, &depth, suspended, target_spec()),
        )
        .expect("suspended render short-circuits before attachment use")
}

#[derive(Clone, Copy)]
struct ReadbackLayout {
    padded_bytes_per_row: u32,
    unpadded_bytes_per_row: u32,
    height: u32,
}

impl ReadbackLayout {
    fn new(width: u32, height: u32, bytes_per_pixel: u32) -> Self {
        let unpadded_bytes_per_row = width
            .checked_mul(bytes_per_pixel)
            .expect("readback row byte count");
        let alignment = wgpu::COPY_BYTES_PER_ROW_ALIGNMENT;
        let padded_bytes_per_row = unpadded_bytes_per_row.div_ceil(alignment) * alignment;
        Self {
            padded_bytes_per_row,
            unpadded_bytes_per_row,
            height,
        }
    }

    fn copy_layout(self) -> wgpu::TexelCopyBufferLayout {
        wgpu::TexelCopyBufferLayout {
            offset: 0,
            bytes_per_row: Some(self.padded_bytes_per_row),
            rows_per_image: Some(self.height),
        }
    }

    fn buffer_size(self) -> u64 {
        u64::from(self.padded_bytes_per_row) * u64::from(self.height)
    }
}

fn create_readback_buffer(
    device: &wgpu::Device,
    layout: ReadbackLayout,
    kind: &str,
) -> wgpu::Buffer {
    device.create_buffer(&wgpu::BufferDescriptor {
        label: Some(match kind {
            "color" => "lattice viewport color readback",
            "depth" => "lattice viewport depth readback",
            _ => "lattice viewport readback",
        }),
        size: layout.buffer_size(),
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    })
}

fn map_readbacks(
    device: &wgpu::Device,
    color: &wgpu::Buffer,
    color_layout: ReadbackLayout,
    depth: Option<&(wgpu::Buffer, ReadbackLayout)>,
) -> Vec<u8> {
    let (color_tx, color_rx) = mpsc::channel();
    color
        .slice(..)
        .map_async(wgpu::MapMode::Read, move |result| {
            let _ = color_tx.send(result);
        });
    let depth_rx = depth.map(|(buffer, _)| {
        let (depth_tx, depth_rx) = mpsc::channel();
        buffer
            .slice(..)
            .map_async(wgpu::MapMode::Read, move |result| {
                let _ = depth_tx.send(result);
            });
        depth_rx
    });
    device
        .poll(wgpu::PollType::wait_indefinitely())
        .expect("wait for offscreen render and mapped readbacks");
    color_rx
        .recv()
        .expect("color map callback")
        .expect("map color readback");
    if let Some(depth_rx) = depth_rx {
        depth_rx
            .recv()
            .expect("depth map callback")
            .expect("map depth readback");
    }
    read_mapped(color, color_layout)
}

fn read_mapped(buffer: &wgpu::Buffer, layout: ReadbackLayout) -> Vec<u8> {
    let mapped = buffer.slice(..).get_mapped_range();
    let mut bytes =
        Vec::with_capacity(layout.unpadded_bytes_per_row as usize * layout.height as usize);
    for row in mapped.chunks_exact(layout.padded_bytes_per_row as usize) {
        bytes.extend_from_slice(&row[..layout.unpadded_bytes_per_row as usize]);
    }
    bytes
}

fn decode_depth(bytes: Vec<u8>) -> Vec<f32> {
    bytes
        .chunks_exact(4)
        .map(|word| f32::from_le_bytes(word.try_into().expect("four-byte depth texel")))
        .collect()
}

fn materially_changed_pixels(first: &[u8], second: &[u8]) -> usize {
    assert_eq!(first.len(), second.len());
    first
        .chunks_exact(4)
        .zip(second.chunks_exact(4))
        .filter(|(first, second)| {
            first
                .iter()
                .zip(second.iter())
                .take(3)
                .map(|(first, second)| first.abs_diff(*second))
                .max()
                .is_some_and(|difference| difference >= 3)
        })
        .count()
}

fn assert_bounded_change(label: &str, changed: usize, extent: Extent) {
    let total = extent.pixel_count();
    assert!(
        changed >= 64,
        "{label} changed only {changed}/{total} pixels"
    );
    assert!(
        changed < total * 9 / 10,
        "{label} unexpectedly changed {changed}/{total} pixels"
    );
}

fn assert_geometry_depth(depth: &[f32], extent: Extent) {
    assert_eq!(depth.len(), extent.pixel_count());
    assert!(
        depth
            .iter()
            .all(|value| value.is_finite() && (0.0..=1.0).contains(value)),
        "Depth32Float readback contained a nonfinite or out-of-range value"
    );
    let geometry_pixels = depth.iter().filter(|value| **value < 0.999_999).count();
    assert!(
        geometry_pixels >= 64,
        "only {geometry_pixels} depth texels were closer than the clear value"
    );
    assert!(
        geometry_pixels < extent.pixel_count() * 9 / 10,
        "geometry depth unexpectedly covered the entire target"
    );
}

#[derive(Debug, PartialEq)]
struct MeshSnapshot {
    id: MeshId,
    display_name: String,
    triangle_count: usize,
    expanded_bytes: usize,
    visible: bool,
    selected: bool,
    base_color: [f32; 4],
    bounds: ([f32; 3], [f32; 3]),
}

fn scene_snapshot(viewport: &WgpuViewport) -> Vec<MeshSnapshot> {
    viewport
        .meshes()
        .map(|mesh| MeshSnapshot {
            id: mesh.id(),
            display_name: mesh.display_name().to_owned(),
            triangle_count: mesh.triangle_count(),
            expanded_bytes: mesh.expanded_byte_count(),
            visible: mesh.visible(),
            selected: mesh.selected(),
            base_color: mesh.base_color(),
            bounds: mesh.bounds(),
        })
        .collect()
}

fn write_selection_evidence(capture: &Capture, extent: Extent) {
    assert_eq!(capture.rgba.len(), extent.pixel_count() * 4);
    let evidence_path = evidence_path();
    fs::create_dir_all(
        evidence_path
            .parent()
            .expect("evidence path has a parent directory"),
    )
    .expect("create ignored viewport evidence directory");
    let mut ppm = format!("P6\n{} {}\n255\n", extent.width, extent.height).into_bytes();
    for pixel in capture.rgba.chunks_exact(4) {
        ppm.extend_from_slice(&pixel[..3]);
    }
    fs::write(&evidence_path, ppm).expect("write deterministic selected-scene PPM evidence");
    eprintln!("wrote viewport evidence: {}", evidence_path.display());
}

fn evidence_path() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../target/viewport-evidence/pi5-case-selection.ppm")
}
