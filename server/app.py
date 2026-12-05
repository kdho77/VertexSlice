"""VertexSlice headless slicing HTTP API."""
from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import tempfile
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.requests import Request
from starlette.responses import Response

from server import build_info
from server.job_store import IdempotencyConflict, QueueFull, StoredJob, job_exec_timeout_s, job_store_from_env
from server.jobs import DEFAULT_RETENTION_S, PreparedSlice, SliceJobQueue
from server.profile_registry import (
    DEFAULT_MATERIAL_ID,
    applied_infill_density,
    get_profile,
    list_materials,
    list_profiles,
    resolve_material,
)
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
# Sync /v1/slice only. POST /v1/slice/jobs uses job_exec_timeout_s() (415s from
# the 166s ApexLight benchmark) and does not include queue wait in that limit.
SLICE_GATEWAY_TIMEOUT_S = 260

API_KEY = os.environ.get("VERTEXSLICE_API_KEY", "dev-change-me")
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # Workers exist before the first submission. A restarted process also
    # requeues jobs whose previous worker is not in this boot.
    slice_queue.start()
    yield


app = FastAPI(title="VertexSlice Headless Slicer", version="0.1.0", lifespan=_lifespan)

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


build_info.start()


@app.get("/health")
def health():
    # "build" keys OrthoCAD's G-code cache: a different build never reuses cached G-code.
    return {"status": "ok", "service": "vertexslice-slicer", "build": build_info.current_build()}


@app.get("/v1/materials")
def materials(_: None = Depends(require_api_key)):
    return {
        "materials": list_materials(),
        "default": DEFAULT_MATERIAL_ID,
    }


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


async def _validated_slice(
    profile_id: str,
    model: UploadFile,
    wall_loops: str | None,
    infill_density: str | None,
    print_direction: str | None,
    belt_insole_place: bool,
    material: str | None,
    timeout_s: int = SLICE_GATEWAY_TIMEOUT_S,
) -> PreparedSlice:
    """Same 4xx checks as POST /v1/slice, before a slice is queued."""
    try:
        material_spec = resolve_material(material)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    profile = get_profile(profile_id, material=material_spec.material_id)
    if profile is None:
        raise HTTPException(status_code=400, detail=f"Unknown profile_id: {profile_id}")

    model_bytes = await _read_upload(model)
    try:
        overrides = parse_slice_overrides(wall_loops, infill_density, print_direction)
        overrides["print_direction"] = validate_print_direction(print_direction)
        overrides["sparse_infill_density"] = applied_infill_density(profile.profile_id, infill_density)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if "wall_loops" not in overrides and material_spec.default_wall_loops is not None:
        overrides["wall_loops"] = material_spec.default_wall_loops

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
        timeout_s=timeout_s,
    )


def _drill_delay_s(prepared: PreparedSlice) -> float:
    raw = prepared.model_bytes
    if raw.startswith(b"DRILL_SLEEP="):
        line = raw.split(b"\n", 1)[0].decode("ascii", "replace")
        try:
            return max(0.0, float(line.split("=", 1)[1]))
        except ValueError:
            return 0.0
    try:
        return max(0.0, float(os.environ.get("VERTEXSLICE_SLICE_DRILL_S", "0") or 0))
    except ValueError:
        return 0.0


def _drill_slice(prepared: PreparedSlice) -> tuple[str, dict[str, str]]:
    """Local load-test stand-in. Railway's start command refuses this unless explicitly allowed."""
    delay = _drill_delay_s(prepared)
    deadline = time.monotonic() + delay
    while time.monotonic() < deadline:
        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
    log_path = os.environ.get("VERTEXSLICE_DRILL_LOG", "").strip()
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(hashlib.sha256(prepared.model_bytes).hexdigest() + "\n")
    return (
        f";drill {prepared.profile_id}\n",
        {
            "X-Slice-Seconds": f"{delay:.3f}",
            "X-Peak-RSS-KB": "0",
            "X-Profile-Id": prepared.profile_id,
            "X-Material": prepared.material_id,
            "X-Chain": "drill",
        },
    )


