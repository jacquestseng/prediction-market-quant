"""Tests for the supervisor's clean-restart classifier.

Per session-7 audit (P1.2): Python on Windows reports os._exit(-1) as
4294967295 which historically tripped the runner_crash alert on every
clean periodic --max-seconds restart. The classifier peeks the last 8KB
of the most recent paper session log for `runner_max_seconds_reached`
to distinguish a deliberate restart from an actual crash.

A regression here would either:
- Spam the operator with false runner_crash alerts every restart, OR
- Silently swallow real crashes by misclassifying them as clean.

Both are bad. Cover both directions.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_classifier_returns_false_when_logs_dir_missing(monkeypatch, tmp_path):
    """No paper logs at all → not a clean restart (it's just a fresh box)."""
    from src.live import supervisor

    fake_logs = tmp_path / "no_such_dir"
    monkeypatch.setattr(
        "src.core.config.LOGS_PAPER_DIR", fake_logs, raising=False,
    )
    assert supervisor._is_clean_max_seconds_exit(rc=4294967295) is False


def test_classifier_returns_false_on_crash_log(monkeypatch, tmp_path):
    """Latest log ends with a traceback, not max_seconds_reached → crash."""
    from src.live import supervisor

    logs = tmp_path / "paper"
    logs.mkdir()
    crashy = logs / "session_20260507T000000Z.jsonl"
    crashy.write_text(
        '{"ts":"...","event":"book_update"}\n'
        '{"ts":"...","event":"strategy_signal"}\n'
        '{"ts":"...","event":"runner_crash","traceback":"KeyError"}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("src.core.config.LOGS_PAPER_DIR", logs, raising=False)
    assert supervisor._is_clean_max_seconds_exit(rc=1) is False


def test_classifier_returns_true_on_max_seconds_log(monkeypatch, tmp_path):
    """Latest log ends with `runner_max_seconds_reached` → clean restart."""
    from src.live import supervisor

    logs = tmp_path / "paper"
    logs.mkdir()
    clean = logs / "session_20260507T120000Z.jsonl"
    clean.write_text(
        '{"ts":"...","event":"book_update"}\n'
        '{"ts":"...","event":"runner_max_seconds_reached","seconds":3600}\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("src.core.config.LOGS_PAPER_DIR", logs, raising=False)
    # Windows reports os._exit(-1) as 4294967295. Verify both shapes.
    assert supervisor._is_clean_max_seconds_exit(rc=4294967295) is True
    assert supervisor._is_clean_max_seconds_exit(rc=-1) is True


def test_classifier_uses_most_recent_log(monkeypatch, tmp_path):
    """Older crash log + newer clean log → clean. Sorted by mtime."""
    import time

    from src.live import supervisor

    logs = tmp_path / "paper"
    logs.mkdir()
    older = logs / "session_old.jsonl"
    older.write_text("crash content here, no max_seconds\n", encoding="utf-8")
    # ensure mtime ordering despite same dir
    time.sleep(0.05)
    newer = logs / "session_new.jsonl"
    newer.write_text(
        '{"ts":"...","event":"runner_max_seconds_reached"}\n', encoding="utf-8",
    )
    monkeypatch.setattr("src.core.config.LOGS_PAPER_DIR", logs, raising=False)
    assert supervisor._is_clean_max_seconds_exit(rc=4294967295) is True


def test_classifier_handles_huge_log_via_8kb_tail(monkeypatch, tmp_path):
    """If the marker is in the last 8KB but the file is 200KB, still found."""
    from src.live import supervisor

    logs = tmp_path / "paper"
    logs.mkdir()
    big = logs / "session_huge.jsonl"
    # 200KB of book updates, then the marker in the last 1KB
    pad = '{"ts":"...","event":"book_update"}\n' * 5000
    big.write_text(pad + '{"ts":"...","event":"runner_max_seconds_reached"}\n',
                   encoding="utf-8")
    monkeypatch.setattr("src.core.config.LOGS_PAPER_DIR", logs, raising=False)
    assert supervisor._is_clean_max_seconds_exit(rc=4294967295) is True


def test_classifier_does_not_match_marker_buried_deep_in_file(
    monkeypatch, tmp_path,
):
    """Marker more than 8KB before the end → NOT a clean restart.

    Defensive: if the runner emitted `runner_max_seconds_reached` and
    then ran for hours afterwards (impossible by design, but if it
    happened due to a bug), we shouldn't classify the eventual crash
    as a clean restart."""
    from src.live import supervisor

    logs = tmp_path / "paper"
    logs.mkdir()
    big = logs / "session_misordered.jsonl"
    # Marker first, then 20KB of pad — last 8KB does NOT contain it.
    pad = '{"ts":"...","event":"book_update"}\n' * 1000
    big.write_text(
        '{"ts":"...","event":"runner_max_seconds_reached"}\n' + pad,
        encoding="utf-8",
    )
    monkeypatch.setattr("src.core.config.LOGS_PAPER_DIR", logs, raising=False)
    assert supervisor._is_clean_max_seconds_exit(rc=4294967295) is False
