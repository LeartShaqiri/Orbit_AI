"""Structured task plans: the model records and updates its plan through a tool the UI displays."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from agent.state import PlanStep
from tools.base import Decision, Risk, Tool, ToolContext, ToolResult


class PlanStepArg(BaseModel):
    title: str = Field(..., max_length=200)
    status: Literal["pending", "in_progress", "done", "failed", "skipped"] = "pending"


class UpdatePlanArgs(BaseModel):
    goal: str = Field(..., max_length=400, description="The user's objective in one sentence.")
    steps: list[PlanStepArg] = Field(..., min_length=1, max_length=20)


class UpdatePlanTool(Tool):
    name = "update_plan"
    description = ("Record or update the task plan shown to the user. Call it before starting a multi-step task, and "
                   "again as steps complete or fail. Does not perform any action by itself.")
    Args = UpdatePlanArgs
    risk = Risk.READ

    def label(self, args: UpdatePlanArgs) -> str:
        return "Planning the task"

    async def authorize(self, args, ctx) -> Decision:
        return Decision.allow()

    async def run(self, args: UpdatePlanArgs, ctx: ToolContext) -> ToolResult:
        ctx.state.goal = args.goal
        ctx.state.plan = [PlanStep(s.title, s.status) for s in args.steps]
        ctx.emit("plan_updated", {"goal": args.goal, "steps": [s.model_dump() for s in args.steps]})
        done = sum(s.status == "done" for s in args.steps)
        return ToolResult(ok=True, output=f"Plan recorded ({done}/{len(args.steps)} steps done).")
