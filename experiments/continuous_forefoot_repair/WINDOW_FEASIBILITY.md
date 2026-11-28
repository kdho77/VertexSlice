# Supplemental feasibility — geometry-derived windows

**Recommendation: retain the existing implementation.**

Replacing the hardcoded layer window with a window taken from the toolpath does improve detection on synthetic feet whose unfilled thick section ends where sparse infill begins. That includes hollows outside layers 156–165 and feet in the layer-count ranges the band never touches. The same rule is not safe on its own. If sparse infill never starts, the window keeps going and fills the rest of the foot, heel included. No single fraction of length covers every case in the set. This is not a production change.

Phase 0 still stands for the OrthoCAD reference: on that file the band already marks the authorized hollow. This note does not reopen it, and it does not authorize an implementation.

## What was held fixed

The column predicate is the production one. A column is hollow when the outer skins are at least 3 mm apart edge to edge, the air between the inner faces is over 1 mm, and no non-skin bead overlaps that air by more than 0.02 mm. Samples stay on the 0.25 mm grid. The bead stays at 0.18 mm of filament per mm, feed 1560, width 1.040 mm, flow 11.26 mm³/s. Repair paths, where checked, come from `_band_paths` unchanged, gyroid box and connector included.

The only thing that changes is which layers that predicate is allowed to repair.

The production guards, from `forefoot_last_layer` and `_band_sparse_infill`:

| Layer count | `forefoot_last_layer` | Band |
| --- | --- | --- |
| 300 or more | 165 | runs, and only on layers 156–165 |
| 40 to 220 | 31 | does not run (`31 < 165`) |
| under 40, or 221 to 299 | none | does not run |

## How the synthetics are built

These are analytic belt-frame sections, one pair of horizontal outer walls per layer, not a slicer run. Belt spacing is 0.650538 mm. Layer `k` sits at `(k+1)` times that spacing. Skin width is 1.10 mm. Where the model is thin, the centerlines are 1.20 mm apart (outer thickness 2.30 mm, not hollow). Where it is thick, they are 2.40, 5.00, or 8.00 mm apart. Sparse infill is one bead across the air, enough that every column on that layer is covered. A heel pocket, when present, is the last 8% of length, thick, and unfilled, with infill between it and the forefoot gap. Curvature is a lateral bow of the whole section, up to 18 mm. It does not move material along the belt, and in this set it does not move the layer span.

Column-millimetres below are the 0.25 mm columns times 0.25, summed across the width. A 95 mm section over 16 layers is 1,520 of those millimetres. Recall is the comparison. The raw sums are not a length along the foot.

The designed forefoot hollow is the unfilled thick span after the transition. It is not defined as 40% of length. Sixteen models are in `measure_windows.py`. The full scores are in `evidence/windows.json`.

## Windows

- **Production.** Layers 156–165, and only if the band is allowed to run.
- **Scaled index.** The same ten-layer band, multiplied by `layer_count / 439`, with the layer-count gate removed.
- **Length fraction.** Every layer whose belt position is at or under `f` times the length, for `f` from 0.20 to 0.70. The predicate still decides the columns.
- **First unfilled run.** From the toe, the contiguous layers the predicate marks hollow, stopping at the first thick layer that sparse infill covers, or at a return to a thin section. A later heel pocket is not included.

## Results

Across the 16 models that have an infill boundary (everything except the open shell):

| Window | Recall of the designed hollow | Heel pocket marked | Gyroid marked hollow |
| --- | ---: | ---: | ---: |
| Production | 0.255 | 0 | 0 |
| Scaled index | 0.251 | 0 | 0 |
| Fraction 0.40 | 0.748 | 0 | 0 |
| Fraction 0.70 | 0.909 | 0 | 0 |
| First unfilled run | 1.000 | 0 | 0 |

The heel pocket on `heel_void` is 3,420 column-mm. None of these windows mark it. Gyroid columns marked hollow are zero on every window: a bead across the air keeps the column covered, including when the production window sits on gyroid (the early-hollow model, where layers 156–165 are already infilled and the predicate marks none of them).

Per model, production against the first unfilled run:

