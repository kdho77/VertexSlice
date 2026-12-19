"""In-image smoke for the PR #92 thin layer. Synthetic pair only (no scans).

Runs each material through the same server path the HTTP handler uses
(_validated_slice + run_prepared_slice), with no auth layer. Writes G-code
and a JSON report to the output dir.
Usage: python pr92_material_smoke.py /tmp/test_native_core_variants.py OUT_DIR
"""
import asyncio, hashlib, importlib.util, io, json, re, sys, tempfile
from pathlib import Path

import os
ROOT = os.environ.get("APP_ROOT", "/app")
sys.path.insert(0, ROOT); sys.path.insert(0, ROOT + "/validation")
spec = importlib.util.spec_from_file_location("variants", sys.argv[1])
V = importlib.util.module_from_spec(spec); spec.loader.exec_module(V)
out = Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)

from starlette.datastructures import UploadFile
from server import app as A

MATERIALS = ["apex_core", "apex_comfort", "apex_forge", "apex_bounce", "apex_light", "apex_vylon"]
PROFILE = "apex-v2-insole-95a"


def checks(text):
    lines = text.splitlines()
    first_g1, first_ext, first_y, first_f = V._first_print(text)
    toe, low, high = V._toe_first(text)
    temps = sorted({l.strip() for l in lines if re.match(r"^(M104|M109|M140|M190) S\d+", l.strip())})
    feeds = sorted({int(float(w[1:])) for l in lines for w in l.split(";", 1)[0].split() if l.startswith("G") and w.startswith("F")})
    return {
        "first_extrusion": first_ext, "first_extrusion_y": first_y, "first_extrusion_f": first_f,
        "toe_first": toe, "low_end_max_y": low, "high_end_max_y": high,
        "temps": temps, "feeds_top": feeds[-5:], "feeds_low": feeds[:5],
        "wall_loops": V._wall_loops(text),
        "leader_comment_lines": sum(1 for l in lines if re.search(r"leader", l, re.I)),
        "lines": len(lines),
        "sha256": hashlib.sha256(text.encode()).hexdigest(),
    }


async def one(material, stl):
    up = UploadFile(file=io.BytesIO(stl.read_bytes()), filename=stl.name)
    # Omitted printer is apex_v2, the same default POST /v1/slice uses.
    prepared = await A._validated_slice(
        PROFILE, up, None, None, "toe_first", False, material, None
    )
    text, headers = A.run_prepared_slice(prepared)
    return text, prepared.overrides


def main():
    report = {}
    with tempfile.TemporaryDirectory() as td:
        left, right = V._pair(Path(td))
        for foot, stl in (("left", left), ("right", right)):
            for m in MATERIALS:
                try:
                    text, ov = asyncio.run(one(m, stl))
                except Exception as exc:  # report, keep going
                    report[f"{foot}/{m}"] = {"error": repr(exc)[:500]}
                    print(foot, m, "ERROR", repr(exc)[:300], flush=True)
                    continue
                (out / f"{foot}_{m}.gcode").write_text(text)
                r = checks(text); r["overrides"] = {k: str(v) for k, v in ov.items()}
                report[f"{foot}/{m}"] = r
                print(foot, m, json.dumps({k: r[k] for k in ("first_extrusion", "toe_first", "temps", "wall_loops", "leader_comment_lines", "sha256")}), flush=True)
    (out / "report.json").write_text(json.dumps(report, indent=1))
    return report


def _extrusion_moves(text):
    """Positive-E G1 lines that also move X or Y."""
    lines = []
    for raw in text.splitlines():
        body = raw.split(";", 1)[0].strip()
        if not body.startswith("G1"):
            continue
        xy = False
        e_word = None
        for word in body.split():
            if word[:1] in "XY":
                xy = True
            elif word[:1] == "E":
                e_word = word
        if not xy or e_word is None:
            continue
        try:
            if float(e_word[1:]) > 0:
                lines.append(body)
        except ValueError:
            continue
    return "\n".join(lines) + "\n"


