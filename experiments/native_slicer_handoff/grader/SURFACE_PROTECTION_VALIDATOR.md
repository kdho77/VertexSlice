# Independent STL surface-protection validator

Independent validation ESTABLISHED. The positive controls pass, the required negative controls fail, split-invariance holds, the STL frame holds on all 347 layers of each insole file, and the three rejected insole files FAIL.

This is not a router, not a builder, and not permission to print. The criteria are frozen in `FROZEN_SURFACE_PROTECTION.md`. The builder must not modify `grader/` or those criteria.

## Frame

Outer-wall centerlines of each layer were mapped onto `ApexCore_Single_Insole.stl` (SHA-256 `8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649`):

```
stl_y = machine_X - 140
stl_z = machine_Y / sqrt(2)
K     = (max(stl_x - stl_z) - 0.55) - (machine_Z - 0.651)
```

`max(stl_x - stl_z)` on this mesh is 241.817 mm. The section is the mesh cut by the plane `stl_x - stl_z = K`. G-code wall loops were not used as the surface.

Measured outer-wall width, from each file's own `;WIDTH:` comments, is 0.99 mm. The permitted inset is 1.5 times that width: 1.485 mm. On every layer of all three files the median distance from outer-wall endpoints to the STL boundary is between a thin-tip minimum and 0.641 mm. The median of those layer medians is 0.603 mm, which is the bead centerline sitting about half a 0.99 mm width inside the section. All 347 layers pass the frame gate (median ≤ 0.75 mm and at least 95% of points within 1.00 mm).

## Rules that were proved

| Control | Result | Prohibited length |
| --- | --- | --- |
| N1 concave crossing, both ends inside | FAIL | 8.887 mm |
| N2 collinear on the outer wall | FAIL | 1.638 mm |
| N3 parallel at 0.05 mm | FAIL | 1.242 mm |
| N4 that same crossing in 250 uneven pieces | FAIL | 8.887 mm |
| N5 gap between two components of a real slice | FAIL | 54.677 mm |
| P1 extrusion-endpoint departure, then interior trunk | PASS | 0 |
| P2 straight interior travel | PASS | 0 |
| P3 path around a concavity inside the inset | PASS | 0 |
| N6 tangent contact | FAIL | 0.600 mm |
| N7 crossing in the last 0.04 mm | FAIL | 1.240 mm |

N4's prohibited length matches N1. A grazing piece can be labeled collinear or exterior, so the raw outside-only lengths differ (3.080 mm and 2.698 mm). The FAIL outcome does not. An interior move of this same slice, cut into 180 uneven pieces, stays a pass. The synthetic concave polygon in `self_test_square` passes the same split check, including an access move.

Positive extrusion, retraction, and travel are counted separately. The failed print has 216307 extrusions, 347 retractions, and 346 unretracts. Pure E moves add no XY length.

## Rejected files

Exterior travel is length outside the permitted region (the 1.485 mm inset, or outside the STL polygon). Excursion is how far a prohibited sample sits beyond that inset. Access and locked seam lengths are not included in the prohibited total. Every prohibited move's layer, line, and coordinates are in `surface_protection_report.json`.

| | Failed print | Interior Travel V2 | Contained at 58fba244 |
| --- | --- | --- | --- |
| SHA-256 | `59885df7…bd508` | `a94dd667…94c5` | `6be4b24f…563a` |
| Result | FAIL | FAIL | FAIL |
| Frame | PASS, 347 layers | PASS, 347 layers | PASS, 347 layers |
| Total XY travel | 99072.954 mm | 95375.944 mm | 117120.415 mm |
| Outside the permitted region | 76237.2 mm | 52560.7 mm | 96359.6 mm |
| Outside the STL polygon | 14718.0 mm | 12.1 mm | 5260.5 mm |
| Max excursion beyond the inset | 1.832 mm | 1.832 mm | 1.832 mm |
| Max distance outside the polygon | 0.381 mm | 0.381 mm | 0.381 mm |
| Within 0.05 mm of the surface | 2727.4 mm | 4.0 mm | 1210.1 mm |
| Within 0.25 mm | 38117.3 mm | 196.0 mm | 19462.8 mm |
| Within 0.50 mm | 57561.2 mm | 6020.2 mm | 38414.8 mm |
| Within 1.00 mm | 62855.2 mm | 27255.2 mm | 79628.0 mm |
| Localized endpoint access | 27.62 mm | 29.86 mm | 32.46 mm |
| Locked seam (XY + Z) | 238.297 mm | 498.25 mm | 238.297 mm |
| of which seam XY | 12.56 mm | 272.51 mm | 12.56 mm |
| Violations | 61659 | 5896 | 98924 |

The 0.381 mm outside-polygon depth is the deepest sampled nick. These files damage the surface by travelling along it, not by leaping far off the mesh.

The physically failed print includes the named hop. Layer 149, Z 96.930, line 58475, `G1 X110.241 Y8.290 F12000`, from (172.808, 3.305, 96.930) to (110.241, 8.290, 96.930). Travel length 62.765 mm, of which 25.289 mm is prohibited surface-following. It is one of 61659 violations, not the only one.

Interior Travel V2 stays almost inside the polygon (12.1 mm outside) and still has 52560.7 mm of travel in the wall band, including 27255 mm within 1.00 mm of the surface. It is rejected. It is not close.

The contained file at `58fba244` fails for collinear and along-wall travel, not only for crossings. Its first travel is collinear: layer 1, Z 0.651, line 43, (130.601, 0.094) to (125.584, 1.549), 5.22 mm prohibited. Collinear length on that file is 230.9 mm, and 1210.1 mm of travel lies within 0.05 mm of the surface.

## Live Orca benchmark

`grader/fixtures/live_orca_model_belt270_apexcore.gcode`, SHA-256 `89ff023a5e32168e359faa9b0531088baa804393c2380713709423f2eb0021b6`, is a different part (`model_belt270.stl`). There is no STL for it here, so it was not STL-validated and it is not an insole result. Distances below are to that file's own outer-wall centerlines.

Locked belt seam hops (the `E-0.5` / Y lift / seam approach / Y lower / `E0.50` block at Y ≤ 0.60) are 4105.015 mm and are not in the near-wall totals. Remaining non-extruding travel is 54254.116 mm. Of that, 568.219 mm lies within 0.05 mm of a wall centerline, 8265.897 mm within 0.25 mm, 13371.782 mm within 0.50 mm, and 18857.680 mm within 1.00 mm. This is not a perfect zero. It is not scored as a fail of the physical surface.

## Ramp floors

`prove_phase1_grader.py` passed on this revision. The production gate SHA-256 is still `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995`. V3 SHA-256 is still `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`. V3 manufacturing rows are unchanged: wall overlap 0.22925–0.23080 mm, anchor 0.22973–0.23053 mm, adjacent median 0.689635 mm, adjacent fraction 0.967410, top hits 0, side hits 0, flow 27.462087 mm³/s, unsupported run 0 mm. The belt-face chord negative control still fails. A ramp result is not an insole result.

## Rule-compliance report

I did not read `engine/`. I did not edit the production gate. I did not implement a router. I did not start a builder. I did not pass any of the three rejected insole files.
