# Native slicer reference analysis (Phase 0)

The approved test piece is a 36 mm wide wedge. It starts about 1.5 mm thick and rises to about 10 mm over 85 mm, with a 45 degree cut at the back. The seam sits in the middle of the face that rides on the belt. Thin sections are solid. Thicker sections use two walls and a gyroid fill. This phase only measured files. It did not change the slicer, and it did not send anything to a printer.

All five reference files are now in the branch. Their checksums match the manifest. The public ramp and the extracted V3 ramp have the same 17,605 machine commands. V2 is the same path with slower speeds. The Cura file is a different object at a 0.6 mm layer height; V3 copied its speed targets, not its toolpath. The experimental insole is not an approved print. It follows the same belt step and the same wide-bead formula in most places, and it also contains narrow beads, travels across the outer wall, and a first layer that fails an existing safety check.

The outer shape of the ramp can be rebuilt from the rules below. The largest miss against the file is 0.0011 mm. The gyroid formula is still unknown. A belt advance that puts X, Y, and Z on one line passes every existing safety rule that the bare `G1 Z` move fails, and it does not move any extruded bead. That was checked on a copy under `/tmp`. No safety rule was edited. The native engine is not started.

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
| 146 bare `G1 Z` advances fail R3; a combined XYZ form passes R3, R7, and R11 with extrusion unchanged | Known | Forced gate run, before and after, on a `/tmp` copy |
| Cura speed targets that V3 states (belt 20, other outer 35, infill 60, travel 200) | Known | Counted from Cura motion, including standalone `G1 F` lines |
| Generator source | Unknown | Not in this tree and not in `git log -S` across all history |
| Gyroid equation | Unknown | Textbook surface still misses the V3 points. The insole file has no equation |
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

The gyroid comment says "zero isosurface" and that phase advances with physical layer height. On 5,576 thick-layer midpoints the usual `sin·cos` and `sin·sin` surfaces, periods 4 to 10 mm, still have a best median absolute value of 0.54. Points on the surface would sit near 0. The equation remains unknown. Chains do not meet the inner wall: the nearest endpoint on the ramp is 0.62 mm from the inner centerline.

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

## Coordinated belt advance

`validation/belt_gcode_gate.py` was not modified. As a command-line run, both the original and the rewritten file are detected as `unknown` and return `SLICER-SKIP`, because the header does not say OrcaSlicer. The results below force the slicer flag to `orcaslicer` and call the same rule functions. A skip is not a pass.

R3 counts a move that contains Z and does not contain X, Y, or E, after the first extrusion. The ramp has 145 such moves. The rule text says the v7 crash was a split Z/XY travel, whose corner let the nozzle descend through the model, and tells the writer to use one combined XYZ layer change. R7 is the first model layer's Y in `[0, 2.0]`. R11 is gantry Y at or above −0.05 mm. Neither one is the Z-only rule. On the original ramp R7 and R11 already pass. R3 does not. R8 warns because 0.651 mm is not the 0.283 mm constant baked in for a 0.2 mm layer. That warning is expected and is not a failure.

The rewrite, applied only to a copy in `/tmp`:

- If a non-extruding XY move occurs before the next extrusion, replace the bare `G1 Z… F600` and that XY line with one `G1 X… Y… Z… F600`. The belt feed stays 10 mm/s. The XY endpoint does not move.
- If the next motion is already an extrusion at the current point, restate the current X and Y on the Z line. Feed stays 600.

Result on V3: 140 advances fold into a real diagonal (median XY length 1.71 mm, maximum 4.27 mm). 6 advances, the first six layers, restate X = 140 and Y = 0.090, so their geometric path is the same as the bare Z move. Those six have no second leg, so there is no split corner to remove, and a Y lift is not required. A lift above 2 mm on the way out of layer 1 would be scored by R7 and could fail it. None was added.

All 15,645 extrusion segments, including E and F, are identical before and after. Maximum deviation of deposited paths is 0. The seam stays at (140.000, 0.090).

