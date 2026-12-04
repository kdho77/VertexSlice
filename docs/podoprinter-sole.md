# PodoPrinter SOLE

Internal dogfood printer profile for the Duet 3 MB6HC belt printer. Vertex Apex V2 stays the default, and every existing Apex V2 output stays byte-identical to main `97f117af1c48e94cf9403e0ee113abe0391ceed0`.

This change does not contact a printer, upload G-code, or edit factory macros.

## Extension point

The dialect runs after an Apex material chain returns, and only when the selected printer is PodoPrinter SOLE. `maybe_adapt` returns the Apex engine string as the same object.

That hook is the one that keeps the locked ApexCore profile and the ApexLight chain untouched. The ApexCore lock refuses machine and process drift, so a second machine profile inside the slicer would change Apex output. X in this engine is independent of belt angle. A bounds-derived rigid X shift of this slice is the same placement as centering the mesh on X75. Stored Apex files are not rewritten. Kendon confirmed the belt angle as 45°, which is the engine's angle, so the file does not apply a second shear.

## Files

- `server/printers/podoprinter_sole.json` — machine profile
- `server/printers/registry.py` — resolve, authorize, temperature and material checks
- `server/printers/dialect.py` — start, end, X shift, bounds, RRF command filter
- `server/materials/infill_width.py` — optional infill width hook (baseline unchanged)
- `server/app.py` — `printer` form field, internal-key header, `GET /v1/printers`
- `server/jobs.py` — `PreparedSlice.printer_id` (default `vertex-apex-v2`)
- `tests/test_podoprinter_sole.py`
- `tests/test_apex_v2_golden.py`
- `server/printers/nozzle_math.py` — 1.2 mm nozzle scale, 1.75 mm filament area, 45° belt step
- `server/printers/validate_output.py` — bounds, fans, heat, belt, post-G32 checks
- `server/printers/factory_scan.py` — temperature lines in the committed factory macros
- `scripts/validate_podoprinter_gcode.py`
- `experiments/podoprinter/` — ApexCore and ApexLight review G-code
- `docs/podoprinter/factory/bed.g`, `docs/podoprinter/factory/homeall.g` — verbatim, not emitted
- `docs/podoprinter-filament-macros.md` — docs-only proposal for factory macros

The profile lives under `server/printers/`, outside `resources/profiles/`, so the Orca GUI vendor scan does not list it. Job persistence stores the id in the existing overrides JSON under `_vertexslice_printer_id`. That key is removed before process overrides reach the slicer. There is no SQL column and no tenant config change.

## Profile schema

`server/printers/podoprinter_sole.json`

| Field | Value |
| --- | --- |
| `id` | `podoprinter-sole` |
| `display_name` | `PodoPrinter SOLE` |
| `visibility` | `internal` |
| `firmware` | `reprapfirmware` 3.4.5, DSF 3.4.5, board Duet 3 MB6HC v1.01a |
| tool / extrusion / fan | T0, relative (`M83`), part fan 0 |
| X | 0–150 mm, center 75, 160 steps/mm, across-belt |
| Y | −2–100 mm, 160 steps/mm, gantry |
| Z | continuous belt, 234.3 steps/mm |
| E | 670 steps/mm, max 10 mm/s filament speed |
| nozzle / belt caps | 300 °C / 100 °C |
| motion overrides / PA emit | both false; factory PA 0.02 s stays |
| materials | `apex_core`, `apex_light` only |
| confirmed | belt angle 45°, nozzle 1.2 mm, filament 1.75 mm, belt width 150 mm. The loader rejects any other value. |
| infill line width | independently configurable; `applied: false`; baseline is null. The 2.0 mm factory infill guess is not applied. |
| start | `G32` only. `bed.g` already calls `G28`. After `G32`, `G92 Z0` names the calibration pose as the print origin. |
| end | retract 1.0 mm, park Y at least 20 mm (or extrusion Y max + 5 mm), belt margin 20 mm at F10000 |

Printer profile owns dimensions, limits, placement, belt transform policy, firmware dialect, start/end, homing, fans, motion limits, and ejection. Material profile owns temperatures, layer height, wall and infill widths, flow, volumetric limits, speeds, retraction, infill/hardness, and validated pressure advance. The slicing engine is shared: geometry, walls, gyroid, gap fill, and interior travel routing are the Apex chains.

