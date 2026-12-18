use std::cell::RefCell;
use std::collections::BTreeMap;
use std::ffi::c_void;
use std::marker::PhantomData;
use std::mem::{offset_of, size_of};
use std::ptr::NonNull;
use std::rc::Rc;

use bytemuck::{Pod, Zeroable, bytes_of, cast_slice};
use glam::{Vec2, Vec3, Vec4};
use objc2::rc::Retained;
use objc2::runtime::ProtocolObject;
use objc2::{ClassType, DefinedClass, MainThreadMarker, MainThreadOnly, define_class, msg_send};
use objc2_app_kit::{
    NSAppearanceCustomization, NSEvent, NSEventModifierFlags, NSEventPhase, NSResponder, NSView,
};
use objc2_foundation::{NSObject, NSObjectProtocol, NSPoint, NSRect, NSSize, NSString, ns_string};
use objc2_metal::{MTLBuffer, MTLRenderPipelineColorAttachmentDescriptor};
use objc2_metal::{
    MTLClearColor, MTLCommandBuffer, MTLCommandEncoder, MTLCommandQueue, MTLCompareFunction,
    MTLCreateSystemDefaultDevice, MTLCullMode, MTLDepthStencilDescriptor, MTLDepthStencilState,
    MTLDevice, MTLDrawable, MTLLibrary, MTLPixelFormat, MTLPrimitiveType, MTLRenderCommandEncoder,
    MTLRenderPipelineDescriptor, MTLRenderPipelineState, MTLResourceOptions, MTLTriangleFillMode,
};
use objc2_metal_kit::{MTKView, MTKViewDelegate};

use crate::camera::Camera;
use crate::mesh::{Bounds, GpuVertex, ParsedMesh, combined_bounds};
use crate::{CameraState, MeshId, PreparedMesh, StandardView, ViewportError, prepare_stl};

const INITIAL_WIDTH: f32 = 640.0;
const INITIAL_HEIGHT: f32 = 480.0;
const DRAG_THRESHOLD_SQUARED: f32 = 16.0;
const MAX_WIREFRAME_TRIANGLES: usize = 2_000;
const METAL_SOURCE: &str = include_str!("shaders/viewport.metal");

#[derive(Clone, Copy, Pod, Zeroable)]
#[repr(C)]
struct DrawUniforms {
    view_projection: [f32; 16],
    color: [f32; 4],
    camera_position_and_kind: [f32; 4],
}

const _: () = assert!(size_of::<DrawUniforms>() == 96);
const _: () = assert!(offset_of!(DrawUniforms, view_projection) == 0);
const _: () = assert!(offset_of!(DrawUniforms, color) == 64);
const _: () = assert!(offset_of!(DrawUniforms, camera_position_and_kind) == 80);

struct GpuGeometry {
    buffer: Retained<ProtocolObject<dyn MTLBuffer>>,
    vertex_count: usize,
}

struct GpuMesh {
    geometry: GpuGeometry,
    bounds: Bounds,
    centroid: Vec3,
    radius: f32,
    color: [f32; 4],
}

struct RendererResources {
    device: Retained<ProtocolObject<dyn MTLDevice>>,
    queue: Retained<ProtocolObject<dyn MTLCommandQueue>>,
    pipeline: Retained<ProtocolObject<dyn MTLRenderPipelineState>>,
    mesh_depth: Retained<ProtocolObject<dyn MTLDepthStencilState>>,
    grid_depth: Retained<ProtocolObject<dyn MTLDepthStencilState>>,
}

struct Scene {
    resources: RendererResources,
    meshes: BTreeMap<MeshId, GpuMesh>,
    next_mesh_id: u64,
    selected: Option<MeshId>,
    grid: GpuGeometry,
    camera: Camera,
    wireframe: bool,
}

/// Main-thread callback invoked after the viewport camera changes.
pub type CameraChangedCallback = Rc<dyn Fn(CameraState)>;

/// Main-thread callback invoked after the selected mesh changes. `None` means
/// that selection was cleared.
pub type SelectionChangedCallback = Rc<dyn Fn(Option<MeshId>)>;

#[derive(Default)]
struct ViewportCallbacks {
    camera_changed: Option<CameraChangedCallback>,
    selection_changed: Option<SelectionChangedCallback>,
}

impl Scene {
    fn new(resources: RendererResources) -> Result<Self, ViewportError> {
        let grid_vertices = make_grid_vertices(None)?;
        let grid = GpuGeometry {
            buffer: make_buffer(&resources.device, cast_slice(&grid_vertices), "grid buffer")?,
            vertex_count: grid_vertices.len(),
        };
        let mut camera = Camera::default();
        camera.set_viewport_size(INITIAL_WIDTH, INITIAL_HEIGHT);
        Ok(Self {
            resources,
            meshes: BTreeMap::new(),
            next_mesh_id: 1,
            selected: None,
            grid,
            camera,
            wireframe: false,
        })
    }

