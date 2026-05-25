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
# Audit-23.10: 2 -> 3. With 484 net-short YES contracts accumulated
# in the 30-day audit window, the skew floor at 2¢ wasn't biting hard
# enough to deter directionally-biased fills. Raising to 3¢ shifts
# bid+ask 3¢ in the favourable direction at full inventory, increasing
# the cost of further adverse-selected sells while making opposite-side
# fills more attractive. Yang 2026 §3.2 supports stronger skew at high
# inventory.
MAX_SKEW_TICKS: int = 3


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


# ---- Hard inventory ceiling (audit-23.13) ---------------------------------

# Multiplicative wrapper on PER_MARKET_INVENTORY_CAP. At
# |q_signed| >= cap * HARD_INVENTORY_CEILING_MULTIPLE, the worsening
# side is suppressed REGARDLESS of LIP rebate score. The flattening
# side keeps quoting one-sided so natural fills bring inventory back
# under the soft cap.
#
# Rationale: the soft-cap penalty (INV_RISK_PER_EXTRA_CONTRACT_TICKS)
# was intended as a graduated brake, but in production paper mode
# KXAAAGASW-26MAY11-4.540 accumulated net_yes=-167 vs cap=15 (≈11×)
# because the ticker's LIP rebate per snapshot was large enough to
# outrun the inventory cost. At -167 contracts a single market's
# settlement variance is p(1-p) × 167 ≈ $42 of P&L variance — which
# blows past the per-event 5% bankroll exposure cap on a $100 live
# bankroll ($5 cap → 8× breach).
#
# Choice of 2: caps single-position settlement variance at
# p(1-p) × 2 × cap = max ~$15 on a $100 live bankroll (cap=15, p=0.5),
# which keeps any one ticker's contribution to bankroll variance
# inside the per-event 5% rule. Higher multiples re-introduce the
# rebate-runaway tail; lower multiples (e.g. 1.5) leave too little
# room for one bad sub-cap fill to push us over.
#
# DESIGN CHOICE (not from research): no paper studies the
# rebate-runaway tail directly. This is a defense against a
# production-observed failure mode, calibrated to the per-event
# exposure cap in CLAUDE.md §E.
HARD_INVENTORY_CEILING_MULTIPLE: int = 2


# ---- Aggregate inventory ceiling (audit-23.13) ----------------------------

