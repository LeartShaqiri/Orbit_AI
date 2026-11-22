"""Long-term memory tools: explicit, inspectable, never storing secrets."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from services.secrets import looks_like_secret
from tools.base import Decision, PermissionRequest, Risk, Tool, ToolContext, ToolResult


class RememberArgs(BaseModel):
    content: str = Field(..., min_length=3, max_length=1000, description="A durable fact or preference, in one sentence.")
    kind: Literal["preference", "fact", "project_note"] = "fact"
    project_scoped: bool = Field(False, description="Attach to the active project instead of global memory.")


class RememberTool(Tool):
    name = "remember"
    description = ("Save a durable fact or preference to long-term memory. Only use when the user asks you to "
                   "remember something or states a lasting preference. Never store secrets or passwords.")
    Args = RememberArgs
    risk = Risk.WRITE

    def label(self, args: RememberArgs) -> str:
        return "Saving to memory"

    async def authorize(self, args: RememberArgs, ctx: ToolContext) -> Decision:
        if looks_like_secret(args.content) or any(w in args.content.lower() for w in ("password", "api key", "token:")):
            return Decision.deny("Refusing to store something that looks like a secret or credential.")
        return Decision.allow()

    async def run(self, args: RememberArgs, ctx: ToolContext) -> ToolResult:
        project = ctx.memory.active_project() if args.project_scoped else None
        if args.project_scoped and project is None:
            return ToolResult.fail("No active project; set one first or store this as a global memory.")
        rec = ctx.memory.memories.add(args.kind, args.content.strip(), project.id if project else None, ctx.state.id)
        scope = f"project '{project.name}'" if project else "global memory"
        return ToolResult(ok=True, output=f"Saved memory #{rec.id} to {scope}: {rec.content}", data={"id": rec.id})


class SearchMemoryArgs(BaseModel):
    query: str = Field("", description="Words to look for. Empty returns recent memories.")


class SearchMemoryTool(Tool):
    name = "search_memory"
    description = "Search ORBIT's long-term memory records."
    Args = SearchMemoryArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args) -> str:
        return "Searching memory"

    async def authorize(self, args, ctx) -> Decision:
        return Decision.allow()

    async def run(self, args: SearchMemoryArgs, ctx: ToolContext) -> ToolResult:
        recs = ctx.memory.memories.search(args.query)
        if not recs:
            return ToolResult(ok=True, output="No matching memories.")
        return ToolResult(ok=True, output="\n".join(
            f"#{r.id} [{r.kind}{', project ' + r.project_id if r.project_id else ''}] {r.content}" for r in recs))


class ForgetArgs(BaseModel):
    memory_id: int


class ForgetMemoryTool(Tool):
    name = "forget_memory"
    description = "Delete a long-term memory record by id. Requires user approval."
    Args = ForgetArgs
    risk = Risk.DESTRUCTIVE

    def label(self, args) -> str:
        return f"Forgetting memory #{args.memory_id}"

    async def authorize(self, args: ForgetArgs, ctx: ToolContext) -> Decision:
        rec = ctx.memory.memories.get(args.memory_id)
        if not rec:
            return Decision.deny(f"Memory #{args.memory_id} does not exist.")
        return Decision.ask(PermissionRequest(tool=self.name, action=f"Forget memory #{rec.id}", risk=self.risk,
                                              resources=[rec.content], reason="Permanently removes this memory."))

    async def run(self, args: ForgetArgs, ctx: ToolContext) -> ToolResult:
        ok = ctx.memory.memories.delete(args.memory_id)
        return ToolResult(ok=ok, output=f"Memory #{args.memory_id} {'deleted' if ok else 'not found'}.")


MEMORY_TOOLS: list[type[Tool]] = [RememberTool, SearchMemoryTool, ForgetMemoryTool]
