"""Import the native VertexSlice engine. Does not import or launch OrcaSlicer."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

_READY = False


def prepare() -> None:
    """Put the native engine, validation, and the production flags on the path."""
    global _READY
    if _READY:
        return
    for entry in (
        REPO,
        REPO / "validation",
        REPO / "experiments" / "native_slicer_handoff" / "engine",
        REPO / "scripts" / "g2b_heelmod",
    ):
        text = str(entry)
        if text not in sys.path:
            sys.path.insert(0, text)
    from check_travel_wall_crossings import apply_production_flags

    apply_production_flags()
    _READY = True


def orthotic():
    prepare()
    import native_orthotic

    return native_orthotic
