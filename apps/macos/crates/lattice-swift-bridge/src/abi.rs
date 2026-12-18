use std::ffi::{CString, c_char, c_void};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::ptr;
use std::time::Duration;

pub use lattice_viewport::CameraState;
use lattice_viewport::{MAX_STL_BYTES, MeshId, StandardView};

#[cfg(target_os = "macos")]
use std::rc::Rc;

use crate::runtime::{DEFAULT_TRANSFER_ITEM_LIMIT, validate_display_name};
pub use crate::runtime::{LatticeByteTransfer, LatticeRuntime};
use crate::strings::{
    MAX_BASE_URL_BYTES, MAX_COMMAND_JSON_BYTES, MAX_DISPLAY_NAME_BYTES, clear_error,
    owned_c_string, required_utf8, required_utf8_bounded, set_error,
};
pub use crate::viewport::{LatticePreparedMesh, LatticeViewport};
use crate::viewport::{is_main_thread, native_view_pointer};

use crate::protocol::ABI_VERSION;

const BRIDGE_VERSION: &[u8] = b"1.0.0\0";
const MAX_WORKSPACE_ID_BYTES: usize = 256;
#[cfg(target_os = "macos")]
const CAPABILITIES_JSON: &[u8] = b"{\"abi_version\":1,\"protocol_version\":1,\"supported_protocol_versions\":[1,2,3,4],\"runtime_json\":true,\"opaque_transfers\":true,\"workspace_owned_transfers\":true,\"two_phase_stl\":true,\"bounded_prepared_meshes\":true,\"native_metal_viewport\":true,\"viewport_camera_state_version\":1,\"viewport_camera_callbacks\":true,\"viewport_selection_callbacks\":true}\0";
#[cfg(not(target_os = "macos"))]
const CAPABILITIES_JSON: &[u8] = b"{\"abi_version\":1,\"protocol_version\":1,\"supported_protocol_versions\":[1,2,3,4],\"runtime_json\":true,\"opaque_transfers\":true,\"workspace_owned_transfers\":true,\"two_phase_stl\":true,\"bounded_prepared_meshes\":true,\"native_metal_viewport\":false,\"viewport_camera_state_version\":1,\"viewport_camera_callbacks\":false,\"viewport_selection_callbacks\":false}\0";

pub type LatticeViewportCameraChangedCallback =
    Option<unsafe extern "C" fn(state: *const CameraState, context: *mut c_void)>;
pub type LatticeViewportSelectionChangedCallback =
    Option<unsafe extern "C" fn(mesh_id: u64, context: *mut c_void)>;

const _: () = assert!(std::mem::size_of::<CameraState>() == 28);
const _: () = assert!(std::mem::offset_of!(CameraState, version) == 0);
const _: () = assert!(std::mem::offset_of!(CameraState, yaw_radians) == 4);
const _: () = assert!(std::mem::offset_of!(CameraState, pitch_radians) == 8);
const _: () = assert!(std::mem::offset_of!(CameraState, target_x) == 12);
const _: () = assert!(std::mem::offset_of!(CameraState, target_y) == 16);
const _: () = assert!(std::mem::offset_of!(CameraState, target_z) == 20);
const _: () = assert!(std::mem::offset_of!(CameraState, distance) == 24);

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must satisfy the lifetime and writability contract in the public header.
pub unsafe extern "C" fn lattice_runtime_create(
    base_url: *const c_char,
    error_out: *mut *mut c_char,
) -> *mut LatticeRuntime {
    ffi_with_error(error_out, ptr::null_mut(), || {
        // SAFETY: Validity beyond null and UTF-8 is part of the borrowed C-string contract.
        let base_url =
            unsafe { required_utf8_bounded(base_url, "base_url", MAX_BASE_URL_BYTES) }?.to_owned();
        LatticeRuntime::spawn(base_url).map(|runtime| Box::into_raw(Box::new(runtime)))
    })
}

