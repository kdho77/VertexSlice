# Phase 1 candidate grade

**Method note (t2916u):** This report used the earlier **absolute** clearance accept rule. The grader now uses **`V3_BASELINE.md`**: V3 is the empirical baseline, clearance is **additional risk versus V3** (unverified model), and forced **R3 is documented in `R3_HISTORY.md`** and is not disabled. Re-read the rows below under that method; manufacturing gyroid improvement and the eight top hits / coordinated lifts remain **additional risk**. Nothing here authorizes printing.

Independent validation of this file: **FAIL** (under either method).

The candidate is not authorized to print. This grade does not authorize Phase 2, a merge, a deploy, or a printer run.

The file under test is `experiments/native_slicer_handoff/phase1/ramp_candidate.gcode` at commit `38f59a1a8037bfd6a1c0fdd01e6a058bde1d800e`. It was copied to a local path and graded read-only. It was not edited, and it is not committed here. The slicer engine was not imported and was not run.

Floors were not moved. Contact stays at 0.050 mm. Adjacent gyroid stays at a median of at least 0.650 mm and a positive fraction of at least 0.940. Wall overlap and the gyroid anchor stay at 0.230 ± 0.020 mm. Flow stays at 27.50 mm³/s on the ramp and 35 mm³/s absolute.

## Rows

| Row | Measured | Threshold | Result |
| --- | --- | --- | --- |
| FILE-HASH | `ded7b7f3ff1fbad04bea0940bec1e283ae339e49ff98313f83c31d6f99a64752` | that same hash | PASS |
| SLICER-HEADER | detected `unknown` | a recognized Orca or OrcaBelt header | FAIL |
| CLI-RULES | exit 0, `SLICER-SKIP`, no R rule called | R rules must run; `SLICER-SKIP` is a fail | FAIL |
| CLEARANCE-SWEPT | 0 of 145 beaded advances clear; disk path 0.401–0.709 mm on the return | center and 1.0 mm disk path ≤ 0.050 mm | FAIL |
| CLEARANCE-DELTA | 132 of 145 Z moves short of the local width; worst shortfall 0.718 mm | \|ΔX\| or \|ΔY\| within 0.001 mm of the local width | FAIL |
| SURFACE-TOP-SIDE | top hits 8, side hits 0, belt hits 2472 | top hits 0 and side hits 0 | FAIL |
| SEAM | 146 outer loops, 0 off the belt seam | seam at (140.000, 0.090), not on a top or a side | PASS |
| WALL-OVERLAP | 614 pairs, 0.22918–0.23081 mm | 0.230 ± 0.020 mm | PASS |
| GYROID-ANCHOR | 2390 chains, 0.22900–0.23000 mm | 0.230 ± 0.020 mm | PASS |
| GYROID-ADJACENT-MEDIAN | 0.717238 mm (n = 14495) | ≥ 0.650 mm | PASS |
| GYROID-ADJACENT-FRACTION | 0.993860 | ≥ 0.940 | PASS |
| GYROID-ADJACENT-MINIMUM | −0.911344 mm | reported only; this is not a floor | reported |
| BEAD-WIDTH | minimum 0.70000 mm | ≥ 0.46 mm for the wide formula | PASS |
| LAYER-Z | 146 layers | `Z = round(i · √2 · 0.46, 3)` | PASS |
| FLOW-RAMP | 27.461535 mm³/s, layer 21 gap infill | ≤ 27.50 mm³/s | PASS |
| FLOW-ABS | 27.461535 mm³/s, layer 21 gap infill | ≤ 35 mm³/s | PASS |
| UNSUPPORTED-RUN | 0.0000 mm | ≤ 0.050 mm | PASS |
| Two cold re-slices | not run | would require the engine | NOT VERIFIED |

Passing manufacturing rows do not clear the file. The failing rows are SLICER-HEADER, CLI-RULES, CLEARANCE-SWEPT, CLEARANCE-DELTA, and SURFACE-TOP-SIDE.

