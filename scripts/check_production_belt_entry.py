"""Regression for the four production belt-entry meshes.

The meshes are not in this repo. Each one carries an engraved name, and the
files are several megabytes. Pass the four STL paths in any order. The script
checks the sha256 values, slices them on the native ApexLight production path
(infill 26, toe_first), and requires travel_inside to pass, every
non-extruding vertex at Y >= 0, and no perimeter crossing.

    python3 scripts/check_production_belt_entry.py A.stl B.stl C.stl D.stl

6db30cdf R  0b1d472608429d535c683ee25155e072e75c1793a86bf75f8eb7dc68d86d7209
181d91f8 L  e2efbba224ee46cfc4370257aec7c8059c04b737d0d09d17dbbdb39165815710
e8b55b0b R  679e70418f32a3b699022a29998a55c826d0d5f7dc504bbf7677c42b31091e39
b9c7e372 L  1046ca4302cb852bd6ce6a9c38f6833e262b2c1dd9f72e0882330ba843cb6fb4
"""
from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EXPECTED = {
    "0b1d472608429d535c683ee25155e072e75c1793a86bf75f8eb7dc68d86d7209": "6db30cdf-R",
    "e2efbba224ee46cfc4370257aec7c8059c04b737d0d09d17dbbdb39165815710": "181d91f8-L",
    "679e70418f32a3b699022a29998a55c826d0d5f7dc504bbf7677c42b31091e39": "e8b55b0b-R",
    "1046ca4302cb852bd6ce6a9c38f6833e262b2c1dd9f72e0882330ba843cb6fb4": "b9c7e372-L",
}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _min_travel_y(text: str) -> float:
    import re

    word = re.compile(r"([A-Za-z])([+-]?(?:\d+(?:\.\d*)?|\.\d+))")
    rel = True
    y = None
    min_y = None
    for raw in text.splitlines():
        code = raw.split(";", 1)[0].strip()
        if not code:
            continue
        parts = code.split()
        cmd = parts[0].upper()
        if cmd == "M83":
            rel = True
            continue
        if cmd == "M82":
            rel = False
            continue
        if cmd not in ("G0", "G00", "G1", "G01"):
            continue
        words = {}
        for part in parts[1:]:
            match = word.fullmatch(part)
            if match:
                words[match.group(1).upper()] = float(match.group(2))
        extruding = rel and words.get("E", 0.0) > 1e-9 and ("X" in words or "Y" in words)
        if "Y" in words and not extruding:
            y = words["Y"]
            if min_y is None or y < min_y:
                min_y = y
    if min_y is None:
        raise SystemExit("no travel Y in G-code")
    return min_y


def _slice(stl: Path) -> str:
    os.environ["VERTEXSLICE_APEXLIGHT_NATIVE"] = "1"
    os.environ["PYTHONPATH"] = str(REPO)
    sys.path[:0] = [
        str(REPO),
        str(REPO / "validation"),
        str(REPO / "experiments" / "native_slicer_handoff" / "engine"),
    ]
    from server.chains.apex_light import _run_apex_light_native

    with tempfile.TemporaryDirectory(prefix="belt_entry_") as tmp:
        gcode_path, stats = _run_apex_light_native(
            stl,
            Path(tmp),
            600,
            {"sparse_infill_density": "26", "print_direction": "toe_first"},
            "toe_first",
        )
        if stats.get("native_validation") != "pass":
            raise SystemExit(f"{stl} validation did not pass: {stats}")
        return Path(gcode_path).read_text(encoding="utf-8", errors="replace")


def _perimeter_crossings(text: str) -> tuple[int, int]:
    sys.path.insert(0, str(REPO / "validation" / "seam_fuse_gates"))
    from ctc_frozen import analyze

    totals = analyze(text)["totals"]
    return int(totals["perimeter_crossings"]), int(totals["outer_only_crossings"])


def main() -> None:
    if len(sys.argv) != 5:
        raise SystemExit("usage: check_production_belt_entry.py A.stl B.stl C.stl D.stl")
    seen = {}
    for raw in sys.argv[1:]:
        path = Path(raw)
        digest = _sha256(path)
        label = EXPECTED.get(digest)
        if label is None:
            raise SystemExit(f"{path} sha256 {digest} is not one of the four production meshes")
        if label in seen:
            raise SystemExit(f"{label} passed more than once")
        seen[label] = path
    missing = [label for label in EXPECTED.values() if label not in seen]
    if missing:
        raise SystemExit(f"missing meshes: {', '.join(missing)}")
    for label, path in seen.items():
        text = _slice(path)
        min_y = _min_travel_y(text)
        if min_y < -1e-9:
            raise SystemExit(f"{label} non-extruding Y {min_y} is below 0")
        perimeter, outer_only = _perimeter_crossings(text)
        if perimeter or outer_only:
            raise SystemExit(
                f"{label} perimeter crossings {perimeter} outer-only {outer_only}"
            )
        print(
            f"{label} sha256 ok bytes {len(text.encode())} "
            f"min_travel_y {min_y:.3f} perimeter {perimeter}"
        )


if __name__ == "__main__":
    main()
