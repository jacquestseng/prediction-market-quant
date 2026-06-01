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


def _proc_create_time(pid: int) -> Optional[float]:
    """Process creation time (epoch seconds) for ``pid``, or None if it can't
    be determined. Audit-58 A2: combined with the PID, this uniquely
    identifies a process so a REUSED OS PID isn't mistaken for the original
    lock holder (a long-running box can recycle PIDs).

    Best-effort: returns None when the platform call is unavailable, in which
    case callers fall back to PID-only liveness (the prior behaviour)."""
    if pid <= 0:
        return None
    if sys.platform == "win32":
        try:
            import ctypes
            from ctypes import wintypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )
            if not handle:
                return None
            try:
                creation = wintypes.FILETIME()
                exit_ = wintypes.FILETIME()
                kern = wintypes.FILETIME()
                user = wintypes.FILETIME()
                ok = kernel32.GetProcessTimes(
                    handle, ctypes.byref(creation), ctypes.byref(exit_),
                    ctypes.byref(kern), ctypes.byref(user),
                )
                if not ok:
                    return None
                # FILETIME is 100ns ticks since 1601-01-01.
                ticks = (creation.dwHighDateTime << 32) | creation.dwLowDateTime
                return ticks / 1e7  # not epoch, but stable per-process → fine for equality
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return None
    else:
        try:
            # Linux: /proc/<pid>/stat field 22 = starttime in clock ticks.
            with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
                fields = fh.read().rsplit(")", 1)[-1].split()
            return float(fields[19])  # starttime (relative; stable per-process)
        except Exception:
            return None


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
    my_ct = _proc_create_time(me)
    # Lockfile payload: "pid" (legacy) or "pid:create_time" (audit-58 A2).
    payload = f"{me}:{my_ct}" if my_ct is not None else str(me)
    # Two passes: the second runs only after we reclaim a stale lock.
    for _ in range(2):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            holder, holder_ct = _read_holder(lock_path)
            if holder == me and (holder_ct is None or holder_ct == my_ct):
                return True, None
            if holder <= 0:
                # Mid-write window or crash-truncated file → refuse
                # (never double-run); operator deletes if truly stale.
                return False, 0
            # Audit-58 A2: a holder is "live" only if the PID is alive AND
            # (when the lockfile recorded a create_time) the running
            # process's create_time matches. A reused OS PID belonging to a
            # DIFFERENT process has a different create_time → treated as
            # stale and reclaimed, so an orphaned lockfile after a crash/
            # stop can never wedge startup via PID reuse.
            ct_match = (
                holder_ct is None  # legacy lockfile, no create_time → PID-only
                or _proc_create_time(holder) == holder_ct
            )
            if pid_alive(holder) and ct_match:
                return False, holder
            # Stale (dead holder or reused PID) → reclaim and retry.
            try:
                lock_path.unlink()
            except OSError:
                return False, holder
            continue
        else:
            try:
                os.write(fd, payload.encode("utf-8"))
            finally:
                os.close(fd)
            return True, None
    return False, None


def _read_holder(lock_path: Path) -> Tuple[int, Optional[float]]:
    """Parse the lockfile into (pid, create_time|None). Tolerates the legacy
    bare-PID format and the new "pid:create_time" format."""
    try:
        text = (lock_path.read_text(encoding="utf-8") or "0").strip()
    except OSError:
        return 0, None
    if ":" in text:
        a, _, b = text.partition(":")
        try:
            pid = int(a)
        except ValueError:
            return 0, None
        try:
            ct: Optional[float] = float(b)
        except ValueError:
            ct = None
        return pid, ct
    try:
        return int(text), None
    except ValueError:
        return 0, None


def release(lock_path: Path) -> None:
    """Release the lock iff we own it (best-effort). Safe to call always."""
    try:
        if lock_path.exists():
            holder, _ct = _read_holder(lock_path)
            if holder in (os.getpid(), 0):
                lock_path.unlink()
    except OSError:
        pass


__all__ = ["acquire", "release", "pid_alive"]