#[unsafe(no_mangle)]
/// Creates a runtime using an explicitly negotiated bridge protocol version.
///
/// # Safety
///
/// `base_url` and `error_out` follow the same borrowed-pointer contract as
/// `lattice_runtime_create`.
pub unsafe extern "C" fn lattice_runtime_create_with_protocol(
    base_url: *const c_char,
    protocol_version: u32,
    error_out: *mut *mut c_char,
) -> *mut LatticeRuntime {
    ffi_with_error(error_out, ptr::null_mut(), || {
        let base_url =
            unsafe { required_utf8_bounded(base_url, "base_url", MAX_BASE_URL_BYTES) }?.to_owned();
        LatticeRuntime::spawn_with_protocol(base_url, protocol_version)
            .map(|runtime| Box::into_raw(Box::new(runtime)))
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must satisfy the lifetime and writability contract in the public header.
pub unsafe extern "C" fn lattice_runtime_send_json(
    runtime: *mut LatticeRuntime,
    command_json: *const c_char,
    error_out: *mut *mut c_char,
) -> bool {
    ffi_with_error(error_out, false, || {
        // SAFETY: Validity beyond null and UTF-8 is part of the borrowed C-string contract.
        let command = unsafe { required_utf8(command_json, "command_json") }?;
        if command.len() > MAX_COMMAND_JSON_BYTES {
            return Err(format!(
                "command_json exceeds the {MAX_COMMAND_JSON_BYTES}-byte limit"
            ));
        }
        // SAFETY: `runtime` was checked for null and the C contract keeps a live handle.
        let runtime = unsafe { required_runtime(runtime)? };
        runtime.send_json(command.as_bytes())?;
        Ok(true)
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `runtime` must be null or a live runtime handle returned by this library.
pub unsafe extern "C" fn lattice_runtime_drain_events_json(
    runtime: *mut LatticeRuntime,
) -> *mut c_char {
    catch_unwind(AssertUnwindSafe(|| {
        if runtime.is_null() {
            return owned_c_string("[]");
        }
        // SAFETY: The null case was handled and the C contract keeps the handle alive.
        let runtime = unsafe { &*runtime };
        owned_c_string(
            runtime
                .drain_events_json()
                .unwrap_or_else(|_| "[]".to_owned()),
        )
    }))
    .unwrap_or_else(|_| owned_c_string("[]"))
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must satisfy the lifetime and writability contract in the public header.
pub unsafe extern "C" fn lattice_runtime_take_transfer(
    runtime: *mut LatticeRuntime,
    transfer_id: u64,
    error_out: *mut *mut c_char,
) -> *mut LatticeByteTransfer {
    ffi_with_error(error_out, ptr::null_mut(), || {
        if transfer_id == 0 {
            return Err("transfer_id must be nonzero".into());
        }
        // SAFETY: `runtime` was checked for null and the C contract keeps a live handle.
        let runtime = unsafe { required_runtime(runtime)? };
        runtime
            .take_transfer(transfer_id)
            .map(|transfer| Box::into_raw(Box::new(transfer)))
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must satisfy the lifetime and writability contract in the public header.
pub unsafe extern "C" fn lattice_runtime_stage_transfer(
    runtime: *mut LatticeRuntime,
    bytes: *const u8,
    length: usize,
    display_name: *const c_char,
    error_out: *mut *mut c_char,
) -> u64 {
    ffi_with_error(error_out, 0, || {
        // SAFETY: `runtime` was checked for null and the C contract keeps a live handle.
        let runtime = unsafe { required_runtime(runtime)? };
        // SAFETY: Validity beyond null and UTF-8 is part of the borrowed C-string contract.
        let display_name =
            unsafe { required_utf8_bounded(display_name, "display_name", MAX_DISPLAY_NAME_BYTES) }?;
        validate_display_name(display_name)?;
        if length > DEFAULT_TRANSFER_ITEM_LIMIT {
            return Err(format!(
                "transfer exceeds the {DEFAULT_TRANSFER_ITEM_LIMIT}-byte item limit"
            ));
        }
        // SAFETY: Validity beyond null is part of the borrowed byte-buffer contract. The item
        // limit was checked before constructing the borrowed slice.
        let bytes = unsafe { borrowed_bytes(bytes, length)? };
        runtime.stage_transfer(bytes, display_name.to_owned())
    })
}

#[unsafe(no_mangle)]
/// Stages bytes that may be consumed only by a command for `workspace_id`.
///
/// # Safety
///
/// Pointer arguments must satisfy the lifetime and writability contract in the public header.
pub unsafe extern "C" fn lattice_runtime_stage_transfer_for_workspace(
    runtime: *mut LatticeRuntime,
    workspace_id: *const c_char,
    bytes: *const u8,
    length: usize,
    display_name: *const c_char,
    error_out: *mut *mut c_char,
) -> u64 {
    ffi_with_error(error_out, 0, || {
        // SAFETY: `runtime` was checked for null and the C contract keeps a live handle.
        let runtime = unsafe { required_runtime(runtime)? };
        // SAFETY: String pointer validity is part of the borrowed C-string contract.
        let workspace_id =
            unsafe { required_utf8_bounded(workspace_id, "workspace_id", MAX_WORKSPACE_ID_BYTES) }?;
        // SAFETY: String pointer validity is part of the borrowed C-string contract.
        let display_name =
            unsafe { required_utf8_bounded(display_name, "display_name", MAX_DISPLAY_NAME_BYTES) }?;
        validate_display_name(display_name)?;
        if length > DEFAULT_TRANSFER_ITEM_LIMIT {
            return Err(format!(
                "transfer exceeds the {DEFAULT_TRANSFER_ITEM_LIMIT}-byte item limit"
            ));
        }
        // SAFETY: The item limit is checked before borrowing the caller's buffer.
        let bytes = unsafe { borrowed_bytes(bytes, length)? };
        runtime.stage_transfer_for_workspace(
            workspace_id.to_owned(),
            bytes,
            display_name.to_owned(),
        )
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `runtime` must be null or a live runtime handle returned by this library.
pub unsafe extern "C" fn lattice_runtime_discard_transfer(
    runtime: *mut LatticeRuntime,
    transfer_id: u64,
) -> bool {
    catch_unwind(AssertUnwindSafe(|| {
        if runtime.is_null() || transfer_id == 0 {
            return false;
        }
        // SAFETY: The null case was handled and the C contract keeps the handle alive.
        unsafe { &*runtime }.discard_transfer(transfer_id)
    }))
    .unwrap_or(false)
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `transfer` must be null or a live transfer handle returned by this library.
pub unsafe extern "C" fn lattice_byte_transfer_data(
    transfer: *const LatticeByteTransfer,
) -> *const u8 {
    catch_unwind(AssertUnwindSafe(|| {
        if transfer.is_null() {
            return ptr::null();
        }
        // SAFETY: The null case was handled and the C contract keeps the handle alive.
        unsafe { &*transfer }.bytes.as_ptr()
    }))
    .unwrap_or(ptr::null())
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `transfer` must be null or a live transfer handle returned by this library.
pub unsafe extern "C" fn lattice_byte_transfer_length(
    transfer: *const LatticeByteTransfer,
) -> usize {
    catch_unwind(AssertUnwindSafe(|| {
        if transfer.is_null() {
            return 0;
        }
        // SAFETY: The null case was handled and the C contract keeps the handle alive.
        unsafe { &*transfer }.bytes.len()
    }))
    .unwrap_or(0)
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `transfer` must be null or a uniquely owned live transfer handle returned by this library.
pub unsafe extern "C" fn lattice_byte_transfer_destroy(transfer: *mut LatticeByteTransfer) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if !transfer.is_null() {
            // SAFETY: A non-null transfer is uniquely returned by this library and destroyed once.
            drop(unsafe { Box::from_raw(transfer) });
        }
    }));
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must satisfy the lifetime and writability contract in the public header.
pub unsafe extern "C" fn lattice_runtime_shutdown(
    runtime: *mut LatticeRuntime,
    timeout_ms: u32,
    error_out: *mut *mut c_char,
) -> bool {
    ffi_with_error(error_out, false, || {
        // SAFETY: `runtime` was checked for null and the C contract keeps a live handle.
        let runtime = unsafe { required_runtime(runtime)? };
        runtime.shutdown(Duration::from_millis(u64::from(timeout_ms)))?;
        Ok(true)
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `runtime` must be null or a uniquely owned live runtime handle returned by this library.
pub unsafe extern "C" fn lattice_runtime_destroy(runtime: *mut LatticeRuntime) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if !runtime.is_null() {
            // SAFETY: A non-null runtime is uniquely returned by this library and destroyed once.
            drop(unsafe { Box::from_raw(runtime) });
        }
    }));
}

#[unsafe(no_mangle)]
/// # Safety
///
/// A non-null `error_out` must be writable; the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_create(
    error_out: *mut *mut c_char,
) -> *mut LatticeViewport {
    ffi_with_error(error_out, ptr::null_mut(), || {
        #[cfg(target_os = "macos")]
        {
            let marker = objc2::MainThreadMarker::new()
                .ok_or_else(|| "viewport creation must run on the AppKit main thread".to_owned())?;
            lattice_viewport::ViewportController::new(marker)
                .map(|controller| Box::into_raw(Box::new(LatticeViewport { controller })))
                .map_err(|error| error.to_string())
        }
        #[cfg(not(target_os = "macos"))]
        {
            Err("the native Metal viewport is available only on macOS".into())
        }
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or a live handle, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_native_view(
    viewport: *mut LatticeViewport,
) -> *mut c_void {
    catch_unwind(AssertUnwindSafe(|| {
        if viewport.is_null() || !is_main_thread() {
            return ptr::null_mut();
        }
        // SAFETY: The null case was handled and the C contract keeps the viewport alive.
        native_view_pointer(unsafe { &*viewport })
    }))
    .unwrap_or(ptr::null_mut())
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must satisfy the borrowed-buffer and writability contract in the header.
pub unsafe extern "C" fn lattice_stl_prepare(
    bytes: *const u8,
    length: usize,
    display_name: *const c_char,
    error_out: *mut *mut c_char,
) -> *mut LatticePreparedMesh {
    ffi_with_error(error_out, ptr::null_mut(), || {
        if length > MAX_STL_BYTES {
            return Err(format!("STL input exceeds the {MAX_STL_BYTES}-byte limit"));
        }
        // SAFETY: Validity beyond null is part of the borrowed byte-buffer contract. The STL
        // input limit was checked before constructing the borrowed slice.
        let bytes = unsafe { borrowed_bytes(bytes, length)? };
        // SAFETY: Validity beyond null and UTF-8 is part of the borrowed C-string contract.
        let display_name =
            unsafe { required_utf8_bounded(display_name, "display_name", MAX_DISPLAY_NAME_BYTES) }?;
        validate_display_name(display_name)?;
        LatticePreparedMesh::prepare(display_name.to_owned(), bytes)
            .map(|mesh| Box::into_raw(Box::new(mesh)))
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `mesh` must be null or a uniquely owned live prepared-mesh handle returned by this library.
pub unsafe extern "C" fn lattice_prepared_mesh_destroy(mesh: *mut LatticePreparedMesh) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if !mesh.is_null() {
            // SAFETY: A non-null mesh is uniquely returned by this library and destroyed once.
            drop(unsafe { Box::from_raw(mesh) });
        }
    }));
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Handles must be live and unique as documented; the call must run on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_insert_prepared_mesh(
    viewport: *mut LatticeViewport,
    mesh: *mut LatticePreparedMesh,
    error_out: *mut *mut c_char,
) -> u64 {
    ffi_with_error(error_out, 0, || {
        if mesh.is_null() {
            return Err("mesh must not be null".into());
        }
        // Ownership transfers at entry and is consumed on every result path.
        // SAFETY: The mesh is a unique allocation returned by this library.
        let LatticePreparedMesh { inner, _budget } = *unsafe { Box::from_raw(mesh) };
        if viewport.is_null() {
            return Err("viewport must not be null; the prepared mesh was consumed".into());
        }
        if !is_main_thread() {
            return Err(
                "mesh insertion must run on the AppKit main thread; the prepared mesh was consumed"
                    .into(),
            );
        }
        #[cfg(target_os = "macos")]
        {
            // SAFETY: The null case was handled and the C contract keeps the viewport alive.
            let viewport = unsafe { &*viewport };
            viewport
                .controller
                .insert_prepared_mesh(inner)
                .map(|id| id.0)
                .map_err(|error| error.to_string())
        }
        #[cfg(not(target_os = "macos"))]
        {
            let _ = inner;
            Err("the native Metal viewport is available only on macOS".into())
        }
    })
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_remove_mesh(
    viewport: *mut LatticeViewport,
    mesh_id: u64,
) -> bool {
    catch_unwind(AssertUnwindSafe(|| {
        if viewport.is_null() || mesh_id == 0 || !is_main_thread() {
            return false;
        }
        #[cfg(target_os = "macos")]
        {
            // SAFETY: The null case was handled and the C contract keeps the viewport alive.
            unsafe { &*viewport }.controller.remove(MeshId(mesh_id))
        }
        #[cfg(not(target_os = "macos"))]
        {
            false
        }
    }))
    .unwrap_or(false)
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_clear(viewport: *mut LatticeViewport) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| viewport.clear());
    #[cfg(not(target_os = "macos"))]
    let _ = viewport;
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_fit_all(viewport: *mut LatticeViewport) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| viewport.fit_all());
    #[cfg(not(target_os = "macos"))]
    let _ = viewport;
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_set_standard_view(
    viewport: *mut LatticeViewport,
    view: i32,
) {
    let view = match view {
        0 => StandardView::Isometric,
        1 => StandardView::Front,
        2 => StandardView::Top,
        3 => StandardView::Right,
        _ => return,
    };
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| viewport.set_standard_view(view));
    #[cfg(not(target_os = "macos"))]
    let _ = (viewport, view);
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_set_wireframe(
    viewport: *mut LatticeViewport,
    enabled: bool,
) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| viewport.set_wireframe(enabled));
    #[cfg(not(target_os = "macos"))]
    let _ = (viewport, enabled);
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_orbit_by(
    viewport: *mut LatticeViewport,
    delta_x_points: f32,
    delta_y_points: f32,
) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| {
        viewport.orbit_by(delta_x_points, delta_y_points);
    });
    #[cfg(not(target_os = "macos"))]
    let _ = (viewport, delta_x_points, delta_y_points);
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_pan_by(
    viewport: *mut LatticeViewport,
    delta_x_points: f32,
    delta_y_points: f32,
) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| {
        viewport.pan_by(delta_x_points, delta_y_points);
    });
    #[cfg(not(target_os = "macos"))]
    let _ = (viewport, delta_x_points, delta_y_points);
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_zoom_by(
    viewport: *mut LatticeViewport,
    logarithmic_delta: f32,
) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| {
        viewport.zoom_by(logarithmic_delta);
    });
    #[cfg(not(target_os = "macos"))]
    let _ = (viewport, logarithmic_delta);
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must be live and `state_out` writable. The call must occur on main.
pub unsafe extern "C" fn lattice_viewport_get_camera_state(
    viewport: *mut LatticeViewport,
    state_out: *mut CameraState,
) -> bool {
    catch_unwind(AssertUnwindSafe(|| {
        if viewport.is_null() || state_out.is_null() || !is_main_thread() {
            return false;
        }
        #[cfg(target_os = "macos")]
        {
            // SAFETY: The pointers were checked for null; their live/writable contracts belong to
            // the caller. The state is a plain repr(C) value copied before returning.
            unsafe { state_out.write((&*viewport).controller.camera_state()) };
            true
        }
        #[cfg(not(target_os = "macos"))]
        {
            false
        }
    }))
    .unwrap_or(false)
}

#[unsafe(no_mangle)]
/// # Safety
///
/// Pointer arguments must be live. The call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_set_camera_state(
    viewport: *mut LatticeViewport,
    state: *const CameraState,
) -> bool {
    catch_unwind(AssertUnwindSafe(|| {
        if viewport.is_null() || state.is_null() || !is_main_thread() {
            return false;
        }
        #[cfg(target_os = "macos")]
        {
            // SAFETY: Null was rejected and the C contract supplies one readable POD value.
            let state = unsafe { state.read() };
            // SAFETY: The C contract keeps the viewport live; controller mutation is interior and
            // callbacks run only after its RefCell scene borrow has ended.
            unsafe { &*viewport }.controller.set_camera_state(state)
        }
        #[cfg(not(target_os = "macos"))]
        {
            false
        }
    }))
    .unwrap_or(false)
}

#[unsafe(no_mangle)]
/// # Safety
///
/// The callback and context must remain valid until cleared or viewport destruction. The call
/// must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_set_camera_changed_callback(
    viewport: *mut LatticeViewport,
    callback: LatticeViewportCameraChangedCallback,
    context: *mut c_void,
) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, move |viewport| {
        let callback = callback.map(|callback| {
            let context = context as usize;
            Rc::new(move |state: CameraState| {
                // SAFETY: The foreign caller keeps the callback/context valid until clearing it;
                // invocation is synchronous on main and `state` lives for the complete call.
                unsafe { callback(&state, context as *mut c_void) };
            }) as lattice_viewport::CameraChangedCallback
        });
        viewport.set_camera_changed_callback(callback);
    });
    #[cfg(not(target_os = "macos"))]
    let _ = (viewport, callback, context);
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be live and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_select_mesh(
    viewport: *mut LatticeViewport,
    mesh_id: u64,
    focus: bool,
) -> bool {
    catch_unwind(AssertUnwindSafe(|| {
        if viewport.is_null() || !is_main_thread() {
            return false;
        }
        #[cfg(target_os = "macos")]
        {
            let mesh_id = (mesh_id != 0).then_some(MeshId(mesh_id));
            // SAFETY: Null was rejected and the C contract keeps the handle live. Controller
            // mutation is interior and does not hold a Rust exclusive reference across callbacks.
            unsafe { &*viewport }.controller.select_mesh(mesh_id, focus)
        }
        #[cfg(not(target_os = "macos"))]
        {
            false
        }
    }))
    .unwrap_or(false)
}

#[unsafe(no_mangle)]
/// # Safety
///
/// The callback and context must remain valid until cleared or viewport destruction. The call
/// must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_set_selection_changed_callback(
    viewport: *mut LatticeViewport,
    callback: LatticeViewportSelectionChangedCallback,
    context: *mut c_void,
) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, move |viewport| {
        let callback = callback.map(|callback| {
            let context = context as usize;
            Rc::new(move |mesh_id: Option<MeshId>| {
                // SAFETY: The foreign caller keeps the callback/context valid until clearing it;
                // invocation is synchronous on the AppKit main thread.
                unsafe { callback(mesh_id.map_or(0, |id| id.0), context as *mut c_void) };
            }) as lattice_viewport::SelectionChangedCallback
        });
        viewport.set_selection_changed_callback(callback);
    });
    #[cfg(not(target_os = "macos"))]
    let _ = (viewport, callback, context);
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or live, and the call must occur on the AppKit main thread.
pub unsafe extern "C" fn lattice_viewport_request_redraw(viewport: *mut LatticeViewport) {
    #[cfg(target_os = "macos")]
    with_viewport(viewport, |viewport| viewport.request_redraw());
    #[cfg(not(target_os = "macos"))]
    let _ = viewport;
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `viewport` must be null or a uniquely owned live handle; destruction must run on main.
pub unsafe extern "C" fn lattice_viewport_destroy(viewport: *mut LatticeViewport) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if viewport.is_null() || !is_main_thread() {
            return;
        }
        // SAFETY: A non-null viewport is uniquely returned by this library and destroyed once.
        let viewport = unsafe { Box::from_raw(viewport) };
        #[cfg(target_os = "macos")]
        viewport.controller.clear_callbacks();
        drop(viewport);
    }));
}

#[unsafe(no_mangle)]
/// # Safety
///
/// `value` must be null or a uniquely owned string returned by this library.
pub unsafe extern "C" fn lattice_string_free(value: *mut c_char) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if !value.is_null() {
            // SAFETY: The C contract permits only strings returned as owned allocations.
            drop(unsafe { CString::from_raw(value) });
        }
    }));
}

