"""Opt-in capture of a native slice failure.

``VERTEXSLICE_FAILURE_CAPTURE=1`` writes a repro bundle on HTTP 422 or a
slicing failure. Unset, ``capture_failure`` returns before it hashes, formats,
or touches the filesystem. ``on_success`` never captures, even when the flag
is on: a successful slice has no bundle and no diagnostic allocation.

The bundle stores the mesh bytes and redacted metadata. Filenames, emails,
phone numbers, home paths, and token assignments are not kept.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ENV_FLAG = "VERTEXSLICE_FAILURE_CAPTURE"
ENV_DIR = "VERTEXSLICE_FAILURE_CAPTURE_DIR"
SCHEMA = "vertexslice.failure_capture.v1"

_ON = frozenset({"1", "true", "yes", "on"})
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"\+?\d(?:[\d\-\s().]{6,}\d)")
_HOME = re.compile(r"(?:/home/|/Users/|[A-Za-z]:\\Users\\)[^\s\"']+")
_SECRET = re.compile(r"(?i)\b(api[_-]?key|authorization|bearer|password|token)\s*[:=]\s*\S+")


def enabled() -> bool:
    return os.environ.get(ENV_FLAG, "").strip().lower() in _ON


def on_success() -> None:
    """Success hook. There is nothing to capture, whether or not the flag is set."""
    return None


def redact_text(text: str) -> str:
    cleaned = _EMAIL.sub("[redacted-email]", text or "")
    cleaned = _PHONE.sub("[redacted-phone]", cleaned)
    cleaned = _HOME.sub("[redacted-path]", cleaned)
    cleaned = _SECRET.sub(lambda match: f"{match.group(1)}=[redacted]", cleaned)
    return cleaned


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _prepared_view(prepared: Any) -> dict[str, Any]:
    """Metadata that is not a patient identifier. The filename is only a digest."""
    if prepared is None:
        return {}
    view: dict[str, Any] = {}
    for key in ("material_id", "profile_id", "printer_id"):
        value = getattr(prepared, key, None)
        if value is not None:
            view[key] = redact_text(str(value))
    overrides = getattr(prepared, "overrides", None)
    if isinstance(overrides, dict):
        kept = {}
        for name in ("sparse_infill_density", "print_direction", "wall_loops"):
            if name in overrides and overrides[name] is not None:
                kept[name] = redact_text(str(overrides[name]))
        if kept:
            view["overrides"] = kept
    filename = getattr(prepared, "filename", None)
    if isinstance(filename, str) and filename:
        view["filename_sha256"] = _sha256(filename.encode("utf-8", errors="replace"))
    blob = getattr(prepared, "model_bytes", None)
    if isinstance(blob, (bytes, bytearray)) and blob:
        view["input_bytes"] = len(blob)
        view["input_sha256"] = _sha256(bytes(blob))
        view["_input"] = bytes(blob)
    return view


def _checks(detail: str) -> list[str]:
    marker = "validation failed:"
    if marker not in detail:
        return []
    tail = detail.split(marker, 1)[1]
    head = tail.split(":", 1)[0]
    return [part.strip() for part in head.split(",") if part.strip()]


def capture_failure(exc: BaseException, status: int | None = None, prepared: Any = None) -> Path | None:
    """Write one bundle, or return None without further work when capture is off."""
    if not enabled():
        return None
    directory = Path(os.environ.get(ENV_DIR, "").strip() or "/tmp/vertexslice-failure-capture")
    view = _prepared_view(prepared)
    payload = view.pop("_input", b"")
    detail = redact_text(str(exc))
    filename = getattr(prepared, "filename", None) if prepared is not None else None
    if isinstance(filename, str) and filename:
        detail = detail.replace(filename, "[redacted-filename]")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    digest = view.get("input_sha256") or _sha256(detail.encode("utf-8"))
    folder = directory / f"{stamp}-{digest[:12]}"
    folder.mkdir(parents=True, exist_ok=True)
    meta = {
        "schema": SCHEMA,
        "captured_at": stamp,
        "status": status,
        "error_type": type(exc).__name__,
        "detail": detail,
        "checks": _checks(detail),
        "native": True,
        "engine": "vertexslice-native",
    }
    meta.update(view)
    (folder / "meta.json").write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if payload:
        suffix = Path(str(filename)).suffix.lower() if isinstance(filename, str) else ""
        if suffix not in (".stl", ".3mf"):
            suffix = ".bin"
        (folder / f"input{suffix}").write_bytes(payload)
    return folder
