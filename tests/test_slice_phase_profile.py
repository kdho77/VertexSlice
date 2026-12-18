"""Phase timings and the runtime fingerprint. G-code bytes do not move.

The mesh is a synthetic loft. It has no patient name, no order id, and no
patient STL.
"""
from __future__ import annotations

import asyncio
import logging
import os
import tempfile
import time
import unittest
from pathlib import Path

import numpy as np

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

REPO = Path(__file__).resolve().parents[1]
ENGINE = REPO / "experiments" / "native_slicer_handoff" / "engine"
PROFILE = "apex-v2-insole-95a"


def _loft(stations):
    """Watertight ruled solid. Each station is ``(y, [(x, z), ...])``."""
    tris = []
    rings = []
    for y, ring in stations:
        rings.append([(point[0], y, point[1]) for point in ring])

    def quad(a, b, c, d):
        tris.append((a, b, c))
        tris.append((a, c, d))

    for left, right in zip(rings, rings[1:]):
        count = len(left)
        for index in range(count):
            quad(left[index], left[(index + 1) % count], right[(index + 1) % count], right[index])

    def center(ring):
        return (
            sum(point[0] for point in ring) / len(ring),
            ring[0][1],
            sum(point[2] for point in ring) / len(ring),
        )

    def fan(ring, tip, reverse):
        count = len(ring)
        for index in range(count):
            start = ring[index]
            end = ring[(index + 1) % count]
            tris.append((tip, end, start) if reverse else (tip, start, end))

    fan(rings[0], center(rings[0]), True)
    fan(rings[-1], center(rings[-1]), False)
    return np.asarray(tris, dtype=np.float64)


def _flange(x0, x1, z_left, z_right, frac=0.62):
    """Taller on +X so the toolpath has a hand. Synthetic, not a scan."""
    knee = x0 + (x1 - x0) * frac
    shelf = min(x1 - 1.0, knee + 10.0)
    return [(x0, 0.0), (x1, 0.0), (x1, z_right), (shelf, z_right), (knee, z_left), (x0, z_left)]


def _synthetic_sole():
    """Toe-first wedge long enough for the handedness rules. No patient mesh."""
    specs = (
        (0, 110, 165, 2.2, 8.0),
        (40, 105, 170, 3.0, 10.5),
        (80, 108, 168, 6.0, 14.0),
        (120, 118, 158, 10.0, 18.0),
    )
    return _loft([(y, _flange(x0, x1, z_left, z_right)) for y, x0, x1, z_left, z_right in specs])


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(record.getMessage())


class PhaseClockTests(unittest.TestCase):
    def test_flag_off_disables_even_an_explicit_true(self):
        from server.phase_profile import clock_module

        clock = clock_module()
        saved = os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
        try:
            self.assertTrue(clock.phase_profile_enabled())
            self.assertTrue(clock.phase_profile_enabled(True))
            self.assertFalse(clock.phase_profile_enabled(False))
            os.environ["VERTEXSLICE_PHASE_PROFILE"] = "0"
            self.assertFalse(clock.phase_profile_enabled())
            self.assertFalse(clock.phase_profile_enabled(True))
            self.assertFalse(clock.PhaseClock(True).enabled)
            os.environ["VERTEXSLICE_PHASE_PROFILE"] = "false"
            self.assertFalse(clock.phase_profile_enabled(True))
            os.environ["VERTEXSLICE_PHASE_PROFILE"] = "1"
            self.assertTrue(clock.phase_profile_enabled())
            self.assertFalse(clock.phase_profile_enabled(False))
        finally:
            if saved is None:
                os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
            else:
                os.environ["VERTEXSLICE_PHASE_PROFILE"] = saved

    def test_summary_has_every_key_and_clamps(self):
        from server.phase_profile import SLICE_PHASE_KEYS, phase_summary, phases_fit_budget

        summary = phase_summary({"mesh_section_s": -3, "gyroid_s": 0.2, "emit_s": float("nan")})
        self.assertEqual(tuple(summary), SLICE_PHASE_KEYS)
        self.assertTrue(all(value >= 0.0 for value in summary.values()))
        self.assertEqual(summary["mesh_section_s"], 0.0)
        self.assertEqual(summary["gyroid_s"], 0.2)
        self.assertEqual(summary["emit_s"], 0.0)
        self.assertEqual(summary["travel_s"], 0.0)
        self.assertTrue(phases_fit_budget(summary, 0.2))
        self.assertFalse(phases_fit_budget({"gyroid_s": 2.0}, 0.5, tolerance=0.05))


