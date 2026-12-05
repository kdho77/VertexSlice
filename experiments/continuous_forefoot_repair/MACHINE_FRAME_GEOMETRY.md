# Machine-frame wall geometry

Proof of concept only. The production slicer, `efix`, the committed profiles, the exterior toolpaths, the seam pass, and the forefoot band were not modified. No G-code was written into the repository or sent to a printer.

The wall-spacing error is real, and it is the same at every travel angle. Moving the inner walls until they overlap the outer walls by 0.15 mm, and leaving the outer walls where they are, opens an equal gap against the infill. Thin sections have no inner wall to move. Channels wider than the spacing error are not a spacing error. Under those constraints, repositioning existing walls does not produce acceptable bonding, and this proof does not add a new path to paper over that.

## 1. Coordinate mathematics

The slice is planned in virtual coordinates. `BeltTransform.cpp` then writes the G-code:

- `X_mach = X_virt`
- `Y_mach = √2 × Y_virt` (`BELT_I_YY = 1.41421356`)
- Z is constant on a layer

A virtual displacement `(dx, dy)` therefore has machine length `sqrt(dx² + 2 dy²)`.

Walls are inset in the virtual plane by an isotropic distance. Two different lengths come out of that inset, and they agree only on the axes.

For a unit machine tangent `(tx, ty)`, the perpendicular distance between the transformed walls is

```
S(tx, ty) = sqrt(2 tx² + ty²)
distance_machine = d × S(tx, ty)
```

`S` is the component of the transformed virtual normal along the unit machine normal. It is not the length of that transformed normal. The length is

```
|A n| = sqrt( (2 tx² + 0.5 ty²) / (tx² + 0.5 ty²) )
```

An earlier revision of this section used `|A n|` as the wall spacing. That length was checked against the transformed normal and matched it. It is not the spacing. The transformed normal is perpendicular to the transformed wall only when the travel is along X or along Y. `SOLID_SECTION_POC.md` checks `S` against the point-to-line distance of two parallel lines after `A = diag(1, √2)`. The largest `|A n| − S` on a 0.9013 mm virtual inset is 0.063 mm, at virtual 45°.

| Virtual travel | Machine travel | S (perpendicular) | \|A n\| (normal length) |
|---:|---:|---:|---:|
| 0° | 0.00° | 1.414 | 1.414 |
| 30° | 39.23° | 1.265 | 1.323 |
| 45° | 54.74° | 1.155 | 1.225 |
| 60° | 67.79° | 1.069 | 1.118 |
| 90° | 90.00° | 1.000 | 1.000 |

Travel along machine X is separated along Y, and the spacing is stretched by √2. Travel along machine Y is separated along X, and the spacing is not stretched. Every other direction sits between those two. The formula is not a pure-X / pure-Y special case.

The overlap tables later in this document are point-to-line distances. They do not use either factor and they stay as measured. A "virtual spacing" obtained by dividing a machine distance by `|A n|` is short at intermediate angles. Divide by `S` instead.

`efix` is unchanged. It multiplies relative E by `hypot(dx, dy) / sqrt(dx² + 2 dy²)` on the machine coordinates already in the file, which cancels the slicer's `sqrt(dx² + 4 dy²)` extrusion length (`GCode.cpp`) and leaves 0.180 mm of filament per gantry millimetre in every direction. Bead width after `efix` is therefore the physical width. Centerlines are not moved by `efix`, so the stretch stays in the spacing.

Overlap of two parallel beads in that same plane is

```
overlap = (w_a + w_b) / 2 − distance_machine
```

The acceptance overlap is 0.15 mm. A positive edge gap is air.

The same factor applies to any virtual offset, including the infill overlap. A virtual overlap of 0.15 mm becomes `0.15 × S` on the machine. It does not become smaller on the stretched axis. The wall-to-wall failure is the inset between centerlines, which grows by `S`, not by the 0.15 mm infill allowance.

Nominal centerline spacing for a 1.00 mm bead at 0.46 mm layer height is `Flow::rounded_rectangle_extrusion_spacing` = `1 − 0.46 × (1 − π/4)` = 0.901 mm. Arachne then varies the bead, so the recovered virtual spacing is a band around that value rather than one constant.

