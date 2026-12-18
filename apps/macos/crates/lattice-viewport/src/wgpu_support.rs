use std::sync::Arc;
use std::sync::atomic::{AtomicU8, Ordering};

use wgpu::{AdapterInfo, Backend, DeviceLostReason, DeviceType, SurfaceError, TextureFormat};

use crate::{MAX_VIEWPORT_PIXELS_PER_POINT, MIN_VIEWPORT_PIXELS_PER_POINT};

/// Safe, bounded adapter information suitable for Lattice's Testing page.
///
/// Driver strings and arbitrary debug output are deliberately excluded because they can contain
/// unstable or machine-specific details.
#[derive(Clone, Debug, Eq, PartialEq)]
pub struct AdapterDiagnostics {
    pub backend: GraphicsBackend,
    pub device_class: GraphicsDeviceClass,
    pub vendor_id: u32,
    pub device_id: u32,
    pub label: Option<String>,
}

impl AdapterDiagnostics {
    #[must_use]
    pub fn from_info(info: &AdapterInfo) -> Self {
        Self {
            backend: GraphicsBackend::from(info.backend),
            device_class: GraphicsDeviceClass::from(info.device_type),
            vendor_id: info.vendor,
            device_id: info.device,
            label: sanitized_adapter_label(&info.name),
        }
    }
}

/// The graphics API actually selected by wgpu.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub enum GraphicsBackend {
    DirectX12,
    Vulkan,
    Metal,
    OpenGl,
    BrowserWebGpu,
    Noop,
}

impl From<Backend> for GraphicsBackend {
    fn from(value: Backend) -> Self {
        match value {
            Backend::Dx12 => Self::DirectX12,
            Backend::Vulkan => Self::Vulkan,
            Backend::Metal => Self::Metal,
            Backend::Gl => Self::OpenGl,
            Backend::BrowserWebGpu => Self::BrowserWebGpu,
            Backend::Noop => Self::Noop,
        }
    }
}

/// Coarse adapter class, excluding mutable driver details.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub enum GraphicsDeviceClass {
    Discrete,
    Integrated,
    Virtual,
    Cpu,
    Other,
}

impl From<DeviceType> for GraphicsDeviceClass {
    fn from(value: DeviceType) -> Self {
        match value {
            DeviceType::DiscreteGpu => Self::Discrete,
            DeviceType::IntegratedGpu => Self::Integrated,
            DeviceType::VirtualGpu => Self::Virtual,
            DeviceType::Cpu => Self::Cpu,
            DeviceType::Other => Self::Other,
        }
    }
}

/// Render-target properties that must match the caller-owned render pass.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct RenderTargetSpec {
    pub color_format: TextureFormat,
    pub depth_format: TextureFormat,
    pub sample_count: u32,
}

/// Wireframe path used by the production renderer.
///
/// Expanded STL vertices provide one barycentric corner per triangle, so this path works without
/// requesting `POLYGON_MODE_LINE` from eframe's shared device.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum WireframeStrategy {
    BarycentricShader,
}

impl WireframeStrategy {
    #[must_use]
    pub const fn required_device_features(self) -> wgpu::Features {
        match self {
            Self::BarycentricShader => wgpu::Features::empty(),
        }
    }
}

impl RenderTargetSpec {
    /// Eframe 0.33.3-compatible target with `NativeOptions.depth_buffer = 24` and no MSAA.
    #[must_use]
    pub const fn eframe(color_format: TextureFormat) -> Self {
        Self {
            color_format,
            depth_format: TextureFormat::Depth24Plus,
            sample_count: 1,
        }
    }
}

/// Caller-owned surface/device action recommended for a failed frame.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum GraphicsRecovery {
    /// Preserve scene/camera and do not configure or paint until extent becomes nonzero.
    SuspendZeroSize,
    /// Skip this frame and request a later repaint.
    RetryLater,
    /// Reconfigure the existing surface, then skip this frame.
    ReconfigureSurface,
    /// Rebuild the shared eframe graphics state or terminate if rebuilding is unavailable.
    RebuildGraphics,
    /// Stop retrying and request orderly shutdown/restart because allocation cannot continue.
    FatalOutOfMemory,
}

