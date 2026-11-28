# Real-world hollow detection — one OrthoCAD fixture

**Recommendation: INSUFFICIENT EVIDENCE.**

One authorized, de-identified OrthoCAD model was available. The request was 50–100, with variation in size, side, thickness, arch, toe curve, heel cup, trimline, and layer count. That population does not exist in the places this study was allowed to read. No results were filled in for models that were not measured.

On the one model, the production band repairs the only wide forefoot cavity completely. Two narrow unfilled channels then run from that same part of the foot to the heel. They meet the existing hollow predicate. They are not sparse-infill voids, and they were not classified as confirmed forefoot defects: they are separate from the cavity, they do not end at a verified infill boundary, and treating them as forefoot would carry a repair to the heel. The conservative dynamic window is unsupported on this file. One model cannot show that the band is adequate across real orthotics, and it cannot show a recurring forefoot defect that would justify a new repair.

No production source, profile, gate, reference, or emitted G-code was changed. Nothing was merged, deployed, or printed.

## Population

Eligible means a de-identified STL that is actual OrthoCAD output, or a fixture the repo already documents as an OrthoCAD sample, with an ApexCore G-code produced by the existing chain. Patient orders were not opened.

| Location | What is there | Used |
| --- | --- | --- |
| `validation/test_models/orthocad_sample_top_insole.stl` | 74,940 triangles. The handedness gate records it as a left foot (toe +X, arch flange −Y). | Yes. The only eligible model. |
| `validation/test_models/insole_sample.stl` | 12-triangle box, 90 × 50 × 12 mm. No foot axis. | No. |
| Other STLs in this repo | Cubes, bridges, an inverted L, benchy, certification triangles. | No. |
| VertexOrders2-0, VertexScan-Next, VertexPrinterSetup | No `.stl`, `.3mf`, or `.gcode` in the tree. VertexPrinterSetup is a README. | No. |
| VertexScan-iOS | 649 files, no mesh of those types. | No. |
| VertexOrders-Web | One path under `resources/uploads/orders/`. An order upload is not a de-identified fixture. The file was not downloaded and not measured. | No. |
| Google Drive title search for orthotic / OrthoCAD samples | No files. | No. |
| `/cursor/stores` | No STL or G-code. | No. |

The orders service was not authenticated. An orders system is the wrong place to go looking for de-identified geometry.

What this one model does not cover: a right foot, a second length or width, a different arch, a different heel cup, a different trimline, a different layer count. The sliced file has 439 layers, so it is the OrthoCAD bucket the band was written for (300 or more layers, window 156–165). The unsupported ranges (under 40, 40–220, 221–299) are not in this population.

## Baseline

`origin/main` is `97f117af1c48e94cf9403e0ee113abe0391ceed0` (`Fill ApexForge and ApexBounce forefoot hollows with the #46 band method (#51)`).

The G-code is the candidate already sliced by Actions run 45938047218 at that SHA. It was not sliced again. The production slicing service was not called, and no printer job was sent.

| Item | Value |
| --- | --- |
| File | `cand_apex_core_orthocad.gcode` (local copy of the Actions artifact, not committed) |
| sha256 | `290fee6c7c10f456573bcf5cd26908a2ad49acb82836342ff1e00b9a383fd282` |
| STL sha256 | `6c67e279aa33ea15bd6ffb0c9ba8feecee907d73dfdc5eacadda24e09052df14` |
| Chain header | `apex_core`, `apex_core-g2b-v1`, infill 26%, toe first |
| Layers | 439 |
| Length | 273.34 mm along the plantar axis |
| Width | 92.69 mm |
| Height | 25.24 mm |

The diagnostic scan strips the band blocks in memory only, so the pre-repair columns can be compared with the file as emitted. The file on disk is unchanged. Stripped layers are 156–165, which is the production window.

## How a column was judged

The predicate is the production one, on every layer, at the production 0.25 mm spacing. A column is hollow when the outer skins are at least 3 mm apart edge to edge, the air between the inner faces is over 1 mm, and no non-skin bead overlaps that air by more than 0.02 mm. A column that fails the overlap test is counted as sparse infill, including a gyroid cell. Those columns are not defects.

Column-millimetres are the hollow columns times 0.25, summed across width and layers. They are not a length along the foot. A region that is 2 mm wide on each of 250 layers is 500 column-mm and still a 2 mm channel.

Connected regions join columns that share an edge or touch on the next layer, including a one-bin diagonal. A 0.25 mm gap starts a new region. The per-layer `x_mm` in the JSON is the bounding box of every hollow column on that layer, which can be wide when the columns are two separate channels. Use the component records for the regions.

