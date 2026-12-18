import math
from typing import Literal

from cad_ir.model import Cutout

# Dictionary holding connector details: (width, height, corner_radius)
CONNECTORS = {
    "usb_c": (9.6, 3.8, 1.2),
    "usb_a": (13.5, 6.0, 0.8),
    "micro_usb": (8.5, 3.5, 0.8),
    "hdmi": (15.5, 6.0, 0.8),
    "rj45": (16.5, 13.5, 0.8),
    "barrel_5_5": (6.2, 6.2, 3.1),
    "sd_card": (12.5, 2.5, 0.8),
}

def list_connectors() -> list[str]:
    """Return the list of available connector names."""
    return list(CONNECTORS.keys())


def cutout_for_connector(
    name: str,
    wall: Literal["+x", "-x", "+y", "-y"],
    center_u_mm: float,
    center_z_mm: float,
    feature_id: str,
    clearance_mm: float = 0.6,
) -> Cutout:
    """Create a Cutout for a standard connector with per-side clearance."""
    if name not in CONNECTORS:
        raise ValueError(f"Unknown connector name: {name}")
    if not isinstance(clearance_mm, (int, float)) or not math.isfinite(clearance_mm):
        raise ValueError("connector clearance must be a finite number")
    if clearance_mm < 0:
        raise ValueError("connector clearance must be non-negative")

    w, h, _nominal_radius = CONNECTORS[name]
    opening_w = w + 2 * clearance_mm
    opening_h = h + 2 * clearance_mm

    return Cutout(
        id=feature_id,
        wall=wall,
        center_u_mm=center_u_mm,
        center_z_mm=center_z_mm,
        width_mm=opening_w,
        height_mm=opening_h,
        # The nominal connector radius remains available in CONNECTORS for
        # envelope provenance, but current codegen emits a measured rectangle.
        corner_radius_mm=0.0,
        required_width_mm=opening_w,
        required_height_mm=opening_h,
    )


def usb_c_cutout(center_mm, wall_normal, clearance_mm=0.3) -> dict:
    """
    Returns a dict describing a rectangular cutout for a USB-C plug.
    Nominal size follows the canonical connector library: 9.6mm x 3.8mm.
    """
    width_mm = CONNECTORS["usb_c"][0] + 2 * clearance_mm
    height_mm = CONNECTORS["usb_c"][1] + 2 * clearance_mm
    return {
        'kind': 'cutout',
        'center': center_mm,
        'width_mm': width_mm,
        'height_mm': height_mm,
        'normal': wall_normal
    }


def plug_clearance_ok(cutout, plug_w=9.6, plug_h=3.8) -> bool:
    """
    Verifies that the cutout admits the plug envelope.
    """
    return cutout.get('width_mm', 0.0) >= plug_w and cutout.get('height_mm', 0.0) >= plug_h
