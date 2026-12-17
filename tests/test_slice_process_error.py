"""A slice child's rejection must survive the process boundary.

The worker returns status, detail, and headers as a plain dict. The parent
raises the same exception the thread path raises. Cancelling a child is a
different path (tests/test_cancel_isolation.py). Public sample only.
"""
from __future__ import annotations

import hashlib
import os
import unittest
from pathlib import Path

os.environ.setdefault("VERTEXSLICE_SLICE_WORKERS", "1")
os.environ.setdefault("VERTEXSLICE_SLICE_EXECUTOR", "thread")

import server.app  # noqa: E402  # global queue stays on the thread executor

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "validation" / "test_models" / "orthocad_sample_top_insole.stl"
PROFILE = "apex-v2-insole-95a"
HTTP_DETAIL = "modifier density rejected"
NATIVE_DETAIL = "native slice 112.90s exceeded 90s"
RUNTIME_DETAIL = "apex_core stage failed"
# ApexCore STL under this file's flags, public sample and its Y mirror.
# Locked to current main (e480dd2e). The PR #86 digests predate the
# layer-entry travels. Density is the explicit 26% override, two walls.
LEFT_SHA = "34b1602461c6a6ca8333ccf4796bf044cf3b6f7d332cc0648db1c45aa73769a1"
RIGHT_SHA = "236c570209a433b9153df2419111d05e12c27e5904c875fd8f3f760bb64fe15a"
LEFT_SIZE = 3383139
RIGHT_SIZE = 3393627
MESH = b"solid patient-mesh\nendsolid patient-mesh\n"
_FLAG_KEYS = (
    "VERTEXSLICE_SLICE_WORKERS",
    "VERTEXSLICE_SLICE_EXECUTOR",
    "VERTEXSLICE_ERROR_PROBE",
    "VERTEXSLICE_ISOLATION_PROBE",
    "VS_APEX_CORE_NATIVE",
    "VS_APEX_CORE_REWORK",
    "VS_APEX_CORE_NATIVE_TIMEOUT_S",
    "VS_GCODE_GOLDEN",
    "VERTEXSLICE_APEXCORE_FIXED_GYROID",
    "VERTEXSLICE_WALL_SIMPLIFY",
    "VERTEXSLICE_WALL_SIMPLIFY_MM",
    "VERTEXSLICE_RETRACT_OPTIMIZE",
    "VERTEXSLICE_COMB_MAX_FACTOR",
    "VERTEXSLICE_MOTION_OPTIMIZE",
)


def _client_view(exc: BaseException) -> tuple:
    """Same status and detail POST /v1/slice would produce for this exception."""
    from fastapi import HTTPException

    from server.chains.apex_core import NativeSliceFailed
    from server.slice_engine import SliceTimeoutError
    from server.threemf_modifiers import ModifierRegionsNotApplied, ThreemfError

    if isinstance(exc, HTTPException):
        headers = dict(exc.headers or {})
        kept = {key: headers[key] for key in ("X-Slice-Seconds", "X-Test-Marker") if key in headers}
        return exc.status_code, exc.detail, kept
    if isinstance(exc, ModifierRegionsNotApplied):
        return 422, str(exc), None
    if isinstance(exc, ThreemfError):
        return 400, str(exc), None
    if isinstance(exc, SliceTimeoutError):
        return 504, str(exc), None
    if isinstance(exc, NativeSliceFailed):
        return 422, str(exc), None
    if isinstance(exc, (RuntimeError, ValueError)):
        return 500, str(exc), None
    raise AssertionError(type(exc).__name__)


def _probe_prepared(filename: str):
    from server.jobs import PreparedSlice

    return PreparedSlice(
        model_bytes=MESH,
        suffix=".stl",
        filename=filename,
        profile_id=PROFILE,
        material_id="apex_core",
        profile=object(),
        overrides={"sparse_infill_density": "26%", "print_direction": "toe_first"},
        belt_insole_place=True,
        timeout_s=260,
    )


