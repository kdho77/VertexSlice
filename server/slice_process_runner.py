"""Run one prepared slice in a spawned child (native ApexCore holds the GIL)."""

from __future__ import annotations

import importlib
import os
import time
from pathlib import Path

from server.jobs import PreparedSlice


class SliceProcessError(Exception):
    """Pickle-safe copy of a slice failure, rebuilt into the original type in the parent."""

    def __init__(
        self,
        module: str,
        qualname: str,
        exc_args: tuple,
        status_code: int | None,
        detail: object,
        headers: dict[str, str] | None,
    ):
        text = detail if isinstance(detail, str) else (exc_args[0] if exc_args else qualname)
        super().__init__(str(text))
        self.module = module
        self.qualname = qualname
        self.exc_args = exc_args
        self.status_code = status_code
        self.detail = detail
        self.headers = headers


def pool_initializer() -> None:
    """Mark this process as a slice child before server.app builds its own queue."""
    os.environ["VERTEXSLICE_SLICE_CHILD"] = "1"
    from server.app import run_prepared_slice

    run_prepared_slice  # imported so the first slice does not pay for it


def prepared_to_blob(prepared: PreparedSlice) -> dict:
    return {
        "model_bytes": prepared.model_bytes,
        "suffix": prepared.suffix,
        "filename": prepared.filename,
        "profile_id": prepared.profile_id,
        "material_id": prepared.material_id,
        "overrides": dict(prepared.overrides),
        "belt_insole_place": prepared.belt_insole_place,
        "timeout_s": prepared.timeout_s,
    }


def freeze_slice_error(exc: BaseException) -> SliceProcessError:
    headers = getattr(exc, "headers", None)
    if headers is not None:
        headers = {str(key): str(value) for key, value in dict(headers).items()}
    detail = getattr(exc, "detail", None)
    if detail is not None and not isinstance(detail, (str, int, float)):
        detail = str(detail)
    args = tuple(arg if isinstance(arg, (str, int, float)) else str(arg) for arg in exc.args)
    status = getattr(exc, "status_code", None)
    return SliceProcessError(type(exc).__module__, type(exc).__qualname__, args, status, detail, headers)


def reraise_slice_process_error(exc: SliceProcessError) -> None:
    cls = getattr(importlib.import_module(exc.module), exc.qualname)
    if exc.status_code is not None:
        try:
            raise cls(status_code=exc.status_code, detail=exc.detail, headers=exc.headers) from None
        except TypeError:
            pass
    raise cls(*exc.exc_args) from None


def _isolation_probe(blob: dict) -> tuple[str, dict[str, str]]:
    """Test hook. VERTEXSLICE_ISOLATION_PROBE=1 makes the child wait, then return fixed bytes.

    The parent records the pid, kills one child, and checks the other child's
    bytes. Production does not set the variable. No model is read.
    """
    pid_dir = os.environ.get("VERTEXSLICE_ISOLATION_PID_DIR", "")
    name = str(blob.get("filename") or "slice")
    if pid_dir:
        Path(pid_dir, f"{name}.pid").write_text(str(os.getpid()), encoding="ascii")
    release = os.environ.get("VERTEXSLICE_ISOLATION_RELEASE", "")
    deadline = time.monotonic() + 30.0
    while time.monotonic() < deadline:
        if release and os.path.exists(release):
            break
        time.sleep(0.05)
    else:
        raise RuntimeError("isolation probe was not released")
    return f"; probe {name}\n", {"X-Slice-Seconds": "0.010"}


def run_prepared_blob(blob: dict) -> tuple[str, dict[str, str]]:
    if os.environ.get("VERTEXSLICE_ISOLATION_PROBE") == "1":
        return _isolation_probe(blob)
    from server.app import run_prepared_slice
    from server.profile_registry import get_profile

    profile = get_profile(blob["profile_id"], material=blob["material_id"])
    if profile is None:
        raise RuntimeError(f"Unknown profile_id: {blob['profile_id']}")
    prepared = PreparedSlice(
        model_bytes=blob["model_bytes"],
        suffix=blob["suffix"],
        filename=blob["filename"],
        profile_id=blob["profile_id"],
        material_id=blob["material_id"],
        profile=profile,
        overrides=dict(blob["overrides"]),
        belt_insole_place=blob["belt_insole_place"],
        timeout_s=blob["timeout_s"],
    )
    try:
        return run_prepared_slice(prepared)
    except SliceProcessError:
        raise
    except Exception as exc:
        raise freeze_slice_error(exc) from None
