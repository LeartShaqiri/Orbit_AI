"""Informational system tools (psutil) and approved application launching."""
from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import psutil
from pydantic import BaseModel, Field

from services.permissions import PathZone
from app.apps import find_app, launch_app
from tools.base import Decision, PermissionRequest, Risk, Tool, ToolContext, ToolResult


def snapshot() -> dict:
    vm = psutil.virtual_memory()
    disks = []
    for part in psutil.disk_partitions(all=False):
        if "cdrom" in part.opts or not part.fstype:
            continue
        try:
            u = psutil.disk_usage(part.mountpoint)
        except OSError:
            continue
        disks.append({"mount": part.mountpoint, "total_gb": round(u.total / 1e9, 1),
                      "free_gb": round(u.free / 1e9, 1), "percent": u.percent})
    return {
        "os": f"{platform.system()} {platform.release()} (build {platform.version()})",
        "machine": platform.machine(),
        "cpu_count": psutil.cpu_count(logical=True),
        "cpu_percent": psutil.cpu_percent(interval=0.3),
        "ram_total_gb": round(vm.total / 1e9, 1),
        "ram_used_percent": vm.percent,
        "disks": disks,
        "boot_time": datetime.fromtimestamp(psutil.boot_time()).isoformat(timespec="minutes"),
        "python": sys.version.split()[0],
    }


class SystemInfoArgs(BaseModel):
    pass


class SystemInfoTool(Tool):
    name = "system_info"
    description = "Get OS version, CPU usage, RAM usage, disk space and uptime. Read-only."
    Args = SystemInfoArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: SystemInfoArgs) -> str:
        return "Checking system status"

    async def authorize(self, args, ctx) -> Decision:
        return Decision.allow()

    async def run(self, args, ctx) -> ToolResult:
        import asyncio
        info = await asyncio.to_thread(snapshot)
        lines = [f"{k}: {v}" for k, v in info.items() if k != "disks"]
        lines += [f"disk {d['mount']}: {d['free_gb']} GB free of {d['total_gb']} GB ({d['percent']}% used)"
                  for d in info["disks"]]
        return ToolResult(ok=True, output="\n".join(lines), data=info)


class ListProcessesArgs(BaseModel):
    sort_by: str = Field("memory", pattern="^(memory|cpu|name)$")
    limit: int = Field(15, ge=1, le=100)
    name_filter: str | None = None


class ListProcessesTool(Tool):
    name = "list_processes"
    description = "List running processes with memory and CPU usage. Informational only; ORBIT never terminates processes automatically."
    Args = ListProcessesArgs
    risk = Risk.READ
    concurrent_safe = True

    def label(self, args: ListProcessesArgs) -> str:
        return "Inspecting running processes"

    async def authorize(self, args, ctx) -> Decision:
        return Decision.allow()

    async def run(self, args: ListProcessesArgs, ctx) -> ToolResult:
        import asyncio
        return await asyncio.to_thread(self._collect, args)

    def _collect(self, args: ListProcessesArgs) -> ToolResult:
        procs = list(psutil.process_iter(["pid", "name", "memory_info"]))
        for p in procs:
            try:
                p.cpu_percent(None)
            except psutil.Error:
                pass
        time.sleep(0.3)
        rows = []
        for p in procs:
            try:
                name = p.info["name"] or "?"
                if args.name_filter and args.name_filter.lower() not in name.lower():
                    continue
                mem = (p.info["memory_info"].rss if p.info["memory_info"] else 0) / 1_048_576
                rows.append((p.info["pid"], name, mem, p.cpu_percent(None)))
            except psutil.Error:
                continue
        key = {"memory": lambda r: -r[2], "cpu": lambda r: -r[3], "name": lambda r: r[1].lower()}[args.sort_by]
        rows.sort(key=key)
        rows = rows[:args.limit]
        text = "\n".join(f"{pid:>7}  {name:<36} {mem:>9.1f} MB  {cpu:>5.1f}% CPU" for pid, name, mem, cpu in rows)
        return ToolResult(ok=True, output=f"{'PID':>7}  {'Name':<36} {'Memory':>12}  CPU\n{text}",
                          data={"count": len(rows)})


class LaunchAppArgs(BaseModel):
    target: str = Field(..., description="Executable name (e.g. 'notepad', 'code'), a file/folder path to open "
                                         "with its default app, or an https URL.")
    args: list[str] = Field(default_factory=list)


