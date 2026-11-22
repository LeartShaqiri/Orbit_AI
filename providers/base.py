"""Provider-independent message model and LLM provider interface."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, Literal

from pydantic import BaseModel, Field


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class ToolResultItem(BaseModel):
    call_id: str
    name: str
    content: str
    is_error: bool = False


class ChatMessage(BaseModel):
    """Provider-neutral conversation entry.

    `context` is app-generated context sent with a user message but not shown in the UI.
    `raw` holds the provider-native assistant content so it can be replayed unchanged
    (required for Anthropic thinking blocks).
    """

    role: Literal["user", "assistant", "tool"]
    content: str = ""
    context: str | None = None
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tool_results: list[ToolResultItem] = Field(default_factory=list)
    raw: dict[str, Any] | None = None
    task_id: str | None = None


class ToolSpec(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]


class Usage(BaseModel):
    input_tokens: int = 0
    output_tokens: int = 0


class ProviderResponse(BaseModel):
    text: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    stop_reason: str = "end_turn"  # end_turn | tool_use | max_tokens | refusal | other
    usage: Usage = Field(default_factory=Usage)
    raw: dict[str, Any] | None = None
    model: str = ""


class ProviderError(Exception):
    """Normalized provider failure with a user-presentable message."""

    def __init__(self, kind: str, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.kind = kind  # auth | rate_limit | connection | bad_request | server | config | unknown
        self.retryable = retryable
        self.user_message = message


TextCallback = Callable[[str], None]


class LLMProvider(ABC):
    name: str = "base"

    def __init__(self, model: str) -> None:
        self.model = model

    @abstractmethod
    async def complete(
        self,
        system: str,
        messages: list[ChatMessage],
        tools: list[ToolSpec],
        on_text: TextCallback | None = None,
        strip_reasoning_before: int | None = None,
    ) -> ProviderResponse:
        """Run one model turn. `strip_reasoning_before`: index before which replayed
        provider-native reasoning must be dropped (history was trimmed)."""

    async def test_connection(self) -> str:
        response = await self.complete(
            "You are a connectivity check. Reply with the single word: ok",
            [ChatMessage(role="user", content="ping")], [],
        )
        return f"Connected to {self.name} ({response.model or self.model})."

    async def aclose(self) -> None:  # pragma: no cover - optional
        return None


def user_text(message: ChatMessage) -> str:
    if message.context:
        return f"{message.context}\n\n{message.content}"
    return message.content
