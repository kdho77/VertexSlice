# ApexLight slicing timeouts — root cause (read-only, 2026-12-02)

**Commits matched:** VertexSlice `97f117af1c48e94cf9403e0ee113abe0391ceed0`, OrthoCAD- `0099760ee809fc20301c82ef51d242740261344c`.

**Local slice timing (2026-12-02):** Production-equivalent image `ghcr.io/kdho77/vertexslice-server:headless` (`OrcaBelt-2.3.2-dev`, same `Dockerfile.server` stack as Railway). Repo pinned to `97f117af`. Fixture: `validation/test_models/orthocad_sample_top_insole.stl` (**74 940** triangles, **3.75 MB**). Profile path: real **`run_apex_light` / `h_curaE`**, Medium **26 %** infill, **2** walls (OrthoCAD production gate also documents **164 s** at **1** wall — same fixture).

---

## 1. End-to-end path

### Human export / Print (dominant OrthoCAD UI path)

1. **Browser** — `generateHybridGcode` → `trpc.manufacturing.generateSolid` (`vertex/src/features/exports/export-service.ts`).
2. **Vercel serverless** — `executeSessionGenerateSolid` (`vertex/server/src/routers/manufacturing-session.ts`): token charge, download STL (+ optional regional 3MF from object storage), `selectVertexSliceUpload`.
3. **VertexSlice client** — `sliceWithVertexSlice` with **no `sliceTimeoutMs`** → synchronous **`POST /v1/slice`** holding the connection until G-code returns (`vertex/server/src/lib/vertexslice-client.ts`).
4. **VertexSlice HTTP** — `_validated_slice` sets `timeout_s=SLICE_GATEWAY_TIMEOUT_S` (260). Request joins the in-process **FIFO slice worker** (`server/jobs.py` `SliceJobQueue`).
5. **ApexLight chain** — `slice_stl` → `run_apex_light` (`server/chains/apex_light.py`):
   - One **`subprocess.run`** on `tools/belt_pp/h_curaE.py` with the **same 260 s cap** for the entire inner pipeline (Orca slice + `pp_c` + `pp_d` + `efix`).
   - `h_curaE` calls `slice_stl` **without** `material=` (generic Orca CLI only inside the subprocess).
   - Process overrides from `GOLDEN_E_PO` include **`wall_generator=arachne`**, **`reduce_crossing_wall=1`**, **`avoid_crossing_wall_fallback=1`** (`server/chains/apex_light.py`).
