use std::f32::consts::{FRAC_PI_2, FRAC_PI_4};

use glam::{Mat4, Vec2, Vec3, Vec4};

use crate::StandardView;
use crate::mesh::Bounds;

const VERTICAL_FIELD_OF_VIEW: f32 = 45.0_f32.to_radians();
const MIN_PITCH: f32 = -89.0_f32.to_radians();
const MAX_PITCH: f32 = 89.0_f32.to_radians();
const FIT_MARGIN: f32 = 1.15;
const MIN_RADIUS: f32 = 1.0e-4;
const MIN_ZOOM_MULTIPLIER: f32 = 0.02;
const MAX_ZOOM_MULTIPLIER: f32 = 100.0;
const MAX_INTERACTION_DELTA_POINTS: f32 = 10_000.0;
const MAX_LOGARITHMIC_ZOOM_DELTA: f32 = 20.0;
const TOP_STATE_EPSILON_RADIANS: f32 = 1.0e-5;

/// Version carried by [`CameraState`] across the native bridge.
pub const CAMERA_STATE_VERSION: u32 = 1;

/// Persistable public camera pose for the native viewport.
///
/// Projection-derived values such as aspect ratio, fit radius, and clipping
/// planes remain viewport-owned. Restoring a state validates every component,
/// normalizes yaw, clamps pitch away from singularities, and clamps distance
/// against the currently loaded scene.
#[derive(Clone, Copy, Debug, PartialEq)]
#[repr(C)]
pub struct CameraState {
    pub version: u32,
    pub yaw_radians: f32,
    pub pitch_radians: f32,
    pub target_x: f32,
    pub target_y: f32,
    pub target_z: f32,
    pub distance: f32,
}

impl CameraState {
    fn is_valid(self) -> bool {
        self.version == CAMERA_STATE_VERSION
            && self.yaw_radians.is_finite()
            && self.pitch_radians.is_finite()
            && self.target_x.is_finite()
            && self.target_y.is_finite()
            && self.target_z.is_finite()
            && self.distance.is_finite()
            && self.distance > 0.0
    }
}

#[derive(Clone, Copy, Debug)]
pub(crate) struct Camera {
    target: Vec3,
    distance: f32,
    fit_distance: f32,
    radius: f32,
    yaw: f32,
    pitch: f32,
    top_view: bool,
    aspect_ratio: f32,
    viewport_size: Vec2,
}

impl Default for Camera {
    fn default() -> Self {
        let mut camera = Self {
            target: Vec3::ZERO,
            distance: 5.0,
            fit_distance: 5.0,
            radius: 1.0,
            yaw: -FRAC_PI_4,
            pitch: 35.264_39_f32.to_radians(),
            top_view: false,
            aspect_ratio: 1.0,
            viewport_size: Vec2::splat(1.0),
        };
        camera.set_standard_view(StandardView::Isometric);
        camera
    }
}

impl Camera {
    pub(crate) fn set_viewport_size(&mut self, width: f32, height: f32) -> bool {
        if !width.is_finite() || !height.is_finite() {
            return false;
        }
        let mut candidate = *self;
        let zoom_ratio = if self.fit_distance > 0.0 {
            self.distance / self.fit_distance
        } else {
            1.0
        };
        let width = width.max(1.0);
        let height = height.max(1.0);
        candidate.viewport_size = Vec2::new(width, height);
        candidate.aspect_ratio = (width / height).clamp(1.0e-4, 1.0e4);
        candidate.fit_distance = fit_distance(candidate.radius, candidate.aspect_ratio);
        let (minimum, maximum) = candidate.distance_limits();
        candidate.distance = (candidate.fit_distance * zoom_ratio).clamp(minimum, maximum);
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        true
    }

    /// Fits transactionally, retaining the prior finite pose when the bounds exceed f32 camera
    /// representability.
    pub(crate) fn fit(&mut self, bounds: Option<Bounds>) -> bool {
        let mut candidate = *self;
        let Some(bounds) = bounds else {
            candidate.target = Vec3::ZERO;
            candidate.radius = 1.0;
            candidate.fit_distance = 5.0;
            candidate.distance = candidate.fit_distance;
            if !candidate.has_renderable_pose() {
                return false;
            }
            *self = candidate;
            return true;
        };
        candidate.target = bounds.center();
        let Ok(radius) = bounds.radius_from(candidate.target) else {
            return false;
        };
        candidate.radius = radius.max(MIN_RADIUS);
        candidate.fit_distance = fit_distance(candidate.radius, candidate.aspect_ratio);
        candidate.distance = candidate.fit_distance;
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        true
    }

