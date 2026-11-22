from memory.database import Database
from memory.manager import MemoryManager
from providers.base import ChatMessage, ToolCall, ToolResultItem


def test_schema_version_and_reopen(tmp_path):
    db = Database(tmp_path / "x.db")
    assert db.version == 1
    mm = MemoryManager(db)
    conv = mm.conversations.create("hello")
    mm.messages.add(conv.id, ChatMessage(role="user", content="hi"))
    mm.messages.add(conv.id, ChatMessage(role="assistant", content="", raw={"provider": "anthropic", "content": []},
                                         tool_calls=[ToolCall(id="t1", name="read_file", arguments={"path": "a"})]))
    mm.messages.add(conv.id, ChatMessage(role="tool", tool_results=[ToolResultItem(call_id="t1", name="read_file",
                                                                                   content="data")]))
    db.close()
    mm2 = MemoryManager(Database(tmp_path / "x.db"))
    msgs = mm2.messages.list(conv.id)
    assert [m.role for m in msgs] == ["user", "assistant", "tool"]
    assert msgs[1].tool_calls[0].arguments == {"path": "a"} and msgs[1].raw["provider"] == "anthropic"
    assert mm2.conversations.list()[0].title == "hello"


def test_active_project_persists(tmp_path):
    mm = MemoryManager(Database(tmp_path / "p.db"))
    proj = mm.projects.upsert("demo", str(tmp_path), ["Python"], ["pytest"], "src/")
    mm.set_active_project(proj)
    mm.memories.add("project_note", "uses src layout", proj.id, None)
    mm2 = MemoryManager(Database(tmp_path / "p.db"))
    assert mm2.active_project().name == "demo"
    assert mm2.relevant_memories(proj.id)[0].content == "uses src layout"


def test_cascade_delete_and_backup(tmp_path):
    db = Database(tmp_path / "c.db")
    mm = MemoryManager(db)
    conv = mm.conversations.create("t")
    mm.messages.add(conv.id, ChatMessage(role="user", content="x"))
    mm.conversations.delete(conv.id)
    assert mm.messages.list(conv.id) == []
    for _ in range(3):
        db.backup(tmp_path / "bk", keep=2)
    assert len(list((tmp_path / "bk").glob("*.db"))) <= 2


def test_memory_search(tmp_path):
    mm = MemoryManager(Database(tmp_path / "m.db"))
    mm.memories.add("preference", "User prefers tabs over spaces", None, None)
    mm.memories.add("fact", "Main laptop is Windows 11", None, None)
    assert len(mm.memories.search("tabs")) == 1


async def test_remember_rejects_secrets(ctx):
    from tools.memory_tools import RememberTool
    tool = RememberTool()
    d = await tool.authorize(tool.Args(content="my key is sk-ant-abcdefghijklmnopqrstuv"), ctx)
    assert d.kind == "deny"
    d = await tool.authorize(tool.Args(content="I like dark mode"), ctx)
    assert d.kind == "allow"


async def test_set_active_project_tool_and_later_session(harness, workspace, memory, store, data_dir):
    proj = workspace / "myapp"
    proj.mkdir()
    (proj / "main.py").write_text("print(1)")
    h = harness([[("set_active_project", {"path": "myapp"})], "Saved."])
    await h.engine.run_task(None, "Remember that this is my current project")
    assert memory.active_project().path == str(proj)
    h2 = harness(["It's myapp"])
    st = await h2.engine.run_task(None, "What's my current project?")
    first_user = memory.messages.list(st.conversation_id)[0]
    assert "myapp" in first_user.context