/// Pure surface-error mapping. `repeated` is the number of immediately preceding failures of the
/// same class, allowing hosts to avoid an unbounded reconfigure loop.
#[must_use]
pub fn classify_surface_error(error: &SurfaceError, repeated: u8) -> GraphicsRecovery {
    match error {
        SurfaceError::Timeout if repeated < 2 => GraphicsRecovery::RetryLater,
        SurfaceError::Timeout => GraphicsRecovery::RebuildGraphics,
        SurfaceError::Outdated if repeated == 0 => GraphicsRecovery::ReconfigureSurface,
        SurfaceError::Outdated => GraphicsRecovery::RebuildGraphics,
        SurfaceError::Lost if repeated == 0 => GraphicsRecovery::ReconfigureSurface,
        SurfaceError::Lost => GraphicsRecovery::RebuildGraphics,
        SurfaceError::OutOfMemory => GraphicsRecovery::FatalOutOfMemory,
        SurfaceError::Other if repeated == 0 => GraphicsRecovery::ReconfigureSurface,
        SurfaceError::Other => GraphicsRecovery::RebuildGraphics,
    }
}

/// Explicit physical render extent and DPI mapping supplied by the host.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct PhysicalViewport {
    width: u32,
    height: u32,
    pixels_per_point: f32,
}

impl PhysicalViewport {
    pub fn new(width: u32, height: u32, pixels_per_point: f32) -> Result<Self, ViewportSizeError> {
        if !pixels_per_point.is_finite()
            || !(MIN_VIEWPORT_PIXELS_PER_POINT..=MAX_VIEWPORT_PIXELS_PER_POINT)
                .contains(&pixels_per_point)
        {
            return Err(ViewportSizeError::InvalidPixelsPerPoint);
        }
        Ok(Self {
            width,
            height,
            pixels_per_point,
        })
    }

    #[must_use]
    pub const fn width(self) -> u32 {
        self.width
    }

    #[must_use]
    pub const fn height(self) -> u32 {
        self.height
    }

    #[must_use]
    pub const fn pixels_per_point(self) -> f32 {
        self.pixels_per_point
    }

    #[must_use]
    pub const fn is_suspended(self) -> bool {
        self.width == 0 || self.height == 0
    }

    #[must_use]
    pub fn logical_size_points(self) -> [f32; 2] {
        [
            self.width as f32 / self.pixels_per_point,
            self.height as f32 / self.pixels_per_point,
        ]
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, thiserror::Error)]
pub enum ViewportSizeError {
    #[error("pixels per point must be finite and within the supported range [1/64, 64]")]
    InvalidPixelsPerPoint,
}

/// Shared device health fed by the application-owned wgpu callbacks.
///
/// The viewport never installs global handlers on eframe's shared device. Cloning this handle is
/// cheap and gives the host callback and renderer a deterministic, allocation-free signal.
#[derive(Clone, Debug, Default)]
pub struct DeviceHealth(Arc<AtomicU8>);

impl DeviceHealth {
    #[must_use]
    pub fn status(&self) -> DeviceHealthStatus {
        DeviceHealthStatus::from_u8(self.0.load(Ordering::Acquire))
    }

    pub fn report_device_lost(&self, reason: DeviceLostReason) {
        let status = match reason {
            DeviceLostReason::Unknown => DeviceHealthStatus::Lost,
            DeviceLostReason::Destroyed => DeviceHealthStatus::Destroyed,
        };
        self.store_max(status);
    }

    pub fn report_out_of_memory(&self) {
        self.store_max(DeviceHealthStatus::OutOfMemory);
    }

    /// Records an error received by the application's one shared uncaptured-error handler.
    ///
    /// The viewport deliberately does not replace the handler on a caller-owned device. The host
    /// must install one handler before constructing a viewport and forward every `wgpu::Error`
    /// here. Only its class is retained; driver-provided descriptions are never stored.
    pub fn report_uncaptured_error(&self, error: &wgpu::Error) {
        let status = match error {
            wgpu::Error::Validation { .. } => DeviceHealthStatus::Validation,
            wgpu::Error::Internal { .. } => DeviceHealthStatus::Internal,
            wgpu::Error::OutOfMemory { .. } => DeviceHealthStatus::OutOfMemory,
        };
        self.store_max(status);
    }

    /// Builds the callback the application installs once with
    /// [`wgpu::Device::on_uncaptured_error`].
    #[must_use]
    pub fn uncaptured_error_handler(
        &self,
        notify_host: impl Fn() + Send + Sync + 'static,
    ) -> Arc<dyn wgpu::UncapturedErrorHandler> {
        let health = self.clone();
        Arc::new(move |error| {
            health.report_uncaptured_error(&error);
            notify_host();
        })
    }

