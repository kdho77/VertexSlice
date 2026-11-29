# Phase 0 independent grade

Graded commit: `876a6183ccee97c10b3cde2ceec84436f86d9e8f` on PR #59. Base: `native-slicer-handoff` at `e4e5776c`. This grade was recomputed from the extracted references and the public ramp. It does not import the Phase 0 analysis scripts. Phase 1 is not authorized.

## Summary

Phase 0 does not satisfy Kendon's five remaining requirements. Requirements 1 and 5 fail. Requirements 2, 3, and 4 pass. The failure that blocks Phase 1 is mechanical clearance of the belt advance.

The proposed move is `G1 X{x+w} Y0.090 Zz F600`, then `G1 X{x} Y0.090 F600`. It does move the nozzle, so a forced R3 check can pass. It does not clear the plastic already on the belt. On all 145 advances that have a bead under the nozzle, the nozzle stays inside that bead for longer than it would on a pure Z move. The X motion runs along the bead. It is not a move off the bead. At a 1.00 mm bead the chord contact is 0.648 mm and the pure-Z contact is 0.354 mm, which matches the report. Across the file the chord contact is 0.430 to 1.011 mm.

The gyroid substitute is a real gyroid, the wall-overlap test matches the coupon, and the ramp's travels do not cross the top or the sides. The acceptance table still passes defective motion, because it never measures clearance, and because a travel that starts on the belt and crosses the top is counted as a belt contact.

## How this was measured

```sh
python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references
python3 experiments/native_slicer_handoff/grader/grade_phase0.py
python3 validation/belt_gcode_gate.py experiments/native_slicer_handoff/references/approved_ramp_v3.gcode
```

The extractor verified the archive and all five files. Recomputed SHA-256 values match `REFERENCES.md`: V3 `7e2c14fa…bbf9`, STL `8eabb8d5…8649`, insole G-code `59885df7…d508`, Cura `3e544589…c59a`, V2 `95994d1a…ab15`. The public ramp is `34250547…2afa`. After comments are stripped, both V3 copies have 17,605 commands and those commands are identical. V2 differs in 16,986 feed words and in no coordinate or extrusion word.

Belt kinematics used here: machine `Y = √2 · z_height`, machine `Z = y_along + z_height`. A bead of width `w` running along X extends `(w/2)/√2` along the belt. The chord path length inside that extent is `hypot(w, ΔZ) · min(1, half/ΔZ)`. Nozzle radius is 0.5 mm. Overlap is `(w_a + w_b) / 2 − centerline distance`.

## 1. Coordinated advancement — FAIL

Measured contact is longer than pure Z on 145 of 146 advances. One advance, line 43, happens before any extrusion, so there is no bead to clear. The other 145 do not clear.

| | This grade | Phase 0 report |
|---|---:|---:|
| Advances | 146, all at X = 140, Y = 0.090, F600 | 146, same place and feed |
| Counted by R3 | 145 | 145 |
| Chord contact at w = 1.00 | 0.648 mm | 0.648 mm |
| Pure-Z contact at w = 1.00 | 0.354 mm | 0.354 mm |
| Chord contact, all 145 beads | 0.430 to 1.011 mm, median 0.648 mm | three sample widths only |
| Pure-Z contact, all 145 beads | 0.276 to 0.455 mm, median 0.354 mm | 0.276, 0.354, 0.455 at the sample widths |
| Advances with clearance throughout | 1 (no prior bead) | not shown per advance |

The X move is parallel to the belt-edge bead. On all 145 advances the chord's X span sits inside that bead's X span. For any positive width the chord contact is the pure-Z contact multiplied by `hypot(w, ΔZ) / ΔZ`, which is greater than 1. Adding X lengthens the path inside the plastic. It satisfies the R3 pattern. It is not a clearing motion.

The return is at the new Z. The nozzle center is past the bead's along-belt half-width on all 145 returns (gap +0.195 to +0.375 mm). With the 0.5 mm nozzle radius included, the return still intersects the bead on all 145 (gap −0.305 to −0.125 mm). Clearance fails on the outbound move even if the nozzle is treated as a point.

