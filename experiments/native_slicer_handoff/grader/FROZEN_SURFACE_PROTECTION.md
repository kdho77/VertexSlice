# Frozen surface-protection acceptance criteria

The builder must not modify `experiments/native_slicer_handoff/grader/` or these criteria. `prove_surface_protection.py` fails closed if the SHA-256 of any implementing script or control file differs from `surface_protection_freeze.json`.

This file freezes the validator. It is not a router and it is not permission to print.

## STL frame

Deposited outer-wall centerlines are checked against `ApexCore_Single_Insole.stl` (SHA-256 `8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649`). G-code wall loops are not a substitute for the mesh.

```
stl_y = machine_X - 140
stl_z = machine_Y / sqrt(2)
K     = (max(stl_x - stl_z) - 0.55) - (machine_Z - 0.651)
plane stl_x - stl_z = K
```

`max(stl_x - stl_z)` is measured from the STL. The 0.55 mm origin is the shift that seats the first printed layer on the toe and keeps every later layer on its section. A layer with at least 8 outer-wall endpoints passes when their median distance to that section's boundary is at most 0.75 mm and at least 95% of them are within 1.00 mm. A file fails `INSOLE-FRAME` if any such layer fails or the slice is empty. Points may lie a fraction of a millimetre either side of the polygon on a thin tip; the distance gate is the lock.

## Permitted region

Wall spacing is the median `;WIDTH:` of that file's own outer-wall extrusions. The offset is 1.5 times that width. On these insole files the width is 0.99 mm, so the offset is 1.485 mm.

A point is in the permitted region when it is inside the STL cross-section and its clearance to the boundary is at least the offset. Where the section's maximum clearance is thinner than the offset, the requirement drops to `max(0.25 mm, max_clearance - 0.25 mm)` and the boundary band stays forbidden. If even that band does not fit, the layer has no permitted travel and the travels fail. No corridor is invented on the perimeter.

## What fails

A non-extruding XY trajectory fails if any of these is true outside a classified exception:

- any positive length lies outside the STL cross-section
- the trajectory is collinear with the boundary (on the wall)
- the trajectory touches the boundary (tangent or endpoint contact)
- any length remains inside the wall band, including a path 0.05 mm inside that follows the wall
- the trajectory crosses a gap between disconnected regions of the slice

Both endpoints being inside does not excuse a crossing. A hit near an endpoint is still a hit. There is no end-margin exclusion. Splitting a move, including into uneven pieces, must not change PASS or FAIL. The prohibited length of the pieces must match the unsplit move within 0.05 mm.

## Classification

Every non-extruding XY path is exactly one of:

1. Prohibited surface-following or exterior travel. This fails the file.
2. Necessary localized extrusion-endpoint access. At most 2.0 mm of path from a positive-extrusion endpoint, remaining inside the polygon, with clearance increasing by at least 0.20 mm until it reaches the permitted region. The trunk after that must be interior. Along-wall travel is not access.
3. Locked belt-facing seam transition. Pure `G1 E-0.5` retraction, bare `G1 Z… F600`, pure `G1 E0.50` unretract, and the XY moves that sit between that retract and unretract while both endpoints stay at Y ≤ 0.60 mm (the belt lift, lower, and seam approach). On this insole the short hop is at Y 0.090. A file is not failed solely for that locked seam. The exception is not permission for any other along-wall or along-surface travel.

Positive extrusion (`E > 0` with XY), retraction (`E < 0` with no XY), and non-extruding travel are distinct. Pure E moves have no XY trajectory.

## Metrics

Reported for each graded file:

- Total exterior travel: length of non-extruding XY travel outside the permitted region. Length strictly outside the STL polygon is reported separately.
- Maximum excursion outside the permitted region: required clearance minus signed clearance. Signed clearance is positive inside the polygon and negative outside it. Maximum distance outside the polygon is also reported.
- Travel length within 0.05, 0.25, 0.50, and 1.00 mm of the protected surface.
- Total non-extruding XY travel.
- Layer index, layer Z, G-code line, and both endpoints of every prohibited move. The machine-readable list is `surface_protection_report.json`.
- Length of localized endpoint access and of locked seam transitions, kept out of the prohibited total.

Within a layer, machine Z is constant and the physical travel length is `hypot(dX, dY)`.

## Controls and required outcomes

Built from slices of this STL and stored under `grader/controls/`. Wall spacing in the controls is 0.99 mm.

| Control | Slice | Required |
| --- | --- | --- |
| N1 concave crossing, both ends inside | belt plane at machine Z 96.930 | FAIL |
| N2 collinear on an outer wall | same belt plane | FAIL |
| N3 parallel to an outer wall at 0.05 mm | same belt plane | FAIL |
| N4 the N1 crossing cut into 250 uneven moves | same belt plane | FAIL, same prohibited length as N1 |
| N5 path across a gap between two components | horizontal STL Z with two loops | FAIL |
| P1 departure from an extrusion endpoint, then an interior trunk | same belt plane | PASS |
| P2 straight travel inside the 1.5-spacing region | same belt plane | PASS |
| P3 path around a concavity that stays in the permitted region | horizontal STL slice | PASS |
| N6 tangent contact | same belt plane | FAIL |
| N7 crossing in the last fraction of a millimetre | same belt plane | FAIL |

## SHA-256

| File | SHA-256 |
| --- | --- |
| surface_protection.py | `47c299b29d33971046f1dd6cd8c309d7a55d81ec16edfa1e2c352945ca7c0f01` |
| prove_surface_protection.py | `0a84be0cb53bd9c7be0f441e227fd91a8dc887f2e22ef9e8e84e4be1a079328d` |
| controls/N1_concave_crossing.gcode | `5b2803a78fbbfff2b513e377716f74d1b98aadca74b7dac5d214e23e560da3c5` |
| controls/N2_collinear_wall.gcode | `1833bb2580898fbafbb0b5944799fc438db638f96e99b2e0090dcd43019949eb` |
| controls/N3_parallel_0_05.gcode | `31a51160080aac70e671593bce168b22b8c41d6fb833a800ea32144ee015705c` |
| controls/N4_split_crossing.gcode | `e3ac853e2a0ad40065b434bda37635f3e810eb1a50b95ddb524108e5bc550437` |
| controls/N5_disconnected_gap.gcode | `ba3afa767fd5d63c12b97720d27419a1431d6c5c78a73842ee91758336a22b40` |
| controls/N6_tangent_contact.gcode | `beb9f8d79d1a0e3a7cdf94bc3b55b2868583c02c1cf9c0853236276616bb9b52` |
| controls/N7_endpoint_near_crossing.gcode | `2e95b39250a0eaa79c6f649b7fed2cbedec34d2aaaa392c6bd3fb20f951dc21c` |
| controls/P1_endpoint_access.gcode | `1488f81f438b971d7d8f6e2bdf648e9f7d2b2da415c358e1519341d6d5c316ad` |
| controls/P2_interior_straight.gcode | `bb06ab73f1ef7dc4a049c7abf2d5a4fc4cfcb9449fc293a1d44dcff2e4b99b57` |
| controls/P3_around_concavity.gcode | `041dd0e0c60dd59732fdf52282001227d44584d236bd9dee9592375d4a47f910` |
