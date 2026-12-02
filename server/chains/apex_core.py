"""ApexCore golden chain: g2b slice, match, pullback, topfix, check_gcode."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from server.chains import CHAIN_APEX_CORE

REPO = Path(__file__).resolve().parents[2]
G2B = REPO / "scripts" / "g2b_heelmod"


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
    golden = os.environ.get("VS_GCODE_GOLDEN")
    golden_path = Path(golden) if golden else None
    commands = stage_commands(work, prepped, final, golden_path)
    env = _env()
    density = (process_overrides or {}).get("sparse_infill_density")
    if density is not None and str(density).strip() != "":
        # One key. slice_apexcore_g2b applies it after the locked-profile check.
        env["VS_SPARSE_INFILL_DENSITY"] = str(density)
    t0 = time.perf_counter()
    if os.environ.get("VS_APEX_CORE_NATIVE", "").strip() == "1":
        if is_3mf_file(stl_path):
            raise RuntimeError(
                "VS_APEX_CORE_NATIVE does not apply 3MF hardness regions. "
                "Refusing to drop them and slice the mesh alone."
            )
        engine = REPO / "experiments" / "native_slicer_handoff" / "engine"
        if str(engine) not in sys.path:
            sys.path.insert(0, str(engine))
        from native_orthotic import slice_stl

        # The STL is already X-centered. The belt map must not add 140 again.
        text, native_report = slice_stl(prepped, x_offset=0.0)
        final.write_text(text, encoding="utf-8")
        stats = {
            "chain": CHAIN_APEX_CORE,
            "elapsed_s": round(time.perf_counter() - t0, 3),
            "native": "1",
            "native_validation": "pass",
            "native_layers": native_report.get("layers"),
            "native_foot": native_report.get("foot"),
            "preprocessed_stl": prep_meta.get("preprocessed_stl"),
            "rotation_z_deg": prep_meta.get("rotation_z_deg"),
            "x_center_mm": prep_meta.get("x_center_mm"),
            "binary": "",
        }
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
    if owned:
        stats["work_dir"] = str(work)
    return final, stats
