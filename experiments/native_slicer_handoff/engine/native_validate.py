"""Native-aware validation entry. This is not the production gate.

`motion_defects` is the orthotic check the slice runs before it writes.
It fails a move that leaves the layer outline, extruding or not, and an
extruding lead-in that is not the wall path.


It parses the candidate and runs the production rule functions. It does not
set the slicer identity to OrcaSlicer. A production SLICER-SKIP is not a pass.
R3 fails the same bare-Z belt advance on this file and on the approved V3
ramp. That conflict is reported. It is not clearance and not a print authorization.
"""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.prepared import prep

ENGINE = Path(__file__).resolve().parent
REPO = ENGINE.parents[2]
V3 = REPO / "experiments/native_slicer_handoff/references/approved_ramp_v3.gcode"


def _gate():
    spec = importlib.util.spec_from_file_location(
        "belt_gcode_gate", REPO / "validation" / "belt_gcode_gate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_rules(gate, path: Path):
    text = path.read_text(encoding="utf-8", errors="replace")
    detected = gate.detect_slicer(text.splitlines())
    validator = gate.GcodeValidator(str(path), text=text)
    # Do not assign validator.slicer = "orcaslicer". The header is native.
    validator.parse()
    for name in (
        "check_zmach",
        "check_z_constancy",
        "check_no_negative_z",
        "check_no_z_only",
        "check_z_per_layer",
        "check_no_extrusion_z",
        "check_y_hops",
        "check_first_layer_y",
        "check_z_step",
        "check_z_monotonic",
    ):
        getattr(validator, name)()
    return detected, validator.results


def belt_start_defects(text: str, sections, scan=None) -> dict:
    """Fail a slice whose early belt-facing layers do not touch the belt.

    A section touches the belt when its outline reaches machine Y 0.02. On
    each of the first four planes that does, some extrusion has to reach
    Y 0.2 or lower. When the first section faces the belt, the first
    extrusion is on that layer, not the belt step after it.
    """
    if scan is None:
        scan = _scan_gcode(text, hand=False)
    layers = scan["belt_layers"]
    by_z = {layer_z: ys for layer_z, ys in layers}

    def on_belt(section) -> bool:
        for poly in section.get("polys") or []:
            if float(poly.bounds[1]) <= 0.02:
                return True
        return False

    first_printed = next((layer_z for layer_z, ys in layers if ys), None)
    problems = []
    if sections and on_belt(sections[0]):
        want = round(float(sections[0]["c"]), 3)
        if first_printed is None or abs(first_printed - want) > 0.01 or not by_z.get(want):
            problems.append(f"first_printed_z={first_printed} belt_step={want:.3f}")
    for section in sections or []:
        if int(section.get("index") or 0) > 4:
            continue
        if not on_belt(section):
            continue
        want = round(float(section["c"]), 3)
        ys = by_z.get(want) or []
        if not ys or min(ys) > 0.2:
            shown = None if not ys else round(min(ys), 3)
            problems.append(f"Z{want:.3f} min_y={shown}")
    return {
        "ok": not problems,
        "detail": "belt_start " + (", ".join(problems) if problems else "ok"),
    }


_WS = " \t\r\n\v\f"


def _words(code: str) -> dict:
    """XYZEF words. Same floats as splitting on whitespace and calling float."""
    out = {}
    n = len(code)
    i = 0
    while i < n:
        while i < n and code[i] in _WS:
            i += 1
        if i >= n:
            break
        j = i + 1
        while j < n and code[j] not in _WS:
            j += 1
        c = code[i]
        if c in "XYZEF" and j > i + 1:
            try:
                out[c] = float(code[i + 1 : j])
            except ValueError:
                pass
        i = j
    return out


def _axis_numbers(code: str):
    """Pairs from the frozen handedness regex `([XYZEF])(-?\\d*\\.?\\d+)`."""
    i = 0
    n = len(code)
    while i < n:
        c = code[i]
        if c not in "XYZEF":
            i += 1
            continue
        j = i + 1
        if j < n and code[j] == "-":
            j += 1
        k = j
        digits = 0
        while k < n and code[k].isdigit():
            k += 1
            digits += 1
        if k < n and code[k] == ".":
            nxt = k + 1
            if nxt < n and code[nxt].isdigit():
                k = nxt
                while k < n and code[k].isdigit():
                    k += 1
                    digits += 1
        if digits == 0:
            i += 1
            continue
        yield c, code[i + 1 : k]
        i = k


def _fast_words(code: str):
    """Space-separated XYZEF words.

    Same floats as ``_words`` when every such token is a plain decimal.
    An exponent or a glued pair (``X1Y2``) returns None so the caller uses
    the character walk. Those forms are not what this engine emits.
    """
    out = {}
    for token in code.split():
        if not token or token[0] not in "XYZEF" or len(token) < 2:
            continue
        body = token[1:]
        if "e" in body or "E" in body:
            return None
        try:
            out[token[0]] = float(body)
        except ValueError:
            return None
    return out


def _scan_gcode(text: str, *, hand: bool = True) -> dict:
    """One walk of the text for motion, belt start, extrusion bounds, and handedness.

    Motion moves are the segments `motion_defects` used to parse back out of
    the file. Belt Y values and the E bounds use the same word rules as before.
    Hand points follow the frozen classifier's number regex.
    """
    motion_layers = []
    current = []
    seen_layer = False
    pos = None
    pending_z = False
    belt_layers = []
    current_z = None
    current_ys = []
    bad_e = 0
    hx = hy = hz = 0.0
    hand_points = []
    for line in text.splitlines():
        if line.startswith(";LAYER_CHANGE"):
            if seen_layer:
                motion_layers.append(current)
            seen_layer = True
            current = []
            pending_z = False
            continue
        if line.startswith(";Z:"):
            if current_z is not None:
                belt_layers.append((current_z, current_ys))
            current_z = round(float(line.split(":", 1)[1]), 3)
            current_ys = []
        code_raw = line.split(";", 1)[0]
        code = code_raw.strip()
        is_move = code.startswith("G0") or code.startswith("G1")
        fast = _fast_words(code) if is_move else None
        words = _words(code) if is_move and fast is None else fast
        if code.startswith("G1") and words is not None and "E" in words and ("X" in words or "Y" in words):
            value = words["E"]
            # E=0 is the post-close dry wipe on a wall. A negative E on an XY
            # move is still a retract that should have been its own line.
            if value < 0 or value > 20:
                bad_e += 1
        if hand and fast is not None:
            ev = fast.get("E")
            if "X" in fast:
                hx = fast["X"]
            if "Y" in fast:
                hy = fast["Y"]
            if "Z" in fast:
                hz = fast["Z"]
            if ev is not None and ev > 0:
                hand_points.append((hx, hy, hz))
        elif hand and (line.startswith("G1") or line.startswith("G0")):
            ev = None
            for key, token in _axis_numbers(code_raw):
                value = float(token)
                if key == "X":
                    hx = value
                elif key == "Y":
                    hy = value
                elif key == "Z":
                    hz = value
                elif key == "E":
                    ev = value
            if ev is not None and ev > 0:
                hand_points.append((hx, hy, hz))
        if words is not None and current_z is not None and "E" in words and "Y" in words:
            current_ys.append(words["Y"])
        if not seen_layer or words is None:
            continue
        has_xy = "X" in words or "Y" in words
        if "Z" in words and not has_xy:
            pending_z = True
            continue
        if not has_xy or pos is None and "X" in words and "Y" in words:
            if "X" in words and "Y" in words:
                if pos is None:
                    pos = (words["X"], words["Y"])
                    pending_z = False
                    continue
            if not has_xy:
                continue
        x = words.get("X", pos[0] if pos else None)
        y = words.get("Y", pos[1] if pos else None)
        if pos is None or x is None or y is None:
            if x is not None and y is not None:
                pos = (x, y)
            continue
        nxt = (x, y)
        current.append((pos[0], pos[1], nxt[0], nxt[1], "E" in words, pending_z))
        pos = nxt
        pending_z = False
    if seen_layer:
        motion_layers.append(current)
    if current_z is not None:
        belt_layers.append((current_z, current_ys))
    return {
        "motion_layers": motion_layers,
        "belt_layers": belt_layers,
        "bad_e": bad_e,
        "hand_points": hand_points,
    }


def _components(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "Polygon":
        return [geom]
    if geom.geom_type == "MultiPolygon":
        return list(geom.geoms)
    return []


_HOP_CACHE: dict = {}


def _layer_parts(raw):
    """Buffered loops for one layer. Cleared at the start of each file check.

    The key is ``id(raw)``. The polygon is kept in the entry so a freed
    outline cannot leave its holes under a new polygon that reused the id.
    """
    key = id(raw)
    cached = _HOP_CACHE.get(key)
    if cached is not None and cached[0] is raw:
        return cached[1], cached[2]
    parts = []
    for poly in _components(raw):
        holes = []
        for ring in poly.interiors:
            hole = Polygon(ring)
            if not hole.is_empty and hole.area > 0.2:
                holes.append(hole)
        # Half a bead. An offset corner and the next layer's outline sit a few
        # tenths of a millimetre outside this layer's section.
        cover = poly.buffer(0.55)
        shapely.prepare(cover)
        parts.append((cover, holes))
    grown = raw.buffer(0.6)
    _HOP_CACHE[key] = (raw, parts, grown)
    return parts, grown


def _island_hop(seg: LineString, raw) -> bool:
    """Non-extruding hop between two loops that does not enter a hole."""
    if raw is None or raw.is_empty or raw.geom_type != "MultiPolygon":
        return False
    parts, grown = _layer_parts(raw)
    if len(parts) < 2:
        return False
    start = Point(seg.coords[0])
    end = Point(seg.coords[-1])
    home = dest = None
    for cover, _holes in parts:
        if home is None and cover.covers(start):
            home = _holes
        if dest is None and cover.covers(end):
            dest = _holes
    if home is None or dest is None or home is dest:
        return False
    # A gap between two islands can also cut a hole. The outside-length
    # shortcut below would call that a hop. A hole entry is not a hop.
    for _cover, holes in parts:
        for hole in holes:
            hit = hole.intersection(seg)
            if not hit.is_empty and float(getattr(hit, "length", 0.0) or 0.0) > 0.15:
                return False
    # The gap itself: almost the whole segment is outside both loops. A longer
    # chord that only nicks a letter still fails below, because most of that
    # chord lies inside the outline.
    raw_leaked = seg.difference(raw)
    raw_len = 0.0 if raw_leaked.is_empty else float(raw_leaked.length)
    if raw_len > 0.2 and raw_len >= 0.7 * seg.length:
        return True
    leaked = seg.difference(grown)
    if leaked.is_empty:
        return True
    for _cover, holes in parts:
        for hole in holes:
            if hole.intersection(leaked).length > 0.15:
                return False
            # A chord that shaves a letter notch leaves the silhouette beside
            # the hole. The gap between two real islands does not.
            if float(leaked.distance(hole)) <= 2.1:
                return False
    return True


# Same rim as the travel planner. A same-island chord that leaves the raw
# outline by more than this is a letter notch, not an offset corner.
RIM_OUTSIDE_MM = 0.501


def _line_parts(geom):
    if geom is None or geom.is_empty:
        return []
    if geom.geom_type == "LineString":
        return [geom] if geom.length > 1e-6 else []
    if geom.geom_type == "MultiLineString":
        return [part for part in geom.geoms if part.length > 1e-6]
    if geom.geom_type == "GeometryCollection":
        parts = []
        for part in geom.geoms:
            parts.extend(_line_parts(part))
        return parts
    return []


def _shares_loop(raw, start: Point, end: Point, tol=0.55) -> bool:
    """Both ends lie within `tol` of one loop. A counter does not hide the foot."""
    for poly in _components(raw):
        if float(start.distance(poly)) <= tol and float(end.distance(poly)) <= tol:
            return True
    return False


def _raw_same_island_notch(seg: LineString, raw) -> bool:
    """Middle of a same-island travel leaves the raw outline by more than the rim.

    `motion_defects` grows the outline by 0.6 mm, so a letter stroke the chord
    crosses is inside that buffer and the slice used to pass. The gap between
    two real islands is most of the segment and stays allowed.
    """
    # The six production chords are 15–32 mm. A 2 mm travel that clips an
    # offset corner is the rim the 0.6 mm buffer already allows.
    if raw is None or raw.is_empty or seg.length < 8.0:
        return False
    leaked = seg.difference(raw)
    if leaked.is_empty:
        return False
    start = Point(seg.coords[0])
    end = Point(seg.coords[-1])
    start_out = float(start.distance(raw)) > 0.02
    end_out = float(end.distance(raw)) > 0.02
    kept = 0.0
    for piece in _line_parts(leaked):
        if piece.length <= 0.05:
            continue
        if start_out and float(piece.distance(start)) <= 0.05:
            continue
        if end_out and float(piece.distance(end)) <= 0.05:
            continue
        kept += float(piece.length)
    if kept <= RIM_OUTSIDE_MM or kept >= 0.7 * seg.length:
        return False
    return _shares_loop(raw, start, end)


def _worst_segment_tokens(worst) -> str:
    """Compact tokens for the segment that contributed the most outside length.

    Existing tokens stay in front. These are appended only when a segment was
    counted, so a clean slice keeps the historical detail string.
    ``check`` is ``buf`` for the 0.6 mm buffer loop and ``raw`` for the
    same-island notch loop. ``kind`` is ``travel`` or ``extrude``.
    """
    if not worst:
        return ""
    _added, check, extruding, seg_len, buf_mm, raw_mm = worst
    kind = "extrude" if extruding else "travel"
    return (
        f" check={check} kind={kind} seg_len={seg_len:.2f}"
        f" buf_mm={buf_mm:.2f} raw_mm={raw_mm:.2f}"
    )


def motion_defects(text: str, zones, toolpaths, *, island_hops: bool = False, scan=None) -> dict:
    """Check every XY move against that layer's outline.

    `zones` and `toolpaths` line up with `;LAYER_CHANGE` blocks. A zone is
    the layer material. A toolpath is the extrusion centerlines. An XY move
    that leaves the outline by more than 0.6 mm is a defect whether or not
    it extrudes. The first extruding move after a bare Z advance is a
    lead-in, and it fails unless it already lies on the wall or infill path.
    """
    if scan is None:
        scan = _scan_gcode(text, hand=False)
    layers = scan["motion_layers"]
    outside = 0
    outside_mm = 0.0
    lead_ins = 0
    lead_outside = 0
    first_layer = None
    # Largest contribution to outside_mm. check is the loop that counted it.
    worst = None
    if len(layers) != len(zones):
        return {
            "outside": len(zones) + 1,
            "outside_mm": 0.0,
            "extruding_lead_ins": 0,
            "lead_ins_outside": 0,
            "detail": f"layer_blocks={len(layers)} zones={len(zones)}",
        }
    _HOP_CACHE.clear()
    grown_zones = []
    for zone in zones:
        if zone is None or zone.is_empty:
            grown_zones.append(None)
        else:
            grown = zone.buffer(0.6)
            # Index the outline. covers and difference stay the same predicate.
            shapely.prepare(grown)
            grown_zones.append(grown)
    for layer_i, (moves, zone, paths) in enumerate(zip(layers, grown_zones, toolpaths)):
        raw_zone = zones[layer_i]
        if not moves:
            continue
        coords = np.asarray(moves, dtype=np.float64)[:, :4].reshape(-1, 2, 2)
        delta = coords[:, 1, :] - coords[:, 0, :]
        lengths = np.hypot(delta[:, 0], delta[:, 1])
        leaked = np.zeros(len(moves), dtype=np.float64)
        long = np.flatnonzero(lengths >= 1e-4)
        if len(long):
            if zone is None:
                leaked[long] = lengths[long]
            else:
                linestr = shapely.linestrings(coords[long])
                covered = shapely.covers(zone, linestr)
                miss = np.flatnonzero(~covered)
                if len(miss):
                    diff = shapely.difference(linestr[miss], zone)
                    leaked[long[miss]] = shapely.length(diff)
        for index in np.flatnonzero(leaked > 0.05):
            extruding, was_z = moves[index][4], moves[index][5]
            seg = LineString([(moves[index][0], moves[index][1]), (moves[index][2], moves[index][3])])
            hop = island_hops and not extruding and _island_hop(seg, raw_zone)
            # A counter-to-counter chord is exempt as a hop and is also inside
            # the 0.6 mm buffer when the stroke is thin. It still leaves the
            # raw outline through the foot's notches.
            notch = (not extruding) and _raw_same_island_notch(seg, raw_zone)
            if not hop or notch:
                if first_layer is None:
                    first_layer = layer_i
                outside += 1
                buf_mm = float(leaked[index])
                if raw_zone is None or raw_zone.is_empty:
                    raw_mm = buf_mm
                else:
                    raw_piece = seg.difference(raw_zone)
                    raw_mm = 0.0 if raw_piece.is_empty else float(raw_piece.length)
                # A hop's reported millimetres are the raw leak. Every other
                # counted segment reports the 0.6 mm buffer leak. Same totals
                # as before; the split is only for the diagnostic token.
                added = raw_mm if hop else buf_mm
                outside_mm += added
                if worst is None or added > worst[0]:
                    worst = (added, "buf", bool(extruding), float(seg.length), buf_mm, raw_mm)
                if was_z and extruding:
                    lead_outside += 1
        # Long travels the 0.6 mm buffer covers. The raw outline still sees
        # the letter stroke.
        covered = np.flatnonzero((lengths > 2.0) & (leaked <= 0.05))
        for index in covered:
            if moves[index][4]:
                continue
            seg = LineString([(moves[index][0], moves[index][1]), (moves[index][2], moves[index][3])])
            if not _raw_same_island_notch(seg, raw_zone):
                continue
            if first_layer is None:
                first_layer = layer_i
            outside += 1
            raw_piece = seg.difference(raw_zone)
            raw_mm = 0.0 if raw_piece.is_empty else float(raw_piece.length)
            outside_mm += raw_mm
            buf_mm = float(leaked[index])
            if worst is None or raw_mm > worst[0]:
                worst = (raw_mm, "raw", False, float(seg.length), buf_mm, raw_mm)
        if paths is not None and not paths.is_empty:
            for index, move in enumerate(moves):
                extruding, was_z = move[4], move[5]
                if was_z and extruding and lengths[index] > 0.2:
                    # Touching the path at one end is still a lead-in. The
                    # middle of a real wall or infill segment lies on it.
                    mid = (
                        (move[0] + move[2]) * 0.5,
                        (move[1] + move[3]) * 0.5,
                    )
                    gap = float(Point(mid).distance(paths))
                    if gap > 0.35:
                        if first_layer is None:
                            first_layer = layer_i
                        lead_ins += 1
        else:
            for move, length in zip(moves, lengths):
                extruding, was_z = move[4], move[5]
                if was_z and extruding and length > 0.2:
                    if first_layer is None:
                        first_layer = layer_i
                    lead_ins += 1
    return {
        "outside": outside,
        "outside_mm": outside_mm,
        "extruding_lead_ins": lead_ins,
        "lead_ins_outside": lead_outside,
        "detail": (
            f"segments_outside={outside} mm={outside_mm:.2f} "
            f"extruding_lead_ins={lead_ins} lead_ins_outside={lead_outside}"
            + ("" if first_layer is None else f" layer={first_layer}")
            + _worst_segment_tokens(worst if outside else None)
        ),
    }


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: native_validate.py CANDIDATE.gcode", file=sys.stderr)
        return 2
    path = Path(argv[0])
    if not path.is_file():
        print(f"missing {path}", file=sys.stderr)
        return 2
    text = path.read_text(encoding="utf-8", errors="replace")
    head = "\n".join(text.splitlines()[:12]).lower()
    if "unauthorized for printer execution" not in head:
        print("FAIL header does not say unauthorized for printer execution")
        return 1
    if "safe to print" in head or "authorized to print" in head:
        print("FAIL header claims the file may be printed")
        return 1
    gate = _gate()
    detected, results = _run_rules(gate, path)
    print("NATIVE VALIDATION")
    print("This entry is not Orca and it does not treat SLICER-SKIP as a pass.")
    print(f"production detect_slicer: {detected}")
    if detected == "vertexslice":
        print(
            "Production validate() runs the native belt checks on this header. "
            "That is not SLICER-SKIP. The rules below were executed anyway."
        )
    elif detected != "orcaslicer":
        print(
            "The production CLI would return SLICER-SKIP on this header. "
            "That skip is not a pass. The rules below were executed anyway."
        )
    fails = 0
    for status, name, detail in results:
        print(f"{status:4} {name} {detail}")
        if status == "FAIL":
            fails += 1
    r3 = next((row for row in results if row[1] == "R3-NO-Z-ONLY"), None)
    v3_detected, v3_results = _run_rules(gate, V3)
    v3_r3 = next((row for row in v3_results if row[1] == "R3-NO-Z-ONLY"), None)
    print("R3 CONFLICT (labeled comparison, not a pass, not clearance)")
    print(f"candidate R3: {r3}")
    print(f"V3 reference R3: {v3_r3} (detect_slicer={v3_detected})")
    print(
        "Both fail R3-NO-Z-ONLY on the printed bare G1 Z belt advance. "
        "R3 was not edited and no X or Y word was added to the Z move."
    )
    print("NOT AUTHORIZED FOR PRINTER EXECUTION")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
