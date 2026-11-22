"""Tool contract: validated inputs, structured outputs, declared permission needs."""
from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar

from pydantic import BaseModel, Field

from services.permissions import PathAccessError, PathZone, ResolvedPath, WorkspaceGuard
from services.settings import Settings

if TYPE_CHECKING:
    from agent.state import TaskState
    from memory.manager import MemoryManager


class Risk(str, Enum):
    READ = "read"
    WRITE = "write"
    EXECUTE = "execute"
    DESTRUCTIVE = "destructive"


class ToolResult(BaseModel):
    ok: bool
    output: str
    data: dict[str, Any] = Field(default_factory=dict)
    files_changed: list[str] = Field(default_factory=list)
    command: str | None = None

    @classmethod
    def fail(cls, message: str, **data: Any) -> "ToolResult":
        return cls(ok=False, output=message, data=data)


class PermissionRequest(BaseModel):
    tool: str
    action: str
    reason: str
    risk: Risk
    resources: list[str] = Field(default_factory=list)
    command: str | None = None
    preview: str | None = None
    grant_key: str | None = None  # if set, user may approve for the rest of the task


class Decision(BaseModel):
    kind: str  # "allow" | "ask" | "deny"
    reason: str = ""
    request: PermissionRequest | None = None

    @classmethod
    def allow(cls) -> "Decision":
        return cls(kind="allow")

    @classmethod
    def deny(cls, reason: str) -> "Decision":
        return cls(kind="deny", reason=reason)

    @classmethod
    def ask(cls, request: PermissionRequest) -> "Decision":
        return cls(kind="ask", request=request)


@dataclass
class ToolContext:
    settings: Settings
    guard: WorkspaceGuard
    memory: "MemoryManager"
    state: "TaskState"
    data_dir: Path
    emit: Callable[[str, dict], None] = lambda _t, _d: None
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def project_path(self) -> Path | None:
        project = self.memory.active_project()
        return Path(project.path) if project else None

    def resolve(self, raw: str | None) -> ResolvedPath:
        return self.guard.resolve(raw, self.project_path)


def _clean_schema(schema: dict) -> dict:
    schema = copy.deepcopy(schema)

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            node.pop("title", None)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    schema.setdefault("properties", {})
    return schema


class Tool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    Args: ClassVar[type[BaseModel]]
    risk: ClassVar[Risk] = Risk.READ
    concurrent_safe: ClassVar[bool] = False

    def schema(self) -> dict:
        return _clean_schema(self.Args.model_json_schema())

    def label(self, args: BaseModel) -> str:
        return f"Running {self.name}"

    @abstractmethod
    async def authorize(self, args: BaseModel, ctx: ToolContext) -> Decision: ...

    @abstractmethod
    async def run(self, args: BaseModel, ctx: ToolContext) -> ToolResult: ...


# ------------------------------------------------------------- shared helpers

def path_decision(
    tool: Tool, ctx: ToolContext, target: ResolvedPath, *, write: bool, action: str, preview: str | None = None,
    always_ask: bool = False,
) -> Decision:
    """Standard filesystem permission rule used by every path-based tool."""
    p = str(target.path)
    if target.zone is PathZone.PROTECTED:
        return Decision.deny(f"'{p}' is a protected system or credential location. ORBIT will not access it.")
    if ctx.state.has_grant(f"path:{p}"):
        return Decision.allow()
    if target.zone is PathZone.OUTSIDE:
        scope = target.path if target.path.is_dir() else target.path.parent
        key = f"{'write' if write else 'read'}_outside:{scope}"
        if ctx.state.has_grant(key):
            return Decision.allow()
        return Decision.ask(PermissionRequest(
            tool=tool.name, action=action, risk=tool.risk, resources=[p], preview=preview,
            reason=f"This location is outside your approved workspace ({', '.join(map(str, ctx.guard.roots)) or 'none configured'}).",
            grant_key=key,
        ))
    if target.sensitive:
        return Decision.ask(PermissionRequest(
            tool=tool.name, action=action, risk=tool.risk, resources=[p], preview=preview,
            reason="This file may contain secrets or credentials.",
        ))
    if always_ask:
        return Decision.ask(PermissionRequest(
            tool=tool.name, action=action, risk=tool.risk, resources=[p], preview=preview,
            reason="This operation changes existing data.", grant_key=None if tool.risk is Risk.DESTRUCTIVE else f"{tool.name}:workspace",
        ))
    return Decision.allow()


def safe_resolve(ctx: ToolContext, raw: str | None) -> ResolvedPath | Decision:
    try:
        return ctx.resolve(raw)
    except PathAccessError as exc:
        return Decision.deny(str(exc))


def truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    tail = limit - head
    return f"{text[:head]}\n\n... [{len(text) - limit} characters truncated] ...\n\n{text[-tail:]}"