ApexCore keeps the locked 95A parameters (wall and infill widths, layer height, flow, continuous walls, interior travel, hardness). ApexLight keeps nozzle 260 °C, belt 0 °C, flow 0.72, expansion as already validated. The factory 255 °C / flow 0.70 recommendation is recorded and not applied. The factory varioShore extrusion reference (0.14108 / 0.11757 / 0.23513 mm filament per mm, inferred widths 1.2 / 1.0 / 2.0) lives in `server/materials/infill_width.py` with `FACTORY_REFERENCE_APPLIED = False`. `apply_infill_line_width(None)` returns the process dict unchanged. A future width sets `sparse_infill_line_width` and the volume formula `flow * width * height / filament_area`; flow is left alone.

## Access control

Enforced in `authorize_printer` on `POST /v1/slice` and `POST /v1/slice/jobs`.

- Omitted `printer`, `vertex-apex-v2`, `vertex apex v2`, `apex`, `apex-v2`, and `apex_v2` resolve to Vertex Apex V2.
- `podoprinter-sole`, `podoprinter sole`, and `podoprinter_sole` resolve to PodoPrinter SOLE.
- An internal printer requires header `X-VertexSlice-Internal-Key` equal to `VERTEXSLICE_INTERNAL_API_KEY`, compared with `hmac.compare_digest` after a length check.
- The check fails closed when the env var is unset, when it is `dev-change-me`, or when it equals the tenant `VERTEXSLICE_API_KEY` (read from `server.app.API_KEY` at request time).
- A tenant key alone returns HTTP 403: `PodoPrinter SOLE is internal dogfood only`.
- ApexForge and ApexBounce on this printer return HTTP 400. A 3MF or an unplaced STL returns HTTP 400. An oversize mesh or move returns HTTP 400 `PrinterLimitError` and the message includes `Geometry is not scaled.`
- `GET /v1/profiles` is unchanged and does not list this printer.
- `GET /v1/printers` lists Vertex Apex V2 unless the internal key authorizes. A missing or wrong key returns the public list and does not 403, so the list endpoint does not confirm the key. Slice and job selection do 403.
- Response header `X-Printer` is `vertex-apex-v2` or `podoprinter-sole`.

## Start, as emitted

Material temperatures are substituted. ApexCore is nozzle 225 °C and belt 0 °C. ApexLight is nozzle 260 °C and belt 0 °C. `M562` is omitted. `G28` is omitted because `bed.g` runs it. Fan 0 is the only fan this file commands. Temperatures are sent again after `G32`. `bed.g` leaves absolute mode, Y at 10, and Z at 10. `G92 Z0` names that belt position as the origin, and the next `G1` is the toolpath, so the belt is not rewound.

```
T0
M106 P0 S0
G90
M83
M190 S{belt}
M109 S{nozzle}
G32
M190 S{belt}
M109 S{nozzle}
G90
M83
G92 Z0
M220 S100
```

The engine's `PRINT_START` block, including the X250 prime, is dropped. That prime is outside X 0–150.

## End, as emitted

Retract 1.0 mm at the 10 mm/s filament cap (`F600`). Park Y is `max(20, extrusion_y_max + 5)` and must sit inside −2–100. Belt advance is the oriented model length plus 20 mm. The belt move is `G91` before the `G1 Z`.

```
M83
G1 E-1 F600
G90
G1 Y{park} F3000
G91
G1 Z{length + 20} F10000
G90
G92 Z0
G10 P0 S-273.15 R-273.15
M140 S-273.15
M106 P0 S0
M84
```

The fixture insole's belt length is 50 mm, so the advance is 70 mm.

## Placement and validation

Extrusion bounds use both endpoints of every positive-E move. The rigid X shift puts that center on 75 mm. The span is unchanged. A span wider than 150 mm errors before emit. After emit, the center must land within 0.02 mm of 75. Position tolerance on each axis is 0.05 mm. Every extrusion, travel, retract, prime, start, end, park, and belt reset is checked against X 0–150 and Y −2–100. Geometry is never scaled.

