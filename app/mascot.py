"""ORBIT's pixel-art mascot: a cloud creature with an orbital ring, drawn procedurally with state animations."""
from __future__ import annotations

import math
import random

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from app import theme

W, H = 22, 16
OUTLINE = QColor("#3A3A42")
BASE = QColor("#DCDCE1")
HIGHLIGHT = QColor("#F7F7F9")
SHADOW = QColor("#A9A9B2")
FACE = QColor("#0A0A0B")
GLINT = QColor("#FFFFFF")
CHEEK = QColor("#E9A08A")
SATELLITE = QColor(theme.ACCENT)

STATE_RING = {
    "idle": QColor("#5C5C64"), "listening": QColor(theme.TEXT_2), "thinking": QColor(theme.TEXT),
    "working": QColor(theme.ACCENT), "success": QColor(theme.SUCCESS), "error": QColor(theme.DANGER),
    "approval": QColor(theme.WARN),
}
STATE_SPEED = {"idle": 0.6, "listening": 0.9, "thinking": 3.2, "working": 2.4, "success": 1.2, "error": 0.0,
               "approval": 0.4}


def _cloud_mask() -> set[tuple[int, int]]:
    circles = [(7.5, 8.5, 4.6), (12.5, 6.6, 5.2), (16.6, 9.2, 3.6), (4.6, 10.2, 3.1)]
    mask = set()
    for y in range(H):
        for x in range(W):
            cx, cy = x + 0.5, y + 0.5
            inside = any((cx - a) ** 2 + (cy - b) ** 2 <= r * r for a, b, r in circles)
            inside = inside or (3 <= x <= 18 and 9 <= y <= 12)
            if inside and y <= 12:
                mask.add((x, y))
    return mask


MASK = _cloud_mask()


def _shade(x: int, y: int) -> QColor:
    if any((x + dx, y + dy) not in MASK for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1))):
        return OUTLINE
    top = min(yy for (xx, yy) in MASK if xx == x)
    if y <= top + 1 and x < 13:
        return HIGHLIGHT
    if y >= 11:
        return SHADOW
    return BASE


SHADES = {p: _shade(*p) for p in MASK}


def ring_points(phase: float = 0.0) -> list[tuple[float, float, float]]:
    pts = []
    for i in range(44):
        a = i / 44 * math.tau
        x = 11 + 10.6 * math.cos(a)
        y = 9.6 + 3.1 * math.sin(a) - 1.2 * math.cos(a) * 0.5
        pts.append((x, y, math.sin(a)))
    return pts


