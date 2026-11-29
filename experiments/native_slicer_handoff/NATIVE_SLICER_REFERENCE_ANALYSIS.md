# Native slicer reference analysis (Phase 0)

The public test ramp is a 36 mm wide wedge. It starts thin, about 1.5 mm, and rises to about 10 mm over 85 mm, with the seam in the middle of the face that rides on the belt. Thin sections are solid plastic. Thicker sections use two walls and a gyroid fill. This phase only measured that file and the current slicer. It did not change how any insole is sliced, and it did not send anything to a printer.

The public file's checksum matches the handoff. The private original ramp, the real insole mesh, the experimental insole G-code, the Cura reference, and ramp v2 were not on this machine. Anything that needed those files is marked blocked, not guessed.

The recipe that wrote the ramp is not in the repository. The extrusion math, the speeds, the seam, and the wall overlap are measured. The gyroid formula is not. A textbook gyroid was tested against the toolpath and does not fit.

The ramp moves the belt by itself 146 times. That pattern fails an existing safety rule (no belt move without a nozzle move). The checker that ships today never looks, because it does not recognize the file as Orca output and skips every rule. A coupon that printed well does not cancel the rule. The next phase is not started. It has to satisfy the rule, not weaken it.

Numbers below come from `analyze_public_ramp.py` on the public ramp unless a sentence says otherwise.

## Scope

Phase 0 of `IMPLEMENTATION_SPEC.md` only. No engine, no server edit, no Docker or Railway edit, no merge, no printer command. Orca remains the only engine. New files are analysis only, under `experiments/native_slicer_handoff/`.

| Source of a conclusion | Meaning in this report |
|---|---|
| Public ramp | Measured from `references/approved_ramp_v3.gcode` |
| Repo, read-only | Read from the listed server, gate, Docker, and profile files at `main` `97f117af1c` |
| PR #58 documents | Read from that branch. Not re-run. Not an approved engine |
| Blocked | Private bundle absent. No number invented |

## Inputs

Public ramp SHA-256 is `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`. It matches `REFERENCES.md`. 35,383 lines.

`validation/test_models/orthocad_sample_top_insole.stl` is present, SHA-256 `6c67e279aa33ea15bd6ffb0c9ba8feecee907d73dfdc5eacadda24e09052df14`, 74,940 triangles, axis-aligned span 273.10 × 92.69 × 25.24 mm. It was not sliced. It is not `ApexCore_Single_Insole.stl`.

Blocked, listed only so the hashes stay with the phase record: original ramp `5ded7340…`, `ApexCore_Single_Insole.stl` `8eabb8d5…`, experimental insole G-code `59885df7…`, `cura_reference_1mm.gcode` `e54731ff…`, ramp v2 `33292f15…`. The handoff's claim that the public motion matches the original except one redacted comment was not byte-checked.

## Known, inferred, unknown

| Item | Label | Why |
|---|---|---|
| File hash, 146 layers, `Z = round(i · √2 · 0.46, 3)` | Known | Exact match, max error 0 |
| Outer bead faces span 36.00 mm, centered at X=140 | Known | Span 35.999–36.001 mm |
| Annotation thickness = outer-face Y span / √2 | Known | Max error 0.0008 mm on all 146 layers |
| Annotation slope `1.5 + 0.1·station` after the toe | Known | Max error 0.0005 mm on 144 layers with station > 0.2 |
| Commanded feeds, temps, fans, pressure advance, M82 then M83 | Known | Read from the executable lines, not from the config block |
| Extrusion `A = h·(w−h) + π·h²/4`, `h = 0.46`, for every move | Known | 15,645 moves, max relative error 8.1×10⁻⁶. No move has `w < h` |
| Peak flow 27.462 mm³/s | Known | Layer 21 gap bead, width 1.09372 mm at 60 mm/s. Five segments. None over 35 |
| Outer seam at (140.000, 0.090) on every layer | Known | 0 of 146 loops miss that point at start or end |
| Belt-contact centerline pinned at Y=0.090 | Known | The only bottom Y in the file |
| Adjacent beads overlap 0.230 mm in machine X and in machine Y | Known | Constant on thin skins, gap fill, and all 119 two-wall layers, all four sides |
| 146 standalone `G1 Z… F600` moves | Known | Gate R3 counts 145 of them (the first is before the first extrusion) |
| Shipped belt gate CLI result is a skip, not a pass of the rules | Known | Slicer detected as `unknown` |
| Orca `efix` was not applied | Known | X, Y, and diagonal moves share the same filament per gantry millimetre, and that rate is the formula above. `efix` would have changed the Y rate |
| Vertical toe to 1.5 mm, then a straight ramp, rear face on the plane `y+z = 95` | Inferred | Annotations and the envelope fit that solid. The rear face is not a second slope in the toolpath. The mesh is not in the repo |
| One bead width per solid layer, extra loops when one loop cannot cover the section at 0.230 mm overlap, gyroid after annotated thickness 3.02 mm | Inferred | The layer classes line up with that rule. The source that chose the split points was not found |
| Offsets were computed in machine X,Y, not in a plane that is later stretched by √2 | Inferred | Overlap is the same on walls that run in X and walls that run in Y. PR #58 shows Orca's own output does the opposite |
| Gyroid paths are several open chains per layer and do not touch the inner wall | Known as geometry | Minimum distance from a gyroid endpoint to the inner-wall centerline is 0.62 mm. 0 of 28,362 endpoints are within 0.20 mm |
| Gyroid equation, period, and phase | Unknown | The file says "zero isosurface" and "phase advances with physical layer height". The usual formula does not put these points on the zero set |
| Behavior for a bead narrower than the layer height | Unknown | Narrowest bead in the file is 0.700 mm, above 0.46 mm |
| Original generator | Unknown | Not in this tree, not on the PR #58 experiment branch, not in committed Python or Markdown under those names |
| Motion identical to the private original; Cura speed comparison; insole peak 29.64 mm³/s | Blocked | Those files are not here |
| Deployed Railway image | Not verified | Repo Docker file was read. The running image was not pulled or started |
| Body of `PRINT_START` | Unknown | The line is a macro call. Its definition is not in the file |
| Footer time 28m 29s | Conflicts with the motion | See below. Filament footer matches. Time footer does not |

