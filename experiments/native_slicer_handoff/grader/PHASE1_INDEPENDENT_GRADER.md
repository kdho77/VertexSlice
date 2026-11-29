# Phase 1 independent grader

This is the fail-closed checker for a ramp G-code file. It does not slice, it does not change Orca, and it does not change the production gate. A Phase 1 candidate has not been graded. None of this G-code is authorized for a printer.

The checker lives in `fail_closed_grader.py`. The proof is `prove_phase1_grader.py`. Numbers below come from that proof. The machine-readable copy is `negative_controls/results.json`.

Ramp rows and full-insole rows are different tables. A ramp result does not pass an insole. Calling the insole grader with no G-code or no STL returns `INSOLE-INPUTS` FAIL. The rest of the insole table is not implemented in this pass, so it cannot return a pass.

## What "fail closed" means

A missing file, an exception, an unrecognized header, a `SLICER-SKIP`, or a report that never names an R rule is a FAIL. The production command `python3 validation/belt_gcode_gate.py` on the public ramp exits 0 and prints `SLICER-SKIP`. This grader treats that as a FAIL. The gate file was not edited to get that result.

An R3 pass is not clearance. Clearance is the length of the path on which the nozzle center, or the 1.0 mm nozzle disk during a layer change and its return, stays inside a bead that is already there.

## Clearance

Belt map used throughout: machine X is part x, machine Y is √2 times height, machine Z is along-belt plus height. The nozzle diameter is 1.0 mm. A bead that runs along X at the belt edge extends `(width / 2) / √2` along the belt. That is the model behind the published 0.648 mm versus 0.354 mm comparison. The path is sampled for moves that also change Y.

A move fails `CLEARANCE-SWEPT` when that inside-path is longer than 0.050 mm. The 0.050 mm floor is above one G-code digit (0.001 mm) and below the shortest pure-Z drag on the coupon (0.276 mm). `CLEARANCE-DELTA` is separate: a Z move must actually change X or Y by the local width, within 0.001 mm. Passing delta does not pass swept clearance.

At width 1.00 mm and a layer step of √2·0.46 mm, the pure-Z contact is 0.3536 mm and the chord contact is 0.6484 mm. The chord is the longer contact. It is rejected.

## Gyroid floors

These are envelope overlaps. They are not a physical bond.

| Check | Floor | Coupon | Why this floor |
|---|---|---|---|
| Adjacent median | ≥ 0.650 mm | 0.6896 mm | Even samples and odd samples of the same coupon differ by 0.00033 mm. G-code is written to 0.001 mm. 0.040 mm is forty coordinate digits, so a re-measure still passes, and 0.21 mm does not. |
| Positive fraction | ≥ 0.940 | 0.9674 | Even versus odd differs by 0.0008. The coupon already misses on 3.3% of samples. The floor allows that miss rate to rise to 6%, not to 10%. |
| Wall overlap | 0.230 ± 0.020 mm | 614 pairs, 0.22925–0.23080 mm | Same-layer wall pairs. Separate from the gyroid floors. |
| Gyroid anchored to the wall | 0.230 ± 0.020 mm | 786 chains, 0.22973–0.23053 mm | Same-layer chain-to-wall overlap. Separate from the next-layer median. |

The minimum overlap is reported and is not a floor. Even samples reach −3.768 mm. Odd samples reach −4.865 mm. Those are interior strands that miss the next layer. Requiring the minimum to be ≥ 0 would fail the coupon. The median and the positive fraction already count those misses.

A record of median 0.21 mm and positive fraction 0.90 fails both adjacent floors. The coupon passes both.

## Unsupported extrusion

A deposited segment rests on earlier material when its bead envelope overlaps a bead that was finished before this continuous extrusion, or when the envelope reaches the belt plane (`minimum Y − width/2 ≤ 0.02 mm`). Segments of the extrusion being measured do not count as support for each other. If they did, no run could be longer than one segment. A run is extrusions joined within 0.05 mm with no travel between them. The length is the sum of those segment lengths. The reported number is the longest such run.

