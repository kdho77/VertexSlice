"""Slice the synthetic OrthoCAD sample through the server path for one printer.

Usage: python pr114_printer_slice.py STL PRINTER_ID OUT_GCODE

The STL is validation/test_models/orthocad_sample_top_insole.stl. This script
does not read patient data. It is bind-mounted at smoke time and is not copied
into the image.
"""
import asyncio
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/validation")

from starlette.datastructures import UploadFile
from server import app as A

PROFILE = "apex-v2-insole-95a"
MATERIAL = "apex_core"


async def main() -> None:
    stl = Path(sys.argv[1])
    printer = sys.argv[2]
    out = Path(sys.argv[3])
    if printer not in ("apex_v1", "apex_v2"):
        raise SystemExit(f"unsupported printer {printer}")
    started = time.perf_counter()
    upload = UploadFile(file=io.BytesIO(stl.read_bytes()), filename=stl.name)
    prepared = await A._validated_slice(
        PROFILE,
        upload,
        None,
        None,
        "toe_first",
        True,
        MATERIAL,
        printer,
    )
    text, headers = A.run_prepared_slice(prepared)
    out.write_text(text)
    elapsed = time.perf_counter() - started
    print(
        f"sliced printer={printer} bytes={len(text.encode())} lines={text.count(chr(10))+1} "
        f"x_printer={headers.get('X-Printer')} elapsed_s={elapsed:.1f}",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
