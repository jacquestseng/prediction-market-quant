"""audit-66: FLB-on-Polymarket forward-test ISOLATION pins.

The operator's concern: when FLB (a live Kalshi module) also trades
Polymarket.US in PAPER, the PM-paper fills must NOT contaminate the Kalshi
LIVE risk envelope (the MTM kill switch / daily-loss / per-event caps). The
audit-56c per-venue risk envelope keys every live risk book by (venue,
ticker) and the kill switch per-venue, so a PM-paper fill lands in the PM
(paper) books only. These tests pin that separation so a future change can't
silently re-merge the two venues' money state.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import load_settings, reset_settings_cache
from src.core.domain import Fill, Market
from src.core.risk_manager import RiskManager


def _pm_market(ticker: str) -> Market:
    return Market(
        ticker=ticker, event_ticker=ticker, series_ticker=ticker, status="active",
        yes_bid=Decimal("0.34"), yes_ask=Decimal("0.36"),
        no_bid=Decimal("0.64"), no_ask=Decimal("0.66"),
        last_price=Decimal("0.35"), volume=10_000, open_interest=100,
        fee_type="quadratic", lip_eligible=False, category="politics",
        expiration_time=datetime.now(timezone.utc) + timedelta(days=10),
        venue="polymarket", raw={},
    )


def test_flb_pm_paper_fill_does_not_touch_kalshi_live_book():
    """Under KALSHI_MODE=live + POLYMARKET_MODE=paper, an FLB fill on a PM
    market is simulated/paper and must NOT enter the Kalshi live MTM book
    or move the Kalshi kill switch."""
    reset_settings_cache()
    rm = RiskManager(settings=load_settings(override_mode="live"))
    tk = "paccc-usho-midterms-2026-11-03-rep"
    m = _pm_market(tk)
    rm.record_fill(
        fill=Fill(
            market_ticker=tk, side="no", action="buy", quantity=20,
            fill_price=Decimal("0.78"), fee=Decimal("0"),
            fill_time=datetime.now(timezone.utc), simulated=True, venue="polymarket",
        ),
        market=m, module_id="flb_residual", mid_at_fill=Decimal("0.78"),
    )
    # The Kalshi live envelope is untouched: no Kalshi-keyed position, and
    # the Kalshi-venue kill switch / unrealised P&L did not move.
    assert ("kalshi", tk) not in rm._open_position
    assert rm.unrealised_pnl(venue="kalshi") == Decimal("0")
    assert rm.kill_switch_active(venue="kalshi") is False
    reset_settings_cache()


def test_flb_kalshi_and_pm_modes_are_independent():
    """The two venues resolve modes independently (P6): a Kalshi-live runner
    still treats PM via polymarket_mode."""
    reset_settings_cache()
    s = load_settings(override_mode="live")
    assert s.mode == "live"
    # POLYMARKET_MODE defaults to paper and is a separate field.
    assert s.polymarket_mode in ("paper", "backtest", "demo", "live")
    assert s.polymarket_mode != "live" or os.environ.get("POLYMARKET_MODE") == "live"
    reset_settings_cache()