class SyntheticSlicePhaseTests(unittest.TestCase):
    def test_gcode_bytes_match_with_and_without_profiling(self):
        import sys

        sys.path.insert(0, str(ENGINE))
        import native_orthotic
        from server.phase_profile import SLICE_PHASE_KEYS, phases_fit_budget

        tris = _synthetic_sole()
        saved = os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
        try:
            text_off, report_off = native_orthotic.build_gcode(tris, density_percent=26, phase_profile=False)
            t0 = time.perf_counter()
            text_on, report_on = native_orthotic.build_gcode(tris, density_percent=26, phase_profile=True)
            elapsed = time.perf_counter() - t0
        finally:
            if saved is None:
                os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
            else:
                os.environ["VERTEXSLICE_PHASE_PROFILE"] = saved

        self.assertEqual(text_on.encode("utf-8"), text_off.encode("utf-8"))
        self.assertNotIn("slice_phases", report_off)
        phases = report_on["slice_phases"]
        self.assertEqual(tuple(phases), SLICE_PHASE_KEYS)
        for key, value in phases.items():
            self.assertGreaterEqual(value, 0.0, key)
            self.assertGreater(value, 0.0, key)
        self.assertTrue(phases_fit_budget(phases, elapsed, tolerance=0.05), phases)
        self.assertLessEqual(sum(phases.values()), elapsed + 0.05)

    def test_env_flag_keeps_stl_and_regional_gcode_bytes(self):
        """STL and a regional modifier, ApexCore and ApexLight. Synthetic loft only."""
        import sys

        sys.path.insert(0, str(ENGINE))
        import native_orthotic

        tris = _synthetic_sole()
        ring = [(130.0, 1.0), (150.0, 1.0), (150.0, 8.0), (130.0, 8.0)]
        regions = [
            {
                "triangles": _loft([(40.0, ring), (80.0, ring)]),
                "percent": 20,
                "pattern": "gyroid",
            }
        ]
        saved = os.environ.get("VERTEXSLICE_PHASE_PROFILE")
        try:
            cases = (
                ("apex_core", None),
                ("apex_light", None),
                ("apex_core", regions),
                ("apex_light", regions),
            )
            for material, region_list in cases:
                os.environ["VERTEXSLICE_PHASE_PROFILE"] = "0"
                text_off, report_off = native_orthotic.build_gcode(
                    tris,
                    density_percent=26,
                    material=material,
                    regions=region_list,
                    phase_profile=None,
                )
                if material == "apex_core" and region_list is None:
                    forced, forced_report = native_orthotic.build_gcode(
                        tris,
                        density_percent=26,
                        material=material,
                        phase_profile=True,
                    )
                    self.assertEqual(forced.encode("utf-8"), text_off.encode("utf-8"))
                    self.assertNotIn("slice_phases", forced_report)
                os.environ["VERTEXSLICE_PHASE_PROFILE"] = "1"
                text_on, report_on = native_orthotic.build_gcode(
                    tris,
                    density_percent=26,
                    material=material,
                    regions=region_list,
                    phase_profile=None,
                )
                self.assertEqual(text_on.encode("utf-8"), text_off.encode("utf-8"), material)
                self.assertNotIn("slice_phases", report_off, material)
                self.assertIn("slice_phases", report_on, material)
        finally:
            if saved is None:
                os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
            else:
                os.environ["VERTEXSLICE_PHASE_PROFILE"] = saved


