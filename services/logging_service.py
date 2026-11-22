"""Diagnostics and audit logging with secret redaction."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path

from services.secrets import redact

AUDIT_LOGGER = "orbit.audit"


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        record.msg = redact(msg)
        record.args = ()
        return True


def setup_logging(log_dir: Path, level: int = logging.INFO) -> None:
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if any(getattr(h, "_orbit", False) for h in root.handlers):
        return
    root.setLevel(level)
    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")

    app_handler = RotatingFileHandler(log_dir / "orbit.log", maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    app_handler.setFormatter(fmt)
    app_handler.addFilter(RedactingFilter())
    app_handler._orbit = True  # type: ignore[attr-defined]
    root.addHandler(app_handler)

    console = logging.StreamHandler()
    console.setLevel(logging.WARNING)
    console.setFormatter(fmt)
    console.addFilter(RedactingFilter())
    console._orbit = True  # type: ignore[attr-defined]
    root.addHandler(console)

    audit = logging.getLogger(AUDIT_LOGGER)
    audit.propagate = False
    audit_handler = RotatingFileHandler(log_dir / "audit.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    audit_handler.setFormatter(logging.Formatter("%(message)s"))
    audit_handler.addFilter(RedactingFilter())
    audit.addHandler(audit_handler)
    audit.setLevel(logging.INFO)

    for noisy in ("httpx", "httpcore", "anthropic", "openai"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def audit(event: str, **fields) -> None:
    """Append a structured audit record (tool executions, approvals, denials)."""
    record = {"ts": datetime.now(timezone.utc).isoformat(), "event": event, **fields}
    logging.getLogger(AUDIT_LOGGER).info(json.dumps(record, default=str, ensure_ascii=False))
