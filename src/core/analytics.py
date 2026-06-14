"""Analytics helpers — settled-fill breakdowns for the Analyze dashboard tab.

Each function returns a dict structure intended for direct dashboard
consumption: small payload, JSON-friendly types, ready to render.

Computations operate on the live DB (`fills` JOIN `market_resolutions`).
All breakdowns honour an optional `mode` filter (paper / live / demo)
and a window (`days`) to bound query cost.

Audit-23.16: introduced as the data backbone for the new /analyze
dashboard tab. Centralises the analyses that previously lived inline
in project_dashboard.py so the same data can power the dashboard,
``pmq report``, and any future CLI tools.

References:
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf Table 4
- research/papers/le_2026_decomposing_crowd_wisdom.pdf §3
- CLAUDE.md P1 (CLV is the canonical edge metric), §I (kill criteria)
"""
from __future__ import annotations

import logging
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from typing import Optional

from src.core import db

logger = logging.getLogger(__name__)


# ---- Helpers --------------------------------------------------------------


def _as_float(val) -> Optional[float]:
    """Best-effort float for DB cells that may be None, str, or Decimal."""
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _yes_eq(fill_price: float, side: str, action: str) -> tuple[float, str]:
    """Convert a fill (side-axis price, side-axis action) into YES-equivalent.

    YES-equivalent fill_price: what the YES leg would have cost (so we
    can compare to settlement_value in cents).
    YES-equivalent action: BUY YES = long YES; BUY NO = short YES.
    """
    yes_eq_fill = fill_price if side == "yes" else (1.0 - fill_price)
    yes_eq_action = (
        action if side == "yes"
        else ("sell" if action == "buy" else "buy")
    )
    return yes_eq_fill, yes_eq_action


def _fill_won(
    *, yes_eq_action: str, settlement_value_cents: int,
) -> Optional[bool]:
    """Did this fill end up on the winning side?

    YES action wins iff settlement_value_cents == 100.
    SELL YES (short) wins iff settlement_value_cents == 0.
    Returns None on void (50¢ settlement) — those don't count.
    """
    if settlement_value_cents == 100:
        return yes_eq_action == "buy"
    if settlement_value_cents == 0:
        return yes_eq_action == "sell"
    return None  # void / midpoint


# ---- FLB per-band breakdown -----------------------------------------------


def flb_band_breakdown(
    *,
    mode: Optional[str] = None,
    days: int = 30,
) -> list[dict]:
    """Per-Bürgi-band realised win rate from settled FLB fills.

    Returns a list of dicts, one per band:
        {band_lo, band_hi, target_wr, n_fills, n_won, n_void,
         realised_wr, delta_vs_target, contracts}

    Bands per Bürgi/Deng/Whelan 2026 Table 4 col 1 (also defined as
    `BAND_TARGETS` in `src/strategies/flb_config.py`). A band where
    `realised_wr` underperforms `target_wr` is what the FLB kill
    criterion in CLAUDE.md §I watches for — but per-band granularity
    lets the operator see *which* band is dragging before the
    aggregate metric trips.

    Sample sizes will be very small (<30 per band) until the bot has
    settled ~200 trades. Below n=10 per band, the realised_wr is
    noise-dominated; surface it but caveat in the UI.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where_parts = [
        "f.module_id = 'flb_residual'",
        "r.settlement_value_cents IS NOT NULL",
        "f.ts >= ?",
    ]
    params: list = [cutoff]
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    where_sql = " AND ".join(where_parts)

    rows: list[dict] = []
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.fill_price, f.qty, f.action, f.side,
                           r.settlement_value_cents
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception:
        return []

    # Bürgi favorite-side bands. FLB always BUYS the favorite side per
    # P2 + flb_residual canonical form, so the relevant axis is the
    # FAVORITE price (not the YES-axis price). Convert each fill to its
    # favorite-side price.
    from src.strategies.flb_config import BAND_TARGETS
    bands: list[dict] = [
        {"lo": lo, "hi": hi, "target": tgt, "n": 0, "won": 0,
         "void": 0, "contracts": 0}
        for lo, hi, tgt in BAND_TARGETS
    ]

    def _band_of(fav_price: float) -> Optional[int]:
        for i, (lo, hi, _t) in enumerate(BAND_TARGETS):
            # Top band inclusive of 1.0 to capture 0.95-0.99 fills.
            if hi >= 0.99 and lo <= fav_price <= hi:
                return i
            if lo <= fav_price < hi:
                return i
        return None

    for r in rows:
        try:
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            sv = int(r["settlement_value_cents"])
        except (TypeError, ValueError):
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, side, action)
        # Favorite-side price: for a BUY YES fill, the YES is the
        # favorite (high YES price). For a BUY NO fill (action=sell on
        # YES axis), the NO is the favorite — favorite price = 1 - YES.
        if yes_eq_action == "buy":
            fav_price = yes_eq_fill
        else:
            fav_price = 1.0 - yes_eq_fill
        band_idx = _band_of(fav_price)
        if band_idx is None:
            continue  # below 0.70 — not in FLB's documented bands
        won = _fill_won(
            yes_eq_action=yes_eq_action,
            settlement_value_cents=sv,
        )
        bands[band_idx]["n"] += 1
        bands[band_idx]["contracts"] += qty
        if won is None:
            bands[band_idx]["void"] += 1
        elif won:
            bands[band_idx]["won"] += 1

    def _wilson(k: int, n: int, z: float = 1.96):
        """Wilson 95% score interval for a binomial proportion. audit-82: a
        per-band realised_wr is meaningless without a sample-size-aware interval
        — a delta-vs-target only matters if the CI EXCLUDES the target. This is
        the operational form of notes/strategy_tuning_discipline.md (don't act on
        a band delta whose CI contains the status-quo)."""
        if n <= 0:
            return (None, None)
        import math as _m
        phat = k / n
        den = 1.0 + z * z / n
        centre = phat + z * z / (2 * n)
        margin = z * _m.sqrt(phat * (1 - phat) / n + z * z / (4 * n * n))
        return ((centre - margin) / den, (centre + margin) / den)

    out: list[dict] = []
    for b in bands:
        countable = b["n"] - b["void"]
        wr = (b["won"] / countable) if countable > 0 else None
        ci_lo, ci_hi = _wilson(b["won"], countable)
        # the delta is SIGNIFICANT only if the target sits OUTSIDE the 95% CI
        sig = (
            ci_lo is not None
            and (b["target"] < ci_lo or b["target"] > ci_hi)
        )
        out.append({
            "band_lo": b["lo"],
            "band_hi": b["hi"],
            "target_wr": b["target"],
            "n_fills": b["n"],
            "n_won": b["won"],
            "n_void": b["void"],
            "realised_wr": wr,
            "delta_vs_target": (wr - b["target"]) if wr is not None else None,
            "ci95_lo": ci_lo,
            "ci95_hi": ci_hi,
            "delta_significant": bool(sig),  # CI excludes target → real, not noise
            "contracts": b["contracts"],
        })
    return out


# ---- Per-category breakdown -----------------------------------------------


def category_breakdown(
    *,
    module_id: Optional[str] = None,
    mode: Optional[str] = None,
    days: int = 30,
    exclude_lip_mm: bool = True,
) -> list[dict]:
    """Realised P&L + win rate by Le-2026 domain (politics / sports /
    macro / crypto / weather / entertainment / other).

    Returns a list of dicts:
        {domain, n_settled, n_won, win_rate, total_contracts,
         realised_pnl_dollars, avg_realised_per_contract}

    Audit-43: `exclude_lip_mm=True` mirrors `clv_summary` (audit-33 P5)
    — LIP MM round-trips close at random outcomes vs true_p, so per-
    domain stats look worse than the directional strategies' actual
    edge unless LIP fills are excluded. Pass `module_id='lip_mm'` for
    LIP-specific drilldowns.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where_parts = ["r.settlement_value_cents IS NOT NULL", "f.ts >= ?"]
    params: list = [cutoff]
    if module_id:
        where_parts.append("f.module_id = ?")
        params.append(module_id)
    elif exclude_lip_mm:
        where_parts.append("f.module_id != 'lip_mm'")
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    where_sql = " AND ".join(where_parts)

    rows: list[dict] = []
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.market_ticker, f.fill_price, f.qty, f.action,
                           f.side, f.fee, r.settlement_value_cents
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception:
        return []

    # Ticker-prefix → Le domain heuristic (same as bayesian_calibration's
    # internal helper; kept independent so analytics doesn't depend on
    # the calibrator's private function).
    def _domain_of(ticker: str) -> str:
        t = ticker or ""
        if any(p in t for p in ("PRES", "POTUS", "SEN", "TRUMP", "TRUEV",
                                "ELECT", "CONG", "SCOTUS", "GOVERN",
                                "APRPOTUS", "BALANCEPOWER", "AMENDCASE")):
            return "politics"
        if any(p in t for p in ("NFL", "NBA", "NHL", "MLB", "ATP", "WTA",
                                "PGA", "ITF", "UFC", "DOTA", "LOL", "CSGO",
                                "EPL", "MLS", "SOCCER", "GOLF", "TENNIS")):
            return "sports"
        if any(p in t for p in ("FED", "CPI", "GDP", "RATE", "INFL",
                                "JOBS", "WTI", "BRENT", "GAS", "OIL",
                                "SILVER", "GOLD", "STOCK", "SPX")):
            return "macro"
        if any(p in t for p in ("BTC", "ETH", "BITCOIN", "CRYPTO")):
            return "crypto"
        if any(p in t for p in ("WEATHER", "TEMP", "HURRICANE", "RAIN",
                                "SNOW", "CLIMATE")):
            return "weather"
        if any(p in t for p in ("OSCAR", "ALBUM", "MUSIC", "CELEB",
                                "EMMY", "GRAMMY", "MOVIE", "TV",
                                "STREAM", "AAGRAMMY")):
            return "entertainment"
        return "other"

    agg: dict[str, dict] = defaultdict(lambda: {
        "n_settled": 0, "n_won": 0, "n_void": 0, "contracts": 0,
        "pnl_dollars": 0.0,
    })
    for r in rows:
        try:
            ticker = r["market_ticker"]
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            sv = int(r["settlement_value_cents"])
            fee = float(r["fee"] or 0.0)
        except (TypeError, ValueError):
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, side, action)
        payout = sv / 100.0  # YES axis
        # Realised P&L on this single fill (YES-equivalent math).
        if yes_eq_action == "buy":
            pnl = (payout - yes_eq_fill) * qty - fee
        else:
            pnl = (yes_eq_fill - payout) * qty - fee
        won = _fill_won(
            yes_eq_action=yes_eq_action, settlement_value_cents=sv,
        )
        d = _domain_of(ticker)
        agg[d]["n_settled"] += 1
        agg[d]["contracts"] += qty
        agg[d]["pnl_dollars"] += pnl
        if won is None:
            agg[d]["n_void"] += 1
        elif won:
            agg[d]["n_won"] += 1

    out: list[dict] = []
    for d, info in agg.items():
        countable = info["n_settled"] - info["n_void"]
        wr = (info["n_won"] / countable) if countable > 0 else None
        avg = (
            info["pnl_dollars"] / info["contracts"]
            if info["contracts"] > 0 else 0.0
        )
        out.append({
            "domain": d,
            "n_settled": info["n_settled"],
            "n_won": info["n_won"],
            "n_void": info["n_void"],
            "win_rate": wr,
            "total_contracts": info["contracts"],
            "realised_pnl_dollars": round(info["pnl_dollars"], 2),
            "avg_realised_per_contract": round(avg, 4),
        })
    out.sort(key=lambda x: -x["realised_pnl_dollars"])
    return out


