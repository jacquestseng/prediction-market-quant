"""FLB flow-selection measurement (WS-D / PLAN_2026-06-17 P3, data-first step).

READ-ONLY. Tests whether a LEADING flow-quality signal predicts which FLB markets
pay — so FLB could quote MORE where flow is benign and withdraw where it turns
toxic, instead of relying only on the reactive series allowlist.

Two signals per Bartlett-O'Hara:
  - ADVERSE SELECTION (the one we can measure cleanly): post-fill drift of the
    FAVORITE's price. After FLB buys the favorite at t, where is the favorite's
    yes-equivalent mid at t+W? If it CHEAPENS (drift<0), informed flow is leaning
    against us = toxic. If it richens/holds (drift>=0), the maker fill was benign.
    Source: the append-only price_history path.
  - REALIZED CLV per market (the outcome): from settled fills (reuse flb_shadow).

The question: does mean post-fill drift, aggregated per series, rank series by
realized CLV — i.e. would it have flagged the known losers (KXWT20MATCH upset,
KXPERSONMENTION) BEFORE they settled? If yes -> a flow-selection layer has value.
If drift is ~0 everywhere (no discrimination), FLB's allowlist already removed the
toxic flow and there's nothing left to select on (a real, useful NULL result).

Run: python -m src.research.flb_flow_selection [--days 180] [--window 30]
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

from src.core import db
from src.research.flb_shadow import _domain, _stats


def _parse(ts: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def _fill_records(mode: str, days: int) -> list[dict]:
    """Settled FLB fills with side (needed to put drift in favorite terms)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    with db.cursor() as c:
        c.execute(
            "SELECT f.ts, f.fill_price, f.qty, f.action, f.side, f.market_ticker, "
            "       r.settlement_value_cents "
            "  FROM fills f JOIN market_resolutions r "
            "    ON r.market_ticker = f.market_ticker "
            " WHERE f.module_id='flb_residual' AND r.settlement_value_cents IS NOT NULL "
            "   AND f.mode=? AND f.ts>=? LIMIT 100000",
            (mode, cutoff),
        )
        rows = [dict(r) for r in c.fetchall()]
    out = []
    for r in rows:
        try:
            fill_px = float(r["fill_price"]); qty = int(r["qty"])
            payout = float(r["settlement_value_cents"]) / 100.0
        except (TypeError, ValueError):
            continue
        side = r["side"]; action = r["action"]
        # yes-equivalent fill price + action (mirror flb_shadow._records_from_fills
        # EXACTLY — the sell-convention sign matters; a plain favorite-buy assumption
        # is wrong for fills recorded as action=sell).
        yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
        yes_eq_action = action if side == "yes" else ("sell" if action == "buy" else "buy")
        clv = (payout - yes_eq_fill) if yes_eq_action == "buy" else (yes_eq_fill - payout)
        # drift is put in the FILLED side's yes-equivalent terms (depends on `side` only)
        out.append({"ticker": r["market_ticker"], "series": r["market_ticker"].split("-")[0],
                    "fill_ts": r["ts"], "qty": qty, "clv": clv,
                    "fav_is_yes": side == "yes"})
    return out


def _favorite_drift(ticker: str, fill_ts: str, window_min: int, fav_is_yes: bool) -> Optional[float]:
    """Favorite's yes-equivalent mid drift from fill_ts to fill_ts+window, from
    price_history. Positive = favorite richened after we bought (benign);
    negative = favorite cheapened (adverse selection)."""
    t0 = _parse(fill_ts)
    if t0 is None:
        return None
    t1 = t0 + timedelta(minutes=window_min)
    with db.cursor() as c:
        c.execute(
            "SELECT ts, mid FROM price_history WHERE market_ticker=? AND mid IS NOT NULL "
            "AND ts BETWEEN ? AND ? ORDER BY ts",
            (ticker, t0.isoformat(), (t1 + timedelta(minutes=window_min)).isoformat()),
        )
        rows = [dict(r) for r in c.fetchall()]
    if len(rows) < 2:
        return None
    # nearest row at/after fill, and nearest to t1
    def _mid_at(target: datetime) -> Optional[float]:
        best, bestd = None, 1e18
        for r in rows:
            rt = _parse(r["ts"])
            if rt is None:
                continue
            d = abs((rt - target).total_seconds())
            if d < bestd:
                best, bestd = float(r["mid"]), d
        return best
    m0, m1 = _mid_at(t0), _mid_at(t1)
    if m0 is None or m1 is None:
        return None
    yes_eq0 = m0 if fav_is_yes else (1.0 - m0)
    yes_eq1 = m1 if fav_is_yes else (1.0 - m1)
    return yes_eq1 - yes_eq0


