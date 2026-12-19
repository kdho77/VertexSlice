"""100 curated native manufacturing designs.

The schedule is a fixed function of the design index. Regenerating it on
another machine yields the same ids, parameters, and geometry digests.
``fast`` is the PR subset. ``full`` is the nightly sweep.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from reliability.geometry import (
    DENSITIES,
    MATERIALS,
    geometry_sha256,
    shell_and_regions,
)

# Clinical size label and approximate foot length. Belt stations and width stay
# inside the loft that classifies and slices: 160 through 200 stations, 72–90 mm.
US_SIZES = (
    {"us_size": "W5", "nominal_length_mm": 220.0, "belt_layers": 160, "width_mm": 72.0},
    {"us_size": "W7", "nominal_length_mm": 235.0, "belt_layers": 164, "width_mm": 74.0},
    {"us_size": "M6", "nominal_length_mm": 241.0, "belt_layers": 168, "width_mm": 76.0},
    {"us_size": "W9", "nominal_length_mm": 248.0, "belt_layers": 172, "width_mm": 78.0},
    {"us_size": "M8", "nominal_length_mm": 260.0, "belt_layers": 176, "width_mm": 80.0},
    {"us_size": "W11", "nominal_length_mm": 262.0, "belt_layers": 180, "width_mm": 82.0},
    {"us_size": "M10", "nominal_length_mm": 273.0, "belt_layers": 184, "width_mm": 84.0},
    {"us_size": "M12", "nominal_length_mm": 286.0, "belt_layers": 188, "width_mm": 86.0},
    {"us_size": "M13", "nominal_length_mm": 292.0, "belt_layers": 194, "width_mm": 88.0},
    {"us_size": "M15", "nominal_length_mm": 305.0, "belt_layers": 200, "width_mm": 90.0},
)

ARCHES = (
    {"arch": "low", "arch_mm": 18.0},
    {"arch": "medium", "arch_mm": 20.0},
    {"arch": "high", "arch_mm": 22.0},
)

# One optional feature per design. Stacking a lift, a wedge, engraving, and a
# pad on a short wide shell is what made handedness inconclusive.
_FEATURES = (
    {},
    {"heel_lift_mm": 2.0},
    {"wedge_mm": 1.0},
    {"narrow": True},
    {"engrave": "wall"},
    {"engrave": "plantar"},
    {"pad": "heel"},
    {"pad": "forefoot"},
)

# C001–C008 are the eight features and all five materials. C011 is a thick wall.
FAST_IDS = (
    "C001", "C002", "C003", "C004", "C005", "C006", "C007", "C008", "C011",
)

CORPUS_COUNT = 100


def _pad_density(shell: int) -> int:
    # A pad at the shell density is a no-op in the native planner.
    return 14 if shell != 14 else 32


def design_spec(index: int) -> dict[str, Any]:
    """One curated design. ``index`` is 0-based.

    Size, foot, material, density, and arch vary together. Heel lift, wedge,
    corridor, engraving, and hardness pad are applied one at a time.
    """
    if index < 0 or index >= CORPUS_COUNT:
        raise IndexError(index)
    size = US_SIZES[index % len(US_SIZES)]
    arch = ARCHES[(index // 2) % len(ARCHES)]
    material = MATERIALS[index % len(MATERIALS)]
    density = DENSITIES[(index // 5) % len(DENSITIES)]
    foot = "L" if (index // 5) % 2 == 0 else "R"
    feature = _FEATURES[index % len(_FEATURES)]
    heel = float(feature.get("heel_lift_mm", 0.0))
    wedge_mm = float(feature.get("wedge_mm", 0.0))
    engrave = str(feature.get("engrave", "none"))
    pad = str(feature.get("pad", "none"))
    narrow = bool(feature.get("narrow", False))
    return {
        "id": f"C{index + 1:03d}",
        "us_size": size["us_size"],
        "nominal_length_mm": size["nominal_length_mm"],
        "belt_layers": size["belt_layers"],
        "width_mm": size["width_mm"],
        "foot": foot,
        "material": material,
        "density_percent": density,
        "wall": "thin" if density <= 20 else "thick",
        "heel_lift_mm": heel,
        "wedge": "medial" if wedge_mm else "none",
        "wedge_mm": wedge_mm,
        "arch": arch["arch"],
        "arch_mm": arch["arch_mm"],
        "pad": pad,
        "pad_density_percent": None if pad == "none" else _pad_density(density),
        "engrave": engrave,
        "corridor": "narrow" if narrow else "open",
        "narrow": narrow,
    }


def iter_designs() -> Iterable[dict[str, Any]]:
    for index in range(CORPUS_COUNT):
        yield design_spec(index)


def manifest_records() -> list[dict[str, Any]]:
    """Specs plus the geometry digest. No slice."""
    records = []
    for spec in iter_designs():
        triangles, regions = shell_and_regions(spec)
        row = dict(spec)
        row["triangles"] = int(triangles.shape[0])
        row["geometry_sha256"] = geometry_sha256(triangles, regions)
        records.append(row)
    return records


def manifest_document() -> dict[str, Any]:
    records = manifest_records()
    return {
        "schema": "vertexslice.native_corpus.v1",
        "count": len(records),
        "fast_ids": list(FAST_IDS),
        "materials": list(MATERIALS),
        "designs": records,
    }


def manifest_json() -> str:
    return json.dumps(manifest_document(), indent=2, sort_keys=True) + "\n"


def slice_design(spec: dict[str, Any]) -> dict[str, Any]:
    """Slice one curated design in memory. A refusal writes no G-code."""
    import time

    from reliability.invariants import legal_problems, section_problems
    from reliability.native import orthotic

    native = orthotic()
    started = time.perf_counter()
    try:
        triangles, regions = shell_and_regions(spec)
        sections = native.sections_of(triangles, 0.0)
        preprocess = section_problems(sections)
        text, report = native.build_gcode(
            triangles,
            density_percent=int(spec["density_percent"]),
            material=spec["material"],
            regions=regions,
        )
        problems = preprocess + legal_problems(text, report)
        outcome = "pass" if not problems else "illegal"
        detail = "" if not problems else ",".join(problems)
        foot = report.get("foot")
        layers = report.get("layers")
    except Exception as exc:
        outcome = "fail_closed" if type(exc).__name__ in (
            "NativeValidationError",
            "NativeUnsupported",
            "ValueError",
        ) else "crash"
        detail = f"{type(exc).__name__}: {exc}"
        foot = None
        layers = None
    return {
        "id": spec["id"],
        "material": spec["material"],
        "us_size": spec["us_size"],
        "foot": spec["foot"],
        "outcome": outcome,
        "detail": detail,
        "elapsed_s": round(time.perf_counter() - started, 3),
        "report_foot": foot,
        "layers": layers,
    }


def select_designs(subset: str) -> list[dict[str, Any]]:
    if subset not in ("fast", "full"):
        raise ValueError("subset must be fast or full")
    rows = manifest_records()
    if subset == "full":
        return rows
    wanted = set(FAST_IDS)
    chosen = [row for row in rows if row["id"] in wanted]
    if len(chosen) != len(FAST_IDS):
        raise RuntimeError(f"fast subset resolved {len(chosen)} of {len(FAST_IDS)}")
    return chosen
