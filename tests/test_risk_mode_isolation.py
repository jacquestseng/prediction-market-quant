"""Regression tests for paper/live risk-book isolation.

2026-05-30 incident: weather_ensemble runs as a paper-override module
(``logs/module_modes.json``) under ``KALSHI_MODE=live``. Its SIMULATED
fills were fed into ``RiskManager.record_fill`` which updated the LIVE
in-memory risk books (``_open_position`` → MTM daily-loss kill switch +
per-position stop-loss; the daily realised-PnL accumulator; the
cross-venue notional tracker). 20 phantom weather shorts drove
unrealised P&L to -$30.65 and tripped the LIVE daily-loss kill switch
(realised was +$2.66), halted the runner's heartbeat loop, and fired 17
false CRITICAL reconciliation/stop-loss alerts.

The fix (``RiskManager._is_off_mode_fill`` + the guard in
``record_fill``) keeps a paper-override module's fills out of the live
risk books. 2026-06-08 extends this with a TWO-BOOK split: a
paper-override module's net_yes() self-awareness lives in a separate
``_positions_offmode`` book so it never pollutes (and is never polluted
by) the operating book a live module reads — the active bug being that
flb_residual (live) and flb_underconfident (paper) share the KXTRUMP*
universe. These tests pin both sides of that contract.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.config import load_settings, reset_settings_cache
from src.core.domain import Fill, Market
from src.core.risk_manager import RiskManager

_WX_TICKER = "KXHIGHTMIN-26MAY30-B84.5"


def _mk_market(ticker: str = _WX_TICKER) -> Market:
    return Market(
        ticker=ticker,
        event_ticker="KXHIGHTMIN-26MAY30",
        series_ticker="KXHIGHTMIN",
        status="active",
        yes_bid=Decimal("0.10"),
        yes_ask=Decimal("0.12"),
        no_bid=Decimal("0.88"),
        no_ask=Decimal("0.90"),
        last_price=Decimal("0.11"),
        volume=1000,
        open_interest=500,
        fee_type="standard",
    )


def _mk_fill(*, side, action, price, qty, ticker=_WX_TICKER, simulated) -> Fill:
    return Fill(
        market_ticker=ticker, side=side, action=action,
        quantity=qty, fill_price=Decimal(price), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc), simulated=simulated,
    )


def _live_rm() -> RiskManager:
    reset_settings_cache()
    rm = RiskManager(settings=load_settings(override_mode="live"))
    # weather is paper-overridden; flb runs at the live venue default.
    rm._module_mode_overrides = {"weather_ensemble": "paper"}
    return rm


def test_per_venue_kill_switch_independence():
    """Audit-56c: a Kalshi kill-switch trip must NOT trip Polymarket's
    (and vice versa) — P6 per-venue independence. The any-venue aggregate
    is still True so the runner's global cancel/alert handler fires."""
    rm = _live_rm()
    today = rm._local_today_iso()
    cap = rm.daily_loss_cap()
    rm._daily_pnl_usd[("kalshi", today)] = -(cap + Decimal("1"))
    assert rm.kill_switch_active(venue="kalshi") is True
    assert rm.kill_switch_active(venue="polymarket") is False
    assert rm.kill_switch_active() is True  # any-venue aggregate
    assert rm._kill_switch_tripped_date.get("kalshi") == today
    assert "polymarket" not in rm._kill_switch_tripped_date


def test_per_venue_daily_pnl_does_not_blend():
    """Audit-56c: each venue's daily realised-PnL accumulator is separate;
    the no-venue aggregate sums them (back-compat)."""
    rm = _live_rm()
    today = rm._local_today_iso()
    rm._daily_pnl_usd[("kalshi", today)] = Decimal("-10")
    rm._daily_pnl_usd[("polymarket", today)] = Decimal("-7")
    assert rm.daily_pnl_today(venue="kalshi") == Decimal("-10")
    assert rm.daily_pnl_today(venue="polymarket") == Decimal("-7")
    assert rm.daily_pnl_today() == Decimal("-17")


def test_paper_override_fill_skips_live_open_position():
    """A simulated weather (paper-override) fill under a LIVE runner must
    not enter the _open_position MTM book — the structure the kill switch
    and stop-loss read."""
    rm = _live_rm()
    f = _mk_fill(side="no", action="buy", price="0.35", qty=30, simulated=True)
    rm.record_fill(
        fill=f, market=_mk_market(), module_id="weather_ensemble",
        mid_at_fill=Decimal("0.30"),
    )
    assert ("kalshi", _WX_TICKER) not in rm._open_position


