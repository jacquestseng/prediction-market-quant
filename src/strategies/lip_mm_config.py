"""LIP market maker calibration constants — research-backed where possible.

Each constant carries a citation or an explicit "DESIGN CHOICE (not from
research)" tag per CLAUDE.md Section H. Override at runtime by passing
parameters to LIPMarketMaker or by tuning these defaults.

References:
- Avellaneda-Stoikov 2008 "High-frequency trading in a limit order book"
  (Cornell PDF: people.orie.cornell.edu/sfs33/LimitOrderBook.pdf)
- research/papers/yang_2026_skilled_liquidity_provision.pdf §3.2
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf §4
- research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
- CLAUDE.md §A P4 (LIP rebates first-class income), §E (risk plumbing)
"""
from __future__ import annotations

from decimal import Decimal


# ---- Avellaneda-Stoikov risk aversion -------------------------------------

# γ in r = mid - q·γ·σ²·(T-t). Dimensionless under AS canonical units
# (σ in $/sqrt(time), T-t in same time unit).
#
# AS literature uses values from 0.01 (very neutral) to ~5 (very averse).
# pmq picks 0.1 as a moderate central value. Effective influence is
# bounded by MAX_HALF_SPREAD_DOLLARS ceiling and MAX_SKEW_TICKS floor —
# the post-at-inside logic dominates AS in typical Kalshi conditions.
#
# DESIGN CHOICE (not from research): Yang 2026 doesn't recommend a
# specific γ for prediction markets. 0.1 is a Hummingbot-style central
# value that produces tractable AS half-spreads in our σ regime
# ($0.5–$1 per sqrt(day) typical for liquid Kalshi markets).
GAMMA_DEFAULT: float = 0.1


# ---- AS half-spread cap ---------------------------------------------------

# Maker quotes are capped at this half-spread (so total bid-ask spread
# capped at 2× this = $0.04 / 4¢) when the AS formula would prescribe
# wider. Without a cap, on volatile markets the AS budget can prescribe
# half-spreads of 5-15¢ — wider than the natural Kalshi market makes
# us non-competitive on the BBO, forfeiting the LIP rebate that's the
# strategy's primary income source.
#
# DESIGN CHOICE (not from research): 2¢ is a pragmatic upper bound that
# preserves participation in LIP scoring (DiscountFactor still reasonable
# 1¢ off BBO) while protecting against the Yang 2026 σ-blowup case.
# Yang 2026 itself doesn't propose a cap.
#
# When tighter calibration is wanted, this can be derived from the
# adverse-selection budget: if realised AS over the window is X¢/contract,
# the half-spread should be at least X¢ to compensate.
MAX_HALF_SPREAD_DOLLARS: Decimal = Decimal("0.02")


# ---- Inventory skew floor -------------------------------------------------

# Maximum number of MIN_TICKs the bid+ask shifts when at full
# inventory. AS formula gives γσ²(T-t)·q which, on Kalshi with our
# σ regime, is typically sub-tick — so the canonical formula doesn't
# bite. This floor scales linearly with normalised inventory:
# q_norm × MAX_SKEW_TICKS × MIN_TICK.
#
# DESIGN CHOICE (not from research): the AS optimum on a continuous-price
# asset would be γσ²T·q in dollars, which is dimensionally meaningful
# only when ticks are infinitesimal. On Kalshi binary contracts the
# formula degenerates to sub-tick noise; this floor restores the
# directional pressure the formula was meant to provide.
MAX_SKEW_TICKS: int = 2


# ---- Inventory penalty (beyond cap) ---------------------------------------

# Per-tick penalty added to the score for every contract OVER the
# per-market inventory cap. Dominates the LIP rebate (typically
# 0.5-2¢/contract) so we don't accumulate beyond cap on rebate alone,
# but allows 4¢-or-better rebate markets to pass.
#
# DESIGN CHOICE (not from research): calibrated against typical LIP
# rebate magnitudes per the LIP scoring formula's pool/target_size
# math. 4 ticks = $0.04 per extra contract is large enough to dominate
# any normal LIP rebate but doesn't hard-block trades that have
# unusually large rebate (e.g., low-target high-pool incentives).
INV_RISK_PER_EXTRA_CONTRACT_TICKS: int = 4


# ---- Quote refresh cadence ------------------------------------------------