## 1. Hash, header, and the production CLI

FILE-HASH matches, so the rest of this grade is of that file.

The first lines of the file say `EXPERIMENTAL CANDIDATE — UNAUTHORIZED FOR PRINTER EXECUTION` and `PHASE1_CLEARANCE FAIL`. That text is present. A fail-closed header is not a pass of the checks below.

The production command, with no `--upload`, was:

`python3 validation/belt_gcode_gate.py` on the local copy.

It exited 0. Its own text is `PASS [SLICER-SKIP]`, `Slicer detected: 'unknown'`, and `RESULT: PASSED — Safe to print`. No R rule ran. The worker's statement that the CLI exits 2 is refuted. CLI-RULES is FAIL. `SLICER-SKIP` is not a pass, and the gate's "safe to print" line is not clearance.

`validation/belt_gcode_gate.py` sha256 is still `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995`. The gate was not edited.

Calling `validate()` read-only after forcing the slicer name to `orcaslicer` gives an empty fail list. R3 does not fail. R7 does not fail. R11 does not fail. The one warning is `R8-Z-STEP`: average Z step 0.651 mm against the gate's expected ~0.283 mm. These four results are not clearance. An R3 pass is not clearance. The disk measurement below is the clearance result, and it fails.

## 2. Clearance

The nozzle is a 1.0 mm disk (radius 0.5 mm). Belt contact uses the 45° map: along-belt half-width `(w/2)/√2`, height `ΔY/√2`. A beaded advance is clear only when the center path and the disk path are each ≤ 0.050 mm on the layer-change move and on the return to the seam. R3 is not an input to this check.

There are 145 Z-bearing advances, and all 145 already have belt beads behind them. **0 of 145 are clear.**

No Z-bearing move carries an X word. A raw scan of `G0`/`G1` lines found 0 commands with both an X word and a Z word. The sideways chord is absent from this file. The move that is present is a Y lift with the Z step, then a return to Y = 0.090. A real Y change that leaves the disk inside the previous belt bead is not clearance.

Contact length, compared with the two rejected references:

| Path | Center inside the previous bead | 1.0 mm disk inside the previous bead |
| --- | --- | --- |
| Rejected chord, full ramp | 0.430–1.011 mm on 145/145 | return disk up to 1.288 mm |
| Chord at width 1.00 | 0.648 mm | — |
| Bare Z on the approved ramp (V3) | 0.276–0.455 mm on 145/145 | disk up to 0.651 mm |
| This candidate, the Y+Z lift | 0.000 mm on 145/145 | 0.460–0.507 mm on 145/145 |
| This candidate, the return to the seam | 0.000 mm on 145/145 | 0.401–0.709 mm on 145/145 |

The center leaves the bead plane as soon as Y changes, so the center path is shorter than both the chord and a bare Z. The disk does not. Every return still travels 0.401–0.709 mm with the disk inside the previous belt bead, which is above 0.050 mm. Example, line 58, after two belt beads: `G1 Y1.009 Z1.301` has ΔX = 0, ΔY = 0.919 mm, ΔZ = 0.650 mm, disk path 0.500 mm. The return on line 59, back to Y = 0.090, has disk path 0.709 mm.

The opening lift, line 39, `G1 Y1.011 Z0.651`, happens before any extrusion. It is not one of the 145. The 145 later advances are the ones that meet a deposited bead, and all 145 fail.

CLEARANCE-DELTA fails on 132 of the 145 Z moves. The worst shortfall is 0.718 mm (line 105, ΔY = 0.487 mm against a local width of 1.205 mm). This row also fails the approved ramp: V3 has 145 Z moves with no X or Y change and a worst shortfall of 1.205 mm. The 0.050 mm clearance floor was not moved, and delta was not retuned. Delta is the width comparison. The clearance measurement is the disk path above.

Two further contacts sit inside the same swept check, and both already fail V3, so they are reported and the floor stays 0.050 mm:

- Same-layer interior: 5076 travels, longest 14.314 mm at line 64325, layer 137, `G1 X140.000 F12000 ;gyroid interior approach`. V3 fails the same way: 1197 travels, longest 11.892 mm at line 12207.
- Belt retrace: 1 travel, 17.540 mm, line 44, `G1 X122.460 F12000 ;belt-only return`. V3 fails the same way: 1 travel, 17.540 mm, line 47.

## 3. Top and side

SURFACE-TOP-SIDE fails. Using the intended outer-wall outline of each layer, ignoring draw order, there are 8 top hits and 0 side hits. All 8 are the layer-change lift or its return on layers 2 through 5, at X = 140, before that layer's wall is drawn. Each one hits the belt face and the top.

| Layer | Line | Move | Closest wall alone |
| --- | --- | --- | --- |
| 2 | 58 | Y 0.090 → 1.009 with Z 1.301 | belt |
| 2 | 59 | Y 1.009 → 0.090 | top |
| 3 | 82 | Y 0.090 → 0.491 with Z 1.952 | belt |
| 3 | 83 | Y 0.491 → 0.090 | belt |
| 4 | 105 | Y 0.090 → 0.577 with Z 2.602 | belt |
| 4 | 106 | Y 0.577 → 0.090 | belt |
| 5 | 128 | Y 0.090 → 0.598 with Z 3.253 | belt |
| 5 | 129 | Y 0.598 → 0.090 | belt |

Closest-wall-only would label 7 of the 8 as belt and hide the top. Draw order would hide all 8, because the top wall does not exist yet when the travel runs. V3's surface row still passes (top 0, side 0). This candidate's surface row fails on its own.

## 4. Seam

SEAM passes. All 146 outer loops start and end at the belt-face center (140.000, 0.090). None start on a distinct top or side. The layer-change placement is the lift and return above, which is scored in clearance and in surface, not as a seam pass.

## 5. Walls and gyroid

The file's own header states the infill equation `sin(kx)cos(ky)+sin(ky)cos(kz)+sin(kz)cos(kx)` with `k = 2π/4.2`, and it states that this substitute is not the original gyroid. The numbers below are for that stated substitute. They are not a physical bond.

Station comments label 27 solid layers and 119 sparse layers. Those labels were copied onto the parsed layers in memory so the existing gyroid check could see them. The floors were not changed to do that.

- WALL-OVERLAP passes: 614 pairs, 0.22918–0.23081 mm, inside 0.230 ± 0.020 mm.
- GYROID-ANCHOR passes: 2390 chains, 0.22900–0.23000 mm, inside 0.230 ± 0.020 mm.
- GYROID-ADJACENT-MEDIAN passes: 0.717238 mm, above 0.650 mm. The coupon median this floor was set from is 0.690 mm.
- GYROID-ADJACENT-FRACTION passes: 0.993860 of 14495 samples are positive, above 0.940. The coupon fraction is 0.967.
- The minimum adjacent overlap is −0.911344 mm. It is reported. It is not a floor. Requiring a non-negative minimum would also fail the coupon, whose minimum is about −3.77 mm.

The worker's 0.20 mm / 0.90 thresholds were not used.

## 6. Width, layer height, flow, speed

BEAD-WIDTH passes. The narrowest extrusion is 0.70000 mm, above 0.46 mm.

LAYER-Z passes. All 146 layer comments match `round(i · √2 · 0.46, 3)`.

FLOW-RAMP and FLOW-ABS pass. The peak is 27.461535 mm³/s on layer 21 gap infill, at width 1.0937 mm and 60 mm/s. That is under 27.50 and under 35. The extrusion-to-prediction ratio on X, Y, and diagonal moves has a median of about 1.000.

Outer-wall feedrates in the file are 10 mm/s (2 moves), 20 mm/s (290 moves), and 35 mm/s (435 moves). This grader does not have a separate speed row. A new row that allowed only 20 or 35 mm/s would also fail V3, which keeps 10 mm/s toe moves, so no such row was added.