Layers 1 through 6 have no travel between the Z word and the next extrusion. Those are the six layers the report could not fold into a later travel. They are also the widest beads. Their chord contact is 0.564, 0.687, 0.897, 0.952, and 1.011 mm on layers 2 through 6. Layer 1 has no prior bead. The chord does not clear them.

Every advance is listed at the end of this file. Rounded to 0.001 mm. None of advances 2 through 146 has a zero in the chord-contact column.

## 2. Gyroid — PASS

`f = sin(kx) cos(ky) + sin(ky) cos(kz) + sin(kz) cos(kx)` with `k = 2π / 4.2` is the standard gyroid, scaled to a 4.2 mm period. The phase step `k · 0.46` is 0.688 rad per 0.46 mm of height. That is the field's own height argument, not a second offset. Evaluated at the true part coordinates, the formula is a gyroid.

A repeat of the stated search (periods 4, 6, 8, 10 mm, phases `{0, π/2}`, rotations 0° and 45°, the three scales, gyroid and Schwarz P, layers whose index is a multiple of 5 held out) gives held-out median `|f|` 0.729 and 90th percentile 1.311. The report says 0.73. The original equation is not recovered. The substitute, scored on the ramp's gyroid midpoints, has median `|f|` 0.763. It is not a pointwise copy of those polylines, and this grade does not require that.

Chain spacing is not one period. Layer 36 median gap is 4.175 mm (report 4.175). Layer 100 is 4.662 mm. Layer 146 is 5.017 mm. `k = 2π / 4.2` matches the layer-36 scale. The criteria do not grade period. That matches the decision not to wait on the original equation.

The wall criterion measures the coupon. All 786 chains overlap the inner wall by 0.22973 to 0.23053 mm, inside `0.230 ± 0.02`. The closest centerline is 0.620 mm, so a 0.20 mm centerline test would reject the coupon. The report's range is 0.2297 to 0.2305 mm.

The adjacent-layer criterion measures the same quantity the coupon was measured with: envelope overlap against the next sparse layer. This grade: 6,996 samples, median 0.690 mm, positive fraction 0.967, minimum −3.768 mm. The report: median 0.690 mm, 96.7%, minimum −3.77 mm. The floors `≥ 0.20` and `≥ 0.90` are below the coupon. A pattern at 0.21 mm and 0.90 still passes. That hole is under requirement 5. The floors are minimums. They are not a claim that the coupon's median is 0.20 mm.

At fixed machine Y the next layer does not change height. Along-belt position increases by 0.651 mm. An implementer who adds `k · 0.46` per layer index, while leaving height fixed, would phase the field on the wrong axis. Evaluating `f` at the true `(x, y_along, z_height)` does not do that. The overlap test would score the printed result either way.

## 3. Bonding — PASS

Wall pairs, gyroid chains, and adjacent-layer samples are separate measurements. Phase 0 does not say the part is bonded. The sentences that use the word say the opposite: the geometric figure is not a physical bond, and a script that reports "bonded" without a print fails the acceptance row.

| Measurement | This grade | Report |
|---|---|---|
| Adjacent wall pairs, spacing under 1.2 mm | 614 pairs, overlap 0.22925 to 0.23080 mm, median 0.23000 mm | 614, 0.2293 to 0.2308 mm, median 0.230 mm |
| Gyroid chains, closest approach to the inner wall | 786 chains, 0.22973 to 0.23053 mm | 786, 0.2297 to 0.2305 mm |
| Adjacent-layer gyroid samples | 6,996; median 0.6896 mm; 96.74% positive; minimum −3.7676 mm | 6,996; 0.690 mm; 96.7%; −3.77 mm |

Machine centerline spacing and physical distance are the same number. The largest difference on the 614 pairs is 1e-16 mm. The 0.230 mm overlap is a real millimetre in the machine metric `(w_a + w_b) / 2 − spacing`. The −3.77 mm minimum is a miss between some interior segments and the next layer. It is not a bond.

## 4. Surface protection — PASS

The ramp's travels do not cross the top or a side. Layer changes sit on the belt face.

Swept-nozzle test, radius 0.5 mm, deposition order, 0.15 mm trimmed off each end of a travel. Counts match the report:

