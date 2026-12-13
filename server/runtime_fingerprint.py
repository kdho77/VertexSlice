"""Short fingerprint of the native runtime files this process loaded.

GET /health adds ``runtime_fingerprint`` beside the existing OrthoCAD cache
field ``build``. The file hash is the leading 16 hex digits of SHA-256 over
the four runtime sources, in a fixed order. ``git_sha`` and ``image`` are
environment values when the deploy set them. They are not mixed into the
file hash.
"""
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

APP_ROOT = Path(os.environ.get("VERTEXSLICE_APP_ROOT", str(Path(__file__).resolve().parents[1])))

# Fixed order. A missing file is hashed as the token "missing" so the digest
# still changes if a deploy drops one of these sources.
RUNTIME_FILES = (
    "experiments/native_slicer_handoff/engine/native_orthotic.py",
    "experiments/native_slicer_handoff/engine/native_validate.py",
    "server/app.py",
    "server/region_infill.py",
)

_SHORT = 16
_lock = threading.Lock()
_files_sha: str | None = None


def _git_sha() -> str:
    for name in ("GIT_SHA", "RAILWAY_GIT_COMMIT_SHA"):
        raw = os.environ.get(name, "").strip()
        if raw:
            return raw
    return ""


def _image() -> str:
    for name in ("VERTEXSLICE_IMAGE", "RAILWAY_DEPLOYMENT_ID"):
        raw = os.environ.get(name, "").strip()
        if raw:
            return raw
    return ""


def files_sha256(root: Path | None = None) -> str:
    """Leading 16 hex digits of SHA-256 over ``RUNTIME_FILES`` under ``root``."""
    base = root or APP_ROOT
    digest = hashlib.sha256()
    for rel in RUNTIME_FILES:
        path = base / rel
        digest.update(rel.encode("utf-8") + b"\0")
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"missing")
        digest.update(b"\0")
    return digest.hexdigest()[:_SHORT]


def compute_runtime_fingerprint(root: Path | None = None) -> dict[str, str]:
    """File hash for ``root`` plus the current git and image environment."""
    return {
        "files_sha256": files_sha256(root),
        "git_sha": _git_sha(),
        "image": _image(),
    }


def current_fingerprint() -> dict[str, str]:
    """Process fingerprint. The file hash is computed once. Env is read live."""
    global _files_sha
    with _lock:
        if _files_sha is None:
            _files_sha = files_sha256()
        files = _files_sha
    return {
        "files_sha256": files,
        "git_sha": _git_sha(),
        "image": _image(),
    }