    /// Builds the callback the application installs once with
    /// [`wgpu::Device::set_device_lost_callback`]. Driver text is deliberately discarded.
    pub fn device_lost_callback(
        &self,
        notify_host: impl Fn() + Send + Sync + 'static,
    ) -> Box<dyn Fn(DeviceLostReason, String) + Send + 'static> {
        let health = self.clone();
        Box::new(move |reason, _message| {
            health.report_device_lost(reason);
            notify_host();
        })
    }

    fn store_max(&self, status: DeviceHealthStatus) {
        self.0.fetch_max(status as u8, Ordering::AcqRel);
    }
}

/// Ordered by severity so concurrent reports cannot accidentally make health look better.
#[derive(Clone, Copy, Debug, Default, Eq, Ord, PartialEq, PartialOrd)]
#[repr(u8)]
pub enum DeviceHealthStatus {
    #[default]
    Healthy = 0,
    Destroyed = 1,
    Validation = 2,
    Internal = 3,
    Lost = 4,
    OutOfMemory = 5,
}

impl DeviceHealthStatus {
    fn from_u8(value: u8) -> Self {
        match value {
            0 => Self::Healthy,
            1 => Self::Destroyed,
            2 => Self::Validation,
            3 => Self::Internal,
            4 => Self::Lost,
            _ => Self::OutOfMemory,
        }
    }

    #[must_use]
    pub const fn recovery(self) -> Option<GraphicsRecovery> {
        match self {
            Self::Healthy => None,
            Self::Destroyed | Self::Validation | Self::Internal | Self::Lost => {
                Some(GraphicsRecovery::RebuildGraphics)
            }
            Self::OutOfMemory => Some(GraphicsRecovery::FatalOutOfMemory),
        }
    }
}

