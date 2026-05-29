"""Atomic single-instance lock (audit-53).

Why this exists: on Windows a venv ``python.exe`` is a STUB that launches
the base interpreter, so every logical process shows up as a stub+base
PID pair. Combined with the old supervisor lock — a non-atomic
check-then-write (TOCTOU) — two near-simultaneous launches (e.g. an
autostart + a manual ``pmq start``) could BOTH win the race and run two
supervisors → two runners → double orders on the same live Kalshi
account. And because ``pmq stop`` killed PIDs individually (no tree kill),
a supervisor's restart-on-failure could orphan a stale runner that kept
trading OLD code across a ``pmq restart`` — the "restart doesn't update"
symptom.

This module gives a CORRECT atomic lock:
  - ``os.open(O_CREAT | O_EXCL)`` is atomic at the OS level — exactly one
    racer creates the file; everyone else gets FileExistsError.
  - The PID is written immediately; a later acquirer validates the holder
    is actually alive (cross-platform) and RECLAIMS a stale lock (dead
    PID), so a hard crash never wedges the bot permanently.
  - Bias toward SAFETY: an empty/0 lockfile (the microsecond window
    between create and PID-write, or a crash mid-write) is treated as
    "held" and we REFUSE — never double-run a live trading process. The
    refusal message names the lockfile so the operator can delete it if
    genuinely stale.

The lock is process-scoped and best-effort released on clean exit; the
stale-reclaim path is the backstop for unclean exits.
"""
from __future__ import annotations

import errno
import os
import sys
from pathlib import Path
from typing import Optional, Tuple


def pid_alive(pid: int) -> bool:
    """True if ``pid`` is a live process. Cross-platform."""
    if pid <= 0:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
        except OSError as e:
            # EPERM means it exists but we can't signal it → alive.
            return e.errno == errno.EPERM
        return True


def acquire(lock_path: Path) -> Tuple[bool, Optional[int]]:
    """Atomically acquire the single-instance lock at ``lock_path``.

    Returns ``(acquired, holder_pid)``:
      - ``(True, None)``  — we now hold the lock.
      - ``(False, pid)``  — another LIVE process (``pid``) holds it.
      - ``(False, 0)``    — an empty/ambiguous lockfile is present
                            (refuse, to never double-run; operator may
                            delete the file if no process is running).

    A stale lock (holder PID dead) is reclaimed transparently.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    me = os.getpid()
    # Two passes: the second runs only after we reclaim a stale lock.
    for _ in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                holder = int((lock_path.read_text(encoding="utf-8") or "0").strip())
            except (ValueError, OSError):
                holder = 0
            if holder == me:
                return True, None
            if holder <= 0:
                # Mid-write window or crash-truncated file → refuse
                # (never double-run); operator deletes if truly stale.
                return False, 0
            if pid_alive(holder):
                return False, holder
            # Stale (dead holder) → reclaim and retry the O_EXCL create.
            try:
                lock_path.unlink()
            except OSError:
                return False, holder
            continue
        else:
            try:
                os.write(fd, str(me).encode("utf-8"))
            finally:
                os.close(fd)
            return True, None
    return False, None


def release(lock_path: Path) -> None:
    """Release the lock iff we own it (best-effort). Safe to call always."""
    try:
        if lock_path.exists():
            try:
                holder = int((lock_path.read_text(encoding="utf-8") or "0").strip())
            except (ValueError, OSError):
                holder = 0
            if holder in (os.getpid(), 0):
                lock_path.unlink()
    except OSError:
        pass


__all__ = ["acquire", "release", "pid_alive"]