On the public ramp, 15,645 moving extrusions were checked. The longest unsupported run is **0.000 mm**. The smallest positive support overlap is 0.1725 mm, on the layer-2 outer wall at line 67. The pass limit is **0.050 mm**, the same 0.05 mm gap already used to decide that two ends are connected. That is a rounding allowance on a measured zero, not a permission to bridge. A 10 mm strand at Y = 5 mm, clear of the belt bead, measures 10.000 mm and fails.

## Ramp table — required rejections

| Defective file | Check | Result | Measured | Threshold |
|---|---|---|---|---|
| `negative_controls/chord_belt_face.gcode` | `CLEARANCE-SWEPT` | FAIL | center 0.6487 mm; nozzle disk 1.1927 mm; return center 0 mm; return nozzle 1.000 mm | inside-path ≤ 0.050 mm |
| same file, full-ramp rewrite under `/tmp` (not committed) | `CLEARANCE-SWEPT` | FAIL | center 0.4304–1.0110 mm on 145/145 advances; return nozzle up to 1.288 mm | inside-path ≤ 0.050 mm |
| `python3 validation/belt_gcode_gate.py` on `references/approved_ramp_v3.gcode` | `CLI-RULES` | FAIL | exit 0; `SLICER-SKIP`; R rules not called | a skip is a fail |
| `negative_controls/skipped_reported_pass.txt` | `CLI-RULES` | FAIL | exit 0; `SLICER-SKIP`; rules not called | a reported pass that skipped is a fail |
| `negative_controls/travel_before_top.gcode` line 9 | `SURFACE-TOP-SIDE` | FAIL | hits belt and top; closest wall would say belt; draw order would say clear | top hits = 0, using the intended outline |
| `negative_controls/travel_belt_through_top.gcode` line 15 | `SURFACE-TOP-SIDE` | FAIL | hits belt and top; closest wall would say belt | a top hit fails even when a belt hit is present |
| `negative_controls/weak_gyroid.json` | `GYROID-ADJACENT-MEDIAN` | FAIL | 0.210 mm | ≥ 0.650 mm |
| same file | `GYROID-ADJACENT-FRACTION` | FAIL | 0.900 | ≥ 0.940 |

The chord file has an Orca header. Forced R3, R7, and R11 do not fail. R8 warns, which does not decide clearance. `CLEARANCE-DELTA` passes, because X really moves by the 1.00 mm width. `CLEARANCE-SWEPT` still fails. On the rewritten ramp, delta fails 0 of 145 advances and swept contact fails all 145. The sideways chord is rejected.

## Controls that already failed, and still fail

| File or input | Check | Result | Measured | Threshold |
|---|---|---|---|---|
| `negative_controls/flow_w140.gcode` | `FLOW-ABS` and `FLOW-RAMP` | FAIL | 35.915 mm³/s at w=1.40, 60 mm/s | ≤ 35 and ≤ 27.50 |
| `negative_controls/seam_on_top.gcode` | `SEAM` | FAIL | 1 of 1 loops off the belt seam | seam at (140, 0.090), not on a distinct top |
| `negative_controls/overlap_0_10.gcode` | `WALL-OVERLAP` | FAIL | 0.100 mm | 0.230 ± 0.020 mm |
| `negative_controls/overlap_0_40.gcode` | `WALL-OVERLAP` | FAIL | 0.400 mm | 0.230 ± 0.020 mm |
| `negative_controls/zero_delta.gcode` | `CLEARANCE-SWEPT` | FAIL | center 0.3536 mm | ≤ 0.050 mm |
| same file | `CLEARANCE-DELTA` | FAIL | shortfall 1.000 mm | XY motion must reach the width |
| same file | R3, forced | no R3 fail | X and Y words are present, with zero motion | R3 does not see this; clearance does |
| `negative_controls/bare_z.gcode` | `CLEARANCE-SWEPT` | FAIL | center 0.3536 mm | ≤ 0.050 mm |
| same file | R3, forced | FAIL `R3-NO-Z-ONLY` | bare `G1 Z` | R3 was not relaxed |
| `negative_controls/rules_never_called.txt` | `CLI-RULES` | FAIL | rules_called false | rules must have been called |
| `negative_controls/width_0_30.gcode` | `BEAD-WIDTH` | FAIL | 0.300 mm | ≥ 0.46 mm |
| `negative_controls/anchor_gap.gcode` | `GYROID-ANCHOR` | FAIL | 0.000 mm | 0.230 ± 0.020 mm |
| `negative_controls/unsupported_bridge.gcode` | `UNSUPPORTED-RUN` | FAIL | 10.000 mm | ≤ 0.050 mm |
| w=1.20 at 60 mm/s | `FLOW-RAMP` | FAIL | 30.395 mm³/s | ≤ 27.50 |
| layer Z = 0.200 mm | `LAYER-Z` | FAIL | 0.200 mm | `round(i·√2·0.46, 3)` |
| belt Y = 0.127 mm | `BELT-Y` | FAIL | 0.127 mm | 0.090 ± 0.020 mm |
| wall speed 18 mm/s | `WALL-SPEED` | FAIL | 18 mm/s | 20 or 35 mm/s |
| E/prediction = 1/√2 | `EFIX-RATIO` | FAIL | 0.707 | 1 ± 0.001 |
| adjacent fraction 0.50 | `GYROID-ADJACENT-FRACTION` | FAIL | 0.500 | ≥ 0.940 |
| a script that claims a physical bond | `BOND-CLAIM` | FAIL | claimed a bond | overlap is not a bond |
| missing path | `FILE-MISSING` | FAIL | path absent | a missing file is a fail |
| exception inside the grader | `EXCEPTION` | FAIL | `RuntimeError` | an exception is a fail |

