# ApexLight core toolpath t3025 (experimental)

Draft. Not for production print. Same proven ApexCore pass chain as t3014 with ApexLight foaming material values only.

## Output

- `ApexLight_Single_Insole_CoreToolpath_t3025.gcode`
- sha256 in `ApexLight_Single_Insole_CoreToolpath_t3025.gcode.sha256`
- Runner: `engine/run_apexlight_core_toolpath_t3025.py`

## Baseline geometry (t2962 lineage)

The t2962 interior-travel baseline came from `ApexCore_Single_Insole_Gyroid_Test.gcode` (sha `59885df7…`), not from live `run_apex_core` output. That file keeps the gap beads required by `rewrite_travels.py`.

A production `run_apex_core` foam slice was also recorded (`ApexLight_Single_Insole_CoreFoam_base_t3025.gcode`, sha `8c99ce5d…`) with `VS_CORE_FOAM_SLICE=1` and 26% sparse infill. It does not reproduce Gyroid gap-bead geometry; toolpath identity stays on the Gyroid reference copy (`ApexLight_Single_Insole_CoreFoam_geometric_t3025.gcode`).

## Pass chain

1. Interior travel: `rewrite_travels` on geometric base → `ApexLight_Single_Insole_CoreFoam_InteriorTravel_t3025.gcode` (sha matches t2962 `be4b2941…`).
2. `continuous_walls` with `require_closed_wall_loops=True`: 690 loops, 0 split contours, 0 unrouted.
3. t3003 / t3014 comb (same as ApexCore). Pre-foam toolpath sha matches t3014 `1e5a8f26…`.
4. Post-pass foam material: nozzle 260 °C, fan caps, relative E scaled by `0.72/1.03`.

## Proofs

- ApexCore t3014 reproduction: `run_apexlight_core_toolpath_t3025.py --verify-only`
- Comb gate: `prove_comb_t3014.py` (base = interior t3025, output = pre-foam chain equals t3014)
- Settings table: `apexlight_core_toolpath_t3025_settings.json`

## ApexCore unchanged

Default ApexCore lock and t3014 fixture sha are untouched. Foam overrides are gated on `VS_CORE_FOAM_SLICE=1` / `foam_material=True` only.