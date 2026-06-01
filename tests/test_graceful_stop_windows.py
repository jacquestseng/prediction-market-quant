"""Audit-58 A1: Windows graceful-stop signal wiring.

On Windows a backgrounded runner cannot receive SIGTERM, and
`proc.terminate()` is a HARD kill (TerminateProcess) that skips the runner's
`_shutdown()` — leaving resting Kalshi maker orders on the book. The fix:
spawn the runner in its own process group (CREATE_NEW_PROCESS_GROUP) and stop
it with CTRL_BREAK_EVENT, which the runner's SIGBREAK handler turns into a
clean request_stop().

These tests pin the SIGNAL WIRING (handler registration + signal choice).
The end-to-end "resting orders actually cancel on stop" behaviour can only be
proven by a live start/stop cycle on the operator's box.
"""
from __future__ import annotations

import os
import signal
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def test_runner_installs_sigbreak_handler_when_available(monkeypatch):
    """_install_sigint registers a handler for SIGBREAK (Windows graceful
    stop) in addition to SIGINT/SIGTERM."""
    if not hasattr(signal, "SIGBREAK"):
        pytest.skip("SIGBREAK only exists on Windows")

    from src.live import runner as runner_mod

    registered: dict = {}

    def fake_signal(sig, handler):
        registered[sig] = handler
        return None

    monkeypatch.setattr(runner_mod.os_signal, "signal", fake_signal)

    class _StubRunner:
        def __init__(self):
            self.stopped = False
        def request_stop(self):
            self.stopped = True

    r = _StubRunner()
    runner_mod._install_sigint(r)  # type: ignore[arg-type]

    assert signal.SIGINT in registered
    assert signal.SIGBREAK in registered, "SIGBREAK handler must be installed"
    # The SIGBREAK handler must drive a graceful stop.
    registered[signal.SIGBREAK](signal.SIGBREAK, None)
    assert r.stopped is True


def test_graceful_terminate_uses_ctrl_break_on_windows(monkeypatch):
    """On Windows, _terminate_runner_gracefully sends CTRL_BREAK_EVENT (not a
    hard proc.terminate()) so the runner's _shutdown runs."""
    if sys.platform != "win32":
        pytest.skip("Windows-only signal path")

    import asyncio
    from src.live import supervisor as sup

    class _FakeProc:
        def __init__(self):
            self.pid = 4242
            self.returncode = None
            self.terminated = False
        def terminate(self):
            self.terminated = True
        async def wait(self):
            self.returncode = 0
            return 0

    sent = {}

    def fake_kill(pid, sigval):
        sent["pid"] = pid
        sent["sig"] = sigval

    monkeypatch.setattr(sup.os, "kill", fake_kill)

    proc = _FakeProc()
    rc = asyncio.run(sup._terminate_runner_gracefully(proc, grace_seconds=1.0))
    assert rc == 0
    assert sent.get("sig") == signal.CTRL_BREAK_EVENT, (
        "Windows graceful stop must use CTRL_BREAK_EVENT, not a hard kill"
    )
    assert sent.get("pid") == 4242
    assert proc.terminated is False  # hard-kill fallback NOT taken
