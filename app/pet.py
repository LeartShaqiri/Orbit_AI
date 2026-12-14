"""ORBIT desktop pet: a pixel sprite that roams the desktop, follows the cursor, chatters, and opens a quick-ask panel."""
from __future__ import annotations

import logging
import math
import random
import re
import threading
import time
import winsound
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QPoint, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFont, QGuiApplication, QImage, QPainter, QPixmap
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QTextBrowser, QVBoxLayout, QWidget,
)

from agent.state import AgentEvent, EventType
from app import theme
from app.persona import CHATTER, GREETINGS
from app.skills import Skills, type_text
from app.apps import is_mute, is_sleep, is_wake_up, warm_apps
from app.chat import QuickChat, is_task
from app.mascot import STATE_COLOR, STATE_SPEED
from app.voice import Listener, Speaker, ptt_down

log = logging.getLogger(__name__)

# ---------------------------------------------------------------- sprite
LW, LH, SCALE = 48, 52, 2            # logical pixels and screen pixels per logical pixel
CX, CY, BODY_R = 24.0, 36.0, 12.5
RING_RX, RING_RY, RING_TILT = 22.5, 6.5, math.radians(-20)
PHASE_STEPS = 48

OUTLINE = QColor("#211C38")
SHADES = [(0.95, QColor("#FFFFFF")), (0.78, QColor("#F3F1FC")), (0.55, QColor("#DEDAF2")),
          (0.30, QColor("#BCB5E0")), (-9.0, QColor("#958CC4"))]
RIM = QColor("#F0A690")              # warm light reflected from the ring
RING_LIGHT, RING_FRONT, RING_DEEP = QColor("#FFC08A"), QColor(theme.ACCENT), QColor("#D9481F")
RING_BACK = QColor("#8C3A35")
EYE, GLINT = QColor("#221C3A"), QColor("#FFFFFF")
CHEEK, TONGUE = QColor("#FF9FA8"), QColor("#FF7A86")
BUBBLE, DIM = QColor("#F6F5FD"), QColor("#B4AED0")
ZED = QColor("#C4D4FF")

_cache: dict[tuple, QPixmap] = {}


def _ring_point(cy: float, a: float) -> tuple[int, int]:
    x, y = RING_RX * math.cos(a), RING_RY * math.sin(a)
    return (int(math.floor(CX + x * math.cos(RING_TILT) - y * math.sin(RING_TILT))),
            int(math.floor(cy + x * math.sin(RING_TILT) + y * math.cos(RING_TILT))))


