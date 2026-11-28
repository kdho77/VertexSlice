# Native slicing architecture

Investigation only. No profile, binary, postprocessor, gate, or deployment change is proposed for merge. The production slicer stays. Existing postprocessors stay until a replacement has been shown, on its own, to match or beat them.

The reference candidate is reproduced. A global change to the locked ApexCore keys does not produce bonded thin sections, bonded thick-section walls, and an unchanged exterior at the same time.

## Baseline

The reference file is `cand_apex_core_orthocad.gcode` from Actions run 45938047218, head `97f117af1c48e94cf9403e0ee113abe0391ceed0`.

The executable that sliced it is the binary inside the published image `ghcr.io/kdho77/vertexslice-server@sha256:dd5127f59f5acc9674ae0bc5e48705432481db5d61f23cb8c90b4e0c0cbf1fa4`, not the `orca-slicer` artifact that the same workflow uploads.

| Item | Value |
|---|---|
| Binary SHA256 | `1bc7e1ba0504dab6d61b7623b741a04c4d6158be1cb8e36857a757af478abe95` |
| Build ID | `6a91b7009051a3eb45a034889bce2426403baee5` |
| Artifact SHA256 (not the reference) | `5ae27175edefea7cc5d2dfe52434972c4fac3767be0bec33b2a2b8c58e2e2e82` |
| Artifact Build ID | `916fc3ddd714a707d5e4d4d2fbe7b063435d0c05` |
| Resources | repository `resources/` |
| Placement | image `validation/stl_preprocess.py` (no Y mirror), toe-first, Z rotation 270°, X center 140 |
| Locked offset | `y_mach_offset = -1.146` |
| Chain scripts | checkout at `97f117af` (PRE-29 overlay, no gap-travel rewrite) |
| Slice arguments | `--slice 1 --allow-newer-file --arrange 0 --load-settings machine.json;process.json --load-filaments filament.json --outputdir` |
| Environment | `QT_QPA_PLATFORM=offscreen`, `LIBGL_ALWAYS_SOFTWARE=1`, `APEX_MIN_LAYER_TIME=4` |
| Host libraries | `libEGL.so.1`, `libgstvideo-1.0.so.0`, `libwebkit2gtk-4.1.so.0`, `libjavascriptcoregtk-4.1.so.0` |

Effective process keys on that slice: `wall_generator=arachne`, `wall_loops=2`, `gap_fill_target=nowhere`, `filter_out_gap_fill=9999`, `min_bead_width=50%`, `detect_thin_wall=0`, `infill_wall_overlap=15%`, `sparse_infill_density=26%`, line width 1.00 mm, layer height 0.46 mm.

Stages written under `/tmp/native-exp/livebase/` and not committed: `model_belt270.stl`, `raw.gcode` (also `before_efix.gcode` and `plate_1.gcode`), `after_efix.gcode`, `matched.gcode`, `pulled.gcode`, `final.gcode`.

After the Orca stamp line and the `; printing object` id are normalized, `final.gcode` and the reference are the same file: 134162 lines, zero differing lines. The object id is a per-process value (`id:4733838190090882912` here, `id:29012650691` in the reference). G6 authorizes the stamp only. The toolpath matches once both are set aside. Slicer footer on the raw file: 29857.71 mm, 1h 27m 15s.

The earlier parity failure used the artifact binary and the checkout's Y-mirroring preprocess. That combination is not the production path. `NATIVE_SLICER_EXPERIMENTS.md` records it and is superseded by this file for the environment question.

## 1. Confirmed root causes

Two separate mechanisms, both measured on the reproduced candidate.

