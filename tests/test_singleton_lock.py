"""Tests for the atomic single-instance lock (audit-53)."""
from __future__ import annotations

import os

from src.core import singleton_lock


def test_acquire_then_second_refuses(tmp_path):
    lock = tmp_path / "_x.pid"
    ok, holder = singleton_lock.acquire(lock)
    assert ok and holder is None
    assert lock.read_text().strip() == str(os.getpid())
    # Same process re-acquiring is idempotent (holder == me).
    ok2, _ = singleton_lock.acquire(lock)
    assert ok2


def test_live_holder_blocks(tmp_path, monkeypatch):
    lock = tmp_path / "_x.pid"
    # Pretend a DIFFERENT, live pid holds it.
    lock.write_text("424242")
    monkeypatch.setattr(singleton_lock, "pid_alive", lambda pid: pid == 424242)
    ok, holder = singleton_lock.acquire(lock)
    assert not ok and holder == 424242


def test_stale_lock_reclaimed(tmp_path, monkeypatch):
    lock = tmp_path / "_x.pid"
    lock.write_text("999999")  # dead holder
    monkeypatch.setattr(singleton_lock, "pid_alive", lambda pid: False)
    ok, holder = singleton_lock.acquire(lock)
    assert ok and holder is None
    assert lock.read_text().strip() == str(os.getpid())


def test_empty_lock_refuses_for_safety(tmp_path):
    lock = tmp_path / "_x.pid"
    lock.write_text("")  # mid-write window / truncated → never double-run
    ok, holder = singleton_lock.acquire(lock)
    assert not ok and holder == 0


def test_release_only_when_owned(tmp_path):
    lock = tmp_path / "_x.pid"
    singleton_lock.acquire(lock)
    singleton_lock.release(lock)
    assert not lock.exists()
    # Releasing someone else's live lock is a no-op.
    lock.write_text("424242")
    singleton_lock.release(lock)
    assert lock.exists()


def test_pid_alive_self_true():
    assert singleton_lock.pid_alive(os.getpid())
    assert not singleton_lock.pid_alive(0)
    assert not singleton_lock.pid_alive(-1)
