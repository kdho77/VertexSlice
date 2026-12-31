"""Approved native ApexCore / ApexForge wall-feed delta.

The speedup rewrites two stock feeds after layer 5, and one header sentence.
X/Y/Z/E, starting Y, the first five layers, seam, wipe, travel, and retract
stay on the pre-speedup bytes. These helpers fail on any other difference.
"""
from __future__ import annotations

_HEADER_BEFORE = "No post-slice rewrite."
_HEADER_AFTER = "Wall speeds up to 70/80 mm/s."
# Stock nozzle from OrthoCAD; export adds +5 C with native wall-speed acceleration.
_NOZZLE_ACCEL = {225: 230, 245: 250}
# Stock feed -> feeds the layer may be promoted to. Outer 35 mm/s, inner 42 mm/s.
_APPROVED = {
    "Outer wall": {2100: (3000, 4200)},
    "Inner wall": {2520: (3600, 4800)},
}
_STOCK_FROM_FAST = {
    ("Outer wall", 3000): 2100,
    ("Outer wall", 4200): 2100,
    ("Inner wall", 3600): 2520,
    ("Inner wall", 4800): 2520,
}


def _motion_words(line: str) -> tuple[list[str], str]:
    head, sep, comment = line.partition(";")
    return head.split(), (sep + comment if sep else "")


def _positive_e(words: list[str]) -> bool:
    for word in words:
        if len(word) > 1 and word[0] == "E" and word[1] in "+-0123456789.":
            try:
                return float(word[1:]) > 0.0
            except ValueError:
                return False
    return False


def _y_word(words: list[str]) -> str | None:
    for word in words:
        if len(word) > 1 and word[0] == "Y" and word[1] in "+-0123456789.":
            return word
    return None


def starting_y_marks(text: str) -> tuple[str | None, str | None, tuple[float, float] | None]:
    """First move Y, first extruding Y, and layer-1 min/max Y."""
    first_move = None
    first_extrude = None
    layer = 0
    layer1: list[float] = []
    for raw in text.splitlines():
        if raw == ";LAYER_CHANGE":
            layer += 1
            continue
        words, _comment = _motion_words(raw)
        if not words or words[0] not in ("G0", "G1"):
            continue
        y_word = _y_word(words)
        if y_word is None:
            continue
        if first_move is None:
            first_move = y_word
        if first_extrude is None and words[0] == "G1" and _positive_e(words):
            first_extrude = y_word
        if layer == 1:
            layer1.append(float(y_word[1:]))
    span = (min(layer1), max(layer1)) if layer1 else None
    return first_move, first_extrude, span


def _header_swap(new: str, old: str) -> bool:
    return _HEADER_BEFORE in old and new == old.replace(_HEADER_BEFORE, _HEADER_AFTER, 1)


def _nozzle_temp_swap(new: str, old: str) -> bool:
    for stock, hot in _NOZZLE_ACCEL.items():
        for cmd in ("M104", "M109"):
            if new.strip() == f"{cmd} S{hot}" and old.strip() == f"{cmd} S{stock}":
                return True
            old_head, sep, old_tail = old.partition(";")
            new_head, sep2, new_tail = new.partition(";")
            if (
                new_head.strip() == f"{cmd} S{hot}"
                and old_head.strip() == f"{cmd} S{stock}"
                and (sep == sep2)
                and old_tail == new_tail
            ):
                return True
    return False


def _feed_delta_error(new: str, old: str, feature: str) -> str | None:
    """None when ``new`` is the approved wall-feed rewrite of ``old``."""
    new_words, new_comment = _motion_words(new)
    old_words, old_comment = _motion_words(old)
    if new_comment != old_comment:
        return "comment changed"
    if not old.startswith("G1 X") or not new.startswith("G1 X"):
        return "not a G1 X wall extrusion"
    if new_words[:1] != ["G1"] or old_words[:1] != ["G1"]:
        return "not a G1"

    def axes(words: list[str]) -> dict[str, str] | None:
        found: dict[str, str] = {}
        for word in words[1:]:
            if not word or word[0] not in "XYZEF":
                return None
            if word[0] in found:
                return None
            found[word[0]] = word
        return found

    new_axes = axes(new_words)
    old_axes = axes(old_words)
    if new_axes is None or old_axes is None:
        return "could not parse X/Y/Z/E/F"
    if set(new_axes) != set(old_axes):
        return "axis set changed"
    for axis in "XYZE":
        if new_axes.get(axis) != old_axes.get(axis):
            was = old_axes.get(axis)
            now = new_axes.get(axis)
            return f"{axis} changed {was} -> {now}"
    if "F" not in old_axes or "F" not in new_axes:
        return "missing F"
    try:
        old_f = int(float(old_axes["F"][1:]))
        new_f = int(float(new_axes["F"][1:]))
    except ValueError:
        return "feed is not numeric"
    old_head = old.split(";", 1)[0].rstrip()
    new_head = new.split(";", 1)[0].rstrip()
    if not old_head.endswith(f" F{old_f}") or not new_head.endswith(f" F{new_f}"):
        return "feed is not the bare integer suffix the rewriter edits"
    allowed = _APPROVED.get(feature, {}).get(old_f)
    if not allowed or new_f not in allowed:
        return f"F{old_f} -> F{new_f} on {feature or 'unknown feature'} is not an approved wall transition"
    if not _positive_e(old_words):
        return "feed change on a non-extruding move"
    return None


