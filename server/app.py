"""VertexSlice headless slicing HTTP API."""
from __future__ import annotations

import asyncio
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.requests import Request
from starlette.responses import Response

from server import build_info, runtime_fingerprint
from server.phase_profile import (
    REGION_PHASE_KEYS,
    format_phase_tokens,
    new_phase_clock,
    phase_profile_enabled,
    phase_summary,
)
from server.job_store import StoredJob, job_store_from_env
from server.jobs import (
    DEFAULT_RETENTION_S,
    PreparedSlice,
    SliceJobQueue,
    configure_slice_logger,
    slice_executor_from_env,
    slice_workers_from_env,
)
from server.printers import (
    PrinterLimitError,
    UnknownPrinter,
    deferred_final_gcode_check,
    export_gcode,
    list_printers,
    resolve_printer,
)
from server.profile_registry import (
    DEFAULT_MATERIAL_ID,
    applied_infill_density,
    get_profile,
    list_materials,
    list_profiles,
    resolve_material,
)
from server.chains.apex_core import NativeSliceFailed, native_time_limit_s
from server.slice_engine import SliceTimeoutError, slice_stl
from server.slice_overrides import parse_slice_overrides
from server.threemf_modifiers import ModifierRegionsNotApplied, ThreemfError, is_3mf_file
from validation.apex_insole_densities import KENDON_INFILL_DENSITY_PRESETS
from validation.apex_insole_tunables import (
    DEFAULT_PRINT_DIRECTION,
    DEFAULT_WALL_LOOPS,
    INFILL_DENSITY_PCT_MAX,
    INFILL_DENSITY_PCT_MIN,
    PRINT_DIRECTION_CHOICES,
    WALL_LOOPS_MAX,
    WALL_LOOPS_MIN,
    validate_print_direction,
)

# Railway's edge closed /v1/slice at 270s (HTTP 499) on deployment 2f4c2050.
# Stop early enough to return this error on the still-open connection.
SLICE_GATEWAY_TIMEOUT_S = 260

API_KEY = os.environ.get("VERTEXSLICE_API_KEY", "dev-change-me")
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))

app = FastAPI(title="VertexSlice Headless Slicer", version="0.1.0")

