# Root cause of the two residual channels

The 754.75 column-mm left in the emitted ApexCore file are two continuous side tunnels. They are already in the OrcaSlicer toolpath. VertexSlice does not move their walls. The belt E correction narrows the beads and adds 219.5 column-mm to the hollow set. No later postprocess stage changes that set.

Which single slicer switch would close the tunnels was not isolated. That part is **UNKNOWN**. No repair was implemented, and no setting was changed to test one.

This is geometry of the toolpath. It is not a measurement of print strength.

## Files

All three Orca files are from Actions run 45938047218. They were not sliced again. There is no Orca binary and no Docker on this machine. The pre-efix geometry below is the emitted file with the belt E correction inverted in memory. Layers 166 and later are past every stage that rewrites extrusion coordinates, so that inversion is the Orca path for those layers.

| File | What it is |
| --- | --- |
| Candidate | `cand_apex_core_orthocad.gcode`, sha256 `290fee6c7c10f456573bcf5cd26908a2ad49acb82836342ff1e00b9a383fd282`. 439 layers. This branch's postprocess on the live image. |
| PRE-29 | Same run, scripts from `3dfc95abb82d` (parent of #29), same slicer binary. 439 layers. |
| Live | Published server image, 438 layers. Classic walls, gap fill on. Not a one-setting control. |
| Cura | `validation/reference_gcode/apex_cura_insole_ref.gcode`. A different part. See below. |

The candidate's own config block records the locked slice: `wall_generator = arachne`, `wall_loops = 2`, `min_bead_width = 50%`, `gap_fill_target = nowhere`, `filter_out_gap_fill = 9999`, `infill_wall_overlap = 15%`, `sparse_infill_density = 26%`, line width 1.00 mm. PRE-29's block has the same wall generator, the same gap-fill target, and the same filter. Live's block does not: classic walls, `gap_fill_target = everywhere`, `filter_out_gap_fill = 8`, `min_bead_width = 25%`.

`forefoot_last_layer` for 439 layers is 165. The thin bond, the thick fill, and the band all stop there. The channels start at layer 166.

## What each stage does to these layers

| Stage | Effect on layers 166 and later |
| --- | --- |
| Orca slice | Writes the walls and the gyroid. |
| `efix` | Changes E only. `E *= hypot(dx,dy) / sqrt(dx^2+2 dy^2)`. XY is unchanged. Beads with a Y component get narrower. |
| `seam` | Copies extrusion segments. Closed outer loops can be split collinearly and slowed. The path is the same. |
| Forefoot bond, thick fill, band | Do not run. Last layer is 165. The band blocks stripped in memory are 156–165. |
| `pullback_v2` | Inserts retract and prime around infill travels. No extrusion XY. |
| `topfix_apexcore` | Removes a locked list of seam retracts. No extrusion XY. |

On layer 300 the median bead width after `efix` is 1.04 mm on the outer wall, 1.12 mm on the inner wall, and 1.04 mm on sparse infill. Before `efix` those medians are 1.21 mm, 1.30 mm, and 1.24 mm.

## The tunnels, before and after the E correction

Column-millimetres are 0.25 mm columns times 0.25, summed across width and layers. They are not a length along the foot.

| | Before `efix` | After `efix` (emitted) |
| --- | --- | --- |
| Hollow column-mm past layer 165 | 535.25 | 754.75 |
| Shared columns | 2,141 | the same 2,141, all still hollow |
| Columns added by the narrower bead | 0 | 878 (219.50 column-mm) |

Every pre-efix hollow column is still hollow after the correction. The correction only adds columns, where the over-wide bead had overlapped the air by more than 0.02 mm and the corrected bead does not. The two regions are the same tunnels, not a new pair.

| Tunnel | Layers after `efix` | Column-mm after | Column-mm before | X | Max width on one layer |
| --- | --- | --- | --- | --- | --- |
| Side A | 166–417 (252 layers) | 421.25 | 303.25 (layers 166–413, X 98.25–111) | 98.25–111.5 | 4.25 mm |
| Side B | 174–415 (242 layers) | 329.25 | 227.50 (layers 182–412, X 166–183.25) | 164.25–183.75 | 3.50 mm |

PRE-29 matches the candidate on every hollow column past layer 165: 3,019 columns, same set, 754.75 column-mm. The older postprocess does not add, remove, or move these tunnels.

## Where the air sits

On layer 300 the candidate has no gap-fill and no solid infill. The left tunnel is the columns at X 108.1–110.1. The inner wall on that layer starts at X 110.9. Sparse infill starts at X 118.2. The right tunnel is X 175.1–176.9. The inner wall ends at X 174.5. Sparse infill ends at X 171.9.

So each tunnel is the thick margin just outboard of the inner wall. The outer wall is the skin that closes the section. The gyroid is inboard of the inner wall, not on the other side of a one-bead gap.

Across every column of both tunnels:

| | Side A, 1,685 columns | Side B, 1,317 columns |
| --- | --- | --- |
| Air between the outer walls, p10 / p50 / p90 | 1.10 / 1.46 / 2.83 mm | 1.16 / 1.77 / 2.87 mm |
| Distance from the gap center to the inner-wall bead edge, p10 / p50 / p90 | 0.38 / 1.64 / 5.43 mm | 0.43 / 1.56 / 3.34 mm |
| Distance to the nearest sparse-infill bead edge, p10 / p50 / p90 | 6.36 / 9.32 / 13.48 mm | 6.13 / 9.18 / 18.03 mm |
| Columns with sparse infill within 1.5 mm | 0 | 0 |

The candidate has no `;TYPE:Gap infill` lines. Past layer 165 the extrusion types are outer wall (23,574 segments), inner wall (23,660), sparse infill (21,523), and 20 solid-infill segments. The tunnels are not gyroid cells. A gyroid cell is a covered column: a non-skin bead overlaps its air.

They are not a gap between the outer wall and the gyroid. The gyroid is a median 9 mm inboard of the gap center. The near neighbor is the inner wall.

## Continuity

Both tunnels are one connected region. There is no missing layer inside either span (0 breaks). Every consecutive pair overlaps in X: 251 of 251 pairs on side A, 241 of 241 on side B. The overlap is the full narrower width at the median, and still 0.80 and 0.83 of that width at the 10th percentile. That is one tunnel along each side of the shell, not a scatter of local gaps that happen to touch.

`evidence/channels/channel_continuity.svg` is X against layer for those regions. `evidence/channels/channel_cross_section.svg` is layer 295, the middle layer where both tunnels exist. Red marks are the hollow columns. Blue is sparse infill. Grey is the inner wall. Black is the outer wall.

## Could the locked 1 mm bead occupy the air

The hollow test already requires more than 1 mm of air between the inner faces of the outer walls. All 3,002 channel columns pass that, so a 1.00 mm bead fits in that air on every column. The minimum air is 1.001 mm on side A and 1.000 mm on side B, so the tight columns have no clearance.

The bead this file actually extrudes for sparse infill is about 1.04 mm on layer 300. That width fits in the open air on 1,608 of 1,685 columns on side A and 1,284 of 1,317 on side B. The other 110 columns are between 1.00 and 1.04 mm of air.

A bead centered in the gap would also meet the inner wall on the close columns. The inner-wall edge is under 0.5 mm from the gap center on 248 columns of side A and 184 of side B. A centered 1 mm bead has a 0.5 mm radius, so those columns do not have a free 1 mm circle that also misses the inner wall.

A bead that stays inside the outer wall's inner face does not move the outer surface. This says the gap is wide enough for the locked line width in the Y direction. It does not say the current gyroid, overlap, or wall generator will place a bead there. No such bead was generated.

## Live, and the Cura file

Live is not the same slice. It has 438 layers, classic walls, and gap fill turned on. Past layer 165 it has 1,282 hollow column-mm in two side tunnels of the same kind, larger than the candidate's. Gap-fill extrusions exist on those layers, including X 101–184, but on the sampled layers they almost never come within 2 mm of a hollow column (3 of 25 sampled layers). Turning gap fill on, in that other configuration, did not fill this margin. It also changed the wall generator and the minimum bead, so it does not isolate gap fill.

The Cura reference is Cura 5.9.0, layer height 0.6 mm, 538 layers, X 94.0–186.0 mm, Y 0–37.2 mm, mesh path a temp STL. The ApexCore orthotic is 439 layers at 0.46 mm. It is not this part. Equivalent channels on this orthotic in Cura are **UNKNOWN**.

## Answers

1. The tunnels exist in the Orca output before VertexSlice postprocessing. Undoing `efix` leaves 535.25 column-mm in the same two side regions.
2. `efix` enlarges the hollow set by 219.50 column-mm by narrowing beads. It does not move XY. Seam, the forefoot bond, the band, pullback, and topfix do not change the set. PRE-29's postprocess produces the identical 3,019 columns.
3. The margin is the thick section outboard of the inner wall. Arachne, the 15% infill overlap, the 50% minimum bead, and gap-fill suppression are all in the locked profile that produced the file. Live, with classic walls and gap fill enabled, still has a larger margin that its gap beads do not enter. Which one of those constraints is sufficient was not isolated. **UNKNOWN** as a single switch.
4. They are continuous tunnels. 252 and 242 consecutive layers, no breaks, every consecutive pair overlapping in X.
5. They lie between the outer wall and the inner wall. Sparse infill is a median 9 mm further inboard. They are not the air inside the gyroid.
6. The historical Cura file is a different part. Same-geometry comparison is **UNKNOWN**.
7. A 1.00 mm bead fits in the open air between the outer walls on every channel column. The 1.04 mm infill bead this file extrudes fits on 2,892 of 3,002 columns. On 432 columns a centered 1 mm bead would meet the inner wall. None of this moves the outer surface if the bead stays inside it. No bead was added.
8. The empty margin is what this locked slice emits. Gap fill is intentionally off in the locked profile. That does not show these tunnels were an accepted void, and it does not show they are a strength defect. Strength was not measured.

## Reproduce

```bash
python3 experiments/continuous_forefoot_repair/measure_channel_cause.py \
  --cand cand_apex_core_orthocad.gcode \
  --pre29 pre29_apex_core_orthocad.gcode \
  --live live_apex_core_orthocad.gcode \
  --cura validation/reference_gcode/apex_cura_insole_ref.gcode \
  --out-dir experiments/continuous_forefoot_repair/evidence/channels
```

The script reads the production predicate and does not write G-code. Numbers are in `evidence/channels/channel_cause.json`.

## Determination

The channels are the unfilled side margin of the Orca shell: the inner wall has ended, the outer wall still closes a section thicker than 3 mm, and the gyroid stays inboard of the inner wall. VertexSlice's belt E correction makes that margin count as 219.50 column-mm wider under the hollow test. Nothing after that correction creates it or changes it.

The slicer setting that would place a bead in the margin was not identified. **UNKNOWN**.