| Rule | V3 original, forced | Coordinated copy, forced |
|---|---|---|
| R1 Z constant in a layer | pass | pass |
| R2 no negative Z | pass | pass |
| R3 no Z-only move | fail, 145 | pass |
| R4 Z on at most 3 moves | pass | pass |
| R5 extrusion has no Z | pass | pass |
| R6 Y-lift heuristic | pass | pass |
| R7 first-layer Y | pass, [0.090, 0.090] | pass, [0.090, 0.090] |
| R8 step versus 0.283 mm | warn, 0.651 | warn, 0.651 |
| R9 Z increases | pass | pass |
| R11 gantry Y | pass | pass |

The same rewrite on the insole copy folds all 347 advances, keeps every extrusion tuple, and clears R3. R7 still fails at Y = 2.002 because the first layer's wall is that tall. R11 still passes. The form generalizes. It does not waive a first layer that is itself over the R7 limit.

## Feasibility

The native engine can reproduce the approved ramp's walls, solid fill, seam, speeds, and extrusion from the analytic solid above. The rebuilt centerlines are within 0.0011 mm. It cannot yet claim the gyroid, because the equation is unknown. It should not be asked to copy the experimental insole. That file shows the same layer step, the same speed policy, placement at X = 140, and a half-millimetre width inset, and it also shows the defects listed above. A full insole is a later test of those rules against the STL, graded by exterior error and by the frozen gates, not by matching the experimental G-code.

Pure Python is enough for the ramp. The earlier micro-benchmark on this machine (450 gyroid grids, rectangular offsets, one plane test of the OrthoCAD fixture) still puts a vectorized insole in the seconds-to-tens-of-seconds range, and a Python loop over every triangle and every segment on every layer can reach the 260 s HTTP cutoff. That is an implementation risk. No insole was sliced here.

## Architecture

Unchanged by this update. `main` is still `97f117af1c`. The new handoff commit `e4e5776c` adds the reference archive and the extractor only.

`POST /v1/slice` and `/v1/slice/jobs` call `slice_stl`. ApexCore STL goes through `run_material_chain` to `slice_apexcore_g2b.py`, `postprocess_g2b.py`, `pullback_v2.py`, `topfix_apexcore.py`, and `check_gcode.py`. Orca stays that path. A package at `server/native_slicer/` is inside the existing `COPY server` in `Dockerfile.server`. `railway.json` does not need an edit for that location. A top-level package would not be copied. Requirements already pin NumPy, Shapely, Trimesh, Manifold3D, and FastAPI. No gyroid library is pinned. Shapely is enough for offsets. The gyroid has to be written. The native engine, when it is authorized, is an opt-in addition. It does not replace the Orca default.

## Conflicts with the spec

1. The bare `G1 Z` moves fail R3. R7 and R11 pass on the ramp. A plan that only checks R7 and R11 accepts the move the gate calls the v7 crash. The combined form above passes R3 without a gate edit and without moving a bead.
2. The command-line gate skips this header. A grader has to force the Orca flag. Preserving the gates includes preserving that skip until a later approved change.
3. R8 warns on a correct 0.46 mm belt step. Record the warning. Do not edit `Z_STEP_EXPECTED`.
4. The ramp's gyroid switch is the envelope crossing 3.02 mm. The width cap does not force it. "Not a universal 3 mm cutoff" remains right for an insole whose thickness varies across the foot. It is wrong if it is read as "this coupon does not switch near 3 mm."
5. Insole peak flow is 29.641 mm³/s, now measured. The ramp peak is 27.462. The 35 mm³/s figure is a ceiling the ramp never reaches.
6. The experimental insole's first layer fails R7 by 0.002 mm. Raising `FIRST_LAYER_Y_MAX` would be a gate change and is not authorized. A native insole that draws Y > 2 on layer 1 fails the frozen rule.
7. Config blocks, the `;Dimension … 0.400` field, and the 28m 29s footer are not the profile.

