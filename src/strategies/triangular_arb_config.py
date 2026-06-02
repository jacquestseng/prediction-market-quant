"""Triangular-arb tunables. Audit-25; re-tuned audit-28 (2026-05-19).

Detects Σ yes_ask < 1 − threshold on Kalshi event-grouped markets
(≥3 mutually-exclusive outcomes) and emits maker BUY signals on
the cheapest legs. The basket position is +EV when one of the
bought legs wins; the simplex violation is the signal that the
market is under-pricing the enumerated outcomes in aggregate.

This is NOT pure arb. Buying K of N legs (K<N) leaves directional
risk on the un-bought favorite. The strategy uses the per-event
cap (5% of equity) to bound that risk per event.

Audit-28 changes (research-grounded):
  - MIN_TTR_HOURS 6 → 48: Della Vedova §5.1 — edge ≈ 0 at 7-14d,
    NEGATIVE in the final day; Bürgi §3.2 Fig 4 MAE collapses
    in the final day. 6h was in the dead zone.
  - MIN_BASKET_UNDERPRICE 3¢ → 4¢: Yang §3.5 Roll-spread is 5.1¢
    on multi-outcome; 3¢ basket residual is consumed by adverse
    selection on the first leg-flip. 4¢ leaves 1¢ cushion.
  - MAX_LEG_PRICE 40¢ → 35¢: BDW Fig 5 Table 4 — maker returns
    positive only above 50¢; longshots below 20¢ lose. The
    strategy band is "cheap but not lottery" → 4¢-35¢.
  - MIN_LEG_PRICE 2¢ → 4¢: BDW lower bound where FLB residual
    is measurable; 2¢ is book-noise.
  - REEVAL_SECONDS 60 → 30: LIP scoring requires ≥1s quote
    persistence (kalshi_lip_scoring_formula.md), so 30s is safe;
    60s lets the simplex close before next eval.
  - PER_LEG_EDGE_FLOOR 0.3¢ → 0.5¢: 10% cushion over Yang's
    spread estimate.
  - ALLOWED_EVENT_SERIES_PREFIXES rewritten: original list had
    ZERO live markets (KXSENATESEATS etc are not current Kalshi
    prefixes). Replaced with live-verified simplex series from
    a 2026-05-19 universe scan.
  - NEW: MIN_BASKET_PROBABILITY_MASS — settlement-asymmetry guard.
    Rejects baskets where the un-bought field-leg carries too
    much probability (KXNEWPOPE class: Σ_all=0.30 means 70%
    of mass on un-enumerated outcomes).
  - NEW: HIGH_FEE_SERIES_EXTRA_UNDERPRICE — fee-type-aware
    edge floor. `quadratic_with_maker_fees` series charge a
    0.0175 × p(1-p) maker fee that eats half the basket edge
    on a 4-leg basket. Require an extra 1¢ underprice on those.

Source papers:
  research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf
  research/papers/dellavedova_2026_execution_not_information.pdf
  research/papers/yang_2026_skilled_liquidity_provision.pdf
  research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
  research/kalshi_docs/kalshi_fee_formula.md
"""
from __future__ import annotations

from decimal import Decimal


# Minimum number of sibling legs to consider an event. ≥3 outcomes
# is where the simplex math meaningfully differs from binary FLB.
MIN_EVENT_LEGS = 3

# Maximum number of legs to basket-trade. Kalshi events with 15+
# outcomes (NBA next-team, NFL next-team) blow past per-event cap
# fragmentation; restrict to the top-K cheapest legs.
# Rate-limit cost: 10 tokens/order × 6 legs = 60 tokens, well under
# the Basic-tier 100/s write budget (kalshi_docs/rate_limits.md).
MAX_BASKET_LEGS = 6

# Σ yes_ask must be at least this far below 1.0 to fire a BUY
# basket. Audit-28: raised 3¢ → 4¢. Yang §3.5 mean Roll spread
# = 5.1¢ on multi-outcome (thinner than binary). 4¢ leaves a 1¢
# cushion against the first-leg adverse-selection move.
MIN_BASKET_UNDERPRICE_DOLLARS = Decimal("0.04")

# Audit-28: fee-type-aware. Kalshi series with `fee_type =
# 'quadratic_with_maker_fees'` charge 0.0175 × P × (1-P) per
# contract per leg, which on a 4-leg basket (avg P=0.20) is
# ~$0.0028/leg × 4 = ~1.1¢ of fees. Bump the threshold to 5¢
# so the post-fee edge is still ≥3¢. Standard `quadratic` series
# have ZERO maker fee — keep the 4¢ baseline.
HIGH_FEE_SERIES_EXTRA_UNDERPRICE = Decimal("0.01")

# Conservative cap on YES asks we'll consider in the basket.
# Audit-28: tightened 40¢ → 35¢. BDW Table 4 col 5 (Exclusive
# Other) shows maker returns positive only above 50¢ on the
# favorite side; we're buying longshots so we want them well
# below the 50¢ neutral line.
MAX_LEG_PRICE = Decimal("0.35")

