# Native slicer reference analysis (Phase 0)

The approved test piece is 36 mm wide, across the belt. That 36 mm figure is the width, not the length. The length is an 85 mm slope: thickness rises from 1.5 mm to 10 mm at 1 mm per 10 mm of travel, then a 45 degree cut adds 10 mm at the back. The seam sits in the middle of the face that rides on the belt. Thin sections are solid. Thicker sections use two walls and a gyroid fill. This phase measured files and wrote the acceptance tests. It did not change the slicer, and it did not send anything to a printer.

All five reference files are in the branch. Their checksums match the manifest. The public ramp and the extracted V3 ramp have the same 17,605 machine commands. That identity is between the two repository copies. The pre-redaction bytes are not in the repository, so their hash was not recomputed. V2 is the same path with slower speeds. The Cura file is a different object. The experimental insole is not an approved print and is not evidence that a ramp pass is an insole pass.

The outer shape rebuilds to 0.0011 mm. Every gyroid chain meets the inner wall with the same 0.230 mm bead-envelope overlap the walls use. A centerline gap of 0.20 mm is the wrong test: the closest centerline is 0.62 mm away, and the envelopes still overlap by 0.230 mm. The original gyroid equation was not recovered in a bounded search. Phase 1 can use a stated gyroid and grade it on those measured characteristics. The belt advance that keeps the layer change on the belt face moves one bead width in X while Z changes, then returns to the seam. Restating the same XY with a zero move is rejected. Deposited beads do not move. No safety rule was edited. Phase 0 does not claim a physical bond. That is a later print.

## Scope

Phase 0 only. Orca remains the only production engine. New files are analysis under `experiments/native_slicer_handoff/`. Extracted G-code and the insole mesh were read from `/tmp/vertexslice-native-references` and were not committed. Rewritten G-code used to test the belt advance was written only under `/tmp/vertexslice-phase0-rewrite`.

| Source | Meaning |
|---|---|
| Extracted V3 | `VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode`, the primary engineering reference |
| Public ramp | `references/approved_ramp_v3.gcode`. Same commands as extracted V3 |
| V2, Cura, insole | The other extracted artifacts. The insole G-code is evidence of defects, not a target |
| Repo, read-only | Server, gate, Docker, and profile files at `main` `97f117af1c` |
| Inferred | A rule that regenerates the file but was not found as source |

## Extraction and checksums

From the repository root:

```sh
python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references
```

The script reported the archive and all five files verified. Recomputed SHA-256 values match `REFERENCES.md`:

| File | SHA-256 | Match |
|---|---|---|
| V3 ramp | `7e2c14fab60ffc1e4c8213fa89a2fee3f204ea7ba14da446c7137cf452b4bbf9` | yes |
| Insole STL | `8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649` | yes |
| Insole G-code | `59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508` | yes |
| Cura 1 mm | `3e544589242dc280d17a3b1ec71a09b23a926a7f3f24d0f4beb521c1effdc59a` | yes |
| Ramp V2 | `95994d1a6dcfba9ea480e8d2d813bf9535f1f27a55c37e0782ad938d057aab15` | yes |

Public ramp SHA-256 remains `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`. Stripping comments, its 17,605 commands are identical to extracted V3. The full text differs by one config-block note, in which a personal name is replaced by the word Vertex. Original pre-redaction hashes in `REFERENCES.md` were not recomputed; the repository copies are the files this phase used.

`validation/test_models/orthocad_sample_top_insole.stl` (`6c67e279…`) was not sliced. It is not the ApexCore insole.

## Known, inferred, unknown

| Item | Label | Why |
|---|---|---|
| V3 commands identical to the public ramp | Known | 17,605 commands, zero differences |
| V2 differs from V3 only in feed words | Known | 0 geometry or extrusion changes, 16,986 feed-only changes |
| Layer planes `Z = round(i · √2 · 0.46, 3)` | Known | Max error 0 on 146 layers |
| Outer faces, belt centerline, bead widths, 0.230 mm overlap | Known | Regenerated centerlines miss the file by at most 0.0011 mm |
| Extrusion formula for `w ≥ 0.46` on the ramp | Known | 15,645 moves, max relative error 8.1×10⁻⁶ |
| Peak ramp flow 27.462 mm³/s | Known | Layer 21 gap bead, 1.09372 mm at 60 mm/s |
| Insole peak flow 29.641 mm³/s | Known | Measured. Under 35. Not a target |
| Orca `efix` was not applied to V3 | Known | X, Y, and diagonal moves share E per millimetre |
| 146 bare `G1 Z` advances, 145 of them counted by R3, all at (140, 0.090) and F600 | Known | Every move is listed in `phase0_correction_measurements.json` |
| A bead-width chord along Y=0.090 clears forced R3 and leaves all 15,645 extrusions identical | Known | `/tmp` copy only. A zero-delta XY restatement is not this result |
| Adjacent bead overlap 0.230 mm, and every gyroid chain overlaps the inner wall by the same amount | Known | 614 wall pairs and 786 chains, both widths used |
| Cura speed targets that V3 states (belt 20, other outer 35, infill 60, travel 200) | Known | Counted from Cura motion, including standalone `G1 F` lines |
| Generator source | Unknown | Not in this tree and not in `git log -S` across all history |
| Original gyroid equation | Not recovered | Held-out median \|f\| is 0.73. Phase 1 uses the stated substitute and the measured overlap, not this equation |
| Extrusion rule for `w < 0.46` | Unknown | The ramp has none. The insole emits 19,351 and they do not fit the wide-bead formula |
| Body of `PRINT_START` | Unknown | The line is a macro call |
| Deployed Railway image | Not verified | The Docker file was read. The running image was not pulled |