# Re-quote (cancel + replace) at most every N seconds OR when the best
# bid moves by ≥ MIN_TICK_BOOK_CHANGE ticks.
#
# Kalshi's LIP scoring formula samples once per second and qualifies
# orders that have been resting for the full 1-second window containing
# the sample. So we need our quote to BE there during the sampled
# second — we don't need to re-quote every second. 30s is enough to
# stay relevant on slow-moving markets while massively cutting
# rate-limit + DB write churn vs the original 5s setting.
#
# Per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md.
QUOTE_REFRESH_SECONDS: int = 30
MIN_TICK_BOOK_CHANGE: int = 2  # cents

# Outstanding-order TTL — how long after submission an order is still
# treated as "live in the book" for risk-cap purposes. Set to 3×
# QUOTE_REFRESH_SECONDS so a maker that re-quotes at the cadence above
# always has its prior orders aged out before the next refresh's
# placement is risk-checked. The PaperSimulator currently has no
# explicit TTL (resting orders sit until they fill); this constant is
# the risk-side heuristic for "old enough that real Kalshi would have
# cancelled it." Real Kalshi cancels expired orders server-side via
# the order's expiration_ts.
OUTSTANDING_ORDER_TTL_SECONDS: int = 3 * QUOTE_REFRESH_SECONDS  # 90s


# ---- Per-market inventory cap ---------------------------------------------

# Max signed-YES contracts on any one market. With $1000 paper bankroll
# and CLAUDE.md §E per-event 5% cap = $50, max contracts at $0.50 mid
# is 100 — but the per-event cap is enforced by RiskManager, so this
# is just a per-strategy ceiling.
#
# DESIGN CHOICE (not from research): 50 was the original; lowered to 20
# session-19 after audit of inventory tail risk. Reasoning:
# - 50 contracts × $0.50 entry = $25 capital at risk per market
# - 10 markets active simultaneously = $250 = 25% of $1k bankroll
# - If 5 of those settle wrong, lose $125 (12.5%) — wipes out a month
#   of LIP rebate income
# - 20-contract cap = $10/market × 10 markets = $100 = 10% of bankroll
#   max exposure. Rebate share roughly halves but drawdown risk drops
#   ~3x because tail outcomes scale with notional, not linearly with
#   contract count.
# Once we have 30 days of validated profitability in live mode, this
# can ratchet back up gradually.
PER_MARKET_INVENTORY_CAP: int = 20


# ---- Score floor ---------------------------------------------------------

# Per-quote EV floor in $/contract. Quotes must clear (LIP rebate +
# maker savings + signed edge - adverse selection) > floor × size.
#
# DESIGN CHOICE (not from research): 0.1¢ per contract is small enough
# to allow most legitimate LIP-rebate quotes through, large enough to
# block degenerate near-zero EV quotes that would burn rate-limit
# budget for negligible expected return.
MIN_SCORE_MARGIN_DOLLARS: Decimal = Decimal("0.001")


# ---- Fast-mid-move guard --------------------------------------------------

# Stop quoting for FAST_MOVE_SUPPRESSION_SECONDS if the mid has moved
# more than FAST_MOVE_PCT (relative) within the last
# FAST_MOVE_WINDOW_SECONDS. The 30-min σ window doesn't catch the
# settling-day collapse case (e.g., KXAAAGASW-26MAY11 went $0.78 →
# $0.05 in ~8 min) and the AS budget is too slow to react. This guard
# is the explicit short-circuit.
#
# DESIGN CHOICE (not from research): defense-in-depth on top of the
# AS framework. A 10% relative move in 3 minutes is a tail event on
# Kalshi; suppress for 5 minutes lets the new mid settle into a
# stable range before we re-engage.
FAST_MOVE_WINDOW_SECONDS: int = 180
FAST_MOVE_PCT: float = 0.10
FAST_MOVE_SUPPRESSION_SECONDS: int = 300


# ---- LIP-eligible universe band ------------------------------------------

# Mids in [LIP_MIN_MID, LIP_MAX_MID] are the peak LIP target_size band
# (Kalshi LIP target ~ mid × (1 - mid), peaks at $0.50, drops by 2/3
# at the band edges).
#
# Per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md.
LIP_MIN_MID: Decimal = Decimal("0.10")
LIP_MAX_MID: Decimal = Decimal("0.90")

# Maximum natural-book spread we'll consider. Above this the inside is
# so wide that our maker quote sits inside it but doesn't actually
# accrue rebate (DiscountFactor decays with distance from BBO).
LIP_MAX_SPREAD_CENTS: int = 3


