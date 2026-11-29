# Gyroid travel routing and measured density

This is a measurement record for the Phase 1 ramp. It is not a print authorization. The substitute gyroid is not the original gyroid. Nothing here is an independent grade.

## Routing

`engine/toolpath.py` `_add_gyroid` no longer walks every chain out to the centerline and back. `engine/travel_route.py` `order_chains` does the following, and only this:

- Chains stay in their generated segment list. A chain may be reversed. Reversal does not change the undirected extrusion.
- Chains are not merged, split, resampled, or restyled.
- Order is deterministic. Each step ranks both directions of every remaining chain by distance from the nozzle, then scores only the nearest 8. The score is worst-segment interior contact, then total contact, then length, then the chain's original index, then the reverse flag. No random source, clock, or process hash.
- The connector is the straight segment when that segment does not properly cross the open top edge or a side edge of the outer wall.
- The belt alternative (down to Y=0.090, across, then up) is used only when the straight segment is blocked, or when its interior contact is longer than 8 mm and the belt alternative is shorter in contact. It is not the default.
- After the last chain the nozzle returns to the bottom-center seam (140.000, 0.090) before the inner wall and the outer wall. The return uses the belt alternative only when that path's worst-segment contact is strictly lower than the straight return.
- Layer advance is still the existing bare `G1 Z… F600` at that seam.

## Interior travel contact

Same definition the independent grade used, checked by reproducing its published counts. A non-extruding move that does not change Z is sampled every 0.05 mm. Samples within 0.15 mm of either end are ignored. A sample counts when the nozzle center is within half the bead width of an already deposited same-layer bead. Belt beads are excluded: both endpoints within 0.020 mm of Y=0.090, `|dX| > 0.2`, `|dY| < 0.05`. A move counts when the summed hit length is greater than 0.050 mm. An unretract (`E > 0.01` with no XY motion) is a deposited point, which is what makes the V3 count 1197 rather than a lower number. Implementation: `engine/metrics.py` `same_layer_interior_contact`.

| File | Travels counted | Longest contact |
|---|---:|---:|
| V3 `approved_ramp_v3.gcode` | 1197 | 11.892481 mm |
| c5c38f86 `ramp_candidate.gcode` (SHA-256 `36553dc98c0665c9ec229eba8a730d6049fe1fa88ba7e30c1a094faf1c4dc07f`) | 5076 | 14.314125 mm |
| Travel-only, period 4.2 mm | 3018 | 7.770466 mm |
| Final candidate, period 4.41 mm | 2852 | 7.580999 mm |

The longest contact on the travel-only file and on the final file is below V3's 11.892 mm. The count is not. 2852 is above 1197. Closing that gap needs about as few chains as V3 (786 emitted sparse runs). The period that gets there misses the adjacent-median floor, so the count target is not met. This is additional risk versus V3, not a pass.

## Travel distance and kinematic time

Travel distance is the sum of in-plane lengths of non-extruding G0/G1 moves. Time is the sum of `length / (modal F/60)` over G0/G1. Length is `hypot(dX, dY, dZ)`, or `|E|` when the move has no XYZ motion. This is move time only. It is not the V3 footer estimate of 28m 29s.

| File | Travel mm | Kinematic time |
|---|---:|---:|
| V3 | 7026.783 | 910.072 s (15.168 min) |
| c5c38f86 | 51263.277 | 1251.212 s (20.854 min) |
| Travel-only | 12940.709 | 1059.599 s (17.660 min) |
| Final candidate | 12474.979 | 1044.902 s (17.415 min) |

## Extrusion identity of the travel-only file

Order-independent multiset of undirected segment, width, E, and feature. The travel-only file matches the c5c38f86 candidate: 31061 extrusions, equal multisets. Deposited geometry was not changed by the router.

## Density method

For each G1 with `E > 0.01` under a `;TYPE:` and a `;WIDTH:`:

- length = `hypot(dX, dY)`
- filament = the E word (M83, relative)
- volume = length × bead area, `h*(w−h) + π h²/4`, `h = 0.46` mm

Sparse infill is `;TYPE:Sparse infill`. Chain count is the number of runs of those extrusions. The infill region is the clipped gyroid rectangle the planner fills, summed as `area × 0.46` over the 119 sparse layers: 8990.757 mm³. The inner-wall loop rectangle on those layers is 12207.340 mm³. Volumetric density is deposited sparse volume divided by that region volume. Walls are not in the numerator.