## 2. Where the slicer computes the spacing

All of these distances are in the virtual slice plane. None of them divide by `S`.

| What | Where |
|---|---|
| Isotropic spacing | `Flow::rounded_rectangle_extrusion_spacing` in `src/libslic3r/Flow.cpp` |
| Outer and inner inset passed into Arachne | `PerimeterGenerator::process_arachne` in `src/libslic3r/PerimeterGenerator.cpp`. `bead_width_0` is `ext_perimeter_flow.scaled_spacing()`. `WallToolPaths` is constructed with that and `perimeter_flow.scaled_spacing()`. |
| Centerline locations | `DistributedBeadingStrategy::compute` in `src/libslic3r/Arachne/BeadingStrategy/DistributedBeadingStrategy.cpp`. The first toolpath is at `width / 2`. Each later toolpath adds `(previous + width) / 2`. One bead uses the whole local thickness. Two beads split it in half. |
| Infill overlap | `PerimeterGenerator::add_infill_contour_for_arachne`. `infill_wall_overlap` (locked 15%) is applied as an isotropic offset of the inner contour. |
| Machine Y | `BeltTransform::inverse_transform_point` |
| Volume | `GCode.cpp` extrusion length, then `efix` in `scripts/g2b_heelmod/postprocess_g2b.py` |

The outer wall is the first inset, `width / 2`, from the slice contour. Changing that inset moves the exterior. The experiment below does not. An internal correction would change only the later toolpath locations, and the infill offset with them, by `1 / S` along the local normal. Arachne's beading strategy takes one thickness and one optimal width. It has no direction. An anisotropic inset is a change to that offset, inside the slicer this proof is not allowed to modify.

## 3. Experimental results

Environment is the one in `ARCHITECTURE.md`: image binary `1bc7e1ba…`, image placement, checkout PRE-29 keys, `y_mach_offset = -1.146`, then `efix`. Measurements are on the after-`efix` geometry. The inner-wall shift exists only in memory. Outer and overhang coordinates changed on 0 segments.

### Reference insole

21,338 parallel inner/outer pairs. The virtual-spacing column divides the measured machine distance by `|A n|`, the normal length from the earlier formula. `S` is the perpendicular divisor; the two differ by up to about 6% at intermediate angles. The overlap column is a point-to-line distance and does not depend on either factor. The machine overlap does not lose its angle trend.

| Machine angle | Pairs | Virtual spacing | Machine edge gap | Overlap | Pairs ≥ 0.15 mm |
|---:|---:|---:|---:|---:|---:|
| 0° | 7630 | 0.939 | +0.250 | −0.250 | 0 |
| 30° | 2787 | 0.924 | +0.177 | −0.177 | 0 |
| 45° | 2613 | 0.903 | +0.089 | −0.089 | 0 |
| 60° | 2033 | 0.899 | −0.005 | +0.005 | 0 |
| 90° | 278 | 0.946 | −0.125 | +0.125 | 0 |

Zero pairs meet 0.15 mm. The best axis, unstretched X, reaches 0.125 mm.

The in-memory shift moves each inner segment along its normal by `distance − ((w_inner + w_outer) / 2 − 0.15)`, and refuses a move larger than 0.60 mm. A straight run keeps one shift, so it stays straight. Shared vertices take the average. E is scaled with the new length so `e/L`, and therefore bead width, stays at the post-`efix` value. That is the existing identity, not a change to `efix`.

