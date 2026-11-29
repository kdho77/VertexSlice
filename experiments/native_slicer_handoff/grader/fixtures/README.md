# Surface-protection validation fixtures (not candidates)

These files are here only so the independent grader on PR #60 can prove its
checks. They are not print files. They are not worker deliverables. Do not
copy them onto PR #61. Do not merge.

| File | SHA-256 | Role |
|---|---|---|
| ApexCore_Single_Insole_InteriorTravel_V2.gcode | a94dd66740b0020c8ca450323f7d58165e6b1ceeb3070fa7742e94652cca94c5 | MUST FAIL. Kendon rejected it. Remaining surface-crossing chord. Same anatomical insole as the bundle STL / failed print. |
| live_orca_model_belt270_apexcore.gcode | 89ff023a5e32168e359faa9b0531088baa804393c2380713709423f2eb0021b6 | Surface-protection BENCHMARK only. Live OrcaSlicer 2.3.2-dev ApexCore of `model_belt270.stl` (2026-11-28 at 03:35:59 in the file header). Different part from the anatomical insole. No STL is available for this object, so it cannot be STL-validated. Not a candidate. |

Also required, already in the reference bundle (extract with `extract_references.py`; do not edit the bundle):

| File | SHA-256 | Role |
|---|---|---|
| ApexCore_Single_Insole.stl | 8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649 | Original anatomical STL. Validate G-code against this. |
| ApexCore_Single_Insole_Gyroid_Test.gcode | 59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508 | MUST FAIL. Physically printed. Surface protection failed. Layers bonded. |

On PR #61 at commit `58fba2447d96b7b8d0530bda45700d191c3e5b03`, read-only:

| File | SHA-256 | Role |
|---|---|---|
| experiments/native_slicer_handoff/phase1/insole_travel_contained.gcode | 6be4b24f032d9fb264656cd3e288625e0ffb528bc08335e958194f881cfd563a | MUST FAIL. Perimeter-following travel. Do not edit #61. |

V3 ramp `references/approved_ramp_v3.gcode` SHA-256 `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa` remains the approved extrusion, bonding, and layer-advance reference. Do not edit it.
