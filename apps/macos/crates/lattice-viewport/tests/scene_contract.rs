use std::f32::consts::{FRAC_PI_2, FRAC_PI_4};

use lattice_viewport::{
    CAMERA_STATE_VERSION, CameraState, MAX_PENDING_SCENE_EVENTS, MAX_SCENE_EVENT_DRAIN,
    MAX_SCENE_MESHES, MAX_SCENE_TEXT_BYTES, MeshId, PointOrigin, PreparedMesh,
    ReplacementCameraPolicy, ReplacementOutcome, SceneController, SceneError, SceneEvent,
    SelectionOrigin, StandardView, ViewportMetrics, prepare_stl,
};

fn prepared_mesh(name: impl Into<String>, triangles: &[[[f32; 3]; 3]]) -> PreparedMesh {
    let mut stl = String::from("solid scene-contract\n");
    for triangle in triangles {
        stl.push_str("  facet normal 0 0 0\n    outer loop\n");
        for point in triangle {
            stl.push_str(&format!(
                "      vertex {} {} {}\n",
                point[0], point[1], point[2]
            ));
        }
        stl.push_str("    endloop\n  endfacet\n");
    }
    stl.push_str("endsolid scene-contract\n");
    prepare_stl(name, stl.as_bytes()).expect("test STL should be admitted")
}

fn square_mesh(name: impl Into<String>, half_extent: f32, z: f32) -> PreparedMesh {
    prepared_mesh(
        name,
        &[
            [
                [-half_extent, -half_extent, z],
                [half_extent, -half_extent, z],
                [half_extent, half_extent, z],
            ],
            [
                [-half_extent, -half_extent, z],
                [half_extent, half_extent, z],
                [-half_extent, half_extent, z],
            ],
        ],
    )
}