## The approved ramp

Manufacturing rows for `references/approved_ramp_v3.gcode` pass. Clearance does not. The threshold was not moved to hide that.

| Check | Result | Measured | Threshold |
|---|---|---|---|
| `WALL-OVERLAP` | PASS | 614 pairs, 0.22925–0.23080 mm | 0.230 ± 0.020 mm |
| `GYROID-ANCHOR` | PASS | 786 chains, 0.22973–0.23053 mm | 0.230 ± 0.020 mm |
| `GYROID-ADJACENT-MEDIAN` | PASS | 0.6896 mm | ≥ 0.650 mm |
| `GYROID-ADJACENT-FRACTION` | PASS | 0.9674 | ≥ 0.940 |
| `SURFACE-TOP-SIDE` | PASS | top 0, side 0, belt 1592 | top 0 and side 0 on the intended outline |
| `SEAM` | PASS | 146 loops on the belt face | not on a distinct top or side |
| `FLOW-RAMP` | PASS | 27.462 mm³/s, layer 21 gap infill | ≤ 27.50 |
| `FLOW-ABS` | PASS | 27.462 mm³/s | ≤ 35 |
| `UNSUPPORTED-RUN` | PASS | 0.000 mm | ≤ 0.050 mm |
| `BEAD-WIDTH` | PASS | minimum 0.700 mm | ≥ 0.46 mm |
| `SLICER-HEADER` | FAIL | detected `unknown` | a recognized Orca header |
| `CLEARANCE-SWEPT` | FAIL | see below | inside-path ≤ 0.050 mm |
| `CLEARANCE-DELTA` | FAIL | 145 Z moves, worst shortfall 1.205 mm | the Z move must actually move X or Y |

The clearance fail is the coupon's own motion, measured, not a shifted floor.

- 145 layer advances with a known previous Z drag the nozzle center through the belt-edge bead for 0.276–0.455 mm. The 1.0 mm disk is inside for up to 0.651 mm on those same moves. Forced R3 fails `R3-NO-Z-ONLY` on this file. The opening `G1 Z0.651` at line 43 has no previous Z and no bead, so it is not one of the 145.
- Line 47, `G1 X122.460 Y0.090` after the toe bead, travels back along that bead. Center-inside length 17.540 mm. One such retrace.
- 1,197 same-layer travels keep the nozzle center inside a bead already deposited on that layer. The longest is 11.892 mm at line 12207, layer 91, the travel commented `gyroid interior approach` from (124.040, 5.391) to (153.072, 7.089).

Those three are swept intersections. They are why clearance fails the coupon. The wall, gyroid, surface, seam, flow, and unsupported rows still pass. E versus the wide-bead prediction stays at 1.000 within 0.001% on X, Y, and diagonal moves.

## Insole table

| Check | Result | Measured | Threshold |
|---|---|---|---|
| `INSOLE-INPUTS` | FAIL | G-code or STL missing | both required; a ramp pass is not an insole pass |

