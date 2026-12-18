fn main() -> eframe::Result {
    let fixture = std::env::args().any(|argument| argument == "--fixture")
        || std::env::var_os("LATTICE_WINDOWS_FIXTURE").is_some();
    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title("Lattice")
            .with_inner_size([1440.0, 920.0])
            .with_min_inner_size([900.0, 640.0]),
        renderer: eframe::Renderer::Wgpu,
        depth_buffer: 24,
        multisampling: 0,
        ..Default::default()
    };
    eframe::run_native(
        "Lattice",
        options,
        Box::new(move |context| Ok(Box::new(lattice_windows::LatticeApp::new(context, fixture)))),
    )
}
