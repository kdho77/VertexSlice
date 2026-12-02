#!/usr/bin/env python3
"""Add 1.5 mm retraction on in-layer travel moves longer than 2.0 mm.

Leaves every original line untouched. Existing layer-change retracts,
start/end code, temps, fans, speeds, and extrusion lines are not edited.
No Z hop and no wipe.

Usage:
  python3 add_travel_retract.py [input.gcode] [output.gcode]
"""

from __future__ import annotations

import hashlib
import math
import re
import statistics
import sys
from pathlib import Path

EXPECTED_INPUT_SHA256 = (
    "1e5a8f266a83fceab811d4ece54542617239c1842aabaf2cf779f0966bb584d4"
)
DEFAULT_INPUT = Path(
    "/tmp/vs62/experiments/native_slicer_handoff/phase1/"
    "ApexCore_Single_Insole_ContinuousWalls_t3014.gcode"
)
DEFAULT_OUTPUT = Path(
    "/workspace/slices/t3038/ApexCore_Single_Insole_Retract1p5_t3038.gcode"
)

TRAVEL_LIMIT_MM = 2.0
RETRACT_MM = 1.5
RETRACT_F = 1800
REL_RETRACT_LINE = "G1 E-1.5 F1800\n"
REL_UNRETRACT_LINE = "G1 E1.50 F1800\n"

G01_RE = re.compile(r"^G([01])(?!\d)(.*)$")
WORD_RE = re.compile(r"([A-Za-z])(-?\d+\.?\d*)")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def split_code(line: str) -> str:
    """Return the command portion of a line, without comment or trailing newline."""
    body = line.split(";", 1)[0].strip()
    return body


def parse_words(code: str) -> dict[str, float]:
    return {m.group(1).upper(): float(m.group(2)) for m in WORD_RE.finditer(code)}


def is_comment_or_blank(line: str) -> bool:
    s = line.strip()
    return (not s) or s.startswith(";")


def is_transparent(line: str) -> bool:
    """Lines that do not break a travel run."""
    if is_comment_or_blank(line):
        return True
    code = split_code(line)
    return code.startswith("M73")


def is_z_only_move(line: str) -> bool:
    code = split_code(line)
    m = G01_RE.match(code)
    if not m:
        return False
    w = parse_words(code)
    return "Z" in w and "X" not in w and "Y" not in w and "E" not in w


def is_e_only(line: str) -> tuple[bool, float | None]:
    code = split_code(line)
    m = G01_RE.match(code)
    if not m:
        return False, None
    w = parse_words(code)
    if "E" in w and "X" not in w and "Y" not in w and "Z" not in w:
        return True, w["E"]
    return False, None


def is_retract_line(line: str) -> bool:
    ok, e = is_e_only(line)
    return ok and e is not None and e < 0


def format_e(value: float) -> str:
    """Compact G-code number that stays exact for typical slicer values."""
    text = f"{value:.5f}".rstrip("0").rstrip(".")
    if text == "-0":
        text = "0"
    return text


def retract_unretract_lines(relative: bool, e_value: float | None) -> tuple[str, str]:
    if relative or e_value is None:
        return REL_RETRACT_LINE, REL_UNRETRACT_LINE
    retracted = e_value - RETRACT_MM
    restored = e_value
    return (
        f"G1 E{format_e(retracted)} F{RETRACT_F}\n",
        f"G1 E{format_e(restored)} F{RETRACT_F}\n",
    )


class MachineState:
    def __init__(self) -> None:
        self.x: float | None = None
        self.y: float | None = None
        self.z: float | None = None
        self.e: float = 0.0
        self.relative_e: bool = False
        self.relative_xyz: bool = False
        self.e_mode_seen: bool = False

    def apply_mode(self, code: str) -> None:
        if code == "M83":
            self.relative_e = True
            self.e_mode_seen = True
        elif code == "M82":
            self.relative_e = False
            self.e_mode_seen = True
        elif code == "G91":
            self.relative_xyz = True
        elif code == "G90":
            self.relative_xyz = False
        elif code.startswith("G92"):
            w = parse_words(code)
            if "X" in w:
                self.x = w["X"]
            if "Y" in w:
                self.y = w["Y"]
            if "Z" in w:
                self.z = w["Z"]
            if "E" in w:
                self.e = w["E"]

    def apply_move(self, w: dict[str, float]) -> tuple[float | None, bool, bool, bool]:
        """Apply a G0/G1 word dict. Returns (xy_distance or None, xy_changed, z_changed, positive_e)."""
        z_changed = False
        if "Z" in w:
            new_z = self.z + w["Z"] if self.relative_xyz and self.z is not None else w["Z"]
            if self.z is None or new_z != self.z:
                z_changed = True
            self.z = new_z

        nx, ny = self.x, self.y
        if "X" in w:
            nx = (self.x + w["X"]) if self.relative_xyz and self.x is not None else w["X"]
        if "Y" in w:
            ny = (self.y + w["Y"]) if self.relative_xyz and self.y is not None else w["Y"]

        dist: float | None = 0.0
        xy_changed = False
        if nx is not None and ny is not None and self.x is not None and self.y is not None:
            dist = math.hypot(nx - self.x, ny - self.y)
            xy_changed = dist > 0.0
        elif "X" in w or "Y" in w:
            # Position was not fully known before this move.
            xy_changed = True
            dist = None

        if nx is not None:
            self.x = nx
        if ny is not None:
            self.y = ny

        positive_e = False
        if "E" in w:
            if self.relative_e:
                delta = w["E"]
                self.e += delta
                positive_e = delta > 0.0
            else:
                new_e = w["E"]
                delta = new_e - self.e
                self.e = new_e
                positive_e = delta > 0.0

        return dist, xy_changed, z_changed, positive_e


