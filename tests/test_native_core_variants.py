"""ApexComfort, ApexForge, and ApexBounce on the native ApexCore toolpath.

One synthetic insole pair per material, diffed against native ApexCore.
The mesh is generated here. It is not a scan.
"""
from __future__ import annotations

import os
import struct
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "validation"))


def _quad(a, b, c, d):
    return [(a, b, c), (a, c, d)]


def _loft(stations):
    """Watertight loft. Each station is (y, x0, x1, z_at_x0, z_at_x1), bottom at z=0."""
    rings = []
    for y, x0, x1, z0, z1 in stations:
        rings.append(
            (
                (x0, y, 0.0),
                (x1, y, 0.0),
                (x1, y, z1),
                (x0, y, z0),
            )
        )
    tris = []
    for left, right in zip(rings, rings[1:]):
        for index in range(4):
            nxt = (index + 1) % 4
            tris.extend(_quad(left[index], right[index], right[nxt], left[nxt]))
    toe = rings[0]
    heel = rings[-1]
    tris.extend(_quad(toe[0], toe[3], toe[2], toe[1]))
    tris.extend(_quad(heel[0], heel[1], heel[2], heel[3]))
    return tris


def _write_stl(path: Path, tris) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(b"synthetic insole".ljust(80, b"\0"))
        handle.write(struct.pack("<I", len(tris)))
        for tri in tris:
            flat = [0.0, 0.0, 1.0]
            for vert in tri:
                flat.extend(float(v) for v in vert)
            handle.write(struct.pack("<12fH", *flat, 0))


def _scan_from_placed(tris):
    """Inverse of toe-first belt prep when X is already centered and Y/Z mins are 0.

    Prep negates Y, reverses winding, then rotates Z by 270. The input triangle
    is the reversed inverse so prep lands back on these placed vertices.
    """

    def inv(point):
        x, y, z = point
        return (-y, -x, z)

    return [tuple(inv(point) for point in reversed(tri)) for tri in tris]


def _pair(work: Path) -> tuple[Path, Path]:
    """Left arch is the +X side. Right is that shape mirrored across X=140."""
    # y along the belt, x across, z thickness. Toe is short; heel is tall.
    # The mid stations are taller on +X so the arch clears the 5 mm handedness test.
    # Long enough for the 80 mm handedness gate. Constant width stays convex.
    # The +X arch sits past mid-length so its height still falls in the middle
    # fifth after zt = Z - Y. The heel stays the tall end.
    # The arch profile is the one that stays inside the outline. A long low
    # toe shifts that arch into the handedness middle fifth.
    left_stations = (
        (0.0, 122.0, 158.0, 4.0, 4.0),
        (40.0, 122.0, 158.0, 4.2, 4.5),
        (60.0, 122.0, 158.0, 4.5, 6.0),
        (85.0, 122.0, 158.0, 5.0, 8.0),
        (110.0, 122.0, 158.0, 6.0, 15.0),
        (135.0, 122.0, 158.0, 11.0, 14.0),
        (160.0, 122.0, 158.0, 13.0, 14.0),
    )
    left = _loft(left_stations)
    right = []
    for tri in left:
        mirrored = tuple((280.0 - x, y, z) for x, y, z in tri)
        right.append(tuple(reversed(mirrored)))
    left_path = work / "left.stl"
    right_path = work / "right.stl"
    _write_stl(left_path, _scan_from_placed(left))
    _write_stl(right_path, _scan_from_placed(right))
    return left_path, right_path


def _slice(material: str, stl: Path, density: int, *, native_flag: bool) -> tuple[str, dict]:
    from server.chains.apex_core import run_apex_core

    old = os.environ.get("VS_APEX_CORE_NATIVE")
    if native_flag:
        os.environ["VS_APEX_CORE_NATIVE"] = "1"
    else:
        os.environ.pop("VS_APEX_CORE_NATIVE", None)
    try:
        path, stats = run_apex_core(
            stl,
            process_overrides={
                "sparse_infill_density": f"{density}%",
                "wall_loops": 1,
                "print_direction": "toe_first",
            },
            material=material,
        )
        return path.read_text(encoding="utf-8"), stats
    finally:
        if old is None:
            os.environ.pop("VS_APEX_CORE_NATIVE", None)
        else:
            os.environ["VS_APEX_CORE_NATIVE"] = old


def _words(head: str) -> dict:
    out = {}
    for part in head.split()[1:]:
        if len(part) > 1 and part[0] in "XYZEF":
            out[part[0]] = part[1:]
    return out


def _first_print(gcode: str) -> tuple[str, str, float | None, str]:
    """First G1, first extrusion line, its Y, its F."""
    first_g1 = ""
    for raw in gcode.splitlines():
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1"):
            continue
        if not first_g1:
            first_g1 = head
        words = _words(head)
        if "E" not in words or "X" not in words or "Y" not in words:
            continue
        if float(words["E"]) <= 0:
            continue
        return first_g1, head, float(words["Y"]), words.get("F", "")
    return first_g1, "", None, ""