| Model | Layers | Bucket | Band runs | Hollow layers | Production recall | First-run recall |
| --- | ---: | --- | --- | --- | ---: | ---: |
| reference_station | 438 | ≥300 | yes | 157–172 | 0.56 | 1 |
| hollow_early | 438 | ≥300 | yes | 65–86 | 0 | 1 |
| hollow_late | 438 | ≥300 | yes | 240–261 | 0 | 1 |
| hollow_past_60 | 438 | ≥300 | yes | 315–340 | 0 | 1 |
| long_foot | 646 | ≥300 | yes | 142–173 | 0.31 | 1 |
| narrow, wide, curved, both thicknesses | 438 | ≥300 | yes | 157–172 | 0.56 | 1 |
| short_under_40 | 34 | under 40 | no | 10–17 | 0 | 1 |
| insole_bucket | 138 | 40–220 | no | 34–50 | 0 | 1 |
| curved_early_bucket | 138 | 40–220 | no | 27–40 | 0 | 1 |
| gap_221_299 | 261 | 221–299 | no | 78–98 | 0 | 1 |
| gap_marginal | 261 | 221–299 | no | 104–129 | 0 | 1 |
| heel_void | 438 | ≥300 | yes | 157–172 | 0.56 | 1 |

On `reference_station` the designed gap is 16 layers long and the band is 10, so production keeps layers 157–165 and misses 166–172. That is the window being shorter than the gap, not a claim about the real OrthoCAD file. Phase 0 measured that file: the hollow past layer 165 and still inside the 40% station was 2.5 mm.

Width, thickness, and the 18 mm lateral bow do not move the layer span. Marginal centerlines (2.40 mm apart) give 1.30 mm of air. The 1.040 mm bead sits in that air with no press into the skin. Deep centerlines (8 mm) give 6.9 mm of air. Same layers either way.

Scaled indices follow the reference fraction of the layer count. On the long foot the scaled band moves off the hollow and recall is 0. On the short foot it catches a quarter of the gap. It is not a substitute for knowing where the section is empty.

A length fraction is not a constant that falls out of this set. Fraction 0.40 misses `hollow_late`, `gap_marginal`, and `hollow_past_60`. Fraction 0.70 still misses `hollow_past_60` (layers 315–340, 2,470 column-mm). A fraction large enough for that gap would take in more of the body on a shorter transition. The 40% figure from Phase 0 is a description of one mesh. It is not the cutoff that fits these models.

## Where the dynamic window fails

`open_shell` is the same forefoot gap as `reference_station`, and then the thick section stays empty to the heel. There is no infill to stop on.

| | Designed forefoot gap | Empty body after it |
| --- | ---: | ---: |
| First unfilled run | 1,520 caught, 0 missed | 25,175 also marked |

That 25,175 is the rest of the foot. The predicate is right that the columns are empty and thick. The window is wrong to treat them as the forefoot repair. Nothing in the column test, by itself, tells a forefoot gap from a heel that was never given infill. Stopping at “infill has started” only works when infill does start.

## Repair, with the generator left as it is

On every bounded model the first-run columns have air greater than the bead and flow 11.26 mm³/s, under 17.1. Press into the skin is 0 at the air values above.

`_band_paths` was called on the middle hollow layer of five models. The hardcoded gyroid box does not always cross every column. The connector that the same function already appends does.

| Model | Columns on the sampled layer | Hit by the gyroid box | Hit with the connector |
| --- | ---: | ---: | ---: |
| reference_station | 380 | 370 | 380 |
| hollow_early | 380 | 380 | 380 |
| wide | 520 | 520 | 520 |
| curved | 380 | 380 | 380 |
| short_under_40 | 280 | 269 | 280 |

So the retained repair can cover the columns the dynamic window would hand it, on these sections. That is not a new travel proof. Travel routing was not changed and was not re-run.

## Gates

These are the frozen results already recorded for the OrthoCAD candidate of `97f117af` (Actions run 45938047218). They are not caused by this study, and this study does not move them. No reference G-code, STL, profile, or grader was edited. The synthetics are not gate inputs.

| Gate | OrthoCAD candidate |
| --- | --- |
| G1 seam bottom | pass |
| G3 seam joint | fail |
| G4 outer match to PRE-29 | fail |
| G5 crossings | pass |
| G6 ApexLight unchanged | pass |
| G7 print budget | fail: 91.29 min and 28,686.5 mm of filament, against PRE-29 86.46 min and 27,008.2 mm plus 2% |

There is no incremental regression to add. Nothing in this note changes a toolpath.

## Recommendation

Retain the existing band for production.

The first unfilled run is a real improvement on the class it fits: hollows that end where the file’s own sparse infill begins, including short files, the 40–220 layer bucket, the 221–299 gap, and long files whose gap is not layers 156–165. It does not mark the gyroid, and it does not mark a heel pocket that sits past the infill. It is not a general replacement. Without an infill boundary it repairs the heel, and no fixed fraction of length in this set covers every gap without being tuned to the furthest one. Choosing that stop rule is a manufacturing decision this measurement does not make.

Phase 0 remains the result for the OrthoCAD reference. Implementation is not authorized.