# ---- Per-fee-type breakdown ----------------------------------------------


def fee_type_breakdown(
    *,
    module_id: Optional[str] = None,
    mode: Optional[str] = None,
    days: int = 30,
    exclude_lip_mm: bool = True,
) -> list[dict]:
    """Realised P&L by Kalshi fee_type (quadratic / quadratic_with_maker_fees /
    flat / no_fee / standard / unknown).

    Settled fills only. Reveals whether the bot is profitable in the
    expensive-fee tier (where maker pays 25% × taker) vs the no-maker-fee
    tier (most markets, post-session-19 fee model). Audit-43: defaults
    exclude LIP MM round-trip noise; see [[lip_mm_metric_is_not_clv]].
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where_parts = ["r.settlement_value_cents IS NOT NULL", "f.ts >= ?"]
    params: list = [cutoff]
    if module_id:
        where_parts.append("f.module_id = ?")
        params.append(module_id)
    elif exclude_lip_mm:
        where_parts.append("f.module_id != 'lip_mm'")
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    where_sql = " AND ".join(where_parts)

    rows: list[dict] = []
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.fee_type, f.fill_price, f.qty, f.action, f.side,
                           f.fee, r.settlement_value_cents
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception:
        return []

    agg: dict[str, dict] = defaultdict(lambda: {
        "n_settled": 0, "n_won": 0, "n_void": 0, "contracts": 0,
        "pnl_dollars": 0.0, "fees_paid": 0.0,
    })
    for r in rows:
        try:
            fee_type = r["fee_type"] or "unknown"
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            sv = int(r["settlement_value_cents"])
            fee = float(r["fee"] or 0.0)
        except (TypeError, ValueError):
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, side, action)
        payout = sv / 100.0
        if yes_eq_action == "buy":
            pnl = (payout - yes_eq_fill) * qty - fee
        else:
            pnl = (yes_eq_fill - payout) * qty - fee
        won = _fill_won(
            yes_eq_action=yes_eq_action, settlement_value_cents=sv,
        )
        agg[fee_type]["n_settled"] += 1
        agg[fee_type]["contracts"] += qty
        agg[fee_type]["pnl_dollars"] += pnl
        agg[fee_type]["fees_paid"] += fee
        if won is None:
            agg[fee_type]["n_void"] += 1
        elif won:
            agg[fee_type]["n_won"] += 1

    out: list[dict] = []
    for ft, info in agg.items():
        countable = info["n_settled"] - info["n_void"]
        wr = (info["n_won"] / countable) if countable > 0 else None
        out.append({
            "fee_type": ft,
            "n_settled": info["n_settled"],
            "n_won": info["n_won"],
            "win_rate": wr,
            "total_contracts": info["contracts"],
            "realised_pnl_dollars": round(info["pnl_dollars"], 2),
            "fees_paid": round(info["fees_paid"], 3),
        })
    out.sort(key=lambda x: -x["n_settled"])
    return out


# ---- Per-TTC bucket breakdown --------------------------------------------


_TTC_BUCKETS: tuple[tuple[float, float, str], ...] = (
    (0.0, 1.0, "<1d"),
    (1.0, 3.0, "1-3d"),
    (3.0, 7.0, "3-7d"),
    (7.0, 30.0, "7-30d"),
    (30.0, 1e9, ">30d"),
)


def ttc_bucket_breakdown(
    *,
    module_id: Optional[str] = None,
    mode: Optional[str] = None,
    days: int = 90,
    exclude_lip_mm: bool = True,
) -> list[dict]:
    """Realised P&L by time-to-close bucket at fill time.

    Buckets: <1d, 1-3d, 3-7d, 7-30d, >30d.

    Per CLAUDE.md P5 + audit-23.15 capital-lockup framing — longer TTC
    locks capital longer, so a strategy that's only profitable on
    sub-3-day fills tells a different story than one that's profitable
    across the horizon. Helps decide whether to widen/tighten the
    LIP MM `MAX_HORIZON_DAYS=45` cap. Audit-43: defaults exclude LIP MM.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where_parts = ["r.settlement_value_cents IS NOT NULL", "f.ts >= ?"]
    params: list = [cutoff]
    if module_id:
        where_parts.append("f.module_id = ?")
        params.append(module_id)
    elif exclude_lip_mm:
        where_parts.append("f.module_id != 'lip_mm'")
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    where_sql = " AND ".join(where_parts)

    rows: list[dict] = []
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.ts, f.fill_price, f.qty, f.action, f.side,
                           f.fee, r.settlement_value_cents, r.settled_ts
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception:
        return []

    bucket_agg: dict[str, dict] = {
        label: {"n_settled": 0, "n_won": 0, "n_void": 0,
                "contracts": 0, "pnl_dollars": 0.0}
        for _lo, _hi, label in _TTC_BUCKETS
    }
    for r in rows:
        try:
            fill_ts = datetime.fromisoformat(
                str(r["ts"]).replace("Z", "+00:00")
            )
            settled_ts = datetime.fromisoformat(
                str(r["settled_ts"]).replace("Z", "+00:00")
            )
            ttc_days = (settled_ts - fill_ts).total_seconds() / 86400.0
            if ttc_days < 0:
                continue
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            sv = int(r["settlement_value_cents"])
            fee = float(r["fee"] or 0.0)
        except (TypeError, ValueError):
            continue
        # Assign bucket
        label = None
        for lo, hi, lab in _TTC_BUCKETS:
            if lo <= ttc_days < hi:
                label = lab
                break
        if label is None:
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, side, action)
        payout = sv / 100.0
        if yes_eq_action == "buy":
            pnl = (payout - yes_eq_fill) * qty - fee
        else:
            pnl = (yes_eq_fill - payout) * qty - fee
        won = _fill_won(
            yes_eq_action=yes_eq_action, settlement_value_cents=sv,
        )
        ba = bucket_agg[label]
        ba["n_settled"] += 1
        ba["contracts"] += qty
        ba["pnl_dollars"] += pnl
        if won is None:
            ba["n_void"] += 1
        elif won:
            ba["n_won"] += 1

    out: list[dict] = []
    for _lo, _hi, label in _TTC_BUCKETS:
        info = bucket_agg[label]
        countable = info["n_settled"] - info["n_void"]
        wr = (info["n_won"] / countable) if countable > 0 else None
        out.append({
            "bucket": label,
            "n_settled": info["n_settled"],
            "n_won": info["n_won"],
            "win_rate": wr,
            "total_contracts": info["contracts"],
            "realised_pnl_dollars": round(info["pnl_dollars"], 2),
        })
    return out


# ---- CLV (closing-line value) summary -------------------------------------