#[unsafe(no_mangle)]
pub extern "C" fn lattice_bridge_version() -> *const c_char {
    catch_unwind(|| BRIDGE_VERSION.as_ptr().cast()).unwrap_or(ptr::null())
}

#[unsafe(no_mangle)]
pub extern "C" fn lattice_bridge_abi_version() -> u32 {
    catch_unwind(|| ABI_VERSION).unwrap_or(0)
}

#[unsafe(no_mangle)]
pub extern "C" fn lattice_bridge_capabilities_json() -> *const c_char {
    catch_unwind(|| CAPABILITIES_JSON.as_ptr().cast()).unwrap_or(ptr::null())
}

fn ffi_with_error<T: Copy>(
    error_out: *mut *mut c_char,
    failure: T,
    operation: impl FnOnce() -> Result<T, String>,
) -> T {
    // SAFETY: A non-null out-parameter is required by the C contract to be writable.
    unsafe { clear_error(error_out) };
    match catch_unwind(AssertUnwindSafe(operation)) {
        Ok(Ok(value)) => value,
        Ok(Err(error)) => {
            // SAFETY: A non-null out-parameter is required by the C contract to be writable.
            unsafe { set_error(error_out, error) };
            failure
        }
        Err(_) => {
            // SAFETY: A non-null out-parameter is required by the C contract to be writable.
            unsafe { set_error(error_out, "a Rust panic was contained at the ABI boundary") };
            failure
        }
    }
}