## Geometry from the public ramp

Machine frame used below, which is also the 45° belt map in the spec: `X = x`, `Y = √2 · z`, `Z = y + z`. A layer is one plane of constant `Z`. Distance inside that plane is `√(dX² + dY²)`. Physical layer height `h = 0.46` mm, so the plane steps by `√2 · 0.46 = 0.650538…` mm. Every layer comment `Z` is exactly `round(i · √2 · 0.46, 3)` for `i = 1…146`. First `Z` is 0.651. Last is 94.979. Mean step is 0.650538 mm. The three-decimal comments wobble between 0.650 and 0.651 because of rounding, not because the step changes.

Outer solid faces:

- X faces at 122 and 158, span 36.00 mm, center 140. The centerline is inset by half the local bead width, so the centerline X moves when the width moves. The faces do not.
- Bottom centerline is Y=0.090 on every layer, including the toe line.
- Top centerline sits so the outer-face Y span equals `annotated thickness · √2`.

Annotated station and thickness obey `station + thickness = Z` within 0.001 mm (the comment rounding). For station > 0.2 mm, `thickness = 1.5 + 0.1 · station` within 0.0005 mm. Last point: station 84.981 mm, thickness 9.998 mm, `Z` 94.979 mm. That is the 1.5 mm to 10 mm rise over 85 mm. It is not an assumption pasted onto the file. It is the fit of the file's own station comments, and those comments match the toolpath envelope.

Toe, from the same identity. Layers 1 and 2 have station 0 and thickness equal to `Z` (0.651 mm, then 1.301 mm), both under 1.5 mm. Layer 3 is the first plane past the 1.5 mm toe: station 0.411 mm, thickness 1.541 mm, and `1.5 + 0.1·0.411 = 1.541`. So the front face is vertical at `y = 0` up to `z = 1.5` mm. It is not a 45° front bevel.

Rear. The slope formula still holds on the last layer. There is no second slope in the toolpath. `Z` of the last plane is 94.979 mm, one layer step short of 95 mm. A rear face on the plane `y + z = 95` is parallel to the layers, runs from `(y=85, z=10)` to `(y=95, z=0)`, and adds 10 mm of plantar length past the top edge. That matches the header sentence. It is inferred: the solid is not in the repo, and no layer draws a separate bevel outline. The 10 mm is the in-plane `y` span of the last section (from the top point down to the belt), not an extra 10 mm of toolpath.

What "thickness" is, and what it is not. The annotated thickness is the full outer-bead envelope height divided by √2. The bottom of that envelope is `Y = 0.090 − w/2`, which is negative on every layer: from −0.300 mm (narrowest bottom bead) to −0.554 mm (widest, 1.288 mm). The nozzle centerline never goes there. It stays at Y=0.090. At the thick end the envelope height is 9.998 mm, while the part of the envelope that is above Y=0 is 13.729/√2 = 9.71 mm. The header's "10 mm" is the envelope height, including the portion of the nominal bead that crosses the belt plane. A reader who insets the bottom centerline by `w/2` from Y=0 will not reproduce this file: for a 1.00 mm bead that inset is Y=0.500, and the file uses 0.090.

Layer classes, from the toolpath types, not from the 3 mm story:

| Layers | What is printed | Count |
|---|---|---|
| 1 | One toe bead, width 0.920 mm, not a closed loop. Two halves at 10 mm/s with a travel back along the bead | 1 |
| 2–5 | One closed outer loop. No infill. Width grows 1.035 → 1.288 mm. Top and bottom skins overlap by 0.230 mm | 4 |
| 6 | One gap rectangle plus a short interior splice. Shared width 0.780 mm | 1 |
| 7–21 | One gap-fill rectangle plus the outer loop. Shared width grows 0.801 → 1.094 mm | 15 |
| 22–27 | Two gap-fill rectangles plus the outer loop. Shared width 0.820 → 0.889 mm | 6 |
| 28–146 | Inner wall, outer wall, both 1.000 mm, plus gyroid. Gyroid width starts at 0.700 mm and is 1.000 mm from layer 36 | 119 |

The SOLID/SPARSE comments switch between layer 27 (station 14.604 mm, annotated thickness 2.960 mm) and layer 28 (station 15.196 mm, annotated thickness 3.020 mm). That is the measured transition. It is the annotated envelope thickness crossing 3 mm. It is not a 3 mm air gap. The clear opening between the inner faces of the outer beads is 2.41 mm on the last solid layer and 2.27 mm on the first gyroid layer. The opening gets smaller at the switch because the wall jumps to 1.00 mm and a second wall appears. A later engine that waits for 3 mm of air will not match this coupon. The spec is right that a universal 3 mm air cutoff should not be copied onto an insole. This coupon's own switch is still a thickness threshold, and the threshold is 3.02 mm of envelope height.

