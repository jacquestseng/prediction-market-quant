"""FLB shadow / segmentation analysis (audit-66j, operator request).

Two questions the operator raised:
  1. Which SEGMENTS of FLB's activity actually carry the edge (split by
     universe / domain / time-to-resolution / favorite band)?
  2. Are there markets NOT on the allowlist that look profitable and should
     be PROMOTED — judged with proper statistical significance?

This module answers BOTH from FLB's REAL settled fills (the allowlisted
universe AND the now-excluded "leak" universe it traded historically), so it
is grounded in realized maker fills + settlements — not an optimistic
hypothetical. Significance is computed MARKET-CLUSTERED (each settled market =
one independent observation; contracts/fills within a market are correlated),
which is the honest unit — a per-contract t-stat is inflated ~10x.

IMPORTANT LIMITS (read before promoting anything):
  - SELECTION: this only sees markets FLB actually FILLED. A series FLB never
    quoted (because the watchlist never surfaced it) can't appear here. To
    discover NEVER-traded profitable markets you must broaden OBSERVATION
    (a forward observe-only shadow over a wider universe + the price_history
    collector) — see notes/NEXT_STEPS. This tool mines what we have.
  - MULTIPLE COMPARISONS: testing many segments inflates false positives. A
    raw t>2 across ~K segments needs a Bonferroni-style t>~3 to survive. The
    report flags low-n segments and prints the corrected bar; treat any
    promotion candidate as a SCREEN to validate in real paper, not proof.
  - MAKER OPTIMISM: realized fills already embed adverse selection, so this is
    honest about that — but a thin-n segment is still noise.

READ-ONLY. No orders.
"""
from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from src.core import db
from src.strategies.flb_config import is_allowed_series, is_excluded_series

# Promotion screen thresholds (deliberately conservative).
MIN_MARKETS_FOR_SIGNIF = 8      # below this, a segment is noise
PROMOTE_T_STAT = 3.0            # ~Bonferroni-corrected bar (not raw 2.0)


def _allowed(t: str) -> bool:
    return bool(t) and is_allowed_series(t) and not is_excluded_series(t)


def _domain(series: str) -> str:
    """Coarse research domain from the series prefix (Le 2026 domains)."""
    s = series.upper()
    if any(k in s for k in ("MENTION", "APOLOGY", "ENDORSE", "DROPOUT",
                            "HOUSERACE", "VOTEHUB", "KENNEDY", "TRUMPTIME",
                            "MURKOWSKI", "PLATNER")):
        return "politics/mention"
    if any(k in s for k in ("MATCH", "GAME", "BOXING", "CHESS", "DOUBLES",
                            "IPL", "T20", "UFC", "PGA", "GOLF")):
        return "sports"
    if any(k in s for k in ("HIGH", "LOW", "RAIN", "TEMP")):
        return "weather"
    if any(k in s for k in ("SPX", "INX", "NASDAQ", "BTC", "ETH", "WTI",
                            "BRENT", "GAS", "GOLD")):
        return "financial/index"
    return "other"


def _ttr_bucket(fill_ts: str, settle_ts: str) -> str:
    try:
        f = datetime.fromisoformat(fill_ts.replace("Z", "+00:00"))
        s = datetime.fromisoformat(settle_ts.replace("Z", "+00:00"))
        hours = (s - f).total_seconds() / 3600.0
    except (TypeError, ValueError):
        return "?"
    if hours < 6:
        return "0-6h"
    if hours < 24:
        return "6-24h"
    if hours < 24 * 7:
        return "1-7d"
    return "7d+"


def _band(yes_eq_fill: float) -> str:
    p = max(yes_eq_fill, 1.0 - yes_eq_fill)  # favorite price
    if p < 0.75:
        return "<0.75"
    if p < 0.85:
        return "0.75-0.85"
    if p < 0.95:
        return "0.85-0.95"
    return "0.95-0.99"


def _stats(per_market_clv: list[float]) -> dict:
    """Market-clustered significance for a segment: each element is one
    market's mean CLV/contract."""
    n = len(per_market_clv)
    if n == 0:
        return {"n_markets": 0}
    mean = sum(per_market_clv) / n
    wins = sum(1 for x in per_market_clv if x > 0)
    if n >= 2:
        sd = (sum((x - mean) ** 2 for x in per_market_clv) / (n - 1)) ** 0.5
        t = (mean / (sd / math.sqrt(n))) if sd > 0 else 0.0
    else:
        t = 0.0
    return {
        "n_markets": n,
        "mean_clv_per_contract": round(mean, 4),
        "market_win_rate": round(wins / n, 3),
        "t_stat": round(t, 2),
        "significant": bool(n >= MIN_MARKETS_FOR_SIGNIF and abs(t) >= PROMOTE_T_STAT),
    }


