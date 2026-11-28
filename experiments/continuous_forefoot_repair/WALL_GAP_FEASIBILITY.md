# Wall-gap feasibility

**Verdict: INSUFFICIENT EVIDENCE.**

The required single-variable Orca slices were not run. This machine has no `orca-slicer` binary and no Docker socket, so the locked profile could not be copied to a temp directory and sliced one setting at a time. The live G-code from the earlier study is not that experiment: it changes the wall generator, the minimum bead, and gap fill together, and it has 438 layers rather than 439.

What was measured is the emitted candidate. On that geometry a bead wider than the locked 1.00 mm line can overlap both outer skins and still reach the inner wall, without crossing the outer surface, on 91.2% of the tunnel columns. A 1.00 mm bead fits in the air and bonds none of them. That is a calculation on the existing toolpath. It is not a slicer result, and it is not a printed result.

No profile, source file, or G-code was changed.

## What was measured directly, and what was reconstructed

The candidate, PRE-29, and live files in Actions run 45938047218 are finished G-code. The workflow uploads those files. It does not upload `raw.gcode`, the file `slice_apexcore_g2b.py` writes before `efix`. There is no intermediate slicer output on this machine to compare against.

The pre-efix column count in `CHANNEL_ROOT_CAUSE.md` (535.25 column-mm) is reconstructed. `efix` multiplies relative E by `hypot(dx,dy) / sqrt(dx^2+2 dy^2)` and does not move XY. Inverting that factor and applying it again matches all 68,777 extrusion segments past layer 165 to within 0.01%. That checks the algebra. It does not check a file the slicer wrote.

Every number below about bead width, overlap, flow, and the 3,019 columns is measured on the emitted candidate, after the band blocks in layers 156–165 were ignored in memory. The file on disk was not written.

## Native settings

These are the locked values in the candidate's own config block, and the one change each experiment would have made in a temp copy of the profile. None of them was sliced.

| Setting | Locked value | The single change |
| --- | --- | --- |
| `gap_fill_target` | nowhere | everywhere |
| `filter_out_gap_fill` | 9999 | 0 |
| `min_bead_width` | 50% | 25% |
| `wall_generator` | arachne | classic |
| `infill_wall_overlap` | 15% | one step wider, alone |

`prepare()` in `slice_apexcore_g2b.py` refuses to slice if any locked value drifts. An experiment has to call the slicer on a temp profile. It must not edit `apexcore_95a_locked.json`. That call did not happen.

## The 3,019 columns and the 3,002

Past layer 165 the hollow predicate finds 3,019 columns. All 3,019 sit in a connected component. The two tunnels hold 3,002 of them. The other 17 were the columns excluded from the 1 mm fit count.

| Component | Layers | Columns | Column-mm | Why it was not in the fit count |
| --- | --- | --- | --- | --- |
| Side tunnel, X 98.25–111.5 | 166–417 | 1,685 | 421.25 | Counted |
| Side tunnel, X 164.25–183.75 | 174–415 | 1,317 | 329.25 | Counted |
| Edge sliver, X 183.5–184.0 | 166–170 | 9 | 2.25 | One-bin-wide, five layers |
| Eight single columns near the heel | 416–422 | 8 | 2.00 | One column each, not part of either tunnel |
| Total | | 3,019 | 754.75 | |

Nothing is left over. 1,685 + 1,317 = 3,002. 3,002 + 9 + 8 = 3,019.

## Fit is not a bond

A column is hollow only when the air between the outer skins is over 1 mm. A 1.00 mm bead therefore fits in that open air on every one of the 3,002 tunnel columns. Fitting means the bead can sit between the inner faces and not cross them.

A bond, for this study, is stricter. The bead has to overlap each of the two outer skins by the locked infill overlap, 0.15 mm, and the same bead's ends have to overlap the inner wall and the lateral outer wall by 0.15 mm. The bead may not pass the outer surface. Overlap of 0.15 mm into each skin means the bead has to be at least the air plus 0.30 mm wide. The air is already over 1 mm, so that width is over 1.30 mm. A 1.00 mm bead does not do it. The count of tunnel columns a 1.00 mm bead bonds is 0.

## Additive path

On each layer the path is the medial axis of that tunnel's columns: the point halfway between the inner faces, stepped every 0.25 mm, then extended until the bead overlaps the inner wall and the lateral outer wall by 0.15 mm. One path per tunnel per layer. Existing walls, seams, and layer changes are not moved in this calculation. The belt E correction is not changed. The forefoot band is not changed.