| Quantity | V3 | Travel-only (period 4.2) | Final (period 4.41) |
|---|---:|---:|---:|
| Sparse segments | 14181 | 29454 | 26759 |
| Sparse length mm | 5648.526 | 12854.790 | 12112.201 |
| Sparse filament mm | 972.199 | 2208.722 | 2081.158 |
| Sparse volume mm³ | 2338.412 | 5312.596 | 5005.769 |
| Density in gyroid rectangle | 0.2601 | 0.5909 | 0.5568 |
| Density in inner-loop rectangle | 0.1916 | 0.4352 | 0.4101 |
| Emitted sparse runs | 786 | 2404 | 2253 |
| Whole-file filament mm | 5081.763 | 6318.229 | 6190.665 |

Outer wall, inner wall, and gap infill totals match between the travel-only file and the final file (outer 12253.100 mm / 2167.579 mm filament / 5039.252 mm³, inner 9549.714 / 1646.051 / 3959.218, gap 1927.888 / 295.877 / 711.667). They match V3 to a few thousandths of a millimetre (V3 outer length 12253.092 mm, gap 1928.387 mm). Layer height, speeds, temperatures, seam, and the bare-Z advances were not used as density knobs.

The fixed 4.2 mm period does not deposit V3's infill. Travel-only sparse volume is 2.272× V3. The independent chain-count clue (2390 versus 786) agrees in direction with this counter (2404 versus 786); the counters are not the same one.

## Why the period changed, and where it stopped

`PERIOD_SCALE` lengthens the 4.2 mm repeat. `LEVEL` was left at 0. Adjacent overlap is every other emitted sparse segment against the next sparse layer, the sample set that is exactly 14406/14495 on the c5c38f86 file. The median floor is 0.717238 mm. The positive-count floor is `ceil(n × 14406/14495 − 1e-9)`.

| Scale | Repeat mm | Sparse volume mm³ | Median mm | Positive / samples | Holds both floors |
|---:|---:|---:|---:|---:|---|
| 1.00 | 4.20 | 5312.596 | 0.717546 | 14410/14495 | yes |
| 1.05 | 4.41 | 5005.769 | 0.720257 | 13173/13250 | yes, shipped |
| 1.06 | 4.452 | 4942.11 | 0.722947 | 12879/12959 | no, short by one positive sample |
| 1.07 | 4.494 | 4890.4 | 0.711952 | 12699/12758 | no |
| 1.10 | 4.62 | 4752.6 | 0.712489 | 11965/12055 | no |
| 1.30 | 5.46 | 3903.9 | 0.703000 | 9089/9140 | no |
| 2.00 | 8.40 | 2392.0 | 0.699606 | 4818/4906 | no |

Rows above 1.05 were scored with chains left in generation order, so the every-other sample can move by a few counts relative to the routed file. The shipped 1.05 row is the routed file. Volume at scale 2.0 is near V3 (2392 versus 2338) and the median is below 0.717238. Scale 1.05 is the largest 0.01 step that moves volume, filament, and density toward V3 while both floors still hold. It does not make the infill equivalent to V3. Further movement misses the median or the exact positive count. Walls, seam, speeds, and layer advances were not changed to chase the rest.

## Files

| File | SHA-256 |
|---|---|
| `phase1/ramp_candidate_travel_only.gcode` | `fb3ca1b4c8813ffd8fe121c155d7d5ca8cb2e7467adf1d0bca04b6e0bda455f9` |
| `phase1/ramp_candidate.gcode` | `7ee9d841212659aead4502b87f9504c1ad3701759be0d3b75b2b4207cc286b9c` |

The travel-only header still contains the older comment "nominal 26% periodic bulk density". That comment is not a measurement. The table above is the measurement. The final file does not say 26% and does not call the substitute the original gyroid.

## Cold runs

Travel-only, from the repository root, while `PERIOD_SCALE` was still 1:

```
python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode /tmp/phase1_cold_a.gcode --report /tmp/phase1_clearance_report.json --clearance-md /tmp/PHASE1_CLEARANCE.md --layer-compare-md /tmp/LAYER_TRANSITIONS_VS_V3.md
python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode /tmp/phase1_cold_b.gcode
```

Both exited 0. Both SHA-256 values were `fb3ca1b4c8813ffd8fe121c155d7d5ca8cb2e7467adf1d0bca04b6e0bda455f9`. `cmp` was byte-identical.

Final candidate, after `PERIOD_SCALE` was set to 1.05:

```
python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode /tmp/final_a.gcode --report /tmp/final_report.json --clearance-md /tmp/PHASE1_CLEARANCE.md --layer-compare-md /tmp/LAYER_TRANSITIONS_VS_V3.md
python3 experiments/native_slicer_handoff/engine/cli.py slice --stl experiments/native_slicer_handoff/phase1/ramp_solid.stl --gcode /tmp/final_b.gcode
```

Both exited 0. Both SHA-256 values were `7ee9d841212659aead4502b87f9504c1ad3701759be0d3b75b2b4207cc286b9c`. `cmp` was byte-identical.