## What V2, Cura, and the insole actually changed

Executable commands are authoritative. Headers and config blocks are not.

### V2 to V3

V2 and V3 have the same 17,605 commands once the F word is ignored. Nothing else differs: no coordinate, no E, no width, no seam. The speed revision is:

| V2 | V3 | Moves |
|---|---|---:|
| 18 mm/s | 60 mm/s | 14,321 |
| 127.2 mm/s | 200 mm/s | 1,199 |
| 18 mm/s | 35 mm/s | 1,030 |
| 18 mm/s | 20 mm/s | 290 |
| 6.5 mm/s | 10 mm/s | 146 |

Integrating distance over the commanded feed, ignoring acceleration, takes 28.39 min on V2 and 15.09 min on V3. Both files' footers still say 28m 29s and 5008.26 mm of filament. The filament line matches net E. The time line matches the V2 order of magnitude and was not recomputed for V3. Do not quote 28m 29s as the V3 print time.

### Cura 1 mm reference

This is not the ramp and not the insole. The file says Cura SteamEngine 5.9.0, mesh name `reference.stl`, 560 layers, machine Z from 0.6 to 336.0. Layer height in the header is 0.6 mm, and the Z step is 0.6 mm, not `0.46 · √2`. Extrusion is absolute (`M82` only). There is no pressure-advance command. The first approach is already one combined move, `G0 F3600 X… Y… Z0.6`. The end sequence is `G92 E0`, retract 1 mm, `G28 Y`, `G28 X`, heaters off, `PRINT_END`. Start retract is 1.5 mm at 30 mm/s. Fans are `M106 S127.5` and `M106 P1 S64`. Acceleration starts at `M204 S3000` and then changes per feature. There is no `M201`, `M203`, or `M205` block.

Commanded speeds, after honoring Cura's standalone `G1 F` lines:

| Feature | Speed | Moves |
|---|---:|---:|
| Fill | 60 mm/s | 94,024 |
| Outer wall | 35 mm/s | 36,779 |
| Outer wall | 20 mm/s | 2,013 |
| Travel `G0` | 200 mm/s | 9,353 |

V3's header ("outer 35, belt 20, infill 60, XY travel 200") matches those targets. Cura also emits hundreds of one-off speeds from flow equalization. V3 does not copy those. Fill E per millimetre is almost constant. Inverting the rounded-rectangle area at h = 0.6 mm puts that fill on a width of 0.849 mm, not 1.00 mm. Peak volumetric flow in the Cura file is 25.94 mm³/s. Cura's first layer reaches Y = 8.994 mm, which fails R7. That file is a speed reference, not a belt-gate reference and not a geometry reference for the ramp.

### Experimental insole, as findings

347 layers. `Z` runs from 0.651 to 225.737. The step averages 0.650538 mm and never misses `√2 · 0.46` by more than 0.00054 mm at the printed 3 decimals. Speeds match the V3 policy: sparse infill 60 mm/s (69,275), walls mostly 35, belt-facing outer 20 (2,760), a few 10 mm/s moves, travel 200. Preamble matches V3, including `M82` then `M83`, pressure advance 0.05, 225 °C, and `M204 S4000`. The footer movement time, excluding acceleration, is 69.83 min. Filament footer is 20951.01 mm. There is no `CUSTOM_GYROID` comment.

The STL is 104,834 triangles, axis-aligned size 214.948 × 73.061 × 35.619 mm. Outer-wall centerlines span 72.057 mm in machine X. Placing mesh Y at machine X − 140, each side of that span is inset 0.502 mm from the mesh, which is half of a 1.00 mm wall. The long axis fits the belt plane with the length reversed, toe at the high-X end of the mesh:

`mesh_x = 242.59 − (Z − Y/√2)`, `mesh_y = X − 140`, `mesh_z = Y/√2`.

A left-right flip of `mesh_y` sits much farther from the surface and was rejected. One outer midpoint on each of the 347 layers is a median of 0.630 mm from the mesh. Those samples were 0.99 mm wide, so half a bead is 0.495 mm. The median residual is +0.135 mm. 28 of the 347 samples are more than 0.30 mm away from that half-bead inset. This shows the path is this mesh on this belt map. It is not a 0.02 mm proof of the whole surface.

Defects, not targets:

- 19,351 extrusions have width under 0.46 mm, down to 0.229 mm. Applying the wide-bead formula anyway misses them by a median of 6% and a maximum of 38%. The ramp never does this.
- 29 of the 156,024 wider moves miss the formula by more than 0.1%. The ramp's worst miss is 0.0008%.
- Peak flow is 29.641 mm³/s, on layer 278, gap infill, width 1.17268 mm at 60 mm/s. 51 moves exceed 27.50. None exceed 35. The previously unchecked 29.64 figure is this peak.
- 1,652 travels properly cross an outer wall and 1,635 cross an inner wall. Of the outer crossings, 258 are in the bottom quarter of that layer's outer Y, 951 in the middle, and 443 in the top quarter. The approved ramp has zero outer crossings.
- 346 bare `G1 Z… F600` moves after the first extrusion. Forced R3 fails. R11 passes (minimum Y is 0.090). R7 fails because the first layer's own outer wall reaches Y = 2.002 mm, which is 0.002 mm over the frozen 2.0 mm limit. The coordinated rewrite below clears R3 and leaves this R7 failure in place, because the failure is the deposited toe, not the belt advance.
- From layer 320 the section's lowest outer Y leaves 0.090 and climbs to 17.55 mm on the last layer. The 45 degree plane has left the belt. A seam rule that demands Y = 0.090 on those layers is asking for an edge the section does not have.

## Ramp geometry, rebuilt

Machine frame: `X = x`, `Y = √2 · z`, `Z = y + z`. Distance in a layer is `√(dX² + dY²)`. Physical height `h = 0.46` mm, so the plane steps by `√2 · 0.46`. Every layer comment matches `round(i · √2 · 0.46, 3)` for `i = 1…146`. First Z is 0.651. Last is 94.979.

The solid, in object millimetres, before the machine map: `x` from −18 to 18, placed at `X = x + 140`. For `0 ≤ y ≤ 85`, height runs from 0 to `1.5 + 0.1·y`. For `85 < y ≤ 95`, height runs from 0 to `95 − y`. The belt-facing centerline is pinned at Y = 0.090 on every layer, not at `w/2`.

Envelope height `T` is the outer-face Y span divided by `√2`. Face span `S = T · √2`. Beads share one width and overlap 0.230 mm:

`w = (S + (n − 1) · 0.230) / n`

`n` is 1 on the toe (the bead is the whole envelope). Then `n` is 2, 4, or 6. Each added gap rectangle contributes two horizontal beads, so the count stays even. The plain loop may be up to 1.30 mm wide. Once a gap bead exists, width stays at or under 1.10 mm. That chooses layer 6 (`n` 2 would be 1.330 mm, so `n` becomes 4) and layer 22 (`n` 4 would be 1.115 mm, so `n` becomes 6). The gyroid switch is not forced by that cap: at `T = 3.02` an `n = 6` bead would still be about 0.90 mm. The file switches there anyway, from solid at 2.960 mm to two 1.00 mm walls plus gyroid at 3.020 mm.

Bottom centerline Y = 0.090. Further centerlines are spaced by `w − 0.230`. Side centerlines are inset `w/2` from X = 122 and X = 158. On the 119 sparse layers the outer centerlines use `w = 1.00` and the top face is `S` above the bottom face.

Against all 146 layers, that prediction misses the file by at most 0.00065 mm in width, 0.00110 mm in top Y, 0.00056 mm in X, and 0 in bottom Y. The toe width is written as 0.92000 where `T · √2` is 0.92065. That is the largest miss, and it is rounding.

Orca `efix` is not in the file. Median filament per gantry millimetre is the same on X, Y, and diagonal moves, and it is the rounded-rectangle area divided by the 1.75 mm filament area. Running `efix` would lighten the Y beads. Native paths must not apply it.

## Length, in both frames

36 mm and 85 mm are both in the executed moves. They are not two estimates of one length.

Machine frame, from the outer faces of the extruded walls. Face = centerline ± `w/2`.

| Quantity | From the moves |
|---|---|
| Across-belt width | 36.001 mm. Faces sit at X = 122.000 and X = 158.000. The largest layer misses 36.00 mm by 0.001 mm |
| Belt coordinate of the layer planes | Z = 0.651 on layer 1 and Z = 94.979 on layer 146. The span is 94.328 mm |
| Belt-edge centerline | Y = 0.090 on every layer. Inverse map: height `Y/√2` = 0.064 mm, along-belt position `Z − Y/√2` runs from 0.587 mm to 94.915 mm |

Part frame, from the same faces. Thickness `T` is the outer-face Y span divided by `√2`. Station is `Z − T`. The file's own comments use that identity (`station + thickness = Z`). Move-derived thickness misses the comment by at most 0.0008 mm, and station misses it by at most 0.0012 mm.

| Layer | Machine Y bottom, top | Machine Z | Part station | Part thickness |
|---|---|---:|---:|---:|
| 1 | 0.090, 0.090 | 0.651 | 0.000 | 0.651 |
| 2 | 0.090, 0.895 | 1.301 | 0.000 | 1.301 |
| 3 | 0.090, 1.065 | 1.952 | 0.411 | 1.541 |
| 28 | 0.090, 3.360 | 18.215 | 15.196 | 3.019 |
| 146 | 0.090, 13.229 | 94.979 | 84.981 | 9.998 |