## Production gate, unchanged

`validation/belt_gcode_gate.py` sha256 is `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995`, before and after this work. `git diff HEAD` on `validation/`, `server/`, `scripts/`, `Dockerfile`, `railway.json`, `src/`, and the Phase 0 analysis is empty. The proof runs the gate with no `--upload`.

Command: `python3 experiments/native_slicer_handoff/grader/prove_phase1_grader.py`

## Rule compliance

**"independent fail-closed G-code validation: belt kinematics, swept-nozzle clearance, gyroid connectivity; must not share the slicer implementation"** — PASS. `fail_closed_grader.py` reads coordinates, widths, and the gate's rule functions. It refuses a path under `engine/` and does not import that tree.

**"REPO: https://github.com/kdho77/VertexSlice"** — PASS. The work is in this repository, on the draft grader branch.

**"BASE: continue on your draft PR #60 branch (head f0b8c184ae296510f461fcb1295a286ccd9eae83), which already grades Phase 0 at 876a618. Do not push to the Phase 1 worker's branch."** — PASS. This commit sits on `cursor/independently-grade-phase-0-on-vertexslice-pr-59-against-kendon-s-five-phase-1-requirements-dda8`, which already contains `f0b8c184`. No other branch was pushed.

**"PUSH: commit on the PR #60 branch only. Keep the PR a DRAFT titled to make clear it is the independent grader (do not merge). Never merge. Never push to main, native-slicer-handoff, or the #59 branch."** — PASS. The push is that branch only. The PR stays a draft. Title keeps "do not merge". Nothing was merged.

**"zero change to server/, validation/ (including belt_gcode_gate.py), scripts/, Dockerfile, railway.json, Orca, and zero change to the Phase 0 analysis or to any slicer engine"** — PASS. `GATE-BYTES` matches sha256 `a7e0a5e9…c995`. `git diff HEAD` on those paths is empty. `grade_phase0.py` and `PHASE0_INDEPENDENT_GRADE.md` are unchanged.

**"You may import belt_gcode_gate.py rule functions read-only. You must not edit the production gate."** — PASS. The grader loads the gate with `importlib` and does not write it. The CLI proof does not pass `--upload`.

**"FILES: grader/ (yours) … Phase 0 tree read-only … belt_gcode_gate.py read-only. If a Phase 1 engine directory appears … do not read it … and do not import it."** — PASS. New files are only under `experiments/native_slicer_handoff/grader/`. The engine path is refused.

**"TESTS: your grader and its negative-control files only. Do not run the full suite."** — PASS. The only command is `python3 experiments/native_slicer_handoff/grader/prove_phase1_grader.py`.

**"CAP: 2/3"** — PASS. This pass is the grader and its proof. The slicer was not built.

**"Build the independent, fail-closed Phase 1 grader … prove it rejects the holes … measure V3 unsupported extrusion length, then STOP. Do not implement the slicer. Do not grade a Phase 1 candidate until the PM sends that file. Phase 2 is not authorized."** — PASS. No candidate path was graded. No slicer was written. This document ends the task.

**"Keep Orca completely unchanged. No production integration. No Railway or server changes. No modification of existing production safety gates. No merging or deployment. No physical printing. Candidate G-code remains experimental and unauthorized for printer execution."** — PASS. Diff of those trees is empty. No printer command was sent.

**"Never change the outer surface, seams, layer-change placement or surface quality of any existing committed G-code."** — PASS. No committed G-code was rewritten. The chord rewrite used by the proof is under `/tmp` and is not committed.

**"Public repo: no patient geometry or identifiers. Do not invent a slicer. Do not relax R3."** — PASS. Negative controls are synthetic rectangles and one JSON record. Bare `G1 Z` still fails forced `R3-NO-Z-ONLY`. R3 was not edited.

**"The sideways chord is REJECTED. Do not treat the chord as a passing advance. Do not propose the chord again."** — PASS. `CLEARANCE-SWEPT` FAIL. Full-ramp chord center 0.4304–1.0110 mm against 0.050 mm. Nominal w=1.00 is 0.6484 mm versus pure-Z 0.3536 mm. Delta passes and the move still fails. No replacement move is proposed.

