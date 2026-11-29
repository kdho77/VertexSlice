# Failed manufacturing reference

`ApexCore_Single_Insole_Gyroid_Test.gcode` is a failed manufacturing reference and a negative-control fixture for the independent grader.

SHA-256: `59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508`

The bytes in the reference bundle are unchanged. This file was not edited. `reference_bundle/` was not edited. `REFERENCES.md` was not edited.

`REFERENCES.md` still says "Experimental, not physically approved". That status is now: physically printed, surface protection failed, layers bonded, do not use as a pass fixture.

Kendon printed it. The top surface is not clean, so surface protection failed. All of the layers bonded. Everything else in that print was good. Only the zero-surface-crossing behavior was missing. It is not a density problem and not a bonding problem. It is not a pass, not a golden, and not a candidate.

The header says "EXPERIMENTAL SINGLE ANATOMICAL INSOLE - V3-inspired belt slicing". There is no `reduce_crossing_wall` in the file. It did not follow Avoid crossing walls. Layer order is Gap fill, then Sparse infill, then Inner wall, then Outer wall. Long F12000 travels run before that layer's walls are extruded.

The independent grader must still find the violations, including layer 149, Z 96.930, line 58475 `G1 X110.241 Y8.290 F12000`, before it can approve any replacement. This builder does not edit the grader and does not declare that bar met.

Builder's count on the unchanged file, proper intersection at least 0.4 mm from both ends of the travel: 1631 travels cross the outer wall, 1372 cross the inner wall, 1974 cross any wall, 69 of the outer crossings are 10 mm or longer, across 55 layers. These are the builder's numbers, not the grade. The published read-only counts were 1574 outer, 1333 inner, 1917 any, and 68 travels of 10 mm or longer. A later strict check of the same file reported 1631 outer, 1373 inner, and 69 of 10 mm or longer. Line 58475 is in the set this builder flags.

A travel-contained copy is `phase1/insole_travel_contained.gcode`. It is the builder's file, not the grade. Only non-extruding travels were changed. Extrusion commands, bare Z moves, underside seam adjustments, the `G1 E-0.5 F1800` / `G1 E0.50 F1800` pair, and the ending `G1 E-1` are unchanged. Builder wall-crossing count on that copy: 0 outer, 0 inner.
