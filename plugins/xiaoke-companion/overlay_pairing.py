"""Recognize the bridge's dedicated 10×7 color badge above the Code prompt.

Only the active Claude window is eligible. The X11 probe reads sparse pixel
rows near the composer and small candidate badges. It never reads the window
title, OCRs text, or stores or exports any screen pixels.
"""

import re

from Xlib import X, Xatom, error


CLAUDE_CLASSES = {"com.anthropic.claude", "claude-desktop"}
GUARD = (134, 62, 157)
TOP_RIGHT = (222, 115, 153)
BOTTOM_LEFT = (82, 157, 167)
BOTTOM_RIGHT = (175, 120, 190)
ZERO = (238, 226, 243)
ONE = (165, 121, 184)
BACKGROUND = (245, 239, 249)
# The 24-bit Xvnc display carries B,G,R,padding in each four-byte pixel.
GUARD_RUN = re.compile(b"(?:" + bytes(reversed(GUARD)) + b".){2,}", re.DOTALL)
SESSION = re.compile(r"[0-9a-f]{32}\Z")
SCAN_STEP = 7


def foreground_client(connection, root, active_atom):
    prop = root.get_full_property(active_atom, Xatom.WINDOW)
    if prop is None or not len(prop.value) or not prop.value[0]:
        return None
    window = connection.create_resource_object("window", int(prop.value[0]))
    try:
        if window.get_attributes().map_state == X.IsViewable:
            classes = {name.lower() for name in window.get_wm_class() or ()}
            if classes & CLAUDE_CLASSES:
                return window
    except error.BadWindow:
        pass
    return None


def crc8(value):
    crc = 0
    for byte in value.to_bytes(4, "big"):
        crc ^= byte
        for _ in range(8):
            crc = ((crc << 1) ^ (7 if crc & 128 else 0)) & 255
    return crc


def near(color, target):
    return max(abs(color[i] - target[i]) for i in range(3)) <= 8


def read_badge(window, width, height, x, y):
    """Read only the neighborhood of the narrow, six-cell-tall guard."""
    left = max(0, x - 9)
    top = max(0, y - 90)
    w = min(155, width - left)
    h = min(190, height - top)
    raw = window.get_image(left, top, w, h, X.ZPixmap, 0xffffff).data
    x -= left
    y -= top

    def pixel(px, py):
        px, py = int(px), int(py)
        if not (0 <= px < w and 0 <= py < h):
            return (0, 0, 0)
        off = 4 * (py * w + px)
        return raw[off + 2], raw[off + 1], raw[off]

    y0 = y
    while y0 > 0 and near(pixel(x, y0 - 1), GUARD):
        y0 -= 1
    y1 = y + 1
    while y1 < h and near(pixel(x, y1), GUARD):
        y1 += 1
    cell_h = (y1 - y0) / 6
    if not 1.7 <= cell_h <= 14:
        return None
    cy = y0 + cell_h * 0.5
    # Horizontal pixel rounding can differ from vertical rounding at a
    # fractional display scale. Derive it from the opposite corner.
    pink = [px for px in range(max(x + 1, int(x + 7 * cell_h)), min(w, int(x + 11 * cell_h) + 1))
            if near(pixel(px, cy), TOP_RIGHT)]
    if not pink or pink[-1] - pink[0] + 1 != len(pink):
        return None
    cell_w = ((pink[0] + pink[-1]) / 2 - x) / 9
    if not 0.8 * cell_h <= cell_w <= 1.2 * cell_h:
        return None

    def sample(col, row):
        return pixel(round(x + col * cell_w), y0 + (row + 0.5) * cell_h)

    if not (near(sample(0, 6), BOTTOM_LEFT) and near(sample(9, 6), BOTTOM_RIGHT)):
        return None
    if any(not near(sample(i, edge), BACKGROUND) for i in range(1, 9) for edge in (0, 6)):
        return None
    code = 0
    for row in range(1, 6):
        for col in range(1, 9):
            color = sample(col, row)
            if near(color, ONE):
                bit = 1
            elif near(color, ZERO):
                bit = 0
            else:
                return None
            code = (code << 1) | bit
    value = code >> 8
    if (code & 255) != crc8(value):
        return None
    return (left + x, top + y0, y1 - y0, f"{value:08x}")


def visible_session(connection, root, active_atom, sessions):
    """Return one unambiguous known session, or an empty string."""
    ids = {s for s in sessions if isinstance(s, str) and SESSION.fullmatch(s)}
    if not ids:
        return ""
    window = foreground_client(connection, root, active_atom)
    if window is None:
        return ""
    try:
        geometry = window.get_geometry()
        width, height = geometry.width, geometry.height
        # A 500px-tall bottom band costs under 300k pixels even at 4K;
        # constrain unusually wide displays to the same transfer budget.
        depth = min(height, 500, 2_000_000 // max(1, width))
        found = None
        attempts = 0
        for y in range(height - 1, max(-1, height - depth - 1), -SCAN_STEP):
            row = window.get_image(0, y, width, 1, X.ZPixmap, 0xffffff).data
            for match in GUARD_RUN.finditer(row):
                if match.start() % 4 or match.end() - match.start() > 60:
                    continue
                x = (match.start() + match.end() - 4) // 8
                if found and abs(x - found[0]) <= 1 and found[1] <= y < found[1] + found[2]:
                    continue
                attempts += 1
                if attempts > 16:
                    return ""
                badge = read_badge(window, width, height, x, y)
                if badge is None:
                    continue
                if found:
                    return ""  # Two drawn bands, even if both have the same prefix.
                found = badge
        if found:
            matches = [sid for sid in ids if sid.startswith(found[3])]
            if len(matches) == 1:
                active = foreground_client(connection, root, active_atom)
                if active is not None and active.id == window.id:
                    return matches[0]
    except (error.BadWindow, error.BadDrawable, error.BadMatch):
        pass
    return ""
