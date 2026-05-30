"""Regression tests for the audit-56 fix wave.

Covers the verified findings that are unit-testable:
  - HIGH: RiskManager.rehydrate_from_db rebuilds the MTM book from the DB
    (closes the REST-backfill blind spot for the kill switch / stop-loss).
  - weather_calibration_summary counts one posterior per settled ticker
    (no fills-cartesian inflation).
  - weather_per_station_breakdown realised PnL is correct for NO-side fills.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import analytics as A
from src.core import db
from src.core.config import load_settings, reset_settings_cache
from src.core.domain import Fill
from src.core.risk_manager import RiskManager


def _live_fill(ticker, side, action, price, qty):
    return Fill(
        market_ticker=ticker, side=side, action=action, quantity=qty,
        fill_price=Decimal(price), fee=Decimal("0"),
        fill_time=datetime.now(timezone.utc), simulated=False,
    )


def test_rehydrate_from_db_rebuilds_mtm_book():
    """A fill inserted directly into the DB (as the reconcile REST
    backfill does — bypassing record_fill) must become visible to the
    MTM book after rehydrate_from_db, so the kill switch / stop-loss
    can see a WS-missed position without a process restart."""
    reset_settings_cache()
    rm = RiskManager(settings=load_settings(override_mode="live"))
    ticker = "KXAUDIT56-26MAY31-T1"
    # Direct insert — NOT through record_fill (mimics _backfill_missing_fills).
    db.insert_fill(
        fill=_live_fill(ticker, "yes", "buy", "0.80", 10),
        mode="live", module_id="flb_residual", trade_id="audit56-tid-1",
    )
    # Book is blind until rehydrate.
    assert ("kalshi", ticker) not in rm._open_position
    rm.rehydrate_from_db()
    qty, cost = rm._open_position[("kalshi", ticker)]
    assert qty == 10
    assert cost == Decimal("0.80")


def test_rehydrate_is_idempotent_no_double_count():
    """Rehydrate clears before rebuilding, so calling it twice must not
    double the position (the underlying _hydrate uses +=)."""
    reset_settings_cache()
    rm = RiskManager(settings=load_settings(override_mode="live"))
    ticker = "KXAUDIT56-26MAY31-T2"
    db.insert_fill(
        fill=_live_fill(ticker, "yes", "buy", "0.50", 8),
        mode="live", module_id="flb_residual", trade_id="audit56-tid-2",
    )
    rm.rehydrate_from_db()
    rm.rehydrate_from_db()
    qty, _ = rm._open_position[("kalshi", ticker)]
    assert qty == 8


def _seed_weather_emissions(ticker, station, posteriors, mode="paper"):
    for i, p in enumerate(posteriors):
        db.insert_weather_forecast(
            mode=mode, market_ticker=ticker, station=station, variable="high_f",
            valid_date="2026-05-31", strike_kind="threshold", strike_low=70.0,
            strike_high=None, posterior=p, market_mid=0.5, edge=p - 0.5,
            edge_floor=0.05, ensemble_mean=70.0, ensemble_stdev=1.5,
            ensemble_n_members=143, bias_correction=0.0, providers="open-meteo",
            ttr_days=1.0 + i * 0.01, side="yes", quote_price=0.5, desired_size=1,
            confidence=0.9, le_adjustment=0.0, forecast_age_hours=1.0,
        )


def test_weather_calibration_counts_one_per_settled_ticker():
    """3 emissions on one settled ticker must contribute ONE calibration
    sample, not 3 (no fills-cartesian inflation)."""
    ticker = "KXCALIB56-26MAY31-T70"
    _seed_weather_emissions(ticker, "KCAL", [0.61, 0.62, 0.63])
    # A couple of fills on the ticker — must NOT multiply the count.
    for j in range(2):
        db.insert_fill(
            fill=_live_fill(ticker, "yes", "buy", "0.40", 1),
            mode="paper", module_id="weather_ensemble",
            trade_id=f"calib56-{j}",
        )
    db.upsert_market_resolution(
        market_ticker=ticker, market_result="yes",
        settled_ts="2026-05-31T23:00:00+00:00", source="rest_settlements",
        settlement_value_cents=100,
    )
    summ = A.weather_calibration_summary(mode="paper")
    # Only our settled ticker should appear (1 sample), not 3 emissions × 2 fills.
    assert summ["n_total"] == 1, f"expected 1 calibration sample, got {summ['n_total']}"


def test_weather_per_station_pnl_correct_for_no_side():
    """BUY NO @ 0.30 that settles NO must show +$7.00 realised on 10
    contracts (YES-equivalent), not the pre-fix mis-stated value."""
    ticker = "KXWXNO56-26MAY31-T70"
    _seed_weather_emissions(ticker, "KWXN", [0.20])
    db.insert_fill(
        fill=_live_fill(ticker, "no", "buy", "0.30", 10),
        mode="paper", module_id="weather_ensemble", trade_id="wxno56-1",
    )
    # Settles NO → YES payout = 0 cents.
    db.upsert_market_resolution(
        market_ticker=ticker, market_result="no",
        settled_ts="2026-05-31T23:00:00+00:00", source="rest_settlements",
        settlement_value_cents=0,
    )
    rows = A.weather_per_station_breakdown(mode="paper")
    row = next((r for r in rows if r["station"] == "KWXN"), None)
    assert row is not None, "KWXN station row missing"
    # BUY NO @ 0.30, settles NO: ((1-0.30) - 0) * 10 = +7.00
    assert row["pnl_usd"] == 7.0, f"expected +7.00, got {row['pnl_usd']}"