class SliceTimingLogTests(unittest.TestCase):
    def setUp(self) -> None:
        from server.app import app, slice_queue
        from server.jobs import configure_slice_logger

        self.app = app
        self.queue = slice_queue
        self.queue.reset_for_tests()
        self.capture = _Capture()
        configure_slice_logger().addHandler(self.capture)

    def tearDown(self) -> None:
        from server.jobs import configure_slice_logger

        configure_slice_logger().removeHandler(self.capture)
        self.queue.reset_for_tests()

    def test_phase_keys_are_logged_and_returned(self):
        asyncio.run(self._logged())

    async def _logged(self):
        import httpx
        from server.phase_profile import REGION_PHASE_KEYS, SLICE_PHASE_KEYS

        phases = {key: 0.004 for key in SLICE_PHASE_KEYS}

        def fake(dest, profile, **kwargs):
            work = Path(kwargs["work_dir"])
            work.mkdir(parents=True, exist_ok=True)
            path = work / "out.gcode"
            path.write_bytes(b"; phase\n")
            return path, {"elapsed_s": 0.05, "peak_rss_kb": 7, "slice_phases": phases}

        def verify(*_args, **kwargs):
            clock = kwargs.get("phase_clock")
            self.assertIsNotNone(clock)
            self.assertNotIn("phase_s", {"prepared": 1, "verified": 1})
            for key in REGION_PHASE_KEYS:
                clock.add(key, 0.002)
            return {"prepared": 1, "verified": 1}

        from unittest import mock

        with mock.patch("server.app.slice_stl", fake), mock.patch("server.app.is_3mf_file", return_value=True), mock.patch(
            "server.region_infill.verify_sliced_regions", verify
        ):
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10.0) as client:
                response = await client.post(
                    "/v1/slice",
                    data={"profile_id": PROFILE, "material": "apex_core", "infill_density": "26"},
                    files={"model": ("model.3mf", b"solid t\nendsolid t\n", "model/3mf")},
                )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.content, b"; phase\n")
        self.assertEqual(response.headers["X-Slice-Seconds"], "0.05")
        header = response.headers["X-Slice-Phases"]
        region_header = response.headers["X-Region-Phases"]
        for key in SLICE_PHASE_KEYS:
            self.assertIn(f"{key}=", header)
        for key in REGION_PHASE_KEYS:
            self.assertIn(f"{key}=", region_header)
        lines = [line for line in self.capture.lines if line.startswith("slice_timing ")]
        self.assertTrue(lines, self.capture.lines)
        line = lines[-1]
        for token in (
            "queue_wait_s=",
            "prep_s=",
            "slice_s=0.05",
            "region_verify_s=",
            "total_s=",
            "profile=" + PROFILE,
            "material=apex_core",
            "suffix=.3mf",
            "outcome=ok",
            "printer=apex_v2",
        ):
            self.assertIn(token, line)
        for key in SLICE_PHASE_KEYS:
            self.assertIn(f"{key}=", line)
        for key in REGION_PHASE_KEYS:
            self.assertIn(f"{key}=", line)
        self.assertNotIn("model.3mf", line)
        logged = {}
        for part in line.split():
            if "=" not in part or part.startswith("slice_timing"):
                continue
            key, value = part.split("=", 1)
            if key in SLICE_PHASE_KEYS:
                logged[key] = float(value)
        self.assertEqual(set(logged), set(SLICE_PHASE_KEYS))
        self.assertTrue(all(value >= 0.0 for value in logged.values()))
        self.assertLessEqual(sum(logged.values()), 0.05 + 0.05)

    def test_flag_off_omits_phase_tokens(self):
        asyncio.run(self._off())

    async def _off(self):
        import httpx
        from server.phase_profile import SLICE_PHASE_KEYS

        saved = os.environ.get("VERTEXSLICE_PHASE_PROFILE")
        os.environ["VERTEXSLICE_PHASE_PROFILE"] = "0"
        seen = {}

        def fake(dest, profile, **kwargs):
            work = Path(kwargs["work_dir"])
            work.mkdir(parents=True, exist_ok=True)
            path = work / "out.gcode"
            path.write_bytes(b"; phase\n")
            phases = {key: 0.004 for key in SLICE_PHASE_KEYS}
            return path, {"elapsed_s": 0.05, "peak_rss_kb": 7, "slice_phases": phases}

        def verify(*_args, **kwargs):
            seen["clock"] = kwargs.get("phase_clock")
            return {"prepared": 1, "verified": 1}

        from unittest import mock

        try:
            with mock.patch("server.app.slice_stl", fake), mock.patch("server.app.is_3mf_file", return_value=True), mock.patch(
                "server.region_infill.verify_sliced_regions", verify
            ):
                transport = httpx.ASGITransport(app=self.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10.0) as client:
                    response = await client.post(
                        "/v1/slice",
                        data={"profile_id": PROFILE, "material": "apex_core", "infill_density": "26"},
                        files={"model": ("model.3mf", b"solid t\nendsolid t\n", "model/3mf")},
                    )
        finally:
            if saved is None:
                os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
            else:
                os.environ["VERTEXSLICE_PHASE_PROFILE"] = saved
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIsNone(seen["clock"])
        self.assertNotIn("X-Slice-Phases", response.headers)
        self.assertNotIn("X-Region-Phases", response.headers)
        self.assertEqual(response.headers["X-Slice-Seconds"], "0.05")
        self.assertIn("X-Region-Verify-Seconds", response.headers)
        lines = [line for line in self.capture.lines if line.startswith("slice_timing ")]
        self.assertTrue(lines, self.capture.lines)
        line = lines[-1]
        self.assertIn("region_verify_s=", line)
        self.assertIn("slice_s=0.05", line)
        self.assertIn("printer=apex_v2", line)
        self.assertNotIn("mesh_section_s=", line)
        self.assertNotIn("region_load_s=", line)
        self.assertNotIn("region_measure_s=", line)