Relative extrusion: the preamble before the first `;LAYER_CHANGE` is scanned for the last `M82` or `M83`. Absolute E is converted to deltas. `M82` lines are dropped. An E word that is already relative is kept verbatim.

A `G92` that sets X or Y in the body is an error. `G92 E` and `G92 Z` are kept.

One insole is one distinct `; printing object NAME`. A second executable block or a second `PRINT_START` is an error. L and R are separate files. There is no concatenation and no factory queue file.

The 10 mm/s cap is filament speed, `rate = |dE| * F / (60 * path_mm)`. A move over the cap is given a lower F for that line only, and the programmed feed is written back on the next move. A pure-E retract over `F600` is clamped. A travel's F is left for factory `M203`; `M203` is not emitted. An XYZ+E move whose path length is unknown is not clamped.

## RRF command audit (firmware 3.4)

| Command | Units on RRF 3.4 | Emitted |
| --- | --- | --- |
| M201 | mm/s² per axis | no — factory acceleration stays |
| M203 | mm/min unless `S1` selects mm/s | no — factory feed caps stay; Klipper `SET_VELOCITY_LIMIT` is removed |
| M204 | mm/s² (`P` print, `T` travel) | no — engine `M204` lines are removed |
| M205 | jerk mm/s (Marlin-compatible; 3.4 shares the M566 limit set) | no |
| M566 | jerk mm/min | no — factory jerk stays |
| M572 | pressure advance in seconds, `D` selects the extruder | no — factory 0.02 s on D0 stays; material PA 0.05 is not written over it |
| M106 | `P` fan index (default 0), `S` 0–255 or 0–1 | yes — rewritten to `M106 P0` |
| M107 | fan off | no — part fan off is `M106 P0 S0`, so Fan 3 is left to `homeall.g` |
| M73 | `R` remaining minutes; `P` ignored by RRF | yes — passed through; Orca's `R` is already minutes |
| M562 | clear a heater fault | no |
| M567 | tool mix ratios | no |

Also removed from the body: `PRINT_START`, `PRINT_END`, `SET_PRESSURE_ADVANCE`, `SET_GCODE_OFFSET`, `SET_VELOCITY_LIMIT`, `BED_MESH_CLEAR`, `FMS_on` / `FMS_off`, any other non-G/M/T word, `M563`, `M584`, `M92`, and tool-change `T` lines. Start is the only `T0`. `M104` / `M109` / `M140` / `M190` in the body are kept.

## Apex V2 golden result

`tests/test_apex_v2_golden.py` runs `git show 97f117af:<path>` against the working tree for the Apex generator, the locked ApexCore profile, the ApexLight chain, the placement helpers, and the IdeaFormer machine, process, and filament JSON. Those files match main. `maybe_adapt` on Vertex Apex V2 returns the same string object, and `run_prepared_slice` with the printer omitted returns the engine bytes unchanged, including `PRINT_START`.

`python3 -m unittest tests.test_podoprinter_sole tests.test_apex_v2_golden` — 27 tests, OK, against main `97f117af1c48e94cf9403e0ee113abe0391ceed0`. GitHub Actions remains the full check. `server/app.py` and `server/jobs.py` are the request gate and are not in the golden file list; the identity test covers the hook.

## Confirmed hardware

Kendon, 2026-12-03: belt angle 45°, nozzle 1.2 mm, filament 1.75 mm, belt width 150 mm, print center X75. `G32` is the factory calibration. `bed.g` calls `G28`, probes at X10 and X150, applies `M556`, sets `G92 Y{axis min}`, then `G1 Y10` and `G1 Z10`.

## Still untested on hardware

- A physical print, homing, calibration, and ejection on the Duet.
- Whether Fan 0 is wired as the part fan (`M950` was not in the verbatim macros).
- Factory `M203`, `M201`, `M566`, and `M572 D0 S0.02` are left in force and were not read back from `config.g`.
- The end retract of 1.0 mm is a shutdown retract. ApexLight's print retraction stays 0.
- Full Orca gyroid, the ApexLight inner wall, and gap fill. The review files are one outer wall of the placed mesh.
- Automatic filament switching. The switch macros are not in the verbatim drop.

## Factory macro dependencies

Must-inspect before any print. The slicer does not modify these files. A proposal to make the filament macros material-aware is in [podoprinter-filament-macros.md](podoprinter-filament-macros.md).

