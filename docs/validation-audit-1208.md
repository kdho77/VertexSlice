# Production validation audit (2026-12-08)

Read-only inventory of every gate on the live export path at base commit `372ceee0df` (branch `cursor/pr82-comb-thin-deploy-1207`). Live container digest `d0c002ad` carries `native_orthotic.py` and `toolpath_opt.py` from `b801d85a`; this branch matches those engine files (`git diff b801d85a` is empty).

**Live path (production):** `POST /v1/slice` → `server/app.py` pre-checks → `server/jobs.py` worker → `server/slice_engine.py` → `server/chains/` with `VS_APEX_CORE_NATIVE=1` / `VERTEXSLICE_APEXLIGHT_NATIVE=1` and optimizer flags `VERTEXSLICE_WALL_SIMPLIFY`, `VERTEXSLICE_RETRACT_OPTIMIZE`, `VERTEXSLICE_MOTION_OPTIMIZE=1`. Native engine lives at `experiments/native_slicer_handoff/engine/native_orthotic.py` (image path `/app/experiments/...`).

**Measurements:** `tools/validation_audit_timing.py` on synthetic `validation/test_models/orthocad_sample_top_insole.stl` (74 940 triangles, OrthoCAD-shaped top insole ~300 mm class). One modifier 3MF built like `tests/test_apexcore_native.py` (20 % pad). Host: audit VM, 2026-12-08. Orca `check_gcode` timed separately on emitted native G-code (stage not run when native succeeds).

---

## Per-check inventory

Percent of **total slice time per foot** uses native chain totals: ApexCore **11.90 s**, ApexLight **12.98 s** (unless noted).

