# Phase 1 rule-compliance report

Candidate G-code is experimental and unauthorized for printer execution. Clearance of the coordinated lift fails on every beaded advance. This report does not authorize Phase 2, printing, merging, or deployment.

The engine tests are not an independent grader. `experiments/native_slicer_handoff/grader/` was not created or edited.

## Evidence used below

| Check | Command | Result |
|---|---|---|
| Unit tests | `python3 experiments/native_slicer_handoff/engine/test_phase1.py` | 11 tests, OK, 30.070 s |
| Ramp STL | `python3 experiments/native_slicer_handoff/engine/cli.py write-ramp --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl` | SHA-256 `89240e0307467a060fb29fc608573f4ef347e651d34ff8dc4c6a3b8b448a51d3` |
| Slice | `python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode experiments/native_slicer_handoff/phase1/ramp_candidate.gcode --report experiments/native_slicer_handoff/phase1/clearance_report.json --clearance-md experiments/native_slicer_handoff/phase1/PHASE1_CLEARANCE.md` | exit 2, SHA-256 `ded7b7f3ff1fbad04bea0940bec1e283ae339e49ff98313f83c31d6f99a64752` |
| Second cold slice | same `slice` command with `--gcode /tmp/ramp_phase1_b.gcode` | exit 2, `cmp` against `ramp_candidate.gcode` is byte-identical, same SHA-256 |
| V3 file | SHA-256 of `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode` | `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`, unchanged |
| CLI gate | `GcodeValidator.validate()` on `ramp_candidate.gcode`, slicer left as detected | `OK SLICER-SKIP`: `Slicer detected: 'unknown' — OBP belt checks apply to OrcaSlicer only. Passing without checks.` This skip is not a pass. |
| Forced rules | same file, `slicer` set to `orcaslicer`, then `parse()` and the check methods. `validate()` was not used for this result. `validation/belt_gcode_gate.py` was not edited. | R3, R7, R11 OK. R8 WARN. See the gate section. |

HEAD at the start of this work was `876a6183ccee97c10b3cde2ceec84436f86d9e8f`. New files are only under `experiments/native_slicer_handoff/engine/` and `experiments/native_slicer_handoff/phase1/`.

## Process rules

> MODEL: grok-4.7, fast=false, context=256k (hard algorithm: native belt slicer, gyroid, extrusion physics, coordinated lift-and-belt-advance G-code)

PASS. This change is that slicer, that gyroid substitute, that extrusion model, and that lift measurement.

> REPO: https://github.com/kdho77/VertexSlice

PASS. All edits are in that checkout.

> BASE: PR #59 head 876a6183ccee97c10b3cde2ceec84436f86d9e8f (branch cursor/phase-0-reference-analysis-for-native-apexcore-slicer-05bd). Start from that commit. Do not use native-slicer-handoff tip as if it contained the Phase 0 analysis.

PASS. `git rev-parse HEAD` before these commits was `876a6183ccee97c10b3cde2ceec84436f86d9e8f`. Spec numbers were taken from the files at that commit. `origin/native-slicer-handoff` is `e4e5776c03046707ebe244f60ee11221abad12d2` and does not contain `NATIVE_SLICER_REFERENCE_ANALYSIS.md`.

> PUSH: new branch off 876a618 + DRAFT PR against native-slicer-handoff, title "Phase 1: standalone native slicer (do not merge)". Never merge. Never push to main, native-slicer-handoff, the #59 branch, or the #60 branch.

PASS for the branch and the push target. The only push is `cursor/phase-1-standalone-native-apexcore-slicer-and-coordinated-lift-and-belt-advance-63eb`. The PR is a draft against `native-slicer-handoff` with that title. It is not merged.

> MUST-MATCH: zero change to server/, validation/ (including belt_gcode_gate.py), scripts/g2b_heelmod/, Dockerfile, Dockerfile.server, railway.json, requirements, Orca chains. No VERTEXSLICE_APEXCORE_ENGINE flag. No production integration. No Railway or server changes. Orca remains the only production engine and stays completely unchanged.

PASS. `git status` shows new files only under `experiments/native_slicer_handoff/engine/` and `experiments/native_slicer_handoff/phase1/`. No `VERTEXSLICE_APEXCORE_ENGINE` string was added. Orca sources under `src/` are untouched.

