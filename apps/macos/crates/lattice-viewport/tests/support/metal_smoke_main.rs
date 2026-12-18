#[cfg(target_os = "macos")]
fn main() {
    objc2::rc::autoreleasepool(|_| {
        let mtm = objc2::MainThreadMarker::new().expect("smoke helper must run on the main thread");
        match lattice_viewport::ViewportController::new(mtm) {
            Ok(controller) => {
                let _ = controller.native_view();
                println!("Metal viewport constructed");
            }
            Err(lattice_viewport::ViewportError::MetalUnavailable) => {
                println!("SKIP: no Metal device is available");
            }
            Err(error) => panic!("Metal viewport setup failed: {error}"),
        }
    });
}

#[cfg(not(target_os = "macos"))]
fn main() {
    println!("SKIP: native Metal viewport requires macOS");
}
