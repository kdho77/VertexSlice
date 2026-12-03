"""PodoPrinter 1.2 mm nozzle, line widths, flow, and speeds.

Production Apex profiles stay at 1.0 mm. This overlay is applied to the
flattened machine and process JSON the production chain is about to hand to
orca-slicer, and only when the printer is PodoPrinter SOLE. Line widths and
the nozzle are 1.2 mm. Outer and inner wall speeds and the infill speeds
that were 26 mm/s are 18 mm/s. ``print_flow_ratio`` 1.15 is stored on the
profile and applied to the finished chain's extrusion, because ApexCore's
forefoot match rewrites bead E from width. Filament flow, feature flow
ratios, temperatures, layer height, retraction, wall count, gyroid, and
infill density are not written. The model path is not changed, so no leader
block is added.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

PROFILE_DIR = Path(__file__).resolve().parent / "profiles"
WRAPPER = Path(__file__).resolve().parent / "orca_width_wrapper.py"

WIDTH_KEYS = (
    "line_width",
    "initial_layer_line_width",
    "outer_wall_line_width",
    "inner_wall_line_width",
    "sparse_infill_line_width",
    "internal_solid_infill_line_width",
    "top_surface_line_width",
)

_ENV_KEYS = ("ORCA_SLICER_BIN", "PODO_REAL_ORCA", "PODO_MATERIAL", "PODO_LINE_WIDTH_MM")

PRINT_FLOW_KEY = "print_flow_ratio"
PRINT_FLOW_RATIO = "1.15"
WALL_SPEED_MM_S = "18"
# Outer wall and these infill speeds are 26 mm/s on the production chain.
# 18/26 keeps infill volumetric flow under the previous outer-wall rate once
# print_flow_ratio is 1.15. Inner wall was 42 mm/s and is set to 18 as well.
SPEED_KEYS = (
    "outer_wall_speed",
    "inner_wall_speed",
    "sparse_infill_speed",
    "internal_solid_infill_speed",
    "gap_infill_speed",
    "top_surface_speed",
)


def overlay_path(material: str) -> Path:
    if material == "apex_core":
        return PROFILE_DIR / "podoprinter_apex_core.json"
    if material == "apex_light":
        return PROFILE_DIR / "podoprinter_apex_light.json"
    raise ValueError(f"PodoPrinter has no process profile for {material}")


def load_overlay(material: str) -> dict:
    data = json.loads(overlay_path(material).read_text(encoding="utf-8"))
    if data.get("material") != material:
        raise ValueError(f"{overlay_path(material).name} is not the {material} profile")
    if str(data.get("nozzle_diameter")) != "1.2":
        raise ValueError("PodoPrinter nozzle_diameter must be 1.2")
    widths = data.get("line_widths_mm") or {}
    for key in WIDTH_KEYS:
        if str(widths.get(key)) != "1.2":
            raise ValueError(f"{material} {key} must be 1.2")
    if material == "apex_core" and data.get("foaming"):
        raise ValueError("ApexCore must not take foaming parameters")
    if material == "apex_light" and not data.get("foaming"):
        raise ValueError("ApexLight keeps its foaming settings")
    if data.get("leader"):
        raise ValueError("PodoPrinter profiles must not add a leader")
    if str(data.get("print_flow_ratio")) != PRINT_FLOW_RATIO:
        raise ValueError("PodoPrinter print_flow_ratio must be 1.15")
    speeds = data.get("speeds_mm_s") or {}
    for key in SPEED_KEYS:
        if str(speeds.get(key)) != WALL_SPEED_MM_S:
            raise ValueError(f"{material} {key} must be 18")
    if material == "apex_light" and str(data.get("filament_flow_ratio_kept")) != "0.72":
        raise ValueError("ApexLight filament flow stays 0.72")
    return data


def _assign(data: dict, key: str, value: str) -> None:
    current = data.get(key)
    data[key] = [value] if isinstance(current, list) else value


def apply_line_width(data: dict, material: str) -> list[str]:
    """Patch one flattened machine or process dict. Returns the keys written.

    A machine dict has ``nozzle_diameter`` and no line widths. A process dict
    has line widths and no nozzle. Filament flow and every other key stay.
    """
    spec = load_overlay(material)
    changed: list[str] = []
    if "nozzle_diameter" in data:
        _assign(data, "nozzle_diameter", str(spec["nozzle_diameter"]))
        changed.append("nozzle_diameter")
    if "line_width" in data or "outer_wall_line_width" in data:
        for key in WIDTH_KEYS:
            _assign(data, key, str(spec["line_widths_mm"][key]))
            changed.append(key)
    return changed


def apply_line_width_file(path: Path, material: str) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    changed = apply_line_width(data, material)
    if changed:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return changed


def apply_flow_and_speed(data: dict, material: str) -> list[str]:
    """Set wall and infill speeds on a process preset. Filament flow is not written.

    A machine or filament dict has no line widths and is left alone, so
    ApexLight's filament flow 0.72 stays on the filament preset. The profile
    ``print_flow_ratio`` is not copied into the slicer preset: ApexCore's
    forefoot match rewrites bead extrusion from width and would drop the toe
    off 1.15. The dialect applies that multiplier to the finished chain.
    """
    spec = load_overlay(material)
    if "line_width" not in data and "outer_wall_line_width" not in data:
        return []
    changed: list[str] = []
    for key in SPEED_KEYS:
        _assign(data, key, str(spec["speeds_mm_s"][key]))
        changed.append(key)
    # Touch the flow key so a profile without it fails here, not at slice time.
    if str(spec.get(PRINT_FLOW_KEY)) != PRINT_FLOW_RATIO:
        raise ValueError("PodoPrinter print_flow_ratio must be 1.15")
    return changed


def apply_flow_and_speed_file(path: Path, material: str) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    changed = apply_flow_and_speed(data, material)
    if changed:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return changed


def _is_wrapper(path: Path) -> bool:
    return path.name == WRAPPER.name


def find_real_orca() -> str | None:
    """The orca-slicer binary, never this repo's width wrapper."""
    candidates: list[Path] = []
    for key in ("PODO_REAL_ORCA", "ORCA_SLICER_BIN"):
        raw = os.environ.get(key, "").strip()
        if raw:
            candidates.append(Path(raw))
    repo = Path(__file__).resolve().parents[2]
    candidates.extend(
        [
            Path("/app/bin/orca-slicer"),
            repo / "build" / "src" / "Release" / "orca-slicer",
            repo / "build" / "src" / "Debug" / "orca-slicer",
            repo / "build" / "src" / "orca-slicer",
        ]
    )
    for path in candidates:
        if not path.is_file() or _is_wrapper(path):
            continue
        try:
            if path.stat().st_size < 500_000:
                continue
        except OSError:
            continue
        return str(path)
    return None


def install_podo_slicer_env(material: str) -> dict[str, str | None] | None:
    """Point the production chain at the width wrapper. No binary means no change.

    The Apex V2 path does not call this. Restoring the returned mapping puts
    the process environment back, so a later Apex slice in the same process
    still uses the real binary.
    """
    load_overlay(material)
    real = find_real_orca()
    if real is None:
        return None
    saved = {key: os.environ.get(key) for key in _ENV_KEYS}
    os.environ["PODO_REAL_ORCA"] = real
    os.environ["ORCA_SLICER_BIN"] = str(WRAPPER)
    os.environ["PODO_MATERIAL"] = material
    os.environ["PODO_LINE_WIDTH_MM"] = "1.2"
    return saved


def restore_slicer_env(saved: dict[str, str | None]) -> None:
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