/// # Safety
///
/// A non-null pointer must reference a live runtime returned by this library.
unsafe fn required_runtime<'a>(runtime: *mut LatticeRuntime) -> Result<&'a LatticeRuntime, String> {
    // SAFETY: The caller contract supplies a live handle; `as_ref` handles null.
    unsafe { runtime.as_ref() }.ok_or_else(|| "runtime must not be null".into())
}

/// # Safety
///
/// A non-null `bytes` pointer must cover `length` readable bytes.
unsafe fn borrowed_bytes<'a>(bytes: *const u8, length: usize) -> Result<&'a [u8], String> {
    if length == 0 {
        return Ok(&[]);
    }
    if bytes.is_null() {
        return Err("bytes must not be null when length is nonzero".into());
    }
    if length > isize::MAX as usize {
        return Err("byte length exceeds the platform slice limit".into());
    }
    // SAFETY: The caller contract requires `length` readable bytes and null was rejected.
    Ok(unsafe { std::slice::from_raw_parts(bytes, length) })
}

#[cfg(target_os = "macos")]
fn with_viewport(
    viewport: *mut LatticeViewport,
    operation: impl FnOnce(&lattice_viewport::ViewportController),
) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if viewport.is_null() || !is_main_thread() {
            return;
        }
        // SAFETY: The null case was handled and the C contract keeps the viewport alive. All
        // non-destroying controller mutation is interior, so callbacks may safely obtain another
        // shared reference after scene/callback RefCell borrows have ended.
        operation(&unsafe { &*viewport }.controller);
    }));
}

