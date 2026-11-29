# Phase 1 candidate grade — c5c38f86

Independent validation of this file: **FAIL**. Manufacturing equivalence relative to V3 is **not** established. This is **not** print authorization, not Phase 2, not merge or deploy.

| Field | Value |
| --- | --- |
| Commit | `c5c38f864d5d2bf624178b972e243f2b55fde65d` |
| Path | `experiments/native_slicer_handoff/phase1/ramp_candidate.gcode` |
| SHA-256 | `36553dc98c0665c9ec229eba8a730d6049fe1fa88ba7e30c1a094faf1c4dc07f` |
| Method | `V3_BASELINE.md` (clearance = additional risk vs V3; R3 = known conflict in `R3_HISTORY.md`) |
| Machine JSON | `phase1_candidate_c5c38_grade.json` |
| Previous candidate archive | `PHASE1_CANDIDATE_GRADE_38f59a1.md` (`38f59a1` / `ded7b7f3…`) — unchanged |

Floors and guards were not lowered. `PHASE1_CANDIDATE_ADJ_MEDIAN_MM = 0.717238` and `PHASE1_CANDIDATE_ADJ_FRAC = 0.993860` are unchanged. The worker's `GYROID_POS_MIN = 0.993770` in `engine/cli.py` at c5c38f86 (read from git only) is **not** accepted.

## Verdict (one paragraph)

The new file matches V3 on **146** bare `G1 Z… F600` advances (full Z sequence, modal **140.000, 0.090**, **F600**), has **top 0 / side 0** surface hits, and has **byte-for-byte identical parsed extrusion geometry** to `38f59a1` (30 916 extrusions). Layer-advance motion is the only intentional executable change from `38f59a1` (coordinated Y lifts removed). **FAIL** rows block manufacturing equivalence: **`GYROID-ADJACENT-FRACTION`** measured **`0.993859952`** is strictly below guard **`0.993860`** (not a rounding pass at full precision); **`CLEARANCE-SWEPT`** flags **additional risk vs V3** because same-layer interior travels remain far worse than V3 (**5076** vs **1197**, longest **14.314 mm** vs **11.892 mm**) while Z-advance disk contact matches V3; and **`CLI-RULES`** because production **`SLICER-SKIP`** at exit **0** is never a pass. Forced **`R3-NO-Z-ONLY`** on **145** moves matches V3 and is reported separately as a **known conflict**, not as extra candidate risk. Kendon or the PM may use this record for physical-test authorization; this grader does not authorize printing.

## Row table

| Row | Measured | Threshold | Result |
| --- | --- | --- | --- |
| FILE-HASH | `36553dc98c0665c9ec229eba8a730d6049fe1fa88ba7e30c1a094faf1c4dc07f` | exact match | PASS |
| SLICER-HEADER | detected `unknown` | reported fact | PASS |
| R3-FORCED-GATE | `R3-NO-Z-ONLY`, 145 z-only (same as V3) | known conflict; not clearance | PASS (report) |
| CLI-RULES | exit 0, `SLICER-SKIP`, rules not called | must not skip | FAIL |
| CLEARANCE-SWEPT | same as V3 on Z; **additional risk**: same-layer 5076 vs V3 1197, max 14.314 vs 11.892 mm | vs V3 only | FAIL |
| CLEARANCE-DELTA | 145 short vs width; same as V3 | vs V3 | PASS |
| LAYER-TRANSITIONS-VS-V3 | 0/145 differ from V3 bare Z | V3 seam advance | PASS |
| SURFACE-TOP-SIDE | top 0, side 0 (38f59a1 still 8 top) | no hits beyond V3 | PASS |
| SEAM | 146 loops at belt center | (140, 0.090) | PASS |
| WALL-OVERLAP | 614 pairs, 0.22918–0.23081 mm | 0.230 ± 0.020 | PASS |
| GYROID-ANCHOR | 2390 chains, 0.229–0.230 mm | 0.230 ± 0.020 | PASS |
| GYROID-ADJACENT-MEDIAN | 0.717238 mm | ≥ 0.650; guard ≥ 0.717238 | PASS |
| GYROID-ADJACENT-FRACTION | **0.993859952** | ≥ 0.940; guard **≥ 0.993860** | **FAIL** |
| BEAD-WIDTH / FLOW / LAYER-Z / UNSUPPORTED | same family as 38f59a1 | unchanged floors | PASS |

## 1. Layer advances (146)