def clv_summary(
    *,
    mode: Optional[str] = None,
    module_id: Optional[str] = None,
    days: int = 30,
    exclude_lip_mm: bool = True,
    allowed_series_only: bool = False,
) -> Optional[dict]:
    """Settlement-based CLV (closing-line value). Per Bürgi/Deng/Whelan
    2026 §4 the canonical edge measure on binary contracts is
    fill_price vs the closing-line. At settlement (t=T) the closing
    line collapses to {0, 1} (or 0.5 for void) which is exactly
    `settlement_value_cents / 100`. That's the metric we compute here.

    Why we don't use the `closing_mid` column directly: the column was
    introduced in audit-23.16 to store the LAST observed mid before
    settlement, but `market_mids` only keeps ONE row per
    (ticker, venue) — overwritten on every update. For markets where
    the bot unsubscribes hours before settlement (typical: short-lived
    sports events the bot exits before the event starts), the stored
    mid is whatever was last recorded, NOT the consensus probability
    near settlement. Empirically this produced misleading negative-CLV
    readings for trades that won big (KXTRUMPMENTION-HEAL: bot bought
    YES @ 0.89, market settled YES, but closing_mid stuck at 0.835 →
    spurious −5.5¢ "CLV" on a +11¢ win). Settlement-based CLV has
    p(1−p) variance but is always accurate.

    A future enhancement would capture a per-fill mid snapshot at
    settled_ts (or within a recency window) to get the true Bürgi-
    canonical CLV. Until then, settlement-based is the right metric
    to surface.

    Audit-33 (2026-05-23): `exclude_lip_mm=True` by default. LIP MM
    is a maker-volume strategy that closes round-trips at random
    outcomes regardless of true_p, so its settled fills depress the
    aggregate CLV (memory `lip_mm_metric_is_not_clv`). Callers that
    need lip_mm CLV explicitly should pass `module_id='lip_mm'` —
    that path takes precedence over the default exclusion. Pre-fix
    the headline /overview CLV blended LIP MM noise into FLB's true
    edge whenever lip_mm had fills, understating the alpha module.

    Returns dict with keys:
        n_fills, total_qty, avg_clv_per_contract, total_clv_dollars,
        win_rate.
    Or None if no settled fills exist in the window.
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where_parts = [
        "r.settlement_value_cents IS NOT NULL",
        "f.ts >= ?",
    ]
    params: list = [cutoff]
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    if module_id:
        where_parts.append("f.module_id = ?")
        params.append(module_id)
    elif exclude_lip_mm:
        # Default-exclude lip_mm unless explicitly requested via
        # module_id. See docstring + memory `lip_mm_metric_is_not_clv`.
        where_parts.append("f.module_id != 'lip_mm'")
    where_sql = " AND ".join(where_parts)
    rows: list[dict] = []
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.fill_price, f.qty, f.action, f.side,
                           f.market_ticker, r.settlement_value_cents
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception:
        return None
    if not rows:
        return None
    # audit-dash: restrict to the FLB allowlisted universe so this CLV
    # agrees with `pmq readiness` / the Edge tab / the forward-test gate
    # (the leak-market full-history was the cross-tab CLV mismatch).
    _allowed = None
    if allowed_series_only:
        try:
            from src.strategies.flb_config import (
                is_allowed_series, is_excluded_series,
            )
            _allowed = lambda t: bool(t) and is_allowed_series(t) and not is_excluded_series(t)  # noqa: E731
        except Exception:
            _allowed = None
    n = 0
    total_qty = 0
    cum_edge = 0.0
    n_winners = 0
    winning_contracts = 0
    for r in rows:
        try:
            if _allowed is not None and not _allowed(r["market_ticker"]):
                continue
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            payout = float(r["settlement_value_cents"]) / 100.0  # ∈ {0, 0.5, 1}
        except (TypeError, ValueError):
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, side, action)
        # CLV on YES axis: positive for a BUY YES that wins, negative
        # for a BUY YES that loses. Symmetric for SELL YES (short).
        if yes_eq_action == "buy":
            edge_per = payout - yes_eq_fill
        else:
            edge_per = yes_eq_fill - payout
        cum_edge += edge_per * qty
        total_qty += qty
        n += 1
        if edge_per > 0:
            n_winners += 1
            winning_contracts += qty
    if n == 0 or total_qty == 0:
        return None
    # Audit-23.18 F18: report BOTH per-fill and per-contract win rate.
    # Per-fill is decision-count (how often we're right). Per-contract
    # is contract-weighted (more honest sample size when fills are
    # heterogeneous in size). Operator can judge stability by comparing.
    return {
        "n_fills": n,
        "total_qty": total_qty,
        "avg_clv_per_contract": cum_edge / total_qty,
        "total_clv_dollars": cum_edge,
        "win_rate": n_winners / n,                 # per-fill (legacy key)
        "win_rate_per_fill": n_winners / n,
        "win_rate_per_contract": winning_contracts / total_qty,
        "winning_contracts": winning_contracts,
    }


# Backwards-compat alias — `clv_vs_closing_line_summary` was briefly
# wired to closing_mid (audit-23.16 first pass) but produced misleading
# numbers due to stale mids. The alias keeps the same call sites
# working while delegating to the settlement-based metric. Once no
# callers reference the old name, this can be removed.
clv_vs_closing_line_summary = clv_summary


# ---- FLB decay monitor (audit-66j) --------------------------------------


def flb_decay_report(
    *, mode: Optional[str] = "live", days: int = 90,
) -> Optional[dict]:
    """FLB edge-decay monitor over its CURRENT allowlisted universe.

    The adversarial confirmation (memory `flb_edge_shrinking_verdict`)
    put a 12–18-month decay clock on the FLB favorite-longshot residual
    and noted the durable edge lives in THIN sports, not liquid politics.
    This is the recurring early-warning surface for that: it reports, over
    settled FLB fills on the allowlisted universe only (so historical
    leak-market noise can't contaminate the read — same scope as the
    audit-64 forward-test gate and the audit-66j kill criteria):

      - per-SERIES settlement-CLV (which series carry the edge; a series
        drifting negative is an exclusion/watch candidate — e.g. the
        boxing-favorite-upset class);
      - per-WEEK CLV trend + a least-squares slope (is the edge fading
        week-over-week?).

    Settlement-based CLV per the `clv_summary` convention (YES-equivalent
    edge vs the {0,1} settlement). READ-ONLY. Re-run weekly. Returns None
    if no settled allowlisted fills exist in the window.
    """
    from src.strategies.flb_config import (
        is_allowed_series, is_excluded_series,
    )

    def _allowed(t: str) -> bool:
        return bool(t) and is_allowed_series(t) and not is_excluded_series(t)

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    where_parts = [
        "f.module_id = 'flb_residual'",
        "r.settlement_value_cents IS NOT NULL",
        "f.ts >= ?",
    ]
    params: list = [cutoff]
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    where_sql = " AND ".join(where_parts)
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.fill_price, f.qty, f.action, f.side,
                           f.market_ticker,
                           r.settlement_value_cents,
                           COALESCE(r.settled_ts, f.ts) AS settle_ts
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception:
        return None

    per_series: dict[str, list] = {}   # [clv$, qty, n_fills, n_won]
    per_week: dict[str, list] = {}     # [clv$, qty, n_fills]
    tot_clv = 0.0
    tot_qty = 0
    n = 0
    for r in rows:
        t = r["market_ticker"]
        if not _allowed(t):
            continue
        try:
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            payout = float(r["settlement_value_cents"]) / 100.0
        except (TypeError, ValueError):
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, r["side"], r["action"])
        edge_per = (payout - yes_eq_fill) if yes_eq_action == "buy" else (yes_eq_fill - payout)
        clv = edge_per * qty
        series = t.split("-")[0]
        s = per_series.setdefault(series, [0.0, 0, 0, 0])
        s[0] += clv; s[1] += qty; s[2] += 1; s[3] += (1 if edge_per > 0 else 0)
        # ISO-week of the settlement day
        try:
            d = datetime.fromisoformat(str(r["settle_ts"]).replace("Z", "+00:00"))
            wk = f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}"
        except (TypeError, ValueError):
            wk = "?"
        w = per_week.setdefault(wk, [0.0, 0, 0])
        w[0] += clv; w[1] += qty; w[2] += 1
        tot_clv += clv; tot_qty += qty; n += 1

    if n == 0 or tot_qty == 0:
        return None

    series_list = [
        {
            "series": k, "n_fills": v[2], "contracts": v[1],
            "total_clv_dollars": round(v[0], 4),
            "clv_per_contract": round(v[0] / v[1], 4) if v[1] else 0.0,
            "win_rate": round(v[3] / v[2], 4) if v[2] else 0.0,
        }
        for k, v in per_series.items()
    ]
    series_list.sort(key=lambda d: -d["total_clv_dollars"])
    negative = [s["series"] for s in series_list if s["clv_per_contract"] < 0]

    weeks = sorted(w for w in per_week if w != "?")
    weekly = [
        {
            "week": w, "n_fills": per_week[w][2], "contracts": per_week[w][1],
            "total_clv_dollars": round(per_week[w][0], 4),
            "clv_per_contract": round(per_week[w][0] / per_week[w][1], 4) if per_week[w][1] else 0.0,
        }
        for w in weeks
    ]
    # Least-squares slope of weekly CLV/contract vs week index.
    slope = None
    clvs = [wk["clv_per_contract"] for wk in weekly]
    if len(clvs) >= 3:
        m = len(clvs)
        xs = list(range(m))
        xm = sum(xs) / m
        ym = sum(clvs) / m
        den = sum((x - xm) ** 2 for x in xs)
        slope = (sum((xs[i] - xm) * (clvs[i] - ym) for i in range(m)) / den) if den else 0.0
    trend = (
        "insufficient_weeks" if slope is None
        else ("DECAYING" if slope < -0.005 else "STABLE/UP")
    )
    return {
        "mode": mode,
        "window_days": days,
        "n_fills": n,
        "total_qty": tot_qty,
        "total_clv_dollars": round(tot_clv, 4),
        "avg_clv_per_contract": round(tot_clv / tot_qty, 4),
        "per_series": series_list,
        "negative_clv_series": negative,
        "weekly": weekly,
        "clv_slope_per_week": (round(slope, 5) if slope is not None else None),
        "trend": trend,
    }


# ---- LIP MM net edge summary --------------------------------------------


def per_module_risk_metrics(
    *,
    mode: Optional[str] = None,
    days: int = 30,
) -> dict[str, dict]:
    """Audit-23.18 F17: Sortino + Sharpe + Calmar + drawdown per module.

    Surfaces the risk-adjusted return metrics CLAUDE.md §I uses for
    kill-criteria (Sortino) + the industry-standard comparison (Sharpe)
    on a per-module basis. Output is keyed by module_id and intended
    for direct dashboard consumption.

    Returns:
        {
          'lip_mm': {
            'sortino_ann': 1.42, 'sharpe_ann': 1.08, 'calmar_ann': 0.85,
            'max_dd_dollars': 5.32, 'n_fills': 24,
            'total_pnl_dollars': 12.75,
          },
          'flb_residual': {...},
        }

    Returns empty dict if no fills in window.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    from src.core import metrics_io
    from src.core import metrics as _metrics
    out: dict[str, dict] = {}
    try:
        df = metrics_io.fills_dataframe(mode=mode, since=cutoff)
    except Exception:
        return out
    if df is None or len(df) == 0:
        return out
    # Per-module slices
    modules = sorted(set(df["module_id"].dropna()))
    for mod in modules:
        sub = df[df["module_id"] == mod].copy()
        # Audit-66j (audit follow-up #4): the one per-module HEALTH surface the
        # D2 pass missed — restrict flb_residual to its CURRENT allowlisted
        # universe (NO-OP for other modules) so this /analyze Sortino/Sharpe/
        # hit-rate table matches the kill criteria + readiness, not the
        # now-excluded leak history (the -3.02 Sortino / -110974% ann-ret class).
        sub = metrics_io.restrict_to_health_universe(sub, mod)
        if sub is None or len(sub) == 0:
            continue
        try:
            result = _metrics.compute_metrics(
                fills=sub,
                module_id=mod,
                bankroll_usd=100.0,  # nominal for ratio computation
            )
        except Exception:
            continue
        out[mod] = {
            "sortino_ann": result.sortino_annualized,
            "sharpe_ann": result.sharpe_annualized,
            "calmar_ann": result.calmar_annualized,
            "max_dd_dollars": result.max_drawdown_dollars,
            "n_fills": result.n_fills,
            "n_settled": result.n_settled,
            "total_pnl_dollars": result.total_pnl_dollars,
            "hit_rate": result.hit_rate,
        }
    return out