## Belt transform and efix

The map `X = x`, `Y = √2 · z`, `Z = y + z` is the right reading of this file, with two extra facts.

- Sign and handedness. Y grows from the belt toward the top of the part. Z only increases, from the thin end, so the print is toe-first along the belt. The outer loop leaves the center toward +X, then +Y, then −X, then back. That is counterclockwise in machine X,Y. Left and right faces are symmetric about X=140. Nothing in the file mirrors the ramp.
- The 0.090 mm pin is not produced by applying the map twice, and it is not the production insole offset. PR #58 records `y_mach_offset = -1.146` on the OrthoCAD candidate. Shifting this ramp by that amount would move the top face as well as the bottom. The top face here tracks the thickness formula relative to the pinned bottom, so that production offset is not in this file.
- In-plane length `√(dX² + dY²)` is what the extrusion uses. Median filament per gantry millimetre is 0.172367 on pure X moves, 0.172367 on pure Y moves, and 0.172367 on diagonals. A second copy of the belt stretch, or Orca's `sec²` extrusion length, would have made the Y rate about √2 times the X rate.

Orca `efix`, as PR #58 describes it, multiplies relative E by `√(dX²+dY²) / √(dX²+2 dY²)` on coordinates that are already machine coordinates. That factor is 1 on a pure X move and `1/√2` on a pure Y move. This file does not have that split. `efix` was not applied. Running it on this file would make the Y beads light. The spec's "do not apply efix twice" is the right warning for a later engine: this reference has zero applications, and the correct E is already the gantry length times the rounded-rectangle area.

## Profile that was commanded

Executable prefix, in order: `M201 X5000 Y5000 Z100 E5000`, `M203 X500 Y500 Z20 E60`, `M204 P10000 R1000 T10000`, `M205 X10 Y10 Z0.40 E2.50`, `PRINT_START`, `M104 S225`, `M109 S225`, `SET_PRESSURE_ADVANCE ADVANCE=0.05`, `M82`, then `M83` on the next line, `M106 S127`, `M106 P1 S63`, `G90`, `M83` again, `M204 S4000`. There is no `G28` before the first move. `PRINT_START` is not defined in the file. There is no bed-temperature command before the print. The end sequence homes Y and X, turns heaters off, retracts 1 mm, and calls `PRINT_END`.

Final extrusion mode is relative. `M82` is issued and immediately replaced. Per-layer retract is `E-0.5` at `F1800` (30 mm/s), then the belt move, then `E0.50` at `F1800`. Net zero. The end retract is `E-1` at `F1200`.

Feeds, from the F words on extrusion and travel, converted by dividing by 60:

| Role | mm/s | Moves |
|---|---:|---:|
| Outer wall, belt-facing edge | 20 | 290 |
| Outer wall, the two toe-cap halves | 10 | 2 |
| Outer wall, sides and top | 35 | 435 |
| Inner wall | 35 | 595 |
| Gap infill | 60 | 140 |
| Gap infill, two splice segments | 10 | 2 |
| Gyroid | 60 | 14,181 |
| XY travel | 200 | 1,198 |
| Belt advance `G1 Z` | 10 | 146 |

That is the spec's speed list, measured rather than copied from the header. The header states the same numbers. The config block does not.

Fans: `M106 S127` is 127/255 = 49.8%, and `M106 P1 S63` is 24.7%. Pressure advance 0.05 is commanded with `SET_PRESSURE_ADVANCE`, which is a macro, not a standard Marlin word. Nozzle setpoint is 225 °C, waited on with `M109`.

`M204 S4000` comes after `M204 P10000 R1000 T10000`. On Marlin the `S` form is the legacy word that sets print, travel, and retract acceleration together. This report does not claim a particular firmware build. Both lines are in the file. The later one is `S4000`. The config block's 8000 and 10000 are not what the motion preamble commands.

Metadata that disagrees with the motion:

| Where | Says | Motion does |
|---|---|---|
| Header `;Dimension: … 0.400` | 0.40 mm nozzle | Beads from 0.70 to 1.29 mm. Config `nozzle_diameter = 1`. Header comment says 1.00 mm |
| Config `outer_wall_speed = 26`, `inner_wall_speed = 42`, `sparse_infill_speed = 26`, `gap_infill_speed = 26`, `travel_speed = 212` | Those mm/s | 35, 35, 60, 60, and 200 |
| Config `max_layer_height = 0.32` | Cap 0.32 mm | Layer height 0.46 mm, also written in the same config block |
| Config `enable_pressure_advance = 0` | Off | `SET_PRESSURE_ADVANCE ADVANCE=0.05` is in the executable, and `pressure_advance = 0.05` is also in the config |
| Config `retraction_length = 0` and `filament_retraction_length = 0` | No retract | `E-0.5` on 145 layer changes and `E-1` at the end |
| Config flow ratios (`filament_flow_ratio = 1.03`, outer 1.0142, inner 1.1003, gap 0.9011, first layer 1.4215) | Scale the area | E matches the bare rounded-rectangle area. A 1.42× first-layer ratio would have missed the toe bead. It fits the bare formula |
| Config `default_acceleration = 8000`, travel 10000 | Those | Preamble ends at `M204 S4000` |
| Footer `estimated printing time = 28m 29s` | 28.48 min | Integrating the commanded F values, ignoring acceleration, takes 15.17 min. Forcing every move to stop and restart at 4000 mm/s² takes 19.22 min. A 4 s minimum layer time changes that by about 0.1 min, because only 5 layers are that short. Junction smoothing makes the print faster than the stop-start bound, not slower. The footer is longer than either bound |
| Footer filament 5008.26 mm, 12.05 cm³, 14.46 g | Matches net E | Positive extrusion is 5009.26 mm. Net E, after the final 1 mm retract, is 5008.26 mm. Volume at 1.75 mm diameter is 12.05 cm³. Mass at density 1.2 is 14.46 g. The filament lines match. The time line does not |
| Config `wall_loops = 2`, `sparse_infill_density = 26%`, `gyroid` | Whole file | True only from layer 28. Layers 1–27 are solid and have one perimeter |

