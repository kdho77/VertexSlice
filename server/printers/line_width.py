"""PodoPrinter 1.2 mm nozzle, line widths, and layer height.

Production Apex profiles stay at a 1.0 mm nozzle, 1.0 mm line widths, and
0.46 mm layer height. This overlay is applied to the flattened machine and
process JSON the production chain is about to hand to orca-slicer, and only
when the printer is PodoPrinter SOLE. The nozzle and every line width become
1.2 mm. Layer height, first-layer height, and the initial layer print height
become 0.552 mm, which is 0.46 times 1.2 and keeps the V2 height/width of
0.46. The belt virtual-Z step in the chain's 3MF is the same height times
sqrt(2). Speeds, infill, walls, temperatures, fan, retraction, and filament
flow are not written. The model path is not changed, so no leader block is
added, and extrusion is left to the slicer.
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import zipfile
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

# V2 production layer height is 0.46 mm on a 1.0 mm line. 0.46 * 1.2 = 0.552.
LAYER_HEIGHT_MM = "0.552"
V2_LAYER_HEIGHT_MM = 0.46
LAYER_KEYS = (
    "layer_height",
    "first_layer_height",
    "initial_layer_print_height",
)
_LAYER_OPTION = re.compile(r'(opt_key="layer_height">)([0-9]+(?:\.[0-9]+)?)')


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
    if "print_flow_ratio" in data or "speeds_mm_s" in data:
        raise ValueError("PodoPrinter overlay must not override flow or speed")
    heights = data.get("layer_height_mm") or {}
    for key in LAYER_KEYS:
        if str(heights.get(key)) != LAYER_HEIGHT_MM:
            raise ValueError(f"{material} {key} must be {LAYER_HEIGHT_MM}")
    if str(data.get("v2_layer_height_mm")) != "0.46":
        raise ValueError("PodoPrinter v2_layer_height_mm must stay 0.46")
    if material == "apex_light" and str(data.get("filament_flow_ratio_kept")) != "0.72":
        raise ValueError("ApexLight filament flow stays 0.72")
    return data


def _assign(data: dict, key: str, value: str) -> None:
    current = data.get(key)
    data[key] = [value] if isinstance(current, list) else value


def apply_line_width(data: dict, material: str) -> list[str]:
    """Patch one flattened machine or process dict. Returns the keys written.

    A machine dict has ``nozzle_diameter`` and no line widths. A process dict
    has line widths and the layer-height keys. Speeds, filament flow, and
    every other key stay.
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
        for key in LAYER_KEYS:
            if key in data:
                _assign(data, key, str(spec["layer_height_mm"][key]))
                changed.append(key)
    return changed


def _sparse_infill_width_override() -> str | None:
    """Wider infill bead for one slice. Unset on a normal PodoPrinter slice.

    The production chain reads ``VS_EXTRA_PO`` before this wrapper runs. The
    1.2 mm pass would otherwise put the infill width back to the wall width.
    """
    raw = os.environ.get("VS_EXTRA_PO", "").strip()
    if not raw:
        return None
    extra = json.loads(raw)
    if not isinstance(extra, dict):
        raise ValueError("VS_EXTRA_PO must be a JSON object")
    width = extra.get("sparse_infill_line_width")
    if width is None or str(width).strip() == "":
        return None
    return str(width)


def apply_line_width_file(path: Path, material: str) -> list[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    changed = apply_line_width(data, material)
    width = _sparse_infill_width_override()
    if width is not None and ("line_width" in data or "outer_wall_line_width" in data):
        _assign(data, "sparse_infill_line_width", width)
        if "sparse_infill_line_width" not in changed:
            changed.append("sparse_infill_line_width")
    if changed:
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return changed


def belt_layer_step_mm(material: str) -> float:
    """Virtual-Z spacing for a 45 degree belt: physical layer height times sqrt(2)."""
    spec = load_overlay(material)
    return float(spec["layer_height_mm"]["layer_height"]) * math.sqrt(2)


def patch_3mf_layer_height(path: Path, material: str) -> int:
    """Set the chain's belt layer step to the nozzle-scaled height.

    The production chain writes the 3MF before this wrapper runs, with
    virtual-Z spacing of 0.46 mm times sqrt(2). Orca reads that value as the
    belt step and does not scale it again. Returns how many options changed.
    """
    target = belt_layer_step_mm(material)
    v2_belt = V2_LAYER_HEIGHT_MM * math.sqrt(2)
    raw = path.read_bytes()
    try:
        source = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        return 0
    changed = 0
    out = io.BytesIO()
    with source, zipfile.ZipFile(out, "w") as dest:
        for info in source.infolist():
            payload = source.read(info.filename)
            if info.filename.endswith((".xml", ".model")):
                text = payload.decode("utf-8")
                marker: list[int] = [0]

                def rewrite(match: re.Match[str]) -> str:
                    old = float(match.group(2))
                    if abs(old - v2_belt) > 1e-4 and abs(old - target) > 1e-4:
                        raise ValueError(
                            f"{path.name} layer_height {old} is not the V2 belt step {v2_belt:.8f}"
                        )
                    marker[0] += 1
                    return match.group(1) + f"{target:.8f}"

                updated = _LAYER_OPTION.sub(rewrite, text)
                changed += marker[0]
                payload = updated.encode("utf-8")
            dest.writestr(info, payload)
    if changed:
        path.write_bytes(out.getvalue())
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
