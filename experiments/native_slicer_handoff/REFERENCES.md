# Reference manifest — repository-hosted artifacts

All five engineering references are available from this branch. No separate upload from the Founder is required.

From the repository root run:

```sh
python3 experiments/native_slicer_handoff/extract_references.py --output /tmp/vertexslice-native-references
```

The script joins the 23 binary archive parts, verifies the archive SHA-256 and all five file SHA-256 values, and extracts the files. No dependencies beyond Python's standard library are required. Use the resulting files for Phase 0; do not execute G-code on any printer.

The repository is public. Identifying G-code comments were redacted; all executable commands are preserved. The anatomical STL and its experimental G-code are byte-identical to the supplied files. The original exact-byte hashes below are for provenance only; verify the repository copy hashes instead.

| Artifact | Repository SHA-256 | Original SHA-256 | Status |
|---|---|---|---|
| VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode | 7e2c14fab60ffc1e4c8213fa89a2fee3f204ea7ba14da446c7137cf452b4bbf9 | 5ded7340959c5307434880d9d504e5c1b1413803c53ecba9779e502d3777c3ab | Physically approved coupon; comments redacted |
| ApexCore_Single_Insole.stl | 8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649 | same | Exact single-mesh STL |
| ApexCore_Single_Insole_Gyroid_Test.gcode | 59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508 | same | Experimental, not physically approved |
| cura_reference_1mm.gcode | 3e544589242dc280d17a3b1ec71a09b23a926a7f3f24d0f4beb521c1effdc59a | e54731ff1e428a280835085348be894ae9bafb1eebcd2bed17c4b3eca44de0c9 | 1 mm Cura reference; comments redacted |
| VertexSlice_ApexCore_Gyroid_1p5_to_10mm_Ramp_v2.gcode | 95994d1a6dcfba9ea480e8d2d813bf9535f1f27a55c37e0782ad938d057aab15 | 33292f15729b1c07b9ae308da60c6b1a5bbb5b45d87d1ad68aacee821435c801 | V2 comparator; comments redacted |

Archive SHA-256: `b8197b1952c57e4f31e0096bc7eb652e0c3b04faa7993c4d693d812dd4f54dc1`.

The earlier public standalone synthetic copy at references/approved_ramp_v3.gcode remains unchanged for continuity; use the extracted copy as the primary engineering reference. The experimental generator source has not been recovered. Do not infer full-insole print approval or safety certification from the ramp. Existing repository fixtures remain available for additional tests.
