"""Builds the configured provider from settings and secure credentials."""
from __future__ import annotations

from providers.base import LLMProvider, ProviderError
from services import secrets
from services.settings import Settings


class ProviderManager:
    def __init__(self) -> None:
        self._cache_key: tuple | None = None
        self._provider: LLMProvider | None = None

    @staticmethod
    def has_credentials(settings: Settings) -> bool:
        return settings.is_local_endpoint or secrets.get_api_key(settings.provider) is not None

    def get(self, settings: Settings) -> LLMProvider:
        key = secrets.get_api_key(settings.provider)
        cache_key = (settings.provider, settings.active_model, settings.anthropic_effort,
                     settings.anthropic_fallbacks, settings.compatible_base_url, hash(key))
        if self._provider is not None and cache_key == self._cache_key:
            return self._provider
        self._provider = self.build(settings, key)
        self._cache_key = cache_key
        return self._provider

    @staticmethod
    def build(settings: Settings, key: str | None) -> LLMProvider:
        if settings.provider == "anthropic":
            from providers.anthropic_provider import AnthropicProvider
            return AnthropicProvider(settings.anthropic_model, key, effort=settings.anthropic_effort,
                                     fallbacks=settings.anthropic_fallbacks)
        if settings.provider == "openai":
            from providers.openai_provider import OpenAIProvider
            return OpenAIProvider(settings.openai_model, key)
        if settings.provider == "compatible":
            from providers.openai_provider import OpenAIProvider
            return OpenAIProvider(settings.compatible_model, key, base_url=settings.compatible_base_url,
                                  require_key=not settings.is_local_endpoint, name="compatible")
        raise ProviderError("config", f"Unknown provider '{settings.provider}'.")