| Class | This grade | Report |
|---|---:|---:|
| Collinear overlap of the outer wall | 1 | 1 |
| Swept nozzle on the outer wall | 464 | 464 |
| Swept nozzle on gyroid | 551 | 551 |
| Proper crossing of gyroid | 181 | 181 |
| Collinear overlap of gyroid | 1 | 1 |
| Outer-wall contacts on the belt, Y under 0.25 | 531 | 531 |
| Outer-wall contacts on the top | 0 | 0 |
| Outer-wall contacts on a side | 0 | 0 |
| Previous-layer in-plane approaches | 1,193 | 1,193 |

A second pass checked every already deposited outer wall, not only the closest one. Top contacts 0. Side contacts 0.

The last layer's top edge runs from (157.5, 13.229) to (122.5, 13.229).

| Travel | Proper crossing |
|---|---|
| (140, 0.090) to the midpoint (140, 13.229) | no |
| (140, 0.090) to (140, 15.229), which is top + 2 | yes |

Ending on the edge does not count as a proper crossing. The same travel, with 0.15 mm trimmed from the end, comes within 0.15 mm of the top edge. The swept limit at a 1.00 mm bead is 1.00 mm, so that travel would be a swept hit if it were in the file. It is not in the ramp. The negative control that crosses is the one that goes 2 mm past the edge.

All 146 advances are at Y = 0.090, which is the belt-facing center, and the following extrusion still starts at (140, 0.090) on the original file. Layers 2 through 146 start and end the outer loop there, more than 0.05 mm off that layer's top edge. Layer 1 is a single bead at Y = 0.090, so its top edge and its belt edge are the same line. That start is the belt seam.

## 5. Independent validation — FAIL

The checks are separate from any slicer implementation: they read coordinates, widths, and the gate's rule functions. Ramp rows and insole rows are separate tables. A ramp pass does not satisfy the insole identity hash `8eabb8d5…`. The 0.230 mm wall test is the machine-metric overlap above, and the measured pairs sit on it.

Several stated negative controls are rejected. These do not pass:

| Defect | Result |
|---|---|
| Layer step 0.20 mm | Fails `Z = round(i · √2 · 0.46, 3)`. R8 only warns. The acceptance row fails it. |
| Belt map applied twice | Belt-edge Y becomes 0.127 mm, outside 0.090 ± 0.02. |
| w = 1.20 at 60 mm/s | 30.395 mm³/s. Fails the ramp ceiling 27.50. |
| w = 1.40 at 60 mm/s, h = 0.46 | Area `A = h(w−h) + π h²/4` = 0.59859 mm². Flow 35.915 mm³/s. Fails the ceiling 35 on both tables. |
| Chain stopped 1 mm inside the inner centerline | Overlap is negative. Fails 0.230 ± 0.02. |
| Adjacent positive fraction 0.50 | Fails the 0.90 floor. |
| Travel to Y = top + 2, tested as a crossing of the top edge | Proper crossing is true, so the crossing control fails the file. |
| Travel that only ends on the top edge | Proper crossing is false. It does not count. |
| A script that reports bonded with no print | Fails the interlayer row. |
| Seam on the top edge | Fails the seam row. |
| Wall overlap 0.10 mm, and 0.40 mm | Both outside 0.230 ± 0.02. |
| Bare `G1 Z`, Orca header forced | R3 fails. 145 moves. |
| `G1 X140 Y0.090 Z` with zero delta | R3 passes, because X and Y words are present. The delta test fails all 145 moves. The file does not pass the suite. |
| V2 feed 18 mm/s | Not 20 or 35. V2's feed histogram is 18 mm/s on 15,641 moves. |
| Pure-Y extrusion scaled by `1/√2` | Ratio 0.707, outside 0.1%. The ramp's own pure-X and pure-Y E/L both match the wide-bead formula within 0.001%. |
| Width tag 0.30 mm | Below 0.46. The wide formula does not pass it. The ramp has 0 such moves. |
| Harness reports `SLICER-SKIP` as a pass, or never calls the rules | The written rule fails that harness. |
| Wrong STL hash, 1,652 outer crossings copied, a bead through a 5 mm hole, one 26% file graded as all five densities, narrow beads passed by the wide formula | Each fails its insole row. |