`scripts/g2b_heelmod/check_gcode.py` returns success on this file. It only checks that a config block exists, `print_direction` is `toe_first`, and `slow_down_layer_time` is 4. All three are in the appended block. The script does not read a move. A pass from it is not evidence about the toolpath.

## Extrusion, flow, bead envelope

Filament area `π·(1.75/2)²`. For width `w ≥ 0.46`, area `A = 0.46·(w−0.46) + π·0.46²/4`. Predicted E is gantry length times `A` divided by filament area. On all 15,645 extruding moves the relative error is at most 8.1×10⁻⁶, which is the rounding of E to five decimals. The same fit holds on X, Y, and diagonal moves. No flow ratio from the config block is in the E values.

No bead is narrower than the layer height. The minimum width is 0.700 mm (early gyroid). The maximum is 1.288 mm (layer 5 outer wall). There is no sample from which to learn a `w < h` rule. The spec is right that the formula must not be stretched into that region. This file cannot supply the replacement.

Volumetric flow is `A` taken from E (which matches the formula) times the commanded speed. Peak is 27.462 mm³/s, on layer 21, gap infill, width 1.09372 mm, 60 mm/s. The spec's 27.46 mm³/s is this peak, remeasured. Nothing exceeds 35 mm³/s. The private insole figure 29.64 mm³/s was not remeasured. The peak sits on the last single gap rectangle before the file switches to two gap rectangles and a narrower bead. That is consistent with the width being whatever the 0.230 mm packing needs, and 27.46 mm³/s being the flow that width happens to produce at 60 mm/s. It is not, by itself, proof of a separate numeric cap inside the generator. The spec's 35 mm³/s ceiling is a config value (`filament_max_volumetric_speed = 35`), not a flow this file reaches.

Overlap. On every two-wall layer the centerline gap between outer and inner is such that `(w_outer + w_inner)/2 − distance = 0.230` mm, on the belt edge, the top edge, and both sides. The spread around 0.230 mm is under 0.001 mm. The same 0.230 mm is the overlap between top and bottom skins on layers 2–5, and between the outer wall and the gap fill, in X and in Y. PR #58's machine-frame note is the contrast: Orca plans an isotropic inset and the belt map then stretches the Y spacing by up to √2, so after `efix` the Y-separated walls have air. This ramp does not. Its overlap is already equal in machine X and machine Y. A native engine that insets in the virtual plane and then applies the belt map will not match it. Insetting in the machine metric will.

The nominal rounded-rectangle envelope of the belt-facing bead crosses Y=0, as the bottom-face numbers above say. The gate's R11 does not look at that envelope. It looks at the commanded Y, which is 0.090. R11 passes. The crossing of Y=0 is the free-space width model of a bead whose center was pinned at 0.090 instead of at `w/2`. On the belt the plastic is squished onto the belt. The nozzle path does not dive.

X faces stay inside 122 to 158 within 0.001 mm. The exterior in X is the 36 mm width. The odd envelope is only the belt-normal direction.

## Seams, travels, and the gates

Every outer loop starts and ends at X=140.000, Y=0.090. That is the center of the belt-contact edge. The seam comment `C_SEAM_CENTERED_BELT_ADVANCE` is on layers 2–146 (145 times). Layer 1 has no such comment and still starts and ends at that point. No outer seam is on the top edge or on a side edge.

The layer's first extrusion is often not that seam. From layer 6 the first plastic is gap fill or gyroid, in the interior, and the outer loop closes later at the belt center. Calling the first extrusion "the seam" is the wrong test. The outer loop is the seam. It is centered.

Travels, proper intersections only (a hit counts when the crossing is in the interior of both segments, not at an endpoint):

| Travel vs wall | Count |
|---|---:|
| Any travel vs any outer-wall segment | 0 |
| Gyroid "interior approach" vs the inner wall's belt-side edge | 119 |
| Gyroid "return to belt center" vs that same edge | 119 |
| Any other comment | 0 |

One travel is collinear with layer 1's only bead (the comment is "belt-only return"). That layer has no separate top. It is a retrace of the toe line, not a trip across the top skin. No travel on a later layer intersects the top edge. No travel leaves the outer face box by more than 0.02 mm.

So the coupon keeps the top surface and the outer wall clear of travel crossings. It does not keep the inner wall clear. Once per gyroid layer the nozzle travels from the belt center out to a gyroid chain, and once it comes back, and both of those segments cut the inner wall's belt-side edge away from X=140. Other gyroid hops stay inboard of that edge. Gyroid chains do not connect to the wall: the nearest endpoint is 0.62 mm from the inner centerline, about 0.12 mm outside the inner face of a 1.00 mm bead. The first sparse layer has 5 chains. The last has 7. They are open polylines with travels between them. Median segment length is 0.340 mm (sampling), maximum 1.57 mm.