**The thin interior is empty because Arachne emits one outer loop and the gap-fill keys do not add a bead.** The raw file has 130 outer-only layers, zero gap-fill segments, and a mid-span opening between the outer skins of 0.41 mm at the 10th percentile (median opening 2.76 mm, which is the thick body). Setting `gap_fill_target=everywhere` and `filter_out_gap_fill=0` together, confirmed in the G-code header, leaves all 85060 motion lines identical to the baseline. `detect_thin_wall=1` does the same. Wall gap fill in this binary runs only for the classic generator (`PrintConfig.cpp` tooltip; `PerimeterGenerator.cpp` filters those polylines). Arachne has nowhere to put the bead the keys would allow.

**Walls that the slicer separates along machine Y do not overlap, and the belt E correction keeps the bead at the width the unstretched axis already has.** After `efix`, on layers past 165:

| Wall direction | Pairs | Centerline spacing | Edge gap, median | Pairs overlapping by ≥ 0.15 mm |
|---|---:|---:|---:|---:|
| Along X, separated in machine Y | 4598 | 1.33 mm | +0.249 mm (air) | 0 |
| Along Y, separated in machine X | 125 | 0.953 mm | −0.127 mm (overlap) | 0 (≥ 0.15 mm); all 125 overlap by about 0.13 mm |

The Y spacing is 1.40 times the X spacing. `BELT_I_YY` is √2 = 1.414. The long walls of this insole run across the belt, so the pair that matters is the first row: a quarter-millimeter of air between outer and inner, on 4598 samples, and none of them bond.

The hollow predicate (thickness ≥ 3.0 mm, air between inner faces > 1.0 mm, 0.25 mm columns) on this same file:

| Stage | Hollow, layers ≤ 165 | Hollow, after layer 165 |
|---|---:|---:|
| Raw Orca | 6.50 column-mm | 535.25 column-mm |
| After `efix` | 12.75 | 754.75 |

`efix` adds 219.50 column-mm and removes none. That matches the earlier channel measurement. The 535.25 column-mm are missing paths. The 219.50 are the excess volume described in section 3, removed on purpose.

The November 13 diagnostic's 0.002 mm tangent joint was a different slice (20% infill, before the PRE-29 restoration). It is not the opening on this candidate.

## 2. Role of the native configuration

Each run copied the baseline `process.json`, changed only the keys named, and sliced the same `model_belt270.stl` with the image binary. Motion lines were compared after ignoring comments.

| Run | Keys | Motion vs baseline | What changed |
|---|---|---|---|
| Gap target | `everywhere` | identical, 85060 moves | Header only. No gap fill. |
| Filter | `0` | identical | Header only. |
| Both | `everywhere` and `0` | identical | Header records both. Still no gap fill. |
| Thin wall | `detect_thin_wall=1` | identical | Arachne does not use it. |
| Min bead | `25%` | changed | Inner-wall segments 27159 → 28194, outer 26851 → 25369. Hollow after layer 165, after `efix`: 742.25 vs 754.75. Envelope unchanged. No gap fill. Time 1h 28m 16s. |
| Classic | `wall_generator=classic` | changed | Hollow after `efix`: 2680 column-mm through layer 165 and 2875.50 after it. Envelope ymax 34.438 → 34.300. Time 1h 23m 5s, filament 27825 mm. |
| Overlap | `20%` | changed | Hollow columns unchanged at both stages. Sparse segments 21523 → 22080. Filament 29857.71 → 29995.65 mm. Time 1h 27m 40s. Envelope unchanged. |
| 2026-11-18 stitch | classic, everywhere, filter `8`, bead `25%`, thin-wall `0` | changed | 9809 gap-fill segments, 337 layers. Outer-only layers 130 → 8. Hollow after `efix`, past layer 165: 1282 vs 754.75. Time 1h 49m 40s. Filament footer 29121 mm. ymax 34.300. |

`filter_out_gap_fill` drops a gap polyline shorter than the threshold (`PerimeterGenerator.cpp`). `9999` drops every gap shorter than 9999 mm. `0` drops none. `8` drops gaps shorter than 8 mm. The tooltip limits wall gap fill to the classic generator, which is why the first four rows cannot create it.