> FILES: experiments/native_slicer_handoff/ at 876a618 (IMPLEMENTATION_SPEC.md, NATIVE_SLICER_REFERENCE_ANALYSIS.md, REFERENCES.md, extract_references.py, references/approved_ramp_v3.gcode, measurement JSON); PR #60 grader/PHASE0_INDEPENDENT_GRADE.md and grader/grade_phase0.py (read-only, do not edit); validation/belt_gcode_gate.py (read-only); server/requirements.txt (read-only, existing Python libs only: NumPy, Shapely, Trimesh, Manifold3D). Write new code only under experiments/native_slicer_handoff/engine/ and experiments/native_slicer_handoff/phase1/. don't explore beyond these.

PASS. New files are only in those two directories. The gate, the V3 G-code, the Phase 0 grader, and `server/requirements.txt` were not edited. Runtime imports are NumPy and Shapely, which that requirements file already pins. The STL writer does not depend on Trimesh.

> TESTS: targeted tests for what you touch only. Do not run the full suite. You may import belt_gcode_gate.py rule functions read-only. Do not edit the gate. Do not treat your own tests as the independent grader; a separate agent owns that.

PASS. The only test command was `python3 experiments/native_slicer_handoff/engine/test_phase1.py`. The full suite and `validation/belt_smoke.sh` were not run. The gate module was imported and its check methods called. It was not edited. These tests are not the independent grader.

> CAP: 1/3

PASS. This is the one authorized Phase 1 change.

> ONE: Phase 1 only, as authorized by Kendon t2912u: a working standalone slicer, generated ramp G-code, and analytical clearance verification of a coordinated lift-and-belt-advance. Then STOP. Do not start Phase 2. Do not print.

PASS for the scope. The slicer runs, the ramp G-code is generated, and the clearance measurement is in `PHASE1_CLEARANCE.md`. Phase 2 was not started. Nothing was printed. The clearance measurement itself fails; that result is reported below and is not treated as a pass.

> HARD PROHIBITIONS (Kendon t2912u, locked): Keep Orca completely unchanged. No production integration. No Railway or server changes. No modification of existing production safety gates. No merging or deployment. No physical printing. Candidate G-code remains experimental and unauthorized for printer execution. Never change the outer surface, seams, layer-change placement or surface quality of any existing committed G-code. Never put seams or layer changes on the top surface or sides. Public repo: commit no customer/patient geometry, order IDs, or private G-code. Do not run Orca corrections on native output. Do not edit the V3 reference file.

PASS. Orca, `server/`, Railway files, and `validation/belt_gcode_gate.py` are unchanged. Nothing was merged, deployed, or printed. The candidate header says `EXPERIMENTAL CANDIDATE — UNAUTHORIZED FOR PRINTER EXECUTION`. No existing committed G-code was rewritten: the V3 SHA-256 is still `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`. The committed solid is the analytic ramp, 12 triangles, STL header `phase1 analytic ramp; experimental; not patient geometry`. No order id is in the commit. Native output was not passed through an Orca correction.

Seams and layer changes of the candidate are at machine `(140.000, 0.090)`. `test_seams_flow_and_efix` checks that every one of the 146 outer paths starts and ends there, and that the start Y is not the top when the top is above 0.25 mm. Z words occur only as `G1 Y… Z…` at X 140. Count of `G1` lines that carry both X and Z: 0. Count of bare `G1 Z`: 0.

> AUTHORITY: Kendon t2912u. Phase 0 is sufficiently complete to begin engineering. The two unresolved requirements (mechanical clearance of the belt advance, and independent validation that cannot pass defective G-code) remain mandatory blockers for physical printing, not for this software development. Phase 1 ends with a working standalone slicer, generated ramp G-code, analytical clearance verification and independent validation results. Stop and request authorization before Phase 2 physical testing. Do not request Phase 2 yourself; report and STOP.

PASS for stopping. Mechanical clearance is unresolved: 0 of 145 beaded advances are clear throughout. Independent fail-closed validation is not this agent's deliverable and was not written here. Phase 2 is not requested.

## Native slicer

