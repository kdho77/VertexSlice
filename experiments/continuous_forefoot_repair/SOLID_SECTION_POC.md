# Size-independent solid-section bonding

Experimental only. Nothing here is integrated. The slicer, `efix`, the locked profiles, the production forefoot bond, the other material chains, the frozen graders, and the thick-section wall and infill generation were not modified. No G-code was sent to a printer.

The question was whether a section under 3 mm thick can be bonded from its physical thickness alone, at any length, layer, and travel angle, without crossing a wall. Two strategies were emitted on the same seamed input and compared with the production bond run on a separate copy. They were not stacked onto the production bond.

Neither strategy meets every manufacturing constraint. The one that bonds is stopped by the print-budget cap. The details are below.

## 1. Perpendicular spacing is not the transformed-normal length

The belt map is `A = diag(1, √2)`. A unit virtual tangent `(cos β, sin β)` has unit normal `(-sin β, cos β)`.

The image of the tangent is `(cos β, √2 sin β)`, with length `L = sqrt(cos²β + 2 sin²β)`. The unit machine tangent is `(tx, ty) = (cos β / L, √2 sin β / L)`.

The image of the unit normal has length

```
|A n| = sqrt( (2 tx² + 0.5 ty²) / (tx² + 0.5 ty²) )
```

That vector is not perpendicular to the transformed wall except on the axes. The perpendicular spacing factor is its component along the unit machine normal `(-ty, tx)`:

```
S(tx, ty) = sqrt(2 tx² + ty²)
distance_machine = virtual_offset × S
```

`solid_section_poc.py` builds two virtual lines 0.9013 mm apart, applies `A`, and measures the infinite-line point-to-line distance at every 5° of virtual travel. `distance / virtual_offset` matches `S` with a maximum error of `2.2×10⁻¹⁶` mm. The maximum `|A n| − S` on that same inset is 0.063 mm, at virtual 45° (machine 54.74°).

| Virtual travel | Machine travel | S | \|A n\| |
|---:|---:|---:|---:|
| 0° | 0.00° | 1.4142 | 1.4142 |
| 30° | 39.23° | 1.2649 | 1.3229 |
| 45° | 54.74° | 1.1547 | 1.2247 |
| 60° | 67.79° | 1.0690 | 1.1180 |
| 90° | 90.00° | 1.0000 | 1.0000 |

`MACHINE_FRAME_GEOMETRY.md` used `|A n|` as the wall spacing. That document now states `S`. Its overlap tables were point-to-line distances and are unchanged. Its virtual-spacing column divided by `|A n|` and is short at intermediate angles.

Adjacent skins on the reference after `efix` (air between −0.2 and 0.8 mm, so the pair is a real wall gap and not a wall 4 mm away) recover a virtual inset of `distance / S`. Dividing by `|A n|` understates it.

| Machine angle | Pairs | Air (mm) | Distance / S | Distance / \|A n\| |
|---:|---:|---:|---:|---:|
| 0° | 2255 | 0.410 | 1.128 | 1.128 |
| 30° | 932 | 0.205 | 0.876 | 0.847 |
| 45° | 1278 | 0.152 | 0.882 | 0.840 |
| 60° | 1369 | 0.072 | 0.974 | 0.922 |
| 90° | 11 | −0.004 | 1.035 | 1.033 |

The unfiltered bins in `results.json` include every parallel pair out to 4.2 mm. Those medians are not the wall inset. The bonding below uses the measured point-to-line air. It does not size a bead from `S` or from `|A n|`.

## 2. What was compared

Input for every case is `seam(after_efix)`, with the same arguments the production match uses (`retract_min_mm=2.0`, `skip_infill_travel=True`, `g2b_anchor=True`). `efix` is not run again. `forefoot_cura_bond` is not applied to the strategy files.

A pair is eligible when both skins are outer or overhang, the centerline distance is between 0.35 and 4.2 mm, the travels are anti-parallel (absolute dot at least 0.85), and the outer thickness `distance + (w1 + w2) / 2` is under 3.0 mm. The required overlap is the existing thin-section value, 0.23 mm. A pair already at or above 0.23 mm is left alone. There is no layer number and no anatomical percentage.

The 0.15 mm figure from the machine-frame proof is the floor reported below. It was not substituted for 0.23 mm.

