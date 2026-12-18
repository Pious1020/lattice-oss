#[cfg(target_os = "macos")]
use std::ffi::c_void;
#[cfg(target_os = "macos")]
use std::ffi::{CStr, CString, c_char};
#[cfg(target_os = "macos")]
use std::ptr;
#[cfg(target_os = "macos")]
use std::thread;

#[cfg(target_os = "macos")]
use lattice_swift_bridge::*;

#[cfg(target_os = "macos")]
struct CallbackState {
    viewport: *mut LatticeViewport,
    camera_events: Vec<CameraState>,
    selection_events: Vec<u64>,
    reentrant_camera_reads: usize,
    reentrant_selection_writes: usize,
}

#[cfg(target_os = "macos")]
impl CallbackState {
    fn new(viewport: *mut LatticeViewport) -> Self {
        Self {
            viewport,
            camera_events: Vec::new(),
            selection_events: Vec::new(),
            reentrant_camera_reads: 0,
            reentrant_selection_writes: 0,
        }
    }
}

#[cfg(target_os = "macos")]
unsafe extern "C" fn camera_changed(state: *const CameraState, context: *mut c_void) {
    assert!(!state.is_null());
    assert!(!context.is_null());
    // SAFETY: The smoke keeps both stack allocations alive until it clears callbacks.
    let callback_state = unsafe { &mut *context.cast::<CallbackState>() };
    let state = unsafe { state.read() };
    callback_state.camera_events.push(state);
    let mut observed = state;
    // SAFETY: The callback runs synchronously on main and the source viewport remains live. This
    // deliberately reenters the ABI while the outer camera operation is still on its stack.
    assert!(unsafe { lattice_viewport_get_camera_state(callback_state.viewport, &mut observed) });
    assert_eq!(observed, state);
    callback_state.reentrant_camera_reads += 1;
}

#[cfg(target_os = "macos")]
unsafe extern "C" fn selection_changed(mesh_id: u64, context: *mut c_void) {
    assert!(!context.is_null());
    // SAFETY: The smoke keeps the stack allocation alive until it clears callbacks.
    let callback_state = unsafe { &mut *context.cast::<CallbackState>() };
    callback_state.selection_events.push(mesh_id);
    // SAFETY: Re-selecting the already authoritative selection is a non-destructive, reentrant
    // mutation. It must succeed without recursively notifying because selection is unchanged.
    assert!(unsafe { lattice_viewport_select_mesh(callback_state.viewport, mesh_id, false) });
    callback_state.reentrant_selection_writes += 1;
}

#[cfg(target_os = "macos")]
fn main() {
    objc2::rc::autoreleasepool(|_| run_smoke());
}

#[cfg(not(target_os = "macos"))]
fn main() {
    println!("SKIP: native Metal viewport requires macOS");
}

