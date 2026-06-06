"""Audit-66j: FLB shadow / segmentation analysis (src/research/flb_shadow.py).

Guards: segmentation buckets fills correctly; significance is market-clustered;
the promotion screen FIRES for a clearly-significant non-allowlisted series and
STAYS QUIET for thin-n or losing ones.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db
from src.research.flb_shadow import segment_analysis, MIN_MARKETS_FOR_SIGNIF
from src.strategies.flb_config import is_allowed_series


def _seed(ticker, price, settled_yes, *, ttr_hours=48):
    fill_ts = (datetime.now(timezone.utc) - timedelta(hours=ttr_hours)).isoformat()
    settle_ts = datetime.now(timezone.utc).isoformat()
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts, mode, module_id, market_ticker, side, action, "
            " qty, fill_price, fee, simulated, client_order_id, venue) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (fill_ts, "live", "flb_residual", ticker, "yes", "buy", 10,
             str(price), "0", 0, f"co-{ticker}", "kalshi"),
        )
        c.execute(
            "INSERT OR REPLACE INTO market_resolutions "
            "(market_ticker, settlement_value_cents, settled_ts, source, "
            " market_result, ingested_ts) VALUES (?,?,?,?,?,?)",
            (ticker, 100 if settled_yes else 0, settle_ts, "test",
             "yes" if settled_yes else "no", settle_ts),
        )


def test_segmentation_and_significant_promotion():
    # A non-allowlisted series, 10 distinct markets, all winning favorites at
    # slightly varied prices (so sd>0) → strong positive, market-clustered.
    assert not is_allowed_series("KXFAKEWIN-26X-A")
    for i in range(10):
        price = 0.78 + (i % 3) * 0.02   # 0.78/0.80/0.82 → varied edge
        _seed(f"KXFAKEWIN-evt{i}-A", price, settled_yes=True)
    # A non-allowlisted LOSING series (should NOT be promoted).
    for i in range(10):
        _seed(f"KXFAKELOSE-evt{i}-A", 0.80, settled_yes=False)
    # An allowlisted series (never a promotion candidate by definition).
    for i in range(3):
        _seed(f"KXATPMATCH-evt{i}-A", 0.80, settled_yes=True)

    r = segment_analysis(mode="live", days=30)
    assert r["n_fills"] == 23

    # Universe split present.
    univ = {s["segment"]: s for s in r["by_universe"]}
    assert "allowlisted" in univ and "excluded/other" in univ

    promo = {s["segment"] for s in r["promotion_candidates"]}
    assert "KXFAKEWIN" in promo, "a clearly-significant non-allowlisted winner must surface"
    assert "KXFAKELOSE" not in promo, "a losing series must NOT be promoted"
    assert "KXATPMATCH" not in promo, "allowlisted series are never promotion candidates"


def test_thin_n_not_promoted():
    # Only a few markets → below MIN_MARKETS_FOR_SIGNIF → never promoted even if
    # every one wins (guards against multiple-comparison false positives).
    assert MIN_MARKETS_FOR_SIGNIF >= 5
    for i in range(MIN_MARKETS_FOR_SIGNIF - 1):
        _seed(f"KXTHIN-evt{i}-A", 0.78 + (i % 2) * 0.03, settled_yes=True)
    r = segment_analysis(mode="live", days=30)
    assert "KXTHIN" not in {s["segment"] for s in r["promotion_candidates"]}


def test_empty_returns_zero():
    r = segment_analysis(mode="live", days=30)
    assert r.get("n_fills", 0) == 0
