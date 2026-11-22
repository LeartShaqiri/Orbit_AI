"""Conversation area: messages, tool execution cards, approval cards and task reports."""
from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QFrame, QGridLayout, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QTextBrowser,
    QVBoxLayout, QWidget,
)

from app import markdown_render, theme
from app.mascot import MascotWidget


def _repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)


def _mono(text: str, color: str = theme.TEXT_2, size: str = "8.5pt") -> QLabel:
    l = QLabel(text)
    l.setStyleSheet(f"font-family:'{theme.MONO}'; font-size:{size}; color:{color};")
    return l


class AutoHeightBrowser(QTextBrowser):
    """Read-only rich text that grows to fit its content (no inner scrollbar)."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setOpenExternalLinks(False)
        self.setOpenLinks(False)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.document().setDefaultStyleSheet(markdown_render.stylesheet())
        self.document().setDocumentMargin(0)
        self.document().contentsChanged.connect(self._fit)
        self.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)

    def _fit(self) -> None:
        self.document().setTextWidth(self.viewport().width())
        h = int(self.document().size().height()) + 4
        if self.horizontalScrollBar().isVisible():
            h += self.horizontalScrollBar().height()
        if self.height() != h:
            self.setFixedHeight(h)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


class UserMessage(QWidget):
    def __init__(self, text: str, attachments: list[str] | None = None) -> None:
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(120, 10, 0, 4)
        row.addStretch(1)
        bubble = QFrame(objectName="UserBubble")
        lay = QVBoxLayout(bubble)
        lay.setContentsMargins(14, 10, 14, 10)
        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setTextFormat(Qt.TextFormat.PlainText)
        lay.addWidget(label)
        for a in attachments or []:
            chip = _mono(f"+ {a}", theme.MUTED, "8pt")
            chip.setWordWrap(True)
            lay.addWidget(chip)
        bubble.setMaximumWidth(620)
        row.addWidget(bubble)


class AssistantMessage(QFrame):
    """Streams text and re-renders Markdown at a throttled rate."""

    def __init__(self, text: str = "") -> None:
        super().__init__(objectName="AssistantBlock")
        self._text = text
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 10, 0, 6)
        lay.setSpacing(6)
        head = QHBoxLayout()
        head.setSpacing(8)
        dot = QLabel()
        dot.setFixedSize(6, 6)
        dot.setStyleSheet(f"background:{theme.ACCENT}; border-radius:3px;")
        head.addWidget(dot, alignment=Qt.AlignmentFlag.AlignVCenter)
        head.addWidget(_mono("ORBIT", theme.MUTED, "7.5pt"))
        head.addStretch(1)
        self.copy_btn = QPushButton("Copy", objectName="Ghost")
        self.copy_btn.setToolTip("Copy this response")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.clicked.connect(self._copy)
        head.addWidget(self.copy_btn)
        lay.addLayout(head)
        self.view = AutoHeightBrowser()
        lay.addWidget(self.view)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._render)
        self._render()

    @property
    def text(self) -> str:
        return self._text

    def append(self, delta: str) -> None:
        self._text += delta
        if not self._timer.isActive():
            self._timer.start(70)

    def set_text(self, text: str) -> None:
        self._text = text
        self._render()

    def _render(self) -> None:
        self.view.setHtml(markdown_render.render(self._text or "…"))

    def _copy(self) -> None:
        QGuiApplication.clipboard().setText(self._text)
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1200, lambda: self.copy_btn.setText("Copy"))


class ToolCard(QFrame):
    ICONS = {"running": ("●", theme.ACCENT), "ok": ("✓", theme.SUCCESS), "error": ("✕", theme.DANGER),
             "denied": ("⊘", theme.DANGER), "rejected": ("⊘", theme.WARN), "timeout": ("◷", theme.DANGER),
             "waiting": ("?", theme.WARN)}

    def __init__(self, tool: str, label: str, args: dict | None = None) -> None:
        super().__init__(objectName="ToolCard")
        self.tool = tool
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 7, 8, 7)
        lay.setSpacing(6)
        row = QHBoxLayout()
        row.setSpacing(10)
        self.icon = QLabel()
        self.icon.setFixedWidth(14)
        row.addWidget(self.icon)
        self.title = QLabel(label)
        self.title.setObjectName("Secondary")
        self.title.setWordWrap(True)
        row.addWidget(self.title, 1)
        self.meta = _mono(tool, theme.MUTED, "8pt")
        row.addWidget(self.meta)
        self.toggle = QPushButton("Details", objectName="Ghost")
        self.toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.toggle.clicked.connect(self._toggle)
        self.toggle.setEnabled(False)
        row.addWidget(self.toggle)
        lay.addLayout(row)
        self.output = QPlainTextEdit(objectName="Mono")
        self.output.setReadOnly(True)
        self.output.setMaximumHeight(260)
        self.output.setVisible(False)
        lay.addWidget(self.output)
        self._args = args or {}
        self.set_status("running")

    def set_status(self, status: str, output: str = "", duration_ms: int | None = None) -> None:
        sym, color = self.ICONS.get(status, ("•", theme.MUTED))
        self.icon.setText(sym)
        self.icon.setStyleSheet(f"color:{color}; font-family:'{theme.MONO}'; font-size:9pt;")
        if duration_ms is not None:
            self.meta.setText(f"{self.tool}  {duration_ms / 1000:.1f}s")
        if output or self._args:
            args = "\n".join(f"{k}: {v}" for k, v in self._args.items())
            self.output.setPlainText((f"ARGUMENTS\n{args}\n\n" if args else "") + (f"RESULT\n{output}" if output else ""))
            self.toggle.setEnabled(True)
        self.setProperty("state", "failed" if status in ("error", "denied", "timeout") else "")
        _repolish(self)

    def _toggle(self) -> None:
        self.output.setVisible(not self.output.isVisible())
        self.toggle.setText("Hide" if self.output.isVisible() else "Details")


class DiffHighlighter(QSyntaxHighlighter):
    def highlightBlock(self, text: str) -> None:
        fmt = QTextCharFormat()
        if text.startswith("+") and not text.startswith("+++"):
            fmt.setForeground(QColor(theme.SUCCESS))
        elif text.startswith("-") and not text.startswith("---"):
            fmt.setForeground(QColor(theme.DANGER))
        elif text.startswith("@@"):
            fmt.setForeground(QColor(theme.MUTED))
        else:
            return
        self.setFormat(0, len(text), fmt)


class ApprovalCard(QFrame):
    decided = Signal(str, bool, bool)  # request_id, approved, remember

    def __init__(self, request_id: str, req: dict) -> None:
        super().__init__(objectName="ApprovalCard")
        self.request_id = request_id
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        lay.setSpacing(8)
        head = QHBoxLayout()
        title = QLabel("APPROVAL REQUIRED")
        title.setStyleSheet(f"font-family:'{theme.DISPLAY}'; font-size:8pt; letter-spacing:2px; color:{theme.ACCENT};")
        head.addWidget(title)
        head.addStretch(1)
        head.addWidget(_mono(req.get("risk", "").upper(), theme.MUTED, "7.5pt"))
        lay.addLayout(head)
        action = QLabel(req.get("action", ""))
        action.setWordWrap(True)
        action.setStyleSheet(f"font-family:'{theme.DISPLAY}'; font-size:11.5pt;")
        lay.addWidget(action)
        if req.get("reason"):
            reason = QLabel(req["reason"])
            reason.setWordWrap(True)
            reason.setObjectName("Secondary")
            lay.addWidget(reason)
        for r in req.get("resources", [])[:8]:
            res = _mono(r, theme.TEXT_2)
            res.setWordWrap(True)
            res.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            lay.addWidget(res)
        if req.get("command"):
            cmd = QPlainTextEdit(req["command"], objectName="Mono")
            cmd.setReadOnly(True)
            cmd.setMaximumHeight(64)
            lay.addWidget(cmd)
        if req.get("preview"):
            prev = QPlainTextEdit(req["preview"], objectName="Mono")
            prev.setReadOnly(True)
            lines = req["preview"].count("\n") + 1
            prev.setFixedHeight(min(220, lines * prev.fontMetrics().lineSpacing() + 24))
            self._hl = DiffHighlighter(prev.document())
            lay.addWidget(prev)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        self.reject_btn = QPushButton("Reject", objectName="Danger")
        self.reject_btn.clicked.connect(lambda: self._decide(False, False))
        row.addWidget(self.reject_btn)
        self.task_btn = None
        if req.get("grant_key"):
            self.task_btn = QPushButton("Allow for this task")
            self.task_btn.setToolTip("Approve this and identical actions until the current task finishes")
            self.task_btn.clicked.connect(lambda: self._decide(True, True))
            row.addWidget(self.task_btn)
        self.approve_btn = QPushButton("Approve", objectName="Primary")
        self.approve_btn.clicked.connect(lambda: self._decide(True, False))
        row.addWidget(self.approve_btn)
        lay.addLayout(row)
        self.result = QLabel()
        self.result.setVisible(False)
        lay.addWidget(self.result)

    def _decide(self, approved: bool, remember: bool) -> None:
        self.decided.emit(self.request_id, approved, remember)
        self.mark(approved)

    def mark(self, approved: bool | None) -> None:
        for b in (self.reject_btn, self.approve_btn, self.task_btn):
            if b:
                b.setEnabled(False)
                b.setVisible(False)
        text, color = {True: ("APPROVED", theme.SUCCESS), False: ("REJECTED", theme.DANGER),
                       None: ("EXPIRED", theme.MUTED)}[approved]
        self.result.setText(text)
        self.result.setStyleSheet(f"font-family:'{theme.MONO}'; font-size:8pt; letter-spacing:1px; color:{color};")
        self.result.setVisible(True)
        self.setProperty("done", True)
        _repolish(self)


class ReportCard(QFrame):
    STATUS = {"completed": ("COMPLETED", theme.SUCCESS), "failed": ("FAILED", theme.DANGER),
              "cancelled": ("CANCELLED", theme.WARN), "limit_reached": ("STOPPED AT LIMIT", theme.WARN)}

    def __init__(self, report: dict) -> None:
        super().__init__(objectName="ReportCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(6)
        label, color = self.STATUS.get(report.get("status", ""), (report.get("status", "").upper(), theme.MUTED))
        head = QHBoxLayout()
        status = QLabel(label)
        status.setStyleSheet(f"font-family:'{theme.DISPLAY}'; font-size:8.5pt; letter-spacing:2px; color:{color};")
        head.addWidget(status)
        head.addStretch(1)
        tokens = report.get("input_tokens", 0) + report.get("output_tokens", 0)
        head.addWidget(_mono(f"{report.get('steps', 0)} steps   {report.get('tools_used', 0)} tools   "
                             f"{report.get('seconds', 0)}s   {tokens:,} tok", theme.MUTED, "8pt"))
        lay.addLayout(head)

        def section(title: str, items: list[str]) -> None:
            if not items:
                return
            rule = QFrame(objectName="Rule")
            lay.addWidget(rule)
            lay.addWidget(QLabel(title, objectName="SectionLabel"))
            for it in items[:15]:
                l = _mono(it, theme.TEXT_2)
                l.setWordWrap(True)
                l.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
                lay.addWidget(l)
            if len(items) > 15:
                lay.addWidget(_mono(f"+ {len(items) - 15} more", theme.MUTED))

        section("FILES CHANGED", report.get("files_changed", []))
        section("COMMANDS", [f"{'✓' if c.get('ok') else '✕'}  {c['command']}   exit {c.get('exit_code')}"
                             for c in report.get("commands", [])])
        section("ISSUES", report.get("failures", []))


class ErrorCard(QFrame):
    def __init__(self, message: str, action: tuple[str, Callable[[], None]] | None = None) -> None:
        super().__init__(objectName="ErrorCard")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 12, 12)
        msg = QLabel(message)
        msg.setWordWrap(True)
        msg.setObjectName("Secondary")
        lay.addWidget(msg, 1)
        if action:
            b = QPushButton(action[0])
            b.clicked.connect(action[1])
            lay.addWidget(b)


class EmptyState(QWidget):
    suggestion = Signal(str)
    WIDTH = 640

    SUGGESTIONS = [
        ("What can you do?", "Orbit, what can you do?"),
        ("Find Python files", "Find all Python files inside my workspace."),
        ("Build a calculator", "Create a Python calculator application with tests."),
        ("System status", "Check my system status."),
    ]

    def __init__(self) -> None:
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.setSpacing(6)
        lay.addStretch(1)
        self.mascot = MascotWidget(132)
        lay.addWidget(self.mascot, alignment=Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(14)
        title = QLabel("What should we work on?", objectName="Title")
        lay.addWidget(title, alignment=Qt.AlignmentFlag.AlignHCenter)
        sub = QLabel("Describe a task. ORBIT plans it, asks before anything risky, and reports what it did.",
                     objectName="Subtitle")
        lay.addWidget(sub, alignment=Qt.AlignmentFlag.AlignHCenter)
        lay.addSpacing(18)
        self.setup_box = QVBoxLayout()
        self.setup_box.setSpacing(8)
        lay.addLayout(self.setup_box)
        grid_host = QWidget()
        grid_host.setFixedWidth(self.WIDTH)
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(10)
        for i, (title_text, prompt) in enumerate(self.SUGGESTIONS):
            b = QPushButton(objectName="Suggestion")
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setMinimumHeight(68)
            b.setAccessibleName(prompt)
            inner = QVBoxLayout(b)
            inner.setContentsMargins(16, 12, 16, 12)
            inner.setSpacing(3)
            for text, color, size in ((title_text, theme.TEXT, "10pt"), (prompt, theme.MUTED, "9pt")):
                l = QLabel(text)
                l.setStyleSheet(f"color:{color}; font-size:{size};")
                l.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
                inner.addWidget(l)
            b.clicked.connect(lambda _=False, p=prompt: self.suggestion.emit(p))
            grid.addWidget(b, i // 2, i % 2)
        lay.addWidget(grid_host, alignment=Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(2)

    def set_setup_items(self, items: list[tuple[str, str, Callable[[], None]]]) -> None:
        while self.setup_box.count():
            w = self.setup_box.takeAt(0).widget()
            if w:
                w.deleteLater()
        for text, button, cb in items:
            card = QFrame(objectName="Card")
            row = QHBoxLayout(card)
            row.setContentsMargins(16, 10, 10, 10)
            mark = QLabel()
            mark.setFixedSize(6, 6)
            mark.setStyleSheet(f"background:{theme.ACCENT}; border-radius:3px;")
            row.addWidget(mark)
            l = QLabel(text)
            l.setObjectName("Secondary")
            l.setWordWrap(True)
            row.addWidget(l, 1)
            b = QPushButton(button)
            b.clicked.connect(cb)
            row.addWidget(b)
            card.setFixedWidth(self.WIDTH)
            self.setup_box.addWidget(card, alignment=Qt.AlignmentFlag.AlignHCenter)


class ChatView(QScrollArea):
    def __init__(self) -> None:
        super().__init__(objectName="ChatScroll")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget(objectName="ChatContainer")
        outer = QHBoxLayout(container)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addStretch(1)
        self.column = QWidget()
        self.column.setMaximumWidth(820)
        self.column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.layout_ = QVBoxLayout(self.column)
        self.layout_.setContentsMargins(28, 24, 28, 24)
        self.layout_.setSpacing(8)
        self.layout_.addStretch(1)
        outer.addWidget(self.column, 8)
        outer.addStretch(1)
        self.setWidget(container)
        self._stick = True
        self.verticalScrollBar().rangeChanged.connect(self._on_range)
        self.verticalScrollBar().valueChanged.connect(self._on_scroll)

    def _on_scroll(self, value: int) -> None:
        bar = self.verticalScrollBar()
        self._stick = value >= bar.maximum() - 40

    def _on_range(self, _min: int, maximum: int) -> None:
        if self._stick:
            self.verticalScrollBar().setValue(maximum)

    def add(self, widget: QWidget) -> QWidget:
        self.layout_.insertWidget(self.layout_.count() - 1, widget)
        return widget

    def clear(self) -> None:
        while self.layout_.count() > 1:
            item = self.layout_.takeAt(0)
            if item.widget():
                item.widget().hide()
                item.widget().deleteLater()
        self._stick = True

    def scroll_to_end(self) -> None:
        self._stick = True
        QTimer.singleShot(30, lambda: self.verticalScrollBar().setValue(self.verticalScrollBar().maximum()))