def render_sprite(state: str, step: int, look: tuple[int, int], blink: bool, mouth: int,
                  icon: str | None, icon_frame: int, bob: int) -> QPixmap:
    key = (state, step, look, blink, mouth, icon, icon_frame if icon else 0, bob)
    hit = _cache.get(key)
    if hit is not None:
        return hit
    if len(_cache) > 600:
        _cache.clear()

    px: dict[tuple[int, int], QColor] = {}

    def put(x: int, y: int, c: QColor) -> None:
        if 0 <= x < LW and 0 <= y < LH:
            px[(x, y)] = c

    def block(x: int, y: int, rows: tuple[str, ...], colors: dict[str, QColor]) -> None:
        for dy, row in enumerate(rows):
            for dx, ch in enumerate(row):
                if ch in colors:
                    put(x + dx, y + dy, colors[ch])

    cy = CY + bob
    phase = step / PHASE_STEPS * math.tau
    sat_x, sat_y = _ring_point(cy, phase)
    sat_back = math.sin(phase) < 0
    sat_color = QColor(STATE_COLOR.get(state, theme.ACCENT))

    def satellite() -> None:
        block(sat_x - 2, sat_y - 2, (".ooo.", "owwoo", "owooo", "ooooo", ".ooo."),
              {"o": sat_color, "w": GLINT})

    def ring(back: bool) -> None:
        for i in range(260):
            a = i / 260 * math.tau
            if (math.sin(a) < 0) != back:
                continue
            x, y = _ring_point(cy, a)
            if back:
                put(x, y, RING_BACK)
            else:
                put(x, y, RING_LIGHT if math.cos(a) < -0.2 else RING_FRONT)
                put(x, y + 1, RING_DEEP)

    ring(back=True)
    if sat_back:
        satellite()

    # body: a shaded sphere lit from the upper left
    for y in range(int(cy - BODY_R) - 1, int(cy + BODY_R) + 2):
        for x in range(int(CX - BODY_R) - 1, int(CX + BODY_R) + 2):
            nx, ny = (x + 0.5 - CX) / BODY_R, (y + 0.5 - cy) / BODY_R
            d = nx * nx + ny * ny
            if d > 1.0:
                continue
            light = -0.48 * nx - 0.60 * ny + 0.64 * math.sqrt(1.0 - d)
            color = next(c for limit, c in SHADES if light > limit)
            if d > 0.78 and nx + ny > 0.75:
                color = RIM
            put(x, y, color)
    block(int(CX) - 8, int(cy) - 10, (".ww", "w..", "w.."), {"w": GLINT})

    lx, ly = look
    ey = int(cy) - 5 + ly
    for ex in (int(CX) - 7 + lx, int(CX) + 3 + lx):
        if icon == "sleep":
            block(ex - 1, ey + 3, ("e....e", ".eeee."), {"e": EYE})
        elif blink:
            block(ex, ey + 3, ("eeee",), {"e": EYE})
        else:
            block(ex, ey, (".ee.", "wwee", "wwee", "eeee", "eeee", ".ew."), {"e": EYE, "w": GLINT})
    block(int(CX) - 10 + lx, int(cy) + 1 + ly, (".cc", "cc."), {"c": CHEEK})
    block(int(CX) + 7 + lx, int(cy) + 1 + ly, ("cc.", ".cc"), {"c": CHEEK})

    mx, my = int(CX) - 2 + lx, int(cy) + 2 + ly
    if mouth == 2:
        block(mx, my, ("eeee", "ette", ".tt."), {"e": EYE, "t": TONGUE})
    elif mouth == 1:
        block(mx, my, ("eeee", ".ee."), {"e": EYE})
    elif icon == "sleep":
        block(mx + 1, my + 1, ("ee", "ee"), {"e": EYE})
    else:
        block(mx, my, ("e..e", ".ee."), {"e": EYE})

    ring(back=False)
    if not sat_back:
        satellite()

    if icon == "sleep":
        shown = 1 + (icon_frame // 3) % 3
        zeds = ((28, 17, ("zzzz", "..z.", ".z..", "zzzz")),
                (33, 9, ("zzzzz", "...z.", "..z..", ".z...", "zzzzz")),
                (39, 1, ("zzzzzzz", ".....z.", "....z..", "...z...", "..z....", ".z.....", "zzzzzzz")))
        for x, y, rows in zeds[:shown]:
            block(x, y, rows, {"z": ZED})
    elif icon:
        for y in range(2, 15):
            for x in range(27, 47):
                corner = min(x - 27, 46 - x) + min(y - 2, 14 - y)
                if corner >= 2:
                    put(x, y, BUBBLE)
        block(29, 15, ("bbb", "bb.", "b.."), {"b": BUBBLE})
        if icon in ("think", "chat"):
            for i, x in enumerate((30, 36, 42)):
                on = icon == "chat" or icon_frame % 3 == i
                block(x, 7, (".d.", "ddd", ".d."), {"d": EYE if on else DIM})
        elif icon == "listen":
            for k, x in enumerate((30, 34, 38, 42)):
                h = 3 + ((icon_frame * 2 + k * 4) % 7)
                for y in range(8 - h // 2, 8 - h // 2 + h):
                    put(x, y, RING_FRONT)
                    put(x + 1, y, RING_FRONT)

    filled = set(px)
    for (x, y) in filled:
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            n = (x + dx, y + dy)
            if n not in filled and 0 <= n[0] < LW and 0 <= n[1] < LH:
                px[n] = OUTLINE

    img = QImage(LW, LH, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    for (x, y), c in px.items():
        img.setPixelColor(x, y, c)
    pm = QPixmap.fromImage(img).scaled(LW * SCALE, LH * SCALE, Qt.AspectRatioMode.IgnoreAspectRatio,
                                       Qt.TransformationMode.FastTransformation)
    _cache[key] = pm
    return pm


# ---------------------------------------------------------------- text helpers
def speakable(text: str, limit: int = 320) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"[`*_#>|]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > 80 else cut.rstrip() + "..."


def short(text: str, limit: int = 200) -> str:
    return speakable(text, limit)


# ---------------------------------------------------------------- pet window
class PetWindow(QWidget):
    clicked = Signal()
    context_requested = Signal(QPoint)
    moved = Signal()

    def __init__(self) -> None:
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus |
                         Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setFixedSize(LW * SCALE, LH * SCALE)
        self.setWindowTitle("ORBIT")
        self.setMouseTracking(True)

        self.wander_enabled = True
        self.follow_forced = False
        self.follow_enabled = True
        self.state = "idle"
        self.icon: str | None = None
        self.talking = False
        self.frozen = False            # stays put while talking/listening
        self.sleeping = False

        self._pm: QPixmap | None = None
        self._key: tuple | None = None
        self._phase = 0.6
        self._t0 = time.monotonic()
        self._last = self._t0
        self._icon_t = 0.0
        self._next_blink = self._t0 + random.uniform(2, 5)
        self._blink_until = 0.0

        area = (QGuiApplication.primaryScreen().availableGeometry())
        self._px = float(area.right() - self.width() - 60)
        self._py = float(area.bottom() - self.height() - 40)
        self._vx = self._vy = 0.0
        self.mode = "rest"
        self._mode_until = self._t0 + random.uniform(1.5, 3)
        self._target: tuple[float, float] | None = None

        self._press: QPoint | None = None
        self._press_origin: QPoint | None = None
        self._dragging = False

        self.move(int(self._px), int(self._py))
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)

    # ----- external controls
    def set_state(self, state: str) -> None:
        self.state = state

    def set_icon(self, icon: str | None) -> None:
        self.icon = icon

    def set_talking(self, on: bool) -> None:
        self.talking = on

    def freeze(self, on: bool) -> None:
        self.frozen = on
        if on:
            self.mode = "rest"
            self._target = None

    def sleep(self) -> None:
        """Tuck into the nearest bottom corner and doze."""
        cx, cy = self._center()
        r = self._screen_rect_for(cx, cy)
        x = r.left() + 6 if cx < r.center().x() else r.right() - self.width() - 6
        self.sleeping, self.mode = True, "sleep"
        self._target = (float(x), float(r.bottom() - self.height() - 2))

    def go_to(self, place: str) -> None:
        """Fly to a named part of the screen (or the cursor) and linger there."""
        cx, cy = self._center()
        r = self._screen_rect_for(cx, cy)
        x, y = self._px, self._py
        left, right = r.left() + 10, r.right() - self.width() - 10
        top, bottom = r.top() + 6, r.bottom() - self.height() - 6
        if place == "cursor":
            c = QCursor.pos()
            x, y = self._clamp(c.x() + 30, c.y() - self.height() / 2)
        elif place == "away":
            x = left if cx > r.center().x() else right
        else:
            if "top" in place or place == "up":
                y = top
            if "bottom" in place or place == "down":
                y = bottom
            if "left" in place:
                x = left
            if "right" in place:
                x = right
            if place in ("middle", "center", "centre"):
                x, y = (left + right) / 2, (top + bottom) / 2
        self.sleeping, self.mode, self._target = False, "wander", (float(x), float(y))
        self._mode_until = time.monotonic() + 45

    def wake_up(self) -> None:
        self.sleeping, self.mode, self._target = False, "rest", None
        self._mode_until = time.monotonic() + 0.8

    # ----- geometry
    def _center(self) -> tuple[float, float]:
        return self._px + self.width() / 2, self._py + self.height() / 2

    @staticmethod
    def _screen_rect_for(cx: float, cy: float) -> QRect:
        p = QPoint(int(cx), int(cy))
        screen = QGuiApplication.screenAt(p)
        if screen is not None:
            return screen.availableGeometry()
        best, best_d = None, 1e18
        for s in QGuiApplication.screens():
            g = s.availableGeometry()
            dx = max(g.left() - p.x(), 0, p.x() - g.right())
            dy = max(g.top() - p.y(), 0, p.y() - g.bottom())
            if dx * dx + dy * dy < best_d:
                best, best_d = g, dx * dx + dy * dy
        return best or QGuiApplication.primaryScreen().availableGeometry()

    def _clamp(self, x: float, y: float) -> tuple[float, float]:
        w, h = self.width(), self.height()
        r = self._screen_rect_for(x + w / 2, y + h / 2)
        return (min(max(x, r.left()), r.right() - w + 1), min(max(y, r.top()), r.bottom() - h + 1))

    # ----- behaviour
    def _pick_mode(self, now: float, cursor: QPoint) -> None:
        roll = random.random()
        cx, cy = self._center()
        near_cursor = math.hypot(cursor.x() - cx, cursor.y() - cy) < 900
        if self.follow_forced and self.follow_enabled:
            self.mode, self._mode_until = "follow", now + 1e9
        elif self.wander_enabled and roll < 0.55:
            r = self._screen_rect_for(cx, cy)
            tx = random.uniform(r.left() + 20, r.right() - self.width() - 20)
            ty = random.uniform(r.top() + 20, r.bottom() - self.height() - 20)
            self.mode, self._target = "wander", (tx, ty)
            self._mode_until = now + 14
        elif self.follow_enabled and near_cursor and roll < 0.8:
            self.mode, self._mode_until = "follow", now + random.uniform(7, 14)
        else:
            self.mode, self._target = "rest", None
            self._mode_until = now + random.uniform(3, 8)

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(now - self._last, 0.1)
        self._last = now
        cursor = QCursor.pos()
        cx, cy = self._center()

        if self.sleeping:
            if self.mode != "drag":
                self.mode = "sleep"
        else:
            if self.follow_forced and self.follow_enabled and not self.frozen and self.mode != "drag":
                self.mode = "follow"
            if self.mode != "drag" and not self.frozen and now >= self._mode_until:
                self._pick_mode(now, cursor)
            if self.frozen and self.mode not in ("rest", "drag"):
                self.mode = "rest"

        want_vx = want_vy = 0.0
        speed_cap = 0.0
        if self.mode == "wander" and self._target:
            dx, dy = self._target[0] - self._px, self._target[1] - self._py
            d = math.hypot(dx, dy)
            if d < 6:
                linger = self._mode_until if self._mode_until - now > 20 else 0      # sent here: stay a while
                self.mode, self._target = "rest", None
                self._mode_until = max(linger, now + random.uniform(3, 8))
            else:
                speed_cap = 120.0
                s = min(speed_cap, d * 2.2)
                want_vx, want_vy = dx / d * s, dy / d * s
        elif self.mode == "sleep" and self._target:
            dx, dy = self._target[0] - self._px, self._target[1] - self._py
            d = math.hypot(dx, dy)
            if d < 4:
                self._target = None
            else:
                speed_cap = 320.0
                s = min(speed_cap, d * 2.5)
                want_vx, want_vy = dx / d * s, dy / d * s
        elif self.mode == "follow":
            vx, vy = cx - cursor.x(), cy - cursor.y()
            d = math.hypot(vx, vy) or 1.0
            if d > 150 or d < 60:
                ux, uy = vx / d, vy / d
                tx, ty = cursor.x() + ux * 95 - self.width() / 2, cursor.y() + uy * 95 - self.height() / 2
                dx, dy = tx - self._px, ty - self._py
                dd = math.hypot(dx, dy)
                if dd > 4:
                    speed_cap = 240.0
                    s = min(speed_cap, dd * 3.0)
                    want_vx, want_vy = dx / dd * s, dy / dd * s

        k = min(1.0, dt * 6.0)
        self._vx += (want_vx - self._vx) * k
        self._vy += (want_vy - self._vy) * k
        moving = math.hypot(self._vx, self._vy) > 3
        if moving and self.mode != "drag":
            nx, ny = self._clamp(self._px + self._vx * dt, self._py + self._vy * dt)
            self._px, self._py = nx, ny
            ix, iy = int(round(nx)), int(round(ny))
            if (ix, iy) != (self.x(), self.y()):
                self.move(ix, iy)
                self.moved.emit()

        # animation
        speed = STATE_SPEED.get(self.state, 0.6)
        self._phase = (self._phase + dt * max(speed, 0.35)) % math.tau
        step = int(self._phase / math.tau * PHASE_STEPS) % PHASE_STEPS
        if now >= self._next_blink:
            self._blink_until = now + 0.13
            self._next_blink = now + random.uniform(2.2, 5.5)
        blink = now < self._blink_until
        dozing = self.sleeping and self._target is None and self.mode != "drag"
        icon = self.icon or ("sleep" if dozing else None)
        if abs(self._vx) > 20 or abs(self._vy) > 20:
            look = (int(math.copysign(1, self._vx)) if abs(self._vx) > 20 else 0,
                    int(math.copysign(1, self._vy)) if abs(self._vy) > 20 else 0)
        else:
            ddx, ddy = cursor.x() - cx, cursor.y() - cy
            look = (1 if ddx > 30 else -1 if ddx < -30 else 0, 1 if ddy > 30 else -1 if ddy < -30 else 0)
        mouth = (1 + int(now * 8) % 2) if self.talking else 0
        if dozing:
            look, blink = (0, 0), False
        bob = 0 if moving else int(round(math.sin((now - self._t0) * (1.1 if dozing else 2.0)) * 1.5))
        self._icon_t += dt
        icon_frame = int(self._icon_t * 5) if icon else 0

        key = (self.state, step, look, blink, mouth, icon, icon_frame, bob)
        if key != self._key:
            self._key = key
            self._pm = render_sprite(*key)
            self.update()

    # ----- painting
    def paintEvent(self, _e) -> None:
        if self._pm is None:
            return
        p = QPainter(self)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 55))
        p.drawEllipse(QRect(int(self.width() * 0.28), self.height() - 7, int(self.width() * 0.44), 5))
        p.drawPixmap(0, 0, self._pm)
        p.end()

    # ----- mouse
    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = e.globalPosition().toPoint()
            self._press_origin = QPoint(self.x(), self.y())
            self._dragging = False
        elif e.button() == Qt.MouseButton.RightButton:
            self.context_requested.emit(e.globalPosition().toPoint())

    def mouseMoveEvent(self, e) -> None:
        if self._press is None or not (e.buttons() & Qt.MouseButton.LeftButton):
            return
        delta = e.globalPosition().toPoint() - self._press
        if not self._dragging and abs(delta.x()) + abs(delta.y()) > 5:
            self._dragging = True
            self.mode = "drag"
            self._vx = self._vy = 0.0
        if self._dragging and self._press_origin is not None:
            self._px, self._py = self._press_origin.x() + delta.x(), self._press_origin.y() + delta.y()
            self.move(int(self._px), int(self._py))
            self.moved.emit()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        was_drag = self._dragging
        self._press = None
        self._dragging = False
        if was_drag:
            self._px, self._py = self._clamp(self._px, self._py)
            self.move(int(self._px), int(self._py))
            self.mode, self._mode_until = "rest", time.monotonic() + 4
            if self.sleeping:          # doze wherever it was put down
                self.mode, self._target = "sleep", None
            self.moved.emit()
        else:
            self.clicked.emit()