On a 2.2 mm coupon the stitch does emit gap fill, and the bead does not bond. Section 4.

`infill_wall_overlap` at 20% lengthens infill next to walls that already have infill. The side channels sit outboard of the inner wall, about 9 mm from the gyroid (channel study). A larger overlap percentage does not reach them. The overlap that fails is wall-to-wall, on the Y-separated pairs above, and that spacing is not this key.

`min_bead_width` changes Arachne's wall segmentation slightly and does not set the classic gap-fill width. On the short coupon, classic + gap fill at 25%, 50%, and 100% all emit the same 0.284 mm bead.

## 3. Role of the belt mathematics

Forward transform (`BeltTransform.cpp`): `Y_virt = Z_model`, `Z_virt = Y_model + Z_model`. Inverse, for the 45° machine: `Y_mach = √2 × Y_virt` (`BELT_I_YY = 1.41421356`), and Z is held constant per layer by the inclined compensation. G-code Y is `Y_mach`. A virtual separation `s` along Y is `√2 s` on the machine. A separation along X is unchanged. Path length on the machine is `sqrt(dx² + 2 dy_virt²)`.

The slicer already applies a belt flow correction (`GCode.cpp`, inclined path):

```
y_scale = 1 / cos²(45°) = 2
extrusion_length = sqrt(dx² + y_scale² dy²) = sqrt(dx² + 4 dy²)
```

The comment equates `1/cos²` with `i_yy`. At 45° those are 2 and √2. The length then squares `y_scale` again. On a pure virtual-Y move the slicer therefore extrudes `2/√2 = √2` times the filament that the true gantry length requires.

`efix` multiplies relative E by `hypot(dx, dy) / sqrt(dx² + 2 dy²)` using the coordinates in the file. Those coordinates are already machine coordinates, so the denominator is the slicer's `sqrt(dx² + 4 dy_virt²)` and the numerator is the true gantry length. The factor cancels the sec² term and leaves `e_per_mm` times the gantry length.

Nominal 1.00 mm outer-wall moves longer than 5 mm, filament mm per gantry mm:

| Direction | Raw, median | After `efix`, median |
|---|---:|---:|
| Pure X | 0.1801 | 0.1801 |
| Pure Y | 0.2538 | 0.1801 |
| Diagonal | 0.2145 | 0.1801 |

`0.2538 / 0.1801 = 1.409`. √2 is 1.414. After `efix` the three directions agree at 0.180 mm of filament per millimetre of nozzle travel, which is the rate the unstretched X moves already had. Centerlines do not move.

So `efix` does not delete an overlap the slicer encoded as a centerline inset. It removes a direction-dependent surplus. The 219.50 column-mm that become hollow were covered by that surplus. Leaving the surplus in place would make every Y-direction bead about √2 richer than the X-direction bead. That is a wider bead on one axis, not the 0.15 mm overlap the profile asked for.

The overlap the profile asked for was computed in the virtual plane. It is still visible on the unstretched axis (0.13 mm on the 125 Y-direction pairs). On the stretched axis the same planned spacing is written out √2 farther apart, and the bead, once `efix` has restored the X-direction rate, no longer reaches across. Wall spacing and deposited width are consistent with each other only along X. Along Y they are one √2 apart.

## 4. Which postprocessors are necessary

**`efix` is required.** It is the step that makes bead cross-section independent of travel direction. Removing it reintroduces the √2 surplus. It is not a hollow repair.

**The seam placement, pullback, and topfix do not create the tunnels.** The channel study showed PRE-29's full postprocess and the candidate share the same 3,019 hollow columns past layer 165. This investigation did not re-litigate those three. They stay.

**The forefoot band is compensatory.** It fills a fixed layer window because the native path leaves the thin interior empty and because the global classic stitch, which was the approved attempt to do this inside the slicer, enlarges the thick-section hollow and moves the outer wall. The band is not a sound permanent rule for parts whose thin section is not layers 156–165. Nothing measured here replaces it.

