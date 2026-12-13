"""Engine phase-clock helpers for the HTTP timing line.

Loaded by file path so ``server`` does not depend on the engine directory
being on ``sys.path``. The clock module has no slicer imports.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

_PATH = (
    Path(__file__).resolve().parents[1]
    / "experiments"
    / "native_slicer_handoff"
    / "engine"
    / "phase_clock.py"
)

_module = None


def clock_module():
    global _module
    if _module is None:
        spec = importlib.util.spec_from_file_location("vertexslice_phase_clock", _PATH)
        if spec is None or spec.loader is None:
            raise ImportError(f"phase clock missing: {_PATH}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _module = module
    return _module


def phase_summary(raw: dict | None, keys=None) -> dict[str, float]:
    module = clock_module()
    if keys is None:
        return module.phase_summary(raw)
    return module.phase_summary(raw, keys=keys)


def format_phase_tokens(summary: dict[str, float]) -> str:
    return clock_module().format_phase_tokens(summary)


def phases_fit_budget(phases: dict | None, budget_s: float, tolerance: float = 0.05, keys=None) -> bool:
    if keys is None:
        return clock_module().phases_fit_budget(phases, budget_s, tolerance)
    return clock_module().phases_fit_budget(phases, budget_s, tolerance, keys=keys)


def slice_phase_keys() -> tuple[str, ...]:
    return tuple(clock_module().SLICE_PHASE_KEYS)


def region_phase_keys() -> tuple[str, ...]:
    return tuple(clock_module().REGION_PHASE_KEYS)


def phase_profile_enabled(explicit: bool | None = None) -> bool:
    return clock_module().phase_profile_enabled(explicit)


def new_phase_clock(enabled: bool | None = None, keys=None):
    """A clock for slice keys, or for ``keys`` when the caller names them."""
    module = clock_module()
    if keys is None:
        return module.PhaseClock(enabled)
    return module.PhaseClock(enabled, keys=keys)


SLICE_PHASE_KEYS = slice_phase_keys()
REGION_PHASE_KEYS = region_phase_keys()