def assert_only_approved_wall_delta(test, sped: str, baseline: str, label: str) -> int:
    """Fail unless ``sped`` matches ``baseline`` except approved acceleration deltas.

    Allowed: wall feeds after layer 5, one header note, and M104/M109 +5 C (225→230,
    245→250). Layers 1–5, every X/Y/Z/E word, starting Y, and the shutdown tail stay
    identical. Returns the number of approved feed rewrites.
    """
    sped_lines = sped.splitlines()
    base_lines = baseline.splitlines()
    if len(sped_lines) != len(base_lines):
        test.fail(f"{label} line count {len(sped_lines)} vs {len(base_lines)}")
    feature = ""
    layer = 0
    frozen = False
    header_hits = 0
    feed_hits = 0
    for index, (new, old) in enumerate(zip(sped_lines, base_lines), start=1):
        end_marker = (
            old.startswith("; filament end gcode")
            or old == "PRINT_END"
            or new.startswith("; filament end gcode")
            or new == "PRINT_END"
        )
        if end_marker:
            if new != old:
                test.fail(f"{label} end marker changed at line {index}\n sped: {new}\n base: {old}")
            frozen = True
            continue
        if frozen:
            if new != old:
                test.fail(f"{label} shutdown changed at line {index}\n sped: {new}\n base: {old}")
            continue
        if old == ";LAYER_CHANGE" or new == ";LAYER_CHANGE":
            if new != old:
                test.fail(f"{label} layer marker changed at line {index}\n sped: {new}\n base: {old}")
            layer += 1
            continue
        if old.startswith(";TYPE:") or new.startswith(";TYPE:"):
            if new != old:
                test.fail(f"{label} feature changed at line {index}\n sped: {new}\n base: {old}")
            feature = old[6:].strip()
            continue
        if new == old:
            continue
        if _header_swap(new, old):
            header_hits += 1
            if header_hits > 1:
                test.fail(f"{label} header note repeated at line {index}")
            continue
        if _nozzle_temp_swap(new, old):
            continue
        if layer <= 5:
            test.fail(
                f"{label} first 5 layers changed at line {index} layer {layer}\n sped: {new}\n base: {old}"
            )
        reason = _feed_delta_error(new, old, feature)
        if reason:
            test.fail(f"{label} line {index} layer {layer} {feature}: {reason}\n sped: {new}\n base: {old}")
        feed_hits += 1
    expect_header = 1 if feed_hits and _HEADER_BEFORE in baseline else 0
    if header_hits != expect_header:
        test.fail(f"{label} header note updates {header_hits}, expected {expect_header} for {feed_hits} feed rewrites")
    sped_y = starting_y_marks(sped)
    base_y = starting_y_marks(baseline)
    if sped_y != base_y:
        test.fail(f"{label} starting Y changed\n sped: {sped_y}\n base: {base_y}")
    return feed_hits


def revert_approved_wall_feeds(text: str) -> str:
    """Restore stock wall feeds, nozzle temps, and the header sentence.

    Files that never received the speedup are returned unchanged when there are
    no accelerated nozzle values to restore.
    """
    newline = "\r\n" if "\r\n" in text else "\n"
    restored = text
    temp_hits = False
    for stock, hot in _NOZZLE_ACCEL.items():
        for cmd in ("M104", "M109"):
            needle = f"{cmd} S{hot}"
            if needle in restored:
                temp_hits = True
                restored = restored.replace(needle, f"{cmd} S{stock}")
    if _HEADER_AFTER not in text[:512]:
        return restored if temp_hits else text
    lines = restored.splitlines()
    feature = ""
    layer = 0
    changed = False
    for index, line in enumerate(lines):
        if line.startswith("; filament end gcode") or line == "PRINT_END":
            break
        if line == ";LAYER_CHANGE":
            layer += 1
            continue
        if line.startswith(";TYPE:"):
            feature = line[6:].strip()
            continue
        if layer <= 5 or not line.startswith("G1 X"):
            continue
        head_code = line.split(";", 1)[0].rstrip()
        stock = None
        for feed in (3000, 4200, 3600, 4800):
            if head_code.endswith(f" F{feed}"):
                stock = _STOCK_FROM_FAST.get((feature, feed))
                break
        if stock is None:
            continue
        words, _comment = _motion_words(line)
        if not _positive_e(words):
            continue
        head, sep, comment = line.partition(";")
        lines[index] = head.rstrip().rsplit(" F", 1)[0] + f" F{stock}" + (sep + comment if sep else "")
        changed = True
    restored = newline.join(lines).replace(_HEADER_AFTER, _HEADER_BEFORE, 1)
    if text.endswith("\n") or text.endswith("\r\n"):
        restored += newline
    if not changed and not temp_hits:
        return text
    return restored


