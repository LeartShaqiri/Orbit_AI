import pytest

from tools import system
from tools.system import LaunchApplicationTool, OpenPathTool


@pytest.fixture
def opened(monkeypatch):
    calls = []
    monkeypatch.setattr(system.os, "startfile", lambda p: calls.append(("startfile", p)), raising=False)
    monkeypatch.setattr(system.subprocess, "Popen", lambda argv, **kw: calls.append(("popen", argv)))
    return calls


async def test_open_folder_in_workspace_runs_without_asking(ctx, workspace, opened):
    (workspace / "proj").mkdir()
    tool = OpenPathTool()
    args = tool.Args(path="proj")
    assert (await tool.authorize(args, ctx)).kind == "allow"
    r = await tool.run(args, ctx)
    assert r.ok and opened == [("startfile", str(workspace / "proj"))]


async def test_open_file_asks_and_reveal_does_not(ctx, workspace, opened):
    (workspace / "notes.txt").write_text("hi")
    tool = OpenPathTool()
    d = await tool.authorize(tool.Args(path="notes.txt"), ctx)
    assert d.kind == "ask" and d.request.grant_key == "open_path:task"
    args = tool.Args(path="notes.txt", reveal=True)
    assert (await tool.authorize(args, ctx)).kind == "allow"
    await tool.run(args, ctx)
    assert opened[0][0] == "popen" and opened[0][1][1].startswith("/select,")


async def test_open_scripts_and_missing_denied(ctx, workspace):
    (workspace / "run.bat").write_text("echo hi")
    (workspace / "x.py").write_text("print(1)")
    tool = OpenPathTool()
    for name in ("run.bat", "x.py", "does_not_exist"):
        assert (await tool.authorize(tool.Args(path=name), ctx)).kind == "deny"


async def test_open_outside_workspace_asks(ctx, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    tool = OpenPathTool()
    assert (await tool.authorize(tool.Args(path=str(outside)), ctx)).kind == "ask"


async def test_launch_application_accepts_relative_existing_path(ctx, workspace):
    (workspace / "readme.md").write_text("x")
    kind, value = LaunchApplicationTool()._kind(LaunchApplicationTool.Args(target="readme.md"), ctx)
    assert kind == "path" and value.endswith("readme.md")