    pub(crate) fn set_standard_view(&mut self, view: StandardView) -> bool {
        let mut candidate = *self;
        candidate.top_view = false;
        match view {
            StandardView::Isometric => {
                candidate.yaw = -FRAC_PI_4;
                candidate.pitch = (1.0 / 3.0_f32.sqrt()).asin();
            }
            StandardView::Front => {
                candidate.yaw = -FRAC_PI_2;
                candidate.pitch = 0.0;
            }
            StandardView::Top => {
                candidate.yaw = FRAC_PI_2;
                candidate.pitch = MAX_PITCH;
                candidate.top_view = true;
            }
            StandardView::Right => {
                candidate.yaw = 0.0;
                candidate.pitch = 0.0;
            }
        }
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        true
    }

    pub(crate) fn orbit(&mut self, delta: Vec2) -> bool {
        let Some(delta) = bounded_interaction_delta(delta) else {
            return false;
        };
        let before = self.state();
        let mut candidate = *self;
        if candidate.top_view {
            candidate.pitch = MAX_PITCH;
        }
        candidate.yaw = (candidate.yaw - delta.x * 0.008).rem_euclid(std::f32::consts::TAU);
        candidate.pitch = (candidate.pitch + delta.y * 0.008).clamp(MIN_PITCH, MAX_PITCH);
        candidate.top_view = is_canonical_top(candidate.yaw, candidate.pitch);
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        self.state() != before
    }

    pub(crate) fn pan(&mut self, delta: Vec2) -> bool {
        let Some(delta) = bounded_interaction_delta(delta) else {
            return false;
        };
        let before = self.state();
        let (_, right, up) = self.axes();
        let world_per_pixel = 2.0 * self.distance * (VERTICAL_FIELD_OF_VIEW * 0.5).tan()
            / self.viewport_size.y.max(1.0);
        let target = self.target + (-right * delta.x - up * delta.y) * world_per_pixel;
        if !target.is_finite() {
            return false;
        }
        let mut candidate = *self;
        candidate.target = target;
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        self.state() != before
    }

    pub(crate) fn zoom(&mut self, logarithmic_delta: f32) -> bool {
        if !logarithmic_delta.is_finite() {
            return false;
        }
        let before = self.state();
        let multiplier = logarithmic_delta
            .clamp(-MAX_LOGARITHMIC_ZOOM_DELTA, MAX_LOGARITHMIC_ZOOM_DELTA)
            .exp();
        let mut candidate = *self;
        let (minimum, maximum) = candidate.distance_limits();
        candidate.distance = (candidate.distance * multiplier).clamp(minimum, maximum);
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        self.state() != before
    }

    pub(crate) fn focus(&mut self, center: Vec3, radius: f32) -> bool {
        if !center.is_finite() || !radius.is_finite() || radius < 0.0 {
            return false;
        }
        let mut candidate = *self;
        candidate.target = center;
        candidate.radius = radius.max(MIN_RADIUS);
        candidate.fit_distance = fit_distance(candidate.radius, candidate.aspect_ratio);
        candidate.distance = candidate.fit_distance;
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        true
    }

    pub(crate) fn view_projection(self) -> Mat4 {
        self.projection_matrix() * self.view_matrix()
    }

    pub(crate) fn view_matrix(self) -> Mat4 {
        let (eye_direction, _, up) = self.axes();
        Mat4::look_at_rh(self.target + eye_direction * self.distance, self.target, up)
    }

    pub(crate) fn projection_matrix(self) -> Mat4 {
        let near = (self.distance - self.radius * 2.5)
            .max(self.radius * 0.001)
            .max(1.0e-5);
        let far = (self.distance + self.radius * 4.0)
            .max(near + self.radius * 2.0)
            .max(near + 1.0);
        Mat4::perspective_rh(VERTICAL_FIELD_OF_VIEW, self.aspect_ratio, near, far)
    }

    pub(crate) fn eye_position(self) -> Vec3 {
        self.target + self.axes().0 * self.distance
    }

    pub(crate) fn state(self) -> CameraState {
        CameraState {
            version: CAMERA_STATE_VERSION,
            yaw_radians: self.yaw,
            pitch_radians: self.pitch,
            target_x: self.target.x,
            target_y: self.target.y,
            target_z: self.target.z,
            distance: self.distance,
        }
    }