# Minimum YES ask per leg. Audit-28: raised 2¢ → 4¢. Below 4¢
# is book-noise dominated (1-tick = 1¢ on Kalshi); BDW residual
# isn't reliably measurable. Avoids sub-penny scam-leg signals.
MIN_LEG_PRICE = Decimal("0.04")

# Audit-28 NEW: settlement-asymmetry guard. The basket buys K
# of N legs; the remaining (N-K) legs collectively carry mass
# (Σ_all_yes_ask - Σ_basket_yes_ask). If the listed legs total
# substantially less than $1 (e.g. KXNEWPOPE-70 has 7 enumerated
# candidates at Σ=$0.30 → 70% of probability on "the field"),
# the un-bought field can win and the basket settles to $0.
# Require the full event's Σ yes_ask ≥ this floor so we're
# trading in an event where most probability mass is enumerated.
MIN_FULL_EVENT_SUM_DOLLARS = Decimal("0.85")

# Audit-28 NEW: basket-mass guard. Even after the full-event
# check, the basket must cover at least this fraction of the
# enumerated probability mass.
#
# Note: ROI per dollar deployed = underprice / full_sum, INDEPENDENT
# of mass_fraction. What mass_fraction governs is VARIANCE — at
# low mass_fraction the basket loses (1 - mass_fraction) of the
# time, so the distribution is fat-tailed even though E[P&L] is
# positive. Tighter floor = lower variance per basket but fewer
# eligible events. 0.30 is the paper-validation default; raise
# toward 0.45 for live promotion to prefer higher Sharpe.
MIN_BASKET_MASS_FRACTION = 0.30

# Allowed event-series prefixes. Audit-28: live-verified 2026-05-19
# universe scan replaces the original list (which matched ZERO
# open markets — series names had been renamed/deprecated).
#
# Inclusion criteria:
#   1. Mutually-exclusive outcomes (winner-take-one, NOT nominee
#      lists where multiple legs can simultaneously settle YES).
#   2. ≥3 legs per event.
#   3. Σ_all yes_ask close to 1.0 on most events (within ±20%);
#      excludes parallel-binary series (sports win-counts, bucket
#      totals, chart positions) where Σ is N × (something).
#   4. Capital-lockup horizon ≤ 30 days for most events.
ALLOWED_EVENT_SERIES_PREFIXES = (
    # ---- Awards: winner-take-one (NOT *NOM* nominee series) ----
    "KXOSCARPIC",          # Oscar Best Picture winner
    "KXOSCARDIR",          # Oscar Best Director winner
    "KXOSCARACTR",         # Oscar Best Actress winner
    "KXOSCARACTO",         # Oscar Best Actor winner
    "KXEMMYWINNER",        # Emmy winners (kept for season activation)
    "KXGRAMMYAOTY",        # Grammy Album of the Year
    "KXGRAMMYWINNER",      # generic Grammy winners
    "KXTONYAWARD",         # Tony awards (not KXTONYAWARDS which is nominees)
    # ---- Political: single-winner per election/appointment ----
    "CONTROLS",            # Senate control (2-leg → filtered by MIN_EVENT_LEGS)
    "CONTROLH",            # House control (2-leg)
    "GOVPARTY",            # State governor party (2-leg)
    "KXPRESPARTY",         # Presidential party (2-leg)
    "KXNEXTSPEAKER",       # Next House Speaker
    "KXNEXTPRESSEC",       # Next Press Secretary
    "KXNEXTLABORSEC",      # Next Labor Secretary
    "KXNEXTDEF",           # Next Defense Secretary
    "KXNEXTAG",            # Next Attorney General
    "KXNEXTUKPM",          # Next UK PM
    "KXNEXTISRAELPM",      # Next Israeli PM
    "KXNEXTROMANIAPM",     # Next Romanian PM
    "KXSLOVENIAPM",
    "KXISRAELPM",
    "KXBRPRESIDENT",       # Brazilian president
    "KXJPMCEONEW",         # Next JPMorgan CEO
    "KXXISUCCESSOR",       # Xi successor
    # ---- Religious / institutional succession ----
    "KXNEWPOPE",           # Next Pope — but watch settlement-asymmetry
                            # guard (only fires when Σ_all ≥ 0.85)
    # ---- Sports management: single hire per team/year ----
    "KXNEXTMANAGERMLB",    # Next MLB manager (per team-year)
    "KXNEXTNBACOACH",      # Next NBA head coach (per team-year)
    "KXNEXTTEAMNBA",       # Next team for a player (NBA)
    "KXNEXTTEAMNFL",       # Next team for a player (NFL)
    # ---- NOT in Kalshi's catalog as of the 2026-05-19 universe scan ----
    # (audit-28 found these prefixes had ZERO live markets.) Re-add ONLY if
    # Kalshi later introduces them as real multi-outcome event series:
    #   KXSENATESEATS, KXHOUSESEATS, KXPRIMARYWINNER,
    #   KXMVPNBA, KXMVPNFL, KXMVPMLB, KXMVPNHL,
    #   KXROYNBA, KXROYNFL, KXROYMLB
)


