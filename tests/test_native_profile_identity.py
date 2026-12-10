"""Profiling off and on must emit the same G-code.

The fixture is a synthetic loft written here. It is not a scan and not
validation/test_models/orthocad_sample_top_insole.stl. Each mode is a fresh
process so the off process imports the engine with nothing wrapped.
"""
from __future__ import annotations

import hashlib
import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
_STATIONS = (
    (0.0, 122.0, 158.0, 4.0, 4.0),
    (25.0, 122.0, 158.0, 4.5, 6.0),
    (50.0, 122.0, 158.0, 5.0, 10.0),
    (70.0, 122.0, 158.0, 8.0, 14.0),
    (90.0, 122.0, 158.0, 12.0, 13.0),
)


def _quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def _loft(stations):
    rings = []
    for y, x0, x1, z0, z1 in stations:
        rings.append(((x0, y, 0.0), (x1, y, 0.0), (x1, y, z1), (x0, y, z0)))
    tris = []
    for left, right in zip(rings, rings[1:]):
        for index in range(4):
            nxt = (index + 1) % 4
            tris.extend(_quad(left[index], right[index], right[nxt], left[nxt]))
    toe, heel = rings[0], rings[-1]
    tris.extend(_quad(toe[0], toe[3], toe[2], toe[1]))
    tris.extend(_quad(heel[0], heel[1], heel[2], heel[3]))
    return tris


def _write_stl(path: Path, tris) -> None:
    with path.open("wb") as handle:
        handle.write(b"synthetic box".ljust(80, b"\0"))
        handle.write(struct.pack("<I", len(tris)))
        for tri in tris:
            flat = [0.0, 0.0, 1.0]
            for vert in tri:
                flat.extend(float(v) for v in vert)
            handle.write(struct.pack("<12fH", *flat, 0))


def _slice_both(placed: str, dest: str) -> None:
    sys.path.insert(0, str(REPO))
    sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))
    import native_orthotic

    out = Path(dest)
    wrapped = hasattr(native_orthotic.build_gcode, "__native_profile_original__")
    enabled = os.environ.get("VERTEXSLICE_NATIVE_PROFILE", "") == "1"
    for material in ("apex_core", "apex_light"):
        text, report = native_orthotic.slice_stl(
            Path(placed),
            x_offset=0.0,
            density_percent=26,
            material=material,
        )
        if "VERTEXSLICE_NATIVE_PROFILE" in text or "native_profile" in text:
            raise SystemExit(f"profile marker leaked into {material} gcode")
        (out / f"{material}.gcode").write_text(text, encoding="utf-8")
        profile = report.get("profile") if isinstance(report, dict) else None
        ops = []
        if isinstance(profile, dict):
            for item in profile.get("ops") or []:
                if isinstance(item, dict):
                    ops.append({"op": item.get("op"), "s": item.get("s"), "entries": item.get("entries")})
        meta = {
            "material": material,
            "wrapped": wrapped,
            "enabled": enabled,
            "has_profile": isinstance(profile, dict),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "bytes": len(text.encode("utf-8")),
            "ok": bool(report.get("ok")),
            "ops": ops,
        }
        (out / f"{material}.json").write_text(json.dumps(meta), encoding="utf-8")


class NativeProfileIdentityTest(unittest.TestCase):
    def test_apex_core_and_apex_light_gcode_match_with_profile_off_and_on(self):
        from server.app import compact_native_profile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stl = root / "box.stl"
            _write_stl(stl, _loft(_STATIONS))
            off_dir = root / "off"
            on_dir = root / "on"
            off_dir.mkdir()
            on_dir.mkdir()
            self._run(stl, off_dir, enabled=False)
            self._run(stl, on_dir, enabled=True)
            for material in ("apex_core", "apex_light"):
                off_text = (off_dir / f"{material}.gcode").read_bytes()
                on_text = (on_dir / f"{material}.gcode").read_bytes()
                self.assertEqual(off_text, on_text)
                off = json.loads((off_dir / f"{material}.json").read_text(encoding="utf-8"))
                on = json.loads((on_dir / f"{material}.json").read_text(encoding="utf-8"))
                self.assertTrue(off["ok"], off)
                self.assertTrue(on["ok"], on)
                self.assertFalse(off["wrapped"], off)
                self.assertFalse(off["has_profile"], off)
                self.assertTrue(on["wrapped"], on)
                self.assertTrue(on["has_profile"], on)
                self.assertEqual(off["sha256"], on["sha256"])
                header = compact_native_profile({"ops": on["ops"]})
                self.assertIsNotNone(header)
                self.assertLess(len(header.encode("utf-8")), 2048)
                self.assertNotIn("/", header)
                self.assertNotIn("\\", header)
                parsed = json.loads(header)
                self.assertTrue(parsed, on["ops"])
                print(f"profile-identity {material} sha256 {off['sha256']} bytes {off['bytes']}", flush=True)

    def _run(self, stl: Path, dest: Path, enabled: bool) -> None:
        env = os.environ.copy()
        if enabled:
            env["VERTEXSLICE_NATIVE_PROFILE"] = "1"
        else:
            env.pop("VERTEXSLICE_NATIVE_PROFILE", None)
        proc = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "--slice-both", str(stl), str(dest)],
            env=env,
            cwd=str(REPO),
            capture_output=True,
            text=True,
            timeout=180,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + "\n" + proc.stderr)


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--slice-both":
        _slice_both(sys.argv[2], sys.argv[3])
    else:
        unittest.main()
