"""Exercise the real Anthropic/OpenAI SDK code paths against a mocked HTTP transport (SSE streams)."""
import json

import anthropic
import httpx2 as httpx
import openai
import pytest

from providers.anthropic_provider import AnthropicProvider
from providers.base import ChatMessage, ProviderError, ToolSpec
from providers.openai_provider import OpenAIProvider

TOOLS = [ToolSpec(name="read_file", description="read", parameters={"type": "object", "properties": {
    "path": {"type": "string"}}, "required": ["path"]})]


def sse(events: list[tuple[str | None, dict | str]]) -> bytes:
    out = []
    for name, data in events:
        if name:
            out.append(f"event: {name}")
        out.append("data: " + (data if isinstance(data, str) else json.dumps(data)))
        out.append("")
    return ("\n".join(out) + "\n").encode()


def anthropic_stream() -> bytes:
    msg = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
           "stop_reason": None, "stop_sequence": None, "usage": {"input_tokens": 12, "output_tokens": 1}}
    return sse([
        ("message_start", {"type": "message_start", "message": msg}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "thinking", "thinking": "", "signature": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "signature_delta", "signature": "SIG"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("content_block_start", {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Reading "}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "it."}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 1}),
        ("content_block_start", {"type": "content_block_start", "index": 2, "content_block": {
            "type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {}}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 2,
                                 "delta": {"type": "input_json_delta", "partial_json": "{\"path\": \"a.py\"}"}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 2}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                           "usage": {"output_tokens": 30}}),
        ("message_stop", {"type": "message_stop"}),
    ])


def make_anthropic(handler, **kw) -> AnthropicProvider:
    p = AnthropicProvider("claude-opus-5-5", "test-key", **kw)
    p.client = anthropic.AsyncAnthropic(api_key="test-key", max_retries=0,
                                        http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    return p


async def test_anthropic_stream_tool_use_and_request_shape():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        seen["headers"] = request.headers
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=anthropic_stream())

    p = make_anthropic(handler, effort="high", fallbacks=True)
    chunks = []
    r = await p.complete("SYS", [ChatMessage(role="user", content="hi")], TOOLS, on_text=chunks.append)
    assert "".join(chunks) == "Reading it." and r.text == "Reading it."
    assert r.stop_reason == "tool_use" and r.tool_calls[0].arguments == {"path": "a.py"}
    assert r.usage.input_tokens == 12 and r.usage.output_tokens == 30
    assert r.raw["content"][0] == {"type": "thinking", "thinking": "", "signature": "SIG"}
    body = seen["body"]
    assert body["model"] == "claude-opus-5-5" and body["system"] == "SYS" and body["stream"] is True
    assert body["output_config"] == {"effort": "high"} and body["fallbacks"] == "default"
    assert "thinking" not in body and "temperature" not in body
    assert body["tools"][0]["input_schema"]["required"] == ["path"]
    assert "server-side-fallback-2026-07-01" in seen["headers"]["anthropic-beta"]


async def test_anthropic_retries_without_fallbacks_when_rejected():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        calls.append("fallbacks" in body)
        if "fallbacks" in body:
            return httpx.Response(400, json={"type": "error", "error": {
                "type": "invalid_request_error", "message": "fallbacks: unsupported"}})
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=anthropic_stream())

    r = await make_anthropic(handler).complete("S", [ChatMessage(role="user", content="x")], TOOLS)
    assert calls == [True, False] and r.tool_calls


async def test_anthropic_auth_error_is_normalized():
    def handler(request):
        return httpx.Response(401, json={"type": "error", "error": {"type": "authentication_error", "message": "bad"}})

    with pytest.raises(ProviderError) as e:
        await make_anthropic(handler, fallbacks=False).complete("S", [ChatMessage(role="user", content="x")], [])
    assert e.value.kind == "auth" and not e.value.retryable


async def test_openai_stream_tool_calls():
    seen = {}

    def chunk(delta, finish=None, usage=None):
        return {"id": "c1", "object": "chat.completion.chunk", "created": 1, "model": "gpt-5",
                "choices": [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": finish}],
                "usage": usage}

    stream = sse([
        (None, chunk({"role": "assistant", "content": "Let me look."})),
        (None, chunk({"tool_calls": [{"index": 0, "id": "call_1", "type": "function",
                                      "function": {"name": "read_file", "arguments": "{\"pa"}}]})),
        (None, chunk({"tool_calls": [{"index": 0, "function": {"arguments": "th\": \"b.py\"}"}}]})),
        (None, chunk({}, finish="tool_calls")),
        (None, chunk(None, usage={"prompt_tokens": 5, "completion_tokens": 7, "total_tokens": 12})),
        (None, "[DONE]"),
    ])

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)

    p = OpenAIProvider("gpt-5", "sk-test")
    p.client = openai.AsyncOpenAI(api_key="sk-test", max_retries=0,
                                  http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    r = await p.complete("SYS", [ChatMessage(role="user", content="hi")], TOOLS)
    assert r.text == "Let me look." and r.stop_reason == "tool_use"
    assert r.tool_calls[0].id == "call_1" and r.tool_calls[0].arguments == {"path": "b.py"}
    assert r.usage.output_tokens == 7
    assert seen["body"]["messages"][0] == {"role": "system", "content": "SYS"}
    assert seen["body"]["tools"][0]["function"]["name"] == "read_file"


@pytest.mark.parametrize("code,message", [
    ("insufficient_quota", "You exceeded your current quota."),
    ("credit_balance_exhausted", "You have no credits remaining. Add credits to continue using the API."),
])
async def test_openai_insufficient_quota_is_not_retryable(code, message):
    def handler(request):
        return httpx.Response(429, json={"error": {"message": message, "type": code, "code": code}})

    p = OpenAIProvider("gpt-5", "sk-test")
    p.client = openai.AsyncOpenAI(api_key="sk-test", max_retries=0,
                                  http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ProviderError) as e:
        await p.complete("S", [ChatMessage(role="user", content="x")], [])
    assert e.value.kind == "quota" and not e.value.retryable and "Billing" in e.value.user_message


async def test_compatible_provider_local_needs_no_key_and_uses_base_url():
    from providers.provider_manager import ProviderManager
    from services.settings import Settings

    local = ProviderManager.build(Settings(provider="compatible"), None)
    assert local.name == "compatible" and "11434" in str(local.client.base_url)
    with pytest.raises(ProviderError):
        ProviderManager.build(Settings(provider="compatible", compatible_base_url="https://openrouter.ai/api/v1"), None)

    seen = {}

    def handler(request):
        seen["url"] = str(request.url)
        raise httpx.ConnectError("refused")

    local.client = openai.AsyncOpenAI(api_key="x", base_url="http://localhost:11434/v1", max_retries=0,
                                      http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    with pytest.raises(ProviderError) as e:
        await local.complete("S", [ChatMessage(role="user", content="x")], [])
    assert seen["url"].startswith("http://localhost:11434/v1/chat/completions")
    assert "Ollama" in e.value.user_message


def test_openai_requires_key():
    with pytest.raises(ProviderError):
        OpenAIProvider("gpt-5", None)