> Build a functional, deterministic, standalone Python CLI that accepts an STL and writes candidate G-code. Use existing libraries only. No new service, no C++ or Rust.

PASS. `experiments/native_slicer_handoff/engine/cli.py` has `write-ramp` and `slice`. Libraries used are NumPy and Shapely. There is no new service and no C++ or Rust.

> Preserve the validated V3 manufacturing characteristics: Machine-coordinate wall spacing. Belt kinematics: X=x, Y=√2·z, Z=y+z. Physical layer height h=0.46 mm, layer progression √2·0.46 = 0.650538 mm. In-plane metric dX²+dY². Do not apply Orca efix. Do not double-apply the belt map.

PASS. The map is applied once in `slice.py`. Planes are `round(i·√2·0.46, 3)`: first Z 0.651, last 94.979, 146 layers (`test_ramp_sections`). `test_seams_flow_and_efix` compares E per millimetre on X-parallel and Y-parallel 1.00 mm beads; the median ratio differs by less than 0.1 percent, so the belt map is not applied a second time as an E correction.

> 0.230 mm bead-envelope overlap, both widths: (w_a+w_b)/2 − centerline distance. Criterion 0.230 ± 0.02 mm in the machine metric. Do not replace this with a 0.20 mm centerline test.

PASS for the ramp walls. `test_schedule_widths_and_overlap` checks consecutive horizontal centerlines whose spacing is under 1.2 mm: overlap is 0.230 within 0.02 mm on every solid and wall pair. Gyroid-to-wall overlap is the same formula: min 0.229000 mm, median 0.230000 mm, max 0.230000 mm, 2406 chains, all inside 0.230 ± 0.02 mm.

> 0.46 mm physical layer height.

PASS. Header and every layer comment say `PHYSICAL_LAYER_HEIGHT:0.460`. `H = 0.46` in `constants.py`.

> Variable-width solid infill in thin sections, as measured on V3. w = (S + (n−1)·0.230) / n from the analysis. Do not extrapolate the wide-bead area formula to w < h; reject or report those moves rather than inventing a formula.

PASS. `choose_fill` uses that width. `test_schedule_widths_and_overlap`: layer 1 is n=1, layer 6 is n=4, layer 22 is n=6, layer 27 is solid at thickness 2.960 mm, layer 28 is sparse. `bead_area` raises `NarrowBead` for w < 0.46. `test_formula_and_ceilings` raises on width 0.30 mm. A caller STL with a sliver narrower than 0.46 mm records the layer in `rejected_narrow` and does not emit it. The ramp report has `rejected_narrow` empty. No emitted width is below 0.46 mm (`narrow == 0` in `test_seams_flow_and_efix`).

> Gyroid infill with proper wall anchoring. Original equation was not recovered. Use the stated substitute f = sin(kx)cos(ky)+sin(ky)cos(kz)+sin(kz)cos(kx), k=2π/4.2, evaluated at true part coordinates (x, y_along, z_height), phase k·0.46 per physical layer. Do not phase on layer index while leaving height fixed. Clip inside the inner wall. Each chain's closest approach must overlap the inner wall by 0.230 ± 0.02 mm. Bead width follows the coupon: 0.70 mm on early sparse layers, 1.00 mm from layer 36, 60 mm/s. Do not call this the original gyroid. Do not spend this pass reverse-engineering further.

PASS on the substitute, and the file says it is a substitute. `gyroid.py` evaluates `f` at `(x, y_along, z_height)`. The G-code comment says the phase is `k*z`, not a layer index. Anchor overlap is 0.229000 to 0.230000 mm. Layer 28 gyroid width is 0.70 mm. Layer 36 gyroid width is 1.00 mm. Sparse infill feed is `F3600` (60 mm/s). Adjacent-layer envelope overlap: 28934 samples, median 0.71737 mm (threshold 0.20 mm), positive fraction 0.99378 (threshold 0.90), minimum −0.67887 mm. The header says `The substitute is not the original gyroid.`