class MascotPainter:
    def __init__(self) -> None:
        self.state = "idle"
        self.t = 0.0
        self.phase = 0.0
        self.blink = 0.0

    def paint(self, p: QPainter, rect: QRectF, animate: bool = True) -> None:
        px = max(1, int(min(rect.width() / W, rect.height() / (H + 2))))
        ox = rect.x() + (rect.width() - W * px) / 2
        bob = round(math.sin(self.t * 2.0) * 0.6) if animate and self.state not in ("error",) else 0
        oy = rect.y() + (rect.height() - H * px) / 2 + bob * px

        def dot(x: float, y: float, c: QColor, w: int = 1, h: int = 1) -> None:
            p.fillRect(int(ox + round(x) * px), int(oy + round(y) * px), w * px, h * px, c)

        ring = STATE_RING.get(self.state, STATE_RING["idle"])
        dim = QColor(ring)
        dim.setAlpha(110)
        pts = ring_points()
        sat_index = int((self.phase % math.tau) / math.tau * len(pts))
        for i, (x, y, depth) in enumerate(pts):
            if depth < 0 and i % 2 == 0:
                dot(x, y, dim)
        for (x, y), c in SHADES.items():
            dot(x, y, c)
        self._face(dot)
        for i, (x, y, depth) in enumerate(pts):
            if depth >= 0 and i % 2 == 0:
                dot(x, y, ring)
        sx, sy, sd = pts[sat_index]
        if sd >= 0 or (round(sx), round(sy)) not in MASK:
            dot(sx - 0.5, sy - 0.5, SATELLITE, 2, 2)
        if self.state == "approval":
            for x, y in ((10, -2), (11, -3), (12, -3), (13, -2), (12, -1), (11, 0), (11, 2)):
                dot(x, y + 1, QColor(theme.WARN))
        if self.state == "success":
            for x, y in ((2, 3), (19, 2), (20, 5)):
                if int(self.t * 3 + x) % 2 == 0:
                    dot(x, y, QColor(theme.SUCCESS))

    def _face(self, dot) -> None:
        s = self.state
        left, right = 9, 14
        if s == "error":
            for ex in (left - 1, right - 1):
                for d in range(3):
                    dot(ex + d, 7 + d, FACE)
                    dot(ex + 2 - d, 7 + d, FACE)
            dot(11, 11, FACE, 2, 1)
            return
        if s == "success":
            for ex in (left, right):
                dot(ex - 1, 9, FACE)
                dot(ex, 8, FACE)
                dot(ex + 1, 9, FACE)
        elif self.blink > 0:
            dot(left, 9, FACE, 2, 1)
            dot(right, 9, FACE, 2, 1)
        else:
            look = 1 if s == "thinking" else 0
            tall = 3 if s in ("listening", "approval") else 2
            ey = 7 if s == "thinking" else 8 - (1 if tall == 3 else 0)
            for ex in (left, right):
                if s == "working":
                    dot(ex, 9, FACE, 2, 1)
                    dot(ex, 8, FACE, 2, 1)
                else:
                    dot(ex + look, ey, FACE, 2, tall)
                    dot(ex + look, ey, GLINT)
        dot(8, 10, CHEEK)
        dot(16, 10, CHEEK)
        if s in ("success", "idle", "listening"):
            dot(10, 10, FACE)
            dot(11, 11, FACE, 2, 1)
            dot(13, 10, FACE)
        elif s == "approval":
            dot(11, 11, FACE, 2, 1)
        else:
            dot(11, 11, FACE, 2, 1)


class MascotWidget(QWidget):
    def __init__(self, size: int = 120, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._painter = MascotPainter()
        self._hint = size
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedSize(size, int(size * (H + 2) / W))
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(60)
        self._next_blink = random.uniform(2.5, 5)
        self._revert: QTimer | None = None
        self.setAccessibleName("ORBIT mascot")

    def sizeHint(self) -> QSize:
        return QSize(self._hint, int(self._hint * (H + 2) / W))

    @property
    def state(self) -> str:
        return self._painter.state

    def set_state(self, state: str, revert_after_ms: int | None = None) -> None:
        self._painter.state = state
        self.setToolTip(f"ORBIT is {state.replace('_', ' ')}")
        if self._revert:
            self._revert.stop()
            self._revert = None
        if revert_after_ms:
            self._revert = QTimer(self)
            self._revert.setSingleShot(True)
            self._revert.timeout.connect(lambda: self.set_state("idle"))
            self._revert.start(revert_after_ms)
        self.update()

    def _tick(self) -> None:
        dt = 0.06
        mp = self._painter
        mp.t += dt
        mp.phase += dt * STATE_SPEED.get(mp.state, 1.0)
        if mp.blink > 0:
            mp.blink -= dt
        self._next_blink -= dt
        if self._next_blink <= 0:
            mp.blink = 0.15
            self._next_blink = random.uniform(2.5, 6)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        self._painter.paint(p, QRectF(self.rect()))
        p.end()


def mascot_icon() -> QIcon:
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        mp = MascotPainter()
        mp.phase = 0.9
        mp.paint(p, QRectF(0, 0, size, size), animate=False)
        p.end()
        icon.addPixmap(pm)
    return icon
