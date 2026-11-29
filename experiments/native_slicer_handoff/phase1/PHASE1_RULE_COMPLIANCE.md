# Phase 1 rule-compliance report (Cap 3/3)

Candidate G-code remains experimental and unauthorized for printer execution. This cap changes gyroid travel order, records measured infill density against the approved V3 ramp, corrects the gyroid positive-sample cutoff, and adds a native validation entry. It does not start general-purpose insole slicing.

## Hard prohibition

Kendon t2923u, followed on this run: "You may not change the outer surface, the bottom-center seam, layer-change placement, or surface quality. Never put seams or layer changes on the top surface or the sides. Never add a travel that crosses the intended top or a side. V3 layer transitions stay bare G1 Z… F600 at machine (140.000, 0.090), 146 layers, same Z sequence. Wall geometry, layer height 0.46 mm, temperatures, extrusion parameters, and speeds stay unchanged. Top-surface travel hits must be 0. Side hits must be 0."

The outer surface, the bottom-center seam, layer-change placement, and surface quality were not changed. Seams and layer changes are not on the top or the sides. Gyroid travels are rejected when they properly cross the open top or a side. The final file has 146 bare `G1 Z… F600` advances, first `G1 Z0.651 F600`, last `G1 Z94.979 F600`, at machine (140.000, 0.090). 145/145 beaded advances match V3. Top-surface pre-wall travel hits are 0. Side pre-wall hits are 0. The top/side method is the one in `engine/v3_layer_compare.py` (travels after `;LAYER_CHANGE` and before the first `;TYPE:`). That is the method that counted the 8 top hits on commit 38f59a1a.

## What was not edited

- `validation/belt_gcode_gate.py` was not edited. Its SHA-256 is still `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995`.
- `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode` was not edited. Its SHA-256 is still `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`.
- Nothing under `experiments/native_slicer_handoff/grader/` was edited.
- Item 6 was not implemented. Rectangle-only planning was not replaced. No anatomical insole STL slicing was added. The ramp was not hardcoded into a general-purpose engine.
- This run did not print, merge, deploy, or upload. The header remains `EXPERIMENTAL CANDIDATE — UNAUTHORIZED FOR PRINTER EXECUTION`. The native entry says `NOT AUTHORIZED FOR PRINTER EXECUTION`.

## Precision correction

`GYROID_POS_MIN = 0.993770` was removed from `engine/cli.py`. That lowered cutoff is not the requirement. The replacement is the independent sample set: every other emitted sparse segment, which measures exactly 14406 of 14495 (fraction 0.9938599517074853) on the c5c38f86 candidate. A file passes only when its positive count is at least `ceil(n × 14406/14495 − 1e-9)` and the median is at least 0.717238 mm. There is no 1e-6 slop that would accept 14405 of 14495. This is a precision correction, not a reduced manufacturing requirement. The grader was not edited.

On the final file the same metric is 13173 of 13250 (fraction 0.994189), median 0.720257 mm. The sample count changed because the period changed. The required positive count for 13250 samples is 13169.

## Native validation

Entry point: `experiments/native_slicer_handoff/engine/native_validate.py`. It parses the file and runs the production rule functions. It does not set the slicer identity to OrcaSlicer. Production `detect_slicer` on this header is `unknown`, so `python3 validation/belt_gcode_gate.py` still exits 0 with SLICER-SKIP. That skip is not a pass, and this entry does not treat it as one.

```
python3 experiments/native_slicer_handoff/engine/native_validate.py experiments/native_slicer_handoff/phase1/ramp_candidate.gcode
```

Exit code 1.

R3 conflict, labeled comparison, not clearance and not a pass: forced R3-NO-Z-ONLY fails the same bare-Z advance on this file (145 Z-only, first `G1 Z1.301 F600` at line 57) and on V3 (145 Z-only, first `G1 Z1.301 F600` at line 59). R3 was not disabled. No X or Y word was added to the Z move. The production CLI behavior is unchanged.

## Density and travel

Deposited gyroid geometry was changed. The travel-only file keeps the c5c38f86 extrusions and only changes non-extruding moves. Its sparse volume is 5312.596 mm³ against V3's 2338.412 mm³, so the 4.2 mm period is not equivalent to V3. The final file uses period 4.41 mm (`PERIOD_SCALE` 1.05). Sparse volume is 5005.769 mm³. Scales of 1.06 and above miss the median floor or the exact positive count. The remainder of the gap was not closed, because closing it would miss those floors or would require changing walls, the seam, speeds, or the layer advances. The substitute is not called the original gyroid.

Interior travel contact on the final file is 2852 travels, longest 7.581 mm. The longest is within V3's 11.892 mm. The count is not within V3's 1197. Details, the density table, and both SHA-256 values are in `phase1/GYROID_TRAVEL_AND_DENSITY.md`.

## Cold runs of the shipped file

```
python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode /tmp/final_a.gcode --report /tmp/final_report.json --clearance-md /tmp/PHASE1_CLEARANCE.md --layer-compare-md /tmp/LAYER_TRANSITIONS_VS_V3.md
python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode /tmp/final_b.gcode
```

Both exited 0. Both SHA-256 values were `7ee9d841212659aead4502b87f9504c1ad3701759be0d3b75b2b4207cc286b9c`. The two files were byte-identical. That digest is `phase1/ramp_candidate.gcode`.

`phase1/ramp_candidate_travel_only.gcode` is the earlier period-4.2 travel-only slice, SHA-256 `fb3ca1b4c8813ffd8fe121c155d7d5ca8cb2e7467adf1d0bca04b6e0bda455f9`.

## Exit status

| Executable | Exit | Meaning |
|---|---:|---|
| `engine/cli.py slice` on the shipped candidate | 0 | Delivery floors, V3 advances, zero top and side pre-wall hits |
| `engine/native_validate.py` on that file | 1 | Rules ran. R3 failed. SLICER-SKIP was not a pass |
| `validation/belt_gcode_gate.py` on that file | 0 | SLICER-SKIP only. Not manufacturing approval |