#[cfg(test)]
mod tests {
    use std::ffi::CStr;

    use super::*;

    #[test]
    fn version_and_header_constants_are_locked() {
        // SAFETY: Version and capabilities are static NUL-terminated strings.
        assert_eq!(
            unsafe { CStr::from_ptr(lattice_bridge_version()) }
                .to_str()
                .unwrap(),
            "1.0.0"
        );
        assert_eq!(lattice_bridge_abi_version(), 1);
        let header = include_str!("../include/lattice_swift_bridge.h");
        assert!(header.contains("#define LATTICE_BRIDGE_ABI_VERSION 1"));
        assert!(header.contains("#define LATTICE_BRIDGE_HISTORY_PROTOCOL_VERSION 3"));
        assert!(header.contains("#define LATTICE_BRIDGE_AUTHORITY_PROTOCOL_VERSION 4"));
        assert!(
            header.contains("#define LATTICE_BRIDGE_SUPPORTED_PROTOCOL_VERSIONS \"[1,2,3,4]\"")
        );
        assert!(header.contains("#define LATTICE_BRIDGE_MAX_BASE_URL_BYTES"));
        assert!(header.contains("#define LATTICE_BRIDGE_MAX_DISPLAY_NAME_BYTES 255u"));
        assert!(header.contains("LATTICE_STANDARD_VIEW_ISOMETRIC = 0"));
        assert!(header.contains("LATTICE_STANDARD_VIEW_RIGHT = 3"));
        assert!(header.contains("#define LATTICE_BRIDGE_COMMAND_QUEUE_CAPACITY 128u"));
        assert!(header.contains("#define LATTICE_BRIDGE_MAX_ACTIVE_COMMANDS 8u"));
        assert!(header.contains("#define LATTICE_BRIDGE_MAX_OPEN_WORKSPACES 256u"));
        assert!(header.contains("#define LATTICE_BRIDGE_PREPARED_MESH_COUNT_LIMIT 16u"));
        assert!(header.contains("#define LATTICE_BRIDGE_MAX_STL_INPUT_BYTES"));
        assert!(header.contains("#define LATTICE_CAMERA_STATE_VERSION 1u"));
        assert_eq!(lattice_viewport::CAMERA_STATE_VERSION, 1);
        assert_eq!(std::mem::size_of::<CameraState>(), 28);
        assert!(header.contains("lattice_viewport_orbit_by"));
        assert!(header.contains("lattice_viewport_get_camera_state"));
        assert!(header.contains("lattice_viewport_set_camera_changed_callback"));
        assert!(header.contains("lattice_viewport_select_mesh"));
        assert!(header.contains("lattice_viewport_set_selection_changed_callback"));
        assert!(header.contains("lattice_viewport_request_redraw"));
        let capabilities: serde_json::Value = serde_json::from_str(
            unsafe { CStr::from_ptr(lattice_bridge_capabilities_json()) }
                .to_str()
                .unwrap(),
        )
        .unwrap();
        assert_eq!(
            capabilities["supported_protocol_versions"],
            serde_json::json!(crate::protocol::SUPPORTED_PROTOCOL_VERSIONS)
        );
    }

