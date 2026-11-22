"""Task state and the event model the engine emits to any UI."""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class TaskStatus(str, Enum):
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    LIMIT_REACHED = "limit_reached"


class EventType(str, Enum):
    TASK_STARTED = "task_started"
    STATUS = "status"
    TEXT_DELTA = "text_delta"
    ASSISTANT_TEXT = "assistant_text"
    TOOL_STARTED = "tool_started"
    TOOL_FINISHED = "tool_finished"
    APPROVAL_REQUIRED = "approval_required"
    APPROVAL_RESOLVED = "approval_resolved"
    PLAN_UPDATED = "plan_updated"
    PROJECT_CHANGED = "project_changed"
    TASK_FINISHED = "task_finished"
    ERROR = "error"


@dataclass
class AgentEvent:
    type: EventType
    task_id: str | None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class PlanStep:
    title: str
    status: str = "pending"  # pending | in_progress | done | failed | skipped


@dataclass
class TaskState:
    conversation_id: str
    request: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    status: TaskStatus = TaskStatus.RUNNING
    steps: int = 0
    started: float = field(default_factory=time.monotonic)
    approval_wait: float = 0.0
    goal: str = ""
    plan: list[PlanStep] = field(default_factory=list)
    files_changed: list[str] = field(default_factory=list)
    commands: list[dict[str, Any]] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    tools_used: int = 0
    grants: set[str] = field(default_factory=set)
    input_tokens: int = 0
    output_tokens: int = 0

    def has_grant(self, key: str | None) -> bool:
        return key is not None and key in self.grants

    def active_seconds(self) -> float:
        return time.monotonic() - self.started - self.approval_wait

    def record_file(self, path: str) -> None:
        if path not in self.files_changed:
            self.files_changed.append(path)

    def report(self) -> dict[str, Any]:
        return {
            "status": self.status.value,
            "steps": self.steps,
            "tools_used": self.tools_used,
            "files_changed": list(self.files_changed),
            "commands": list(self.commands),
            "failures": list(self.failures),
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "seconds": round(self.active_seconds(), 1),
        }