def _lip_net_edge_provisional(
    *,
    mode: Optional[str] = None,
    days: int = 30,
) -> Optional[dict]:
    """Audit-23.18 F17: provisional LIP MM net-edge using unrealised
    MTM on open positions + shadow rebate.

    Called by `lip_net_edge_summary` when zero LIP MM fills have
    settled yet (typical for the first 2-4 weeks of live operation —
    LIP markets have 2-4 week horizons). Same payload shape as the
    settled version + a `provisional: True` flag so the dashboard
    knows to label it accordingly.

    Math:
      * realised_pnl_per_contract → MTM unrealised P&L from list_positions
        (already collateral-aware via positions.py:_yes_eq_price)
      * rebate_per_contract → shadow rebate (same as settled version)
      * net_edge_per_contract → sum
    """
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff = cutoff_dt.isoformat()

    # Audit-56: removed a dead no-op loop here — it called
    # `p.ts_filter_drop(cutoff)`, a method that does not exist on Position,
    # inside `except (AttributeError, ImportError): pass`, so it raised and
    # was swallowed on the first row (zero effect) while running a full
    # fills replay via list_positions(). The provisional MTM is computed
    # entirely by the fills query below.
    total_qty = 0
    total_unreal = 0.0
    total_fees = 0.0
    n_winners = 0
    n_pos = 0

    # Query lip_mm fills in window and compute MTM
    try:
        with db.cursor() as c:
            where = ["module_id='lip_mm'", "ts >= ?"]
            params: list = [cutoff]
            if mode:
                where.append("mode = ?")
                params.append(mode)
            c.execute(
                f"""SELECT market_ticker, action, side, qty, fill_price, fee
                      FROM fills WHERE {' AND '.join(where)} LIMIT 10000""",
                params,
            )
            fills = [dict(r) for r in c.fetchall()]
            # Pull latest mids
            tickers = sorted({f["market_ticker"] for f in fills})
            mids: dict[str, float] = {}
            if tickers:
                placeholders = ",".join(["?"] * len(tickers))
                # Audit-25: ISO cutoff (Python-side) to avoid
                # SQLite T-vs-space lexicographic bug — see
                # project_dashboard.py:_engine_health_pill.
                _mid_cutoff = (
                    datetime.now(timezone.utc) - timedelta(hours=1)
                ).isoformat()
                c.execute(
                    f"""SELECT market_ticker, mid
                          FROM market_mids
                         WHERE market_ticker IN ({placeholders})
                           AND ts >= ?""",
                    list(tickers) + [_mid_cutoff],
                )
                for r in c.fetchall():
                    if r["mid"] is not None:
                        try:
                            mids[r["market_ticker"]] = float(r["mid"])
                        except (TypeError, ValueError):
                            continue
    except Exception:
        return None

    if not fills:
        return None

    for f in fills:
        try:
            fill_px = float(f["fill_price"])
            qty = int(f["qty"])
            action = f["action"]
            side = f["side"]
            fee = float(f["fee"] or 0.0)
        except (TypeError, ValueError):
            continue
        mid = mids.get(f["market_ticker"])
        if mid is None:
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, side, action)
        # Mark-to-market: unrealised P&L per contract = (mid - fill) for long YES,
        # (fill - mid) for short YES
        if yes_eq_action == "buy":
            mtm_per_ct = mid - yes_eq_fill
        else:
            mtm_per_ct = yes_eq_fill - mid
        unreal = mtm_per_ct * qty - fee
        total_qty += qty
        total_unreal += unreal
        total_fees += fee
        if unreal > 0:
            n_winners += 1
        n_pos += 1

    if total_qty == 0 or n_pos == 0:
        return None

    # Shadow rebate (same as settled version)
    rebate_total = 0.0
    try:
        with db.cursor() as c:
            params2: list = [cutoff_dt.strftime("%Y-%m-%d")]
            where2 = ["date >= ?"]
            if mode:
                where2.append("mode = ?")
                params2.append(mode)
            c.execute(
                f"""SELECT SUM(CAST(estimated_rebate_usd AS REAL)) AS r
                      FROM lip_estimates
                     WHERE {' AND '.join(where2)}""",
                params2,
            )
            row = c.fetchone()
            if row and row["r"] is not None:
                rebate_total = float(row["r"])
    except Exception:
        rebate_total = 0.0

    pnl_per = total_unreal / total_qty
    reb_per = rebate_total / total_qty
    net_per = pnl_per + reb_per
    return {
        "n_fills": n_pos,
        "total_qty": total_qty,
        "realised_pnl_dollars": round(total_unreal, 4),
        "rebate_dollars": round(rebate_total, 4),
        "fees_paid": round(total_fees, 4),
        "realised_pnl_per_contract": round(pnl_per, 4),
        "rebate_per_contract": round(reb_per, 4),
        "net_edge_per_contract": round(net_per, 4),
        "total_net_edge_dollars": round(total_unreal + rebate_total, 4),
        "win_rate": n_winners / max(1, n_pos),
        "provisional": True,
        "note": "MTM-based (no settled fills yet) + shadow rebate",
    }