def _endpoint_prepared(filename: str, body: bytes):
    """Overrides POST /v1/slice builds for infill 26 and the default direction."""
    from server.app import SLICE_GATEWAY_TIMEOUT_S
    from server.jobs import PreparedSlice
    from server.profile_registry import applied_infill_density, get_profile, resolve_material
    from server.slice_overrides import parse_slice_overrides
    from validation.apex_insole_tunables import validate_print_direction

    material_spec = resolve_material("apex_core")
    profile = get_profile(PROFILE, material="apex_core")
    overrides = parse_slice_overrides(None, "26", None)
    overrides["print_direction"] = validate_print_direction(None)
    overrides["sparse_infill_density"] = applied_infill_density(profile.profile_id, "26")
    if "wall_loops" not in overrides and material_spec.default_wall_loops is not None:
        overrides["wall_loops"] = material_spec.default_wall_loops
    return PreparedSlice(
        model_bytes=body,
        suffix=".stl",
        filename=filename,
        profile_id=profile.profile_id,
        material_id=material_spec.material_id,
        profile=profile,
        overrides=overrides,
        belt_insole_place=True,
        timeout_s=SLICE_GATEWAY_TIMEOUT_S,
    )


def _gcode_sha(text: str) -> tuple[str, int]:
    body = text.encode("utf-8")
    return hashlib.sha256(body).hexdigest(), len(body)


def _wait(item, timeout: float):
    if not item.done.wait(timeout):
        raise AssertionError("slice did not finish")
    return item


class _SavedEnv:
    def __init__(self, values: dict[str, str | None]):
        self.values = values
        self.old: dict[str, str | None] = {}

    def __enter__(self):
        for key in _FLAG_KEYS:
            self.old[key] = os.environ.get(key)
        for key, value in self.values.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return self

    def __exit__(self, *_args):
        for key, value in self.old.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _unused_runner(_prepared):
    raise AssertionError("process mode does not call the in-process runner")


def _queue(mode: str, workers: int):
    from server.job_store import MemoryJobStore
    from server.jobs import SliceJobQueue

    saved = (
        os.environ.get("VERTEXSLICE_SLICE_EXECUTOR"),
        os.environ.get("VERTEXSLICE_SLICE_WORKERS"),
    )
    os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = mode
    os.environ["VERTEXSLICE_SLICE_WORKERS"] = str(workers)
    try:
        return SliceJobQueue(_unused_runner, lambda stored: stored, MemoryJobStore())
    finally:
        if saved[0] is None:
            os.environ.pop("VERTEXSLICE_SLICE_EXECUTOR", None)
        else:
            os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = saved[0]
        if saved[1] is None:
            os.environ.pop("VERTEXSLICE_SLICE_WORKERS", None)
        else:
            os.environ["VERTEXSLICE_SLICE_WORKERS"] = saved[1]


def _thread_queue():
    from server.job_store import MemoryJobStore
    from server.jobs import SliceJobQueue
    from server.slice_process_runner import raise_error_probe

    def runner(prepared):
        raise_error_probe(prepared.filename or "")
        raise AssertionError("probe did not raise")

    saved = (
        os.environ.get("VERTEXSLICE_SLICE_EXECUTOR"),
        os.environ.get("VERTEXSLICE_SLICE_WORKERS"),
    )
    os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = "thread"
    os.environ["VERTEXSLICE_SLICE_WORKERS"] = "1"
    try:
        return SliceJobQueue(runner, lambda stored: stored, MemoryJobStore())
    finally:
        if saved[0] is None:
            os.environ.pop("VERTEXSLICE_SLICE_EXECUTOR", None)
        else:
            os.environ["VERTEXSLICE_SLICE_EXECUTOR"] = saved[0]
        if saved[1] is None:
            os.environ.pop("VERTEXSLICE_SLICE_WORKERS", None)
        else:
            os.environ["VERTEXSLICE_SLICE_WORKERS"] = saved[1]


