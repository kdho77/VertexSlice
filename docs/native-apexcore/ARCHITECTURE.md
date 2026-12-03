# Native ApexCore

`VS_APEX_CORE_NATIVE=1` slices an orthotic STL to G-code inside `run_apex_core` and returns. Orca does not run, and nothing rewrites the file afterward. The flag defaults off. Unset, the process is the current Orca chain and the G-code bytes are unchanged.

Production stays on that Orca chain until a physical print of this path is accepted. The flag is the fallback.

## Pipeline

1. **Placement.** `prepare_orthocad_insole_stl` (the same call the Orca chain uses) negates Y, rotates 270° for toe-first, drops Y/Z to 0, and centers X at 140. The native map then uses `x_offset=0`. A 3MF uses the same placement. Each modifier mesh is sliced on the same planes and its gyroid uses that region's density. An unknown volume subtype, a pattern other than gyroid, or two regions of different density that overlap on a layer is not sliced natively.
2. **Layer intersection.** Numpy cuts every triangle with the belt plane `y + z = plane_z(i)` from `constants.plane_z` (`sqrt(2) * 0.46` mm). Segments are stitched into closed loops. A layer whose open chains are longer than 1 mm is refused (non-manifold). A zero-length degenerate chain is kept and not extruded.
3. **Polygons.** Triangles are split into shells that share vertices, and each shell is sectioned on its own. The solids are unioned. A leader that overlaps the toe is the same solid as the insole, including a layer where the toe tip's outline sits inside the leader, so the neck and the toe strip under it print. A shell whose sampled vertices all lie inside a larger shell is an engraved cavity and its loop is subtracted, so a name letter stays a hole. Within one shell, a loop strictly inside another (leftover under 0.2 mm² and within 0.05 mm is section noise) is a hole only when a point just inside it is not in that shell. The solid counter of an O is in the shell and stays material. A leader that does not touch the insole stays its own outer. The slicer does not draw these loops. They come from the STL.
4. **Walls.** Shapely `buffer` insets the material by half a 1.00 mm bead for the outer centerline, then by one bead minus `OVERLAP` (0.230 mm) for the inner wall. Each loop is closed. The start vertex is the lowest machine Y on that loop. The direction is not reversed and X is not mirrored, so a plantar name keeps the STL's reading direction.
5. **Skin.** Two 1.00 mm walls. Where an interior remains, `gyroid.gyroid_chains` builds the engine gyroid (marching squares on `sin/cos`, step 0.45 mm, not Orca's gyroid). The 26% period scale stays 2.12, the scale the approved reference was printed with. The other production presets use a scale proportional to that lock: 14% → 3.664, 20% → 3.144, 32% → 2.018, 38% → 1.523. Any other percent is refused. A hardness region is clipped out of the base region and filled at its own scale. Shapely clips those chains so the bead overlaps the inner wall by 0.230 mm. A section too thin for that interior is walls only. The first 3 layers are bottom shells (`bottom_shell_layers`) and use concentric rings only if an interior remains. There is no top shell (`top_shell_layers` is 0).
6. **Travel.** Each layer ends on its outer seam, so the next bare belt advance is on the bottom face. The move to the new seam is a non-extruding travel after that advance. A move that Shapely covers with the material (0.15 mm) and that does not meet a wall away from its endpoints is straight. A point within 0.55 mm of a loop still belongs to that loop. A move whose ends lie in one loop uses `comb_travel.plan_travel`, then `route_in_polygon`, then `heel_route`, and the path is kept only when it stays within 0.30 mm of the material. A move between two loops that do not touch (the insole and a separate leader) is a straight non-extruding hop, and only when that hop does not enter a hole and its leak is not within 2.1 mm of a letter. A hop that shaves a name-letter notch is combed, not cut across the outline. A hop longer than 2 mm retracts 1.5 mm at F1800 and primes the same amount. A chord across a notch, a letter, or a wall is rejected.
7. **Flow and belt.** `extrusion.extrusion_length` uses the wide-bead area `h*(w-h)+pi*h*h/4` at 1.75 mm filament, relative E (`M83`). Each layer advances the belt with a bare `G1 Z`. Feeds: travel 212 mm/s (F12720), outer wall 35 mm/s (F2100), inner wall 42 mm/s (F2520), sparse infill 60 mm/s (F3600), first layer 10 mm/s (F600), then slowed so a layer lasts at least 4 s. F2100 and F3600 are the approved t3038 print. The executable start and end stay the production bookends: resolved `PRINT_START` (225°C, pressure advance 0.05, fans S127 and P1 S63) and `MACHINE_END_GCODE` from `validation/apex_gcode_bookends.py` (`G1 E-1`, homing, `PRINT_END`). The t3038 file also has a `G90`, a second `M83`, and `M204 S4000` in the start block. Those lines are not added. The bookends already match production Orca.
8. **Validation, then the file.** `native_validate.motion_defects` runs on the emitted text before the caller writes. Any XY move, extruding or not, that leaves the layer outline by more than 0.6 mm fails, except a non-extruding hop between two loops that does not enter a hole and whose leak stays more than 2.1 mm from a letter. An extruding move straight after the belt advance fails unless its middle lies on the wall or infill path. The same pass checks closed walls, seam on the bottom face, E in `(0, 20]`, skin overlap at least 0.15 mm, handedness `LEFT` or `RIGHT` from the toolpath (`hand_classify`), and print direction (the low-Z end is the thin toe). A missing leader is reported and does not fail the slice, because the STL may not contain one.
9. **Fallback.** `run_apex_core` catches a native refusal (unsupported density, wall count above 2, print direction other than toe-first, unknown region type or pattern, overlapping regions, non-manifold or unreadable mesh, validation failure) and a slice over 14 s, then runs the existing Orca chain. The reason is `stats["native_fallback"]`. The customer spec is not rewritten to something the native path can print. `ModifierRegionsNotApplied` still fails closed, because the Orca chain refuses those files too. With the flag unset, this branch is not entered and the G-code bytes stay on the Orca chain.

## What is not this path

`experiments/native_slicer_handoff/engine/toolpath.py` still fills only an axis-aligned rectangle. It is not called for an insole. `VS_APEX_CORE_REWORK=t3038` is the older post-slice rewrite and is not applied when the native flag is on.

## Handoff

### Done

- Overlapping shells are unioned per layer. A leader that overlaps the toe, and a layer where the toe tip's outline sits inside the leader, prints as one solid. The neck bridge and the toe strip under it are in the sliced section.
- An engraved letter stays a hole. A shell that sits inside a larger shell is the cavity. Within one shell, a contained loop is a hole only when its interior is not material, so an O's counter stays solid.
- A retracted hop that leaves the outline within 2.1 mm of a letter is combed. A hop between two islands that do not touch, and whose leak stays clear of a letter, is still the straight 1.5 mm retract.
- Outer wall feed is F2100 (35 mm/s) and sparse infill is F3600 (60 mm/s), matching the approved t3038 print. Inner wall stays F2520, first layer F600, travel F12720.
- On the sample insole plus an OrthoCAD-dimension leader (15×3 mm bridge, 20 mm deep, 10 mm high, width 20 to 30) and an L cavity, the unprinted neck went from 94.7 mm² (3 layers, 41.0 mm² worst) to 0.00 mm² across 6 layers. Leader solid missing from the section went from 106.7 mm² to 0.00 mm². Slice time 12.71 s. A 124,126-triangle mesh of the same insole, a tessellated leader, and the letter sliced in 13.05 s with the letter still a hole and no move outside the outline. The 14 s chain limit is unchanged.

### Open

- No printer run of the overlapping-leader mesh, and no byte compare against an Orca slice of that mesh.
- The t3038 reference still has `G90`, a second `M83`, and `M204 S4000` in the start block. Native does not emit them. The native start and end stay the production Orca bookends.
- A closed letter counter on a real engraved name is solid again, but a hop from the foot into that island still has to cross the stroke. That hop is rejected, so a name whose counters are separate islands can fall back to Orca.
- G1 layer-change misses are the same class as the t3038 reference and were not retuned here.

### Decisions

- Union shells, and subtract only a true cavity. A loop inside another loop is not automatically a hole: the toe tip on a tall leader layer is solid, and punching it was the neck gap.
- Do not copy the t3038 start-block extras. Report them, leave the bookends on production Orca.
- Do not raise `NATIVE_TIME_LIMIT_S` (14 s). The 125k mesh fits under it without a faster section pass.
- Notch hops are not exempt island hops. A disconnected leader still is.
