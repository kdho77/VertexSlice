"""Per-phase perf_counter spans for one native slice.

The clock records time. It does not choose geometry, feeds, extrusion, or
travel. ``VERTEXSLICE_PHASE_PROFILE=0`` turns the clock off. G-code stays
the same either way.

Slice phases are disjoint, so their sum fits inside ``slice_s``. Region
phases are the two steps inside ``region_verify_s`` and are not part of
that sum.

``mesh_section_s`` is ``sections_of`` / ``_cut_shell`` and modifier sections.
``layer_plan_s`` is contours, walls, and density prep, without gyroid time.
``gyroid_s`` is ``_gyroid_in`` only.
``travel_s`` is path connects, motion optimization, and
``_enforce_apexlight_zero_cross``. Retraction words written with the G-code
stay in ``emit_s``.
``emit_s`` is the G-code text.
``validate_s`` is ``_validate`` / ``motion_defects``.
"""
from __future__ import annotations

import math
import os
import time

SLICE_PHASE_KEYS = (
    "mesh_section_s",
    "layer_plan_s",
    "gyroid_s",
    "travel_s",
    "emit_s",
    "validate_s",
)

REGION_PHASE_KEYS = (
    "region_load_s",
    "region_measure_s",
)

_OFF = {"0", "false", "off", "no"}


def phase_profile_enabled(explicit: bool | None = None) -> bool:
    """Default on. An explicit bool wins over the environment."""
    if explicit is not None:
        return bool(explicit)
    raw = os.environ.get("VERTEXSLICE_PHASE_PROFILE", "").strip().lower()
    return raw not in _OFF


def _nonnegative(value) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number) or number < 0.0:
        return 0.0
    return number


def phase_summary(raw: dict | None, keys=SLICE_PHASE_KEYS) -> dict[str, float]:
    """Every key in ``keys``, each finite and >= 0. Missing keys are 0."""
    source = raw or {}
    return {key: _nonnegative(source.get(key, 0.0)) for key in keys}


def format_phase_tokens(summary: dict[str, float]) -> str:
    """Space-separated ``key=seconds`` at millisecond resolution, log order."""
    return " ".join(f"{key}={summary[key]:.3f}" for key in summary)


def phases_fit_budget(
    phases: dict | None,
    budget_s: float,
    tolerance: float = 0.05,
    keys=SLICE_PHASE_KEYS,
) -> bool:
    """True when ``keys`` sum to at most ``budget_s`` plus tolerance."""
    summary = phase_summary(phases, keys=keys)
    return sum(summary.values()) <= float(budget_s) + float(tolerance)


class PhaseClock:
    """Accumulates one slice. Disabled clocks do not read the timer."""

    __slots__ = ("enabled", "phases")

    def __init__(self, enabled: bool | None = None) -> None:
        self.enabled = phase_profile_enabled(enabled)
        self.phases = {key: 0.0 for key in SLICE_PHASE_KEYS}

    def add(self, key: str, seconds: float) -> None:
        if not self.enabled:
            return
        self.phases[key] = self.phases.get(key, 0.0) + _nonnegative(seconds)

    def begin(self, key: str):
        if not self.enabled:
            return None
        return (key, time.perf_counter())

    def end(self, token) -> None:
        if token is None:
            return
        key, started = token
        self.add(key, time.perf_counter() - started)

    def summary(self) -> dict[str, float] | None:
        if not self.enabled:
            return None
        return phase_summary(self.phases)