def lip_net_edge_summary(
    *,
    mode: Optional[str] = None,
    days: int = 30,
) -> Optional[dict]:
    """LIP MM realised net edge from settled fills + shadow rebate accrual.

    A market maker's edge is spread capture + rebate income, NOT CLV.
    CLV measures "did I buy something that closed higher" — the
    directional-trader thesis. A LIP round-trip (buy at bid, sell at
    ask) earns the spread regardless of where the contract eventually
    settles, so CLV systematically understates MM economics. This
    helper surfaces the maker-appropriate metrics instead.

    Formula (per contract, over the filter window):
        net_edge = realised_pnl_per_contract + shadow_rebate_per_contract

    Where:
      * realised_pnl_per_contract — settled-fill P&L net of fees.
        For BUY: (payout − fill_px)·qty − fee. For SELL: reversed.
        Already incorporates maker-fee savings (low fee → high P&L).
        Implicit adverse-selection capture too: if the mid drifted
        against the fill, we settled at the worse outcome.
      * shadow_rebate_per_contract — `lip_estimates.estimated_rebate_usd`
        summed over the window, divided by total LIP MM contracts.
        Real Kalshi pays this as batch settlements; in paper mode the
        shadow accumulator (`credit_maker_fill_lip_shadow`) closes the
        visibility gap.

    Audit-24: if lip_mm is disabled
    (in `logs/disabled_modules.json`), the shadow rebate column is
    suppressed (return 0) because:
      * No new LIP-MM quotes are being placed, so any new shadow
        accumulator entries would be from FLB/other modules hitting
        LIP-eligible markets (still real LIP rebate, but not lip_mm's).
      * Operator confirmed 2026-05-14 that Kalshi actual LIP rebate
        is $0.00 lifetime — the shadow accumulator was 2000x too
        optimistic. Surfacing pre-disable shadow accrual would
        falsely suggest lip_mm was profitable.
    The returned dict includes ``disabled=True`` + ``disabled_since``
    so the dashboard can render a disabled-state label.

    Returns dict with:
        n_fills, total_qty, realised_pnl_dollars, rebate_dollars,
        realised_pnl_per_contract, rebate_per_contract,
        net_edge_per_contract, total_net_edge_dollars, fees_paid,
        win_rate (fraction of settled fills with positive realised P&L).
    Or None if no settled LIP MM fills in window AND no provisional
    data either.

    Per CLAUDE.md P4 (LIP rebates are first-class income, not a bonus)
    + session-19 maker-economics framing.
    """
    # Audit-24: disabled-module awareness. Read once at top so both
    # the historical path and the provisional fallback see the same
    # state.
    _disabled_info: Optional[dict] = None
    try:
        from src.core.kill_criteria import load_disabled_modules
        _disabled_map = load_disabled_modules()
        _disabled_info = _disabled_map.get("lip_mm")
    except Exception:
        _disabled_info = None
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=days)
    cutoff = cutoff_dt.isoformat()
    where_parts = [
        "f.module_id = 'lip_mm'",
        "r.settlement_value_cents IS NOT NULL",
        "f.ts >= ?",
    ]
    params: list = [cutoff]
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    where_sql = " AND ".join(where_parts)

    rows: list[dict] = []
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.fill_price, f.qty, f.action, f.side, f.fee,
                           r.settlement_value_cents
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = [dict(r) for r in c.fetchall()]
    except Exception:
        return None
    # Audit-23.18 F17: no settled fills → provisional fallback (MTM
    # on open positions + shadow rebate). Pre-fix this returned None
    # at line 863 BEFORE the n==0 fallback below could fire, so the
    # /analyze "Net edge · lip_mm" card showed "—" during the first
    # 2-4 weeks of live operation. Now it surfaces useful data.
    if not rows:
        result = _lip_net_edge_provisional(mode=mode, days=days)
        if result is None:
            return None
        # Audit-24: when lip_mm is disabled, zero out the shadow rebate
        # in the provisional fallback. Settled-fill P&L (none here) stays
        # at zero, MTM unrealised stays accurate. Operator sees "$0
        # net edge · DISABLED" instead of phantom +$21 shadow rebate.
        if _disabled_info is not None:
            result["disabled"] = True
            result["disabled_since"] = _disabled_info.get("since_iso")
            result["disabled_reason"] = _disabled_info.get("reason")
            # Zero out shadow rebate column — phantom now, not income
            result["rebate_dollars"] = 0.0
            result["rebate_per_contract"] = 0.0
            # Recompute net edge from realised + MTM only (rebate zeroed).
            # Audit-56: the prior expression
            #   realised_pnl_dollars or total_net_edge_dollars - 0
            # parsed as `realised or (total_net_edge - 0)` because `or`
            # binds looser than `-`, so when realised was 0.0 (falsy — the
            # common provisional-MTM case) it fell back to
            # total_net_edge_dollars, which STILL INCLUDES the rebate we
            # just zeroed — re-surfacing the phantom rebate.
            pnl_only = float(result.get("realised_pnl_dollars") or 0.0)
            tot_qty = max(1, result.get("total_qty") or 1)
            result["net_edge_per_contract"] = round(pnl_only / tot_qty, 4)
            result["total_net_edge_dollars"] = round(pnl_only, 4)
            result["note"] = (
                "lip_mm disabled — shadow rebate suppressed; "
                "showing settled realised + open-position MTM only"
            )
        return result

    n = 0
    total_qty = 0
    total_pnl = 0.0
    total_fees = 0.0
    n_winners = 0
    for r in rows:
        try:
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            sv = int(r["settlement_value_cents"])
            fee = float(r["fee"] or 0.0)
        except (TypeError, ValueError):
            continue
        yes_eq_fill, yes_eq_action = _yes_eq(fill_px, side, action)
        payout = sv / 100.0
        if yes_eq_action == "buy":
            pnl = (payout - yes_eq_fill) * qty - fee
        else:
            pnl = (yes_eq_fill - payout) * qty - fee
        n += 1
        total_qty += qty
        total_pnl += pnl
        total_fees += fee
        if pnl > 0:
            n_winners += 1
    # Audit-23.18 F17: when there are NO settled LIP MM fills yet
    # (common in the first weeks of live operation — LIP markets have
    # 2-4 week horizons), fall back to a PROVISIONAL view using OPEN
    # positions' MTM unrealised P&L + shadow rebate. This surfaces
    # the bot's current maker economics instead of showing "—" until
    # markets settle.
    if n == 0 or total_qty == 0:
        return _lip_net_edge_provisional(mode=mode, days=days)

    # Sum shadow rebate accrual over the same window + mode filter.
    # lip_estimates is keyed by date (YYYY-MM-DD UTC) so we use the
    # cutoff's UTC date as the lower bound — slight over-inclusion at
    # the boundary day is acceptable; the alternative (filtering by
    # last_updated_ts) misses rebate accrued mid-day that hasn't been
    # touched since the cutoff.
    rebate_total = 0.0
    try:
        with db.cursor() as c:
            params2: list = [cutoff_dt.strftime("%Y-%m-%d")]
            where2 = ["date >= ?"]
            if mode:
                where2.append("mode = ?")
                params2.append(mode)
            c.execute(
                f"""SELECT SUM(CAST(estimated_rebate_usd AS REAL)) AS r
                      FROM lip_estimates
                     WHERE {' AND '.join(where2)}""",
                params2,
            )
            row = c.fetchone()
            if row and row["r"] is not None:
                rebate_total = float(row["r"])
    except Exception:
        rebate_total = 0.0

    # Audit-24: if lip_mm is disabled, zero out the shadow rebate
    # term. Real Kalshi rebate paid for these historical fills is $0
    # per operator (2026-05-14). The shadow accumulator was structurally
    # 2000x too optimistic; surfacing it as "earned" misleads the
    # operator about strategy P&L. Surface only settled-fill realised
    # P&L (the spread capture + fee savings part of maker economics).
    if _disabled_info is not None:
        rebate_total = 0.0
    pnl_per = total_pnl / total_qty
    reb_per = rebate_total / total_qty
    net_per = pnl_per + reb_per
    result = {
        "n_fills": n,
        "total_qty": total_qty,
        "realised_pnl_dollars": round(total_pnl, 4),
        "rebate_dollars": round(rebate_total, 4),
        "fees_paid": round(total_fees, 4),
        "realised_pnl_per_contract": round(pnl_per, 4),
        "rebate_per_contract": round(reb_per, 4),
        "net_edge_per_contract": round(net_per, 4),
        "total_net_edge_dollars": round(total_pnl + rebate_total, 4),
        "win_rate": n_winners / n,
    }
    if _disabled_info is not None:
        result["disabled"] = True
        result["disabled_since"] = _disabled_info.get("since_iso")
        result["disabled_reason"] = _disabled_info.get("reason")
        result["note"] = (
            "lip_mm disabled — shadow rebate suppressed; "
            "showing settled realised P&L only "
            "(real Kalshi LIP rebate paid = $0)"
        )
    return result


# ---- Universe-scan stats -------------------------------------------------


def universe_scan_summary(*, days: int = 1) -> dict:
    """Recent universe-scan + signal stats.

    Reads `signals` and `risk_blocks` to surface:
      - signals/min by module
      - top blocked tickers (risk_blocks)
      - top blocking reasons
    """
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    out: dict = {"window_days": days, "by_module": [], "top_blocks": [],
                 "top_block_tickers": []}
    try:
        with db.cursor() as c:
            c.execute(
                """SELECT module_id, COUNT(*) AS n,
                          SUM(was_acted_on) AS acted
                     FROM signals WHERE ts >= ?
                    GROUP BY module_id
                    ORDER BY n DESC""",
                (cutoff,),
            )
            out["by_module"] = [dict(r) for r in c.fetchall()]
            c.execute(
                """SELECT primary_code, module_id, mode, COUNT(*) AS n
                     FROM risk_blocks WHERE ts >= ?
                    GROUP BY primary_code, module_id, mode
                    ORDER BY n DESC LIMIT 10""",
                (cutoff,),
            )
            out["top_blocks"] = [dict(r) for r in c.fetchall()]
            c.execute(
                """SELECT market_ticker, primary_code, COUNT(*) AS n
                     FROM risk_blocks WHERE ts >= ?
                    GROUP BY market_ticker, primary_code
                    ORDER BY n DESC LIMIT 10""",
                (cutoff,),
            )
            out["top_block_tickers"] = [dict(r) for r in c.fetchall()]
    except Exception:
        pass
    return out


# ---- Weather ensemble drilldown (audit-50.2) ------------------------------


