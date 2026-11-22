from agent.context import trim_history
from providers.anthropic_provider import AnthropicProvider
from providers.base import ChatMessage, ToolCall, ToolResultItem
from providers.openai_provider import OpenAIProvider

THINK = {"type": "thinking", "thinking": "", "signature": "sig"}


def convo():
    return [
        ChatMessage(role="user", content="hi", context="<orbit_context>x</orbit_context>"),
        ChatMessage(role="assistant", content="", tool_calls=[ToolCall(id="t1", name="read_file", arguments={"path": "a"})],
                    raw={"provider": "anthropic", "content": [THINK, {"type": "tool_use", "id": "t1",
                                                                       "name": "read_file", "input": {"path": "a"}}]}),
        ChatMessage(role="tool", tool_results=[ToolResultItem(call_id="t1", name="read_file", content="data", is_error=False)]),
        ChatMessage(role="assistant", content="done"),
    ]


def test_anthropic_replays_raw_blocks_unchanged():
    out = AnthropicProvider.to_api_messages(convo())
    assert out[0]["content"][0]["text"].startswith("<orbit_context>")
    assert out[1]["content"][0] == THINK
    assert out[2]["content"][0]["type"] == "tool_result" and out[2]["content"][0]["tool_use_id"] == "t1"
    assert out[3]["content"] == [{"type": "text", "text": "done"}]


def test_anthropic_strips_reasoning_when_trimmed():
    out = AnthropicProvider.to_api_messages(convo(), strip_reasoning_before=3)
    assert all(b["type"] != "thinking" for b in out[1]["content"])


def test_openai_conversion():
    out = OpenAIProvider.to_api_messages("sys", convo())
    assert out[0] == {"role": "system", "content": "sys"}
    assert out[2]["tool_calls"][0]["function"]["name"] == "read_file"
    assert out[3] == {"role": "tool", "tool_call_id": "t1", "content": "data"}


def test_tool_specs_have_schemas():
    from tools.registry import default_registry
    specs = default_registry().specs()
    names = {s.name for s in specs}
    assert {"read_file", "write_file", "run_command", "run_python", "delete_path", "update_plan"} <= names
    for s in specs:
        assert s.parameters["type"] == "object"
        assert len(AnthropicProvider.to_api_tools([s])) == 1


def test_trim_history_keeps_current_task():
    msgs = [ChatMessage(role="user", content="a" * 100), ChatMessage(role="assistant", content="b" * 100),
            ChatMessage(role="user", content="c" * 100), ChatMessage(role="assistant", content="d" * 100),
            ChatMessage(role="user", content="now")]
    trimmed, strip = trim_history(msgs, budget=250, keep_from=4)
    assert trimmed[-1].content == "now" and trimmed[0].role == "user"
    assert strip == len(trimmed) - 1
    same, none = trim_history(msgs, budget=10_000, keep_from=4)
    assert same is msgs and none is None
