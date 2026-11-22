from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from agent.executor import ApprovalDecision  # noqa: E402
from agent.engine import AgentEngine  # noqa: E402
from agent.state import TaskState  # noqa: E402
from memory.database import Database  # noqa: E402
from memory.manager import MemoryManager  # noqa: E402
from providers.base import LLMProvider, ProviderResponse, ToolCall  # noqa: E402
from services.permissions import WorkspaceGuard, default_protected_paths  # noqa: E402
from services.settings import Settings, SettingsStore  # noqa: E402
from tools.base import ToolContext  # noqa: E402


class ScriptedProvider(LLMProvider):
    """Mock provider: replays a script of responses; records what it was sent."""

    name = "mock"

    def __init__(self, script: list) -> None:
        super().__init__("mock-model")
        self.script = list(script)
        self.calls: list[list] = []

    async def complete(self, system, messages, tools, on_text=None, strip_reasoning_before=None):
        self.calls.append(list(messages))
        step = self.script.pop(0)
        if callable(step):
            step = step(messages)
        if isinstance(step, str):
            if on_text:
                on_text(step)
            return ProviderResponse(text=step, stop_reason="end_turn")
        calls = [ToolCall(id=f"c{len(self.calls)}_{i}", name=n, arguments=a) for i, (n, a) in enumerate(step)]
        return ProviderResponse(text="", tool_calls=calls, stop_reason="tool_use")


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "workspace"
    ws.mkdir()
    return ws


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    d = tmp_path / "data"
    d.mkdir()
    return d


@pytest.fixture
def store(tmp_path: Path, workspace: Path) -> SettingsStore:
    s = SettingsStore(tmp_path / "settings.json")
    s.save(Settings(workspace_roots=[str(workspace)], provider="anthropic"))
    return s


@pytest.fixture
def memory(tmp_path: Path) -> MemoryManager:
    return MemoryManager(Database(tmp_path / "orbit.db"))


@pytest.fixture
def ctx(store, memory, data_dir, workspace) -> ToolContext:
    settings = store.get()
    return ToolContext(settings=settings, guard=WorkspaceGuard(settings.workspace_roots, default_protected_paths(data_dir)),
                       memory=memory, state=TaskState(conversation_id="c", request="r"), data_dir=data_dir)


class Harness:
    def __init__(self, store, memory, data_dir, script, approve=True):
        self.events = []
        self.provider = ScriptedProvider(script)
        self.approve = approve
        self.engine = AgentEngine(store, memory, data_dir, self._sink, provider_factory=lambda: self.provider)

    def _sink(self, ev):
        self.events.append(ev)
        if ev.type.value == "approval_required" and self.approve is not None:
            import asyncio
            decision = ApprovalDecision(bool(self.approve))
            asyncio.get_running_loop().call_soon(self.engine.resolve_approval, ev.data["request_id"], decision)

    def types(self):
        return [e.type.value for e in self.events]


@pytest.fixture
def harness(store, memory, data_dir):
    def make(script, approve=True):
        return Harness(store, memory, data_dir, script, approve)
    return make
