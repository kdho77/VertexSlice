#!/usr/bin/env python3
"""Kendon-authored Apex V2 insole infill densities (95A baseline, default gyroid pattern)."""
from __future__ import annotations

KENDON_DEFAULT_SPARSE_INFILL_PATTERN = "gyroid"

KENDON_INFILL_DENSITY_PRESETS: dict[str, int] = {
    "Extra Soft": 14,
    "Soft": 20,
    "Medium": 26,
    "Hard": 32,
    "Extra Hard": 38,
}

PROCESS_FILES: dict[str, str] = {
    "Extra Soft": "0.42mm TPU Insole Extra Soft @Vertex Apex V2.json",
    "Soft": "0.42mm TPU Insole @Vertex Apex V2.json",
    "Medium": "0.42mm TPU Insole Medium @Vertex Apex V2.json",
    "Hard": "0.42mm TPU Insole Hard @Vertex Apex V2.json",
    "Extra Hard": "0.42mm TPU Insole Extra Hard @Vertex Apex V2.json",
}

# Soft is 20%. Extra Soft is 14%. 16 is not a native preset; it is at or
# below Soft, so the same rule includes it. 22 is not a preset and sits
# above Soft, on the line toward Medium (26), so it stays two walls.
SOFT_OR_SOFTER_MAX_PERCENT = KENDON_INFILL_DENSITY_PRESETS["Soft"]

# ApexLight is not in this set. Any other id stays two walls at every hardness.
ONE_WALL_MATERIALS = frozenset({"apex_core", "apex_comfort", "apex_forge", "apex_bounce"})
# ApexForge plus two walls. Thin sections still drop loops they cannot fit.
VYLON_WALL_LOOPS = 4


def shell_wall_loops(material: str | None, density_percent: int) -> int:
    """1 outer wall for Extra Soft and Soft on the ApexCore family, else 2.

    The shell hardness is the base infill percent. A regional pad does not
    change the count. Medium, Hard, and Extra Hard stay at 2. ApexLight stays
    at 2 at every hardness. ApexVylon is ApexForge with two extra walls.
    """
    key = "" if material is None else str(material).strip().lower()
    percent = int(density_percent)
    if key == "apex_vylon":
        return VYLON_WALL_LOOPS
    if key in ONE_WALL_MATERIALS and percent <= SOFT_OR_SOFTER_MAX_PERCENT:
        return 1
    return 2
