"""Slice a part-frame mesh on the belt planes y + z = c.

The machine map is applied once, after the intersection:
X = x + 140, Y = sqrt(2) * z, and the plane constant c is machine Z.
"""

from dataclasses import dataclass

import numpy as np

from constants import SQRT2, X_OFFSET, plane_z


@dataclass
class Section:
    index: int
    c: float
    part_loops: list  # closed loops of (x, y, z) part coordinates
    machine_loops: list  # closed loops of (X, Y)
    z_min: float
    z_max: float
    y_min: float
    y_max: float
    x_min: float
    x_max: float

    @property
    def thickness(self) -> float:
        return self.z_max - self.z_min

    @property
    def station(self) -> float:
        """Along-belt position of the high end of the section (file convention)."""
        return self.c - self.z_max

    @property
    def face_span(self) -> float:
        """Machine-Y span of the outer faces. For the ramp this is T * sqrt(2)."""
        return self.machine_ymax - self.machine_ymin

    machine_xmin: float = 0.0
    machine_xmax: float = 0.0
    machine_ymin: float = 0.0
    machine_ymax: float = 0.0
    rectangular: bool = False


def _segment_on_plane(p0, p1, f0, f1, eps=1e-9):
    if abs(f0) <= eps and abs(f1) <= eps:
        return None  # edge lies in the plane; the neighbouring hits cover the loop
    if abs(f0) <= eps:
        return p0.copy()
    if abs(f1) <= eps:
        return p1.copy()
    if f0 * f1 > 0:
        return None
    t = f0 / (f0 - f1)
    return p0 + t * (p1 - p0)


def intersect_plane(triangles: np.ndarray, c: float, eps: float = 1e-8) -> list:
    """Return unordered part-space segments (p, q) where the mesh crosses y+z = c."""
    segments = []
    for tri in triangles:
        f = tri[:, 1] + tri[:, 2] - c
        hits = []
        for e in range(3):
            hit = _segment_on_plane(tri[e], tri[(e + 1) % 3], f[e], f[(e + 1) % 3], eps)
            if hit is not None:
                if not any(np.linalg.norm(hit - h) < 1e-7 for h in hits):
                    hits.append(hit)
        if len(hits) == 2:
            segments.append((hits[0], hits[1]))
    return segments


def _key(p, tol=1e-6):
    return tuple(int(round(float(v) / tol)) for v in p)


def stitch_loops(segments, tol=1e-6) -> list:
    """Stitch segments into closed loops. Each loop is a list of points, unclosed (no repeat)."""
    if not segments:
        return []
    unused = set(range(len(segments)))
    endpoints = {}
    for i, (a, b) in enumerate(segments):
        endpoints.setdefault(_key(a, tol), []).append(i)
        endpoints.setdefault(_key(b, tol), []).append(i)

    def other(i, key):
        a, b = segments[i]
        if _key(a, tol) == key:
            return b, _key(b, tol)
        return a, _key(a, tol)

    loops = []
    while unused:
        start = min(unused)
        a, b = segments[start]
        loop = [a, b]
        unused.remove(start)
        start_key = _key(a, tol)
        prev_key = _key(a, tol)
        cur_key = _key(b, tol)
        guard = 0
        while cur_key != start_key and guard < len(segments) + 2:
            guard += 1
            cands = [i for i in endpoints.get(cur_key, []) if i in unused]
            if not cands:
                break
            nxt = cands[0]
            unused.remove(nxt)
            p, nxt_key = other(nxt, cur_key)
            loop.append(p)
            prev_key, cur_key = cur_key, nxt_key
        if cur_key == start_key and len(loop) >= 4:
            loop = loop[:-1]  # drop the repeated start
            loops.append(loop)
        elif len(loop) >= 3 and cur_key == start_key:
            loops.append(loop[:-1])
    if unused:
        raise ValueError(f"unstitched intersection segments: {len(unused)}")
    return loops


def _machine_point(p):
    x, _y, z = p
    return (float(x) + X_OFFSET, float(SQRT2 * z))


def _poly_area(xy) -> float:
    area = 0.0
    for i, (x1, y1) in enumerate(xy):
        x2, y2 = xy[(i + 1) % len(xy)]
        area += x1 * y2 - x2 * y1
    return abs(area) * 0.5


def _is_rectangle(xy, tol=1e-4) -> bool:
    """Axis-aligned rectangle, including mid-edge vertices from the mesh cut."""
    xs = [p[0] for p in xy]
    ys = [p[1] for p in xy]
    xmin, xmax = min(xs), max(xs)
    ymin, ymax = min(ys), max(ys)
    if xmax - xmin < tol or ymax - ymin < tol:
        return False
    for x, y in xy:
        on = (
            abs(x - xmin) <= tol
            or abs(x - xmax) <= tol
            or abs(y - ymin) <= tol
            or abs(y - ymax) <= tol
        )
        if not on:
            return False
    bbox = (xmax - xmin) * (ymax - ymin)
    return abs(_poly_area(xy) - bbox) <= 1e-3 * max(bbox, 1.0)


def section_from_loops(index: int, c: float, loops) -> Section:
    if len(loops) != 1:
        raise ValueError(
            f"layer {index} has {len(loops)} intersection loops; "
            "Phase 1 rejects multiple islands and holes"
        )
    part = loops[0]
    xy = [_machine_point(p) for p in part]
    xs = [p[0] for p in part]
    ys = [p[1] for p in part]
    zs = [p[2] for p in part]
    mxs = [p[0] for p in xy]
    mys = [p[1] for p in xy]
    sec = Section(
        index=index,
        c=c,
        part_loops=[part],
        machine_loops=[xy],
        z_min=min(zs),
        z_max=max(zs),
        y_min=min(ys),
        y_max=max(ys),
        x_min=min(xs),
        x_max=max(xs),
    )
    sec.machine_xmin = min(mxs)
    sec.machine_xmax = max(mxs)
    sec.machine_ymin = min(mys)
    sec.machine_ymax = max(mys)
    sec.rectangular = _is_rectangle(xy)
    return sec


def slice_mesh(triangles: np.ndarray, max_layers: int = 400) -> list:
    """Layers whose plane y+z = round(i * sqrt(2) * 0.46, 3) hits the mesh."""
    yz = triangles[:, :, 1] + triangles[:, :, 2]
    zmax = float(yz.max())
    sections = []
    for i in range(1, max_layers + 1):
        c = plane_z(i)
        if c > zmax + 1e-4:
            break
        segments = intersect_plane(triangles, c)
        if not segments:
            if sections:
                break
            continue
        loops = stitch_loops(segments)
        sections.append(section_from_loops(i, c, loops))
    if not sections:
        raise ValueError("mesh does not intersect any belt layer plane")
    return sections


def part_point(machine_x: float, machine_y: float, machine_z: float):
    """Inverse of the single belt map. x, y_along, z_height."""
    z = machine_y / SQRT2
    y = machine_z - z
    x = machine_x - X_OFFSET
    return x, y, z