## Acceptance criteria for Phase 1

A later grader should run these without this script. Where the coupon and a gate disagree, the gate wins. Do not edit a gate to make a file pass.

Motion reference: either extracted V3, SHA-256 `7e2c14fa…bbf9`, or the public ramp, SHA-256 `34250547…2afa`. Refuse to grade if the chosen file's hash does not match. Their executable commands are the same 17,605 lines.

Synthetic solid, object millimetres, then one application of `X = x + 140`, `Y = √2 · z`, `Z = y + z`. `x` from −18 to 18. `y` from 0 to 95. For `0 ≤ y ≤ 85`, `0 ≤ z ≤ 1.5 + 0.1·y`. For `85 < y ≤ 95`, `0 ≤ z ≤ 95 − y`. Belt centerline pinned at Y = 0.090.

| Check | Pass | How |
|---|---|---|
| Layer planes | `Z_i = round(i · √2 · 0.46, 3)`, error 0 at 3 decimals. Last Z 94.979 if the solid ends at `y + z = 95` | Modal Z or `;Z:` |
| Exterior | Outer face span 36.00 ± 0.02 mm, center 140.00 ± 0.02. Face = centerline ± `w/2` | Outer-wall moves |
| Belt centerline | Y = 0.090 ± 0.001 on the outer belt edge | Horizontal outer moves at the layer's minimum Y |
| Rebuilt section | Width, top Y, and side X within 0.02 mm of the `n` / `w` rule in the geometry section. The file itself is within 0.0011 mm | Same rule, independent implementation |
| Transition | Two 1.00 ± 0.02 mm walls and gyroid begin when envelope thickness crosses 3.02 ± 0.05 mm | Face span / √2 |
| Seam | Every outer loop starts and ends within 0.02 mm of (140, 0.090). No outer start lies within 0.05 mm of that layer's top edge | First and last outer extrusion |
| Top and outer travel | No travel properly intersects an outer-wall extrusion. Parameters in `(1e-4, 1−1e-4)`. Endpoint contact at the seam is not an intersection | Segment test. The ramp has 0 |
| Inner travel | No travel properly intersects an inner wall either | The ramp has 238, all on the belt-side inner edge. The candidate must have 0. Do not copy the 238 |
| Overlap | `(w_a + w_b) / 2 − distance = 0.230 ± 0.02` mm on stacked beads, all four sides | Machine X,Y |
| Extrusion | For `w ≥ 0.46`, relative error of `E` against `L · A / filament_area` under `1e-4`. `A = 0.46·(w−0.46) + π·0.46²/4`. Filament area `π·(1.75/2)²` | Direct. Ramp max is 8.1×10⁻⁶ |
| Narrow beads | A move with `w < 0.46` is reported and is not given a pass from the formula above. The ramp has 0 | Width tag |
| Flow | `Q = (E/L) · filament_area · (F/60) ≤ 27.50` mm³/s on this ramp, and `≤ 35` in any case | Per extruding move. Ramp peak 27.462 |
| Speeds | Belt outer 20, other outer and inner 35, gyroid and gap 60, XY travel 200, belt feed 10. Toe and the short splice may be 10 | F/60. V2's 18 mm/s walls fail this |
| `efix` | Pure X and pure Y of equal width have equal E within 0.1% | The ramp matches. `efix` would cut the Y rate by about `1/√2` |
| R3 | Zero Z-only `G0`/`G1` during model motion | `GcodeValidator` with the slicer flag forced to `orcaslicer`, then `check_no_z_only`. The command-line skip is not the result |
| R7, R11, R1, R2, R4, R9 | Pass | Same forced run. R7 limits are Y in `[0, 2.0]`. R11 limit is `Y ≥ -0.05` |
| R8 | Warning expected, not a failure | Step about 0.651 versus 0.283 |
| R5, R6 | Not failures. R5 warns rather than fails. R6 never fails | Same forced run |
| Deposited path if a reference diff is used | XY extrusion segments within 0.02 mm of the reference, E within 0.001 mm or 0.01%, whichever is larger | The coordinated copy of V3 has deviation 0 and is not itself the required output format |
| Determinism | Two cold runs of the same solid are byte-identical | Diff |
| Time | Report the integral of distance over F. Do not fail a candidate for disagreeing with the 28m 29s footer | V3 coast 15.09 min. V2 coast 28.39 min |

