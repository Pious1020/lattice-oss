#![cfg(all(feature = "egui", any(target_os = "macos", target_os = "windows")))]

use std::sync::mpsc;

use egui::epaint::{ClippedPrimitive, PaintCallbackInfo, Primitive};
use egui::{Pos2, Rect, Vec2};
use egui_wgpu::{Renderer, RendererOptions, ScreenDescriptor};
use lattice_viewport::{
    DeviceHealth, EguiWgpuViewport, RenderTargetSpec, ReplacementCameraPolicy, ReplacementOutcome,
    ReplacementQueueOutcome, WgpuFrameStatus, WgpuViewport, WgpuViewportError, prepare_stl,
};

const COLOR_FORMAT: wgpu::TextureFormat = wgpu::TextureFormat::Rgba8Unorm;
const DEPTH_FORMAT: wgpu::TextureFormat = wgpu::TextureFormat::Depth24Plus;
const CLEAR_PIXEL: [u8; 4] = [255, 0, 255, 255];
const MINIMAL_STL: &[u8] = br#"solid callback
facet normal 0 0 1
  outer loop
    vertex -1 -1 0
    vertex 1 -1 0
    vertex 0 1 0
  endloop
endfacet
endsolid callback
"#;

#[test]
fn actual_egui_renderer_honors_callback_rect_ordering_dpi_and_result_handoff() {
    let gpu = TestGpu::request();
    let target = RenderTargetSpec::eframe(COLOR_FORMAT);
    assert_eq!(target.depth_format, DEPTH_FORMAT);
    assert_eq!(target.sample_count, 1);

    let viewport = WgpuViewport::new(
        &gpu.adapter,
        &gpu.device,
        &gpu.queue,
        target,
        gpu.health.clone(),
    )
    .expect("construct the eframe-compatible viewport on a real adapter");
    let viewport = EguiWgpuViewport::new(viewport);
    assert_eq!(
        viewport.with_viewport(WgpuViewport::target_spec),
        RenderTargetSpec::eframe(COLOR_FORMAT)
    );

    // Eframe's `multisampling = 0` produces a one-sample render target. Its depth_buffer = 24
    // produces Depth24Plus. Building egui's real renderer with those exact attachments makes a
    // pipeline/pass mismatch in either adapter fail as a wgpu validation error.
    let mut renderer = Renderer::new(
        &gpu.device,
        COLOR_FORMAT,
        RendererOptions {
            msaa_samples: 1,
            depth_stencil_format: Some(DEPTH_FORMAT),
            dithering: false,
            predictable_texture_filtering: true,
        },
    );

    let screen = ScreenDescriptor {
        size_in_pixels: [431, 317],
        pixels_per_point: 1.75,
    };
    let screen_points = Vec2::new(
        screen.size_in_pixels[0] as f32 / screen.pixels_per_point,
        screen.size_in_pixels[1] as f32 / screen.pixels_per_point,
    );
    let clip_rect = Rect::from_min_size(Pos2::ZERO, screen_points);
    let rect = Rect::from_min_max(Pos2::new(13.2, 19.4), Pos2::new(184.6, 141.2));
    assert_ne!(
        rect, clip_rect,
        "the contract needs an embedded, non-window rect"
    );

    let callback = viewport.paint_callback(rect);
    assert_eq!(callback.rect, rect);
    assert!(
        callback
            .callback
            .downcast_ref::<egui_wgpu::Callback>()
            .is_some(),
        "paint_callback must return the concrete callback type recognized by egui-wgpu 0.33.3"
    );
    let paint_jobs = [ClippedPrimitive {
        clip_rect,
        primitive: Primitive::Callback(callback),
    }];

    // Paint without the callback's prepare phase. The adapter must decline to record, leaving the
    // clear color untouched and no result to hand to the application.
    assert!(viewport.with_viewport_mut(WgpuViewport::take_redraw_request));
    assert!(!viewport.with_viewport_mut(WgpuViewport::take_redraw_request));
    let unprepared = capture_frame(&gpu, &mut renderer, &paint_jobs, &screen, false, false);
    assert_clear(&unprepared);
    assert!(viewport.take_prepare_result().is_none());

    // `Renderer::update_buffers` invokes the callback's actual prepare/finish_prepare sequence;
    // `Renderer::render` then invokes paint in the same way eframe does.
    let prepared = capture_frame(&gpu, &mut renderer, &paint_jobs, &screen, true, false);
    let outcome = viewport
        .take_prepare_result()
        .expect("callback prepare publishes exactly one result")
        .expect("healthy callback preparation succeeds");
    assert_eq!(outcome.frame, WgpuFrameStatus::Ready);
    assert!(outcome.replacement.is_none());
    assert!(viewport.take_prepare_result().is_none());

    let metrics = viewport.with_viewport(WgpuViewport::metrics);
    assert_f32_eq(metrics.width_points(), rect.width());
    assert_f32_eq(metrics.height_points(), rect.height());
    assert_f32_eq(metrics.pixels_per_point(), screen.pixels_per_point);

    let expected_pixels = PaintCallbackInfo {
        viewport: rect,
        clip_rect,
        pixels_per_point: screen.pixels_per_point,
        screen_size_px: screen.size_in_pixels,
    }
    .viewport_in_pixels();
    assert_eq!(expected_pixels.left_px, 23);
    assert_eq!(expected_pixels.top_px, 34);
    assert_eq!(expected_pixels.width_px, 300);
    assert_eq!(expected_pixels.height_px, 213);
    assert_only_rounded_viewport_was_painted(
        &prepared,
        screen.size_in_pixels,
        expected_pixels.left_px as u32,
        expected_pixels.top_px as u32,
        expected_pixels.width_px as u32,
        expected_pixels.height_px as u32,
    );

    // A changed logical/physical extent is demand-driven repaint work. Consuming it is one-shot;
    // the callback never self-polls while the same metrics remain stable.
    assert!(viewport.with_viewport(WgpuViewport::needs_redraw));
    assert!(viewport.with_viewport_mut(WgpuViewport::take_redraw_request));
    assert!(!viewport.with_viewport_mut(WgpuViewport::take_redraw_request));

    // The paint permit is consumed. Re-rendering the same paint job without another prepare must
    // not record a second viewport draw.
    let reused_without_prepare =
        capture_frame(&gpu, &mut renderer, &paint_jobs, &screen, false, false);
    assert_clear(&reused_without_prepare);
    assert!(viewport.take_prepare_result().is_none());

    let queued = viewport.with_viewport_mut(|viewport| {
        let token = viewport
            .begin_replacement()
            .expect("callback replacement token");
        viewport.queue_replacement(
            token,
            [prepare_stl("callback-triangle.stl", MINIMAL_STL).unwrap()],
            ReplacementCameraPolicy::Fit,
        )
    });
    assert_eq!(queued, ReplacementQueueOutcome::Queued);
    let applied_callback = viewport.paint_callback(rect);
    let applied_jobs = [ClippedPrimitive {
        clip_rect,
        primitive: Primitive::Callback(applied_callback),
    }];
    let applied_frame = capture_frame(&gpu, &mut renderer, &applied_jobs, &screen, true, false);
    let applied = viewport
        .take_prepare_result()
        .expect("replacement callback publishes preparation truth")
        .expect("replacement callback preparation succeeds");
    assert!(matches!(
        applied.replacement,
        Some(Ok(ReplacementOutcome::Applied))
    ));
    assert!(viewport.take_paint_error().is_none());
    assert_ne!(applied_frame, prepared);
    assert!(viewport.with_viewport_mut(WgpuViewport::take_redraw_request));
    assert!(!viewport.with_viewport_mut(WgpuViewport::take_redraw_request));

    // Poisoning a host mutation does not strand the viewport lock. A fresh per-frame callback
    // still prepares and paints, while unchanged metrics do not synthesize perpetual repaint.
    let poisoned = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        viewport.with_viewport_mut::<()>(|_| panic!("intentional viewport lock poison"));
    }));
    assert!(poisoned.is_err());
    assert_eq!(
        viewport.with_viewport(WgpuViewport::target_spec),
        RenderTargetSpec::eframe(COLOR_FORMAT)
    );

    let next_callback = viewport.paint_callback(rect);
    let next_jobs = [ClippedPrimitive {
        clip_rect,
        primitive: Primitive::Callback(next_callback),
    }];
    let next_frame = capture_frame(&gpu, &mut renderer, &next_jobs, &screen, true, false);
    assert_eq!(next_frame, applied_frame);
    let next_outcome = viewport
        .take_prepare_result()
        .expect("the fresh callback publishes its prepare result")
        .expect("poison recovery preserves callback preparation");
    assert_eq!(next_outcome.frame, WgpuFrameStatus::Ready);
    assert!(!viewport.with_viewport(WgpuViewport::needs_redraw));

    // A failure arising after a successful prepare must be reported separately and cannot erase
    // the transaction result that the application uses for artifact/version truth.
    let final_token = viewport.with_viewport_mut(|viewport| {
        viewport
            .begin_replacement()
            .expect("post-prepare failure replacement token")
    });
    assert_eq!(
        viewport.with_viewport_mut(|viewport| viewport.queue_replacement(
            final_token,
            [prepare_stl("second-callback-triangle.stl", MINIMAL_STL).unwrap()],
            ReplacementCameraPolicy::Fit,
        )),
        ReplacementQueueOutcome::Queued
    );
    let final_callback = viewport.paint_callback(rect);
    let final_jobs = [ClippedPrimitive {
        clip_rect,
        primitive: Primitive::Callback(final_callback),
    }];
    let _failed_paint = capture_frame(&gpu, &mut renderer, &final_jobs, &screen, true, true);
    let final_prepare = viewport
        .take_prepare_result()
        .expect("post-prepare failure still retains preparation result")
        .expect("preparation completed before the injected device failure");
    assert!(matches!(
        final_prepare.replacement,
        Some(Ok(ReplacementOutcome::Applied))
    ));
    assert!(matches!(
        viewport.take_paint_error(),
        Some(WgpuViewportError::OutOfMemory {
            stage: "render-pass recording"
        })
    ));
}

