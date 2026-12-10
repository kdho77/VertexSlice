"""Opt-in timing for the native slicer. Measurement only.

Off unless VERTEXSLICE_NATIVE_PROFILE=1 when native_orthotic is imported.
When off, nothing is wrapped and the slicer runs the exact same code.
When on, wrapped functions are called with the same arguments and their
return values are passed through untouched; only wall-clock time,
invocation counts and repeat-input counts are recorded.
"""
from __future__ import annotations

import functools
import os
import sys
import time

_perf = time.perf_counter
_state = None
_installed = False

# A call inside one of these categories is charged to it, whatever it calls.
STICKY = {"shadow_layer_planning", "regional_modifier_sections"}

CATEGORY_LABELS = {
    "triangle_plane": "Triangle-plane intersections",
    "contour": "Contour reconstruction",
    "walls_solid": "Wall and solid-layer generation",
    "gyroid": "Gyroid generation and clipping",
    "travel_comb": "Travel routing and combing",
    "shadow_layer_planning": "Shadow-layer planning",
    "motion_wall_opt": "Motion and wall optimization",
    "gcode_emission": "G-code emission",
    "validation_geometry": "Validation geometry reconstruction and unions",
    "validation_motion": "Motion validation",
    "validation_bonding": "Bonding validation",
    "validation_handedness": "Handedness validation",
    "validation_other": "Remaining validation checks",
    "regional_modifier_sections": "Regional modifier slicing (3MF only)",
    "layer_bookkeeping": "Layer bookkeeping (slowdown, entry, seam)",
    "mesh_read": "STL read",
    "build_other": "Other build_gcode work",
}


def enabled() -> bool:
    return os.environ.get("VERTEXSLICE_NATIVE_PROFILE", "") == "1"


class _Run:
    __slots__ = ("stack", "cat_excl", "cat_entries", "fn_calls", "fn_incl", "fn_depth", "repeat", "t0")

    def __init__(self):
        self.stack = []
        self.cat_excl = {}
        self.cat_entries = {}
        self.fn_calls = {}
        self.fn_incl = {}
        self.fn_depth = {}
        self.repeat = {}
        self.t0 = _perf()


def start() -> None:
    global _state
    _state = _Run() if enabled() else None


def active() -> bool:
    return _state is not None


def _enter(run, cat):
    if run.stack and run.stack[-1][0] in STICKY:
        cat = run.stack[-1][0]
    if not run.stack or run.stack[-1][0] != cat:
        run.cat_entries[cat] = run.cat_entries.get(cat, 0) + 1
    run.stack.append([cat, _perf(), 0.0])


def _leave(run):
    now = _perf()
    cat, began, child = run.stack.pop()
    elapsed = now - began
    run.cat_excl[cat] = run.cat_excl.get(cat, 0.0) + (elapsed - child)
    if run.stack:
        run.stack[-1][2] += elapsed
    return elapsed


def push(cat: str) -> None:
    run = _state
    if run is not None:
        _enter(run, cat)


def pop() -> None:
    run = _state
    if run is not None and run.stack:
        _leave(run)


last_summary = None


def finish(total_s: float | None = None) -> dict | None:
    global _state, last_summary
    run = _state
    _state = None
    if run is None:
        return None
    wall = _perf() - run.t0
    while run.stack:
        _leave(run)
    total = wall if total_s is None else total_s
    cats = []
    for cat, sec in sorted(run.cat_excl.items(), key=lambda kv: -kv[1]):
        cats.append(
            {
                "op": cat,
                "label": CATEGORY_LABELS.get(cat, cat),
                "s": round(sec, 4),
                "pct": round(100.0 * sec / total, 2) if total else None,
                "entries": run.cat_entries.get(cat, 0),
            }
        )
    repeats = {}
    for name, keys in run.repeat.items():
        calls = sum(keys.values())
        distinct = len(keys)
        repeats[name] = {"calls": calls, "distinct_inputs": distinct, "repeat_calls": calls - distinct,
                         "max_same_input": max(keys.values()) if keys else 0}
    summary = {
        "wall_s": round(wall, 4),
        "attributed_s": round(sum(run.cat_excl.values()), 4),
        "ops": cats,
        "functions": {
            name: {"calls": run.fn_calls[name], "incl_s": round(run.fn_incl.get(name, 0.0), 4)}
            for name in sorted(run.fn_calls, key=lambda n: -run.fn_incl.get(n, 0.0))
        },
        "repeats": repeats,
    }
    last_summary = summary
    return summary


