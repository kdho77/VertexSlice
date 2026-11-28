# Phase 0 — continuous forefoot hollow repair

**Verdict: INFEASIBLE.**

On the ApexCore OrthoCAD G-code that current `main` actually emits, a continuous chord test does not beat the production band inside the anatomical forefoot. The band already marks 231.0 mm of the 233.5 mm of hollow that lies entirely inside the first 40% of toe-to-heel length. The other 2.5 mm is ten columns of the same 0.25 mm sample, on layers 166–170. Resampling those decision layers at 0.05 mm moves the measured length by 0.85 mm in total. That is not a better repair.

The rest of the empty section is real and large, and it is not a forefoot. Heel-ward of the 40% station the same predicate finds 754.75 mm of hollow columns. Those columns are outside the region this repair is allowed to touch.

A legal interior bead does exist for the hollow the band already fills. It is not an improvement on that fill. No production code was changed, and none is proposed. Implementation is not authorized.

## What was measured

| Item | Value |
| --- | --- |
| Baseline | `97f117af1c48e94cf9403e0ee113abe0391ceed0` (`main`, the #51 band on ApexForge/ApexBounce; ApexCore still uses `forefoot_cura_bond`) |
| G-code | GitHub Actions run `45938047218`, artifact `cand-apex-core-gcode`, file `cand_apex_core_orthocad.gcode` |
| sha256 | `290fee6c7c10f456573bcf5cd26908a2ad49acb82836342ff1e00b9a383fd282` (3,333,225 bytes, 439 layers) |
| STL | `validation/test_models/orthocad_sample_top_insole.stl`, sha256 `6c67e279aa33ea15bd6ffb0c9ba8feecee907d73dfdc5eacadda24e09052df14` |
| Slice headers | `apex_core`, chain `apex_core-g2b-v1`, `wall_loops` 1, infill 26%, `toe_first`. The locked profile `scripts/g2b_heelmod/apexcore_95a_locked.json` records `wall_loops` 2. This file is the one the gates graded. |

The production band blocks in layers 156–165 were removed only in memory, so the census sees the toolpath `_band_hollow_map` saw. The file on disk was not written. After that strip, `_band_hollow_map` and the copy of its predicate in the measurement script return the same columns: **1071 columns, 267.75 mm**, which is the count named in `postprocess_g2b.py` (“Same count (1071) as the printed file.”).

Numbers below are from `evidence/measurements.json`, produced by `measure_feasibility.py`.

## Frame of the section polygon

The belt forward transform does not change X (`BeltTransform.cpp`: `Y_virt = Z_model`, `Z_virt = Y_model + Z_model`). The G-code plane of a layer is that slice, with the locked inverse `Y_gcode = √2 · Z_model` (`BELT_I_YY = 1.41421356`). `;Z:` on the layer is the belt plane `Y_model + Z_model`, spaced 0.650538 mm apart. It is not the bead height. Bead height `H` is the feature height 0.46 mm.

`prepare_belt_stl` negates model Y before the 270° toe-first rotation. Its comment says that negation is an X mirror of the rotated mesh. `PrintObject::trafo_centered` records that the old Y-flip was removed, and the X centering it still applies is cancelled by the instance origin in `GCode::point_to_gcode`. Neither step is an X reflection.

The walls in this G-code match the mesh **without** that Y negation:

1. Rotate the raw STL by 270° about Z.
2. Put Y min and Z min at 0. Center X at 140.
3. Cut on `Y + Z = ;Z:`.
4. Plot `(X, √2 · Z)` in the G-code plane.

That is the same point set as mirroring `prepare_belt_stl`’s output about `X = 140`. Outer-wall endpoints against that boundary:

| Layer | `;Z:` | Samples | Median distance | Inside |
| --- | ---: | ---: | ---: | --- |
| 20 | 14.962 | 18 | 0.294 mm | 18/18 |
| 40 | 27.973 | 17 | 0.277 mm | 17/17 |
| 80 | 53.995 | 19 | 0.297 mm | 19/19 |
| 120 | 80.016 | 71 | 0.347 mm | 71/71 |
| 160 | 106.038 | 64 | 1.168 mm | 63/64 |
| 200 | 132.059 | 51 | 1.402 mm | 43/51 |
| 300 | 197.113 | 103 | 0.526 mm | 101/103 |
| 400 | 262.167 | 108 | 0.245 mm | 78/108 |

Through layer 120 every sample is inside, about half a bead from the boundary. Layer 160, the first band layer, is still inside; the centerline sits deeper, about 1.2 mm. Layers 200 and 400 are past the forefoot and are not fully registered: some wall samples fall outside the section by up to 1.5 mm. The hollow decision does not use those layers. The section polygon in the G-code plane is recoverable for the forefoot.

## Anatomical 40%

Direction: first principal axis of vertices with model `Z ≤ 0.50`, pointed so it increases toward +Y. On this placement the axis is **+2.172°** from +Y. The magnitude matches the −2.175° reported for the mirrored placement; the sign follows the X mirror above.

Length is the projection of the **whole** mesh onto that axis, from the toe extremity to the heel extremity. The heel extremity is at `Z = 13.4`, and the toe tip is at `Z = 1.73`, so neither is in the contact set.

| Quantity | mm |
| --- | ---: |
| Toe-to-heel length `L` | 273.338 |
| `0.4 L` | 109.335 |
| Plantar contact span only (`Z ≤ 0.50`) | 265.144 |
| Sole plane `Y+Z` at station `0.4 L` | 108.921 |

`L` and `0.4 L` and the sole plane reproduce the figures from the earlier forefoot-axis measurement (273.338 mm, 109.335 mm, belt `Zg` 108.921 mm). The contact span must not be used as the foot length: it drops the raised heel and moves the cut three millimetres toe-ward.

Station of a G-code point is the model point `(X_g, ;Z: − Y_g/√2)` on this axis. A column is inside the forefoot only when **every** point of its outer chord, from the plantar outer edge to the dorsal outer edge, has station `≤ 0.4 L`. A chord that crosses the station is not authorized as a whole. Higher G-code Y is more toe-ward, because model Y falls as G-code Y rises on a fixed belt plane.

The sole plane 108.921 mm sits between layer 164 (`;Z:` 108.64) and layer 165 (`;Z:` 109.29). Neither layer is entirely on one side of the cut.

`insole_sample.stl` is a 12-triangle box, 90 × 50 × 12 mm after the same placement. Its long axis is −80° from +Y, the 90 mm side of the box. It has no toe and no heel. The 40% rule is not applied to it, and this assessment does not propose a repair for it.

## The predicate, and why subtraction is not enough

Filament area from the file’s diameter 1.75 mm:

```
A = π (1.75 / 2)² = 2.405282 mm²
```

Bead width, with `H = 0.46` and length the machine `hypot(dx, dy)` (not the belt-shear length):

```
w = (E / L) · A / H + H (1 − π/4)
```

A non-skin segment covers a column where its stadium of radius `w/2`, cut by the vertical line, overlaps the open air by more than 0.02 mm. That is `_band_capsule`.

At a sample `x`, skin centerlines that cross the line (exactly vertical segments do not; `_band_y_at` returns nothing) are split into plantar and dorsal at the mid centerline. With `r = w/2` on each hit:

```
thickness = (dorsal outer edge) − (plantar outer edge)
air       = (dorsal inner edge) − (plantar inner edge)
```

The column is **hollow** when

```
thickness ≥ 3.0
air       > 1.0
no non-skin stadium overlaps the open air by more than 0.02
the whole outer chord has station ≤ 0.4 L
```

The column is **covered** when the same thickness and air tests pass and a non-skin stadium does overlap the air. Covered is the intentional sparse-infill case, including a gyroid cell whose vertical chord is crossed by a bead.

`P` is the mesh section. `U` is the union of non-skin footprints. `E` is `P` minus every extrusion footprint, skin included. Both complements are large on a hollow layer and on a gyroid layer. Area does not say which is which.

Layer 163, `;Z:` 107.989, is entirely inside the 40% cut. It is the clearest split on this file:

| | Layer 163 | Layer 166 |
| --- | ---: | ---: |
| Role | hollow, fully inside 40% | first layer the band does not visit |
| Section area | 513.9 mm² | 530.8 mm² |
| Void area `E` (P minus every bead) | 263.4 mm² | 204.5 mm² |
| `P` minus non-skin only | 387.8 mm² | 347.7 mm² |
| Hollow X | 41.0 mm | 1.0 mm |
| Covered thick X (same tests, bead crosses the air) | 40.75 mm | 84.75 mm |
| Farthest point in a hollow air gap, distance to non-skin | 20.47 mm | 0.57 mm |
| Farthest point in a **covered** air gap, distance to non-skin | 0.70 mm | 0.99 mm |

On layer 163 the complement contains a 20 mm empty gap and, beside it, a covered gap whose center is 0.70 mm from the nearest non-skin bead inside a 4.05 mm air opening. A distance test sees both as empty. The chord test calls only the first one hollow. On layer 166 the void is still 204 mm² while the hollow is 1.0 mm of X; a point 0.99 mm from the nearest bead sits in a covered column of air 4.78 mm tall. Across the whole file the covered-thick columns total 20,459 mm of X. Subtracting polygons would treat that as candidate hollow.

Exactly vertical skin segments, the ones `_band_y_at` drops, number **3** in this file. Skin segments with `|dx|/L < 0.25` number 1,210, and the production predicate already includes them, because they are not vertical. They are not a missed class on this G-code.

Sampling the forefoot decision layers at 0.05 mm instead of 0.25 mm changes the hollow length by **0.85 mm** in total. The largest single-layer change is 0.25 mm. The 0.25 mm grid is not hiding a hollow.

## What the band already does

The production window is layers 156–165 only. On the stripped toolpath:

| Region | Hollow X |
| --- | ---: |
| Layers 156–165, the production window | 267.75 mm (1071 columns) |
| Of that, whole chord inside 40% | 231.0 mm |
| Whole chord inside 40%, outside the window (layers 166–170) | 2.5 mm |
| Chord crosses 40%, and the toe-side remainder still meets 3 mm and 1 mm | 36.75 mm, all of it on layers 164–165, which the band already fills |
| Same toe-side remainder outside the window | 0.0 mm |
| Hollow with the whole chord past 40% | 754.75 mm, 256 layers |

Layers 166–170 contribute 0.5 mm each. That is the entire authorized hollow the band does not mark. The 36.75 mm of toe-side air on layers 164–165 is already inside the window the band fills; a geometric cut would not discover it, it would only refuse the heel-ward part of those same columns. Refusing that part is a tighter scope. It is not a better fill of the forefoot.

## A legal bead, and the constraints it does not relax

For the 164 contiguous hollow columns on layer 163, the repair polyline is the mid-gap point of each column. It is one path, 40.75 mm long (center to center; the columns themselves cover 41.0 mm).

- The path lies in `P`.
- Distance from the path to the section boundary is 2.53 mm. The band bead is 1.040 mm wide, so the bead’s outer edge is 2.01 mm inside the boundary.
- Minimum air on that run is wide enough that the bead does not have to press into the skin (`press = 0`).
- `E/L = 0.18` and `F = 1560` give width 1.0399 mm and flow **11.26 mm³/s**. The frozen cap is 17.1 mm³/s. The profile’s `filament_max_volumetric_speed` of 35 is not the cap used here.
- The production insertion copies every existing line, appends the block at the layer end, travels back to the layer-end XY, and restores `F`, `;TYPE:`, and `;WIDTH:`. A path with the clearances above can use that same insertion. No existing motion line has to change.

Filling every authorized hollow column at `0.18` mm of filament per mm of X would be `0.18 × 233.5 = 42.03` mm of filament and 0.15 min at `F1560`. The band’s own window is already in the candidate file. The only authorized hollow it does not contain is the 2.5 mm, which is `0.18 × 2.5 = 0.45` mm of filament.

The frozen G7 gate on this same candidate is already a failure, from `gate_results/G7_print_budget_orthocad.json`:

| | Time | Filament |
| --- | ---: | ---: |
| PRE-29 | 86.46 min | 27,008.2 mm |
| PRE-29 + 2% | 88.19 min | 27,548.4 mm |
| Candidate | 91.29 min (+5.59%) | 28,686.5 mm (+6.21%) |
| Over the cap | 3.10 min | 1,138 mm |

G1 seam-bottom, G5 crossings, and G6 ApexLight-unchanged pass on this run. G3 seam-joint and G4 outer-match fail. Adding a bead cannot bring G7 back under the cap. The candidate is already 1,138 mm over it. That is a property of the current file, not a reason to invent a new extrusion, and it is not repaired by leaving the file alone either.

## Verdict

INFEASIBLE, for this reference and this constraint set.

The continuous test can be built. The section polygon registers. The chord test separates a gyroid gap from a hollow where area and distance do not. An inserted bead can stay inside the section, under 17.1 mm³/s, without rewriting a motion line.

It does not outperform the band. Inside the authorized forefoot the two tests agree to a few millimetres, and those millimetres are the width of the production sample at the edge of the window. The large remaining hollow is past 40% of toe-to-heel length, where this repair is not allowed to go.

What would have made the verdict feasible is a thick empty chord inside the 40% station, on a layer the band never visits, or a class of wall the column test drops that actually opens such a chord. This G-code has neither. Three vertical skin segments and a 2.5 mm edge do not qualify. The thresholds were not loosened to create one.

## Reproduce

The G-code is not in the tree. It is the Actions artifact above. From the repo root, with `shapely==2.1.2` and `numpy` available the way `server/requirements.txt` already pins shapely:

```bash
python3 experiments/continuous_forefoot_repair/measure_feasibility.py \
  --gcode /path/to/cand_apex_core_orthocad.gcode \
  --stl validation/test_models/orthocad_sample_top_insole.stl \
  --insole validation/test_models/insole_sample.stl \
  --out experiments/continuous_forefoot_repair/evidence/measurements.json
```

The script imports `_band_hollow_map`, `_band_y_at`, `_band_capsule`, and `_parse_moves` and does not write them. No slicer was run. Nothing under `src/`, `scripts/g2b_heelmod/`, `server/`, `validation/` (except reading the two STLs), profiles, or graders was modified.

This document is the Phase 0 stop. It is not an implementation, and it is not clearance to start one.