The dynamic alternative takes the first thick unfilled region from the toe, which on this file is the region whose first layer is the lowest. It may end only where that region's own last-layer columns stay covered by sparse infill, for more layers than the region itself, at no less than half the region's widest layer. A later hollow column inside that same span means the ending is not verified, and the model is unsupported. The window is not grown toward the heel to absorb a later channel. No length fraction and no extra layer cutoff is used.

## What the file contains

Sparse infill is one continuous run, layers 118–425. On 266 of those layers the same layer also has hollow columns beside the infill. A layer with infill is not an empty layer, and a hollow column on that layer is not a gyroid cell.

| Region | Layers | Along the foot | Column-mm | Width, p50 / max | Air, p50 / max | Thickness max | In the emitted file |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Wide cavity | 156–165 (10) | 101.7–107.2 mm | 267.75 | 26.4 / 45.5 mm | 4.32 / 4.69 mm | 6.77 mm | Gone. 0 column-mm left. |
| Side channel, X 98–112 | 166–417 (252) | 105.8–258.3 mm | 421.25 | 1.75 / 4.25 mm | 1.89 / 5.06 mm | 7.14 mm | Still there. |
| Side channel, X 164–184 | 174–415 (242) | 115.6–260.0 mm | 329.25 | 1.25 / 3.50 mm | 2.39 / 3.80 mm | 5.88 mm | Still there. |
| Edge sliver, X 183.5–184 | 166–170 (5) | 110.9–113.2 mm | 2.25 | 0.50 / 0.50 mm | 1.29 / 1.32 mm | 3.40 mm | Still there. |
| Eight single columns | 416–422 | near 260 mm | 2.00 | 0.25 mm | just over 1 mm | just over 3 mm | Still there. |

Pre-repair hollow is 1,022.5 column-mm. The band removes 267.75. The emitted file still has 754.75. Those two sums match the regions above.

The wide cavity is one solid span per layer, growing from 5.5 mm on layer 156 to 45.5 mm on layer 165, air about 4–4.7 mm, section about 6–6.8 mm. It sits at the toe end of the thick shell. Production repairs every one of its columns. That is the region the band was built for, and on this file the band covers it.

The two channels are also one span per layer, but the span is narrow. They start at the same station as the heelward edge of the cavity (106 mm and 116 mm of 273 mm) and continue to about 260 mm, which is the heel. They never touch the cavity: the nearest columns are more than one 0.25 mm bin apart. Median air is 1.9 mm and 2.4 mm, so most of each channel is a little above the 1 mm gate, not a 5 mm void. The 5.06 mm air is the maximum on the X 98–112 channel, not the typical section.

## Production window against the dynamic window

Layers 166–196, thirty-one layers, cover the cavity's own last-layer columns with sparse infill across the full 45.5 mm. At layer 197 a single 0.25 mm hollow column comes back inside that span. Thirty-one layers is longer than the ten-layer cavity, and the covered width is the whole span, but the rule requires the takeover to stay clear. One returning column makes the ending unverified. The model is unsupported by the dynamic window. No dynamic window was emitted, so dynamic recall and dynamic false positives are not scored.

A looser reading, "any hollow column on the layer keeps the region going," also fails. Hollow columns are present on every layer from 156 through 420, so that run never meets a hollow-free infill boundary. It would have dragged the window to the heel. That reading was not used.

| | Production, layers 156–165 | Dynamic window |
| --- | --- | --- |
| Wide cavity, 267.75 column-mm | All repaired | Not scored. Model unsupported. |
| Side channels and slivers, 754.75 column-mm | Not in the window. Still in the emitted file. | Not pulled in. Extending the window onto them would be an extension toward the heel. |
| Sparse-infill columns marked hollow | 0 | Not scored. |
| False positives | 0 inside the window. The window's columns are the cavity, and they are hollow before the band. | Not scored. |

Production detection recall on the confirmed forefoot cavity is 267.75 / 267.75 = 1. The side channels are not in that denominator. Putting them in would be the automatic classification this study was told not to make.

## Ambiguous regions

These are real unfilled columns. They are not reported as confirmed forefoot misses.

- **Both side channels.** They begin where the repaired cavity ends and they do not end until the heel. There is no positively verified infill termination for either one. A forefoot label would be a choice to keep repairing toward the heel. That choice was not made.
- **The 2.25 column-mm edge sliver and the eight single columns.** They meet the predicate by a small margin (air just over 1 mm, width 0.25–0.50 mm). They are too small, and too close to the heel on the single columns, to call a forefoot defect.

## Thin-skin residuals, kept separate

