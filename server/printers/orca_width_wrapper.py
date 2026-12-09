#!/usr/bin/env python3
"""Hand the production chain's settings to orca-slicer for PodoPrinter.

The production chain writes the flattened machine and process JSON and the
belt 3MF, then invokes whatever ``ORCA_SLICER_BIN`` points at. For a
PodoPrinter slice that path is this wrapper. It sets the nozzle and every
line width to 1.2 mm and the layer height to 0.552 mm, and sets the 3MF belt
step to that height times sqrt(2). Speeds, infill, walls, temperatures, fan,
retraction, and filament flow stay as the chain wrote them. It then replaces
itself with the real binary.

It does not edit filament flow, so ApexLight foaming stays at 0.72 and
ApexCore does not gain it. It does not emit a firmware flow override or a
tool mix. It does not change which model is sliced, so the slicer builds no
leader. It does not rewrite E; the slicer computes extrusion from width times
height.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from server.printers.line_width import apply_line_width_file, patch_3mf_layer_height


def _settings_paths(argv: list[str]) -> list[Path]:
    paths: list[Path] = []
    for index, arg in enumerate(argv):
        if arg != "--load-settings" or index + 1 >= len(argv):
            continue
        for part in argv[index + 1].split(";"):
            if part:
                paths.append(Path(part))
    return paths


def main(argv: list[str]) -> None:
    material = os.environ.get("PODO_MATERIAL", "").strip()
    real = os.environ.get("PODO_REAL_ORCA", "").strip()
    if material not in ("apex_core", "apex_light"):
        sys.stderr.write("PodoPrinter width wrapper: PODO_MATERIAL must be apex_core or apex_light\n")
        raise SystemExit(2)
    if not real or not Path(real).is_file():
        sys.stderr.write("PodoPrinter width wrapper: PODO_REAL_ORCA is not the orca-slicer binary\n")
        raise SystemExit(2)
    patched: list[str] = []
    for path in _settings_paths(argv[1:]):
        if not path.is_file():
            sys.stderr.write(f"PodoPrinter width wrapper: missing settings {path}\n")
            raise SystemExit(2)
        changed = apply_line_width_file(path, material)
        patched.extend(f"{path.name}:{key}" for key in changed)
    models = [Path(arg) for arg in argv[1:] if arg.lower().endswith(".3mf")]
    for model in models:
        if not model.is_file():
            sys.stderr.write(f"PodoPrinter width wrapper: missing model {model}\n")
            raise SystemExit(2)
        count = patch_3mf_layer_height(model, material)
        if count < 1:
            sys.stderr.write(f"PodoPrinter width wrapper: {model.name} has no belt layer_height\n")
            raise SystemExit(2)
        patched.append(f"{model.name}:layer_height")
    sys.stderr.write(
        "PodoPrinter width wrapper: nozzle 1.2 mm, line widths 1.2 mm, "
        f"layer height 0.552 mm, production speeds and flow, material {material}, "
        f"no leader, slicer computes E ({len(patched)} keys)\n"
    )
    os.execv(real, [real, *argv[1:]])


if __name__ == "__main__":
    main(sys.argv)