def weather_forward_test_progress(
    *,
    mode: str = "paper",
    min_fills_for_promotion: int = 30,
) -> dict:
    """Audit-50.2: forward-test gate progress for weather_ensemble.

    Returns a dict driving the /weather dashboard "promotion progress"
    panel:

        {
          "n_settled_fills":  17,
          "n_emissions":      45,
          "avg_clv_per_contract": 0.014,
          "fill_rate_pct":    37.8,    # 17/45
          "gate_pct":         56.6,    # 17/30
          "remaining_fills":  13,
          "gate_passes":      False,
        }

    Honest about the live forward-test gate semantics from CLAUDE.md
    P6.c: ≥30 settled fills AND positive average CLV per contract.
    """
    with db.cursor() as c:
        c.execute(
            """SELECT COUNT(*) AS n
                 FROM weather_forecasts
                WHERE mode = ?""",
            (mode,),
        )
        n_emissions = int(c.fetchone()["n"])

        # Settlement-based per-contract edge (== realised P&L per contract,
        # gross of fee). This MUST agree in sign with total realised P&L and
        # with the canonical runner gate (runner._forward_test_summary).
        #
        # Audit-65a FIX: the prior formula computed the buy-NO leg as
        # ``(payout - fill) * -1 = fill - payout``, which is the WRONG
        # realised edge for a NO buy. The NO contract pays $1 on outcome=NO,
        # so the correct per-contract edge is ``(1 - fill) - payout`` — the
        # SAME YES-equivalent conversion ``weather_per_station_breakdown``
        # already uses (lines ~1318-1322). The bug FLIPPED the sign on the
        # buy-NO leg (which is ~97% of weather fills), so the panel reported
        # avg_clv = -$0.097 while the true settlement edge is +$0.028 and the
        # realised P&L is positive — the exact contradiction the operator
        # flagged. Also switched AVG(per-fill) → qty-weighted SUM/SUM so the
        # "per contract" label is literal and matches the canonical gate.
        c.execute(
            """SELECT COUNT(*) AS n_settled,
                      SUM(
                        CASE WHEN f.action = 'buy'
                             THEN (CASE WHEN f.side = 'yes'
                                   THEN (mr.settlement_value_cents / 100.0)
                                        - CAST(f.fill_price AS REAL)
                                   ELSE (1.0 - CAST(f.fill_price AS REAL))
                                        - (mr.settlement_value_cents / 100.0)
                                   END) * f.qty
                             ELSE 0.0
                        END
                      ) AS total_edge,
                      SUM(CASE WHEN f.action = 'buy' THEN f.qty ELSE 0 END)
                        AS total_qty
                 FROM fills f
                 JOIN market_resolutions mr
                   ON mr.market_ticker = f.market_ticker
                WHERE f.module_id = 'weather_ensemble'
                  AND f.mode = ?
                  AND mr.settlement_value_cents IS NOT NULL""",
            (mode,),
        )
        row = c.fetchone()
        n_settled = int(row["n_settled"] or 0)
        total_qty = int(row["total_qty"] or 0)
        avg_clv = (
            float(row["total_edge"] or 0.0) / total_qty if total_qty else 0.0
        )

        # Audit-55c: total fills (settled + still-open). The gate counts
        # SETTLED fills (you need the outcome for CLV), but the operator
        # also wants to SEE that paper fills are accumulating — otherwise
        # a panel showing only "0/30 settled" reads as "no fills" while 62
        # open paper positions sit waiting for tomorrow's NWS settlement.
        c.execute(
            """SELECT COUNT(*) AS n_total
                 FROM fills
                WHERE module_id = 'weather_ensemble' AND mode = ?""",
            (mode,),
        )
        n_total_fills = int(c.fetchone()["n_total"] or 0)

        # Audit-65a: distinct settlement-DAY count. weather is a spatially+
        # temporally correlated universe, so the REAL runner gate
        # (runner._forward_test_summary) ALSO requires
        # >= MIN_FORWARD_SETTLEMENT_DAYS distinct days — 281 fills on one
        # weather day are ~1 independent sample, not 281. The panel must
        # reflect that gate too, otherwise it would claim "PASSES" on a
        # positive-CLV single-day sample while the runner still (correctly)
        # refuses to promote.
        c.execute(
            """SELECT COUNT(DISTINCT substr(mr.settled_ts, 1, 10)) AS n_days
                 FROM fills f
                 JOIN market_resolutions mr
                   ON mr.market_ticker = f.market_ticker
                WHERE f.module_id = 'weather_ensemble'
                  AND f.mode = ?
                  AND mr.settlement_value_cents IS NOT NULL
                  AND mr.settled_ts IS NOT NULL""",
            (mode,),
        )
        n_settlement_days = int(c.fetchone()["n_days"] or 0)

    # Mirror the runner's day gate without importing it at module load
    # (circular: src.live.runner imports src.core.analytics).
    try:
        from src.live.runner import (
            MIN_FORWARD_SETTLEMENT_DAYS as _MIN_DAYS,
            DAY_GATED_MODULES as _DAY_GATED,
        )
        day_gated = "weather_ensemble" in _DAY_GATED
        min_days = int(_MIN_DAYS)
    except Exception:
        day_gated, min_days = True, 10

    n_open_fills = max(0, n_total_fills - n_settled)
    fill_rate = (
        (100.0 * n_settled / n_emissions) if n_emissions > 0 else 0.0
    )
    gate_pct = min(
        100.0, 100.0 * n_settled / max(1, min_fills_for_promotion),
    )
    gate_passes = (
        n_settled >= min_fills_for_promotion and avg_clv > 0.0
    )
    if day_gated:
        gate_passes = gate_passes and (n_settlement_days >= min_days)
    return {
        "n_settled_fills": n_settled,
        "n_total_fills": n_total_fills,
        "n_open_fills": n_open_fills,
        "n_emissions": n_emissions,
        "n_settlement_days": n_settlement_days,
        "min_settlement_days": min_days if day_gated else 0,
        "avg_clv_per_contract": round(avg_clv, 4),
        "fill_rate_pct": round(fill_rate, 1),
        "gate_pct": round(gate_pct, 1),
        "remaining_fills": max(
            0, min_fills_for_promotion - n_settled,
        ),
        "gate_passes": gate_passes,
        "min_fills_for_promotion": min_fills_for_promotion,
    }


def weather_per_station_breakdown(
    *, mode: str = "paper",
) -> list[dict]:
    """Per-station breakdown of emissions, fills, and CLV. Drives the
    dashboard's per-city table on /weather.
    """
    with db.cursor() as c:
        c.execute(
            """SELECT wf.station,
                      COUNT(*) AS n_emissions,
                      AVG(wf.posterior) AS avg_posterior,
                      AVG(wf.market_mid) AS avg_mid,
                      AVG(wf.edge) AS avg_edge,
                      AVG(wf.bias_correction) AS avg_bias,
                      AVG(wf.ensemble_stdev) AS avg_spread
                 FROM weather_forecasts wf
                WHERE wf.mode = ?
                GROUP BY wf.station
                ORDER BY n_emissions DESC""",
            (mode,),
        )
        rows = [dict(r) for r in c.fetchall()]
        # Per-station fills + REALIZED PnL.
        # Audit-55c FIX: join fills to a DEDUPED ticker→station map, NOT
        # to weather_forecasts directly — the old query joined every fill
        # to EVERY emission on that ticker (dozens), so the PnL SUM was
        # multiplied by the emission count (the phantom $1414 on 6 fills).
        # Also: realized PnL only on SETTLED markets (settlement_value_cents
        # NOT NULL); open positions contribute 0 (no realized P&L yet) —
        # the old COALESCE(...,0) treated an unsettled market as settling
        # at $0, manufacturing fake losses.
        c.execute(
            """SELECT s.station,
                      COUNT(DISTINCT f.id) AS n_fills,
                      SUM(
                        CASE WHEN mr.settlement_value_cents IS NOT NULL
                                  AND f.action = 'buy'
                             -- Audit-56: YES-equivalent realised PnL. For a
                             -- BUY NO the stored fill_price is the NO price,
                             -- so its YES-equivalent is a SHORT YES at
                             -- (1 - no_price): PnL = ((1-no_price) - payout)*qty.
                             -- The prior `payout - fill_price` * (-qty) mixed
                             -- the YES payout with the NO price and mis-stated
                             -- every NO-side weather PnL.
                             THEN CASE WHEN f.side = 'yes'
                                  THEN ((mr.settlement_value_cents / 100.0) -
                                        CAST(f.fill_price AS REAL)) * f.qty
                                  ELSE ((1.0 - CAST(f.fill_price AS REAL)) -
                                        (mr.settlement_value_cents / 100.0)) * f.qty
                                  END
                             ELSE 0.0
                        END
                      ) AS pnl_usd
                 FROM fills f
                 JOIN (SELECT market_ticker, MIN(station) AS station
                         FROM weather_forecasts GROUP BY market_ticker) s
                   ON s.market_ticker = f.market_ticker
                 LEFT JOIN market_resolutions mr
                        ON mr.market_ticker = f.market_ticker
                WHERE f.module_id = 'weather_ensemble' AND f.mode = ?
                GROUP BY s.station""",
            (mode,),
        )
        fills_by_station = {
            r["station"]: (int(r["n_fills"] or 0), float(r["pnl_usd"] or 0.0))
            for r in c.fetchall()
        }
    out: list[dict] = []
    for r in rows:
        st = r["station"]
        n_fills, pnl = fills_by_station.get(st, (0, 0.0))
        out.append({
            "station": st,
            "n_emissions": int(r["n_emissions"] or 0),
            "n_fills": n_fills,
            "pnl_usd": round(pnl, 2),
            "avg_posterior": round(float(r["avg_posterior"] or 0.0), 3),
            "avg_mid": round(float(r["avg_mid"] or 0.0), 3),
            "avg_edge": round(float(r["avg_edge"] or 0.0), 3),
            "avg_bias": round(float(r["avg_bias"] or 0.0), 2),
            "avg_ensemble_spread": round(float(r["avg_spread"] or 0.0), 2),
        })
    return out


