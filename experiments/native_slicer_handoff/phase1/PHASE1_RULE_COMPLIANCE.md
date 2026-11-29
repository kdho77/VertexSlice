# Phase 1 rule-compliance report (Cap 2/3 — V3 layer advance)

Candidate G-code remains **experimental and unauthorized for printer execution**. This cap replaces the Y-lift layer advance with the physically printed V3 `G1 Z` advance. Disk clearance is reported as risk information only. Phase 2 is not authorized.

## Evidence

| Check | Command | Result |
|---|---|---|
| Unit tests | `python3 experiments/native_slicer_handoff/engine/test_phase1.py` | 11 tests OK |
| Slice (cold ×2) | `python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode experiments/native_slicer_handoff/phase1/ramp_candidate.gcode --report experiments/native_slicer_handoff/phase1/clearance_report.json --clearance-md experiments/native_slicer_handoff/phase1/PHASE1_CLEARANCE.md --layer-compare-md experiments/native_slicer_handoff/phase1/LAYER_TRANSITIONS_VS_V3.md` | slicer exit **0** both runs; SHA-256 `36553dc98c0665c9ec229eba8a730d6049fe1fa88ba7e30c1a094faf1c4dc07f`; `cmp` byte-identical |
| Production gate CLI | `python3 validation/belt_gcode_gate.py experiments/native_slicer_handoff/phase1/ramp_candidate.gcode` (no `--upload`) | process exit **0**, `SLICER-SKIP` — not a pass and not permission to print |
| `belt_gcode_gate.py` SHA-256 | read-only | `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995` unchanged |
| V3 reference SHA-256 | read-only | `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa` unchanged |
| Prior candidate (38f59a1a) | SHA-256 `ded7b7f3…` | superseded by this file |

## Kendon t2916u direction (Cap 2/3)

> Use V3 as the empirical manufacturing baseline. … The clearance model is useful for identifying potential risks, but it should not become an absolute acceptance criterion until its predictions have been validated against actual printer behavior.

**PASS.** Layer advance now matches V3. Clearance is in `PHASE1_CLEARANCE.md` as risk-versus-V3 only. Slicer exit is no longer tied to disk clearance.

> Do not silently disable R3.

**PASS.** `validation/belt_gcode_gate.py` was not edited. R3 was not disabled. We did not add X or Y on the Z advance to satisfy R3.

> Remove the eight top-surface travels from the Y-lift.

**PASS.** Pre-wall top-surface travel hits **0** (was 8 on layers 2–5 at commit 38f59a1a). Side pre-wall hits **0**. Method: `engine/v3_layer_compare.py`, travels after `;LAYER_CHANGE` and before the first `;TYPE:` versus each layer’s intended outer top edge (`LAYER_TRANSITIONS_VS_V3.md`).

> REPLACE … with V3's exact printed layer advance … G1 Z{z} F600 with no X and no Y on that command.

**PASS.** 145 / 145 beaded advances match V3 command sequences (`v3_exact_beaded_matches`: 145, `v3_transition_differences`: 0). Example layer 2: retract, `G1 Z1.301 F600`, unretract at the belt-center seam. No residual Y lift on any layer. Sideways chord not emitted.

## Manufacturing preservation

| Metric | Threshold | Measured | |
|---|---:|---:|---|
| Wall / gyroid anchor overlap | 0.230 ± 0.020 mm (±0.02) | min 0.229000, median 0.230000, max 0.230000 | PASS |
| Gyroid adjacent median | ≥ 0.717238 mm | 0.717372 | PASS |
| Gyroid adjacent connectivity | ≥ 0.993770 (≥ V3 96.74%) | 0.993779 | PASS |
| Peak ramp flow | ≤ 27.50 mm³/s | 27.4615 | PASS |
| Layers / Z step | 146, round(i·√2·0.46, 3) | unchanged schedule | PASS |
| Outer seam | (140.000, 0.090) start/end | `test_seams_flow_and_efix` | PASS |
| Substitute gyroid | unchanged equation | yes | PASS |

## Gate reporting (honest)

**Production CLI** (`validate()`, slicer detected `unknown`):

- `OK SLICER-SKIP` — OBP belt checks apply to OrcaSlicer only. **Not a pass. Not permission to print.**

**Forced read-only rules** (`slicer = orcaslicer`, `parse()`, check methods only):

| File | R3 | R7 | R11 | R8 |
|---|---|---|---|---|
| `phase1/ramp_candidate.gcode` | **FAIL** (145 Z-only, first line 56 `G1 Z1.301 F600`) | OK [0.090, 0.090] mm | OK | WARN avg step 0.651 mm |
| `references/approved_ramp_v3.gcode` | **FAIL** (145 Z-only, first line 59) | OK [0.090, 0.090] mm | OK | WARN avg step 0.651 mm |

R3 failure matches V3’s printed advance. R3 was not edited or relaxed. A separate agent is documenting whether R3’s stated purpose applies to that V3 behavior.

## Prohibitions (this cap)

- **PASS** — No nozzle measurements. Disk model not “corrected.” No new advance trajectory. No token XY on Z moves. No edit to gate, V3 file, Orca, server, Railway, or `grader/`.
- **PASS** — Did not change outer surface, wall/gyroid/solid infill geometry, seam placement of extruded loops, E values on walls, or the ramp STL. Only layer-advance emit and reporting changed.
- **PASS** — Did not print, merge, deploy, or `--upload`. Header still `EXPERIMENTAL CANDIDATE — UNAUTHORIZED FOR PRINTER EXECUTION`; no “authorized” wording.
- **PASS** — Layer changes stay at belt-center seam `(140.000, 0.090)`, not on the top or a side. No seam on top/side of candidate loops.

## Exit status (two executables)

| Executable | Exit | Meaning |
|---|---:|---|
| Phase 1 slicer `cli.py slice` | **0** | Delivery OK: V3 advances, zero top/side pre-wall hits, manufacturing thresholds, determinism |
| `validation/belt_gcode_gate.py` on candidate | **0** | `SLICER-SKIP` only — not manufacturing approval |

## Artifacts

- `phase1/ramp_candidate.gcode` — `36553dc98c0665c9ec229eba8a730d6049fe1fa88ba7e30c1a094faf1c4dc07f`
- `phase1/LAYER_TRANSITIONS_VS_V3.md` — per-advance table, 145/145 exact
- `phase1/PHASE1_CLEARANCE.md` — disk risk vs V3, not acceptance

**STOP.** Phase 2 not requested. File prepared for independent grader only, not for print authorization.