| ID | Check | Location | Why introduced | Wall time (s) | % of slice | Duplicates slicer work? | Realistic failures / fire history | Cheaper equivalent | Recommendation |
|----|-------|----------|----------------|---------------|------------|-------------------------|-----------------------------------|-------------------|----------------|
| H1 | API key | `server/app.py:63-67` | Service auth (pre-#20) | &lt;0.001 | ~0 | No | Invalid key → 401; no geometry signal | Edge auth only | **PRODUCTION** |
| H2 | Material id | `server/app.py:140-143` | Material registry | &lt;0.001 | ~0 | No | Unknown filament → 400 | — | **PRODUCTION** |
| H3 | Profile id | `server/app.py:145-147` | Profile registry | &lt;0.001 | ~0 | No | Bad profile → 400 | — | **PRODUCTION** |
| H4 | Upload size | `server/app.py:119-126` | DoS guard | &lt;0.01 | ~0 | No | &gt;50 MB → 413 | — | **PRODUCTION** |
| H5 | Tunable parse (walls, density, direction) | `server/app.py:151-155` via `slice_overrides` | #23 hardness / tunables | &lt;0.01 | ~0 | No | Out-of-range → 400 | — | **PRODUCTION** |
| H6 | Print direction enum | `server/app.py:152` `validate_print_direction` | Belt placement contract | &lt;0.001 | ~0 | No | Non-`toe_first` for ApexCore chain prep | — | **PRODUCTION** |
| P1 | 3MF modifier manifest / mesh | Raised from `prepare_belt_3mf` during slice; caught `server/app.py:337-340` | **#27** — *"Accept 3MF modifier regions… returns 422 when a declared region cannot be applied."* `c3510806d2` | &lt;0.5 (est.; placement dominates) | ~4 % (est.) | Re-reads 3MF; not re-slice | Modifier without mesh/density → `ModifierRegionsNotApplied` / `ThreemfError`; tests in `tests/test_threemf_modifiers.py` | Declarative 3MF schema check only | **CONDITIONAL** (3MF uploads only) **PRODUCTION** until schema trust is proven |
| N1 | Native unsupported presets | `server/chains/apex_core.py:264-290` → `native_orthotic.py:126-129` | **#66** — refuse unsupported density/walls/direction instead of silent Orca fallback (later: fail closed, no fallback) | &lt;0.01 | ~0 | No | Wrong density % → `NativeUnsupported` → 422 | — | **PRODUCTION** |
| N2 | 3MF region types / mesh / overlap | `server/chains/apex_core.py:292-327` → `native_orthotic.py:2830-2871` | **#66**, **#73**, **#75** regional gyroid / fixed gyroid | &lt;0.05 | &lt;1 % | Re-sections modifier meshes | Overlapping hardness, open modifier slice → 422; covered in `tests/test_apexcore_native.py` | Trust slicer region clip | **CONDITIONAL** (3MF with modifiers) |
| N3 | STL read / unreadable mesh | `native_orthotic.py:3165-3168` | **#66** | &lt;0.1 | &lt;1 % | No | Corrupt STL → `NativeUnsupported` | — | **PRODUCTION** |
| N4 | Mesh ∩ belt planes | `native_orthotic.py:777-778` `ValueError` | **#66** | (in N5) | — | Sectioning | Empty intersection → refuse before G-code | — | **PRODUCTION** |
| N5 | **slice_reaches_end** (full belt scan + end cap) | `native_orthotic.py:697-703`, `795-799` in `sections_of` | **d09ecfd2ce** — *"Scan until the plane clears the part, and refuse the slice when the last section does not reach that end."* (heel truncation at layer 499) | **0.85** | **7.1 %** (Core) | Yes — full belt re-section for scan | Truncated heel; **known false reject:** thin hardness-modifier slivers can stop scan early (`stop=gap`) while toolpaths are otherwise valid — called out in PM brief; `tests/test_native_section_cap.py` covers true positive | Cap index only after proven stable | **PRODUCTION** |
| N6 | Main mesh manifold (open slice chains) | `native_orthotic.py:2944-2948` `OPEN_CHAIN_MAX_MM` | **#66** | (in N5) | — | Section open edges | Bad CAD / holes → `NativeUnsupported` | — | **PRODUCTION** |
| N7 | ApexLight leading slice off belt | `native_orthotic.py:2971-2976` `_leading_off_belt` | **f971bc240b** — *"Skip ApexLight slices that miss the belt instead of adding a bead."* | &lt;0.01 | ~0 | Geometry filter | Drops non-belt tip only; not a 422 | — | **PRODUCTION** (ApexLight) |
| N8 | Native slice wall-clock budget | `server/chains/apex_core.py:94-98`, `201-218`; ApexLight `server/chains/apex_light.py:143-146` | **#66** configurable 25 s / 120 s | 0 | 0 | No | Slow mesh → 422 `native slice … exceeded` | — | **PRODUCTION** |
| N9 | ApexLight forbidden M-codes | `server/chains/apex_light.py:141-142` | Native ApexLight hygiene | &lt;0.001 | ~0 | Text scan | M562/M567 in output → 422 | — | **PRODUCTION** (ApexLight) |
| V1 | **layer_count** | `native_orthotic.py:2631` | **#66** post-slice sanity | &lt;0.001 | ~0 | No | Empty slice impossible if N5 passed | — | **PRODUCTION** |
| V2 | **wall_continuity** | `native_orthotic.py:2634-2647` | **#66** | **0.018** | **0.15 %** | Uses planned walls | Open wall loops → 422 | — | **PRODUCTION** |
| V3 | **seam_bottom** | `native_orthotic.py:2643-2648` | **#66** belt seam rule | (with V2) | — | Plan metadata | Seam not on lowest Y → 422 | — | **PRODUCTION** |
| V4 | **belt_start** (first layers touch belt, min Y) | `native_validate.py:59-97` via `native_orthotic.py:2671-2672` | **#66** — *"Print the first belt step on the belt face… first printed layer is F600."* | **0.0003** | **~0 %** | Re-reads emitted G-code + sections | Missed belt contact → 422; encodes **Y≈0.090 / F600** intent with emission at `native_orthotic.py:3026-3092` | Trust planner once stable | **PRODUCTION** |
| V5 | **travel_inside** (outline / trimline containment) | `native_validate.py:384+` `motion_defects`; `native_orthotic.py:2675-2678` | **#66** letter-notch / leader hops; tightened through 2026-12 commits on same file | **0.18** | **1.5 %** | Re-walks G-code vs buffered outline | Travel outside by &gt;0.6 mm, extruding lead-ins; legit catches in `tests/test_apexcore_native.py` | Sampled layers | **PRODUCTION** |
| V6 | **e_sanity** | `native_validate.py:189-194`, `native_orthotic.py:2680-2681` | **#66** | (in scan) | — | Parse G-code E words | Absurd E per move | — | **PRODUCTION** |
| V7 | **skin_bond** (infill–wall overlap) | `native_orthotic.py:2601-2622`, `2691-2695`, `BOND_MIN_MM=0.15` | **#66**; comment cites **PR #58** failure mode | **0.12** | **1.0 %** | Recomputes gap from plan geometry | Pad/base miss overlap; **known false reject:** overlap pooled across **leader + insole** sparse layers so forefoot pad-free layer can fail by ~0.004 mm (`docs/native-apexcore/ARCHITECTURE.md`); tests assert bond detail | Per-island bond only | **PRODUCTION** (until #74-style per-pad fix) |
| V8 | **handedness** | `native_orthotic.py:2699-2707` | OrthoCAD cache / pairing | **0.022** | **0.2 %** | Classifier on extrusion points | INCONCLUSIVE → 422 | Filename metadata | **PRODUCTION** |
| V9 | **print_direction** (toe-first geometry) | `native_orthotic.py:2708-2740` | Belt orientation | **0.004** | **&lt;0.1 %** | Low/high Z height compare | Inverted placement → 422 | Trust preprocess once | **PRODUCTION** |
| V10 | **leader_loops** (telemetry) | `native_orthotic.py:2741-2745`, `2758` | **#66** — *"missing engraved leader is reported, not a failed slice"* | &lt;0.001 | 0 | No | Never fails export | — | **REGRESSION** (report only) |
| V11 | Post-slice **native _validate** total | `native_orthotic.py:2625-2763` | **#66**; scan fused **28ad8bb851** | **0.97** | **8.2 %** (Core) / **7.6 %** (Light) | Full G-code re-scan + geometry | Any V1–V9 failure → `NativeValidationError` → 422 | Split fast vs slow checks | **PRODUCTION** (bundle) |
| V12 | G-code scan shared by checks | `native_validate.py:157-247` | **28ad8bb851** — *"Speed native checks with one G-code scan"* | **0.48** | **4.0 %** | Parse entire output once | Feeds V4–V8 | — | (component of V11) |
| R1 | **verify_sliced_regions** (regional density reconstruction) | `server/region_infill.py:817-863`, `688-795`; gate `server/app.py:195-218` | **#27** `c3510806d2` — *"Measure regional infill in the finished G-code and reject a miss… 422"* | **11.00** | **92 %** of Core slice **when run**; **~48 %** of Core+verify export | **Yes** — re-`prepare_belt_3mf`, re-section STL per layer, parse sparse G-code, deposit integrals | Modifier not reflected in extrusion; **#73**/**#75** native tests expect pass; sliver pad cases in `tests/test_apexcore_native.py`; PM-noted false rejects on tiny modifier fragments | Trust native fixed-gyroid / volume split when flag on; spot-check N% | **CONDITIONAL** — **PRODUCTION today for every 3MF**; recommend **CONDITIONAL** once engine proven |
| R2 | PR **#83** region-verify speedup | Not on `372ceee0` | (open work) | — | — | Would reduce R1 re-section cost | Not live | — | **N/A (future)** |
| O1 | **check_gcode** (CONFIG_BLOCK, toe_first, layer time) | `server/chains/apex_core.py:22-30` → `scripts/g2b_heelmod/check_gcode.py:43-70` | G2B golden chain (**#20** prod line) | **0.026** (if run) | **0.2 %** | Parses header block only | Wrong slicer settings on **Orca path** | — | **CONDITIONAL** — **not run when `VS_APEX_CORE_NATIVE=1`**; **PRODUCTION** on Orca fallback |
| O2 | Orca stage non-zero exit | `server/chains/apex_core.py:127-149` | Chain integrity | n/a (native on) | — | — | Slice/postprocess failure | — | **PRODUCTION** (Orca path only) |
| J1 | Job result / no G-code | `server/jobs.py:381-382`, `server/app.py:394-400` | **#48** job queue | — | — | — | 409 vs 422 mapping for native refusal | — | **PRODUCTION** |

---

## Leader / first layer (Y0.090, F600)

Not a separate named check in `_validate`. Enforcement is split:

1. **Emission:** first extruding layer capped at `PROD_FIRST` (F600) and belt seating (`native_orthotic.py:3026-3092`, `toolpath_opt.py` comments).
2. **Verification:** **V4 belt_start** requires early extrusions reach low machine Y on belt-facing sections (`native_validate.py:59-97`).

Tests: `tests/test_apexcore_native.py` asserts `Y0.090` and first feed `600` on regional 3MF (`748-751`).

---

## Trimline / containment

Mapped to **V5 travel_inside** (`motion_defects`): any XY move leaving the layer outline by more than 0.6 mm (including combed travels and letter notches). This is the production trimline/containment gate for native output.

---

## Independent regional density reconstruction vs bonding analysis

### Regional density (`verify_sliced_regions` / R1)

| Question | Assessment |
|----------|------------|
| Need on every export once native regional volume split is proven? | **STL-only exports:** gate does not run (`server/app.py:195`). **3MF with modifiers:** today runs always. |
| Time saved if moved to **CONDITIONAL** (modifiers present + sampled / post-deploy) | **~11.0 s per foot** (~**22 s per pair**) on audit hardware — nearly doubles total 3MF export time vs ~12 s slice. |
| Residual risk if only regression-tested | Undetected modifier wiring bug ships until a sampled job fails; mitigated by native **N2** + slicer path already applying regions. |

### Bonding / containment (`skin_bond` V7 + `travel_inside` V5)

| Question | Assessment |
|----------|------------|
| Need on every export when planner is proven? | Catches real letter-notch travels and sub-bead infill gaps; overlap pooling (V7) still fires false positives on leader+foot combined metric. |
| Time saved if REGRESSION-only | **~0.30 s per foot** (~0.18 s + 0.12 s), **~0.6 s per pair** |
| Residual risk | Elevated risk of printable but weak forefoot skin or external travels on novel geometry; **V5** historically caught production-notable notch chords (#66 thread). |

### slice_reaches_end (N5)

Keeping on **PRODUCTION** recommended despite sliver false rejects — cost **~0.85 s/foot**, prevents truncated heels (d09ecfd2). Mitigation for false rejects is geometry-aware end detection, not removal (out of scope for this audit).

---

## Timing summary (measured)

| Scenario | Slice (chain) | Validation inside slice | Post HTTP verify | Total validation | Total export |
|----------|---------------|-------------------------|------------------|------------------|--------------|
| ApexCore STL native | 11.90 s | ~1.82 s (N5 0.85 + V11 0.97) | 0 | **~1.82 s (15.3 %)** | 11.90 s |
| ApexLight STL native | 12.98 s | ~1.83 s | 0 | **~1.83 s (14.1 %)** | 12.98 s |
| ApexCore 3MF + 1 modifier | ~12 s (slice, est.) | ~1.8 s | **11.0 s** (R1) | **~12.8 s (~52 % of ~24 s export)** | ~24 s |

Under **recommendations** (keep PRODUCTION native checks; R1 **CONDITIONAL** on proven profile + audit sampling; V7/V5 REGRESSION-only after sign-off):

| Scenario | Validation time | Savings vs today |
|----------|----------------|------------------|
| STL foot | ~1.5 s (N5+V11 PRODUCTION) | ~0.3 s |
| 3MF foot | ~1.5 s + sample 10 % R1 (~1.1 s amortized) | **~10 s** |
| Pair STL | ~3.0 s | ~0.6 s |
| Pair 3MF | ~3 s + sampled R1 | **~20 s** |

---

## Recommendation rollup

| Tier | Checks |
|------|--------|
| **PRODUCTION (every export)** | H1–H6, N1, N3–N8, N9 (Light), V1–V9, V11, N5, N6 |
| **CONDITIONAL** | P1, N2, R1 (3MF / modifiers / post-deploy sampling), O1 (Orca fallback only) |
| **REGRESSION** | V10 leader_loops telemetry; future: sampled V5/V7 once false-positive fixes land (#74 bond pooling) |

**Do not remove or weaken** any gate in this audit without a follow-up change request; this document is advisory only.

---

## What was not measured

| Item | Reason |
|------|--------|
| Orca `slice_apexcore_g2b` + full G2B post chain | No `orca-slicer` on audit VM (`server/README.md`) |
| `check_gcode` on production native path | Stage skipped when `VS_APEX_CORE_NATIVE=1` (`server/chains/apex_core.py:83-122`) |
| HTTP pre-checks H1–H6 isolated | &lt;10 ms combined (estimate) |
| `ModifierRegionsNotApplied` path timing | Raised inside `server/threemf_modifiers.py` (out of file scope); dominated by 3MF prep same as R1 |
| PR **#83** region verifier | Not present on base branch |
| Customer PHI meshes | Repo policy: synthetic only |
| Regional 3MF verify **pass/fail** on audit run | Timing run reported `verified=0` for synthetic pad (modifier metadata vs deposit still exercised full R1 code path) |

---

## Reproduce timings

```bash
export VERTEXSLICE_WALL_SIMPLIFY=1 VERTEXSLICE_RETRACT_OPTIMIZE=1 VERTEXSLICE_MOTION_OPTIMIZE=1
export VS_APEX_CORE_NATIVE=1 VERTEXSLICE_APEXLIGHT_NATIVE=1
PYTHONPATH="validation:experiments/native_slicer_handoff/engine:." python3 tools/validation_audit_timing.py
```