def weather_recent_emissions(
    *, mode: str = "paper", limit: int = 20,
) -> list[dict]:
    """Most-recent emissions for the dashboard live feed.

    Each row is enriched with the trade economics the operator needs to
    judge a weather quote without leaving the page (2026-05-30 operator
    request — the feed previously showed only posterior/mid/edge):

      - ``ev_per_contract``   expected $ profit per contract on the trade
                              side = (win_prob − cost), win_prob =
                              posterior for YES else 1−posterior, cost =
                              quote_price. This is the strategy's OWN
                              expected value (calibration-dependent).
      - ``expected_ev_usd``   ev_per_contract × desired_size (intent).
      - ``annualized_ev_pct`` return on locked capital annualized over
                              the time-to-resolve: (ev_per_contract /
                              quote_price) × (365 / max(ttr_days, 1.0)).
                              The 1-day TTR floor mirrors
                              ``Position.annualized_return_pct`` so the
                              number is comparable to FLB's metric and
                              sub-day trades don't render absurd
                              multiples.
      - ``live_mid``          latest market_mids YES mid for the ticker
                              (None if unsubscribed / no snapshot).
      - ``mtm_per_contract``  current unrealised $/contract vs entry,
                              marked at live_mid (None if no live mid).
      - ``mtm_usd``           mtm_per_contract × desired_size.
      - ``ttr_days``          time-to-resolve (already stored) — surfaced
                              so "to resolve" is visible per trade.
    """
    with db.cursor() as c:
        c.execute(
            """SELECT ts, market_ticker, station, variable, valid_date,
                      strike_kind, strike_low, strike_high,
                      posterior, market_mid, edge, edge_floor,
                      ensemble_mean, ensemble_stdev, ensemble_n_members,
                      bias_correction, providers, ttr_days,
                      side, quote_price, desired_size, confidence,
                      le_adjustment, forecast_age_hours
                 FROM weather_forecasts
                WHERE mode = ?
                ORDER BY ts DESC
                LIMIT ?""",
            (mode, int(limit)),
        )
        rows = [dict(r) for r in c.fetchall()]
        # Latest live YES mid per ticker (single query for the page).
        tickers = sorted({r["market_ticker"] for r in rows})
        live_mids: dict[str, float] = {}
        if tickers:
            placeholders = ",".join("?" for _ in tickers)
            c.execute(
                f"""SELECT market_ticker, mid FROM market_mids
                     WHERE market_ticker IN ({placeholders})
                       AND ts = (SELECT MAX(ts) FROM market_mids m2
                                  WHERE m2.market_ticker =
                                        market_mids.market_ticker)""",
                tickers,
            )
            for mr in c.fetchall():
                try:
                    live_mids[mr["market_ticker"]] = float(mr["mid"])
                except (TypeError, ValueError):
                    pass

    for r in rows:
        post = _as_float(r.get("posterior"))
        qp = _as_float(r.get("quote_price"))
        side = r.get("side")
        qty = r.get("desired_size")
        ttr = _as_float(r.get("ttr_days"))
        # Per-contract expected value on the trade side.
        ev_pc = None
        if post is not None and qp is not None and side in ("yes", "no"):
            win_prob = post if side == "yes" else (1.0 - post)
            ev_pc = win_prob - qp
        r["ev_per_contract"] = round(ev_pc, 4) if ev_pc is not None else None
        r["expected_ev_usd"] = (
            round(ev_pc * qty, 2)
            if ev_pc is not None and qty is not None else None
        )
        # Annualized return on locked capital (TTR floored at 1 day).
        if ev_pc is not None and qp not in (None, 0.0):
            days = max(ttr if ttr is not None else 1.0, 1.0)
            r["annualized_ev_pct"] = round((ev_pc / qp) * (365.0 / days) * 100.0, 1)
        else:
            r["annualized_ev_pct"] = None
        # Live MTM marked at the current YES mid.
        lm = live_mids.get(r["market_ticker"])
        r["live_mid"] = round(lm, 4) if lm is not None else None
        mtm_pc = None
        if lm is not None and qp is not None and side in ("yes", "no"):
            cur_val = lm if side == "yes" else (1.0 - lm)
            mtm_pc = cur_val - qp
        r["mtm_per_contract"] = round(mtm_pc, 4) if mtm_pc is not None else None
        r["mtm_usd"] = (
            round(mtm_pc * qty, 2)
            if mtm_pc is not None and qty is not None else None
        )
    return rows


def weather_calibration_summary(
    *, mode: str = "paper",
) -> dict:
    """Posterior calibration vs realised outcome — one of the load-
    bearing diagnostic metrics for weather_ensemble.

    Buckets emissions by posterior decile and reports the realised
    YES rate within each bucket. A well-calibrated ensemble produces
    a 1:1 diagonal (posterior 0.7 → 70% of those markets settle YES).
    """
    with db.cursor() as c:
        # Audit-56: ONE posterior observation per settled ticker (the
        # latest emission), NOT a fills cartesian join. The prior query
        # JOINed fills on ticker, multiplying each posterior by the
        # number of fills on that market — the same phantom-multiplication
        # bug audit-55c fixed in weather_per_station_breakdown. Calibration
        # is an ensemble property (posterior-vs-outcome per emitted
        # market), independent of how many maker quotes filled.
        c.execute(
            """SELECT wf.posterior,
                      (mr.settlement_value_cents / 100.0) AS settlement_value
                 FROM weather_forecasts wf
                 JOIN market_resolutions mr
                   ON mr.market_ticker = wf.market_ticker
                WHERE wf.mode = ?
                  AND mr.settlement_value_cents IS NOT NULL
                  AND wf.rowid = (
                        SELECT MAX(w2.rowid) FROM weather_forecasts w2
                         WHERE w2.market_ticker = wf.market_ticker
                           AND w2.mode = wf.mode
                  )""",
            (mode,),
        )
        rows = c.fetchall()
    if not rows:
        return {"buckets": [], "n_total": 0}
    buckets: dict[int, dict] = {i: {"n": 0, "wins": 0} for i in range(10)}
    for r in rows:
        try:
            p = float(r["posterior"])
            sv = float(r["settlement_value"])
        except (TypeError, ValueError):
            continue
        idx = min(9, max(0, int(p * 10)))
        buckets[idx]["n"] += 1
        if sv >= 0.5:
            buckets[idx]["wins"] += 1
    out_buckets = []
    for i in range(10):
        b = buckets[i]
        if b["n"] > 0:
            out_buckets.append({
                "bucket": f"{i*10}-{(i+1)*10}%",
                "n": b["n"],
                "actual_yes_rate": round(b["wins"] / b["n"], 3),
                "predicted_mid": round((i + 0.5) / 10.0, 3),
            })
    return {"buckets": out_buckets, "n_total": len(rows)}


def weather_cache_status() -> dict:
    """Inspect ``data_cache/weather/`` to report on prefetcher health.

    Returns:
      n_files: int
      n_stations: int (unique stations in cache)
      oldest_file_age_hours: float
      newest_file_age_hours: float
    """
    from pathlib import Path
    from src.data.ensemble_forecast import DEFAULT_CACHE_ROOT
    root: Path = DEFAULT_CACHE_ROOT
    if not root.exists():
        return {
            "n_files": 0, "n_stations": 0,
            "oldest_file_age_hours": None,
            "newest_file_age_hours": None,
            "root": str(root),
        }
    all_json = [f for f in root.glob("*.json") if f.name != "station_bias.json"]
    # Audit-52: separate FORECAST files (<STATION>_<DATE>_<VAR>.json) from
    # OBSERVATION files (obs_<STATION>_<DATE>_<VAR>.json — T+0 nowcast).
    files = [f for f in all_json if not f.name.startswith("obs_")]
    obs_files = [f for f in all_json if f.name.startswith("obs_")]
    if not files and not obs_files:
        return {
            "n_files": 0, "n_stations": 0,
            "oldest_file_age_hours": None,
            "newest_file_age_hours": None,
            "n_obs_files": 0, "obs_newest_age_hours": None,
            "root": str(root),
        }
    import time as _t
    now = _t.time()
    stations: set[str] = set()
    ages = []
    for f in files:
        # Filenames are <STATION>_<DATE>_<VAR>.json
        try:
            stations.add(f.stem.split("_", 1)[0])
        except IndexError:
            pass
        try:
            ages.append((now - f.stat().st_mtime) / 3600.0)
        except OSError:
            pass
    obs_ages = []
    for f in obs_files:
        try:
            obs_ages.append((now - f.stat().st_mtime) / 3600.0)
        except OSError:
            pass
    return {
        "n_files": len(files),
        "n_stations": len(stations),
        "oldest_file_age_hours": round(max(ages), 1) if ages else None,
        "newest_file_age_hours": round(min(ages), 1) if ages else None,
        "n_obs_files": len(obs_files),
        "obs_newest_age_hours": round(min(obs_ages), 1) if obs_ages else None,
        "stations": sorted(stations),
        "root": str(root),
    }


# ---- Sports model: premise validation + adverse selection (audit-67-followup) --
#
# The audit-67-followup decision (notes/sharp_sports_universe_audit_2026-06-06.md
# §4.6): "Premise validation FIRST, fills second — read `sports_fair_odds`: is our
# de-vigged fair value actually PREDICTIVE of settlement (calibration)? If the
# sharp consensus doesn't predict Kalshi settlement, the whole thesis is void —
# check this BEFORE reading any CLV." These functions are that read.