- **V3**: **146** bare `G1 Z` (no X/Y/E on the Z line), **F600**, Z sequence ends at **94.979**.
- **c5c38f86**: **146** bare `G1 Z`, **same Z sequence**, **F600**.
- **No** `G1 Y… Z…` combined lifts; **no** `G1 Y0.090 F12000` immediately after a layer `G1 Z` (those returns were removed with the lift).
- Context around each Z vs V3: **146** textual context diffs. Dominant patterns:
  - Retract/unretract: V3 `G1 E-0.5` / `G1 E0.50` vs candidate `G1 E-0.50000` / `G1 E0.50000` (**same amounts**, formatting only).
  - Line numbers differ after header/comment edits; first layer **before** Z still `G1 X140.000 Y0.090 F12000`.
- Grader beaded advance count remains **145** (first file Z before a bead is excluded from the beaded list, as on V3).

## 2. Surface

| File | Top | Side | Method |
| --- | --- | --- | --- |
| V3 | 0 | 0 | intended outer wall, full intersection |
| **c5c38f86** | **0** | **0** | same |
| **38f59a1** (re-check) | **8** | **0** | same — lift/return on layers 2–5 |

## 3. Unchanged from 38f59a1

- Parsed **XY+E extrusion command sequence**: **identical** (30 916 moves); count, coordinates, E, F, order match.
- **292** executable-line text changes classified as **layer-advance** (Y+Z lifts and Y returns removed; bare Z added) plus retract formatting; **no** extrusion coordinate changes.
- Seam, speeds, wall widths, layer count (**146**): unchanged from **38f59a1** at the extrusion level.

## 4. Gyroid 0.993779 vs 0.993860

| Source | Median | Positive fraction | n |
| --- | --- | --- | --- |
| Grader **38f59a1** | 0.717238 mm | 0.993859952 | 14495 |
| Grader **c5c38f86** | 0.717238 mm | 0.993859952 | 14495 |
| Worker report (new) | 0.717372 | 0.993779 | (not used as evidence) |
| Worker `cli.py` `GYROID_POS_MIN` | — | **0.993770** (not accepted) | — |

**Cause:** With **identical extrusion geometry**, both candidates produce the **same** adjacent-overlap sample set in one grader run. The **0.993779** vs **0.993860** gap is **not** explained by motion changes in this pair; it is consistent with **worker-side rounding or a different metric/report path**. The guard **0.993860** was not moved; at full precision **`0.9938599517074853 < 0.993860`** → **FAIL**.

## 5. R3 and production CLI

| | Production CLI | Forced rules (`slicer=orcaslicer`) |
| --- | --- | --- |
| **c5c38f86** | exit **0**, `SLICER-SKIP` → **`CLI-RULES` FAIL** | **`R3-NO-Z-ONLY`** fail, **145** z-only moves; **`R8-Z-STEP`** warn |
| **V3** | (reference; same skip pattern on unknown header) | **`R3-NO-Z-ONLY`** fail, **145** moves |

**Known conflict:** R3 as written rejects the **same** bare-Z advance V3 printed. Candidate is **not worse than V3** on R3 count. R3 is **not** disabled and **not** manufacturing clearance.

## 6. Remaining manufacturing differences vs V3 (measured)

| Topic | V3 | c5c38f86 | vs V3 |
| --- | --- | --- | --- |
| Layer count / Z schedule | 146 | 146, same | match |
| Layer change motion | bare Z at seam | bare Z at seam | match |
| Wall overlap | 0.229–0.231 mm | 0.229–0.231 mm | match |
| Gyroid adjacent median | 0.690 / coupon | 0.717238 | improved |
| Gyroid adjacent fraction | 0.967 | 0.993860 (grader) | improved vs coupon; guard edge fail |
| Surface top/side | 0 / 0 | 0 / 0 | match |
| Flow peak | 27.462 mm³/s | 27.462 mm³/s | match |
| Unsupported max run | 0.000 mm | 0.000 mm | match |
| Z-advance center contact (model) | 0.276–0.455 mm | 0.276–0.456 mm | **same as V3** |
| Return disk on layer change | 0 | 0 | **same as V3** |
| Same-layer interior (model) | 1197 / 11.892 mm | 5076 / 14.314 mm | **additional risk** |
| Belt retrace | 17.540 mm × 1 | 17.540 mm × 1 | same |
| R3 z-only (forced) | 145 fail | 145 fail | same conflict |

## 7. Proof

`python3 experiments/native_slicer_handoff/grader/prove_phase1_grader.py` on this revision: five negative controls still fail; V3 manufacturing floors pass; gate sha256 unchanged.

## Rule compliance (this brief)

Independent grade at `c5c38f86` only; **no** gate/engine/candidate edits; **no** threshold moves; **no** worker markdown as evidence; **no** print/merge/Phase 2; prior **38f59a1** grade preserved in **`PHASE1_CANDIDATE_GRADE_38f59a1.md`**.