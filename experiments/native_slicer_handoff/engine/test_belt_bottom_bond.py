"""Run with pytest from the native engine directory."""
import pytest
from shapely.geometry import box
from shapely.ops import unary_union

from constants import BELT_Y, OVERLAP, SPARSE_WALL_W
from native_orthotic import _belt_bond_material


def test_flat_belt_face_offsets():
    w = SPARSE_WALL_W
    material = box(0, 0, 30, 8)
    compensated = _belt_bond_material(material, w)
    inner_inset = w / 2 + w - OVERLAP
    inner = compensated.buffer(-inner_inset).intersection(material)
    sparse = compensated.buffer(-(inner_inset + w - OVERLAP)).intersection(material)
    assert inner.bounds[1] - BELT_Y == pytest.approx(w - OVERLAP)
    assert sparse.bounds[1] - inner.bounds[1] == pytest.approx(w - OVERLAP)
    assert inner.bounds[0] == pytest.approx(inner_inset)
    assert inner.bounds[2] == pytest.approx(30 - inner_inset)
    assert inner.bounds[3] == pytest.approx(8 - inner_inset)


def test_raised_component_unchanged():
    raised = box(40, 3, 50, 8)
    assert _belt_bond_material(raised, 1).equals(raised)
    material = unary_union([box(0, 0, 30, 8), raised])
    compensated = _belt_bond_material(material, 1)
    assert compensated.intersection(box(39, 0, 51, 10)).equals(raised)


def test_bottom_engraving_notch_not_filled():
    material = box(0, 0, 30, 8).difference(box(13, -1, 17, 2))
    compensated = _belt_bond_material(material, 1)
    assert compensated.intersection(box(0, 0, 30, 8)).equals(material)
    assert compensated.intersection(box(14, -0.4, 16, 1)).is_empty