fn sanitized_adapter_label(raw: &str) -> Option<String> {
    const MAX_CHARS: usize = 96;
    let mut output = String::with_capacity(raw.len().min(MAX_CHARS));
    let mut previous_space = false;
    for character in raw.chars().take(MAX_CHARS) {
        let safe = character.is_ascii_alphanumeric() || matches!(character, ' ' | '-' | '_' | '.');
        let mapped = if safe { character } else { ' ' };
        if mapped == ' ' {
            if previous_space {
                continue;
            }
            previous_space = true;
        } else {
            previous_space = false;
        }
        output.push(mapped);
    }
    let trimmed = output.trim();
    (!trimmed.is_empty()).then(|| trimmed.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn recovery_mapping_is_bounded_and_oom_is_fatal() {
        assert_eq!(
            classify_surface_error(&SurfaceError::Timeout, 1),
            GraphicsRecovery::RetryLater
        );
        assert_eq!(
            classify_surface_error(&SurfaceError::Timeout, 2),
            GraphicsRecovery::RebuildGraphics
        );
        assert_eq!(
            classify_surface_error(&SurfaceError::Outdated, 0),
            GraphicsRecovery::ReconfigureSurface
        );
        assert_eq!(
            classify_surface_error(&SurfaceError::Outdated, 1),
            GraphicsRecovery::RebuildGraphics
        );
        assert_eq!(
            classify_surface_error(&SurfaceError::Lost, 0),
            GraphicsRecovery::ReconfigureSurface
        );
        assert_eq!(
            classify_surface_error(&SurfaceError::Lost, 1),
            GraphicsRecovery::RebuildGraphics
        );
        assert_eq!(
            classify_surface_error(&SurfaceError::OutOfMemory, 0),
            GraphicsRecovery::FatalOutOfMemory
        );
        assert_eq!(
            classify_surface_error(&SurfaceError::Other, 1),
            GraphicsRecovery::RebuildGraphics
        );
    }

    #[test]
    fn physical_viewport_separates_pixels_points_and_zero_size() {
        let extent = PhysicalViewport::new(1200, 900, 1.5).expect("valid extent");
        assert_eq!(extent.width(), 1200);
        assert_eq!(extent.height(), 900);
        assert_eq!(extent.pixels_per_point(), 1.5);
        assert_eq!(extent.logical_size_points(), [800.0, 600.0]);
        assert!(!extent.is_suspended());
        assert!(PhysicalViewport::new(0, 900, 2.0).unwrap().is_suspended());
        assert_eq!(
            PhysicalViewport::new(1, 1, f32::NAN),
            Err(ViewportSizeError::InvalidPixelsPerPoint)
        );
        assert_eq!(
            PhysicalViewport::new(1, 1, f32::from_bits(1)),
            Err(ViewportSizeError::InvalidPixelsPerPoint)
        );
    }

    #[test]
    fn diagnostics_omit_driver_strings_and_sanitize_the_label() {
        let info = AdapterInfo {
            name: "  Example\\GPU / user:path\nname  ".into(),
            vendor: 0x1234,
            device: 0x5678,
            device_type: DeviceType::DiscreteGpu,
            driver: "/fixture-root/private-driver".into(),
            driver_info: "C:\\private\\driver-info".into(),
            backend: Backend::Dx12,
        };
        let diagnostics = AdapterDiagnostics::from_info(&info);
        assert_eq!(diagnostics.backend, GraphicsBackend::DirectX12);
        assert_eq!(diagnostics.device_class, GraphicsDeviceClass::Discrete);
        assert_eq!(diagnostics.vendor_id, 0x1234);
        assert_eq!(diagnostics.device_id, 0x5678);
        assert_eq!(
            diagnostics.label.as_deref(),
            Some("Example GPU user path name")
        );
        let shown = format!("{diagnostics:?}");
        assert!(!shown.contains("fixture-root"));
        assert!(!shown.contains("private-driver"));
    }

    #[test]
    fn device_health_only_moves_toward_more_severe_states() {
        let health = DeviceHealth::default();
        assert_eq!(health.status(), DeviceHealthStatus::Healthy);
        health.report_device_lost(DeviceLostReason::Destroyed);
        assert_eq!(health.status(), DeviceHealthStatus::Destroyed);
        assert_eq!(
            health.status().recovery(),
            Some(GraphicsRecovery::RebuildGraphics)
        );
        health.report_device_lost(DeviceLostReason::Unknown);
        assert_eq!(health.status(), DeviceHealthStatus::Lost);
        health.report_out_of_memory();
        health.report_device_lost(DeviceLostReason::Destroyed);
        assert_eq!(health.status(), DeviceHealthStatus::OutOfMemory);
        assert_eq!(
            health.status().recovery(),
            Some(GraphicsRecovery::FatalOutOfMemory)
        );
    }

    #[test]
    fn uncaptured_error_health_retains_only_the_error_class() {
        let health = DeviceHealth::default();
        health.report_uncaptured_error(&wgpu::Error::Validation {
            source: Box::new(std::io::Error::other("machine-specific validation text")),
            description: "machine-specific validation text".into(),
        });
        assert_eq!(health.status(), DeviceHealthStatus::Validation);
        health.report_uncaptured_error(&wgpu::Error::Internal {
            source: Box::new(std::io::Error::other("machine-specific internal text")),
            description: "machine-specific internal text".into(),
        });
        assert_eq!(health.status(), DeviceHealthStatus::Internal);
        health.report_uncaptured_error(&wgpu::Error::OutOfMemory {
            source: Box::new(std::io::Error::other("machine-specific OOM text")),
        });
        assert_eq!(health.status(), DeviceHealthStatus::OutOfMemory);
        assert!(!format!("{health:?}").contains("machine-specific"));
    }

    #[test]
    fn callback_helpers_report_health_and_wake_the_demand_driven_host() {
        use std::sync::atomic::AtomicUsize;

        let wakes = Arc::new(AtomicUsize::new(0));
        let health = DeviceHealth::default();
        let wake = Arc::clone(&wakes);
        let uncaptured = health.uncaptured_error_handler(move || {
            wake.fetch_add(1, Ordering::Relaxed);
        });
        uncaptured(wgpu::Error::Validation {
            source: Box::new(std::io::Error::other("discarded")),
            description: "discarded".into(),
        });
        assert_eq!(health.status(), DeviceHealthStatus::Validation);

        let wake = Arc::clone(&wakes);
        let lost = health.device_lost_callback(move || {
            wake.fetch_add(1, Ordering::Relaxed);
        });
        lost(DeviceLostReason::Unknown, "discarded driver text".into());
        assert_eq!(health.status(), DeviceHealthStatus::Lost);
        assert_eq!(wakes.load(Ordering::Relaxed), 2);
    }

    #[test]
    fn portable_wireframe_never_requires_polygon_line_mode() {
        let strategy = WireframeStrategy::BarycentricShader;
        assert_eq!(strategy.required_device_features(), wgpu::Features::empty());
        assert!(
            !strategy
                .required_device_features()
                .contains(wgpu::Features::POLYGON_MODE_LINE)
        );
    }
}
