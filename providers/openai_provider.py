"""OpenAI provider using Chat Completions streaming with function calling."""
from __future__ import annotations

import json
from typing import Any

import openai

from providers.base import (
    ChatMessage, LLMProvider, ProviderError, ProviderResponse, TextCallback, ToolCall, ToolSpec, Usage, user_text,
)


class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self, model: str, api_key: str | None, base_url: str | None = None,
                 require_key: bool = True, name: str = "openai") -> None:
        super().__init__(model)
        self.name = name
        self.base_url = base_url
        if not api_key and require_key:
            raise ProviderError("auth", "No API key configured for this provider. Add one in Settings.")
        # Local servers such as Ollama ignore the key, but the SDK requires a non-empty value.
        self.client = openai.AsyncOpenAI(api_key=api_key or "not-needed", base_url=base_url, max_retries=1,
                                         timeout=600)

    @staticmethod
    def to_api_messages(system: str, messages: list[ChatMessage]) -> list[dict]:
        out: list[dict[str, Any]] = [{"role": "system", "content": system}]
        for m in messages:
            if m.role == "user":
                out.append({"role": "user", "content": user_text(m) or "(empty)"})
            elif m.role == "assistant":
                entry: dict[str, Any] = {"role": "assistant", "content": m.content or None}
                if m.tool_calls:
                    entry["tool_calls"] = [
                        {"id": c.id, "type": "function",
                         "function": {"name": c.name, "arguments": json.dumps(c.arguments)}}
                        for c in m.tool_calls
                    ]
                if entry["content"] is None and "tool_calls" not in entry:
                    entry["content"] = "(no response)"
                out.append(entry)
            else:
                for r in m.tool_results:
                    out.append({"role": "tool", "tool_call_id": r.call_id, "content": r.content or "(no output)"})
        return out

    @staticmethod
    def to_api_tools(tools: list[ToolSpec]) -> list[dict]:
        return [{"type": "function", "function": {"name": t.name, "description": t.description,
                                                  "parameters": t.parameters}} for t in tools]

    async def complete(self, system: str, messages: list[ChatMessage], tools: list[ToolSpec],
                       on_text: TextCallback | None = None, strip_reasoning_before: int | None = None) -> ProviderResponse:
        kwargs: dict[str, Any] = {
            "model": self.model,
            "messages": self.to_api_messages(system, messages),
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if tools:
            kwargs["tools"] = self.to_api_tools(tools)
        text: list[str] = []
        pending: dict[int, dict[str, str]] = {}
        finish = None
        usage = Usage()
        model = self.model
        try:
            stream = await self.client.chat.completions.create(**kwargs)
            async for chunk in stream:
                model = chunk.model or model
                if chunk.usage:
                    usage = Usage(input_tokens=chunk.usage.prompt_tokens or 0,
                                  output_tokens=chunk.usage.completion_tokens or 0)
                if not chunk.choices:
                    continue
                choice = chunk.choices[0]
                delta = choice.delta
                if delta and delta.content:
                    text.append(delta.content)
                    if on_text:
                        on_text(delta.content)
                if delta and delta.tool_calls:
                    for tc in delta.tool_calls:
                        slot = pending.setdefault(tc.index, {"id": "", "name": "", "arguments": ""})
                        if tc.id:
                            slot["id"] = tc.id
                        if tc.function and tc.function.name:
                            slot["name"] += tc.function.name
                        if tc.function and tc.function.arguments:
                            slot["arguments"] += tc.function.arguments
                if choice.finish_reason:
                    finish = choice.finish_reason
        except openai.AuthenticationError as exc:
            raise ProviderError("auth", "OpenAI authentication failed. Check your API key in Settings.") from exc
        except openai.NotFoundError as exc:
            hint = f" If you use Ollama, run:  ollama pull {self.model}" if self.base_url else ""
            raise ProviderError("config", f"Model '{self.model}' was not found.{hint}") from exc
        except openai.RateLimitError as exc:
            code, detail = _error_info(exc)
            if code in ("insufficient_quota", "credit_balance_exhausted", "billing_hard_limit_reached") or \
                    any(w in detail.lower() for w in ("credit", "quota", "billing")):
                raise ProviderError("quota", "Your OpenAI account has no available quota or credit. Add a payment "
                                    "method or credits at platform.openai.com (Billing), then try again. "
                                    f"OpenAI says: {detail}") from exc
            raise ProviderError("rate_limit", f"OpenAI rate limit reached ({code or '429'}): {detail}",
                                retryable=True) from exc
        except openai.BadRequestError as exc:
            raise ProviderError("bad_request", f"OpenAI rejected the request: {str(exc)[:300]}") from exc
        except openai.APIStatusError as exc:
            raise ProviderError("server", f"OpenAI API error {exc.status_code}.", retryable=exc.status_code >= 500) from exc
        except openai.APIConnectionError as exc:
            if self.base_url and ("localhost" in self.base_url or "127.0.0.1" in self.base_url):
                raise ProviderError("connection", f"Could not reach the local model server at {self.base_url}. "
                                    "Is Ollama installed and running?") from exc
            raise ProviderError("connection", f"Could not reach {self.base_url or 'the OpenAI API'}.",
                                retryable=True) from exc

        calls = []
        for index in sorted(pending):
            slot = pending[index]
            try:
                args = json.loads(slot["arguments"] or "{}")
                if not isinstance(args, dict):
                    raise ValueError
            except ValueError:
                args = {"__invalid_input__": slot["arguments"][:2000]}
            calls.append(ToolCall(id=slot["id"] or f"call_{index}", name=slot["name"], arguments=args))
        stop = {"tool_calls": "tool_use", "length": "max_tokens", "content_filter": "refusal"}.get(finish or "", "end_turn")
        if calls and stop == "end_turn":
            stop = "tool_use"
        return ProviderResponse(text="".join(text), tool_calls=calls, stop_reason=stop, usage=usage, model=model,
                                raw={"provider": "openai", "model": model})

    async def aclose(self) -> None:
        await self.client.close()


def _error_info(exc: Exception) -> tuple[str | None, str]:
    body = getattr(exc, "body", None)
    err = body.get("error", body) if isinstance(body, dict) else None
    if isinstance(err, dict):
        return err.get("code") or err.get("type"), str(err.get("message", ""))[:300]
    return getattr(exc, "code", None), str(exc)[:300]
