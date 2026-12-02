#!/usr/bin/env python3
"""Add Kendon's approved sacrificial leader block (2026-10-23) in front of the TOE of an OrthoCAD Round insole STL.
usage: add_leader_block.py <in_stl[.gz]> <out_stl>
Frame (raw OrthoCAD scan, before belt270): length along X, bottom at Z=0. prepare_orthocad_insole_stl rotates +270 deg Z
((x,y)->(y,-x)) and shifts min-Y to 0, so the +X end prints first => toe_first means TOE = max-X end.
Sanity check: the heel cup is tall, the toe is thin; we require the max-X end to be the lower one, else abort.
Geometry (mm): bridge 10 wide x 1.5 thick (Z 0..1.5) x 2.5 long, from the insole's max-X tip outward
 (plus 1.0 mm embedded into the insole so it fuses); block 10 deep (X), 10 high, trapezoid in top view:
 10 wide at the insole side, 20 wide at the far front face; front face vertical. Centered on the toe's Y mid-width
 (mid of the Y range of bottom vertices within 10 mm of the toe tip); sits on Z=0 like the insole."""
import sys, gzip, numpy as np, trimesh, manifold3d as mf
from shapely.geometry import Polygon
BR_W, BR_T, BR_L, EMBED = 10.0, 2.0, 2.5, 1.0   # bridge width, thickness, gap length, embed into insole (mm)
BK_D, BK_H, BK_NEAR, BK_FAR = 20.0, 10.0, 10.0, 20.0   # block depth, height, width at insole side, width at front (mm)
BR_INTO_BLOCK = 1.0   # bridge overlap into block (CAD fix 2)
src, dst = sys.argv[1], sys.argv[2]
m = trimesh.load(gzip.open(src) if src.endswith(".gz") else src, file_type="stl")
v = m.vertices; zmin = v[:, 2].min(); m.apply_translation([0, 0, -zmin]); v = m.vertices
xmin, xmax = v[:, 0].min(), v[:, 0].max()
h_hi = v[v[:, 0] > xmax - 30, 2].max(); h_lo = v[v[:, 0] < xmin + 30, 2].max()
print(f"end heights: max-X end {h_hi:.1f} mm, min-X end {h_lo:.1f} mm")
if h_hi >= h_lo: sys.exit("ABORT: max-X end is not the thinner (toe) end; orientation not as expected")
b = v[(v[:, 0] > xmax - 10) & (v[:, 2] < 1.0)]
yc = (b[:, 1].min() + b[:, 1].max()) / 2
x0 = xmax  # toe tip
def M(t): return mf.Manifold(mesh=mf.Mesh(vert_properties=np.asarray(t.vertices, np.float32), tri_verts=np.asarray(t.faces, np.uint32)))
bo = v[v[:, 2] < 1.0]
def edge_x(y):
    s = bo[np.abs(bo[:, 1] - y) < 0.5]
    assert len(s), f"no bottom outline verts at y={y:.2f}"
    return s[:, 0].max()
x_edge = min(edge_x(yc - 5), edge_x(yc + 5))  # CAD fix 1: bridge reaches the outline at both bridge edges
near = v[(np.abs(v[:, 0] - x_edge) < 1.5) & (np.abs(v[:, 1] - yc) < BR_W / 2)]
toe_h = near[:, 2].max()
if toe_h < BR_T:
    BR_T = toe_h - 0.2; print(f"NOTE toe height {toe_h:.2f} < {BR_T} mm at x_edge: bridge capped to {BR_T:.2f} mm")
xn, xf = x0 + BR_L, x0 + BR_L + BK_D
b0, b1 = x_edge - EMBED, xn + BR_INTO_BLOCK  # CAD fix 2: bridge runs 1.0 mm into the block
bridge = trimesh.creation.box(extents=[b1 - b0, BR_W, BR_T]); bridge.apply_translation([(b0 + b1) / 2, yc, BR_T / 2])
poly = np.array([[xn, yc - BK_NEAR / 2], [xf, yc - BK_FAR / 2], [xf, yc + BK_FAR / 2], [xn, yc + BK_NEAR / 2]])
block = trimesh.creation.extrude_polygon(Polygon(poly), BK_H)
u = M(m) + M(bridge) + M(block)
o = u.to_mesh(); out = trimesh.Trimesh(o.vert_properties[:, :3], o.tri_verts, process=True)
assert out.is_watertight and out.is_winding_consistent and out.body_count == 1, "union not clean"
out.export(dst)
print(f"x_edge {x_edge:.2f}, toe height there {toe_h:.2f}; bridge real X {b0:.2f}..{b1:.2f}, thick {BR_T:.2f}")
print(f"toe tip X {x0:.2f}, toe Y center {yc:.2f}; block X {xn:.2f}..{xf:.2f}")
print("out bounds", np.round(out.bounds, 2).tolist(), "extents", np.round(out.extents, 2).tolist(), "watertight/winding/bodies OK")