fn tiny_mesh(name: impl Into<String>) -> PreparedMesh {
    prepared_mesh(name, &[[[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]])
}

fn selection_events(controller: &mut SceneController) -> Vec<(Option<MeshId>, SelectionOrigin)> {
    controller
        .drain_events(usize::MAX)
        .into_events()
        .into_iter()
        .filter_map(|event| match event {
            SceneEvent::SelectionChanged { selected, origin } => Some((selected, origin)),
            _ => None,
        })
        .collect()
}

#[derive(Debug, PartialEq)]
struct SceneSnapshot {
    meshes: Vec<(MeshId, String, bool, [f32; 4])>,
    expanded_bytes: usize,
    selected: Option<MeshId>,
    camera: CameraState,
    metrics: ViewportMetrics,
    wireframe: bool,
}

fn snapshot(controller: &SceneController) -> SceneSnapshot {
    SceneSnapshot {
        meshes: controller
            .meshes()
            .map(|mesh| {
                (
                    mesh.id(),
                    mesh.display_name().to_owned(),
                    mesh.visible(),
                    mesh.base_color(),
                )
            })
            .collect(),
        expanded_bytes: controller.expanded_byte_count(),
        selected: controller.selected_mesh(),
        camera: controller.camera_state(),
        metrics: controller.metrics(),
        wireframe: controller.wireframe(),
    }
}

fn assert_approx(actual: f32, expected: f32) {
    assert!(
        (actual - expected).abs() <= 1.0e-5,
        "expected {expected}, got {actual}"
    );
}

fn assert_finite_camera(state: CameraState) {
    assert!(state.yaw_radians.is_finite());
    assert!(state.pitch_radians.is_finite());
    assert!(state.target_x.is_finite());
    assert!(state.target_y.is_finite());
    assert!(state.target_z.is_finite());
    assert!(state.distance.is_finite() && state.distance > 0.0);
}

#[test]
fn controller_is_truthfully_send_and_sync() {
    fn assert_send_sync<T: Send + Sync>() {}
    assert_send_sync::<SceneController>();
}

#[test]
fn viewport_metrics_keep_logical_points_separate_from_pixels_and_map_origins() {
    let rounded = ViewportMetrics::new(10.25, 20.5, 2.0).expect("valid metrics");
    assert_eq!(rounded.physical_size_pixels(), (21, 41));

    let mut scene = SceneController::new();
    scene
        .set_viewport_metrics(200.0, 100.0, 1.0)
        .expect("valid logical viewport");
    scene
        .insert_prepared_mesh(square_mesh("origin-square", 1.0, 0.0))
        .expect("insert square");
    scene.set_standard_view(StandardView::Top);

    let from_top = scene
        .raycast([100.0, 25.0], PointOrigin::TopLeft)
        .expect("top-left point should hit");
    let equivalent_from_bottom = scene
        .raycast([100.0, 75.0], PointOrigin::BottomLeft)
        .expect("equivalent bottom-left point should hit");
    assert_eq!(from_top.mesh_id(), equivalent_from_bottom.mesh_id());
    for (first, second) in from_top
        .position()
        .into_iter()
        .zip(equivalent_from_bottom.position())
    {
        assert_approx(first, second);
    }

    let lower_from_bottom = scene
        .raycast([100.0, 25.0], PointOrigin::BottomLeft)
        .expect("mirrored lower point should hit");
    assert!(from_top.position()[1] > 0.0);
    assert!(lower_from_bottom.position()[1] < 0.0);

    let camera_before_dpi_change = scene.camera_state();
    scene
        .set_viewport_metrics(200.0, 100.0, 2.0)
        .expect("DPI-only change should be valid");
    assert_eq!(scene.metrics().physical_size_pixels(), (400, 200));
    assert_eq!(scene.camera_state(), camera_before_dpi_change);
    let high_dpi_hit = scene
        .raycast([100.0, 25.0], PointOrigin::TopLeft)
        .expect("logical picking should not scale with DPI");
    assert_eq!(high_dpi_hit.mesh_id(), from_top.mesh_id());

    let stable = snapshot(&scene);
    for invalid in [
        (f32::NAN, 100.0, 1.0),
        (-1.0, 100.0, 1.0),
        (200.0, f32::INFINITY, 1.0),
        (200.0, 100.0, 0.0),
        (200.0, 100.0, 65.0),
    ] {
        assert!(
            scene
                .set_viewport_metrics(invalid.0, invalid.1, invalid.2)
                .is_err()
        );
        assert_eq!(snapshot(&scene), stable);
    }

    scene
        .set_viewport_metrics(0.0, 0.0, 2.0)
        .expect("zero logical extent represents a minimized viewport");
    assert_eq!(scene.metrics().physical_size_pixels(), (0, 0));
    assert!(scene.raycast([0.0, 0.0], PointOrigin::TopLeft).is_none());
}

#[test]
fn mesh_ids_colors_and_iteration_are_stable_and_monotonic() {
    let mut scene = SceneController::new();
    let first = scene
        .insert_prepared_mesh(tiny_mesh("first"))
        .expect("first mesh");
    let second = scene
        .insert_prepared_mesh(tiny_mesh("second"))
        .expect("second mesh");
    let first_color = scene.mesh(first).expect("first metadata").base_color();
    let second_color = scene.mesh(second).expect("second metadata").base_color();
    assert_eq!((first, second), (MeshId(1), MeshId(2)));
    assert_ne!(first_color, second_color);

    assert!(scene.remove_mesh(first));
    let third = scene
        .insert_prepared_mesh(tiny_mesh("third"))
        .expect("third mesh");
    assert_eq!(third, MeshId(3));
    assert_eq!(
        scene.meshes().map(|mesh| mesh.id()).collect::<Vec<_>>(),
        vec![second, third]
    );

    let mut repeated = SceneController::new();
    let repeated_first = repeated
        .insert_prepared_mesh(tiny_mesh("different-name"))
        .expect("repeat first");
    let repeated_second = repeated
        .insert_prepared_mesh(tiny_mesh("another-name"))
        .expect("repeat second");
    assert_eq!(
        repeated
            .mesh(repeated_first)
            .expect("metadata")
            .base_color(),
        first_color
    );
    assert_eq!(
        repeated
            .mesh(repeated_second)
            .expect("metadata")
            .base_color(),
        second_color
    );

    scene.clear();
    let after_clear = scene
        .insert_prepared_mesh(tiny_mesh("after-clear"))
        .expect("insert after clear");
    assert_eq!(after_clear, MeshId(4), "clear must not recycle live IDs");
}

#[test]
fn extreme_finite_geometry_is_rejected_transactionally_and_tiny_geometry_is_renderable() {
    let mut scene = SceneController::new();
    scene
        .insert_prepared_mesh(tiny_mesh("live"))
        .expect("insert live mesh");
    scene.drain_events(usize::MAX);
    scene.take_redraw_request();
    let before = snapshot(&scene);

    let huge = prepared_mesh(
        "finite-but-unrenderable.stl",
        &[[[1.0e38, 0.0, 0.0], [0.0, 1.0e38, 0.0], [0.0, 0.0, 1.0e38]]],
    );
    assert!(matches!(
        scene.insert_prepared_mesh(huge),
        Err(SceneError::UnrenderableGeometry)
    ));
    assert_eq!(snapshot(&scene), before);
    assert!(scene.drain_events(usize::MAX).events().is_empty());
    assert!(!scene.needs_redraw());

    let token = scene.begin_replacement().expect("replacement token");
    let huge_replacement = prepared_mesh(
        "finite-but-unrenderable-replacement.stl",
        &[[
            [-1.0e38, 0.0, 0.0],
            [0.0, -1.0e38, 0.0],
            [0.0, 0.0, -1.0e38],
        ]],
    );
    assert!(matches!(
        scene.plan_replacement(
            token,
            [huge_replacement],
            ReplacementCameraPolicy::PreserveExact,
        ),
        Err(SceneError::UnrenderableGeometry)
    ));
    assert_eq!(snapshot(&scene), before);
    assert!(scene.drain_events(usize::MAX).events().is_empty());
    assert!(!scene.needs_redraw());

    let valid_plan = scene
        .plan_replacement(
            token,
            [tiny_mesh("failed numeric admission consumed no ID")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("valid plan after numeric rejection");
    assert_eq!(
        valid_plan.planned_ids().collect::<Vec<_>>(),
        vec![MeshId(2)]
    );

    let mut tiny_scene = SceneController::new();
    let tiny_id = tiny_scene
        .insert_prepared_mesh(square_mesh("very-small-finite.stl", 1.0e-6, 0.0))
        .expect("very small finite mesh remains renderable");
    tiny_scene.fit_all();
    for view in [
        StandardView::Isometric,
        StandardView::Front,
        StandardView::Top,
        StandardView::Right,
    ] {
        tiny_scene.set_standard_view(view);
        assert_finite_camera(tiny_scene.camera_state());
    }
    assert!(tiny_scene.orbit_by(17.0, -9.0));
    assert!(tiny_scene.pan_by(3.0, 2.0));
    assert!(tiny_scene.zoom_by(-0.25));
    assert_finite_camera(tiny_scene.camera_state());
    tiny_scene.fit_all();
    tiny_scene.set_standard_view(StandardView::Top);
    let tiny_hit = tiny_scene
        .raycast([320.0, 240.0], PointOrigin::TopLeft)
        .expect("center ray should hit the very small fitted square");
    assert_eq!(tiny_hit.mesh_id(), tiny_id);
    assert!(tiny_hit.distance().is_finite());

    let mut large_scene = SceneController::new();
    let large_id = large_scene
        .insert_prepared_mesh(square_mesh("large-renderable.stl", 1.0e12, 0.0))
        .expect("large but representable geometry remains usable");
    large_scene.set_standard_view(StandardView::Top);
    assert_finite_camera(large_scene.camera_state());
    let large_hit = large_scene
        .raycast([320.0, 240.0], PointOrigin::TopLeft)
        .expect("center ray should hit the large fitted square");
    assert_eq!(large_hit.mesh_id(), large_id);
    assert!(large_hit.distance().is_finite());
}

#[test]
fn every_id_exposed_by_a_replacement_plan_is_permanently_reserved() {
    let mut scene = SceneController::new();
    assert_eq!(
        scene
            .insert_prepared_mesh(tiny_mesh("live"))
            .expect("insert live mesh"),
        MeshId(1)
    );
    scene.drain_events(usize::MAX);
    scene.take_redraw_request();
    let before_abandoned_plan = snapshot(&scene);

    let abandoned_token = scene.begin_replacement().expect("abandoned token");
    let abandoned = scene
        .plan_replacement(
            abandoned_token,
            [tiny_mesh("reserved-2"), tiny_mesh("reserved-3")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("abandoned plan");
    assert_eq!(
        abandoned.planned_ids().collect::<Vec<_>>(),
        vec![MeshId(2), MeshId(3)]
    );
    assert_eq!(snapshot(&scene), before_abandoned_plan);
    assert!(scene.drain_events(usize::MAX).events().is_empty());
    assert!(!scene.needs_redraw());
    drop(abandoned);

    assert_eq!(
        scene
            .insert_prepared_mesh(tiny_mesh("after-abandoned-plan"))
            .expect("insert after abandoned plan"),
        MeshId(4)
    );

    let current_token = scene.begin_replacement().expect("current token");
    let stale_plan = scene
        .plan_replacement(
            abandoned_token,
            [tiny_mesh("reserved-by-stale-plan")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("a stale token may still produce an inspectable plan");
    assert_eq!(
        stale_plan.planned_ids().collect::<Vec<_>>(),
        vec![MeshId(5)]
    );
    let before_stale_commit = snapshot(&scene);
    scene.drain_events(usize::MAX);
    scene.take_redraw_request();
    assert_eq!(
        scene.commit_replacement(stale_plan),
        ReplacementOutcome::Stale
    );
    assert_eq!(snapshot(&scene), before_stale_commit);
    assert!(scene.drain_events(usize::MAX).events().is_empty());
    assert!(!scene.needs_redraw());

    assert_eq!(
        scene
            .insert_prepared_mesh(tiny_mesh("after-stale-plan"))
            .expect("insert after stale plan"),
        MeshId(6)
    );
    let applied = scene
        .plan_replacement(
            current_token,
            [tiny_mesh("applied")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("current plan");
    assert_eq!(applied.planned_ids().collect::<Vec<_>>(), vec![MeshId(7)]);
    assert_eq!(
        scene.commit_replacement(applied),
        ReplacementOutcome::Applied
    );
    assert_eq!(
        scene.meshes().map(|mesh| mesh.id()).collect::<Vec<_>>(),
        vec![MeshId(7)]
    );
}

#[test]
fn selection_is_singular_and_reports_pointer_programmatic_and_empty_space_changes() {
    let mut scene = SceneController::new();
    scene
        .set_viewport_metrics(200.0, 200.0, 1.0)
        .expect("valid viewport");
    let front = scene
        .insert_prepared_mesh(square_mesh("front", 1.0, 0.1))
        .expect("front square");
    let back = scene
        .insert_prepared_mesh(square_mesh("back", 1.0, -0.1))
        .expect("back square");
    scene.set_standard_view(StandardView::Top);
    scene.drain_events(usize::MAX);

    let hit = scene
        .select_at([100.0, 100.0], PointOrigin::TopLeft)
        .expect("center should hit front square");
    assert_eq!(hit.mesh_id(), front);
    assert_eq!(scene.selected_mesh(), Some(front));
    assert_eq!(
        selection_events(&mut scene),
        vec![(Some(front), SelectionOrigin::Pointer)]
    );

    assert!(scene.select_mesh(Some(back), false));
    assert_eq!(scene.selected_mesh(), Some(back));
    assert_eq!(
        scene.meshes().filter(|mesh| mesh.selected()).count(),
        1,
        "selection must remain singular"
    );
    assert_eq!(
        selection_events(&mut scene),
        vec![(Some(back), SelectionOrigin::Programmatic)]
    );

    assert!(scene.select_mesh(Some(back), false));
    assert!(selection_events(&mut scene).is_empty());

    assert!(scene.select_at([0.0, 0.0], PointOrigin::TopLeft).is_none());
    assert_eq!(scene.selected_mesh(), None);
    assert_eq!(
        selection_events(&mut scene),
        vec![(None, SelectionOrigin::Pointer)]
    );
}

#[test]
fn picking_tests_triangles_not_only_aggregate_bounds() {
    let mut hole = SceneController::new();
    hole.set_viewport_metrics(200.0, 200.0, 1.0)
        .expect("valid viewport");
    let corner_triangles = [
        [[-2.0, -2.0, 0.0], [-1.0, -2.0, 0.0], [-2.0, -1.0, 0.0]],
        [[1.0, 1.0, 0.0], [2.0, 1.0, 0.0], [1.0, 2.0, 0.0]],
    ];
    hole.insert_prepared_mesh(prepared_mesh("aabb-hole", &corner_triangles))
        .expect("insert disjoint triangles");
    hole.set_standard_view(StandardView::Top);
    assert_eq!(
        hole.visible_bounds(),
        Some(([-2.0, -2.0, 0.0], [2.0, 2.0, 0.0]))
    );
    assert!(
        hole.raycast([100.0, 100.0], PointOrigin::TopLeft).is_none(),
        "the center ray crosses the mesh AABB but no triangle"
    );

    let mut solid = SceneController::new();
    solid
        .set_viewport_metrics(200.0, 200.0, 1.0)
        .expect("valid viewport");
    let id = solid
        .insert_prepared_mesh(square_mesh("solid", 1.0, 0.0))
        .expect("insert solid square");
    solid.set_standard_view(StandardView::Top);
    let hit = solid
        .raycast([100.0, 100.0], PointOrigin::TopLeft)
        .expect("center ray should hit an actual triangle");
    assert_eq!(hit.mesh_id(), id);
    assert!(hit.triangle_index() < 2);
    assert_approx(hit.position()[2], 0.0);
    assert!(hit.distance().is_finite() && hit.distance() > 0.0);
}

#[test]
fn hidden_meshes_are_not_picked_and_hiding_selection_clears_it_once() {
    let mut scene = SceneController::new();
    scene
        .set_viewport_metrics(200.0, 200.0, 1.0)
        .expect("valid viewport");
    let id = scene
        .insert_prepared_mesh(square_mesh("visible", 1.0, 0.0))
        .expect("insert square");
    scene.set_standard_view(StandardView::Top);
    assert!(scene.select_mesh(Some(id), false));
    scene.drain_events(usize::MAX);

    assert!(scene.set_mesh_visible(id, false));
    assert_eq!(scene.selected_mesh(), None);
    assert!(
        scene
            .raycast([100.0, 100.0], PointOrigin::TopLeft)
            .is_none()
    );
    let events = scene.drain_events(usize::MAX).into_events();
    assert_eq!(
        events,
        vec![
            SceneEvent::MeshVisibilityChanged { id, visible: false },
            SceneEvent::SelectionChanged {
                selected: None,
                origin: SelectionOrigin::SceneMutation,
            },
        ]
    );

    assert!(scene.set_mesh_visible(id, false));
    assert!(scene.drain_events(usize::MAX).events().is_empty());
    assert!(scene.set_mesh_visible(id, true));
    assert_eq!(scene.selected_mesh(), None);
}

#[test]
fn fit_standard_views_and_camera_state_round_trip_are_atomic() {
    let mut scene = SceneController::new();
    scene
        .set_viewport_metrics(800.0, 600.0, 1.5)
        .expect("valid viewport");
    scene
        .insert_prepared_mesh(prepared_mesh(
            "asymmetric",
            &[
                [[-4.0, -2.0, -1.0], [6.0, -2.0, -1.0], [-4.0, 4.0, 3.0]],
                [[6.0, -2.0, -1.0], [6.0, 4.0, 3.0], [-4.0, 4.0, 3.0]],
            ],
        ))
        .expect("insert asymmetric mesh");
    scene.fit_all();
    let fitted = scene.camera_state();
    assert_approx(fitted.target_x, 1.0);
    assert_approx(fitted.target_y, 1.0);
    assert_approx(fitted.target_z, 1.0);
    assert!(fitted.distance > 0.0);

    let expectations = [
        (
            StandardView::Isometric,
            -FRAC_PI_4,
            (1.0_f32 / 3.0_f32.sqrt()).asin(),
        ),
        (StandardView::Front, -FRAC_PI_2, 0.0),
        (StandardView::Top, FRAC_PI_2, 89.0_f32.to_radians()),
        (StandardView::Right, 0.0, 0.0),
    ];
    for (view, yaw, pitch) in expectations {
        scene.set_standard_view(view);
        let state = scene.camera_state();
        assert_approx(state.yaw_radians, yaw);
        assert_approx(state.pitch_radians, pitch);
        assert_approx(state.target_x, fitted.target_x);
        assert_approx(state.target_y, fitted.target_y);
        assert_approx(state.target_z, fitted.target_z);
        assert_approx(state.distance, fitted.distance);
    }

    assert!(scene.orbit_by(37.0, -11.0));
    assert!(scene.pan_by(9.0, -7.0));
    assert!(scene.zoom_by(-0.2));
    let round_trip = scene.camera_state();
    scene.set_standard_view(StandardView::Front);
    assert!(scene.set_camera_state(round_trip));
    assert_eq!(scene.camera_state(), round_trip);

    for invalid in [
        CameraState {
            version: CAMERA_STATE_VERSION + 1,
            ..round_trip
        },
        CameraState {
            yaw_radians: f32::NAN,
            ..round_trip
        },
        CameraState {
            distance: 0.0,
            ..round_trip
        },
    ] {
        assert!(!scene.set_camera_state(invalid));
        assert_eq!(scene.camera_state(), round_trip);
    }
}

#[test]
fn event_queue_and_text_projection_are_bounded_and_path_sanitized() {
    let mut scene = SceneController::new();
    assert!(scene.drain_events(usize::MAX).events().is_empty());
    let generated = MAX_PENDING_SCENE_EVENTS + 19;
    for index in 0..generated {
        assert!(scene.set_wireframe(index % 2 == 0));
    }
    let first = scene.drain_events(usize::MAX);
    assert_eq!(first.events().len(), MAX_SCENE_EVENT_DRAIN);
    assert_eq!(first.discarded_before_drain(), 19);
    assert!(
        first
            .events()
            .iter()
            .all(|event| matches!(event, SceneEvent::WireframeChanged(_)))
    );
    let second = scene.drain_events(usize::MAX);
    assert_eq!(second.events().len(), MAX_SCENE_EVENT_DRAIN);
    assert_eq!(second.discarded_before_drain(), 0);
    assert!(scene.drain_events(usize::MAX).events().is_empty());

    scene
        .insert_prepared_mesh(tiny_mesh("/fixture-root/private/folder/control\npart.stl"))
        .expect("insert path-like label");
    for index in 0..80 {
        scene
            .insert_prepared_mesh(tiny_mesh(format!(
                "C:\\secret\\project\\mesh-{index:03}-{}.stl",
                "x".repeat(140)
            )))
            .expect("insert projection mesh");
    }
    let projection = scene.text_projection();
    assert!(projection.len() <= MAX_SCENE_TEXT_BYTES);
    assert!(projection.contains("control part.stl"));
    assert!(!projection.contains("/fixture-root/"));
    assert!(!projection.contains("private/folder"));
    assert!(!projection.contains("C:\\secret"));
    assert!(projection.contains("additional meshes omitted"));
}

#[test]
fn debug_projection_is_bounded_and_never_exposes_raw_mesh_paths_or_vertices() {
    let mut scene = SceneController::new();
    scene
        .insert_prepared_mesh(tiny_mesh("/fixture-root/private/project/secret-part.stl"))
        .expect("insert path-bearing display label");
    let debug = format!("{scene:?}");
    assert!(debug.len() < 1_024);
    assert!(!debug.contains("fixture-root"));
    assert!(!debug.contains("private"));
    assert!(!debug.contains("secret-part"));
    assert!(!debug.contains("GpuVertex"));
}

#[test]
fn wireframe_and_redraw_are_demand_driven_and_idempotent() {
    let mut scene = SceneController::new();
    assert!(scene.needs_redraw());
    assert!(scene.take_redraw_request());
    assert!(!scene.take_redraw_request());

    assert!(scene.set_wireframe(true));
    assert!(scene.wireframe());
    assert!(scene.take_redraw_request());
    assert_eq!(
        scene.drain_events(usize::MAX).into_events(),
        vec![SceneEvent::WireframeChanged(true)]
    );

    assert!(!scene.set_wireframe(true));
    assert!(!scene.needs_redraw());
    assert!(scene.drain_events(usize::MAX).events().is_empty());

    scene.request_redraw();
    assert!(scene.take_redraw_request());
    assert!(scene.set_wireframe(false));
    assert!(!scene.wireframe());
}

#[test]
fn replacement_plans_apply_once_and_stale_or_invalid_plans_preserve_exact_state() {
    let mut scene = SceneController::new();
    let first = scene
        .insert_prepared_mesh(tiny_mesh("old-first"))
        .expect("insert old first");
    let second = scene
        .insert_prepared_mesh(tiny_mesh("old-second"))
        .expect("insert old second");
    assert!(scene.select_mesh(Some(second), false));
    assert!(scene.orbit_by(13.0, -8.0));
    assert!(scene.pan_by(4.0, 3.0));
    assert!(scene.zoom_by(-0.1));
    assert!(scene.set_wireframe(true));
    scene.drain_events(usize::MAX);
    let exact_old_state = snapshot(&scene);

    let invalid_token = scene.begin_replacement().expect("replacement token");
    let invalid_camera = CameraState {
        version: CAMERA_STATE_VERSION,
        distance: 0.0,
        ..scene.camera_state()
    };
    assert!(matches!(
        scene.plan_replacement(
            invalid_token,
            [tiny_mesh("invalid-camera-new")],
            ReplacementCameraPolicy::Explicit(invalid_camera),
        ),
        Err(SceneError::InvalidCameraState)
    ));
    assert_eq!(snapshot(&scene), exact_old_state);
    assert!(scene.drain_events(usize::MAX).events().is_empty());

    let stale_plan = scene
        .plan_replacement(
            invalid_token,
            [tiny_mesh("stale-new")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("valid stale candidate");
    assert_eq!(
        stale_plan.planned_ids().collect::<Vec<_>>(),
        vec![MeshId(3)]
    );
    let current_token = scene.begin_replacement().expect("newer token");
    assert!(current_token > invalid_token);
    assert_eq!(
        scene.commit_replacement(stale_plan),
        ReplacementOutcome::Stale
    );
    assert_eq!(snapshot(&scene), exact_old_state);
    assert!(scene.drain_events(usize::MAX).events().is_empty());

    let applied = scene
        .plan_replacement(
            current_token,
            [tiny_mesh("new-first"), tiny_mesh("new-second")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("current plan");
    assert_eq!(
        applied.planned_ids().collect::<Vec<_>>(),
        vec![MeshId(4), MeshId(5)]
    );
    assert_eq!(
        scene.commit_replacement(applied),
        ReplacementOutcome::Applied
    );
    assert_eq!(
        scene.meshes().map(|mesh| mesh.id()).collect::<Vec<_>>(),
        vec![MeshId(4), MeshId(5)]
    );
    assert_eq!(scene.selected_mesh(), None);
    assert!(scene.wireframe(), "scene display mode survives replacement");
    assert!(scene.mesh(first).is_none());
}

#[test]
fn replacement_tokens_are_scoped_to_one_controller_generation() {
    let mut first = SceneController::new();
    let mut rebuilt = SceneController::new();
    let first_token = first.begin_replacement().expect("first token");
    let rebuilt_token = rebuilt.begin_replacement().expect("rebuilt token");
    assert_eq!(first_token.get(), 1);
    assert_eq!(rebuilt_token.get(), 1);
    assert_ne!(first_token, rebuilt_token);

    let foreign_plan = first
        .plan_replacement(
            rebuilt_token,
            [tiny_mesh("late-old-device-result")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("foreign token may be planned but cannot commit");
    assert_eq!(
        first.commit_replacement(foreign_plan),
        ReplacementOutcome::Stale
    );

    let current_plan = first
        .plan_replacement(
            first_token,
            [tiny_mesh("current-device-result")],
            ReplacementCameraPolicy::Fit,
        )
        .expect("controller-local token remains current");
    assert_eq!(
        first.commit_replacement(current_plan),
        ReplacementOutcome::Applied
    );
}

#[test]
fn preserve_exact_keeps_camera_gestures_made_while_replacement_is_in_flight() {
    let mut scene = SceneController::new();
    scene
        .insert_prepared_mesh(square_mesh("old", 2.0, 0.0))
        .expect("insert old mesh");
    let token = scene.begin_replacement().expect("replacement token");

    assert!(scene.orbit_by(21.0, -9.0));
    let plan = scene
        .plan_replacement(
            token,
            [square_mesh("generated-off-thread", 5.0, 2.0)],
            ReplacementCameraPolicy::PreserveExact,
        )
        .expect("preserve-exact plan");
    assert!(scene.pan_by(7.0, -3.0));
    assert!(scene.zoom_by(-0.25));
    let camera_after_gestures = scene.camera_state();

    assert_eq!(scene.commit_replacement(plan), ReplacementOutcome::Applied);
    assert_eq!(scene.camera_state(), camera_after_gestures);
}

#[test]
fn fitted_replacement_reprojects_to_a_resize_between_plan_and_commit() {
    let mut scene = SceneController::new();
    scene
        .set_viewport_metrics(640.0, 480.0, 1.0)
        .expect("initial viewport");
    let token = scene.begin_replacement().expect("replacement token");
    let plan = scene
        .plan_replacement(
            token,
            [square_mesh("fitted-after-resize", 4.0, 0.0)],
            ReplacementCameraPolicy::Fit,
        )
        .expect("fitted plan");

    scene
        .set_viewport_metrics(1_000.0, 100.0, 1.0)
        .expect("wide viewport");
    assert_eq!(scene.commit_replacement(plan), ReplacementOutcome::Applied);
    assert!(
        scene.raycast([500.0, 50.0], PointOrigin::TopLeft).is_some(),
        "render and picking cameras must share the current wide aspect"
    );
}

#[test]
fn explicit_replacement_reprojects_to_a_resize_between_plan_and_commit() {
    let mut scene = SceneController::new();
    scene
        .set_viewport_metrics(640.0, 480.0, 1.0)
        .expect("initial viewport");
    scene.set_standard_view(StandardView::Top);
    let explicit = scene.camera_state();
    let token = scene.begin_replacement().expect("replacement token");
    let plan = scene
        .plan_replacement(
            token,
            [square_mesh("explicit-after-resize", 4.0, 0.0)],
            ReplacementCameraPolicy::Explicit(explicit),
        )
        .expect("explicit plan");

    scene
        .set_viewport_metrics(1_000.0, 100.0, 1.0)
        .expect("wide viewport");
    assert_eq!(scene.commit_replacement(plan), ReplacementOutcome::Applied);
    assert!(
        scene.raycast([500.0, 50.0], PointOrigin::TopLeft).is_some(),
        "explicit pose must retain current projection metadata"
    );
}

#[test]
fn replacement_mesh_count_limit_fails_before_mutating_live_scene() {
    let mut scene = SceneController::new();
    let id = scene
        .insert_prepared_mesh(tiny_mesh("live"))
        .expect("insert live mesh");
    assert!(scene.select_mesh(Some(id), false));
    let before = snapshot(&scene);
    let token = scene.begin_replacement().expect("replacement token");
    let candidates = (0..=MAX_SCENE_MESHES)
        .map(|index| tiny_mesh(format!("candidate-{index}")))
        .collect::<Vec<_>>();

    assert!(matches!(
        scene.plan_replacement(token, candidates, ReplacementCameraPolicy::Fit),
        Err(SceneError::TooManyMeshes { actual, maximum })
            if actual == MAX_SCENE_MESHES + 1 && maximum == MAX_SCENE_MESHES
    ));
    assert_eq!(snapshot(&scene), before);
}

#[test]
fn committed_complex_cad_fixtures_exercise_two_part_scene_contract() {
    const BASE: &[u8] = include_bytes!("../../../../web/assets/pi5-case-base.stl");
    const LID: &[u8] = include_bytes!("../../../../web/assets/pi5-case-lid.stl");

    let base = prepare_stl("pi5-case-base.stl", BASE).expect("admit committed base fixture");
    let lid = prepare_stl("pi5-case-lid.stl", LID).expect("admit committed lid fixture");
    assert!(base.triangle_count() > 0);
    assert!(lid.triangle_count() > 0);

    let mut scene = SceneController::new();
    let base_id = scene.insert_prepared_mesh(base).expect("insert base");
    let lid_id = scene.insert_prepared_mesh(lid).expect("insert lid");
    assert_eq!(scene.mesh_count(), 2);
    assert_ne!(base_id, lid_id);
    assert_ne!(
        scene.mesh(base_id).expect("base metadata").base_color(),
        scene.mesh(lid_id).expect("lid metadata").base_color()
    );

    let (minimum, maximum) = scene.visible_bounds().expect("two-part visible bounds");
    assert!(minimum.into_iter().all(f32::is_finite));
    assert!(maximum.into_iter().all(f32::is_finite));
    assert!(
        minimum
            .into_iter()
            .zip(maximum)
            .any(|(low, high)| high > low)
    );
    scene.fit_all();
    assert!(scene.camera_state().distance.is_finite());

    assert!(scene.select_mesh(Some(lid_id), false));
    assert_eq!(scene.selected_mesh(), Some(lid_id));
    assert!(scene.set_mesh_visible(base_id, false));
    assert!(!scene.mesh(base_id).expect("base metadata").visible());
    assert!(scene.mesh(lid_id).expect("lid metadata").visible());
    assert!(scene.set_wireframe(true));
    assert!(scene.wireframe());

    let projection = scene.text_projection();
    assert!(projection.contains("pi5-case-base.stl"));
    assert!(projection.contains("pi5-case-lid.stl"));
    // This fixture proves renderer/controller behavior only, not manufacturing readiness.
}