Columns thinner than 3 mm, with air between 0.20 mm and 1.00 mm and no overlapping non-skin bead, sum to 1,440.25 column-mm over 325 layers. Inside the bond's layer domain, layers 1–165, that sum is 28.0 column-mm. The other 1,412.25 column-mm are past layer 165, where the forefoot bond does not run. This is a count of thin air. It is not a finding that the bond failed, and it is not part of the hollow tally. The bond was not modified.

## Manufacturing significance

There is no confirmed missed forefoot hollow on this model, so there is no missed-forefoot row to size.

The unresolved geometry is the two channels. For a future print, the dimensions to look at are:

| | X 98–112 | X 164–184 |
| --- | --- | --- |
| Where | Starts at 106 mm of 273 mm, beside the repaired cavity, and runs to 258 mm | Starts at 116 mm and runs to 260 mm |
| Cross section | Median width 1.75 mm, max 4.25 mm. Median air 1.89 mm, max 5.06 mm. Section up to 7.14 mm thick. | Median width 1.25 mm, max 3.50 mm. Median air 2.39 mm, max 3.80 mm. Section up to 5.88 mm thick. |
| Consecutive layers | 252 (layers 166–417) | 242 (layers 174–415) |
| What the geometry shows | A narrow tunnel along one side of the shell, unfilled by the gyroid, present in the emitted G-code. | The same on the other side. |

A tunnel of that size is a geometric discontinuity in the infill. This study does not show that it breaks a print, and it does not show that it is harmless. Those are physical questions. The cavity the band already fills is about 45 mm wide and 4.5 mm of air over ten layers; the channels are an order of magnitude narrower and they run much farther back.

**Rank for a later physical print, if one is authorized.** Only one model is available, so the rank is that model and nothing else. The print would be aimed at the two side channels, not at the cavity the band already fills. A print is not authorized here.

## Aggregate

| Metric | Result |
| --- | --- |
| Models evaluated | 1 |
| Models successfully handled by production | 0 |
| Models with confirmed missed forefoot hollows | 0 |
| Production detection recall | 1.0 of the confirmed forefoot cavity (267.75 / 267.75 column-mm). The 754.75 column-mm of ambiguous channels are not in this ratio. |
| Dynamic detection recall | Not scored. The only model is unsupported. |
| Dynamic detection false positives | Not scored. No dynamic window was emitted. |
| Models unsupported by dynamic detection | 1 |
| Models requiring physical validation | 1 |

"Successfully handled" is 0 because the emitted file still contains the two channels. "Confirmed missed forefoot hollows" is 0 because those channels were not classified as forefoot defects. Both can be true. The gap between them is the reason the recommendation is not RETAIN and not INVESTIGATE TARGETED IMPROVEMENT.

## Existing gate failures, unchanged

These are the gates on the same candidate, from the seam-fuse artifact of run 45938047218. This branch does not retouch them.

| Gate | Result |
| --- | --- |
| G1 seam bottom | PASS |
| G3 seam joint | FAIL. J2: 6 of 436 loops. J3: 165 of 436 loops. |
| G4 outer match to PRE-29 | FAIL. Perimeter moved far past the 0.05 mm / 20 mm allowance. |
| G5 crossings | PASS |
| G6 ApexLight unchanged | PASS |
| G7 print budget | FAIL. Time 91.29 min against PRE-29 86.46 min + 2% (+5.59%). Filament 28,686.5 mm against PRE-29 27,008.2 mm + 2%. |

G7 is already over the cap. Adding extrusion cannot clear it. No gate was edited.

## Reproduce

```bash
git rev-parse origin/main
# 97f117af1c48e94cf9403e0ee113abe0391ceed0

python3 experiments/continuous_forefoot_repair/measure_real_world.py \
  --gcode cand_apex_core_orthocad.gcode \
  --stl validation/test_models/orthocad_sample_top_insole.stl \
  --out-dir experiments/continuous_forefoot_repair/evidence/real_world
```

The script reads the production predicate from `scripts/g2b_heelmod/postprocess_g2b.py` and does not write G-code. Outputs:

- `evidence/real_world/orthocad_sample_top_insole.json` — per-model measurements and component summaries
- `evidence/real_world/orthocad_sample_top_insole_layers.json` — one row per layer
- `evidence/real_world/orthocad_sample_top_insole.svg` — hollow and infill column-mm against layer
- `evidence/real_world/orthocad_sample_top_insole_regions.svg` — connected regions, X against layer

The synthetic scores in `WINDOW_FEASIBILITY.md` are not part of this population.

## Verdict

**INSUFFICIENT EVIDENCE.**

The band does repair the wide forefoot cavity on the only OrthoCAD fixture on hand. The leftover channels are real and they are not a demonstrated, recurring forefoot defect, and there are not enough models to decide which of those facts matters in production. A change to the repair is not justified by this measurement. Implementation is not authorized.