# Sum-of-absolute-net-yes across ALL LIP-owned tickers. The per-market
# soft cap (PER_MARKET_INVENTORY_CAP) and hard ceiling
# (PER_MARKET_INVENTORY_CAP × HARD_INVENTORY_CEILING_MULTIPLE) bound
# any one ticker's exposure, but say nothing about exposure spread
# across many tickers. With ~10-15 LIP-eligible markets active at a
# time, a fully-loaded book at 30 contracts × 15 tickers = 450
# contracts could blow past the runner's module cap.
#
# 100 contracts = ~$50 of capital at risk at $0.50 mid (the LIP
# universe peak). On a $100 live bankroll with module cap 20% = $20,
# the runner cap binds at ~40 contracts BEFORE this aggregate
# ceiling. So the aggregate ceiling is pure defense-in-depth —
# never binds in normal operation but catches a runner cap-rollup
# regression before it cascades. On a $1k paper bankroll the runner
# cap is $200 ≈ 400 contracts, so aggregate=100 binds first there
# (intentional: paper is for protocol learning, not max-throughput
# trading).
MAX_AGGREGATE_CONTRACTS: int = 100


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
# Audit-23.10: 30s -> 15s. Faster refresh halves the slow-drift
# adverse-selection window (2-3¢ moves over a 30s window currently
# leave us mispriced for 30 quote-samples). The cost is rate-limit
# pressure: at 50 markets × 4 refreshes/min × 2 sides = 400 transactions/min,
# well within Kalshi Basic-tier rolling 1500/min budget. The fast-move
# guard already catches >10% spikes; this catches the 1-3% drift case
# the σ window doesn't react fast enough to.
QUOTE_REFRESH_SECONDS: int = 15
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
# Audit-23.9 (2026-05-10): tightened 20 -> 12.
# Audit-23.10 (2026-05-10): tightened 12 -> 8.
# Audit-23.11 (2026-05-10): RAISED 8 -> 15. The 8-cap was over-
# correcting — LIP rebate income is proportional to size on a single
# market (per kalshi_lip_scoring_formula.md: your_size / total_qualifying
# determines pool share), so artificially capping size below the
# per-event cap leaves rebate on the table. The right binding constraint
# is the per-event cap (5% bankroll), which is bankroll-aware:
#   - paper $1000 × 5% = $50 cap, $50 / $0.50 mid = 100 contracts available
#   - live  $100  × 5% = $5  cap,  $5 / $0.50 mid =  10 contracts available
# Setting cap = 15 lets paper accumulate decent depth (with per-event
# diversifying across markets) while letting per-event bind first at
# live (10 contracts). Direction-of-travel: as bankroll grows, the
# per-event cap grows linearly and this hard cap is never the binding
# constraint, which is the right behavior for an EV-maximizing maker.
# User directive: "things aren't too safe — need volume to compound edge."
PER_MARKET_INVENTORY_CAP: int = 15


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
# Audit-23.13: relative-only is structurally asymmetric. At p=$0.10
# mid, 10% = 1¢ (one tick — single book update can trigger). At
# p=$0.85 mid, 10% = 8.5¢ ($0.85 → $0.78 sustained drift earns zero
# suppression — exactly the slow-leak adverse-selection case). Add
# absolute threshold OR-combined with relative: trip on EITHER 10%
# relative OR 3¢ absolute. 3¢ ≈ MAX_HALF_SPREAD_DOLLARS + MIN_TICK,
# the size at which a single drift exceeds rebate recovery per
# refresh window.
FAST_MOVE_DOLLARS_ABSOLUTE: float = 0.03
FAST_MOVE_SUPPRESSION_SECONDS: int = 300


# ---- LIP-eligible universe band ------------------------------------------