def _toe_first(gcode: str) -> tuple[bool, float | None, float | None]:
    layers: list[tuple[float, list[float]]] = []
    layer_z = None
    ys: list[float] = []

    def flush() -> None:
        if layer_z is not None and ys:
            layers.append((layer_z, list(ys)))

    for raw in gcode.splitlines():
        if raw.startswith(";Z:"):
            flush()
            layer_z = float(raw.split(":", 1)[1])
            ys = []
            continue
        if layer_z is None:
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1") or " E" not in head:
            continue
        words = _words(head)
        if "Y" in words:
            ys.append(float(words["Y"]))
    flush()
    if not layers:
        return False, None, None
    z0 = min(item[0] for item in layers)
    z1 = max(item[0] for item in layers)
    span = max(z1 - z0, 1e-6)
    low: list[float] = []
    high: list[float] = []
    for item_z, item_ys in layers:
        if item_z <= z0 + 0.15 * span:
            low.extend(item_ys)
        elif item_z >= z1 - 0.15 * span:
            high.extend(item_ys)
    if not low or not high:
        return False, None, None
    return max(low) + 2.0 < max(high), max(low), max(high)


def _wall_loops(gcode: str) -> int | None:
    """Outer plus inner TYPE count on a gyroid layer. None when no such layer exists."""
    layers = []
    current = {"outer": 0, "inner": 0, "gyroid": 0}
    for raw in gcode.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            if any(current.values()):
                layers.append(current)
            current = {"outer": 0, "inner": 0, "gyroid": 0}
            continue
        if raw == ";TYPE:Outer wall":
            current["outer"] += 1
        elif raw == ";TYPE:Inner wall":
            current["inner"] += 1
        elif raw == ";TYPE:Sparse infill":
            current["gyroid"] += 1
    if any(current.values()):
        layers.append(current)
    thick = [layer for layer in layers if layer["gyroid"] and layer["outer"]]
    if not thick:
        return None
    sample = thick[len(thick) // 2]
    return sample["outer"] + sample["inner"]


def _feeds(gcode: str) -> list[tuple[str, int, bool]]:
    """G1 lines as (body without F, F, first-printed-layer extrusion)."""
    rows = []
    layer = -1
    first_printed = None
    seen_extrude = False
    for raw in gcode.splitlines():
        if raw.startswith(";LAYER_CHANGE"):
            layer += 1
            seen_extrude = False
            continue
        head = raw.split(";", 1)[0].strip()
        if not head.startswith("G1") or " F" not in head:
            continue
        words = _words(head)
        if "F" not in words:
            continue
        feed = int(float(words["F"]))
        body = " ".join(part for part in head.split() if not part.startswith("F"))
        extrude = "E" in words and float(words["E"]) > 0
        if extrude and first_printed is None:
            first_printed = layer
        on_first = extrude and layer == first_printed
        if extrude:
            seen_extrude = True
        rows.append((body, feed, on_first, seen_extrude))
    return rows


def _normalize_temps(text: str, nozzle: int, bed: int) -> str:
    out = []
    comment_nozzle = {230: 225, 250: 245}.get(nozzle, nozzle)
    for raw in text.splitlines():
        if bed > 0 and raw.strip() in (f"M140 S{bed}", f"M190 S{bed}"):
            continue
        line = raw.replace(f"M104 S{nozzle}", "M104 S225").replace(f"M109 S{nozzle}", "M109 S225")
        if bed > 0:
            line = line.replace(f"{comment_nozzle} C. bed {bed} C", "225 C")
        else:
            line = line.replace(f"{comment_nozzle} C.", "225 C.")
        out.append(line)
    return "\n".join(out) + "\n"


def _strip_f(text: str) -> str:
    kept = []
    for raw in text.splitlines():
        head, sep, comment = raw.partition(";")
        if head.strip().startswith("G1"):
            head = " ".join(part for part in head.split() if not part.startswith("F"))
            raw = head + (sep + comment if sep else "")
        kept.append(raw)
    return "\n".join(kept) + "\n"


class NativeCoreVariantTest(unittest.TestCase):
    def test_synthetic_pair_matches_apexcore_except_approved_settings(self):
        from server.chains.apex_core import _use_native_apex_core

        os.environ.pop("VS_APEX_CORE_NATIVE", None)
        self.assertTrue(_use_native_apex_core("apex_comfort"))
        self.assertTrue(_use_native_apex_core("apex_forge"))
        self.assertTrue(_use_native_apex_core("apex_bounce"))
        self.assertFalse(_use_native_apex_core("apex_core"))

        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            left, right = _pair(work)
            feet = {"left": left, "right": right}
            sliced = {}
            for foot, stl in feet.items():
                for material in ("apex_core", "apex_comfort", "apex_forge", "apex_bounce"):
                    text, stats = _slice(
                        material,
                        stl,
                        26,
                        native_flag=(material == "apex_core"),
                    )
                    sliced[(foot, material)] = (text, stats)
                    print(
                        f"{foot} {material} native={stats.get('native')} "
                        f"layers={stats.get('native_layers')} foot={stats.get('native_foot')} "
                        f"leaders={stats.get('native_leaders')} bytes={len(text)}",
                        flush=True,
                    )
            soft_core, _ = _slice("apex_core", left, 20, native_flag=True)
            soft_comfort, _ = _slice("apex_comfort", left, 20, native_flag=False)

        from tests.approved_wall_feeds import assert_only_approved_wall_delta

        assert_only_approved_wall_delta(self, soft_core, soft_comfort, "soft core vs comfort")

        for foot in ("left", "right"):
            core, core_stats = sliced[(foot, "apex_core")]
            comfort, comfort_stats = sliced[(foot, "apex_comfort")]
            forge, _forge_stats = sliced[(foot, "apex_forge")]
            bounce, _bounce_stats = sliced[(foot, "apex_bounce")]

            self.assertEqual(core_stats.get("native"), "1")
            self.assertEqual(comfort_stats.get("native"), "1")
            # Comfort stays on the stock feeds. Core may only add the wall-speed note
            # and the approved post-layer-5 wall feeds.
            from tests.approved_wall_feeds import assert_only_approved_wall_delta

            assert_only_approved_wall_delta(self, core, comfort, f"{foot} core vs comfort")
            self.assertEqual(comfort_stats.get("native_leaders"), 0)
            self.assertEqual(core_stats.get("native_leaders"), 0)
            self.assertIn("PRINT_START\n", core)
            self.assertNotIn("PRINT_START ", core)
            self.assertIn("PRINT_END", core)
            self.assertIn("M104 S230", core)
            self.assertIn("M109 S230", core)
            # The machine end block turns the bed off. The start block does not heat it.
            core_start = core.split("M83 ;relative extrusion mode", 1)[0]
            self.assertNotIn("M140", core_start)
            self.assertNotIn("M190", core_start)
            self.assertIn("M140 S0 ; Heated bed heater off", core)

            self.assertEqual(_normalize_temps(forge, 250, 0), _normalize_temps(core, 230, 0))
            self.assertIn("M104 S250", forge)
            self.assertIn("M109 S250", forge)
            forge_start = forge.split("M83 ;relative extrusion mode", 1)[0]
            self.assertNotIn("M140", forge_start)

            # Bounce scales the stock feeds. Comfort is that unsped Core file.
            self.assertEqual(_strip_f(_normalize_temps(bounce, 220, 70)), _strip_f(comfort))
            self.assertIn("M104 S220", bounce)
            self.assertIn("M109 S220", bounce)
            self.assertIn("M140 S70", bounce)
            self.assertIn("M190 S70", bounce)
            self.assertIn("220 C. bed 70 C", bounce)

            core_feeds = _feeds(comfort)
            bounce_feeds = _feeds(bounce)
            self.assertEqual(len(bounce_feeds), len(core_feeds))
            scaled = 0
            held = 0
            for (body, core_f, on_first, _seen), (bounce_body, bounce_f, bounce_first, _bseen) in zip(
                core_feeds, bounce_feeds
            ):
                self.assertEqual(bounce_body, body)
                self.assertEqual(bounce_first, on_first)
                if on_first and core_f == 600:
                    self.assertEqual(bounce_f, 600)
                    held += 1
                else:
                    # feed() rounds mm/s*60, so 0.8× of that integer can be 1 unit off.
                    expected = int(round(core_f * 0.8))
                    self.assertLessEqual(abs(bounce_f - expected), 1, f"{body} core F{core_f}")
                    scaled += 1
            self.assertGreater(held, 0)
            self.assertGreater(scaled, 0)
            print(f"{foot} bounce feeds held_f600={held} scaled={scaled}", flush=True)

            for material, text in (
                ("apex_core", core),
                ("apex_comfort", comfort),
                ("apex_forge", forge),
                ("apex_bounce", bounce),
            ):
                first_g1, first_e, first_y, first_f = _first_print(text)
                toe, low, high = _toe_first(text)
                walls = _wall_loops(text)
                print(
                    f"{foot} {material} first={first_g1} extrude={first_e} "
                    f"Y={first_y} F={first_f} toe={toe} low={low} high={high} walls={walls}",
                    flush=True,
                )
                self.assertEqual(first_f, "600", first_e)
                self.assertAlmostEqual(first_y, 0.090, places=3)
                self.assertIn("Y0.090", first_e)
                self.assertTrue(toe, f"{material} low={low} high={high}")
                self.assertIn("; print_direction = toe_first", text)
                self.assertIn("native ApexCore", text)
                self.assertIsNotNone(walls)
                self.assertEqual(walls, _wall_loops(core))
                self.assertNotIn("\nM562", "\n" + text)
                self.assertNotIn("\nM567", "\n" + text)


if __name__ == "__main__":
    unittest.main()
