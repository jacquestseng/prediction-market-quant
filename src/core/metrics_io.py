"""Pull fills (live or backtest) from the SQLite DB into a DataFrame
for metrics.compute_metrics().

Kept thin: the math layer in src/core/metrics.py is pure. Anything that
touches SQL lives here.

Settlement enrichment is via LEFT JOIN against `market_resolutions` —
the table is populated by `src/core/settlements.py` (REST + WS paths).
A fill on an unsettled market gets NA settlement fields and contributes
zero to hit_rate / Sortino / ann-return-on-locked-capital metrics, per
notes/metrics_decision.md.

NO-leg fills: the DB stores `fill_price` in YES-leg dollars (the
execution layer converts at the wire boundary). For metric purposes we
flip the settlement_price for `side=='no'` fills:
    settlement_price_yes  = settlement_price_yes  for YES-side
    settlement_price_yes  = 1 - settlement_price_yes for NO-side
This keeps `_per_fill_pnl` simple — it always treats fill_price and
settlement_price in the same dollar space.

Per session-4 plan A.3 / A.6.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

import pandas as pd

from src.core.db import cursor


def _settlement_price_for(
    market_result: Optional[str],
    settlement_value_cents: Optional[float],
    fill_price: float,
) -> Optional[float]:
    """Map (market_result, value, fill_price) → YES-leg settlement price.

    Per the session-4 plan A.3 derivation table:
      'yes'    -> 1.0  (or value/100 when a synthetic row stores divergent cents)
      'no'     -> 0.0  (same caveat)
      'scalar' -> value / 100
      'void'   -> fill_price (refund — net P&L = -fee)
      None     -> None (unsettled)
    """
    if market_result is None or pd.isna(market_result):
        return None
    r = str(market_result).lower()
    if r in ("yes", "no"):
        canonical = 1.0 if r == "yes" else 0.0
        # Audit-73: paper_autoclose synthesizes resolutions valued at the
        # LAST MID (e.g. result='yes', cents=86). pnl.py / db_rollup use
        # the cents verbatim, so honour divergent cents here too or the
        # two P&L paths disagree on those rows. Real Kalshi binaries
        # always settle 0/100 → byte-identical for every real row.
        if settlement_value_cents is not None and not pd.isna(settlement_value_cents):
            cents_price = float(settlement_value_cents) / 100.0
            if abs(cents_price - canonical) > 1e-9:
                return cents_price
        return canonical
    if r == "scalar":
        if settlement_value_cents is None or pd.isna(settlement_value_cents):
            # Audit P1-15: scalar with NULL value is a delayed
            # ingestion case (Kalshi sometimes posts the result before
            # the value lands). Log once per call so a stuck row
            # doesn't silently drop the fill from metrics forever.
            # `_settlement_price_for` runs per-row so this could be
            # noisy — caller should aggregate before logging in
            # production. Here we just return None.
            return None
        return float(settlement_value_cents) / 100.0
    if r == "void":
        return float(fill_price)
    return None


def _enrich_with_settlement(df: pd.DataFrame) -> pd.DataFrame:
    """Compute settlement_price (YES-leg, NO-side flipped) and
    settlement_ts on the joined DataFrame.

    Audit P1-1 fix: VOID resolutions must produce P&L = -fee for
    every fill. The formula is `cost + payout - fee` where
    cost = sign × qty × fill_price (axis-as-traded) and
    payout = -sign × qty × settlement_price (must be same axis as
    cost). Pre-fix the flip for NO-side made void on a NO fill yield
    settlement = 1-fill_price → P&L = qty × (1 - 2 × fill_price) - fee
    instead of the correct -fee. Fix: do not flip when void.
    """
    if df.empty:
        return df
    sp = df.apply(
        lambda r: _settlement_price_for(
            r.get("market_result"),
            r.get("settlement_value_cents"),
            float(r["fill_price"]),
        ),
        axis=1,
    )
    # Flip for NO-side fills so the math layer can stay in one dollar
    # space — EXCEPT for void, where the settlement_price is already
    # set to the side's fill_price (refund) and flipping would corrupt
    # the void-refund math.
    is_no_side = df["side"] == "no"
    is_void = df["market_result"].astype(str).str.lower() == "void"
    needs_flip = is_no_side & ~is_void
    flipped = sp.where(~needs_flip, sp.apply(lambda x: None if x is None else 1.0 - x))
    df["settlement_price"] = flipped
    df["settlement_ts"] = pd.to_datetime(df["settled_ts"], utc=True, errors="coerce")
    # Drop the working columns so downstream math doesn't see them.
    df = df.drop(columns=["market_result", "settlement_value_cents", "settled_ts"])
    return df


def fills_dataframe(
    *,
    mode: Optional[str] = None,
    module_id: Optional[str] = None,
    since: Optional[datetime] = None,
    backtest_id: Optional[str] = None,
) -> pd.DataFrame:
    """Return fills (live or backtest) as a DataFrame with the columns
    metrics.compute_metrics expects: ts, action, side, qty, fill_price,
    fee, settlement_price, settlement_ts.

    All filters are AND-combined. If `backtest_id` is set, reads from
    `backtest_fills`; otherwise reads from `fills`.
    """
    if backtest_id is not None:
        sql = """
            SELECT bf.ts, NULL AS mode, bf.module_id, bf.market_ticker,
                   bf.side, bf.action, bf.qty, bf.fill_price, bf.fee,
                   1 AS simulated, NULL AS client_order_id,
                   NULL AS kalshi_order_id,
                   bf.fee_type, bf.fee_model_version,
                   r.market_result, r.settlement_value_cents, r.settled_ts
              FROM backtest_fills bf
              LEFT JOIN market_resolutions r ON r.market_ticker = bf.market_ticker
             WHERE bf.backtest_id = ?
        """
        params: list = [backtest_id]
        if module_id is not None:
            sql += " AND bf.module_id = ?"
            params.append(module_id)
        if since is not None:
            sql += " AND bf.ts >= ?"
            params.append(since.isoformat())
        sql += " ORDER BY bf.ts ASC"
    else:
        sql = """
            SELECT f.ts, f.mode, f.module_id, f.market_ticker, f.side, f.action,
                   f.qty, f.fill_price, f.fee, f.simulated, f.client_order_id,
                   f.kalshi_order_id, f.fee_type, f.fee_model_version,
                   r.market_result, r.settlement_value_cents, r.settled_ts
              FROM fills f
              LEFT JOIN market_resolutions r ON r.market_ticker = f.market_ticker
             WHERE 1=1
        """
        params = []
        if mode is not None:
            sql += " AND f.mode = ?"
            params.append(mode)
        if module_id is not None:
            sql += " AND f.module_id = ?"
            params.append(module_id)
        if since is not None:
            sql += " AND f.ts >= ?"
            params.append(since.isoformat())
        sql += " ORDER BY f.ts ASC"
    with cursor() as c:
        c.execute(sql, params)
        rows = c.fetchall()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame([dict(r) for r in rows])
    df["qty"] = df["qty"].astype(float)
    df["fill_price"] = df["fill_price"].astype(float)
    df["fee"] = df["fee"].astype(float)
    return _enrich_with_settlement(df)


def restrict_to_health_universe(df, module_id: Optional[str]):
    """Restrict a fills DataFrame to the universe a strategy CURRENTLY
    trades, for its risk-adjusted HEALTH metrics only (audit-66j D2).

    For ``flb_residual`` this drops every fill outside the current
    allowlisted universe (``is_allowed_series and not is_excluded_series``),
    so the per-module Sortino / Sharpe / hit-rate / ann-return / max-DD the
    operator sees on STATE.md, the dashboard, and the daily/weekly reports
    reflect the universe FLB trades TODAY — not the now-excluded audit-58/61
    leak-market history (which is what produced the alarming −110974% ann-ret
    and −3.02 Sortino artifacts on a strategy that is +$63 / 89% on its real
    universe). Same scope as the audit-64 forward-test gate and the audit-66j
    kill criteria, so all three health surfaces agree.

    NO-OP for every other module (returns ``df`` unchanged) and for an empty
    / column-less frame. This is a HEALTH-metric filter ONLY — money / equity
    surfaces (realised P&L, the equity curve, /positions, the report P&L
    rollups) read full history via ``src.core.pnl.realised_pnl_per_fill`` and
    must NOT call this, so real-money totals stay honest.
    """
    if module_id != "flb_residual":
        return df
    if df is None or len(df) == 0 or "market_ticker" not in getattr(df, "columns", []):
        return df
    from src.strategies.flb_config import is_allowed_series, is_excluded_series

    def _allowed(t) -> bool:
        return bool(t) and is_allowed_series(t) and not is_excluded_series(t)

    return df[df["market_ticker"].apply(_allowed)]


__all__ = ["fills_dataframe", "restrict_to_health_universe"]