# Mids in [LIP_MIN_MID, LIP_MAX_MID] are the price range where LIP MM
# quotes. Two constraints overlap to define this band:
#
# 1) LIP target_size peak: Kalshi LIP target ~ mid × (1 - mid) peaks at
#    $0.50 and drops to ~36% of peak at $0.10 / $0.90. Outside that
#    band the rebate-per-dollar-deployed gets thin.
#
# 2) FLB / Bürgi favorite-longshot zone: Bürgi/Deng/Whelan 2025 Table 4
#    shows the favorite-longshot price residual is largest at the
#    EXTREMES of [0, 1] (current tuned bands per flb_config audit-26):
#      [0.75, 0.97]  → favorite zone, FLB BUYS the favorite (long YES)
#      [0.03, 0.25]  → longshot zone, FLB BUYS the longshot side (also long)
#    In both zones, a market maker quoting two-sided accumulates
#    inventory on the OPPOSITE side of FLB's directional bet (e.g., at
#    mid $0.84 lip_mm's ask fills give it short YES = long NO, which is
#    the longshot side that FLB's research says is systematically
#    overpriced). This creates two problems:
#      a) cross-strategy fight — LIP and FLB take opposite directions
#         on the same ticker, each fighting for the other's flow
#      b) maker AS cost > rebate — at mid $0.84 the maker selling YES
#         expects -$0.34 settlement loss vs +$0.32 spread+rebate income
#         on a 17-day hold (verified empirically on KXTOPMODEL-CLAUT
#         2026-05-14)
#
# Audit-23.18 follow-up F9 (operator-flagged 2026-05-14):
# Pre-fix band [0.10, 0.90] put LIP MM in direct competition with FLB's
# favorite zone at the upper edge. Tightened to [0.22, 0.78] — segregates
# the two strategies cleanly by price (FLB takes extremes, LIP MM takes
# the middle band) AND avoids the maker AS-cost-exceeds-rebate failure
# at the price extremes. Pre-fix backtest data on lip_mm fills in
# [0.78, 0.90] showed net negative EV after rebate; the band tightening
# removes the worst tail. The band still includes the LIP target_size
# peak at $0.50 and >=80% of the peak everywhere in the new range.
#
# Per research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
# and research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf §4.
# Audit-26 (2026-05-18): widened 0.22/0.78 → 0.25/0.75 to track the
# matching audit-26 change to TUNED_FAVORITE_MIN_PRICE (0.78 → 0.75).
# The strategies-don't-compete invariant requires
# LIP_MAX_MID == TUNED_FAVORITE_MIN_PRICE (and symmetric on the
# longshot side). Note: lip_mm is currently disabled (audit-24), so
# this change is invariant maintenance, not an operational config
# change for live trading.
LIP_MIN_MID: Decimal = Decimal("0.25")
LIP_MAX_MID: Decimal = Decimal("0.75")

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
    "KXMLBSO",      # MLB strikeouts (SO shorthand)
    "KXMLBKS",      # MLB strikeouts (K shorthand — audit-23.13 sync)
    "KXMLBHITS",    # MLB hits (alt spelling)
    "KXMLBRBI",     # MLB RBI
    "KXMLBSB",      # MLB stolen bases
    "KXMLBBB",      # MLB walks
    "KXMLBR",       # MLB runs scored
    "KXMLB1B",      # MLB singles
    "KXMLB2B",      # MLB doubles
    "KXMLB3B",      # MLB triples
    "KXNFLREB",     # NFL rebounds (futures)
    "KXNHLREB",     # NHL rebounds
    "KXNBAREB",     # NBA rebounds
    "KXNHLPTS",     # NHL points
    "KXNBAPTS",     # NBA points
    "KXNBAAST",     # NBA assists
    "KXNHLGOAL",    # NHL goals by player
    "KXNHLFIRSTGOAL", # NHL first goal scorer (player prop)
    "KXNHLLASTGOAL", # NHL last goal scorer (player prop)
    "KXNFLREC",     # NFL receptions
    "KXNFLPASS",    # NFL passing yards
    "KXNFLRUSH",    # NFL rushing yards
    "KXNFLTD",      # NFL touchdowns
    "KXPGAR1LEAD",  # PGA round-1 lead
    "KXPGAR2LEAD",
    "KXPGAR3LEAD",
    # In-game team lines (audit-23.18 F14: sister-league coverage)
    "KXMLBSPREAD",  # MLB run spreads
    "KXMLBTOTAL",   # MLB total runs
    "KXNBASPREAD",  # NBA point spread
    "KXNBATOTAL",   # NBA total points
    "KXNHLSPREAD",  # NHL puck-line
    "KXNHLTOTAL",   # NHL total goals
    "KXNFLSPREAD",  # NFL point spread
    "KXNFLTOTAL",   # NFL total points
    "KXEPLSPREAD",  # EPL goal spread
    "KXEPLTOTAL",   # EPL total goals
    "KXMLSSPREAD",  # MLS spread
    "KXMLSTOTAL",   # MLS total
    "KXNCAAFSPREAD", "KXNCAAFTOTAL",
    "KXNCAABSPREAD", "KXNCAABTOTAL",
    # Audit-23.18 F15: pre-match tennis RE-ENABLED. Same reasoning as
    # FLB F15 — no empirical evidence against, "leave the door open."
    # In-PLAY tennis (single-set shocks) would still be a concern but
    # Kalshi's MATCH markets settle on overall winner, not intra-set.
    # "KXITFMATCH",
    # "KXITFWMATCH",
    # "KXATPMATCH",
    # "KXATPCHALLENGERMATCH",
    # "KXWTAMATCH",
    # Intraday crypto/index (defense-in-depth — also excluded for FLB)
    "KXBTC",
    "KXETH",
    "KXSPX",
    # ----------------------------------------------------------------
    # Audit-23.13: news-driven series. LIP MM was running on
    # KXAAAGASW (avg gas weekly) and accumulated -167 contracts
    # against cap=15 in session 23.12 because per-snapshot rebate
    # exceeded the 4¢/extra-contract soft penalty. The hard ceiling
    # now caps that at 2× cap, but the bot still bleeds adverse
    # selection on every fill of news-driven series — the rebate-
    # vs-AS tradeoff is negative.
    # ----------------------------------------------------------------
    "KXLLM1",         # LLM eval (news-driven)
    "KXLLM2",
    "KXLLM3",
    "KXAAAGASW",      # avg gas weekly (the runaway case)
    # Audit-23.15: same adverse-selection class as the weekly variant
    # — news-driven oil/gas mids don't mean-revert on intraday/multi-day
    # scales, so a maker quoting both sides accumulates one-directional
    # inventory whenever the macro print or pipeline outage hits. The
    # MAY-31 monthly accumulation (KXAAAGASM-26MAY31-5.00 NO + -5.10
    # YES) was the trigger. Capture all daily/weekly/monthly cadences.
    # AAA gas + WTI + Brent: news-driven (EIA report, OPEC, pipeline
    # outages). KXAAAGAS blanket catches all cadence variants because
    # KXAAAGASD-/W-/M- markets all literally start with "KXAAAGAS".
    "KXAAAGAS",       # all AAA gas series — daily, weekly, monthly
    # Audit-23.18 follow-up F9: replaced KXWTID/KXWTIM/KXWTIW with the
    # blanket KXWTI prefix. The previous entries were dead code —
    # Kalshi's actual daily-WTI series uses ticker `KXWTI-<date>-T<strike>`
    # (no D/M/W qualifier in the ticker). `KXWTID` matched 0 markets;
    # the bot was happily trading daily WTI despite the supposed
    # exclusion. The blanket `KXWTI` prefix catches all current and
    # future WTI cadences (daily, weekly, monthly, intraday) — they're
    # all news-driven (OPEC, EIA inventory, geopolitical headlines).
    "KXWTI",          # all WTI oil cadences — KXWTI, KXWTIW, KXWTIM
    "KXBRENT",        # Brent crude (any cadence)
    "KXALBUMEQUIV",   # music album equivalents
    # Audit-23.18 follow-up F9: REMOVED `KXAPRPOTUS` from this list.
    # The audit-23.18 addition was over-cautious. Empirically the bot's
    # lip_mm round-trip on KXAPRPOTUS-26MAY15 was PROFITABLE
    # (+12% annualized on the pre-flatten unrealised P&L; closed-leg
    # FIFO realised was positive). The accumulated -23 NO position
    # operators flagged was a CAP issue (older config had $25/event
    # cap that allowed multi-day position growth before tightening to
    # $5/event); NOT adverse selection. POTUS approval mids are
    # stable enough on intraday timescales for normal maker economics
    # to work — the original config comment was right. Per-event cap
    # + cross-strike correlation guard + dup-resting sweep now handle
    # the over-accumulation case without excluding the entire series.
    # ----------------------------------------------------------------
    # Audit-23.13: esports — single-team-fight loss flips a $0.85
    # favorite to $0.30 in seconds. Same gamma class as MLB props.
    # ----------------------------------------------------------------
    "KXDOTA2",
    "KXLOL",
    "KXCSGO",
    "KXCS2",
    "KXVALORANT",
    "KXVAL",
    "KXOVERWATCH",
    "KXR6",
    "KXROCKETLEAGUE",
    "KXSTARCRAFT",
    "KXFORTNITE",
    "KXAPEX",
    # In-play MMA/UFC and soccer goals — single-event variance
    "KXUFCFIGHT",
    "KXMMAFIGHT",
    "KXBELLATOR",
    "KXSOCCERGOAL",
    "KXEPLGOAL",
    "KXMLSGOAL",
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


