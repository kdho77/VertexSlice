"""Compare layer transitions to approved_ramp_v3 and audit pre-wall travels."""

from __future__ import annotations

import math
import re
from pathlib import Path

from constants import SPEED_ADVANCE, feed

_HANDOFF = Path(__file__).resolve().parents[1]
V3_GCODE = _HANDOFF / "references/approved_ramp_v3.gcode"


def _parse_axes(cmd: str) -> dict[str, float]:
    return {
        m.group(1): float(m.group(2))
        for m in re.finditer(r"([XYZEF])(-?(?:\d+\.?\d*|\.\d+))", cmd.split(";")[0])
    }


def _cmd_key(cmd: str) -> tuple:
    axes = _parse_axes(cmd)
    parts = [cmd.split()[0] if cmd.split() else ""]
    for letter in "XYZEF":
        if letter in axes:
            parts.append(f"{letter}{axes[letter]:.3f}")
    return tuple(parts)


def _normalize_cmds(lines: list[str]) -> list[dict]:
    """Return executable moves from each LAYER_CHANGE block until ;TYPE or next layer."""
    out = []
    i = 0
    while i < len(lines):
        if not lines[i].startswith(";LAYER_CHANGE"):
            i += 1
            continue
        layer_cmds = []
        i += 1
        while i < len(lines):
            raw = lines[i]
            if raw.startswith(";LAYER_CHANGE") or raw.startswith("; filament end gcode"):
                break
            if raw.startswith(";TYPE:"):
                break  # advance stops before the first feature (gap or wall)
            if raw.startswith("G0") or raw.startswith("G1"):
                cmd = raw.split(";")[0].strip()
                if cmd:
                    layer_cmds.append(
                        {
                            "line": i + 1,
                            "raw": cmd,
                            "axes": _parse_axes(cmd),
                        }
                    )
            i += 1
        out.append(layer_cmds)
    return out


def extract_v3_layer_commands() -> list[list[dict]]:
    text = V3_GCODE.read_text(encoding="utf-8")
    return _normalize_cmds(text.splitlines())


def extract_candidate_layer_commands(text: str) -> list[list[dict]]:
    return _normalize_cmds(text.splitlines())


def _is_v3_advance_move(axes: dict) -> bool:
    """Printed V3 advance: approach (layer 1), retract, bare Z, unretract only."""
    e = axes.get("E")
    if e is not None and e < -0.01:
        return True
    if e is not None and e > 0.01 and "X" not in axes and "Y" not in axes and "Z" not in axes:
        return True
    if "Z" in axes and "X" not in axes and "Y" not in axes and (e is None or abs(e) <= 0.01):
        return True
    if "X" in axes and "Y" in axes and "Z" not in axes and (e is None or abs(e) <= 0.01):
        return True
    return False


def _advance_signature(cmds: list[dict]) -> list[tuple]:
    """Moves that constitute the belt advance before the first feature type."""
    sig = []
    for row in cmds:
        if _is_v3_advance_move(row["axes"]):
            sig.append(_cmd_key(row["raw"]))
    return sig


def _advance_only(cmds: list[dict]) -> list[dict]:
    return [row for row in cmds if _is_v3_advance_move(row["axes"])]


def compare_transitions(candidate_text: str) -> dict:
    v3_blocks = extract_v3_layer_commands()
    cand_blocks = extract_candidate_layer_commands(candidate_text)
    rows = []
    exact = 0
    beaded = 0
    for idx, (v3_cmds, cand_cmds) in enumerate(zip(v3_blocks, cand_blocks), start=1):
        v3_sig = _advance_signature(v3_cmds)
        cand_sig = _advance_signature(cand_cmds)
        prior_bead = idx > 1
        if prior_bead:
            beaded += 1
        match = v3_sig == cand_sig
        if prior_bead and match:
            exact += 1
        rows.append(
            {
                "layer": idx,
                "prior_bead": prior_bead,
                "v3": _advance_only(v3_cmds),
                "candidate": _advance_only(cand_cmds),
                "v3_sig": v3_sig,
                "cand_sig": cand_sig,
                "exact_match": match if prior_bead else None,
            }
        )
    diffs = [r for r in rows if r["prior_bead"] and not r["exact_match"]]
    return {
        "layers": len(rows),
        "beaded_advances": beaded,
        "exact_v3_matches": exact,
        "differences": diffs,
        "rows": rows,
    }