Layers 1 and 2 are the vertical toe at station 0. Their thickness is the layer's own Z, 0.651 mm and then 1.301 mm, still under the 1.5 mm toe. From station 0.2 onward, thickness is `1.5 + 0.1 · station`. A straight fit on those layers has slope 0.10000 mm of thickness per mm of station, which is 1.000 mm per 10 mm of travel. The largest miss against `1.5 + 0.1 · station` is 0.0004 mm. The last station is 84.981 mm and the last thickness is 9.998 mm. The spec length `(10 − 1.5) / 0.1` is 85 mm. The slope in the file is that slope.

Machine Z at the thick end is about 95 mm because `Z = y + z`, and `84.981 + 9.998 = 94.979`. Treating that belt coordinate as the ramp length mixes the along-belt position with the height. The width is the 36 mm X span. The physical ramp length is the 85 mm station run.

## Wall overlap and gyroid anchoring

Overlap uses both bead widths: `(w_a + w_b) / 2 − centerline distance`. A positive value means the envelopes intersect. A centerline test of 0.20 mm does not.

Adjacent parallel beads, spacing under 1.2 mm so opposite faces of a thick section are not paired: 614 pairs. Overlap minimum 0.2293 mm, median 0.2300 mm, maximum 0.2308 mm. That 0.230 mm is a feature of the approved coupon. A pair at 0.10 mm or at 0.40 mm fails a `0.230 ± 0.02` check.

Same-layer gyroid anchoring, separately: 786 chains. Every chain's closest approach to the inner wall has envelope overlap between 0.2297 mm and 0.2305 mm. The closest centerline gap is 0.620 mm, on a 0.707 mm gyroid bead against a 1.00 mm wall: `(0.707 + 1.00) / 2 − 0.620 = 0.230`. A 1.00 mm gyroid bead meets the wall at a 0.770 mm centerline gap and the same 0.230 mm overlap. Interior gyroid segments are far from the wall. The anchor is the chain's closest approach, not the median segment.

Adjacent-layer gyroid connectivity, separately, in machine XY: 6,996 sampled segments against the next sparse layer. Median envelope overlap 0.690 mm. 96.7% have positive overlap. The minimum is −3.77 mm, so some interior segments do not sit on a bead in the next layer. This is a geometric connectivity figure. It is not a physical bond. Phases 2 and 3 print the part.

## Gyroid equation, time-boxed

The comment says "zero isosurface" and that phase advances with physical layer height. The search used the part frame `x = X − 140`, `y = Y/√2`, `z = Z − Y/√2`, the standard gyroid and Schwarz P, periods 4, 6, 8 and 10 mm, independent phases `{0, π/2}` on each axis, rotations 0° and 45°, and scales `(1,1,1)`, `(1, √2, 1)` and `(1, 1, √2)`. Layers whose index is a multiple of 5 were held out. The best train median \|f\| is 0.717. The same coefficients on the held-out layers score 0.729, with a 90th percentile of 1.31. Points on the surface would score near 0. The original equation is not recovered. The search stops.

Phase 1 does not wait on that equation. The substitute, in the part frame:

`f = sin(kx) cos(ky) + sin(ky) cos(kz) + sin(kz) cos(kx)`, `k = 2π / 4.2`.

4.2 mm is the median spacing of gyroid chains on layer 36, which measures 4.175 mm. It is the manufacturing scale, not a recovered period. The z phase advances by `k · 0.46` each physical layer. Bead width follows the coupon, 0.70 mm on the early sparse layers and 1.00 mm from layer 36, at 60 mm/s. A 1.00 mm bead at 60 mm/s is 24.88 mm³/s. Chains are clipped inside the inner wall and each chain's closest approach overlaps that wall by `0.230 ± 0.02` mm. Adjacent layers must keep median envelope overlap at least 0.20 mm and a positive fraction of at least 0.90. The coupon measures 0.690 mm and 0.967. Grade those characteristics. Do not grade pointwise distance to the original polylines, and do not call the substitute the original gyroid.

## Profile that was commanded

V3 preamble, in order: `M201 X5000 Y5000 Z100 E5000`, `M203 X500 Y500 Z20 E60`, `M204 P10000 R1000 T10000`, `M205 X10 Y10 Z0.40 E2.50`, `PRINT_START`, `M104 S225`, `M109 S225`, `SET_PRESSURE_ADVANCE ADVANCE=0.05`, `M82`, then `M83`, fans `M106 S127` and `M106 P1 S63`, `G90`, `M83`, `M204 S4000`. Final extrusion mode is relative. Layer retract is 0.50 mm at 30 mm/s. The end retracts 1 mm, homes Y and X, and calls `PRINT_END`.

| Role | mm/s | Moves |
|---|---:|---:|
| Outer wall, belt edge | 20 | 290 |
| Outer wall, toe halves | 10 | 2 |
| Outer wall, sides and top | 35 | 435 |
| Inner wall | 35 | 595 |
| Gap infill | 60 | 140 |
| Gap splice | 10 | 2 |
| Gyroid | 60 | 14,181 |
| XY travel | 200 | 1,198 |
| Belt advance | 10 | 146 |