`homeall.g`, `bed.g`, `config.g`, `trigger2.g`–`trigger7.g`, `pause.g`, `resume.g`, `filament-error.g`, `filaments/Left/{load,unload,config}.g`, `filaments/Right/{load,unload,config}.g`.

Factory drives, recorded and not emitted: E0 drv 0.3 printhead, E1 drv 0.5 left feeder, E2 drv 0.4 right feeder. Mix ratios left in the factory macros: 1:1:0 left, 1:0:1 right, 0:1:0 and 0:0:1 feed-only.

## Nozzle math

Apex line width on the 1.0 mm nozzle is 1.0 mm. This nozzle is 1.2 mm, so every line width, including infill, is 1.2 mm. Layer height is not scaled. ApexLight flow stays 0.72. The 2.0 mm factory infill guess is not applied. ApexCore does not receive the foaming flow.

Filament area is `pi * (1.75 / 2)^2`. The table is the earlier volumetric estimate (ApexCore at layer 0.42 mm, E taken as the Cura value times 1.2). The test files are a real slice. The production chain uses layer height 0.46 mm for both materials, and the slicer computes E. Measured outer E/mm is 0.23037 for ApexCore and 0.23148 for ApexLight.

| | ApexCore | ApexLight |
| --- | --- | --- |
| nozzle / belt | 225 °C / 0 °C | 260 °C / 0 °C |
| layer height | 0.42 mm | 0.46 mm |
| belt step `height / sin(45°)` | 0.594 mm | 0.651 mm |
| outer E/mm at 1.0 mm width | 0.1859 | 0.1919 |
| outer E/mm at 1.2 mm width | 0.22308 | 0.23028 |
| outer speed | 35 mm/s (`F2100`) | 26 mm/s (`F1560`) |

Machine coordinates of a placed point: `X = model X`, `Y = model Z / sin(45°)`, `Z = model Y`. Within a station Z is constant. The next station increases Z by the belt step.

## 1.2 mm reslice

The production Apex V2 nozzle is **1.0 mm**. `Vertex Apex V2 1.0 nozzle.json` and `fdm_process_apex_insole_common.json` stay at 1.0 mm line widths. Those files are in the Apex V2 golden list and are not edited.

PodoPrinter SOLE is a confirmed **1.2 mm** nozzle. `server/printers/profiles/podoprinter_apex_core.json` and `podoprinter_apex_light.json` set the nozzle and every line width (default, initial, outer, inner, infill, solid, top) to 1.2 mm. The width wrapper applies that overlay to the flattened settings the production chain is about to hand to orca-slicer, and only when the printer is PodoPrinter. Flow ratios, layer height, speeds, temperatures, retraction, wall count, gyroid, and the 26% medium infill density stay on the production chain. The slicer computes E. ApexLight keeps filament flow 0.72. ApexCore does not receive foaming parameters. No leader block is added; the file is the placed input STL.

`scripts/emit_podoprinter_samples.py` runs that path on `validation/test_models/orthocad_sample_top_insole.stl`, one insole per file.

## Review files

`experiments/podoprinter/build_test_gcode.py` places `validation/test_models/orthocad_sample_top_insole.stl` (left, toe-first, X center 75, no scale) and writes one outer wall per belt station. These files are not a production slice and are not a test print. They were left in place so the dialect checks still have an input. They were not replaced.

| | ApexCore | ApexLight |
| --- | --- | --- |
| file | `ApexCore_PodoPrinter_Test_L.gcode` | `ApexLight_PodoPrinter_Test_L.gcode` |
| sha256 | `79c36ce2fd636777430b1d7a20632ce1351403d1164454cc0a13828a80aef3ff` | `9bca43daa86b61a3cc9064cff8e25401a75127a589db15bec56728086806797f` |
| stations | 458 | 418 |
| time estimate | 38m 45s | 47m 36s |
| filament | 18106.28 mm | 17064.66 mm |
| X / Y | 28.65–121.35 mm, center 75; Y 0–35.709 mm | same |
| belt length / advance | 273.104 mm / 293.104 mm | 273.104 mm / 293.104 mm |
| oriented size | X 92.695 mm, belt 273.104 mm, thickness 25.24 mm, center X75 | same |

