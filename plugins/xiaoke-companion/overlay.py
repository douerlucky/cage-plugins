"""A shaped X11 companion for the Claude Desktop display inside Cage."""

import argparse
from collections import deque
import json
import os
from pathlib import Path
import random
import re
import select
import signal
import sqlite3
import sys
import tempfile
import time

from PIL import Image, ImageDraw, ImageFont
from Xlib import X, display, error
from Xlib.ext import composite, shape

from overlay_media import Portrait, chime
from desktop_quota import DesktopQuota
from overlay_pairing import foreground_client, visible_session
from turn_records import RETAIN, history_overview
import server


HERE = Path(__file__).resolve().parent
FACE_DURATION = 5.0
FONT_DIR = Path("/usr/share/fonts/opentype/noto")
INK, MUTED = "#503a39", "#855d55"
EDGE, PAPER = "#996b5d", "#fff9f4"
QUOTA_BLUE, QUOTA_TRACK = "#257de0", "#ddddde"
SOLID = re.compile(b"\xff+")
THRESHOLD = [0] * 80 + [255] * 176


def log(event):
    print("xiaoke-overlay " + event, file=sys.stderr, flush=True)


def quota_color(percent):
    if percent <= 10:
        return "#c53731"
    if percent <= 30:
        return "#d09a12"
    return QUOTA_BLUE


def setting_size(value, default, lower, upper):
    return max(lower, min(upper, value)) if type(value) is int else default


def measured_number(value, precision, unit=""):
    if 0 < value < 10 ** -precision:
        return "<" + unit + f"{10 ** -precision:.{precision}f}"
    return unit + (f"{value:.{precision}f}".rstrip("0").rstrip(".") or "0")


def turn_lines(event, heading):
    usage = event.get("usage") or {}
    delta = usage.get("quotaDelta") or {}
    readings = usage.get("quotaReadings") or {}
    changes = []
    show_comparison = False
    for key, label in (("fiveHour", "5 小时"), ("sevenDay", "本周")):
        value = delta.get(key)
        pair = readings.get(key)
        if pair and pair["afterRemainingPercent"] > pair["beforeRemainingPercent"]:
            before = measured_number(pair["beforeRemainingPercent"], 2)
            after = measured_number(pair["afterRemainingPercent"], 2)
            change = f"余 {before}%→{after}%"
            if pair["baselineSource"] == "desktop-cache":
                change += "（两处读数）"
            show_comparison = True
        else:
            change = "未报告" if value is None else "0%" if value == 0 else "−" + measured_number(value, 2) + "%"
        changes.append(label + " " + change)
    tokens = usage.get("tokens")
    cost = usage.get("sessionCostDeltaUsd")
    reference = usage.get("referenceApiUsd")
    if cost is not None:
        amount = "API 等价估算　" + measured_number(cost, 6, "$")
        basis = "取自会话 /cost 差值，仅供参考"
    elif reference:
        low = measured_number(reference["min"], 6, "$")
        high = measured_number(reference["max"], 6, "$")
        amount = "标准 API 参考　" + (low if low == high else low + "–" + high)
        basis = "按模型标准 Token 单价估算，仅供参考"
    else:
        amount, basis = "API 等价估算　未报告", "等待会话费用或可核对的模型单价"
    lines = [(heading, "text"),
             ("本轮用量统计 · 账号同期额度变化", "hint")]
    lines.extend((text, "text") for text in (changes if show_comparison else ["  ·  ".join(changes)]))
    ages = usage.get("quotaBaselineAgeSeconds") or {}
    available = [(label, ages[key]) for key, label in (("fiveHour", "5 小时"), ("sevenDay", "本周"))
                 if ages.get(key) is not None]
    if available:
        if len(available) == 2 and available[0][1] == available[1][1]:
            stamp = str(available[0][1]) + " 秒"
        else:
            stamp = "、".join(f"{label} {age} 秒" for label, age in available)
        lines.append(("额度基线采于回合开始前 " + stamp, "hint"))
    lines.extend([("总 Tokens　" + (f"{tokens:,}" if tokens is not None else "未报告"), "text"),
                  (amount, "text"), (basis, "hint")])
    return lines


def mask_rectangles(mask):
    """Join runs on consecutive rows so X Shape receives a small region."""
    previous = {}
    rectangles = []
    for y in range(mask.height):
        spans = {}
        for match in SOLID.finditer(mask.crop((0, y, mask.width, y + 1)).tobytes()):
            span = match.span()
            spans[span] = previous.pop(span, y)
        rectangles.extend((left, top, right - left, y - top)
                          for (left, right), top in previous.items())
        previous = spans
    rectangles.extend((left, top, right - left, mask.height - top)
                      for (left, right), top in previous.items())
    return rectangles


