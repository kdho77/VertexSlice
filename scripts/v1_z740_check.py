"""Apex V1 Z740 check inside the image. Synthetic sample insole only, no patient data.

Slices validation/test_models/orthocad_sample_top_insole.stl with the same native
ApexCore calls the server makes, then exports Apex V2 and Apex V1.
usage: v1_z740_check.py <sample.stl> <outdir> [<live outdir to compare>]
"""
import hashlib, re, sys
from decimal import Decimal
from pathlib import Path
sys.path.insert(0, "/app"); sys.path.insert(0, "/app/validation")
from server.chains import apex_core as ac
from server.printers import export_gcode, commanded_belt_mm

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
if live is None:
    sys.exit(0)

lraw = (live / "raw.gcode").read_text(); lv2 = (live / "v2.gcode").read_text(); lv1 = (live / "v1.gcode").read_text()
assert raw == lraw, "native slice differs from the live image"
assert v2 == lv2, "Apex V2 export is not byte-identical to the live image"
print("V2 byte-identical to live:", sha(v2))

lines = v1.splitlines(); old = lv1.splitlines()
assert old.count("G92 Z0") - lines.count("G92 Z0") == 1, "expected exactly one G92 Z0 removed"
i = old.index("G0 Z0.18")
assert old[i + 1:i + 4] == ["G90", "", "G92 Z0"], old[i + 1:i + 4]
old = old[:i + 3] + old[i + 4:]
assert len(old) == len(lines), (len(old), len(lines))
zre = re.compile(r"Z([+-]?[0-9.]+)")
changed = 0
for a, b in zip(old, lines):
    if a == b:
        continue
    assert zre.sub("Z#", a) == zre.sub("Z#", b), (a, b)
    assert Decimal(zre.search(b).group(1)) - Decimal(zre.search(a).group(1)) == Decimal("30.18"), (a, b)
    changed += 1
print("V1 lines changed only by Z +30.18:", changed, "plus one post-priming G92 Z0 removed")
assert commanded_belt_mm(lines) == Decimal("740"), commanded_belt_mm(lines)
code = [l.split(";")[0].strip() for l in lines if l.split(";")[0].strip()]
tail = code[code.index("M117 Print Complete") - 9:code.index("M117 Print Complete") + 1]
assert tail == ["G28 Y", "G28 X", "G1 Z740 F600", "M400", "G92 Z0", "G92 E0", "M82", "M104 S0", "M140 S0", "M117 Print Complete"], tail
print("V1 belt advance 740.000 mm; end:", " | ".join(tail))
print("V1 Z740 CHECK PASS")
