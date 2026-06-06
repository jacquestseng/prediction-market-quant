"""Audit-66j: FLB edge-decay monitor (analytics.flb_decay_report).

Guards the two properties that make the monitor trustworthy:
  1. it reports ONLY the allowlisted universe (leak series excluded) —
     same scope as the kill criteria + forward-test gate, so the decay
     read can't be contaminated by now-excluded leak-market history;
  2. a series whose settlement-CLV is negative is surfaced as a
     watch/exclusion candidate (the boxing-favorite-upset class).
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.core.analytics import flb_decay_report
from src.strategies.flb_config import is_allowed_series


def _seed(*, ticker: str, action: str, side: str, price: str, settled_yes: bool):
    ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            """INSERT INTO fills (ts, market_ticker, side, action, qty,
                                  fill_price, fee, mode, simulated, venue,
                                  module_id, client_order_id)
               VALUES (?, ?, ?, ?, 10, ?, '0', 'live', 0, 'kalshi',
                       'flb_residual', ?)""",
            (ts, ticker, side, action, price, f"co-{ticker}"),
        )
        c.execute(
            """INSERT OR REPLACE INTO market_resolutions
               (market_ticker, settlement_value_cents, settled_ts, source,
                market_result, ingested_ts, raw_json)
               VALUES (?, ?, ?, 'test', ?, ?, '{}')""",
            (ticker, 100 if settled_yes else 0, ts,
             "yes" if settled_yes else "no", ts),
        )


def test_flb_decay_report_excludes_leak_and_flags_negative():
    # Allowed winner: buy YES @0.80 settles YES → +0.20/ct.
    _seed(ticker="KXNCAABBGAME-26X-W", action="buy", side="yes",
          price="0.80", settled_yes=True)
    # Allowed loser series: buy YES @0.80 settles NO → -0.80/ct (negative).
    _seed(ticker="KXATPMATCH-26X-L", action="buy", side="yes",
          price="0.80", settled_yes=False)
    # Leak series (NOT allowlisted): a fat winner that MUST be excluded.
    assert not is_allowed_series("KXPGATOUR-26X-W")
    _seed(ticker="KXPGATOUR-26X-W", action="buy", side="yes",
          price="0.10", settled_yes=True)

    rpt = flb_decay_report(mode="live", days=3650)
    assert rpt is not None
    series = {s["series"] for s in rpt["per_series"]}
    # Leak series is absent from the report entirely.
    assert "KXPGATOUR" not in series
    assert {"KXNCAABBGAME", "KXATPMATCH"} <= series
    # The losing allowlisted series is flagged.
    assert "KXATPMATCH" in rpt["negative_clv_series"]
    assert "KXNCAABBGAME" not in rpt["negative_clv_series"]
    # Totals reflect ONLY the two allowlisted fills (leak's +0.90 excluded):
    # +0.20*10 (win) + -0.80*10 (loss) = -6.00 over 20 ct.
    assert rpt["total_qty"] == 20
    assert abs(rpt["total_clv_dollars"] - (-6.0)) < 1e-6


def test_flb_decay_report_none_when_no_allowlisted_fills():
    # Only a leak-series fill exists → nothing allowlisted → None.
    _seed(ticker="KXPGATOUR-26Y-W", action="buy", side="yes",
          price="0.10", settled_yes=True)
    assert flb_decay_report(mode="live", days=3650) is None


def test_restrict_to_health_universe():
    """Audit-66j D2: the health-metric df filter drops non-allowlisted FLB
    fills, is a no-op for other modules, and safe on empty/None."""
    import pandas as pd
    from src.core.metrics_io import restrict_to_health_universe

    df = pd.DataFrame({
        "market_ticker": ["KXNCAABBGAME-26X-A", "KXPGATOUR-26X-A",
                          "KXATPMATCH-26X-A", "KXWTAMATCH-26X-A"],
        "qty": [1, 1, 1, 1],
    })
    # FLB: only the two allowlisted series survive.
    out = restrict_to_health_universe(df, "flb_residual")
    assert set(out["market_ticker"]) == {"KXNCAABBGAME-26X-A", "KXATPMATCH-26X-A"}
    # Other module: untouched (would otherwise wrongly filter weather etc.).
    out2 = restrict_to_health_universe(df, "weather_ensemble")
    assert len(out2) == 4
    # Empty / None safe.
    assert restrict_to_health_universe(pd.DataFrame(), "flb_residual") is not None
    assert restrict_to_health_universe(None, "flb_residual") is None
