"""WS-D — flb_flow_selection CLV-convention + drift-sign regression.

Pins the action/side-aware CLV (a favorite-buy on EITHER the yes or no side must
score identically) and the favorite post-fill drift sign.
"""
from datetime import datetime, timedelta, timezone

from src.core import db
from src.research import flb_flow_selection as ffs


def _seed_fill(ticker, side, action, price, t, settle_cents):
    with db.cursor() as c:
        c.execute(
            "INSERT INTO fills (ts, mode, module_id, market_ticker, side, action,"
            " qty, fill_price, fee, simulated, venue) VALUES (?, 'live',"
            " 'flb_residual', ?, ?, ?, 10, ?, '0', 0, 'kalshi')",
            (t.isoformat(), ticker, side, action, str(price)),
        )
        st = (t + timedelta(hours=2)).isoformat()
        c.execute(
            "INSERT INTO market_resolutions (market_ticker, market_result,"
            " settlement_value_cents, settled_ts, source, ingested_ts)"
            " VALUES (?, ?, ?, ?, 'test', ?)",
            (ticker, "yes" if settle_cents >= 50 else "no", settle_cents, st, st),
        )


def test_clv_convention_yes_and_no_favorite_score_equally():
    # both: favorite bought at 0.90, favorite WINS -> CLV = +0.10/contract
    t = datetime.now(timezone.utc) - timedelta(hours=1)
    # yes-side favorite: buy YES @0.90, settles YES(100)
    _seed_fill("KXA-YESFAV-1", "yes", "buy", 0.90, t, 100)
    # no-side favorite: buy NO @0.90 (yes-eq 0.10), settles NO (YES=0)
    _seed_fill("KXB-NOFAV-1", "no", "buy", 0.90, t, 0)

    res = ffs.analyze(mode="live", days=5, window_min=30)
    by = {r["series"]: r["mean_clv_per_ct"] for r in res["series"]}
    assert abs(by["KXA"] - 0.10) < 1e-6, by
    assert abs(by["KXB"] - 0.10) < 1e-6, by


def test_favorite_drift_sign_yes_and_no_side():
    t = datetime.now(timezone.utc) - timedelta(hours=1)
    _seed_fill("KXC-YESFAV-1", "yes", "buy", 0.90, t, 100)
    # yes-favorite richens 0.90 -> 0.94 => drift +0.04
    with db.cursor() as c:
        c.execute("INSERT INTO price_history (ts, venue, market_ticker, mid) VALUES (?, 'kalshi', 'KXC-YESFAV-1', '0.90')",
                  (t.isoformat(),))
        c.execute("INSERT INTO price_history (ts, venue, market_ticker, mid) VALUES (?, 'kalshi', 'KXC-YESFAV-1', '0.94')",
                  ((t + timedelta(minutes=30)).isoformat(),))
    res = ffs.analyze(mode="live", days=5, window_min=30)
    row = next(r for r in res["series"] if r["series"] == "KXC")
    assert row["mean_drift"] is not None and abs(row["mean_drift"] - 0.04) < 1e-6, row

    # no-side favorite richening = YES mid FALLS; drift in favorite terms still +
    _seed_fill("KXD-NOFAV-1", "no", "buy", 0.90, t, 0)
    with db.cursor() as c:
        c.execute("INSERT INTO price_history (ts, venue, market_ticker, mid) VALUES (?, 'kalshi', 'KXD-NOFAV-1', '0.10')",
                  (t.isoformat(),))
        c.execute("INSERT INTO price_history (ts, venue, market_ticker, mid) VALUES (?, 'kalshi', 'KXD-NOFAV-1', '0.06')",
                  ((t + timedelta(minutes=30)).isoformat(),))
    res = ffs.analyze(mode="live", days=5, window_min=30)
    row = next(r for r in res["series"] if r["series"] == "KXD")
    assert row["mean_drift"] is not None and abs(row["mean_drift"] - 0.04) < 1e-6, row
