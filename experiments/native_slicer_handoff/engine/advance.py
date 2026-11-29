"""Coordinated lift-and-belt-advance, and the clearance measurement.

The sideways chord (G1 X+w while Z changes, then return along X) is not
implemented. A pure G1 Z is not emitted either.

Trajectory, for a nozzle already at the belt-face seam (X seam, Y = 0.090):

  1. G1 Y{y_lift} Z{z_next} F600
     Machine Z takes the whole layer step. The accompanying Y change is the
     physical lift that keeps along-belt position fixed when it is not capped:
     dY = sqrt(2) * dZ, so dy = dZ - dY/sqrt(2) = 0 and dz = dZ.
  2. G1 Y0.090 F12000
     Return to the seam at the new machine Z. That descent is also the
     along-belt advance, because y = Z - Y/sqrt(2).

The lift is capped so the path stays closer to the belt-edge centerline than
to that layer's top centerline. The cap is what keeps the layer change off
the top. It is not an extra X move.

Nozzle model, stated because the coupon does not record a shoulder diameter:
the tip is a disk of radius 0.5 mm in the machine XZ plane at the commanded
Y. The disk hits a bead when the tip Y is inside that bead's machine-Y
half-width and the tip Z is within the bead's along-belt half-width plus
0.5 mm. The along-belt half-width is (w/2)/sqrt(2), the same extent the
Phase 0 grade used for a point nozzle. A wider shoulder is not assumed.

The point-contact length uses the ellipse with those two radii. On a pure Z
move and on the rejected chord the ellipse reproduces the grade's lengths.
"""

import math

from constants import NOZZLE_RADIUS, SPEED_ADVANCE, SPEED_TRAVEL, SQRT2, q3


def along_belt_half(width: float) -> float:
    return (width / 2.0) / SQRT2


def pure_z_contact(width: float, dz: float) -> float:
    return min(along_belt_half(width), abs(dz))


def chord_contact(width: float, dz: float) -> float:
    """Rejected X-chord of length `width`. Reported only as a comparison."""
    pure = pure_z_contact(width, dz)
    if dz == 0:
        return 0.0
    return math.hypot(width, dz) * (pure / abs(dz))


def lift_y(seam_y: float, z0: float, z1: float, top_y: float | None) -> tuple[float, bool]:
    """Return (commanded Y, capped). Capped means the top-face limit bound the lift."""
    y_lift = seam_y + SQRT2 * (z1 - z0)
    capped = False
    if top_y is not None and top_y > seam_y + 0.05:
        y_cap = (seam_y + top_y) * 0.5 - 0.001
        if y_lift > y_cap:
            y_lift = y_cap
            capped = True
    return q3(y_lift), capped


def _lerp(a, b, t):
    return tuple(a[i] + t * (b[i] - a[i]) for i in range(3))


def _dist3(a, b):
    return math.dist(a, b)


def ellipse_hit(y, z, y0, z0, width) -> bool:
    a = width / 2.0
    b = along_belt_half(width)
    if a <= 1e-9:
        return False
    return ((y - y0) / a) ** 2 + ((z - z0) / b) ** 2 <= 1.0


def disk_hit(y, z, y0, z0, width, radius=NOZZLE_RADIUS) -> bool:
    if abs(y - y0) > width / 2.0:
        return False
    return abs(z - z0) <= along_belt_half(width) + radius


def _walk(path, step=0.005):
    """Yield (x, y, z, distance_from_start) along the polyline, including ends."""
    if not path:
        return
    yield path[0], 0.0
    travelled = 0.0
    for a, b in zip(path, path[1:]):
        length = _dist3(a, b)
        if length < 1e-12:
            continue
        n = max(1, int(math.ceil(length / step)))
        for i in range(1, n + 1):
            travelled_i = travelled + length * i / n
            yield _lerp(a, b, i / n), travelled_i
        travelled += length


def measure_path(path, bead_y, bead_z, bead_w, extra_beads=()):
    """Measure one advance against the belt-edge bead being left.

    `extra_beads` is a sequence of (y, z, width) for other already deposited
    beads (same-layer horizontals and the previous layer's belt bead).
    `path` includes the start point.
    """
    dz = path[-1][2] - path[0][2]
    pure = pure_z_contact(bead_w, dz)
    chord = chord_contact(bead_w, dz)
    half = along_belt_half(bead_w)
    center_gap = dz - half
    nozzle_gap = center_gap - NOZZLE_RADIUS

    contact = 0.0
    disk_contact = 0.0
    any_contact = 0.0
    first_disk_clear_z = None
    hit_after_start = False
    prev_inside = False
    prev_disk = False
    prev_any = False
    prev_s = 0.0
    seen = False
    for (x, y, z), s in _walk(path):
        inside = ellipse_hit(y, z, bead_y, bead_z, bead_w)
        disk = disk_hit(y, z, bead_y, bead_z, bead_w)
        extra = any(disk_hit(y, z, by, bz, bw) for by, bz, bw in extra_beads)
        any_hit = disk or extra
        if seen:
            ds = s - prev_s
            contact += ds if prev_inside and inside else (0.5 * ds if prev_inside or inside else 0.0)
            disk_contact += ds if prev_disk and disk else (0.5 * ds if prev_disk or disk else 0.0)
            any_contact += ds if prev_any and any_hit else (0.5 * ds if prev_any or any_hit else 0.0)
            if any_hit:
                hit_after_start = True
            elif first_disk_clear_z is None:
                first_disk_clear_z = z - path[0][2]
        prev_inside, prev_disk, prev_any, prev_s = inside, disk, any_hit, s
        seen = True

    end = path[-1]
    endpoint_disk = disk_hit(end[1], end[2], bead_y, bead_z, bead_w) or any(
        disk_hit(end[1], end[2], by, bz, bw) for by, bz, bw in extra_beads
    )
    # Start is the seam just extruded. Clearance through the rest of the move,
    # including the return, fails if any later sample or the endpoint hits.
    clears = (not hit_after_start) and (not endpoint_disk) and first_disk_clear_z is not None
    return {
        "dz_mm": dz,
        "bead_width_mm": bead_w,
        "along_belt_half_mm": half,
        "pure_z_contact_mm": pure,
        "chord_contact_mm": chord,
        "path_ellipse_contact_mm": contact,
        "path_disk_contact_mm": disk_contact,
        "path_any_bead_disk_contact_mm": any_contact,
        "return_center_gap_mm": center_gap,
        "return_nozzle_gap_mm": nozzle_gap,
        "first_disk_clear_belt_advance_mm": first_disk_clear_z,
        "endpoint_disk_hit": endpoint_disk,
        "disk_clear_throughout": clears,
        "y_seam_after": end[1],
        "z_after": end[2],
        "path_length_mm": prev_s,
    }


def advance_path(seam_x, seam_y, z0, z1, top_y):
    """Polyline of the emitted advance, including the start point. No X motion."""
    y_lift, capped = lift_y(seam_y, z0, z1, top_y)
    z1 = q3(z1)
    path = [
        (seam_x, seam_y, q3(z0)),
        (seam_x, y_lift, z1),
        (seam_x, seam_y, z1),
    ]
    return path, y_lift, capped


def describe(y_lift, z1, seam_y) -> str:
    return (
        f"G1 Y{y_lift:.3f} Z{z1:.3f} F{int(round(SPEED_ADVANCE * 60))} ; "
        f"physical lift with the layer step, then "
        f"G1 Y{seam_y:.3f} F{int(round(SPEED_TRAVEL * 60))} ; return to the seam"
    )