def test_paper_override_fill_does_not_trip_live_kill_switch():
    """The exact incident shape: a big paper-weather short marked deep
    against its entry must NOT move live unrealised P&L or the kill
    switch."""
    rm = _live_rm()
    f = _mk_fill(side="no", action="buy", price="0.35", qty=30, simulated=True)
    rm.record_fill(
        fill=f, market=_mk_market(), module_id="weather_ensemble",
        mid_at_fill=Decimal("0.30"),
    )
    # Mark the weather ticker hard against the (skipped) position.
    rm.update_mid(ticker=_WX_TICKER, ts=datetime.now(timezone.utc),
                  mid=Decimal("0.95"))
    assert rm.unrealised_pnl() == Decimal("0")
    assert rm.kill_switch_active() is False


def test_paper_override_fill_tracked_in_offmode_book_not_operating():
    """Two-book split (2026-06-08): a paper-override module keeps its
    net_yes() self-awareness in the OFF-MODE book, and is kept OUT of the
    operating book a live module reads. This supersedes the old
    "shared PositionBook / FLB never shares a ticker" assumption — which
    is now false (flb_residual live + flb_underconfident paper share the
    KXTRUMP* universe), the bug this split fixes."""
    rm = _live_rm()
    f = _mk_fill(side="no", action="buy", price="0.35", qty=30, simulated=True)
    rm.record_fill(
        fill=f, market=_mk_market(), module_id="weather_ensemble",
        mid_at_fill=Decimal("0.30"),
    )
    # Self-awareness preserved in the off-mode book the paper module reads.
    assert rm._positions_offmode.net_yes(_WX_TICKER) == -30
    # And ISOLATED from the operating book a live module (flb_residual) reads.
    assert rm.positions.net_yes(_WX_TICKER) == 0
    # The wiring helper routes the paper-override module to the off-mode book
    # and the live module to the operating book.
    assert rm.net_yes_book_for_module("weather_ensemble") is rm._positions_offmode
    assert rm.net_yes_book_for_module("flb_residual") is rm.positions


def test_live_and_paper_modules_on_same_ticker_do_not_mix_net_yes():
    """The ACTIVE bug the two-book split fixes: flb_residual (live) and
    flb_underconfident (paper) both trade the KXTRUMP* universe. A live
    fill and a paper fill on the SAME ticker must NOT sum into one
    net_yes() — the live module's concentration / direction guards must
    see only the live position."""
    reset_settings_cache()
    rm = RiskManager(settings=load_settings(override_mode="live"))
    rm._module_mode_overrides = {"flb_underconfident": "paper"}
    ticker = "KXTRUMPMENTION-26JUN07-FOO"
    mkt = _mk_market(ticker)
    # Live FLB: BUY NO 20 → net_yes -20 (operating book).
    rm.record_fill(
        fill=_mk_fill(side="no", action="buy", price="0.90", qty=20,
                      ticker=ticker, simulated=False),
        market=mkt, module_id="flb_residual", mid_at_fill=Decimal("0.90"),
    )
    # Paper flb_underconfident: BUY NO 15 on the SAME ticker (off-mode book).
    rm.record_fill(
        fill=_mk_fill(side="no", action="buy", price="0.60", qty=15,
                      ticker=ticker, simulated=True),
        market=mkt, module_id="flb_underconfident", mid_at_fill=Decimal("0.60"),
    )
    # Operating book = ONLY the live -20 (not the mixed -35).
    assert rm.positions.net_yes(ticker) == -20
    # Off-mode book = ONLY the paper -15.
    assert rm._positions_offmode.net_yes(ticker) == -15
    # The live MTM book reflects only the live fill.
    assert rm._open_position[("kalshi", ticker)][0] == -20


def test_live_module_fill_updates_live_books_under_live_runner():
    """A real live FLB fill (no override) MUST still populate the live
    risk books under a live runner."""
    rm = _live_rm()
    f = _mk_fill(side="yes", action="buy", price="0.85", qty=10,
                 ticker="KXATPMATCH-26MAY31-FOO", simulated=False)
    rm.record_fill(
        fill=f, market=_mk_market("KXATPMATCH-26MAY31-FOO"),
        module_id="flb_residual", mid_at_fill=Decimal("0.85"),
    )
    qty, cost = rm._open_position[("kalshi", "KXATPMATCH-26MAY31-FOO")]
    assert qty == 10
    assert cost == Decimal("0.8500")


def test_paper_runner_tracks_simulated_fills():
    """In a fully-paper runner every fill is simulated and SHOULD populate
    the (paper) risk books — the guard must NOT strip them."""
    reset_settings_cache()
    rm = RiskManager(settings=load_settings(override_mode="paper"))
    rm._module_mode_overrides = {}  # no overrides → all fills at venue default
    f = _mk_fill(side="no", action="buy", price="0.35", qty=30, simulated=True)
    rm.record_fill(
        fill=f, market=_mk_market(), module_id="weather_ensemble",
        mid_at_fill=Decimal("0.30"),
    )
    qty, _ = rm._open_position[("kalshi", _WX_TICKER)]
    assert qty == -30