def _restore_env(name: str, saved: str | None) -> None:
    if saved is None:
        os.environ.pop(name, None)
    else:
        os.environ[name] = saved


class RegionPhaseTests(unittest.TestCase):
    def _empty_placement(self, stl: Path) -> dict:
        return {
            "placed_main_stl": str(stl),
            "placed_main_bounds": {"min": [0, 0, 0], "max": [1, 1, 1]},
            "placed_modifiers": [],
        }

    def _write_box(self, folder: Path) -> Path:
        stl = folder / "box.stl"
        stl.write_text(
            "solid box\n"
            "facet normal 0 0 1\nouter loop\n"
            "vertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\n"
            "endloop\nendfacet\nendsolid box\n",
            encoding="utf-8",
        )
        return stl

    def test_empty_modifier_keeps_timing_off_the_report(self):
        from server.phase_profile import REGION_PHASE_KEYS, new_phase_clock
        from server.region_infill import verify_sliced_regions

        saved = os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                stl = self._write_box(Path(tmp))
                placement = self._empty_placement(stl)
                clock = new_phase_clock(keys=REGION_PHASE_KEYS)
                t0 = time.perf_counter()
                report = verify_sliced_regions(
                    stl,
                    "; none\n",
                    material="apex_core",
                    global_density_pct=26,
                    placement=placement,
                    phase_clock=clock,
                )
                elapsed = time.perf_counter() - t0
                again = verify_sliced_regions(
                    stl,
                    "; none\n",
                    material="apex_core",
                    global_density_pct=26,
                    placement=placement,
                )
        finally:
            _restore_env("VERTEXSLICE_PHASE_PROFILE", saved)
        self.assertEqual(again, report)
        self.assertNotIn("phase_s", report)
        self.assertEqual(report["prepared"], 0)
        self.assertEqual(report["verified"], 0)
        phases = clock.summary()
        self.assertEqual(tuple(phases), REGION_PHASE_KEYS)
        self.assertGreaterEqual(phases["region_load_s"], 0.0)
        for key in REGION_PHASE_KEYS:
            if key != "region_load_s":
                self.assertEqual(phases[key], 0.0, key)
        self.assertLessEqual(sum(phases.values()), elapsed + 0.05)

    def test_flag_off_does_not_start_regional_spans(self):
        from server.region_infill import verify_sliced_regions

        class _Spy:
            enabled = True

            def begin(self, key):
                raise AssertionError(key)

            def end(self, token):
                raise AssertionError(token)

        saved = os.environ.get("VERTEXSLICE_PHASE_PROFILE")
        os.environ["VERTEXSLICE_PHASE_PROFILE"] = "0"
        try:
            with tempfile.TemporaryDirectory() as tmp:
                stl = self._write_box(Path(tmp))
                placement = self._empty_placement(stl)
                timed = verify_sliced_regions(
                    stl,
                    "; none\n",
                    material="apex_core",
                    global_density_pct=26,
                    placement=placement,
                    phase_clock=_Spy(),
                )
                plain = verify_sliced_regions(
                    stl,
                    "; none\n",
                    material="apex_core",
                    global_density_pct=26,
                    placement=placement,
                )
        finally:
            _restore_env("VERTEXSLICE_PHASE_PROFILE", saved)
        self.assertEqual(timed, plain)
        self.assertNotIn("phase_s", timed)

    def test_six_spans_stay_off_the_measurement(self):
        from server.phase_profile import REGION_PHASE_KEYS, new_phase_clock
        from server.region_infill import CORE_Y_MACH_OFFSET_MM, SPARSE_INSET_MM, verify_sliced_regions
        from server.threemf_modifiers import prepare_belt_3mf
        from tests.test_region_infill import _MODIFIER, _PART, _fill_xs, parallel_gcode
        from tests.test_threemf_modifiers import write_modifier_3mf

        saved = os.environ.pop("VERTEXSLICE_PHASE_PROFILE", None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                src = Path(tmp) / "model.3mf"
                write_modifier_3mf(src, main=_PART, modifier=_MODIFIER, density="20%")
                _dest, meta = prepare_belt_3mf(src, dest_dir=Path(tmp) / "out")
                part = meta["placed_main_bounds"]
                region = meta["placed_modifiers"][0]
                xs = (
                    _fill_xs(part["xmin"] + SPARSE_INSET_MM, region["xmin"], 4.0)
                    + _fill_xs(region["xmax"], part["xmax"] - SPARSE_INSET_MM, 4.0)
                    + _fill_xs(region["xmin"], region["xmax"], 5.2)
                )
                gcode = parallel_gcode(
                    y_off=CORE_Y_MACH_OFFSET_MM, xs=xs, mz0=4, mz1=12, model_y=12
                )
                placement = {
                    "placed_main_stl": meta["placed_main_stl"],
                    "placed_main_bounds": part,
                    "placed_modifiers": meta["placed_modifiers"],
                }
                clock = new_phase_clock(keys=REGION_PHASE_KEYS)
                fresh = verify_sliced_regions(
                    src,
                    gcode,
                    material="apex_core",
                    global_density_pct=26,
                    phase_clock=clock,
                )
                reused = verify_sliced_regions(
                    src,
                    gcode,
                    material="apex_core",
                    global_density_pct=26,
                    placement=placement,
                )
        finally:
            _restore_env("VERTEXSLICE_PHASE_PROFILE", saved)
        self.assertEqual(reused, fresh)
        self.assertNotIn("phase_s", fresh)
        self.assertNotIn("phase_s", reused)
        phases = clock.summary()
        self.assertEqual(tuple(phases), REGION_PHASE_KEYS)
        for key in REGION_PHASE_KEYS:
            self.assertGreater(phases[key], 0.0, key)


class RuntimeFingerprintTests(unittest.TestCase):
    def test_hash_is_deterministic_and_content_sensitive(self):
        from server.runtime_fingerprint import compute_runtime_fingerprint, runtime_file_list

        engine = "experiments/native_slicer_handoff/engine"
        live = runtime_file_list()
        self.assertEqual(
            live[:8],
            (
                f"{engine}/native_orthotic.py",
                f"{engine}/native_validate.py",
                "server/app.py",
                "server/region_infill.py",
                f"{engine}/toolpath_opt.py",
                f"{engine}/gyroid.py",
                f"{engine}/constants.py",
                f"{engine}/extrusion.py",
            ),
        )
        chains = [rel for rel in live if rel.startswith("server/chains/") and rel.endswith(".py")]
        self.assertEqual(chains, sorted(chains))
        self.assertIn("server/chains/apex_core.py", chains)
        self.assertIn("server/chains/apex_light.py", chains)
        self.assertLess(live.index(f"{engine}/extrusion.py"), live.index(chains[0]))
        self.assertLess(live.index(chains[-1]), live.index("server/threemf_modifiers.py"))
        self.assertLess(live.index("server/threemf_modifiers.py"), live.index("server/jobs.py"))
        self.assertLess(live.index("server/jobs.py"), live.index(f"{engine}/phase_clock.py"))
        self.assertLess(live.index(f"{engine}/phase_clock.py"), live.index("server/printers.py"))
        self.assertLess(live.index("server/printers.py"), live.index("server/final_gcode.py"))
        profiles = [rel for rel in live if rel.startswith("resources/profiles/")]
        self.assertEqual(profiles, sorted(profiles))
        self.assertIn("resources/profiles/IdeaFormer/machine/Vertex Apex V2 1.0 nozzle.json", profiles)
        self.assertIn("resources/profiles/IdeaFormer/filament/ApexLight.json", profiles)
        self.assertIn("resources/profiles/IdeaFormer/filament/VERTEX_APEX_CORE_95A.json", profiles)
        self.assertGreater(live.index(profiles[0]), live.index(f"{engine}/phase_clock.py"))

        def tree(root: Path, marker: bytes) -> None:
            chains_dir = root / "server" / "chains"
            chains_dir.mkdir(parents=True)
            (chains_dir / "aaa.py").write_bytes(b"")
            (chains_dir / "zzz.py").write_bytes(b"")
            rels = runtime_file_list(root)
            self.assertEqual(
                [rel for rel in rels if rel.startswith("server/chains/")],
                ["server/chains/aaa.py", "server/chains/zzz.py"],
            )
            for rel in rels:
                path = root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"runtime " + rel.encode("utf-8") + b"\n" + marker)

        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b, tempfile.TemporaryDirectory() as c:
            tree(Path(a), b"same")
            tree(Path(b), b"same")
            tree(Path(c), b"changed")
            saved_git = os.environ.get("GIT_SHA")
            saved_image = os.environ.get("VERTEXSLICE_IMAGE")
            saved_dep = os.environ.get("RAILWAY_DEPLOYMENT_ID")
            os.environ["GIT_SHA"] = "abc123"
            os.environ["VERTEXSLICE_IMAGE"] = "image-1"
            os.environ["RAILWAY_DEPLOYMENT_ID"] = "dep-9"
            try:
                left = compute_runtime_fingerprint(Path(a))
                right = compute_runtime_fingerprint(Path(b))
                changed = compute_runtime_fingerprint(Path(c))
                os.environ.pop("VERTEXSLICE_IMAGE", None)
                bare = compute_runtime_fingerprint(Path(a))
            finally:
                _restore_env("GIT_SHA", saved_git)
                _restore_env("VERTEXSLICE_IMAGE", saved_image)
                _restore_env("RAILWAY_DEPLOYMENT_ID", saved_dep)
        self.assertEqual(left, right)
        self.assertRegex(left["files_sha256"], r"^[0-9a-f]{16}$")
        self.assertNotEqual(left["files_sha256"], changed["files_sha256"])
        self.assertEqual(left["git_sha"], "abc123")
        self.assertEqual(left["image"], "image-1")
        self.assertEqual(left["deployment_id"], "dep-9")
        self.assertNotEqual(left["image"], left["deployment_id"])
        self.assertEqual(set(left), {"files_sha256", "git_sha", "image", "deployment_id"})
        self.assertEqual(bare["image"], "")
        self.assertEqual(bare["deployment_id"], "dep-9")
        self.assertEqual(bare["files_sha256"], left["files_sha256"])

    def test_health_keeps_existing_fields_and_logs_fingerprint(self):
        asyncio.run(self._health())

    async def _health(self):
        import httpx
        from server.app import app, log_startup
        from server.jobs import configure_slice_logger
        from server.runtime_fingerprint import current_fingerprint

        capture = _Capture()
        configure_slice_logger().addHandler(capture)
        saved_image = os.environ.pop("VERTEXSLICE_IMAGE", None)
        saved_dep = os.environ.get("RAILWAY_DEPLOYMENT_ID")
        os.environ["RAILWAY_DEPLOYMENT_ID"] = "dep-not-an-image"
        try:
            log_startup()
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=10.0) as client:
                response = await client.get("/health")
            self.assertEqual(response.status_code, 200, response.text)
            body = response.json()
            self.assertEqual(sorted(body), ["build", "runtime_fingerprint", "service", "status"])
            self.assertEqual(body["status"], "ok")
            self.assertEqual(body["service"], "vertexslice-slicer")
            self.assertIn("build", body)
            fingerprint = body["runtime_fingerprint"]
            self.assertEqual(fingerprint, current_fingerprint())
            self.assertRegex(fingerprint["files_sha256"], r"^[0-9a-f]{16}$")
            self.assertIn("git_sha", fingerprint)
            self.assertEqual(fingerprint["image"], "")
            self.assertEqual(fingerprint["deployment_id"], "dep-not-an-image")
            self.assertNotEqual(fingerprint["image"], fingerprint["deployment_id"])
            lines = [line for line in capture.lines if line.startswith("startup runtime_fingerprint ")]
            self.assertEqual(len(lines), 1, capture.lines)
            self.assertIn("files_sha256=" + fingerprint["files_sha256"], lines[0])
            self.assertIn("git_sha=", lines[0])
            self.assertIn("image=unset", lines[0])
            self.assertIn("deployment_id=dep-not-an-image", lines[0])
        finally:
            configure_slice_logger().removeHandler(capture)
            _restore_env("VERTEXSLICE_IMAGE", saved_image)
            _restore_env("RAILWAY_DEPLOYMENT_ID", saved_dep)


if __name__ == "__main__":
    unittest.main()