The largest turn along those axes is 11.5°. There is no sharp corner in the sampled path.

Every one of the 494 layer-runs reaches both the inner wall and the lateral outer wall with that 0.15 mm overlap. The outboard end is already against the outer wall, so the approach does not have to cross the shell. The nozzle leaves back along the bead it just laid, which stays inside the tunnel. That return is 0.13 min at the existing travel feed of 12720 mm/min. This is not a replay of the full travel graph.

Two widths were calculated.

**One width for the whole run**, the widest width that stays inside the outer surface on every sample of that run. Where the run has a narrow spot, the fat samples do not get 0.15 mm of overlap.

| | Result |
| --- | --- |
| Columns bonded | 2,739 of 3,002 (91.2%) |
| Residual tunnel columns | 263 (65.75 column-mm) |
| Bead width, min / median / max | 1.22 / 1.90 / 3.34 mm |
| Slowest feed | 676 mm/min (11.3 mm/s), above the locked 10 mm/s floor |
| Maximum flow | 16.80 mm³/s, held by dropping the feed. The 17.1 mm³/s frozen cap is not crossed. |
| Added filament | 532.0 mm |
| Extrusion time | 1.30 min |
| Return travel | 0.13 min |

**Width set to the overlap the local air actually needs**, still not past that sample's outer surface. All 3,002 tunnel columns have room for that overlap. Eleven steps on that path would have to run at 568 mm/min to stay at 16.80 mm³/s. That is under the locked 10 mm/s minimum. Those eleven steps are not legal at both limits. The other steps are. Filament for this variable path is 310.4 mm and extrusion time is 0.98 min, including the eleven steps that miss the speed floor.

The 17 columns outside the two tunnels are not on these paths. They remain.

## What this does not protect by itself

The bead envelope, as calculated, stays on the inner side of the outer surface and does not rewrite an existing extrusion. That is the geometric claim. It has not been inserted into G-code, so seam placement, layer-change placement, and the existing travel graph were not re-checked on a modified file. The return travel assumed here follows the new bead. A real insertion could still need a different approach.

The widest constant bead is 3.34 mm from a 1.00 mm nozzle. The volume is held at 16.80 mm³/s by slowing to 11.3 mm/s. Whether a bead that wide is acceptable in this TPU is a print question, not a result of this calculation.

## Existing gate failures, unchanged

These are the same candidate gates as in the earlier reports. This study does not touch them.

| Gate | Result |
| --- | --- |
| G3 seam joint | FAIL. J2: 6 of 436 loops. J3: 165 of 436 loops. |
| G4 outer match to PRE-29 | FAIL. Perimeter movement is past the allowance. |
| G7 print budget | FAIL. 91.29 min and 28,686.5 mm of filament, against PRE-29 86.46 min and 27,008.2 mm plus 2%. |

The constant-width bead calculated above would add 1.42 min and 532 mm of filament on top of a file that is already over that cap. That would make G7 worse. It is not a reason this report waives G7, and it is not a repair.

## Physical check, if a print is authorized later

This study does not authorize a print.

1. Print the current candidate, with no profile change.
2. Cut both side bands near layer 295, at about X 98–112 and X 164–184.
3. Measure the air between the outer wall and the inner wall. The toolpath says that air is open, mostly between 1.1 and 2.8 mm.
4. Check that the outer surface at the cut is the same wall the file already extrudes, and that the seam on that layer has not moved.
5. Treat an open gap as confirmation of the toolpath. Do not treat one cut as a strength test.

A second print, with one native setting changed, is the experiment this machine could not run. It needs the same STL, the same slicer binary, and a temp profile.

## Reproduce

```bash
python3 experiments/continuous_forefoot_repair/measure_wall_gap.py \
  --gcode cand_apex_core_orthocad.gcode \
  --out experiments/continuous_forefoot_repair/evidence/channels/wall_gap.json
```

The script does not write G-code.

## Verdict

**INSUFFICIENT EVIDENCE.**

Native Orca settings were not sliced one at a time, so this study cannot say that a native setting fills the tunnels, and it cannot say that none does. The emitted geometry does show the difference between a bead that merely fits and a bead that overlaps both skins: the locked 1.00 mm line fits and bonds nothing, and a wider bead kept inside the outer surface can overlap both skins on 91.2% of the tunnel columns without going under 10 mm/s or over 16.80 mm³/s. That calculation is not an implementation. Implementation is not authorized.
