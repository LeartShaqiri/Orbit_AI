"""ORBIT mark: a solid core, a tilted orbital ring that passes in front of and behind it, and one satellite.

Vector-drawn so it stays crisp from a 16px window icon to the large welcome mark. The satellite carries
ORBIT's state through speed and color; the core and ring stay neutral.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QBrush, QColor, QConicalGradient, QIcon, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QSizePolicy, QWidget

from app import theme

TILT = -22.0             # ring tilt in degrees
RING_RX, RING_RY = 0.42, 0.135
CORE_R = 0.19
SAT_R = 0.048
TRAIL = math.radians(290)  # open arc behind the satellite
TRAIL_STEPS = 40

STATE_COLOR = {
    "idle": theme.ACCENT, "listening": theme.ACCENT, "thinking": theme.TEXT, "working": theme.ACCENT,
    "success": theme.SUCCESS, "error": theme.DANGER, "approval": theme.WARN,
}
STATE_SPEED = {"idle": 0.55, "listening": 0.8, "thinking": 2.6, "working": 1.8, "success": 1.0, "error": 0.0,
               "approval": 0.0}


class MarkPainter:
    def __init__(self) -> None:
        self.state = "idle"
        self.phase = 0.6   # radians along the ring; ~0.6 puts the satellite front-right
        self.t = 0.0

    def paint(self, p: QPainter, rect: QRectF, background: QColor | None = None) -> None:
        s = min(rect.width(), rect.height())
        bg = background or QColor(theme.BG)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.save()
        p.translate(rect.center())

        ring_w = max(1.1, s * 0.03)
        gap = max(1.0, s * 0.028)
        core_r = s * CORE_R
        sat_pos = self._point(s, self.phase)
        sat_hidden = math.sin(self.phase) < 0 and math.hypot(sat_pos.x(), sat_pos.y()) < core_r + gap

        # Trail: one open elliptical arc from the satellite backwards, faded with a conical gradient.
        rx, ry = s * RING_RX, s * RING_RY
        start_deg = math.degrees(-self.phase)          # Qt angles run counter-clockwise
        span_deg = math.degrees(TRAIL)
        grad = QConicalGradient(QPointF(0, 0), start_deg)
        head, tail = QColor(theme.TEXT_2), QColor(theme.TEXT_2)
        tail.setAlphaF(0.0)
        grad.setColorAt(0.0, head)
        grad.setColorAt(span_deg / 360 * 0.55, QColor(theme.TEXT_2).darker(130))
        grad.setColorAt(span_deg / 360, tail)
        grad.setColorAt(1.0, tail)
        p.save()
        p.rotate(TILT)
        pen = QPen(QBrush(grad), ring_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(-rx, -ry, 2 * rx, 2 * ry), int(start_deg * 16), int(span_deg * 16))
        p.restore()

        if sat_hidden:
            self._draw_satellite(p, sat_pos, s, bg)
        # hairline halo separates the core from the ring passing behind it
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawEllipse(QPointF(0, 0), core_r + gap, core_r + gap)
        p.setBrush(QColor(theme.TEXT))
        p.drawEllipse(QPointF(0, 0), core_r, core_r)
        if not sat_hidden:
            self._draw_satellite(p, sat_pos, s, bg)
        p.restore()

    @staticmethod
    def _xy(s: float, a: float) -> tuple[float, float]:
        x, y = s * RING_RX * math.cos(a), s * RING_RY * math.sin(a)
        rad = math.radians(TILT)
        return x * math.cos(rad) - y * math.sin(rad), x * math.sin(rad) + y * math.cos(rad)

    @classmethod
    def _point(cls, s: float, a: float) -> QPointF:
        return QPointF(*cls._xy(s, a))

    def _draw_satellite(self, p: QPainter, pos: QPointF, s: float, bg: QColor) -> None:
        color = QColor(STATE_COLOR.get(self.state, theme.ACCENT))
        r = s * SAT_R
        if self.state == "approval":
            r *= 1.0 + 0.18 * (0.5 + 0.5 * math.sin(self.t * 5))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(bg)
        p.drawEllipse(pos, r + max(1.0, s * 0.022), r + max(1.0, s * 0.022))
        p.setBrush(color)
        p.drawEllipse(pos, r, r)


class MascotWidget(QWidget):
    """Animated ORBIT mark. API kept from the earlier mascot: set_state(), state."""

    def __init__(self, size: int = 120, parent: QWidget | None = None, background: str | None = None) -> None:
        super().__init__(parent)
        self._mark = MarkPainter()
        self._size = size
        self._bg = QColor(background) if background else None
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)
        self._revert: QTimer | None = None
        self.setAccessibleName("ORBIT")

    def sizeHint(self) -> QSize:
        return QSize(self._size, self._size)

    @property
    def state(self) -> str:
        return self._mark.state

    def set_state(self, state: str, revert_after_ms: int | None = None) -> None:
        self._mark.state = state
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
        dt = 0.033
        self._mark.t += dt
        self._mark.phase = (self._mark.phase + dt * STATE_SPEED.get(self._mark.state, 0.6)) % math.tau
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        self._mark.paint(p, QRectF(self.rect()), self._bg or QColor(self._surface_color()))
        p.end()

    def _surface_color(self) -> str:
        w = self.parentWidget()
        while w is not None:
            if w.objectName() in ("Sidebar", "ActivityPanel"):
                return theme.SURFACE
            w = w.parentWidget()
        return theme.BG


def mascot_icon() -> QIcon:
    """App/window icon: the mark on a rounded graphite tile so it reads on light and dark taskbars."""
    icon = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        img = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        p = QPainter(img)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        tile = QColor(theme.SURFACE_2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(tile)
        radius = size * 0.22
        p.drawRoundedRect(QRectF(0, 0, size, size), radius, radius)
        mark = MarkPainter()
        mark.phase = 0.6
        inset = size * 0.06
        mark.paint(p, QRectF(inset, inset, size - 2 * inset, size - 2 * inset), tile)
        p.end()
        icon.addPixmap(QPixmap.fromImage(img))
    return icon
