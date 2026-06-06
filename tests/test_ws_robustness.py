"""WebSocket robustness tests.

Covers CLAUDE.md A4:
- Sequence-number gap detection (per
  research/kalshi_docs/websockets/orderbook_updates.md).
- Mirror reset on reconnect.
- Heartbeat watchdog.
- Subscription replay metadata is preserved across reconnect.

We don't test against the real Kalshi WS server here — the unit tests
exercise the consumer's behaviour against synthetic messages.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.config import reset_settings_cache
from src.data.kalshi_ws import OrderbookMirror


# ---- Sequence gap detection -----------------------------------------------


def test_seq_check_in_order_advances():
    m = OrderbookMirror()
    assert m.check_seq(sid=1, seq=10) is True
    assert m.check_seq(sid=1, seq=11) is True
    assert m.check_seq(sid=1, seq=12) is True
    assert m._last_seq[1] == 12
    assert 1 not in m._gap_detected


def test_seq_check_gap_marks_resync_needed():
    m = OrderbookMirror()
    m.check_seq(sid=1, seq=5)
    # Gap: 6 missing, jumps to 8
    assert m.check_seq(sid=1, seq=8) is False
    assert 1 in m._gap_detected
    # Subsequent in-order updates from new baseline OK
    assert m.check_seq(sid=1, seq=9) is True


def test_seq_check_duplicate_or_reorder():
    m = OrderbookMirror()
    m.check_seq(sid=2, seq=100)
    # Duplicate
    assert m.check_seq(sid=2, seq=100) is False
    # Out of order (older)
    assert m.check_seq(sid=2, seq=99) is False
    # Last seq unchanged
    assert m._last_seq[2] == 100
    # Not a "gap" in the resync sense
    assert 2 not in m._gap_detected


def test_seq_check_independent_sids():
    m = OrderbookMirror()
    assert m.check_seq(sid=1, seq=10) is True
    assert m.check_seq(sid=2, seq=1) is True
    assert m.check_seq(sid=1, seq=11) is True
    assert m.check_seq(sid=2, seq=2) is True


def test_notify_suppressed_during_resync():
    """Audit M5: while a sid is in `_gap_detected`, _notify must
    suppress callbacks for tickers mapped to that sid. Strategies
    must not act on a stale orderbook between gap detection and
    snapshot resync arrival."""
    m = OrderbookMirror()
    # Prime: ticker "X-1" maps to sid=7 with a clean book
    m.apply_snapshot({
        "market_ticker": "X-1",
        "yes_dollars_fp": [["0.50", "100"]],
        "no_dollars_fp": [["0.49", "50"]],
    })
    m._ticker_sid["X-1"] = 7
    m._last_seq[7] = 5

    fired: list = []

    def cb(snap):
        fired.append(snap)

    m.subscribe("X-1", cb)

    # No gap yet — callback fires.
    asyncio.run(m._notify("X-1"))
    assert len(fired) == 1

    # Inject a gap: seq jumps from 5 to 8 (missed 6 + 7).
    m.check_seq(sid=7, seq=8)
    assert 7 in m._gap_detected

    # Notify during gap — callback MUST be suppressed.
    asyncio.run(m._notify("X-1"))
    assert len(fired) == 1, "callback fired during resync window"

    # Resync: snapshot lands and clears the gap.
    m._gap_detected.discard(7)
    asyncio.run(m._notify("X-1"))
    assert len(fired) == 2, "callback should resume after resync"


def test_mirror_reset_clears_state():
    m = OrderbookMirror()
    # Apply a snapshot so there's state to clear
    m.apply_snapshot({
        "market_ticker": "X-1",
        "yes_dollars_fp": [["0.50", "100"]],
        "no_dollars_fp": [["0.49", "50"]],
    })
    m.check_seq(sid=1, seq=10)
    assert m._yes  # populated
    assert m._last_seq

    m.reset()
    assert not m._yes
    assert not m._no
    assert not m._last_seq
    assert not m._gap_detected


# ---- Reconnect bookkeeping ------------------------------------------------


def test_subscription_metadata_tracked_for_replay(monkeypatch, tmp_path):
    """KalshiWS records which channels were subscribed so a reconnect
    can replay them. We don't open a real socket here — we just check
    the bookkeeping flags after a (mocked) subscribe call."""
    # Skip if no API keys configured (CI environment without .env)
    if not os.environ.get("KALSHI_API_KEY_ID"):
        pytest.skip("KALSHI_API_KEY_ID unset")
    reset_settings_cache()
    from src.data.kalshi_ws import KalshiWS

    sent: list[dict] = []

    class _FakeWS:
        async def send(self, raw):
            sent.append(json.loads(raw))

        async def close(self):
            pass

    ws = KalshiWS(tickers=["A", "B"])
    ws._ws = _FakeWS()  # type: ignore[assignment]

    asyncio.run(ws.subscribe_orderbooks(send_initial_snapshot=True))
    asyncio.run(ws.subscribe_trades())
    asyncio.run(ws.subscribe_user())

    assert ws._subscribed_orderbook_initial_snapshot is True
    assert ws._subscribed_trades is True
    assert ws._subscribed_user is True

    # Three subscribe payloads sent
    assert len(sent) == 3
    chs = [s["params"]["channels"][0] for s in sent]
    assert "orderbook_delta" in chs
    assert "trade" in chs
    assert "fill" in chs


def test_large_ticker_set_chunked_across_subscribe_commands(monkeypatch):
    """Audit-60: a ticker set larger than MAX_TICKERS_PER_SUBSCRIBE is
    split into multiple additive subscribe commands (orderbook + trade),
    and every ticker appears exactly once across the chunks. A set at/below
    the cap still sends exactly one command (no behaviour change)."""
    if not os.environ.get("KALSHI_API_KEY_ID"):
        pytest.skip("KALSHI_API_KEY_ID unset")
    reset_settings_cache()
    from src.data.kalshi_ws import KalshiWS, MAX_TICKERS_PER_SUBSCRIBE

    sent: list[dict] = []

    class _FakeWS:
        async def send(self, raw):
            sent.append(json.loads(raw))

        async def close(self):
            pass

    n = MAX_TICKERS_PER_SUBSCRIBE * 2 + 5  # spans 3 chunks
    tickers = [f"KXT-{i}" for i in range(n)]
    ws = KalshiWS(tickers=tickers)
    ws._ws = _FakeWS()  # type: ignore[assignment]

    asyncio.run(ws.subscribe_orderbooks(send_initial_snapshot=True))
    import math
    expected_chunks = math.ceil(n / MAX_TICKERS_PER_SUBSCRIBE)
    assert len(sent) == expected_chunks == 3
    # Every command is a valid orderbook subscribe; union == all tickers, no dupes.
    seen: list[str] = []
    for s in sent:
        assert s["cmd"] == "subscribe"
        assert s["params"]["channels"] == ["orderbook_delta"]
        assert len(s["params"]["market_tickers"]) <= MAX_TICKERS_PER_SUBSCRIBE
        seen.extend(s["params"]["market_tickers"])
    assert seen == tickers  # order-preserving, complete, no duplication

    # A small set → exactly one command.
    sent.clear()
    ws2 = KalshiWS(tickers=["A", "B"])
    ws2._ws = _FakeWS()  # type: ignore[assignment]
    asyncio.run(ws2.subscribe_orderbooks())
    assert len(sent) == 1


def test_snapshot_resync_targets_per_ticker_sid_across_chunks(monkeypatch):
    """Audit-61: after chunked subscribes each chunk has its OWN sid;
    request_snapshot_resync must group tickers by the sid they actually
    arrived on (mirror._ticker_sid), not blast one stored channel sid —
    else a gap on a non-last-chunk ticker resyncs against the wrong sid."""
    if not os.environ.get("KALSHI_API_KEY_ID"):
        pytest.skip("KALSHI_API_KEY_ID unset")
    reset_settings_cache()
    from src.data.kalshi_ws import KalshiWS

    sent: list[dict] = []

    class _FakeWS:
        async def send(self, raw):
            sent.append(json.loads(raw))

        async def close(self):
            pass

    ws = KalshiWS(tickers=["A", "B", "C"])
    ws._ws = _FakeWS()  # type: ignore[assignment]
    # A arrived on sid 10 (chunk 1), B on sid 20 (chunk 2); C never seen.
    ws.mirror._ticker_sid = {"A": 10, "B": 20}
    ws._sids = {"orderbook_delta": 20}  # stored = last chunk's sid (fallback)

    asyncio.run(ws.request_snapshot_resync(["A", "B", "C"]))

    # One get_snapshot command per distinct sid, each carrying ONLY its
    # own tickers. A → sid 10; B and C (fallback) → sid 20.
    by_sid = {p["params"]["sid"]: set(p["params"]["market_tickers"]) for p in sent}
    assert all(p["params"]["action"] == "get_snapshot" for p in sent)
    assert by_sid == {10: {"A"}, 20: {"B", "C"}}


def test_gap_resyncs_all_tickers_on_sid_and_holds_suppression(monkeypatch):
    """Audit-67-followup-4: a gap is per-SID, and one sid can carry up to 500
    tickers (audit-60 chunking). On a gap the dispatch must (a) resync ALL
    tickers on the gapped sid (not just the trigger) and (b) keep the sid's
    callback suppression until EVERY one has been re-snapshotted — not clear it
    on the first ticker's snapshot (which would un-suppress still-stale siblings)."""
    if not os.environ.get("KALSHI_API_KEY_ID"):
        pytest.skip("KALSHI_API_KEY_ID unset")
    reset_settings_cache()
    from src.data.kalshi_ws import KalshiWS

    ws = KalshiWS(tickers=["A", "B"])

    resynced: list[list[str]] = []

    async def _fake_resync(tickers):
        resynced.append(list(tickers))

    monkeypatch.setattr(ws, "request_snapshot_resync", _fake_resync)
    # Isolate the dispatch bookkeeping from book-body validation.
    monkeypatch.setattr(ws.mirror, "apply_delta", lambda body, sid=None: body.get("market_ticker"))
    monkeypatch.setattr(ws.mirror, "apply_snapshot", lambda body, sid=None: body.get("market_ticker"))

    # Both A and B live on sid 1; establish the seq baseline.
    ws.mirror._ticker_sid = {"A": 1, "B": 1}
    ws.mirror._last_seq[1] = 5

    async def _go():
        # Gap on A (seq jumps 5 -> 8) — sid 1 gaps.
        await ws._dispatch({"type": "orderbook_delta", "sid": 1, "seq": 8,
                            "msg": {"market_ticker": "A"}})
        # Let the create_task(resync) run.
        await asyncio.sleep(0)
        # Both tickers on sid 1 are now suppressed + scheduled for resync.
        assert 1 in ws.mirror._gap_detected
        assert ws.mirror._pending_snapshot.get(1) == {"A", "B"}
        assert resynced and set(resynced[0]) == {"A", "B"}
        # A's snapshot arrives — sid stays suppressed (B still stale).
        await ws._dispatch({"type": "orderbook_snapshot", "sid": 1, "seq": 9,
                            "msg": {"market_ticker": "A"}})
        assert 1 in ws.mirror._gap_detected
        assert ws.mirror._pending_snapshot.get(1) == {"B"}
        # B's snapshot arrives — now fully resynced, suppression clears.
        await ws._dispatch({"type": "orderbook_snapshot", "sid": 1, "seq": 10,
                            "msg": {"market_ticker": "B"}})
        assert 1 not in ws.mirror._gap_detected
        assert 1 not in ws.mirror._pending_snapshot

    asyncio.run(_go())