# ---- LIP MM excluded series (session-19 audit) -------------------------
# Series we DON'T quote even if Kalshi flags them LIP-eligible.
# Reason: high mid-gamma → makers get adversely selected because the
# next event-driven move (HR, score, weather update) instantly
# re-prices the market, leaving our resting bid hit by informed flow.
#
# Categories of series excluded:
# - Sports player props (HR, rebounds, hits, points): each at-bat or
#   possession can swing the mid 5-30¢. LIP rebate ($1-5/day) doesn't
#   compensate for the regular 5-15¢/contract adverse selection.
# - In-game scoring lines (totals, spreads): same gamma issue.
# - Intraday hourly crypto/index (KXBTC, KXETH, KXSPX): news-driven
#   mids that don't mean-revert (already excluded for FLB; redundant
#   here as defense-in-depth).
#
# Slow-resolving markets (gas weekly, POTUS approval, FOMC, election
# polls) DO get quoted — these have stable enough mids for maker
# economics to work.
LIP_EXCLUDED_SERIES_PREFIXES: tuple = (
    # Sports player props (event-gamma)
    "KXMLBHR",      # MLB home runs
    "KXMLBHRR",     # MLB home runs (alt)
    "KXMLBHIT",     # MLB hits
    "KXMLBTB",      # MLB total bases
    "KXNFLREB",     # NFL rebounds (futures)
    "KXNHLREB",     # NHL rebounds
    "KXNBAREB",     # NBA rebounds
    "KXNHLPTS",     # NHL points
    "KXNBAPTS",     # NBA points
    "KXNFLREC",     # NFL receptions
    # In-game team lines
    "KXMLBSPREAD",  # MLB run spreads
    "KXMLBTOTAL",   # MLB total runs
    # Intraday crypto/index (defense-in-depth — also excluded for FLB)
    "KXBTC",
    "KXETH",
    "KXSPX",
)


def is_lip_excluded(market_ticker: str) -> bool:
    """True if this market's series is in the LIP-excluded set
    (session-19: high-gamma sports props + intraday crypto/index)."""
    return any(market_ticker.startswith(p) for p in LIP_EXCLUDED_SERIES_PREFIXES)


# ---- σ fallback ----------------------------------------------------------

# Used when the rolling mid window has fewer than 10 samples. ~5%
# daily vol matches the Bürgi 2026 reported range for liquid Kalshi
# LIP markets (3-8% daily mid vol).
SIGMA_FALLBACK_DOLLARS_PER_SQRT_DAY: float = 0.05

# Floor σ — even on a frozen mid, don't let the AS formula degenerate
# to zero half-spread (would cede the inside to anyone who DOES update).
SIGMA_FLOOR_DOLLARS_PER_SQRT_DAY: float = 0.005


# ---- Near-expiry inventory flatten (session-19 audit) -------------------

# When market is within this many seconds of expiry AND the bot has any
# net inventory, switch from "post both sides" to "cross spread to
# close the position." Near expiry, mean-reversion no longer has time
# to flatten inventory through natural maker fills, and settlement
# loss can wipe out months of LIP rebate income.
#
# The trade-off: closing forfeits the LIP rebate for the rest of the
# market's life. But the market is ~30 minutes from settlement at this
# point, so the remaining rebate is small ($0.01–$0.10) versus the
# capital-at-risk on a directional position ($5–$50).
#
# DESIGN CHOICE (not from research): Yang 2026 §3.2 doesn't address
# end-of-life inventory because their equity-microstructure setup
# doesn't have hard settlement. kalshi-flb doesn't operate as a
# market maker so it has no equivalent. This is pmq's own answer to
# "what should LIP MM do in the last hour?".
# Raised 30 → 60 min session-19. Earlier flatten reduces exposure
# to last-minute settlement surprises. The trade-off is forfeiting
# ~30 more minutes of LIP rebate, but the rebate in those minutes
# is small ($0.01-$0.05) versus the avoided settlement risk on a
# directional position ($1-$15).
NEAR_EXPIRY_FLATTEN_SECONDS: int = 60 * 60  # 60 minutes

# Lowered 5 → 3 session-19. Catches smaller positions too. A
# 3-contract position has ~$1.50 capital at risk on a typical
# $0.50 mid; close it for $0.03 in spread/fees rather than risk
# the $1.50 settlement.
NEAR_EXPIRY_FLATTEN_MIN_CONTRACTS: int = 3