> Approved extrusion and speed characteristics. A = h(w−h)+πh²/4 for w≥h. Filament area π(1.75/2)². E = physical length · A / filament area. Q = A · speed. Speeds mm/s: belt-facing outer 20, other walls 35, gyroid/gap 60, XY travel 200, belt advance 10. ApexCore 95A, 1.0 mm nozzle, 1.75 mm filament, 225 C, pressure advance 0.05, as in the V3 preamble. Ramp flow ceiling 27.50 mm³/s. Absolute ceiling 35 mm³/s. A 1.40 mm bead at 60 mm/s is 35.92 mm³/s and must not be emitted.

PASS. `test_formula_and_ceilings` gets bead area 0.414590 mm² at w=1.00 mm and 35.915 mm³/s at w=1.40 mm and 60 mm/s, and `check_flow` rejects that move. Candidate peak flow is 27.4615 mm³/s, under 27.50. Preamble has `M109 S225` and `SET_PRESSURE_ADVANCE ADVANCE=0.05`. Belt edges are `F1200`, other walls `F2100`, gyroid `F3600`, travel `F12000`, the lift `F600`. Toe halves are `F600`.

> Bottom-center seam placement. V3 seam is machine (140.000, 0.090). Every outer loop starts and ends there. No seam on the top or a side.

PASS. `test_seams_flow_and_efix`: 146 layers, each outer path starts at X 140.000 ± 0.02 and Y 0.090 ± 0.02 and ends there. Where the top Y is above 0.25 mm, the start Y is more than 0.05 mm away from that top.

> Protection of the top and side surfaces. No travel across the top. Layer transitions stay centered on the belt-facing side.

PASS for placement. Every Z-bearing move is `G1 Y… Z…` with no X word, so it stays on X=140. The return is `G1 Y0.090`. When the layer being left has a top centerline, the lift Y is capped to the midpoint between the seam and that top, minus 0.001 mm. Example, advance onto Z=1.952: lift Y 0.491, capped. Gap and gyroid entries travel on X=140 rather than across a side.

> Ramp geometry to slice, from the measured V3 spec, not from an unrelated STL: 36 mm wide across the belt (x −18 to 18, machine X 122 to 158, centered at 140). After the toe, thickness 1.5 + 0.1·station mm, last station 84.981 mm at 9.998 mm. Then a 45° cut adds 10 mm at the back. Do not substitute the OrthoCAD sample STL or the experimental insole STL. Generate the ramp solid from these rules, write it as an STL the CLI consumes, and also keep the CLI able to accept a caller-supplied STL. A ramp pass does not establish anatomical insole behavior. Do not claim it does. Do not slice the experimental insole as a Phase 1 deliverable.

PASS. `ramp_solid_triangles` builds x from −18 to 18 and the profile (0, 0) → (95, 0) → (85, 10) → (0, 1.5). `test_ramp_sections`: machine X span 36.0 mm, layer 1 station 0 and thickness 0.651 mm, layer 3 station 0.411 mm, layer 146 station 84.981 mm and thickness 9.998 mm. `test_caller_stl` slices a separate belt-aligned block through the same CLI functions. The header says `A ramp slice is not an insole.` The experimental insole was not sliced.

> Determinism: two cold runs of the same STL must produce byte-identical G-code. Report the command and the hashes.

PASS.

```
python3 experiments/native_slicer_handoff/engine/cli.py slice \
  --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl \
  --gcode experiments/native_slicer_handoff/phase1/ramp_candidate.gcode \
  --report experiments/native_slicer_handoff/phase1/clearance_report.json \
  --clearance-md experiments/native_slicer_handoff/phase1/PHASE1_CLEARANCE.md
```

Exit 2. SHA-256 `ded7b7f3ff1fbad04bea0940bec1e283ae339e49ff98313f83c31d6f99a64752`. The same command writing `/tmp/ramp_phase1_b.gcode` exited 2 and `cmp` reported the two files identical. `test_cli_cold_runs` repeats that check.

> Candidate G-code must carry a header that it is experimental and unauthorized for printer execution. Do not pass --upload. Do not send anything to a printer.

PASS. First line: `; EXPERIMENTAL CANDIDATE — UNAUTHORIZED FOR PRINTER EXECUTION`. The first 30 lines do not contain `orcaslicer`, `orca slicer`, `orcabelt`, or `orca belt`. The file contains no `--upload`. Nothing was sent to a printer.

## Coordinated belt advancement