def compare(new, live_dir):
    """Hard gates for the new image. Prints every result, then fails on any miss."""
    live = json.loads((live_dir / "report.json").read_text())
    bad = []
    def gate(ok, msg):
        print(("PASS " if ok else "FAIL ") + msg, flush=True)
        if not ok:
            bad.append(msg)
    for foot in ("left", "right"):
        for m in MATERIALS:
            r = new.get(f"{foot}/{m}", {})
            gate("error" not in r, f"{foot} {m} sliced ({r.get('error', 'ok')})")
            if "error" in r:
                continue
            print(f"INFO {foot} {m} first={r['first_extrusion']!r} temps={r['temps']} walls={r['wall_loops']} toe={r['toe_first']} lowY={r['low_end_max_y']} highY={r['high_end_max_y']} feeds_top={r['feeds_top']} leader_lines={r['leader_comment_lines']} sha={r['sha256'][:12]}", flush=True)
            gate(r["toe_first"] is True, f"{foot} {m} toe-first from toolpath")
            if m == "apex_vylon":
                gate(r["first_extrusion_y"] == 0.09, f"{foot} {m} first extrusion Y0.090")
                gate(str(r["first_extrusion_f"]) in ("600", "600.0"), f"{foot} {m} first extrusion F600")
                gate("M109 S255" in r["temps"], f"{foot} {m} nozzle 255 ({r['temps']})")
                gate(not any(t.startswith("M140 S") and not t.endswith("S0") for t in r["temps"]), f"{foot} {m} bed off on V2")
            elif m != "apex_light":
                gate(r["first_extrusion_y"] == 0.09, f"{foot} {m} first extrusion Y0.090")
                gate(str(r["first_extrusion_f"]) in ("600", "600.0"), f"{foot} {m} first extrusion F600")
                # Soft on the ApexCore family is one outer wall (live image, #118).
                gate(r["wall_loops"] == 1, f"{foot} {m} one Soft wall")
            else:
                gate(r["wall_loops"] == 2, f"{foot} {m} two walls")
        core = new.get(f"{foot}/apex_core", {}); comfort = new.get(f"{foot}/apex_comfort", {})
        gate(core.get("sha256") and core.get("sha256") == comfort.get("sha256"), f"{foot} comfort byte-identical to core")
        # Travel routes and retract lines differ from the live image. Extrusion
        # moves (positive E and an X or Y) stay the same bytes.
        for m in ("apex_core", "apex_light"):
            new_path = out / f"{foot}_{m}.gcode"
            live_path = live_dir / f"{foot}_{m}.gcode"
            present = new_path.is_file() and live_path.is_file()
            gate(present, f"{foot} {m} gcode present for extrusion compare")
            if not present:
                continue
            same = _extrusion_moves(new_path.read_text()) == _extrusion_moves(live_path.read_text())
            gate(same, f"{foot} {m} extrusion moves identical to live image")
        forge = new.get(f"{foot}/apex_forge", {}).get("temps", [])
        gate("M109 S245" in forge and not any(t.endswith(" S225") for t in forge), f"{foot} forge M109 S245 only ({forge})")
        bounce = new.get(f"{foot}/apex_bounce", {}).get("temps", [])
        gate("M109 S220" in bounce and "M190 S70" in bounce and "M140 S70" in bounce, f"{foot} bounce S220 + bed S70 ({bounce})")
        cf = new.get(f"{foot}/apex_core", {}).get("feeds_top", []); bf = new.get(f"{foot}/apex_bounce", {}).get("feeds_top", [])
        gate(bool(cf) and bool(bf) and max(bf) == round(max(cf) * 0.8), f"{foot} bounce top feed x0.8 ({max(cf) if cf else None} -> {max(bf) if bf else None})")
    if bad:
        raise SystemExit(f"{len(bad)} gate(s) failed")
    print("ALL GATES PASS", flush=True)


rep = main()
if len(sys.argv) > 3:
    compare(rep, Path(sys.argv[3]))
