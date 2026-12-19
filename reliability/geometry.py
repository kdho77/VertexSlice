"""Deterministic orthotic shells for the native engine.

Part coordinates are millimetres. A belt plane is ``y + z = plane_z(index)``.
The unmirrored shell is a right foot. A left foot mirrors X about 296 and
flips winding, the same transform as the heel-lift regression.

The loft stays inside the envelope that slices cleanly under the production
toolpath flags: arch 16–22 mm, heel lift 0 or 2 mm, medial wedge 0 or 1 mm,
optional midfoot corridor, optional wall or plantar engraving, optional
hardness pad. Those bounds are what the curated corpus and the stress
generator sample. They are not a change to the slicer.
"""

from __future__ import annotations

import hashlib
from typing import Any

import numpy as np

LAYER0 = 4
CENTER_X = 144.0
MIRROR_X = 296.0

MATERIALS = (
    "apex_core",
    "apex_comfort",
    "apex_forge",
    "apex_bounce",
    "apex_light",
)
DENSITIES = (14, 20, 26, 32, 38)


def _part_point(mx: float, my: float, plane: float) -> tuple[float, float, float]:
    from constants import SQRT2

    return (float(mx), float(plane - my / SQRT2), float(my / SQRT2))


def _section(
    y0: float,
    y1: float,
    arch: float,
    x0: float,
    x1: float,
    wedge: float,
    notch: bool,
) -> list[tuple[float, float]]:
    """Six-vertex section. Vertex count stays fixed so adjacent stations quad."""
    if notch:
        bite = y1 * 0.62
        return [
            (x0, y0),
            (x1, y0),
            (x1, bite),
            (x1 - 8.0, bite),
            (x0 + 36.0, y1 * 0.72 + arch),
            (x0, y1 * 0.42),
        ]
    return [
        (x0, y0),
        (x1, y0),
        (x1, y1 + wedge),
        (x1 - 3.0, y1 + arch + wedge),
        (x0 + 40.0, y1 * 0.7),
        (x0, y1 * 0.4),
    ]


def loft_triangles(
    *,
    layers: int,
    width_mm: float,
    arch_mm: float,
    heel_lift_mm: float = 0.0,
    wedge_mm: float = 0.0,
    narrow: bool = False,
    engrave: str = "none",
    layer0: int = LAYER0,
    center_x: float = CENTER_X,
) -> np.ndarray:
    """Watertight ruled shell. ``layers`` is the number of stations."""
    from reliability.native import prepare

    prepare()
    from constants import plane_z

    if layers < 8:
        raise ValueError(f"layers must be at least 8, got {layers}")
    if engrave not in ("none", "wall", "plantar"):
        raise ValueError(f"unknown engrave {engrave}")
    x0 = float(center_x) - float(width_mm) / 2.0
    x1 = float(center_x) + float(width_mm) / 2.0
    rows: list[tuple[float, list[tuple[float, float]]]] = []
    last = layers - 1
    for k in range(layers):
        index = layer0 + k
        t = k / last
        y0 = float(heel_lift_mm) if t >= 0.84 else 0.0
        y1 = 3.0 + 18.0 * t
        if y0 > y1 - 1.6:
            y0 = 0.0
        if engrave == "plantar" and 0.22 <= t <= 0.30:
            y0 = max(y0, 0.8)
        arch = float(arch_mm) if 0.40 <= t <= 0.62 else 0.0
        xx0, xx1 = x0, x1
        if narrow and 0.48 <= t <= 0.56:
            mid = (x0 + x1) / 2.0
            xx0, xx1 = mid - 14.0, mid + 14.0
        notch = engrave == "wall" and 0.22 <= t <= 0.30
        rows.append((plane_z(index) + 0.20, _section(y0, y1, arch, xx0, xx1, float(wedge_mm), notch)))
    tris: list[tuple[tuple[float, float, float], ...]] = []
    for (c0, p0), (c1, p1) in zip(rows, rows[1:]):
        count = len(p0)
        for i in range(count):
            a = _part_point(*p0[i], c0)
            b = _part_point(*p0[(i + 1) % count], c0)
            c = _part_point(*p1[(i + 1) % count], c1)
            d = _part_point(*p1[i], c1)
            tris.append((a, b, c))
            tris.append((a, c, d))
    for plane, ring, flip in (
        (rows[0][0], rows[0][1], True),
        (rows[-1][0], rows[-1][1], False),
    ):
        cx = sum(point[0] for point in ring) / len(ring)
        cy = sum(point[1] for point in ring) / len(ring)
        center = _part_point(cx, cy, plane)
        for i in range(len(ring)):
            a = _part_point(*ring[i], plane)
            b = _part_point(*ring[(i + 1) % len(ring)], plane)
            tris.append((center, b, a) if flip else (center, a, b))
    return np.asarray(tris, dtype=np.float64)


def mirror_foot(triangles: np.ndarray) -> np.ndarray:
    """Right-foot shell to a left foot. X about 296, winding flipped."""
    out = np.array(triangles, dtype=np.float64, copy=True)
    out[:, :, 0] = MIRROR_X - out[:, :, 0]
    return out[:, [0, 2, 1], :]


def pad_triangles(spec: dict[str, Any]) -> np.ndarray | None:
    """Heel or forefoot hardness pad, inset from the shell walls."""
    pad = spec.get("pad") or "none"
    if pad == "none":
        return None
    layers = int(spec["belt_layers"])
    count = max(24, int(round(layers * 0.18)))
    if pad == "heel":
        start = LAYER0 + int(layers * 0.68)
    elif pad == "forefoot":
        start = LAYER0 + int(layers * 0.12)
    else:
        raise ValueError(f"unknown pad {pad}")
    width = max(20.0, float(spec["width_mm"]) - 16.0)
    return loft_triangles(
        layers=count,
        width_mm=width,
        arch_mm=0.0,
        heel_lift_mm=0.0,
        wedge_mm=0.0,
        narrow=False,
        engrave="none",
        layer0=start,
    )


def shell_and_regions(spec: dict[str, Any]) -> tuple[np.ndarray, list[dict[str, Any]] | None]:
    """Triangles plus a native hardness region, if this design has a pad."""
    tris = loft_triangles(
        layers=int(spec["belt_layers"]),
        width_mm=float(spec["width_mm"]),
        arch_mm=float(spec["arch_mm"]),
        heel_lift_mm=float(spec["heel_lift_mm"]),
        wedge_mm=float(spec["wedge_mm"]),
        narrow=bool(spec.get("narrow")),
        engrave=str(spec.get("engrave") or "none"),
    )
    if spec.get("foot") == "L":
        tris = mirror_foot(tris)
    pad = pad_triangles(spec)
    if pad is None:
        return tris, None
    if spec.get("foot") == "L":
        pad = mirror_foot(pad)
    percent = int(spec["pad_density_percent"])
    return tris, [{"percent": percent, "pattern": "gyroid", "triangles": pad}]


def geometry_sha256(triangles: np.ndarray, regions: list[dict[str, Any]] | None = None) -> str:
    """SHA-256 of the shell and any hardness pad. Same input, same digest."""
    digest = hashlib.sha256()
    digest.update(np.ascontiguousarray(triangles, dtype=np.float64).tobytes())
    for region in regions or []:
        digest.update(b"\0")
        digest.update(str(int(region["percent"])).encode("ascii"))
        digest.update(b"\0")
        digest.update(np.ascontiguousarray(region["triangles"], dtype=np.float64).tobytes())
    return digest.hexdigest()
