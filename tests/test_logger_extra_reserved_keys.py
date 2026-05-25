"""Audit-40 regression: no `extra={"<reserved-key>": ...}` in logger calls.

Background: Python's `logging.makeRecord` raises
`KeyError("Attempt to overwrite '<key>' in LogRecord")` if `extra=` contains
any key that conflicts with a LogRecord attribute. The runner.py:3325
`logger.info("preflight_post_only_cross_skipped", extra={"module": ...})`
shipped in audit-42 (2026-05-24) crashed every fresh-ticker quote attempt
where the bot's bid+1¢ maker quote would cross the live ask — silently
draining trade flow with no DB row, no order, no further attempt.

This test walks every .py file under src/ and asserts no `extra=` dict
literal uses a string key matching the LogRecord reserved set.
"""
from __future__ import annotations

import re
from pathlib import Path


# Python logging LogRecord attribute names — passing any of these via
# extra= causes makeRecord() to raise KeyError.
# Source: https://docs.python.org/3/library/logging.html#logrecord-attributes
RESERVED_LOGRECORD_KEYS: frozenset[str] = frozenset({
    "name", "msg", "args", "levelname", "levelno", "pathname", "filename",
    "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName",
    "created", "msecs", "relativeCreated", "thread", "threadName",
    "processName", "process", "message", "asctime",
})

SRC_ROOT = Path(__file__).resolve().parents[1] / "src"

# Match `extra={...}` dict-literal bodies, non-nested. Nested dicts inside
# the body are fine since we only inspect the top-level keys.
_EXTRA_RE = re.compile(r"extra=\{([^{}]*)\}", re.DOTALL)
_KEY_RE = re.compile(r"""['"](\w+)['"]\s*:""")


def test_no_reserved_logrecord_keys_in_extra_dicts() -> None:
    offenders: list[tuple[str, int, str]] = []
    for f in SRC_ROOT.rglob("*.py"):
        text = f.read_text(encoding="utf-8", errors="ignore")
        for m in _EXTRA_RE.finditer(text):
            body = m.group(1)
            for km in _KEY_RE.finditer(body):
                key = km.group(1)
                if key in RESERVED_LOGRECORD_KEYS:
                    line = text[: m.start()].count("\n") + 1
                    offenders.append((str(f.relative_to(SRC_ROOT)), line, key))
    assert not offenders, (
        "logger.* extra= dicts use Python logging RESERVED LogRecord "
        "keys — these cause KeyError at runtime and silently drain "
        "control flow. Rename the offending key (e.g. 'msg' → 'detail' "
        "or 'raw'; 'module' → 'module_id'):\n"
        + "\n".join(f"  {f}:{ln}  key={k!r}" for f, ln, k in offenders)
    )
