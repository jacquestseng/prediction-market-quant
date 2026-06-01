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


def _strip_comments(text: str) -> str:
    """Blank out `#` comment tails so explanatory comments that mention
    `extra={"module": ...}` etc. don't false-positive the regex scans.
    Naive but sufficient: replaces from the first unquoted `#` to EOL with
    spaces (preserving line count + offsets for line-number reporting).
    A `#` inside a string literal is rare in these files and at worst
    causes a missed scan of that line, not a false positive."""
    out = []
    for line in text.split("\n"):
        in_s: str | None = None
        cut = len(line)
        i = 0
        while i < len(line):
            c = line[i]
            if in_s:
                if c == in_s:
                    in_s = None
            elif c in ("'", '"'):
                in_s = c
            elif c == "#":
                cut = i
                break
            i += 1
        out.append(line[:cut] + " " * (len(line) - cut))
    return "\n".join(out)


def test_no_reserved_logrecord_keys_in_extra_dicts() -> None:
    offenders: list[tuple[str, int, str]] = []
    for f in SRC_ROOT.rglob("*.py"):
        text = _strip_comments(f.read_text(encoding="utf-8", errors="ignore"))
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


# Audit-57: the JSON formatter's own SESSION-ANCHOR fields. Unlike the
# LogRecord-reserved keys above (which raise KeyError), these don't crash —
# a colliding extra= value would SILENTLY overwrite the field in the
# emitted JSON. `mode` is the P6.d audit anchor: every line in a paper
# session log MUST read mode='paper'. A kalshi mode_violation_blocked call
# passing extra={"mode": "backtest"} corrupted the on-disk session file and
# tripped tests/test_log_lint.py. The formatter now guards these by
# re-prefixing a colliding extra key as extra_<key>.
_FORMATTER_SESSION_FIELDS = ("ts", "mode", "polymarket_mode", "level",
                             "logger", "msg")


def test_formatter_extra_cannot_overwrite_session_fields() -> None:
    """A colliding extra= key must NOT clobber the formatter's authoritative
    session fields — it is preserved under an extra_<key> name instead."""
    import json
    import logging as _logging
    from src.core.logging import _JsonFormatter

    fmt = _JsonFormatter(mode="paper", polymarket_mode="paper")
    rec = _logging.LogRecord(
        "src.core.venues.kalshi", _logging.WARNING, "x", 0,
        "mode_violation_blocked", None, None,
    )
    # Simulate the historical bug payload: extra={"mode": "backtest"}.
    rec.__dict__["mode"] = "backtest"
    rec.__dict__["op"] = "create_order_group"
    out = json.loads(fmt.format(rec))
    # The session anchor is preserved; the colliding value is relocated.
    assert out["mode"] == "paper"
    assert out["extra_mode"] == "backtest"
    # A non-colliding extra key passes through unchanged.
    assert out["op"] == "create_order_group"


def test_no_extra_mode_key_in_source() -> None:
    """No logger call may pass extra={"mode": ...} — it is the P6.d session
    anchor. Use a distinct key (e.g. 'attempted_mode'). The formatter guards
    this defensively, but keeping it out of source keeps the JSON clean and
    the intent explicit."""
    offenders: list[tuple[str, int]] = []
    mode_key_re = re.compile(r"""['"]mode['"]\s*:""")
    for f in SRC_ROOT.rglob("*.py"):
        text = _strip_comments(f.read_text(encoding="utf-8", errors="ignore"))
        for m in _EXTRA_RE.finditer(text):
            if mode_key_re.search(m.group(1)):
                line = text[: m.start()].count("\n") + 1
                offenders.append((str(f.relative_to(SRC_ROOT)), line))
    assert not offenders, (
        "logger.* extra= dicts pass a bare 'mode' key — this is the P6.d "
        "session-anchor field; passing it via extra corrupts the audit "
        "trail. Use 'attempted_mode' / 'effective_mode' / etc.:\n"
        + "\n".join(f"  {f}:{ln}" for f, ln in offenders)
    )
