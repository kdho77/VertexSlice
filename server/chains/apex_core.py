"""ApexCore golden chain: g2b slice, match, pullback, topfix, check_gcode."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from server.chains import CHAIN_APEX_CORE

REPO = Path(__file__).resolve().parents[2]
G2B = REPO / "scripts" / "g2b_heelmod"

# Founder approval 2026-11-06: Bounce is Core except these three deltas.
BOUNCE_NOZZLE_C = 220
BOUNCE_BED_C = 70
BOUNCE_PRINT_SPEED_SCALE = 0.8

# Absolute print-move speeds (mm/s) on the prepared Core process profile.
# Percentages (internal bridge, small perimeter, scarf, wipe, initial-layer
# travel), travel_speed, accelerations, retraction, and fan speeds are not
# scaled: a percentage of an already-scaled speed would compound.
BOUNCE_PRINT_SPEED_KEYS = (
    "outer_wall_speed",
    "inner_wall_speed",
    "sparse_infill_speed",
    "internal_solid_infill_speed",
    "top_surface_speed",
    "initial_layer_speed",
    "initial_layer_infill_speed",
    "gap_infill_speed",
    "bridge_speed",
    "ironing_speed",
    "skirt_speed",
    "support_speed",
    "support_interface_speed",
)

# Active bed is Cool Plate. Every plate setpoint is set so no plate stays off.
FILAMENT_BED_KEYS = (
    "cool_plate_temp",
    "cool_plate_temp_initial_layer",
    "hot_plate_temp",
    "hot_plate_temp_initial_layer",
    "eng_plate_temp",
    "eng_plate_temp_initial_layer",
    "textured_plate_temp",
    "textured_plate_temp_initial_layer",
)
PROCESS_BED_KEYS = (
    "first_layer_bed_temperature",
    "supertack_plate_temp",
    "supertack_plate_temp_initial_layer",
    "textured_cool_plate_temp",
    "textured_cool_plate_temp_initial_layer",
)


def bounce_after_lock() -> dict:
    """Overrides applied only after the locked ApexCore check."""
    bed = str(BOUNCE_BED_C)
    nozzle = str(BOUNCE_NOZZLE_C)
    return {
        "scale": {
            "process": {key: BOUNCE_PRINT_SPEED_SCALE for key in BOUNCE_PRINT_SPEED_KEYS},
        },
        "set": {
            "filament": {
                "nozzle_temperature": nozzle,
                "nozzle_temperature_initial_layer": nozzle,
                **{key: bed for key in FILAMENT_BED_KEYS},
            },
            "process": {
                # Header nozzle comes from the filament initial-layer key.
                # This process field is the other initial-layer nozzle value
                # the prepared Core profile carries (g2b left it at 260).
                "first_layer_temperature": nozzle,
                **{key: bed for key in PROCESS_BED_KEYS},
            },
        },
    }


def stage_commands(work: Path, stl: Path, final: Path, golden: Path | None = None) -> list[list[str]]:
    py = sys.executable
    raw = work / "raw.gcode"
    matched = work / "matched.gcode"
    pulled = work / "pulled.gcode"
    check = [py, str(G2B / "check_gcode.py"), str(final)]
    if golden is not None:
        check.append(str(golden))
    return [
        [py, str(G2B / "slice_apexcore_g2b.py"), "core", str(work), str(stl), str(raw)],
        [py, str(G2B / "postprocess_g2b.py"), "match", str(raw), str(matched)],
        [py, str(G2B / "pullback_v2.py"), str(matched), str(pulled)],
        [py, str(G2B / "topfix_apexcore.py"), str(pulled), str(final)],
        check,
    ]


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("APEX_MIN_LAYER_TIME", "4")
    env["PYTHONPATH"] = str(REPO) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    env.setdefault("ORCA_RESOURCES", os.environ.get("ORCA_RESOURCES", str(REPO / "resources")))
    return env


def prepare_belt_stl(stl_path: Path) -> tuple[Path, dict]:
    """Box prep before slice_apexcore_g2b: belt270, X center 140, toe-first."""
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from validation.stl_preprocess import prepare_orthocad_insole_stl

    return prepare_orthocad_insole_stl(Path(stl_path), x_center_mm=140, print_direction="toe_first")


def run_apex_core(
    stl_path: Path,
    work_dir: Path | None = None,
    timeout_s: int = 2400,
    process_overrides: dict | None = None,
    after_lock: dict | None = None,
) -> tuple[Path, dict]:
    stl_path = Path(stl_path)
    owned = work_dir is None
    work = Path(work_dir) if work_dir is not None else Path(tempfile.mkdtemp(prefix="apex_core_chain_"))
    work.mkdir(parents=True, exist_ok=True)
    from server.threemf_modifiers import is_3mf_file, prepare_belt_3mf

    if is_3mf_file(stl_path):
        # Same toe-first / X=140 move as prepare_belt_stl. Modifiers ride the build item.
        prepped, prep_meta = prepare_belt_3mf(
            stl_path,
            dest_dir=work,
            x_center_mm=140,
            print_direction="toe_first",
        )
    else:
        prepped, prep_meta = prepare_belt_stl(stl_path)
    final = work / "apex_core.gcode"
    # Bounce's config block differs in temperature and speed, so it must not
    # be compared to the Core golden. Core (after_lock is None) still is.
    golden = None if after_lock else os.environ.get("VS_GCODE_GOLDEN")
    golden_path = Path(golden) if golden else None
    commands = stage_commands(work, prepped, final, golden_path)
    env = _env()
    # Absent on Core. A parent process that has the variable set must not
    # change the locked Core profile.
    env.pop("VS_AFTER_LOCK_JSON", None)
    if after_lock:
        env["VS_AFTER_LOCK_JSON"] = json.dumps(after_lock, separators=(",", ":"), sort_keys=True)
    density = (process_overrides or {}).get("sparse_infill_density")
    if density is not None and str(density).strip() != "":
        # One key. slice_apexcore_g2b applies it after the locked-profile check.
        env["VS_SPARSE_INFILL_DENSITY"] = str(density)
    t0 = time.perf_counter()
    native_fallback = None
    if os.environ.get("VS_APEX_CORE_NATIVE", "").strip() == "1":
        engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
        if str(engine) not in sys.path:
            sys.path.insert(0, str(engine))
        from native_orthotic import NativeUnsupported, NativeValidationError

        try:
            text, native_report = _slice_native(prepped, prep_meta, process_overrides)
        except (NativeUnsupported, NativeValidationError, ValueError, OSError) as exc:
            native_fallback = str(exc)
        else:
            elapsed = time.perf_counter() - t0
            limit = native_time_limit_s()
            if elapsed > limit:
                native_fallback = (
                    f"native slice {elapsed:.2f}s exceeded {limit:.0f}s"
                )
            else:
                final.write_text(text, encoding="utf-8")
                stats = {
                    "chain": CHAIN_APEX_CORE,
                    "elapsed_s": round(elapsed, 3),
                    "native": "1",
                    "belt_y_mach_offset_mm": 0,
                    "native_validation": "pass",
                    "native_layers": native_report.get("layers"),
                    "native_foot": native_report.get("foot"),
                    "native_leaders": native_report.get("leaders"),
                    "native_max_loops": native_report.get("max_loops"),
                    "native_layers_with_holes": native_report.get("layers_with_holes"),
                    "native_density": f"{native_report.get('density_percent')}%",
                    "native_regions": len(native_report.get("regions") or []),
                    "preprocessed_stl": prep_meta.get("preprocessed_stl"),
                    "rotation_z_deg": prep_meta.get("rotation_z_deg"),
                    "x_center_mm": prep_meta.get("x_center_mm"),
                    "binary": "",
                }
                if prep_meta.get("regions_applied") is not None:
                    stats["regions_applied"] = prep_meta["regions_applied"]
                if owned:
                    stats["work_dir"] = str(work)
                return final, stats
    # The slicer is the long stage. Later stages are pure Python.
    # Caller timeout is honored (the HTTP handler stays under the 270s proxy cutoff).
    timeouts = [timeout_s, 120, 120, 120, 60]

    def _run_stage(cmd: list[str], limit: int) -> None:
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=limit,
                env=env,
                cwd=str(REPO),
                errors="replace",
            )
        except subprocess.TimeoutExpired as exc:
            from server.slice_engine import SliceTimeoutError

            raise SliceTimeoutError(
                f"Slice exceeded {limit}s and was stopped before the 270s proxy cutoff. "
                "ApexLight right-foot requests were still inside the slicer when that cutoff "
                "closed the connection (HTTP 499), so the client got no G-code. "
                "No G-code was produced."
            ) from exc
        if proc.returncode != 0:
            tail = (proc.stdout + proc.stderr)[-4000:]
            raise RuntimeError(f"apex_core stage failed ({Path(cmd[1]).name}): {tail}")

    # topfix writes final. check_gcode reads it. The rework sits between them
    # so the config-block gate still sees the file that will be returned.
    for cmd, limit in zip(commands[:-1], timeouts[:-1]):
        _run_stage(cmd, limit)
    if not final.is_file():
        raise RuntimeError("apex_core chain produced no gcode")
    rework = None
    rework_elapsed = None
    if os.environ.get("VS_APEX_CORE_REWORK", "").strip() == "t3038":
        from server.chains.apex_core_rework import apply_t3038

        t_rework = time.perf_counter()
        rewritten, rework = apply_t3038(final.read_text(encoding="utf-8"))
        final.write_bytes(rewritten.encode("utf-8"))
        rework_elapsed = round(time.perf_counter() - t_rework, 3)
    _run_stage(commands[-1], timeouts[-1])
    stats = {
        "chain": CHAIN_APEX_CORE,
        "elapsed_s": round(time.perf_counter() - t0, 3),
        "apex_min_layer_time": env.get("APEX_MIN_LAYER_TIME", "4"),
        "binary": env.get("ORCA_SLICER_BIN", ""),
        "preprocessed_stl": prep_meta.get("preprocessed_stl"),
        "rotation_z_deg": prep_meta.get("rotation_z_deg"),
        "x_center_mm": prep_meta.get("x_center_mm"),
    }
    if prep_meta.get("regions_applied") is not None:
        stats["regions_applied"] = prep_meta["regions_applied"]
    if rework is not None:
        stats["rework"] = "t3038"
        stats["rework_elapsed_s"] = rework_elapsed
        stats["rework_stopped"] = rework.get("stopped")
        stats["rework_output_sha256"] = rework.get("output_sha256")
    if native_fallback:
        stats["native_fallback"] = native_fallback
    if owned:
        stats["work_dir"] = str(work)
    return final, stats


# Default native budget. A launch slice of 17–18 s stays on this path.
# `VS_APEX_CORE_NATIVE_TIMEOUT_S` overrides it. Longer than the limit, and the Orca chain runs.
NATIVE_TIME_LIMIT_S = 25.0


def native_time_limit_s() -> float:
    """Seconds before a native slice falls back to Orca.

    Unset, empty, or unreadable `VS_APEX_CORE_NATIVE_TIMEOUT_S` keeps
    `NATIVE_TIME_LIMIT_S`. The flag-off path never reads this.
    """
    raw = os.environ.get("VS_APEX_CORE_NATIVE_TIMEOUT_S", "").strip()
    if not raw:
        return NATIVE_TIME_LIMIT_S
    try:
        limit = float(raw)
    except ValueError:
        return NATIVE_TIME_LIMIT_S
    if limit < 0:
        return NATIVE_TIME_LIMIT_S
    return limit


# Period for a 20% pad inside a 26% part. Whole-part 20% stays
# DENSITY_SCALE[20] (4.0) and is not this number. Calibrated on a flat slab
# and a curved forefoot, both feet, a pad in the solid and a pad that also
# covers wall and air. Scale 4.0 on those pads measures about 14%.
REGIONAL_SOFT_PAD_SCALE = 3.0
REGIONAL_SOFT_PAD_PERCENT = 20
REGIONAL_SOFT_PAD_GLOBAL = 26


def regional_infill_scale(global_percent: int, region_percent: int) -> float | None:
    """Scale override for a soft pad. None keeps the global preset table."""
    if int(region_percent) == REGIONAL_SOFT_PAD_PERCENT and int(global_percent) == REGIONAL_SOFT_PAD_GLOBAL:
        return REGIONAL_SOFT_PAD_SCALE
    return None


def _slice_native(prepped: Path, prep_meta: dict, process_overrides: dict | None):
    engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
    if str(engine) not in sys.path:
        sys.path.insert(0, str(engine))
    from native_orthotic import slice_stl

    percent = _native_percent(process_overrides)
    regions = _native_regions(prep_meta, percent)
    # STL placement is already centered. A 3MF uses the placed main solid.
    mesh = prep_meta.get("placed_main_stl") or prepped
    return slice_stl(mesh, x_offset=0.0, density_percent=percent, regions=regions)


def _native_percent(process_overrides: dict | None) -> int:
    from native_orthotic import DENSITY_SCALE, NativeUnsupported

    overrides = process_overrides or {}
    extra = set(overrides) - {"sparse_infill_density", "wall_loops", "print_direction"}
    if extra:
        raise NativeUnsupported("unsupported process settings " + ", ".join(sorted(extra)))
    walls = overrides.get("wall_loops")
    if walls is not None and str(walls).strip() != "" and int(walls) not in (1, 2):
        # The approved reference is two walls. 1 is the Orca profile default and
        # stays on that reference. 3 or more is a different customer spec.
        raise NativeUnsupported(f"unsupported wall_loops {walls}")
    direction = overrides.get("print_direction")
    if direction is not None and str(direction).strip() not in ("", "toe_first"):
        raise NativeUnsupported(f"unsupported print_direction {direction}")
    raw = overrides.get("sparse_infill_density")
    if raw is None or str(raw).strip() == "":
        return 26
    text = str(raw).strip().rstrip("%")
    try:
        percent = int(round(float(text)))
    except ValueError as exc:
        raise NativeUnsupported(f"unsupported density {raw}") from exc
    if percent not in DENSITY_SCALE:
        allowed = ", ".join(f"{item}%" for item in sorted(DENSITY_SCALE))
        raise NativeUnsupported(f"unsupported density {percent}% (native presets are {allowed})")
    return percent


def _native_regions(prep_meta: dict, global_percent: int = 26) -> list[dict]:
    from native_orthotic import NativeUnsupported

    subtypes = set(prep_meta.get("volume_subtypes") or [])
    unknown = sorted(subtypes - {"normal_part", "modifier_part"})
    if unknown:
        raise NativeUnsupported("unknown region type " + ", ".join(unknown))
    regions = []
    for mod in prep_meta.get("placed_modifiers") or []:
        if "triangles" not in mod:
            continue
        pattern = (mod.get("pattern") or "gyroid").strip().lower()
        if pattern not in ("gyroid", ""):
            raise NativeUnsupported(f"unsupported region pattern {pattern}")
        density = mod.get("density")
        if density is None:
            raise NativeUnsupported(f"hardness region {mod.get('id')} has no density")
        entry = {
            "triangles": mod["triangles"],
            "percent": int(density),
            "pattern": "gyroid",
        }
        scale = regional_infill_scale(global_percent, int(density))
        if scale is not None:
            entry["scale"] = scale
        regions.append(entry)
    declared = prep_meta.get("regions_applied")
    if declared and len(regions) != int(declared):
        raise NativeUnsupported(
            f"3MF declared {declared} hardness regions and {len(regions)} had a mesh"
        )
    return regions