# ---- Rebate qualifying fraction (audit-23.15) ---------------------------

# Empirical fraction of quote-seconds that ACTUALLY qualify for LIP
# rebate. Pre-fix the bot assumed 100% — every QUOTE_REFRESH_SECONDS
# of resting time counted toward expected rebate. Reality is lower for
# three reasons:
#   1. Cancel-replace creates a brief gap (~100ms-1s) per refresh where
#      the order is not live for the full snapshot second.
#   2. Two-sided TargetSize qualification (per
#      research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
#      § Validity) requires BOTH yes and no books to meet target — many
#      seconds fail this even on a healthy book.
#   3. DiscountFactor decay — at 1¢ inside we're at BBO but if a tighter
#      maker arrives we drop off reference price and earn fractional.
#
# 0.65 is conservative; the audit-23.14.1 shadow-vs-real comparison
# (when the operator does a manual cross-check) will inform a future
# calibration. Better to under-credit shadow rebate than to over-credit
# and have the operator size up on phantom income.
#
# DESIGN CHOICE (not from research): no paper directly measures this
# fraction on Kalshi LIP. Calibrated against the
# kalshi_lip_scoring_formula.md mechanics.
LIP_QUALIFYING_FRACTION: float = 0.65


# ---- Annualized return gate (audit-23.15) -------------------------------

