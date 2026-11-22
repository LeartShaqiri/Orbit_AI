import sys

import pytest

from tools.filesystem import (
    CreateDirectoryTool, DeletePathTool, EditFileTool, ListDirectoryTool, ReadFileTool, SearchFilesTool, WriteFileTool,
)
from tools.project_tools import AnalyzeProjectTool, FindProjectsTool
from tools.python_executor import RunPythonTool
from tools.system import SystemInfoTool
from tools.terminal import RunCommandTool


async def call(tool, ctx, **kw):
    args = tool.Args(**kw)
    decision = await tool.authorize(args, ctx)
    result = await tool.run(args, ctx) if decision.kind == "allow" else None
    return decision, result


async def test_write_read_search(ctx, workspace):
    d, r = await call(WriteFileTool(), ctx, path="proj/app.py", content="print('hi')\n")
    assert d.kind == "allow" and r.ok and (workspace / "proj" / "app.py").exists()
    d, r = await call(ReadFileTool(), ctx, path="proj/app.py")
    assert "print('hi')" in r.output
    (workspace / "node_modules").mkdir()
    (workspace / "node_modules" / "x.py").write_text("")
    d, r = await call(SearchFilesTool(), ctx, pattern="*.py")
    assert r.data["count"] == 1 and "app.py" in r.output
    d, r = await call(SearchFilesTool(), ctx, pattern="*", contains="PRINT")
    assert r.data["count"] == 1


async def test_overwrite_requires_flag_and_approval(ctx, workspace):
    (workspace / "a.txt").write_text("old")
    d, _ = await call(WriteFileTool(), ctx, path="a.txt", content="new")
    assert d.kind == "deny"
    d, _ = await call(WriteFileTool(), ctx, path="a.txt", content="new", overwrite=True)
    assert d.kind == "ask" and "-old" in d.request.preview


async def test_edit_file_asks_with_diff(ctx, workspace):
    (workspace / "m.py").write_text("x = 1\ny = 2\n")
    tool = EditFileTool()
    args = tool.Args(path="m.py", old_text="y = 2", new_text="y = 3")
    d = await tool.authorize(args, ctx)
    assert d.kind == "ask" and "+y = 3" in d.request.preview
    r = await tool.run(args, ctx)
    assert r.ok and (workspace / "m.py").read_text() == "x = 1\ny = 3\n"
    d = await tool.authorize(tool.Args(path="m.py", old_text="zzz", new_text="q"), ctx)
    assert d.kind == "deny"


async def test_outside_workspace_needs_approval(ctx, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    d, _ = await call(ListDirectoryTool(), ctx, path=str(outside))
    assert d.kind == "ask"
    d, _ = await call(CreateDirectoryTool(), ctx, path="../escape")
    assert d.kind == "ask"


async def test_data_dir_protected(ctx, data_dir):
    d, _ = await call(ReadFileTool(), ctx, path=str(data_dir / "orbit.db"))
    assert d.kind == "deny"


async def test_delete_always_asks_and_is_recoverable(ctx, workspace, data_dir):
    target = workspace / "junk"
    target.mkdir()
    (target / "f.txt").write_text("x")
    tool = DeletePathTool()
    args = tool.Args(path="junk", reason="cleanup")
    d = await tool.authorize(args, ctx)
    assert d.kind == "ask" and "1 file(s)" in d.request.preview
    r = await tool.run(args, ctx)
    assert r.ok and not target.exists()
    assert list((data_dir / "trash").rglob("f.txt"))
    d = await tool.authorize(tool.Args(path=str(workspace), reason="all"), ctx)
    assert d.kind == "deny"  # never the workspace root itself


async def test_run_command_safe_and_blocked(ctx):
    d, r = await call(RunCommandTool(), ctx, command="dir")
    assert d.kind == "allow" and r.ok and r.data["exit_code"] == 0
    d, _ = await call(RunCommandTool(), ctx, command="shutdown /s")
    assert d.kind == "deny"
    d, _ = await call(RunCommandTool(), ctx, command="pip install x")
    assert d.kind == "ask"


async def test_run_command_captures_stderr_and_exit_code(ctx):
    tool = RunCommandTool()
    args = tool.Args(command="Write-Error 'boom'; exit 3")
    r = await tool.run(args, ctx)
    assert not r.ok and r.data["exit_code"] == 3 and "boom" in r.output


async def test_run_command_timeout(ctx):
    tool = RunCommandTool()
    r = await tool.run(tool.Args(command="Start-Sleep -Seconds 20", timeout_seconds=2), ctx)
    assert not r.ok and r.data["timed_out"]


async def test_run_python_script(ctx, workspace):
    (workspace / "calc.py").write_text("import sys\nprint(2 + 3)\nsys.stderr.write('warn')\n")
    tool = RunPythonTool()
    args = tool.Args(script="calc.py")
    d = await tool.authorize(args, ctx)
    assert d.kind == "ask" and d.request.grant_key
    r = await tool.run(args, ctx)
    assert r.ok and "5" in r.output and "warn" in r.output


async def test_run_python_args_validation():
    with pytest.raises(ValueError):
        RunPythonTool.Args()


async def test_project_tools(ctx, workspace):
    p = workspace / "api"
    p.mkdir()
    (p / "requirements.txt").write_text("fastapi==0.110\npytest\n")
    (p / "main.py").write_text("")
    (p / "test_main.py").write_text("")
    d, r = await call(FindProjectsTool(), ctx, language="Python")
    assert str(p) in r.output
    d, r = await call(AnalyzeProjectTool(), ctx, path=str(p))
    assert "fastapi" in r.data["frameworks"] and r.data["test_files"] == 1


async def test_system_info(ctx):
    d, r = await call(SystemInfoTool(), ctx)
    assert r.ok and "cpu_percent" in r.data and r.data["ram_total_gb"] > 0