_cors_origins = os.environ.get("VERTEXSLICE_CORS_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in _cors_origins if o.strip()],
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


def require_api_key(x_api_key: str | None = Header(default=None, alias="X-API-Key")) -> None:
    if not API_KEY or API_KEY == "dev-change-me":
        return
    if x_api_key != API_KEY:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key")


if os.environ.get("VERTEXSLICE_SLICE_CHILD") != "1":
    build_info.start()


@app.get("/health")
def health():
    # "build" keys OrthoCAD's G-code cache: a different build never reuses cached G-code.
    # runtime_fingerprint is additive. It names the loaded runtime files.
    return {
        "status": "ok",
        "service": "vertexslice-slicer",
        "build": build_info.current_build(),
        "runtime_fingerprint": runtime_fingerprint.current_fingerprint(),
    }


@app.get("/v1/materials")
def materials(_: None = Depends(require_api_key)):
    return {
        "materials": list_materials(),
        "default": DEFAULT_MATERIAL_ID,
    }


@app.get("/v1/printers")
def printers(_: None = Depends(require_api_key)):
    return list_printers()


@app.get("/v1/profiles")
def profiles(_: None = Depends(require_api_key)):
    return {
        "profiles": list_profiles(),
        "tunables": {
            "wall_loops": {
                "default": DEFAULT_WALL_LOOPS,
                "min": WALL_LOOPS_MIN,
                "max": WALL_LOOPS_MAX,
                "user_modifiable": True,
            },
            "infill_density_percent": {
                "min": INFILL_DENSITY_PCT_MIN,
                "max": INFILL_DENSITY_PCT_MAX,
                "user_modifiable": True,
                "hardness_preset_defaults": {
                    "extra_soft": KENDON_INFILL_DENSITY_PRESETS["Extra Soft"],
                    "soft": KENDON_INFILL_DENSITY_PRESETS["Soft"],
                    "medium": KENDON_INFILL_DENSITY_PRESETS["Medium"],
                    "hard": KENDON_INFILL_DENSITY_PRESETS["Hard"],
                    "extra_hard": KENDON_INFILL_DENSITY_PRESETS["Extra Hard"],
                },
            },
            "print_direction": {
                "default": DEFAULT_PRINT_DIRECTION,
                "choices": list(PRINT_DIRECTION_CHOICES),
                "user_modifiable": True,
            },
        },
    }


async def _read_upload(model: UploadFile) -> bytes:
    size = 0
    chunks: list[bytes] = []
    while chunk := await model.read(1024 * 1024):
        size += len(chunk)
        if size > MAX_UPLOAD_BYTES:
            raise HTTPException(status_code=413, detail="Upload too large")
        chunks.append(chunk)
    return b"".join(chunks)


def _form_foot_side(foot_side: str | None, side: str | None) -> str | None:
    """Normalize an optional request side. Blank is absent. A bad token is a 400."""
    claims = []
    if foot_side is not None and str(foot_side).strip() != "":
        claims.append(("request", str(foot_side)))
    if side is not None and str(side).strip() != "":
        claims.append(("request", str(side)))
    if not claims:
        return None
    engine = Path(__file__).resolve().parents[1] / "experiments" / "native_slicer_handoff" / "engine"
    if str(engine) not in sys.path:
        sys.path.insert(0, str(engine))
    from native_orthotic import authoritative_foot_side

    record = authoritative_foot_side(claims)
    if record.get("invalid") or record.get("conflict"):
        raise ValueError(record.get("invalid") or record.get("conflict"))
    return record.get("foot_side")


async def _validated_slice(
    profile_id: str,
    model: UploadFile,
    wall_loops: str | None,
    infill_density: str | None,
    print_direction: str | None,
    belt_insole_place: bool,
    material: str | None,
    printer: str | None,
    foot_side: str | None = None,
    side: str | None = None,
) -> PreparedSlice:
    """Same 4xx checks as POST /v1/slice, before a slice is queued."""
    try:
        printer_id = resolve_printer(printer)
    except UnknownPrinter as exc:
        from server.failure_capture import capture_failure

        capture_failure(exc, status=422)
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        material_spec = resolve_material(material)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    profile = get_profile(profile_id, material=material_spec.material_id)
    if profile is None:
        raise HTTPException(status_code=400, detail=f"Unknown profile_id: {profile_id}")

    model_bytes = await _read_upload(model)
    explicit_infill = infill_density is not None and str(infill_density).strip() != ""
    try:
        overrides = parse_slice_overrides(wall_loops, infill_density, print_direction)
        overrides["print_direction"] = validate_print_direction(print_direction)
        overrides["sparse_infill_density"] = applied_infill_density(profile.profile_id, infill_density)
        if material_spec.material_id == "apex_light":
            from validation.apex_light import apex_light_production_overrides

            overrides = apex_light_production_overrides(
                profile.profile_id,
                overrides,
                explicit_infill=explicit_infill,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "wall_loops" not in overrides and material_spec.default_wall_loops is not None:
        overrides["wall_loops"] = material_spec.default_wall_loops
    try:
        requested_side = _form_foot_side(foot_side, side)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if requested_side:
        overrides["foot_side"] = requested_side

    suffix = Path(model.filename or "model.stl").suffix or ".stl"
    return PreparedSlice(
        model_bytes=model_bytes,
        suffix=suffix,
        filename=model.filename,
        profile_id=profile_id,
        material_id=material_spec.material_id,
        profile=profile,
        overrides=overrides,
        belt_insole_place=belt_insole_place,
        timeout_s=SLICE_GATEWAY_TIMEOUT_S,
        printer_id=printer_id,
    )


def _phase_headers(
    stats: dict,
    prep_s: float,
    region_s: float,
    region_phases: dict | None = None,
) -> dict[str, str]:
    """Prep and region are new. X-Slice-Seconds stays the slice elapsed_s string.

    Slice and region phase headers are added only when that slice measured them.
    """
    headers = {
        "X-Slice-Seconds": str(stats.get("elapsed_s", "")),
        "X-Prep-Seconds": f"{max(0.0, prep_s):.3f}",
        "X-Region-Verify-Seconds": f"{max(0.0, region_s):.3f}",
    }
    profiling = phase_profile_enabled()
    raw = stats.get("slice_phases") if isinstance(stats, dict) else None
    if profiling and isinstance(raw, dict):
        headers["X-Slice-Phases"] = format_phase_tokens(phase_summary(raw))
    if profiling and isinstance(region_phases, dict):
        headers["X-Region-Phases"] = format_phase_tokens(phase_summary(region_phases, keys=REGION_PHASE_KEYS))
    return headers


def run_prepared_slice(prepared: PreparedSlice) -> tuple[str, dict[str, str]]:
    """Run one slice. Raises the same exceptions the sync handler turns into HTTP errors.

    `slice_stl` is the module global so tests that patch `server.app.slice_stl` still apply.
    """
    tmpdir = Path(tempfile.mkdtemp(prefix="vertexslice_upload_"))
    try:
        dest = tmpdir / f"model{prepared.suffix}"
        dest.write_bytes(prepared.model_bytes)
        overrides = prepared.overrides
        t_slice = time.perf_counter()
        # The chain export is not the delivered file. Apex V1 still rewrites
        # it below. Check that text once, after those transforms.
        with deferred_final_gcode_check():
            gcode_path, stats = slice_stl(
                dest,
                prepared.profile,
                work_dir=tmpdir / "out",
                timeout_s=prepared.timeout_s,
                process_overrides=overrides,
                belt_insole_place=prepared.belt_insole_place,
                print_direction=overrides.get("print_direction"),
                material=prepared.material_id,
            )
        slice_wall_s = time.perf_counter() - t_slice
        try:
            elapsed_f = float(stats.get("elapsed_s"))
        except (TypeError, ValueError):
            elapsed_f = None
        # elapsed_s starts after belt/3MF prep inside the chain. The remainder is that prep.
        prep_s = slice_wall_s if elapsed_f is None else max(0.0, slice_wall_s - elapsed_f)
        sliced_text = gcode_path.read_text(encoding="utf-8", errors="replace")
        region_report = None
        region_s = 0.0
        region_phases = None
        if is_3mf_file(dest, filename=prepared.filename):
            from server.region_infill import format_region_failure, verify_sliced_regions

            global_pct = float(str(overrides["sparse_infill_density"]).rstrip("%"))
            engine = "native" if str(stats.get("native") or "") == "1" else "orca"
            # The chain already prepared this 3MF. Drop the meshes after the
            # check so they are not copied onto the HTTP headers.
            placement = stats.pop("_region_placement", None)
            region_clock = new_phase_clock(keys=REGION_PHASE_KEYS) if phase_profile_enabled() else None
            t_region = time.perf_counter()
            region_report = verify_sliced_regions(
                dest,
                sliced_text,
                material=prepared.material_id,
                global_density_pct=global_pct,
                print_direction=str(overrides.get("print_direction") or DEFAULT_PRINT_DIRECTION),
                belt_insole_place=prepared.belt_insole_place,
                y_offset_fallback=stats.get("belt_y_mach_offset_mm"),
                engine=engine,
                placement=placement,
                phase_clock=region_clock,
            )
            region_s = time.perf_counter() - t_region
            if region_clock is not None:
                region_phases = region_clock.summary()
            if region_report["prepared"] and region_report["verified"] < region_report["prepared"]:
                phase = _phase_headers(stats, prep_s, region_s, region_phases)
                raise HTTPException(
                    status_code=422,
                    detail=format_region_failure(region_report),
                    headers={
                        "X-VertexSlice-Regions": str(region_report["verified"]),
                        "X-VertexSlice-Regions-Verified": str(region_report["verified"]),
                        "X-VertexSlice-Regions-Prepared": str(region_report["prepared"]),
                        **phase,
                    },
                )
        # Region checks use the slicer's placement. Every printer then clamps
        # non-extruding Y below 0. Apex V1 also rewrites bookends and X.
        material_spec = resolve_material(prepared.material_id)
        try:
            gcode_text = export_gcode(
                sliced_text,
                prepared.printer_id,
                nozzle_c=material_spec.nozzle_c,
                material_bed_c=material_spec.bed_c,
            )
        except PrinterLimitError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        phase = _phase_headers(stats, prep_s, region_s, region_phases)
        headers = {
            **phase,
            "X-Peak-RSS-KB": str(stats.get("peak_rss_kb") or ""),
            "X-Profile-Id": prepared.profile_id,
            "X-Material": prepared.material_id,
            "X-Printer": prepared.printer_id,
        }
        if stats.get("chain"):
            headers["X-Chain"] = str(stats["chain"])
        if overrides.get("wall_loops") is not None:
            headers["X-Wall-Loops"] = str(overrides["wall_loops"])
        if overrides.get("sparse_infill_density"):
            headers["X-Infill-Density"] = overrides["sparse_infill_density"]
        if overrides.get("print_direction"):
            headers["X-Print-Direction"] = overrides["print_direction"]
        if region_report is not None:
            headers["X-VertexSlice-Regions"] = str(region_report["verified"])
            headers["X-VertexSlice-Regions-Verified"] = str(region_report["verified"])
            headers["X-VertexSlice-Regions-Prepared"] = str(region_report["prepared"])
        return gcode_text, headers
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def build_prepared_slice(stored: StoredJob) -> PreparedSlice:
    """Rebuild a claimed job on whichever process won the claim.

    The profile is loaded again from the registry. The model bytes, material,
    overrides, and timeout stored with the job are the ones validation accepted.
    """
    profile = get_profile(stored.profile_id, material=stored.material_id)
    if profile is None:
        raise RuntimeError(f"Unknown profile_id: {stored.profile_id}")
    if stored.model_bytes is None:
        raise RuntimeError("slice job has no model")
    return PreparedSlice(
        model_bytes=stored.model_bytes,
        suffix=stored.suffix,
        filename=stored.filename,
        profile_id=stored.profile_id,
        material_id=stored.material_id,
        profile=profile,
        overrides=dict(stored.overrides),
        belt_insole_place=stored.belt_insole_place,
        timeout_s=stored.timeout_s,
        printer_id=stored.printer_id,
    )


# VERTEXSLICE_SLICE_WORKERS slots (default 2). Process mode is the default so a
# native slice is not stuck on one GIL. Job rows sit in VERTEXSLICE_JOB_STORE.
slice_queue = SliceJobQueue(run_prepared_slice, build_prepared_slice, job_store_from_env())

_STARTUP_FLAGS = (
    "VS_APEX_CORE_NATIVE",
    "VS_APEX_CORE_REWORK",
    "VERTEXSLICE_APEXLIGHT_NATIVE",
    "VERTEXSLICE_APEXCORE_FIXED_GYROID",
    "VERTEXSLICE_WALL_SIMPLIFY",
    "VERTEXSLICE_WALL_SIMPLIFY_MM",
    "VERTEXSLICE_RETRACT_OPTIMIZE",
    "VERTEXSLICE_COMB_MAX_FACTOR",
    "VERTEXSLICE_MOTION_OPTIMIZE",
    "VERTEXSLICE_JOB_STORE",
    "RAILWAY_DEPLOYMENT_ID",
    "RAILWAY_GIT_COMMIT_SHA",
    "RAILWAY_REPLICA_ID",
    "RAILWAY_ENVIRONMENT_NAME",
    "RAILWAY_SERVICE_NAME",
)


def _flag_text(name: str) -> str:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return "unset"
    return raw.strip()


def log_startup() -> None:
    """Image/build id and the flags this process will actually use. No secrets."""
    if os.environ.get("VERTEXSLICE_SLICE_CHILD") == "1":
        return
    logger = configure_slice_logger()
    shown = " ".join(f"{name}={_flag_text(name)}" for name in _STARTUP_FLAGS)
    logger.info(
        "startup slice_workers=%s slice_executor=%s native_timeout_s=%.3f %s",
        slice_workers_from_env(),
        slice_executor_from_env(),
        native_time_limit_s(),
        shown,
    )
    fingerprint = runtime_fingerprint.current_fingerprint()
    logger.info(
        "startup runtime_fingerprint files_sha256=%s git_sha=%s image=%s deployment_id=%s",
        fingerprint["files_sha256"],
        fingerprint["git_sha"] or "unset",
        fingerprint["image"] or "unset",
        fingerprint["deployment_id"] or "unset",
    )

    def _wait_for_build() -> None:
        for _ in range(240):
            value = build_info.current_build()
            if value:
                logger.info("startup build=%s", value)
                return
            time.sleep(0.25)
        logger.info("startup build=unavailable")

    threading.Thread(target=_wait_for_build, name="startup-build-log", daemon=True).start()


log_startup()


async def _await_slice(item, request: Request) -> str:
    """Wait until the worker finishes. A dropped client cancels a slice that has no G-code yet."""
    try:
        while not item.done.is_set():
            if await request.is_disconnected():
                slice_queue.cancel(item)
                break
            await asyncio.sleep(0.05)
    except asyncio.CancelledError:
        slice_queue.cancel(item)
        raise
    if not item.done.is_set():
        for _ in range(200):
            if item.done.is_set():
                break
            await asyncio.sleep(0.05)
    if item.error is None and item.text is not None:
        return "done"
    if item.cancel.is_set():
        return "cancelled"
    return "done"


def _slice_response(item):
    if item.error is not None:
        raise item.error
    return PlainTextResponse(content=item.text, media_type="text/plain", headers=item.headers)


@app.post("/v1/slice", response_class=PlainTextResponse)
async def slice_endpoint(
    request: Request,
    profile_id: str = Form(..., description="e.g. apex-v2-insole-95a"),
    model: UploadFile = File(...),
    wall_loops: str | None = Form(
        default=None,
        description=f"Optional override ({WALL_LOOPS_MIN}–{WALL_LOOPS_MAX}); default from preset",
    ),
    infill_density: str | None = Form(
        default=None,
        description=f"Optional infill % ({INFILL_DENSITY_PCT_MIN}–{INFILL_DENSITY_PCT_MAX}); default from hardness preset",
    ),
    print_direction: str | None = Form(
        default=None,
        description=f"Belt advance direction ({'|'.join(PRINT_DIRECTION_CHOICES)}); default {DEFAULT_PRINT_DIRECTION}",
    ),
    belt_insole_place: bool = Form(
        default=True,
        description="OrthoCAD belt preprocess (width on X, length on belt Z, X center ~140 mm)",
    ),
    material: str | None = Form(
        default=None,
        description="Filament: apex_core (default), apex_comfort, apex_forge, apex_bounce, apex_light, apex_vylon",
    ),
    printer: str | None = Form(
        default=None,
        description="Printer: apex_v2 (default) or apex_v1. Omitted requests use apex_v2.",
    ),
    foot_side: str | None = Form(
        default=None,
        description="Optional authoritative foot side (LEFT or RIGHT). Omitted leaves the toolpath classifier unchanged.",
    ),
    side: str | None = Form(
        default=None,
        description="Optional alias of foot_side. A disagreement with foot_side is rejected.",
    ),
    _: None = Depends(require_api_key),
):
    prepared = await _validated_slice(
        profile_id,
        model,
        wall_loops,
        infill_density,
        print_direction,
        belt_insole_place,
        material,
        printer,
        foot_side,
        side,
    )
    item = slice_queue.submit_sync(prepared)
    outcome = await _await_slice(item, request)
    if outcome == "cancelled":
        return Response(status_code=499)
    try:
        return _slice_response(item)
    except ModifierRegionsNotApplied as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ThreemfError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SliceTimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except NativeSliceFailed as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/v1/slice/jobs")
async def slice_job_endpoint(
    profile_id: str = Form(..., description="e.g. apex-v2-insole-95a"),
    model: UploadFile = File(...),
    wall_loops: str | None = Form(
        default=None,
        description=f"Optional override ({WALL_LOOPS_MIN}–{WALL_LOOPS_MAX}); default from preset",
    ),
    infill_density: str | None = Form(
        default=None,
        description=f"Optional infill % ({INFILL_DENSITY_PCT_MIN}–{INFILL_DENSITY_PCT_MAX}); default from hardness preset",
    ),
    print_direction: str | None = Form(
        default=None,
        description=f"Belt advance direction ({'|'.join(PRINT_DIRECTION_CHOICES)}); default {DEFAULT_PRINT_DIRECTION}",
    ),
    belt_insole_place: bool = Form(
        default=True,
        description="OrthoCAD belt preprocess (width on X, length on belt Z, X center ~140 mm)",
    ),
    material: str | None = Form(
        default=None,
        description="Filament: apex_core (default), apex_comfort, apex_forge, apex_bounce, apex_light, apex_vylon",
    ),
    printer: str | None = Form(
        default=None,
        description="Printer: apex_v2 (default) or apex_v1. Omitted requests use apex_v2.",
    ),
    foot_side: str | None = Form(
        default=None,
        description="Optional authoritative foot side (LEFT or RIGHT). Omitted leaves the toolpath classifier unchanged.",
    ),
    side: str | None = Form(
        default=None,
        description="Optional alias of foot_side. A disagreement with foot_side is rejected.",
    ),
    _: None = Depends(require_api_key),
):
    # Same multipart fields and the same 4xx as POST /v1/slice. Keep the two signatures together.
    prepared = await _validated_slice(
        profile_id,
        model,
        wall_loops,
        infill_density,
        print_direction,
        belt_insole_place,
        material,
        printer,
        foot_side,
        side,
    )
    job_id, position = slice_queue.enqueue(prepared, uuid.uuid4().hex)
    return JSONResponse({"job_id": job_id, "status": "queued", "position": position}, status_code=202)


@app.get("/v1/slice/jobs/{job_id}")
def slice_job_status(job_id: str, _: None = Depends(require_api_key)):
    view = slice_queue.get(job_id)
    if view is None:
        raise HTTPException(status_code=404, detail="unknown or expired job")
    return view.public()


@app.get("/v1/slice/jobs/{job_id}/result", response_class=PlainTextResponse)
def slice_job_result(job_id: str, _: None = Depends(require_api_key)):
    view = slice_queue.result(job_id)
    if view is None:
        raise HTTPException(status_code=404, detail="unknown or expired job")
    if view.status != "succeeded":
        if view.status == "failed":
            detail = view.error or "job failed"
            # A native refusal is the slice result, not a queue failure.
            code = (
                422
                if detail.startswith("native ApexCore")
                or detail.startswith("native slice")
                or detail.startswith("printer limit:")
                else 409
            )
            raise HTTPException(status_code=code, detail=detail)
        raise HTTPException(status_code=409, detail="job has not finished")
    return PlainTextResponse(content=view.gcode, media_type="text/plain", headers=view.headers)


# Re-exported so operators can see the retention next to the gateway timeout.
SLICE_JOB_RETENTION_S = DEFAULT_RETENTION_S
