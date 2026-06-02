"""Tests for the atomic single-instance lock (audit-53)."""
from __future__ import annotations

import os

from src.core import singleton_lock


def test_pid_create_time_lockfile_not_misread_as_zero(tmp_path):
    """Audit-63 regression: the audit-58 "pid:create_time" lockfile format
    must parse to the embedded PID, NOT 0. A naive int(read_text()) threw on
    the colon → pid 0, which made `pmq doctor` report 'unreadable' and —
    worse — made `pmq db-compact`/`predeploy` think the supervisor was DOWN
    and mutate the DB under a live supervisor. The CLI guards now route
    through _read_holder; pin its contract here."""
    lock = tmp_path / "_supervisor.pid"
    lock.write_text("8488:13424870313.700525", encoding="utf-8")
    pid, ct = singleton_lock._read_holder(lock)
    assert pid == 8488, "pid:create_time must parse to the embedded pid"
    assert ct == 13424870313.700525
    # Legacy bare-PID still works.
    lock.write_text("4242", encoding="utf-8")
    pid2, ct2 = singleton_lock._read_holder(lock)
    assert pid2 == 4242 and ct2 is None


def test_acquire_then_second_refuses(tmp_path):
    lock = tmp_path / "_x.pid"
    ok, holder = singleton_lock.acquire(lock)
    assert ok and holder is None
    # Audit-58 A2: lockfile is now "pid:create_time" (was a bare PID).
    pid, ct = singleton_lock._read_holder(lock)
    assert pid == os.getpid()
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
    lock.write_text("999999")  # dead holder (legacy bare-PID format)
    monkeypatch.setattr(singleton_lock, "pid_alive", lambda pid: False)
    ok, holder = singleton_lock.acquire(lock)
    assert ok and holder is None
    pid, ct = singleton_lock._read_holder(lock)
    assert pid == os.getpid()


def test_reused_pid_with_different_create_time_is_reclaimed(tmp_path, monkeypatch):
    """Audit-58 A2: an orphaned lockfile whose PID was REUSED by a different
    process (same PID, different create_time) must be treated as stale and
    reclaimed — not mistaken for the original live holder. This is the
    'wedged restart after a crash' failure the operator hit."""
    lock = tmp_path / "_x.pid"
    # Old holder recorded pid 4242 with create_time 100.0.
    lock.write_text("4242:100.0")
    # PID 4242 is now ALIVE (reused) but belongs to a DIFFERENT process whose
    # create_time is 999.0 (not 100.0).
    monkeypatch.setattr(singleton_lock, "pid_alive", lambda pid: pid == 4242)
    monkeypatch.setattr(
        singleton_lock, "_proc_create_time",
        lambda pid: 999.0 if pid == 4242 else 555.0,
    )
    ok, holder = singleton_lock.acquire(lock)
    assert ok and holder is None, "reused PID must be reclaimed, not block startup"


def test_legacy_bare_pid_live_holder_still_blocks(tmp_path, monkeypatch):
    """Back-compat: a legacy bare-PID lockfile (no create_time) with a live
    holder still blocks (PID-only liveness, the prior behaviour)."""
    lock = tmp_path / "_x.pid"
    lock.write_text("424242")  # legacy format, no create_time
    monkeypatch.setattr(singleton_lock, "pid_alive", lambda pid: pid == 424242)
    ok, holder = singleton_lock.acquire(lock)
    assert not ok and holder == 424242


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
