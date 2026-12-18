use std::collections::BTreeMap;

use egui::{Color32, CornerRadius, FontFamily, FontId, Stroke, TextStyle, Vec2};

pub const BASE_LIGHT: Color32 = Color32::from_rgb(0xF7, 0xF5, 0xF2);
pub const BASE_DARK: Color32 = Color32::from_rgb(0x14, 0x12, 0x0F);
pub const ACCENT: Color32 = Color32::from_rgb(0xB5, 0x65, 0x1D);
pub const MID_DARK: Color32 = Color32::from_rgb(0x3B, 0x35, 0x30);
pub const MID_WARM: Color32 = Color32::from_rgb(0x8A, 0x81, 0x75);
pub const SUBTLE_LIGHT: Color32 = Color32::from_rgb(0xFF, 0xF4, 0xE8);
pub const HOVER_LIGHT: Color32 = Color32::from_rgb(0xFF, 0xE9, 0xD6);

pub const SPACING_XS: f32 = 4.0;
pub const SPACING_S: f32 = 8.0;
pub const SPACING_M: f32 = 12.0;
pub const SPACING_L: f32 = 16.0;
pub const RADIUS_S: u8 = 6;
pub const RADIUS_M: u8 = 10;
pub const CONTROL_HEIGHT: f32 = 30.0;
pub const MOTION_STANDARD: f32 = 0.20;

#[derive(Clone, Copy)]
pub struct Tokens {
    pub base: Color32,
    pub ink: Color32,
    pub surface: Color32,
    pub surface_raised: Color32,
    pub secondary: Color32,
    pub muted: Color32,
    pub border: Color32,
    pub subtle_accent: Color32,
    pub hover_accent: Color32,
    pub viewport: Color32,
    pub viewport_grid: Color32,
    pub success: Color32,
    pub warning: Color32,
    pub failure: Color32,
    pub accent_text: Color32,
    pub accent_foreground: Color32,
}

pub fn tokens(dark: bool) -> Tokens {
    if dark {
        Tokens {
            base: BASE_DARK,
            ink: BASE_LIGHT,
            surface: Color32::from_rgb(0x1D, 0x1A, 0x17),
            surface_raised: Color32::from_rgb(0x25, 0x21, 0x1D),
            secondary: Color32::from_rgb(0xD8, 0xD1, 0xC9),
            muted: Color32::from_rgb(0xAF, 0xA6, 0x9B),
            border: Color32::from_rgb(0x51, 0x4A, 0x43),
            subtle_accent: Color32::from_rgb(0x2A, 0x21, 0x1A),
            hover_accent: Color32::from_rgb(0x3A, 0x29, 0x1C),
            viewport: Color32::from_rgb(0x17, 0x15, 0x12),
            viewport_grid: Color32::from_rgb(0x5A, 0x52, 0x4B),
            success: Color32::from_rgb(0x7F, 0xC5, 0x8D),
            warning: Color32::from_rgb(0xE1, 0xA6, 0x5F),
            failure: Color32::from_rgb(0xE8, 0x8A, 0x7D),
            accent_text: Color32::from_rgb(0xC8, 0x75, 0x2C),
            accent_foreground: Color32::from_rgb(0x0D, 0x0C, 0x0A),
        }
    } else {
        Tokens {
            base: BASE_LIGHT,
            ink: BASE_DARK,
            surface: Color32::from_rgb(0xFF, 0xFD, 0xFC),
            surface_raised: Color32::WHITE,
            secondary: MID_DARK,
            muted: MID_WARM,
            border: Color32::from_rgb(0xD8, 0xD1, 0xC8),
            subtle_accent: SUBTLE_LIGHT,
            hover_accent: HOVER_LIGHT,
            viewport: Color32::from_rgb(0xEC, 0xE7, 0xE1),
            viewport_grid: Color32::from_rgb(0xA7, 0x9D, 0x91),
            success: Color32::from_rgb(0x35, 0x63, 0x41),
            warning: Color32::from_rgb(0x8A, 0x55, 0x1D),
            failure: Color32::from_rgb(0x9B, 0x3F, 0x32),
            accent_text: Color32::from_rgb(0x95, 0x50, 0x0F),
            accent_foreground: Color32::from_rgb(0x0D, 0x0C, 0x0A),
        }
    }
}