    pub(crate) fn set_state(&mut self, state: CameraState) -> bool {
        if !state.is_valid() {
            return false;
        }
        let mut candidate = *self;
        candidate.yaw = state.yaw_radians.rem_euclid(std::f32::consts::TAU);
        candidate.pitch = state.pitch_radians.clamp(MIN_PITCH, MAX_PITCH);
        candidate.target = Vec3::new(state.target_x, state.target_y, state.target_z);
        let (minimum, maximum) = candidate.distance_limits();
        candidate.distance = state.distance.clamp(minimum, maximum);
        candidate.top_view = is_canonical_top(candidate.yaw, candidate.pitch);
        if !candidate.has_renderable_pose() {
            return false;
        }
        *self = candidate;
        true
    }

    pub(crate) fn ray_from_view_point(self, point: Vec2) -> Option<(Vec3, Vec3)> {
        if self.viewport_size.x <= 0.0 || self.viewport_size.y <= 0.0 {
            return None;
        }
        let ndc = Vec2::new(
            point.x.mul_add(2.0 / self.viewport_size.x, -1.0),
            point.y.mul_add(2.0 / self.viewport_size.y, -1.0),
        );
        let inverse = self.view_projection().inverse();
        if !inverse.is_finite() {
            return None;
        }
        let near = unproject(inverse, Vec3::new(ndc.x, ndc.y, 0.0))?;
        let far = unproject(inverse, Vec3::new(ndc.x, ndc.y, 1.0))?;
        let direction = (far - near).try_normalize()?;
        Some((near, direction))
    }

    #[cfg(test)]
    fn target(self) -> Vec3 {
        self.target
    }

    #[cfg(test)]
    fn distance(self) -> f32 {
        self.distance
    }

    fn axes(self) -> (Vec3, Vec3, Vec3) {
        if self.top_view {
            return (Vec3::Z, Vec3::X, Vec3::Y);
        }
        let cosine = self.pitch.cos();
        let eye_direction = Vec3::new(
            cosine * self.yaw.cos(),
            cosine * self.yaw.sin(),
            self.pitch.sin(),
        )
        .normalize();
        let forward = -eye_direction;
        let right = forward.cross(Vec3::Z).normalize();
        let up = right.cross(forward).normalize();
        (eye_direction, right, up)
    }

    fn distance_limits(self) -> (f32, f32) {
        let minimum = (self.fit_distance * MIN_ZOOM_MULTIPLIER)
            .max(self.radius * 1.05)
            .max(MIN_RADIUS);
        let maximum = (self.fit_distance * MAX_ZOOM_MULTIPLIER).max(minimum);
        (minimum, maximum)
    }

    fn has_renderable_pose(self) -> bool {
        if !self.target.is_finite()
            || !self.distance.is_finite()
            || self.distance <= 0.0
            || !self.fit_distance.is_finite()
            || self.fit_distance <= 0.0
            || !self.radius.is_finite()
            || self.radius <= 0.0
            || !self.yaw.is_finite()
            || !self.pitch.is_finite()
            || !self.aspect_ratio.is_finite()
            || self.aspect_ratio <= 0.0
            || !self.viewport_size.is_finite()
            || self.viewport_size.x <= 0.0
            || self.viewport_size.y <= 0.0
        {
            return false;
        }
        let (eye_direction, right, up) = self.axes();
        if !eye_direction.is_finite() || !right.is_finite() || !up.is_finite() {
            return false;
        }
        let eye = self.target + eye_direction * self.distance;
        let eye_offset = eye - self.target;
        let eye_distance_squared = eye_offset.length_squared();
        if !eye.is_finite()
            || !eye_offset.is_finite()
            || !eye_distance_squared.is_finite()
            || eye_distance_squared <= 0.0
        {
            return false;
        }
        let view = self.view_matrix();
        let projection = self.projection_matrix();
        let view_projection = projection * view;
        view.is_finite()
            && projection.is_finite()
            && view_projection.is_finite()
            && view_projection.inverse().is_finite()
    }
}

fn angular_distance(first: f32, second: f32) -> f32 {
    let delta = (first - second).rem_euclid(std::f32::consts::TAU);
    delta.min(std::f32::consts::TAU - delta)
}

fn is_canonical_top(yaw: f32, pitch: f32) -> bool {
    pitch == MAX_PITCH && angular_distance(yaw, FRAC_PI_2) <= TOP_STATE_EPSILON_RADIANS
}

