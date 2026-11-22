"""Anthropic (Claude) provider using the official SDK with streaming and tool use."""
from __future__ import annotations

import logging
from typing import Any

import anthropic

from providers.base import (
    ChatMessage, LLMProvider, ProviderError, ProviderResponse, TextCallback, ToolCall, ToolSpec, Usage, user_text,
)

log = logging.getLogger(__name__)

FALLBACK_BETA = "server-side-fallback-2026-07-01"
REASONING_BLOCKS = {"thinking", "redacted_thinking"}


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self, model: str, api_key: str | None, effort: str | None = "high",
                 fallbacks: bool = True, max_tokens: int = 64000) -> None:
        super().__init__(model)
        # With no key, the SDK still resolves ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile.
        self.client = anthropic.AsyncAnthropic(api_key=api_key) if api_key else anthropic.AsyncAnthropic()
        self.effort = effort
        self.fallbacks = fallbacks
        self.max_tokens = max_tokens

    # ---------------------------------------------------------- conversion
    @staticmethod
    def to_api_messages(messages: list[ChatMessage], strip_reasoning_before: int | None = None) -> list[dict]:
        out: list[dict] = []
        for i, m in enumerate(messages):
            if m.role == "user":
                out.append({"role": "user", "content": [{"type": "text", "text": user_text(m) or "(empty)"}]})
            elif m.role == "assistant":
                content: list[dict[str, Any]]
                if m.raw and m.raw.get("provider") == "anthropic" and m.raw.get("content"):
                    content = list(m.raw["content"])  # replay unchanged (thinking blocks included)
                    if strip_reasoning_before is not None and i < strip_reasoning_before:
                        content = [b for b in content if b.get("type") not in REASONING_BLOCKS]
                else:
                    content = []
                    if m.content:
                        content.append({"type": "text", "text": m.content})
                    for c in m.tool_calls:
                        content.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments})
                if not content:
                    content = [{"type": "text", "text": "(no response)"}]
                out.append({"role": "assistant", "content": content})
            else:
                out.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": r.call_id, "content": r.content or "(no output)",
                     "is_error": r.is_error}
                    for r in m.tool_results
                ]})
        return out

    @staticmethod
    def to_api_tools(tools: list[ToolSpec]) -> list[dict]:
        return [{"name": t.name, "description": t.description, "input_schema": t.parameters,
                 "eager_input_streaming": True} for t in tools]

    # ---------------------------------------------------------- request
    async def complete(self, system: str, messages: list[ChatMessage], tools: list[ToolSpec],
                       on_text: TextCallback | None = None, strip_reasoning_before: int | None = None) -> ProviderResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "system": system,
            "messages": self.to_api_messages(messages, strip_reasoning_before),
        }
        if tools:
            kwargs["tools"] = self.to_api_tools(tools)
        if self.effort:
            kwargs["output_config"] = {"effort": self.effort}
        use_fallbacks = self.fallbacks
        json_retries = 0
        while True:
            call = dict(kwargs)
            if use_fallbacks:
                call["extra_headers"] = {"anthropic-beta": FALLBACK_BETA}
                call["extra_body"] = {"fallbacks": "default"}
            try:
                async with self.client.messages.stream(**call) as stream:
                    async for event in stream:
                        if event.type == "text" and on_text:
                            on_text(event.text)
                    message = await stream.get_final_message()
                break
            except ValueError:
                # Tool-input JSON the SDK could not parse; no tool_use_id exists to answer, so re-issue.
                json_retries += 1
                if json_retries > 2:
                    raise ProviderError("bad_request", "The model produced malformed tool input repeatedly.")
                continue
            except anthropic.BadRequestError as exc:
                if use_fallbacks and "fallback" in str(exc).lower():
                    log.warning("Server-side fallbacks rejected; retrying without them: %s", exc)
                    use_fallbacks = False
                    continue
                raise ProviderError("bad_request", f"The AI provider rejected the request: {_msg(exc)}") from exc
            except anthropic.AuthenticationError as exc:
                raise ProviderError("auth", "Anthropic authentication failed. Check your API key in Settings.") from exc
            except anthropic.PermissionDeniedError as exc:
                raise ProviderError("auth", f"Anthropic denied access: {_msg(exc)}") from exc
            except anthropic.NotFoundError as exc:
                raise ProviderError("config", f"Model '{self.model}' was not found. Check the model in Settings.") from exc
            except anthropic.RateLimitError as exc:
                raise ProviderError("rate_limit", "Anthropic rate limit reached. Please wait and retry.", retryable=True) from exc
            except anthropic.APIStatusError as exc:
                retryable = exc.status_code >= 500
                raise ProviderError("server", f"Anthropic API error {exc.status_code}: {_msg(exc)}", retryable=retryable) from exc
            except anthropic.APIConnectionError as exc:
                raise ProviderError("connection", "Could not reach the Anthropic API. Check your connection.", retryable=True) from exc

        text_parts, calls = [], []
        for block in message.content:
            if block.type == "text":
                text_parts.append(block.text)
            elif block.type == "tool_use":
                args = block.input if isinstance(block.input, dict) else {"__invalid_input__": str(block.input)}
                calls.append(ToolCall(id=block.id, name=block.name, arguments=args))
        stop = message.stop_reason or "end_turn"
        if stop not in ("end_turn", "tool_use", "max_tokens", "refusal"):
            stop = "tool_use" if calls else "end_turn"
        return ProviderResponse(
            text="".join(text_parts), tool_calls=calls, stop_reason=stop, model=message.model,
            usage=Usage(input_tokens=message.usage.input_tokens or 0, output_tokens=message.usage.output_tokens or 0),
            raw={"provider": "anthropic", "model": message.model,
                 "content": [b.to_dict(mode="json") for b in message.content]},
        )

    async def aclose(self) -> None:
        await self.client.close()


def _msg(exc: Exception) -> str:
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
    return str(exc)[:300]