Flow uses the production cap, 16.80 mm³/s. A move whose feed would fall below F600 (10 mm/s) is not emitted. Filament area is `π (1.75/2)²`.

### Strategy A — inward widening

Added width closes the air plus 0.23 mm. The centerline moves inward by half the added width, so the exterior rim stays. A vertex moves only when it is not a travel landing or a seam lift, lower, or travel point, and every skin that meets there is being widened. A corner shared with the end cap stays put. On a closed rectangle every vertex is such a corner, so the planned widening is dropped and no line changes.

### Strategy B — one interior bead

Used where the skins do not already overlap by 0.23 mm. Width is `air + 2 × 0.23` mm. If that is under 0.50 mm and 0.50 mm still lies inside both outer faces, the bead is 0.50 mm. It is centered in the gap, parallel to the host skin. A full-length offset runs into the end-cap walls, so each end is shortened in 0.2 mm steps until the approach, the bead, the return along the bead, and the departure all pass the frozen crossing test. The nozzle leaves the end of the existing skin chain, extrudes the bead, and comes back to that same point. The block is marked `;SOLID_POC`.

### Production bond, isolated

`forefoot_cura_bond` on a copy of the same seamed text. It still has its layer windows (layers 1–165 when the file has at least 300 layers, layers 1–31 when the file has 40–220 layers, otherwise it does nothing), its X-column test (`|dx|/L ≥ 0.25`), and its 2–6 mm rewrites. That last part is why its sparse-infill lines are not identical to the input. The experimental files do not do it.

## 3. Travel validation

Frozen `validation/seam_fuse_gates/g5_crossings.py` was run on every emitted file. Enabling a slicer setting was not the test. A travel counts as a crossing when it intersects an outer or overhang edge and neither endpoint is within 0.3 mm of that edge.

| File | Perimeter | Surface | Seam block | Result |
|---|---:|---:|---:|---|
| Shipped `final.gcode` | 0 | 0 | 0 | PASS |
| Reference strategy A | 19 | 0 | 18 | FAIL |
| Reference strategy B | 0 | 0 | 0 | PASS |
| Reference A then B | 19 | 0 | 18 | FAIL |
| Reference production bond | 0 | 0 | 0 | PASS |
| Every coupon, strategy B | 0 | 0 | 0 | PASS |

The 19 crossings on A are travels that already existed. Widening moved an outer wall into them. One sample is an inner-wall seam-block travel on layer 365 at Z 239.398, from (123.028, 1.766) to (151.442, 1.451), 28.4 mm. The seam commands themselves were not rewritten (0 of 4,606 moved, layer and Z lists unchanged). Moving the travel so it no longer crosses would move the seam, which this proof does not do. A is rejected on the crossing rule.

Strategy B pre-rejects a bead whose four legs fail that same test. After the end inset, the reject count is 0 on every case. The longest inset used on the reference is 1.0 mm. Host length 13,441.2 mm, bead length 13,369.2 mm.

## 4. Results

Skin-to-skin overlap does not move when the bead is added between the skins. The bond for strategy B is the overlap of the bead against each skin, and the weaker side is the one reported. Straight coupons sit at 0.229 mm, which is 0.23 mm after E is rounded to five decimals. `thin_90` is higher because the 0.50 mm minimum bead is wider than the calculated width there; the skins already overlapped by about 0.045 mm, so the bead is not filling a gap that was already bonded to 0.23 mm.

