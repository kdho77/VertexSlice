# ApexLight inside travel t3018

Same test mesh and travel-pass method as ApexCore t3003/t3014. Production slice first; then `comb_travel.rewrite_text` (inside innermost perimeter, no detour cap), then `rewrite_listed` on every travel t3003 left as “no inside path” (0.5 mm heel arc per `pp_d.py`).

Do not merge. Do not print until reviewed.

## Inputs

| Item | Value |
| --- | --- |
| STL | `/tmp/vertexslice-native-references/ApexCore_Single_Insole.stl` (from `extract_references.py`; repo bundle, sha256 `8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649`) |
| Chain | `server.chains.apex_light.run_apex_light` → `finalize_apex_light` → `fill_forefoot_hollow` (same as deployed server) |
| Slice command | `ORCA_SLICER_BIN=…/orca-slicer ORCA_RESOURCES=…/resources PYTHONPATH=… python3 experiments/native_slicer_handoff/engine/run_apexlight_inside_travel_t3018.py` |

## Outputs

| File | sha256 |
| --- | --- |
| `ApexLight_Single_Insole_base_t3018.gcode` | `383dafe67c3c5d4752236b3a2c68a03fce83b5a33f8f16d4f5ec0c0b3bb557f9` |
| `ApexLight_Single_Insole_InsideTravel_t3018.gcode` | `30033c5816f14d1bd269238058a2bb77e503efcfe2968e48b12da310f25886ea` |

Slice time for base: ~166 s on this worker.

## Travel metrics (gate: `prove_comb_t3014.py`)

| Band | Outer crossings | Inner crossings | Outside mm | Rides >2 mm |
| --- | ---: | ---: | ---: | ---: |
| All layers, base | 47 | 515 | 39.137 | 480 |
| All layers, output | 0 | 9 | 2.875 | 6 |
| Layers 0–172, base | 14 | 216 | 1.768 | 152 |
| Layers 0–172, output | 0 | 1 | 2.875 | 0 |
| Layers 173–348, base | 33 | 299 | 37.369 | 328 |
| Layers 173–348, output | 0 | 8 | 0.0 | 6 |

t3003 rerouted 1092 chains; 584 chains still had no inside path. t3014 heel-route rewrote 274 of those; 307 heel routes could not be built (left as in t3003).

Per-layer detail: `comb_travel_apexlight_t3018_report.json`. t3003/t3014 pass logs: `comb_travel_apexlight_t3003_report.json`, `comb_travel_apexlight_t3014_report.json`.

## Previews

Base on the left, inside-travel output on the right (`preview_apexlight_t3018/`):

- `layer_288.png`
- `layer_336.png`
- `layer_338.png`
- `layer_339.png` (last layers with closed outer-wall loops in this file; 340+ are gap-fill-only heel tip)

## Rule compliance

Checked with `prove_comb_t3014.py` (skeleton with non-extruding XY travels removed):

- Extrusions, gap fill, infill, speeds, temps, fan, retraction, seams, and layer-change Z lines: unchanged.
- No new retracts or Z hops.
- Only travel polylines differ between base and output.

## Notes vs ApexCore t3014

ApexCore t3014 reached 0/0/0/0 on the gate table. This ApexLight file still shows 9 inner crossings and 6 rides after both passes, and 584 “no inside path” rows (vs 25 on the Core continuous-walls fixture). That is a geometry/profile difference, not a change to the pass algorithm.