    #[test]
    fn owned_string_free_accepts_value_and_null() {
        let value = owned_c_string("owned");
        // SAFETY: `value` is library-owned and null is explicitly accepted.
        unsafe {
            lattice_string_free(value);
            lattice_string_free(ptr::null_mut());
        }
    }

    #[test]
    fn malformed_ffi_inputs_fail_without_unwinding() {
        // SAFETY: This test deliberately supplies detectable malformed inputs and obeys all
        // remaining pointer-lifetime rules while checking the boundary responses.
        unsafe {
            let mut error = ptr::null_mut();
            assert!(!lattice_runtime_send_json(
                ptr::null_mut(),
                c"{}".as_ptr(),
                &mut error
            ));
            assert!(!error.is_null());
            lattice_string_free(error);

            let invalid = [0xff_u8, 0];
            let mut error = ptr::null_mut();
            assert!(lattice_runtime_create(invalid.as_ptr().cast(), &mut error).is_null());
            assert!(!error.is_null());
            lattice_string_free(error);

            let mut error = ptr::null_mut();
            assert_eq!(
                lattice_runtime_stage_transfer(
                    ptr::null_mut(),
                    ptr::null(),
                    1,
                    c"x".as_ptr(),
                    &mut error,
                ),
                0
            );
            lattice_string_free(error);
            let drained = lattice_runtime_drain_events_json(ptr::null_mut());
            assert!(!drained.is_null());
            lattice_string_free(drained);
        }
    }

