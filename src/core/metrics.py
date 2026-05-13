"""Performance metrics suite.

The decision register and rationale live in
notes/metrics_decision.md. This module is the implementation; reports,
notebooks, and the dashboard all consume from here.

The primary metric for kill-criteria and capital-allocation decisions
is **time-weighted Sortino**. Sharpe is reported alongside for
industry-convention comparability. `ann_return_on_locked_capital_pct`
is the pmq-specific capital-efficiency measure on prediction markets.

DESIGN CHOICE (not from research): pure-function calculators on a
pandas DataFrame. No DB coupling — tests pass a fixture frame and
compare. The DAO wrapper that pulls fills out of SQLite lives in
src/core/metrics_io.py (separate file kept thin) so the math layer
stays pure.

References:
- notes/metrics_decision.md (full reasoning + choices)
- notes/kalshi_flb_deep_audit.md (CLV, adverse-selection origins)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional

import pandas as pd


# Trading days per year for annualization. Kalshi runs 24/7, but using
# 252 (US-equity convention) keeps Sharpe / Sortino comparable to other
# books. We document this explicitly so it's not buried in math.
ANNUALIZATION_FACTOR = 252


@dataclass(frozen=True)
class MetricResult:
    """Full metric suite for one (module_id × period) slice.

    All dollar amounts in float USD. All ratios annualized."""

    module_id: str
    period_start: str
    period_end: str
    n_fills: int
    n_settled: int
    total_pnl_dollars: float
    total_fees_dollars: float

    # Win-rate
    hit_rate: Optional[float]
    profit_factor: Optional[float]

    # Time-weighted ratios on daily P&L
    sharpe_annualized: Optional[float]
    sortino_annualized: Optional[float]
    calmar_annualized: Optional[float]

    # Drawdown
    max_drawdown_dollars: float
    max_drawdown_pct_of_bankroll: Optional[float]

    # Capital efficiency
    ann_return_on_locked_capital_pct: Optional[float]
    mean_holding_days: Optional[float]
    mean_capital_deployed_dollars: Optional[float]

    # Maker quality
    # Audit-23.10: `mean_clv_pct` was declared, never populated, never
    # displayed — dead field. Removed. CLV lives at the dashboard layer
    # via _clv_summary (FLB only) and at the runner layer via
    # _forward_test_summary (per-module dispatch). The maker-equivalent
    # is _maker_forward_test_summary's `avg_realised_only_per_ct` and
    # `avg_with_rebate_per_ct`.
    mean_adverse_selection_dollars: Optional[float]

    # LIP
    lip_realized_dollars: Optional[float] = None
    lip_predicted_dollars: Optional[float] = None

    n_daily_obs: int = 0
    note: str = ""


# ---- Daily P&L series ------------------------------------------------------


def _daily_pnl_series(fills: pd.DataFrame, *, bankroll_usd: float = 1000.0) -> pd.Series:
    """Build a daily realised-P&L series from a fills DataFrame.

    Session-19 fix: pre-fix this method split each fill's entry vs
    settlement cashflows across two days (BUY → -cash on entry day,
    +cash on settle day). On a maker-only strategy that opens many
    positions on day N and settles them on day N+1, the entry day
    looked like a $-100 loss and the settle day looked like a +$130
    win, even though the actual P&L was +$30. This produced wildly
    negative Sortino on healthy strategies (94% hit rate, real
    settled gains, but Sortino -6.89 because day-1 cash outflow
    looked like a loss).

    Now: realised P&L for each settled fill lands ENTIRELY on the
    settlement day, computed as `qty × (settle_price − entry_price) ×
    sign − fee`, where sign=+1 for BUY and -1 for SELL. Open
    (unsettled) fills contribute zero to the daily series — they
    surface in `unrealised_pnl_usd` from the positions module instead.

    This matches institutional accounting (realised P&L on settle
    date) and removes the entry/settle timing distortion.

    Required columns: ts, action, side, qty, fill_price, fee.
    Optional columns: settlement_price (None if open),
    settlement_ts (None if open).

    Returns: pd.Series indexed by date (UTC), values in USD.
    """
    if fills.empty:
        return pd.Series(dtype=float)

    fills = fills.copy()
    fills["ts"] = pd.to_datetime(fills["ts"], utc=True)
    if "settlement_ts" in fills.columns:
        fills["settlement_ts"] = pd.to_datetime(fills["settlement_ts"], utc=True, errors="coerce")
    else:
        fills["settlement_ts"] = pd.NaT

    daily: dict[date, float] = {}

    for _, row in fills.iterrows():
        settle_price = row.get("settlement_price")
        settle_ts = row.get("settlement_ts")
        if pd.isna(settle_price) or pd.isna(settle_ts):
            # Unsettled — no realised P&L to attribute.
            continue
        qty = float(row["qty"])
        price = float(row["fill_price"])
        fee = float(row["fee"]) if "fee" in fills.columns else 0.0
        action = row["action"]
        sp = float(settle_price)
        # P&L on YES side: BUY YES @ p, settles at sp → (sp − p)·qty.
        # SELL YES @ p (short), settles at sp → (p − sp)·qty.
        # NO side: settlement_price already converted to YES-equivalent
        # at the IO boundary in metrics_io.fills_dataframe (NO settles
        # at 1−yes_settle), so a NO BUY/SELL still uses YES-axis math.
        sign = +1.0 if action == "buy" else -1.0
        realised = sign * qty * (sp - price) - fee
        settle_day = settle_ts.date()
        daily[settle_day] = daily.get(settle_day, 0.0) + realised

    return pd.Series(daily).sort_index()


# ---- Metric calculators ---------------------------------------------------


def _sharpe(daily_pnl: pd.Series) -> Optional[float]:
    if len(daily_pnl) < 2:
        return None
    mean = daily_pnl.mean()
    std = daily_pnl.std(ddof=1)
    if std == 0 or pd.isna(std):
        return None
    return float((mean / std) * math.sqrt(ANNUALIZATION_FACTOR))


def _sortino(daily_pnl: pd.Series) -> Optional[float]:
    """Canonical Sortino: mean / downside_deviation, where the
    deviation is the lower-partial-moment about ZERO (not about the
    mean of negatives). Audit P1-2: pre-fix this used
    pandas.Series.std() over negative-only values, which computes
    stdev about the mean of THOSE values — different from the canonical
    formula. The kill-criterion in kill_criteria._weekly_sortinos
    uses the canonical version, so the dashboard Sortino didn't match
    the kill-criterion Sortino: kill could fire while dashboard
    showed acceptable, or vice versa.

    Single source of truth: this function and _weekly_sortinos must
    produce identical numbers on the same series. See
    notes/metrics_decision.md.
    """
    if len(daily_pnl) < 2:
        return None
    mean = float(daily_pnl.mean())
    downside_vals = [float(v) for v in daily_pnl if v < 0]
    if not downside_vals:
        # No down days yet — Sortino undefined at small N.
        return None
    # Lower-partial-moment about zero: RMS of negative-only days.
    dvar = sum(v * v for v in downside_vals) / len(downside_vals)
    dstd = math.sqrt(dvar)
    if dstd == 0:
        return None
    return float((mean / dstd) * math.sqrt(ANNUALIZATION_FACTOR))


def _max_drawdown(daily_pnl: pd.Series) -> float:
    if daily_pnl.empty:
        return 0.0
    cum = daily_pnl.cumsum()
    peak = cum.cummax()
    dd = peak - cum
    return float(dd.max())


def _calmar(daily_pnl: pd.Series, max_dd: float) -> Optional[float]:
    if max_dd <= 0 or daily_pnl.empty:
        return None
    days = (daily_pnl.index[-1] - daily_pnl.index[0]).days
    if days <= 0:
        return None
    total = float(daily_pnl.sum())
    cagr_dollars = total * (365.0 / days)
    return cagr_dollars / max_dd


def _hit_rate(fills: pd.DataFrame) -> Optional[float]:
    if "settlement_price" not in fills.columns:
        return None
    settled = fills[fills["settlement_price"].notna()]
    if settled.empty:
        return None
    pnl = _per_fill_pnl(settled)
    if len(pnl) == 0:
        return None
    return float((pnl > 0).sum() / len(pnl))


def _profit_factor(fills: pd.DataFrame) -> Optional[float]:
    if "settlement_price" not in fills.columns:
        return None
    settled = fills[fills["settlement_price"].notna()]
    if settled.empty:
        return None
    pnl = _per_fill_pnl(settled)
    wins = pnl[pnl > 0].sum()
    losses = -pnl[pnl < 0].sum()
    if losses == 0:
        return None
    return float(wins / losses)


def _per_fill_pnl(fills: pd.DataFrame) -> pd.Series:
    """Realized P&L per fill (only settled rows)."""
    if fills.empty:
        return pd.Series(dtype=float)
    qty = fills["qty"].astype(float)
    price = fills["fill_price"].astype(float)
    fee = fills["fee"].astype(float) if "fee" in fills.columns else 0.0
    settle = fills["settlement_price"].astype(float)
    sign = fills["action"].map({"buy": -1.0, "sell": 1.0}).astype(float)
    cost = sign * qty * price
    payout = -sign * qty * settle
    return cost + payout - fee


def _ann_return_on_locked_capital(
    fills: pd.DataFrame, *, bankroll_usd: float
) -> tuple[Optional[float], Optional[float], Optional[float]]:
    """Return (ann_return_pct, mean_holding_days, avg_capital_locked).

    Audit-2.1 fix — integrated dollar-days formula:

      capital_dollar_days = sum_i (cost_i × holding_days_i)
      window_days         = max(settlement_ts) − min(fill_ts), in days
      avg_capital_locked  = capital_dollar_days / window_days
      ann_pnl             = total_pnl × (365 / window_days)
      ann_return_pct      = (ann_pnl / avg_capital_locked) × 100

    Why this is right and the old formula was wrong:
    The previous code divided by ``mean(cost_per_fill)`` which is the
    average size of one fill, NOT the average dollars sitting locked
    over the window. With 3 fills of $30 each that hold for 10 days
    inside a 30-day window, the old denominator was $30 (mean cost)
    even though true average locked capital was $30 (one position
    held at any moment). For overlapping concurrent positions the
    discrepancy explodes.

    The integrated form is what 'capital efficiency' means — how
    productive is each dollar-day of risk capital deployed — and it
    matches the FLB kill-criterion floor (1% ann_return_on_locked_cap)
    in CLAUDE.md §I.

    Returns ``mean_holding_days`` for the legacy display (we keep it
    so existing call sites that read tuple position 1 don't break)
    and ``avg_capital_locked`` for the dashboard's $-weighted KPI.
    """
    if "settlement_ts" not in fills.columns or fills.empty:
        return None, None, None
    fills = fills.copy()
    fills["ts"] = pd.to_datetime(fills["ts"], utc=True)
    fills["settlement_ts"] = pd.to_datetime(
        fills["settlement_ts"], utc=True, errors="coerce"
    )
    settled = fills[fills["settlement_ts"].notna() & fills["settlement_price"].notna()]
    if settled.empty:
        return None, None, None
    settled = settled.copy()
    settled["holding_days"] = (
        (settled["settlement_ts"] - settled["ts"]).dt.total_seconds() / 86400.0
    )
    # Floor at 1 hour (1/24) so a sub-day fill still contributes
    # SOME dollar-days. Pre-fix this was floored at 1 full day which
    # over-stated capital-time on fast-settle markets.
    settled["holding_days"] = settled["holding_days"].clip(lower=1.0 / 24.0)
    settled["cost_dollars"] = (
        settled["qty"].astype(float) * settled["fill_price"].astype(float)
    )
    pnl = float(_per_fill_pnl(settled).sum())
    capital_dollar_days = float(
        (settled["cost_dollars"] * settled["holding_days"]).sum()
    )
    window_days = max(
        1.0 / 24.0,
        float(
            (settled["settlement_ts"].max() - settled["ts"].min()).total_seconds()
            / 86400.0
        ),
    )
    if capital_dollar_days <= 0 or window_days <= 0:
        return None, None, None
    avg_capital_locked = capital_dollar_days / window_days
    if avg_capital_locked <= 0:
        return None, None, avg_capital_locked
    ann_pnl = pnl * (365.0 / window_days)
    ann_pct = (ann_pnl / avg_capital_locked) * 100.0
    mean_days = float(settled["holding_days"].mean())
    return ann_pct, mean_days, avg_capital_locked


def compute_metrics(
    fills: pd.DataFrame,
    *,
    module_id: str = "all",
    bankroll_usd: float = 1000.0,
    period_start: Optional[str] = None,
    period_end: Optional[str] = None,
) -> MetricResult:
    """Compute the full metric suite on a fills DataFrame.

    Required columns: ts, action, side, qty, fill_price, fee.
    Optional: settlement_price, settlement_ts (for hit-rate / capital).
    """
    n = len(fills)
    n_settled = (
        int(fills["settlement_price"].notna().sum())
        if "settlement_price" in fills.columns else 0
    )
    fees = (
        float(fills["fee"].astype(float).sum())
        if "fee" in fills.columns and not fills.empty else 0.0
    )

    daily = _daily_pnl_series(fills, bankroll_usd=bankroll_usd)
    sharpe = _sharpe(daily)
    sortino = _sortino(daily)
    max_dd = _max_drawdown(daily)
    dd_pct = (max_dd / bankroll_usd) * 100.0 if bankroll_usd > 0 else None
    calmar = _calmar(daily, max_dd)

    hr = _hit_rate(fills) if not fills.empty else None
    pf = _profit_factor(fills) if not fills.empty else None
    ann_ret, mean_days, mean_cap = (
        _ann_return_on_locked_capital(fills, bankroll_usd=bankroll_usd)
        if not fills.empty else (None, None, None)
    )

    total_pnl = float(daily.sum()) if not daily.empty else 0.0

    return MetricResult(
        module_id=module_id,
        period_start=period_start or "",
        period_end=period_end or "",
        n_fills=n,
        n_settled=n_settled,
        total_pnl_dollars=total_pnl,
        total_fees_dollars=fees,
        hit_rate=hr,
        profit_factor=pf,
        sharpe_annualized=sharpe,
        sortino_annualized=sortino,
        calmar_annualized=calmar,
        max_drawdown_dollars=max_dd,
        max_drawdown_pct_of_bankroll=dd_pct,
        ann_return_on_locked_capital_pct=ann_ret,
        mean_holding_days=mean_days,
        mean_capital_deployed_dollars=mean_cap,
        mean_adverse_selection_dollars=None,
        n_daily_obs=len(daily),
    )


__all__ = [
    "MetricResult",
    "ANNUALIZATION_FACTOR",
    "compute_metrics",
]