def run_prepared_slice(prepared: PreparedSlice) -> tuple[str, dict[str, str]]:
    """Run one slice. Raises the same exceptions the sync handler turns into HTTP errors.

    `slice_stl` is the module global so tests that patch `server.app.slice_stl` still apply.
    The drill branch is off unless VERTEXSLICE_SLICE_DRILL=1, which the process supervisor rejects.
    """
    if os.environ.get("VERTEXSLICE_SLICE_DRILL") == "1":
        return _drill_slice(prepared)
    tmpdir = Path(tempfile.mkdtemp(prefix="vertexslice_upload_"))
    try:
        dest = tmpdir / f"model{prepared.suffix}"
        dest.write_bytes(prepared.model_bytes)
        overrides = prepared.overrides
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
        gcode_text = gcode_path.read_text(encoding="utf-8", errors="replace")
        region_report = None
        if is_3mf_file(dest, filename=prepared.filename):
            from server.region_infill import format_region_failure, verify_sliced_regions

            global_pct = float(str(overrides["sparse_infill_density"]).rstrip("%"))
            engine = "native" if str(stats.get("native") or "") == "1" else "orca"
            region_report = verify_sliced_regions(
                dest,
                gcode_text,
                material=prepared.material_id,
                global_density_pct=global_pct,
                print_direction=str(overrides.get("print_direction") or DEFAULT_PRINT_DIRECTION),
                belt_insole_place=prepared.belt_insole_place,
                y_offset_fallback=stats.get("belt_y_mach_offset_mm"),
                engine=engine,
            )
            if region_report["prepared"] and region_report["verified"] < region_report["prepared"]:
                raise HTTPException(
                    status_code=422,
                    detail=format_region_failure(region_report),
                    headers={
                        "X-VertexSlice-Regions": str(region_report["verified"]),
                        "X-VertexSlice-Regions-Verified": str(region_report["verified"]),
                        "X-VertexSlice-Regions-Prepared": str(region_report["prepared"]),
                    },
                )
        headers = {
            "X-Slice-Seconds": str(stats.get("elapsed_s", "")),
            "X-Peak-RSS-KB": str(stats.get("peak_rss_kb") or ""),
            "X-Profile-Id": prepared.profile_id,
            "X-Material": prepared.material_id,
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
    )


# Job rows sit in the store selected by VERTEXSLICE_JOB_STORE (memory unless
# redis or postgres is set). Jobs run in a child process; sync /v1/slice does not.
slice_queue = SliceJobQueue(
    run_prepared_slice,
    build_prepared_slice,
    job_store_from_env(),
    isolate=True,
)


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
        description="Filament: apex_core (default), apex_forge, apex_bounce, apex_light",
    ),
    _: None = Depends(require_api_key),
):
    prepared = await _validated_slice(
        profile_id, model, wall_loops, infill_density, print_direction, belt_insole_place, material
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
        description="Filament: apex_core (default), apex_forge, apex_bounce, apex_light",
    ),
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    _: None = Depends(require_api_key),
):
    # Same multipart fields and the same 4xx as POST /v1/slice. Keep the two signatures together.
    # Profile and upload checks run before the idempotency key so those 4xx bodies stay identical.
    # The execution limit is the benchmark cap, not SLICE_GATEWAY_TIMEOUT_S.
    prepared = await _validated_slice(
        profile_id,
        model,
        wall_loops,
        infill_density,
        print_direction,
        belt_insole_place,
        material,
        timeout_s=job_exec_timeout_s(),
    )
    key = _require_idempotency_key(idempotency_key)
    try:
        job_id, position, created = await asyncio.to_thread(
            slice_queue.enqueue,
            prepared,
            uuid.uuid4().hex,
            idempotency_key=key,
            request_hash=_request_hash(prepared),
        )
    except QueueFull as exc:
        raise HTTPException(
            status_code=429,
            detail="slice queue is full",
            headers={"Retry-After": str(exc.retry_after_s)},
        ) from exc
    except IdempotencyConflict as exc:
        raise HTTPException(
            status_code=409,
            detail="Idempotency-Key was already used for a different slice request",
        ) from exc
    if not created:
        view = await asyncio.to_thread(slice_queue.get, job_id)
        return JSONResponse(
            {
                "job_id": job_id,
                "status": view.status if view is not None else "queued",
                "position": view.position if view is not None else None,
            },
            status_code=200,
        )
    return JSONResponse({"job_id": job_id, "status": "queued", "position": position}, status_code=202)


def _require_idempotency_key(value: str | None) -> str:
    if value is None or not str(value).strip():
        raise HTTPException(status_code=400, detail="Idempotency-Key is required")
    try:
        parsed = uuid.UUID(str(value).strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Idempotency-Key must be a UUID") from exc
    return str(parsed)


def _request_hash(prepared: PreparedSlice) -> str:
    digest = hashlib.sha256()
    digest.update(prepared.profile_id.encode())
    digest.update(b"\0")
    digest.update(prepared.material_id.encode())
    digest.update(b"\0")
    digest.update(prepared.suffix.encode())
    digest.update(b"\0")
    digest.update((prepared.filename or "").encode())
    digest.update(b"\0")
    digest.update(b"1" if prepared.belt_insole_place else b"0")
    digest.update(b"\0")
    digest.update(json_overrides(prepared.overrides))
    digest.update(b"\0")
    digest.update(hashlib.sha256(prepared.model_bytes).digest())
    return digest.hexdigest()


def json_overrides(overrides: dict) -> bytes:
    import json

    return json.dumps(overrides, sort_keys=True, separators=(",", ":")).encode()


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
            raise HTTPException(status_code=409, detail=view.error or "job failed")
        raise HTTPException(status_code=409, detail="job has not finished")
    return PlainTextResponse(content=view.gcode, media_type="text/plain", headers=view.headers)


# Re-exported so operators can see the retention next to the gateway timeout.
SLICE_JOB_RETENTION_S = DEFAULT_RETENTION_S
