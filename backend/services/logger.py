"""
Vigilant-AI — Structured Logging
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Single source of truth for logging across the backend. Replaces ad-hoc
`print()` calls so that log output is:

  • level-tagged (DEBUG/INFO/WARNING/ERROR/EXCEPTION)
  • timestamped
  • machine-parseable when LOG_FORMAT=json (for production log aggregation)
  • human-readable when LOG_FORMAT=text (default — dev-friendly)

Env vars:
  LOG_LEVEL   = DEBUG | INFO | WARNING | ERROR   (default: INFO)
  LOG_FORMAT  = text | json                       (default: text)

Usage:
    from services.logger import get_logger
    logger = get_logger(__name__)
    logger.info("processing video", extra={"video_id": vid, "duration_s": 12.4})
    logger.exception("ingest failed")   # auto-includes traceback
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any


_CONFIGURED = False


class _JsonFormatter(logging.Formatter):
    """Minimal JSON formatter — stdlib only, no python-json-logger dep.
    Emits one JSON object per log line, suitable for Loki/CloudWatch/Datadog."""

    _STD_ATTRS = {
        "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
        "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
        "created", "msecs", "relativeCreated", "thread", "threadName",
        "processName", "process", "message", "asctime",
    }

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        # Preserve any extra={} kwargs the caller passed in.
        for key, value in record.__dict__.items():
            if key in self._STD_ATTRS or key.startswith("_"):
                continue
            try:
                json.dumps(value)
                payload[key] = value
            except (TypeError, ValueError):
                payload[key] = repr(value)
        return json.dumps(payload, ensure_ascii=False)


def _configure_once() -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return

    level_name = os.environ.get("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    fmt = os.environ.get("LOG_FORMAT", "text").lower()

    handler = logging.StreamHandler(sys.stdout)
    if fmt == "json":
        handler.setFormatter(_JsonFormatter())
    else:
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)-7s %(name)s | %(message)s",
                datefmt="%H:%M:%S",
            )
        )

    root = logging.getLogger()
    # Don't double-add handlers if someone (e.g. uvicorn) configured logging too.
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # Quiet noisy third-party libraries by default.
    for noisy in ("httpx", "httpcore", "urllib3", "google_genai", "google.genai"):
        logging.getLogger(noisy).setLevel(max(level, logging.WARNING))

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a configured logger. Safe to call at import time."""
    _configure_once()
    return logging.getLogger(name)