def _wrap(fn, name, cat, classify=None, repeat_key=None):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        run = _state
        if run is None:
            return fn(*args, **kwargs)
        c = classify(args, kwargs) if classify is not None else cat
        run.fn_calls[name] = run.fn_calls.get(name, 0) + 1
        if repeat_key is not None:
            try:
                key = repeat_key(args, kwargs)
            except Exception:
                key = None
            if key is not None:
                seen = run.repeat.setdefault(name, {})
                seen[key] = seen.get(key, 0) + 1
        depth = run.fn_depth.get(name, 0)
        run.fn_depth[name] = depth + 1
        _enter(run, c)
        try:
            return fn(*args, **kwargs)
        finally:
            elapsed = _leave(run)
            run.fn_depth[name] = depth
            if depth == 0:
                run.fn_incl[name] = run.fn_incl.get(name, 0.0) + elapsed

    wrapper.__native_profile_original__ = fn
    return wrapper


def _id0(args, kwargs):
    return id(args[0]) if args else None


def _plan_layer_cat(args, kwargs):
    return "shadow_layer_planning" if kwargs.get("spacing_only") else "walls_solid"


def _emit_cat(args, kwargs):
    # build_gcode's main call always passes retract_optimize; the shadow call does not.
    return "travel_comb" if "retract_optimize" in kwargs else "shadow_layer_planning"


# (module attr, function name, category, classify, repeat key)
_NATIVE = [
    ("read_stl", "mesh_read", None, None),
    ("sections_of", "contour", None, None),
    ("_shells", "contour", None, None),
    ("_shell_is_cavity", "contour", None, None),
    ("_cut_shell", "triangle_plane", None, None),
    ("_segments", "triangle_plane", None, None),
    ("_stitch", "contour", None, None),
    ("_nest", "contour", None, None),
    ("_loop_shapes", "contour", None, None),
    ("_poly_parts", "contour", None, None),
    ("_modifier_layers", "regional_modifier_sections", None, None),
    ("_plan_layer", None, _plan_layer_cat, None),
    ("_concentric", "walls_solid", None, None),
    ("_on_belt", "walls_solid", None, _id0),
    ("_gyroid_in", "gyroid", None, None),
    ("_apply_fixed_flow", "gyroid", None, None),
    ("_apply_soft_flow", "gyroid", None, None),
    ("_bond_ring", "gyroid", None, None),
    ("_clip_chains", "gyroid", None, None),
    ("_split_density", "gyroid", None, None),
    ("_order_chains", "gyroid", None, None),
    ("_emit_paths", None, _emit_cat, None),
    ("order_disconnected", "travel_comb", None, None),
    ("_connect", "travel_comb", None, None),
    ("_plan_cache", "travel_comb", None, _id0),
    ("_travel_cache", "travel_comb", None, _id0),
    ("_comb_source_polygons", "travel_comb", None, _id0),
    ("_polygon_parts", "travel_comb", None, _id0),
    ("build_comb_zones", "travel_comb", None, None),
    ("_path_in_zones", "travel_comb", None, None),
    ("_layer_busy", "shadow_layer_planning", None, None),
    ("_spacing_time_differs", "shadow_layer_planning", None, None),
    ("_scale_extrusion", "shadow_layer_planning", None, None),
    ("_slow", "layer_bookkeeping", None, None),
    ("_layer_entry", "travel_comb", None, None),
    ("_seam_point", "travel_comb", None, _id0),
    ("_end_point", "layer_bookkeeping", None, None),
    ("_seat_first_wall_on_belt", "walls_solid", None, None),
    ("_apply_wall_simplify", "motion_wall_opt", None, None),
    ("_seat_travel_doors", "motion_wall_opt", None, None),
    ("drop_quantized_duplicates", "motion_wall_opt", None, None),
    ("_print_minutes", "gcode_emission", None, None),
    ("_production_start", "gcode_emission", None, None),
    ("_production_end", "gcode_emission", None, None),
    ("_validate", "validation_other", None, None),
    ("_bond_gap", "validation_bonding", None, None),
    ("build_gcode", "build_other", None, None),
    # Detail inside the big stages (same category as their caller's stage).
    ("_rings", "walls_solid", None, None),
    ("_belt_bond_material", "walls_solid", None, None),
    ("_belt_beads", "walls_solid", None, None),
    ("_connect_raw", "travel_comb", None, None),
    ("_finish_travel", "travel_comb", None, None),
    ("_path_blocked", "travel_comb", None, None),
    ("_comb", "travel_comb", None, None),
    ("_route_inside_walls", "travel_comb", None, None),
    ("_stays_inside", "travel_comb", None, None),
    ("_straight_inside", "travel_comb", None, None),
    ("_seal_notches", "travel_comb", None, None),
    ("_seal_raw_segments", "travel_comb", None, None),
    ("_route_segment", "travel_comb", None, None),
    ("_walk_inset", "travel_comb", None, None),
    ("_unrouted_fallback", "travel_comb", None, None),
    ("simplify_wall_path", "motion_wall_opt", None, None),
    ("path_length", "motion_wall_opt", None, None),
    ("_printed_wall_edges", "motion_wall_opt", None, None),
    ("_crosses_printed", "motion_wall_opt", None, None),
]

