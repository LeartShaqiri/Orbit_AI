"""Execution limits for the agent loop."""
from __future__ import annotations

from dataclasses import dataclass

from services.settings import Settings


@dataclass(frozen=True)
class ExecutionLimits:
    max_steps: int = 20
    max_task_tokens: int = 150_000
    max_task_seconds: float = 900
    tool_timeout_seconds: float = 60
    command_timeout_seconds: float = 180
    approval_timeout_seconds: float = 600
    max_consecutive_failures: int = 5
    max_provider_retries: int = 2
    max_tool_output_chars: int = 30_000

    @classmethod
    def from_settings(cls, s: Settings) -> "ExecutionLimits":
        return cls(
            max_steps=s.max_steps, max_task_tokens=s.max_task_tokens, max_task_seconds=s.max_task_seconds, tool_timeout_seconds=s.tool_timeout_seconds,
            command_timeout_seconds=s.command_timeout_seconds, approval_timeout_seconds=s.approval_timeout_seconds,
            max_tool_output_chars=s.max_tool_output_chars,
        )

    def timeout_for(self, tool_name: str, requested: float | None = None) -> float:
        if tool_name in ("run_command", "run_python", "create_virtualenv"):
            base = requested or self.command_timeout_seconds
            return base + 15  # the process runner enforces its own timeout; this is a backstop
        return self.tool_timeout_seconds