## 7. Unsupported run

UNSUPPORTED-RUN passes. The longest continuous extrusion with no support from earlier material, and no contact with the belt plane, is 0.0000 mm. The limit is 0.050 mm, the same limit used on V3, where the measured maximum was also 0.000 mm. The smallest support overlap on this file is 0.1728 mm, on the layer 2 outer wall at line 67. Segments of the current run do not count as support for each other. This is not a bridge allowance, and the 0.050 mm limit was not raised.

## 8. Determinism

Two cold re-slices are **NOT VERIFIED**. Checking them would mean running the slicer engine. The engine was not run.

## Insole

The insole table was not filled from this file. A ramp is not an insole. Calling the insole check with no inputs still fails closed, as the proof run records.

## Proof run, same floors

`python3 experiments/native_slicer_handoff/grader/prove_phase1_grader.py` was run again on this revision. The contact test still returns the same V3 numbers after a range reject that drops moves which cannot reach a bead. Those V3 numbers are unchanged:

- V3 manufacturing rows still PASS: wall overlap 0.22925–0.23080 mm, gyroid anchor 0.22973–0.23053 mm, adjacent median 0.689635 mm, positive fraction 0.967410, surface top 0 and side 0, seam 146 loops, flow peak 27.462087 mm³/s, unsupported 0.000 mm, bead width minimum 0.69996 mm.
- V3 clearance still FAILS: center 0.2758–0.4555 mm on 145/145 advances, same-layer 1197 travels up to 11.892 mm.
- The five required rejections still FAIL: the belt-face chord (center 0.6487 mm, disk 1.1927 mm, and 0.4304–1.0110 mm on the rewritten ramp), production `SLICER-SKIP` at exit 0, the travel that reaches the top before the wall is drawn, the belt-through-top travel, and the gyroid record at 0.21 mm / 0.90.
- The earlier negative controls still FAIL, including zero-delta, bare Z, seam on the top, overlap 0.10 and 0.40, flow at width 1.40, width 0.30, a missing anchor, a 10 mm unsupported run, a missing file, and an exception inside the grader.
- The gate hash check in that proof is still PASS at `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995`.
- The contact floor in that proof is still 0.050 mm.

## Rule compliance

Each rule below is quoted from this grading brief. PASS means this reply obeyed it. The candidate's own rows are graded above; those FAILs are the grade, not a breach of the brief.

> MODEL: grok-4.7, fast=false, context=256k (independent fail-closed grade of the Phase 1 candidate G-code; must not share the slicer implementation)

PASS. The grade uses the existing grader. The engine was not imported and was not read.

> BASE: continue on your draft PR #60 branch, current head 611e8bc94e3cb3d94f2f80ab44aa70ad432a3414. Do not push to the Phase 1 worker branch or to PR #61.

PASS. Work continued from `611e8bc94e3cb3d94f2f80ab44aa70ad432a3414` on the PR #60 branch. Nothing was pushed to the Phase 1 worker branch or to PR #61.

> PUSH: commit on the PR #60 branch only. Keep the PR a DRAFT. Never merge. Never push to main, native-slicer-handoff, the #59 branch, or the #61 branch.

PASS. The commit is on the PR #60 branch. The pull request stays a draft. It was not merged. `main`, `native-slicer-handoff`, the #59 branch, and the #61 branch were not pushed.

