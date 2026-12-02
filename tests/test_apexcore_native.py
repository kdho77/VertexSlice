"""VS_APEX_CORE_NATIVE wiring. Flag off must leave the Orca chain bytes alone."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))
sys.path.insert(0, str(REPO / "experiments" / "native_slicer_handoff" / "engine"))


class NativeFlagTest(unittest.TestCase):
    def _stl(self, work: Path) -> Path:
        stl = work / "raw.stl"
        tri = struct.pack("<12fH", 0, 0, 1, 0, 0, 0, 10, 0, 1, 0, 20, 2, 0)
        stl.write_bytes(b"\0" * 80 + struct.pack("<I", 1) + tri)
        return stl

    def test_flag_off_bytes_unchanged(self):
        import subprocess as subprocess_mod

        from server.chains.apex_core import run_apex_core

        body = (
            "; CONFIG_BLOCK_START\n"
            "; print_direction = toe_first\n"
            "; slow_down_layer_time = 4\n"
            "; CONFIG_BLOCK_END\n"
            "G1 X1.000 Y2.000 E0.01000\n"
        )
        old_native = os.environ.pop("VS_APEX_CORE_NATIVE", None)
        old_rework = os.environ.pop("VS_APEX_CORE_REWORK", None)
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)
                seen: list[str] = []

                def fake_run(cmd, **_kwargs):
                    name = Path(cmd[1]).name
                    seen.append(name)
                    if name == "slice_apexcore_g2b.py":
                        Path(cmd[5]).write_text("; raw\n", encoding="utf-8")
                    elif name == "topfix_apexcore.py":
                        Path(cmd[3]).write_bytes(body.encode("utf-8"))
                    return subprocess_mod.CompletedProcess(cmd, 0, "", "")

                with mock.patch("server.chains.apex_core.subprocess.run", fake_run):
                    path, stats = run_apex_core(stl, work_dir=work / "out")
                self.assertEqual(path.read_bytes(), body.encode("utf-8"))
                self.assertNotIn("native", stats)
                self.assertNotIn("rework", stats)
                self.assertIn("slice_apexcore_g2b.py", seen)
                self.assertEqual(seen[-1], "check_gcode.py")
        finally:
            if old_native is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old_native
            if old_rework is None:
                os.environ.pop("VS_APEX_CORE_REWORK", None)
            else:
                os.environ["VS_APEX_CORE_REWORK"] = old_rework

    def test_flag_on_skips_orca(self):
        from server.chains.apex_core import run_apex_core
        import native_orthotic

        text = "; native fixture\nG1 X0.000 Y0.000 E0.01000\n"
        report = {"layers": 3, "foot": "LEFT"}
        old = os.environ.get("VS_APEX_CORE_NATIVE")
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
        try:
            with tempfile.TemporaryDirectory() as td:
                work = Path(td)
                stl = self._stl(work)

                def boom(*_a, **_k):
                    raise AssertionError("Orca stage ran with VS_APEX_CORE_NATIVE=1")

                with mock.patch("server.chains.apex_core.subprocess.run", boom), mock.patch.object(
                    native_orthotic, "slice_stl", return_value=(text, report)
                ):
                    path, stats = run_apex_core(stl, work_dir=work / "out")
                self.assertEqual(path.read_text(encoding="utf-8"), text)
                self.assertEqual(stats["native"], "1")
                self.assertEqual(stats["native_validation"], "pass")
                self.assertEqual(stats["native_layers"], 3)
                self.assertEqual(stats["native_foot"], "LEFT")
                self.assertNotIn("rework", stats)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE"] = old


if __name__ == "__main__":
    unittest.main()