# Series that use Kalshi's `fee_type = 'quadratic_with_maker_fees'`.
# Maker fees are NON-ZERO on these (0.0175 × P × (1-P) × C banker's
# rounded). The strategy applies HIGH_FEE_SERIES_EXTRA_UNDERPRICE
# to the underprice threshold on these.
# Empirically thin set — most allowlisted series are quadratic
# (zero maker fee). Refresh by reading market.fee_type at runtime
# rather than maintaining a static list.
HIGH_FEE_SERIES_PREFIXES: tuple[str, ...] = ()  # populated dynamically


# Maximum time-to-resolution in days. Audit-28: raised 30 → 180
# (6 months). Multi-outcome winner-take-one events (next-PM,
# award winners, MLB-manager) typically have year-long horizons,
# not 30-day. A 30-day cap rejected EVERY live event in the
# 2026-05-19 universe scan (`pmq triarb`). Della Vedova §5.1
# shows positive edge at year-plus horizons; the cost is capital
# lockup, which the annualized-return gate below addresses
# directly. 180d is a compromise — covers most political &
# sports-management events but caps the worst capital sinks
# (KXNEWPOPE @ 43-year horizon, KXXISUCCESSOR @ 18-year).
TRIANGULAR_MAX_TTR_DAYS = 180

# Audit-28: annualized-return floor on capital lockup. Pattern
# from flb_config.MIN_LIP_ANNUALIZED_RETURN_PCT. For a basket
# costing $C with expected profit $P over `ttr_days` days, the
# annualized return is (P / C) × (365 / ttr_days). Reject if
# below this floor — long-TTR events need a proportionally
# bigger underprice to clear the cost of capital. 5% ann is
# the T-bill comparable.
TRIANGULAR_MIN_ANN_RETURN_PCT = 5.0

# Minimum time-to-resolution in hours. Audit-28: raised 6h → 48h.
# Della Vedova §5.1: edge ≈ 0 at 7-14d, NEGATIVE in the final
# day. Bürgi §3.2 Fig 4: MAE drops sharply in the final 24h.
# A 6h floor was squarely in the dead zone where retail
# compression has already closed the residual; 48h leaves
# headroom for genuine simplex violation without late-stage
# informed-flow contamination.
TRIANGULAR_MIN_TTR_HOURS = 48

# Per-event emission rate-limit (seconds). Audit-28: 60 → 30.
# LIP scoring requires ≥1s quote persistence (well under either),
# and 30s lets the strategy respond to simplex compression faster.
# Hot-path dedup is by basket_key, so identical baskets still
# don't re-emit; this just shortens the time window.
TRIANGULAR_REEVAL_SECONDS = 30.0

# Edge floor per leg (after fees). Audit-28: 0.3¢ → 0.5¢. 10%
# cushion over Yang's 5.1¢ multi-outcome Roll-spread estimate.
TRIANGULAR_PER_LEG_EDGE_FLOOR_DOLLARS = Decimal("0.005")


def is_allowed_event_series(series_ticker: str) -> bool:
    """Series-prefix gate. Returns True iff the series starts with
    one of the allowlisted prefixes."""
    if not series_ticker:
        return False
    s = str(series_ticker)
    return any(s.startswith(p) for p in ALLOWED_EVENT_SERIES_PREFIXES)


def underprice_threshold_for(fee_type: str | None) -> Decimal:
    """Audit-28: fee-type-aware underprice threshold.

    `quadratic` series (most of the allowlist) charge ZERO maker
    fee; the 4¢ baseline is enough.
    `quadratic_with_maker_fees` series charge ~1¢ of fees on a
    4-leg basket; require an extra 1¢ underprice (5¢ total).
    Unknown/None fee_type: conservative — apply the high-fee
    threshold.
    """
    if fee_type == "quadratic":
        return MIN_BASKET_UNDERPRICE_DOLLARS
    # quadratic_with_maker_fees, flat, or unknown → conservative
    return MIN_BASKET_UNDERPRICE_DOLLARS + HIGH_FEE_SERIES_EXTRA_UNDERPRICE


__all__ = [
    "MIN_EVENT_LEGS",
    "MAX_BASKET_LEGS",
    "MIN_BASKET_UNDERPRICE_DOLLARS",
    "HIGH_FEE_SERIES_EXTRA_UNDERPRICE",
    "MAX_LEG_PRICE",
    "MIN_LEG_PRICE",
    "MIN_FULL_EVENT_SUM_DOLLARS",
    "MIN_BASKET_MASS_FRACTION",
    "ALLOWED_EVENT_SERIES_PREFIXES",
    "HIGH_FEE_SERIES_PREFIXES",
    "TRIANGULAR_MAX_TTR_DAYS",
    "TRIANGULAR_MIN_ANN_RETURN_PCT",
    "TRIANGULAR_MIN_TTR_HOURS",
    "TRIANGULAR_REEVAL_SECONDS",
    "TRIANGULAR_PER_LEG_EDGE_FLOOR_DOLLARS",
    "is_allowed_event_series",
    "underprice_threshold_for",
]