def _segment_hits_top(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    xmin: float,
    xmax: float,
    top_y: float,
) -> bool:
    """Proper intersection with the open top edge, not an endpoint on the corner."""
    if top_y <= 0.090 + 0.05:
        return False
    dx, dy = x1 - x0, y1 - y0
    tol = 1e-9
    if abs(dy) < tol:
        if abs(y0 - top_y) > 0.02:
            return False
        lo, hi = sorted((x0, x1))
        left = max(lo, xmin)
        right = min(hi, xmax)
        return right - left > 0.02
    ts = []
    if abs(dy) > tol:
        t = (top_y - y0) / dy
        if 1e-4 < t < 1 - 1e-4:
            x_at = x0 + t * dx
            if xmin - 1e-4 <= x_at <= xmax + 1e-4:
                ts.append(t)
    return bool(ts)


def top_surface_travel_hits(candidate_text: str, plans) -> dict:
    """Pre-first-outer-wall travels versus each layer's intended outer top edge."""
    lines = candidate_text.splitlines()
    by_layer = {p.index: p for p in plans}
    hits = []
    i = 0
    layer = 0
    while i < len(lines):
        if not lines[i].startswith(";LAYER_CHANGE"):
            i += 1
            continue
        layer += 1
        plan = by_layer.get(layer)
        if plan is None:
            break
        top_y = plan.outer_top_y if plan.outer_top_y is not None else plan.seam_y
        xmin = plan.outer_xmin if plan.outer_xmin is not None else plan.seam_x - 18
        xmax = plan.outer_xmax if plan.outer_xmax is not None else plan.seam_x + 18
        x, y = None, None
        i += 1
        while i < len(lines):
            raw = lines[i]
            if raw.startswith(";LAYER_CHANGE") or raw.startswith("; filament end gcode"):
                break
            if raw.startswith(";TYPE:"):
                break
            if raw.startswith("G0") or raw.startswith("G1"):
                cmd = raw.split(";")[0].strip()
                axes = _parse_axes(cmd)
                nx = axes.get("X", x)
                ny = axes.get("Y", y)
                e = axes.get("E", 0.0)
                is_extrude = e is not None and e > 0.01
                if x is not None and not is_extrude and (nx is not None or ny is not None):
                    x1 = nx if nx is not None else x
                    y1 = ny if ny is not None else y
                    if _segment_hits_top(x, y, x1, y1, xmin, xmax, top_y):
                        hits.append(
                            {
                                "layer": layer,
                                "line": i + 1,
                                "cmd": cmd,
                                "top_y": top_y,
                            }
                        )
                    # Moves that climb toward the top before any wall, at the seam.
                    if (
                        top_y > plan.seam_y + 0.05
                        and y1 is not None
                        and y1 > plan.seam_y + 0.15
                        and abs(x1 - plan.seam_x) < 0.05
                    ):
                        hits.append(
                            {
                                "layer": layer,
                                "line": i + 1,
                                "cmd": cmd,
                                "top_y": top_y,
                                "reason": "pre-wall Y above belt face at seam",
                            }
                        )
                if nx is not None:
                    x = nx
                if ny is not None:
                    y = ny
            i += 1
    unique = {(h["layer"], h["line"], h["cmd"]) for h in hits}
    rows = sorted({k: next(h for h in hits if h["layer"] == k[0] and h["line"] == k[1]) for k in unique}.values(), key=lambda r: (r["layer"], r["line"]))
    return {"count": len(rows), "hits": rows}


