#!/usr/bin/env python3
"""Supplemental feasibility: geometry-derived windows vs the hardcoded band.

The hollow predicate, 0.25 mm sample, bead, and the production path generator
are unchanged. Only the set of layers that set is applied to changes.

Sections are analytic belt-frame toolpaths, not a slicer run. Each layer has
two horizontal outer-wall skins and, where the model says so, one sparse bead
across the air or a second unfilled pocket. The script does not write G-code
and does not modify production code.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "g2b_heelmod"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from postprocess_g2b import (  # noqa: E402
    _BAND_E_PER_MM,
    _BAND_FEED,
    _BAND_FIRST,
    _BAND_LAST,
    _band_paths,
    forefoot_last_layer,
)
from measure_feasibility import (  # noqa: E402
    BIN_MM,
    bead_width,
    classify_columns,
    volumetric_flow,
)

BELT = 0.650538
SKIN_W = 1.10
INFILL_W = 1.00
X_CENTER = 140.0
REF_LAYERS = 439
AREA = math.pi * (1.75 * 0.5) ** 2


def layer_count_for(length_mm: float) -> int:
    return max(1, int(round(length_mm / BELT)))


def layer_z(layer: int) -> float:
    return (layer + 1) * BELT


def bucket(n: int) -> str:
    last = forefoot_last_layer(n)
    if n >= 300:
        return "orthocad_bucket_last_165"
    if 40 <= n <= 220:
        return "insole_bucket_last_31"
    if n < 40:
        return "unsupported_under_40"
    return "unsupported_221_to_299"


def production_band_runs(n: int) -> bool:
    """Same guards as ``_band_sparse_infill``."""
    last = forefoot_last_layer(n)
    if last is None or last < _BAND_LAST:
        return False
    return n >= _BAND_LAST + 1


def skins(layer: int, x0: float, x1: float, separation: float) -> list[dict]:
    """Two horizontal outer walls. ``separation`` is centerline to centerline."""
    y0 = 0.80
    y1 = y0 + separation
    out = []
    for y in (y0, y1):
        out.append(
            {
                "layer": layer,
                "kind": "skin",
                "type": "Outer wall",
                "x0": x0,
                "y0": y,
                "x1": x1,
                "y1": y,
                "w": SKIN_W,
                "L": abs(x1 - x0),
            }
        )
    return out


def infill(layer: int, x0: float, x1: float, separation: float) -> dict:
    y = 0.80 + 0.5 * separation
    return {
        "layer": layer,
        "kind": "inner",
        "type": "Sparse infill",
        "x0": x0,
        "y0": y,
        "x1": x1,
        "y1": y,
        "w": INFILL_W,
        "L": abs(x1 - x0),
    }


def build(case: dict) -> dict:
    n = layer_count_for(case["length_mm"])
    length = n * BELT
    hollow_a = case["transition"] * length
    hollow_b = hollow_a + case["hollow_frac"] * length
    heel_a = length * (1.0 - case["heel_void"]) if case["heel_void"] else None
    rows = []
    labels = {}
    for layer in range(n):
        z = layer_z(layer)
        shift = case["curve_mm"] * math.sin(math.pi * min(z, length) / length)
        x0 = X_CENTER - 0.5 * case["width_mm"] + shift
        x1 = X_CENTER + 0.5 * case["width_mm"] + shift
        if heel_a is not None and z >= heel_a:
            kind = "heel_void"
            sep = case["separation_mm"]
            segs = skins(layer, x0, x1, sep)
        elif z < hollow_a:
            kind = "thin"
            sep = case["thin_separation_mm"]
            segs = skins(layer, x0, x1, sep)
        elif z < hollow_b:
            kind = "forefoot_hollow"
            sep = case["separation_mm"]
            segs = skins(layer, x0, x1, sep)
        elif case["open_shell"]:
            kind = "body_empty"
            sep = case["separation_mm"]
            segs = skins(layer, x0, x1, sep)
        else:
            kind = "gyroid"
            sep = case["separation_mm"]
            segs = skins(layer, x0, x1, sep)
            segs.append(infill(layer, x0, x1, sep))
        labels[layer] = kind
        rows.extend(segs)
    by = {}
    for seg in rows:
        by.setdefault(seg["layer"], []).append(seg)
    hollow = {}
    covered = {}
    for layer, group in by.items():
        h, c = classify_columns(group)
        if h:
            hollow[layer] = h
        if c:
            covered[layer] = c
    return {
        "n": n,
        "length_mm": length,
        "labels": labels,
        "hollow": hollow,
        "covered": covered,
        "z": {layer: layer_z(layer) for layer in range(n)},
    }


def mm(cols_by_layer: dict, layers: set[int] | None = None) -> float:
    total = 0
    for layer, cols in cols_by_layer.items():
        if layers is not None and layer not in layers:
            continue
        total += len(cols)
    return total * BIN_MM


def layers_of(model: dict, kind: str) -> set[int]:
    return {layer for layer, label in model["labels"].items() if label == kind}


def first_unfilled_run(model: dict) -> set[int]:
    """Toe-side contiguous hollow run, stopped when infill covers the section."""
    chosen = set()
    started = False
    for layer in range(model["n"]):
        hollow = layer in model["hollow"]
        covered = layer in model["covered"]
        label = model["labels"][layer]
        if not started:
            if hollow:
                started = True
                chosen.add(layer)
            continue
        if hollow:
            chosen.add(layer)
            continue
        if covered or label == "thin":
            break
        break
    return chosen


def fraction_layers(model: dict, fraction: float) -> set[int]:
    limit = fraction * model["length_mm"]
    return {layer for layer, z in model["z"].items() if z <= limit}


def scaled_band(n: int) -> set[int]:
    a = int(round(_BAND_FIRST * n / REF_LAYERS))
    b = int(round(_BAND_LAST * n / REF_LAYERS))
    return set(range(min(a, b), max(a, b) + 1))


def production_layers(n: int) -> set[int]:
    if not production_band_runs(n):
        return set()
    return set(range(_BAND_FIRST, _BAND_LAST + 1))


def score(model: dict, window: set[int]) -> dict:
    truth = layers_of(model, "forefoot_hollow")
    heel = layers_of(model, "heel_void")
    body = layers_of(model, "body_empty")
    gyroid = layers_of(model, "gyroid")
    caught = window & truth
    missed = truth - window
    heel_hit = window & heel & set(model["hollow"])
    body_hit = window & body & set(model["hollow"])
    gyroid_hit = window & gyroid & set(model["hollow"])
    true_mm = mm(model["hollow"], truth)
    return {
        "true_mm": true_mm,
        "caught_mm": mm(model["hollow"], caught),
        "missed_mm": mm(model["hollow"], missed),
        "heel_false_mm": mm(model["hollow"], heel_hit),
        "body_empty_mm": mm(model["hollow"], body_hit),
        "gyroid_marked_mm": mm(model["hollow"], gyroid_hit),
        "covered_in_window_mm": mm(model["covered"], window & gyroid),
        "window_layers": len(window),
    }


def repair_ok(model: dict, window: set[int]) -> dict:
    """The retained bead, against the air the predicate already measured."""
    width = bead_width(_BAND_E_PER_MM, AREA)
    flow = volumetric_flow(width, _BAND_FEED)
    airs = []
    for layer in window:
        for col in model["hollow"].get(layer, []):
            airs.append(col["air"])
    if not airs:
        return {"columns": 0, "bead_width_mm": width, "flow_mm3_s": flow, "fits": True}
    min_air = min(airs)
    press = max(0.0, 0.5 * width - 0.5 * min_air)
    return {
        "columns": len(airs),
        "min_air_mm": min_air,
        "bead_width_mm": width,
        "flow_mm3_s": flow,
        "press_into_skin_mm": press,
        "fits": press < SKIN_W and flow <= 17.1,
    }


def generator_covers(model: dict, window: set[int]) -> dict | None:
    """How much of one layer the unchanged ``_band_paths`` actually crosses."""
    layers = sorted(layer for layer in window if model["hollow"].get(layer))
    if not layers:
        return None
    layer = layers[len(layers) // 2]
    cols = {col["bin"]: (col["phigh"], col["dlow"]) for col in model["hollow"][layer]}
    paths = _band_paths(model["z"][layer], cols)

    def hit(binn: int, gap: tuple[float, float], use_connector: bool) -> bool:
        x = (binn + 0.5) * BIN_MM
        for path in paths:
            # The connector is the polyline appended for bins the gyroid missed.
            # Gyroid waves are long; the connector is one path per missed run
            # and its points sit on the 0.25 mm column centers.
            on_centers = all(abs((p[0] / BIN_MM) - round(p[0] / BIN_MM)) < 1e-6 for p in path[:2])
            if on_centers and not use_connector:
                continue
            if (not on_centers) and use_connector:
                continue
            for (x0, y0), (x1, y1) in zip(path, path[1:]):
                if abs(x1 - x0) < 1e-12:
                    continue
                if x < min(x0, x1) - 1e-9 or x > max(x0, x1) + 1e-9:
                    continue
                y = y0 + (x - x0) / (x1 - x0) * (y1 - y0)
                if gap[0] < y < gap[1]:
                    return True
        return False

    gyroid_hits = sum(1 for b, g in cols.items() if hit(b, g, False))
    either_hits = sum(1 for b, g in cols.items() if hit(b, g, False) or hit(b, g, True))
    return {
        "layer": layer,
        "columns": len(cols),
        "gyroid_box_hits": gyroid_hits,
        "with_connector_hits": either_hits,
    }


CASES = [
    {"name": "reference_station", "length_mm": 285, "width_mm": 95, "separation_mm": 5.0, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "hollow_early", "length_mm": 285, "width_mm": 95, "separation_mm": 5.0, "transition": 0.15, "hollow_frac": 0.05, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "hollow_late", "length_mm": 285, "width_mm": 95, "separation_mm": 5.0, "transition": 0.55, "hollow_frac": 0.05, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "short_under_40", "length_mm": 22, "width_mm": 70, "separation_mm": 5.0, "transition": 0.30, "hollow_frac": 0.25, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "insole_bucket", "length_mm": 90, "width_mm": 80, "separation_mm": 5.0, "transition": 0.25, "hollow_frac": 0.12, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "gap_221_299", "length_mm": 170, "width_mm": 90, "separation_mm": 5.0, "transition": 0.30, "hollow_frac": 0.08, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "long_foot", "length_mm": 420, "width_mm": 95, "separation_mm": 5.0, "transition": 0.22, "hollow_frac": 0.05, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "narrow", "length_mm": 285, "width_mm": 62, "separation_mm": 5.0, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "wide", "length_mm": 285, "width_mm": 130, "separation_mm": 5.0, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "marginal_thickness", "length_mm": 285, "width_mm": 95, "separation_mm": 2.40, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "deep_thickness", "length_mm": 285, "width_mm": 95, "separation_mm": 8.0, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "curved", "length_mm": 285, "width_mm": 95, "separation_mm": 5.0, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 18, "heel_void": 0.0, "open_shell": False},
    {"name": "curved_early_bucket", "length_mm": 90, "width_mm": 80, "separation_mm": 5.0, "transition": 0.20, "hollow_frac": 0.10, "curve_mm": 12, "heel_void": 0.0, "open_shell": False},
    {"name": "heel_void", "length_mm": 285, "width_mm": 95, "separation_mm": 5.0, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 0, "heel_void": 0.08, "open_shell": False},
    {"name": "open_shell", "length_mm": 285, "width_mm": 95, "separation_mm": 5.0, "transition": 0.36, "hollow_frac": 0.035, "curve_mm": 0, "heel_void": 0.0, "open_shell": True},
    {"name": "gap_marginal", "length_mm": 170, "width_mm": 75, "separation_mm": 2.40, "transition": 0.40, "hollow_frac": 0.10, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
    {"name": "hollow_past_60", "length_mm": 285, "width_mm": 95, "separation_mm": 5.0, "transition": 0.72, "hollow_frac": 0.06, "curve_mm": 0, "heel_void": 0.0, "open_shell": False},
]


def main() -> None:
    out = Path(__file__).resolve().parent / "evidence" / "windows.json"
    fractions = (0.20, 0.30, 0.40, 0.50, 0.60, 0.70)
    cases = []
    for spec in CASES:
        spec = dict(spec)
        spec.setdefault("thin_separation_mm", 1.20)
        model = build(spec)
        windows = {
            "production": production_layers(model["n"]),
            "scaled_index": scaled_band(model["n"]),
            "first_unfilled_run": first_unfilled_run(model),
        }
        for fraction in fractions:
            windows[f"fraction_{fraction:.2f}"] = fraction_layers(model, fraction)
        scores = {name: score(model, layers) for name, layers in windows.items()}
        truth_layers = sorted(layers_of(model, "forefoot_hollow"))
        entry = {
            "name": spec["name"],
            "length_mm": spec["length_mm"],
            "realized_length_mm": model["length_mm"],
            "layers": model["n"],
            "bucket": bucket(model["n"]),
            "band_runs": production_band_runs(model["n"]),
            "width_mm": spec["width_mm"],
            "separation_mm": spec["separation_mm"],
            "transition": spec["transition"],
            "hollow_frac": spec["hollow_frac"],
            "curve_mm": spec["curve_mm"],
            "heel_void": spec["heel_void"],
            "open_shell": spec["open_shell"],
            "forefoot_last_layer": forefoot_last_layer(model["n"]),
            "truth_layer_span": [truth_layers[0], truth_layers[-1]] if truth_layers else None,
            "true_hollow_mm": scores["production"]["true_mm"],
            "heel_hollow_mm": mm(model["hollow"], layers_of(model, "heel_void")),
            "gyroid_covered_mm": mm(model["covered"], layers_of(model, "gyroid")),
            "scores": scores,
            "repair_first_run": repair_ok(model, windows["first_unfilled_run"]),
            "repair_production": repair_ok(model, windows["production"]),
        }
        if spec["name"] in {"reference_station", "wide", "curved", "hollow_early", "short_under_40"}:
            entry["generator"] = generator_covers(model, windows["first_unfilled_run"])
        cases.append(entry)

    def totals(window: str, names: list[str] | None = None) -> dict:
        chosen = [c for c in cases if names is None or c["name"] in names]
        true_mm = sum(c["scores"][window]["true_mm"] for c in chosen)
        caught = sum(c["scores"][window]["caught_mm"] for c in chosen)
        missed = sum(c["scores"][window]["missed_mm"] for c in chosen)
        heel = sum(c["scores"][window]["heel_false_mm"] for c in chosen)
        body = sum(c["scores"][window]["body_empty_mm"] for c in chosen)
        gyroid = sum(c["scores"][window]["gyroid_marked_mm"] for c in chosen)
        covered = sum(c["scores"][window]["covered_in_window_mm"] for c in chosen)
        return {
            "models": len(chosen),
            "true_mm": true_mm,
            "caught_mm": caught,
            "missed_mm": missed,
            "recall": (caught / true_mm) if true_mm else None,
            "heel_false_mm": heel,
            "body_empty_mm": body,
            "gyroid_marked_mm": gyroid,
            "covered_preserved_mm": covered,
        }

    bounded = [c["name"] for c in cases if not c["open_shell"]]
    report = {
        "predicate": "production column test, 0.25 mm, thickness>=3, air>1, cover>0.02",
        "bead": {
            "e_per_mm": _BAND_E_PER_MM,
            "feed": _BAND_FEED,
            "width_mm": bead_width(_BAND_E_PER_MM, AREA),
            "flow_mm3_s": volumetric_flow(bead_width(_BAND_E_PER_MM, AREA), _BAND_FEED),
        },
        "note": "Analytic sections. Not a slicer run. Gyroid here is one bead across the air, enough for the cover test.",
        "totals_all": {name: totals(name) for name in ("production", "scaled_index", "first_unfilled_run", "fraction_0.40")},
        "totals_excluding_open_shell": {
            name: totals(name, bounded) for name in ("production", "scaled_index", "first_unfilled_run", "fraction_0.40")
        },
        "fraction_sweep_excluding_open_shell": {f"fraction_{f:.2f}": totals(f"fraction_{f:.2f}", bounded) for f in fractions},
        "cases": cases,
    }
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"wrote {out}")
    for name, block in report["totals_excluding_open_shell"].items():
        print(
            f"{name:22} recall={block['recall']:.3f} caught={block['caught_mm']:.1f} "
            f"missed={block['missed_mm']:.1f} heel={block['heel_false_mm']:.1f} "
            f"gyroid_marked={block['gyroid_marked_mm']:.1f}"
        )
    print("open shell first run", cases[-2]["scores"]["first_unfilled_run"] if cases[-2]["name"] == "open_shell" else "see json")
    for case in cases:
        if case["name"] == "open_shell":
            print("open_shell", {k: case["scores"]["first_unfilled_run"][k] for k in ("caught_mm", "missed_mm", "body_empty_mm")})
        span = case["truth_layer_span"]
        print(f"  {case['name']:22} n={case['layers']:4} {case['bucket']:28} span={span} band={case['band_runs']}")


if __name__ == "__main__":
    main()
