# Native ApexCore

`VS_APEX_CORE_NATIVE=1` slices an orthotic STL to G-code inside `run_apex_core` and returns. Orca does not run, and nothing rewrites the file afterward. The flag defaults off. Unset, the process is the current Orca chain and the G-code bytes are unchanged.

Production stays on that Orca chain until a physical print of this path is accepted. The flag is the fallback.

## Pipeline

1. **Placement.** `prepare_orthocad_insole_stl` (the same call the Orca chain uses) negates Y, rotates 270° for toe-first, drops Y/Z to 0, and centers X at 140. The native map then uses `x_offset=0`. A 3MF is refused: hardness regions are not applied on this path.
2. **Layer intersection.** Numpy cuts every triangle with the belt plane `y + z = plane_z(i)` from `constants.plane_z` (`sqrt(2) * 0.46` mm). Segments are stitched into closed loops. Open chains are not extruded.
3. **Polygons.** Shapely builds one polygon per loop. A loop inside another becomes a hole (a name letter). A loop outside becomes its own outer (the leader). Both come from the STL. The slicer does not draw them.
4. **Walls.** Shapely `buffer` insets the material by half a 1.00 mm bead for the outer centerline, then by one bead minus `OVERLAP` (0.230 mm) for the inner wall. Each loop is closed. The start vertex is the lowest machine Y on that loop. The direction is not reversed and X is not mirrored, so a plantar name keeps the STL's reading direction.
5. **Skin.** Two 1.00 mm walls. Where an interior remains, `gyroid.gyroid_chains` builds the engine gyroid (marching squares on `sin/cos`, step 0.45 mm, not Orca's gyroid) at period scale 2.12 so the volumetric density is 26%, the production sparse density. Shapely clips those chains so the bead overlaps the inner wall by 0.230 mm. A section too thin for that interior is walls only. The first 3 layers are bottom shells (`bottom_shell_layers`) and use concentric rings only if an interior remains. There is no top shell (`top_shell_layers` is 0).
6. **Travel.** After each bare belt advance, the move to the new seam is a non-extruding travel. A move that Shapely covers with the material (0.15 mm) is straight. Anything else uses `comb_travel.plan_travel`, then `route_in_polygon`, then `heel_route`. A hop longer than 2 mm retracts 1.5 mm at F1800 and primes the same amount. A hop that still cannot be routed is rejected.
7. **Flow and belt.** `extrusion.extrusion_length` uses the wide-bead area `h*(w-h)+pi*h*h/4` at 1.75 mm filament, relative E (`M83`). Each layer advances the belt with a bare `G1 Z`. Feeds are the production profile: travel 212 mm/s, outer wall 26, inner wall 42, infill 26, first layer 10, then slowed so a layer lasts at least 4 s. The executable start and end are the production bookends: resolved `PRINT_START` (225°C, pressure advance 0.05, fans S127 and P1 S63) and `MACHINE_END_GCODE` from `validation/apex_gcode_bookends.py` (`G1 E-1`, homing, `PRINT_END`).
8. **Validation, then the file.** `native_validate.motion_defects` runs on the emitted text before the caller writes. Any XY move, extruding or not, that leaves the layer outline by more than 0.6 mm fails. An extruding move straight after the belt advance fails unless its middle lies on the wall or infill path. The same pass checks closed walls, seam on the bottom face, E in `(0, 20]`, skin overlap at least 0.15 mm, handedness `LEFT` or `RIGHT` from the toolpath (`hand_classify`), and print direction (the low-Z end is the thin toe). A missing leader is reported and does not fail the slice, because the STL may not contain one.

## What is not this path

`experiments/native_slicer_handoff/engine/toolpath.py` still fills only an axis-aligned rectangle. It is not called for an insole. `VS_APEX_CORE_REWORK=t3038` is the older post-slice rewrite and is not applied when the native flag is on.