def linewrap(text, font, width):
    lines = []
    line = ""
    for letter in text:
        if line and font.getlength(line + letter) > width:
            lines.append(line)
            line = ""
        line += letter
    if line:
        lines.append(line)
    return lines


def load_quotes():
    js = (HERE / "view" / "quotes.js").read_text(encoding="utf-8")
    _, start = js.split("const xiaokeDialogue =", 1)
    dialogue, _ = json.JSONDecoder().raw_decode(start.lstrip())
    lines, rare = dialogue["lines"], dialogue["rare"]
    if (not isinstance(lines, list) or len(lines) < 2 or not all(isinstance(s, str) and s for s in lines)
            or not isinstance(rare, str) or not rare):
        raise ValueError("invalid companion dialogue")
    return lines, rare


def read_preferences(path):
    try:
        if path.stat().st_size > 8192:
            return {}
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_preferences(path, value):
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            json.dump(value, file)
        os.replace(file.name, path)
    except OSError:
        log("preferences-unavailable")


class Companion:
    def __init__(self, args):
        self.d = display.Display()
        self.screen = self.d.screen()
        self.root = self.screen.root
        self.active_atom = self.d.intern_atom("_NET_ACTIVE_WINDOW")
        self.backed_client = None
        self.composite_available = self.d.has_extension("Composite")
        if self.composite_available:
            self.d.composite_query_version()
            self.compositor_atom = self.d.intern_atom("_NET_WM_CM_S%d" % self.d.get_default_screen())
        self.root.change_attributes(event_mask=X.PropertyChangeMask | X.StructureNotifyMask)
        if not self.d.has_extension("SHAPE") or self.screen.root_depth != 24:
            raise RuntimeError("a 24-bit X11 display with X Shape is required")
        self.account = DesktopQuota()
        self.account_reading = None
        self.next_account_peek = 0
        self.screen_size = (self.screen.width_in_pixels, self.screen.height_in_pixels)

        state_dir = Path.home() / ".local" / "state" / "cage-xiaoke"
        self.pref_path = state_dir / ("overlay-" + args.desktop_id + ".json")
        pref = read_preferences(self.pref_path)
        self.face_width = setting_size(pref.get("petSize"), args.size, 110, 360)
        self.ring_size = setting_size(pref.get("ringSize"), 84, 56, 128)
        self.show_ring = pref.get("showRing", True) is not False
        self.portrait = Portrait(HERE / "view" / "art", self.face_width)
        self.measure()
        self.session = ""
        self.session_filter = args.session
        self.muted = pref.get("muted") is True
        pos = pref.get("position")
        self.position = tuple(pos) if isinstance(pos, list) and len(pos) == 2 and all(type(v) is int for v in pos) else None
        if self.position is not None and "petSize" in pref and pref.get("ringLayout") != "right" and self.show_ring:
            self.position = self.clamp(self.position[0], self.position[1] + self.ring_size + 3)
        self.x, self.y = self.clamp(*(self.position or (12, self.screen_size[1] - self.height - 45)))
        self.window = self.root.create_window(
            self.x, self.y, self.width, self.height, 0, self.screen.root_depth,
            X.InputOutput, X.CopyFromParent, override_redirect=True, background_pixmap=X.NONE,
            event_mask=(X.ExposureMask | X.ButtonPressMask | X.ButtonReleaseMask |
                        X.ButtonMotionMask | X.PointerMotionMask | X.LeaveWindowMask))
        self.window.set_wm_name("Xiaoke Companion")
        self.window.set_wm_class("xiaoke-companion", "XiaokeCompanion")
        self.gc = self.window.create_gc(graphics_exposures=False)
        self.buffer = self.window.create_pixmap(self.width, self.height, self.screen.root_depth)
        self.has_frame = False
        self.font = ImageFont.truetype(str(FONT_DIR / "NotoSansCJK-Regular.ttc"), 16, index=2)
        self.small = ImageFont.truetype(str(FONT_DIR / "NotoSansCJK-Regular.ttc"), 12, index=2)
        self.large = ImageFont.truetype(str(FONT_DIR / "NotoSansCJK-Bold.ttc"), 22, index=2)
        self.ring_value = ImageFont.truetype(str(FONT_DIR / "NotoSansCJK-Bold.ttc"), 44, index=2)
        self.ring_label = ImageFont.truetype(str(FONT_DIR / "NotoSansCJK-Bold.ttc"), 37, index=2)
        self.rings = {}
        self.quotes, self.rare_quote = load_quotes()
        self.last_quote = None
        self.poke_index = 0
        self.page = ""
        self.bubble_start = (0.0, 0.0, False)
        self.bubble_layer = None
        self.bubble_actions = []
        self.lines = []
        self.effect = ""
        self.expiry = 0
        self.revisiting = False
        self.actions = []
        self.previous_ids = None
        self.last_scan_at = None
        self.new_candidates = {}
        self.paired_before = set()
        self.first_pair_since = None
        self.handled_events = deque(maxlen=256)
        self.baseline = False
        self.next_poll = 0
        self.last_click = 0
        self.pending_click = 0
        self.reset_face = 0
        self.press = None
        self.dragged = False
        self.visible = False
        self.running = True
        self.dirty = True
        self.last_image = None
        self.last_pose = None
        self.squeeze_at = None
        self.release_at = None
        self.last_mask = None
        self.update_visibility()
        log("ready")

    def clamp(self, x, y):
        return (max(0, min(x, self.screen_size[0] - self.width)),
                max(0, min(y, self.screen_size[1] - self.height)))

    def persist(self):
        save_preferences(self.pref_path, {"muted": self.muted, "position": self.position,
                                          "petSize": self.face_width, "ringSize": self.ring_size,
                                          "showRing": self.show_ring, "ringLayout": "right"})

    def measure(self):
        right_space = self.ring_size + 5 if self.show_ring else 0
        self.width = max(348, self.face_width + right_space + 16)
        self.face_at = ((self.width - self.face_width - right_space) // 2, 240)
        self.portrait_height = self.portrait.faces["idle"].height
        self.height = self.face_at[1] + self.portrait_height

    def resize_companion(self, option, delta):
        old_center = self.x + self.face_at[0] + self.face_width // 2
        old_bottom = self.y + self.height
        if option == "pet":
            self.face_width = setting_size(self.face_width + delta, 210, 110, 360)
            self.portrait = Portrait(HERE / "view" / "art", self.face_width)
        elif option == "ring":
            self.ring_size = setting_size(self.ring_size + delta, 84, 56, 128)
        else:
            self.show_ring = not self.show_ring
        self.measure()
        self.x, self.y = self.clamp(old_center - self.face_at[0] - self.face_width // 2, old_bottom - self.height)
        if self.position is not None:
            self.position = (self.x, self.y)
        previous = self.buffer
        self.buffer = self.window.create_pixmap(self.width, self.height, self.screen.root_depth)
        self.window.configure(x=self.x, y=self.y, width=self.width, height=self.height)
        self.has_frame, self.last_mask = False, None
        self.persist()
        self.show_menu()
        self.draw(time.monotonic())
        previous.free()

    def retain_client_pixels(self, client):
        # A shrinking Shape exposes the window underneath. Without a compositor,
        # X11 clears the newly exposed area to the client's background color until
        # Electron handles Expose. Automatic Composite redirection retains the
        # client's live surface on the X server, including updates under the pet.
        if not self.composite_available:
            return
        if client is not None and self.d.get_selection_owner(self.compositor_atom):
            client = None
        if self.backed_client == client:
            return
        if self.backed_client is not None:
            self.backed_client.composite_unredirect_window(composite.RedirectAutomatic, onerror=error.CatchError())
            self.backed_client = None
        if client is not None:
            failed = error.CatchError()
            client.composite_redirect_window(composite.RedirectAutomatic, onerror=failed)
            self.d.sync()
            if not failed.get_error():
                self.backed_client = client

    def update_visibility(self):
        client = foreground_client(self.d, self.root, self.active_atom)
        active = client is not None
        if active:
            self.retain_client_pixels(client)
        if active == self.visible:
            return
        self.visible = active
        if not active:
            chime("cancel")
        self.baseline = False
        self.session = ""
        self.previous_ids = self.last_scan_at = None
        self.new_candidates.clear()
        self.first_pair_since = None
        self.squeeze_at = self.release_at = None
        self.pending_click = self.last_click = 0
        self.close_page(immediate=True)
        self.next_poll = 0
        self.portrait.set_face("idle", time.monotonic())
        if active:
            self.draw(time.monotonic())
            self.window.map()
            self.window.configure(stack_mode=X.Above)
            self.paint()
        else:
            self.window.unmap()
            self.retain_client_pixels(None)
        self.d.flush()
        log("visible" if active else "hidden")

    def bubble_progress(self, now):
        start, level, opening = self.bubble_start
        duration = 0.23 if opening else 0.19
        return max(0, min(1, level + (now - start) / duration * (1 if opening else -1)))

    def close_page(self, immediate=False):
        self.expiry = 0
        self.revisiting = False
        if immediate:
            self.page, self.effect = "", ""
            self.bubble_layer = None
            self.bubble_start = (0.0, 0.0, False)
        elif self.page and self.bubble_start[2]:
            now = time.monotonic()
            self.bubble_start = (now, self.bubble_progress(now), False)
        self.dirty = True

    def sound(self, kind):
        if not self.muted and self.visible:
            chime(kind)

    def show_lines(self, page, lines, seconds=5, effect=""):
        now = time.monotonic()
        if not self.page or not self.bubble_start[2]:
            self.bubble_start = (now, self.bubble_progress(now), True)
        self.bubble_layer = None
        self.page, self.lines, self.effect = page, lines, effect
        self.expiry = now + seconds if seconds else 0
        self.revisiting = False
        self.dirty = True

    def show_quote(self, playful=False):
        roll = random.random()
        if roll < 0.005:
            quote, effect = self.rare_quote, "full"
        else:
            choices = [q for q in self.quotes if q != self.last_quote] or self.quotes
            quote = self.last_quote = random.choice(choices)
            effect = "text" if roll < 0.03 else ""
        if playful:
            face = ("happy", "shy", "dizzy")[self.poke_index % 3]
            self.poke_index += 1
            self.portrait.set_face(face, time.monotonic())
            self.reset_face = time.monotonic() + FACE_DURATION
        self.show_lines("quote", [(quote, "text"), ("点气泡收起", "hint")], 6 if effect == "full" else 5, effect)

    def windows(self):
        return [key for key in ("fiveHour", "sevenDay") if self.account_reading and self.account_reading.get(key)]

    def show_quota(self):
        self.show_lines("quota", [], 8 if self.windows() else 18)

    def open_quota(self):
        self.account.refresh()
        self.account_reading = self.account.peek()
        self.next_account_peek = 0
        self.show_quota()

    def poll_account(self, now):
        quota_page = self.page == "quota" and self.bubble_start[2]
        self.next_account_peek = now + (0.25 if quota_page else 2)
        current = self.account.refresh()
        if current != self.account_reading:
            self.account_reading = current
            self.dirty = True
            if quota_page:
                self.bubble_layer = None
                self.expiry = now + 8

    def next_page(self):
        if self.page == "quota":
            self.show_quote()
        elif self.page == "history" and self.history_index + 1 < len(self.history_records):
            self.history_index += 1
            self.show_history_card()
        else:
            self.close_page()

    def show_history(self):
        self.history_index, self.history_records = -1, []
        try:
            totals, self.history_records, capped = history_overview(server.STATE_DIR)
        except (OSError, ValueError, sqlite3.Error):
            self.show_lines("history", [("暂时无法读取用量记录", "text")], 8)
            return
        lines = [("本机用量记录", "text")]
        for key, label in (("today", "今日"), ("week", "近 7 天")):
            total = totals[key]
            count = f"{total['tokens']:,} Tokens" if total["readings"] else "暂无 Token 读数"
            lines.extend([(f"{label}　{count}", "text"),
                          (f"有读数 {total['readings']:,} 轮 / 已记录 {total['turns']:,} 轮", "hint")])
        if capped:
            lines.append((f"已达 {RETAIN:,} 轮留存上限，较早记录可能不全", "hint"))
        lines.append((f"点气泡看最近 {len(self.history_records)} 轮" if self.history_records
                      else "还没有已记录的回合 · 点气泡收起", "hint"))
        self.show_lines("history", lines, 22)

    def show_history_card(self):
        row = self.history_records[self.history_index]
        event = row["event"]
        stamp = server.instant(event["at"]).astimezone().strftime("%m-%d %H:%M")
        state = "已完成" if event["kind"] == "success" else "未完成"
        lines = turn_lines(event, f"{stamp}　{state} · {row['sessionId'][:6]}")
        number, total = self.history_index + 1, len(self.history_records)
        lines.append((f"{number} / {total}　" + ("点气泡看上一轮" if number < total else "点气泡收起"), "hint"))
        self.show_lines("history", lines, 22)

    def show_menu(self):
        self.show_lines("menu", [], 20)

    def click_action(self, action):
        if action in ("pet-", "pet+", "ring-", "ring+"):
            step = 20 if action.startswith("pet") else 8
            self.resize_companion(action[:-1], step if action.endswith("+") else -step)
        elif action == "show-ring":
            self.resize_companion("toggle", 0)
        elif action == "history":
            self.show_history()
        elif action == "mute":
            self.muted = not self.muted
            if self.muted:
                chime("cancel")
            self.persist()
            self.show_menu()
        elif action == "hide":
            self.running = False
        elif action == "advance":
            self.next_page()
        elif action != "noop":
            self.close_page()

    def hit(self, x, y):
        for rect, action in self.actions:
            if rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]:
                return action
        return "face"

    def poll(self, now):
        self.next_poll = now + 1.15
        try:
            ids = {m[1] for path in server.STATE_DIR.iterdir()
                   if (m := server.SNAPSHOT_NAME.fullmatch(path.name))}
        except OSError:
            ids = set()
        selected = visible_session(self.d, self.root, self.active_atom, ids)
        if self.session_filter and selected != self.session_filter:
            selected = ""
        wall = time.time()
        # The bridge can write its first snapshot a few ticks before Desktop
        # draws its band. Keep this short opportunity only while the foreground
        # is unresolved or matches; never carry a background reply into a tab.
        if self.previous_ids is not None:
            for sid in ids - self.previous_ids - self.paired_before:
                if not selected or sid == selected:
                    self.new_candidates[sid] = self.last_scan_at
        self.new_candidates = {sid: since for sid, since in self.new_candidates.items()
                               if sid in ids and wall - since <= 12 and (not selected or selected == sid)}
        self.previous_ids, self.last_scan_at = ids, wall
        if selected != self.session:
            self.session = selected
            self.first_pair_since = self.new_candidates.pop(selected, None)
            if selected:
                if selected in self.paired_before:
                    self.first_pair_since = None
                self.paired_before.add(selected)
            self.baseline = False
            if self.page == "event":
                self.close_page()
                self.portrait.set_face("idle", now)
                self.reset_face = 0
            log("paired-foreground" if selected else "unpaired")
        if not selected:
            return
        try:
            value = server.get_status(selected)
        except (OSError, ValueError):
            self.baseline = False
            return
        event = value.get("lastEvent")
        if event and (selected, event["id"]) not in self.handled_events:
            at = server.instant(event["at"]).timestamp()
            fresh = (self.first_pair_since is not None and wall - self.first_pair_since <= 12
                     and self.first_pair_since <= at <= wall + 1)
            if self.baseline or fresh:
                success = event["kind"] == "success"
                self.portrait.set_face("happy" if success else "cry", now)
                duration = 9 if success else 10
                self.reset_face = now + duration
                heading = "这轮回复完成啦。" if success else "这轮没能完成，去会话里看看吧。"
                self.show_lines("event", turn_lines(event, heading), duration)
                self.sound(event["kind"])
                log("event-" + event["kind"])
            self.handled_events.append((selected, event["id"]))
        self.first_pair_since = None
        self.baseline = True

    def compression(self, now):
        if self.squeeze_at is None:
            return 0
        if self.release_at is not None and now >= self.release_at:
            progress = min(1, (now - self.release_at) / 0.15)
            if progress >= 1:
                self.squeeze_at = self.release_at = None
            value = 1 - progress * progress * (3 - 2 * progress)
        else:
            progress = min(1, max(0, (now - self.squeeze_at) / 0.075))
            value = progress * progress * (3 - 2 * progress)
        return round(20 * value)

    def draw(self, now):
        face = self.portrait.frame(now)
        # The original artwork looks left. Mirror only on the left half so her
        # gaze always points toward the center of the Claude Desktop picture.
        mirrored = self.x + self.face_at[0] + self.face_width / 2 < self.screen_size[0] / 2
        compression = self.compression(now)
        progress = self.bubble_progress(now) if self.page else 0
        if self.page and not self.bubble_start[2] and progress == 0:
            self.close_page(immediate=True)
        bubble_step = round(30 * (progress * progress * (3 - 2 * progress)))
        pose = (mirrored, compression, bubble_step)
        if face is self.last_image and pose == self.last_pose and not self.dirty:
            return
        self.last_image, self.last_pose, self.dirty = face, pose, False
        frame = Image.new("RGBA", (self.width, self.height))
        face_x, face_y = self.face_at
        if mirrored:
            face = face.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        if compression:
            strength = compression / 20
            new_size = (round(face.width * (1 + 0.04 * strength)), round(face.height * (1 - 0.08 * strength)))
            face_x += (face.width - new_size[0]) // 2
            face_y += face.height - new_size[1]
            face = face.resize(new_size, Image.Resampling.LANCZOS)
        frame.alpha_composite(face, (face_x, face_y))
        self.actions = []
        windows = self.windows()
        if windows and self.show_ring and self.page not in ("quota", "menu", "history"):
            ring = self.quota_ring(windows, self.ring_size, compact=True)
            frame.alpha_composite(ring, (self.face_at[0] + self.face_width + 5, self.height - ring.height))
        if self.page and bubble_step:
            self.draw_animated_bubble(frame, bubble_step / 30)
        mask = frame.getchannel("A").point(THRESHOLD)
        pixels = frame.convert("RGB").tobytes("raw", "BGRX")
        self.upload_frame(pixels)
        self.window.change_attributes(background_pixmap=self.buffer)
        if self.last_mask is None or mask.tobytes() != self.last_mask:
            self.last_mask = mask.tobytes()
            rects = mask_rectangles(mask)
            for kind in (shape.SK.Bounding, shape.SK.Input):
                self.window.shape_rectangles(shape.SO.Set, kind, X.Unsorted, 0, 0, rects)
        self.has_frame = True
        self.paint()

    def quota_ring(self, windows, size, compact=False):
        readings = tuple((key, self.account_reading[key]["remainingPercent"])
                         for key in ("sevenDay", "fiveHour") if key in windows)
        cache_key = (size, readings, compact)
        if cache_key in self.rings:
            return self.rings[cache_key]
        tile = Image.new("RGBA", (216, 216))
        draw = ImageDraw.Draw(tile)
        draw.ellipse((2, 2, 213, 213), fill=PAPER)
        width, pitch = (10, 14) if compact else (14, 17)
        for index, (key, pct) in enumerate(readings):
            inset = 5 + index * pitch
            bounds = (inset, inset, 215 - inset, 215 - inset)
            color = quota_color(pct)
            draw.ellipse(bounds, outline=QUOTA_TRACK, width=width)
            if pct >= 100:
                draw.ellipse(bounds, outline=color, width=width)
            elif pct > 0:
                draw.arc(bounds, -90, -90 + 3.6 * pct, fill=color, width=width)
        if not compact:
            draw.text((108, 105), "额度", font=self.ring_value, fill=INK, anchor="mm")
        else:
            # The weekly arc surrounds the 5h arc. Text uses reading order
            # independently, with 5h first and a centered row for a lone meter.
            rows = [("5h" if key == "fiveHour" else "周", f"{pct:g}%", pct)
                    for key, pct in reversed(readings)]
            tag = self.ring_label.font_variant(size=31)
            value = self.ring_value
            room = 138 if len(rows) == 2 else 174
            while any(tag.getlength(label) + 5 + value.getlength(number) > room for label, number, _ in rows):
                value = value.font_variant(size=value.size - 1)
            for (label, number, pct), y in zip(rows, (87, 129) if len(rows) == 2 else (108,)):
                tag_width = tag.getlength(label)
                x = (216 - tag_width - 5 - value.getlength(number)) / 2
                for word, font, left, color in ((label, tag, x, INK),
                        (number, value, x + tag_width + 5,
                         "#a12c27" if pct <= 10 else "#83600b" if pct <= 30 else "#185ba1")):
                    _, top, _, bottom = font.getbbox(word)
                    draw.text((left, y - (top + bottom) / 2), word, font=font, fill=color)
        if len(self.rings) >= 12:
            self.rings.clear()
        self.rings[cache_key] = tile.resize((size, size), Image.Resampling.LANCZOS)
        return self.rings[cache_key]

    def draw_animated_bubble(self, frame, t):
        # Xvnc has no alpha compositor. Scaling and lifting the shaped layer
        # animates its actual contour while preserving click-through around it.
        if self.bubble_layer is None:
            layer = Image.new("RGBA", (self.width, self.face_at[1]))
            self.draw_bubble(layer)
            self.bubble_actions = self.actions
            self.bubble_layer = layer
        scale = 0.05 + 0.95 * t
        w, h = round(self.width * scale), round(self.face_at[1] * scale)
        x, y = (self.width - w) // 2, self.face_at[1] - h + round(8 * (1 - t))
        sprite = self.bubble_layer
        if sprite.size != (w, h):
            sprite = sprite.resize((w, h), Image.Resampling.LANCZOS)
        frame.alpha_composite(sprite, (x, y))
        self.actions = [((x + a*scale, y + b*scale, x + c*scale, y + d*scale), action)
                        for (a,b,c,d), action in self.bubble_actions]

    def draw_quota_card(self, frame, brush, left, right, bottom):
        windows = self.windows()
        top = bottom - (158 if windows else 84)
        brush.rounded_rectangle((left, top, right, bottom), 22, fill=PAPER, outline=EDGE, width=2)
        brush.text((left + 16, top + 23), "额度", font=self.font, fill=INK, anchor="lm")
        if windows:
            stamp = server.instant(self.account_reading.get("quotaAt"))
            if stamp:
                brush.text((right - 16, top + 23), stamp.astimezone().strftime("%H:%M 更新"),
                           font=self.small, fill=MUTED, anchor="rm")
            brush.line((left+16, top+42, right-16, top+42), fill="#e6d4c9", width=1)
            ring = self.quota_ring(windows, 96)
            frame.alpha_composite(ring, (left + 14, top + 50))
            for i, key in enumerate(windows):
                data = self.account_reading[key]
                row = top + (67 + i * 48 if len(windows) == 2 else 90)
                x = left + 127
                color = quota_color(data["remainingPercent"])
                brush.ellipse((x, row-4, x+8, row+4), fill=color)
                label = "本周" if key == "sevenDay" else "5 小时"
                brush.text((x+15, row), label,
                           font=self.font, fill=INK, anchor="lm")
                brush.text((right-16, row), f'{data["remainingPercent"]:g}%', font=self.large,
                           fill=color, anchor="rm")
                reset = server.instant(data.get("resetsAt"))
                if reset:
                    brush.text((x+15, row+21), reset.astimezone().strftime("%m-%d %H:%M 重置"),
                               font=self.small, fill=MUTED, anchor="lm")
        else:
            brush.text((left+16, top+55), "桌面账号额度暂未返回", font=self.font, fill=MUTED, anchor="lm")
        self.actions.append(((left, top, right, bottom), "advance"))
        self.bubble_tail(brush, left, bottom)

    def bubble_tail(self, brush, left, bottom):
        cx = self.face_at[0] + self.face_width // 2 - 25
        brush.ellipse((cx-10, bottom+4, cx+5, bottom+15), fill=PAPER, outline=EDGE, width=2)
        brush.ellipse((cx+6, bottom+18, cx+14, bottom+25), fill=PAPER, outline=EDGE, width=1)

    def draw_settings(self, brush, left, right, bottom):
        top = bottom - 201
        brush.rounded_rectangle((left, top, right, bottom), 19, fill=PAPER, outline=EDGE, width=2)
        brush.text((left+16, top+19), "小克设置", font=self.font, fill=INK, anchor="lm")
        brush.line((left+14, top+37, right-14, top+37), fill="#e4d3c9")
        for label, key, val, y in (("人物大小", "pet", self.face_width, top+58),
                                   ("额度环大小", "ring", self.ring_size, top+124)):
            brush.text((left+16, y), label, font=self.font, fill=INK, anchor="lm")
            brush.text((right-78, y), f"{val} px", font=self.small, fill=INK, anchor="mm")
            for mark, suffix, cx in (("−", "-", right-127), ("+", "+", right-27)):
                brush.rounded_rectangle((cx-16, y-13, cx+16, y+13), 8, fill="#f3e6dc")
                brush.text((cx, y), mark, font=self.font, fill=INK, anchor="mm")
                self.actions.append(((cx-17, y-15, cx+17, y+15), key+suffix))
        y = top+91
        brush.text((left+16, y), "在人物右侧显示额度", font=self.font, fill=INK, anchor="lm")
        brush.rounded_rectangle((right-64, y-11, right-13, y+11), 11,
                                fill=QUOTA_BLUE if self.show_ring else "#776f69")
        brush.text((right-39, y), "开启" if self.show_ring else "关闭", font=self.small,
                   fill="white", anchor="mm")
        self.actions.append(((left+8, y-15, right-8, y+15), "show-ring"))
        y = top+173
        brush.line((left+14, y-24, right-14, y-24), fill="#e4d3c9")
        for i, (label, action) in enumerate((("用量记录", "history"), ("开声音" if self.muted else "静音", "mute"),
                                             ("隐藏挂件", "hide"))):
            stride = (right-left-20)//3
            x = left+10+i*stride
            brush.text((x+stride/2, y), label, font=self.font, fill=INK, anchor="mm")
            self.actions.append(((x, y-18, x+stride-1, y+18), action))
        self.actions.append(((left, top, right, bottom), "noop"))
        self.bubble_tail(brush, left, bottom)

    def draw_bubble(self, frame):
        brush = ImageDraw.Draw(frame)
        left, right = 6, self.width - 7
        bottom = self.face_at[1] - 30
        if self.page == "quota":
            self.draw_quota_card(frame, brush, left, right, bottom)
            return
        if self.page == "menu":
            self.draw_settings(brush, left, right, bottom)
            return
        drawn = []
        for text, style in self.lines:
            font = self.small if style == "hint" else self.font if style == "text" else self.large
            color = {"hint": MUTED, "warning": "#965600", "low": "#af3028"}.get(style, INK)
            for row in linewrap(text, font, right - left - 32):
                drawn.append((row, font, color, font.size + 6))
        top = bottom - sum(row[3] for row in drawn) - 18
        brush.rounded_rectangle((left, top, right, bottom), 18, fill=PAPER,
                                outline="#bb5281" if self.effect == "full" else EDGE, width=2)
        self.bubble_tail(brush, left, bottom)
        self.actions.append(((left, top, right, bottom), "advance"))
        colors = ["#82355a", "#94521a", "#1f7049", "#3553a0"]
        y = top + 9
        for row, font, color, height in drawn:
            if self.effect and font is self.font:
                x = left + 15
                for i, char in enumerate(row):
                    brush.text((x, y + height / 2), char, font=font, fill=colors[i % len(colors)], anchor="lm")
                    x += font.getlength(char)
            else:
                brush.text((left + 15, y + height / 2), row, font=font, fill=color, anchor="lm")
            y += height

    def upload_frame(self, pixels):
        # Fill the entire server-side pixmap first. X Shape exposes fresh
        # strips during squeezes; those also use the finished frame as backing.
        stride = self.width * 4
        rows = max(1, min(60000, self.d.display.info.max_request_length * 4 - 64) // stride)
        for y in range(0, self.height, rows):
            count = min(rows, self.height - y)
            self.buffer.put_image(self.gc, 0, y, self.width, count, X.ZPixmap, 24, 0,
                                  pixels[y * stride:(y + count) * stride])

    def paint(self):
        if not self.has_frame or not self.visible:
            return
        self.window.copy_area(self.gc, self.buffer, 0, 0, self.width, self.height, 0, 0)
        self.d.flush()

    def handle(self, e, now):
        if e.type == X.PropertyNotify and e.atom == self.active_atom:
            self.update_visibility()
        elif e.type == X.ConfigureNotify and e.window.id == self.root.id:
            self.screen_size = (e.width, e.height)
            self.x, self.y = self.clamp(*(self.position or (12, e.height - self.height - 45)))
            self.window.configure(x=self.x, y=self.y)
        elif e.type == X.Expose and e.count == 0:
            self.paint()
        elif e.type == X.ButtonPress and self.visible:
            if e.detail == 3:
                self.pending_click = self.last_click = 0
                self.close_page() if self.page == "menu" else self.show_menu()
            elif e.detail == 1:
                self.press = (e.root_x, e.root_y, self.x, self.y, self.hit(e.event_x, e.event_y))
                self.dragged = False
                if self.press[4] == "face":
                    self.sound("press")
                    self.squeeze_at, self.release_at = now, None
        elif e.type == X.MotionNotify and self.visible:
            if self.press and self.press[4] == "face":
                px, py, ox, oy, _ = self.press
                dx, dy = e.root_x - px, e.root_y - py
                if self.dragged or abs(dx) + abs(dy) >= 5:
                    if not self.dragged:
                        chime("cancel")
                    self.dragged = True
                    self.pending_click = self.last_click = 0
                    self.x, self.y = self.clamp(ox + dx, oy + dy)
                    self.window.configure(x=self.x, y=self.y)
            self.revisiting = self.hit(e.event_x, e.event_y) != "face"
        elif e.type == X.LeaveNotify:
            if self.revisiting:
                self.expiry = max(self.expiry, now + 2)
            self.revisiting = False
        elif e.type == X.ButtonRelease and e.detail == 1 and self.press:
            _, _, _, _, action = self.press
            self.press = None
            if action == "face" and self.squeeze_at is not None:
                self.release_at = max(self.squeeze_at + 0.075, now)
                if not self.dragged:
                    self.sound("release")
            if self.dragged:
                self.position = (self.x, self.y)
                self.persist()
            elif action != "face":
                self.click_action(action)
            elif self.last_click and now - self.last_click <= 0.29:
                self.last_click = self.pending_click = 0
                self.show_quote(playful=True)
            else:
                self.last_click = now
                self.pending_click = now + 0.29

    def run(self):
        while self.running:
            now = time.monotonic()
            while self.d.pending_events():
                self.handle(self.d.next_event(), now)
            if self.visible:
                if now >= self.next_poll:
                    self.poll(now)
                if self.pending_click and now >= self.pending_click:
                    self.pending_click = 0
                    self.open_quota()
                if now >= self.next_account_peek:
                    self.poll_account(now)
                if self.expiry and now >= self.expiry and not self.revisiting:
                    self.close_page()
                if self.reset_face and now >= self.reset_face:
                    self.reset_face = 0
                    self.portrait.set_face("idle", now)
                self.draw(now)
            self.d.flush()
            select.select([self.d.fileno()], [], [], 0.02 if self.visible else 0.5)
        self.window.unmap()
        self.retain_client_pixels(None)
        self.d.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--desktop-id", default="default", type=str)
    parser.add_argument("--session", type=str)
    parser.add_argument("--size", default=210, type=int)
    args = parser.parse_args()
    if not re.fullmatch(r"[\w-]{1,64}", args.desktop_id) or not 110 <= args.size <= 360:
        parser.error("invalid desktop identifier or portrait size (110–360)")
    if args.session and not server.SESSION_ID.fullmatch(args.session):
        parser.error("invalid session identifier")
    companion = Companion(args)
    def stop(_signum, _frame):
        companion.running = False
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    companion.run()


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, error.DisplayError, error.ConnectionClosedError) as exc:
        log("unavailable-" + type(exc).__name__)
        sys.exit(1)
