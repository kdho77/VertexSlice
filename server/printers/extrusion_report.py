"""Measure a sliced PodoPrinter file. Does not change the file."""
from __future__ import annotations

import math
import re

_WORD = re.compile(r"([XYZEF])([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")
_TEMP = re.compile(r"^(M104|M109|M140|M190)\b.*\bS([+-]?\d+(?:\.\d+)?)")
FILAMENT_DIAMETER_MM = 1.75
APEXCORE_DENSITY_G_PER_CC = 1.21
_FORBIDDEN = (
    "M562",
    "M567",
    "SET_VELOCITY_LIMIT",
    "SET_PRESSURE_ADVANCE",
    "SET_GCODE_OFFSET",
    "PRINT_START",
    "PRINT_END",
    "BED_MESH_CLEAR",
)


def _words(line: str) -> dict[str, str]:
    return dict(_WORD.findall(line.split(";", 1)[0]))


def report_gcode(text: str, *, density_g_per_cc: float = APEXCORE_DENSITY_G_PER_CC) -> dict:
    """Length-weighted E/mm, feature totals, bounds, heaters, and fans.

    Relative extrusion (M83). Positive-E XY moves count as extrusion. A
    retract or a travel does not. Grams are filament mass at 1.75 mm, not the
    expanded volume of a foaming material.
    """
    x = y = None
    role = ""
    bounds = {axis: [None, None] for axis in "xyz"}
    features: dict[str, dict[str, float]] = {}
    layers = 0
    filament_mm = 0.0
    temps: dict[str, list[float]] = {}
    fans: list[str] = []
    forbidden: list[str] = []
    g32 = 0
    g28 = 0
    objects: list[str] = []

    def bump(axis: str, value: float) -> None:
        lo, hi = bounds[axis]
        bounds[axis][0] = value if lo is None else min(lo, value)
        bounds[axis][1] = value if hi is None else max(hi, value)

    for raw in text.splitlines():
        if raw.startswith("; printing object "):
            name = raw.split()[3]
            if name not in objects:
                objects.append(name)
        if raw.startswith(";LAYER_CHANGE"):
            layers += 1
        if raw.startswith(";TYPE:"):
            role = raw.split(":", 1)[1].strip() or "unknown"
        body = raw.split(";", 1)[0].strip()
        for word in _FORBIDDEN:
            if word in body:
                forbidden.append(word)
        if body.startswith("G28"):
            g28 += 1
        if body.startswith("G32"):
            g32 += 1
        temp = _TEMP.match(body)
        if temp:
            temps.setdefault(temp.group(1), []).append(float(temp.group(2)))
        if body.startswith("M106"):
            fans.append(body)
        if not body.startswith(("G0", "G1", "G2", "G3")):
            continue
        words = _words(raw)
        start_x, start_y = x, y
        if "X" in words:
            x = float(words["X"])
            bump("x", x)
        if "Y" in words:
            y = float(words["Y"])
            bump("y", y)
        if "Z" in words:
            z = float(words["Z"])
            bump("z", z)
        if "E" not in words or start_x is None or start_y is None or x is None or y is None:
            continue
        extrude = float(words["E"])
        if extrude <= 0 or ("X" not in words and "Y" not in words):
            continue
        length = math.hypot(x - start_x, y - start_y)
        if length <= 1e-9:
            continue
        bucket = features.setdefault(role or "unknown", {"e_mm": 0.0, "path_mm": 0.0, "moves": 0.0})
        bucket["e_mm"] += extrude
        bucket["path_mm"] += length
        bucket["moves"] += 1
        filament_mm += extrude

    area = math.pi * (FILAMENT_DIAMETER_MM / 2.0) ** 2
    grams = filament_mm * area * density_g_per_cc / 1000.0
    feature_out = {}
    for name, bucket in sorted(features.items()):
        feature_out[name] = {
            "e_mm": round(bucket["e_mm"], 2),
            "path_mm": round(bucket["path_mm"], 2),
            "e_per_mm": round(bucket["e_mm"] / bucket["path_mm"], 5) if bucket["path_mm"] else None,
            "moves": int(bucket["moves"]),
        }
    x_lo, x_hi = bounds["x"]
    return {
        "layers": layers,
        "objects": objects,
        "filament_mm": round(filament_mm, 2),
        "grams": round(grams, 2),
        "density_g_per_cc": density_g_per_cc,
        "features": feature_out,
        "x_min": x_lo,
        "x_max": x_hi,
        "x_center": None if x_lo is None or x_hi is None else round((x_lo + x_hi) / 2.0, 3),
        "y_min": bounds["y"][0],
        "y_max": bounds["y"][1],
        "z_min": bounds["z"][0],
        "z_max": bounds["z"][1],
        "temps": {key: sorted(set(values)) for key, values in temps.items()},
        "fans": sorted(set(fans)),
        "g32": g32,
        "g28": g28,
        "forbidden": sorted(set(forbidden)),
    }
