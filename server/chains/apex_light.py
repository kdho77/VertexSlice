"""ApexLight golden chain: h_curaE (pp_c, pp_d, efix) then optional beltslow/toptidy then post-edit.

Legacy ``postprocess_apex_light`` is not the server hook on this path. The q
build's ``postprocess_C`` still calls it internally; that is the box pp_c stage.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from server.chains import CHAIN_APEX_LIGHT
from server.chains.apex_light_forefoot_fill import fill_forefoot_hollow
from tools.belt_pp.pipeline import finalize_apex_light

REPO = Path(__file__).resolve().parents[2]
H_CURAE = REPO / "tools" / "belt_pp" / "h_curaE.py"

# travelfix final_q / pr16 env16.sh. {$BON} is this process set.
GOLDEN_E_PO = {
    "reduce_crossing_wall": "1",
    "avoid_crossing_wall_fallback": "1",
    "top_shell_layers": "0",
    "top_shell_thickness": "0",
    "wall_loops": "2",
    "wall_generator": "arachne",
    "min_bead_width": "50%",
    "min_feature_size": "25%",
    "wall_transition_length": "100%",
    "wall_distribution_count": "1",
    "minimum_sparse_infill_area": "5",
    "solid_infill_below_area": "2",
    "ensure_vertical_shell_thickness": "none",
    "filter_out_gap_fill": "9999",
    "internal_solid_infill_flow_ratio": "1.45",
}


def golden_env(
    stl: Path,
    *,
    print_direction: str | None = None,
    wall_loops: int | None = None,
) -> dict[str, str]:
    env = os.environ.copy()
    env.update(
        {
            "VS_EFIX": "1",
            "VS_MAT": "apex_light",
            "VS_FORCE_OFFSET": "-1.151",
            "VS_WALLS": str(2 if wall_loops is None else wall_loops),
            "VS_FLOWMUL": "1.088",
            "VS_FLOWMUL_INNER": "1.083",
            "VS_FLOWMUL_INFILL": "1.19",
            "VS_E_PO": json.dumps(GOLDEN_E_PO),
            "VS_STL": str(stl),
            "VS_DIR": print_direction or "toe_first",
        }
    )
    # Golden recipe leaves these unset. A caller can still opt in.
    if os.environ.get("VS_BELTSLOW") != "1":
        env.pop("VS_BELTSLOW", None)
    if os.environ.get("VS_TOPTIDY") != "1":
        env.pop("VS_TOPTIDY", None)
    env["PYTHONPATH"] = str(REPO) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("ORCA_RESOURCES", os.environ.get("ORCA_RESOURCES", str(REPO / "resources")))
    return env


# Native path only. Unset, empty, or anything other than 1 stays on the Orca chain.
APEXLIGHT_NATIVE_LIMIT_S = 120.0
# X-Chain on the native path. The Orca path keeps CHAIN_APEX_LIGHT.
APEXLIGHT_NATIVE_CHAIN = "native ApexLight"


def apexlight_native_enabled() -> bool:
    return os.environ.get("VERTEXSLICE_APEXLIGHT_NATIVE", "").strip() == "1"


def _run_apex_light_native(
    stl_path: Path,
    work_dir: Path | None,
    timeout_s: int,
    process_overrides: dict | None,
    print_direction: str | None,
) -> tuple[Path, dict]:
    """Fixed 26% gyroid, ApexLight flow and feeds. The Orca chain does not run.

    Placement is the ApexCore belt prep (toe-first, X center 140). The engine
    pins the belt centerline at Y 0.090. A leading slice whose CAD section
    never meets that belt is not emitted. A leader is whatever the CAD mesh
    already contains. This function does not build, union, or repair one.
    """
    from server.chains.apex_core import (
        NativeSliceFailed,
        _authority_for_slice,
        _native_percent,
        _native_regions,
        prepare_belt_stl,
    )
    from server.threemf_modifiers import is_3mf_file, prepare_belt_3mf

    stl_path = Path(stl_path)
    owned = work_dir is None
    work = Path(work_dir) if work_dir is not None else Path(tempfile.mkdtemp(prefix="apex_light_native_"))
    work.mkdir(parents=True, exist_ok=True)
    overrides = dict(process_overrides or {})
    if print_direction and not overrides.get("print_direction"):
        overrides["print_direction"] = print_direction
    if is_3mf_file(stl_path):
        prepped, prep_meta = prepare_belt_3mf(
            stl_path,
            dest_dir=work,
            x_center_mm=140,
            print_direction="toe_first",
        )
    else:
        prepped, prep_meta = prepare_belt_stl(stl_path)
    engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
    if str(engine) not in sys.path:
        sys.path.insert(0, str(engine))
    from native_orthotic import NativeUnsupported, NativeValidationError, slice_stl

    t0 = time.perf_counter()
    try:
        percent = _native_percent(overrides)
        regions = _native_regions(prep_meta, percent, fixed_gyroid=True)
        mesh = prep_meta.get("placed_main_stl") or prepped
        text, native_report = slice_stl(
            mesh,
            x_offset=0.0,
            density_percent=percent,
            regions=regions,
            material="apex_light",
            foot_side=_authority_for_slice(overrides, prep_meta),
        )
    except (NativeUnsupported, NativeValidationError, ValueError, OSError) as exc:
        raise NativeSliceFailed(f"native slice failed: {exc}") from exc
    if "\nM562" in "\n" + text or "\nM567" in "\n" + text:
        raise NativeSliceFailed("native slice failed: executable M562/M567")
    elapsed = time.perf_counter() - t0
    limit = min(float(timeout_s), APEXLIGHT_NATIVE_LIMIT_S)
    if elapsed > limit:
        raise NativeSliceFailed(f"native slice {elapsed:.2f}s exceeded {limit:.0f}s")
    final = work / "apex_light.gcode"
    final.write_text(text, encoding="utf-8")
    stats = {
        "chain": APEXLIGHT_NATIVE_CHAIN,
        "elapsed_s": round(elapsed, 3),
        "native": "1",
        "belt_y_mach_offset_mm": 0,
        "native_validation": "pass",
        "native_layers": native_report.get("layers"),
        "native_foot": native_report.get("foot"),
        "native_leaders": native_report.get("leaders"),
        "native_density": f"{native_report.get('density_percent')}%",
        "native_regions": len(native_report.get("regions") or []),
        "filament_mm": native_report.get("filament_mm"),
        "filament_g": native_report.get("filament_g"),
        "preprocessed_stl": prep_meta.get("preprocessed_stl"),
        "rotation_z_deg": prep_meta.get("rotation_z_deg"),
        "x_center_mm": prep_meta.get("x_center_mm"),
        "binary": "",
    }
    if isinstance(native_report.get("handedness_recovery"), dict):
        stats["handedness_recovery"] = native_report["handedness_recovery"]
    if isinstance(native_report.get("slice_phases"), dict):
        stats["slice_phases"] = native_report["slice_phases"]
    if isinstance(native_report.get("region_partition"), dict):
        stats["region_partition"] = native_report["region_partition"]
    if prep_meta.get("regions_applied") is not None:
        stats["regions_applied"] = prep_meta["regions_applied"]
    if owned:
        stats["work_dir"] = str(work)
    from server.region_infill import attach_region_placement

    attach_region_placement(stats, prep_meta)
    return final, stats


def run_apex_light(
    stl_path: Path,
    work_dir: Path | None = None,
    timeout_s: int = 2400,
    process_overrides: dict | None = None,
    print_direction: str | None = None,
) -> tuple[Path, dict]:
    if apexlight_native_enabled():
        return _run_apex_light_native(
            stl_path,
            work_dir,
            timeout_s,
            process_overrides,
            print_direction,
        )
    stl_path = Path(stl_path)
    owned = work_dir is None
    work = Path(work_dir) if work_dir is not None else Path(tempfile.mkdtemp(prefix="apex_light_chain_"))
    work.mkdir(parents=True, exist_ok=True)
    out = work / "apex_light.gcode"
    walls = None
    if process_overrides and process_overrides.get("wall_loops") is not None:
        walls = int(process_overrides["wall_loops"])
    env = golden_env(stl_path, print_direction=print_direction, wall_loops=walls)
    density = (process_overrides or {}).get("sparse_infill_density")
    if density is not None and str(density).strip() != "":
        env["VS_SPARSE_INFILL_DENSITY"] = str(density)
    else:
        env.pop("VS_SPARSE_INFILL_DENSITY", None)
    # h_curaE writes density after VS_EXTRA_PO. Line width has to ride with it
    # or the medium thick-gyroid width never reaches the slicer.
    width = (process_overrides or {}).get("sparse_infill_line_width")
    if width is not None and str(width).strip() != "":
        env["VS_SPARSE_INFILL_LINE_WIDTH"] = str(width)
    else:
        env.pop("VS_SPARSE_INFILL_LINE_WIDTH", None)
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, str(H_CURAE), str(out)],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=env,
            cwd=str(REPO),
            errors="replace",
        )
    except subprocess.TimeoutExpired as exc:
        from server.slice_engine import SliceTimeoutError

        raise SliceTimeoutError(
            f"Slice exceeded {timeout_s}s and was stopped before the 270s proxy cutoff. "
            "ApexLight right-foot requests were still inside the slicer when that cutoff "
            "closed the connection (HTTP 499), so the client got no G-code. "
            "No G-code was produced."
        ) from exc
    if proc.returncode != 0:
        tail = (proc.stdout + proc.stderr)[-4000:]
        raise RuntimeError(f"apex_light h_curaE failed: {tail}")
    if not out.is_file():
        raise RuntimeError("apex_light chain produced no gcode")
    text = out.read_text(encoding="utf-8", errors="surrogateescape")
    if env.get("VS_BELTSLOW") == "1":
        from tools.belt_pp import beltslow

        text = beltslow.fix(text)
    if env.get("VS_TOPTIDY") == "1":
        from tools.belt_pp import toptidy

        text = toptidy.fix(text)
    text = finalize_apex_light(text)
    # Cura's sparse gyroid, only inside forefoot columns that are already hollow.
    # Walls, seams, and layer-change lines are copied unchanged.
    text, _fill = fill_forefoot_hollow(text)
    out.write_text(text, encoding="utf-8", errors="surrogateescape")
    stats = {
        "chain": CHAIN_APEX_LIGHT,
        "elapsed_s": round(time.perf_counter() - t0, 3),
        "binary": env.get("ORCA_SLICER_BIN", ""),
        "stdout_tail": proc.stdout[-1500:],
        "stderr_tail": proc.stderr[-1500:],
    }
    if owned:
        stats["work_dir"] = str(work)
    return out, stats
