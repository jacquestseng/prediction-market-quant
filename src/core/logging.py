"""Structured JSON logging.

Per CLAUDE.md P6.d: every log record carries the active KALSHI_MODE so a
human reading the logs can never confuse paper from live. Per the working
agreement: one JSON record per line, written under logs/.

DESIGN CHOICE (not from research): we hand-roll a tiny formatter rather than
pulling in structlog, because the structure we need is small and fixed and
stdlib `logging` already gives us level filtering + handlers for free.
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from src.core.config import LOGS_DIR, Settings


_INSTALLED = False


class _JsonFormatter(logging.Formatter):
    def __init__(self, mode: str, polymarket_mode: str = "paper") -> None:
        super().__init__()
        # `mode` is Kalshi mode for back-compat (every existing dashboard
        # query and log-grep depends on this field name). `polymarket_mode`
        # is added alongside per CLAUDE.md P6.d (audit H7) so an operator
        # tailing a multi-venue session can never confuse which venue is
        # in which mode.
        self.mode = mode
        self.polymarket_mode = polymarket_mode

    def format(self, record: logging.LogRecord) -> str:
        ts = datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat()
        payload: dict[str, Any] = {
            "ts": ts,
            "mode": self.mode,
            "polymarket_mode": self.polymarket_mode,
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Anything passed via logger.info("...", extra={"foo": "bar"}) lands
        # on the LogRecord as attributes. Pull non-stdlib attrs into the JSON.
        for k, v in record.__dict__.items():
            if k in {
                "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
                "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
                "created", "msecs", "relativeCreated", "thread", "threadName",
                "processName", "process", "taskName",
            }:
                continue
            payload[k] = _jsonable(v)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def _jsonable(v: Any) -> Any:
    """Best-effort cast of a value into something json.dumps can handle."""
    try:
        json.dumps(v)
        return v
    except (TypeError, ValueError):
        return str(v)


def install(settings: Settings, *, log_file: Path | None = None) -> None:
    """Idempotent: install the JSON formatter on the root logger and a
    rotating file handler under logs/<mode>/."""
    global _INSTALLED
    if _INSTALLED:
        return

    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())

    fmt = _JsonFormatter(
        mode=settings.mode,
        polymarket_mode=getattr(settings, "polymarket_mode", "paper"),
    )

    # Stdout handler — humans tail this in dev
    stdout = logging.StreamHandler(stream=sys.stdout)
    stdout.setFormatter(fmt)
    root.addHandler(stdout)

    # File handler — one .jsonl per session
    if log_file is None:
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        sub = LOGS_DIR / settings.mode
        sub.mkdir(parents=True, exist_ok=True)
        log_file = sub / f"session_{ts}.jsonl"
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setFormatter(fmt)
    root.addHandler(file_handler)

    _INSTALLED = True


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


def log_event(logger: logging.Logger, level: int, msg: str, **fields: Any) -> None:
    """Convenience wrapper: logger.log(level, msg, extra=fields).

    Always include module_id, market_ticker, etc. as kwargs — they will
    show up as top-level keys in the JSON record.
    """
    logger.log(level, msg, extra=fields)