struct TestGpu {
    _instance: wgpu::Instance,
    adapter: wgpu::Adapter,
    device: wgpu::Device,
    queue: wgpu::Queue,
    health: DeviceHealth,
}

impl TestGpu {
    fn request() -> Self {
        let instance = wgpu::Instance::new(&wgpu::InstanceDescriptor {
            backends: requested_backends(),
            ..Default::default()
        });
        let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
            power_preference: wgpu::PowerPreference::LowPower,
            force_fallback_adapter: false,
            compatible_surface: None,
        }))
        .expect("a real in-scope GPU adapter is required for the egui callback contract test");
        assert_backend_is_in_scope(adapter.get_info().backend);

        let (device, queue) = pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
            label: Some("lattice egui callback contract"),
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

        Self {
            _instance: instance,
            adapter,
            device,
            queue,
            health,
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

fn capture_frame(
    gpu: &TestGpu,
    renderer: &mut Renderer,
    paint_jobs: &[ClippedPrimitive],
    screen: &ScreenDescriptor,
    prepare: bool,
    report_oom_before_render: bool,
) -> Vec<u8> {
    let size = wgpu::Extent3d {
        width: screen.size_in_pixels[0],
        height: screen.size_in_pixels[1],
        depth_or_array_layers: 1,
    };
    let color = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice egui callback color"),
        size,
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: COLOR_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT | wgpu::TextureUsages::COPY_SRC,
        view_formats: &[],
    });
    let depth = gpu.device.create_texture(&wgpu::TextureDescriptor {
        label: Some("lattice egui callback depth"),
        size,
        mip_level_count: 1,
        sample_count: 1,
        dimension: wgpu::TextureDimension::D2,
        format: DEPTH_FORMAT,
        usage: wgpu::TextureUsages::RENDER_ATTACHMENT,
        view_formats: &[],
    });
    let color_view = color.create_view(&wgpu::TextureViewDescriptor::default());
    let depth_view = depth.create_view(&wgpu::TextureViewDescriptor::default());
    let mut encoder = gpu
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor {
            label: Some("lattice egui callback encoder"),
        });
    let mut callback_buffers = if prepare {
        renderer.update_buffers(&gpu.device, &gpu.queue, &mut encoder, paint_jobs, screen)
    } else {
        Vec::new()
    };
    assert!(
        callback_buffers.is_empty(),
        "viewport preparation writes shared resources but returns no private submissions"
    );
    if report_oom_before_render {
        gpu.health.report_out_of_memory();
    }

    {
        let render_pass = encoder.begin_render_pass(&wgpu::RenderPassDescriptor {
            label: Some("lattice egui callback render pass"),
            color_attachments: &[Some(wgpu::RenderPassColorAttachment {
                view: &color_view,
                resolve_target: None,
                ops: wgpu::Operations {
                    load: wgpu::LoadOp::Clear(wgpu::Color {
                        r: 1.0,
                        g: 0.0,
                        b: 1.0,
                        a: 1.0,
                    }),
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
        let mut render_pass = render_pass.forget_lifetime();
        renderer.render(&mut render_pass, paint_jobs, screen);
    }

    let layout = ReadbackLayout::new(size.width, size.height);
    let readback = gpu.device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("lattice egui callback readback"),
        size: layout.buffer_size(),
        usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
        mapped_at_creation: false,
    });
    encoder.copy_texture_to_buffer(
        color.as_image_copy(),
        wgpu::TexelCopyBufferInfo {
            buffer: &readback,
            layout: layout.copy_layout(),
        },
        size,
    );
    callback_buffers.push(encoder.finish());
    gpu.queue.submit(callback_buffers);

    let (sender, receiver) = mpsc::sync_channel(1);
    readback
        .slice(..)
        .map_async(wgpu::MapMode::Read, move |result| {
            sender.send(result).expect("return color mapping result");
        });
    gpu.device
        .poll(wgpu::PollType::wait_indefinitely())
        .expect("wait for callback rendering and readback");
    receiver
        .recv()
        .expect("receive color mapping result")
        .expect("map callback color readback");

    let mapped = readback.slice(..).get_mapped_range();
    let mut pixels = Vec::with_capacity(size.width as usize * size.height as usize * 4);
    for row in mapped.chunks_exact(layout.padded_bytes_per_row as usize) {
        pixels.extend_from_slice(&row[..layout.unpadded_bytes_per_row as usize]);
    }
    drop(mapped);
    readback.unmap();
    pixels
}

#[derive(Clone, Copy)]
struct ReadbackLayout {
    padded_bytes_per_row: u32,
    unpadded_bytes_per_row: u32,
    height: u32,
}

impl ReadbackLayout {
    fn new(width: u32, height: u32) -> Self {
        let unpadded_bytes_per_row = width.checked_mul(4).expect("test row size fits u32");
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

fn assert_clear(pixels: &[u8]) {
    assert!(
        pixels.chunks_exact(4).all(|pixel| pixel == CLEAR_PIXEL),
        "an unprepared callback must not modify the render target"
    );
}

fn assert_only_rounded_viewport_was_painted(
    pixels: &[u8],
    screen: [u32; 2],
    left: u32,
    top: u32,
    width: u32,
    height: u32,
) {
    let right = left + width;
    let bottom = top + height;
    let mut changed = 0_usize;
    for y in 0..screen[1] {
        for x in 0..screen[0] {
            let offset = (y as usize * screen[0] as usize + x as usize) * 4;
            let was_painted = pixels[offset..offset + 4] != CLEAR_PIXEL;
            let expected = x >= left && x < right && y >= top && y < bottom;
            assert_eq!(
                was_painted, expected,
                "callback coverage differs from egui's rounded viewport at ({x}, {y})"
            );
            changed += usize::from(was_painted);
        }
    }
    assert_eq!(changed, width as usize * height as usize);
}

fn assert_f32_eq(actual: f32, expected: f32) {
    assert!(
        (actual - expected).abs() <= f32::EPSILON * expected.abs().max(1.0) * 4.0,
        "expected {expected}, got {actual}"
    );
}
