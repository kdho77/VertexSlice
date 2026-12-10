"""Travels stay inside the walls, and the t3038 retracts come back.

The OrthoCAD sample is the public stand-in for a production insole. Both
feet, and every material that runs native in production. Measured on the
pre-fix engine (cursor/pr92-thin-deploy-1209 @ a3ee5463) this file had:

    left  core/comfort/forge/bounce  outer 97 (heel 65)  inner 422
    left  light                      same crossings, and only the end G1 E-1
    right core/comfort/forge/bounce  outer 99 (heel 69)  inner 421
    right light                      same crossings, and only the end G1 E-1

Core-family in-layer retracts were already G1 E-1.5 (F1800, Bounce F1440)
on travels over 2 mm. No material emitted the 0.5 mm layer-change pair.
ApexLight's profile retract was 0, so it had no in-layer retract at all.
"""
from __future__ import annotations

import hashlib
import math
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))

SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"

# sha256 of positive-E XY G1 lines from the pre-fix engine. Travel and
# retract lines are not in the hash, so a route change must not move it.
EXTRUSION_SHA = {
    ("left", "apex_core"): "d32a3f4279e97d3d8c543f4c46a89e666793a38256977314b535241138717b33",
    ("left", "apex_comfort"): "d32a3f4279e97d3d8c543f4c46a89e666793a38256977314b535241138717b33",
    ("left", "apex_forge"): "d32a3f4279e97d3d8c543f4c46a89e666793a38256977314b535241138717b33",
    ("left", "apex_bounce"): "8209b2257d23d5838e8432d2f0e02e093e3928cfdf5ebe3520aa9dce0ee32c07",
    ("left", "apex_light"): "d73615d5f2a9621a5c2cc7334a4b9a2dbbb01d8c1108b5bca997ae2008d92024",
    ("right", "apex_core"): "30c206641462bdc04d2ad45a4cdd6159699bbac75ccb5aa420b76ac7caf338e1",
    ("right", "apex_comfort"): "30c206641462bdc04d2ad45a4cdd6159699bbac75ccb5aa420b76ac7caf338e1",
    ("right", "apex_forge"): "30c206641462bdc04d2ad45a4cdd6159699bbac75ccb5aa420b76ac7caf338e1",
    ("right", "apex_bounce"): "51ec8b5769676e868f255fe3088158b5d05c4270ac4ced95349e958a65fd06aa",
    ("right", "apex_light"): "ae71140d4d16e184e3e2441962a7171ba7ab04d7e8715927cba87dae86f8f4b7",
}
FIRST_EXTRUSION = {
    "left": {
        "core": "G1 X149.092 Y1.597 E0.07739 F600",
        "light": "G1 X151.546 Y0.090 E0.03823 F600",
    },
    "right": {
        "core": "G1 X129.808 Y1.529 E0.11319 F600",
        "light": "G1 X133.996 Y0.090 E0.02923 F600",
    },
}
# In-layer 1.5 mm retracts after the inside route. Routing lengthens a few
# chords past 2 mm, so the count is higher than the pre-fix file.
RETRACT_15 = {
    ("left", "core"): 4923,
    ("left", "light"): 4924,
    ("right", "core"): 5078,
    ("right", "light"): 5079,
}


def _y_mirror(src: Path, dest: Path) -> None:
    data = src.read_bytes()
    count = struct.unpack_from("<I", data, 80)[0]
    out = bytearray(b"\0" * 80)
    out += struct.pack("<I", count)
    for index in range(count):
        nums = struct.unpack_from("<12fH", data, 84 + index * 50)
        verts = [
            (nums[3], -nums[4], nums[5]),
            (nums[6], -nums[7], nums[8]),
            (nums[9], -nums[10], nums[11]),
        ]
        verts = list(reversed(verts))
        out += struct.pack("<3f", 0.0, 0.0, 1.0)
        for vert in verts:
            out += struct.pack("<3f", *vert)
        out += struct.pack("<H", 0)
    dest.write_bytes(bytes(out))