The appended Orca config block disagrees with this motion: it describes a 0.40 mm nozzle in one header field, speeds 26 and 42, a 0.32 mm layer cap, pressure advance off, retraction length 0, and flow ratios that are not in the E values. `;Dimension … 0.400` is the stale nozzle field. The motion is a 1.00 mm nozzle. `check_gcode.py` passes the file because a config block exists, `print_direction` is `toe_first`, and `slow_down_layer_time` is 4. It does not read a move.

## The 146 belt advances, and what R3 measures

`validation/belt_gcode_gate.py` was not modified. Every one of the 146 advances is in `phase0_correction_measurements.json` with its line number, the position before, the Z after, the feed, and whether R3 counts it. They are not 146 different motions.

| | All 146 |
|---|---|
| Position before | X = 140.000, Y = 0.090. No other XY occurs |
| Command | `G1 Z… F600`, so ΔX = 0 and ΔY = 0 |
| Feed | 600 mm/min, which is 10 mm/s |
| ΔZ | 0.650 to 0.651 mm after the first. The mean is 0.65054 mm |
| First | Line 43, `G1 Z0.651 F600`, before any extrusion. R3 does not count it |
| Second | Line 59, from Z 0.651 to 1.301. R3 counts it |
| Last | Line 34262, from Z 94.328 to 94.979. R3 counts it |
| Counted by R3 | 145 |

R3 measures a syntactic pattern: a `G0` or `G1` that contains a Z word and does not contain an X, Y, or E word, after the first model extrusion. It does not measure whether the gantry moved. Writing `X140 Y0.090` on that line with no change in X or Y satisfies the parser and leaves the nozzle stationary. That restatement is not an acceptable fix.

What the motion does on this printer: a Z word advances the belt. With X and Y unchanged the nozzle stays put, and plastic that is stuck to the belt slides under it. The rule's own note describes the v7 crash as a split travel whose corner let the nozzle descend through the model, and it tells the writer to combine XYZ. The ramp's advances are not that descent. They sit on the belt-face seam. They are still a stationary nozzle while the belt moves.

The bead is a line along X. Its half-extent along the belt is `(w/2)/√2`, because a machine-Y offset of `w/2` is that far along the belt at constant machine Z. A pure +Z move travels `ΔZ = 0.6505` mm in that direction. Contact lasts only for the half-width, then the nozzle is in air, because 0.6505 mm is longer than the half-width:

| Bead width | Along-belt half-width | Pure-Z contact |
|---|---:|---:|
| 0.780 mm | 0.276 mm | 0.276 mm |
| 1.000 mm | 0.354 mm | 0.354 mm |
| 1.288 mm | 0.455 mm | 0.455 mm |

That is drag through the belt-edge bead. A coupon that printed does not make the drag allowed. R3 is the right model of the stationary-nozzle move. The gate stays as it is.

## Belt-face chord

The advance that replaces all 146, including the six layers that have no later travel to fold into, is a real move along the belt-facing centerline. It is analysis only, written under `/tmp/vertexslice-phase0-rewrite/ramp_v3_belt_chord.gcode`. An earlier fold in `analyze_phase0_bundle.py` restated X and Y with a zero delta on those six layers. That restatement is rejected and is not this result.

For each bare `G1 Zz F600`, with the nozzle already at `(x, 0.090)` and `w` the local bead width:

`G1 X{x+w} Y0.090 Zz F600`

`G1 X{x} Y0.090 F600`

Y stays 0.090, so the layer change stays on the belt face and returns to the center before any extrusion. `|ΔX|` is the local bead width: minimum 0.780 mm, median 1.000 mm, maximum 1.288 mm. It is never zero. The seam of the extrusion stays at (140.000, 0.090). No travel is added on the top or the sides.

All 15,645 extrusion segments, including E and F, are identical. Maximum deviation of deposited paths is 0.

The chord does not reduce plastic contact. At w = 1.00 mm the path length is 1.193 mm and the portion inside the previous bead is 0.648 mm, against 0.354 mm for the pure Z move. At the narrowest bead the chord contact is 0.431 mm against 0.276 mm. The return is at the new Z, one layer step past the previous bead, so that return is beyond the previous bead's along-belt half-width. The chord removes the stationary nozzle. It does not claim a shorter drag. Phase 2 is the print that measures the drag.

Forced gate, slicer flag set to `orcaslicer`, same rule functions, gate file unchanged:

| Rule | V3 original | Chord copy |
|---|---|---|
| R3 no Z-only move | fail, 145 | pass |
| R1, R2, R4, R5, R6, R7, R9, R11 | pass | pass |
| R7 first-layer Y | [0.090, 0.090] | [0.090, 0.090] |
| R8 step versus 0.283 mm | warn, 0.651 | warn, 0.651 |

The command-line gate still returns `SLICER-SKIP` on both files, because the header does not say OrcaSlicer. That skip is not a pass. See the fail-closed design below.

## Travels against beads already deposited

