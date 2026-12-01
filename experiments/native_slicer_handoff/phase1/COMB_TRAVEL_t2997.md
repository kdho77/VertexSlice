# Phase 1 test 2b — avoid-crossing travels (t2997)

Do not merge. Do not print from this file until it has been reviewed. The printed baseline stays `ApexCore_Single_Insole_InteriorTravel_t2962.gcode`.

t2979 printed correctly except for wall crossings. This pass changes only non-extruding travel moves. The 1.5 mm band gate from the previous pass is not the pass bar. The bar is zero crossings of the outer wall, zero travel outside the part, and zero travel riding a wall bead.

## Method copied

Read only. `server/` and the profiles were not edited.

- `server/chains/apex_light.py:25-26` — `reduce_crossing_wall` `"1"` and `avoid_crossing_wall_fallback` `"1"`.
- `validation/apex_light.py:118-119` — `reduce_crossing_wall` `"1"` and `max_travel_detour_distance` `"0"`.
- `src/libslic3r/PrintConfig.cpp:891-896` — a detour value of 0 disables the cap, so the contour walk is kept however long it is.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:1139` — `get_boundary` insets the slice by `1.5 * perimeter_spacing`.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:398` and `:665` — the travel walks the shorter direction around that boundary.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:2167` — the detour cap is skipped when the value is 0.
- `tools/belt_pp/pp_d.py:293` — heel routes stay at least `_HEEL_ACCEPT_INSET` (0.5 mm) inside the outer wall.
- `tools/belt_pp/pp_d.py:2781` — `_hg_wall_approach` walks that inset, then the last leg drops to the endpoint (`:3738` emits `;heel route seam`).

The wall bead in this file is 1.0 mm (`;WIDTH:1`). Half of that is 0.5 mm, so the Orca inset, measured from the outer-wall centerline, is 0.85 mm. `engine/comb_travel.py` walks the shorter arc of that ring with no length cap. On a thin heel the 0.85 mm ring is empty, and the walk uses the 0.5 mm heel inset, then the deepest inset that still exists. The live heel emitter also retracts and lifts. This pass does not, because a retract or a Z word would change a line that has to stay byte-identical. The thin walk is tagged `;heel route` and the last point `;heel route seam`.

A travel is rewritten only when it crosses the outer wall, leaves the part, or rides the bead. Riding means more than 2 mm of the travel, not counting 2 mm at each end, lies within 0.5 mm of the outer wall where a point 0.55 mm inside the wall is within 0.6 mm. A heel with no such opening is not counted as a ride. The part is the outer wall plus its bead, extended by any extrusion that sticks past the loop (gap fill on the heel tip).

## Result

`ApexCore_Single_Insole_ContinuousWalls_t2997.gcode`

sha256 `a854f1d09cdde4ca37e5c058ef612f8449dcab860128da039ea41071812a1a1c`

Source is t2979, sha256 `94d01a539bd181ebfee15da94178755b1391e00c1d8f93aa0117cf7565a5059f`. 34 travels were replaced. 16 that still fail were left, because every detour either still crossed or would ride the bead. Endpoints are in `comb_travel_t2997_report.json`.

| | Outer crossings | Outside mm | Rides >2 mm | Inner crossings |
| --- | --- | --- | --- | --- |
| t2979, all layers | 37 | 0 | 30 | 892 |
| t2997, all layers | 22 | 0 | 9 | 895 |
| t2979, layers 173–346 | 35 | 0 | 25 | 757 |
| t2997, layers 173–346 | 22 | 0 | 9 | 765 |

Layers whose outer-wall count, outside length, or ride count is not zero. The arrow is t2979 to t2997. Inner crossings are the same columns.

| Layer | Outer crossings | Outside mm | Rides | Inner crossings |
| --- | --- | --- | --- | --- |
| 0 | 2 → 0 | 0 | 0 | 3 → 3 |
| 3 | 0 | 0 | 1 → 0 | 3 → 2 |
| 4 | 0 | 0 | 1 → 0 | 3 → 2 |
| 5 | 0 | 0 | 1 → 0 | 3 → 2 |
| 6 | 0 | 0 | 1 → 0 | 3 → 2 |
| 7 | 0 | 0 | 1 → 0 | 3 → 2 |
| 338 | 1 → 0 | 0 | 1 → 0 | 5 → 5 |
| 340 | 4 → 2 | 0 | 9 → 3 | 1 → 4 |
| 341 | 4 → 2 | 0 | 9 → 3 | 3 → 8 |
| 342 | 10 → 10 | 0 | 2 → 1 | 0 |
| 343 | 5 → 2 | 0 | 4 → 2 | 0 |
| 344 | 5 → 2 | 0 | 0 | 0 |
| 345 | 4 → 2 | 0 | 0 | 0 |
| 346 | 2 → 2 | 0 | 0 | 0 |

Every other layer is 0 outer crossings, 0 outside, and 0 rides, in both files. The first half is clean after this pass. The second half is not. Layers 340–346 are a sliver: the 0.85 mm ring is empty or does not reach the gap-fill tip, and the tip sits past the outer-wall loop. A path that reaches that tip still meets the wall, and a path that stays off the bead does not reach it. Those travels are the 16 listed in the report. This file does not meet the locked zero on those layers.

Previews, t2979 on the left and t2997 on the right. Layers 269 and 288 were already clean, so their travels are unchanged. Orange is a `;heel route`.

- `preview_t2997/layer_269.png`
- `preview_t2997/layer_288.png`
- `preview_t2997/layer_340.png`
- `preview_t2997/layer_344.png`

## Diff against t2979

With every non-extruding XY travel removed, the remaining lines of t2997 match t2979 in order. So these did not change:

- Every extrusion line, so wall geometry, E per mm, infill, and extrusion speeds are unchanged.
- Every retraction. Still `G1 E-0.5 F1800` at the layer change only. No travel retract and no Z hop.
- Every layer change and every `G1 Z`.
- Every `;underside seam adjustment`.
- Every comment that is not on a replaced travel, and the start and end code.

425 new travel lines are not in t2979. Each is `G1 X… Y… F…` with no E and no Z. The comment, when present, is `;heel route` or `;heel route seam`.

t2962 is still sha256 `be4b294105f9b2ddaf19437d760bfb7e86b1a82db425b070bffcd1ec85b25b11`. `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode` is still sha256 `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`.

Targeted tests: `python3 -m unittest test_comb_travel.py test_continuous_walls.py` (9 tests). The full Phase 1 suite was not run.