`scripts/validate_podoprinter_gcode.py` checks the golden sources, the tenant rejection, and both files.

## Temperature lines in the verbatim macros

`bed.g` has no heater setpoint and no `270`. `homeall.g` has no heater setpoint and no `270`. The lines that do mention temperature are fan commands:

| File | Line | Text |
| --- | --- | --- |
| homeall.g | 3 | `M107` fan off |
| homeall.g | 4 | `M106 P3 T5 S255` lights on, thermostatic threshold 5 °C |
| homeall.g | 186 | `M106 P3 T50 H1` Fan 3 thermostatic at 50 °C on heater 1 |

`T50` does not set the heater. It turns the light fan on when heater 1 is above 50 °C. The slicer never emits `M106 P3`.

The 270 °C nozzle and 50–60 °C belt values named in the earlier filament-switch description are not in these two files. `config.g`, `trigger2.g`–`trigger7.g`, `pause.g`, `resume.g`, `filament-error.g`, and `filaments/Left|Right/{load,unload,config}.g` were not in this verbatim drop, so automatic filament switching is not approved. The proposed fix is unchanged and is docs only: at the start of each of those macros, save `heat.heaters[n].active` into `global` variables (heater indexes from `M950` in `config.g`), and restore them with `M104`/`M109` and `M140`/`M190` before `M24`. Do not edit the macros from the slicer, and do not emit `M567`.

## Physical validation checklist

Out of scope for this change. Required before a print:

1. Confirm Fan 0 is the part fan, and read factory `M201`, `M203`, `M566`, and `M572 D0 S0.02` from `config.g`.
2. Run `G32` once from the file and confirm the nozzle is at the material temperature afterward, Y is near 10, and the first travel does not rewind the belt.
3. Upload one insole per file through Duet Web Control. Keep L and R as separate files. Leave factory macros as they are.
4. Confirm the file contains no `M567`, no `M562`, no `G28`, and no Klipper command, and that X stays in 0–150 and Y stays in −2–100.
5. Confirm belt ejection is model length + 20 mm.
6. Confirm the extruder is never commanded above 10 mm/s of filament.
7. Run the factory runout, pause, and resume path only after the switch macros preserve the active material temperatures.
8. An oversize insole must fail in the API with `Geometry is not scaled.`

## Test files

`experiments/podoprinter/test-output/` holds one production-chain slice of `orthocad_sample_top_insole.stl` per material. The belt prep names the mesh `model_belt270.stl`. That is the placed insole, not a second object and not a leader. The older outline-only files under `experiments/podoprinter/` are unchanged and are still not a test print.

| | ApexCore | ApexLight |
| --- | --- | --- |
| file | `PodoPrinter_ApexCore_test.gcode` | `PodoPrinter_ApexLight_test.gcode` |
| sha256 | `a81976b2622dcc629e8f290f64a298f05944878e668454527a4e76dfcaba0184` | `f52aa9661ae4ec021d8cbb02de27bae84b5af040e55dec0c83ad339d31a1f5ab` |
| layers | 439 | 439 |
| X | 29.395–120.605 mm, center 75.000 | 29.385–120.615 mm, center 75.000 |
| Y | 0–39.437 mm | 0–39.432 mm |
| belt angle | 45° | 45° |
| temps | nozzle 225 °C, belt 0 °C | nozzle 260 °C, belt 0 °C |
| part fan | `M106 P0 S127` (50%) after G32 | ramp on P0 to S89.2 (35%) |
| outer E/mm | 0.23037 (1.24× Cura 0.1859) | 0.23148 (1.21× Cura 0.1919) |
| infill E/mm | 0.24045 | 0.25034 (1.22× Cura 0.2054) |
| infill / wall filament | 4458 mm / 26026 mm | 3563 mm / 25844 mm |
| filament | 30497 mm, 88.76 g at 1.21 g/cc | 29409 mm, 85.59 g at 1.21 g/cc |

Wall filament is outer plus inner. Both files have gyroid sparse infill, so they are not outline-only. E was not scaled by hand. ApexLight's ratios sit on 1.2 because its production E/mm targets are the Cura numbers. ApexCore's chain is calibrated near 0.18 E/mm at 1.0 mm width, so its outer 0.230 is about 1.2× that chain, and 1.24× the older Cura 0.1859 figure.

