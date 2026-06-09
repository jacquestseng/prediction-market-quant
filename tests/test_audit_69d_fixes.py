"""Regression pins for the audit-69d orchestrated-audit fixes (2026-06-08).

CRITICAL: a just-placed order whose kalshi_order_id write-back failed/lagged
was invisible to _outstanding_order_notional (it required kalshi_order_id IS
NOT NULL), hiding its exposure from cap checks for up to 5 min. Grace window
now counts recently-placed 'submitted' orders regardless.
Plus: sizer category-overhang, default_enabled enforcement, dashboard mode
toggle active state, PM fill dedup id.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db  # noqa: E402
from src.core.config import get_settings, reset_settings_cache  # noqa: E402
from src.core.risk_manager import RiskManager  # noqa: E402

RUNNER_SRC = Path(PROJECT_ROOT, "src", "live", "runner.py").read_text(encoding="utf-8")


def _ins_order(cid, ts, kid, *, ev="KXGRACE-26JAN01", qty=10, price="0.90"):
    with db.cursor() as c:
        c.execute(
            "INSERT INTO orders (ts,mode,module_id,market_ticker,side,action,"
            "qty,limit_price,status,kalshi_order_id,client_order_id,venue) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (ts, "live", "flb_residual", ev + "-T1", "no", "buy", qty, price,
             "submitted", kid, cid, "kalshi"),
        )


def test_outstanding_grace_window_counts_recent_unconfirmed_order():
    """CRITICAL fix: a recently-placed 'submitted' order with kalshi_order_id
    NULL (write-back failed/pending) must STILL count toward caps; an OLD
    unconfirmed one must NOT; a confirmed one counts regardless of age."""
    reset_settings_cache()
    rm = RiskManager(settings=get_settings())
    now = datetime.now(timezone.utc)
    _ins_order("c-recent", now.isoformat(), None)                       # recent, unconfirmed -> COUNT
    _ins_order("c-old", (now - timedelta(seconds=400)).isoformat(), None)   # old, unconfirmed -> SKIP
    _ins_order("c-conf", (now - timedelta(seconds=400)).isoformat(), "kal-x")  # old, confirmed -> COUNT
    notional = rm._outstanding_order_notional(event_ticker="KXGRACE-26JAN01", venue="kalshi")
    # BUY NO @ 0.90 x10 = $9.00 capital each; recent-unconfirmed + old-confirmed = $18.00.
    assert notional == Decimal("18.00"), notional


def test_outstanding_old_unconfirmed_alone_is_zero():
    reset_settings_cache()
    rm = RiskManager(settings=get_settings())
    now = datetime.now(timezone.utc)
    _ins_order("c-old1", (now - timedelta(seconds=400)).isoformat(), None)
    assert rm._outstanding_order_notional(event_ticker="KXGRACE-26JAN01", venue="kalshi") == Decimal("0")


def test_sizer_subtracts_outstanding_category():
    """HIGH: _max_contracts_under_caps must subtract outstanding_category
    from the per-category room (mirrors evaluate())."""
    assert "_outstanding_category_notional(" in RUNNER_SRC
    assert "per_category - used_category - outstanding_category" in RUNNER_SRC, (
        "sizer must include outstanding_category overhang to match evaluate()"
    )


def test_runner_honors_default_enabled_false():
    """HIGH: the runner must skip a manifest with default_enabled=False as a
    code-level cut (durable if disabled_modules.json is lost)."""
    assert 'if not getattr(_manifest, "default_enabled", True):' in RUNNER_SRC
    assert "strategy_skipped_default_disabled" in RUNNER_SRC


def test_dashboard_pages_pass_active_mode():
    """HIGH: the 4 mode-filtered pages must pass active_mode=flt_mode to
    _layout so the header toggle shows the VIEWED mode, not settings.mode."""
    for page in ["analyze", "fills", "funnel", "risk"]:
        src = Path(PROJECT_ROOT, "src", "live", "dashboard", "pages", page + ".py").read_text(encoding="utf-8")
        assert "active_mode=flt_mode" in src, f"{page}.py _layout missing active_mode=flt_mode"


def test_pm_fill_payload_has_deterministic_trade_id():
    """HIGH (latent until PM-live): the PM WS fill payload must carry a
    deterministic per-execution trade_id so uq_fills_trade_id dedups WS
    retransmissions."""
    src = Path(PROJECT_ROOT, "src", "data", "ws", "polymarket.py").read_text(encoding="utf-8")
    assert '"trade_id": f"{order_id}:{filled}"' in src


def test_update_order_status_retries_not_silent_swallow():
    """CRITICAL companion: db.update_order_status must NOT silently swallow an
    OperationalError on the kalshi_order_id write-back."""
    src = Path(PROJECT_ROOT, "src", "core", "db.py").read_text(encoding="utf-8")
    assert "update_order_status_failed" in src, (
        "a failed kalshi_order_id write-back must be logged, not silently passed"
    )