| | Before | After the inner shift |
|---|---:|---:|
| Segments moved | — | 26,891 |
| Segments left because the gap exceeded 0.60 mm | — | 127 |
| Overlap, p10 / p50 / p90 | −0.267 / −0.206 / +0.039 | +0.141 / +0.150 / +0.152 |
| Median overlap at 0°, 30°, 45°, 60°, 90° | −0.250, −0.177, −0.089, +0.005, +0.125 | +0.150, +0.149, +0.150, +0.150, +0.151 |
| Infill-to-inner edge gap, p50 | −0.017 (0.017 mm overlap) | +0.353 (air) |
| Infill pairs overlapping by ≥ 0.15 mm | 1,312 of 5,683 | 624 of 5,493 |
| Hollow columns, layers ≤ 165 | 12.75 | 10.25 |
| Hollow columns, after layer 165 | 754.75 | 748.25 |
| Outer coordinates changed | — | 0 |
| Outer belt-edge X, median | 114.208 | 114.208 |
| Inner Y at that X, median | 1.366 | 0.967 |
| Filament | 27,060.87 mm | +39.06 mm |
| Max volumetric flow | 33.43 mm³/s | 33.43 mm³/s |
| Minimum extrusion speed | 10.0 mm/s | 10.0 mm/s |

The angle trend is gone. The median overlap sits on 0.15 mm at every tested direction. The 10th percentile is 0.141 mm because a vertex shared by two segments receives the average of two shifts. The flow and the minimum speed do not change, because width and feed do not change.

The infill median moves the other way, from a slight overlap to 0.35 mm of air. The inner bead was the material between the outer wall and the infill. Pushing it onto the outer wall takes it off the infill by the same distance.

The 754.75 column-mm of side-channel hollow falls by 6.50. The 127 segments whose gap already exceeded 0.60 mm were not moved. Those openings are missing paths, not a √2 inset.

### Length

The 80 mm and 240 mm flat 2.2 mm coupons, after `efix`, have no inner wall. Opposite outer skins are 0.410 mm apart on every sample (246 and 738 pairs). The same number at both lengths. There is no inner vertex to move, so the shift changes nothing: filament delta 0, outer coordinates unchanged.

### Orientation

A 36 × 8 mm rectangle, rotated so its walls fall at the requested machine angle, recovers one virtual spacing and two machine gaps:

| Coupon | Angle | Virtual spacing | Machine overlap |
|---|---:|---:|---:|
| Thick, 0° and 90° walls | 0° | 0.951 | −0.265 |
| Thick, 0° and 90° walls | 90° | 0.951 | +0.129 |

Same planned inset. The machine overlap differs by `S` and by nothing else. The 30°, 45°, and 60° rectangles sit on the same curve. After the inner shift, the coupon medians move toward 0.15 mm and do not all clear it (the 8 mm rectangle is a short, coarse loop). Outer coordinates remain unchanged on every coupon. None of these rectangles are the reference; the reference table above is the dense toolpath.

### Thin-section clearance

Local air between parallel outer skins. A bonding interior bead has to be `air + 0.30` mm wide to overlap each skin by 0.15 mm. The locked minimum bead is 0.50 mm. At the locked 26 mm/s gap speed and 16.80 mm³/s, the widest bead that stays on the cap is 1.50 mm. At the 10 mm/s floor it is 3.75 mm.

| Part | Air between skins | Bead that would bond | Printable at 26 mm/s and ≥ 0.50 mm |
|---|---:|---:|---|
| Reference, 128 outer-only layers | 0.41 mm class | 0.71 mm median | yes (128 of 128 under 1.50) |
| 80 mm coupon | 0.410 | 0.710 | yes |
| 240 mm coupon | 0.410 | 0.710 | yes |
| Thin coupon at 0° | 0.410 | 0.710 | yes |
| Thin coupon at 30° | 0.310 | 0.610 | yes |
| Thin coupon at 45° | 0.203 | 0.503 | at the 0.50 mm floor |
| Thin coupon at 60° | 0.085 | 0.385 | the floor is 0.50, which still overlaps by more than 0.15 and fits inside the skins |
| Thin coupon at 90° | −0.045 (already 0.045 of overlap) | no empty slot | needs another 0.105 mm of overlap from the existing skins |

The 0° and 90° rows are `S`, measured on the same 2.2 mm virtual thickness. Length does not appear. Closing the 0° slot by moving the skins would move each exterior inward by 0.355 mm on the reference and on both flat coupons. That is a change to protected exterior commands, so it was not applied.

## 4. Does wall repositioning alone resolve the bonding?

No.

On the reference it does remove the directional spacing error. Inner walls end up at about 0.15 mm of overlap with the outer walls at 0°, 30°, 45°, 60°, and 90°, and the outer commands are byte-identical.