> MUST-MATCH: zero change to server/, validation/ (including belt_gcode_gate.py), scripts/, Dockerfile, railway.json, Orca, the Phase 0 analysis, and zero change to experiments/native_slicer_handoff/engine/ or to experiments/native_slicer_handoff/phase1/ except you may copy the one G-code file named below into a local path in order to grade it. Do not edit that G-code. Do not import engine/. Do not read engine/*.py, engine/test_phase1.py, PHASE1_CLEARANCE.md, PHASE1_RULE_COMPLIANCE.md, or clearance_report.json.

PASS. The diff is confined to `experiments/native_slicer_handoff/grader/`. The gate hash is unchanged. The G-code was copied under `/tmp` and was not edited. The named engine files and worker reports were not read.

> FILES: experiments/native_slicer_handoff/grader/ (yours); the single file experiments/native_slicer_handoff/phase1/ramp_candidate.gcode at commit 38f59a1a8037bfd6a1c0fdd01e6a058bde1d800e (PR #61) as the input under test, read-only; optionally experiments/native_slicer_handoff/phase1/ramp_solid.stl at that same commit if you need the intended ramp solid, read-only; experiments/native_slicer_handoff/references/ and measurement JSON at 876a618 read-only; validation/belt_gcode_gate.py read-only. don't explore beyond these.

PASS. The grade used the grader, the one G-code file, the public ramp through the existing proof script, and the gate read-only. The solid STL was not needed.

> TESTS: your grader, prove_phase1_grader.py, and this candidate run only. Do not run the full suite. Do not run engine/test_phase1.py.

PASS. Those three were the only runs.

> CAP: 3/3 / ONE: This is the last reply. Independently grade the Phase 1 candidate ramp G-code with the fail-closed grader you already wrote. Record the result. Do not change the slicer. Do not change your floors to make the file pass. Phase 2 is not authorized.

PASS. This is the recorded grade. The slicer was not changed. The floors were not changed. Phase 2 is not requested and is not authorized.

> HARD PROHIBITIONS (Kendon t2912u, locked): Keep Orca completely unchanged. No production integration. No Railway or server changes. No modification of existing production safety gates. No merging or deployment. No physical printing. Candidate G-code remains experimental and unauthorized for printer execution. Never change the outer surface, seams, layer-change placement or surface quality of any existing committed G-code. Public repo: no patient geometry. Do not invent a slicer. Do not relax R3. Do not treat an R3 pass as clearance. Do not treat SLICER-SKIP as a pass. Do not use the worker's 0.20 mm / 0.90 gyroid thresholds; your floors stay ≥ 0.650 mm median and ≥ 0.940 positive fraction, wall/anchor 0.230 ± 0.020 mm.

PASS. Orca, the server, Railway, and the gate are unchanged. Nothing was merged, deployed, or printed. No committed G-code was edited. No patient geometry was added. No slicer was written. R3 was not relaxed, and the forced R3 result is stated above as not clearance. `SLICER-SKIP` is a FAIL. The gyroid floors used are 0.650 mm and 0.940, with wall and anchor at 0.230 ± 0.020 mm.

> Verify that hash first. If it does not match, FAIL FILE-HASH and stop. Do not grade a different file.

PASS. The hash matched, and this grade is of that file.

> The worker says the CLI exits 2 and the header contains PHASE1_CLEARANCE FAIL and EXPERIMENTAL / UNAUTHORIZED. Confirm or refute that from the file. A fail-closed header is not a pass of your checks.

PASS for this instruction. The header text is confirmed from the file. The exit-2 claim is refuted: the CLI exits 0 with `SLICER-SKIP`. The header was not counted as a pass.

> Grade, independently, with the same checks you proved on V3 and the negative controls. Ramp table only. Do not fill the insole table from this file; a ramp is not an insole.

PASS. The ramp table is above. The insole table was not filled.

> Do not move the 0.050 mm clearance floor. If a new candidate row would also fail V3, say so rather than quietly shifting the threshold.

PASS. The floor is still 0.050 mm. CLEARANCE-DELTA, the same-layer interior travels, and the belt retrace also fail V3, and that is stated in the clearance section.

> Confirm validation/belt_gcode_gate.py sha256 is still a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995.

PASS. `sha256sum` on that file returned that hash.

> Overall: the candidate is not authorized to print.

PASS. Independent validation FAILS. The candidate is not authorized to print.

> FINISH. Then STOP. Do not modify the candidate, the engine, Orca, the gate, the server, or Railway. Do not merge, deploy, or print. Do not request Phase 2. Do not start another analysis round.

PASS. This reply records the grade and stops.
