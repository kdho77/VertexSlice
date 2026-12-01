# ApexLight full new toolpath (t3023)

Production ApexLight slice, then the same pass chain as ApexCore t2962 → t3014. Do not merge or print until reviewed.

## Input

| Item | sha256 |
| --- | --- |
| `ApexLight_Single_Insole_base_t3018.gcode` | `383dafe67c3c5d4752236b3a2c68a03fce83b5a33f8f16d4f5ec0c0b3bb557f9` |

## Output

| File | sha256 |
| --- | --- |
| `ApexLight_Single_Insole_NewToolpath_t3023.gcode` | `274aeae3498170c27efa94f93ffe005ae64c978c44850aaf286d3bdce5f19473` |

## Command

```bash
PYTHONPATH=experiments/native_slicer_handoff/engine \
  python3 experiments/native_slicer_handoff/engine/run_apexlight_new_toolpath_t3023.py
```

Passes (in order): `continuous_walls.rewrite_text` (t2979, `require_closed_wall_loops=False` for split Orca wall chains), `comb_travel.rewrite_text` (t3003), `comb_travel.rewrite_listed` (t3014 heel list from t3003 unrouted). ApexCore defaults unchanged; reproduction check requires t3014 sha `1e5a8f266a83fceab811d4ece54542617239c1842aabaf2cf779f0966bb584d4`.

## continuous_walls on ApexLight

The production base has 13 wall contours split by travel (Orca classic walls). ApexCore refuses with default `require_closed_wall_loops=True`. t3023 sets `False`: extrusion is not reordered; routing uses the longest inner loop on each layer. No wall rotations were required (0).

Counts: 274 interior travels rerouted by continuous_walls; reports in `continuous_walls_apexlight_t3023_report.json`.

## Gate (`prove_comb_t3014.py`, base vs t3023)

| Band | Outer | Inner | Outside mm | Rides >2 mm |
| --- | ---: | ---: | ---: | ---: |
| All — base | 47 | 515 | 39.137 | 480 |
| All — output | 0 | 9 | 2.875 | 6 |
| Layers 0–172 — base | 14 | 216 | 1.768 | 152 |
| Layers 0–172 — output | 0 | 1 | 2.875 | 0 |
| Layers 173–348 — base | 33 | 299 | 37.369 | 328 |
| Layers 173–348 — output | 0 | 8 | 0.0 | 6 |

Skeleton match with non-extruding XY travels removed. Previews: `preview_apexlight_t3023/` (288, 336, 338, 339).