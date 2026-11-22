"""Sidebar navigation and the live agent activity panel."""
from __future__ import annotations

from datetime import datetime

import psutil
from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QMenu, QProgressBar, QPushButton, QVBoxLayout, QWidget,
)

from app import theme
from app.mascot import MascotWidget

OFF = Qt.ScrollBarPolicy.ScrollBarAlwaysOff


def _rule() -> QFrame:
    return QFrame(objectName="Rule")


class Sidebar(QWidget):
    new_chat = Signal()
    open_conversation = Signal(str)
    delete_conversation = Signal(str)
    open_projects = Signal()
    open_memory = Signal()
    open_history = Signal()
    open_settings = Signal()

    def __init__(self) -> None:
        super().__init__(objectName="Sidebar")
        self.setFixedWidth(248)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 18, 16, 14)
        lay.setSpacing(8)

        brand = QHBoxLayout()
        brand.setSpacing(10)
        self.mascot = MascotWidget(38)
        brand.addWidget(self.mascot, alignment=Qt.AlignmentFlag.AlignVCenter)
        word = QVBoxLayout()
        word.setSpacing(0)
        word.addWidget(QLabel("ORBIT", objectName="Wordmark"))
        word.addWidget(QLabel("v0.1  BETA", objectName="Version"))
        brand.addLayout(word)
        brand.addStretch(1)
        lay.addLayout(brand)
        lay.addSpacing(10)

        new_btn = QPushButton("+   New conversation", objectName="NewChat")
        new_btn.setToolTip("Start a new conversation (Ctrl+N)")
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.clicked.connect(self.new_chat)
        lay.addWidget(new_btn)
        lay.addSpacing(10)
        lay.addWidget(QLabel("HISTORY", objectName="SectionLabel"))
        self.list = QListWidget()
        self.list.setHorizontalScrollBarPolicy(OFF)
        self.list.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._menu)
        self.list.itemClicked.connect(lambda it: self.open_conversation.emit(it.data(Qt.ItemDataRole.UserRole)))
        self.list.itemActivated.connect(lambda it: self.open_conversation.emit(it.data(Qt.ItemDataRole.UserRole)))
        lay.addWidget(self.list, 1)
        self.empty = QLabel("No conversations yet.", objectName="Muted")
        lay.addWidget(self.empty)

        lay.addWidget(_rule())
        for text, sig, tip in (("Projects", self.open_projects, "Manage projects"),
                               ("Memory", self.open_memory, "Inspect and manage what ORBIT remembers"),
                               ("Task history", self.open_history, "Every task and tool execution"),
                               ("Settings", self.open_settings, "Provider, workspace and safety (Ctrl+,)")):
            b = QPushButton(text, objectName="Nav")
            b.setToolTip(tip)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.clicked.connect(sig)
            lay.addWidget(b)

    def set_conversations(self, convs, current: str | None) -> None:
        self.list.clear()
        for c in convs:
            item = QListWidgetItem(c.title)
            item.setToolTip(f"{c.title}\n{c.updated_at[:16].replace('T', ' ')}")
            item.setData(Qt.ItemDataRole.UserRole, c.id)
            self.list.addItem(item)
            if c.id == current:
                item.setSelected(True)
                self.list.setCurrentItem(item)
        self.empty.setVisible(not convs)

    def _menu(self, pos) -> None:
        item = self.list.itemAt(pos)
        if not item:
            return
        menu = QMenu(self)
        delete = menu.addAction("Delete conversation")
        if menu.exec(self.list.mapToGlobal(pos)) == delete:
            self.delete_conversation.emit(item.data(Qt.ItemDataRole.UserRole))


