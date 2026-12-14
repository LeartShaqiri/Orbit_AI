"""Application settings: JSON-backed, validated with Pydantic. Never holds secrets."""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError, field_validator

log = logging.getLogger(__name__)

DEFAULT_EXCLUDED_DIRS = [
    ".git", ".hg", ".svn", ".venv", "venv", "env", "node_modules", "__pycache__",
    ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".idea", ".vscode",
    "dist", "build", "site-packages", "$RECYCLE.BIN", "System Volume Information",
]

PROVIDERS = ("anthropic", "openai", "compatible")
OLLAMA_URL = "http://localhost:11434/v1"
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


def data_dir() -> Path:
    """Local data directory (outside OneDrive-synced folders to keep SQLite safe)."""
    override = os.environ.get("ORBIT_DATA_DIR")
    if override:
        path = Path(override)
    else:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
        path = Path(base) / "ORBIT"
    path.mkdir(parents=True, exist_ok=True)
    return path


class Settings(BaseModel):
    provider: str = "anthropic"
    anthropic_model: str = "claude-opus-5-5"
    anthropic_effort: str = "high"
    anthropic_fallbacks: bool = True
    openai_model: str = "gpt-5"
    compatible_base_url: str = OLLAMA_URL
    compatible_model: str = "qwen2.5:7b"

    workspace_roots: list[str] = Field(default_factory=list)
    excluded_dirs: list[str] = Field(default_factory=lambda: list(DEFAULT_EXCLUDED_DIRS))

    max_steps: int = Field(20, ge=1, le=200)
    max_task_tokens: int = Field(150_000, ge=5_000, le=5_000_000)
    max_task_seconds: int = Field(900, ge=30, le=7200)
    tool_timeout_seconds: int = Field(60, ge=5, le=1800)
    command_timeout_seconds: int = Field(180, ge=5, le=3600)
    approval_timeout_seconds: int = Field(600, ge=30, le=7200)
    max_tool_output_chars: int = Field(12_000, ge=2_000, le=500_000)
    history_char_budget: int = Field(120_000, ge=20_000)
    auto_approve_workspace_edits: bool = False

    pet_wander: bool = True
    pet_follow: bool = True
    pet_chatter: bool = True
    pet_speak: bool = True
    pet_wake: bool = False

    @field_validator("provider")
    @classmethod
    def _provider(cls, v: str) -> str:
        if v not in PROVIDERS:
            raise ValueError(f"provider must be one of {PROVIDERS}")
        return v

    @field_validator("anthropic_effort")
    @classmethod
    def _effort(cls, v: str) -> str:
        if v not in EFFORT_LEVELS:
            raise ValueError(f"effort must be one of {EFFORT_LEVELS}")
        return v

    @property
    def active_model(self) -> str:
        return {"anthropic": self.anthropic_model, "openai": self.openai_model,
                "compatible": self.compatible_model}[self.provider]

    @property
    def is_local_endpoint(self) -> bool:
        url = self.compatible_base_url.lower()
        return self.provider == "compatible" and ("localhost" in url or "127.0.0.1" in url)


class SettingsStore:
    """Thread-safe load/save of settings.json with atomic writes."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (data_dir() / "settings.json")
        self._lock = threading.Lock()
        self._settings = self._load()

    def _load(self) -> Settings:
        if not self.path.exists():
            return Settings()
        try:
            return Settings.model_validate(json.loads(self.path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError, ValidationError) as exc:
            log.error("Settings file unreadable, using defaults: %s", exc)
            backup = self.path.with_suffix(".invalid.json")
            try:
                self.path.replace(backup)
            except OSError:
                pass
            return Settings()

    def get(self) -> Settings:
        with self._lock:
            return self._settings.model_copy(deep=True)

    def save(self, settings: Settings) -> None:
        settings = Settings.model_validate(settings.model_dump())
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(settings.model_dump_json(indent=2), encoding="utf-8")
            tmp.replace(self.path)
            self._settings = settings

    def update(self, **changes) -> Settings:
        current = self.get().model_dump()
        current.update(changes)
        new = Settings.model_validate(current)
        self.save(new)
        return new