def sports_premise_validation(days: Optional[int] = None) -> dict:
    """Is the de-vigged sharp fair value (sports_fair_odds.fair_p_yes) actually
    predictive of Kalshi settlement — and does it BEAT the market mid?

    The strategy's whole thesis (P3: trust the sharp de-vig as fair value) is
    only sound if the sharp consensus is a MORE accurate predictor of settlement
    than the Kalshi market price. We measure that with the Brier score:
      • Brier(fair) = mean( (fair_p_yes − outcome)^2 )   — sharp consensus error
      • Brier(mid)  = mean( (market_mid − outcome)^2 )   — market error
    If Brier(fair) < Brier(mid) the sharp line is the better forecast → there is
    a real mispricing to harvest. If they're equal, the market already tracks the
    sharp line (the "liquid head is efficient" worry) and the clean universe is
    too efficient to pay. This is the gating read; CLV is downstream of it.

    Uses the EARLIEST (pre-game) snapshot per resolved ticker — see the
    contamination note below. Returns a small JSON-friendly dict.
    n_settled==0 → still accruing (games haven't resolved).

    audit-67-followup-10 CONTAMINATION FIX: this previously joined MAX(as_of)
    (the LATEST snapshot per ticker). But the prefetcher keeps writing
    snapshots into the live game, so the latest snapshot's `market_mid` is the
    in-play / near-resolved price (~0.96/0.04), while `fair_p_yes` is the
    honest, flat pre-game sharp line (~0.53). Scoring the pre-game sharp
    forecast against a post-outcome mid made the market "win" almost always
    (a spurious MARKET_EFFICIENT verdict). The premise question is strictly a
    PRE-GAME one — does the pre-game sharp consensus predict the outcome better
    than the pre-game market — so we take fair AND mid from the SAME earliest
    (pre-game) snapshot. (A future refinement: pin to the last snapshot before
    the odds event's `commence` once that's stored on sports_fair_odds; MIN is
    a clean, schema-stable proxy because the first capture of an upcoming game
    is always pre-game.)"""
    where = ""
    params: list = []
    if days is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat()
        where = "AND s.as_of >= ?"
        params.append(cutoff)
    # EARLIEST (pre-game) snapshot per ticker — fair AND mid from the same
    # consistent, uncontaminated pre-game as_of.
    sql = f"""
        SELECT s.market_ticker, s.league, s.fair_p_yes, s.market_mid,
               s.n_books, s.sharp_used, r.market_result
        FROM sports_fair_odds s
        JOIN market_resolutions r ON s.market_ticker = r.market_ticker
        JOIN (
            SELECT market_ticker, MIN(as_of) AS pregame_as_of
            FROM sports_fair_odds GROUP BY market_ticker
        ) pregame
          ON s.market_ticker = pregame.market_ticker AND s.as_of = pregame.pregame_as_of
        WHERE r.market_result IN ('yes', 'no') {where}
    """
    try:
        with db.cursor() as c:
            c.execute(sql, params)
            rows = c.fetchall()
    except Exception:
        rows = []

    per_league: dict[str, dict] = defaultdict(
        lambda: {"n": 0, "sse_fair": 0.0, "sse_mid": 0.0, "fair_better": 0})
    n = 0
    sse_fair = sse_mid = 0.0
    fair_better = 0
    sum_signed = 0.0  # mean(fair − outcome): >0 = fair over-predicts YES
    for r in rows:
        fair = _as_float(r["fair_p_yes"])
        mid = _as_float(r["market_mid"])
        if fair is None or mid is None:
            continue
        outcome = 1.0 if r["market_result"] == "yes" else 0.0
        ef = (fair - outcome) ** 2
        em = (mid - outcome) ** 2
        n += 1
        sse_fair += ef
        sse_mid += em
        sum_signed += (fair - outcome)
        better = ef < em
        if better:
            fair_better += 1
        lg = r["league"] or "?"
        pl = per_league[lg]
        pl["n"] += 1
        pl["sse_fair"] += ef
        pl["sse_mid"] += em
        pl["fair_better"] += 1 if better else 0

    brier_fair = round(sse_fair / n, 4) if n else None
    brier_mid = round(sse_mid / n, 4) if n else None
    leagues = []
    for lg, pl in sorted(per_league.items()):
        ln = pl["n"]
        leagues.append({
            "league": lg, "n": ln,
            "brier_fair": round(pl["sse_fair"] / ln, 4) if ln else None,
            "brier_mid": round(pl["sse_mid"] / ln, 4) if ln else None,
            "fair_better_pct": round(100.0 * pl["fair_better"] / ln, 1) if ln else None,
        })
    # Verdict: the sharp line must be a better forecast than the market for the
    # thesis to hold. Require a real sample before claiming either way.
    if n < 20:
        verdict = "ACCRUING"
    elif brier_fair is not None and brier_mid is not None and brier_fair < brier_mid:
        verdict = "SHARP_BEATS_MARKET"
    else:
        verdict = "MARKET_EFFICIENT"
    return {
        "n_settled": n,
        "brier_fair": brier_fair,
        "brier_mid": brier_mid,
        "fair_minus_mid_brier": (
            round(brier_fair - brier_mid, 4)
            if brier_fair is not None and brier_mid is not None else None),
        "fair_better_pct": round(100.0 * fair_better / n, 1) if n else None,
        "mean_fair_calibration": round(sum_signed / n, 4) if n else None,
        "per_league": leagues,
        "verdict": verdict,
    }


def sports_premise_accrual() -> dict:
    """Current accrual state of the premise data — how much sharp-vs-market
    evidence has been logged, and how much has resolved. Cheap status read."""
    try:
        with db.cursor() as c:
            c.execute(
                "SELECT COUNT(*) AS n, COUNT(DISTINCT market_ticker) AS m, "
                "COUNT(DISTINCT league) AS lg, MIN(as_of) AS first, MAX(as_of) AS last "
                "FROM sports_fair_odds")
            row = c.fetchone()
            c.execute(
                "SELECT COUNT(DISTINCT s.market_ticker) AS r FROM sports_fair_odds s "
                "JOIN market_resolutions rr ON s.market_ticker = rr.market_ticker "
                "WHERE rr.market_result IN ('yes','no')")
            resolved = c.fetchone()["r"]
    except Exception:
        return {"snapshots": 0, "markets": 0, "leagues": 0, "resolved": 0,
                "first": None, "last": None}
    return {
        "snapshots": row["n"] or 0,
        "markets": row["m"] or 0,
        "leagues": row["lg"] or 0,
        "resolved": resolved or 0,
        "first": row["first"],
        "last": row["last"],
    }


def sports_model_adverse_selection(days: Optional[int] = None,
                                   horizon_minutes: int = 5) -> dict:
    """Paper-aware adverse-selection proxy for sports_model fills.

    The live RiskManager adverse tracker DELIBERATELY excludes simulated/paper
    fills (risk_manager.record_fill, audit-30 P13) so paper dynamics never
    pollute the live widen_spread signal. sports_model is paper, so it needs its
    own diagnostic. We reconstruct the same measure — (fill_price − mid a few
    minutes later), signed so POSITIVE = the mid moved AGAINST our fill (we got
    picked off) — from the append-only `price_history` table (audit-66e).

    A persistently positive mean is the maker's core enemy: fills clustering just
    before the line moves against us. It is the signal that the pre-game TTC
    floor (or the EDGE_FLOOR) needs to widen. n==0 → no sports fills yet."""
    where = ""
    params: list = []
    if days is not None:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(days))).isoformat()
        where = "AND f.ts >= ?"
        params.append(cutoff)
    sql = f"""
        SELECT f.market_ticker, f.side, f.fill_price, f.ts
        FROM fills f
        WHERE f.module_id = 'sports_model' {where}
        ORDER BY f.ts
    """
    try:
        with db.cursor() as c:
            c.execute(sql, params)
            fills = c.fetchall()
    except sqlite3.Error:
        logger.warning("sports_model_adverse_selection query failed", exc_info=True)
        fills = []
    realised: list[float] = []
    n_no_mid = 0
    for f in fills:
        fp = _as_float(f["fill_price"])
        if fp is None or not f["ts"]:
            continue
        try:
            ft = datetime.fromisoformat(f["ts"])
        except (TypeError, ValueError):
            continue
        target = (ft + timedelta(minutes=horizon_minutes)).isoformat()
        # First mid at/after fill+horizon for this ticker.
        try:
            with db.cursor() as c2:
                c2.execute(
                    "SELECT mid FROM price_history WHERE market_ticker = ? "
                    "AND ts >= ? ORDER BY ts LIMIT 1",
                    (f["market_ticker"], target))
                mrow = c2.fetchone()
        except Exception:
            mrow = None
        mid = _as_float(mrow["mid"]) if mrow else None
        if mid is None:
            n_no_mid += 1
            continue
        # Same sign convention as AdverseSelectionTracker.settle_realised.
        adv = (fp - mid) if f["side"] == "yes" else (mid - fp)
        realised.append(adv)
    n = len(realised)
    mean_adv = round(sum(realised) / n, 4) if n else None
    return {
        "n_fills": len(fills),
        "n_measured": n,
        "n_no_mid": n_no_mid,
        "mean_adverse_per_contract": mean_adv,
        "interpretation": (
            "no sports fills yet" if not fills
            else "POSITIVE = picked off (widen gates)" if (mean_adv or 0) > 0.005
            else "benign" if mean_adv is not None else "no mid history to measure"),
    }


__all__ = [
    "sports_premise_validation",
    "sports_premise_accrual",
    "sports_model_adverse_selection",
    "flb_band_breakdown",
    "category_breakdown",
    "fee_type_breakdown",
    "ttc_bucket_breakdown",
    "clv_summary",
    "clv_vs_closing_line_summary",  # back-compat alias for clv_summary
    "lip_net_edge_summary",
    "per_module_risk_metrics",
    "universe_scan_summary",
    # Audit-50.2 weather drilldown.
    "weather_forward_test_progress",
    "weather_per_station_breakdown",
    "weather_recent_emissions",
    "weather_calibration_summary",
    "weather_cache_status",
]