    fn add_mesh(&mut self, name: &str, parsed: &ParsedMesh) -> Result<MeshId, ViewportError> {
        let id = MeshId(self.next_mesh_id);
        let next_mesh_id = self
            .next_mesh_id
            .checked_add(1)
            .ok_or(ViewportError::MeshIdExhausted)?;
        let expected_vertex_count = parsed
            .triangle_count
            .checked_mul(3)
            .ok_or(ViewportError::ArithmeticOverflow("GPU vertex count"))?;
        if expected_vertex_count != parsed.vertices.len() {
            return Err(ViewportError::ArithmeticOverflow("GPU vertex count"));
        }
        let mesh_buffer = make_buffer(
            &self.resources.device,
            cast_slice(&parsed.vertices),
            "mesh vertex buffer",
        )?;

        let new_bounds = self
            .combined_bounds()
            .map_or(parsed.bounds, |bounds| bounds.union(parsed.bounds));
        let new_grid = self.make_grid(Some(new_bounds))?;
        let color = neutral_mesh_color(name, id);
        self.meshes.insert(
            id,
            GpuMesh {
                geometry: GpuGeometry {
                    buffer: mesh_buffer,
                    vertex_count: expected_vertex_count,
                },
                bounds: parsed.bounds,
                centroid: parsed.centroid,
                radius: parsed.radius,
                color,
            },
        );
        self.next_mesh_id = next_mesh_id;
        self.grid = new_grid;
        self.camera.fit(Some(new_bounds));
        Ok(id)
    }

    fn remove(&mut self, id: MeshId) -> bool {
        if self.meshes.remove(&id).is_none() {
            return false;
        }
        if self.selected == Some(id) {
            self.selected = None;
        }
        self.refresh_grid_and_fit();
        true
    }

    fn clear(&mut self) {
        self.meshes.clear();
        self.selected = None;
        self.refresh_grid_and_fit();
    }

    fn refresh_grid_and_fit(&mut self) {
        let bounds = self.combined_bounds();
        if let Ok(grid) = self.make_grid(bounds) {
            self.grid = grid;
        }
        self.camera.fit(bounds);
    }

    fn make_grid(&self, bounds: Option<Bounds>) -> Result<GpuGeometry, ViewportError> {
        let vertices = make_grid_vertices(bounds)?;
        Ok(GpuGeometry {
            buffer: make_buffer(&self.resources.device, cast_slice(&vertices), "grid buffer")?,
            vertex_count: vertices.len(),
        })
    }

    fn combined_bounds(&self) -> Option<Bounds> {
        combined_bounds(self.meshes.values().map(|mesh| &mesh.bounds))
    }

    fn focus_at(&mut self, point: Vec2) {
        let Some((origin, direction)) = self.camera.ray_from_view_point(point) else {
            return;
        };
        let hit = self
            .meshes
            .iter()
            .filter_map(|(id, mesh)| {
                mesh.bounds
                    .ray_distance(origin, direction)
                    .map(|distance| (*id, distance))
            })
            .min_by(|(_, first), (_, second)| first.total_cmp(second));
        let Some((id, _)) = hit else {
            self.selected = None;
            return;
        };
        self.selected = Some(id);
        if let Some(mesh) = self.meshes.get(&id) {
            self.camera.focus(mesh.centroid, mesh.radius);
        }
    }

    fn select_mesh(&mut self, id: Option<MeshId>, focus: bool) -> bool {
        let Some(id) = id else {
            self.selected = None;
            return true;
        };
        let Some(mesh) = self.meshes.get(&id) else {
            return false;
        };
        self.selected = Some(id);
        if focus {
            self.camera.focus(mesh.centroid, mesh.radius);
        }
        true
    }

    fn draw(&self, view: &MTKView) {
        let Some(render_pass) = view.currentRenderPassDescriptor() else {
            return;
        };
        let Some(command_buffer) = self.resources.queue.commandBuffer() else {
            return;
        };
        let Some(encoder) = command_buffer.renderCommandEncoderWithDescriptor(&render_pass) else {
            return;
        };

        encoder.setRenderPipelineState(&self.resources.pipeline);
        encoder.setCullMode(MTLCullMode::None);
        let mut frame_buffers = Vec::with_capacity(self.meshes.len() + 1);

        encoder.setDepthStencilState(Some(&self.resources.grid_depth));
        encoder.setTriangleFillMode(MTLTriangleFillMode::Fill);
        let grid_color = if is_dark_appearance(view) {
            [0.030, 0.032, 0.042, 1.0]
        } else {
            [0.558, 0.565, 0.604, 1.0]
        };
        self.encode_geometry(
            &encoder,
            &self.grid,
            grid_color,
            true,
            MTLPrimitiveType::Line,
            &mut frame_buffers,
        );

        encoder.setDepthStencilState(Some(&self.resources.mesh_depth));
        for (id, mesh) in &self.meshes {
            // Drawing every tessellation edge on a generated STL turns a useful
            // shaded preview into a dense triangle net. Preserve explicit
            // wireframe for inspectable low-density meshes; keep dense geometry
            // shaded until the renderer has true feature-edge extraction.
            let show_wireframe = should_show_wireframe(
                self.wireframe,
                mesh.geometry.vertex_count,
            );
            encoder.setTriangleFillMode(if show_wireframe {
                MTLTriangleFillMode::Lines
            } else {
                MTLTriangleFillMode::Fill
            });
            let color = if self.selected == Some(*id) {
                selected_color(mesh.color)
            } else {
                mesh.color
            };
            self.encode_geometry(
                &encoder,
                &mesh.geometry,
                color,
                false,
                MTLPrimitiveType::Triangle,
                &mut frame_buffers,
            );
        }
        encoder.endEncoding();

        // MTKView does not expose the drawable until the current frame is being drawn. Ask for it
        // only after encoding so acquisition stays as late as MetalKit's lifecycle permits.
        let Some(drawable) = view.currentDrawable() else {
            return;
        };
        let drawable: &ProtocolObject<dyn MTLDrawable> = ProtocolObject::from_ref(&*drawable);
        command_buffer.presentDrawable(drawable);
        command_buffer.commit();

        // A regular command buffer retains referenced resources. Keeping these local retained
        // handles through commit also makes the binding lifetime explicit to objc2.
        drop(frame_buffers);
    }

