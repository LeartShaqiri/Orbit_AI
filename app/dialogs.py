"""Settings, projects, memory and task-history dialogs."""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
    QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox, QSplitter,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from app import theme
from memory.manager import MemoryManager
from services import secrets
from services.permissions import PathZone, WorkspaceGuard
from services.settings import EFFORT_LEVELS, SettingsStore
from tools.project_tools import register_project


def _table(headers: list[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    t.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.verticalHeader().setVisible(False)
    t.horizontalHeader().setStretchLastSection(True)
    return t


class SettingsDialog(QDialog):
    def __init__(self, store: SettingsStore, memory: MemoryManager, bridge, data_dir: Path, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("ORBIT Settings")
        self.resize(680, 560)
        self.store, self.memory, self.bridge, self.data_dir = store, memory, bridge, data_dir
        s = store.get()
        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs)

        # --- provider
        prov = QWidget()
        f = QFormLayout(prov)
        f.setVerticalSpacing(12)
        f.setHorizontalSpacing(16)
        self.form = f
        self.provider = QComboBox()
        self.provider.addItem("Free / local  (Ollama, OpenRouter, OpenAI-compatible)", "compatible")
        self.provider.addItem("Anthropic  (Claude)", "anthropic")
        self.provider.addItem("OpenAI", "openai")
        self.provider.setCurrentIndex(max(0, self.provider.findData(s.provider)))
        f.addRow("Provider", self.provider)
        self.rows: dict[str, list[QWidget]] = {"compatible": [], "anthropic": [], "openai": []}

        def add(group: str, label: str, widget: QWidget) -> None:
            f.addRow(label, widget)
            self.rows[group].append(widget)

        self.c_url = QLineEdit(s.compatible_base_url)
        self.c_url.setToolTip("Ollama: http://localhost:11434/v1   OpenRouter: https://openrouter.ai/api/v1")
        add("compatible", "Server URL", self.c_url)
        self.c_model = QLineEdit(s.compatible_model)
        self.c_model.setToolTip("Ollama examples: qwen2.5:7b, hermes3:8b, llama3.2:3b")
        add("compatible", "Model", self.c_model)
        self.a_model = QLineEdit(s.anthropic_model)
        add("anthropic", "Model", self.a_model)
        self.effort = QComboBox()
        self.effort.addItems(EFFORT_LEVELS)
        self.effort.setCurrentText(s.anthropic_effort)
        self.effort.setToolTip("Higher effort = more thorough reasoning, more tokens.")
        add("anthropic", "Effort", self.effort)
        self.fallbacks = QCheckBox("Fallback model when a request is declined (beta)")
        self.fallbacks.setChecked(s.anthropic_fallbacks)
        add("anthropic", "", self.fallbacks)
        self.o_model = QLineEdit(s.openai_model)
        add("openai", "Model", self.o_model)
        self.key_rows = {}
        for name, label in (("compatible", "API key (optional)"), ("anthropic", "API key"), ("openai", "API key")):
            box = QWidget()
            col = QVBoxLayout(box)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(4)
            row = QHBoxLayout()
            edit = QLineEdit()
            edit.setEchoMode(QLineEdit.EchoMode.Password)
            edit.setPlaceholderText("Stored in Windows Credential Manager" if name != "compatible"
                                    else "Not needed for Ollama on this PC")
            save = QPushButton("Save")
            remove = QPushButton("Remove")
            row.addWidget(edit, 1)
            row.addWidget(save)
            row.addWidget(remove)
            col.addLayout(row)
            src = QLabel(objectName="Mono")
            col.addWidget(src)
            save.clicked.connect(lambda _=False, n=name, e=edit: self._save_key(n, e))
            remove.clicked.connect(lambda _=False, n=name: self._remove_key(n))
            add(name, label, box)
            self.key_rows[name] = src
        self._refresh_key_sources()
        test_box = QWidget()
        test_row = QHBoxLayout(test_box)
        test_row.setContentsMargins(0, 6, 0, 0)
        self.test_btn = QPushButton("Test connection", objectName="Primary")
        self.test_btn.setToolTip("Saves settings, then sends a tiny real request to the selected provider")
        self.test_btn.clicked.connect(self._test)
        self.test_result = QLabel(objectName="Muted")
        self.test_result.setWordWrap(True)
        test_row.addWidget(self.test_btn)
        test_row.addWidget(self.test_result, 1)
        f.addRow("", test_box)
        bridge.connection_result.connect(self._on_test)
        self.provider.currentIndexChanged.connect(self._show_provider_rows)
        self._show_provider_rows()
        tabs.addTab(prov, "AI provider")

        # --- workspace
        ws = QWidget()
        wl = QVBoxLayout(ws)
        wl.addWidget(QLabel("ORBIT can read inside these folders without asking. Edits, execution and anything outside "
                            "them require approval.", wordWrap=True))
        self.roots = QListWidget()
        self.roots.addItems(s.workspace_roots)
        wl.addWidget(self.roots)
        r = QHBoxLayout()
        add = QPushButton("Add folder…")
        add.clicked.connect(self._add_root)
        rem = QPushButton("Remove selected")
        rem.clicked.connect(lambda: [self.roots.takeItem(self.roots.row(i)) for i in self.roots.selectedItems()])
        r.addWidget(add)
        r.addWidget(rem)
        r.addStretch(1)
        wl.addLayout(r)
        wl.addWidget(QLabel("Excluded folder names (one per line, skipped by searches):"))
        self.excluded = QPlainTextEdit("\n".join(s.excluded_dirs))
        wl.addWidget(self.excluded)
        tabs.addTab(ws, "Workspace")

        # --- safety
        safety = QWidget()
        sf = QFormLayout(safety)
        self.auto_edit = QCheckBox("Apply edits to existing workspace files without asking")
        self.auto_edit.setChecked(s.auto_approve_workspace_edits)
        sf.addRow("", self.auto_edit)
        sf.addRow("", QLabel("Deletion, execution, installs, network and out-of-workspace actions always ask.",
                             objectName="Muted"))
        self.max_steps = QSpinBox(minimum=1, maximum=200, value=s.max_steps)
        self.max_secs = QSpinBox(minimum=30, maximum=7200, value=s.max_task_seconds, suffix=" s")
        self.tool_to = QSpinBox(minimum=5, maximum=1800, value=s.tool_timeout_seconds, suffix=" s")
        self.cmd_to = QSpinBox(minimum=5, maximum=3600, value=s.command_timeout_seconds, suffix=" s")
        self.max_tokens = QSpinBox(minimum=5_000, maximum=5_000_000, singleStep=10_000, value=s.max_task_tokens)
        self.max_tokens.setGroupSeparatorShown(True)
        self.max_tokens.setToolTip("A task stops once its input + output tokens reach this budget.")
        sf.addRow("Max model turns per task", self.max_steps)
        sf.addRow("Token budget per task", self.max_tokens)
        sf.addRow("Max task duration", self.max_secs)
        sf.addRow("Tool timeout", self.tool_to)
        sf.addRow("Command timeout", self.cmd_to)
        tabs.addTab(safety, "Safety && limits")

        # --- data
        data = QWidget()
        dl = QVBoxLayout(data)
        dl.addWidget(QLabel(f"Data folder: {data_dir}", wordWrap=True,
                            textInteractionFlags=Qt.TextInteractionFlag.TextSelectableByMouse))
        dl.addWidget(QLabel("Contains the SQLite database, backups, logs (including the audit log), file backups made "
                            "before edits, and the recovery folder for deleted items. API keys are never stored here.",
                            objectName="Muted", wordWrap=True))
        for text, cb, danger in (("Open data folder", lambda: os.startfile(str(data_dir)), False),
                                 ("Back up database now", self._backup, False),
                                 ("Delete all conversations and task history…", self._wipe_history, True),
                                 ("Delete all memories…", self._wipe_memories, True)):
            b = QPushButton(text, objectName="Danger" if danger else "")
            b.clicked.connect(cb)
            dl.addWidget(b, alignment=Qt.AlignmentFlag.AlignLeft)
        dl.addStretch(1)
        tabs.addTab(data, "Data")

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def _show_provider_rows(self) -> None:
        current = self.provider.currentData()
        for group, widgets in self.rows.items():
            for w in widgets:
                self.form.setRowVisible(w, group == current)

    def _refresh_key_sources(self) -> None:
        for name, label in self.key_rows.items():
            src = secrets.key_source(name)
            label.setText(f"Configured via {src}" if src else "Not configured")
            label.setStyleSheet(f"color:{theme.SUCCESS if src else theme.MUTED};")

    def _save_key(self, name: str, edit: QLineEdit) -> None:
        key = edit.text().strip()
        if not key:
            return
        try:
            secrets.set_api_key(name, key)
            edit.clear()
        except Exception as exc:
            QMessageBox.warning(self, "ORBIT", f"Could not store the key: {exc}")
        self._refresh_key_sources()

    def _remove_key(self, name: str) -> None:
        secrets.delete_api_key(name)
        self._refresh_key_sources()

    def _add_root(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose a workspace folder")
        if d:
            d = str(Path(d).resolve())
            if WorkspaceGuard([]).zone_of(Path(d)) is PathZone.PROTECTED:
                QMessageBox.warning(self, "ORBIT", "That folder is a protected system location.")
                return
            if not self.roots.findItems(d, Qt.MatchFlag.MatchExactly):
                self.roots.addItem(d)

    def _collect(self) -> dict:
        return dict(
            provider=self.provider.currentData(), anthropic_model=self.a_model.text().strip() or "claude-opus-5-5",
            anthropic_effort=self.effort.currentText(), anthropic_fallbacks=self.fallbacks.isChecked(),
            openai_model=self.o_model.text().strip() or "gpt-5",
            compatible_base_url=self.c_url.text().strip() or "http://localhost:11434/v1",
            compatible_model=self.c_model.text().strip() or "qwen2.5:7b",
            workspace_roots=[self.roots.item(i).text() for i in range(self.roots.count())],
            excluded_dirs=[l.strip() for l in self.excluded.toPlainText().splitlines() if l.strip()],
            auto_approve_workspace_edits=self.auto_edit.isChecked(), max_steps=self.max_steps.value(),
            max_task_tokens=self.max_tokens.value(),
            max_task_seconds=self.max_secs.value(), tool_timeout_seconds=self.tool_to.value(),
            command_timeout_seconds=self.cmd_to.value(),
        )

    def _save(self) -> None:
        try:
            self.store.update(**self._collect())
        except Exception as exc:
            QMessageBox.warning(self, "ORBIT", f"Invalid settings: {exc}")
            return
        self.accept()

    def _test(self) -> None:
        try:
            self.store.update(**self._collect())
        except Exception as exc:
            self.test_result.setText(str(exc))
            return
        self.test_btn.setEnabled(False)
        self.test_result.setText("Testing…")
        self.test_result.setStyleSheet(f"color:{theme.MUTED};")
        self.bridge.test_connection()

    def _on_test(self, ok: bool, msg: str) -> None:
        try:
            self.test_btn.setEnabled(True)
            self.test_result.setText(msg)
            self.test_result.setStyleSheet(f"color:{theme.SUCCESS if ok else theme.DANGER};")
        except RuntimeError:
            pass  # dialog already closed

    def _backup(self) -> None:
        path = self.memory.db.backup(self.data_dir / "backups")
        QMessageBox.information(self, "ORBIT", f"Backup written to {path}")

    def _wipe_history(self) -> None:
        if QMessageBox.question(self, "Delete history", "Permanently delete all conversations, tasks and tool "
                                "execution records? Memories and projects are kept.") == QMessageBox.StandardButton.Yes:
            self.memory.delete_all_history()

    def _wipe_memories(self) -> None:
        if QMessageBox.question(self, "Delete memories", "Permanently delete all long-term memories?") == \
                QMessageBox.StandardButton.Yes:
            self.memory.memories.delete_all()


class ProjectsDialog(QDialog):
    def __init__(self, store: SettingsStore, memory: MemoryManager, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Projects")
        self.resize(820, 460)
        self.store, self.memory = store, memory
        lay = QVBoxLayout(self)
        self.active = QLabel()
        lay.addWidget(self.active)
        self.table = _table(["Name", "Path", "Languages", "Frameworks", "Instructions"])
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        for text, cb in (("Add project folder…", self._add), ("Set active", self._activate),
                         ("Clear active", self._clear), ("Edit instructions…", self._instructions),
                         ("Re-analyze", self._reanalyze), ("Remove", self._remove)):
            b = QPushButton(text)
            b.clicked.connect(cb)
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        self.projects = self.memory.projects.list()
        act = self.memory.active_project()
        self.active.setText(f"Active project: <b>{act.name}</b> — {act.path}" if act else "No active project.")
        self.table.setRowCount(len(self.projects))
        for i, p in enumerate(self.projects):
            for j, v in enumerate([p.name + ("  (active)" if act and act.id == p.id else ""), p.path,
                                   ", ".join(p.languages), ", ".join(p.frameworks), p.instructions[:80]]):
                self.table.setItem(i, j, QTableWidgetItem(v))
        self.table.resizeColumnsToContents()

    def _selected(self):
        rows = self.table.selectionModel().selectedRows()
        return self.projects[rows[0].row()] if rows else None

    def _add(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose a project folder")
        if not d:
            return
        path = Path(d).resolve()
        s = self.store.get()
        guard = WorkspaceGuard(s.workspace_roots)
        zone = guard.zone_of(path)
        if zone is PathZone.PROTECTED:
            QMessageBox.warning(self, "ORBIT", "That folder is a protected system location.")
            return
        if zone is PathZone.OUTSIDE:
            if QMessageBox.question(self, "Outside workspace", f"{path} is outside your workspace. Add it as a "
                                    "workspace folder so ORBIT can read it?") == QMessageBox.StandardButton.Yes:
                self.store.update(workspace_roots=[*s.workspace_roots, str(path)])
        project = register_project(self.memory, path, s.excluded_dirs)
        if self.memory.active_project() is None:
            self.memory.set_active_project(project)
        self._reload()

    def _activate(self) -> None:
        p = self._selected()
        if p:
            self.memory.set_active_project(p)
            self._reload()

    def _clear(self) -> None:
        self.memory.set_active_project(None)
        self._reload()

    def _instructions(self) -> None:
        p = self._selected()
        if not p:
            return
        text, ok = QInputDialog.getMultiLineText(self, "Project instructions",
                                                 f"Instructions ORBIT should follow in {p.name}:", p.instructions)
        if ok:
            self.memory.projects.set_instructions(p.id, text.strip())
            self._reload()

    def _reanalyze(self) -> None:
        p = self._selected()
        if p and Path(p.path).is_dir():
            register_project(self.memory, Path(p.path), self.store.get().excluded_dirs)
            self._reload()

    def _remove(self) -> None:
        p = self._selected()
        if p and QMessageBox.question(self, "Remove project", f"Forget project '{p.name}'? Files are not touched.") \
                == QMessageBox.StandardButton.Yes:
            act = self.memory.active_project()
            if act and act.id == p.id:
                self.memory.set_active_project(None)
            self.memory.projects.delete(p.id)
            self._reload()


class MemoryDialog(QDialog):
    def __init__(self, memory: MemoryManager, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Memory")
        self.resize(760, 420)
        self.memory = memory
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Long-term memories ORBIT includes as context. ORBIT only saves memories when you ask it "
                             "to remember something or state a lasting preference.", objectName="Muted", wordWrap=True))
        self.table = _table(["#", "Kind", "Scope", "Content", "Created"])
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        add = QPushButton("Add…")
        add.clicked.connect(self._add)
        delete = QPushButton("Delete selected", objectName="Danger")
        delete.clicked.connect(self._delete)
        row.addWidget(add)
        row.addWidget(delete)
        row.addStretch(1)
        lay.addLayout(row)
        self._reload()

    def _reload(self) -> None:
        names = {p.id: p.name for p in self.memory.projects.list()}
        self.recs = self.memory.memories.list()
        self.table.setRowCount(len(self.recs))
        for i, m in enumerate(self.recs):
            for j, v in enumerate([str(m.id), m.kind, names.get(m.project_id, "global") if m.project_id else "global",
                                   m.content, m.created_at[:16].replace("T", " ")]):
                self.table.setItem(i, j, QTableWidgetItem(v))
        self.table.resizeColumnsToContents()

    def _add(self) -> None:
        text, ok = QInputDialog.getText(self, "Add memory", "Fact or preference:")
        if ok and text.strip():
            if secrets.looks_like_secret(text):
                QMessageBox.warning(self, "ORBIT", "That looks like a secret. Secrets are never stored in memory.")
                return
            self.memory.memories.add("preference", text.strip(), None, None)
            self._reload()

    def _delete(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if rows:
            self.memory.memories.delete(self.recs[rows[0].row()].id)
            self._reload()


class TaskHistoryDialog(QDialog):
    def __init__(self, memory: MemoryManager, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Task history")
        self.resize(1000, 600)
        self.memory = memory
        lay = QVBoxLayout(self)
        split = QSplitter()
        self.table = _table(["Started", "Request", "Status", "Steps", "Tokens"])
        self.table.itemSelectionChanged.connect(self._show)
        split.addWidget(self.table)
        self.detail = QPlainTextEdit(objectName="Mono")
        self.detail.setReadOnly(True)
        split.addWidget(self.detail)
        split.setSizes([480, 520])
        lay.addWidget(split)
        self.tasks = memory.tasks.list(limit=500)
        self.table.setRowCount(len(self.tasks))
        for i, t in enumerate(self.tasks):
            for j, v in enumerate([t.started_at[:16].replace("T", " "), t.request[:90], t.status, str(t.steps),
                                   f"{t.input_tokens + t.output_tokens:,}"]):
                self.table.setItem(i, j, QTableWidgetItem(v))
        self.table.resizeColumnsToContents()
        if self.tasks:
            self.table.selectRow(0)
        else:
            self.detail.setPlainText("No tasks yet.")

    def _show(self) -> None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return
        t = self.tasks[rows[0].row()]
        lines = [f"Task {t.id}  [{t.status}]  {t.provider}/{t.model}", f"Request: {t.request}", ""]
        if t.error:
            lines += [f"Error: {t.error}", ""]
        if t.summary:
            lines += ["Summary:", t.summary, ""]
        if t.report:
            lines += ["Report:", json.dumps(t.report, indent=2), ""]
        lines.append("Tool executions:")
        for e in self.memory.tool_executions.for_task(t.id):
            lines += [f"- {e.started_at[11:19]} {e.tool} [{e.status}, permission: {e.permission}, {e.duration_ms} ms]",
                      f"  args: {json.dumps(e.arguments)[:400]}",
                      "  " + (e.output or "").replace("\n", "\n  ")[:1500], ""]
        self.detail.setPlainText("\n".join(lines))
