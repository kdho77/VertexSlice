"""Rounded-rectangle extrusion. The wide-bead formula is not used below h."""

import math

from constants import FILAMENT_AREA, FLOW_ABS_MAX, FLOW_RAMP_MAX, H


class NarrowBead(ValueError):
    """w < h. The wide-bead area formula does not apply and is not invented."""


class FlowCeiling(ValueError):
    """Commanded volumetric flow is above a ceiling."""


def bead_area(width: float, h: float = H) -> float:
    if width < h - 1e-9:
        raise NarrowBead(
            f"width {width:.5f} mm is below layer height {h:.3f} mm; "
            "wide-bead area is not applied"
        )
    return h * (width - h) + math.pi * h * h / 4.0


def extrusion_length(width: float, path_length: float, h: float = H) -> float:
    """Filament length for a path whose in-plane length is `path_length`."""
    if path_length <= 0:
        return 0.0
    return path_length * bead_area(width, h) / FILAMENT_AREA


def volumetric_flow(width: float, speed_mm_s: float, h: float = H) -> float:
    return bead_area(width, h) * speed_mm_s


def check_flow(width: float, speed_mm_s: float, *, ramp: bool) -> float:
    """Return Q. Raise if the move is above the absolute ceiling, or the ramp ceiling."""
    q = volumetric_flow(width, speed_mm_s)
    if q > FLOW_ABS_MAX + 1e-6:
        raise FlowCeiling(
            f"Q={q:.3f} mm^3/s exceeds the absolute ceiling {FLOW_ABS_MAX:.2f} "
            f"(w={width:.5f} mm at {speed_mm_s:.1f} mm/s)"
        )
    if ramp and q > FLOW_RAMP_MAX + 1e-6:
        raise FlowCeiling(
            f"Q={q:.3f} mm^3/s exceeds the ramp ceiling {FLOW_RAMP_MAX:.2f} "
            f"(w={width:.5f} mm at {speed_mm_s:.1f} mm/s)"
        )
    return q
