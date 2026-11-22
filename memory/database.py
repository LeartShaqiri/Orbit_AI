"""SQLite connection, schema migrations, transactions and backups."""
from __future__ import annotations

import logging
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

log = logging.getLogger(__name__)

MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE conversations (
        id TEXT PRIMARY KEY, title TEXT NOT NULL, project_id TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
        task_id TEXT, role TEXT NOT NULL, content TEXT NOT NULL DEFAULT '', context TEXT,
        tool_calls TEXT, tool_results TEXT, raw TEXT, created_at TEXT NOT NULL
    );
    CREATE INDEX idx_messages_conv ON messages(conversation_id, id);
    CREATE TABLE tasks (
        id TEXT PRIMARY KEY,
        conversation_id TEXT REFERENCES conversations(id) ON DELETE CASCADE,
        project_id TEXT, request TEXT NOT NULL, status TEXT NOT NULL, summary TEXT, report TEXT,
        steps INTEGER DEFAULT 0, provider TEXT, model TEXT,
        input_tokens INTEGER DEFAULT 0, output_tokens INTEGER DEFAULT 0,
        error TEXT, started_at TEXT NOT NULL, finished_at TEXT
    );
    CREATE INDEX idx_tasks_project ON tasks(project_id, started_at);
    CREATE TABLE tool_executions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        task_id TEXT REFERENCES tasks(id) ON DELETE CASCADE,
        call_id TEXT, tool TEXT NOT NULL, arguments TEXT, status TEXT NOT NULL, permission TEXT,
        output TEXT, started_at TEXT NOT NULL, duration_ms INTEGER
    );
    CREATE INDEX idx_tool_exec_task ON tool_executions(task_id);
    CREATE TABLE projects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, path TEXT NOT NULL UNIQUE,
        languages TEXT, frameworks TEXT, structure TEXT, instructions TEXT,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    );
    CREATE TABLE preferences (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT NOT NULL);
    CREATE TABLE memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, content TEXT NOT NULL,
        project_id TEXT, source_task_id TEXT, created_at TEXT NOT NULL
    );
    """,
]


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


class Database:
    """Single shared connection guarded by a re-entrant lock (UI and engine threads)."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path) if str(path) != ":memory:" else path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        if str(path) != ":memory:":
            self._conn.execute("PRAGMA journal_mode = WAL")
        self.migrate()

    @property
    def version(self) -> int:
        return int(self._conn.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self) -> None:
        with self._lock:
            current = self.version
            for index, script in enumerate(MIGRATIONS[current:], start=current + 1):
                log.info("Applying database migration v%d", index)
                self._conn.execute("BEGIN")
                try:
                    for statement in filter(str.strip, script.split(";")):
                        self._conn.execute(statement)
                    self._conn.execute(f"PRAGMA user_version = {index}")
                    self._conn.execute("COMMIT")
                except Exception:
                    self._conn.execute("ROLLBACK")
                    raise

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN")
            try:
                yield self._conn
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, params).fetchone()

    def backup(self, backup_dir: Path, keep: int = 5) -> Path | None:
        if self.path == ":memory:":
            return None
        backup_dir.mkdir(parents=True, exist_ok=True)
        target = backup_dir / f"orbit-{datetime.now():%Y%m%d-%H%M%S}.db"
        with self._lock:
            dest = sqlite3.connect(str(target))
            try:
                self._conn.backup(dest)
            finally:
                dest.close()
        for old in sorted(backup_dir.glob("orbit-*.db"))[:-keep]:
            try:
                old.unlink()
            except OSError:
                pass
        return target

    def close(self) -> None:
        with self._lock:
            self._conn.close()


def row_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None