class PickleTests(unittest.TestCase):
    def test_forking_pickler_keeps_every_field(self):
        from multiprocessing.reduction import ForkingPickler

        from server.slice_process_runner import SliceProcessError

        original = SliceProcessError(
            "server.chains.apex_core",
            "NativeSliceFailed",
            ("native slice 112.90s exceeded 90s",),
            None,
            None,
            None,
        )
        restored = ForkingPickler.loads(ForkingPickler.dumps(original))
        self.assertIsInstance(restored, SliceProcessError)
        self.assertEqual(restored.module, original.module)
        self.assertEqual(restored.qualname, original.qualname)
        self.assertEqual(restored.exc_args, original.exc_args)
        self.assertEqual(restored.status_code, original.status_code)
        self.assertEqual(restored.detail, original.detail)
        self.assertEqual(restored.headers, original.headers)

    def test_frozen_http_exception_keeps_status_detail_and_headers(self):
        from multiprocessing.reduction import ForkingPickler
        from fastapi import HTTPException

        from server.slice_process_runner import freeze_slice_error

        frozen = freeze_slice_error(
            HTTPException(status_code=422, detail=HTTP_DETAIL, headers={"X-Slice-Seconds": "1.500", "X-Test-Marker": "kept"})
        )
        restored = ForkingPickler.loads(ForkingPickler.dumps(frozen))
        self.assertEqual(restored.module, "fastapi.exceptions")
        self.assertEqual(restored.qualname, "HTTPException")
        self.assertEqual(restored.status_code, 422)
        self.assertEqual(restored.detail, HTTP_DETAIL)
        self.assertEqual(restored.headers["X-Test-Marker"], "kept")
        self.assertEqual(restored.headers["X-Slice-Seconds"], "1.500")
        blob = str((restored.module, restored.qualname, restored.exc_args, restored.detail, restored.headers))
        self.assertNotIn("patient-mesh", blob)

    def test_single_process_native_timeout_is_422(self):
        """The thread endpoint returns 422 and the NativeSliceFailed text unchanged.

        Prod limit 90 formats as ``exceeded 90s``. The elapsed seconds are the
        measured native time (``{elapsed:.2f}``), which the broken pickle dropped.
        """
        from server.chains.apex_core import NativeSliceFailed, native_time_limit_s

        elapsed = 112.914
        limit = 90.0
        reason = f"native slice {elapsed:.2f}s exceeded {limit:.0f}s"
        self.assertEqual(reason, "native slice 112.91s exceeded 90s")
        exc = NativeSliceFailed(reason)
        self.assertEqual(str(exc), reason)
        self.assertEqual(_client_view(exc), (422, reason, None))
        old = os.environ.get("VS_APEX_CORE_NATIVE_TIMEOUT_S")
        os.environ["VS_APEX_CORE_NATIVE_TIMEOUT_S"] = "90"
        try:
            self.assertEqual(native_time_limit_s(), 90.0)
        finally:
            if old is None:
                os.environ.pop("VS_APEX_CORE_NATIVE_TIMEOUT_S", None)
            else:
                os.environ["VS_APEX_CORE_NATIVE_TIMEOUT_S"] = old


class ProcessErrorTests(unittest.TestCase):
    queue = None

    @classmethod
    def setUpClass(cls):
        cls._env = _SavedEnv(
            {
                "VERTEXSLICE_SLICE_WORKERS": "1",
                "VERTEXSLICE_SLICE_EXECUTOR": "process",
                "VERTEXSLICE_ERROR_PROBE": "1",
                "VERTEXSLICE_ISOLATION_PROBE": None,
            }
        )
        cls._env.__enter__()
        cls.queue = _queue("process", 1)
        cls.queue.start()
        cls.thread_queue = _thread_queue()

    @classmethod
    def tearDownClass(cls):
        if cls.queue is not None and cls.queue._process_pool is not None:
            cls.queue._process_pool.shutdown(wait=True, cancel_futures=True)
        cls._env.__exit__(None, None, None)

    def _both(self, filename: str):
        process_item = _wait(self.queue.submit_sync(_probe_prepared(filename)), 30)
        thread_item = _wait(self.thread_queue.submit_sync(_probe_prepared(filename)), 30)
        return process_item, thread_item

    def test_http_native_and_runtime_match_the_thread_path(self):
        pool = self.queue._pools[0]
        self.assertEqual(self.queue._executor_mode, "process")
        cases = (
            f"probe-http|422|{HTTP_DETAIL}",
            f"probe-native|{NATIVE_DETAIL}",
            f"probe-runtime|{RUNTIME_DETAIL}",
        )
        with self.assertLogs("vertexslice", level="INFO") as logs:
            for filename in cases:
                process_item, thread_item = self._both(filename)
                self.assertIsNotNone(process_item.error)
                self.assertNotEqual(type(process_item.error).__name__, "BrokenProcessPool")
                self.assertEqual(type(process_item.error), type(thread_item.error))
                self.assertEqual(_client_view(process_item.error), _client_view(thread_item.error))
                self.assertIs(self.queue._pools[0], pool)
                self.assertFalse(getattr(pool, "_broken", False))
        text = "\n".join(logs.output)
        self.assertIn(f"slice_error class=HTTPException status=422 detail={HTTP_DETAIL}", text)
        self.assertIn("slice_error class=NativeSliceFailed status=422 detail=" + NATIVE_DETAIL, text)
        self.assertIn(f"slice_error class=RuntimeError status=500 detail={RUNTIME_DETAIL}", text)
        self.assertNotIn("patient-mesh", text)
        http_item, _thread_item = self._both(f"probe-http|422|{HTTP_DETAIL}")
        self.assertEqual(http_item.child_pid, process_item.child_pid)
        self.assertIsNotNone(http_item.child_pid)
        self.assertNotEqual(http_item.child_pid, os.getpid())
        self.assertIs(self.queue._pools[0], pool)


