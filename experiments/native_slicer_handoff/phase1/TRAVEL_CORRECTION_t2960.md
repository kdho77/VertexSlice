# Interior travel correction t2960

Experimental. Not approved for production or print. Not a print authorization.

## Output

not written

`phase1/ApexCore_Single_Insole_InteriorTravel_t2960.gcode` was not written. All 1,103 previously failed interior travels are connected in that layer's STL section and now have a route through the local center. Three travels still end outside that section. Replacing them would move an extrusion endpoint. `rewrite_text` raises before it emits G-code, so those exterior moves are not copied into a shipped file.

Of 4,854 travel chains, 2,567 would be replaced and 2,284 are already a straight path inside the section. The 1,485 mm inset and the 2 mm entry are not the write-gate.

## The 1,103

All 1,103 are in one connected component of the layer STL polygon (not an inset island). All 1,103 were routed. None remain.

## Extrusion versus 59885df7

The printed file has 216,307 `G1` lines with positive `E` and an X or Y word. `rewrite_text` replaces only a non-extruding travel chain whose route stays inside the section after rounding to 0.001 mm. No output was emitted. Temperatures, speeds, layer height, gyroid, wall overlap, and the locked belt advance (`G1 E-0.5 F1800`, bare `G1 Z F600`, `G1 E0.50 F1800`, underside seam) are the printed lines. No travel retract and no Z hop is inserted. V3 layer transitions are untouched.

## Rounding check

A route is kept only after intermediates are rounded to 0.001 mm, any rounded point that lands outside is pulled back inside, and `polygon.covers` accepts the whole polyline. Samples on the run between the endpoints must stay in the local center (clearance at least half the inward-ray peak, with 0.05 mm of grid slack). A pure inward entry or exit may cross the outer band. A chord along one wall is rejected.

## Contact, clearance, distance, time

Builder measurements, not an independent grade, not print authorization. The corrected file was not written, so it has no new figures.

| | Nozzle contact | Longest contact | Travel | Move time |
|---|---:|---:|---:|---:|
| Printed insole `59885df7` | 5,164 | 24.133 mm | 100,102.9 mm | 4,200.5 s |
| V3 ramp `34250547…` | 1,197 | 11.892 mm | 7,026.8 mm | 910.1 s |

V3 is the ramp, not this insole. Clearance of a corrected insole path was not emitted. The three exterior endpoints below are the printed points that miss their layer section.

## Three exterior endpoints

Frozen frame: `stl_y = X - 140`, `stl_z = Y / sqrt(2)`, plane `stl_x - stl_z = K`. Signed distance is in that plane, negative outside. Endpoints were not moved.

- Layer 1, Z 0.651, K 241.267, line 43, `(130.601, 0.094)` → `(124.726, 1.615)`. Start is inside by 0.055 mm (`stl_y -9.399`, `stl_z 0.066`). End is outside by 0.423 mm (`stl_y -15.274`, `stl_z 1.142`). Nearest section point is `(124.994, 1.943)`. The next line is gap infill `G1 X125.046 Y1.580 E0.01322`, whose end is also outside by 0.307 mm. Line 47 then travels `(125.046, 1.580)` → `(127.693, 1.408)`; the end is inside by 0.438 mm. This is not an XY-frame swap: the seam point on the same layer is inside, and 39 of 76 layer-1 extrusion endpoints are outside this section. All 76 are inside the section at Z 0.801 (0.15 mm higher). Smallest correction, not implemented: move `(124.726, 1.615)` to `(124.994, 1.943)` and `(125.046, 1.580)` to `(125.175, 1.859)`, and scale those beads' E with the new length.
- Layer 347, Z 225.737, K 16.181, line 520278, `(144.462, 18.224)` → `(138.947, 17.577)`. The end is inside by 0.209 mm. The start is the gap-infill endpoint on line 520277 and is outside by 0.020 mm (`stl_y 4.462`, `stl_z 12.886`). It is the only layer-347 extrusion endpoint outside the section, and it is inside the section 0.30 mm lower. Smallest correction, not implemented: pull that endpoint to the section at `(144.456, 18.243)`.

## Grader

Not run. There is no output file. A path that stays inside the STL and off the wall can still sit outside the old 1.485 mm inset; that inset is not the write-gate here. The grader was not modified.

## Rule compliance

Did not change the outer surface, seams, layer-change placement, or surface quality. Did not change any extrusion versus 59885df7. Did not add travel retracts or Z-hops. Kept the locked belt seam and the V3 layer transitions. Did not travel across or along the finished top or side. Did not use the exterior perimeter as a corridor. Did not leave original crossing moves in a shipped file. Did not use the 1.485 mm inset or the 2 mm entry as a write-gate. Did not revert 66294215, c074e1c6, or 89dbe067. Did not edit the gate, the grader, Orca, the server, or PR #60. Did not print or deploy.