def _records_from_fills(mode: str, days: int) -> list[dict]:
    """Per-FILL CLV records from FLB's real settled fills (allowed + excluded)."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where = ["f.module_id = 'flb_residual'", "r.settlement_value_cents IS NOT NULL",
             "f.ts >= ?"]
    params: list = [cutoff]
    if mode:
        where.append("f.mode = ?")
        params.append(mode)
    with db.cursor() as c:
        c.execute(
            "SELECT f.ts, f.fill_price, f.qty, f.action, f.side, f.market_ticker, "
            "       r.settlement_value_cents, COALESCE(r.settled_ts, f.ts) AS settle_ts "
            "  FROM fills f JOIN market_resolutions r "
            "    ON r.market_ticker = f.market_ticker "
            " WHERE " + " AND ".join(where) + " LIMIT 100000",
            params,
        )
        rows = [dict(r) for r in c.fetchall()]
    out = []
    for r in rows:
        try:
            fill_px = float(r["fill_price"]); qty = int(r["qty"])
            payout = float(r["settlement_value_cents"]) / 100.0
        except (TypeError, ValueError):
            continue
        side = r["side"]; action = r["action"]; t = r["market_ticker"]
        yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
        yes_eq_action = action if side == "yes" else ("sell" if action == "buy" else "buy")
        edge_per = (payout - yes_eq_fill) if yes_eq_action == "buy" else (yes_eq_fill - payout)
        out.append({"ticker": t, "clv": edge_per, "qty": qty,
                    "fill_ts": r["ts"], "settle_ts": r["settle_ts"],
                    "fav_price": yes_eq_fill})
    return out


def _records_from_shadow() -> list[dict]:
    """Per-MARKET CLV records from the materialized shadow entries (the broad
    observe-only universe). One record per market; qty=1 (a price edge)."""
    from src.research.shadow_collector import shadow_clv_rows
    out = []
    for r in shadow_clv_rows():
        out.append({"ticker": r["market_ticker"], "clv": r["clv"], "qty": 1,
                    "fill_ts": r["entry_ts"], "settle_ts": r["settle_ts"],
                    "fav_price": r["entry_price"]})
    return out


def segment_analysis(*, mode: str = "live", days: int = 180,
                     source: str = "fills") -> dict:
    """Segment FLB activity and test each segment for a significant per-contract
    CLV edge. ``source='fills'`` = FLB's REAL settled fills (what it traded);
    ``source='shadow'`` = the materialized hypothetical entries over the BROAD
    observed universe (what it WOULD have considered — the discovery screen)."""
    if source == "shadow":
        records = _records_from_shadow()
    else:
        try:
            records = _records_from_fills(mode, days)
        except Exception:
            return {"n_fills": 0}
    if not records:
        return {"n_fills": 0, "source": source}

    # Per-(dimension, segment) -> per-market CLV/contract accumulators.
    dims: dict[str, dict] = {d: defaultdict(lambda: defaultdict(lambda: [0.0, 0]))
                             for d in ("universe", "domain", "ttr", "band", "series")}
    for r in records:
        t = r["ticker"]; qty = r["qty"]; edge_per = r["clv"]
        series = t.split("-")[0]
        seg_keys = {
            "universe": "allowlisted" if _allowed(t) else "excluded/other",
            "domain": _domain(series),
            "ttr": _ttr_bucket(r["fill_ts"], r["settle_ts"]),
            "band": _band(r["fav_price"]),
            "series": series,
        }
        for dim, seg in seg_keys.items():
            acc = dims[dim][seg][t]  # [clv$, qty] for this market
            acc[0] += edge_per * qty
            acc[1] += qty
    rows = records  # for the n_fills count below

    def _finish(dim_map: dict) -> list[dict]:
        out = []
        for seg, markets in dim_map.items():
            per_market = [v[0] / v[1] for v in markets.values() if v[1] > 0]
            tot_clv = sum(v[0] for v in markets.values())
            tot_qty = sum(v[1] for v in markets.values())
            st = _stats(per_market)
            st.update({"segment": seg, "n_markets": st.get("n_markets", 0),
                       "total_clv_dollars": round(tot_clv, 2),
                       "total_contracts": tot_qty})
            out.append(st)
        return sorted(out, key=lambda d: -d.get("mean_clv_per_contract", -9))

    result = {dim: _finish(dims[dim]) for dim in dims}

    # Promotion candidates: NON-allowlisted series, significant + positive.
    promo = [
        s for s in result["series"]
        if not _allowed(s["segment"] + "-x")
        and s.get("n_markets", 0) >= MIN_MARKETS_FOR_SIGNIF
        and s.get("mean_clv_per_contract", 0) > 0
        and s.get("t_stat", 0) >= PROMOTE_T_STAT
    ]
    return {
        "mode": mode, "window_days": days, "source": source,
        "n_fills": len(rows),
        "min_markets_for_signif": MIN_MARKETS_FOR_SIGNIF,
        "promote_t_stat_bar": PROMOTE_T_STAT,
        "by_universe": result["universe"],
        "by_domain": result["domain"],
        "by_ttr": result["ttr"],
        "by_band": result["band"],
        "by_series": result["series"],
        "promotion_candidates": promo,
    }


__all__ = ["segment_analysis"]