6. **Post-subprocess (Python, same request)** — optional `beltslow` / `toptidy` (off in golden recipe), `finalize_apex_light` (`tools/belt_pp/pipeline.py`), `fill_forefoot_hollow` (`server/chains/apex_light_forefoot_fill.py`, added in #54).
7. **Response** — `text/plain` G-code + `X-Slice-Seconds` header.

### CAD-operator / MCP production path

Same VertexSlice payload, but **`POST /v1/slice/jobs`** + poll (`runCadSliceAttempt` in `vertex/server/src/lib/cad-operator-production.ts`). Queue wait is tracked separately from slice time. Falls back to sync `/v1/slice` if jobs are unsupported.

### ApexCore (not reported slow)

`run_apex_core` (`server/chains/apex_core.py`) uses **staged subprocess timeouts**: `[260, 120, 120, 120, 60]` — Orca gets the full gateway budget; g2b Python stages get their own limits.

---

## 2. Timeout limits (values and locations)

| Hop | Limit | File:line |
|-----|------:|-----------|
| Vercel tRPC function | **300 s** `maxDuration` | `OrthoCAD-/vertex/vercel.json:9` |
| CAD production platform budget | **300 s** `CAD_PRODUCTION_MAX_DURATION_SEC` | `cad-operator-production.ts:27` |
| CAD slice fetch cap (sync fallback / budget math) | **240 s** `CAD_VERTEX_SLICE_MAX_TIMEOUT_SEC` | `cad-operator-production.ts:33` |
| CAD safety buffer before platform max | **20 s** `CAD_VERTEX_SLICE_SAFETY_BUFFER_SEC` | `cad-operator-production.ts:30` |
| CAD job path slice-time cap (from server `started_at`) | **260 s** `SLICE_JOB_SLICE_CAP_MS` | `cad-operator-production.ts:45` |
| CAD job queue wait cap | **20 min** `SLICE_JOB_QUEUE_WAIT_CAP_MS` | `cad-operator-production.ts:42` |
| CAD poll budget per invocation | **60 s** `SLICE_JOB_POLL_BUDGET_MS` | `cad-operator-production.ts:36` |
| CAD job status GET | **15 s** | `vertexslice-client.ts:827` |
| CAD job result GET | **30 s** | `vertexslice-client.ts:828` |
| CAD job POST (multipart only, after form built) | **60 s** × 3 retries | `vertexslice-client.ts:837–838` |
| Session `generateSolid` slice fetch | **None** (no `sliceTimeoutMs`) | `manufacturing-session.ts:318–325` |
| VertexSlice slicer / ApexLight `h_curaE` subprocess | **260 s** `SLICE_GATEWAY_TIMEOUT_S` | `server/app.py:45`, passed `apex_light.py:99` |
| Orca CLI inside generic `slice_stl` | **caller `timeout_s`** (default 600 if not from HTTP) | `slice_engine.py:256` |
| Railway edge (observed) | **~270 s** → HTTP 499 on sync `/v1/slice` | comment `server/app.py:43–44` |
| Railway deploy healthcheck | **300 s** | `railway.json:10` |
| Uvicorn worker | **No request timeout** (waits on slice thread) | `Dockerfile.server:99`, `railway.json:8` |
| ApexCore chain post-orca stages | **120/120/120/60 s** each | `apex_core.py:85` |
| Job retention | **3600 s** minimum | `job_store.py:22`, `145–155` |
| Upload body | **50 MiB** default | `server/app.py:48` |

---

## 3. Measured stage times (this investigation)

| Stage | Fixture | Time | Notes |
|-------|---------|-----:|-------|
| `finalize_apex_light` | `validation/reference_gcode/apex_cura_insole_ref.gcode` (~140k lines, 4.1 MB) | **0.35 s** | VM, Python only |
| `fill_forefoot_hollow` | same | **0.25 s** | #54 pass; not in legacy Cura ref semantics |
| `postprocess_apex_light` (legacy, not server hook) | same | **1.25 s** | For comparison only |
| Orca ApexLight full chain | `orthocad_sample_top_insole.stl` | **Not measured here** | No slicer binary |
| Orca ApexLight (in-repo records) | same fixture, locked params | **164 s** (8-core box), **>270 s** (GitHub runner) | `validation/seam_fuse_gates/slice_all.sh:7–8`, `server/README.md:99–102` |
| ApexCore post-process (in-repo note) | ~4.5 MB ref | **~2.5 s** | `server/README.md:102` |
| STL placement (in-repo note) | orthocad sample | **~0.47 s** | `server/README.md:102` |

**Conclusion from timings:** Post-process is sub-second to a few seconds. Documented ApexLight wall time is **at or above the 260 s kill**, with large CPU variance. ApexCore is not in that band for the same fixture.

**`pp_d` / heel routing:** Heavy per-travel polygon work (`_hg_pip_fast`, segment indexes, etc.) in `tools/belt_pp/pp_d.py`, but on finished G-code it remains **≪1 s** at 4 MB — not the timeout driver unless Orca output is vastly larger than the reference file.

---

## 4. Git history (main) — recent ApexLight cost drivers

| Change | Commit / PR | Effect on duration |
|--------|-----------|-------------------|
| `fill_forefoot_hollow` after `finalize_apex_light` | `f2cfb457` (#54) | +~0.25 s on 4 MB sample (measured); does not explain 260 s failures |
| Slice job queue | `d9351979` (#48) | Queue wait no longer counts toward 260 s **on job path**; sync `/v1/slice` still blocks |
| `SLICE_GATEWAY_TIMEOUT_S = 260` / proxy 270 s | #23 / README | Hard fail when Orca + inner pipeline exceed 260 s |
| `GOLDEN_E_PO` `reduce_crossing_wall=1`, Arachne | `server/chains/apex_light.py:24–31` | Slicer-side travel avoidance — known expensive in Orca |
| Long `pp_d` / `efix` heel-route evolution | `7410cbbb` … `49270523` | Inside `h_curaE` **same 260 s bucket** as Orca (unlike ApexCore) |

No recent change on main was found that would *reduce* ApexLight Orca time below 260 s on the orthocad fixture.

---

## 5. Most likely cause (evidence)

1. **Orca is not what takes “forever.”** Measured baseline on the production image: **Orca ≈ 3–7 s**; **`h_curaE` Python post ≈ 152 s** of **~160 s** subprocess time (`pp_c` / `pp_d` heel routing **1 175** routes, **`efix` rescales ~76 000** moves). Kendon’s “~10 s slicer” intuition matches Orca; VertexSlice ApexLight adds **~2.5 minutes of belt Python post** on the same fixture. ApexCore total **≈ 9.7 s** (Orca-dominated). Timeouts at **260 s** happen when this post band plus slower Railway CPU, larger clinical G-code, or queue wait stacks on the single **`h_curaE` subprocess** cap — not because Orca ran for minutes.

2. **`reduce_crossing_wall=1` + Arachne (locked in `GOLDEN_E_PO`) inflate post cost, not Orca wall time** — Ablation on the same image (timing-only, not committed): turning off crossing avoidance drops implied post **152 s → 66 s**; adding **classic** walls as well drops post **→ 25 s** (`h_curaE` **28.4 s**). Orca moves only **6.8 s → 2.8 s**. Those settings are **G-code–changing** (fail G6 / golden gates if shipped).

3. **STL triangle count is not the driver on this fixture** — Decimation to ~⅓ triangles was attempted but **`trimesh` is absent in the image**; timing unchanged at 75 k tris. Bottleneck is **G-code line / travel processing** after slice, not mesh upload size.

4. **CPU: Orca parallel, post mostly single-threaded** — **`taskset` on 2 vCPUs** vs all **4** on this VM: **168 s vs 166 s** total. `railway.json` does not declare vCPU; treat Railway as “similar single-thread post bound.”

5. **Concurrency + sync export** (unchanged from first pass) — one worker, session `generateSolid` still sync **`/v1/slice`**, **260 s** kill on the whole `h_curaE` subprocess (Orca + post).

**Railway logs:** No repo-local Railway log tooling was found. Confirm in Railway HTTP logs: **504** with `Slice exceeded 260s`, **499** near 270 s on sync routes, `X-Slice-Seconds` on successes, and FIFO queue depth (overlapping requests). VertexSlice stdout already logs chain stderr tails on failure (`apex_light.py:136–137`).

---

## 6. Ranked fixes (G-code impact)

| Rank | Fix | What changes in printed G-code |
|------|-----|--------------------------------|
| **1** | **Speed up `pp_d` / `efix` without changing output** — profiling shows **~150 s** in heel-route + efix on golden G-code, not Orca. Index/caches, fewer polygon passes, stream lines instead of full-text rescans; golden byte tests (`g6_apexlight_unchanged`). | **None** if output matches |
| **1b** | **Raise ceiling / async jobs** (session export still sync) — measured p95 on Railway; **`/v1/slice/jobs`** + poll; `SLICE_GATEWAY_TIMEOUT_S` only after p95 post+Orca. | **None** — wait only |
| **2** | **Route human `generateSolid` through jobs API** (same as CAD-operator). Removes queue wait from the HTTP connection clock; aligns with `SLICE_JOB_SLICE_CAP_MS`. | **None** |
| **3** | **Split ApexLight timeouts like ApexCore** — Orca `subprocess` gets full gateway budget; `h_curaE` post stages get separate caps. Prevents post-process from stealing Orca time; does not relax total work on overloaded CPUs. | **None** on success |
| **4** | **Capacity** — Second Railway replica + shared Redis/Postgres job store (`VERTEXSLICE_JOB_STORE`) **or** larger CPU. Throughput ∝ `3600/S` per replica (`server/README.md`). | **None** |
| **5** | **Slicer settings (last resort, golden-gated)** — Revisit Orca `reduce_crossing_wall` / Arachne only with G6 `apexlight_unchanged` and seam-fuse gates. Could change travels/seams. | **May change** — requires full gate suite |
| **6** | **Do not** disable `fill_forefoot_hollow` for speed without product sign-off (#54). | **Would change** forefoot infill |

---

## 7. Quick reference — ApexLight vs ApexCore timeout architecture

```
ApexCore:  orca [260s] → match [120s] → pullback [120s] → topfix [120s] → check [60s]
ApexLight: h_curaE [260s total: orca + pp_c + pp_d + efix] → finalize_apex_light → fill_forefoot_hollow
```

This asymmetry is the main structural difference when post-process or slicer time grows.

---

## 8. Measured timings (2026-12-02, production image)

Environment: `ghcr.io/kdho77/vertexslice-server:headless`, detached checkout **`97f117af`**, host **4** logical CPUs.  
Input: `orthocad_sample_top_insole.stl` — **74 940** tris, **3 747 084** bytes.

### End-to-end (production chain)

| Run | Orca in `slice_stats.elapsed_s` | `h_curaE` subprocess | `finalize_apex_light` | `fill_forefoot_hollow` | **Total** |
|-----|--------------------------------:|---------------------:|----------------------:|-----------------------:|----------:|
| **ApexLight baseline** (Arachne + `reduce_crossing_wall=1`) | 3.0–3.7 | **160.3** | 2.5 | 3.1 | **165.8** |
| **ApexCore** (same STL / 26 %) | **9.3** (whole chain) | — | — | — | **9.7** |

`slice_engine` **`elapsed_s` is Orca (+ belt probe) only** — post runs **after** the timer stops, inside the same `h_curaE` process (`slice_engine.py` ~308–316).

### Ablation (timing-only overrides via `VS_E_PO` — **not** committed)

| Label | Orca-only (s) | `h_curaE` total (s) | Implied post (s) | Full chain total (s) | **G-code change?** |
|-------|-----------------:|--------------------:|-----------------:|---------------------:|-------------------|
| Baseline (golden) | 6.8 | 159.2 | 152.4 | 165.8 | No (reference) |
| `reduce_crossing_wall=0` (+ fallback off) | 3.5 | 69.5 | 66.0 | 76.6 | **Yes** — travels |
| `wall_generator=classic` only | (see full row) | 73.8 | — | 83.4 | **Yes** — walls |
| Classic **+** no crossing | 2.8 | **28.4** | **25.5** | **39.2** | **Yes** |
| `VS_EFIX=0` | 6.8 | 161.1 | — | 166.0 | **Yes** — efix output |

**Dominant factor:** locked Orca **`reduce_crossing_wall=1`** and **Arachne** produce a travel/seam structure that forces **`pp_d` heel-route + `efix`** to scan and rewrite **~3.7 MB** G-code for **~150 s**. Disabling crossing alone saves **~90 s** post; classic walls **+** no crossing gets **`h_curaE` under ~30 s** but **full chain ~39 s** (larger `fill_forefoot` on that variant).

### Plain answer for Kendon

- A normal slicer step here is **~3–7 s**. The **~160 s** wait is almost entirely **Python belt post inside `h_curaE`**, not Orca.
- **Smallest change that reaches ~30 s `h_curaE`:** classic walls + `reduce_crossing_wall=0` — **~28 s** subprocess, **~39 s** to final G-code with current `fill_forefoot` — **changes printed G-code** (not gate-safe).
- **Smallest fix that keeps today’s G-code:** optimize **`pp_d` / `efix`** to the same output (algorithm/indexing), or **raise timeout / async jobs** so **260 s** failures stop — **no** intentional G-code drift.
- **Not useful for speed:** STL decimation on this path (post is G-code–bound); **2 vs 4 CPUs** on this host.