| Case | B beads | After layer 165 | Weaker-side min / p10 / p50 (mm) | Below 0.15 | Below 0.229 | Bead flow max | Bead min speed | G5 | Sparse infill unchanged | Seam commands moved |
|---|---:|---:|---|---:|---:|---:|---:|---|---|---:|
| Reference OrthoCAD | 3397 | 2431 | 0.189 / 0.211 / 0.230 | 0 | 868 | 15.28 | 10.0 | PASS | yes | 0 |
| 80 mm thin | 246 | 0 | 0.229 / 0.229 / 0.230 | 0 | 0 | 6.48 | 18.0 | PASS | yes | 0 |
| 240 mm thin | 738 | 410 | 0.229 / 0.229 / 0.230 | 0 | 0 | 6.48 | 18.0 | PASS | yes | 0 |
| Wedge | 28 | 4 | 0.229 / 0.229 / 0.230 | 0 | 0 | 6.85 | 18.0 | PASS | yes | 0 |
| Arch | 20 | 6 | 0.229 / 0.229 / 0.230 | 0 | 0 | 6.87 | 18.0 | PASS | yes | 0 |
| Thin 0° | 54 | 0 | 0.229 / 0.229 / 0.229 | 0 | 0 | 6.48 | 18.0 | PASS | yes | 0 |
| Thin 30° | 69 | 0 | 0.229 / 0.230 / 0.230 | 0 | 0 | 5.99 | 10.0 | PASS | yes | 0 |
| Thin 45° | 55 | 0 | 0.229 / 0.229 / 0.229 | 0 | 0 | 4.64 | 10.0 | PASS | yes | 0 |
| Thin 60° | 66 | 0 | 0.229 / 0.230 / 0.230 | 0 | 0 | 3.59 | 10.0 | PASS | yes | 0 |
| Thin 90° | 83 | 0 | 0.229 / 0.272 / 0.272 | 0 | 0 | 4.13 | 10.0 | PASS | yes | 0 |
| Thick 0° | 8 | 0 | 0.229 / 0.229 / 0.230 | 0 | 0 | 6.61 | 18.0 | PASS | yes | 0 |
| Thick 30° | 11 | 0 | 0.230 / 0.230 / 0.230 | 0 | 0 | 5.54 | 10.0 | PASS | yes | 0 |
| Thick 45° | 0 | 0 | — | 0 | 0 | — | — | PASS | yes | 0 |
| Thick 60° | 0 | 0 | — | 0 | 0 | — | — | PASS | yes | 0 |
| Thick 90° | 8 | 0 | 0.229 / 0.229 / 0.230 | 0 | 0 | 3.62 | 10.0 | PASS | yes | 0 |

The 80 mm and 240 mm coupons have the same 0.410 mm air. Length does not change the bead. The 240 mm file has 410 beads past layer 165. The production bond stops at layer 165 on that file and at layer 31 on the 80 mm file.

The wedge and the arch are outside both production layer windows, so the production bond widens nothing. Strategy B places 28 and 20 beads. Four of the wedge beads and six of the arch beads are past layer 165.

Strategy A rewrites 0 segments on every rectangular coupon, including both lengths and all five angles. The vertices are corners or seam landings. The air gap is unchanged. On the reference it rewrites 5,438 segments, adds 487.4 mm of filament, and holds the new flow at 16.80 mm³/s. Skin-to-skin overlap goes from a median of −0.272 mm to +0.173 mm. 2,073 of 6,828 thin pairs reach 0.23 mm. The exterior rim, measured on the side facing away from the partner, grows by at most 0.003 mm (median −0.005 mm, nothing beyond 0.05 mm). The crossing failure above is what rejects it.

The tall "thick" coupons are a taller print of a thin planform, not an 8 mm wall. On the 0° coupon the long-wall centerlines are 3.65 mm apart, so the outer thickness is about 4.7 mm and those walls are not eligible. The 8, 11, and 8 beads on thick 0°, 30°, and 90° are local spans that measured under 3 mm. Thick 45° and 60° have no such span and no bead. Sparse-infill lines are byte-identical to the seamed input on every strategy file, including those.

`validation/test_models/insole_sample.stl` is in the tree and was not given a new slice. The 80 mm coupon, the 240 mm coupon, and the OrthoCAD reference are the sizes that were sliced.

### Print budget

Frozen G7, not re-run and not waived: the shipped final is 91.29 min and 28,686.5 mm, against PRE-29 86.46 min and 27,008.2 mm plus 2% (88.19 min and 27,548.4 mm). These experimental files are seamed intermediates, not finished candidates, so they were not submitted to G7. The same caps applied to the toolpath time and net E are:

| File | Minutes | Filament (mm) |
|---|---:|---:|
| PRE-29 × 1.02 cap | 88.19 | 27548.4 |
| Seamed reference, before either strategy | 88.78 | 27059.9 |
| Strategy A | 88.87 | 27547.2 |
| Strategy B | 123.50 | 28961.8 |

The seamed file is already 0.59 min over the time cap, before a bead. Strategy B adds 34.7 min and 1,902 mm. It finishes 35.3 min and 1,413 mm over the cap. Strategy A adds 0.09 min and 487.4 mm and lands 1.2 mm under the filament cap, still over the time cap, and it fails G5.