    #[test]
    fn oversized_lengths_are_rejected_before_borrowing_memory() {
        // SAFETY: The deliberately dangling non-null pointer is never dereferenced because each
        // impossible or operation-specific oversized length must be rejected first.
        unsafe {
            let dangling = std::ptr::NonNull::<u8>::dangling().as_ptr().cast_const();
            assert!(borrowed_bytes(dangling, usize::MAX).is_err());

            let mut error = ptr::null_mut();
            let runtime = lattice_runtime_create(c"http://127.0.0.1:9".as_ptr(), &mut error);
            assert!(!runtime.is_null(), "{}", error_message(error));

            let id = lattice_runtime_stage_transfer(
                runtime,
                dangling,
                DEFAULT_TRANSFER_ITEM_LIMIT + 1,
                c"oversized.bin".as_ptr(),
                &mut error,
            );
            assert_eq!(id, 0);
            assert!(!error.is_null());
            lattice_string_free(error);

            error = ptr::null_mut();
            let mesh = lattice_stl_prepare(
                dangling,
                MAX_STL_BYTES + 1,
                c"oversized.stl".as_ptr(),
                &mut error,
            );
            assert!(mesh.is_null());
            assert!(!error.is_null());
            lattice_string_free(error);

            error = ptr::null_mut();
            assert!(lattice_runtime_shutdown(runtime, 2_000, &mut error));
            lattice_runtime_destroy(runtime);
        }
    }

