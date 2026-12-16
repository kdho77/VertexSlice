"""PR #127 check inside the image. Synthetic sample insole only, no patient data.

Slices validation/test_models/orthocad_sample_top_insole.stl with the same native
ApexCore calls the server makes, then exports Apex V2 and Apex V1.
usage: v1_z770_check.py <sample.stl> <outdir> [<live outdir to compare>]
"""
import hashlib, re, sys
from decimal import Decimal
from pathlib import Path
sys.path.insert(0, "/app"); sys.path.insert(0, "/app/validation")
from server.chains import apex_core as ac
from server.printers import export_gcode, APEX_V1_BELT_REVOLUTION_MM

stl, out = Path(sys.argv[1]), Path(sys.argv[2])
live = Path(sys.argv[3]) if len(sys.argv) > 3 else None
out.mkdir(parents=True, exist_ok=True)
prepped, meta = ac.prepare_belt_stl(stl)
raw, _report = ac._slice_native(prepped, meta, None)
v2 = export_gcode(raw, "apex_v2", nozzle_c=225, material_bed_c=0)
v1 = export_gcode(raw, "apex_v1", nozzle_c=225, material_bed_c=0)
(out / "raw.gcode").write_text(raw); (out / "v2.gcode").write_text(v2); (out / "v1.gcode").write_text(v1)
sha = lambda t: hashlib.sha256(t.encode()).hexdigest()
print("raw", sha(raw)[:16], "v2", sha(v2)[:16], "v1", sha(v1)[:16], "lines", len(v1.splitlines()))
print("APEX_V1_BELT_REVOLUTION_MM", APEX_V1_BELT_REVOLUTION_MM)
if live is None:
    sys.exit(0)

lraw = (live / "raw.gcode").read_text(); lv2 = (live / "v2.gcode").read_text(); lv1 = (live / "v1.gcode").read_text()
assert raw == lraw, "native slice differs from the live image"
assert v2 == lv2, "Apex V2 export is not byte-identical to the live image"
assert "Z770.18" not in v2, "V2 contains Z770.18"
print("V2 byte-identical to live:", sha(v2))

lines = v1.splitlines(); old = lv1.splitlines()
assert len(old) == len(lines), (len(old), len(lines))
diff = [(i, a, b) for i, (a, b) in enumerate(zip(old, lines)) if a != b]
assert len(diff) == 1 and diff[0][1] == "G1 Z740 F600" and diff[0][2] == "G1 Z770.18 F600", diff
print("V1 differs from live on exactly one line:", diff[0][0] + 1, diff[0][1], "->", diff[0][2])
code = [l.split(";")[0].strip() for l in lines if l.split(";")[0].strip()]
tail = code[code.index("M117 Print Complete") - 9:code.index("M117 Print Complete") + 1]
assert tail == ["G28 Y", "G28 X", "G1 Z770.18 F600", "M400", "G92 Z0", "G92 E0", "M82", "M104 S0", "M140 S0", "M117 Print Complete"], tail
print("V1 end:", " | ".join(tail))
# start block identical, first layer Y0.090 F600, no backward Z
s = lines.index(";LAYER_CHANGE")
assert lines[:s] == old[:s], "V1 start block differs from live"
print("V1 start block identical to live through first ;LAYER_CHANGE")
def ztrack(ls):
    """Absolute belt Z per motion line, honouring G90/G91 and G92 Z."""
    absolute = True; pos = Decimal(0); out = []
    for i, l in enumerate(ls):
        c = l.split(";")[0].strip()
        if c.startswith("G90"): absolute = True; continue
        if c.startswith("G91"): absolute = False; continue
        m = re.match(r"G92 .*Z([+-]?[0-9.]+)", c)
        if m: pos = Decimal(m.group(1)); continue
        m = re.match(r"G[01](?: |$)", c)
        z = re.search(r"Z([+-]?[0-9.]+)", c) if m else None
        if z:
            v = Decimal(z.group(1))
            pos = v if absolute else pos + v
            out.append((i + 1, pos, c))
    return out
def decreases(ls):
    t = ztrack(ls); return [(a, b) for a, b in zip(t, t[1:]) if b[1] < a[1]]
dn = decreases(lines); dl = decreases(old)
assert len(dn) == len(dl), (len(dn), len(dl))
print("V1 backward belt-Z moves (absolute position, G90/G91/G92 aware): new", len(dn), "live", len(dl), [(a[0], str(a[1]), b[0], str(b[1]), b[2]) for a, b in dn])
print("V1 Z770.18 CHECK PASS")
