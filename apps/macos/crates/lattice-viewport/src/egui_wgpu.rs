use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

use egui_wgpu::{CallbackResources, CallbackTrait, ScreenDescriptor};

use crate::{
    PhysicalViewport, ViewportMetrics, WgpuPrepareOutcome, WgpuViewport, WgpuViewportError,
};

struct EguiViewportState {
    viewport: Mutex<WgpuViewport>,
    last_prepare: Mutex<Option<Result<WgpuPrepareOutcome, WgpuViewportError>>>,
    last_paint_error: Mutex<Option<WgpuViewportError>>,
}

/// Cloneable application handle for one wgpu viewport embedded in egui.
///
/// The host mutates scene state through [`Self::with_viewport_mut`], adds exactly one
/// [`Self::paint_callback`] for the allocated Stage rectangle, then drains
/// [`Self::take_prepare_result`] for replacement/error truth and repaint decisions.
#[derive(Clone)]
pub struct EguiWgpuViewport {
    state: Arc<EguiViewportState>,
}

impl std::fmt::Debug for EguiWgpuViewport {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        formatter
            .debug_struct("EguiWgpuViewport")
            .field("viewport", &*lock_recover(&self.state.viewport))
            .finish_non_exhaustive()
    }
}

impl EguiWgpuViewport {
    #[must_use]
    pub fn new(viewport: WgpuViewport) -> Self {
        Self {
            state: Arc::new(EguiViewportState {
                viewport: Mutex::new(viewport),
                last_prepare: Mutex::new(None),
                last_paint_error: Mutex::new(None),
            }),
        }
    }

    pub fn with_viewport<R>(&self, read: impl FnOnce(&WgpuViewport) -> R) -> R {
        read(&lock_recover(&self.state.viewport))
    }

    pub fn with_viewport_mut<R>(&self, mutate: impl FnOnce(&mut WgpuViewport) -> R) -> R {
        mutate(&mut lock_recover(&self.state.viewport))
    }

    /// Creates the official egui-wgpu custom paint callback for one allocated viewport rect.
    #[must_use]
    pub fn paint_callback(&self, rect: egui::Rect) -> egui::PaintCallback {
        egui_wgpu::Callback::new_paint_callback(
            rect,
            ViewportCallback {
                state: Arc::clone(&self.state),
                rect,
                prepared_to_paint: AtomicBool::new(false),
            },
        )
    }

    /// Takes the most recent callback preparation result. Replacement-specific admission or GPU
    /// staging errors are nested in a successful `WgpuPrepareOutcome` because the prior scene was
    /// preserved and prepared for drawing.
    pub fn take_prepare_result(&self) -> Option<Result<WgpuPrepareOutcome, WgpuViewportError>> {
        lock_recover(&self.state.last_prepare).take()
    }

    /// Takes an error raised while recording the paint pass. This is separate from preparation so
    /// a device failure after an applied replacement can never erase that transaction result.
    pub fn take_paint_error(&self) -> Option<WgpuViewportError> {
        lock_recover(&self.state.last_paint_error).take()
    }
}

struct ViewportCallback {
    state: Arc<EguiViewportState>,
    rect: egui::Rect,
    prepared_to_paint: AtomicBool,
}

impl CallbackTrait for ViewportCallback {
    fn prepare(
        &self,
        _device: &wgpu::Device,
        _queue: &wgpu::Queue,
        screen: &ScreenDescriptor,
        _egui_encoder: &mut wgpu::CommandEncoder,
        _callback_resources: &mut CallbackResources,
    ) -> Vec<wgpu::CommandBuffer> {
        let result = prepare_rect(&self.state.viewport, self.rect, screen);
        self.prepared_to_paint.store(
            result
                .as_ref()
                .is_ok_and(|outcome| outcome.frame == crate::WgpuFrameStatus::Ready),
            Ordering::Release,
        );
        *lock_recover(&self.state.last_prepare) = Some(result);
        Vec::new()
    }

    fn paint(
        &self,
        _info: egui::PaintCallbackInfo,
        render_pass: &mut wgpu::RenderPass<'static>,
        _callback_resources: &CallbackResources,
    ) {
        // Egui's contract is prepare -> finish_prepare -> paint. Consume the permit so a reused
        // paint job cannot record twice without another matching prepare call. The application
        // still adds exactly one freshly-created callback for this viewport in each visible frame.
        if !self.prepared_to_paint.swap(false, Ordering::AcqRel) {
            return;
        }
        if let Err(error) = lock_recover(&self.state.viewport).paint_into_pass(render_pass) {
            *lock_recover(&self.state.last_paint_error) = Some(error);
        }
    }
}

fn prepare_rect(
    viewport: &Mutex<WgpuViewport>,
    rect: egui::Rect,
    screen: &ScreenDescriptor,
) -> Result<WgpuPrepareOutcome, WgpuViewportError> {
    let info = egui::PaintCallbackInfo {
        viewport: rect,
        clip_rect: rect,
        pixels_per_point: screen.pixels_per_point,
        screen_size_px: screen.size_in_pixels,
    };
    let pixels = info.viewport_in_pixels();
    let width_points = rect.width().max(0.0);
    let height_points = rect.height().max(0.0);
    let metrics = ViewportMetrics::new(width_points, height_points, screen.pixels_per_point)?;
    let physical = PhysicalViewport::new(
        u32::try_from(pixels.width_px).map_err(|_| WgpuViewportError::ViewportMetricsMismatch)?,
        u32::try_from(pixels.height_px).map_err(|_| WgpuViewportError::ViewportMetricsMismatch)?,
        screen.pixels_per_point,
    )?;
    lock_recover(viewport).prepare(metrics, physical)
}

fn lock_recover<T>(mutex: &Mutex<T>) -> MutexGuard<'_, T> {
    mutex
        .lock()
        .unwrap_or_else(|poisoned| poisoned.into_inner())
}

#[allow(dead_code)]
fn assert_egui_adapter_is_send_and_sync() {
    fn assert_traits<T: Send + Sync>() {}
    assert_traits::<EguiWgpuViewport>();
    assert_traits::<ViewportCallback>();
}
