# Interior travel correction t2962

Experimental. Not approved for production or print. Not a print authorization.

Kendon authorized correction of the two affected gap beads. That does not say the printed beads were wrong. Their endpoints conflict with travel staying inside the layer. The router is the one at 86fc09d. It was not changed.

## 1. Output

`phase1/ApexCore_Single_Insole_InteriorTravel_t2962.gcode`

sha256 `be4b294105f9b2ddaf19437d760bfb7e86b1a82db425b070bffcd1ec85b25b11`

The header names both corrections and says the file is experimental, not approved for production or print, and not a print authorization.

## 2. Endpoints used

Acceptance is `polygon.covers` on the point and on the whole bead, after rounding to 0.001 mm. No buffer was added.

The proposed layer-1 points are each covered. The straight chord between them is not: it leaves the section by 0.000121 mm over 0.083 mm near 76% of the chord. Proposed `(144.456, 18.243)` is 0.000015 mm outside the layer-347 section.

| Proposed | Used | Extra inward |
|---|---|---|
| (124.994, 1.943) | (124.994, 1.943) | 0 |
| (125.175, 1.859) | (125.175, 1.860) | 0.001 mm in +Y |
| (144.456, 18.243) | (144.456, 18.244) | 0.001 mm in +Y |

The 0.001 mm step is the next 0.001 mm grid point along the same inward ray. The ray distance that first rounds to that point is 0.0006 mm. No vertex was added to either bead.

## 3. The two beads

Feed is unchanged. E is `original_E * new_length / original_length`, five decimal places, same style as the printed line. Both lines are under M83.

| | Original | Actual | Length mm | E | F |
|---|---|---|---|---:|---:|
| Layer 1 start | (124.726, 1.615) | (124.994, 1.943) | 0.321908 → 0.199123 | 0.01322 → 0.00818 | 600 |
| Layer 1 end | (125.046, 1.580) | (125.175, 1.860) | | | |
| Layer 347 start | (144.142, 18.168) | (144.142, 18.168) | 0.324863 → 0.323067 | 0.01778 → 0.01768 | 3600 |
| Layer 347 end | (144.462, 18.224) | (144.456, 18.244) | | | |

Both corrected beads are covered. No other E word changed, so later relative extrusion did not need a carry.

## 4. Extrusion identity versus 59885df7

Printed and candidate each have 216,307 `G1` lines with positive E and an X or Y word. Two differ:

- `G1 X125.046 Y1.580 E0.01322 F600` → `G1 X125.175 Y1.860 E0.00818 F600`
- `G1 X144.462 Y18.224 E0.01778 F3600` → `G1 X144.456 Y18.244 E0.01768 F3600`

Every other line that carries an E word is byte-identical (217,351 E lines, 2 differences, the same two). Lines 50 onward of the first gap, and every earlier layer-347 gap bead, are unchanged.

## 5. Retract, Z hop, belt advance, layer Z

No retract was added and no Z hop was added. 346 `G1 E-0.5 F1800` and 346 `G1 E0.50 F1800` match the printed file. 347 bare `G1 Z… F600` lines match, and the 347 `;Z:` values match. 343 `;underside seam adjustment` lines match. Each locked block is retract, bare Z, the seam line when the printed file has one (343 layers), then `G1 E0.50 F1800`. V3 sha256 `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa` is unchanged. It is the ramp layer-transition reference, not this insole.

## 6. Router

4,854 chains. 2,568 replaced. 2,286 kept straight. Unresolved is empty, so the file was written. The three travels that were outside at t2960 are now inside:

- Layer 1, (130.601, 0.094) → (128.706, 1.750) → (124.994, 1.943). Replaced. Clearance of the section boundary rises from 0.055 mm at the seam to 1.016 mm, then the bead ends on the boundary.
- Layer 1, (125.175, 1.860) → (127.693, 1.408). Kept straight. Mid-chord clearance 0.261 mm.
- Layer 347, (144.456, 18.244) → (138.947, 17.577). Kept straight. Mid-chord clearance 0.301 mm.

None of the three runs along the exterior wall. The old targets (124.726, 1.615), (125.046, 1.580), and (144.462, 18.224) are not in the file.

9,538 non-extruding XY segments were checked with `polygon.covers`. The only segments outside the section are 28 preserved underside-seam moves, Z 208.172 through 225.737, at most 0.538 mm outside. They are byte-identical to the printed file. The router does not move the belt seam.

## 7. Distance, time, contact

Builder run of `engine/metrics.py`. Not the independent grade. Not print authorization.

| | Nozzle contact | Longest contact | Travel | Move time |
|---|---:|---:|---:|---:|
| Printed `59885df7` | 5,164 | 24.133 mm | 100,102.882 mm | 4,200.454 s |
| Candidate `be4b2941…` | 5,437 | 26.363 mm | 93,824.606 mm | 4,169.050 s |

Travel is 6,278.276 mm shorter. Move time is 31.405 s shorter. Contact is higher because the replacement paths run through deposited infill; the printed paths crossed outside. `metrics.py` has no separate wall-clearance figure. The containment check above is the clearance gate. The kinematic filament sum drops 0.01332 mm because bead 1's new E, 0.00818, is under that function's 0.01 mm cutoff and bead 2 drops 0.00010 mm. The line comparison in section 4 is the extrusion proof.

## 8. Rule compliance

Did not change the outer surface, seams, layer-change placement, or surface quality except the two authorized beads. Did not add a travel retract or a Z hop. Did not follow the exterior wall on the corrected travels. Did not leave the original crossing moves. Did not weaken `covers` or the grader. Did not edit the gate (`4c70031a506829e54e489800105b2ec8020dd18d`), V3, Orca, the server, or PR #60. Did not merge, deploy, or print.

The 28 belt-seam segments above already leave the section in the printed file. They were not given a new path.