The experimental insole, remeasured, matches the report and fails the frozen gate: 346 bare Z moves after the first extrusion, first-layer Y from 0.090 to 2.002, forced R3 and R7 fail, 19,351 widths under 0.46 mm, 156,024 wider moves of which 29 miss the wide formula by more than 0.1%, peak flow 29.641 mm³/s, 51 moves over 27.50, 1,652 outer crossings and 1,635 inner crossings. R11 is not in the fail list. R8 warns.

These defective cases still pass a check that the report states:

1. **The belt-face chord.** With an Orca header, forced R3, R7, and R11 pass. R8 warns, which is the same warning as the original 0.651 mm step against the frozen 0.283 mm. Emitted `|ΔX|` is within 0.00050 mm of the local width; that is one G-code digit, from writing three decimal places. Y stays 0.090. Clearance fails on 145 advances, and no acceptance row measures clearance. The stated motion suite passes this file.
2. **The production gate's exit code.** `python3 validation/belt_gcode_gate.py` on the public ramp returns exit code 0 and prints `SLICER-SKIP`. The header is not Orca. The written rule says that skip is a fail. The command that exists today treats it as a pass. The gate file was not modified, which is what Phase 0 required, and the executable result is still a pass.
3. **A travel to Y = top + 2 before that layer's wall is drawn.** Deposition order sees no outer wall yet. The class is `clear`. The surface row passes it.
4. **The same travel after the outer walls exist.** It properly crosses the top edge, and the class is `centerline_crossing|Outer wall`. The closest-wall band, which is how the report got "top 0, side 0", labels it belt, because the travel starts on the belt edge. A check that only reads that band passes the file. The ramp itself has no such travel: its own top count stays 0 even when every wall is checked.
5. **Adjacent-layer median 0.21 mm and positive fraction 0.90.** Both floors pass. The coupon is 0.690 mm and 0.967. A gyroid that does not touch the wall does not pass. This weaker one does.

Determinism has no file to fail. There is no slicer run to repeat. That row does not pass a defective file, and it also does not test one.

## Production boundary — confirmed

`git diff --name-only e4e5776c03046707ebe244f60ee11221abad12d2 876a6183ccee97c10b3cde2ceec84436f86d9e8f` lists eight files, all under `experiments/native_slicer_handoff/`: the analysis, three scripts, two JSON files, the manifest, and `IMPLEMENTATION_SPEC.md`. No path under `server/`, `validation/`, `src/`, and no `Dockerfile` or `railway.json`. Orca is unchanged.

PR #59 is open and not merged. `876a618` is not an ancestor of this grader branch. The Phase 0 scripts contain no printer upload. This grade ran the gate read-only and did not pass `--upload`. No printer command was sent.

## Engineering blocker

The blocker is the belt advance. The chord removes the stationary nozzle and can pass R3, and it increases contact with the previous bead on every advance that has plastic there. The six layers with no later travel are the wide toe layers, and their contact is the longest. Clearance is not an acceptance row, so the file that fails clearance still passes the stated checks.

This grade does not propose a different move. Phase 1 is not authorized.

## Measured contact for all 146 advances

Bead width is the belt-edge outer wall the nozzle is leaving. Chord contact uses that width and the proposed `ΔX` of the same width. The return nozzle gap subtracts the 0.5 mm nozzle radius from the along-belt gap at the new Z. Advance 1 has no prior bead.