## 5. Whether a native solution is feasible

A process-wide native setting that meets all six requirements was not found.

| Requirement | Result on this binary |
|---|---|
| Solid, bonded thin sections | Arachne leaves the interior empty. Classic gap fill inserts a bead that does not reach either skin. |
| Bonded sparse infill in thicker sections | The gyroid is present (248 layers on the reference, covered thick columns about 20820 column-mm). The failure is the wall-to-wall air beside it, not the gyroid. |
| Continuous solid-to-sparse transition | The wedge and the arch still have hollow columns through the transition under both Arachne and the stitch. |
| Internal wall bonding | Y-separated walls have 0.25 mm of air after `efix`. X-separated walls overlap by about 0.13 mm, short of 0.15 mm. |
| Protected exterior | Classic walls move the outer envelope (ymax −0.138 mm on the reference). Arachne's envelope is the reference envelope. |
| Independent of layer count | The coupon gap fill, where it exists, is the same at 125 layers and at 371 layers. It is also equally unbonded at both lengths. |

On the flat 2.2 mm coupons (36 mm wide, non-patient loft, X centered at 140):

| Coupon | Layers | Generator | Mid-span air | Gap bead width | Clearance to each skin |
|---|---:|---|---:|---:|---:|
| 80 mm | 125 | Arachne, keys locked | 0.410 mm | none | — |
| 80 mm | 123 | classic stitch | 0.657 mm | 0.284 mm | 0.187 mm of air |
| 240 mm | 371 | Arachne | 0.410 mm | none | — |
| 240 mm | 369 | classic stitch | 0.657 mm | 0.284 mm | 0.187 mm of air |

The 0.284 mm width is unchanged from the raw file to after `efix` (the bead runs along X) and unchanged at `min_bead_width` 25%, 50%, and 100%. The generator sizes the gap bead to a medial sliver of the leftover slot. A bead narrower than the slot cannot overlap both skins by 0.15 mm. Zero of the coupon layers, and zero of 250 orthotic stitch layers sampled at mid-span, meet that overlap.

The wedge (2.2 mm to 8.0 mm over 160 mm) and the arch (2.2 mm plus a 4 mm sine crown) still show hollow columns after `efix`:

| Coupon | Arachne, ≤165 / after 165 | Stitch, ≤165 / after 165 |
|---|---|---|
| Wedge | 142.5 / 88.0 | 110.5 / 86.0 |
| Arch | 151.5 / 74.0 | 137.5 / 60.5 |

Sparse infill covers the thick portion (about 8200 column-mm). The transition is not cleared by either generator. The layer window is not involved: these numbers are from the slicer and `efix` only.

## 6. Smallest architectural change

No key in the locked profile is that change.

The indicated change, when implementation is authorized, has two parts that have to stay paired:

1. Leave `efix` in place. A slicer edit that replaces the sec² extrusion length with `sqrt(dx² + 2 dy²)` would make `efix` divide the correct volume by the same factor again. The two corrections are one identity. They change together or not at all.
2. Emit the missing bead from machine-frame clearance: where two perimeters have a positive edge gap, and a bead of width `gap + 0.30 mm` can sit inside the outer surface at the locked flow and speed caps, place that bead. Scope it to the local section. Do not switch the whole object to classic walls, and do not use a layer index or a fraction of the length.

That bead is not what classic gap fill emits today. Building it is a new postprocessor or a change inside the retained binary. This report does not authorize either. The current band remains the only pass that fills the reference forefoot, and it remains limited to its window.

## 7. Risks to existing print quality

G3 (seam joint), G4 (outer match to PRE-29), and G7 (print budget) are already failures on the reference candidate. They were not re-graded here and they are not waived.