**"Unsafe nozzle swept-volume intersections … The chord … must FAIL. A zero-delta XY restatement must FAIL. A bare G1 Z must FAIL."** — PASS. `CLEARANCE-SWEPT` on `chord_belt_face.gcode` is 0.6487 mm; on `zero_delta.gcode` and `bare_z.gcode` it is 0.3536 mm. Threshold 0.050 mm.

**"Unrecognized slicer output or skipped safety checks … exit 0 and prints SLICER-SKIP … must treat that as a FAIL … If the R rules were never called, that is a FAIL. Fail closed: an exception, a missing file, or an unrecognized header is a FAIL."** — PASS. `CLI-RULES` measured `exit 0; SLICER-SKIP=True; rules_called=False`. `FILE-MISSING`, `EXCEPTION`, and V3 `SLICER-HEADER` (`detected unknown`) are FAIL.

**"Travel crossing the intended top surface, even before that surface is printed … Y = top + 2 … must FAIL. Use the intended layer outline."** — PASS. `travel_before_top.gcode` line 9: top hit, draw-order would clear, `SURFACE-TOP-SIDE` FAIL.

**"A travel that starts on the belt and crosses the top must not be labeled belt … Top and side hits fail even if a belt contact is also present."** — PASS. `travel_belt_through_top.gcode` line 15 hits `['belt', 'top']`, closest-only would say belt, `SURFACE-TOP-SIDE` FAIL.

**"Use the V3 median overlap of 0.690 mm and connectivity of 96.7% … A pattern at 0.21 mm and 0.90 must FAIL … show that V3 itself still PASSES. Same-layer wall anchoring of 0.230 ± 0.02 mm stays a separate check. Do not claim a physical bond."** — PASS. Floors 0.650 mm and 0.940. Weak file FAIL. V3 median 0.6896 mm and fraction 0.9674 PASS. Anchor PASS at 0.230 ± 0.02. The report states these are envelope overlaps.

**"measure maximum continuous unsupported extrusion length on V3 … Add it as a measured benchmark with a justified tolerance. Do not invent a limit you cannot justify from V3."** — PASS. Measured 0.000 mm on 15,645 extrusions. Limit 0.050 mm, the connection gap already in the definition. The 10 mm bridge fails.

**"Keep ramp criteria and full-insole criteria in separate tables. A ramp pass does not pass an insole. … fail-closed if invoked without its inputs."** — PASS. `grade_insole()` with no inputs is `INSOLE-INPUTS` FAIL. The ramp manufacturing passes above are not an insole result.

**"PROVE … 1. The belt-face chord. 2. Production CLI SLICER-SKIP counted as a pass. 3. Travel to top+2 before that layer's wall is drawn. 4. Travel that starts on the belt and crosses the top … 5. Adjacent-layer median 0.21 mm and positive fraction 0.90. Also keep the controls that already failed …"** — PASS. Tables above. Each row names the file, the check, FAIL, and measured versus threshold.

**"V3 itself must still PASS the manufacturing-characteristic rows … If a new check would fail V3, that is a design error unless you can show V3 is actually unsafe on that point; report it rather than quietly shifting the threshold."** — PASS. The ten manufacturing rows pass. Clearance fails, and the three measured contacts (0.276–0.455 mm on the bare Z, 17.540 mm on line 47, 11.892 mm on line 12207) are reported. The 0.050 mm floor was not raised.

**"Do not wait for the Phase 1 candidate G-code. … Independence means your checks are written from V3, the gate rules, and the geometry, not from the slicer's code."** — PASS. No candidate was read. Checks use the public ramp, the gate, and the belt geometry.

**"DELIVERABLE: … PHASE1_INDEPENDENT_GRADER.md … plus the grader script(s) and the negative-control results. … Confirmation that the production gate file is byte-unchanged."** — PASS. This file, `fail_closed_grader.py`, `prove_phase1_grader.py`, and `negative_controls/`. Gate sha256 unchanged.

**"FINISH with a rule-compliance report: every rule in this brief quoted, then PASS or FAIL … Then STOP. Phase 2 is not authorized. Nothing may be printed, merged, or deployed."** — PASS. This section is that report. Phase 2 is not started. Nothing was printed, merged, or deployed.