# ---------------------------------------------------------------- speech bubble
class BubbleWindow(QWidget):
    def __init__(self) -> None:
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus |
                         Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._text = ""
        self._font = QFont("Consolas", 10)
        self._hide = QTimer(self, singleShot=True)
        self._hide.timeout.connect(self.hide)

    def say(self, text: str, anchor: QRect, ms: int = 5000) -> None:
        self._text = text
        fm = self.fontMetrics()
        self.setFont(self._font)
        fm = self.fontMetrics()
        rect = fm.boundingRect(QRect(0, 0, 250, 1000), Qt.TextFlag.TextWordWrap, text)
        self.resize(rect.width() + 24, rect.height() + 22)
        self.place(anchor)
        self.show()
        self.raise_()
        self.update()
        self._hide.start(ms)

    def place(self, anchor: QRect) -> None:
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        x = anchor.center().x() - self.width() // 2
        y = anchor.top() - self.height() - 2
        if y < g.top():
            y = anchor.bottom() + 2
        x = min(max(x, g.left() + 4), g.right() - self.width() - 4)
        self.move(x, y)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(OUTLINE)
        p.drawRect(2, 0, w - 4, h)
        p.drawRect(0, 2, w, h - 4)
        p.setBrush(QColor(theme.SURFACE_2))
        p.drawRect(4, 2, w - 8, h - 4)
        p.drawRect(2, 4, w - 4, h - 8)
        p.setFont(self._font)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRect(12, 11, w - 24, h - 22), Qt.TextFlag.TextWordWrap, self._text)
        p.end()