> REJECT the sideways chord proposal (G1 X{x+w} Y0.090 Zz F600, then G1 X{x} Y0.090 F600). Independent grade on PR #60 measured that it stays inside the previous bead longer than a pure Z move on all 145 advances that have a bead: chord contact 0.430 to 1.011 mm versus pure-Z 0.276 to 0.455 mm (0.648 vs 0.354 mm at w=1.00). The X move runs along the bead. The return at the new Z still intersects the bead once the 0.5 mm nozzle radius is included. Do not implement it. Do not emit it.

PASS. The chord is not emitted. G-code lines with both an X word and a Z word: 0. The same comparison, recomputed and not emitted: chord contact min 0.43044 mm, median 0.64804 mm, max 1.01123 mm. Pure-Z contact min 0.27580 mm, median 0.35355 mm, max 0.45550 mm.

> Investigate a coordinated nozzle-lift and belt-advance trajectory that: Minimizes unavoidable contact when leaving the deposited bead.

FAIL as a minimization against pure Z. The emitted path's ellipse contact is longer than pure Z on 145 of 145 beaded advances: min 0.33097 mm, median 0.43083 mm, max 0.51093 mm, against pure-Z 0.27580 to 0.45550 mm. Pure Z is the shortest point-contact exit of this ellipse, and R3 forbids emitting it. The lift is shorter than the rejected chord (0.430 to 1.011 mm) and it does not run along the bead. It does not beat pure Z.

> Establishes clearance before substantial belt advancement.

FAIL. Clear throughout the departure and the return: 0 of 145. The return nozzle gap is negative on all 145: min −0.30550 mm, median −0.20255 mm, max −0.12480 mm. The center is past the bead (center gap min 0.19450 mm, max 0.37520 mm) and the 0.5 mm tip is not.

> Accounts for actual nozzle geometry (1.0 mm nozzle; state any further geometry assumption explicitly), the 45° belt, and previously deposited material (bead envelopes of the layer being left and prior layers).

PASS as a stated model, and that model is what shows the failure. The tip is a disk of radius 0.5 mm in the machine XZ plane at the commanded Y. A shoulder wider than the orifice is not assumed, because it is not in the coupon. The 45° belt is the map Y=√2·z, Z=y+z. Contact uses the belt bead just finished and the other horizontal beads of that layer. The write-up is `PHASE1_CLEARANCE.md`.

> Returns to the bottom-center seam.

PASS. Every beaded advance records `y_seam_after` = 0.090. The second move is `G1 Y0.090 F12000`.

> Satisfies R3, R7 and R11 when the production gate rule functions are run read-only (forced slicer identity is allowed for analysis; the CLI still returns SLICER-SKIP on a non-Orca header, and that skip is not a pass).

PASS for those three checks. FAIL is not the right word for the skip: the skip happened, and it is not a pass.

Forced, after `slicer = "orcaslicer"` and `parse()`:

| Check | Status | Text |
|---|---|---|
| R3-NO-Z-ONLY | OK | No Z-only moves (no bare belt advances) |
| R7-1ST-Y | OK | First layer Y range [0.090, 1.011]mm |
| R11-GANTRY | OK | Known machine gantry Y ≥ -0.05mm on model moves (emitted Y is Y_mach, not virtual Y) |

CLI `validate()`: `OK SLICER-SKIP`, `Slicer detected: 'unknown'`. That skip is not a pass.

The same forced parse also returned OK for R1-Z-CONST, R2-NO-NEG-Z, R4-Z-ONCE (`Z appears ≤3× per layer (travel_with_z=145, layers=146)`), R5-EXT-NO-Z (`All 30916 extrusion moves are XY-only`), R6-Y-HOPS, and R9-Z-MONO. R8-Z-STEP WARN: `Avg Z step=0.651mm (expected ~0.283mm).` `Z_STEP_EXPECTED` was not edited. R8's warning is the 0.46 mm physical step, and it is not a clearance result.

> Does not compromise extrusion geometry. All extruded segments of the ramp must keep V3's deposition. Do not move deposited beads to make the advance look clear.

PASS. Z is not on any extrusion (`ext_with_z` = 0). Bead centerlines stay on the V3 spacing. The advance does not shift a deposited bead.