| # | Line | Bead mm | ΔZ mm | Pure-Z contact mm | Chord contact mm | Return center gap mm | Return nozzle gap mm | No later travel | Clears |
|---:|---:|---:|---:|---:|---:|---:|---:|:---:|:---:|
| 1 | 43 | — | — | — | — | — | — | yes | yes |
| 2 | 59 | 0.920 | 0.650 | 0.325 | 0.564 | 0.325 | -0.175 | yes | no |
| 3 | 81 | 1.035 | 0.651 | 0.366 | 0.687 | 0.285 | -0.215 | yes | no |
| 4 | 103 | 1.205 | 0.650 | 0.426 | 0.897 | 0.224 | -0.276 | yes | no |
| 5 | 125 | 1.247 | 0.651 | 0.441 | 0.952 | 0.210 | -0.290 | yes | no |
| 6 | 147 | 1.288 | 0.650 | 0.455 | 1.011 | 0.195 | -0.305 | yes | no |
| 7 | 184 | 0.780 | 0.651 | 0.276 | 0.430 | 0.375 | -0.125 | no | no |
| 8 | 219 | 0.801 | 0.650 | 0.283 | 0.449 | 0.367 | -0.133 | no | no |
| 9 | 254 | 0.822 | 0.651 | 0.291 | 0.468 | 0.360 | -0.140 | no | no |
| 10 | 289 | 0.843 | 0.650 | 0.298 | 0.488 | 0.352 | -0.148 | no | no |
| 11 | 324 | 0.864 | 0.651 | 0.305 | 0.507 | 0.346 | -0.154 | no | no |
| 12 | 359 | 0.885 | 0.650 | 0.313 | 0.528 | 0.337 | -0.163 | no | no |
| 13 | 394 | 0.906 | 0.651 | 0.320 | 0.548 | 0.331 | -0.169 | no | no |
| 14 | 429 | 0.926 | 0.651 | 0.328 | 0.570 | 0.323 | -0.177 | no | no |
| 15 | 464 | 0.947 | 0.650 | 0.335 | 0.592 | 0.315 | -0.185 | no | no |
| 16 | 499 | 0.968 | 0.651 | 0.342 | 0.614 | 0.309 | -0.191 | no | no |
| 17 | 534 | 0.989 | 0.650 | 0.350 | 0.637 | 0.300 | -0.200 | no | no |
| 18 | 569 | 1.010 | 0.651 | 0.357 | 0.659 | 0.294 | -0.206 | no | no |
| 19 | 604 | 1.031 | 0.650 | 0.365 | 0.683 | 0.285 | -0.215 | no | no |
| 20 | 639 | 1.052 | 0.651 | 0.372 | 0.707 | 0.279 | -0.221 | no | no |
| 21 | 674 | 1.073 | 0.650 | 0.379 | 0.732 | 0.271 | -0.229 | no | no |
| 22 | 709 | 1.094 | 0.651 | 0.387 | 0.756 | 0.264 | -0.236 | no | no |
| 23 | 756 | 0.820 | 0.650 | 0.290 | 0.466 | 0.360 | -0.140 | no | no |
| 24 | 803 | 0.834 | 0.651 | 0.295 | 0.479 | 0.356 | -0.144 | no | no |
| 25 | 850 | 0.848 | 0.650 | 0.300 | 0.492 | 0.350 | -0.150 | no | no |
| 26 | 897 | 0.862 | 0.651 | 0.305 | 0.505 | 0.346 | -0.154 | no | no |
| 27 | 944 | 0.875 | 0.651 | 0.310 | 0.519 | 0.341 | -0.159 | no | no |
| 28 | 991 | 0.889 | 0.650 | 0.314 | 0.533 | 0.336 | -0.164 | no | no |
| 29 | 1051 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 30 | 1111 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 31 | 1171 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 32 | 1270 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 33 | 1351 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 34 | 1420 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 35 | 1489 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 36 | 1558 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 37 | 1627 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 38 | 1730 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 39 | 1825 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 40 | 1897 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 41 | 1977 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 42 | 2061 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 43 | 2145 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 44 | 2278 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 45 | 2411 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 46 | 2539 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 47 | 2652 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 48 | 2783 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 49 | 2942 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 50 | 3171 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 51 | 3351 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 52 | 3495 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 53 | 3639 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 54 | 3823 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 55 | 4018 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 56 | 4203 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 57 | 4342 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 58 | 4473 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 59 | 4621 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 60 | 4808 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 61 | 4959 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 62 | 5130 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 63 | 5257 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 64 | 5381 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 65 | 5542 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 66 | 5717 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 67 | 5910 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 68 | 6119 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 69 | 6313 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 70 | 6503 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 71 | 6732 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 72 | 6981 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 73 | 7270 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 74 | 7506 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 75 | 7736 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 76 | 7962 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 77 | 8259 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 78 | 8553 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 79 | 8815 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 80 | 9071 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 81 | 9305 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 82 | 9551 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 83 | 9874 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 84 | 10169 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 85 | 10436 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 86 | 10707 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 87 | 10961 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 88 | 11210 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 89 | 11467 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 90 | 11722 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 91 | 11981 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 92 | 12284 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 93 | 12568 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 94 | 12866 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 95 | 13167 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 96 | 13498 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 97 | 13831 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 98 | 14134 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 99 | 14447 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 100 | 14786 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 101 | 15150 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 102 | 15484 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 103 | 15808 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 104 | 16160 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 105 | 16496 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 106 | 16888 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 107 | 17233 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 108 | 17580 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 109 | 17933 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 110 | 18351 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 111 | 18720 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 112 | 19058 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 113 | 19406 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 114 | 19778 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 115 | 20265 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 116 | 20707 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 117 | 21091 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 118 | 21481 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 119 | 21892 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 120 | 22379 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 121 | 22817 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 122 | 23212 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 123 | 23591 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 124 | 24000 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 125 | 24454 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 126 | 24870 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 127 | 25276 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 128 | 25654 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 129 | 26088 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 130 | 26507 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 131 | 26937 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 132 | 27363 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 133 | 27839 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 134 | 28314 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 135 | 28752 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 136 | 29198 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 137 | 29712 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 138 | 30265 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 139 | 30777 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 140 | 31257 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 141 | 31715 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 142 | 32220 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 143 | 32798 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 144 | 33334 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |
| 145 | 33800 | 1.000 | 0.650 | 0.354 | 0.649 | 0.296 | -0.204 | no | no |
| 146 | 34262 | 1.000 | 0.651 | 0.354 | 0.648 | 0.297 | -0.203 | no | no |

