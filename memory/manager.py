"""Facade over the repositories: conversations, tasks, projects and long-term memory."""
from __future__ import annotations

from pathlib import Path

from memory.database import Database
from memory.models import MemoryRecord, Project
from memory.repository import (
    ConversationRepo, MemoryRepo, MessageRepo, PreferenceRepo, ProjectRepo, TaskRepo, ToolExecutionRepo,
)

ACTIVE_PROJECT_KEY = "active_project_id"


class MemoryManager:
    def __init__(self, db: Database) -> None:
        self.db = db
        self.conversations = ConversationRepo(db)
        self.messages = MessageRepo(db)
        self.tasks = TaskRepo(db)
        self.tool_executions = ToolExecutionRepo(db)
        self.projects = ProjectRepo(db)
        self.preferences = PreferenceRepo(db)
        self.memories = MemoryRepo(db)

    # ---- projects
    def active_project(self) -> Project | None:
        pid = self.preferences.get(ACTIVE_PROJECT_KEY)
        return self.projects.get(pid) if pid else None

    def set_active_project(self, project: Project | None) -> None:
        if project is None:
            self.preferences.delete(ACTIVE_PROJECT_KEY)
        else:
            self.preferences.set(ACTIVE_PROJECT_KEY, project.id)

    def project_for_path(self, path: Path) -> Project | None:
        return self.projects.by_path(str(path))

    # ---- long-term memory
    def relevant_memories(self, project_id: str | None, limit: int = 25) -> list[MemoryRecord]:
        return self.memories.list(project_id=project_id, include_global=True, limit=limit)

    def recent_task_summaries(self, project_id: str, limit: int = 5) -> list[str]:
        out = []
        for t in self.tasks.list(limit=limit, project_id=project_id):
            if t.summary:
                out.append(f"[{t.started_at[:16]}] {t.request[:120]} -> {t.status}: {t.summary[:300]}")
        return out

    # ---- data controls
    def delete_all_history(self) -> None:
        self.conversations.delete_all()
        self.db.execute("DELETE FROM tasks")
