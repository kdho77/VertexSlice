#!/usr/bin/env python3
"""Reassemble and verify the checked-in Phase 0 artifact bundle."""
from pathlib import Path
import argparse
import hashlib
import io
import zipfile

BASE = Path(__file__).resolve().parent
EXPECTED = "b8197b1952c57e4f31e0096bc7eb652e0c3b04faa7993c4d693d812dd4f54dc1"
FILES = {
    "VertexSlice_ApexCore_Gyroid_Ramp_v3_CuraSpeeds.gcode": "7e2c14fab60ffc1e4c8213fa89a2fee3f204ea7ba14da446c7137cf452b4bbf9",
    "ApexCore_Single_Insole.stl": "8eabb8d5e04835d4ee9ee291d4d4c88ada71ab92ea1e8be7fe9c6dd875318649",
    "ApexCore_Single_Insole_Gyroid_Test.gcode": "59885df7853a3995e254f243434e7d2b012e1a86b6773693e53b0651e23bd508",
    "cura_reference_1mm.gcode": "3e544589242dc280d17a3b1ec71a09b23a926a7f3f24d0f4beb521c1effdc59a",
    "VertexSlice_ApexCore_Gyroid_1p5_to_10mm_Ramp_v2.gcode": "95994d1a6dcfba9ea480e8d2d813bf9535f1f27a55c37e0782ad938d057aab15",
}
def sha(data):
    return hashlib.sha256(data).hexdigest()
def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", required=True, type=Path, help="Private or disposable working directory outside the checkout")
    args = p.parse_args()
    parts = [BASE / "reference_bundle" / f"part-{i:02d}.bin" for i in range(23)]
    data = b"".join(path.read_bytes() for path in parts)
    if sha(data) != EXPECTED:
        raise SystemExit("Archive SHA-256 mismatch")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        if z.testzip() is not None or set(z.namelist()) != set(FILES) | {"SHA256SUMS", "README.md"}:
            raise SystemExit("Archive contents or CRC mismatch")
        verified = {name: z.read(name) for name in FILES}
        for name, expected in FILES.items():
            if sha(verified[name]) != expected:
                raise SystemExit(f"SHA-256 mismatch: {name}")
        args.output.mkdir(parents=True, exist_ok=True)
        for name, contents in verified.items():
            (args.output / name).write_bytes(contents)
        for name in ("README.md", "SHA256SUMS"):
            (args.output / name).write_bytes(z.read(name))
    print(f"Verified archive and all five reference artifacts: {args.output.resolve()}")
if __name__ == "__main__":
    main()