def _wall_solid_with_layer(gcode: str) -> list[tuple[int, str, str]]:
    """Same lines as the flag-off wall lock, plus the layer and feature."""
    feature = ""
    layer = 0
    kept: list[tuple[int, str, str]] = []
    for raw in gcode.splitlines():
        if raw == ";LAYER_CHANGE":
            layer += 1
            continue
        if raw.startswith(";TYPE:"):
            feature = raw.split(":", 1)[1].strip()
            if feature != "Sparse infill":
                kept.append((layer, feature, raw))
            continue
        if raw.startswith(";WIDTH:") and feature != "Sparse infill":
            kept.append((layer, feature, raw))
            continue
        head = raw.split(";", 1)[0].strip()
        if feature == "Sparse infill" or not (head.startswith("G0") or head.startswith("G1")):
            continue
        words = head.split()
        has_xy = any(word.startswith(("X", "Y")) for word in words)
        has_e = any(word.startswith("E") for word in words)
        if has_e and has_xy:
            kept.append((layer, feature, raw))
    return kept


def assert_wall_moves_match_except_approved_feeds(test, left: str, right: str, label: str) -> None:
    """Wall and solid lines match. After layer 5, only an approved wall F may differ.

    Flag-on sparse time can move a layer between 50/60 and 70/80. X/Y/Z/E stay put,
    and layers 1–5 keep the stock feed.
    """
    left_rows = _wall_solid_with_layer(left)
    right_rows = _wall_solid_with_layer(right)
    if len(left_rows) != len(right_rows):
        test.fail(f"{label} wall line count {len(left_rows)} vs {len(right_rows)}")
    groups = {
        "Outer wall": {2100, 3000, 4200},
        "Inner wall": {2520, 3600, 4800},
    }
    for index, ((left_layer, left_feature, left_line), (right_layer, right_feature, right_line)) in enumerate(
        zip(left_rows, right_rows), start=1
    ):
        if left_layer != right_layer or left_feature != right_feature:
            test.fail(f"{label} wall context {index}: {left_layer} {left_feature} vs {right_layer} {right_feature}")
        if left_line == right_line:
            continue
        if left_layer <= 5:
            test.fail(
                f"{label} first 5 layers wall changed at {index} layer {left_layer}\n"
                f" left:  {left_line}\n right: {right_line}"
            )
        reason = _feed_delta_error(left_line, right_line, left_feature)
        if reason is None:
            continue
        # Either file may be the faster one. Accept a swap inside the approved set.
        swapped = _feed_delta_error(right_line, left_line, left_feature)
        if swapped is None:
            continue
        left_words, left_comment = _motion_words(left_line)
        right_words, right_comment = _motion_words(right_line)
        if left_comment == right_comment and left_words and right_words and left_words[0] == "G1" and right_words[0] == "G1":
            def feed_of(words: list[str]) -> int | None:
                for word in words:
                    if word.startswith("F"):
                        try:
                            return int(float(word[1:]))
                        except ValueError:
                            return None
                return None

            left_f = feed_of(left_words)
            right_f = feed_of(right_words)
            group = groups.get(left_feature)
            axes_ok = True
            left_axes = {word[0]: word for word in left_words[1:] if word[0] in "XYZE"}
            right_axes = {word[0]: word for word in right_words[1:] if word[0] in "XYZE"}
            if left_axes != right_axes:
                axes_ok = False
            if (
                axes_ok
                and group
                and left_f in group
                and right_f in group
                and _positive_e(left_words)
                and _positive_e(right_words)
            ):
                continue
        test.fail(
            f"{label} wall line {index} layer {left_layer} {left_feature}: {reason}\n"
            f" left:  {left_line}\n right: {right_line}"
        )


def assert_restored_motion_matches(test, current: str, baseline: str, label: str, paths, difference) -> None:
    """Motion of ``current`` matches ``baseline`` once approved wall feeds are restored."""
    restored = revert_approved_wall_feeds(current)
    assert_only_approved_wall_delta(test, current, restored, f"{label} revert")
    diff = difference(paths(restored), paths(baseline))
    test.assertIsNone(diff, f"{label}\n{diff}")
