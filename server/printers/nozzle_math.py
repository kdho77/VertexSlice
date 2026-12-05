"""Extrusion math for the confirmed 1.2 mm nozzle and 1.75 mm filament.

ApexCore and ApexLight were validated on a 1.0 mm nozzle. Line width scales
with the nozzle ratio. Flow ratios, layer height, and the ApexLight infill
width stay on the validated material. Foaming parameters are not applied to
ApexCore.

    width_mm = validated_width_mm * (1.2 / 1.0)
    e_per_mm = validated_e_per_mm * (width_mm / validated_width_mm)

which is the same volume formula at the new width:

    e_per_mm = flow * feature_flow * width_mm * layer_height_mm / filament_area
"""
from __future__ import annotations

import math

APEX_NOZZLE_MM = 1.0
PODO_NOZZLE_MM = 1.2
FILAMENT_DIAMETER_MM = 1.75
BELT_ANGLE_DEG = 45.0

# Validated E/mm at the 1.0 mm line width. ApexCore is the Cura 95A target.
# ApexLight is the foaming target. The two are not interchangeable.
APEXCORE_LAYER_HEIGHT_MM = 0.42
APEXCORE_OUTER_E_PER_MM = 0.1859
APEXCORE_INFILL_E_PER_MM = 0.1796
APEXCORE_OUTER_MM_S = 35.0
APEXCORE_NOZZLE_C = 225.0
APEXCORE_BELT_C = 0.0

APEXLIGHT_LAYER_HEIGHT_MM = 0.46
APEXLIGHT_OUTER_E_PER_MM = 0.1919
APEXLIGHT_INNER_E_PER_MM = 0.1787
APEXLIGHT_INFILL_E_PER_MM = 0.2054
APEXLIGHT_FLOW_RATIO = 0.72
APEXLIGHT_OUTER_MM_S = 26.0
APEXLIGHT_NOZZLE_C = 260.0
APEXLIGHT_BELT_C = 0.0

# Factory varioShore infill guess. Not applied.
FACTORY_INFILL_WIDTH_MM = 2.0
FACTORY_INFILL_APPLIED = False


def filament_area_mm2(diameter_mm: float = FILAMENT_DIAMETER_MM) -> float:
    return math.pi * (diameter_mm / 2.0) ** 2


def nozzle_scale(nozzle_mm: float = PODO_NOZZLE_MM) -> float:
    if nozzle_mm <= 0:
        raise ValueError("nozzle diameter must be positive")
    return nozzle_mm / APEX_NOZZLE_MM


def scaled_line_width_mm(validated_width_mm: float, nozzle_mm: float = PODO_NOZZLE_MM) -> float:
    """Wall width for this nozzle. Layer height is not an input."""
    if validated_width_mm <= 0:
        raise ValueError("line width must be positive")
    return validated_width_mm * nozzle_scale(nozzle_mm)


def scaled_e_per_mm(validated_e_per_mm: float, validated_width_mm: float = APEX_NOZZLE_MM) -> float:
    """Filament per millimetre of path. Flow stays inside the validated E/mm."""
    if validated_e_per_mm <= 0:
        raise ValueError("validated E/mm must be positive")
    width = scaled_line_width_mm(validated_width_mm)
    return validated_e_per_mm * (width / validated_width_mm)


def volumetric_e_per_mm(
    flow_ratio: float,
    feature_flow_ratio: float,
    width_mm: float,
    layer_height_mm: float,
    filament_diameter_mm: float = FILAMENT_DIAMETER_MM,
) -> float:
    return (
        flow_ratio
        * feature_flow_ratio
        * width_mm
        * layer_height_mm
        / filament_area_mm2(filament_diameter_mm)
    )


def belt_step_mm(layer_height_mm: float, angle_deg: float = BELT_ANGLE_DEG) -> float:
    """Belt advance for one vertical layer. At 45 deg this is height / sin(45)."""
    s = math.sin(math.radians(angle_deg))
    if s <= 0 or layer_height_mm <= 0:
        raise ValueError("layer height and belt angle must produce a positive step")
    return layer_height_mm / s


def gantry_y_mm(model_z_mm: float, angle_deg: float = BELT_ANGLE_DEG) -> float:
    """Machine Y for a model-thickness coordinate. Y_mach = Z_model / sin(angle)."""
    s = math.sin(math.radians(angle_deg))
    return model_z_mm / s