def _extrusion_sha(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        xy = False
        e_word = None
        for word in body.split():
            if word[:1] in "XY":
                xy = True
            elif word[:1] == "E":
                e_word = word
        if not xy or e_word is None:
            continue
        try:
            if float(e_word[1:]) > 0:
                lines.append(body)
        except ValueError:
            continue
    return hashlib.sha256(("\n".join(lines) + "\n").encode()).hexdigest()


def _first_extrusion(text: str) -> str:
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        e_word = next((word for word in body.split() if word.startswith("E")), None)
        if e_word is None or "X" not in body:
            continue
        try:
            if float(e_word[1:]) > 0:
                return body
        except ValueError:
            continue
    return ""


def _words(line: str) -> dict[str, str]:
    return {word[0]: word[1:] for word in line.split()[1:] if word}


def _retract_audit(text: str, feed: int) -> dict[str, int]:
    """Every in-layer travel over 2 mm retracts 1.5 mm. Later Z lines retract 0.5 mm."""
    lines = [raw.split(";", 1)[0].strip() for raw in text.splitlines()]
    retract = f"G1 E-1.5 F{feed}"
    down = f"G1 E-0.5 F{feed}"
    up = f"G1 E0.50 F{feed}"
    x = y = None
    index = 0
    long_travels = 0
    long_retracted = 0
    z_lines = 0
    z_paired = 0
    while index < len(lines):
        line = lines[index]
        if not line.startswith("G1"):
            index += 1
            continue
        words = _words(line)
        if "X" in words or "Y" in words:
            if "E" in words:
                if "X" in words:
                    x = float(words["X"])
                if "Y" in words:
                    y = float(words["Y"])
                index += 1
                continue
            previous = next((lines[pos] for pos in range(index - 1, -1, -1) if lines[pos].startswith("G1")), "")
            length = 0.0
            px, py = x, y
            while index < len(lines) and lines[index].startswith("G1"):
                step = _words(lines[index])
                if "E" in step or "Z" in step:
                    break
                nx = float(step["X"]) if "X" in step else px
                ny = float(step["Y"]) if "Y" in step else py
                if px is not None and nx is not None and py is not None and ny is not None:
                    length += math.hypot(nx - px, ny - py)
                px, py = nx, ny
                index += 1
            x, y = px, py
            if length > 2.0:
                long_travels += 1
                if previous == retract:
                    long_retracted += 1
            continue
        if "Z" in words:
            z_lines += 1
            previous = next((lines[pos] for pos in range(index - 1, -1, -1) if lines[pos].startswith("G1")), "")
            nxt = next((lines[pos] for pos in range(index + 1, len(lines)) if lines[pos].startswith("G1")), "")
            if z_lines > 1 and previous == down and nxt == up:
                z_paired += 1
            index += 1
            continue
        index += 1
    return {
        "long_travels": long_travels,
        "long_retracted": long_retracted,
        "z_lines": z_lines,
        "z_paired": z_paired,
    }


class TravelInsideTest(unittest.TestCase):
    """Both feet, five production native materials, one public insole."""

    @classmethod
    def setUpClass(cls):
        from server.chains.apex_core import _core_emit, prepare_belt_stl
        import native_orthotic
        from check_travel_wall_crossings import analyze

        cls.slices = {}
        with tempfile.TemporaryDirectory() as tmp:
            right = Path(tmp) / "right.stl"
            _y_mirror(SAMPLE, right)
            placed = {}
            for foot, src in (("left", SAMPLE), ("right", right)):
                prepped, _meta = prepare_belt_stl(src)
                placed[foot] = Path(tmp) / f"{foot}-placed.stl"
                placed[foot].write_bytes(prepped.read_bytes())
            for foot in ("left", "right"):
                for material in ("apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light"):
                    kwargs = {"material": material}
                    if material != "apex_light":
                        kwargs["emit"] = _core_emit(material)
                    started = time.perf_counter()
                    text, report = native_orthotic.slice_stl(placed[foot], x_offset=0.0, **kwargs)
                    elapsed = time.perf_counter() - started
                    wall = analyze(text)
                    cls.slices[(foot, material)] = {
                        "text": text,
                        "report": report,
                        "elapsed": elapsed,
                        "wall": wall,
                    }
                    print(
                        f"{foot} {material} {elapsed:.2f}s "
                        f"outer={wall['totals']['perimeter_crossings']} "
                        f"inner={wall['totals']['inner_crossings']}",
                        flush=True,
                    )

    def test_no_wall_crossing_and_extrusion_unchanged(self):
        for (foot, material), row in self.slices.items():
            totals = row["wall"]["totals"]
            label = f"{foot} {material}"
            self.assertEqual(totals["perimeter_crossings"], 0, label)
            self.assertEqual(totals["inner_crossings"], 0, label)
            self.assertEqual(row["report"]["outside_segments"], 0, label)
            self.assertTrue(row["report"]["ok"], label)
            self.assertEqual(_extrusion_sha(row["text"]), EXTRUSION_SHA[(foot, material)], label)
            family = "light" if material == "apex_light" else "core"
            self.assertEqual(_first_extrusion(row["text"]), FIRST_EXTRUSION[foot][family], label)
            limit = 20.0 if material == "apex_light" else 15.0
            self.assertLess(row["elapsed"], limit, label)

    def test_retract_on_long_travels_and_layer_changes(self):
        for (foot, material), row in self.slices.items():
            feed = 1440 if material == "apex_bounce" else 1800
            family = "light" if material == "apex_light" else "core"
            text = row["text"]
            label = f"{foot} {material}"
            self.assertEqual(text.count(f"G1 E-1.5 F{feed}"), RETRACT_15[(foot, family)], label)
            self.assertEqual(text.count(f"G1 E1.50 F{feed}"), RETRACT_15[(foot, family)], label)
            layers = text.count(";LAYER_CHANGE")
            self.assertEqual(text.count(f"G1 E-0.5 F{feed}"), layers - 1, label)
            self.assertEqual(text.count(f"G1 E0.50 F{feed}"), layers - 1, label)
            self.assertEqual(text.count("G1 E-1 ; Retract 1mm"), 1, label)
            audit = _retract_audit(text, feed)
            self.assertEqual(audit["long_retracted"], audit["long_travels"], label)
            self.assertGreater(audit["long_travels"], 0, label)
            self.assertEqual(audit["z_paired"], audit["z_lines"] - 1, label)
            # The other feed must not appear. Bounce stays at 0.8 of F1800.
            other = 1800 if feed == 1440 else 1440
            self.assertNotIn(f"G1 E-1.5 F{other}", text, label)
            self.assertNotIn(f"G1 E-0.5 F{other}", text, label)

    def test_comfort_matches_core_and_forge_keeps_core_extrusion(self):
        for foot in ("left", "right"):
            core = self.slices[(foot, "apex_core")]["text"]
            self.assertEqual(self.slices[(foot, "apex_comfort")]["text"], core)
            self.assertEqual(_extrusion_sha(self.slices[(foot, "apex_forge")]["text"]), _extrusion_sha(core))
            self.assertIn("M109 S245", self.slices[(foot, "apex_forge")]["text"])
            self.assertIn("M109 S220", self.slices[(foot, "apex_bounce")]["text"])
            self.assertIn("M190 S70", self.slices[(foot, "apex_bounce")]["text"])