# ---------------------------------------------------------------- quick-ask panel
class QuickPanel(QFrame):
    submitted = Signal(str)

    def __init__(self) -> None:
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint |
                         Qt.WindowType.WindowStaysOnTopHint)
        self.setObjectName("PetPanel")
        self.setFixedWidth(380)
        self.setStyleSheet(f"""
            #PetPanel {{ background:{theme.SURFACE}; border:1px solid {theme.BORDER_STRONG}; border-radius:10px; }}
            QLabel {{ color:{theme.TEXT_2}; font-size:11px; letter-spacing:1px; }}
            QTextBrowser {{ background:{theme.SURFACE_2}; color:{theme.TEXT}; border:1px solid {theme.BORDER};
                           border-radius:6px; padding:6px; }}
            QLineEdit {{ background:{theme.SURFACE_2}; color:{theme.TEXT}; border:1px solid {theme.BORDER_STRONG};
                        border-radius:6px; padding:8px; }}
            QLineEdit:focus {{ border-color:{theme.ACCENT}; }}
            QPushButton {{ background:transparent; color:{theme.TEXT_2}; border:none; padding:2px 6px; }}
            QPushButton:hover {{ color:{theme.TEXT}; }}
        """)
        v = QVBoxLayout(self)
        v.setContentsMargins(12, 10, 12, 12)
        head = QHBoxLayout()
        head.addWidget(QLabel("ORBIT"))
        head.addStretch(1)
        self.full_btn = QPushButton("Open window")
        close = QPushButton("✕")
        close.clicked.connect(self.hide)
        head.addWidget(self.full_btn)
        head.addWidget(close)
        v.addLayout(head)
        self.answer = QTextBrowser()
        self.answer.setOpenExternalLinks(True)
        self.answer.setMaximumHeight(260)
        self.answer.setVisible(False)
        v.addWidget(self.answer)
        self.input = QLineEdit()
        self.input.setPlaceholderText("Ask ORBIT…")
        self.input.returnPressed.connect(self._submit)
        v.addWidget(self.input)

    def _submit(self) -> None:
        text = self.input.text().strip()
        if text:
            self.input.clear()
            self.submitted.emit(text)

    def set_answer(self, text: str) -> None:
        self.answer.setVisible(bool(text))
        self.answer.setMarkdown(text)
        self.answer.verticalScrollBar().setValue(self.answer.verticalScrollBar().maximum())
        self.adjustSize()

    def set_busy(self, busy: bool) -> None:
        self.input.setEnabled(not busy)
        self.input.setPlaceholderText("Working…" if busy else "Ask ORBIT…")
        if not busy:
            self.input.setFocus()

    def open_near(self, anchor: QRect) -> None:
        self.adjustSize()
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        g = screen.availableGeometry()
        x = anchor.left() - self.width() - 8
        if x < g.left():
            x = anchor.right() + 8
        y = anchor.bottom() - self.height()
        x = min(max(x, g.left() + 4), g.right() - self.width() - 4)
        y = min(max(y, g.top() + 4), g.bottom() - self.height() - 4)
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.input.setFocus()

    def keyPressEvent(self, e) -> None:
        if e.key() == Qt.Key.Key_Escape:
            self.hide()
        else:
            super().keyPressEvent(e)


