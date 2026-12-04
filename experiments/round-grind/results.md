# Round-grind test slices

Handoff for the Round SAMPLE_Top slices on `cursor/round-grind-tests-1203` (parent `11c48428`, PR #70). Nothing was printed, deployed, or merged. Printer source was not changed. OrthoCAD was only read, at `ac3ceebbf5e2b62122401af944a52a2e2eb0ebc0`.

## Done

- Exported the fixture insole with grinding style Round through OrthoCAD `buildFinalizedFootFromSavedSettings` → `buildPrinterFootManufacturingStl` (`buildExportStl`, manufacturing, belt print). File: `orthocad_sample_top_insole_ROUND.stl`.
- Sliced File A on the production ApexLight chain (`run_apex_light`: golden env, `h_curaE`, `finalize_apex_light`, `fill_forefoot_hollow`) with the thick gyroid 20% recipe.
- Sliced File B on the PodoPrinter v2match path (`run_prepared_slice` at `f77d2c9a`, ApexLight chain, 1.2 mm walls, 0.552 mm layers, G32 start/end) with the thick straight-line recipe at 1.46 mm infill.
- Both G-code files were checked with the same feature and toe-first helpers as `tests/test_apexlight_thickline_infill.py`. File B was also checked with the PodoPrinter bounds and dialect checks. No full suite was run.

Mesh: sha256 `e0ee7787acb675b0401a7592f3333d6c72f6df1215e26785ceb1c3aeeb5ebf76`, 110308 triangles, header `OrthoCAD single-foot left`. Span 273.105410 × 92.705708 × 25.811350 mm. Against `validation/test_models/orthocad_sample_top_insole.stl` (273.104314 × 92.694820 × 25.239630 mm): length +0.001 mm, width +0.011 mm. An X=160 wall cut is a smooth outward curve; the fixture cut matches a straight-grind export of the same settings. No leader triangles.

### File A — ApexLight thick gyroid 20%

`ApexLight_V2_thickgyroid20_ROUND_test.gcode`

| | Round | Straight-wall counterpart |
| --- | --- | --- |
| File | this file | `experiments/apexlight-thickline/ApexLight_V2_thickgyroid20_test.gcode` |
| sha256 | `a4f6b39ec4bbf3b6fef30cb036b03cde105f32014976773afdf903ea2d694df6` | `939bad649d68e44334d480361f27d8798c0c605b567d521c0d480ad7a83e07fb` |
| Print time | 1h 27m 9s | 1h 21m 56s |
| Direction | toe-first | toe-first |

Direction is from the toolpath, not the config flag. First extruding move is at machine Y 0.08 mm. The first eight layer belt-Z values are 1.952, 1.952, 2.602, 3.253, 3.903, 4.554, 5.204, 5.855 mm, in the low end of belt travel. `assert_toe_first_gcode` reports no failures. Heel-first would put that first move at high Y or the early layers at high belt Z.

Infill / wall E per mm: sparse infill 0.25462, walls (outer + inner + overhang) 0.18881, ratio 1.3485. Outer 0.19896, inner 0.17371, overhang 0.11131. The straight-wall file is infill 0.25461 and walls 0.18860, ratio about 1.350.

Recipe in the config block: gyroid, 20%, sparse infill line width 1.2188, flow ratio 1.6509, speed 26, layer 0.46, 2 walls, nozzle 260, `PRINT_START` / `PRINT_END`. No skirt, brim, support, or prime tower. 439 layers, same as the straight-wall file.

Diff against the straight-wall gyroid file:

- All 579 config-block keys match. The only recipe difference is the mesh.
- Object name is `orthocad_sample_top_insole_ROUND_belt270.stl`.
- Outer wall path 76014 mm vs 75278 mm. Inner wall 50950 mm vs 46762 mm. Sparse infill path 19580 mm vs 14965 mm. Internal solid infill is 1.9 mm of path.
- Estimated time 1h 27m 9s vs 1h 21m 56s.
- Start and end code are the ApexLight block, including the two end-of-print `G28` homes the straight-wall file already has. No `G32`, `M562`, or `M567`.

### File B — PodoPrinter thick straight line

`PodoPrinter_ApexLight_thickline_ROUND_test.gcode`

| | Round | Straight-wall PodoPrinter counterpart |
| --- | --- | --- |
| File | this file | `PodoPrinter_ApexLight_v2match.gcode` (`f77d2c9a`) |
| sha256 | `cee952972448cdfb11199d2075ba399954cf22f2ba2ae9c0d993f56d15599290` | `b4b6dc8fe755e36852102e2eea72a822c79a7689455898902ae05dc0c79c964d` |
| Print time | 1h 6m 49s | 1h 6m 13s |
| Direction | toe-first | toe-first |

First extruding move is at machine Y 1.221 mm (v2match 1.218 mm). Early belt Z is 1.561, 1.561, 2.342, 3.123, 3.903, 4.684, 5.465, 6.245 mm, the same sequence as v2match. `assert_toe_first_gcode` reports no failures.

Infill / wall E per mm: sparse infill 0.36594, walls 0.26591, ratio 1.3762. Outer 0.27509, inner 0.25058, overhang 0.14112. v2match (gyroid at 1.2 mm) is outer 0.27280, inner 0.24914, infill 0.29431, ratio 1.1128. The Apex V2 thick-line file (`ApexLight_V2_thickline_test.gcode`, sha256 `0c8eee3672e802d5630928f453fab0b963343327da44795ff7a66ae4ca2f3e82`, 1h 22m 6s) is the 1.0 mm version of this infill recipe and its infill/wall ratio is about 1.35.

Recipe: pattern `line`, density 26%, sparse infill width 1.46 (header `infill extrusion width = 1.46mm`), infill flow 1.6509, walls and other widths 1.2, layer and first layer 0.552, filament flow 0.72, print flow 1, speeds 26 / 42 / 26, nozzle 260. One `G32`. No executable `G28`, `M562`, or `M567`. X center 75.000 mm, X 29.374–120.626 mm, Y 0.084–40.047 mm. Header layer count 367 (footer 368); v2match is 366 (footer 367).

Straight lines: median sparse segment 4.62 mm (the Apex V2 thick-line check uses 3.5–5.0 mm). Even layers are mostly across the belt (90°) and odd layers mostly along it (0°). The Apex V2 thick-line file is the other parity (even along, odd across). Both files alternate; the parity follows the layer index.

Diff against v2match:

- Config block: `sparse_infill_pattern` gyroid → line, `sparse_infill_line_width` 1.2 → 1.46. The other config keys match.
- Header infill width comment 1.20 mm → 1.46 mm. Wall, solid, top, and first-layer width comments stay 1.20 mm.
- Belt advance 293.105 mm vs 293.104 mm (model belt length 273.105 vs 273.104, margin 20).
- Header layers 367 vs 366. `max_z_height` 287.28 vs 286.50.
- Filament 98.00 g vs 92.23 g. Time 1h 6m 49s vs 1h 6m 13s.
- End park `G1 Y40.047` vs `G1 Y39.524`, then `G1 Z293.105` vs `G1 Z293.104`. The PodoPrinter end block is otherwise the same (`G10`, `M140`, `M106`, `M84`).
- Start block is the v2match block: `M190 S0`, `M109 S260`, `G32`, no `PRINT_START`, no `G28`.
- Object name stays `model_belt270.stl`, which is the temp name `run_prepared_slice` uses. A 1.0 mm internal-solid path is present; v2match had none.
- No leader.

Diff against the Apex V2 thick-line file is the printer, not the infill idea: 1.2 mm walls and 0.552 mm layers instead of 1.0 mm and 0.46 mm, infill width 1.46 instead of 1.2168, PodoPrinter bed and start/end instead of `PRINT_START` / `PRINT_END`, and the round mesh instead of the straight fixture.

## Open

- Not printed and not put on a printer. No hardware check.
- The current loft is 0.57 mm taller than the October fixture (25.81 vs 25.24). Span and width are inside 0.1 mm. The mesh was not squashed to the old height.
- File A is about five minutes longer than the straight-wall gyroid file because the round loft has more wall and infill path.
- File B infill/wall E per mm is 1.376. The Apex V2 thick-line band is 1.33–1.37 on a 1.0 mm wall. The config and the slicer header both record 1.46 mm.
- US Men's 9 on the last-length chart at this CAD commit is about 279.4 × 94.8 mm. That size was measured and not used.

## Decisions

- Size is scale 1 (Brannock Men's 9). `scansUsed` selects that scale so the span matches the fixture. The last-chart Men's 9 span misses the 0.1 mm check, so it was not the export.
- Export is the headless manufacturing path with `includeLeader` false. The shipped STL has the single-foot header stamp. The triangle payload matches a UI `buildExportStl` of the same settings; the stamp is the only header difference.
- The fixture has no leader, and neither slicer adds one.
- File A overrides are only gyroid, 20%, and sparse infill width 1.2188, passed through `VS_EXTRA_PO` because line width does not ride along with density.
- File B keeps the v2match printer setup. Sparse infill width 1.46 (1.2168 × 1.2) is applied after the 1.2 mm width wrapper. Density stays 26%. No printer source was committed.
- The slicer binary is the published `ghcr.io/kdho77/vertexslice-server:headless` image, OrcaBelt 2.3.2-dev, the same generator string as the #70 files. This commit was not rebuilt.
