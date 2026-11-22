"""API credential storage via Windows Credential Manager (keyring), with env-var fallback."""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path

log = logging.getLogger(__name__)

SERVICE = "ORBIT"
ENV_NAMES = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "compatible": "ORBIT_COMPATIBLE_API_KEY"}

SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"sk-(?:proj-)?[A-Za-z0-9_\-]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"xox[baprs]-[A-Za-z0-9\-]{10,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
]


def looks_like_secret(text: str) -> bool:
    return any(p.search(text) for p in SECRET_PATTERNS)


def redact(text: str) -> str:
    for p in SECRET_PATTERNS:
        text = p.sub("[REDACTED]", text)
    return text


def _keyring():
    try:
        import keyring  # noqa: PLC0415
        return keyring
    except Exception as exc:  # pragma: no cover - environment dependent
        log.warning("keyring unavailable: %s", exc)
        return None


def get_api_key(provider: str) -> str | None:
    kr = _keyring()
    if kr is not None:
        try:
            value = kr.get_password(SERVICE, f"{provider}_api_key")
            if value:
                return value
        except Exception as exc:
            log.warning("Credential Manager read failed: %s", exc)
    return os.environ.get(ENV_NAMES.get(provider, ""), "") or None


def key_source(provider: str) -> str | None:
    kr = _keyring()
    if kr is not None:
        try:
            if kr.get_password(SERVICE, f"{provider}_api_key"):
                return "Windows Credential Manager"
        except Exception:
            pass
    if os.environ.get(ENV_NAMES.get(provider, "")):
        return f"environment variable {ENV_NAMES[provider]}"
    return None


def set_api_key(provider: str, key: str) -> None:
    kr = _keyring()
    if kr is None:
        raise RuntimeError("Secure credential storage is unavailable on this system.")
    kr.set_password(SERVICE, f"{provider}_api_key", key.strip())


def delete_api_key(provider: str) -> None:
    kr = _keyring()
    if kr is None:
        return
    try:
        kr.delete_password(SERVICE, f"{provider}_api_key")
    except Exception:
        pass


def load_dotenv(path: Path) -> None:
    """Minimal .env loader: KEY=VALUE lines; never overrides existing env vars."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key] = value
