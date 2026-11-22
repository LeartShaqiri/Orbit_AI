"""Tool registry: the single list of tools exposed to the model."""
from __future__ import annotations

from providers.base import ToolSpec
from tools.base import Tool


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        for t in tools or []:
            self.register(t)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"Duplicate tool name: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def all(self) -> list[Tool]:
        return list(self._tools.values())

    def specs(self) -> list[ToolSpec]:
        return [ToolSpec(name=t.name, description=t.description, parameters=t.schema()) for t in self._tools.values()]


def default_registry() -> ToolRegistry:
    from agent.planner import UpdatePlanTool
    from tools.browser import BROWSER_TOOLS
    from tools.filesystem import FILESYSTEM_TOOLS
    from tools.memory_tools import MEMORY_TOOLS
    from tools.project_tools import PROJECT_TOOLS
    from tools.python_executor import CreateVenvTool, RunPythonTool
    from tools.system import SYSTEM_TOOLS
    from tools.terminal import RunCommandTool

    classes = [UpdatePlanTool, *FILESYSTEM_TOOLS, RunCommandTool, RunPythonTool, CreateVenvTool,
               *PROJECT_TOOLS, *SYSTEM_TOOLS, *BROWSER_TOOLS, *MEMORY_TOOLS]
    return ToolRegistry([cls() for cls in classes])