It fails the rest of the bonding requirement in the same motion:

- Infill-to-inner overlap at the median goes from 0.017 mm to 0.35 mm of air. One existing bead cannot be given to both neighbors.
- 748.25 of the 754.75 column-mm past layer 165 remain. Those gaps are wider than 0.60 mm.
- The 130 outer-only layers are untouched, because they contain no inner wall.

A second pass of the same shift moves nothing further. The residual 0.009 mm at the 10th percentile is the averaged vertex, not a remaining stretch.

## 5. Is native thin-section bonding feasible?

Not by repositioning, and not from the toolpath this binary emits.

`DistributedBeadingStrategy` can emit one bead whose width is the local thickness. On these slices the thin sections are a loop with air inside it, and gap fill is off, so that bead is not present. The air is 0.410 mm on both the 80 mm and the 240 mm coupon, and 0.410, 0.310, 0.203, 0.085, and −0.045 mm at machine angles 0°, 30°, 45°, 60°, and 90°. The required extra width is inside the printable window for the open slots (0.50 to 1.50 mm at 26 mm/s). Emitting it would be a new extrusion path. This proof does not add one.

At 90° the skins already overlap by 0.045 mm. The missing 0.105 mm has to come from the existing skins. Growing them outward moves the exterior. That change was not made.

## 6. Is additional extrusion necessary?

Yes, for two geometries that repositioning does not touch.

- Thin sections whose only paths are the exterior skins. The reference needs a median 0.71 mm bead. The flat coupons need the same bead at either length.
- Openings already wider than 0.60 mm. On the reference that is the side channels: 748.25 column-mm remain after the largest inner shift that still targets a paired wall.

Additional extrusion is not a substitute for the spacing correction. The spacing correction, applied to the inner wall alone, breaks the infill overlap. A native anisotropic inset would have to move the inner wall and the infill boundary together, by `1 / S(normal)`, and still would not fill a section that has no interior path.

No such extrusion was added.

## 7. Risks and a proposed implementation

This experiment is not on the production file. G3, G4, and G7 on run 45938047218 stay failed and are not waived. They were not re-graded.

If the inner shift were applied anyway, the incremental effects on the reference would be:

- Outer extrusion commands unchanged, so an outer-wall comparison does not move.
- Inner belt-contact Y moves from 1.366 mm to 0.967 mm. The seam pass restarts inner walls at the outer seam's X on that contact. The outer seam X stays 114.208. The inner restart moves.
- Filament +39 mm. Feeds unchanged. Flow maximum and the 10 mm/s floor unchanged. The 33.43 mm³/s maximum is already on the post-`efix` file, before min-layer-time, and the shift does not create it.
- Infill overlap regresses, as in the table.
- Hollow columns barely move.

A later implementation, not authorized here, would be a slicer change rather than another postprocessor:

1. Leave `efix` and the sec² extrusion length as a pair. They already agree.
2. In `process_arachne` / `DistributedBeadingStrategy`, inset internal toolpaths by `spacing / S(normal)` so the machine spacing is the virtual spacing. Keep the first, outer inset exactly as it is.
3. Apply the same `1 / S` to the infill overlap offset in `add_infill_contour_for_arachne`, so the infill boundary follows the inner wall. Doing only step 2 is the experiment above, and it fails infill bonding.
4. That pair still does not fill an outer-only thin section or a gap wider than one spacing error. Those remain a separate decision. They are not started here.
5. Re-grade G3, G4, and G7 on a full chain. An inner-seam Y change is a G3 risk even when the outer seam X is still.

Until that native inset exists and clears the coupons at 0°, 30°, 45°, 60°, and 90° and the reference, without moving the exterior, the forefoot band stays. This proof does not add a path, and it does not continue into one.

## Evidence

`experiments/continuous_forefoot_repair/measure_machine_frame.py` writes `evidence/machine_frame/results.json`. Coupons are generated rectangles and the existing 80 mm, 240 mm, wedge, and arch lofts. Slice output stays under `/tmp/machine-frame/` and `/tmp/arch/`.
