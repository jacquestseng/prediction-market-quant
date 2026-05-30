"""Weather emission economics (2026-05-30 operator request).

Pins the trade-economics enrichment in ``weather_recent_emissions``:
expected EV ($), annualized EV (%), live mid, and MTM ($) — the stats
the operator wanted visible per weather trade.
"""
from __future__ import annotations

import os
import sys
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import analytics as A
from src.core import db


_T = "KXHIGHTTEST-26MAY30-B70.5"


def _seed():
    db.insert_weather_forecast(
        mode="paper", market_ticker=_T, station="KTST", variable="high_f",
        valid_date="2026-05-30", strike_kind="band", strike_low=70.0,
        strike_high=71.0, posterior=0.20, market_mid=0.70, edge=-0.50,
        edge_floor=0.05, ensemble_mean=68.0, ensemble_stdev=1.5,
        ensemble_n_members=143, bias_correction=0.0, providers="open-meteo",
        ttr_days=2.0, side="no", quote_price=0.32, desired_size=10,
        confidence=0.9, le_adjustment=0.0, forecast_age_hours=1.0,
    )
    db.upsert_market_mid(market_ticker=_T, mid=Decimal("0.50"))


def _row():
    _seed()
    rows = [r for r in A.weather_recent_emissions(mode="paper", limit=50)
            if r["market_ticker"] == _T]
    assert rows, "seeded emission not returned"
    return rows[0]


def test_expected_ev_per_contract_and_usd():
    r = _row()
    # NO side: win_prob = 1 - posterior = 0.80; cost = quote_price = 0.32.
    assert r["ev_per_contract"] == 0.48
    assert r["expected_ev_usd"] == 4.8  # 0.48 * 10


def test_annualized_ev_pct():
    r = _row()
    # (ev_pc / cost) * (365 / ttr) * 100 = (0.48/0.32) * (365/2) * 100
    assert r["annualized_ev_pct"] == 27375.0


def test_live_mid_and_mtm():
    r = _row()
    assert r["live_mid"] == 0.50
    # NO marked at live mid: cur_val = 1 - 0.50 = 0.50; mtm/contract = 0.50 - 0.32 = 0.18
    assert r["mtm_per_contract"] == 0.18
    assert r["mtm_usd"] == 1.8  # 0.18 * 10


def test_ttr_surfaced():
    r = _row()
    assert r["ttr_days"] == 2.0