## Flow 115% and 18 mm/s walls

Kendon, 3 Dec 2026: a new file at 115%, and drop the speed. The 1.2 mm test files above stay byte-identical (`a81976b2`, `f52aa966`). The new files are the same STL on the same chain.

`print_flow_ratio` is `1.15` on both PodoPrinter process profiles. The slicer still computes the base extrusion at the production filament flow (ApexCore 1.03, ApexLight 0.72). The dialect then multiplies positive extrusion by 1.15. ApexCore's forefoot match rewrites bead E from width, so putting 1.15 into the slicer preset dropped the toe off 1.15; applying it after the chain keeps every feature, including the toe, at 1.15× the previous file. There is no `M221` and no `M567`.

Outer wall, inner wall, sparse infill, internal solid infill, gap infill, and top surface are 18 mm/s in the slicer. Outer wall and those infill speeds were 26 mm/s, so infill drops by 18/26. Inner wall was 42 mm/s. A move whose volumetric rate would exceed 14 mm³/s after the 1.15 multiplier is given a lower F. First-layer speed, travel, temperatures, layer height, 1.2 mm widths, fan, `G32`, and the absence of `G28` stay as they were. No leader is added. Belt-surface outer walls that the ApexLight post-process holds at 20 mm/s (`F1200`) stay at 20 mm/s.

| | ApexCore | ApexLight |
| --- | --- | --- |
| file | `PodoPrinter_ApexCore_flow115.gcode` | `PodoPrinter_ApexLight_flow115.gcode` |
| sha256 | `c88473597a9c788ab269df278dbd76226ffa75008698c8785d183a6fcc261de1` | `d5bac7ab87b78cb69537ff59099bb9b45958970d9adf6c88c630c45de31837b3` |
| E/mm vs previous file | outer 1.150, inner 1.150, infill 1.150 | outer 1.150, inner 1.150, infill 1.150 |
| wall feed | outer mean 17.95 mm/s, 96% at 18; inner mean 17.89 mm/s, 91% at 18 | outer mean 18.11 mm/s, 91% at 18 and 7% at 20; inner mean 17.94 mm/s, 95% at 18 |
| infill feed | mean 19.02 mm/s, max volumetric 14.00 mm³/s | 18 mm/s, max volumetric 12.97 mm³/s |
| estimated time | 2h 4m 51s (was 1h 18m 35s) | 2h 5m 7s (was 1h 18m 47s) |

## V2 match, nozzle scale only

Kendon, 3 Dec 2026, 5:21 PM: print exactly like a V2, with only the adjustments the nozzle needs. The 115% flow and the 18 mm/s speeds are undone. The files above stay byte-identical.

V2 production is a 1.0 mm nozzle, 1.0 mm line widths, and 0.46 mm layer height, so height/width is 0.46. The PodoPrinter nozzle is 1.2 mm, so every line width is 1.2 mm and layer height, first layer height, and initial layer print height are 0.552 mm. The belt step is 0.552 × √2 = 0.780646 mm. A 1.0 mm Cura layer on a 1.2 mm line would be height/width 0.83, which is a different bead from V2, so the V2 ratio wins.

Speeds, gyroid at 26%, two walls, temperatures, fan, retraction, bed off, and the V2 filament flows (ApexCore 1.03, ApexLight 0.72, print flow 1) are the production chain's. Extrusion is the slicer's width × height × that flow. No extra multiplier, no M221, no M567. Start is still one G32 and no G28. The slicer does not add a leader.

Resolved config against the previous 1.2 mm files (those already had V2 speeds, gyroid 26%, two walls, temperatures, fan, retraction, and filament flow) changes only the three height keys, plus the derived layer count, time, and filament totals.

| setting | V2 | PodoPrinter | reason |
| --- | --- | --- | --- |
| nozzle diameter | 1.0 mm | 1.2 mm | nozzle |
| line width, initial layer, outer wall, inner wall, sparse infill, internal solid infill, top surface | 1.0 mm | 1.2 mm | nozzle |
| layer height | 0.46 mm | 0.552 mm | 0.46 × 1.2 keeps height/width at 0.46 |
| first layer height | 0.460 mm | 0.552 mm | same ratio |
| initial layer print height | 0.46 mm | 0.552 mm | same ratio |
| belt virtual-Z step | 0.650538 mm | 0.780646 mm | 45° step is layer height × √2 |