A centerline crossing uses parameters in `(1e-4, 1−1e-4)`, so a travel that ends on a segment is not a crossing. On the last layer the top edge runs from (157.5, 13.229) to (122.5, 13.229). A travel from (140, 0.090) to the midpoint of that edge is not a proper crossing. A travel from (140, 0.090) to (140, 15.229), which goes 2 mm past the edge, is a proper crossing. The negative control is the second travel.

Against beads already deposited on the same layer, the ramp's travels classify as:

| Class | Count | What it hits |
|---|---:|---|
| Collinear overlap of the outer wall | 1 | Layer 1 belt-only return, lying on the toe bead |
| Swept nozzle on the outer wall | 464 | Interior of the travel within `0.5 + w/2` of an outer centerline |
| Swept nozzle on gyroid | 551 | Same test, gyroid already extruded |
| Centerline crossing of gyroid | 181 | Proper intersection of a travel with gyroid already extruded |
| Collinear overlap of gyroid | 1 | A retrace of a gyroid segment |

The 531 travels whose closest outer wall is inside the nozzle-plus-bead limit are all on the belt face, Y under 0.25 mm. None of them is the top edge. None of them is a side. Endpoint contact at the seam is the belt-face case, not a top-surface failure.

Previous-layer walls, in machine XY only: 1,193 of 2,971 travels come within `0.5 + w/2` of a wall from the layer below. Those walls are one belt step, 0.651 mm, away in Z. The bead's along-belt half-width is about 0.35 mm at w = 1, so the new plane is past that bead. An in-plane footprint overlap at the next Z is not, by itself, a collision.

## Fail-closed check for native G-code

Design only. `validation/belt_gcode_gate.py` is unchanged, and its command-line skip of an unrecognized header stays.

A native safety check fails closed:

- `detect_slicer()` returning unknown, a `SLICER-SKIP` exit, or a path that never called the R rules is a failure. It is not a passed safety check.
- The grader forces the slicer flag and calls the rule functions, and separately records that the command-line skip on this header is a fail for native output.
- A native emitter that omits validation does not get a pass by default.
- The production gate is not edited to do this. Orca files keep the behavior they have today.

## Feasibility

The native engine can reproduce the approved ramp's walls, solid fill, seam, speeds, and extrusion from the analytic solid above. The rebuilt centerlines are within 0.0011 mm. The gyroid is the stated substitute, graded on envelope overlap, flow, and containment. It should not be asked to copy the experimental insole. That file shows the same layer step and the same speed policy, and it also shows the defects listed above. A ramp that passes does not establish the insole. The insole is Phase 3, graded against the STL and the frozen gates, not against the experimental G-code.

Pure Python is enough for the ramp. The earlier micro-benchmark on this machine (450 gyroid grids, rectangular offsets, one plane test of the OrthoCAD fixture) still puts a vectorized insole in the seconds-to-tens-of-seconds range, and a Python loop over every triangle and every segment on every layer can reach the 260 s HTTP cutoff. That is an implementation risk. No insole was sliced here.

## Architecture

Unchanged by this update. `main` is still `97f117af1c`. The new handoff commit `e4e5776c` adds the reference archive and the extractor only.

`POST /v1/slice` and `/v1/slice/jobs` call `slice_stl`. ApexCore STL goes through `run_material_chain` to `slice_apexcore_g2b.py`, `postprocess_g2b.py`, `pullback_v2.py`, `topfix_apexcore.py`, and `check_gcode.py`. Orca stays that path. A package at `server/native_slicer/` is inside the existing `COPY server` in `Dockerfile.server`. `railway.json` does not need an edit for that location. A top-level package would not be copied. Requirements already pin NumPy, Shapely, Trimesh, Manifold3D, and FastAPI. No gyroid library is pinned. Shapely is enough for offsets. The gyroid has to be written. The native engine, when it is authorized, is an opt-in addition. It does not replace the Orca default.

## Conflicts with the spec

1. The bare `G1 Z` moves fail R3. R7 and R11 pass on the ramp. A plan that only checks R7 and R11 accepts the stationary-nozzle move. The belt-face chord passes R3 without a gate edit and without moving a bead. A zero-delta XY word does not.
2. The command-line gate skips this header. For native output that skip is a failure, by the fail-closed design above. The production gate is not edited, so Orca's skip behavior is unchanged.
3. R8 warns on a correct 0.46 mm belt step. Record the warning. Do not edit `Z_STEP_EXPECTED`.
4. The ramp's gyroid switch is the envelope crossing 3.02 mm. The width cap does not force it. "Not a universal 3 mm cutoff" remains right for an insole whose thickness varies across the foot. It is wrong if it is read as "this coupon does not switch near 3 mm."
5. Insole peak flow is 29.641 mm³/s, now measured. The ramp peak is 27.462. The 35 mm³/s figure is a ceiling the ramp never reaches.
6. The experimental insole's first layer fails R7 by 0.002 mm. Raising `FIRST_LAYER_Y_MAX` would be a gate change and is not authorized. A native insole that draws Y > 2 on layer 1 fails the frozen rule.
7. Config blocks, the `;Dimension … 0.400` field, and the 28m 29s footer are not the profile.

## Motion equivalence of the two repository copies