def preceded_by_retract(lines: list[str], start_idx: int) -> bool:
    """True if an existing E-negative-only G1 sits just before this run.

    Comments, blanks, progress reports, and Z-only layer lifts are skipped
    so the layer-change pattern (retract, Z lift, seam travel) is recognized.
    An unretract in between means the prior retract already finished.
    """
    j = start_idx - 1
    while j >= 0:
        if is_transparent(lines[j]) or is_z_only_move(lines[j]):
            j -= 1
            continue
        ok, e = is_e_only(lines[j])
        if ok and e is not None and e < 0:
            return True
        return False
    return False


def find_travel_runs(lines: list[str]) -> tuple[list[dict], MachineState]:
    state = MachineState()
    runs: list[dict] = []
    current: dict | None = None

    def flush() -> None:
        nonlocal current
        if current is not None:
            runs.append(current)
            current = None

    for i, line in enumerate(lines):
        code = split_code(line)
        if not code:
            continue

        if code in {"M82", "M83", "G90", "G91"} or code.startswith("G92"):
            flush()
            state.apply_mode(code.split()[0] if code.split()[0] in {"M82", "M83", "G90", "G91"} else code)
            continue

        m = G01_RE.match(code)
        if not m:
            if not is_transparent(line):
                flush()
            continue

        w = parse_words(code)
        # Classify from the words before updating state, using a copy of position.
        dist, xy_changed, z_changed, positive_e = state.apply_move(w)

        is_travel = (
            ("X" in w or "Y" in w)
            and not z_changed
            and "Z" not in w
            and not positive_e
        )
        if is_travel and xy_changed:
            if current is None:
                current = {
                    "start": i,
                    "end": i,
                    "length": 0.0,
                    "unknown": False,
                }
            current["end"] = i
            if dist is None:
                current["unknown"] = True
            else:
                current["length"] += dist
        else:
            flush()

    flush()
    return runs, state


def choose_runs_to_retract(lines: list[str], runs: list[dict]) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    add: list[dict] = []
    already: list[dict] = []
    short: list[dict] = []
    unknown: list[dict] = []
    for run in runs:
        if preceded_by_retract(lines, run["start"]):
            already.append(run)
            continue
        if run["unknown"]:
            unknown.append(run)
            continue
        if run["length"] > TRAVEL_LIMIT_MM:
            add.append(run)
        else:
            short.append(run)
    return add, already, short, unknown


def build_output(lines: list[str], add: list[dict], relative_e: bool) -> tuple[str, list[str]]:
    """Insert retract/unretract pairs. lines must include newlines (splitlines(True))."""
    starts = {run["start"]: run for run in add}
    ends = {run["end"]: run for run in add}
    # Re-walk to know E at each insertion if absolute.
    state = MachineState()
    out: list[str] = []
    inserted: list[str] = []

    for i, line in enumerate(lines):
        code = split_code(line)
        if code in {"M82", "M83", "G90", "G91"} or (code and code.startswith("G92")):
            state.apply_mode(code.split()[0] if code.split()[0] in {"M82", "M83", "G90", "G91"} else code)

        if i in starts:
            ret, unret = retract_unretract_lines(state.relative_e, state.e)
            out.append(ret)
            inserted.append(ret)
            if state.relative_e:
                state.e += -RETRACT_MM
            else:
                state.e = state.e - RETRACT_MM
            starts[i]["_unret"] = unret

        out.append(line)

        m = G01_RE.match(code) if code else None
        if m:
            state.apply_move(parse_words(code))

        if i in ends:
            unret = starts[ends[i]["start"]].get("_unret")
            if unret is None:
                unret = retract_unretract_lines(state.relative_e, state.e)[1]
            out.append(unret)
            inserted.append(unret)
            if state.relative_e:
                state.e += RETRACT_MM
            else:
                state.e = state.e + RETRACT_MM

    return "".join(out), inserted


def layer_filament(lines: list[str], relative_default: bool = True) -> list[float]:
    """Net E per ;LAYER_CHANGE section, plus a leading bucket for any pre-layer moves."""
    state = MachineState()
    state.relative_e = relative_default
    totals = [0.0]
    for line in lines:
        raw = line.rstrip("\r\n")
        if raw.startswith(";LAYER_CHANGE"):
            totals.append(0.0)
            continue
        code = split_code(line)
        if not code:
            continue
        if code in {"M82", "M83", "G90", "G91"} or code.startswith("G92"):
            state.apply_mode(code.split()[0] if code.split()[0] in {"M82", "M83", "G90", "G91"} else code)
            continue
        if not G01_RE.match(code):
            continue
        w = parse_words(code)
        e_before = state.e
        state.apply_move(w)
        if "E" in w:
            totals[-1] += state.e - e_before
    return totals


