"""Python script / module execution and virtual environment creation."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from services.permissions import PathZone
from tools.base import Decision, PermissionRequest, Risk, Tool, ToolContext, ToolResult, safe_resolve
from tools.process import run_process


def find_python(project_dir: Path | None) -> str:
    """Prefer the project's virtualenv, then the py launcher, then ORBIT's own interpreter."""
    if project_dir:
        for venv in (".venv", "venv", "env"):
            candidate = project_dir / venv / "Scripts" / "python.exe"
            if candidate.is_file():
                return str(candidate)
    for name in ("python.exe", "python"):
        found = shutil.which(name)
        if found and "WindowsApps" not in found:
            return found
    return sys.executable


class RunPythonArgs(BaseModel):
    script: str | None = Field(None, description="Path to a .py file to run.")
    module: str | None = Field(None, description="Module to run with -m, e.g. 'pytest' or 'unittest'.")
    args: list[str] = Field(default_factory=list, description="Command-line arguments.")
    cwd: str | None = Field(None, description="Working directory. Defaults to the script's folder or active project.")
    timeout_seconds: int | None = Field(None, ge=1, le=3600)

    @model_validator(mode="after")
    def _one(self) -> "RunPythonArgs":
        if bool(self.script) == bool(self.module):
            raise ValueError("Provide exactly one of 'script' or 'module'.")
        return self


class RunPythonTool(Tool):
    name = "run_python"
    description = ("Run a Python script or module (e.g. module='pytest') with the project's virtualenv if present. "
                   "Captures stdout, stderr and exit code. Requires user approval (can be granted for the whole task). "
                   "Programs cannot read interactive input.")
    Args = RunPythonArgs
    risk = Risk.EXECUTE

    def label(self, args: RunPythonArgs) -> str:
        return f"Running tests ({args.module})" if args.module in ("pytest", "unittest") else \
            f"Executing {Path(args.script).name if args.script else 'python -m ' + str(args.module)}"

    def _resolve(self, args: RunPythonArgs, ctx: ToolContext):
        script = safe_resolve(ctx, args.script) if args.script else None
        default_cwd = str(script.path.parent) if script is not None and not isinstance(script, Decision) else \
            (str(ctx.project_path) if ctx.project_path else None)
        cwd = safe_resolve(ctx, args.cwd or default_cwd)
        return script, cwd

    async def authorize(self, args: RunPythonArgs, ctx: ToolContext) -> Decision:
        script, cwd = self._resolve(args, ctx)
        for item in (script, cwd):
            if isinstance(item, Decision):
                return item
        if script is not None and not script.path.is_file():
            return Decision.deny(f"Script not found: {script.path}")
        if not cwd.path.is_dir():
            return Decision.deny(f"Working directory does not exist: {cwd.path}")
        zones = {cwd.zone} | ({script.zone} if script else set())
        if PathZone.PROTECTED in zones:
            return Decision.deny("Cannot execute code in a protected location.")
        grant = f"run_python:{cwd.path}"
        if ctx.state.has_grant(grant):
            return Decision.allow()
        python = find_python(ctx.project_path)
        cmd = " ".join([python, *(["-m", args.module] if args.module else [str(script.path)]), *args.args])
        reason = "Executes Python code on your computer."
        if PathZone.OUTSIDE in zones:
            reason += " The code is outside your workspace."
        return Decision.ask(PermissionRequest(
            tool=self.name, action="Run Python", risk=self.risk, resources=[str(cwd.path)], command=cmd,
            reason=reason, grant_key=grant if PathZone.OUTSIDE not in zones else None,
        ))

    async def run(self, args: RunPythonArgs, ctx: ToolContext) -> ToolResult:
        script, cwd = self._resolve(args, ctx)
        python = find_python(ctx.project_path)
        argv = [python, *(["-m", args.module] if args.module else [str(script.path)]), *args.args]  # type: ignore[union-attr]
        timeout = args.timeout_seconds or ctx.settings.command_timeout_seconds
        result = await run_process(argv, cwd.path, timeout)  # type: ignore[union-attr]
        shown = " ".join(argv)
        return ToolResult(
            ok=result.exit_code == 0 and not result.timed_out,
            output=f"$ {shown}\n(cwd: {cwd.path})\n" + result.describe(ctx.settings.max_tool_output_chars),  # type: ignore[union-attr]
            data={"exit_code": result.exit_code, "timed_out": result.timed_out, "duration": round(result.duration, 2)},
            command=shown,
        )


class CreateVenvArgs(BaseModel):
    path: str = Field(..., description="Project folder; the environment is created at <path>/.venv")


class CreateVenvTool(Tool):
    name = "create_virtualenv"
    description = "Create a Python virtual environment (.venv) inside a project folder. Requires approval."
    Args = CreateVenvArgs
    risk = Risk.EXECUTE

    def label(self, args: CreateVenvArgs) -> str:
        return "Creating virtual environment"

    async def authorize(self, args: CreateVenvArgs, ctx: ToolContext) -> Decision:
        target = safe_resolve(ctx, args.path)
        if isinstance(target, Decision):
            return target
        if target.zone is not PathZone.WORKSPACE:
            return Decision.deny("Virtual environments can only be created inside the workspace.")
        if (target.path / ".venv").exists():
            return Decision.deny(f"{target.path / '.venv'} already exists.")
        return Decision.ask(PermissionRequest(
            tool=self.name, action="Create a virtual environment", risk=self.risk,
            resources=[str(target.path / ".venv")], command=f"{find_python(None)} -m venv .venv",
            reason="Creates a new Python environment folder in the project.",
            grant_key=f"run_python:{target.path}"))

    async def run(self, args: CreateVenvArgs, ctx: ToolContext) -> ToolResult:
        target = ctx.resolve(args.path).path
        target.mkdir(parents=True, exist_ok=True)
        result = await run_process([find_python(None), "-m", "venv", ".venv"], target, 300)
        ok = result.exit_code == 0 and (target / ".venv" / "Scripts" / "python.exe").is_file()
        return ToolResult(ok=ok, output=("Created " if ok else "Failed to create ") + str(target / ".venv") + "\n"
                          + result.describe(4000), files_changed=[str(target / ".venv")] if ok else [],
                          command="python -m venv .venv")