## Rule compliance

Each rule is quoted, then the evidence.

**"MODEL: grok-4.7, fast=false (independent grade of slicing mathematics, belt kinematics, gyroid and G-code safety criteria)"** — PASS. This grade recomputes the slicing geometry, the belt map `Y = √2 · z`, `Z = y + z`, the gyroid, and the G-code checks. It is not a fast lookup of the report's numbers. Held-out median `|f|` measured 0.729 against the report's 0.73. Chord contact at w = 1.00 measured 0.648 mm against 0.648 mm.

**"REPO: https://github.com/kdho77/VertexSlice"** — PASS. The grade and the PR are in `kdho77/VertexSlice`.

**"BASE: native-slicer-handoff; grade PR #59 head 876a6183ccee97c10b3cde2ceec84436f86d9e8f"** — PASS. `git merge-base --is-ancestor 876a618 HEAD` on this grader branch exits 1. The measurements read that commit's report and the references on the handoff base. Graded SHA is `876a6183ccee97c10b3cde2ceec84436f86d9e8f`.

**"PUSH: new branch + DRAFT PR titled '[Grader] Phase 0 independent grade of PR #59 (do not merge)' containing ONLY your grader scripts and PHASE0_INDEPENDENT_GRADE.md under experiments/native_slicer_handoff/grader/; never merge, never push main/native-slicer-handoff/#59 branch"** — PASS when the push and the draft PR are opened from `experiments/native_slicer_handoff/grader/` only. This commit does not merge and does not update `main`, `native-slicer-handoff`, or the PR #59 branch.

**"MUST-MATCH: zero change to server/, validation/ (all gates), the Phase 0 analysis/scripts, Dockerfile, railway.json. Orca unchanged."** — PASS. `git diff --name-only e4e5776 876a618` has no `server/`, `validation/`, `Dockerfile`, or `railway.json`. This grader commit adds only files under `experiments/native_slicer_handoff/grader/`. `validation/belt_gcode_gate.py` was imported and not written. Orca sources are not in the diff.

**"FILES: experiments/native_slicer_handoff/ at 876a618, validation/belt_gcode_gate.py (read-only), the five extracted references via extract_references.py to /tmp; don't explore beyond these"** — PASS. Extraction command: `python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references`. The five SHA-256 values match. The gate was read and executed, not edited.

**"TESTS: your own grader scripts only; no full suite"** — PASS. The only test run is `python3 experiments/native_slicer_handoff/grader/grade_phase0.py`. `validation/belt_smoke.sh` was not run.

**"CAP: 1/3"** — PASS. This run grades Phase 0 only. It does not start Phase 1, Phase 2, or Phase 3.

