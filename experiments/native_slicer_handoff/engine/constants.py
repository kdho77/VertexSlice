"""Locked manufacturing numbers for the Phase 1 ramp slicer.

The belt map is applied once: machine X = part x + X_OFFSET, Y = sqrt(2) * z,
Z = y + z. Distances on a layer are the in-plane metric sqrt(dX^2 + dY^2).
"""

import math

H = 0.46
SQRT2 = math.sqrt(2)
LAYER_STEP = SQRT2 * H  # 0.650538... mm of machine Z per physical layer
NOZZLE_DIAMETER = 1.0
NOZZLE_RADIUS = 0.5
FILAMENT_DIAMETER = 1.75
FILAMENT_AREA = math.pi * (FILAMENT_DIAMETER / 2.0) ** 2
OVERLAP = 0.230
OVERLAP_TOL = 0.02
BELT_Y = 0.09
X_OFFSET = 140.0
RAMP_X_MIN = -18.0
RAMP_X_MAX = 18.0
FLOW_RAMP_MAX = 27.50
FLOW_ABS_MAX = 35.0
GYROID_PERIOD = 4.2
GYROID_K = 2.0 * math.pi / GYROID_PERIOD
GYROID_SWITCH_T = 3.02
SPARSE_WALL_W = 1.00
GYROID_W_EARLY = 0.70
GYROID_W_FROM_LAYER = 36
GYROID_W_LATE = 1.00
PLAIN_LOOP_W_MAX = 1.30
GAP_W_MAX = 1.10
RETRACT_MM = 0.50
RETRACT_SPEED = 30.0  # mm/s
TEMP_C = 225
PRESSURE_ADVANCE = 0.05

# mm/s. Belt-facing outer wall, other walls, infill, travel, belt advance, toe halves.
SPEED_BELT = 20.0
SPEED_WALL = 35.0
SPEED_INFILL = 60.0
SPEED_TRAVEL = 200.0
SPEED_ADVANCE = 10.0
SPEED_TOE = 10.0


def feed(mm_s: float) -> int:
    return int(round(mm_s * 60.0))


def q3(value: float) -> float:
    """G-code millimetre, three decimals, matching the text that is emitted."""
    return float(f"{value:.3f}")


def q5(value: float) -> float:
    return float(f"{value:.5f}")


def plane_z(index: int) -> float:
    """Machine Z of layer `index` (1-based), rounded to three decimals."""
    return round(index * LAYER_STEP, 3)