# ---------------------------------------------------------------- controller
class OrbitPet(QWidget):
    """Owns the pet, its bubble/panel and voice, and relays between them and the agent bridge."""

    background_reply = Signal(str)

    def __init__(self, store, bridge, main_window, models_dir, data_dir) -> None:
        super().__init__()
        self.store, self.bridge, self.main_window = store, bridge, main_window
        self.pet = PetWindow()
        self.bubble = BubbleWindow()
        self.panel = QuickPanel()
        self.speaker = Speaker(models_dir, self)
        self.chat = QuickChat(self)
        self._unspoken = ""
        self.listener = Listener(models_dir, self)

        self.skills = Skills(data_dir, move=self._move, screenshot=self._screenshot)
        self._alerts: list[str] = []
        self._conv: str | None = None
        self._awaiting = False
        self._task_id: str | None = None
        self._voice_task = False
        self._stream = ""
        self._last_text = ""
        self._ptt_since: float | None = None
        self._ptt_active = False
        self._quitting = False

        s = store.get()
        self.pet.wander_enabled, self.pet.follow_enabled = s.pet_wander, s.pet_follow
        self.pet.follow_forced = False

        self.pet.clicked.connect(self.toggle_panel)
        self.pet.context_requested.connect(self._menu)
        self.pet.moved.connect(self._follow_widgets)
        self.panel.submitted.connect(lambda t: self.ask(t, voice=False))
        self.panel.full_btn.clicked.connect(self.open_main)
        bridge.event.connect(self._on_event)
        self._after_speech = None
        self.speaker.started.connect(lambda: (self.pet.set_talking(True), self.listener.watch()))
        self.speaker.saying.connect(self.listener.add_spoken)
        self.speaker.playing.connect(self.listener.playing)
        self.listener.interrupted.connect(self._interrupt)
        self._queued: tuple[str, bool] | None = None
        bridge.busy_changed.connect(self._on_bridge_busy)
        self.speaker.finished.connect(self._speech_done)
        self.listener.wake.connect(self._on_wake)
        self.listener.utterance.connect(self._on_utterance)
        self.listener.failed.connect(lambda m: self.say(m, 6000))
        self.chat.delta.connect(self._on_chat_delta)
        self.chat.done.connect(self._on_chat_done)

        self._chatter = QTimer(self, singleShot=True)
        self._chatter.timeout.connect(self._chatter_fire)
        self._ptt = QTimer(self)
        self._ptt.timeout.connect(self._poll_ptt)
        self._ptt.start(50)
        self._schedule_chatter(first=True)
        self.background_reply.connect(self._reply)
        self._due = QTimer(self)
        self._due.timeout.connect(self._check_reminders)
        self._due.start(1000)

    # ----- lifecycle
    def start(self) -> None:
        self.pet.show()
        warm_apps()
        desktop = [p for p in (Path.home() / "OneDrive" / "Desktop", Path.home() / "Desktop") if p.is_dir()]
        if desktop and not self.store.get().workspace_roots:
            self.store.update(workspace_roots=[str(desktop[0])])
        self.speaker.preload(GREETINGS + ["On it, sir."])
        s = self.store.get()
        if s.is_local_endpoint:
            self.chat.warm(s.compatible_base_url, s.compatible_model)
        if self.store.get().pet_wake:
            self._set_wake(True, announce=False)
        QTimer.singleShot(900, lambda: self.say("Orbit online.", 3500))

    def quit(self) -> None:
        self._quitting = True
        self.listener.stop()
        self.speaker.stop()
        self.panel.hide()
        self.bubble.hide()
        self.pet.hide()
        self.main_window.quit_for_real()
        QApplication.quit()

    # ----- helpers
    def say(self, text: str, ms: int = 5000, icon: str | None = None) -> None:
        self.bubble.say(text, self.pet.geometry(), ms)

    def _follow_widgets(self) -> None:
        if self.bubble.isVisible():
            self.bubble.place(self.pet.geometry())

    def toggle_panel(self) -> None:
        if self.pet.sleeping:
            self.pet.wake_up()
        if self.panel.isVisible():
            self.panel.hide()
        else:
            self.panel.open_near(self.pet.geometry())
            self.panel.set_busy(self.bridge.busy)

    def open_main(self) -> None:
        self.main_window.showNormal()
        self.main_window.raise_()
        self.main_window.activateWindow()

    # ----- menu
    def _menu(self, pos: QPoint) -> None:
        s = self.store.get()
        m = QMenu()
        m.addAction("Talk to ORBIT", self.toggle_panel)
        m.addAction("Open full window", self.open_main)
        m.addAction("Wake up" if self.pet.sleeping else "Sleep in the corner",
                    self.pet.wake_up if self.pet.sleeping else self._sleep)
        m.addSeparator()
        a = m.addAction("Move around by itself")
        a.setCheckable(True)
        a.setChecked(s.pet_wander)
        a.toggled.connect(lambda v: self._toggle("pet_wander", v))
        a = m.addAction("Follow my cursor")
        a.setCheckable(True)
        a.setChecked(self.pet.follow_forced)
        a.toggled.connect(self._set_follow)
        a = m.addAction("Random chatter")
        a.setCheckable(True)
        a.setChecked(s.pet_chatter)
        a.toggled.connect(lambda v: self._toggle("pet_chatter", v))
        a = m.addAction("Speak aloud")
        a.setCheckable(True)
        a.setChecked(s.pet_speak)
        a.toggled.connect(lambda v: self._toggle("pet_speak", v))
        a = m.addAction('Listen for "Hey Orbit"')
        a.setCheckable(True)
        a.setChecked(s.pet_wake)
        a.toggled.connect(lambda v: self._set_wake(v, announce=True))
        m.addSeparator()
        m.addAction("Quit ORBIT", self.quit)
        m.exec(pos)

    def _toggle(self, field: str, value: bool) -> None:
        self.store.update(**{field: value})
        if field == "pet_wander":
            self.pet.wander_enabled = value
        elif field == "pet_chatter" and value:
            self._schedule_chatter()

    def _set_follow(self, on: bool) -> None:
        self.pet.follow_forced = on
        if not on:
            self.pet.mode = "rest"

    def _set_wake(self, on: bool, announce: bool) -> None:
        if on:
            if not self.listener.available:
                self.store.update(pet_wake=False)
                if announce:
                    self.say(self.listener.problem, 9000)
                return
            self.listener.start()
            self.store.update(pet_wake=True)
            if announce:
                self.say('Listening for "Hey Orbit".', 3500)
        else:
            self.listener.stop()
            self.store.update(pet_wake=False)

    # ----- chatter
    def _schedule_chatter(self, first: bool = False) -> None:
        self._chatter.start(int(random.uniform(20, 45) * 1000) if first else int(random.uniform(55, 130) * 1000))

    def _chatter_fire(self) -> None:
        s = self.store.get()
        idle = not (self.pet.sleeping or self.bridge.busy or self.panel.isVisible() or self.speaker.speaking or self._ptt_active)
        if s.pet_chatter and idle:
            line = random.choice(CHATTER)
            self.pet.set_icon("chat")
            QTimer.singleShot(900, lambda l=line: self._speak_chatter(l))
        self._schedule_chatter()

    def _speak_chatter(self, line: str) -> None:
        self.say(line, 5000)
        self.pet.set_icon("chat")
        QTimer.singleShot(5000, lambda: self.pet.set_icon(None) if not self.bridge.busy else None)
        if self.store.get().pet_speak and random.random() < 0.35:
            self.speaker.speak(line)

    # ----- voice
    def _poll_ptt(self) -> None:
        down = ptt_down()
        now = time.monotonic()
        if down and self._ptt_since is None:
            self._ptt_since = now
        elif down and not self._ptt_active and self._ptt_since and now - self._ptt_since > 0.35:
            if not self.listener.available:
                self._ptt_since = now + 1e9
                self.say(self.listener.problem, 9000)
                return
            self._ptt_active = True
            self._silence()
            self.listener.ensure_running()
            self.listener.begin_command(timeout=20.0)
            self.pet.freeze(True)
            self.pet.set_icon("listen")
            self.say("Listening…", 15000)
        elif not down:
            if self._ptt_active:
                self._ptt_active = False
                self.listener.end_command()
                self.pet.set_icon("think")
            self._ptt_since = None

    def _mute(self) -> None:
        self._set_wake(False, announce=False)
        self.pet.freeze(False)
        self.pet.set_icon(None)
        text = "Going on mute. Tick Listen for Hey Orbit when you want me back."
        self.panel.set_answer(text)
        self.say(text, 7000)
        if self.store.get().pet_speak and self.speaker.available:
            self.speaker.speak("Going on mute, sir.")

    def _sleep(self) -> None:
        self.pet.follow_forced = False
        self._finish_ui()
        self.pet.sleep()
        self.say('Okay. Say "Hey Orbit" when you need me.', 3500)
        if self.store.get().pet_speak and self.speaker.available:
            self.speaker.speak("Yes, sir.")
        else:
            self._listen_again()

    # ----- interruption
    def _listen_again(self) -> None:
        """Wake word when idle; open interruption listening while Orbit is speaking or working."""
        if not self.store.get().pet_wake:
            return
        if self.speaker.speaking or self.chat.busy or self._task_id or self._awaiting:
            self.listener.watch()
        else:
            self.listener.resume_wake()

    def _silence(self) -> None:
        """Stop talking and drop whatever Orbit was working on for us."""
        self._after_speech = None
        self._queued = None
        self._unspoken = ""
        self.speaker.stop()
        self.listener.silenced()
        self.pet.set_talking(False)
        self.chat.cancel()
        if self._task_id or self._awaiting:
            self._task_id, self._awaiting = None, False
            self.bridge.cancel()
        self.panel.set_busy(False)

    def _interrupt(self) -> None:
        self._silence()
        self.pet.freeze(True)
        self.pet.set_state("idle")
        self.pet.set_icon("listen")
        self.say("Listening…", 8000)

    def _on_bridge_busy(self, busy: bool) -> None:
        if not busy and self._queued:
            (text, voice), self._queued = self._queued, None
            QTimer.singleShot(0, lambda: self.ask(text, voice))

    def _on_wake(self) -> None:
        if self.pet.sleeping:
            self.pet.wake_up()
        self._silence()
        self.pet.freeze(True)
        self.pet.set_icon("listen")
        greeting = random.choice(GREETINGS)
        self.say(greeting, 4000)
        if self.speaker.available and self.store.get().pet_speak:
            self._after_speech = lambda: self.listener.begin_command(timeout=8.0)
            self.speaker.speak(greeting)
        else:
            self.listener.begin_command(timeout=8.0)

    def _speech_done(self) -> None:
        self.pet.set_talking(False)
        cb, self._after_speech = self._after_speech, None
        if cb:
            cb()
        elif not self._ptt_active:
            self._listen_again()

    def _on_utterance(self, text: str) -> None:
        text = text.strip()
        if not self.store.get().pet_wake:    # muted: close the mic again after hold-to-talk
            self.listener.stop()
        text = re.sub(r"^(hey|hay)?\W*orbit\b\W*", "", text, flags=re.I).strip()
        if self.skills.dictating:
            self._dictate(text)
            return
        if not text:
            self.pet.freeze(False)
            self.pet.set_icon(None)
            self.say("Didn't catch that.", 2500)
            self._listen_again()
            return
        self.say(f"“{short(text, 120)}”", 4000)
        if not self.skills.confirming and re.fullmatch(r"(no |okay )?(stop( it| talking)?|wait|cancel( that| it)?|never ?mind|enough|quiet)[.!]?", text, re.I):
            self._silence()
            self._voice_task = True
            self._reply("Okay.")
            return
        self.ask(text, voice=True)

    # ----- skills
    def _move(self, where: str) -> str:
        if where == "follow":
            self._set_follow(True)
            return "Right behind you, sir."
        if where == "unfollow":
            self._set_follow(False)
            return "Giving you some space."
        self.pet.follow_forced = False
        self.pet.freeze(False)
        self.pet.go_to(where)
        return random.choice(["On my way.", "Relocating, sir.", "As you wish."])

    def _screenshot(self) -> str:
        screen = QGuiApplication.screenAt(self.pet.geometry().center()) or QGuiApplication.primaryScreen()
        shot = screen.grabWindow(0)
        folder = Path.home() / "OneDrive" / "Pictures"
        folder = (folder if folder.is_dir() else Path.home() / "Pictures") / "ORBIT"
        folder.mkdir(parents=True, exist_ok=True)
        shot.save(str(folder / f"screenshot-{datetime.now():%Y%m%d-%H%M%S}.png"))
        QApplication.clipboard().setPixmap(shot)
        return "Got it. Saved in Pictures, under ORBIT, and copied to your clipboard."

    def _check_reminders(self) -> None:
        self._alerts += self.skills.due()
        if not self._alerts or self.speaker.speaking or self._ptt_active:
            return
        text = " ".join(self._alerts)
        self._alerts = []
        if self.pet.sleeping:
            self.pet.wake_up()
        winsound.MessageBeep(winsound.MB_ICONASTERISK)
        self.pet.set_icon("chat")
        self.panel.set_answer(text)
        self.say(text, 15000)
        QTimer.singleShot(8000, lambda: self.pet.set_icon(None) if not self.bridge.busy else None)
        if self.speaker.available:
            self.speaker.speak(text)

    def _run_slow(self, job) -> None:
        def run() -> None:
            try:
                self.background_reply.emit(job())
            except Exception:
                log.exception("Skill failed")
                self.background_reply.emit("That didn't go to plan, sir.")
        self.pet.set_icon("think")
        threading.Thread(target=run, daemon=True).start()

    def _dictate(self, text: str) -> None:
        if not text or re.search(r"(?i)\b(stop|end) (dictation|dictating|typing)\b", text):
            self.skills.dictating = False
            self.pet.freeze(False)
            self.pet.set_icon(None)
            self.say("Dictation off.", 2500)
            self._listen_again()
            return
        type_text(text + " ")
        self.pet.set_icon("listen")
        self.listener.begin_command(timeout=25.0)

    # ----- agent
    def ask(self, text: str, voice: bool) -> None:
        if is_mute(text):
            self._mute()
            return
        if is_sleep(text):
            self._voice_task = voice
            self._sleep()
            return
        if self.pet.sleeping:
            self.pet.wake_up()
        if is_wake_up(text):
            self._voice_task = voice
            self._reply("I'm back, sir.")
            return
        if voice and self.bridge.busy and not self._task_id and not self.chat.busy:
            self._queued = (text, voice)    # runs as soon as the cancelled task has wound down
            return
        if self.bridge.busy or self.chat.busy:
            self.say("One moment, I'm still working on something.", 3000)
            return
        self._voice_task = voice
        reply = self.skills.handle(text)
        if callable(reply):
            self._run_slow(reply)
            return
        if reply:
            if self.skills.dictating:
                self._after_speech = lambda: self.listener.begin_command(timeout=25.0)
            self._reply(reply)
            if self.skills.dictating and not self.speaker.speaking:
                self._speech_done()
            return
        s = self.store.get()
        if s.is_local_endpoint and not is_task(text):
            self._stream = self._unspoken = ""
            self.panel.set_busy(True)
            self.pet.freeze(True)
            self.pet.set_icon("think")
            self.pet.set_state("thinking")
            self.chat.ask(s.compatible_base_url, s.compatible_model, text)
            self._listen_again()
            return
        if voice and s.pet_speak:
            self.speaker.speak("On it, sir.")
        self._awaiting, self._voice_task = True, voice
        self._stream = self._last_text = ""
        self.panel.set_busy(True)
        self.pet.freeze(True)
        self.pet.set_icon("think")
        if not self.bridge.submit(self._conv, text, []):
            self._awaiting = False
            self._finish_ui()
        self._listen_again()

    def _reply(self, text: str) -> None:
        self._finish_ui()
        self.panel.set_answer(text)
        self.say(short(text), 6000)
        if self._voice_task and self.store.get().pet_speak and self.speaker.available:
            self.speaker.speak(text)
        else:
            self._listen_again()

    def _speak_chat(self, final: bool) -> None:
        if not (self._voice_task and self.store.get().pet_speak and self.speaker.available):
            return
        parts = re.split(r"(?<=[.!?])\s+", self._unspoken)
        ready, self._unspoken = (parts, "") if final else (parts[:-1], parts[-1])
        for part in ready:
            if part.strip():
                self.speaker.speak(speakable(part))

    def _on_chat_delta(self, piece: str) -> None:
        self._stream += piece
        self._unspoken += piece
        self.panel.set_answer(self._stream)
        self.say(short(self._stream), 9000)
        self._speak_chat(final=False)

    def _on_chat_done(self, reply: str, error: str) -> None:
        self._finish_ui()
        if error:
            self._reply(error)
            return
        self._speak_chat(final=True)
        if not self.speaker.speaking:
            self._listen_again()

    def _finish_ui(self) -> None:
        self.pet.freeze(False)
        self.pet.set_icon(None)
        self.pet.set_state("idle")
        self.panel.set_busy(False)

    def _on_event(self, ev: AgentEvent) -> None:
        t, d = ev.type, ev.data
        mine = False
        if t is EventType.TASK_STARTED:
            if self._awaiting:
                self._task_id, self._awaiting = ev.task_id, False
                self._conv = d.get("conversation_id")
            self.pet.set_icon("think")
            self.pet.set_state("thinking")
        mine = ev.task_id is not None and ev.task_id == self._task_id
        if t is EventType.STATUS:
            state = d.get("state", "idle")
            if state in ("thinking", "working", "waiting_approval"):
                self.pet.set_state({"waiting_approval": "approval"}.get(state, state))
                self.pet.set_icon("think")
        elif t is EventType.TEXT_DELTA and mine:
            self._stream += d.get("text", "")
            self.panel.set_answer(self._stream)
        elif t is EventType.ASSISTANT_TEXT and mine:
            self._last_text = d.get("text", "")
            self._stream = ""
            self.panel.set_answer(self._last_text)
        elif t is EventType.APPROVAL_REQUIRED:
            self.say("I need your approval to continue.", 6000)
            self.open_main()
        elif t is EventType.ERROR and mine:
            msg = d.get("message", "Something went wrong.")
            self.panel.set_answer(msg)
            self.say(short(msg, 160), 7000)
        elif t is EventType.TASK_FINISHED:
            report = d.get("report", {})
            ok = report.get("status") == "completed"
            self.pet.set_state("success" if ok else "error" if report.get("status") == "failed" else "idle")
            QTimer.singleShot(2500, lambda: self.pet.set_state("idle"))
            if mine:
                final = self._last_text or self._stream
                self._task_id = None
                self._finish_ui()
                if final:
                    self.panel.set_answer(final)
                    self.say(short(final), 9000)
                    if self._voice_task and self.store.get().pet_speak and self.speaker.available:
                        self.speaker.speak(speakable(final))
                        return
                self._listen_again()
            elif self.pet.icon != "listen":
                self._finish_ui()