    #[test]
    fn retained_ffi_strings_are_bounded_before_cloning() {
        let oversized_base_url =
            CString::new("x".repeat(MAX_BASE_URL_BYTES + 1)).expect("test URL has no NUL");
        let oversized_display_name = CString::new("x".repeat(MAX_DISPLAY_NAME_BYTES + 1))
            .expect("test display name has no NUL");

        // SAFETY: Every supplied C string and byte buffer is live for its call, and each returned
        // allocation or handle is released exactly once.
        unsafe {
            let mut error = ptr::null_mut();
            assert!(lattice_runtime_create(oversized_base_url.as_ptr(), &mut error).is_null());
            assert!(!error.is_null());
            lattice_string_free(error);

            error = ptr::null_mut();
            let runtime = lattice_runtime_create(c"http://127.0.0.1:9".as_ptr(), &mut error);
            assert!(!runtime.is_null(), "{}", error_message(error));

            let bytes = b"x";
            assert_eq!(
                lattice_runtime_stage_transfer(
                    runtime,
                    bytes.as_ptr(),
                    bytes.len(),
                    oversized_display_name.as_ptr(),
                    &mut error,
                ),
                0
            );
            assert!(!error.is_null());
            lattice_string_free(error);

            error = ptr::null_mut();
            assert!(
                lattice_stl_prepare(
                    bytes.as_ptr(),
                    bytes.len(),
                    oversized_display_name.as_ptr(),
                    &mut error,
                )
                .is_null()
            );
            assert!(!error.is_null());
            lattice_string_free(error);

            error = ptr::null_mut();
            assert!(lattice_runtime_shutdown(runtime, 2_000, &mut error));
            lattice_runtime_destroy(runtime);
        }
    }

    #[test]
    fn staged_transfer_has_stable_borrow_until_destroy() {
        // SAFETY: Every handle is kept live until its single destroy, and borrowed byte pointers
        // are read only before the owning transfer is destroyed.
        unsafe {
            let mut error = ptr::null_mut();
            let runtime = lattice_runtime_create(c"http://127.0.0.1:9".as_ptr(), &mut error);
            assert!(!runtime.is_null(), "{}", error_message(error));
            let bytes = b"mesh bytes";
            let id = lattice_runtime_stage_transfer(
                runtime,
                bytes.as_ptr(),
                bytes.len(),
                c"mesh.stl".as_ptr(),
                &mut error,
            );
            assert_ne!(id, 0, "{}", error_message(error));
            let transfer = lattice_runtime_take_transfer(runtime, id, &mut error);
            assert!(!transfer.is_null(), "{}", error_message(error));
            assert_eq!(lattice_byte_transfer_length(transfer), bytes.len());
            assert_eq!(
                std::slice::from_raw_parts(
                    lattice_byte_transfer_data(transfer),
                    lattice_byte_transfer_length(transfer),
                ),
                bytes
            );
            lattice_byte_transfer_destroy(transfer);
            assert!(lattice_runtime_take_transfer(runtime, id, &mut error).is_null());
            lattice_string_free(error);
            assert!(lattice_runtime_shutdown(runtime, 2_000, &mut error));
            lattice_runtime_destroy(runtime);
        }
    }

    fn error_message(error: *mut c_char) -> String {
        if error.is_null() {
            return "no error".into();
        }
        // SAFETY: Test error pointers are library-owned NUL-terminated strings.
        unsafe { CStr::from_ptr(error) }
            .to_string_lossy()
            .into_owned()
    }
}
