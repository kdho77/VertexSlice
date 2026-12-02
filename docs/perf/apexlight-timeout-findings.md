# ApexLight slicing timeouts — root cause (read-only, 2026-12-02)

**Commits matched:** VertexSlice `97f117af1c48e94cf9403e0ee113abe0391ceed0`, OrthoCAD- `0099760ee809fc20301c82ef51d242740261344c`.

**Local slice timing:** Not run — this VM has no `orca-slicer` binary (`ORCA_SLICER_BIN` / `/app/bin/orca-slicer`). Python post-process was timed on a ~4.1 MB reference G-code file only.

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

1. **Single-stage Orca dominates** — Documented ApexLight slices of the standard orthocad fixture run **164–270+ s** depending on CPU (`slice_all.sh`, `server/README.md`). Production Railway uses **260 s** `subprocess` kill + **~270 s** proxy. Runs slower than ~260 s fail with **504** / client timeout messaging; runs near the cap feel “forever” then succeed.

2. **ApexLight shares one timeout across Orca + belt post-process** — `run_apex_light` wraps **all** of `h_curaE` (Orca + Python post) in one **260 s** limit. ApexCore gives Orca the full 260 s **plus** separate post budgets. Any growth in `pp_d`/`efix` steals time from Orca and increases 504s without changing printed G-code on successful paths.

3. **Concurrency** — One worker per VertexSlice replica (`server/README.md:95–104`). Overlapping **`POST /v1/slice`** (human export still uses this) queues behind the running slice; the second client waits on the same connection until the first job finishes, then runs its own slice — easily exceeding user-visible patience and Vercel **300 s** when loft + upload + queue + slice stack.

4. **Human export has no client slice deadline** — `manufacturing-session.ts` never sets `sliceTimeoutMs`, so OrthoCAD does not abort before Railway; users see proxy/504 or Vercel cutoff rather than a controlled retry.

5. **Mesh size / CPU** — Clinical STLs are often larger than the fixture; Arachne + crossing avoidance scale with geometry complexity. Explains intermittent success vs timeout on “similar” orders.

**Railway logs:** No repo-local Railway log tooling was found. Confirm in Railway HTTP logs: **504** with `Slice exceeded 260s`, **499** near 270 s on sync routes, `X-Slice-Seconds` on successes, and FIFO queue depth (overlapping requests). VertexSlice stdout already logs chain stderr tails on failure (`apex_light.py:136–137`).

---

## 6. Ranked fixes (G-code impact)

| Rank | Fix | What changes in printed G-code |
|------|-----|--------------------------------|
| **1** | **Raise measured ceiling, not guesswork** — Time ApexLight on **production Railway CPU** for orthocad fixture + p95 clinical STL; set `SLICE_GATEWAY_TIMEOUT_S` / proxy only above p95 + margin **or** move all callers to **`/v1/slice/jobs`** with polling (session `generateSolid` today is sync). | **None** — only how long the server waits |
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