fn bounded_interaction_delta(delta: Vec2) -> Option<Vec2> {
    delta.is_finite().then(|| {
        delta.clamp(
            Vec2::splat(-MAX_INTERACTION_DELTA_POINTS),
            Vec2::splat(MAX_INTERACTION_DELTA_POINTS),
        )
    })
}

fn fit_distance(radius: f32, aspect_ratio: f32) -> f32 {
    let horizontal_fov = 2.0
        * ((VERTICAL_FIELD_OF_VIEW * 0.5).tan() * aspect_ratio)
            .atan()
            .max(1.0e-4);
    (radius / (VERTICAL_FIELD_OF_VIEW.min(horizontal_fov) * 0.5).sin()) * FIT_MARGIN
}

fn unproject(inverse_view_projection: Mat4, point: Vec3) -> Option<Vec3> {
    let homogeneous = inverse_view_projection * Vec4::new(point.x, point.y, point.z, 1.0);
    // Homogeneous `w` scales inversely with the scene extent. A fixed epsilon incorrectly rejects
    // valid far-plane points for large, otherwise representable CAD models; the finite quotient
    // check below is the scale-independent guard.
    (homogeneous.w.is_finite() && homogeneous.w != 0.0)
        .then(|| homogeneous.truncate() / homogeneous.w)
        .filter(|value| value.is_finite())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn camera_for(view: StandardView) -> Camera {
        let mut camera = Camera::default();
        camera.set_viewport_size(800.0, 600.0);
        camera.fit(Some(Bounds {
            min: Vec3::splat(-1.0),
            max: Vec3::splat(1.0),
        }));
        camera.set_standard_view(view);
        camera
    }

    fn assert_screen_axes(view: StandardView, right_world: Vec3, up_world: Vec3) {
        let camera = camera_for(view);
        let matrix = camera.view_matrix();
        let center = matrix.transform_point3(camera.target());
        let right = matrix.transform_point3(camera.target() + right_world);
        let up = matrix.transform_point3(camera.target() + up_world);
        assert!(right.x > center.x, "{view:?} right axis");
        assert!(up.y > center.y, "{view:?} up axis");
        assert!(camera.view_projection().is_finite());
    }

    #[test]
    fn standard_views_have_explicit_z_up_axes() {
        assert_screen_axes(StandardView::Front, Vec3::X, Vec3::Z);
        assert_screen_axes(StandardView::Top, Vec3::X, Vec3::Y);
        assert_screen_axes(StandardView::Right, Vec3::Y, Vec3::Z);

        let isometric = camera_for(StandardView::Isometric);
        let direction = (isometric.eye_position() - isometric.target()).normalize();
        assert!(direction.abs_diff_eq(Vec3::new(1.0, -1.0, 1.0).normalize(), 1.0e-6));
    }

    #[test]
    fn fit_is_stable_and_zoom_is_clamped() {
        let mut camera = Camera::default();
        camera.set_viewport_size(1600.0, 900.0);
        camera.fit(Some(Bounds {
            min: Vec3::new(-10.0, -5.0, -2.0),
            max: Vec3::new(10.0, 5.0, 2.0),
        }));
        let fitted = camera.distance();
        camera.zoom(-1000.0);
        assert!(camera.distance() >= camera.radius * 1.05);
        assert!(camera.distance() < fitted);
        camera.zoom(1000.0);
        assert!((camera.distance() - fitted * MAX_ZOOM_MULTIPLIER).abs() < 1.0e-2);
    }

    #[test]
    fn extreme_fit_is_transactional_and_tiny_fit_keeps_matrices_finite() {
        let mut camera = camera_for(StandardView::Isometric);
        let before = camera;
        assert!(!camera.fit(Some(Bounds {
            min: Vec3::splat(-1.0e38),
            max: Vec3::splat(1.0e38),
        })));
        assert_eq!(camera.state(), before.state());
        assert!(camera.view_matrix().is_finite());
        assert!(camera.projection_matrix().is_finite());
        assert!(camera.view_projection().is_finite());

        assert!(camera.fit(Some(Bounds {
            min: Vec3::ZERO,
            max: Vec3::splat(1.0e-20),
        })));
        let (ray_origin, ray_direction) = camera
            .ray_from_view_point(Vec2::new(400.0, 300.0))
            .expect("tiny fitted bounds retain an invertible center ray");
        assert!(ray_origin.is_finite());
        assert!(ray_direction.is_finite());
        for view in [
            StandardView::Isometric,
            StandardView::Front,
            StandardView::Top,
            StandardView::Right,
        ] {
            assert!(camera.set_standard_view(view));
            assert!(camera.eye_position().is_finite());
            assert!(camera.view_matrix().is_finite());
            assert!(camera.projection_matrix().is_finite());
            assert!(camera.view_projection().is_finite());
        }
    }

    #[test]
    fn orbit_pitch_and_pick_ray_avoid_singularities() {
        let mut camera = camera_for(StandardView::Top);
        camera.orbit(Vec2::new(20.0, 1.0e8));
        assert!(camera.view_projection().is_finite());
        let (_, direction) = camera
            .ray_from_view_point(Vec2::new(400.0, 300.0))
            .expect("center ray should exist");
        let expected = (camera.target() - camera.eye_position()).normalize();
        assert!(direction.abs_diff_eq(expected, 1.0e-4));
    }

    #[test]
    fn resize_preserves_zoom_and_pan_follows_pointer() {
        let mut camera = camera_for(StandardView::Front);
        let landscape_distance = camera.distance();
        camera.set_viewport_size(600.0, 1200.0);
        assert!(camera.distance() > landscape_distance);

        let original_target = camera.target();
        camera.pan(Vec2::new(10.0, 10.0));
        assert!(camera.target().x < original_target.x);
        assert!(camera.target().z < original_target.z);
    }

    #[test]
    fn public_camera_state_validates_normalizes_and_clamps() {
        let mut camera = camera_for(StandardView::Front);
        let original = camera.state();
        assert!(!camera.set_state(CameraState {
            version: CAMERA_STATE_VERSION,
            yaw_radians: f32::NAN,
            ..original
        }));
        assert_eq!(camera.state(), original);

        assert!(camera.set_state(CameraState {
            version: CAMERA_STATE_VERSION,
            yaw_radians: -10.0,
            pitch_radians: 10.0,
            target_x: 3.0,
            target_y: -2.0,
            target_z: 1.0,
            distance: f32::MAX,
        }));
        let restored = camera.state();
        assert!((0.0..std::f32::consts::TAU).contains(&restored.yaw_radians));
        assert_eq!(restored.pitch_radians, MAX_PITCH);
        assert_eq!(restored.target_x, 3.0);
        assert!(restored.distance.is_finite());
        assert!(restored.distance < f32::MAX);
    }

    #[test]
    fn camera_state_rejects_degenerate_extreme_target_atomically() {
        let mut camera = camera_for(StandardView::Isometric);
        let original = camera;
        let state = camera.state();
        assert!(!camera.set_state(CameraState {
            target_x: f32::MAX,
            target_y: f32::MAX,
            target_z: f32::MAX,
            distance: 1.0,
            ..state
        }));
        assert_eq!(camera.state(), original.state());
        assert_eq!(camera.top_view, original.top_view);
        assert!(camera.view_projection().is_finite());
    }

    #[test]
    fn top_camera_state_round_trip_preserves_exact_semantic_axes() {
        let top = camera_for(StandardView::Top);
        let top_state = top.state();
        let top_matrix = top.view_matrix();

        let mut restored = camera_for(StandardView::Front);
        assert!(restored.set_state(top_state));
        assert!(restored.top_view);
        let (eye, right, up) = restored.axes();
        assert_eq!(eye, Vec3::Z);
        assert_eq!(right, Vec3::X);
        assert_eq!(up, Vec3::Y);
        assert!(restored.view_matrix().abs_diff_eq(top_matrix, 1.0e-6));
        assert_eq!(restored.state(), top_state);
        assert!(!restored.orbit(Vec2::ZERO));
        assert!(restored.top_view);
    }

    #[test]
    fn interaction_deltas_reject_nonfinite_and_bound_extremes() {
        let mut camera = camera_for(StandardView::Isometric);
        let original = camera.state();
        assert!(!camera.orbit(Vec2::new(f32::NAN, 1.0)));
        assert!(!camera.pan(Vec2::new(1.0, f32::INFINITY)));
        assert!(!camera.zoom(f32::NEG_INFINITY));
        assert_eq!(camera.state(), original);

        assert!(camera.orbit(Vec2::splat(f32::MAX)));
        assert!(camera.state().yaw_radians.is_finite());
        assert!(camera.pan(Vec2::splat(-f32::MAX)));
        assert!(camera.state().target_x.is_finite());
        assert!(camera.zoom(f32::MAX));
        assert!(camera.state().distance.is_finite());
    }
}