- Classic walls move the outer surface by 0.14 mm in machine Y and cut inner-wall segments from 27159 to 15402. That is an exterior and a shell change of the kind G4 watches.
- The stitch's slicer time goes from 1h 27m 15s to 1h 49m 40s before seam, band, pullback, and topfix. G7 already fails at 91.29 min against an 88.19 min cap on the finished candidate. This would widen that miss.
- `infill_wall_overlap` at 20% adds 138 mm of filament and 25 seconds and closes no hollow column.
- `min_bead_width` at 25% moves wall segmentation and closes about 12 column-mm past layer 165. It is not a repair, and it is a toolpath change against the printed PRE-29 identity.
- Deleting `efix` would cover some of the 219.50 column-mm by making Y-direction beads √2 richer than X-direction beads. Dimensional error and local flow would follow the travel direction.
- The published image still contains the 2026-11-13/18 stitch scripts. The candidate under test is those scripts replaced by the 2026-11-20 PRE-29 restoration, on the image binary and the image placement. Mixing the checkout's Y-mirror preprocess with either binary does not reproduce the reference.

## 8. Proposed implementation and physical validation

Not authorized by this report. The sequence, once it is:

1. Keep the image binary, the PRE-29 keys, `efix`, the seam, pullback, topfix, and the band.
2. Implement the machine-frame bead from section 6 on a copy of the G-code, in an isolated path. Grade it against the reproduced reference: hollow column-mm past layer 165, skin overlap of at least 0.15 mm on the thin coupons, outer envelope, seam X, filament, time, and the frozen gates. G3, G4, and G7 stay reported as they are; a new miss is a regression.
3. The 240 mm coupon has to bond on layers outside 156–165. The wedge and the arch have to bond through the thickness change. The reference insole has to keep the exterior and not grow the 754.75 column-mm.
4. Physical check, untested here: section a thin coupon, a wedge, and one non-patient insole. Acceptance is a bonded thin section and no new surface line. G-code overlap is not that acceptance.
5. Only a pass on those parts can narrow the band. The band and the other postprocessors come out in a later change, after the replacement has matched them without them.

## Why the locked keys are what they are

From `apexcore_95a_locked.json` and `docs/diagnostics/2026-11-13-forefoot-seam-gap.md`. These were deliberate, and the measurements above agree with the reasons they were restored.

- PRE-29, the file that was printed (`sha256 1eb294be…`), is Arachne, gap fill nowhere, filter 9999, minimum bead 50%, thin-wall detection off, two walls. `9999` is the G2b identity that discards every gap polyline.
- On 2026-11-13 the forefoot stitch was approved: classic walls, gap fill everywhere, filter 0, bead 25%, thin-wall detection on, because Arachne had left the thin forefoot unstitched. At 11:27 AM MT `wall_loops` stayed 2 so the heel and arch kept an inner wall. At 4:35 PM MT the extra hour was the travel between gap beads; `gap_infill_speed` was locked at 26 mm/s, the outer-wall speed.
- On 2026-11-18 thin-wall detection was turned back off.
- On 2026-11-20 the remaining stitch keys were restored to PRE-29. The checkout slices that restored set. The image that is still published was built with the stitch scripts.

This investigation's stitch row is that restored-away set, re-sliced on the reference binary. It still adds the time, still moves the outer wall, and the gap bead it adds still does not overlap both skins. Restoring PRE-29 was consistent with those costs. The restoration also left the Y-separated wall gap and the empty thin interior, which is what the band is compensating for.

## Evidence

`experiments/continuous_forefoot_repair/measure_architecture.py` writes `evidence/architecture/results.json`. Slice inputs are temporary copies. The script does not edit a committed profile. Coupons are generated lofts, not patient meshes: an 80 mm slab, a 240 mm slab, a 160 mm wedge from 2.2 mm to 8.0 mm, and a 160 mm arch. G-code from the runs is under `/tmp/arch/` and `/tmp/native-exp/livebase/` and is not committed.

G3, G4, and G7 on run 45938047218 remain the pre-existing failures. No gate was re-run and none was treated as passing.