def output_without_insertions(output_text: str, input_text: str) -> str:
    """Remove only the retract/unretract lines that were inserted, in order."""
    in_lines = input_text.splitlines(True)
    out_lines = output_text.splitlines(True)
    kept: list[str] = []
    j = 0
    for line in out_lines:
        if j < len(in_lines) and line == in_lines[j]:
            kept.append(line)
            j += 1
            continue
        # Inserted retract/unretract must be exactly the known styles,
        # or an absolute-E equivalent G1 E... F1800 with no X/Y/Z.
        code = split_code(line)
        m = G01_RE.match(code)
        ok = False
        if m:
            w = parse_words(code)
            if (
                "E" in w
                and "X" not in w
                and "Y" not in w
                and "Z" not in w
                and w.get("F") == float(RETRACT_F)
                and line.endswith("\n")
                and not line.startswith(" ")
            ):
                ok = True
        if not ok:
            raise RuntimeError(
                f"Output diverged from input at kept line {j + 1}: {line!r} "
                f"(expected {in_lines[j]!r} if any remain)"
            )
    if j != len(in_lines):
        raise RuntimeError(
            f"After stripping insertions, {j} input lines remained of {len(in_lines)}"
        )
    return "".join(kept)


def report(
    add: list[dict],
    already: list[dict],
    short: list[dict],
    unknown: list[dict],
    in_layers: list[float],
    out_layers: list[float],
    out_sha: str,
    identical: bool,
) -> str:
    lengths = [r["length"] for r in add]
    lines = []
    lines.append(f"Retracts added: {len(add)}")
    if lengths:
        lines.append(
            "Travel length of retracted runs (mm): "
            f"min {min(lengths):.4f}, median {statistics.median(lengths):.4f}, "
            f"max {max(lengths):.4f}"
        )
    else:
        lines.append("Travel length of retracted runs (mm): none")
    lines.append(
        f"Travel runs 2 mm or shorter left unretracted: {len(short)}"
    )
    lines.append(
        f"Existing layer-change / already-retracted travel runs left untouched: {len(already)}"
    )
    if unknown:
        starts = ", ".join(str(r["start"] + 1) for r in unknown)
        lines.append(
            f"Travel runs skipped because start position was unknown: {len(unknown)} (input lines {starts})"
        )
    mismatches = []
    if len(in_layers) != len(out_layers):
        mismatches.append(
            f"layer count changed ({len(in_layers)} -> {len(out_layers)})"
        )
    else:
        for i, (a, b) in enumerate(zip(in_layers, out_layers)):
            if abs(a - b) > 1e-6:
                mismatches.append(f"layer {i} net E {a:.8f} -> {b:.8f}")
    if mismatches:
        lines.append("Net filament per layer: MISMATCH: " + "; ".join(mismatches[:8]))
    else:
        lines.append(
            f"Net filament extruded per layer: unchanged vs input (within 1e-6) across {len(in_layers)} buckets"
        )
    lines.append(
        "With inserted retract/unretract lines removed, output is byte-identical to input: "
        + ("yes" if identical else "NO")
    )
    lines.append(f"Output sha256: {out_sha}")
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    input_path = Path(argv[1]) if len(argv) > 1 else DEFAULT_INPUT
    output_path = Path(argv[2]) if len(argv) > 2 else DEFAULT_OUTPUT

    digest = sha256_file(input_path)
    if digest != EXPECTED_INPUT_SHA256:
        print(
            f"STOP: input sha256 is {digest}, expected {EXPECTED_INPUT_SHA256}",
            file=sys.stderr,
        )
        return 2

    raw = input_path.read_bytes()
    text = raw.decode("utf-8")
    # Preserve original newlines exactly.
    lines_nl = text.splitlines(True)
    lines = [ln.rstrip("\r\n") for ln in lines_nl]

    runs, end_state = find_travel_runs(lines)
    add, already, short, unknown = choose_runs_to_retract(lines, runs)
    output_text, _inserted = build_output(lines_nl, add, end_state.relative_e)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(output_text.encode("utf-8"))

    stripped = output_without_insertions(output_text, text)
    identical = stripped.encode("utf-8") == raw
    in_layers = layer_filament(lines)
    out_layers = layer_filament([ln.rstrip("\r\n") for ln in output_text.splitlines(True)])
    out_sha = sha256_file(output_path)
    sys.stdout.write(report(add, already, short, unknown, in_layers, out_layers, out_sha, identical))
    return 0 if identical and not any(
        abs(a - b) > 1e-6 for a, b in zip(in_layers, out_layers)
    ) and len(in_layers) == len(out_layers) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