def side_travel_hits(candidate_text: str, plans) -> dict:
    """Pre-wall travel crossing a side edge of the outer rectangle."""
    lines = candidate_text.splitlines()
    by_layer = {p.index: p for p in plans}
    hits = []
    layer = 0
    i = 0
    while i < len(lines):
        if not lines[i].startswith(";LAYER_CHANGE"):
            i += 1
            continue
        layer += 1
        plan = by_layer.get(layer)
        if plan is None:
            break
        xmin = plan.outer_xmin if plan.outer_xmin is not None else plan.seam_x - 18
        xmax = plan.outer_xmax if plan.outer_xmax is not None else plan.seam_x + 18
        ymin = plan.seam_y
        ymax = plan.outer_top_y if plan.outer_top_y is not None else plan.seam_y
        x, y = None, None
        i += 1
        while i < len(lines):
            raw = lines[i]
            if raw.startswith(";LAYER_CHANGE") or raw.startswith("; filament end gcode"):
                break
            if raw.startswith(";TYPE:"):
                break
            if raw.startswith("G0") or raw.startswith("G1"):
                cmd = raw.split(";")[0].strip()
                axes = _parse_axes(cmd)
                nx = axes.get("X", x)
                ny = axes.get("Y", y)
                e = axes.get("E", 0.0)
                is_extrude = e is not None and e > 0.01
                if x is not None and not is_extrude:
                    x1 = nx if nx is not None else x
                    y1 = ny if ny is not None else y
                    for x_edge, name in ((xmin, "left"), (xmax, "right")):
                        if abs(x1 - x) < 1e-9 and abs(x1 - x_edge) < 1e-9:
                            continue
                        dx = x1 - x
                        if abs(dx) < 1e-9:
                            continue
                        t = (x_edge - x) / dx
                        if 1e-4 < t < 1 - 1e-4:
                            y_at = y + t * (y1 - y)
                            if ymin - 0.02 <= y_at <= ymax + 0.02:
                                hits.append({"layer": layer, "line": i + 1, "cmd": cmd, "side": name})
                if nx is not None:
                    x = nx
                if ny is not None:
                    y = ny
            i += 1
    return {"count": len(hits), "hits": hits}


def write_layer_transitions_md(path: Path, candidate_text: str, comparison: dict, top_audit: dict, side_audit: dict) -> None:
    lines = [
        "# Layer transitions versus V3",
        "",
        "V3 reference: `experiments/native_slicer_handoff/references/approved_ramp_v3.gcode` "
        "(SHA-256 `3425054763c89875b60770da70ac0e2c704153c1aa58c7520adf7e8aee562afa`).",
        "Each beaded advance should match V3: retract, bare `G1 Z{z} F600` at the belt-center seam, unretract.",
        "No Y lift. No Y return. No token X or Y on the Z move.",
        "",
        f"Beaded advances: {comparison['beaded_advances']}.",
        f"Exact command-sequence matches with V3: {comparison['exact_v3_matches']}.",
        f"Differences (additional mechanical risk versus V3): {len(comparison['differences'])}.",
        "",
        f"Top-surface pre-wall travel hits: {top_audit['count']} (target 0).",
        f"Side-edge pre-wall travel hits: {side_audit['count']} (target 0, V3 is 0).",
        "",
        "Top-hit method: intended outer-wall rectangle per layer (from the slicer plan), "
        "ignoring draw order. Count travels after `;LAYER_CHANGE` and before the first `;TYPE:` "
        "that either intersect the open top edge with a proper crossing parameter or raise Y above the belt "
        "face at the seam on layers with a distinct top.",
        "",
        "## Per beaded advance",
        "",
        "| layer | V3 command(s) | candidate command(s) | match |",
        "|---:|---|---|---|",
    ]

    def fmt_block(cmds):
        if not cmds:
            return "—"
        parts = []
        for c in cmds:
            axes = c["axes"]
            bits = [c["raw"].split()[0]]
            for letter in "XYZEF":
                if letter in axes:
                    bits.append(f"{letter}{axes[letter]:.3f}")
            parts.append(f"L{c['line']}: " + " ".join(bits))
        return "<br>".join(parts)

    for row in comparison["rows"]:
        if not row["prior_bead"]:
            continue
        flag = "yes" if row["exact_match"] else "**no**"
        lines.append(
            f"| {row['layer']} | {fmt_block(row['v3'])} | {fmt_block(row['candidate'])} | {flag} |"
        )

    if comparison["differences"]:
        lines.extend(["", "## Differences", ""])
        for row in comparison["differences"]:
            lines.append(f"- Layer {row['layer']}: V3 `{row['v3_sig']}` vs candidate `{row['cand_sig']}`")

    if top_audit["hits"]:
        lines.extend(["", "## Top-surface hits", ""])
        for h in top_audit["hits"]:
            reason = h.get("reason", "top-edge crossing")
            lines.append(f"- Layer {h['layer']} line {h['line']}: `{h['cmd']}` ({reason})")

    lines.append("")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")