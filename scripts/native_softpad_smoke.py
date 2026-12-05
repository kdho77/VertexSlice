"""Native ApexCore 20% gyroid pad on the sample insole, then region_infill check."""
from __future__ import annotations

import sys
import tempfile
import time
import zipfile
from pathlib import Path

sys.path.insert(0, "/app")
sys.path.insert(0, "/app/experiments/native_slicer_handoff/engine")
sys.path.insert(0, "/app/validation")

from meshio import read_stl
from server.chains.apex_core import run_apex_core
from server.region_infill import verify_sliced_regions


# Same raw-frame window as tests.test_apexcore_native.NativeGeometryTest.test_soft_pad_modifier_passes_production_validator.
PAD_BOX = (110.0, -50.0, 2.4, 140.0, 50.0, 6.8)


def _box_tris(x0, y0, z0, x1, y1, z1):
    return [
        ((x0, y0, z0), (x1, y0, z0), (x1, y1, z0)),
        ((x0, y0, z0), (x1, y1, z0), (x0, y1, z0)),
        ((x0, y0, z1), (x1, y1, z1), (x1, y0, z1)),
        ((x0, y0, z1), (x0, y1, z1), (x1, y1, z1)),
        ((x0, y0, z0), (x0, y0, z1), (x1, y0, z1)),
        ((x0, y0, z0), (x1, y0, z1), (x1, y0, z0)),
        ((x0, y1, z0), (x1, y1, z0), (x1, y1, z1)),
        ((x0, y1, z0), (x1, y1, z1), (x0, y1, z1)),
        ((x0, y0, z0), (x0, y1, z0), (x0, y1, z1)),
        ((x0, y0, z0), (x0, y1, z1), (x0, y0, z1)),
        ((x1, y0, z0), (x1, y0, z1), (x1, y1, z1)),
        ((x1, y0, z0), (x1, y1, z1), (x1, y1, z0)),
    ]


def _mesh_xml(object_id: int, tris) -> str:
    verts, faces = [], []
    for tri in tris:
        base = len(verts)
        for vert in tri:
            verts.append(f'     <vertex x="{float(vert[0])}" y="{float(vert[1])}" z="{float(vert[2])}"/>')
        faces.append(f'     <triangle v1="{base}" v2="{base + 1}" v3="{base + 2}"/>')
    return (
        f'  <object id="{object_id}" type="model">\n'
        "   <mesh>\n    <vertices>\n"
        + "\n".join(verts)
        + "\n    </vertices>\n    <triangles>\n"
        + "\n".join(faces)
        + "\n    </triangles>\n   </mesh>\n  </object>"
    )


def _write_soft_pad_3mf(path: Path, main_tris, box) -> None:
    root = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<model unit="millimeter" xml:lang="en-US" '
        'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
        ' <metadata name="Application">VertexSlice-smoke</metadata>\n'
        " <resources>\n"
        f"{_mesh_xml(2, main_tris)}\n"
        f"{_mesh_xml(3, _box_tris(*box))}\n"
        '  <object id="1" type="model">\n'
        "   <components>\n"
        '    <component objectid="2" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        '    <component objectid="3" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n'
        "   </components>\n"
        "  </object>\n"
        " </resources>\n"
        ' <build><item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/></build>\n'
        "</model>\n"
    )
    settings = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<config>\n"
        ' <object id="1">\n'
        '  <part id="2" subtype="normal_part"><metadata key="name" value="shell"/></part>\n'
        '  <part id="3" subtype="modifier_part">\n'
        '   <metadata key="name" value="soft_pad"/>\n'
        '   <metadata key="sparse_infill_density" value="20%"/>\n'
        '   <metadata key="sparse_infill_pattern" value="gyroid"/>\n'
        "  </part>\n"
        " </object>\n"
        "</config>\n"
    )
    rels = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
        ' <Relationship Target="/3D/3dmodel.model" Id="rel-model" '
        'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n'
        "</Relationships>\n"
    )
    types = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
        ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
        "</Types>\n"
    )
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        zout.writestr("[Content_Types].xml", types)
        zout.writestr("_rels/.rels", rels)
        zout.writestr("3D/3dmodel.model", root)
        zout.writestr("Metadata/model_settings.config", settings)


def main() -> None:
    stl = Path(sys.argv[1])
    tris = [tuple(map(tuple, tri)) for tri in read_stl(stl)]
    t0 = time.time()
    with tempfile.TemporaryDirectory(prefix="softpad_smoke_") as td:
        work = Path(td)
        src = work / "model.3mf"
        _write_soft_pad_3mf(src, tris, PAD_BOX)
        path, stats = run_apex_core(
            src, work_dir=work / "out", process_overrides={"sparse_infill_density": "26%"}
        )
        text = path.read_text(encoding="utf-8")
        if stats.get("native_fallback") or stats.get("native") != "1":
            raise SystemExit(f"native path not used: {stats}")
        if any(line.startswith(("M562", "M567")) for line in text.splitlines()):
            raise SystemExit("forbidden M562/M567")
        report = verify_sliced_regions(src, text, material="apex_core", global_density_pct=26)
        if not report.get("regions"):
            raise SystemExit(f"no modifier regions measured: {report}")
        region = report["regions"][0]
        if not region.get("verified"):
            raise SystemExit(f"region_infill failed: {region}")
        measured = region["measured_pct"]
        if measured is None or abs(measured - 20.0) > 3.5:
            raise SystemExit(f"measured {measured}% not within 3.5 of 20%")
        print(
            "softpad smoke ok",
            round(time.time() - t0, 1),
            "s",
            "measured",
            measured,
            "requested",
            region["requested_pct"],
            "method",
            region.get("method"),
            "layers",
            region.get("layers"),
            "fallback",
            stats.get("native_fallback"),
        )


if __name__ == "__main__":
    main()