pub fn apply(context: &egui::Context, dark: bool) {
    let palette = tokens(dark);
    let mut visuals = if dark {
        egui::Visuals::dark()
    } else {
        egui::Visuals::light()
    };
    visuals.override_text_color = Some(palette.ink);
    visuals.weak_text_color = Some(palette.muted);
    visuals.panel_fill = palette.base;
    visuals.window_fill = palette.surface_raised;
    visuals.faint_bg_color = palette.surface;
    visuals.extreme_bg_color = palette.surface;
    visuals.text_edit_bg_color = Some(palette.surface_raised);
    visuals.code_bg_color = palette.subtle_accent;
    visuals.hyperlink_color = palette.accent_text;
    visuals.selection.bg_fill = ACCENT;
    visuals.selection.stroke = Stroke::new(1.0, palette.accent_foreground);
    visuals.window_corner_radius = CornerRadius::same(RADIUS_M);
    visuals.menu_corner_radius = CornerRadius::same(RADIUS_M);
    visuals.window_stroke = Stroke::new(1.0, palette.border);
    visuals.warn_fg_color = palette.warning;
    visuals.error_fg_color = palette.failure;
    visuals.widgets.noninteractive.bg_fill = palette.surface;
    visuals.widgets.noninteractive.bg_stroke = Stroke::new(1.0, palette.border);
    visuals.widgets.noninteractive.fg_stroke = Stroke::new(1.0, palette.ink);
    visuals.widgets.inactive.bg_fill = palette.surface_raised;
    visuals.widgets.inactive.weak_bg_fill = palette.surface_raised;
    visuals.widgets.inactive.bg_stroke = Stroke::new(1.0, palette.border);
    visuals.widgets.inactive.fg_stroke = Stroke::new(1.0, palette.ink);
    visuals.widgets.hovered.bg_fill = palette.hover_accent;
    visuals.widgets.hovered.weak_bg_fill = palette.hover_accent;
    visuals.widgets.hovered.bg_stroke = Stroke::new(1.0, ACCENT);
    visuals.widgets.hovered.fg_stroke = Stroke::new(1.0, palette.ink);
    visuals.widgets.active.bg_fill = ACCENT;
    visuals.widgets.active.weak_bg_fill = ACCENT;
    visuals.widgets.active.bg_stroke = Stroke::new(1.0, ACCENT);
    visuals.widgets.active.fg_stroke = Stroke::new(1.0, palette.accent_foreground);
    visuals.widgets.open = visuals.widgets.hovered;
    for widget in [
        &mut visuals.widgets.noninteractive,
        &mut visuals.widgets.inactive,
        &mut visuals.widgets.hovered,
        &mut visuals.widgets.active,
        &mut visuals.widgets.open,
    ] {
        widget.corner_radius = CornerRadius::same(RADIUS_S);
    }

    let text_styles: BTreeMap<_, _> = [
        (
            TextStyle::Heading,
            FontId::new(20.0, FontFamily::Proportional),
        ),
        (TextStyle::Body, FontId::new(14.0, FontFamily::Proportional)),
        (
            TextStyle::Button,
            FontId::new(14.0, FontFamily::Proportional),
        ),
        (
            TextStyle::Small,
            FontId::new(12.0, FontFamily::Proportional),
        ),
        (
            TextStyle::Monospace,
            FontId::new(12.5, FontFamily::Monospace),
        ),
    ]
    .into();
    context.all_styles_mut(move |style| {
        style.visuals = visuals.clone();
        style.text_styles = text_styles.clone();
        style.spacing.item_spacing = Vec2::new(SPACING_S, SPACING_S);
        style.spacing.button_padding = Vec2::new(SPACING_M, SPACING_XS);
        style.spacing.interact_size.y = CONTROL_HEIGHT;
        style.spacing.window_margin = egui::Margin::same(SPACING_L as i8);
        style.spacing.menu_margin = egui::Margin::same(SPACING_M as i8);
        style.animation_time = MOTION_STANDARD;
        style.wrap_mode = Some(egui::TextWrapMode::Wrap);
    });
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct TurnTelemetry {
    pub input_tokens: Option<u64>,
    pub output_tokens: Option<u64>,
    pub additional_cost_usd: f64,
    pub completed_steps: Option<u32>,
    pub total_steps: Option<u32>,
    pub elapsed_seconds: Option<u64>,
}

impl TurnTelemetry {
    pub const INPUT_USD_PER_MILLION: f64 = 1.2;
    pub const OUTPUT_USD_PER_MILLION: f64 = 4.1;

    pub fn cost_usd(self) -> Option<f64> {
        Some(
            self.input_tokens? as f64 / 1_000_000.0 * Self::INPUT_USD_PER_MILLION
                + self.output_tokens? as f64 / 1_000_000.0 * Self::OUTPUT_USD_PER_MILLION
                + self.additional_cost_usd,
        )
    }

    pub fn progress(self) -> Option<f32> {
        let total = self.total_steps?;
        (total > 0)
            .then(|| (self.completed_steps.unwrap_or(0) as f32 / total as f32).clamp(0.0, 1.0))
    }

    pub fn fixture_finished() -> Self {
        Self {
            input_tokens: Some(139_000),
            output_tokens: Some(50_000),
            additional_cost_usd: 0.0,
            completed_steps: Some(4),
            total_steps: Some(4),
            elapsed_seconds: Some(96),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn glm_5_2_fixture_cost_uses_declared_input_and_output_rates() {
        let cost = TurnTelemetry::fixture_finished().cost_usd();
        assert_eq!(cost.map(|value| (value * 100.0).round() as u64), Some(37));
    }
}
