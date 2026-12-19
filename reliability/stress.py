"""Seeded 10,000-case native stress sweep.

Case ``i`` is ``random.Random(ROOT_SEED + i)`` over the passing loft envelope.
Shards are ``i % shards == shard``. The same index on any machine builds the
same shell and runs the same native slice.
"""

from __future__ import annotations

import random
import time
from typing import Any

from reliability.geometry import DENSITIES, MATERIALS, shell_and_regions
from reliability.invariants import legal_problems, section_problems
from reliability.native import orthotic

ROOT_SEED = 0x56535231  # stable across processes; not PYTHONHASHSEED
CASE_COUNT = 10_000

_LAYERS = (160, 180, 200)
_WIDTHS = (72.0, 80.0, 88.0)
_ARCH = (18.0, 20.0, 22.0)
# One optional feature. The same combinations, stacked, made handedness
# inconclusive on otherwise legal shells.
_FEATURES = (
    "plain",
    "heel_lift",
    "wedge",
    "narrow",
    "wall",
    "plantar",
    "heel_pad",
    "forefoot_pad",
)


def case_spec(index: int, *, cases: int = CASE_COUNT) -> dict[str, Any]:
    if index < 0 or index >= cases:
        raise IndexError(index)
    rng = random.Random(ROOT_SEED + index)
    density = rng.choice(DENSITIES)
    feature = rng.choice(_FEATURES)
    pad = "none"
    engrave = "none"
    if feature == "heel_pad":
        pad = "heel"
    elif feature == "forefoot_pad":
        pad = "forefoot"
    elif feature == "wall":
        engrave = "wall"
    elif feature == "plantar":
        engrave = "plantar"
    return {
        "index": index,
        "seed": ROOT_SEED + index,
        "material": rng.choice(MATERIALS),
        "density_percent": density,
        "foot": "L" if rng.randrange(2) == 0 else "R",
        "belt_layers": rng.choice(_LAYERS),
        "width_mm": rng.choice(_WIDTHS),
        "arch_mm": rng.choice(_ARCH),
        "heel_lift_mm": 2.0 if feature == "heel_lift" else 0.0,
        "wedge_mm": 1.0 if feature == "wedge" else 0.0,
        "narrow": feature == "narrow",
        "engrave": engrave,
        "pad": pad,
        "pad_density_percent": None if pad == "none" else (14 if density != 14 else 32),
        "feature": feature,
    }


def _with_corridor(spec: dict[str, Any]) -> dict[str, Any]:
    row = dict(spec)
    row["narrow"] = bool(spec.get("narrow"))
    row["corridor"] = "narrow" if row["narrow"] else "open"
    row["wedge"] = "medial" if float(spec["wedge_mm"]) else "none"
    row["arch"] = "stress"
    row["us_size"] = "stress"
    row["nominal_length_mm"] = None
    row["wall"] = "thin" if int(spec["density_percent"]) <= 20 else "thick"
    return row


def shard_indices(cases: int, shards: int, shard: int, limit: int | None = None) -> list[int]:
    if shards < 1:
        raise ValueError("shards must be >= 1")
    if shard < 0 or shard >= shards:
        raise ValueError(f"shard {shard} is outside 0..{shards - 1}")
    if cases < 1:
        raise ValueError("cases must be >= 1")
    chosen = [index for index in range(cases) if index % shards == shard]
    if limit is not None:
        if limit < 0:
            raise ValueError("limit must be >= 0")
        chosen = chosen[:limit]
    return chosen


def execute_case(index: int, *, cases: int = CASE_COUNT) -> dict[str, Any]:
    """Slice one case. Never writes G-code. A refusal leaves no text behind."""
    spec = case_spec(index, cases=cases)
    native = orthotic()
    started = time.perf_counter()
    text = ""
    try:
        triangles, regions = shell_and_regions(_with_corridor(spec))
        sections = native.sections_of(triangles, 0.0)
        preprocess = section_problems(sections)
        if preprocess:
            return {
                "index": index,
                "seed": spec["seed"],
                "outcome": "preprocess_fail",
                "detail": ",".join(preprocess),
                "elapsed_s": round(time.perf_counter() - started, 4),
                "material": spec["material"],
            }
        text, report = native.build_gcode(
            triangles,
            density_percent=int(spec["density_percent"]),
            material=spec["material"],
            regions=regions,
        )
    except native.NativeValidationError as exc:
        return {
            "index": index,
            "seed": spec["seed"],
            "outcome": "fail_closed",
            "detail": str(exc),
            "elapsed_s": round(time.perf_counter() - started, 4),
            "material": spec["material"],
            "wrote_gcode": False,
        }
    except native.NativeUnsupported as exc:
        return {
            "index": index,
            "seed": spec["seed"],
            "outcome": "fail_closed",
            "detail": str(exc),
            "elapsed_s": round(time.perf_counter() - started, 4),
            "material": spec["material"],
            "wrote_gcode": False,
        }
    except Exception as exc:
        return {
            "index": index,
            "seed": spec["seed"],
            "outcome": "crash",
            "detail": f"{type(exc).__name__}: {exc}",
            "elapsed_s": round(time.perf_counter() - started, 4),
            "material": spec["material"],
            "wrote_gcode": False,
        }
    problems = legal_problems(text, report)
    # The text stayed in memory. Callers do not persist it.
    del text
    if problems:
        return {
            "index": index,
            "seed": spec["seed"],
            "outcome": "illegal",
            "detail": ",".join(problems),
            "elapsed_s": round(time.perf_counter() - started, 4),
            "material": spec["material"],
            "wrote_gcode": False,
        }
    return {
        "index": index,
        "seed": spec["seed"],
        "outcome": "pass",
        "elapsed_s": round(time.perf_counter() - started, 4),
        "material": spec["material"],
        "foot": report.get("foot"),
        "layers": report.get("layers"),
        "wrote_gcode": False,
    }


def summarize(rows: list[dict[str, Any]], *, cases: int, shards: int, elapsed_s: float) -> dict[str, Any]:
    counts = {"pass": 0, "fail_closed": 0, "illegal": 0, "crash": 0, "preprocess_fail": 0}
    for row in rows:
        counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
    sample = len(rows)
    cpu_s = sum(float(row.get("elapsed_s") or 0.0) for row in rows)
    mean = cpu_s / sample if sample else 0.0
    # Wall-clock rate includes the workers used for this sample. The 10,000
    # estimate uses the mean per-case CPU time, then splits that across shards.
    wall_rate = sample / elapsed_s if elapsed_s > 0 else 0.0
    sequential = mean * cases if sample else None
    per_shard = (mean * (cases / shards)) if sample and shards else None
    return {
        "cases_configured": cases,
        "sample": sample,
        "shards_configured": shards,
        "counts": counts,
        "elapsed_s": round(elapsed_s, 3),
        "cpu_s": round(cpu_s, 3),
        "mean_case_s": round(mean, 4),
        "wall_cases_per_s": round(wall_rate, 4),
        "estimated_sequential_s": None if sequential is None else round(sequential, 1),
        "estimated_shard_s": None if per_shard is None else round(per_shard, 1),
        "failures": [row for row in rows if row["outcome"] != "pass"],
    }
