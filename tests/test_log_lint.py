"""Log line discipline (CLAUDE.md A8 / P6.d):

Every JSON record under logs/<mode>/session_*.jsonl must carry a 'mode'
field so a human reading the logs can never confuse paper from live.

The structured log formatter in src/core/logging.py installs the mode
on every record; this test scans the most recent session log to verify
it actually emitted that field.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir)))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import pytest

LOGS_DIR = PROJECT_ROOT / "logs"


def _all_session_files() -> list[Path]:
    out: list[Path] = []
    for sub in ("paper", "live", "demo", "backtest"):
        d = LOGS_DIR / sub
        if d.exists():
            out.extend(sorted(d.glob("session_*.jsonl")))
    return out


def test_session_logs_carry_mode_field():
    """Every JSON line in every session log carries a 'mode' key."""
    files = _all_session_files()
    if not files:
        pytest.skip("no session logs to lint yet")
    bad: list[tuple[str, int, str]] = []
    for f in files:
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            if "mode" not in rec:
                bad.append((str(f), i, line[:120]))
    assert not bad, (
        f"{len(bad)} log records missing the 'mode' field: "
        + "; ".join(f"{p}:{i}" for p, i, _ in bad[:5])
    )


def test_session_log_modes_match_directory():
    """A log under logs/paper must declare mode='paper'; same for live/demo/backtest."""
    files = _all_session_files()
    if not files:
        pytest.skip("no session logs to lint yet")
    mismatches: list[str] = []
    for f in files:
        expected_mode = f.parent.name
        try:
            text = f.read_text(encoding="utf-8")
        except OSError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(rec, dict):
                continue
            mode = rec.get("mode")
            if mode != expected_mode:
                mismatches.append(f"{f}:{i} mode={mode!r} expected={expected_mode!r}")
                break  # one per file is enough
    assert not mismatches, (
        "Log lines declared a mode mismatching their directory: "
        + "; ".join(mismatches[:5])
    )