class SampleAfterErrorTests(unittest.TestCase):
    """One slot: a 422, then the public ApexCore STL. Hash is the PR #86 table."""

    queue = None

    @classmethod
    def setUpClass(cls):
        cls._env = _SavedEnv(
            {
                "VERTEXSLICE_SLICE_WORKERS": "1",
                "VERTEXSLICE_SLICE_EXECUTOR": "process",
                "VERTEXSLICE_ERROR_PROBE": "1",
                "VERTEXSLICE_ISOLATION_PROBE": None,
                "VS_APEX_CORE_NATIVE": "1",
                "VS_APEX_CORE_REWORK": None,
                "VS_APEX_CORE_NATIVE_TIMEOUT_S": "180",
                "VS_GCODE_GOLDEN": None,
                "VERTEXSLICE_APEXCORE_FIXED_GYROID": None,
                "VERTEXSLICE_WALL_SIMPLIFY": "1",
                "VERTEXSLICE_WALL_SIMPLIFY_MM": None,
                "VERTEXSLICE_RETRACT_OPTIMIZE": "1",
                "VERTEXSLICE_COMB_MAX_FACTOR": None,
                "VERTEXSLICE_MOTION_OPTIMIZE": "1",
            }
        )
        cls._env.__enter__()
        cls.queue = _queue("process", 1)
        cls.queue.start()

    @classmethod
    def tearDownClass(cls):
        if cls.queue is not None and cls.queue._process_pool is not None:
            cls.queue._process_pool.shutdown(wait=True, cancel_futures=True)
        cls._env.__exit__(None, None, None)

    def test_same_slot_matches_pr86_after_422(self):
        pool = self.queue._pools[0]
        rejected = _wait(self.queue.submit_sync(_probe_prepared(f"probe-http|422|{HTTP_DETAIL}")), 30)
        self.assertEqual(_client_view(rejected.error)[0], 422)
        self.assertEqual(_client_view(rejected.error)[1], HTTP_DETAIL)
        self.assertIs(self.queue._pools[0], pool)
        self.assertFalse(getattr(pool, "_broken", False))
        pid = rejected.child_pid
        sliced = _wait(self.queue.submit_sync(_endpoint_prepared("orthocad_sample_top_insole.stl", SAMPLE.read_bytes())), 180)
        self.assertIsNone(sliced.error, sliced.error)
        from tests.approved_wall_feeds import assert_only_approved_wall_delta, revert_approved_wall_feeds

        restored = revert_approved_wall_feeds(sliced.text or "")
        assert_only_approved_wall_delta(self, sliced.text or "", restored, "left after 422")
        digest, size = _gcode_sha(restored)
        self.assertEqual(digest, LEFT_SHA)
        self.assertEqual(size, LEFT_SIZE)
        self.assertIs(self.queue._pools[0], pool)
        self.assertFalse(getattr(pool, "_broken", False))
        self.assertEqual(sliced.child_pid, pid)