#[cfg(target_os = "macos")]
fn run_smoke() {
    let ascii = br#"solid triangle
facet normal 0 0 1
  outer loop
    vertex 0 0 0
    vertex 2 0 0
    vertex 0 2 0
  endloop
endfacet
endsolid triangle
"#;
    let binary = binary_triangle();

    let ascii_mesh = must_prepare(ascii.to_vec(), "ascii.stl");
    println!("prepared ASCII STL off-main");
    let binary_mesh = must_prepare(binary, "binary.stl");
    println!("prepared binary STL off-main");
    let malformed = prepare_off_main(b"not an STL".to_vec(), "malformed.stl");
    assert!(malformed.is_err(), "malformed STL unexpectedly prepared");
    println!("malformed STL rejected");

    let mut error = ptr::null_mut();
    // SAFETY: This is the process main thread and `error` points to writable storage.
    let viewport = unsafe { lattice_viewport_create(&mut error) };
    if viewport.is_null() {
        let message = take_error(error);
        // SAFETY: Both handles are uniquely owned by this smoke process.
        unsafe {
            lattice_prepared_mesh_destroy(ascii_mesh);
            lattice_prepared_mesh_destroy(binary_mesh);
        }
        if message == "Metal is unavailable on this Mac" {
            println!("SKIP: no Metal device is available");
            return;
        }
        panic!("viewport creation failed: {message}");
    }
    // SAFETY: `viewport` is a live handle created on this process main thread.
    assert!(!unsafe { lattice_viewport_native_view(viewport) }.is_null());
    println!("created main-thread viewport and native NSView");

    let mut callbacks = CallbackState::new(viewport);
    let context = ptr::from_mut(&mut callbacks).cast::<c_void>();
    // SAFETY: Function pointers and `context` remain live until explicitly cleared below.
    unsafe {
        lattice_viewport_set_camera_changed_callback(viewport, Some(camera_changed), context);
        lattice_viewport_set_selection_changed_callback(viewport, Some(selection_changed), context);
    }

    let old_id = insert(viewport, ascii_mesh);
    println!("inserted prepared mesh");
    // SAFETY: `viewport` is live and this helper is still on the process main thread.
    unsafe { lattice_viewport_fit_all(viewport) };
    for view in 0..=3 {
        // SAFETY: `viewport` is live and `view` is a documented standard-view constant.
        unsafe { lattice_viewport_set_standard_view(viewport, view) };
    }
    // SAFETY: `viewport` is live and this helper is on the process main thread.
    unsafe {
        lattice_viewport_set_wireframe(viewport, true);
        lattice_viewport_set_wireframe(viewport, false);
    }
    println!("fit all four standard views and toggled wireframe");

    let mut camera = CameraState {
        version: 0,
        yaw_radians: 0.0,
        pitch_radians: 0.0,
        target_x: 0.0,
        target_y: 0.0,
        target_z: 0.0,
        distance: 0.0,
    };
    // SAFETY: All pointers are live and calls remain on the AppKit main thread.
    unsafe {
        assert!(lattice_viewport_get_camera_state(viewport, &mut camera));
        assert_eq!(camera.version, 1);
        let event_count = callbacks.camera_events.len();
        lattice_viewport_orbit_by(viewport, 24.0, -12.0);
        lattice_viewport_pan_by(viewport, 5.0, -3.0);
        lattice_viewport_zoom_by(viewport, 0.25);
        assert!(callbacks.camera_events.len() >= event_count + 3);

        let stable = callbacks.camera_events.len();
        lattice_viewport_orbit_by(viewport, f32::NAN, 1.0);
        lattice_viewport_pan_by(viewport, 1.0, f32::INFINITY);
        lattice_viewport_zoom_by(viewport, f32::NEG_INFINITY);
        assert_eq!(callbacks.camera_events.len(), stable);

        camera.yaw_radians += 0.4;
        camera.distance *= 0.8;
        assert!(lattice_viewport_set_camera_state(viewport, &camera));
        let mut restored = camera;
        assert!(lattice_viewport_get_camera_state(viewport, &mut restored));
        assert!(restored.yaw_radians.is_finite());
        assert!(restored.distance.is_finite());
        let stable_camera = restored;
        let extreme = CameraState {
            target_x: f32::MAX,
            target_y: f32::MAX,
            target_z: f32::MAX,
            distance: 1.0,
            ..stable_camera
        };
        assert!(!lattice_viewport_set_camera_state(viewport, &extreme));
        assert!(lattice_viewport_get_camera_state(viewport, &mut restored));
        assert_eq!(restored, stable_camera);
        assert!(!lattice_viewport_set_camera_state(viewport, ptr::null()));

        assert!(lattice_viewport_select_mesh(viewport, old_id, true));
        assert_eq!(callbacks.selection_events.last(), Some(&old_id));
        assert!(lattice_viewport_select_mesh(viewport, 0, false));
        assert_eq!(callbacks.selection_events.last(), Some(&0));
        assert!(!lattice_viewport_select_mesh(viewport, u64::MAX, true));
        lattice_viewport_request_redraw(viewport);
    }
    assert_eq!(
        callbacks.reentrant_camera_reads,
        callbacks.camera_events.len()
    );
    assert_eq!(
        callbacks.reentrant_selection_writes,
        callbacks.selection_events.len()
    );
    println!("camera commands, persistence, callbacks, selection, and redraw passed");

    // Simulate a replacement transaction: the first new mesh inserts, the second
    // deterministically fails on a null viewport and consumes its preparation.
    let replacement = must_prepare(
        br#"solid replacement
facet normal 0 0 1
outer loop
vertex 0 0 0
vertex 1 0 0
vertex 0 1 0
endloop
endfacet
endsolid replacement
"#
        .to_vec(),
        "replacement.stl",
    );
    let replacement_id = insert(viewport, replacement);
    let mut replacement_error = ptr::null_mut();
    // SAFETY: The null viewport intentionally exercises the ABI's deterministic
    // consumed-on-failure contract; `binary_mesh` is a unique live preparation.
    assert_eq!(
        unsafe {
            lattice_viewport_insert_prepared_mesh(
                ptr::null_mut(),
                binary_mesh,
                &mut replacement_error,
            )
        },
        0
    );
    let failure = take_error(replacement_error);
    assert!(
        failure.contains("viewport must not be null"),
        "unexpected failure: {failure}"
    );
    // SAFETY: `viewport` is live, IDs came from successful insertions, and this is the main thread.
    assert!(unsafe { lattice_viewport_remove_mesh(viewport, replacement_id) });
    // SAFETY: `viewport` is live and `old_id` is the prior successful insertion.
    assert!(unsafe { lattice_viewport_remove_mesh(viewport, old_id) });
    println!("transactional replacement rollback preserved prior scene");

    // SAFETY: `viewport` is live and owned by this process on its main thread.
    unsafe {
        lattice_viewport_clear(viewport);
        lattice_viewport_set_camera_changed_callback(viewport, None, ptr::null_mut());
        lattice_viewport_set_selection_changed_callback(viewport, None, ptr::null_mut());
        lattice_viewport_destroy(viewport);
    }
    println!("destroyed viewport");
}

