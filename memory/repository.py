"""Table-level repositories. Each owns one table; no business logic."""
from __future__ import annotations

import json
import uuid
from typing import Any

from memory.database import Database, now_iso
from memory.models import Conversation, MemoryRecord, Project, TaskRecord, ToolExecutionRecord
from providers.base import ChatMessage, ToolCall, ToolResultItem


def _dumps(value: Any) -> str | None:
    return None if value in (None, [], {}) else json.dumps(value, ensure_ascii=False, default=str)


def _loads(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return default


class ConversationRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, title: str, project_id: str | None = None) -> Conversation:
        ts = now_iso()
        conv = Conversation(id=uuid.uuid4().hex, title=title, project_id=project_id, created_at=ts, updated_at=ts)
        self.db.execute(
            "INSERT INTO conversations (id, title, project_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            (conv.id, conv.title, conv.project_id, ts, ts),
        )
        return conv

    def get(self, conv_id: str) -> Conversation | None:
        row = self.db.one("SELECT * FROM conversations WHERE id = ?", (conv_id,))
        return Conversation(**dict(row)) if row else None

    def list(self, limit: int = 200) -> list[Conversation]:
        rows = self.db.query("SELECT * FROM conversations ORDER BY updated_at DESC LIMIT ?", (limit,))
        return [Conversation(**dict(r)) for r in rows]

    def touch(self, conv_id: str, title: str | None = None) -> None:
        if title:
            self.db.execute("UPDATE conversations SET updated_at = ?, title = ? WHERE id = ?", (now_iso(), title, conv_id))
        else:
            self.db.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now_iso(), conv_id))

    def delete(self, conv_id: str) -> None:
        self.db.execute("DELETE FROM conversations WHERE id = ?", (conv_id,))

    def delete_all(self) -> None:
        self.db.execute("DELETE FROM conversations")


class MessageRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, conversation_id: str, msg: ChatMessage) -> int:
        cur = self.db.execute(
            "INSERT INTO messages (conversation_id, task_id, role, content, context, tool_calls, tool_results, raw, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                conversation_id, msg.task_id, msg.role, msg.content, msg.context,
                _dumps([c.model_dump() for c in msg.tool_calls]),
                _dumps([r.model_dump() for r in msg.tool_results]),
                _dumps(msg.raw), now_iso(),
            ),
        )
        return int(cur.lastrowid)

    def list(self, conversation_id: str) -> list[ChatMessage]:
        rows = self.db.query("SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (conversation_id,))
        return [
            ChatMessage(
                role=r["role"], content=r["content"] or "", context=r["context"], task_id=r["task_id"],
                tool_calls=[ToolCall(**c) for c in _loads(r["tool_calls"], [])],
                tool_results=[ToolResultItem(**t) for t in _loads(r["tool_results"], [])],
                raw=_loads(r["raw"], None),
            )
            for r in rows
        ]


class TaskRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, task_id: str, conversation_id: str, project_id: str | None, request: str,
               provider: str, model: str) -> None:
        self.db.execute(
            "INSERT INTO tasks (id, conversation_id, project_id, request, status, provider, model, started_at)"
            " VALUES (?, ?, ?, ?, 'running', ?, ?, ?)",
            (task_id, conversation_id, project_id, request, provider, model, now_iso()),
        )

    def finish(self, task_id: str, *, status: str, summary: str | None, report: dict, steps: int,
               input_tokens: int, output_tokens: int, error: str | None) -> None:
        self.db.execute(
            "UPDATE tasks SET status = ?, summary = ?, report = ?, steps = ?, input_tokens = ?, output_tokens = ?,"
            " error = ?, finished_at = ? WHERE id = ?",
            (status, summary, _dumps(report), steps, input_tokens, output_tokens, error, now_iso(), task_id),
        )

    def _rec(self, r) -> TaskRecord:
        d = dict(r)
        d["report"] = _loads(d.get("report"), None)
        return TaskRecord(**d)

    def list(self, limit: int = 200, project_id: str | None = None) -> list[TaskRecord]:
        if project_id:
            rows = self.db.query(
                "SELECT * FROM tasks WHERE project_id = ? ORDER BY started_at DESC LIMIT ?", (project_id, limit))
        else:
            rows = self.db.query("SELECT * FROM tasks ORDER BY started_at DESC LIMIT ?", (limit,))
        return [self._rec(r) for r in rows]

    def mark_interrupted(self) -> None:
        self.db.execute(
            "UPDATE tasks SET status = 'failed', error = 'Interrupted (application closed)', finished_at = ?"
            " WHERE status = 'running'", (now_iso(),))


class ToolExecutionRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, task_id: str | None, call_id: str, tool: str, arguments: dict, status: str,
            permission: str, output: str, started_at: str, duration_ms: int) -> None:
        self.db.execute(
            "INSERT INTO tool_executions (task_id, call_id, tool, arguments, status, permission, output, started_at,"
            " duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (task_id, call_id, tool, _dumps(arguments), status, permission, output[:8000], started_at, duration_ms),
        )

    def for_task(self, task_id: str) -> list[ToolExecutionRecord]:
        rows = self.db.query("SELECT * FROM tool_executions WHERE task_id = ? ORDER BY id", (task_id,))
        out = []
        for r in rows:
            d = dict(r)
            d["arguments"] = _loads(d.get("arguments"), {})
            out.append(ToolExecutionRecord(**d))
        return out


class ProjectRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def _rec(self, r) -> Project:
        d = dict(r)
        d["languages"] = _loads(d.get("languages"), [])
        d["frameworks"] = _loads(d.get("frameworks"), [])
        d["structure"] = d.get("structure") or ""
        d["instructions"] = d.get("instructions") or ""
        return Project(**d)

    def upsert(self, name: str, path: str, languages: list[str], frameworks: list[str], structure: str,
               instructions: str | None = None) -> Project:
        existing = self.by_path(path)
        ts = now_iso()
        if existing:
            self.db.execute(
                "UPDATE projects SET name = ?, languages = ?, frameworks = ?, structure = ?, updated_at = ?"
                + (", instructions = ?" if instructions is not None else "") + " WHERE id = ?",
                (name, _dumps(languages), _dumps(frameworks), structure, ts)
                + ((instructions,) if instructions is not None else ()) + (existing.id,),
            )
            return self.get(existing.id)  # type: ignore[return-value]
        pid = uuid.uuid4().hex[:12]
        self.db.execute(
            "INSERT INTO projects (id, name, path, languages, frameworks, structure, instructions, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, name, path, _dumps(languages), _dumps(frameworks), structure, instructions or "", ts, ts),
        )
        return self.get(pid)  # type: ignore[return-value]

    def get(self, pid: str) -> Project | None:
        row = self.db.one("SELECT * FROM projects WHERE id = ?", (pid,))
        return self._rec(row) if row else None

    def by_path(self, path: str) -> Project | None:
        row = self.db.one("SELECT * FROM projects WHERE lower(path) = lower(?)", (path,))
        return self._rec(row) if row else None

    def list(self) -> list[Project]:
        return [self._rec(r) for r in self.db.query("SELECT * FROM projects ORDER BY updated_at DESC")]

    def set_instructions(self, pid: str, instructions: str) -> None:
        self.db.execute("UPDATE projects SET instructions = ?, updated_at = ? WHERE id = ?", (instructions, now_iso(), pid))

    def delete(self, pid: str) -> None:
        self.db.execute("DELETE FROM projects WHERE id = ?", (pid,))


class PreferenceRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.one("SELECT value FROM preferences WHERE key = ?", (key,))
        return _loads(row["value"], default) if row else default

    def set(self, key: str, value: Any) -> None:
        self.db.execute(
            "INSERT INTO preferences (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, json.dumps(value), now_iso()),
        )

    def delete(self, key: str) -> None:
        self.db.execute("DELETE FROM preferences WHERE key = ?", (key,))


class MemoryRepo:
    def __init__(self, db: Database) -> None:
        self.db = db

    def add(self, kind: str, content: str, project_id: str | None, source_task_id: str | None) -> MemoryRecord:
        cur = self.db.execute(
            "INSERT INTO memories (kind, content, project_id, source_task_id, created_at) VALUES (?, ?, ?, ?, ?)",
            (kind, content, project_id, source_task_id, now_iso()),
        )
        return self.get(int(cur.lastrowid))  # type: ignore[return-value]

    def get(self, mid: int) -> MemoryRecord | None:
        row = self.db.one("SELECT * FROM memories WHERE id = ?", (mid,))
        return MemoryRecord(**dict(row)) if row else None

    def list(self, project_id: str | None = None, include_global: bool = True, limit: int = 500) -> list[MemoryRecord]:
        if project_id and include_global:
            rows = self.db.query(
                "SELECT * FROM memories WHERE project_id = ? OR project_id IS NULL ORDER BY id DESC LIMIT ?",
                (project_id, limit))
        elif project_id:
            rows = self.db.query("SELECT * FROM memories WHERE project_id = ? ORDER BY id DESC LIMIT ?", (project_id, limit))
        else:
            rows = self.db.query("SELECT * FROM memories ORDER BY id DESC LIMIT ?", (limit,))
        return [MemoryRecord(**dict(r)) for r in rows]

    def search(self, query: str, limit: int = 20) -> list[MemoryRecord]:
        terms = [t for t in query.lower().split() if len(t) > 1][:8]
        if not terms:
            return self.list(limit=limit)
        clause = " OR ".join("lower(content) LIKE ?" for _ in terms)
        rows = self.db.query(
            f"SELECT * FROM memories WHERE {clause} ORDER BY id DESC LIMIT ?", tuple(f"%{t}%" for t in terms) + (limit,))
        return [MemoryRecord(**dict(r)) for r in rows]

    def delete(self, mid: int) -> bool:
        return self.db.execute("DELETE FROM memories WHERE id = ?", (mid,)).rowcount > 0

    def delete_all(self) -> None:
        self.db.execute("DELETE FROM memories")
