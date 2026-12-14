"""Main window: wires sidebar, conversation, activity panel and input to the engine bridge."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFileDialog, QFrame, QHBoxLayout, QLabel, QMainWindow, QPlainTextEdit, QPushButton, QStatusBar, QVBoxLayout,
    QWidget,
)

from agent.state import AgentEvent, EventType
from app import theme
from app.bridge import EngineBridge
from app.chat_view import (
    ApprovalCard, AssistantMessage, ChatView, EmptyState, ErrorCard, ReportCard, ToolCard, UserMessage,
)
from app.dialogs import MemoryDialog, ProjectsDialog, SettingsDialog, TaskHistoryDialog
from app.mascot import mascot_icon
from app.panels import ActivityPanel, Sidebar
from memory.manager import MemoryManager
from services import secrets
from services.settings import SettingsStore

STATE_COLORS = {"thinking": theme.TEXT, "working": theme.ACCENT, "waiting_approval": theme.WARN,
                "idle": theme.TEXT}
MASCOT_FOR = {"thinking": "thinking", "working": "working", "waiting_approval": "approval"}


class InputBox(QPlainTextEdit):
    def __init__(self, on_submit) -> None:
        super().__init__(objectName="Input")
        self._submit = on_submit
        self.setPlaceholderText("Ask ORBIT or give it a task…")
        self.setToolTip("Enter to send, Shift+Enter for a new line")
        self.setTabChangesFocus(True)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().contentsChanged.connect(self._grow)
        self._grow()

    def keyPressEvent(self, e) -> None:
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not e.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self._submit()
            return
        super().keyPressEvent(e)

    def _grow(self) -> None:
        total = self.document().lineCount()
        lines = max(1, min(8, total))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded if total > 8
                                        else Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedHeight(int(lines * self.fontMetrics().lineSpacing() + 2 * self.document().documentMargin() + 10))


class MainWindow(QMainWindow):
    def __init__(self, store: SettingsStore, memory: MemoryManager, bridge: EngineBridge, data_dir: Path) -> None:
        super().__init__()
        self.store, self.memory, self.bridge, self.data_dir = store, memory, bridge, data_dir
        self.conversation_id: str | None = None
        self.attachments: list[str] = []
        self._assistant: AssistantMessage | None = None
        self._tool_cards: dict[str, ToolCard] = {}
        self._approvals: dict[str, ApprovalCard] = {}
        self._connection = "unknown"
        self.keep_alive = False
        self._echoed = False
        self._empty = None

        self.setWindowTitle("ORBIT")
        self.setWindowIcon(mascot_icon())
        self.resize(1360, 860)
        self.setMinimumSize(1000, 620)

        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        self.sidebar = Sidebar()
        h.addWidget(self.sidebar)

        center = QWidget()
        cv = QVBoxLayout(center)
        cv.setContentsMargins(0, 0, 0, 0)
        cv.setSpacing(0)
        self.chat = ChatView()
        cv.addWidget(self.chat, 1)
        cv.addWidget(self._build_input())
        h.addWidget(center, 1)
        self.activity = ActivityPanel()
        h.addWidget(self.activity)
        self.setCentralWidget(root)
        self._build_status()

        self.sidebar.new_chat.connect(self.new_conversation)
        self.sidebar.open_conversation.connect(self.open_conversation)
        self.sidebar.delete_conversation.connect(self.delete_conversation)
        self.sidebar.open_settings.connect(self.open_settings)
        self.sidebar.open_projects.connect(self.open_projects)
        self.sidebar.open_memory.connect(lambda: MemoryDialog(self.memory, self).exec())
        self.sidebar.open_history.connect(lambda: TaskHistoryDialog(self.memory, self).exec())
        bridge.event.connect(self.on_event)
        bridge.busy_changed.connect(self._on_busy)
        bridge.connection_result.connect(self._on_connection)

        QShortcut(QKeySequence("Ctrl+N"), self, activated=self.new_conversation)
        QShortcut(QKeySequence("Ctrl+,"), self, activated=self.open_settings)
        QShortcut(QKeySequence("Escape"), self, activated=self._stop)
        QShortcut(QKeySequence("Ctrl+L"), self, activated=lambda: self.input.setFocus())

        self.refresh_conversations()
        self.new_conversation()

    # ------------------------------------------------------------- layout
    def _build_input(self) -> QWidget:
        wrap = QWidget()
        outer = QHBoxLayout(wrap)
        outer.setContentsMargins(24, 8, 24, 16)
        outer.addStretch(1)
        col = QVBoxLayout()
        self.chips = QLabel(objectName="Muted")
        self.chips.setVisible(False)
        self.chips.setWordWrap(True)
        col.addWidget(self.chips)
        self.frame = QFrame(objectName="InputFrame")
        self.frame.setMaximumWidth(860)
        fl = QHBoxLayout(self.frame)
        fl.setContentsMargins(10, 6, 8, 6)
        self.attach_btn = QPushButton("Attach", objectName="Ghost")
        self.attach_btn.setToolTip("Attach files for ORBIT to read in this message")
        self.attach_btn.clicked.connect(self._attach)
        fl.addWidget(self.attach_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        self.input = InputBox(self._send)
        self.input.installEventFilter(self)
        self.input.textChanged.connect(self._listening)
        fl.addWidget(self.input, 1)
        voice = QPushButton("Voice", objectName="Ghost")
        voice.setEnabled(False)
        voice.setToolTip("Voice input is coming in a future release")
        fl.addWidget(voice, alignment=Qt.AlignmentFlag.AlignBottom)
        self.send_btn = QPushButton("Send", objectName="Primary")
        self.send_btn.setMinimumWidth(76)
        self.send_btn.clicked.connect(self._send_or_stop)
        fl.addWidget(self.send_btn, alignment=Qt.AlignmentFlag.AlignBottom)
        col.addWidget(self.frame)
        holder = QWidget()
        holder.setLayout(col)
        holder.setMaximumWidth(860)
        outer.addWidget(holder, 8)
        outer.addStretch(1)
        return wrap

    def _build_status(self) -> None:
        bar = QStatusBar()
        self.st_agent = QLabel()
        self.st_provider = QLabel()
        self.st_conn = QLabel()
        self.st_project = QLabel()
        self.st_workspace = QLabel()
        for w in (self.st_agent, self.st_provider, self.st_conn, self.st_project, self.st_workspace):
            bar.addWidget(w)
        self.setStatusBar(bar)
        self._set_agent_state("idle", "Ready")
        self.refresh_status()

    def eventFilter(self, obj, event) -> bool:
        if obj is self.input and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            self.frame.setProperty("focused", event.type() == QEvent.Type.FocusIn)
            self.frame.style().unpolish(self.frame)
            self.frame.style().polish(self.frame)
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------- status
    def refresh_status(self) -> None:
        s = self.store.get()
        name = {"anthropic": "Claude", "openai": "OpenAI", "compatible": "Local" if s.is_local_endpoint
                else "Custom API"}[s.provider]
        self.st_provider.setText(f"{name} · {s.active_model}")
        src = secrets.key_source(s.provider) or ("local server" if s.is_local_endpoint else None)
        if self._connection == "ok":
            self.st_conn.setText(f"<span style='color:{theme.SUCCESS}'>●</span> CONNECTED")
        elif self._connection == "error":
            self.st_conn.setText(f"<span style='color:{theme.DANGER}'>●</span> CONNECTION ERROR")
        elif src:
            self.st_conn.setText(f"<span style='color:{theme.TEXT_2}'>●</span> READY")
        else:
            self.st_conn.setText(f"<span style='color:{theme.WARN}'>●</span> NO API KEY")
        p = self.memory.active_project()
        self.st_project.setText(f"Project: {p.name}" if p else "No active project")
        self.st_project.setToolTip(p.path if p else "Set one in Projects")
        self.st_workspace.setText(f"Workspace: {len(s.workspace_roots)} folder(s)" if s.workspace_roots
                                  else f"<span style='color:{theme.WARN}'>No workspace folder</span>")

    def _set_agent_state(self, state: str, label: str) -> None:
        color = STATE_COLORS.get(state, theme.TEXT)
        self.st_agent.setText(f"<span style='color:{color}'>●</span> {label.upper()}")
        self.activity.set_status(label, color)

    def _on_connection(self, ok: bool, _msg: str) -> None:
        self._connection = "ok" if ok else "error"
        self.refresh_status()

    def _on_busy(self, busy: bool) -> None:
        self.send_btn.setText("Stop" if busy else "Send")
        self.send_btn.setObjectName("Stop" if busy else "Primary")
        self.send_btn.style().unpolish(self.send_btn)
        self.send_btn.style().polish(self.send_btn)
        self.send_btn.setToolTip("Cancel the running task (Esc)" if busy else "Send (Enter)")
        self.attach_btn.setEnabled(not busy)

    def _set_mascots(self, state: str, revert: int | None = None) -> None:
        self.sidebar.mascot.set_state(state, revert)
        if isinstance(getattr(self, "_empty", None), EmptyState):
            try:
                self._empty.mascot.set_state(state, revert)
            except RuntimeError:
                pass

    def _listening(self) -> None:
        if not self.bridge.busy and self.sidebar.mascot.state in ("idle", "listening"):
            self._set_mascots("listening" if self.input.toPlainText().strip() else "idle")

    # ------------------------------------------------------------- conversations
    def refresh_conversations(self) -> None:
        self.sidebar.set_conversations(self.memory.conversations.list(), self.conversation_id)

    def new_conversation(self) -> None:
        if self.bridge.busy:
            return
        self.conversation_id = None
        self.chat.clear()
        self.activity.reset()
        self._show_empty()
        self.refresh_conversations()
        self.input.setFocus()

    def _show_empty(self) -> None:
        self._empty = EmptyState()
        self._empty.suggestion.connect(lambda s: (self.input.setPlainText(s), self.input.setFocus()))
        s = self.store.get()
        items = []
        if not secrets.key_source(s.provider) and not s.is_local_endpoint:
            items.append(("Add an API key for your AI provider to start.", "Add key", self.open_settings))
        if not s.workspace_roots:
            items.append(("Choose a workspace folder ORBIT may work in.", "Choose folder", self._choose_workspace))
        self._empty.set_setup_items(items)
        self.chat.add(self._empty)

    def _choose_workspace(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose a workspace folder")
        if d:
            s = self.store.get()
            self.store.update(workspace_roots=[*s.workspace_roots, str(Path(d).resolve())])
            self.refresh_status()
            if self.conversation_id is None:
                self.new_conversation()

    def open_conversation(self, conv_id: str) -> None:
        if self.bridge.busy or conv_id == self.conversation_id:
            return
        self.conversation_id = conv_id
        self.chat.clear()
        self.activity.reset()
        self._empty = None
        messages = self.memory.messages.list(conv_id)
        results = {r.call_id: r for m in messages if m.role == "tool" for r in m.tool_results}
        for m in messages:
            if m.role == "user":
                self.chat.add(UserMessage(m.content))
            elif m.role == "assistant":
                if m.content:
                    self.chat.add(AssistantMessage(m.content))
                for c in m.tool_calls:
                    card = ToolCard(c.name, c.name.replace("_", " ").capitalize(), c.arguments)
                    r = results.get(c.id)
                    card.set_status("error" if (r and r.is_error) else "ok" if r else "error",
                                    r.content if r else "No result recorded")
                    self.chat.add(card)
        self.chat.scroll_to_end()
        self.refresh_conversations()

    def delete_conversation(self, conv_id: str) -> None:
        if self.bridge.busy and conv_id == self.conversation_id:
            return
        self.memory.conversations.delete(conv_id)
        if conv_id == self.conversation_id:
            self.new_conversation()
        else:
            self.refresh_conversations()

    # ------------------------------------------------------------- actions
    def _attach(self) -> None:
        files, _ = QFileDialog.getOpenFileNames(self, "Attach files")
        if files:
            self.attachments.extend(f for f in files if f not in self.attachments)
            self.chips.setText("Attached: " + ", ".join(Path(f).name for f in self.attachments) + "   (cleared after sending)")
            self.chips.setVisible(True)

    def _send_or_stop(self) -> None:
        if self.bridge.busy:
            self._stop()
        else:
            self._send()

    def _stop(self) -> None:
        if self.bridge.busy:
            self.bridge.cancel()
            self._set_agent_state("idle", "Cancelling…")

    def _send(self) -> None:
        text = self.input.toPlainText().strip()
        if not text or self.bridge.busy:
            return
        if self._empty is not None:
            self.chat.clear()
            self._empty = None
        self.activity.reset()
        self.chat.add(UserMessage(text, [Path(a).name for a in self.attachments]))
        self.chat.scroll_to_end()
        attachments, self.attachments = self.attachments, []
        self.chips.setVisible(False)
        self.input.clear()
        self._assistant = None
        self._tool_cards.clear()
        self._echoed = True
        self.bridge.submit(self.conversation_id, text, attachments)

    def open_settings(self) -> None:
        SettingsDialog(self.store, self.memory, self.bridge, self.data_dir, self).exec()
        self._connection = "unknown" if self._connection != "ok" else self._connection
        self.refresh_status()
        if self.conversation_id is None and not self.bridge.busy:
            self.new_conversation()

    def open_projects(self) -> None:
        ProjectsDialog(self.store, self.memory, self).exec()
        self.refresh_status()

    def _approve(self, request_id: str, approved: bool, remember: bool) -> None:
        self.bridge.resolve_approval(request_id, approved, remember)

    # ------------------------------------------------------------- engine events
    def on_event(self, ev: AgentEvent) -> None:
        d = ev.data
        t = ev.type
        if t is EventType.TASK_STARTED:
            if not self._echoed:
                if d["conversation_id"] != self.conversation_id or self._empty is not None:
                    self.chat.clear()
                    self.activity.reset()
                    self._empty = None
                self.chat.add(UserMessage(d.get("request", "")))
                self._assistant = None
                self._tool_cards.clear()
            self._echoed = False
            self.conversation_id = d["conversation_id"]
            self.refresh_conversations()
            self.activity.log("Task started", color=theme.TEXT)
        elif t is EventType.STATUS:
            self._set_agent_state(d.get("state", "idle"), d.get("label", ""))
            if d.get("state") in MASCOT_FOR:
                self._set_mascots(MASCOT_FOR[d["state"]])
            if d.get("state") == "thinking":
                self.activity.log(d.get("label", "Thinking"))
        elif t is EventType.TEXT_DELTA:
            if self._assistant is None:
                self._assistant = self.chat.add(AssistantMessage())  # type: ignore[assignment]
            self._assistant.append(d["text"])
        elif t is EventType.ASSISTANT_TEXT:
            if self._assistant is None:
                self._assistant = self.chat.add(AssistantMessage())  # type: ignore[assignment]
            self._assistant.set_text(d["text"])
            self._assistant = None
        elif t is EventType.TOOL_STARTED:
            self._assistant = None
            card = ToolCard(d["tool"], d.get("label", d["tool"]), d.get("args"))
            self._tool_cards[d["call_id"]] = card
            self.chat.add(card)
            self.activity.log(d.get("label", d["tool"]), key=d["call_id"])
        elif t is EventType.TOOL_FINISHED:
            card = self._tool_cards.get(d["call_id"])
            status = d.get("status", "ok")
            if card:
                card.set_status(status, d.get("output", ""), d.get("duration_ms"))
            color = theme.SUCCESS if d.get("ok") else theme.DANGER if status in ("error", "denied", "timeout") else theme.WARN
            self.activity.update_entry(d["call_id"], {"ok": "done", "error": "failed", "denied": "denied by policy",
                                                      "rejected": "rejected", "timeout": "timed out"}.get(status, status), color)
        elif t is EventType.APPROVAL_REQUIRED:
            card = ApprovalCard(d["request_id"], d["request"])
            card.decided.connect(self._approve)
            self._approvals[d["request_id"]] = card
            self.chat.add(card)
            self.chat.scroll_to_end()
            self.activity.log(f"Waiting for approval: {d['request'].get('action', '')}", color=theme.WARN)
            card.approve_btn.setFocus()
            self.raise_()
            self.activateWindow()
        elif t is EventType.APPROVAL_RESOLVED:
            card = self._approvals.pop(d["request_id"], None)
            if card and card.reject_btn.isEnabled():
                card.mark(d.get("approved"))
            self.activity.log("Approved" if d.get("approved") else "Rejected",
                              color=theme.SUCCESS if d.get("approved") else theme.DANGER)
        elif t is EventType.PLAN_UPDATED:
            self.activity.set_plan(d.get("goal", ""), d.get("steps", []))
        elif t is EventType.PROJECT_CHANGED:
            self.refresh_status()
            self.activity.log(f"Active project: {d['project']['name']}", color=theme.TEXT)
        elif t is EventType.ERROR:
            action = ("Open settings", self.open_settings) if d.get("kind") in ("auth", "config") else None
            self.chat.add(ErrorCard(d.get("message", "Unknown error"), action))
            self.activity.log(d.get("message", "Error"), color=theme.DANGER)
            if d.get("kind") in ("auth", "connection"):
                self._connection = "error"
                self.refresh_status()
        elif t is EventType.TASK_FINISHED:
            self._finish(d)

    def _finish(self, d: dict) -> None:
        report = d["report"]
        self._assistant = None
        for card in self._approvals.values():
            card.mark(None)
        self._approvals.clear()
        if report.get("tools_used") or report["status"] != "completed":
            self.chat.add(ReportCard(report))
        status = report["status"]
        if status == "completed":
            self._set_mascots("success", 2500)
            if not d.get("error"):
                self._connection = "ok"
        elif status == "cancelled":
            self._set_mascots("idle")
        else:
            self._set_mascots("error", 5000)
        self._set_agent_state("idle", {"completed": "Ready", "cancelled": "Cancelled", "failed": "Task failed",
                                       "limit_reached": "Stopped at limit"}.get(status, "Ready"))
        self.activity.log(f"Task {status.replace('_', ' ')} in {report.get('seconds', 0)}s",
                          color=theme.SUCCESS if status == "completed" else theme.WARN)
        self.refresh_conversations()
        self.refresh_status()

    def quit_for_real(self) -> None:
        self.keep_alive = False
        self.close()

    def closeEvent(self, e) -> None:
        if self.keep_alive:
            e.ignore()
            self.hide()
            return
        self.bridge.shutdown()
        super().closeEvent(e)
