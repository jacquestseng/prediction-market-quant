"""Pin the two-tier heartbeat-staleness model in the dashboard.

Pre-fix: a single 180s threshold made the dashboard show
"supervisor down" in RED + zero out every counter as soon as the
runner went one cycle late. Runner restarts (which happen every
few hours and take ~3-4 min of universe hydration before the next
heartbeat) tripped this every time, making the dashboard FEEL
broken even though the bot was alive and trading via WS.

New model:
  - <180s        : fresh; normal counters.
  - 180-600s     : stale; KEEP showing the last-known counters with
                   supervisor_stale=True so the beacon goes amber
                   "refreshing" instead of red "down."
  - >600s        : dead; zero counters, supervisor_down=True, red beacon.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def _fake_hb(age_seconds: float, *, raw: dict | None = None) -> dict:
    """Build a heartbeat dict with the given age."""
    ts = (datetime.now(timezone.utc) - timedelta(seconds=age_seconds)).isoformat()
    return {
        "ts": ts,
        "raw_json": json.dumps(raw or {
            "n_book_updates_last_60s": 1234,
            "n_public_trades_last_60s": 5,
            "n_signals_last_60s": 8,
            "kalshi_ws_alive": True,
            "pm_ws_alive": True,
            "pm_enabled": True,
        }),
        "fills_last_60s": 2,
        "ws_connected": 1,
    }


def test_pipeline_counters_fresh_returns_real_values(monkeypatch):
    """30s-old heartbeat: counters reflect real values, no stale/down flags."""
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    monkeypatch.setattr(pd, "_last_heartbeat", lambda **_: _fake_hb(30))
    c = pd._pipeline_counters()
    assert c.get("supervisor_down") is False
    assert c.get("supervisor_stale") is False
    assert c["book_updates_60s"] == 1234
    assert c["public_trades_60s"] == 5
    assert c["signals_60s"] == 8
    assert c["ws_connected"] is True


def test_pipeline_counters_stale_keeps_counters_with_flag(monkeypatch):
    """300s-old heartbeat (between STALE=180 and DEAD=600):
    counters preserved, supervisor_stale=True, supervisor_down=False.
    This is the key fix — runner restart shouldn't blank the page."""
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    monkeypatch.setattr(pd, "_last_heartbeat", lambda **_: _fake_hb(300))
    c = pd._pipeline_counters()
    assert c.get("supervisor_down") is False
    assert c.get("supervisor_stale") is True
    # Counters preserved — last-known values still useful while runner
    # is mid-restart.
    assert c["book_updates_60s"] == 1234
    assert c["public_trades_60s"] == 5
    assert c["ws_connected"] is True


def test_pipeline_counters_dead_zeroes_counters(monkeypatch):
    """700s-old heartbeat (past DEAD=600): zero counters, supervisor_down=True."""
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    monkeypatch.setattr(pd, "_last_heartbeat", lambda **_: _fake_hb(700))
    c = pd._pipeline_counters()
    assert c.get("supervisor_down") is True
    assert c.get("supervisor_stale") is False
    assert c["book_updates_60s"] == 0
    assert c["public_trades_60s"] == 0
    assert c["signals_60s"] == 0
    assert c["fills_60s"] == 0
    assert c["ws_connected"] is False


def test_pipeline_counters_no_heartbeat_at_all(monkeypatch):
    """Empty DB / cold start: supervisor_down=True, no crash."""
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    monkeypatch.setattr(pd, "_last_heartbeat", lambda **_: None)
    c = pd._pipeline_counters()
    assert c.get("supervisor_down") is True


def test_health_beacon_fresh_is_green(monkeypatch):
    """Fresh heartbeat with book activity renders green 'healthy' beacon."""
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    monkeypatch.setattr(pd, "_last_heartbeat", lambda **_: _fake_hb(30))
    # avoid hitting the DB for fill counts / alerts
    monkeypatch.setattr(pd.db, "cursor", lambda: _FakeCursor(0))
    html = pd._health_beacon()
    assert "health-beacon good" in html
    assert "supervisor down" not in html
    assert "refreshing" not in html


def test_health_beacon_stale_is_yellow_refreshing(monkeypatch):
    """Stale heartbeat (180-600s) renders YELLOW 'refreshing', NOT red 'down'."""
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    monkeypatch.setattr(pd, "_last_heartbeat", lambda **_: _fake_hb(300))
    monkeypatch.setattr(pd.db, "cursor", lambda: _FakeCursor(0))
    html = pd._health_beacon()
    assert "health-beacon warn" in html
    assert "refreshing" in html
    assert "supervisor down" not in html
    # The amber state must explain WHY counters might be stale.
    assert "mid-restart" in html or "restart" in html.lower()


def test_health_beacon_dead_is_red_down(monkeypatch):
    """Dead heartbeat (>600s) renders RED 'supervisor down'."""
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    monkeypatch.setattr(pd, "_last_heartbeat", lambda **_: _fake_hb(700))
    monkeypatch.setattr(pd.db, "cursor", lambda: _FakeCursor(0))
    html = pd._health_beacon()
    assert "health-beacon bad" in html
    assert "supervisor down" in html


def test_stale_threshold_covers_observed_restart_window(monkeypatch):
    """A runner restart takes ~3-4 min of universe hydration. The DEAD
    threshold MUST be larger than that window — otherwise the beacon
    flaps to red every few hours when the runner is healthily restarting.

    Pin both thresholds explicitly so a future tightening trips this
    test and the author has to think about the restart window.
    """
    from src.live.dashboard import shared as pd  # audit-55: these helpers moved to shared
    assert pd._HEARTBEAT_STALE_AFTER_SECONDS == 180  # one missed cycle
    assert pd._HEARTBEAT_DEAD_AFTER_SECONDS >= 600   # covers restart


class _FakeCursor:
    """Stand-in for db.cursor() context manager that returns a fixed
    count. Used to isolate _health_beacon from DB state in tests."""
    def __init__(self, count: int):
        self._count = count

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *args, **kwargs):
        return self

    def fetchone(self):
        return {"n": self._count}