class ActivityPanel(QWidget):
    PLAN_MARK = {"pending": ("○", theme.MUTED), "in_progress": ("◐", theme.ACCENT), "done": ("●", theme.TEXT_2),
                 "failed": ("✕", theme.DANGER), "skipped": ("–", theme.MUTED)}

    def __init__(self) -> None:
        super().__init__(objectName="ActivityPanel")
        self.setFixedWidth(284)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 14)
        lay.setSpacing(8)
        lay.addWidget(QLabel("STATUS", objectName="SectionLabel"))
        self.status = QLabel("Idle", objectName="StatusTitle")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        lay.addSpacing(6)

        self.plan_title = QLabel("PLAN", objectName="SectionLabel")
        self.plan_goal = QLabel(objectName="Secondary")
        self.plan_goal.setWordWrap(True)
        self.plan_list = QListWidget(objectName="Plan")
        self.plan_list.setWordWrap(True)
        self.plan_list.setHorizontalScrollBarPolicy(OFF)
        self.plan_list.setMaximumHeight(170)
        for w in (self.plan_title, self.plan_goal, self.plan_list):
            lay.addWidget(w)
            w.setVisible(False)

        lay.addWidget(QLabel("ACTIVITY", objectName="SectionLabel"))
        self.events = QListWidget(objectName="Events")
        self.events.setWordWrap(True)
        self.events.setHorizontalScrollBarPolicy(OFF)
        lay.addWidget(self.events, 1)
        self.placeholder = QLabel("Live execution events appear here. Every entry maps to a real tool run.",
                                  objectName="Muted")
        self.placeholder.setWordWrap(True)
        lay.addWidget(self.placeholder)

        lay.addWidget(_rule())
        lay.addWidget(QLabel("THIS COMPUTER", objectName="SectionLabel"))
        self.cpu_bar, self.cpu_lbl = self._meter(lay, "CPU")
        self.ram_bar, self.ram_lbl = self._meter(lay, "RAM")
        self.ram_bar.setToolTip("Memory used by all programs on this PC, not just ORBIT")
        self.self_lbl = QLabel(objectName="Mono")
        self.self_lbl.setToolTip("Memory used by the ORBIT process itself")
        lay.addWidget(self.self_lbl)
        self._proc = psutil.Process()
        self._mono = QFont(theme.MONO, 8)
        self._items: dict[str, QListWidgetItem] = {}
        psutil.cpu_percent(None)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._sample)
        self._timer.start(2000)
        self._sample()

    def _meter(self, lay, name: str):
        col = QVBoxLayout()
        col.setSpacing(4)
        lbl = QLabel(name, objectName="Mono")
        bar = QProgressBar()
        bar.setTextVisible(False)
        bar.setRange(0, 100)
        bar.setFixedHeight(2)
        col.addWidget(lbl)
        col.addWidget(bar)
        lay.addLayout(col)
        return bar, lbl

    def _sample(self) -> None:
        cpu = psutil.cpu_percent(None)
        vm = psutil.virtual_memory()
        self.cpu_bar.setValue(int(cpu))
        self.cpu_lbl.setText(f"CPU   {cpu:4.0f}%")
        self.ram_bar.setValue(int(vm.percent))
        self.ram_lbl.setText(f"RAM   {vm.used / 1e9:4.1f} / {vm.total / 1e9:.0f} GB")
        try:
            self.self_lbl.setText(f"ORBIT {self._proc.memory_info().rss / 1e6:5.0f} MB")
        except psutil.Error:
            self.self_lbl.setText("")

    def reset(self) -> None:
        self.events.clear()
        self._items.clear()
        self.plan_list.clear()
        for w in (self.plan_title, self.plan_goal, self.plan_list):
            w.setVisible(False)
        self.placeholder.setVisible(True)

    def set_status(self, text: str, color: str | None = None) -> None:
        self.status.setText(text)
        self.status.setStyleSheet(f"color:{color or theme.TEXT};")

    def log(self, text: str, key: str | None = None, color: str | None = None) -> None:
        self.placeholder.setVisible(False)
        item = QListWidgetItem(f"{datetime.now():%H:%M:%S}  {text}")
        item.setFont(self._mono)
        item.setForeground(QColor(color or theme.TEXT_2))
        self.events.addItem(item)
        self.events.scrollToBottom()
        if key:
            self._items[key] = item

    def update_entry(self, key: str, suffix: str, color: str) -> None:
        item = self._items.get(key)
        if item is None:
            self.log(suffix, color=color)
            return
        item.setText(item.text() + f"  · {suffix}")
        item.setForeground(QColor(color))

    def set_plan(self, goal: str, steps: list[dict]) -> None:
        for w in (self.plan_title, self.plan_goal, self.plan_list):
            w.setVisible(True)
        self.plan_goal.setText(goal)
        self.plan_list.clear()
        for s in steps:
            mark, color = self.PLAN_MARK.get(s.get("status", "pending"), self.PLAN_MARK["pending"])
            item = QListWidgetItem(f"{mark}  {s.get('title', '')}")
            item.setFont(self._mono)
            item.setForeground(QColor(theme.TEXT if s.get("status") == "in_progress" else color
                                      if s.get("status") in ("failed",) else theme.TEXT_2))
            self.plan_list.addItem(item)
        rows = sum(self.plan_list.sizeHintForRow(i) for i in range(self.plan_list.count()))
        self.plan_list.setFixedHeight(min(200, rows + 6))
