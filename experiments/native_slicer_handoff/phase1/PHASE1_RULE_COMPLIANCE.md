# Phase 1 rule-compliance report (Cap 4/3)

Both ramp files and the insole travel copy remain experimental and unauthorized for printer execution. This cap copies deployed Orca Avoid crossing walls into the native travel path. It does not start general-purpose insole slicing. These measurements are the builder's report, not the independent grade, and they are not a declaration of manufacturing equivalence.

## Hard prohibition

You may not change the outer surface, the bottom-center seam, layer-change placement, or surface quality. Never put seams or layer changes on the top surface or the sides. Never add a travel that crosses the intended top, a side, or a perimeter wall. Every non-extruding travel during part construction must stay inside the actual part boundary for its entire path. Endpoint-only checks are not enough. This is a hard manufacturing requirement with zero permitted violations, not an optimization target. V3 layer transitions stay bare G1 Z… F600 at machine (140.000, 0.090), 146 layers, same Z sequence. Wall geometry, layer height 0.46 mm, wall overlap 0.230 mm, temperatures, extrusion parameters, and speeds stay unchanged. Top-surface travel hits must be 0. Side hits must be 0.

The outer surface, the bottom-center seam, layer-change placement, and surface quality were not changed. Seams and layer changes stay at the belt-center bottom. No seam or layer change was placed on the top or a side. The travel rule is no longer the rectangle top-or-side test in `crosses_top_or_side`, and it is not an STL-outline test. A travel is kept as a straight chord only when the whole chord misses that layer's outer and inner walls. Otherwise it walks the shorter interior side of the crossed wall, with the approach ending on the wall and a short inward step off the centerline. `max_travel_detour_distance = 0`, so a long walk is not replaced by the direct chord.

Both ramp files have 146 layers and 145 bare `G1 Z… F600` advances at machine (140.000, 0.090). 145/145 beaded advances match V3. Wall overlap on the density build is 0.230 mm. Temperatures, extrusion parameters, and speeds were not changed. Top-surface pre-wall hits and side pre-wall hits, by the older pre-TYPE rectangle method, are 0. That older method is not Avoid crossing walls. The full-trajectory wall check is also 0 on both ramp files and on the contained insole, in this builder's count.

## What was not edited

- `validation/belt_gcode_gate.py` was not edited. Its SHA-256 is still `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995`.
- `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode` was not edited. Its SHA-256 is still `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`.
- Nothing under `experiments/native_slicer_handoff/grader/` was edited. The grader bar is not declared met.
- `reference_bundle/` and `REFERENCES.md` were not edited. The failed insole's bytes are unchanged.
- `ramp_candidate.gcode` is not an acceptance file. The 4.41 mm period was not applied to the travel-only gyroid.
- Item 6 was not implemented. Rectangle-only planning was not replaced with polygon slicing. No anatomical insole STL was sliced. The insole file is a travel rewrite of an existing G-code file.
- This run did not print, merge, deploy, or upload. Nothing was marked ready. The header remains `EXPERIMENTAL CANDIDATE — UNAUTHORIZED FOR PRINTER EXECUTION`. The native entry says `NOT AUTHORIZED FOR PRINTER EXECUTION`.

## Precision

`GYROID_POS_MIN = 0.993770` is gone. The travel-only lock is the exact fraction 14406/14495 = 0.9938599517074853, and the median 0.717238 mm. Rounded 0.993860 is not the lock. That lock is not applied to the density file. The density file is compared with V3.

## Unresolved safety-rule conflicts

Native validation runs the production rule functions without setting `slicer=orcaslicer`. It exits 1. It does not treat SLICER-SKIP as a pass. The production CLI still returns SLICER-SKIP on the experimental header. That skip is not a pass. The production gate was not edited.

R3-NO-Z-ONLY fails both candidates and V3 the same way: 145 Z-only moves, first `G1 Z1.301 F600`. Travel-only first at line 56. Density first at line 57. V3 first at line 59. R3 was not disabled and no X or Y word was added to the Z move.

R8-Z-STEP warns on both files: average step 0.651 mm versus the gate's expected ~0.283 mm. That is the printed 0.46 mm belt step. It was not silenced.

R6-Y-HOPS is labeled OK and still prints a heuristic "Y-lifts / 145 retracts" count (1054 on the travel-only file, 565 on the density file). Those Y moves are in-plane travels, not added gantry lifts. The heuristic was not changed and was not turned into a pass by disabling a rule.

## Avoid crossing walls and retraction

Copied from the deployed ApexCore locks, not invented:

- reduce_crossing_wall = 1
- max_travel_detour_distance = 0
- reduce_infill_retraction = 1
- retraction_length = 0
- filament_retraction_length = 0
- retract_when_changing_layer = 0
- filament_retract_when_changing_layer = 0
- retraction_speed = 30
- deretraction_speed = 30
- filament_retraction_speed = 30
- z_hop = 0

No retract was added on an interior travel. The belt-advance `G1 E-0.5 F1800` / bare `G1 Z… F600` / `G1 E0.50 F1800` pair is unchanged. The ending `G1 E-1` is unchanged.