Public ramp SHA-256 `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`. Extracted V3 SHA-256 `7e2c14fab60ffc1e4c8213fa89a2fee3f204ea7ba14da446c7137cf452b4bbf9`. After comments are stripped, both files have 17,605 commands and those commands are identical, first mismatch none. The full text differs by one config-block note, where a personal name is replaced by the word Vertex. The pre-redaction hash `5ded7340…` is provenance in `REFERENCES.md`. Those bytes are not in the repository, so this phase did not recompute that hash and does not claim byte identity with it. The OrthoCAD sample STL is a different mesh and is not a stand-in for either file.

## Milestones

Phase 0 is this report: the mathematics, the belt-advance strategy, and the checks below. It is done when those exist. It does not prove a physical bond. Orca stays the production engine until Phase 6.

| Phase | What it is | What "done" means here |
|---|---|---|
| 0 | Validated math and checks | This document. No slicer, no gate edit, no print |
| 1 | Standalone native slicer | STL in, G-code out, deterministic, opt-in. Orca remains the default |
| 2 | Approved ramp | Reproduce the ramp and print it. Bonding, surface, and seam are judged on that print |
| 3 | Anatomical insole | Slice and print one complete insole. A ramp pass does not count |
| 4 | Hardness | All five levels, 14, 20, 26, 32, 38. Medium 26 first |
| 5 | Integration | Native beside Orca inside VertexSlice. Orca still the default |
| 6 | Qualification | Only then may Orca be replaced for ApexCore |

Phases 1 through 6 are the plan. This branch does not implement them.

## Acceptance checks

A later grader runs these without this script. Where the coupon and a gate disagree, the gate wins. Do not edit a gate to make a file pass. Area is `A = h(w − h) + π h²/4` with `h = 0.46`. Filament area is `π (1.75/2)² = 2.40528` mm². `Q = A · speed`, speed in mm/s, Q in mm³/s.

Worked flows at 60 mm/s:

| Width | A, mm² | Q, mm³/s | Against 27.50 | Against 35 |
|---|---:|---:|---|---|
| 1.000 | 0.41459 | 24.875 | under | under |
| 1.09372, the ramp peak | 0.45770 | 27.462 | under | under |
| 1.200 | 0.50659 | 30.395 | over | under |
| 1.3668 | 0.58332 | 34.999 | over | under |
| 1.400 | 0.59859 | 35.915 | over | over |
| 2.000 | 0.87459 | 52.475 | over | over |

### Ramp reproduction (Phase 2)

Motion reference: extracted V3 `7e2c14fa…bbf9` or the public ramp `34250547…2afa`. Refuse to grade if the hash does not match. Their commands are the same 17,605 lines.

Synthetic solid, object millimetres, then one application of `X = x + 140`, `Y = √2 · z`, `Z = y + z`. `x` from −18 to 18. `y` from 0 to 95. For `0 ≤ y ≤ 85`, `0 ≤ z ≤ 1.5 + 0.1·y`. For `85 < y ≤ 95`, `0 ≤ z ≤ 95 − y`. Belt centerline pinned at Y = 0.090. Width is 36 mm. Slope length is 85 mm.

