"""Async subprocess runner with timeouts, output capture and process-tree termination."""
from __future__ import annotations

import asyncio
import os
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ProcessResult:
    exit_code: int | None
    stdout: str
    stderr: str
    duration: float
    timed_out: bool = False
    cancelled: bool = False

    def describe(self, limit: int) -> str:
        from tools.base import truncate
        status = ("TIMED OUT" if self.timed_out else "CANCELLED" if self.cancelled else f"exit code {self.exit_code}")
        parts = [f"Status: {status} ({self.duration:.1f}s)"]
        parts.append("--- stdout ---\n" + (truncate(self.stdout, limit // 2) if self.stdout.strip() else "(empty)"))
        if self.stderr.strip():
            parts.append("--- stderr ---\n" + truncate(self.stderr, limit // 2))
        return "\n".join(parts)


def kill_tree(pid: int) -> None:
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    for child in parent.children(recursive=True):
        try:
            child.kill()
        except psutil.Error:
            pass
    try:
        parent.kill()
    except psutil.Error:
        pass


def _decode(data: bytes) -> str:
    for enc in ("utf-8", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


async def run_process(argv: list[str], cwd: Path, timeout: float, env: dict[str, str] | None = None) -> ProcessResult:
    full_env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", **(env or {})}
    start = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=str(cwd), env=full_env, stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, creationflags=CREATE_NO_WINDOW,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return ProcessResult(proc.returncode, _decode(out), _decode(err), time.monotonic() - start)
    except asyncio.TimeoutError:
        kill_tree(proc.pid)
        out, err = await _drain(proc)
        return ProcessResult(None, out, err, time.monotonic() - start, timed_out=True)
    except asyncio.CancelledError:
        kill_tree(proc.pid)
        await _drain(proc)
        raise


async def _drain(proc: asyncio.subprocess.Process) -> tuple[str, str]:
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout=5)
        return _decode(out or b""), _decode(err or b"")
    except (asyncio.TimeoutError, Exception):
        return "", ""