# ---- Heartbeat watchdog ---------------------------------------------------


def test_connect_uses_generous_ping_timeout(monkeypatch):
    """Audit-67-followup-3: the library keepalive ping_timeout must be generous
    (60s) so a pong delayed by network jitter / a busy loop during a book-update
    burst doesn't drop a healthy connection (`1011 keepalive ping timeout`). The
    app-level _heartbeat_watchdog (30s no-message) is the real death detector."""
    if not os.environ.get("KALSHI_API_KEY_ID"):
        pytest.skip("KALSHI_API_KEY_ID unset")
    reset_settings_cache()
    from src.data import kalshi_ws as _kws

    captured = {}

    class _FakeConn:
        async def close(self):
            pass

    async def _fake_connect(url, **kwargs):
        captured.update(kwargs)
        return _FakeConn()

    monkeypatch.setattr(_kws.websockets, "connect", _fake_connect)
    ws = _kws.KalshiWS(tickers=["X"])

    asyncio.run(ws.connect())
    assert captured.get("ping_timeout") == 60
    # ping_interval stays modest so genuine half-open sockets are still pinged.
    assert captured.get("ping_interval") == 20


def test_heartbeat_watchdog_closes_idle_socket(monkeypatch):
    """If no message arrives in HEARTBEAT_TIMEOUT_SECONDS, the watchdog
    closes the WS so the run loop reconnects."""
    if not os.environ.get("KALSHI_API_KEY_ID"):
        pytest.skip("KALSHI_API_KEY_ID unset")
    reset_settings_cache()
    from src.data.kalshi_ws import KalshiWS
    import time as _time

    closed = asyncio.Event()

    class _StaleWS:
        async def close(self):
            closed.set()

    ws = KalshiWS(tickers=["X"])
    ws._ws = _StaleWS()  # type: ignore[assignment]
    # Force a stale last-message timestamp
    ws._last_msg_at = _time.monotonic() - 100
    # Use a short timeout so the test finishes fast
    monkeypatch.setattr(ws, "HEARTBEAT_TIMEOUT_SECONDS", 1)

    async def _go():
        task = asyncio.create_task(ws._heartbeat_watchdog())
        await asyncio.sleep(7)  # watchdog polls every 5s
        ws._stop_event.set()
        try:
            await asyncio.wait_for(task, timeout=2)
        except asyncio.TimeoutError:
            task.cancel()

    asyncio.run(_go())
    assert closed.is_set()
