"""Price-dynamics research (audit-66e) — testing the stock-market-style edges
the project was previously BLIND to, because `market_mids` keeps only the
latest snapshot. The new append-only `price_history` table (db.py) accumulates
the PRICE PATH per market; this module mines it for model-independent,
patient-horizon (minutes-hours-days, NOT HFT) regularities a solo maker could
exploit. READ-ONLY; never emits orders.

WHY this is the unlock: the prior edge hunts converged on "FLB + selection"
because every other lead needed price-DYNAMICS data we didn't store. These are
the genuine stock-market analogues that remain UNTESTED on our data:

  - SHORT-TERM REVERSAL (Jegadeesh 1990 / Lehmann): does a market that jumped
    revert over the next window? (fade) — but the project's generic
    overreaction-fade inverted, so test it HORIZON- and MOVE-SIZE-conditioned.
  - MOMENTUM / UNDERREACTION (Jegadeesh-Titman; PEAD analogue): does a move
    CONTINUE (slow info diffusion in thin PM markets)? PM's most-cited
    inefficiency is slow information incorporation in low-volume markets.
  - MEAN-REVERSION to a moving anchor (stat-arb): does mid revert to its
    trailing mean (Ornstein-Uhlenbeck-style)?
  - PAIRS / CORRELATION (statistical, NOT deterministic arb): do two
    historically-correlated markets' spread mean-revert when it diverges?
  - VOLATILITY: which markets/series are high-turnover (maker-spread-rich)?

All require the path. They return "insufficient data" until price_history
accrues (it starts collecting the moment this code ships — every market_mids
upsert now also appends). Re-run weekly; once a regularity is significant +
survives costs, it graduates to a paper strategy via the manifest workflow.

The KEY discipline (learned the hard way this session): a price-PATH signal
must be validated against REALIZED SETTLEMENT or a forward price, never against
a model — and reversal/momentum must be tested at the PATIENT (maker-fillable)
horizon, separated from the latency-race horizon bots own.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Optional

from src.core import db


def _parse(ts: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def coverage() -> dict:
    """How much price-path data has accumulated yet (the gating question)."""
    with db.cursor() as c:
        c.execute("SELECT COUNT(*) n, COUNT(DISTINCT market_ticker) mk, "
                  "MIN(ts) f, MAX(ts) l FROM price_history")
        r = c.fetchone()
        n, mk = (r["n"] or 0), (r["mk"] or 0)
        span = (r["f"], r["l"])
        c.execute("SELECT market_ticker, COUNT(*) c FROM price_history "
                  "GROUP BY market_ticker, venue HAVING c >= 10")
        rich = len(c.fetchall())
    return {
        "rows": n, "distinct_markets": mk, "span": span,
        "markets_with_>=10_points": rich,
        "ready_for_analysis": rich >= 30,
        "note": "append-only price path; accrues from audit-66e onward. "
                "Re-run weekly. <30 rich paths = keep waiting.",
    }


def reversal_vs_momentum(
    *, move_threshold: float = 0.05, fwd_minutes: float = 60.0,
    venue: str = "kalshi",
) -> dict:
    """For every market path, find moves of >= move_threshold over a window,
    then measure the SUBSEQUENT move over fwd_minutes. Mean subsequent move
    > 0 in the SAME direction = momentum/underreaction (a move predicts more
    move); < 0 = reversal/overreaction (fade). Conditioning on move-size +
    horizon is the discipline the generic fade lacked.

    Model-independent (it uses only realized future PRICE, not a forecast).
    Returns the per-direction mean continuation and the n; insufficient until
    paths accrue.
    """
    cont_up: list[float] = []
    cont_dn: list[float] = []
    with db.cursor() as c:
        c.execute("SELECT DISTINCT market_ticker FROM price_history "
                  "WHERE venue = ?", (venue,))
        tickers = [r["market_ticker"] for r in c.fetchall()]
    for t in tickers:
        path = db.load_price_path(market_ticker=t, venue=venue)
        pts = [(p_[0], p_[1]) for p_ in path if p_[1] is not None]
        if len(pts) < 5:
            continue
        for i in range(1, len(pts)):
            dt0 = _parse(pts[i - 1][0]); dt1 = _parse(pts[i][0])
            if not dt0 or not dt1:
                continue
            move = pts[i][1] - pts[i - 1][1]
            if abs(move) < move_threshold:
                continue
            # subsequent move over fwd_minutes from point i
            base_t = dt1; base_p = pts[i][1]
            fwd = None
            for j in range(i + 1, len(pts)):
                dtj = _parse(pts[j][0])
                if dtj and (dtj - base_t).total_seconds() / 60.0 >= fwd_minutes:
                    fwd = pts[j][1] - base_p
                    break
            if fwd is None:
                continue
            (cont_up if move > 0 else cont_dn).append(fwd if move > 0 else -fwd)
    import statistics
    def _summ(xs):
        if len(xs) < 5:
            return {"n": len(xs), "mean_continuation": None}
        return {"n": len(xs), "mean_continuation": round(statistics.mean(xs), 4),
                "stdev": round(statistics.pstdev(xs), 4)}
    return {
        "move_threshold": move_threshold, "fwd_minutes": fwd_minutes,
        "after_up_move": _summ(cont_up), "after_down_move": _summ(cont_dn),
        "interpretation": "mean_continuation > 0 => momentum/underreaction "
                          "(trade WITH the move); < 0 => reversal/overreaction "
                          "(fade). Validate the survivor vs settlement + costs.",
    }


def summarize() -> dict:
    cov = coverage()
    out = {"coverage": cov}
    if cov["ready_for_analysis"]:
        out["reversal_vs_momentum_1h"] = reversal_vs_momentum(fwd_minutes=60.0)
        out["reversal_vs_momentum_6h"] = reversal_vs_momentum(fwd_minutes=360.0)
    else:
        out["analysis"] = "deferred — insufficient price-path data yet"
    return out


if __name__ == "__main__":  # pragma: no cover
    import json
    print(json.dumps(summarize(), indent=2, default=str))