    #[allow(clippy::too_many_arguments)]
    fn encode_geometry(
        &self,
        encoder: &ProtocolObject<dyn MTLRenderCommandEncoder>,
        geometry: &GpuGeometry,
        color: [f32; 4],
        is_grid: bool,
        primitive: MTLPrimitiveType,
        frame_buffers: &mut Vec<Retained<ProtocolObject<dyn MTLBuffer>>>,
    ) {
        let camera = self.camera.eye_position();
        let uniforms = DrawUniforms {
            view_projection: self.camera.view_projection().to_cols_array(),
            color,
            camera_position_and_kind: [
                camera.x,
                camera.y,
                camera.z,
                if is_grid { 1.0 } else { 0.0 },
            ],
        };
        let Ok(uniform_buffer) = make_buffer(
            &self.resources.device,
            bytes_of(&uniforms),
            "draw uniform buffer",
        ) else {
            return;
        };
        // SAFETY: Both retained buffers cover every byte read by the shader, offsets and binding
        // indices match `viewport.metal`, and the regular command buffer retains resources.
        unsafe {
            encoder.setVertexBuffer_offset_atIndex(Some(&geometry.buffer), 0, 0);
            encoder.setVertexBuffer_offset_atIndex(Some(&uniform_buffer), 0, 1);
            encoder.setFragmentBuffer_offset_atIndex(Some(&uniform_buffer), 0, 1);
            encoder.drawPrimitives_vertexStart_vertexCount(primitive, 0, geometry.vertex_count);
        }
        frame_buffers.push(uniform_buffer);
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum DragMode {
    Orbit,
    Pan,
}

#[derive(Debug, Default)]
struct InputState {
    mode: Option<DragMode>,
    down_point: Vec2,
    motion_squared: f32,
}

struct ViewIvars {
    scene: Rc<RefCell<Scene>>,
    callbacks: Rc<RefCell<ViewportCallbacks>>,
    input: RefCell<InputState>,
}

define_class!(
    // SAFETY:
    // - MTKView supports native subclassing for input handling.
    // - ViewportView does not implement Drop; objc2 drops its ivars during deallocation.
    #[unsafe(super = MTKView)]
    #[thread_kind = MainThreadOnly]
    #[ivars = ViewIvars]
    struct ViewportView;

    impl ViewportView {
        #[unsafe(method(acceptsFirstResponder))]
        fn accepts_first_responder(&self) -> bool {
            true
        }

        #[unsafe(method(mouseDown:))]
        fn mouse_down(&self, event: &NSEvent) {
            self.focus_for_keyboard_shortcuts();
            let mode = if event.modifierFlags().contains(NSEventModifierFlags::Option) {
                DragMode::Pan
            } else {
                DragMode::Orbit
            };
            self.begin_drag(mode, event);
        }

        #[unsafe(method(mouseDragged:))]
        fn mouse_dragged(&self, event: &NSEvent) {
            self.continue_drag(event);
        }

        #[unsafe(method(mouseUp:))]
        fn mouse_up(&self, _event: &NSEvent) {
            self.end_drag(true);
        }

        #[unsafe(method(rightMouseDown:))]
        fn right_mouse_down(&self, event: &NSEvent) {
            self.focus_for_keyboard_shortcuts();
            self.begin_drag(DragMode::Pan, event);
        }

        #[unsafe(method(rightMouseDragged:))]
        fn right_mouse_dragged(&self, event: &NSEvent) {
            self.continue_drag(event);
        }

        #[unsafe(method(rightMouseUp:))]
        fn right_mouse_up(&self, _event: &NSEvent) {
            self.end_drag(false);
        }

        #[unsafe(method(otherMouseDown:))]
        fn other_mouse_down(&self, event: &NSEvent) {
            self.focus_for_keyboard_shortcuts();
            self.begin_drag(DragMode::Pan, event);
        }

        #[unsafe(method(otherMouseDragged:))]
        fn other_mouse_dragged(&self, event: &NSEvent) {
            self.continue_drag(event);
        }

        #[unsafe(method(otherMouseUp:))]
        fn other_mouse_up(&self, _event: &NSEvent) {
            self.end_drag(false);
        }

        #[unsafe(method(scrollWheel:))]
        fn scroll_wheel(&self, event: &NSEvent) {
            let sensitivity = if event.hasPreciseScrollingDeltas() {
                0.012
            } else {
                0.06
            };
            let camera_state = self
                .ivars()
                .scene
                .try_borrow_mut()
                .ok()
                .and_then(|mut scene| {
                    scene
                        .camera
                        .zoom((event.scrollingDeltaY() as f32) * sensitivity)
                        .then(|| scene.camera.state())
                });
            notify_camera_changed(&self.ivars().callbacks, camera_state);
            self.request_redraw();
        }

        #[unsafe(method(magnifyWithEvent:))]
        fn magnify(&self, event: &NSEvent) {
            let phase = event.phase();
            if phase.contains(NSEventPhase::Began) {
                self.begin_smooth_interaction();
            }
            let camera_state = self
                .ivars()
                .scene
                .try_borrow_mut()
                .ok()
                .and_then(|mut scene| {
                    scene
                        .camera
                        .zoom(-(event.magnification() as f32) * 1.5)
                        .then(|| scene.camera.state())
                });
            notify_camera_changed(&self.ivars().callbacks, camera_state);
            if phase.intersects(NSEventPhase::Ended | NSEventPhase::Cancelled) {
                self.end_smooth_interaction();
            } else {
                self.request_redraw();
            }
        }

        #[unsafe(method(viewDidEndLiveResize))]
        fn view_did_end_live_resize(&self) {
            // SAFETY: This invokes the zero-argument superclass lifecycle hook with its declared
            // signature before adding the viewport-specific redraw request.
            unsafe {
                let _: () = msg_send![super(self), viewDidEndLiveResize];
            }
            self.request_redraw();
        }

        #[unsafe(method(viewDidChangeEffectiveAppearance))]
        fn view_did_change_effective_appearance(&self) {
            // SAFETY: This invokes the zero-argument superclass lifecycle hook with its declared
            // signature before resolving the semantic background on the next draw.
            unsafe {
                let _: () = msg_send![super(self), viewDidChangeEffectiveAppearance];
            }
            self.request_redraw();
        }
    }
);

impl ViewportView {
    fn new(
        mtm: MainThreadMarker,
        device: &ProtocolObject<dyn MTLDevice>,
        scene: Rc<RefCell<Scene>>,
        callbacks: Rc<RefCell<ViewportCallbacks>>,
    ) -> Retained<Self> {
        let this = Self::alloc(mtm).set_ivars(ViewIvars {
            scene,
            callbacks,
            input: RefCell::new(InputState::default()),
        });
        let frame = NSRect::new(
            NSPoint::new(0.0, 0.0),
            NSSize::new(f64::from(INITIAL_WIDTH), f64::from(INITIAL_HEIGHT)),
        );
        // SAFETY: The selector and argument types match MTKView's designated initializer. The
        // device remains retained by the shared renderer state and MTKView retains its property.
        unsafe { msg_send![super(this), initWithFrame: frame, device: device] }
    }

    fn begin_drag(&self, mode: DragMode, event: &NSEvent) {
        let point = self.view_point(event);
        if let Ok(mut input) = self.ivars().input.try_borrow_mut() {
            input.mode = Some(mode);
            input.down_point = point;
            input.motion_squared = 0.0;
        }
        self.begin_smooth_interaction();
    }

    fn focus_for_keyboard_shortcuts(&self) {
        if let Some(window) = self.window() {
            let responder: &NSResponder = self.as_super().as_super().as_super();
            window.makeFirstResponder(Some(responder));
        }
    }

    fn continue_drag(&self, event: &NSEvent) {
        let delta = Vec2::new(event.deltaX() as f32, event.deltaY() as f32);
        let mode = if let Ok(mut input) = self.ivars().input.try_borrow_mut() {
            input.motion_squared += delta.length_squared();
            input.mode
        } else {
            None
        };
        let camera_state = match (mode, self.ivars().scene.try_borrow_mut()) {
            (Some(mode), Ok(mut scene)) => {
                let changed = match mode {
                    DragMode::Orbit => scene.camera.orbit(delta),
                    DragMode::Pan => scene.camera.pan(delta),
                };
                changed.then(|| scene.camera.state())
            }
            _ => None,
        };
        notify_camera_changed(&self.ivars().callbacks, camera_state);
        self.request_redraw();
    }

    fn end_drag(&self, allow_focus: bool) {
        let focus_point = if let Ok(mut input) = self.ivars().input.try_borrow_mut() {
            let point = (allow_focus
                && input.mode == Some(DragMode::Orbit)
                && input.motion_squared <= DRAG_THRESHOLD_SQUARED)
                .then_some(input.down_point);
            input.mode = None;
            point
        } else {
            None
        };
        let (camera_state, selection) = match (focus_point, self.ivars().scene.try_borrow_mut()) {
            (Some(point), Ok(mut scene)) => {
                let before_camera = scene.camera.state();
                let before_selection = scene.selected;
                scene.focus_at(point);
                (
                    (scene.camera.state() != before_camera).then(|| scene.camera.state()),
                    (scene.selected != before_selection).then_some(scene.selected),
                )
            }
            _ => (None, None),
        };
        notify_selection_changed(&self.ivars().callbacks, selection);
        notify_camera_changed(&self.ivars().callbacks, camera_state);
        self.end_smooth_interaction();
    }

    fn view_point(&self, event: &NSEvent) -> Vec2 {
        let point = self.convertPoint_fromView(event.locationInWindow(), None);
        Vec2::new(point.x as f32, point.y as f32)
    }

    fn begin_smooth_interaction(&self) {
        self.setEnableSetNeedsDisplay(false);
        self.setPaused(false);
    }

    fn end_smooth_interaction(&self) {
        self.setPaused(true);
        self.setEnableSetNeedsDisplay(true);
        self.request_redraw();
    }

    fn request_redraw(&self) {
        self.setNeedsDisplay(true);
    }
}

struct DelegateIvars {
    scene: Rc<RefCell<Scene>>,
    callbacks: Rc<RefCell<ViewportCallbacks>>,
}

define_class!(
    // SAFETY:
    // - NSObject has no subclassing requirements.
    // - RendererDelegate does not implement Drop; objc2 drops its ivars on deallocation.
    #[unsafe(super = NSObject)]
    #[thread_kind = MainThreadOnly]
    #[ivars = DelegateIvars]
    struct RendererDelegate;

    // SAFETY: NSObjectProtocol adds no requirements beyond NSObject behavior.
    unsafe impl NSObjectProtocol for RendererDelegate {}

    // SAFETY: Both callbacks have the generated MTKViewDelegate signatures and this class is
    // restricted to the main thread.
    unsafe impl MTKViewDelegate for RendererDelegate {
        #[unsafe(method(mtkView:drawableSizeWillChange:))]
        fn drawable_size_will_change(&self, view: &MTKView, size: objc2_core_foundation::CGSize) {
            let camera_state = self
                .ivars()
                .scene
                .try_borrow_mut()
                .ok()
                .and_then(|mut scene| {
                    let before = scene.camera.state();
                    scene
                        .camera
                        .set_viewport_size(size.width as f32, size.height as f32);
                    (scene.camera.state() != before).then(|| scene.camera.state())
                });
            notify_camera_changed(&self.ivars().callbacks, camera_state);
            view.setNeedsDisplay(true);
        }

        #[unsafe(method(drawInMTKView:))]
        fn draw_in_mtk_view(&self, view: &MTKView) {
            view.setClearColor(semantic_background_color(view));
            if let Ok(scene) = self.ivars().scene.try_borrow() {
                scene.draw(view);
            }
        }
    }
);

impl RendererDelegate {
    fn new(
        mtm: MainThreadMarker,
        scene: Rc<RefCell<Scene>>,
        callbacks: Rc<RefCell<ViewportCallbacks>>,
    ) -> Retained<Self> {
        let this = Self::alloc(mtm).set_ivars(DelegateIvars { scene, callbacks });
        // SAFETY: The selector is NSObject's zero-argument initializer.
        unsafe { msg_send![super(this), init] }
    }
}

fn notify_camera_changed(callbacks: &Rc<RefCell<ViewportCallbacks>>, state: Option<CameraState>) {
    let Some(state) = state else {
        return;
    };
    let callback = callbacks.borrow().camera_changed.clone();
    if let Some(callback) = callback {
        callback(state);
    }
}

fn notify_selection_changed(
    callbacks: &Rc<RefCell<ViewportCallbacks>>,
    selection: Option<Option<MeshId>>,
) {
    let Some(selection) = selection else {
        return;
    };
    let callback = callbacks.borrow().selection_changed.clone();
    if let Some(callback) = callback {
        callback(selection);
    }
}

/// Main-thread owner of Lattice's native MetalKit content view and renderer delegate.
pub struct ViewportController {
    view: Retained<ViewportView>,
    _delegate: Retained<RendererDelegate>,
    scene: Rc<RefCell<Scene>>,
    callbacks: Rc<RefCell<ViewportCallbacks>>,
    _not_send_or_sync: PhantomData<Rc<()>>,
}

impl ViewportController {
    /// Creates a native `MTKView`, render pipeline, command queue, and depth state.
    pub fn new(mtm: MainThreadMarker) -> Result<Self, ViewportError> {
        let device = MTLCreateSystemDefaultDevice().ok_or(ViewportError::MetalUnavailable)?;
        let sample_count = if device.supportsTextureSampleCount(4) {
            4
        } else {
            1
        };
        let resources = make_renderer_resources(device.clone(), sample_count)?;
        let scene = Rc::new(RefCell::new(Scene::new(resources)?));
        let callbacks = Rc::new(RefCell::new(ViewportCallbacks::default()));
        let view = ViewportView::new(mtm, &device, Rc::clone(&scene), Rc::clone(&callbacks));
        view.setColorPixelFormat(MTLPixelFormat::BGRA8Unorm_sRGB);
        view.setDepthStencilPixelFormat(MTLPixelFormat::Depth32Float);
        view.setSampleCount(sample_count);
        view.setClearColor(semantic_background_color(&view));
        view.setClearDepth(1.0);
        view.setFramebufferOnly(true);
        view.setAutoResizeDrawable(true);
        view.setPreferredFramesPerSecond(60);
        view.setEnableSetNeedsDisplay(true);
        view.setPaused(true);

        let delegate = RendererDelegate::new(mtm, Rc::clone(&scene), Rc::clone(&callbacks));
        view.setDelegate(Some(ProtocolObject::from_ref(&*delegate)));
        view.setNeedsDisplay(true);
        Ok(Self {
            view,
            _delegate: delegate,
            scene,
            callbacks,
            _not_send_or_sync: PhantomData,
        })
    }

    /// Returns the native view to install in the application's center pane.
    #[must_use]
    pub fn native_view(&self) -> &NSView {
        self.view.as_super().as_super()
    }

    /// Parses, validates, uploads, and fits an ASCII or binary STL mesh.
    pub fn load_stl(&self, name: &str, bytes: &[u8]) -> Result<MeshId, ViewportError> {
        self.insert_prepared_mesh(prepare_stl(name, bytes)?)
    }

    /// Uploads an already admitted CPU mesh and inserts it into the scene.
    ///
    /// This consumes `prepared` on both success and failure. All parsing and
    /// geometry admission should happen off-main through [`prepare_stl`]; this
    /// method performs only bounded Metal allocation and scene insertion.
    pub fn insert_prepared_mesh(&self, prepared: PreparedMesh) -> Result<MeshId, ViewportError> {
        let (id, camera_state) = {
            let mut scene = self.scene.borrow_mut();
            let before = scene.camera.state();
            let id = scene.add_mesh(&prepared.display_name, prepared.parsed())?;
            let camera_state = (scene.camera.state() != before).then(|| scene.camera.state());
            (id, camera_state)
        };
        notify_camera_changed(&self.callbacks, camera_state);
        self.request_redraw();
        Ok(id)
    }

    /// Removes a mesh if it is present. Mesh identifiers are never reused.
    pub fn remove(&self, id: MeshId) -> bool {
        let (removed, camera_state, selection) = {
            let mut scene = self.scene.borrow_mut();
            let before_camera = scene.camera.state();
            let before_selection = scene.selected;
            let removed = scene.remove(id);
            (
                removed,
                (scene.camera.state() != before_camera).then(|| scene.camera.state()),
                (scene.selected != before_selection).then_some(scene.selected),
            )
        };
        notify_selection_changed(&self.callbacks, selection);
        notify_camera_changed(&self.callbacks, camera_state);
        self.request_redraw();
        removed
    }

    /// Removes every loaded mesh and restores the default camera fit.
    pub fn clear(&self) {
        let (camera_state, selection) = {
            let mut scene = self.scene.borrow_mut();
            let before_camera = scene.camera.state();
            let before_selection = scene.selected;
            scene.clear();
            (
                (scene.camera.state() != before_camera).then(|| scene.camera.state()),
                (scene.selected != before_selection).then_some(scene.selected),
            )
        };
        notify_selection_changed(&self.callbacks, selection);
        notify_camera_changed(&self.callbacks, camera_state);
        self.request_redraw();
    }

    /// Fits the camera to the combined bounds of all loaded meshes.
    pub fn fit_all(&self) {
        let mut scene = self.scene.borrow_mut();
        let bounds = scene.combined_bounds();
        let before = scene.camera.state();
        scene.camera.fit(bounds);
        let camera_state = (scene.camera.state() != before).then(|| scene.camera.state());
        drop(scene);
        notify_camera_changed(&self.callbacks, camera_state);
        self.request_redraw();
    }

    /// Selects one of the canonical right-handed, Z-up CAD orientations.
    pub fn set_standard_view(&self, view: StandardView) {
        let camera_state = {
            let mut scene = self.scene.borrow_mut();
            let before = scene.camera.state();
            scene.camera.set_standard_view(view);
            (scene.camera.state() != before).then(|| scene.camera.state())
        };
        notify_camera_changed(&self.callbacks, camera_state);
        self.request_redraw();
    }

    /// Switches mesh triangles between filled and line rasterization.
    pub fn set_wireframe(&self, enabled: bool) {
        self.scene.borrow_mut().wireframe = enabled;
        self.request_redraw();
    }

    /// Applies a bounded orbit delta measured in view points.
    pub fn orbit_by(&self, delta_x_points: f32, delta_y_points: f32) {
        let camera_state = {
            let mut scene = self.scene.borrow_mut();
            scene
                .camera
                .orbit(Vec2::new(delta_x_points, delta_y_points))
                .then(|| scene.camera.state())
        };
        notify_camera_changed(&self.callbacks, camera_state);
        if camera_state.is_some() {
            self.request_redraw();
        }
    }

    /// Applies a bounded pan delta measured in view points.
    pub fn pan_by(&self, delta_x_points: f32, delta_y_points: f32) {
        let camera_state = {
            let mut scene = self.scene.borrow_mut();
            scene
                .camera
                .pan(Vec2::new(delta_x_points, delta_y_points))
                .then(|| scene.camera.state())
        };
        notify_camera_changed(&self.callbacks, camera_state);
        if camera_state.is_some() {
            self.request_redraw();
        }
    }

    /// Applies a bounded logarithmic zoom delta.
    pub fn zoom_by(&self, logarithmic_delta: f32) {
        let camera_state = {
            let mut scene = self.scene.borrow_mut();
            scene
                .camera
                .zoom(logarithmic_delta)
                .then(|| scene.camera.state())
        };
        notify_camera_changed(&self.callbacks, camera_state);
        if camera_state.is_some() {
            self.request_redraw();
        }
    }

    /// Returns the current versioned camera pose.
    #[must_use]
    pub fn camera_state(&self) -> CameraState {
        self.scene.borrow().camera.state()
    }

    /// Restores a validated camera pose and redraws on success.
    pub fn set_camera_state(&self, state: CameraState) -> bool {
        let (accepted, changed, camera_state) = {
            let mut scene = self.scene.borrow_mut();
            let before = scene.camera.state();
            let accepted = scene.camera.set_state(state);
            let after = scene.camera.state();
            (accepted, accepted && after != before, after)
        };
        if changed {
            notify_camera_changed(&self.callbacks, Some(camera_state));
            self.request_redraw();
        }
        accepted
    }

    /// Selects a loaded mesh, or clears selection when `id` is `None`.
    /// Optionally focuses the camera on the selected mesh.
    pub fn select_mesh(&self, id: Option<MeshId>, focus: bool) -> bool {
        let (accepted, camera_state, selection) = {
            let mut scene = self.scene.borrow_mut();
            let before_camera = scene.camera.state();
            let before_selection = scene.selected;
            let accepted = scene.select_mesh(id, focus);
            (
                accepted,
                (accepted && scene.camera.state() != before_camera).then(|| scene.camera.state()),
                (accepted && scene.selected != before_selection).then_some(scene.selected),
            )
        };
        notify_selection_changed(&self.callbacks, selection);
        notify_camera_changed(&self.callbacks, camera_state);
        if accepted {
            self.request_redraw();
        }
        accepted
    }

    /// Installs or clears the main-thread camera-change callback.
    pub fn set_camera_changed_callback(&self, callback: Option<CameraChangedCallback>) {
        self.callbacks.borrow_mut().camera_changed = callback;
    }

    /// Installs or clears the main-thread selection-change callback.
    pub fn set_selection_changed_callback(&self, callback: Option<SelectionChangedCallback>) {
        self.callbacks.borrow_mut().selection_changed = callback;
    }

    /// Clears callbacks before their foreign contexts are released.
    pub fn clear_callbacks(&self) {
        let mut callbacks = self.callbacks.borrow_mut();
        callbacks.camera_changed = None;
        callbacks.selection_changed = None;
    }

    /// Requests a new Metal frame without mutating scene state.
    pub fn request_redraw(&self) {
        self.view.setNeedsDisplay(true);
    }
}

fn make_renderer_resources(
    device: Retained<ProtocolObject<dyn MTLDevice>>,
    sample_count: usize,
) -> Result<RendererResources, ViewportError> {
    let queue = device
        .newCommandQueue()
        .ok_or(ViewportError::MetalAllocation("command queue"))?;
    let shader_source = NSString::from_str(METAL_SOURCE);
    let library = device
        .newLibraryWithSource_options_error(&shader_source, None)
        .map_err(|error| metal_setup("shader library", format!("{error:?}")))?;
    let vertex = library
        .newFunctionWithName(ns_string!("viewport_vertex"))
        .ok_or_else(|| metal_setup("vertex function", "viewport_vertex was not found"))?;
    let fragment = library
        .newFunctionWithName(ns_string!("viewport_fragment"))
        .ok_or_else(|| metal_setup("fragment function", "viewport_fragment was not found"))?;

    let descriptor = MTLRenderPipelineDescriptor::new();
    descriptor.setVertexFunction(Some(&vertex));
    descriptor.setFragmentFunction(Some(&fragment));
    descriptor.setRasterSampleCount(sample_count);
    descriptor.setDepthAttachmentPixelFormat(MTLPixelFormat::Depth32Float);
    let color_attachments = descriptor.colorAttachments();
    // SAFETY: Metal render pipeline descriptors always contain eight color attachment slots; 0 is
    // the color output used by `viewport_fragment`.
    let color_attachment: Retained<MTLRenderPipelineColorAttachmentDescriptor> =
        unsafe { color_attachments.objectAtIndexedSubscript(0) };
    color_attachment.setPixelFormat(MTLPixelFormat::BGRA8Unorm_sRGB);
    let pipeline = device
        .newRenderPipelineStateWithDescriptor_error(&descriptor)
        .map_err(|error| metal_setup("render pipeline", format!("{error:?}")))?;

    let mesh_depth = make_depth_state(&device, true)?;
    let grid_depth = make_depth_state(&device, false)?;
    Ok(RendererResources {
        device,
        queue,
        pipeline,
        mesh_depth,
        grid_depth,
    })
}

fn make_depth_state(
    device: &ProtocolObject<dyn MTLDevice>,
    writes_depth: bool,
) -> Result<Retained<ProtocolObject<dyn MTLDepthStencilState>>, ViewportError> {
    let descriptor = MTLDepthStencilDescriptor::new();
    descriptor.setDepthCompareFunction(MTLCompareFunction::LessEqual);
    descriptor.setDepthWriteEnabled(writes_depth);
    device
        .newDepthStencilStateWithDescriptor(&descriptor)
        .ok_or(ViewportError::MetalAllocation("depth-stencil state"))
}

fn make_buffer(
    device: &ProtocolObject<dyn MTLDevice>,
    bytes: &[u8],
    label: &'static str,
) -> Result<Retained<ProtocolObject<dyn MTLBuffer>>, ViewportError> {
    let pointer = NonNull::new(bytes.as_ptr().cast_mut().cast::<c_void>())
        .ok_or(ViewportError::MetalAllocation(label))?;
    // SAFETY: `pointer` covers `bytes.len()` readable bytes for the duration of the call. Metal
    // copies them into a new shared buffer before this function returns.
    unsafe {
        device.newBufferWithBytes_length_options(
            pointer,
            bytes.len(),
            MTLResourceOptions::StorageModeShared | MTLResourceOptions::CPUCacheModeWriteCombined,
        )
    }
    .ok_or(ViewportError::MetalAllocation(label))
}

fn make_grid_vertices(bounds: Option<Bounds>) -> Result<Vec<GpuVertex>, ViewportError> {
    let (center_x, center_y, radius, ground_z) = if let Some(bounds) = bounds {
        let center = bounds.center();
        let radius = f64::from(bounds.radius_from(center)?.max(1.0e-4));
        (
            f64::from(center.x),
            f64::from(center.y),
            radius,
            f64::from(bounds.min.z) - radius * 0.025,
        )
    } else {
        (0.0, 0.0, 5.0, 0.0)
    };
    let target_spacing = (radius * 2.0 / 10.0).max(1.0e-5);
    let exponent = target_spacing.log10().floor();
    let magnitude = 10.0_f64.powf(exponent);
    let normalized = target_spacing / magnitude;
    let step = if normalized <= 1.0 {
        magnitude
    } else if normalized <= 2.0 {
        2.0 * magnitude
    } else if normalized <= 5.0 {
        5.0 * magnitude
    } else {
        10.0 * magnitude
    };
    let half_lines = ((radius * 1.4 / step).ceil() as i32).clamp(6, 32);
    let half_extent = step * f64::from(half_lines);
    let center_x = (center_x / step).round() * step;
    let center_y = (center_y / step).round() * step;
    let mut vertices = Vec::with_capacity(((half_lines * 2 + 1) * 4) as usize);
    for line in -half_lines..=half_lines {
        let offset = f64::from(line) * step;
        vertices.push(grid_vertex(
            center_x + offset,
            center_y - half_extent,
            ground_z,
        )?);
        vertices.push(grid_vertex(
            center_x + offset,
            center_y + half_extent,
            ground_z,
        )?);
        vertices.push(grid_vertex(
            center_x - half_extent,
            center_y + offset,
            ground_z,
        )?);
        vertices.push(grid_vertex(
            center_x + half_extent,
            center_y + offset,
            ground_z,
        )?);
    }
    Ok(vertices)
}

fn grid_vertex(x: f64, y: f64, z: f64) -> Result<GpuVertex, ViewportError> {
    Ok(GpuVertex {
        position: [
            finite_grid_coordinate(x)?,
            finite_grid_coordinate(y)?,
            finite_grid_coordinate(z)?,
            1.0,
        ],
        normal: [0.0; 4],
    })
}

fn finite_grid_coordinate(value: f64) -> Result<f32, ViewportError> {
    if !value.is_finite() || value.abs() > f64::from(f32::MAX) {
        return Err(ViewportError::ArithmeticOverflow("ground grid"));
    }
    Ok(value as f32)
}

fn neutral_mesh_color(name: &str, id: MeshId) -> [f32; 4] {
    const PALETTE: [[f32; 4]; 6] = [
        [0.74, 0.76, 0.80, 1.0],
        [0.68, 0.71, 0.76, 1.0],
        [0.77, 0.74, 0.70, 1.0],
        [0.70, 0.74, 0.73, 1.0],
        [0.73, 0.70, 0.75, 1.0],
        [0.78, 0.78, 0.76, 1.0],
    ];
    let mut hash = 0xcbf2_9ce4_8422_2325_u64 ^ id.0;
    for byte in name.as_bytes() {
        hash ^= u64::from(*byte);
        hash = hash.wrapping_mul(0x0000_0100_0000_01b3);
    }
    PALETTE[(hash as usize) % PALETTE.len()]
}

fn selected_color(color: [f32; 4]) -> [f32; 4] {
    let base = Vec4::from_array(color);
    base.lerp(Vec4::ONE, 0.14).to_array()
}

fn should_show_wireframe(wireframe: bool, vertex_count: usize) -> bool {
    wireframe && vertex_count / 3 <= MAX_WIREFRAME_TRIANGLES
}

fn metal_setup(stage: &'static str, message: impl Into<String>) -> ViewportError {
    ViewportError::MetalSetup {
        stage,
        message: message.into(),
    }
}

fn is_dark_appearance(view: &MTKView) -> bool {
    view.effectiveAppearance()
        .name()
        .to_string()
        .to_lowercase()
        .contains("dark")
}

fn semantic_background_color(view: &MTKView) -> MTLClearColor {
    // Read the view's effective appearance because SwiftUI can set color scheme
    // per window. BGRA8Unorm_sRGB clear values are linear-light components, so
    // feeding them 8-bit sRGB fractions encoded #16161A as a mid-grey near
    // #606060. Convert the theme's sRGB bytes before handing them to Metal.
    if is_dark_appearance(view) {
        MTLClearColor {
            red: srgb_component(22),
            green: srgb_component(22),
            blue: srgb_component(26),
            alpha: 1.0,
        }
    } else {
        MTLClearColor {
            red: srgb_component(242),
            green: srgb_component(242),
            blue: srgb_component(244),
            alpha: 1.0,
        }
    }
}

fn srgb_component(value: u8) -> f64 {
    let component = f64::from(value) / 255.0;
    if component <= 0.04045 {
        component / 12.92
    } else {
        ((component + 0.055) / 1.055).powf(2.4)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shader_uniform_layout_is_locked() {
        assert_eq!(size_of::<DrawUniforms>(), 96);
        assert_eq!(offset_of!(DrawUniforms, color), 64);
        assert_eq!(offset_of!(DrawUniforms, camera_position_and_kind), 80);
    }

    #[test]
    fn neutral_variation_is_deterministic_and_subdued() {
        let first = neutral_mesh_color("base.stl", MeshId(1));
        assert_eq!(first, neutral_mesh_color("base.stl", MeshId(1)));
        for channel in &first[..3] {
            assert!((0.65..=0.80).contains(channel));
        }
        assert_ne!(first, neutral_mesh_color("lid.stl", MeshId(2)));
    }

    #[test]
    fn dense_meshes_stay_shaded_when_edges_are_requested() {
        assert!(should_show_wireframe(true, MAX_WIREFRAME_TRIANGLES * 3));
        assert!(!should_show_wireframe(
            true,
            (MAX_WIREFRAME_TRIANGLES + 1) * 3,
        ));
        assert!(!should_show_wireframe(false, 12));
    }

    #[test]
    fn grid_stays_on_xy_ground_plane() {
        let bounds = Bounds {
            min: Vec3::new(-2.0, -3.0, 4.0),
            max: Vec3::new(5.0, 6.0, 10.0),
        };
        let vertices = make_grid_vertices(Some(bounds)).expect("grid should be finite");
        assert!(vertices.len() >= 52);
        let z = vertices[0].position[2];
        assert!(z < bounds.min.z);
        assert!(vertices.iter().all(|vertex| vertex.position[2] == z));
    }

    #[test]
    fn grid_rejects_overflowing_extents() {
        let bounds = Bounds {
            min: Vec3::splat(-f32::MAX),
            max: Vec3::splat(f32::MAX),
        };
        assert!(matches!(
            make_grid_vertices(Some(bounds)),
            Err(ViewportError::ArithmeticOverflow(_))
        ));
    }
}