| Check | Threshold | Method | Reference | Negative control |
|---|---|---|---|---|
| Layer height | `Z_i = round(i · √2 · 0.46, 3)`, error 0 at 3 decimals. Last Z 94.979 | Modal Z | The 146 planes | A 0.20 mm vertical step, which is the R8 constant, fails this and only warns under R8 |
| Extrusion width | Face span 36.00 ± 0.02 mm. Section within 0.02 mm of the `n` / `w` rule. Transition at thickness 3.02 ± 0.05 mm | Outer faces, centerline ± `w/2` | Rebuilt ramp, miss 0.0011 mm | Map applied twice: belt-edge Y leaves 0.090 ± 0.02 |
| Volumetric flow | `Q ≤ 27.50` on the ramp and `Q ≤ 35` in any case. Formula above | Per extruding move | Peak 27.462 at w = 1.09372 | w = 1.20 at 60 mm/s is 30.40 and fails 27.50. w = 1.40 at 60 mm/s is 35.92 and fails 35 |
| Gyroid connectivity | Each chain overlaps the inner wall by 0.230 ± 0.02 mm. Adjacent-layer median overlap ≥ 0.20 mm and positive fraction ≥ 0.90 | Both widths. Chain closest approach, and the next layer, separately | 786 chains at 0.230. Adjacent median 0.690, fraction 0.967 | A chain stopped 1 mm inside the inner centerline has negative overlap. A phase that does not advance drops the adjacent fraction |
| Surface containment | No travel has an interior swept hit or a proper crossing of an already deposited outer wall on the top or a side. Belt-face contact, Y under 0.25, is the seam and is allowed. A travel that only ends on an edge is not a crossing | Deposition order, nozzle radius 0.5 mm, parameters in `(1e-4, 1−1e-4)` | 531 outer contacts, all on the belt. Top 0, side 0 | Travel from (140, 0.090) to (140, top Y + 2). It crosses the top edge. Ending on the midpoint does not, and must not be used as the control |
| Interlayer bond | Not proved here. The geometric stand-in is the adjacent-layer overlap row. The print is Phase 2 | Print | The approved coupon | A Phase 0 script that reports "bonded" without a print fails this row |
| Seam | Every outer loop starts and ends within 0.02 mm of (140, 0.090). No outer start is within 0.05 mm of that layer's top edge | First and last outer extrusion | All 146 loops | A seam on the top edge fails |
| Wall overlap | `(w_a+w_b)/2 − spacing = 0.230 ± 0.02` on adjacent parallel beads | Machine metric, spacing under 1.2 mm | 614 pairs, 0.2293 to 0.2308 | A pair at 0.10 mm, and a pair at 0.40 mm |
| Belt advance | Every Z-bearing move has `\|ΔX\|` or `\|ΔY\|` at least the local bead width, Y of that move is 0.090 ± 0.02, and the extrusion that follows still starts at (140, 0.090). Deposited-path deviation 0 | Forced R3, plus the delta test | Chord copy: min \|ΔX\| 0.780, deviation 0 | A `G1 Z` fails R3. A `G1 X140 Y0.090 Z…` with zero delta passes the parser and fails the delta test |
| Speeds | Belt outer 20, other walls 35, gyroid and gap 60, travel 200, belt feed 10. Toe and splice may be 10 | F/60 | The commanded table | V2's 18 mm/s walls |
| `efix` | Pure X and pure Y of equal width agree in E/L within 0.1% | Direct | The ramp | `efix` on a correct file cuts pure-Y E/L by about `1/√2` |
| Narrow beads | `w < 0.46` is reported and is not passed by the wide formula | Width tag | The ramp has 0 | A move tagged w = 0.30 |
| Fail closed | Unrecognized slicer or skipped validation is a fail | Forced rules, and the CLI result recorded separately | CLI skip on this header | Reporting `SLICER-SKIP` as a pass |
| Determinism | Two cold runs are byte-identical | Diff | — | — |

### Full insole (Phase 3)

These are separate. Passing the ramp table does not pass this table.

| Check | Threshold | Method | Reference | Negative control |
|---|---|---|---|---|
| Identity | The mesh is `ApexCore_Single_Insole.stl`, SHA-256 `8eabb8d5…` | Hash | The repository STL | The OrthoCAD sample STL, which is a different mesh |
| Exterior | Outer bead face within 0.30 mm of the mesh on the belt map used in the findings, width centered at X = 140. Report the residual distribution. 0.02 mm is not claimed | Sampled distance, with the half-bead inset | The STL, not the experimental G-code | Matching the experimental G-code's 1,652 outer crossings is a failure |
| First layer | Forced R7 passes, Y in `[0, 2.0]` | Frozen gate | R7 | The experimental first layer reaches Y = 2.002 and fails. Do not raise the limit |
| Belt and gantry | Forced R3 and R11 pass. The advance is the belt-face chord where the section still has a belt edge. Where the 45 degree plane has left the belt, do not invent a Y = 0.090 edge | Frozen gate | R3, R11 | The experimental file's 346 bare Z moves |
| Flow | `Q ≤ 35`. Report anything over 27.50. The ramp's 27.50 ceiling is not the insole ceiling | The formula above | Absolute ceiling 35 | w = 1.40 at 60 mm/s, Q = 35.92 |
| Narrow beads | `w < 0.46` does not silently use the wide formula | Width tag | The experimental file has 19,351. Copying them is not a pass | Those 19,351 moves |
| Holes and islands | No extrusion centerline enters a hole. Islands are separate loops | Polygon test | A 5 mm hole | A bead through the hole |
| Hardness | Phase 4, not this table. Densities 14, 20, 26, 32, 38, medium 26 first | Profile | `apex_insole_densities.py` | Grading all five from a single 26% ramp |

## Open points, not Phase 0 blockers

1. The original gyroid equation was not recovered. The substitute and the overlap checks above are what Phase 1 implements. The generator is not in the repository history.
2. What to extrude when `w < 0.46`. The insole emits those beads and they do not follow the wide formula. Copying them is not authorized. The ramp does not need an answer.
3. R7 on this insole mesh. The experimental first layer reaches Y = 2.002. The rule stands. Phase 3 reports that. It does not edit the gate.
4. `PRINT_START` is a macro call. The deployed image was not pulled.

Phase 0 stops here. The mathematics, the belt-face advance, and the checks are in this file. No slicer was written, no gate was edited, and nothing was printed.

## Reproduce

```sh
python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references
python3 experiments/native_slicer_handoff/analyze_phase0_bundle.py
python3 experiments/native_slicer_handoff/analyze_phase0_corrections.py
python3 validation/belt_gcode_gate.py experiments/native_slicer_handoff/references/approved_ramp_v3.gcode
```

The corrections script writes `phase0_correction_measurements.json` beside itself, including all 146 belt advances, and writes the chord G-code only under `/tmp`. It does not modify the references or the gates. The gate command above is the skipping pass. Forced results are in the corrections JSON under `chord`. No server test and no full suite were run. Nothing was printed.