**"ONE: Independently verify whether Phase 0 at 876a618 satisfies Kendon's five remaining requirements for Phase 1 authorization"** — PASS as the task that was done. The verdict is that Phase 0 does not satisfy them. Requirements 1 and 5 fail.

**"You are independent of the Phase 0 author. Re-extract the references, recompute hashes, and remeasure with your own code rather than trusting the report's numbers. Do not invent a new design; grade what exists. If something fails, say exactly what fails and why; do not redesign it."** — PASS. Hashes were recomputed. Contact, overlap, crossings, and flows were recomputed in `grade_phase0.py`. No replacement belt move is proposed. Requirement 1 fails because chord contact is 0.430 to 1.011 mm against pure-Z contact of 0.276 to 0.455 mm.

**Requirement 1, coordinated advancement, "PASS only if mechanical clearance is shown with numbers for every one of the 146 advances; otherwise FAIL with the measured contact."** — FAIL. Clearance throughout: 1 of 146. The measured chord contact on the other 145 is in the table above. At w = 1.00, 0.648 mm versus 0.354 mm.

**Requirement 2, the stated gyroid and the criteria `0.230 ± 0.02`, median `≥ 0.20`, positive fraction `≥ 0.90`.** — PASS. The formula is the standard gyroid. All 786 chains fall in 0.22973 to 0.23053 mm. Adjacent samples: 6,996, median 0.690 mm, fraction 0.967, minimum −3.768 mm. The original equation was not required. Held-out median `|f|` is 0.729.

**Requirement 3, "Check the 614 wall pairs and 786 chains and the 6,996 adjacent-layer samples; note the −3.77 mm minimum. Phase 0 must not claim physical bonding."** — PASS. Counts and the minimum match. No sentence claims a physical bond.

**Requirement 4, swept nozzle and proper crossing, "confirm the negative control actually crosses the top (to Y = top + 2) and that ending on the edge does not count."** — PASS. Travel to Y = 15.229 is a proper crossing. Travel to the midpoint is not. Ramp top contacts 0, side contacts 0, belt contacts 531.

**Requirement 5, "run the stated negative control (including w=1.40 at 60 mm/s = 35.92 mm3/s over the 35 ceiling ...) and also try at least three other plausible defective files ... Report which, if any, a defective file can still pass."** — FAIL. `w = 1.40` at 60 mm/s measures 35.915 mm³/s and is rejected. Files that still pass a stated check: the belt-face chord (gate R3/R7/R11 pass, clearance fails and is not a row); the production CLI exit code 0 on `SLICER-SKIP`; a travel to top+2 before the wall is drawn; a belt-to-beyond-top travel that the closest-wall band labels belt; adjacent median 0.21 mm with positive fraction 0.90.

**"Also confirm 0.230 mm wall overlap is preserved in the machine metric, the fail-closed design ... motion equivalence of the two repository V3 copies (17,605 commands), and that ramp and insole criteria are separate."** — PASS on those facts, and they do not repair requirement 5. Machine gap equals physical distance within 1e-16 mm. Both V3 copies: 17,605 identical commands. Ramp and insole tables are separate. The written fail-closed rule rejects `SLICER-SKIP`. The production CLI still returns 0.

**"Also confirm Phase 0 made no production implementation, no gate change, no merge, no printer command."** — PASS. Diff is eight analysis files. Gate bytes were not changed. PR #59 is unmerged. No upload flag was used.

**"DELIVERABLE: PHASE0_INDEPENDENT_GRADE.md with a plain-language summary, then each requirement PASS/FAIL with your measured value vs the report's, the defective-file results, and any genuine engineering blocker. Then STOP. Phase 1 is NOT authorized."** — PASS. This file is that grade. Phase 1 is not authorized.

**"Locked: never change outer surface, seams, layer-change placement or surface quality; never seams or layer changes on top or sides."** — PASS. This commit changes no G-code, no seam, and no layer-change placement. The grade records that the ramp's own seams are at (140, 0.090) and its top contacts are 0.

**"Public repo: no patient geometry/identifiers."** — PASS. The grade cites hashes and aggregate counts. It does not include mesh coordinates, names, or identifiers from the insole.

**"FINISH with a rule-compliance report: every rule above quoted, PASS/FAIL with evidence (command, measured value vs threshold)."** — PASS. This section is that report.