class LaunchApplicationTool(Tool):
    name = "launch_application"
    description = ("Start a desktop application by name (e.g. 'notepad', 'code'). Requires approval. For websites "
                   "use browser_open (which can then be controlled); to show a folder or file use open_path.")
    Args = LaunchAppArgs
    risk = Risk.EXECUTE

    def label(self, args: LaunchAppArgs) -> str:
        return f"Opening {Path(args.target).name or args.target}"

    def _kind(self, args: LaunchAppArgs, ctx: ToolContext) -> tuple[str, str]:
        t = args.target.strip()
        if t.lower().startswith(("http://", "https://")):
            return "url", t
        path = Path(os.path.expandvars(t)).expanduser()
        if path.is_absolute() or os.sep in t or "/" in t:
            return "path", str(ctx.resolve(t).path)
        app = find_app(t, fuzzy=False)
        if app:
            return "app", app[1]
        exe = shutil.which(t)
        if exe:
            return "exe", exe
        try:
            candidate = ctx.resolve(t).path
            if candidate.exists():
                return "path", str(candidate)
        except Exception:
            pass
        return "missing", t

    async def authorize(self, args: LaunchAppArgs, ctx: ToolContext) -> Decision:
        try:
            kind, value = self._kind(args, ctx)
        except Exception as exc:
            return Decision.deny(str(exc))
        if kind == "missing":
            return Decision.deny(f"Could not find an application named '{args.target}' on PATH.")
        if kind == "path" and ctx.guard.zone_of(Path(value)) is PathZone.PROTECTED and \
                Path(value).suffix.lower() not in (".exe",):
            return Decision.deny(f"{value} is in a protected location.")
        if kind == "url" and not args.target.lower().startswith("https://"):
            return Decision.deny("Only https URLs can be opened.")
        grant = f"launch:{value}"
        if ctx.state.has_grant(grant):
            return Decision.allow()
        return Decision.ask(PermissionRequest(
            tool=self.name, action=f"Open {value}", risk=self.risk, resources=[value],
            command=" ".join([value, *args.args]) if kind == "exe" else None,
            reason={"url": "Opens a website in your browser.", "path": "Opens this item with its default program.",
                    "exe": "Starts an application.",
                    "app": "Starts an installed application."}[kind], grant_key=grant))

    async def run(self, args: LaunchAppArgs, ctx: ToolContext) -> ToolResult:
        kind, value = self._kind(args, ctx)
        if kind == "app":
            launch_app(value)
        elif kind in ("url", "path"):
            os.startfile(value)  # type: ignore[attr-defined]  # Windows only
        else:
            subprocess.Popen([value, *args.args], close_fds=True,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0))
        return ToolResult(ok=True, output=f"Launched {value}", command=value)


EXECUTABLE_SUFFIXES = {".exe", ".bat", ".cmd", ".com", ".ps1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
                       ".msi", ".msc", ".scr", ".lnk", ".py", ".pyw", ".reg", ".hta", ".cpl", ".jar"}
KNOWN_FOLDERS = {"desktop": "Desktop", "downloads": "Downloads", "documents": "Documents", "pictures": "Pictures",
                 "music": "Music", "videos": "Videos"}


class OpenPathArgs(BaseModel):
    path: str = Field(..., description="Folder or file to show, e.g. 'Downloads', 'Desktop', 'my_project', "
                                       "'notes.txt' or a full path.")
    reveal: bool = Field(False, description="For a file: open File Explorer with the file selected instead of "
                                            "opening the file itself.")


class OpenPathTool(Tool):
    name = "open_path"
    description = ("Show a folder or file on the user's screen: folders open in File Explorer, files open in their "
                   "default app (or are highlighted in Explorer with reveal=true). Use this when the user asks to "
                   "open, show or display a folder or file on their desktop. Does not run programs or scripts.")
    Args = OpenPathArgs
    risk = Risk.EXECUTE

    def label(self, args: OpenPathArgs) -> str:
        return f"Opening {Path(args.path).name or args.path}"

    def _resolve(self, args: OpenPathArgs, ctx: ToolContext):
        raw = args.path.strip().strip('"')
        known = KNOWN_FOLDERS.get(raw.lower().rstrip("\\/"))
        if known:
            for base in (Path.home() / "OneDrive" / known, Path.home() / known):
                if base.is_dir():
                    raw = str(base)
                    break
        return ctx.resolve(raw)

    async def authorize(self, args: OpenPathArgs, ctx: ToolContext) -> Decision:
        try:
            target = self._resolve(args, ctx)
        except Exception as exc:
            return Decision.deny(str(exc))
        p = target.path
        if not p.exists():
            return Decision.deny(f"Nothing exists at {p}. Search for it first (search_files / list_directory).")
        if target.zone is PathZone.PROTECTED:
            return Decision.deny(f"{p} is a protected location.")
        is_file = p.is_file()
        if is_file and p.suffix.lower() in EXECUTABLE_SUFFIXES and not args.reveal:
            return Decision.deny(f"{p.name} is a program or script; opening it would run code. Use reveal=true to "
                                 "show it in Explorer, or run_python/run_command to execute it with approval.")
        showing_only = not is_file or args.reveal
        if target.zone is PathZone.WORKSPACE and showing_only and not target.sensitive:
            return Decision.allow()  # just displays a folder in Explorer
        grant = "open_path:task" if target.zone is PathZone.WORKSPACE else f"open_path:{p.parent}"
        if ctx.state.has_grant(grant):
            return Decision.allow()
        where = "inside" if target.zone is PathZone.WORKSPACE else "outside"
        return Decision.ask(PermissionRequest(
            tool=self.name, action=f"Open {p}", risk=self.risk, resources=[str(p)], grant_key=grant,
            reason=(f"Shows this {'file in its default app' if not showing_only else 'folder in File Explorer'} on your "
                    f"screen. It is {where} your workspace.")))

    async def run(self, args: OpenPathArgs, ctx: ToolContext) -> ToolResult:
        p = self._resolve(args, ctx).path
        if p.is_file() and args.reveal:
            subprocess.Popen(["explorer.exe", f"/select,{p}"])
            return ToolResult(ok=True, output=f"Opened File Explorer with {p.name} selected ({p.parent}).")
        os.startfile(str(p))  # type: ignore[attr-defined]  # Windows only
        what = "File Explorer at" if p.is_dir() else "default app for"
        return ToolResult(ok=True, output=f"Opened {what} {p} on the user's screen.")


SYSTEM_TOOLS: list[type[Tool]] = [SystemInfoTool, ListProcessesTool, OpenPathTool, LaunchApplicationTool]
