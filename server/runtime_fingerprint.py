"""Short fingerprint of the runtime files this process loaded.

GET /health adds ``runtime_fingerprint`` beside the existing OrthoCAD cache
field ``build``. The file hash is the leading 16 hex digits of SHA-256 over
the runtime sources, in a fixed order. ``git_sha``, ``image``, and
``deployment_id`` are environment values when the deploy set them. They are
not mixed into the file hash.

``image`` is ``VERTEXSLICE_IMAGE`` (container image or digest). It stays
empty when that variable is unset. ``deployment_id`` is
``RAILWAY_DEPLOYMENT_ID`` and is never copied into ``image``.
"""
from __future__ import annotations

import hashlib
import os
import threading
from pathlib import Path

APP_ROOT = Path(os.environ.get("VERTEXSLICE_APP_ROOT", str(Path(__file__).resolve().parents[1])))

_ENGINE = "experiments/native_slicer_handoff/engine"

# Fixed order through the named sources. Chain modules and printer profiles
# are appended, each group sorted, so a new file still moves the digest.
_BEFORE_CHAINS = (
    f"{_ENGINE}/native_orthotic.py",
    f"{_ENGINE}/native_validate.py",
    "server/app.py",
    "server/region_infill.py",
    f"{_ENGINE}/toolpath_opt.py",
    f"{_ENGINE}/gyroid.py",
    f"{_ENGINE}/constants.py",
    f"{_ENGINE}/extrusion.py",
    f"{_ENGINE}/vylon.py",
)

_AFTER_CHAINS = (
    "server/threemf_modifiers.py",
    "server/jobs.py",
    f"{_ENGINE}/phase_clock.py",
    "server/printers.py",
    "server/final_gcode.py",
)

_SHORT = 16
_lock = threading.Lock()
_files_sha: str | None = None
_profile_rels: tuple[str, ...] | None = None


def _printer_profile_rels() -> tuple[str, ...]:
    """IdeaFormer files the profile registry opens at slice time, sorted."""
    global _profile_rels
    if _profile_rels is not None:
        return _profile_rels
    from server.profile_registry import MACHINE, REPO_ROOT, _MATERIALS, _REGISTRY

    found = {Path(MACHINE)}
    for spec in _MATERIALS.values():
        found.add(Path(spec.filament))
    for profile in _REGISTRY.values():
        found.add(Path(profile.machine))
        found.add(Path(profile.process))
        found.add(Path(profile.filament))
    root = REPO_ROOT.resolve()
    rels = []
    for path in found:
        rels.append(path.resolve().relative_to(root).as_posix())
    _profile_rels = tuple(sorted(set(rels)))
    return _profile_rels


def _chain_rels(root: Path) -> tuple[str, ...]:
    chains = root / "server" / "chains"
    if not chains.is_dir():
        return ()
    rels = [path.relative_to(root).as_posix() for path in chains.glob("*.py") if path.is_file()]
    return tuple(sorted(rels))


def runtime_file_list(root: Path | None = None) -> tuple[str, ...]:
    """Runtime sources hashed for this root, in digest order."""
    base = root or APP_ROOT
    return _BEFORE_CHAINS + _chain_rels(base) + _AFTER_CHAINS + _printer_profile_rels()


def _git_sha() -> str:
    for name in ("GIT_SHA", "RAILWAY_GIT_COMMIT_SHA"):
        raw = os.environ.get(name, "").strip()
        if raw:
            return raw
    return ""


def _image() -> str:
    return os.environ.get("VERTEXSLICE_IMAGE", "").strip()


def _deployment_id() -> str:
    return os.environ.get("RAILWAY_DEPLOYMENT_ID", "").strip()


def files_sha256(root: Path | None = None) -> str:
    """Leading 16 hex digits of SHA-256 over ``runtime_file_list`` under ``root``.

    A missing file is hashed as the token ``missing`` so the digest still
    changes if a deploy drops one of these sources.
    """
    base = root or APP_ROOT
    digest = hashlib.sha256()
    for rel in runtime_file_list(base):
        path = base / rel
        digest.update(rel.encode("utf-8") + b"\0")
        if path.is_file():
            digest.update(path.read_bytes())
        else:
            digest.update(b"missing")
        digest.update(b"\0")
    return digest.hexdigest()[:_SHORT]


def compute_runtime_fingerprint(root: Path | None = None) -> dict[str, str]:
    """File hash for ``root`` plus the current git, image, and deployment id."""
    return {
        "files_sha256": files_sha256(root),
        "git_sha": _git_sha(),
        "image": _image(),
        "deployment_id": _deployment_id(),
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
        "deployment_id": _deployment_id(),
    }
