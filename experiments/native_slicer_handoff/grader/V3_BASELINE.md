# V3 empirical baseline method

Direction: Kendon t2916u. The physically printed and approved ramp V3 is the manufacturing reference. The independent grader compares candidates to V3. The contact ribbon model stays unverified; it reports **additional mechanical risk**, not absolute accept/reject when V3 already exhibits the same contact.

## Reference file

| Item | Value |
| --- | --- |
| Path | `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode` |
| SHA-256 | `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa` |
| Status | Empirical baseline only. Do not edit. |

## Manufacturing floors (unchanged)

These floors were justified against V3 coupon metrics (`0.6896` mm median adjacent overlap, `0.9674` positive fraction) and are not lowered:

| Row | Floor |
| --- | --- |
| WALL-OVERLAP | `0.230 ± 0.020` mm |
| GYROID-ANCHOR | `0.230 ± 0.020` mm |
| GYROID-ADJACENT-MEDIAN | ≥ `0.650` mm |
| GYROID-ADJACENT-FRACTION | ≥ `0.940` |

**Gyroid improvement guard** from the last graded Phase 1 candidate (`38f59a1`, not re-graded in this pass): when a PM supplies a new candidate hash, fail regression below median **`0.717238` mm** or fraction **`0.993860`** while keeping the floors above.

Adjacent minimum is **reported only** (not a floor).

## Surface

V3 measured **top 0, side 0** (belt hits only). A candidate **fails** `SURFACE-TOP-SIDE` only when it has **more** top or side intersections than V3. Closest-wall-only and draw-order heuristics are recorded but **do not** clear a hit V3 does not have.

The eight top hits on `38f59a1` (layers 2–5 lift/return at X=140 before that layer's wall) are the canonical example of **additional** surface risk versus V3.

## Clearance (unverified model, relative to V3)

The grader still measures `CLEARANCE-SWEPT` and `CLEARANCE-DELTA` with the same ribbon and 1.0 mm nozzle disk as before. The **0.050 mm** floor is unchanged and is **not** retuned to hide V3.

**Manufacturing verdict:**

- Compare each summary metric to the cached V3 clearance report.
- Tag: **same as V3**, **less than V3**, or **additional risk versus V3**.
- **FAIL** only on **additional risk** (e.g. longer return disk path than V3's `0.000` mm return contact, coordinated Y lift when V3 uses bare Z, more same-layer interior contact, worse belt retrace, higher center contact than V3's `0.276–0.455` mm envelope, rejected chord center range `0.430–1.011` mm).
- **PASS** when contact matches or is below V3, even though the absolute model still records contact above `0.050` mm (as on V3).

V3 graded against itself: clearance rows **PASS**; raw model status remains FAIL internally for reporting.

**Not clearance:** forced production `R3`/`R7`/`R11`/`R8` results (see `R3_HISTORY.md`).

## Layer transitions (`LAYER-TRANSITIONS-VS-V3`)

For each of the **145** beaded layer changes, the grader compares the file's advance to V3's pattern:

- V3: `G1 X140.000 Y0.090 F12000` then `G1 Z{height} F600` at the belt-center seam; **no X/Y on the Z line**.
- Additional mechanical risk: any advance that is **not** bare `G1 Z F600` at `(140.000, 0.090)` — e.g. coordinated `G1 Y… Z…` plus `G1 Y0.090` return on `38f59a1`.

The row lists counts and the first differing lines when present.

## Production CLI vs experimental header

Two different executables:

1. **`validation/belt_gcode_gate.py`** on the file (never `--upload` in the grader). **`SLICER-SKIP` with exit 0 is a grader FAIL** (`CLI-RULES`): it is not a pass and must not be counted as clearance.
2. **`SLICER-HEADER`**: detected slicer name from the header is a **reported fact**, not a manufacturing pass/fail of the ramp geometry. Unknown/experimental headers do not by themselves fail manufacturing equivalence.

The gate is **not** changed to recognize the native slicer header.

## Overall manufacturing equivalence

`overall()` **ignores** informational rows (`SLICER-HEADER`, `R3-FORCED-GATE`, minimum reported, determinism).

Otherwise **FAIL** if any manufacturing, surface-regression, clearance **additional-risk**, layer-transition, gyroid-regression, flow, seam, or unsupported row fails.

**Nothing in this method authorizes printing** a candidate. Phase 2 and physical testing are outside this document.

## Last graded candidate (not re-run here)

| Commit | SHA-256 | Note |
| --- | --- | --- |
| `38f59a1` | `ded7b7f3…` | Grade recorded in `PHASE1_CANDIDATE_GRADE.md` under the **previous** absolute-clearance method. Re-interpret that grade using this document: manufacturing gyroid improved versus V3; **additional risk** versus V3 on return disk, coordinated Y lift, layer transitions, and eight top hits; production CLI still `SLICER-SKIP`. |

Do **not** grade a new file until the PM sends commit and SHA-256.

## Proof

`python3 experiments/native_slicer_handoff/grader/prove_phase1_grader.py`:

- Five required rejections still fail (chord **additional risk** vs V3, production `SLICER-SKIP`, two surface controls, weak gyroid).
- V3 manufacturing rows pass; V3 clearance vs self passes; forced **R3 still fails** on V3 bare-Z advances.
- Gate sha256 unchanged: `a7e0a5e9c3763b14ec26ff5da4289f313dd7654f8f835763586f44379e1bc995`.