#[cfg(target_os = "macos")]
fn insert(viewport: *mut LatticeViewport, mesh: *mut LatticePreparedMesh) -> u64 {
    let mut error = ptr::null_mut();
    // SAFETY: `viewport` is live on the process main thread, `mesh` is uniquely
    // owned, and `error` points to writable storage.
    let id = unsafe { lattice_viewport_insert_prepared_mesh(viewport, mesh, &mut error) };
    assert_ne!(id, 0, "mesh insertion failed: {}", take_error(error));
    id
}

#[cfg(target_os = "macos")]
fn must_prepare(bytes: Vec<u8>, name: &'static str) -> *mut LatticePreparedMesh {
    prepare_off_main(bytes, name)
        .map(|address| address as *mut LatticePreparedMesh)
        .unwrap_or_else(|error| fail(error))
}

#[cfg(target_os = "macos")]
fn prepare_off_main(bytes: Vec<u8>, name: &'static str) -> Result<usize, String> {
    thread::spawn(move || {
        let name = CString::new(name).expect("static display name has no NUL");
        let mut error = ptr::null_mut();
        // SAFETY: `bytes` and `name` remain borrowed for the duration of this call;
        // `error` points to writable storage and the returned opaque handle is owned.
        let mesh =
            unsafe { lattice_stl_prepare(bytes.as_ptr(), bytes.len(), name.as_ptr(), &mut error) };
        if mesh.is_null() {
            Err(take_error(error))
        } else {
            Ok(mesh as usize)
        }
    })
    .join()
    .unwrap_or_else(|_| Err("preparation thread panicked".into()))
}

#[cfg(target_os = "macos")]
fn take_error(error: *mut c_char) -> String {
    if error.is_null() {
        return "no error".into();
    }
    // SAFETY: Error strings are owned, NUL-terminated strings returned by this ABI.
    let message = unsafe { CStr::from_ptr(error) }
        .to_string_lossy()
        .into_owned();
    // SAFETY: `error` is an owned string returned by this ABI (or null was handled above).
    unsafe { lattice_string_free(error) };
    message
}

#[cfg(target_os = "macos")]
fn fail(error: String) -> ! {
    panic!("viewport smoke failed: {error}");
}

#[cfg(target_os = "macos")]
fn binary_triangle() -> Vec<u8> {
    let mut bytes = vec![0_u8; 84 + 50];
    bytes[..15].copy_from_slice(b"binary triangle");
    bytes[80..84].copy_from_slice(&1_u32.to_le_bytes());
    let mut offset = 84;
    for value in [
        0.0_f32, 0.0, 1.0, 0.0, 0.0, 0.0, 2.0, 0.0, 0.0, 0.0, 2.0, 0.0,
    ] {
        bytes[offset..offset + 4].copy_from_slice(&value.to_le_bytes());
        offset += 4;
    }
    // Attribute byte count remains zero.
    bytes
}
