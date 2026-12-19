"""Bounded automatic recovery.

``_recover_interior_plane`` retries stitch tolerances 1e-4 then 1e-3. If both
miss, it keeps a cut only when the planes 0.001 mm on either side agree:
same hole topology, boundary Hausdorff at most 0.01 mm, and symmetric
difference at most min(0.1, 0.5% of the smaller area). Otherwise it returns
None and the slice refuses. A refusal raises before any G-code is returned,
so the caller writes nothing.

The tolerance cases drive that function with section geometry. The mesh cases
are a 2 mm opening, which exhausts the bounds, and a 5e-4 mm opening, which
the 1e-3 mm stitch closes.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from reliability.geometry import loft_triangles
from reliability.invariants import legal_problems
from reliability.native import orthotic


def _empty():
    crack = [np.array([[0.0, 0.0, 0.0], [2.0, 0.0, 0.0]])]
    return ([], crack, 0, [], [0.0])


def _solid(poly):
    return ([poly], [], 1, [float(poly.bounds[1]), float(poly.bounds[3])], [0.0])


def _row(name: str, ok: bool, detail: str, **extra: Any) -> dict[str, Any]:
    row = {"case": name, "outcome": "pass" if ok else "fail", "detail": detail}
    row.update(extra)
    return row


def tolerance_bounds() -> list[dict[str, Any]]:
    """The retry stops at the first tolerance that yields a section."""
    from shapely.geometry import box

    native = orthotic()
    good = _solid(box(0.0, 0.0, 40.0, 8.0))
    calls: list[float] = []

    def at_first(plane, *, stitch_tol):
        calls.append(float(stitch_tol))
        if stitch_tol >= 1e-4 - 1e-15:
            return good
        return _empty()

    recovered = native._recover_interior_plane(at_first, 10.0)
    first = _row(
        "stitch_1e-4",
        recovered == good and calls == [1e-4],
        f"calls={calls}",
    )

    calls.clear()

    def at_second(plane, *, stitch_tol):
        calls.append(float(stitch_tol))
        if abs(stitch_tol - 1e-3) < 1e-15:
            return good
        return _empty()

    recovered = native._recover_interior_plane(at_second, 10.0)
    second = _row(
        "stitch_1e-3",
        recovered == good and calls == [1e-4, 1e-3],
        f"calls={calls}",
    )
    return [first, second]


def neighbor_agreement() -> list[dict[str, Any]]:
    """Both neighbours must agree. A miss returns None and does not invent a layer."""
    from shapely.geometry import box

    native = orthotic()
    center = 12.0
    left = box(0.0, 0.0, 40.0, 8.0)
    # 0.009 mm notch: Hausdorff stays within 0.01, area difference exceeds 0.1.
    close = box(0.0, 0.0, 40.0, 8.0).difference(box(5.0, 0.0, 25.0, 0.009))
    far = box(0.0, 0.0, 40.0, 12.0)
    holed = box(0.0, 0.0, 40.0, 8.0).difference(box(10.0, 2.0, 16.0, 5.0))

    def drive(right_poly, *, right_missing=False):
        def reconstruct(plane, *, stitch_tol):
            if abs(plane - (center - 0.001)) < 1e-9:
                return _solid(left)
            if abs(plane - (center + 0.001)) < 1e-9:
                if right_missing:
                    return _empty()
                return _solid(right_poly)
            return _empty()

        return native._recover_interior_plane(reconstruct, center)

    agreed = drive(box(0.0, 0.0, 40.004, 8.0))
    hausdorff = drive(far)
    topology = drive(holed)
    area = drive(close)
    missing = drive(left, right_missing=True)
    rows = [
        _row("neighbors_agree", agreed is not None, f"kept={agreed is not None}"),
        _row("hausdorff_over_0.01", hausdorff is None, f"kept={hausdorff is not None}"),
        _row("topology_mismatch", topology is None, f"kept={topology is not None}"),
        _row("symmetric_difference", area is None, f"kept={area is not None}"),
        _row("one_side_missing", missing is None, f"kept={missing is not None}"),
    ]
    return rows


def _split_edge(triangles: np.ndarray, *, gap_mm: float, station: int) -> np.ndarray:
    """Open one loft edge by ``gap_mm`` so that belt plane's loop does not close.

    Stations are the ruled quads. Shifting one endpoint of the triangles that
    meet ``station`` leaves a gap of ``gap_mm`` on the cut through that station.
    """
    out = np.array(triangles, dtype=np.float64, copy=True)
    # The first vertex of each side wall sits at triangle order. Identify
    # vertices whose X equals the unshifted corner and nudge copies that
    # belong to one station by scanning Y+Z.
    from constants import plane_z

    target = plane_z(station) + 0.20
    yz = out[:, :, 1] + out[:, :, 2]
    # Vertices that lie on the station plane (the loft puts stations at +0.20).
    on_plane = np.abs(yz - target) < 1e-6
    # Move the lowest-X vertex of each triangle that touches the plane, once.
    shifted = 0
    for tri in range(out.shape[0]):
        hits = np.flatnonzero(on_plane[tri])
        if len(hits) == 0:
            continue
        corner = int(hits[np.argmin(out[tri, hits, 0])])
        out[tri, corner, 0] += gap_mm
        shifted += 1
        if shifted >= 8:
            break
    if shifted == 0:
        raise RuntimeError(f"no vertex on station {station}")
    return out


def mesh_cases() -> list[dict[str, Any]]:
    """A 2 mm opening fails closed. A 5e-4 mm opening is recovered and stays legal.

    The shell is the 160-station loft that classifies as a right foot, so a
    handedness miss is not what decides these two cases. 2 mm is past the
    1e-3 mm stitch and the neighbour agreement, so the slice raises
    ``slice_interior_layer_gap`` and the caller does not write a file.
    5e-4 mm is inside the second stitch tolerance, so the plane comes back
    and the emitted toolpath passes the same legality checks as a clean shell.
    """
    native = orthotic()
    base = loft_triangles(layers=160, width_mm=72.0, arch_mm=20.0, engrave="none")
    rows = []

    cracked = _split_edge(base, gap_mm=2.0, station=80)
    path = Path(tempfile.mkdtemp(prefix="vs-recovery-")) / "cracked.gcode"
    wrote = False
    try:
        text, _report = native.build_gcode(cracked, density_percent=26, material="apex_core")
        path.write_text(text, encoding="utf-8")
        wrote = True
        rows.append(_row("opening_2mm_fail_closed", False, "slice returned G-code", wrote_gcode=True))
    except (native.NativeValidationError, native.NativeUnsupported, ValueError) as exc:
        message = str(exc)
        rows.append(
            _row(
                "opening_2mm_fail_closed",
                (not path.exists()) and (not wrote) and "slice_interior_layer_gap" in message,
                f"{type(exc).__name__}: {exc}",
                wrote_gcode=path.exists(),
            )
        )

    tight = _split_edge(base, gap_mm=5e-4, station=90)
    try:
        text, report = native.build_gcode(tight, density_percent=26, material="apex_core")
    except (native.NativeValidationError, native.NativeUnsupported, ValueError) as exc:
        rows.append(_row("opening_5e-4_recovered", False, f"{type(exc).__name__}: {exc}", wrote_gcode=False))
        return rows
    problems = legal_problems(text, report)
    rows.append(
        _row(
            "opening_5e-4_recovered",
            not problems and report.get("foot") == "RIGHT" and not path.exists(),
            f"problems={problems} layers={report.get('layers')} foot={report.get('foot')}",
            wrote_gcode=False,
        )
    )
    return rows


def run_all() -> list[dict[str, Any]]:
    rows = []
    rows.extend(tolerance_bounds())
    rows.extend(neighbor_agreement())
    rows.extend(mesh_cases())
    return rows
