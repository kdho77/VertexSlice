"""Infill line width as its own setting.

Spacing and extruded volume both follow the width. Raising flow, with the
width left alone, is a different change and does not go through this hook.

ApexLight's baseline passes ``None`` and the process dict is returned
unchanged. The factory varioShore reference below is recorded for a later
measurement. It is not applied.
"""
from __future__ import annotations

import math

# Factory reference for a later PodoPrinter foaming-TPU pass.
# outer:inner:infill filament length per path mm is about 1.2:1:2.
# Inferred bead widths 1.2 / 1.0 / 2.0 mm are unverified.
FACTORY_REFERENCE_E_PER_MM = {
    "outer": 0.14108,
    "inner": 0.11757,
    "infill": 0.23513,
}
FACTORY_REFERENCE_INFERRED_WIDTH_MM = {
    "outer": 1.2,
    "inner": 1.0,
    "infill": 2.0,
}
FACTORY_REFERENCE_STATUS = "unverified"
FACTORY_REFERENCE_APPLIED = False

# Orca process key. Set only when a caller asks for a non-baseline width.
SPARSE_INFILL_LINE_WIDTH_KEY = "sparse_infill_line_width"


def filament_area_mm2(diameter_mm: float) -> float:
    if diameter_mm <= 0:
        raise ValueError("filament diameter must be positive")
    return math.pi * (diameter_mm / 2.0) ** 2


def e_per_mm(
    width_mm: float,
    layer_height_mm: float,
    flow_ratio: float,
    filament_diameter_mm: float,
) -> float:
    """Filament length per millimetre of path. Volume is width × height × flow."""
    if width_mm <= 0 or layer_height_mm <= 0:
        raise ValueError("line width and layer height must be positive")
    return flow_ratio * width_mm * layer_height_mm / filament_area_mm2(filament_diameter_mm)


def infill_spacing_mm(width_mm: float) -> float:
    """Center-to-center spacing tracks the bead width."""
    if width_mm <= 0:
        raise ValueError("infill line width must be positive")
    return width_mm


def apply_infill_line_width(process: dict, width_mm: float | None) -> dict:
    """Return process overrides.

    ``None`` leaves the dict unchanged (ApexLight baseline). A width sets
    ``sparse_infill_line_width`` and does not change any flow ratio.
    """
    out = dict(process)
    if width_mm is None:
        return out
    spacing = infill_spacing_mm(width_mm)
    out[SPARSE_INFILL_LINE_WIDTH_KEY] = _mm(spacing)
    return out


def _mm(value: float) -> str:
    text = f"{value:.5f}".rstrip("0").rstrip(".")
    return text if text else "0"
