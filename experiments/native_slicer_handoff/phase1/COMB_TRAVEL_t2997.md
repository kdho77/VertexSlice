# Phase 1 test 2b — comb the second-half travels (t2997)

Do not merge. Do not print from this file until it has been reviewed. The printed baseline stays `ApexCore_Single_Insole_InteriorTravel_t2962.gcode`. This file changes only travel moves in `ApexCore_Single_Insole_ContinuousWalls_t2979.gcode`.

## Method copied from the live ApexLight path

The production belt slice turns both of these on. Nothing in `server/` or the profiles was edited.

- `server/chains/apex_light.py:25-26` — `GOLDEN_E_PO` sets `reduce_crossing_wall` to `"1"` and `avoid_crossing_wall_fallback` to `"1"` (the comment at line 23 marks this as the travelfix process set).
- `validation/apex_light.py:118-119` — the same `reduce_crossing_wall` `"1"`, with `max_travel_detour_distance` `"0"` so the contour walk is not cut short.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:1134-1139` — `get_boundary` insets the slice by `1.5 * perimeter_spacing`. The travel follows that contour.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:398` — `get_shortest_direction` walks the shorter way around the ring.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:1405` — endpoints more than `COMB_SNAP_MM` (6 mm) from the ring are not snapped onto it.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:1944` — `route_inside_expolygon` keeps a line that is already inside and otherwise walks the ring between the boundary hits.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:2017` and `:2182` — `apply_comb_fallback` runs from `travel_to` only when `avoid_crossing_wall_fallback` is on, after the avoid-crossing route.
- `src/libslic3r/GCode/AvoidCrossingPerimeters.cpp:1429` and `:1594` — a section too thin for the full inset keeps a progressive centerline (`offset_progressive_one`), and the safe region the fallback requires is the slice inset by 0.5 mm. A route that misses that region is lifted (`:2071-2074`, `:2093-2098`).
- `src/libslic3r/PrintConfig.cpp:633-637` — if no inside path exists, the original travel is kept.

`engine/comb_travel.py` copies that boundary walk. The ring is 1.55 mm inside the outer-wall loop, which is the gate's 1.5 mm interior rather than the live 0.5 mm safe band. A straight line that already sits in that interior is kept. Otherwise the path walks the shorter arc of the ring. A connector from an endpoint to the ring is split under 1.0 mm only when it is at most 2.2 mm, so the entry itself is not counted as a wall ride. A longer connector is not split.

The live fallback lifts (retract plus a hop) when the centerline cannot stay in the 0.5 mm band. This pass does not add a retract or a Z move. A centerline through a section thinner than about 3.1 mm sits inside the gate's 1.5 mm wall band for more than 1.0 mm, so it fails the frozen gate. Those travels are left as they are in t2979 and listed. That includes heel layers 338–346, where the 1.55 mm inset is empty.

## Result

`ApexCore_Single_Insole_ContinuousWalls_t2997.gcode`

sha256 `7b4e1f110b66e5fd62543963936f1056f1f7c1495a0653d6af0d418531da04f3`

Source is t2979, sha256 `94d01a539bd181ebfee15da94178755b1391e00c1d8f93aa0117cf7565a5059f`. The post-pass rewrote 1,803 second-half travels onto the comb ring and left 1,455. Of those left, 794 have no point of the 1.55 mm inset within 6 mm (`no_comb_inset`) and 661 have a connector that stays in the 1.5 mm band for more than 1.0 mm (`wallband`). The full list, with layer and endpoints, is `comb_travel_t2997_report.json`.

The frozen `travel_map_gate.py` (not edited, not committed) counts a travel as a fail when more than 0.2 mm of it lies outside the outer-wall polygon, or more than 1.0 mm of it lies within 1.5 mm inside that polygon. It does not skip the underside seam lines.

| File | Second half outside | Second half wall-band | All layers (outside, wall-band) |
| --- | --- | --- | --- |
| t2979 | 56 | 3,226 | (59, 4,054) |
| t2997 | 56 | 1,423 | (59, 2,251) |

The 56 outside moves are unchanged. 24 of them are the `;underside seam adjustment` lines and stay. The other 32 are on layers 338–346, where the cross-section is a thin sliver and there is no 1.5 mm interior to walk. Per-layer counts for layers 173–346 are in `travel_map_t2979_counts.json` and `travel_map_t2997_counts.json`. The gate's own JSON and plots are `travel_map_t2979.json`, `travel_map_t2997.json`, and the matching `_perlayer.png` / `_worst.png`.

Heel layers, t2997 gate fails (the seam line is one of the outside count):

| Layer | Outside | Wall-band |
| --- | --- | --- |
| 338 | 3 | 13 |
| 339 | 1 | 8 |
| 340 | 5 | 8 |
| 341 | 5 | 8 |
| 342 | 7 | 3 |
| 343 | 5 | 5 |
| 344 | 5 | 1 |
| 345 | 5 | 0 |
| 346 | 5 | 0 |

Worst second-half layers after the pass, by fail count: 288 (28), 294 (24), 269 (23), 287 (23), 295 (23), 284 (21).

Previews, t2979 on the left and t2997 on the right (black outer wall, grey inner wall, green 1.5 mm inset, blue travel):

- `preview_t2997/layer_269.png`
- `preview_t2997/layer_288.png`
- `preview_t2997/layer_340.png`
- `preview_t2997/layer_344.png`

Layers 340 and 344 have no green inset. Their travels are the t2979 lines.

## What stayed the same

Checked against t2979 with the travel lines removed from both files. The remaining lines match, so these did not change:

- Outer surface and every extrusion, so wall geometry, E per mm, infill, and extrusion speeds are unchanged.
- Temperatures, fan, and layer-change placement, including every `G1 Z`.
- Retraction: the E-only lines are identical (still `G1 E-0.5 F1800` at the layer change only). No travel retract and no Z hop were added.
- Every `;underside seam adjustment` (343 lines, byte-identical).
- Every travel on layers 0–172, byte-identical.
- Start and end code.
- t2962 itself: sha256 `be4b294105f9b2ddaf19437d760bfb7e86b1a82db425b070bffcd1ec85b25b11`.
- `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode`: sha256 `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`.

Targeted tests: `python3 -m unittest test_comb_travel.py test_continuous_walls.py` (8 tests). The full Phase 1 suite was not run.
