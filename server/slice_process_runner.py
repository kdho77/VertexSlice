"""Run one prepared slice in a spawned child (native ApexCore holds the GIL)."""

from __future__ import annotations

import importlib
import os
import time
from pathlib import Path

from server.jobs import PreparedSlice


class SliceProcessError(Exception):
    """Pickle-safe copy of a slice failure, rebuilt into the original type in the parent.

    BaseException's default pickle calls ``cls(*exc.args)``. ``args`` is only the
    message, so the parent used to die in ``ForkingPickler.loads`` with
    ``TypeError: SliceProcessError.__init__() missing 5 required positional
    arguments`` and then mark that slot's pool broken. ``__reduce__`` passes every
    field the constructor requires.
    """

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
        self.exc_args = tuple(exc_args)
        self.status_code = status_code
        self.detail = detail
        self.headers = None if headers is None else {str(key): str(value) for key, value in dict(headers).items()}

    def __reduce__(self):
        return (
            SliceProcessError,
            (self.module, self.qualname, self.exc_args, self.status_code, self.detail, self.headers),
        )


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
        "printer_id": prepared.printer_id,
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


def reraise_slice_payload(payload: dict) -> None:
    """Rebuild the child failure from the plain dict the worker returned."""
    args = payload.get("exc_args") or ()
    reraise_slice_process_error(
        SliceProcessError(
            str(payload.get("module") or ""),
            str(payload.get("qualname") or "Exception"),
            tuple(args),
            payload.get("status_code"),
            payload.get("detail"),
            payload.get("headers"),
        )
    )


def raise_error_probe(filename: str) -> None:
    """Raise a synthetic failure for a ``probe-`` filename. Any other name returns.

    ``VERTEXSLICE_ERROR_PROBE=1`` is the only switch. Production leaves it unset,
    so a real upload name cannot take this path. The model bytes are not read.
    """
    name = filename or ""
    if not name.startswith("probe-"):
        return
    kind, _, rest = name.partition("|")
    if kind == "probe-http":
        from fastapi import HTTPException

        code_text, _, detail = rest.partition("|")
        raise HTTPException(
            status_code=int(code_text),
            detail=detail,
            headers={"X-Slice-Seconds": "1.500", "X-Test-Marker": "kept"},
        )
    if kind == "probe-native":
        from server.chains.apex_core import NativeSliceFailed

        raise NativeSliceFailed(rest)
    if kind == "probe-runtime":
        raise RuntimeError(rest)
    raise RuntimeError("unknown slice error probe")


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


def _error_dict(exc: BaseException) -> dict:
    """Fields the parent needs. No traceback, model bytes, or filename."""
    frozen = exc if isinstance(exc, SliceProcessError) else freeze_slice_error(exc)
    return {
        "ok": False,
        "module": frozen.module,
        "qualname": frozen.qualname,
        "exc_args": tuple(frozen.exc_args),
        "status_code": frozen.status_code,
        "detail": frozen.detail,
        "headers": frozen.headers,
    }


def _run_prepared_blob(blob: dict) -> tuple[str, dict[str, str]]:
    if os.environ.get("VERTEXSLICE_ISOLATION_PROBE") == "1":
        return _isolation_probe(blob)
    if os.environ.get("VERTEXSLICE_ERROR_PROBE") == "1":
        raise_error_probe(str(blob.get("filename") or ""))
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
        printer_id=blob.get("printer_id") or "apex_v2",
    )
    return run_prepared_slice(prepared)


def run_prepared_blob(blob: dict) -> dict:
    """Run one slice. Failures return a plain dict so the pool stays usable.

    Raising across ``ProcessPoolExecutor`` pickles the exception. A child
    failure that cannot be unpickled is not delivered: the queue thread marks
    that whole pool broken and the client sees ``BrokenProcessPool``. Returning
    the status, detail, and headers as data keeps the worker alive.
    """
    try:
        text, headers = _run_prepared_blob(blob)
    except Exception as exc:
        return _error_dict(exc)
    return {"ok": True, "text": text, "headers": dict(headers)}