_TOOLPATH_OPT = [
    ("max_deviation", "motion_wall_opt", None, None),
    ("_rdp", "motion_wall_opt", None, None),
    ("_split_long", "motion_wall_opt", None, None),
    ("_simplify_ring", "motion_wall_opt", None, None),
]

_VALIDATE_MOD = [
    ("_scan_gcode", "validation_other", None, None),
    ("motion_defects", "validation_motion", None, None),
    ("_layer_parts", "validation_geometry", None, _id0),
    ("_island_hop", "validation_motion", None, None),
    ("_raw_same_island_notch", "validation_motion", None, None),
    ("belt_start_defects", "validation_other", None, None),
]


def install(native_module) -> bool:
    """Wrap the native slicer's stage functions in place. Only when enabled."""
    global _installed
    if _installed or not enabled():
        return False
    mod = native_module
    for attr, cat, classify, key in _NATIVE:
        fn = getattr(mod, attr, None)
        if fn is None:
            continue
        setattr(mod, attr, _wrap(fn, attr, cat, classify, key))
    try:
        import toolpath_opt as tpo

        for attr, cat, classify, key in _TOOLPATH_OPT:
            fn = getattr(tpo, attr, None)
            if fn is not None:
                setattr(tpo, attr, _wrap(fn, "toolpath_opt." + attr, cat, classify, key))
    except Exception:
        pass
    out = getattr(mod, "_Out", None)
    if out is not None:
        out.travel = _wrap(out.travel, "_Out.travel", "gcode_emission")
        out.extrude = _wrap(out.extrude, "_Out.extrude", "gcode_emission")
    try:
        import native_validate as nv

        for attr, cat, classify, key in _VALIDATE_MOD:
            fn = getattr(nv, attr, None)
            if fn is not None:
                setattr(nv, attr, _wrap(fn, "native_validate." + attr, cat, classify, key))
    except Exception:
        pass
    try:
        gates = str(mod.REPO / "validation" / "handedness_gates")
        added = gates not in sys.path
        if added:
            sys.path.insert(0, gates)
        try:
            import hand_classify as hc
        finally:
            if added and gates in sys.path:
                sys.path.remove(gates)

        hc.classify_points = _wrap(hc.classify_points, "hand_classify.classify_points", "validation_handedness")
    except Exception:
        pass
    _installed = True
    return True
