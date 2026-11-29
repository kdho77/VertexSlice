# R3 history and V3 bare-Z layer advances

This note records why `R3-NO-Z-ONLY` exists in the production gate, what the module says about the v7–v11 belt-travel fixes, and whether that rule's *stated* purpose applies to the exact layer-change motion in the physically approved V3 ramp. The gate file was not edited. R3 was not disabled.

## What the gate says

The module docstring states that every check comes from physical failures:

```7:11:validation/belt_gcode_gate.py
- v7 crash:  Split Z/XY travel → nozzle descended through model
- v9 crash:  Z_mach oscillated within layer (no inclined Z on travel)
- v10 issue: Z on every travel move (redundant, differs from IdeaMaker)
- v11 fix:   Z set once per layer (combined XYZ), then XY-only → matches IdeaMaker
```

The threshold for R3 is fixed at zero allowed Z-only moves:

```33:33:validation/belt_gcode_gate.py
MAX_Z_ONLY_MOVES = 0         # Z-only moves = belt moves without nozzle = crash
```

R3 itself is implemented as:

```358:367:validation/belt_gcode_gate.py
    def check_no_z_only(self):
        """R3: No Z-only moves (belt advancing without nozzle = crash risk)."""
        if not self.z_only_moves:
            self.ok("R3-NO-Z-ONLY", "No Z-only moves (no bare belt advances)")
        else:
            first = self.z_only_moves[0]
            self.fail("R3-NO-Z-ONLY",
                      f"{len(self.z_only_moves)} Z-only moves (belt advances without nozzle). "
                      f"First at line {first[0]}: {first[1]}. "
                      f"This caused the v7 crash — use combined XYZ for layer change.")
```

Related rules in the same file encode the v10/v11 story without replacing R3:

- **R4** (`check_z_per_layer`): at most a few G1 lines with Z per layer; failure text cites the v10 issue (Z on every travel).
- **R5** (`check_no_extrusion_z`): extrusion must not carry Z.
- The v11 *intent* in the docstring is "Z set once per layer (combined XYZ), then XY-only."

So the historical arc is: **v7** split Z and XY in a way that let the nozzle descend through material; **v9** Z oscillation within a layer; **v10** too many Z-bearing travels; **v11** prefer one combined XYZ layer step then XY-only inside the layer. **R3** is the strictest leg: it still flags any **travel** that changes only Z (no X, no Y, no E on that line) as a "belt advance without the nozzle" crash risk and explicitly tells the author to use combined XYZ.

The parser records such a move here:

```246:247:validation/belt_gcode_gate.py
                if has_z and not has_x and not has_y and not has_e:
                    self.z_only_moves.append((lineno, raw))
```

## Git history (read-only)

The current `belt_gcode_gate.py` in this repository traces to commit `f0f62b4561` ("Harness + gate: fix simulate pipeline and model-space support"), which already contained the v7–v11 docstring block and `MAX_Z_ONLY_MOVES = 0`. Later commits (`11dac0686c` OrcaBelt header, `911157ef2d` R11 parity, `1d6ad2816b` IR3 V2 verification) extended parsing and R11; they did not remove or relax R3.

## V3's exact printed advance

File: `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode`  
SHA-256: `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa` (unchanged)

**Layer 1** (after approach):

```42:43:experiments/native_slicer_handoff/references/approved_ramp_v3.gcode
G1 X140.000 Y0.090 F12000
G1 Z0.651 F600
```

**Typical later layer change** (already at belt-center seam; no X/Y on the Z line):

```58:59:experiments/native_slicer_handoff/references/approved_ramp_v3.gcode
G1 E-0.5 F1800
G1 Z1.301 F600
```

There are **145** such bare `G1 Z… F600` advances through the model layers, all at Y = 0.090 and X = 140.000 (modal), with **no X and no Y word on the Z command**.

## Does R3's stated purpose apply to V3?

**As written in the gate today, yes — the rule fires on V3.**

When the production validator is run on the file in memory with `slicer` forced to `orcaslicer` so rules actually execute (the grader does this read-only), the parser collects **145** `z_only_moves`. The first failure example is line 59: `G1 Z1.301 F600`. **`R3-NO-Z-ONLY` fails.**

That is consistent with the rule text:

| R3 claim | V3 motion |
| --- | --- |
| "Z-only moves" | Each layer change travel is Z-only on the G1 line. |
| "Belt advances without nozzle" | Z file axis is belt travel on the IR3; the line advances Z with no simultaneous X/Y. |
| "This caused the v7 crash — use combined XYZ" | V3 does **not** use combined XYZ on the layer line; it uses bare Z at the seam after XY positioning. |

**Tension with v11 docstring:** The header comment describes IdeaMaker-style **combined XYZ once per layer**. V3 instead matches a pattern the grader now treats as the **empirical baseline**: `G1 X140.000 Y0.090` (first layer and implicit modal position), then **`G1 Z{layer} F600`** only. That pattern is what physically printed.

**Tension with v7 narrative:** v7 was **split** Z/XY travel that let the nozzle drop through the part. V3 separates approach (`G1 X140 Y0.090`) from Z, but the Z line itself is still classified as Z-only by the same parser that implements R3. The rule does not distinguish "bare Z at the belt-center seam after approach" from "bare Z that caused v7."

## Decision left to Kendon (gate not changed here)

1. **R3 is not disabled** and must not be silently skipped in production. Experimental native slicer files still hit `SLICER-SKIP` on the CLI when the header is unknown; that is reported separately and is **not** treated as manufacturing clearance.

2. **V3 is the empirical manufacturing baseline** for the independent grader. Contact measured under the unverified ribbon/nozzle model is reported **versus V3**, not as an automatic reject when V3 already shows the same contact.

3. **If the gate's literal R3 must eventually agree with the approved print**, that is a **production gate policy change** (wording, detection, or carve-out for seam bare-Z advances), not something this grader branch does. Reasonable options for a future gate revision (listed for the PM only; **not implemented**):
   - Allow one Z-only travel per layer when position is at the belt-center seam and Z increases monotonically.
   - Reconcile R3 text with v11 so "combined XYZ" and documented IdeaMaker parity do not contradict the approved V3 file.
   - Keep R3 strict for Orca uploads but document an explicit waiver path for validated reference G-code.

4. Until printer validation ties the ribbon model to measured behavior, **clearance remains risk reporting**, not an absolute accept criterion.

## Forced R3 on V3 (read-only, not clearance)

Command pattern used inside the grader:

```text
GcodeValidator(..., text=v3).slicer = "orcaslicer"
validator.validate()  # read-only import of belt_gcode_gate.py
```

Result on V3: **`R3-NO-Z-ONLY` in the fail list** (145 moves). Other forced rules may warn (e.g. `R8-Z-STEP` on average Z step). **An R3 fail is not clearance** and does not override the V3 baseline method in `V3_BASELINE.md`.