| | ApexCore | ApexLight |
| --- | --- | --- |
| file | `PodoPrinter_ApexCore_v2match.gcode` | `PodoPrinter_ApexLight_v2match.gcode` |
| sha256 | `0b849279e78530a45c08b84e1df2ad9957ca3e0b631b2f22d92a5882898a62cf` | `b4b6dc8fe755e36852102e2eea72a822c79a7689455898902ae05dc0c79c964d` |
| layers | 367 | 367 |
| estimated time | 1h 6m 8s (was 1h 18m 35s at 0.46 mm) | 1h 6m 13s (was 1h 18m 47s at 0.46 mm) |
| outer E/mm | 0.26344 (1.144× the 0.46 mm file) | 0.27279 (1.178×) |
| inner E/mm | 0.28123 (1.177×) | 0.24914 (1.178×) |
| infill E/mm | 0.25336 (1.054×) | 0.29431 (1.176×) |
| outer feed | mean 25.06 mm/s, 75% at 26, 11% at 20 | mean 25.91 mm/s, 98% at 26, 1% at 20 |
| inner feed | mean 35.49 mm/s | mean 39.01 mm/s, 17% still at 42 |
| infill feed | mean 31.55 mm/s, 71% at 26 | 26 mm/s |

ApexLight scales together. ApexCore layers 166 and above scale the same way (about 1.178×). ApexCore layers 1–165 still go through the production forefoot match, which this change does not edit. In that band the outer bead is 1.07× the 0.46 mm file and the infill bead is 0.78×, on a longer infill path. Profile speeds stay 26 / 42 / 26 mm/s. The thicker bead makes the existing chain lower some inner-wall feeds so the volumetric rate stays near the 0.46 mm file.

## Handoff

Done:

- Apex V2 sources match `97f117af1c48e94cf9403e0ee113abe0391ceed0` (golden test). Shared nozzle and line widths stay 1.0 mm.
- PodoPrinter SOLE stays internal. A tenant key is HTTP 403.
- Process profiles set nozzle and every line width to 1.2 mm. The production chain slices the insole, then the dialect emits G32 once, no G28, temperatures again, and G92 Z0.
- ApexLight keeps flow 0.72 and its fan ramp. ApexCore has no foaming parameters. The slicer header records 1.20 mm widths.
- The part fan from the engine preamble is emitted on Fan 0 after G32. ApexCore is S127. ApexLight ramps to S89.2.
- Test files are under `experiments/podoprinter/test-output/`.
- The current profiles are the V2 chain plus the 1.2 mm nozzle: line widths 1.2 mm and layer height 0.552 mm. The 1.2 mm files `a81976b2` and `f52aa966`, and the 115% files `c8847359` and `d5bac7ab`, stay unchanged. No `M221`, no `M567`, no leader.

Open:

- A physical print. Nothing was sent to the Duet.
- Filament-switch macros that the proposal says hardcode 270 °C. They are not in the verbatim drop (`bed.g` and `homeall.g` set no heater).
- The outline files `79c36ce2` and `9bca43da` are still on the branch. They are not a test print.
- Hardness here is the production chain's medium 26% gyroid. The 95a API id would ask for Soft 20% if the HTTP handler filled that override. This slice did not.

Decisions:

- Kendon, 3 Dec 2026: the PodoPrinter nozzle is 1.2 mm, so line widths are 1.2 mm. Do not reuse the 1.0 mm production toolpath.
- Do not edit the Apex V2 profiles. The overlay is applied only on the PodoPrinter path.
- Do not hand-scale E. The slicer computes it from the new width and the production flow ratios.
- Do not add a leader. Slice the input STL only.
- `M107` is not emitted. Part-fan off is `M106 P0 S0`. Fan 3 stays with `homeall.g`.
- Draft PR #67 stays a draft. Nothing was merged, deployed, or sent to a printer.

Untested on hardware: a print, `G32` on the Duet, whether Fan 0 is the part fan, factory motion limits in `config.g`, and filament switching.