The spec says no perimeter crossing. This approved file has 238 of them, all on the inner wall's belt edge, none on the top and none on the outer wall. That is a conflict. It is recorded below. It is not resolved by ignoring those 238, and it is not resolved by editing a gate.

### What the rules actually say

`validation/belt_gcode_gate.py`, as it runs from the command line on this file:

- Slicer detection reads the first 30 lines for `orcaslicer`, `orca slicer`, `orcabelt`, or `orca belt`.
- Line 2 says "not an Orca production slice". That does not match those strings.
- Detection returns `unknown`.
- `validate()` then returns immediately: `SLICER-SKIP`, no R rule runs, exit status success.

So the shipped command passes this file without inspecting the 146 belt-only moves. That pass is not a safety pass.

The same file, with the rules forced to run (the validator's slicer flag set to `orcaslicer`, which the command line will not do by itself):

| Rule | Result | What it measured |
|---|---|---|
| R1 Z constant inside a layer | Pass | One Z value recorded per layer |
| R2 no negative Z | Pass | |
| R3 no Z-only move | **Fail** | 145 moves. First counted at line 59, `G1 Z1.301 F600`. The rule text cites the v7 crash and says to use a combined XYZ layer change |
| R4 Z on at most 3 moves per layer | Pass | The one counted Z is the advance into the next layer, recorded while the parser still thinks it is on the previous layer |
| R5 extrusion has no Z | Pass | All 15,645 extrusions are XY only |
| R6 Y-lift heuristic | Pass | 427 lifts / 145 retracts. This rule is a warning at most. It did not warn |
| R7 first model layer Y | **Pass** | Y range [0.090, 0.090] mm. Limit is 2.0 mm, and Y must not be negative |
| R8 Z step near 0.283 mm | **Warn** | Measured average 0.651 mm. The constant 0.283 mm is `0.2 / cos(45°)`. This file's step is `0.46 · √2`, which is the matching quantity for a 0.46 mm layer. The rule warns. It does not fail |
| R9 Z only increases | Pass | |
| R11 gantry Y | **Pass** | No model move with Y < −0.05 mm. The Z-only moves do not change Y. They neither pass nor fail R11 by themselves. The Y that is present, 0.090, passes |

There is no R10 in this file. R7 is first-layer gantry height. R11 is gantry Y below the belt plane. Neither one is the Z-only rule. The Z-only moves fail R3.

`check_gcode.py` with no golden file: pass, for the config-block reasons above.

A physically approved coupon does not override R3, R7, or R11. On this file R7 and R11 already pass. R3 does not. Phase 1 does not get to delete R3 or to raise its limit because the coupon printed. The command-line skip is a hole in the checker. Closing that hole would be a gate change, and this phase does not make it. A later grader has to invoke the rule functions, not trust the command-line status of a file that does not call itself Orca.

## Generator search

Searched this branch's `experiments/`, the PR #58 experiment tree (`experiments/continuous_forefoot_repair/` on `cursor/continuous-forefoot-feasibility-65d9`), and git history for the comment strings that only this ramp uses (`C_SEAM_CENTERED_BELT_ADVANCE`, `PHYSICAL_RAMP_STATION`, `CUSTOM_GYROID`). The only hits are the ramp itself and the handoff spec that quotes it. No generator script, no notebook, no earlier experiment that emits this path. `REFERENCES.md` already says the generator was not recovered. This search agrees. Nothing in the table above that is marked inferred is a claim of source equivalence.

The gyroid comment is explicit and still not an equation: "CUSTOM_GYROID zero isosurface; nominal 26% periodic bulk density" and "gyroid_phase advances with physical layer height". The candidate `sin(kx)cos(ky)+sin(ky)cos(kz)+sin(kz)cos(kx) = 0` was evaluated on the gyroid midpoints in physical `(x, y, z)`, in machine `(X, Y, Z)`, and as a 2D slice with one phase per layer, for periods from 2 mm to 20 mm. The best median `|f|` was about 0.21 to 0.60. Points on the surface would sit near 0. A `sin·sin` variant was no better. The equation is unknown. Clipped-section fill (gyroid plastic divided by inner-face area times 0.46 mm) has median 0.23 and ranges from 0.07 to 0.38 across the 119 sparse layers. That spread is what clipping a periodic pattern into a growing wedge looks like. It is not a measurement that the bulk density is 26%, and it is not a reason to pretend the fit succeeded.

## Architecture on current main

`main` and `origin/main` are `97f117af1c48e94cf9403e0ee113abe0391ceed0`. The server, validation, Docker, and requirements files on this branch match that commit. The handoff commits only add `experiments/native_slicer_handoff/`.

| Spec claim | On this tree |
|---|---|
| `server/app.py` authenticates, exposes `POST /v1/slice`, `POST /v1/slice/jobs`, status, and result. `run_prepared_slice` calls `slice_stl` and sets the response headers | True. Auth is `X-API-Key`, and it is skipped when the key is still the default `dev-change-me`. Headers include seconds, RSS, profile, material, and the chain id when the chain sets one |
| `slice_stl` returns `(Path, stats)` and sends ApexCore and ApexLight through `run_material_chain` | True. ApexForge and ApexBounce stay on the Orca path and then get a forefoot-band edit. The spec does not mention them. That is an omission, not a contradiction |
| `server/chains/__init__.py` dispatches by material | True. Only `apex_core` and `apex_light`. Anything else raises |
| `apex_core.py` places a toe-first STL at X=140 and runs `slice_apexcore_g2b.py`, `postprocess_g2b.py match`, `pullback_v2.py`, `topfix_apexcore.py`, `check_gcode.py` | True for STL. A 3MF upload uses `prepare_belt_3mf` instead of the STL prep. The spec does not mention 3MF |
| `postprocess_g2b.py` contains extensive corrections and must not be reused as the native repair chain | The chain calls it. This phase did not read the postprocessor (it was outside the file list). The "extensive" part was not re-verified by reading |
| `profile_registry.py` and `validation/apex_insole_densities.py` hold the material and hardness contract | True. Extra Soft 14, Soft 20, Medium 26, Hard 32, Extra Hard 38, pattern name gyroid |
| Docker copies `server`, `validation`, `tools`, and named scripts, not a new top-level package | True. `COPY server /app/server` is line 75 of `Dockerfile.server`. `railway.json` builds that Dockerfile and starts `uvicorn server.app:app`. A package at `server/native_slicer/` is inside the existing copy. A package at top-level `native_slicer/` is not copied. No Docker or Railway edit is required for the first of those two locations |
| Requirements already include NumPy, Shapely, Trimesh, Manifold3D, FastAPI | True, pinned in `server/requirements.txt`. No SciPy, no pyClipper, no gyroid library. Shapely 2 is enough for offsets. A gyroid has to be written. Manifold3D is there for mesh booleans |
| PR #58 is not an approved implementation | Agreed. Its three reports are an Orca-settings and `efix` investigation. They document a √2 wall-spacing error this ramp does not have. They also record that G3, G4, and G7 were already failing on the production candidate and were not waived. Those graders were not re-run here |

The spec says to verify the deployed image separately from main. That was not done. PR #58 names image `ghcr.io/kdho77/vertexslice-server@sha256:dd5127f59f5acc9674ae0bc5e48705432481db5d61f23cb8c90b4e0c0bf1fa4` and says that image, not the Actions artifact binary, reproduced the OrthoCAD candidate. This phase did not pull the image and does not treat that digest as freshly verified.

Runtime, as a bound, not as a slice. On this machine: 450 NumPy gyroid grids of 320×80 took 0.30 s; 450 rectangular Shapely offsets took 0.014 s; one 400-vertex offset took 0.22 ms; a plane-crossing test of the 74,940-triangle fixture, 20 planes, scales to about 2.5 s for 450 planes and does not build polygons. A vectorized Python engine for one insole is in the seconds-to-tens-of-seconds range on those anchors, which is the same order the spec already states for a raw Orca slice. It reaches the 260 s HTTP cutoff if the mesh cut or the travel checks are written as a Python loop over every triangle and every segment for every layer. That is an implementation risk, not a reason to leave Python, and not a measured insole slice. No insole was sliced.

## Conflicts and errors in the spec

These are disagreements between the spec text and the public ramp or the gates. They are not edits.

1. The spec ties the standalone `G1 Z` moves to "R-rule safety" and later requires R7 and R11 to pass. On this file those moves fail R3. R7 passes. R11 passes. R3 is the rule the v7 crash note in the gate names. A Phase 1 plan that only checks R7 and R11 will accept the dangerous move.
2. The shipped gate command does not check this file at all. The spec says to preserve the gates. Preserving them includes preserving the skip, unless a later approved change makes unrecognized files run the rules. This phase does not propose that change. It does say a grader cannot use the command-line status as the R3 result for a file with this header.
3. R8 will warn on a correct 0.46 mm belt step, because 0.283 mm is the 0.2 mm-layer constant. The warning is what the frozen rule does. Silencing it by editing the constant is a gate change and is not authorized. The candidate should record the warning and still have no FAIL.
4. Annotated thickness crosses 3.02 mm at the gyroid switch, while the air between outer skins is about 2.3–2.4 mm. "Not a universal 3 mm cutoff" is right for an insole. It is wrong if it is read as "this coupon does not switch near 3 mm." It switches on envelope thickness, at 3.02 mm.
5. The spec's 27.46 mm³/s peak is correct for this file. The 29.64 mm³/s insole figure is unchecked. The 35 mm³/s figure is a config ceiling the motion never reaches, and the config speeds are not the motion speeds.
6. PR #58's 0.15 mm overlap floor and the solid-section note's 0.23 mm overlap are two different numbers, and neither is a constant in `belt_gcode_gate.py` or `check_gcode.py`. This ramp measures 0.230 mm. Phase 1 criteria below use the measured 0.230 mm for the ramp. They do not silently adopt 0.15 mm.
7. The config block, the `;Dimension … 0.400` nozzle, and the 28m 29s estimate must not be treated as the profile. The spec already says declared metadata is not proof. The table above is the list of places that warning applies.
8. `server/native_slicer/` ships with the existing `COPY server`. The spec also says "explicitly include new code if needed" for a package outside `server/`. Both sentences are true. They are easy to mix up.

## Missing inputs and dependencies

Blocked on the private bundle: byte identity with the original ramp, the Cura 1 mm reference, ramp v2, the single-insole mesh, the experimental insole G-code, and the 29.64 mm³/s figure.

Not in the repo, and not found by the search: the generator.

Not installed as a library, and not required if the engine stays inside the current requirements: a gyroid implementation, SciPy. Shapely, NumPy, Trimesh, and Manifold3D are already pinned.

Not verified: the deployed image, the body of `PRINT_START`, the `w < h` extrusion rule, the gyroid equation.

Present and unused for slicing in this phase: the OrthoCAD sample STL.

## Acceptance criteria for Phase 1

A later grader should be able to run these without this script. Thresholds are the frozen gates as they are written today, plus the measured V3 coupon. Where the coupon and a gate disagree, the gate wins and the disagreement stays written down. Do not edit a gate to make the coupon pass.

Reference file: `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode`. Refuse to grade if its SHA-256 is not `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`.

Synthetic solid the candidate is sliced from, in object millimetres, before the machine map. `x` from −18 to 18. `y` from 0 to 95. For `0 ≤ y ≤ 85`, `0 ≤ z ≤ 1.5 + 0.1·y`. For `85 < y ≤ 95`, `0 ≤ z ≤ 95 − y`. Place it so machine `X = x + 140`. Machine `Y = √2 · z` and machine `Z = y + z`, applied once. The reference then pins the belt-edge centerline at Y=0.090 instead of at `w/2`. A candidate that insets `w/2` from Y=0 will miss the coupon by several tenths of a millimetre. Matching Y=0.090 reproduces the coupon and also reproduces a nominal bead that crosses Y=0. That match is required for a V3-geometry comparison. It is not a waiver of R11, which tests the centerline.

Measure on the candidate G-code:

| Check | Pass | How | Reference value |
|---|---|---|---|
| Layer planes | `Z_i = round(i · √2 · 0.46, 3)` for every layer, error 0 at 3 decimals. About 146 layers for this solid. The last `Z` is 94.979 if the solid ends at `y+z = 95` | Parse `;Z:` or the modal Z after each layer advance | Exact on the public ramp |
| In-plane metric | For every extruding move, E uses `L = √(dX²+dY²)`, not `√(dX²+4 dY²)` | Median `E/L` on pure X and pure Y moves of the same width agree within 0.1% | Both medians 0.172367 mm/mm |
| Exterior X | Outer face span 36.00 ± 0.02 mm, center 140.00 ± 0.02 mm. Face = centerline ± `w/2` perpendicular to the move | All outer-wall moves | Span 35.999–36.001 |
| Belt centerline | Every outer belt-edge centerline has Y = 0.090 ± 0.001 | Horizontal outer moves at the layer's minimum Y | Exactly 0.090 |
| Envelope height | `(Y_top_face − Y_bottom_face) / √2` matches `1.5 + 0.1·y_top` within 0.02 mm once the section is past the 1.5 mm toe, and matches `Z` while it is still on the toe face | Faces from the outer centerline and the tagged width | Max error 0.0008 mm against the file's own thickness comments |
| Seam | Every outer loop starts and ends within 0.02 mm of (140, 0.090). No outer start or end lies within 0.05 mm of that layer's top edge | First and last outer-wall extrusion of the layer | 0 misses |
| Top and outer travel | No travel segment properly intersects an outer-wall extrusion. Endpoint contact at the seam is not an intersection | Standard segment test, parameters in `(1e-4, 1−1e-4)` | 0 |
| Inner travel | No travel properly intersects an inner-wall extrusion either | Same test | The public ramp fails this, with 238 hits. The candidate must pass it. Do not copy the 238 |
| Walls | From the gyroid transition onward, two loops, width 1.00 ± 0.02 mm, overlap `(w_a+w_b)/2 − distance = 0.230 ± 0.02` mm on all four sides | Point-to-line or parallel-centerline distance in machine X,Y | 0.230 mm, spread < 0.001 |
| Thin solid | Below the transition, the section is solid: opposing skins or gap beads overlap by 0.230 ± 0.02 mm, and there is no closed void whose width exceeds 0.02 mm between those beads | Same overlap test, plus a check that consecutive solid beads cover the span | Holds on layers 2–27 |
| Transition | Gyroid and the second wall begin when the envelope thickness crosses 3.02 ± 0.05 mm, not when an air gap crosses 3 mm | Envelope thickness as above | 2.960 solid, then 3.020 sparse |
| Extrusion | For every extruding move with `w ≥ 0.46`, `|E − L·A / filament_area| / E < 1e-4`, with `A = 0.46·(w−0.46) + π·0.46²/4` and filament area `π·(1.75/2)²` | Direct | Max 8.1×10⁻⁶ |
| Narrow beads | Any move with `w < 0.46` is reported on its own and is not scored with that formula. A candidate that emits one must document the rule it used. The ramp cannot bless it | Width tag | 0 such moves in the ramp |
| Flow | `Q = (E/L) · filament_area · (F/60) ≤ 27.50` mm³/s on this ramp, and `≤ 35` in any case. The 27.50 ceiling is the measured coupon peak plus a rounding allowance. Raising it is a PM decision | Per extruding move | Peak 27.462 |
| Speeds | Belt-facing outer 20 mm/s, other outer and inner 35, gyroid and gap 60, XY travel 200, belt-axis feed 10. The toe line and a short splice may be 10 | F/60 grouped by feature and by the belt edge versus the other outer edges | As the table in the profile section |
| Modality | After the start block, extrusion is relative. A positive E on an XY move is plastic. A negative E with no XY is a retract | Modal M82/M83 | Final mode relative. Retract 0.50 mm at 30 mm/s on layer change |
| `efix` | Do not run it. A pure Y move and a pure X move of equal width and length have equal E within 0.1% | Compare E/L | They match |
| R3 | Zero Z-only `G0`/`G1` during model motion | `GcodeValidator` with the slicer flag forced to `orcaslicer`, then `check_no_z_only`. The command-line skip is not the result | Ramp fails, 145 counted |
| R7 | Pass | Same forced run, `check_first_layer_y`. Limits in the source: Y in `[0, 2.0]` | [0.090, 0.090], pass |
| R11 | Pass | Same forced run, `check_zmach`. Limit `Y ≥ -0.05` | Pass |
| R1, R2, R4, R9 | Pass | Same forced run | Pass |
| R5 | Not a failure | The source warns rather than fails | Pass |
| R8 | Warning is expected and is not a failure. Do not edit `Z_STEP_EXPECTED` | Same forced run | Warn, step 0.651 vs 0.283 |
| R6 | Warning or pass. The source never fails this rule | Same forced run | Pass |
| Determinism | Two cold runs of the same solid are byte-identical | Diff | Not applicable to the hand-built reference |
| Time and filament | Report both. Do not fail the candidate for disagreeing with the 28m 29s footer. Do fail a kinematic estimate that ignores the commanded F and quotes the footer instead | Integrate `distance / (F/60)`, and report accel as a separate bound | 15.17 min coast, 19.22 min stop-start at 4000 mm/s², filament net 5008.26 mm |
| Config block | Not required. `check_gcode.py` passing is not a motion pass | | The ramp passes that script for irrelevant reasons |

Negative controls, each must fail the named check and must not be "fixed" by loosening it:

1. One inserted `G1 Z… F600` between two layers. Forced R3 fails.
2. A travel from (140, 0.090) to the midpoint of the top outer edge. The outer-travel test fails.
3. The same solid mirrored in `x`, with no mirror step in the emitter. The notch or the longer side stays on the side it was modeled on. A silent un-mirror is a failure.
4. A move tagged `w = 0.30`. It is not scored with the `w ≥ h` formula, and it is not emitted as if that formula applied.
5. The belt map applied twice. The belt-edge Y leaves `0.090 ± 0.02`.
6. `efix` applied to an already gantry-correct file. Pure Y `E/L` falls by about `1/√2` relative to pure X.
7. A bead of width 1.40 mm at 60 mm/s. `Q` is about 34 mm³/s, under 35 and over 27.50. The ramp ceiling fails it. A bead of width 2.0 mm at 60 mm/s is over 35 and fails the absolute ceiling.
8. A 5 mm hole through a thick block. No extrusion centerline enters the hole. This is a synthetic block, not the ramp, because the ramp has no hole.
9. A file whose header does not say OrcaSlicer. The command-line gate skips it. The forced rules still run. A skip must not be reported as a pass.

Gyroid-specific checks wait on the unresolved equation. Until that equation is known, a candidate may be graded for "sparse infill is present only above the 3.02 mm envelope, is inside the inner wall, and does not cross the outer wall." It must not be graded as V3-equivalent gyroid. Density 26% is the comment's nominal bulk figure, not a per-layer fill fraction the ramp holds (measured section fill runs from 0.07 to 0.38).

## Recommended Phase 1 strategy

Do not start it from this report alone. The PM has to accept three things first: the candidate will not copy the 146 Z-only moves, even though the coupon has them; the candidate will not copy the 238 inner-wall travel crossings if the no-crossing rule stands; and the gyroid equation is still unknown, so the first engine can match walls, solid fill, seam, extrusion, and speeds without claiming the gyroid is the original one.

When that is accepted, the smallest engine is a deterministic Python CLI under `server/native_slicer/`, which the existing `COPY server` already picks up. No new service, no Docker edit, no Railway edit, no `efix`, no `postprocess_g2b.py`. One synthetic ramp, one insole rejected or deferred until the private mesh is actually present. The OrthoCAD sample STL can be a placement fixture later. It is not a substitute for the private single insole.

Layer advance has to be a move R3 accepts. The gate's own comment says the crash fix was a combined XYZ move, with Z set once per layer. The seam stays at the belt center. The combined move must not drag the nozzle across the top or the sides. Designing that move is Phase 1 work. Weakening R3 is not.

Grade with the table above, invoking the gate functions directly. Keep Orca the default. Do not send G-code to a printer.

## Smallest unresolved experiments

1. Byte-compare the public ramp to the private original `5ded7340…`. One comment is supposed to differ and the motion is supposed to match. Blocked on the file.
2. Recover the gyroid equation from the generator, or show that the private experimental insole G-code uses the same sampled paths. The textbook formula already failed on the public ramp. Blocked on the generator and on that G-code.
3. PM choice, not a missing file: pin the belt centerline at 0.090 mm, as the coupon does, or inset by `w/2` from the belt plane. The second one will not match the coupon. The first one puts the nominal bead across Y=0 while R11 still passes.
4. PM choice: accept that Phase 1 will refuse Z-only belt moves and inner-wall travel crossings that the coupon contains. The alternative is a gate change, which this spec does not authorize.
5. Define extrusion for `w < 0.46` mm on a bead the ramp does not contain. A single narrow test coupon, not a change to this ramp.
6. The 28m 29s footer. It is not the time of the commanded feeds. It does not need to be reproduced. It should not be quoted as the print time.

## Reproduce

```
python3 experiments/native_slicer_handoff/analyze_public_ramp.py
python3 validation/belt_gcode_gate.py experiments/native_slicer_handoff/references/approved_ramp_v3.gcode
python3 scripts/g2b_heelmod/check_gcode.py experiments/native_slicer_handoff/references/approved_ramp_v3.gcode
```

The first script writes `ramp_v3_measurements.json` beside itself. It only reads the ramp, the two gate modules, and the OrthoCAD STL bounds. The gate command above is the skipping pass. The forced R-rule results are in that JSON under `gates.rules_forced`. No server test and no full suite were run. Nothing was printed.