> Do not introduce artificial XY movements merely to satisfy R3. A token XY, or a zero-delta restatement of the same XY with a Z word, is unacceptable. Bare G1 Z is also not the solution; R3 correctly forbids a stationary nozzle while the belt moves.

PASS. Beaded advances command ΔY from 0.401 mm to 0.921 mm. Bare `G1 Z` count is 0. The Z move always changes Y. There is no X word on it.

> Clearance is a measurement, not an R3 pass. For every one of the 146 layer changes, report: path, contact length with the previous bead versus pure-Z, whether the nozzle volume is clear of deposited plastic throughout the move (including the return to the seam), and Y of the seam afterwards. If a trajectory does not show clearance throughout, say so with numbers. Do not claim R3 compliance as clearance. Do not relax R3. Do not edit the gate. If you cannot find a trajectory that clears, still deliver the slicer, keep the unsafe advance out of the candidate G-code or clearly fail-close it, and report the blocker. Do not invent a new manufacturing strategy beyond this lift-and-advance question.

PASS for the reporting and fail-close obligation. FAIL for clearance of the nozzle.

`PHASE1_CLEARANCE.md` has one row for each of the 146 advances: path data (Z, bead, dZ, dY, lift Y, capped), pure-Z contact, emitted-path contact, rejected-chord contact, center gap, nozzle gap, seam Y, and a clear flag. Advance 1 has no prior bead. The other 145 are `clear = no`, seam Y 0.090, nozzle gap −0.306 to −0.125 mm. R3 is OK and is not claimed as clearance. The gate file is unchanged. The candidate header says `PHASE1_CLEARANCE FAIL`. Each beaded layer comment states the nozzle gap. The CLI exits 2. The lift is still in the file, marked failed, because omitting the Z word would deposit later layers at the wrong Z. No other manufacturing strategy was added.

No path that ends at `(140, 0.090, Z_next)` clears a 0.5 mm tip of the previous belt bead. The gap at the seam is 0.195 to 0.375 mm and the radius is 0.5 mm. +Y from there goes through the wall stack or toward the top. −Y goes through the belt and would violate R11.

## What this change does not do

> Do not write the independent fail-closed grader. A separate agent is building it under experiments/native_slicer_handoff/grader/. Do not edit that directory. Do not import your engine from a grader and call that independent. You may keep small unit tests next to the engine.

PASS. `grader/` was not added or edited. Tests live in `engine/test_phase1.py`.

> Do not implement Phase 2–6. Do not integrate into the server. Do not change OrthoCAD, the API, or Railway.

PASS. No server, API, OrthoCAD, or Railway file is in the diff.

## Deliverables

> Standalone CLI and engine under experiments/native_slicer_handoff/engine/

PASS. `cli.py`, `constants.py`, `extrusion.py`, `meshio.py`, `slice.py`, `gyroid.py`, `toolpath.py`, `advance.py`, `gcode.py`, `test_phase1.py`.

> Ramp STL generated from the measured spec, and the candidate ramp G-code it produced, clearly marked experimental / unauthorized to print

PASS. `phase1/ramp_solid.stl`, `phase1/ramp_candidate.gcode`.

> Analytical clearance write-up for the lift-and-advance, with the per-advance table

PASS. `phase1/PHASE1_CLEARANCE.md` and `phase1/clearance_report.json`. The measured clearance is a failure.

> Byte-identical dual-run hashes

PASS. Both runs: `ded7b7f3ff1fbad04bea0940bec1e283ae339e49ff98313f83c31d6f99a64752`.

> How forced R3, R7, R11 scored the candidate file (and the CLI SLICER-SKIP result, which is not a pass)

PASS. Recorded in the gate table above. R3 OK, R7 OK, R11 OK. CLI result SLICER-SKIP, which is not a pass.

> Rule-compliance report

PASS. This file.

## Existing G-code and candidate surfaces

No existing committed G-code had its outer surface, seams, layer-change placement, or surface quality changed. The V3 reference hash is unchanged. The candidate is a new file.

No seam or layer change of the candidate is on the top or a side. Every outer loop starts and ends at machine (140.000, 0.090). Every layer change is a Y move at that X, then a return to Y 0.090.

Phase 2 is not authorized. Nothing in this change was printed, merged, or deployed.
