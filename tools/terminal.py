"""Terminal command execution under the command policy."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from services.permissions import CommandLevel, CommandPolicy, PathZone
from tools.base import Decision, PermissionRequest, Risk, Tool, ToolContext, ToolResult, safe_resolve
from tools.process import run_process

POLICY = CommandPolicy()


class RunCommandArgs(BaseModel):
    command: str = Field(..., description="The command line to run.")
    cwd: str | None = Field(None, description="Working directory. Defaults to the active project or workspace.")
    shell: Literal["powershell", "cmd"] = "powershell"
    timeout_seconds: int | None = Field(None, ge=1, le=3600)
    reason: str = Field("", description="Why this command is needed (shown to the user when approval is required).")


class RunCommandTool(Tool):
    name = "run_command"
    description = ("Run a terminal command (PowerShell by default) and capture stdout, stderr and exit code. "
                   "Read-only commands run immediately; anything that modifies files, installs software, uses the "
                   "network or changes the system requires user approval; dangerous commands are blocked. "
                   "Do not use this to delete files (use delete_path).")
    Args = RunCommandArgs
    risk = Risk.EXECUTE

    def label(self, args: RunCommandArgs) -> str:
        cmd = args.command if len(args.command) < 60 else args.command[:57] + "..."
        return f"Running: {cmd}"

    def _cwd(self, args: RunCommandArgs, ctx: ToolContext):
        return safe_resolve(ctx, args.cwd or (str(ctx.project_path) if ctx.project_path else None))

    async def authorize(self, args: RunCommandArgs, ctx: ToolContext) -> Decision:
        cwd = self._cwd(args, ctx)
        if isinstance(cwd, Decision):
            return cwd
        if cwd.zone is PathZone.PROTECTED:
            return Decision.deny(f"Cannot run commands in protected location {cwd.path}.")
        if not cwd.path.is_dir():
            return Decision.deny(f"Working directory does not exist: {cwd.path}")
        verdict = POLICY.classify(args.command)
        if verdict.level is CommandLevel.DENY:
            return Decision.deny("Blocked by ORBIT's command policy: " + "; ".join(verdict.reasons))
        reasons = list(verdict.reasons) if verdict.level is CommandLevel.ASK else []
        if cwd.zone is PathZone.OUTSIDE:
            reasons.append(f"Runs outside your workspace ({cwd.path})")
        if not reasons:
            return Decision.allow()
        grant = f"command:{cwd.path}:{args.command.strip()}"
        if ctx.state.has_grant(grant):
            return Decision.allow()
        return Decision.ask(PermissionRequest(
            tool=self.name, action="Run a terminal command", risk=self.risk, resources=[str(cwd.path)],
            command=f"[{args.shell}] {args.command}",
            reason=(args.reason + "\n" if args.reason else "") + "Policy: " + "; ".join(reasons),
            grant_key=grant,
        ))

    async def run(self, args: RunCommandArgs, ctx: ToolContext) -> ToolResult:
        cwd = self._cwd(args, ctx).path  # type: ignore[union-attr]
        if args.shell == "powershell":
            argv = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; " + args.command]
        else:
            argv = ["cmd.exe", "/d", "/s", "/c", args.command]
        timeout = args.timeout_seconds or ctx.settings.command_timeout_seconds
        result = await run_process(argv, cwd, timeout)
        ok = result.exit_code == 0 and not result.timed_out
        return ToolResult(
            ok=ok, output=f"$ {args.command}\n(cwd: {cwd})\n" + result.describe(ctx.settings.max_tool_output_chars),
            data={"exit_code": result.exit_code, "timed_out": result.timed_out, "duration": round(result.duration, 2)},
            command=args.command,
        )