The insole G-code is not a pass target. A later insole test, when authorized, uses `ApexCore_Single_Insole.stl` (SHA-256 `8eabb8d5…`) and the frozen gates. Exterior error is measured from the outer bead face to that mesh under the belt map, with width centered at X = 140. Matching the experimental G-code's narrow beads, its 1,652 outer crossings, or its R7 failure is a failure of the candidate.

Negative controls. Each must fail the named check. Do not loosen the check.

1. One inserted `G1 Z… F600` between two layers. Forced R3 fails.
2. A travel from (140, 0.090) to the midpoint of the top outer edge. The outer-travel test fails.
3. The solid mirrored in `x` with no mirror step in the emitter. The longer side stays on the modeled side.
4. A move tagged `w = 0.30`. It is not scored with the `w ≥ 0.46` formula.
5. The belt map applied twice. Belt-edge Y leaves `0.090 ± 0.02`.
6. `efix` applied to an already correct file. Pure Y `E/L` falls by about `1/√2` relative to pure X.
7. V2's feed words on the V3 path. The 18 mm/s walls fail the speed check. Geometry would still match, which is why the speed check has to be separate.
8. A bead of width 1.40 mm at 60 mm/s. `Q` is about 34 mm³/s. The ramp ceiling of 27.50 fails it. A bead of width 2.0 mm at 60 mm/s exceeds 35.
9. A file whose header does not say OrcaSlicer. The command-line gate skips it. The forced rules still run. A skip must not be reported as a pass.
10. The experimental insole's first layer, Y max 2.002. Forced R7 fails. Raising the 2.0 mm constant is not an allowed fix.
11. A 5 mm hole through a thick block. No extrusion centerline enters the hole.

Gyroid checks wait on an equation. Until then, grade only that sparse infill exists above the 3.02 mm envelope, stays inside the inner wall, and does not cross the outer wall. Do not grade it as the original gyroid. The ramp's section fill fraction runs from about 0.07 to 0.38. The comment's 26% is a nominal bulk figure, not a per-layer target.

## Remaining blockers

1. The gyroid equation. Two surfaces and a range of periods do not fit. The generator is not in the repository history (`git log -S CUSTOM_GYROID` and `PHYSICAL_RAMP_STATION` hit only the handoff and the public ramp).
2. What to extrude when `w < 0.46`. The insole emits those beads and they do not follow the wide formula. Copying them is not authorized.
3. R7 on a real toe. This mesh's first layer reaches Y = 2.002 and fails the frozen rule by 0.002 mm. The rule stands. Phase 1 has to report that if it slices this STL, not edit the gate.
4. `PRINT_START` is undefined in the files. The deployed image was not pulled.

The coordinated advance is not a blocker. A form exists that passes the forced rules on the ramp, leaves every extruded segment where it is, and keeps the seam on the belt center. Phase 1 is not authorized by that finding.

## Reproduce

```sh
python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references
python3 experiments/native_slicer_handoff/analyze_phase0_bundle.py
python3 validation/belt_gcode_gate.py experiments/native_slicer_handoff/references/approved_ramp_v3.gcode
```

The bundle script writes `/tmp/vertexslice-phase0-summary.json` and the rewritten copies under `/tmp/vertexslice-phase0-rewrite/`. It does not modify the references or the gates. The gate command above is the skipping pass. Forced results are in the JSON under `gates`. No server test and no full suite were run. Nothing was printed.
