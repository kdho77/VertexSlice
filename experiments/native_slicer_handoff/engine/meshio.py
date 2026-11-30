"""Minimal STL read/write. Coordinates are part millimetres, not machine axes."""

import struct
from pathlib import Path

import numpy as np


def write_binary_stl(path: Path, triangles: np.ndarray, header: str) -> None:
    """triangles: (n, 3, 3) float array of vertices. Header is a fixed ASCII note."""
    tris = np.asarray(triangles, dtype=np.float64)
    if tris.ndim != 3 or tris.shape[1:] != (3, 3):
        raise ValueError(f"triangles must be (n, 3, 3), got {tris.shape}")
    raw = header.encode("ascii", errors="strict")[:80]
    raw = raw + b"\0" * (80 - len(raw))
    buf = bytearray(raw)
    buf += struct.pack("<I", tris.shape[0])
    for tri in tris:
        a, b, c = tri
        n = np.cross(b - a, c - a)
        norm = np.linalg.norm(n)
        if norm > 0:
            n = n / norm
        else:
            n = np.zeros(3)
        buf += struct.pack("<3f", *n.astype(np.float32))
        for v in tri:
            buf += struct.pack("<3f", *v.astype(np.float32))
        buf += struct.pack("<H", 0)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(buf))


def read_stl(path: Path) -> np.ndarray:
    """Return (n, 3, 3) vertices. Binary and ASCII STL are both accepted."""
    data = Path(path).read_bytes()
    if data[:5].lower() == b"solid" and b"\n" in data[:200] and b"facet" in data[:2000].lower():
        return _read_ascii(data.decode("utf-8", errors="replace"))
    if len(data) < 84:
        raise ValueError(f"{path} is too small to be an STL")
    (n,) = struct.unpack_from("<I", data, 80)
    expect = 84 + n * 50
    if n > 0 and abs(len(data) - expect) > 0 and len(data) != expect:
        # Some writers append bytes. Accept an exact triangle count if it fits.
        if len(data) < expect:
            raise ValueError(f"{path} binary STL is truncated ({len(data)} < {expect})")
    tris = np.empty((n, 3, 3), dtype=np.float64)
    off = 84
    for i in range(n):
        nums = struct.unpack_from("<12fH", data, off)
        tris[i, 0] = nums[3:6]
        tris[i, 1] = nums[6:9]
        tris[i, 2] = nums[9:12]
        off += 50
    return tris


def _read_ascii(text: str) -> np.ndarray:
    verts = []
    cur = []
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 4 and parts[0].lower() == "vertex":
            cur.append([float(parts[1]), float(parts[2]), float(parts[3])])
            if len(cur) == 3:
                verts.append(cur)
                cur = []
    if not verts:
        raise ValueError("ASCII STL contains no triangles")
    return np.asarray(verts, dtype=np.float64)


def ramp_solid_triangles() -> np.ndarray:
    """Analytic ramp in part coordinates.

    x in [-18, 18]. For 0 <= y <= 85, 0 <= z <= 1.5 + 0.1*y.
    For 85 < y <= 95, 0 <= z <= 95 - y. The toe face is the segment
    (y=0, z=0) to (y=0, z=1.5). A 45 degree cut closes the back.
    """
    profile = np.array(
        [
            [0.0, 0.0],
            [95.0, 0.0],
            [85.0, 10.0],
            [0.0, 1.5],
        ],
        dtype=np.float64,
    )
    x0, x1 = -18.0, 18.0
    # Side wall between the two x faces, two triangles per profile edge.
    tris = []
    n = len(profile)
    for i in range(n):
        y0, z0 = profile[i]
        y1, z1 = profile[(i + 1) % n]
        a = np.array([x0, y0, z0])
        b = np.array([x0, y1, z1])
        c = np.array([x1, y1, z1])
        d = np.array([x1, y0, z0])
        # Outward for a CCW profile viewed from +x is the opposite winding
        # on the -x side. Either winding slices the same.
        tris.append([a, d, c])
        tris.append([a, c, b])
    # End caps. Fan from the first profile vertex.
    for x in (x0, x1):
        p0 = np.array([x, profile[0, 0], profile[0, 1]])
        for i in range(1, n - 1):
            p1 = np.array([x, profile[i, 0], profile[i, 1]])
            p2 = np.array([x, profile[i + 1, 0], profile[i + 1, 1]])
            if x == x1:
                tris.append([p0, p1, p2])
            else:
                tris.append([p0, p2, p1])
    return np.asarray(tris, dtype=np.float64)