# Minimum annualized return on locked capital for a LIP MM emission to
# be allowed. Mirrors FLB's TUNED_MIN_ANNUALIZED_EV_PCT (5%) but tuned
# lower because LIP MM's primary revenue (rebate) accrues PRE-FILL on
# resting orders — capital is only locked AFTER a fill, so the
# annualized math is conservative when applied to a quote that may
# never fill.
#
# The gate keeps far-out markets from being preferred over near-term
# ones on rebate alone. A market 60 days out with a $0.01 rebate /
# fill at $0.50 entry earns 0.01 / 0.50 × (365/60) ≈ 12.2% ann — fine.
# A market 200 days out with the same fill: 0.01 / 0.50 × (365/200) =
# 3.65% ann — passes but at the margin. A market 360 days out: 1%
# ann — fails this gate.
#
# This complements the MAX_HORIZON_DAYS hard filter (45) above:
# horizon hard-rejects beyond 45 days; this rate-gates within those
# 45 days based on actual EV-per-day.
#
# DESIGN CHOICE (not from research): same family as the FLB hurdle
# but scaled for LIP MM's revenue mix. Kept low (2%) to preserve
# existing emit behavior on legitimate LIP markets while catching
# the marginal capital-trap class.
MIN_LIP_ANNUALIZED_RETURN_PCT: float = 0.02


# ---- Max horizon to expiry (audit-23.14) --------------------------------

# Markets whose expiration is more than this many days away are NOT
# quoted by LIP MM. Pre-fix LIP MM had no upper horizon: a quote that
# eventually filled on a market resolving 8-9 months out locked the
# fill's capital for that entire window, well past any reasonable
# rebate-recovery horizon.
#
# Math: a LIP rebate of $0.01-0.05/day × N quote-seconds on a single
# market caps at ~$15-50/month even on the top pool. Settlement
# variance at p(1-p) × notional is dollar-magnitude immediate. On a
# market 8 months out at $0.20 entry, expected rebate income (~$200
# best case if held the full window) is dominated by settlement
# variance ~$80-160 — and pmq's bankroll-per-event cap means we
# can't accumulate the volume needed to make the rebate term
# dominant. CLAUDE.md P5 says capital lockup is the dominant cost on
# prediction markets; this constant enforces P5 on the quote side
# rather than relying on the (post-fill) per-event risk cap.
#
# Choice of 45: covers most weekly/monthly Kalshi markets (FOMC at
# 45d, monthly weather, recurring policy questions) without forking
# into the long-tail futures-style markets that resolve in Q2/Q3
# next year. Operators with long-running positions like POTUS
# approval Q3-2027 markets can raise this manually; the default
# stays conservative.
#
# DESIGN CHOICE (not from research): same kill-criterion logic as
# FLB's TUNED_MAX_TTR_DAYS=30 but slightly looser because LIP MM's
# quote TTL is short (90s evict) so it accumulates fewer units per
# market than FLB.
MAX_HORIZON_DAYS: float = 45.0
