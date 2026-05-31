"""Canonical settlement-aware realised P&L (audit-56c).

Single source of truth for "what did this fill realise once its market
settled". Before this module the same arithmetic was reimplemented in at
least three places — db_rollup._realised_pnl (Decimal), the dashboard's
shared._daily_pnl_rows_filtered (inline float), and metrics._per_fill_pnl
(pandas) — which risked the operator's dashboard silently disagreeing
with the kill-criteria auto-disable if one copy drifted (the audit-46
"decided against wrong data" class). db_rollup and the dashboard now both
call ``realised_pnl_per_fill`` here; metrics keeps its vectorised pandas
form (perf on large backtests) but is pinned to this by an equivalence
test (tests/test_pnl_consolidation.py).

Convention (YES-equivalent, matches positions.py / metrics_io):
  leg_payout_$ = settlement_value_cents/100        for a YES-side fill
               = 1 - settlement_value_cents/100    for a NO-side fill
  sign         = -1 if action == 'buy' else +1
  pnl          = sign·qty·fill_price  (cash at fill, signed)
               + (-sign)·qty·leg_payout  (terminal cash, signed)
               - fee
"""
from __future__ import annotations

from decimal import Decimal


def leg_payout_dollars(*, side: str, settlement_value_cents: int) -> Decimal:
    """Per-contract terminal payout on the fill's own side, in dollars."""
    settle_yes = Decimal(settlement_value_cents) / Decimal(100)
    return settle_yes if side == "yes" else (Decimal(1) - settle_yes)


def realised_pnl_per_fill(
    *,
    action: str,
    side: str,
    qty: int,
    fill_price: Decimal,
    fee: Decimal,
    settlement_value_cents: int,
) -> Decimal:
    """Settlement-aware realised P&L for one fill, in dollars, quantised
    to the cent.

    Verified equivalence against metrics._per_fill_pnl:
      buy YES  @ 0.50 × 10, settles YES → +$5 - fee
      buy NO   @ 0.40 × 10, settles NO  → +$6 - fee
      sell YES @ 0.60 × 10, settles YES → -$4 - fee

    ASSUMES a real (non-void) binary resolution: ``settlement_value_cents``
    is the YES leg's terminal payout in cents (0 or 100 for a settled
    binary). VOID handling lives in metrics_io._settlement_price_for
    (which refunds at fill_price → P&L = -fee); db_rollup and the dashboard
    only call this for rows with a non-NULL settlement_value_cents and a
    non-NULL market_result. A genuine void that posts cents=0 would be
    priced here as a loss, not a refund — acceptable because Kalshi voids
    are rare on FLB favourites and this errs conservative for risk. If void
    volume ever matters, thread market_result through and branch here.
    """
    leg_payout = leg_payout_dollars(
        side=side, settlement_value_cents=settlement_value_cents
    )
    sign = Decimal(-1) if action == "buy" else Decimal(1)
    qty_d = Decimal(qty)
    cost = sign * qty_d * Decimal(fill_price)
    payout = -sign * qty_d * leg_payout
    return (cost + payout - Decimal(fee)).quantize(Decimal("0.01"))