The file-level flow maximum of 125.3 mm³/s and the segments already over 16.80 mm³/s are on the seamed input. The new A segments are capped at 16.80. The new B beads peak at 15.28 and do not go below 10 mm/s. No strategy file has a feed below 10 mm/s.

### Production bond on the same input

| Case | Production last layer | Segments it widened | Seam commands moved | B beads past that window |
|---|---:|---:|---:|---:|
| Reference | 165 | 3349 | 293 | 2431 |
| 80 mm | 31 | 203 | 29 | the layers after 31 |
| 240 mm | 165 | 1141 | 163 | 410 |
| Wedge, arch, thin 0° | none (out of scope) | 0 | 0 | all of them |
| Thin 30°–90° | 31 | 112, 138, 5, 6 | 76, 83, 59, 7 | the rest of the layers |

The experimental files move 0 seam commands. The production bond's 293 changed commands on the reference include a recorded maximum of 42.4 mm between the zipped command lists. Strategy B does not depend on that figure. It leaves the seam list identical.

A then B, as its own file, inherits A's 19 crossings. Its remainder beads miss 0.15 mm on 148 of 2,213 beads (weaker-side minimum −0.023 mm). Applying both is worse than either one. The production bond was not applied to either strategy file.

## 5. Absolute failures and incremental regressions

Absolute, already failed on the shipped candidate, not re-graded and not waived:

- G3 seam joint, FAIL.
- G4 outer match to PRE-29, FAIL.
- G7 print budget, FAIL (91.29 min, 28,686.5 mm).
- G5 on the shipped final, PASS, 0/0/0.

Incremental, on these files only:

- Strategy A adds 19 perimeter crossings and 18 seam-block crossings. That is a G5 failure of the experimental file. Seam commands, layer changes, and sparse infill do not move. Exterior rim growth is at most 0.003 mm. The bond is incomplete: closed loops are untouched, and the reference median overlap is 0.173 mm.
- Strategy B adds 0 crossings, 0 seam motion, 0 sparse-infill edits, and 0 exterior motion. It adds 1,902 mm and 34.7 min. 868 reference beads leave the weaker side under 0.229 mm, down to 0.189 mm, all still at or above 0.15 mm. Every straight coupon holds 0.229 mm.
- The production bond, on its own copy, keeps G5 at 0 and rewrites seam commands and sparse infill. That behavior is the existing correction, not a change made here.

## 6. Recommendation

Do not integrate either strategy.

Strategy B is the one that bonds a section from its physical thickness, at both coupon lengths, on the wedge and the arch, past the production layer windows, and at 0°, 30°, 45°, 60°, and 90°, without a new wall crossing, without moving a seam, and without moving the exterior or the sparse infill. Its limiting constraint is the print budget. Holding 0.23 mm of overlap on both skins takes 1,902 mm of filament and 34.7 minutes on the reference, and the seamed file has about 488 mm left under PRE-29 × 1.02 and is already over the time cap. The curved remainder (868 beads, weaker side down to 0.189 mm) would take still more.

Strategy A fits that filament allowance and keeps the exterior rim. It cannot widen a closed loop without moving a corner or a seam landing, so the coupons stay open, and where it does widen the reference it puts existing travels across the moved wall. Avoid Crossing Walls rejects it.

## 7. Reproduce

```
python3 experiments/continuous_forefoot_repair/solid_section_poc.py
python3 validation/seam_fuse_gates/g5_crossings.py \
  experiments/continuous_forefoot_repair/evidence/solid_section/gcode/reference_strategy_b.gcode
```

Outputs:

- `experiments/continuous_forefoot_repair/evidence/solid_section/results.json`
- `experiments/continuous_forefoot_repair/evidence/solid_section/gcode/<case>_<strategy>.gcode`

Strategies are `strategy_a`, `strategy_b`, `strategy_a_then_b`, and `production_bond`. Inputs are `/tmp/native-exp/livebase/after_efix.gcode`, the coupon baselines under `/tmp/arch/coupon_*_baseline/`, and the oriented rectangles under `/tmp/machine-frame/`. The shipped final used for the G5 control is `/tmp/native-exp/livebase/final.gcode`.