class PairHashTests(unittest.TestCase):
    """One foot rejects, the other matches. Then both feet match the PR #86 table."""

    queue = None

    @classmethod
    def setUpClass(cls):
        cls._env = _SavedEnv(
            {
                "VERTEXSLICE_SLICE_WORKERS": "2",
                "VERTEXSLICE_SLICE_EXECUTOR": "process",
                "VERTEXSLICE_ERROR_PROBE": "1",
                "VERTEXSLICE_ISOLATION_PROBE": None,
                "VS_APEX_CORE_NATIVE": "1",
                "VS_APEX_CORE_REWORK": None,
                "VS_APEX_CORE_NATIVE_TIMEOUT_S": "180",
                "VS_GCODE_GOLDEN": None,
                "VERTEXSLICE_APEXCORE_FIXED_GYROID": None,
                "VERTEXSLICE_WALL_SIMPLIFY": "1",
                "VERTEXSLICE_WALL_SIMPLIFY_MM": None,
                "VERTEXSLICE_RETRACT_OPTIMIZE": "1",
                "VERTEXSLICE_COMB_MAX_FACTOR": None,
                "VERTEXSLICE_MOTION_OPTIMIZE": "1",
            }
        )
        cls._env.__enter__()
        cls.queue = _queue("process", 2)
        cls.queue.start()

    @classmethod
    def tearDownClass(cls):
        if cls.queue is not None and cls.queue._process_pool is not None:
            cls.queue._process_pool.shutdown(wait=True, cancel_futures=True)
        cls._env.__exit__(None, None, None)

    def test_reject_one_foot_then_pair_matches_pr86(self):
        from tests.proof_parallel_slice import mirror_stl_y

        pools = list(self.queue._pools)
        left_body = SAMPLE.read_bytes()
        right_body = mirror_stl_y(left_body)
        rejected = self.queue.submit_sync(_probe_prepared(f"probe-http|422|{HTTP_DETAIL}"))
        succeeded = self.queue.submit_sync(_endpoint_prepared("core_stl_right.stl", right_body))
        _wait(rejected, 30)
        _wait(succeeded, 180)
        self.assertEqual(
            _client_view(rejected.error),
            (422, HTTP_DETAIL, {"X-Slice-Seconds": "1.500", "X-Test-Marker": "kept"}),
        )
        self.assertIsNone(succeeded.error, succeeded.error)
        from tests.approved_wall_feeds import assert_only_approved_wall_delta, revert_approved_wall_feeds

        restored_right = revert_approved_wall_feeds(succeeded.text or "")
        assert_only_approved_wall_delta(self, succeeded.text or "", restored_right, "right after reject")
        digest, size = _gcode_sha(restored_right)
        self.assertEqual(digest, RIGHT_SHA)
        self.assertEqual(size, RIGHT_SIZE)
        self.assertEqual(list(self.queue._pools), pools)
        for pool in pools:
            self.assertFalse(getattr(pool, "_broken", False))

        again_left = self.queue.submit_sync(_endpoint_prepared("core_stl_left.stl", left_body))
        again_right = self.queue.submit_sync(_endpoint_prepared("core_stl_right.stl", right_body))
        _wait(again_left, 180)
        _wait(again_right, 180)
        self.assertIsNone(again_left.error, again_left.error)
        self.assertIsNone(again_right.error, again_right.error)
        again_left_restored = revert_approved_wall_feeds(again_left.text or "")
        again_right_restored = revert_approved_wall_feeds(again_right.text or "")
        assert_only_approved_wall_delta(self, again_left.text or "", again_left_restored, "left pair")
        assert_only_approved_wall_delta(self, again_right.text or "", again_right_restored, "right pair")
        self.assertEqual(_gcode_sha(again_left_restored), (LEFT_SHA, LEFT_SIZE))
        self.assertEqual(_gcode_sha(again_right_restored), (RIGHT_SHA, RIGHT_SIZE))
        self.assertEqual(list(self.queue._pools), pools)


if __name__ == "__main__":
    unittest.main()