def analyze(mode: str = "live", days: int = 180, window_min: int = 30) -> dict:
    fills = _fill_records(mode, days)
    # attach drift
    per_series_clv: dict[str, list[float]] = defaultdict(list)   # per-MARKET mean clv
    per_series_drift: dict[str, list[float]] = defaultdict(list)  # per-fill drift
    mkt_clv: dict[tuple, list[float]] = defaultdict(list)
    n_with_drift = 0
    for f in fills:
        mkt_clv[(f["series"], f["ticker"])].append(f["clv"])
        d = _favorite_drift(f["ticker"], f["fill_ts"], window_min, f["fav_is_yes"])
        if d is not None:
            per_series_drift[f["series"]].append(d)
            n_with_drift += 1
    # per-market mean clv -> per-series list (market-clustered)
    for (series, _tkr), clvs in mkt_clv.items():
        per_series_clv[series].append(sum(clvs) / len(clvs))

    series_rows = []
    for s in sorted(per_series_clv, key=lambda x: sum(per_series_clv[x]) / len(per_series_clv[x])):
        clvs = per_series_clv[s]
        drifts = per_series_drift.get(s, [])
        series_rows.append({
            "series": s, "domain": _domain(s), "n_markets": len(clvs),
            "mean_clv_per_ct": round(sum(clvs) / len(clvs), 4),
            "n_drift_obs": len(drifts),
            "mean_drift": round(sum(drifts) / len(drifts), 4) if drifts else None,
        })
    return {"mode": mode, "days": days, "window_min": window_min,
            "n_fills": len(fills), "n_fills_with_drift": n_with_drift,
            "series": series_rows}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="live")
    ap.add_argument("--days", type=int, default=180)
    ap.add_argument("--window", type=int, default=30, help="post-fill drift window (min)")
    args = ap.parse_args()
    res = analyze(mode=args.mode, days=args.days, window_min=args.window)
    print("=" * 78)
    print(f"  FLB FLOW-SELECTION | mode={res['mode']} | {res['days']}d | "
          f"post-fill drift window={res['window_min']}min")
    print(f"  fills={res['n_fills']}  with price-path drift={res['n_fills_with_drift']}")
    print("=" * 78)
    print(f"  {'series':24s} {'dom':6s} {'mkts':>4s} {'clv/ct':>8s} {'drift':>8s} {'driftN':>6s}")
    for r in res["series"]:
        dr = f"{r['mean_drift']:+.4f}" if r["mean_drift"] is not None else "    n/a"
        print(f"  {r['series']:24s} {r['domain']:6s} {r['n_markets']:4d} "
              f"{r['mean_clv_per_ct']:+8.4f} {dr:>8s} {r['n_drift_obs']:6d}")
    # correlation read: do series with worse drift have worse CLV?
    paired = [(r["mean_drift"], r["mean_clv_per_ct"]) for r in res["series"]
              if r["mean_drift"] is not None and r["n_markets"] >= 2]
    print("-" * 78)
    if len(paired) >= 4:
        import statistics
        xs = [p[0] for p in paired]; ys = [p[1] for p in paired]
        try:
            corr = statistics.correlation(xs, ys)
            print(f"  corr(post-fill drift, realized CLV) over {len(paired)} series = {corr:+.2f}")
            print("  >0.4 => drift is a usable LEADING flow-selection signal (build a layer);"
                  "\n  ~0   => no discrimination (allowlist already removed toxic flow = NULL result).")
        except statistics.StatisticsError:
            print("  insufficient variance to correlate.")
    else:
        print(f"  only {len(paired)} series with >=2 markets + drift — need more settled data.")


if __name__ == "__main__":
    main()
