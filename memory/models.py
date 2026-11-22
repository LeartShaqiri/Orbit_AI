"""Persistent record models."""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class Conversation(BaseModel):
    id: str
    title: str
    project_id: str | None = None
    created_at: str
    updated_at: str


class Project(BaseModel):
    id: str
    name: str
    path: str
    languages: list[str] = Field(default_factory=list)
    frameworks: list[str] = Field(default_factory=list)
    structure: str = ""
    instructions: str = ""
    created_at: str = ""
    updated_at: str = ""


class TaskRecord(BaseModel):
    id: str
    conversation_id: str | None
    project_id: str | None
    request: str
    status: str
    summary: str | None = None
    report: dict[str, Any] | None = None
    steps: int = 0
    provider: str | None = None
    model: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    error: str | None = None
    started_at: str
    finished_at: str | None = None


class ToolExecutionRecord(BaseModel):
    id: int
    task_id: str | None
    call_id: str | None
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    status: str
    permission: str | None
    output: str | None
    started_at: str
    duration_ms: int | None


class MemoryRecord(BaseModel):
    id: int
    kind: str
    content: str
    project_id: str | None = None
    source_task_id: str | None = None
    created_at: str
