# Two ramp files, two standards

These numbers are the builder's report. They are not the independent grade and they are not a manufacturing-equivalence claim. The two files were not mixed. `ramp_candidate.gcode` is neither acceptance file.

Avoid crossing walls was copied from deployed Orca (`reduce_crossing_wall = 1`, `max_travel_detour_distance = 0`). A straight chord is kept only when the whole segment misses that layer's outer and inner walls. Otherwise the path walks the shorter interior side of the wall. The retraction locks are the deployed zeros: no travel retract, no Z hop, and the belt-advance 0.5 mm retract left in place. See `PHASE1_RULE_COMPLIANCE.md`.

`GYROID_POS_MIN = 0.993770` is gone. The exact 14406/14495 lock applies only to the travel-only file.

## Travel-only

File: `experiments/native_slicer_handoff/phase1/ramp_candidate_travel_only.gcode`

SHA-256: `0c2639ee825f840cca550863dca0a44c02475e1dfedab3a89a1abb9fb1076c6d`

Extrusion commands are the c5c38f86 candidate (`36553dc98c0665c9ec229eba8a730d6049fe1fa88ba7e30c1a094faf1c4dc07f`). Period 4.2 mm. Only non-extruding travels changed, plus a `;TYPE:` comment moved ahead of those travels so an XY travel is not folded into the belt advance. Centerline routing between chains was removed.

| Metric | Travel-only standard | This file | V3 |
|---|---:|---:|---:|
| Positive samples | 14406/14495 = 0.9938599517074853 | 14406/14495 = 0.9938599517074853 | 6768/6996 = 96.741% |
| Median overlap | 0.717238 mm | 0.717238 mm | 0.689643 mm |
| Sparse volume | unchanged, 5312.596 mm³ | 5312.596 mm³ | 2338.412 mm³ |
| Sparse filament | unchanged | 2208.722 mm | 972.199 mm |
| Wall crossings, full trajectory | 0 | 0 outer, 0 inner | 0 outer on the same checker |
| Interior travel contacts | ≤ 1197 | 2694 | 1197 |
| Longest interior contact | ≤ 11.892 mm | 12.626 mm | 11.892 mm |
| Travel distance | report | 14733.288 mm | 7026.783 mm |
| Kinematic time | report | 1068.562 s | 910.072 s |
| Layer advances | 145/145 bare Z | 145/145 | 145 Z-only |
| Wall overlap | 0.230 mm | unchanged extrusions | 0.230 mm |

The contact count and the longest contact miss the V3 caps. Meeting them would require fewer chains or a chord that cuts a wall. Extrusions were not changed and no crossing chord was added. That miss is unresolved. It is not a pass.

## Density-corrected

File: `experiments/native_slicer_handoff/phase1/ramp_candidate_density.gcode`

SHA-256: `ab4d97ba0cacf2491d92e0ca2e8966420b005fb7bc69b16cd38a0f015a829e5f`

V3 is the baseline. The period is 8.526 mm (`PERIOD_SCALE` 2.03 on the 4.2 mm repeat). It is not the travel-only gyroid and it is not the 4.41 mm file. The 99.385995% lock and the 0.717238 mm median were not applied. Infill was not raised to chase the unprinted candidate.

| Metric | Density standard | This file | V3 |
|---|---:|---:|---:|
| Connectivity | comparable to 96.741% | 4634/4755 = 97.455% | 6768/6996 = 96.741% |
| Median overlap | comparable to 0.690 mm | 0.687804 mm | 0.689643 mm |
| Sparse volume | match V3 | 2338.779 mm³ | 2338.412 mm³ |
| Sparse length | match by deposited volume | 5663.831 mm | 5648.526 mm |
| Sparse filament | match by deposited volume | 972.351 mm | 972.199 mm |
| Whole-file filament | report | 5081.858 mm | 5081.763 mm |
| Wall crossings, full trajectory | 0 | 0 outer, 0 inner | 0 outer on the same checker |
| Interior travel contacts | ≤ 1197 | 1494 | 1197 |
| Longest interior contact | report | 11.573 mm | 11.892 mm |
| Travel distance | report | 8557.780 mm | 7026.783 mm |
| Kinematic time | report | 917.836 s | 910.072 s |
| Layer advances | 145/145 bare Z | 145/145 | 145 Z-only |
| Wall overlap | 0.230 mm | 0.230 mm | 0.230 mm |

Volume, filament, median, and connectivity are close to V3. The contact count 1494 is above 1197. Walls, seam, speeds, temperatures, extrusion parameters, and layer advances were not changed to close that gap. This is not a claim that the file is equivalent.

## Failed insole and the contained copy

Unchanged failed file SHA-256: `59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508`. Recorded in `FAILED_MANUFACTURING_REFERENCE.md`. Builder crossings on that file: 1631 outer, 1372 inner, 1974 any, 69 outer crossings of 10 mm or longer. Not the grade.

Contained copy: `phase1/insole_travel_contained.gcode`

SHA-256: `6be4b24f032d9fb264656cd3e288625e0ffb528bc08335e958194f881cfd563a`

Builder crossings: 0 outer, 0 inner. Extrusion commands, bare Z, underside seam lines, the 0.5 mm belt retract pair, and `G1 E-1` match the failed file. Five short travels on layers 345 and 346, 1.2 to 1.7 mm, still have a midpoint the reconstructed outer loop classifies as more than 0.25 mm outside. They do not add a counted wall crossing. They are the arrival at an extrusion endpoint the loop already places outside its centerline. This copy is the builder's file, not the grade.
