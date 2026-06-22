"""Tuned FLB parameters.

The original grid-search config (audit-9, kelly=0.125, max_ttr=180d,
favorite ∈ [0.78, 0.99]) has been progressively tightened since the
strategy went live; the constants below are authoritative. See the
TUNED_* values for the current settings and the per-block comments
for the audit that set each one. Recent audits:
  - audit-23.x: favorite cap 0.99 → 0.97, kelly 0.125 → 0.25,
    max_ttr 180d → 30d, edge floor + annualized-EV gate, TTR
    minimum 60min.
  - audit-26: favorite floor 0.78 → 0.75 (volume compounding),
    longshot ceiling 0.22 → 0.25 (symmetric), tier-differentiated
    spread cap 2¢/3¢/4¢.

Override at runtime by passing params explicitly to FLBResidualStrategy.
"""
from __future__ import annotations

from decimal import Decimal


# Grid-search winner — kept as Decimals where prices live in Decimal land.
#
# Symmetric range (operator decision 2026-05-08): favorite 0.70–0.99,
# longshot 0.01–0.30 = (1 − 0.70). Reasoning: the entry filter is
# only a pre-screen — the substantive filter is the Bayesian
# calibrator's CI-lower edge against `edge_floor=$0.005` plus the
# `min_annualized_ev_pct=1%` capital-lockup gate. Marginal markets
# in the 0.22-0.30 longshot band will be rejected by those gates if
# their statistical edge doesn't clear the floor; including them in
# the entry filter just lets the calibrator make the call rather
# than excluding them by hand-tuned heuristic.
#
# Bürgi/Deng/Whelan 2025 Table 4 stratifies the favorite price space:
#     [0.70, 0.80) → paper win rate 78%
#     [0.80, 0.90) → 88%
#     [0.90, 0.95) → 95%
#     [0.95, 0.99) → 98%
# Symmetric longshot bands: [0.01, 0.05), [0.05, 0.10), [0.10, 0.20),
# [0.20, 0.30). Bürgi data on these is thinner but the regression is
# a single linear fit across [0,1].
# Audit-23.11: lowered 0.85 -> 0.78 (and longshot 0.15 -> 0.22) per
# user direction. Bürgi/Deng/Whelan 2025 Table 4 col 1:
#     [0.70, 0.80)   paper_wr 78%
#     [0.80, 0.90)   paper_wr 88%
#     [0.90, 0.95)   paper_wr 95%
#     [0.95, 0.99)   paper_wr 98%
#
# Audit-26 (volume-compounding): lowered 0.78 → 0.75. The 0.75-0.78
# band sits inside Bürgi's [0.70, 0.80) bin (paper_wr 78%), so the
# BIN AVERAGE win-rate is 78% for any quoted price in [0.70, 0.80).
# At price 0.75 the expected edge from the bin average is +3¢ — same
# magnitude as 0.85 in the [0.80, 0.90) bin (88-85=+3¢). Above-bin
# operator chose 0.78 conservatively assuming linear win-rate scaling
# WITHIN the bin (edge=0 at the bin floor), but the Bayesian
# calibrator handles within-bin variation continuously; the band is
# a structural Bürgi-applies filter, not a sufficient-edge gate.
# Empirical small-sample evidence in [0.75, 0.80): 3 fills, 100%
# hit, +32% ROI (audit-26 review). 0.75 stops short of Bürgi's full
# 0.70 floor because the [0.70, 0.75) sub-band has too few fills
# (n=1, 1 loss) and kalshi-flb's empirical tuning landed at 0.78.
# Lowering to 0.75 expands the eligible universe ~30% with research
# + small-sample empirical backing while staying above the
# research-thin 0.70 cliff.
TUNED_FAVORITE_MIN_PRICE = Decimal("0.75")
# Audit-23.13: lowered upper bound 0.99 → 0.97. Bürgi 95-99¢ band
# has paper_wr=98%, so edge=paper_wr-price is NEGATIVE above 0.98:
#   p=0.97 → edge +1¢   ✓
#   p=0.98 → edge  0¢   (breakeven)
#   p=0.99 → edge -1¢   ✗ (structurally negative)
# Plus risk:reward at 0.99 is 99:1 — one wrong call wipes 99 wins.
# The Bayesian calibrator's "+0.5¢" reads at 0.99 are calibrator
# overconfidence on a single market against the band's empirical
# loss expectation. 0.97 keeps a safety margin below band breakeven.
TUNED_FAVORITE_MAX_PRICE = Decimal("0.97")
TUNED_LONGSHOT_MAX_PRICE = Decimal("0.25")  # = 1 - TUNED_FAVORITE_MIN_PRICE (audit-26: 0.22 → 0.25)
TUNED_LONGSHOT_MIN_PRICE = Decimal("0.03")  # = 1 - TUNED_FAVORITE_MAX_PRICE
# Audit-23.10: lowered 180 -> 30 days. Per CLAUDE.md P5 capital lockup
# is the dominant cost. Empirical CLV-by-TTR shows 1-7d bucket has the
# highest ROI (+15.72%), 6-24h is +12.28%, but >30d markets are
# capital-locked at 5% per-event with thin per-day return. Bürgi's
# residual region is Phase 2 (mid-life), captured in 30d.
TUNED_MAX_TTR_DAYS = 30
# Audit-23.11: 0.125 -> 0.25 (Thorp 1/4 Kelly, the standard
# professional-bettor recommendation). Per CLAUDE.md §E default. The
# 0.125 inheritance from kalshi-flb was conservative-by-default, but
# the project has THREE layers of downside protection:
#   1. per-event cap (5% bankroll) bounds single-event drawdown.
#   2. Bayesian calibrator's CI-lower (95% confidence) discounts edge.
#   3. Forward-test gate (n>=30 settled fills + positive CLV) blocks
#      promotion if the live edge isn't materializing.
# At 1/4 Kelly we capture ~75% of full-Kelly long-run growth with HALF
# the variance vs full Kelly. Doubling from 1/8 -> 1/4 doubles position
# size on positive-edge trades and meaningfully accelerates compound
# growth on a small bankroll. (Half Kelly is the next jump up; we
# stop at 1/4 because per-event cap already rate-limits exposure.)
TUNED_KELLY_FRACTION = 0.25
# (audit-59: removed TUNED_NOMINAL_QUOTE_SIZE + TUNED_LONGSHOT_GUARD_MIN_PRICE
# — both were ported from kalshi-flb but never read by pmq. Sizing is Kelly
# via src/core/sizing.py; there is no nominal-quote-size or longshot-guard
# code path.)
# Audit-23.10: tried scaling edge floor by 1.5% of cost; reverted in
# audit-23.10b because the Bayesian calibrator's CI-lower edge is
# already a conservative estimate (95% confidence). Layering a 1.5%
# rel floor blocked emission across all profitable bands. KXLLM1-class
# thin-edge trades are filtered via EXCLUDED_SERIES_PREFIXES instead.
TUNED_EDGE_FLOOR_DOLLARS = Decimal("0.003")
# Audit-23.10: 1% -> 5%. T-bill is ~5% — anything below is opportunity
# loss. Capital lockup at 5% per-event cap on a 30-day market means
# locking $50 for 30d earning <1% = $0.04 EV: not worth the variance.
TUNED_MIN_ANNUALIZED_EV_PCT = 0.05

# ---- Audit-73: Lever 1 of notes/flb_recalibration_plan_2026-06-07.md ----
# SIZING edge z-score. The ENTRY GATE keeps the calibrator's 1.96σ
# CI-lower edge (95% one-sided) — gate-conservatism is untouched. But
# feeding that same 1.96σ edge to Kelly systematically under-sized:
# the trigger for relaxing it ("≥100 settled fills on the clean
# allowlist AND positive avg CLV") fired on 2026-06-12 with n=108 /
# +$0.127/ct / 38-of-41 markets / 5 weeks of monotonically rising
# weekly P&L. 1.0σ ≈ 84% one-sided confidence — Kelly sizes off a
# still-conservative edge while roughly doubling deployed size per
# market (the dominant throughput constraint; caps still bind on top).
# Set back to 1.96 to restore the pre-audit-73 sizing.
#
# REVERTED 2026-06-21: the audit-73 precondition has inverted. The
# per-market edge halved (settled allowlisted favorite win-rate vs
# price-implied breakeven: +7.7pp all-time → +2.9pp last 2wk), W25 is
# the first negative weekly CLV (-$0.0507/ct) after the 5 rising weeks,
# and last-7d realised was -$63. Kelly discipline: when the edge that
# justified upsizing reverses, size comes back down. Back to the
# conservative 1.96σ sizing basis; the entry gate was always 1.96σ, so
# the emission set is unchanged — only deployed size shrinks (~halves).
SIZING_EDGE_Z = 1.96
# The gate z the calibrator's CI bounds are built with (fixed by
# CalibrationResult's 95% interval; used to document intent only).
GATE_EDGE_Z = 1.96


# ---- Audit-25 RETURN-INCREASE: TTR-aware edge floor ----
#
# The Bayesian calibrator's `edge_lo` (95% CI lower bound) is
# systematically conservative — see the audit-23.11 empirical
# TTR-bucketed data:
#
#   1-6h:  realized ROI +0.89%, avg fill $0.85 ⇒ realised cents ≈ $0.008
#   6-24h: realized ROI +12.28% ⇒ realised cents ≈ $0.104
#   1-7d:  realized ROI +15.72% ⇒ realised cents ≈ $0.133
#
# All three buckets had edge_lo passing the $0.003 floor at entry,
# but the REALIZED edge on long-TTR markets was 15-40x larger than
# the floor. This means the calibrator is most conservative on the
# highest-ROI bucket — and the static $0.003 floor blocks marginal
# long-TTR opportunities that would have realised ~$0.13/contract.
#
# Della Vedova 2026 §4.6 + §5.1 documents the structural mechanism:
# ~70% of bot edge is lifecycle timing — early entry catches residual
# mispricing before discovery-phase compression. Empirically (OUR
# audit-23.11 FLB fills, not Della Vedova's data): a long-TTR
# favorite with edge_lo=$0.0018 outperforms a 1h favorite with
# edge_lo=$0.005. DV provides the mechanism (edge collapses near
# resolution); the per-bucket ROI numbers above are FLB-specific.
#
# Implementation: keep the $0.003 floor for short-TTR (where the
# audit-23.11 ROI was marginal) and relax to $0.0015 for the
# sweet-spot bucket (≥ LIFECYCLE_FULL_SIZE_DAYS = 5d). The midband
# (1-5d) interpolates linearly.
#
# Safety properties:
#   - Floor never goes BELOW $0.0015 (50% of base). The calibrator's
#     SE is the deeper safety — edge_lo is CI-lower already.
#   - Sweet-spot relaxation only kicks in beyond 1d TTR. The 1h-1d
#     band keeps the full floor (audit-23.11 showed this band is
#     marginal even with the current threshold).
#   - lifecycle_multiplier still SHRINKS short-TTR size, so the
#     combined effect is: short-TTR trades stay rare (high bar
#     to enter) AND small when they do; long-TTR trades become
#     more accessible AND full-sized.
# Audit-28b: redesigned curve. Three regions:
#   1. ≤6h ("intraday near-final"): high bar $0.006. Demands the
#      calibrator's edge_lo be 2× the base — only enter when FLB
#      has genuinely accumulated edge at this short horizon,
#      not when the calibrator is just emitting its prior.
#      SVI/KXTRUEV would both have been BLOCKED under this floor.
#   2. 6h-5d ("ramp"): linear interpolation from $0.006 down to
#      the audit-25 sweet-spot floor of $0.0015. The bar relaxes
#      gradually as TTR grows and the calibrator's conservative
#      bias (audit-25) compensates.
#   3. ≥5d ("Della Vedova sweet spot"): floor at $0.0015. Audit-25
#      empirical data: 1-7d bucket realised +15.72% ROI at this
#      relaxed floor.
EDGE_FLOOR_SHORT_TTR_DOLLARS = Decimal("0.006")     # ≤6h floor (2× base)
EDGE_FLOOR_SWEET_SPOT_DOLLARS = Decimal("0.0015")   # ≥5d floor (half base)
EDGE_FLOOR_SHORT_TTR_DAYS = 0.25                    # 6h — intraday cutoff
EDGE_FLOOR_RELAX_FULL_DAYS = 5.0                    # ≥5d → relaxed floor


def edge_floor_for(ttr_days):
    """Return the per-TTR edge floor as a Decimal.

    Audit-28b curve (replaces the audit-25 design):

      ≤ EDGE_FLOOR_SHORT_TTR_DAYS   (≤ 6h)    → $0.006  (intraday quality bar)
      ≥ EDGE_FLOOR_RELAX_FULL_DAYS  (≥ 5d)    → $0.0015 (long-TTR relaxed)
      between (6h to 5d)                       → linear interpolation

    Why intraday gets the highest bar:
      The calibrator's edge_lo at short TTR is close to truth
      (Della Vedova: edge collapses near resolution, so the
      observed residual ≈ what remains). The bot should only
      enter intraday when the OBSERVED residual is large — that
      means the FLB has genuinely accumulated at the current price.

    Why long-TTR gets the lowest bar:
      Audit-25: calibrator is systematically conservative on
      long-TTR (Della Vedova lifecycle premium not modeled). A
      long-TTR favorite with edge_lo=$0.0018 realised +15.72% ROI
      empirically. The bot can trust the prior more here.

    Bad input (None / negative / NaN) → highest floor (fail-CLOSED).
    """
    if ttr_days is None:
        return EDGE_FLOOR_SHORT_TTR_DOLLARS
    try:
        d = float(ttr_days)
    except (TypeError, ValueError):
        return EDGE_FLOOR_SHORT_TTR_DOLLARS
    if d != d or d <= EDGE_FLOOR_SHORT_TTR_DAYS:
        return EDGE_FLOOR_SHORT_TTR_DOLLARS
    if d >= EDGE_FLOOR_RELAX_FULL_DAYS:
        return EDGE_FLOOR_SWEET_SPOT_DOLLARS
    # Linear interpolation between (6h, $0.006) and (5d, $0.0015)
    span = EDGE_FLOOR_RELAX_FULL_DAYS - EDGE_FLOOR_SHORT_TTR_DAYS
    frac = (d - EDGE_FLOOR_SHORT_TTR_DAYS) / span
    base = float(EDGE_FLOOR_SHORT_TTR_DOLLARS)
    sweet = float(EDGE_FLOOR_SWEET_SPOT_DOLLARS)
    interp = base + (sweet - base) * frac
    return Decimal(str(round(interp, 6)))


# ---- Lifecycle-timing Kelly multiplier (audit-25; audit-49 citation cleanup) ----
#
# What Della Vedova 2026
# (research/papers/dellavedova_2026_execution_not_information.pdf) actually
# claims (re-read 2026-05-28 to scrub a loose citation in the audit-25
# original comment):
#   - §4.6 decomposition: bot ROI splits ~70% lifecycle timing /
#     ~30% within-period (limit-order placement). Shared variance
#     with forecasting is <4% — execution is nearly orthogonal to
#     directional accuracy.
#   - §5.1: edge is LARGEST far from resolution and SMALLEST near it.
#     Median profitable bot trade is 8.1 days before resolution
#     (vs 3.1 days for active retail). Trades entered <1 day before
#     resolution have markedly lower realised edge even when the
#     Bayesian calibrator emits the same edge_lo.
#   - §5.3 Table 6: bot edge persists across all DTR buckets but is
#     STRUCTURALLY LARGER in the long-DTR buckets (30-90d, 90-365d,
#     >365d). DV's empirical "sweet spot" is long-DTR, not 1-7d.
#
# What our `lifecycle_multiplier` does and why it's consistent with DV:
#   We shrink Kelly when TTR is SHORT and keep full Kelly when TTR is
#   long. DV documents edge collapse near resolution, so penalising
#   late-stage entries with a smaller position is structurally aligned
#   — we're sizing DOWN where DV documents less edge. We are NOT sizing
#   UP late-stage entries; the multiplier is bounded in [FLOOR, 1.0].
#
# What is NOT from Della Vedova (audit-49 correction):
#   The "1-7d realised +15.72% ROI" line below is OUR empirical
#   observation from audit-23.11's FLB-specific TTR-bucketed fills,
#   not a Della Vedova finding. The 5d FULL_SIZE floor is OUR design
#   choice calibrated to DV's 8.1d median, but the specific curve is
#   ours. DV is the mechanism citation (edge decays toward resolution),
#   not the curve-shape endorsement.
#
# Empirical TTR-bucketed FLB ROI from the audit-23.11 changelog (OUR
# data, not Della Vedova's) — same observations that drove the 60-min
# lower bound + 30-day upper bound:
#     <1h:    ROI -1.65%   (blocked by MIN_TTR_MINUTES=60)
#     1-6h:   ROI +0.89%   (kept but marginal)
#     6-24h:  ROI +12.28%
#     1-7d:   ROI +15.72%  (FLB empirical peak — note: DV's own
#                           "sweet spot" is structurally long-DTR
#                           (>30d) per his §5.3 Table 6; our 1-7d
#                           peak reflects FLB's specific microstructure
#                           where the calibrator's prior under-prices
#                           medium-horizon favorites)
#     7-30d:  unobserved at the time but capped by MAX_TTR_DAYS
#
# The implementation strategy: leave the calibrator's `edge_lo`
# untouched (it's the canonical edge estimate, used by both the
# annualized-EV gate and downstream sizing), and apply a separate
# multiplier to Kelly sizing for short-TTR markets. This is the
# safest possible integration:
#
#   - Never INCREASES position size beyond what Kelly would deploy.
#   - Sweet-spot trades (TTR ≥ LIFECYCLE_FULL_SIZE_DAYS) are unchanged
#     (multiplier = 1.0).
#   - Shorter-TTR trades get a proportional size reduction matching
#     the empirical ROI gap.
#   - Does not change which markets pass filters (no feedback into
#     the annualized-EV gate or edge floor).
#   - Reverts trivially: set LIFECYCLE_SIZE_FLOOR = 1.0 to disable.
#
# Curve choice: piecewise linear from a floor at the lower end of the
# kept band (1-6h) to 1.0 at the sweet spot. Continuous (no cliff at
# bucket boundaries) so a market with TTR right at the boundary
# doesn't get a 0.4 vs 1.0 step jump.
#
# Tuned constants below are calibrated to the empirical ROI gap:
#   ROI(1-6h) / ROI(1-7d) ≈ 0.89 / 15.72 ≈ 0.057, but the sample is
#   small (n=64 at 1-6h vs n=7 at 1-7d). A floor of 0.40 is more
#   conservative than the raw ratio — we don't want to reduce position
#   size to a point where it never accumulates statistical evidence.
#   At 0.40 floor + per-event cap, a short-TTR trade still earns
#   meaningful per-contract economics while sizing reflects the
#   weaker empirical confidence.

# Below this TTR the multiplier hits its FLOOR. Matches the existing
# MIN_TIME_TO_RESOLUTION_MINUTES (60 min = 1/24 day).
LIFECYCLE_SHORT_TTR_DAYS = 1.0 / 24.0  # 1 hour

# At or above this TTR the multiplier is 1.0 (no reduction). Della
# Vedova's median profitable bot trade is 8.1d (his §5.1) — using 5d
# as the FULL_SIZE floor stays slightly below his median so we don't
# under-size most candidates while still catching the "edge collapses
# near resolution" regime. (DV's own data shows edge largest in
# >30d buckets; we don't reach for those because the annualized-EV
# gate + 30d MAX_TTR already filter them.) The annualized-EV gate
# also filters thin-edge long-TTR markets before they hit this curve.
LIFECYCLE_FULL_SIZE_DAYS = 5.0

# Minimum multiplier at the short end. 0.4 = -60% size reduction for
# 1-hour-TTR markets. See empirical justification above.
LIFECYCLE_SIZE_FLOOR = 0.40

# Universe-ranker bonus exponent. When the watchlist is bandwidth-
# limited (LIP universe probe = 200 markets), FLB's universe
# contributor sorts candidates by `edge_lo × lifecycle_priority(ttr)`
# so longer-TTR favorites get scheduled first WITHIN the same edge
# band. Exponent < 1.0 dampens the effect so a tiny-edge long-TTR
# market doesn't crowd out a fat-edge short-TTR one. Pinned to the
# multiplier curve so the priority sort is consistent with the
# sizing curve.
LIFECYCLE_PRIORITY_EXPONENT = 0.5


def lifecycle_multiplier(ttr_days: float) -> float:
    """Lifecycle-timing Kelly multiplier (audit-25; audit-49 citation cleanup).

    Mechanism citation: Della Vedova 2026 §5.1 — edge collapses near
    resolution; bot edge ~70% lifecycle timing per §4.6. Curve shape
    is OUR design (calibrated to audit-23.11 empirical FLB ROI), not
    a direct DV prescription; see the block comment above for the
    citation breakdown.

    Returns a scalar in ``[LIFECYCLE_SIZE_FLOOR, 1.0]`` that callers
    multiply by their Kelly-derived contract count. The multiplier is
    NEVER >1.0 — short-TTR trades shrink, longer-TTR trades stay at
    the Kelly target.

    Curve:
      ttr_days <= LIFECYCLE_SHORT_TTR_DAYS  ⇒ LIFECYCLE_SIZE_FLOOR
      ttr_days >= LIFECYCLE_FULL_SIZE_DAYS  ⇒ 1.0
      between  ⇒ linear interpolation

    NaN / negative / None inputs return 1.0 (no penalty — fail-OPEN
    on bad input is intentional; the existing MIN_TIME_TO_RESOLUTION
    gate already handled the malformed-data class).
    """
    if ttr_days is None:
        return 1.0
    try:
        d = float(ttr_days)
    except (TypeError, ValueError):
        return 1.0
    if d != d:  # NaN check
        return 1.0
    if d <= LIFECYCLE_SHORT_TTR_DAYS:
        return float(LIFECYCLE_SIZE_FLOOR)
    if d >= LIFECYCLE_FULL_SIZE_DAYS:
        return 1.0
    # Linear interpolate from FLOOR @ SHORT_TTR_DAYS to 1.0 @ FULL_DAYS
    span = LIFECYCLE_FULL_SIZE_DAYS - LIFECYCLE_SHORT_TTR_DAYS
    frac = (d - LIFECYCLE_SHORT_TTR_DAYS) / span
    return float(LIFECYCLE_SIZE_FLOOR + (1.0 - LIFECYCLE_SIZE_FLOOR) * frac)


def lifecycle_priority(ttr_days: float) -> float:
    """Universe-ranker companion to ``lifecycle_multiplier``. Returns
    a value in ``[0, 1]`` derived from the same curve but with a
    dampening exponent so the universe sort doesn't completely
    crowd out short-TTR opportunities — they still get scheduled,
    just after longer-TTR siblings in the same edge band."""
    base = lifecycle_multiplier(ttr_days)
    if base <= 0:
        return 0.0
    return float(base ** LIFECYCLE_PRIORITY_EXPONENT)


# ---- Near-expiry filter (session-19 audit) ----
# Skip new entries on markets resolving within this many MINUTES.
#
# Why: late-stage sports props (and other event-driven binaries) have
# high information asymmetry — people watching the game know more than
# the bot, and mid moves rapidly with each pitch / play. Opening a
# short on YES at $0.05 with 30 min to go is exactly when the bot is
# most adversely-selected. The user-flagged 2026-05-09T03:43 trades
# (KXMLBHR-... SELL YES @ $0.05) lost -490% MTM almost immediately
# because a pitcher gave up multiple at-bats with HR potential late
# in a game.
#
# Bürgi 2025 §3 finds residual ψ is computed across ALL horizons but
# notes adverse selection is concentrated near close. kalshi-flb
# enforces a similar 60-min "min ttc" via its per-tier filter chain
# (`scanner.py:316-359`).
#
# Default: 60 min. Lower for slow-resolving markets (politics/macro
# don't have intra-period information shocks); higher for fast-event
# markets (in-game sports props are the dangerous case).
# Audit-23.11: 360min -> 60min (1h). Volume × edge math from the same
# empirical CLV-by-TTR data:
#     <1h:    ROI -1.65%, n=34, $234 cost  -> -$3.86 EV  (BLOCK)
#     1-6h:   ROI +0.89%, n=64, $440 cost  -> +$3.92 EV  (KEEP)
#     6-24h:  ROI +12.28%, n=4,  $50 cost  -> +$6.14 EV  (KEEP)
#     1-7d:   ROI +15.72%, n=7,  $80 cost  -> +$12.6 EV  (KEEP)
# At 6h floor we capture only $18.7 EV on $130 deployed (n=11).
# At 1h floor we capture $22.6 EV on $570 deployed (n=75) — same edge
# % but 4x the volume = 4x the compound growth. The 1h floor surgically
# blocks just the negative-EV <1h bucket where adverse selection
# from informed traders dominates (Bürgi Phase-3 compression).
#
# Audit-24 P10 (2026-05-15) considered + REJECTED a 24h floor.
# Audit-28 (2026-05-19) raised 60min → 720min after KXTRUEV.
# Audit-28b (2026-05-19, same day) REVERTED 720 → 60 per operator
# directive. The TTR floor is a blunt instrument; the correct
# discriminator is whether FLB has actually accumulated edge at
# the current price, not just how much time is left. Intraday
# entries are GOOD when the residual is real (favorite stuck at
# $0.85 with edge_lo > $0.006 means retail compression hasn't
# happened) and BAD when they're noise (favorite at $0.85 with
# edge_lo at $0.003 floor — calibrator is matching its prior
# without market confirmation).
#
# The post-revert mechanism: TUNED_MIN_TTR_MINUTES stays at 60min
# (block only the last hour where Bürgi MAE collapses sharply),
# BUT edge_floor_for() now demands DOUBLE the edge on ≤6h trades
# (see EDGE_FLOOR_SHORT_TTR_DOLLARS = $0.006). The intraday gate
# is now quality-based, not time-based.
#
# Empirical rationale:
#   - Audit-23.11: <1h ROI -1.65%, 1-6h +0.89%, 6-24h +12.28%,
#     1-7d +15.72%. The per-dollar quality jump is at the 6h mark.
#   - SVI/KXTRUEV both entered at edge_lo ~$0.003 (right at the
#     old floor). At a $0.006 floor neither would have passed.
#   - Della Vedova §5.1: edge collapses near resolution. The 60min
#     floor still blocks the final-hour zone.
#   - Lifecycle multiplier (0.46× at 1h → 1.0× at 5d) provides
#     a second SIZE-based shrinker on short-TTR entries.
#
# Three layers now compose:
#   1. MIN_TTR_MINUTES = 60       — hard floor (Della Vedova final-hour)
#   2. edge_floor_for short-TTR    — 2× quality bar (intraday filter)
#   3. lifecycle_multiplier        — 0.4× Kelly at 1h (size shrinker)
TUNED_MIN_TTR_MINUTES = 60


# ---- CATEGORY-AWARE TTR FLOOR (audit-30 P15 / P16) -----------------------
#
# SEMANTICS OF "TTR" IN THIS BOT (audit-30 P17 clarification):
# ----------------------------------------------------------------
# TTR = "time until the binding deadline", computed by
# `_time_horizon_acceptable` as:
#   minutes = (effective_deadline - now) / 60
# where `effective_deadline` = min(close_time, expected_expiration_time)
# (see src/core/deadlines.py).
#
# What "binding deadline" means PER MARKET TYPE:
#   - Tennis single-match (Sports, can_close_early=True):
#       eet = MATCH START time; close_time = tournament-end fallback.
#       effective_deadline = match start. TTR = "minutes until match
#       starts." MIN_TTR=360 ⇒ "must be ≥6h BEFORE the match begins."
#       Verified empirically on KXATPMATCH-26MAY21BUSHUM-HUM:
#       eet=2026-05-21T13:00Z = match start.
#   - NBA series-score / IPL playoff / championship (Sports, multi-day):
#       eet = SERIES END date; close_time same. effective_deadline =
#       series end. TTR = "minutes until series completes." MIN_TTR=360
#       always satisfied (these are days out).
#   - Hearing-tied mention (Mentions, can_close_early=True):
#       eet = HEARING START time. effective_deadline = hearing start.
#       MIN_TTR=240 ⇒ "must be ≥4h before the hearing convenes."
#   - Politics deadline (e.g., "Will Trump sign EO by Jun 1?"):
#       close_time = the strike-specific deadline (Jun 1 03:59Z).
#       eet = LATEST expiration across all event siblings (Jan 1, 2027).
#       effective_deadline = close_time (the earlier of the two).
#       TTR = "minutes until the deadline."
#   - Companies (e.g., KXSPACEXCOUNT month-end count):
#       close_time = month-end; eet = same. TTR = "minutes until
#       month-end." Static announcement regime, 60-min floor sufficient.
#
# A maker quote at TTR=400min on a tennis market means "the match starts
# in 6h 40m". This is OUTSIDE the toxic 0-3h pre-match warmup window
# where lineup announcements, scratches, and sharp warmup-observation
# arrive faster than Kalshi prices update.
#
# The 60-min global floor is correct for politics deadlines, scheduled
# launches (SpaceX), and any market whose resolution is a static announce
# (CPI release at 8:30 ET, Trump signing/not by Jun 1, etc.). For these the
# closer to deadline we get, the LESS uncertainty remains — exactly the
# regime where Bürgi's residual edge realises cleanly.
#
# It's WRONG for Sports — specifically scheduled-event markets where
# resolution requires an actual game/match to PLAY. The 0-3h pre-event
# window is when:
#   (a) Lineup announcements, scratches, withdrawals arrive (Kalshi
#       isn't a real-time newswire — sharps know first).
#   (b) Sharp money positions on warmup observation (e.g. obvious knee
#       injury during pre-match hit).
#   (c) The bot's MAKER quote sits stationary while informed flow
#       crosses it from the wrong side — textbook adverse selection.
# A 60-min floor still admits our quote into this zone. Lifting it to
# ~4-6h matches "skip the pre-event info-arrival window."
#
# Sports markets that span MULTI-DAY (NBA series-score, IPL playoff
# qualification, championship outcome) are NOT subject to the same
# info-flow regime — they resolve over days, not minutes. The TTC of
# those markets is naturally large (>24h) so the floor doesn't bind.
#
# Live regression that motivated this floor:
#   KXATPCHALLENGERMATCH-26MAY21MUKGRA-GRA (Gray vs Mukund): bot
#     bought YES at $0.81 with 26min TTE — quoted into the warm-up
#     info zone, price collapsed to $0.44 during live play before
#     recovering to settle YES. Won by luck, not by edge.
#   KXITFMATCH-26MAY21MUESUL-MUE (Mueller vs Sultanov): bot bought
#     NO (favorite) at $0.90 with 4h09m TTE — would have been
#     blocked by a 6h Sports floor. Pre-fix passed the 60-min gate.
#
# Audit-34 (2026-05-23) — operator tightened Sports from 6h to 12h
# after KXITFWMATCH-26MAY23GRAWER-WER. The bot signal-flooded the
# 7.7h → 6.0h band for 90+ minutes and filled 5 NO @ $0.79 RIGHT
# AT the 6h boundary (`360 < 360` is False, so the check passed).
# Operator's intent was for the bot NOT to trade in the "about to
# close" window. 6h is technically outside the 0-3h toxic zone but
# operator-uncomfortable: WT/ATP ITF matches typically post lineups
# / warmup info 4-8h pre-event, well inside the 6h cushion.
#
# 12h gives 9h above the toxic zone:
#   - Still admits "tomorrow's match" entries seen overnight (24h TTR).
#   - Still admits multi-day sports markets (days out, doesn't bind).
#   - Blocks the GRAWER-WER class of "fills RIGHT at the wire"
#     where the bot quotes for hours hoping to be hit, getting
#     filled at the worst moment.
#
# Default before this raise: 6 hours. Sized to (a) firmly clear the
# typical 1-3h warm-up info zone, (b) admit "tomorrow's match"
# entries seen overnight (TTC = 12-24h), (c) admit multi-day sports
# markets unchanged. Operator can tighten this further if Sports
# trades still show negative cumulative edge in future audits.
CATEGORY_MIN_TTR_MINUTES = {
    "Sports": 12 * 60,
    # P16 add: scheduled-event mention markets (hearings, debates, SOTU,
    # press conferences) have the same toxic 0-3h pre-event regime as
    # Sports. KXHEARINGMENTION-26MAY21-ATC is a live example: hearing
    # tomorrow at 14:00 UTC; final 1-3h before the hearing starts is
    # when real-time transcription services and live listeners know
    # outcomes as they happen, while our maker quote sits stationary.
    #
    # WINDOW mentions (KXTRUMPMENTION — "will Trump mention X today
    # over a 24h window") are NOT scheduled-event-tied and the
    # last-N-hour info regime doesn't apply — news arrival is the
    # relevant signal, which is already gated by news_killswitch
    # (audit-26 MIN_KEYWORD_MATCHES=3 + 300s cooldown).
    #
    # 4h chosen as a moderate floor: blocks the worst pre-hearing
    # window without losing the all-day TRUMPMENTION trading window
    # (which has been empirically profitable per audit-26 — 11 fills,
    # 100% hit, +$6.56 net). Conservative; tighten if hearing-style
    # mention trades show negative cumulative edge in future audits.
    "Mentions": 4 * 60,
}


# ---- audit-75: FAIL-CLOSED category fallback for the TTR floor --------------
#
# CATEGORY_MIN_TTR_MINUTES is keyed on the LIVE Kalshi event category, which the
# runner hydrates via KalshiClient._category_for_event (GET /v2/events, cached
# per event). That hydration is fail-OPEN: a transient fetch failure caches
# None for the process lifetime, and `CATEGORY_MIN_TTR_MINUTES.get(m.category
# or "", 60)` then silently drops a SPORTS market to the 60-min global floor —
# re-opening the toxic 0-3h pre-event info window the 12h Sports floor exists to
# block (lineup/scratch/warmup adverse selection). audit-74 measured the gap as
# latent (median hold 26h, no losses traced to it) but it is a real fail-open in
# a safety guard.
#
# Fix: when the hydrated category is missing, INFER it from the allowlisted
# series prefix. We already KNOW (via the allowlist) that KXWNBAGAME etc. are
# event-driven sports. This can only RAISE the floor (more conservative), never
# lower it — so it cannot admit a trade the category path would have blocked.
#
# Scope is deliberately narrow + unambiguous:
#   - SPORTS: every allowlisted binary head-to-head GAME/MATCH winner. Their
#     binding deadline is a scheduled match/game start; the 12h floor only binds
#     within 12h of it (multi-day series are days out → unaffected).
#   - Scheduled-event MENTIONS: ONLY KXHEARINGMENTION (hearing start = scheduled
#     event, 4h floor). All-day WINDOW mentions (KXTRUMPMENTION / KXPERSONMENTION)
#     are intentionally NOT here — they have no pre-event window and rely on
#     news_killswitch; inferring "Mentions" for them would wrongly shrink their
#     (profitable) trading window.
SPORTS_SERIES_PREFIXES: tuple[str, ...] = (
    "KXATPMATCH", "KXIPLFINALS", "KXIPLPLAYOFF", "KXWNBAGAME", "KXNCAABBGAME",
    "KXMLBGAME", "KXNBAGAME", "KXNHLGAME", "KXNFLGAME", "KXNCAAFGAME",
    "KXIIHFGAME", "KXNCAASBGAME", "KXVBAGAME", "KXGBLGAME", "KXT20MATCH",
    "KXATPDOUBLES", "KXWTADOUBLES", "KXCHESSMATCH",
)
# audit-84: empty — the whole utterance-mention class (incl. the "scheduled"
# KXHEARINGMENTION) is now denylisted, so no allowlisted series needs the
# Mentions pre-event TTR floor. Kept as a hook for any future genuinely-
# scheduled, NON-speech-act event class that warrants the floor.
SCHEDULED_MENTION_SERIES_PREFIXES: tuple[str, ...] = ()


def inferred_event_category(market_ticker: str) -> Optional[str]:
    """Fail-CLOSED category inference for the TTR-floor lookup, used ONLY when
    Kalshi's event category did not hydrate (None/empty).

    Returns 'Sports' / 'Mentions' for the event-driven allowlisted series whose
    pre-event info window must be skipped; None otherwise (→ unchanged 60-min
    global floor). Prefix-matched against the allowlisted sports/scheduled-mention
    series, so it can only ever make the floor MORE conservative.
    """
    if not market_ticker:
        return None
    if any(market_ticker.startswith(p) for p in SPORTS_SERIES_PREFIXES):
        return "Sports"
    if any(market_ticker.startswith(p) for p in SCHEDULED_MENTION_SERIES_PREFIXES):
        return "Mentions"
    return None


# ---- TIER-AWARE FILTER CHAIN (session-19 port from kalshi-flb) ----
#
# Ported from kalshi-flb/config/strategy.yaml after a deep audit of
# scanner.py:99-108 (tier_from_ttc) and 316-449 (filter chain). Source
# values cited in the parallel audit report; rationale is in each
# constant's docstring.
#
# Two-tier dimensions:
#   1. DURATION tier (drives this filter chain):
#      short_term:  ttc <= 24h
#      medium_term: 24h < ttc <= 168h (7d)
#      long_term:   ttc > 168h OR ttc unknown
#   2. FEE tier (drives fee math + ranker tiebreak):
#      'quadratic' / 'quadratic_with_maker_fees' / 'flat'
#      Lives on the SERIES, hydrated by KalshiClient.
#
# Per-duration-tier filter values (kalshi-flb yaml:153-336):

# tier_from_ttc helper
def tier_from_ttc_hours(ttc_hours):
    """Classify a market's duration tier from time-to-close in hours.
    None falls through to long_term (most-conservative gate).
    Source: kalshi-flb/src/scanner.py:99-108."""
    if ttc_hours is None:
        return "long_term"
    if ttc_hours <= 24:
        return "short_term"
    if ttc_hours <= 168:
        return "medium_term"
    return "long_term"


# Per-tier minimum market age in hours.
#
# Source: kalshi-flb/config/strategy.yaml:166-169 — cites BDW Table 5
# day-by-day ψ. Long-term markets need 6h to settle into a stable price
# discovery regime; short/medium are 2h.
TIER_MIN_AGE_HOURS = {
    "short_term": 2.0,
    "medium_term": 2.0,
    "long_term": 6.0,
}

# Per-tier minimum LIFETIME volume in dollars. Floors the bot to markets
# with nontrivial trade activity — prevents posting on a $50-volume
# market where the residual ψ is dominated by noise.
#
# Source: kalshi-flb/config/strategy.yaml:207-214 — derived from BDW
# §3.1 (long_term=1000); short/medium operator-tuned vs fill rate.
TIER_MIN_LIFETIME_VOLUME_DOLLARS = {
    "short_term": 300,
    "medium_term": 300,
    "long_term": 1000,
}

# Per-tier minimum trade count in the last 24h. Adds a "this market
# is actively traded right now" gate on top of the lifetime-volume
# floor. Short-term needs 5 trades (it's about to close); long-term
# needs 3 (deeper book provides depth even on quiet days).
#
# Source: kalshi-flb/config/strategy.yaml:241-248 — explicitly NOT
# paper-grounded; pure operator heuristic iterated over Phase 2/3.
# (audit-59: removed the unused TIER_MIN_TRADES_24H dict — pmq does NOT gate
# on trade-count; it uses the CONTRACT-count proxy TIER_MIN_VOLUME_24H_CONTRACTS
# below, since volume_24h_fp is exposed natively without a per-candidate
# /trades fetch.)

# Per-tier minimum 24h contract count. pmq uses CONTRACT count from
# Kalshi's volume_24h_fp as a proxy for trade-count, since
# volume_24h_fp is exposed natively (no extra /trades API call needed
# vs kalshi-flb which makes a per-candidate trades fetch). At avg
# Kalshi trade size 10-50 contracts on liquid markets, the proxy
# numbers below approximate kalshi-flb's TIER_MIN_TRADES_24H × 20
# contracts/trade.
# Audit-23.9 (2026-05-10): short-term tier lowered 100 -> 60 to
# match medium/long. The original 100 was opposite-signed to
# Bürgi 2026 Table 6 — lowest-volume quintile actually has the
# highest residual ψ, so a 100-contract floor on short-term
# markets was excluding the most-profitable subset. Forward-test
# gate (n>=30 settled fills + positive CLV) catches degenerate
# strategies regardless of tier, so a uniform floor is fine.
TIER_MIN_VOLUME_24H_CONTRACTS = {
    "short_term": 60,
    "medium_term": 60,
    "long_term": 60,
}

# Per-tier maximum spread in cents. Wide spreads imply one-sided book
# activity — quoting wide gives us low fill probability and high
# adverse-selection cost when we DO fill. Pre-audit-26: uniform 3¢
# across tiers per BDW p.27 +2.6% maker-return benchmark math.
#
# Audit-26 (volume-compounding follow-up): tier-differentiated to
# 2¢ / 3¢ / 4¢ based on the research synthesis below.
#
# (a) Short-term (≤24h TTC): TIGHTER. 3¢ → 2¢. Short-TTR markets
#     with wide spreads are typically illiquid or news-driven —
#     exactly the regime where adverse selection is worst (fast
#     price moves, news asymmetry). Bürgi residual still applies
#     in principle but the realized edge net of adverse cost
#     compresses fastest here. Empirical: ~99% of short-TTR
#     observed markets are at ≤2¢ already, so the tightening
#     loses few opportunities and removes the most-dangerous tail.
#
# (b) Medium-term (1-7d): UNCHANGED at 3¢. Default tier where
#     the bulk of FLB candidates sit. 86% of in-band markets are
#     captured at this cap (universe scan 2026-05-18).
#
# (c) Long-term (>7d): LOOSER. 3¢ → 4¢. Della Vedova 2026 §4
#     identifies long-TTR as the sweet spot for FLB realized ROI
#     (audit-23.11 empirical: 1-7d bucket +15.72% ROI, with
#     edge_lo systematically conservative). Wider spreads are
#     normal at long TTRs because outcome uncertainty is higher
#     — the bid-ask is wider but the alpha is also bigger. The
#     lifecycle_multiplier does NOT shrink size in this tier, so
#     the absolute realized edge ($0.10+/contract empirically)
#     covers the ~1-2¢ max adverse-selection cost from a 4¢
#     spread. Stops short of BDW's empirical 5¢ ceiling to leave
#     adverse-selection headroom.
#
# Universe-scan validation (2026-05-18, 319 in-band markets):
#   3¢ cap (pre-fix):  273 markets (86%)
#   4¢ on long-term:   +12 markets in the highest-alpha tier
#   2¢ on short-term:  ~0 market loss (short-TTR is tight by default)
#
# Source: kalshi-flb/config/strategy.yaml:217-228 (base),
# research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf p.27,
# research/papers/dellavedova_2026_execution_not_information.pdf §4.
TIER_MAX_SPREAD_CENTS = {
    "short_term": 2,
    "medium_term": 3,
    "long_term": 4,
}

# Per-tier MIN time-to-close (seconds before expiry below which we
# refuse new entries). This is the late-game adverse-selection guard.
# All tiers share a 2-hour floor in kalshi-flb; pmq tightens short_term
# to 1 hour since the user-flagged MLB-HR class is the canonical
# disaster. Note: TUNED_MIN_TTR_MINUTES (60) is the global override
# used by the strategy code; per-tier values are reference for the
# documentation.
TIER_MIN_TTC_MINUTES = {
    "short_term": 60,    # 1h — bot stays out of the last hour of fast events
    "medium_term": 120,  # 2h — same as kalshi-flb yaml:252
    "long_term": 120,
}

# (audit-59: removed the unused per-tier TIER_ORDER_TTL_MINUTES dict — it was
# never read. pmq's runtime ages stale orders out of cap-counting via
# lip_mm_config.OUTSTANDING_ORDER_TTL_SECONDS (90s) in the risk manager; a
# per-tier order-TTL refactor was never built. Re-introduce here if it is.)

# Excluded series prefixes — markets where Bürgi explicitly excluded
# the data class (per BDW paper) AND where pmq's calibrator can't
# reasonably price residual ψ. Hourly-intraday markets in particular
# have unpredictable mid moves dominated by news rather than mean
# reversion to true probability.
#
# Source: kalshi-flb/config/fees.yaml:191-194.
EXCLUDED_SERIES_PREFIXES = (
    "KXBTC",   # Bitcoin hourly intraday — high vol, news-driven
    "KXETH",   # Ethereum hourly intraday — same
    "KXSPX",   # S&P 500 hourly intraday — index, news-driven
    # ----------------------------------------------------------------
    # Audit-67-followup-5: INTEGRITY-RISK lower-tier tennis. ITF World Tour +
    # ATP/WTA Challenger are the DOCUMENTED match-fixing tiers (ITIA alerts
    # concentrate here, ~rare on main tour). FLB BUYS THE FAVORITE; a fixed
    # match throws the favorite → informed adverse selection against a
    # favorite-buyer = the fat negative tail this strategy can't absorb. Removed
    # from the allowlist AND denylisted here (denylist wins) so they can never
    # re-leak. STAT: clean universe (ex these) is +$52.92/96% vs the toxic tier
    # +$17.60/88% — the edge is NOT carried by them. Main-tour KXATPMATCH stays
    # allowlisted (clean top tier). See the allowlist note + decisions.md.
    "KXITFMATCH",            # ITF men's match winner — fixing tier
    "KXITFWMATCH",           # ITF women's match winner — fixing tier
    "KXATPCHALLENGERMATCH",  # ATP Challenger match winner — fixing tier
    "KXWTACHALLENGERMATCH",  # WTA Challenger match winner — fixing tier
    # ----------------------------------------------------------------
    # Audit-67-followup-8: KXBOXING removed from the allowlist + denylisted.
    # Combat-sport consistency (UFC/MMA/Bellator below are already excluded):
    # the FLB favorite premise is weak/fat-tailed in single-KO sports + boxing
    # has documented judging/integrity issues. See the allowlist note above.
    "KXBOXING",              # boxing bout winner — combat-sport (weak favorite premise)
    # ----------------------------------------------------------------
    # Audit-85: KXT20MATCH (men's domestic/club T20) — INTEGRITY-RISK minor
    # cricket. Obscure pop-up/club leagues (ECL/ECN/ECS + micro Indian leagues:
    # 3-letter club codes, many same-day matches at one venue) are the ICC
    # Anti-Corruption Unit's #1 named fixing tier ("badly-run lower-level
    # franchise leagues"), with documented manipulation aimed at favorites
    # underperforming/losing — informed adverse selection against FLB (which
    # BUYS the favorite). Plus fake-leagues-staged-for-betting and correlated
    # rain/no-result void risk (single-venue T10/T20). Same exclusion logic as
    # integrity-tennis + KXBOXING. 0 settled live fills → no proven edge forgone.
    # KXWT20MATCH (women's INTERNATIONALS) stays allowlisted — clean top tier;
    # the "KXT20MATCH" prefix does NOT match "KXWT20MATCH" (KXW... vs KXT...).
    "KXT20MATCH",            # men's domestic/club T20 — minor-league fixing tier
    # ----------------------------------------------------------------
    # Audit-85: KXVBAGAME (Vietnam Basketball Association) — minor SEA league.
    # Mislabeled "volleyball" in the old allowlist; actually the VBA (team codes =
    # Vietnamese cities). Southeast-Asian minor basketball is an integrity-risk
    # tier (Sportradar names Asia the #1 fixing region + basketball the #2 sport;
    # MPBL/Singapore precedents) and is thin + coin-flippy, so a favorite-buyer
    # eats informed adverse selection on a thrown favorite — same exclusion logic
    # as minor-cricket (KXT20MATCH) + integrity-tennis. 0 settled live fills → no
    # proven edge forgone. Top-tier KXGBLGAME (Greek Basket League) STAYS.
    "KXVBAGAME",             # Vietnam Basketball Assoc. — minor SEA league, integrity tier
    # ----------------------------------------------------------------
    # Audit-85: KXSENATECONFIRM (Senate confirmation votes) — caught only by
    # accident via the broad "KXSENATE" allowlist prefix (intended for Senate
    # RACES / party control, e.g. KXSENATEGAR which STAYS). A confirmation vote is
    # an INSIDER-INFORMED legislative process (whip counts known to politically-
    # informed traders; a surprise rejection is informed flow hitting the
    # favorite-buyer first), NOT the retail-driven candidate-election market Le
    # 2026 documents the favorite-longshot bias in. Same informed-adverse-
    # selection class as the audit-84b single-agent-discretionary exclusions
    # (endorse/dropout). Structurally clean binary but OUT of the deliberately-
    # researched FLB universe. 0 live fills. ("KXSENATECONFIRM" does NOT match
    # "KXSENATEGAR" — the real race stays allowlisted.)
    "KXSENATECONFIRM",       # Senate confirmation vote — informed legislative process
    # ----------------------------------------------------------------
    # Audit-84: EXCLUDE THE ENTIRE OPEN/SCHEDULED UTTERANCE-MENTION CLASS.
    # Supersedes the audit-68/77 per-series curation, which excluded the
    # mention series that had LOST and kept the ones that had WON — selecting
    # on small-sample net sign, the exact overfit this allowlist exists to
    # avoid (and which GATE 3 of the framework above explicitly forbids:
    # "exclude even with small-sample POSITIVE P&L").
    #
    # THESIS (GATE 3 — informed adverse selection): these are speech-act /
    # discretionary-behaviour markets — "will <person> SAY word X", "will X be
    # MENTIONED [in a hearing/broadcast]", "will <person> APOLOGISE", "will
    # Trump say <name>", "what TIME will Trump post". The favourite (usually
    # NO) wins a high base rate but loses BIG when it loses, because the loss
    # is disproportionately driven by someone who KNEW what would/wouldn't be
    # said/done. FLB BUYS the favourite, so it sits on the wrong side of that
    # informed flow — the opposite of the uninformed-longshot-overpricing the
    # favourite-longshot bias exploits. There is also NO FLB research backing
    # for speech-act markets (Bürgi/Le studied election & sports OUTCOMES);
    # they were admitted opportunistically because they are binary and in-band
    # — exactly the universe-creep the allowlist exists to stop.
    #
    # STATS (canonical single-source, all live settled): the WHOLE class is
    # net -$19.39 over 62 ct at an 87% win rate — the textbook win-often /
    # lose-big negative-skew signature. The members audit-77 KEPT are
    # 100%-win over tiny n (KXTRUMPMENTIONB +$9.78/8-0, KXHEARINGMENTION
    # +$4.99/4-0, KXTRUMPKENNEDYNAME +$2.65/8-0) = the toxic tail simply HAS
    # NOT HIT yet, exactly how KXPERSONMENTION looked (7 wins!) before two
    # informed losses made it -$30. None clears the project's significance bar
    # (Wilson CI excludes null). Judge the CLASS by structure, not the members
    # by noise — same logic already applied to integrity-tennis & combat. The
    # "scheduled mention" sub-class (hearing/broadcast/MENTIONB) is NOT a
    # principled exception: it is still a speech act, still informed-prone, and
    # its +EV rests on n<=13 with zero observed tail.
    #
    # audit-84b — THE REFINED PRINCIPLE (single-agent vs multi-agent):
    # the real FLB discriminator is whether the outcome emerges from MANY
    # independent actors (a vote/race/game — aggregate uncertainty the crowd
    # mis-prices = the favourite-longshot EDGE) or from ONE person's private
    # DISCRETIONARY DECISION (say/apologise/endorse/drop-out — insiders know
    # first, so FLB-the-favourite-buyer eats informed adverse selection). The
    # whole single-agent-announcement family is excluded; the multi-agent
    # outcome family (races, chamber/party control, approval-POLL direction,
    # game/match winners) STAYS. This subsumes "speech act" and also catches
    # endorsements/dropouts, which are announcements, not vote outcomes.
    #
    # NOT affected: multi-agent OUTCOME binaries — KXVOTEHUBTRUMPUPDOWN
    # (approval-poll direction; no insider knows the aggregate number first),
    # D-vs-R races, chamber/party control — Le's strongest FLB domain, STAY.
    # See decisions.md + notes/flb_universe_recalibration_2026-06-13.md.
    "KXTRUMPMENTION",        # "will Trump say X" today (covers ...MENTIONB) — speech act
    "KXPERSONMENTION",       # "will <person> say X" — speech act
    "KXLASTWORDMENTION",     # broadcast last-word mention — speech act
    "KXHEARINGMENTION",      # "will X be mentioned in a hearing" — speech act
    "KXTRUMPTIME",           # "what time will Trump post" — discretionary timing
    "KXNBAAPOLOGY",          # "will X apologise" — discretionary speech act
    "KXTRUMPAPOLOGY",        # "will Trump apologise" — discretionary speech act
    "KXTRUMPKENNEDYNAME",    # "will Trump say Kennedy's name" — speech act
    "KXMURKOWSKIENDORSE",    # "will X endorse" — single-agent announcement (insiders know)
    "KXPLATNERDROPOUT",      # "will X drop out" — single-agent announcement (insiders know)
    # ----------------------------------------------------------------
    # Audit-22b P0: sports player props and in-play sports markets.
    # These violate Bürgi's mean-reversion-on-favorites assumption:
    # the YES probability is dominated by single-event variance (one
    # HR / one goal / one ace flips price 0.14 → 0.99 in seconds).
    # The "favorite" side at $0.86 is a mathematical favorite but
    # microstructurally a lottery-ticket counterparty — selling it
    # exposes the bot to the entire $0.86 collateral.
    #
    # User-flagged trade KXMLBHR-26MAY091610WSHMIA-MIAKSTOWERS28-1
    # lost -590% MTM ($-91.90) on a BUY NO @ $0.86 that settled YES
    # when the player hit a HR. The session-19 near-expiry filter
    # (60-min minimum to close) catches the late-game case but not
    # the mid-game entries that nevertheless fail catastrophically.
    # ----------------------------------------------------------------
    "KXMLBHR",       # MLB home runs by player
    "KXMLBHRR",      # MLB home runs (alt spelling)
    "KXMLBSPREAD",   # MLB run-line spread
    "KXMLBTOTAL",    # MLB total runs
    # Audit-23.18 F14: sister-league spread/total markets share the
    # same gamma-variance class as MLB spreads — single-play swings
    # whipsaw the favorite mid 15+¢ in seconds. 108-contract Kelly
    # proposal on KXNBASPREAD-26MAY12MINSAS-MIN3 (2026-05-14) made
    # this gap visible; only the per-event cap saved the bot from a
    # KXMLBKS-class disaster.
    "KXNBASPREAD",   # NBA point spread
    "KXNBATOTAL",    # NBA total points
    "KXNHLSPREAD",   # NHL puck-line
    "KXNHLTOTAL",    # NHL total goals
    "KXNFLSPREAD",   # NFL point spread
    "KXNFLTOTAL",    # NFL total points
    "KXEPLSPREAD",   # EPL goal spread (when offered)
    "KXEPLTOTAL",    # EPL total goals (when offered)
    "KXMLSSPREAD",   # MLS goal spread
    "KXMLSTOTAL",    # MLS total goals
    "KXNCAAFSPREAD", # NCAAF point spread
    "KXNCAAFTOTAL",  # NCAAF total points
    "KXNCAABSPREAD", # NCAAB point spread
    "KXNCAABTOTAL",  # NCAAB total points
    "KXMLBSO",       # MLB strikeouts by player (SO shorthand)
    # Audit-23.13: KXMLBKS — strikeouts via "K" shorthand (baseball
    # scorekeeping notation). Kalshi uses BOTH SO and KS prefixes
    # for the same stat. Missing this allowed
    # KXMLBKS-26MAY101410SEACWS-CWSDMARTIN65-7 (a player-prop on a
    # pitcher's K-count) through FLB's filter on 2026-05-10. 52
    # contracts BUY NO @ $0.78 settled YES → -$40.56 realised loss
    # in a single trade — the textbook player-prop variance failure.
    "KXMLBKS",       # MLB strikeouts (K shorthand)
    "KXMLBHIT",      # MLB hits by player (singular)
    "KXMLBHITS",     # MLB hits by player (plural)
    "KXMLBTB",       # MLB total bases
    "KXMLBRBI",      # MLB runs batted in
    "KXMLBSB",       # MLB stolen bases
    "KXMLBBB",       # MLB walks
    "KXMLBR",        # MLB runs scored (single-letter — careful, this
                     # excludes ALL KXMLBR* including KXMLBRBI above)
    "KXMLB1B",       # MLB singles
    "KXMLB2B",       # MLB doubles
    "KXMLB3B",       # MLB triples
    "KXNHLGOAL",     # NHL goals by player
    "KXNHLFIRSTGOAL", # NHL first goal scorer (player prop)
    "KXNHLLASTGOAL", # NHL last goal scorer (player prop)
    "KXNBAREB",      # NBA rebounds by player
    "KXNBAPTS",      # NBA points by player
    "KXNBAAST",      # NBA assists by player
    "KXNFLPASS",     # NFL passing yards by player
    "KXNFLRUSH",     # NFL rushing yards by player
    "KXNFLREC",      # NFL receiving yards by player
    "KXNFLTD",       # NFL touchdowns by player
    "KXPGAR1LEAD",   # PGA round-1 lead (single-event variance)
    "KXPGAR2LEAD",   # PGA round-2 lead
    "KXPGAR3LEAD",   # PGA round-3 lead
    # Audit-23.18 F15: tennis matches RE-ENABLED for FLB. Original
    # session-22b exclusion was theoretical ("single-set shocks") with
    # no empirical evidence in the bot's fill history. Pre-match
    # outright winner is binary, settles at end of match, Bürgi
    # favorite-longshot residual SHOULD apply. Operator (2026-05-14)
    # explicitly: "only exclude if you are pretty sure they're
    # unprofitable. otherwise, leave the door open for trial."
    #
    # Audit-24 P10 (2026-05-15) considered exclusion after KXWTAMATCH
    # -$24.38 single trade. Operator directive: "one trade shouldn't
    # completely change anything." Tennis stats ex-SVI: 37 fills,
    # -$1.78 (essentially break-even with normal variance). Not enough
    # data to justify category exclusion. Per-event cap (5%) correctly
    # limited SVI loss to 5% of equity — that's the right protection
    # against single-trade outliers. Trial continues.
    # "KXITFMATCH",
    # "KXITFWMATCH",
    # "KXATPMATCH",
    # "KXATPCHALLENGERMATCH",
    # "KXWTAMATCH",
    # ----------------------------------------------------------------
    # Audit-23.10: news-driven energy + commodity series + LLM-eval +
    # avg-gas weekly. These are NOT mean-reverting under Bürgi's model
    # — prices are dominated by external news (oil OPEC announcements,
    # gas inventory reports, AI lab releases). The "favorite" can flip
    # mid-day on a headline that the bot can't observe through the
    # NewsKillswitch's 6-source RSS poll.
    # Empirics from session-23.10 audit:
    #   KXLLM1   filling at $0.97-0.98 with ~$0.02 max upside (50:1
    #            risk:reward). The annualized EV gate JUST clears 1%
    #            so the floor is being bypassed structurally.
    #   KXAAAGASW (avg gas weekly): 6 fills, $52 cost, all open. Long-
    #            tail favorites where ψ is dominated by EIA report noise.
    #   KXWTIW   (oil weekly): same family, news-driven.
    # ----------------------------------------------------------------
    "KXLLM1",
    "KXLLM2",
    "KXLLM3",
    # Audit-23.18 follow-up F9: blanket KXAAAGAS / KXWTI prefixes
    # catch all cadence variants (daily/weekly/monthly). Pre-fix the
    # entries below only listed KXAAAGASW + KXWTIW (weekly) so the bot
    # was trading daily WTI / monthly gas through FLB. Same dead-code
    # bug fixed in lip_mm_config.py. The reasoning (EIA reports,
    # OPEC/pipeline headlines dominate price action) applies to all
    # cadences; the weekly variant was just the one Bürgi specifically
    # measured on.
    "KXAAAGAS",       # all AAA gas — KXAAAGASD/W/M
    "KXWTI",          # all WTI oil — KXWTI, KXWTID, KXWTIW, KXWTIM
    "KXBRENT",        # Brent crude (defense-in-depth, same news class)
    "KXALBUMEQUIV",   # music album equivalents (no Bürgi residual)
    # ----------------------------------------------------------------
    # Audit-23.13: esports (Dota 2, LoL, CS:GO, Valorant, etc).
    # Same bug class as MLB player props — single-event variance
    # dominates Bürgi mean-reversion. One teamfight loss flips a
    # $0.99 favorite to $0.30 in 30s; in-play ~1h matches give the
    # bot zero time to react. User-flagged paper trade
    # KXDOTA2GAME-26MAY101400PLATNGX-NGX (BUY NO @ $0.99 with 0h to
    # close) revealed this leak — risk:reward 99:1 on a high-
    # variance esports outcome is exactly what the FLB exclusion
    # list exists to prevent.
    # ----------------------------------------------------------------
    "KXDOTA2",        # Dota 2 series + game outcomes
    "KXLOL",          # League of Legends
    "KXCSGO",         # Counter-Strike (legacy CS:GO ticker)
    "KXCS2",          # Counter-Strike 2
    "KXVALORANT",     # Valorant
    "KXVAL",          # Valorant short prefix (cover both)
    "KXOVERWATCH",    # Overwatch League
    "KXR6",           # Rainbow Six
    "KXROCKETLEAGUE", # Rocket League
    "KXSTARCRAFT",    # Starcraft
    "KXFORTNITE",     # Fortnite
    "KXAPEX",         # Apex Legends
    # In-play UFC/MMA fight outcomes — ~5-25 min fights, single
    # punch flips price. Same variance class as in-play tennis.
    "KXUFCFIGHT",
    "KXMMAFIGHT",
    "KXBELLATOR",
    # In-play soccer markets — single goal in stoppage time
    # whipsaws the favorite price. Match-result lines OK, but
    # in-play half/full-time and goalscorer markets are excluded.
    "KXSOCCERGOAL",
    "KXEPLGOAL",
    "KXMLSGOAL",
    # ----------------------------------------------------------------
    # Audit-23.18 F15: game moneylines RE-ENABLED. The audit-23.13
    # exclusion was inference ("3 hours of swings, single play can
    # flip mid 15¢"), not empirical. Empirical sports review
    # 2026-05-14 found:
    #   * KXMLBKS player prop: -$40.56 (single trade, dominates losses)
    #   * Spread/total: re-confirmed excluded (single-play whipsaw on
    #     continuous quantity — F14)
    #   * Game winners (KXNBA1HWINNER, KXMLBHIT, etc.): MIXED, mostly
    #     small wins
    #   * No KXNFLGAME / KXMLBGAME fills in history yet — no evidence
    #     against
    # Per operator 2026-05-14: "only exclude if you are pretty sure
    # they're unprofitable; leave the door open for trial." Game-
    # winner binary outcomes have research-backed Bürgi residual; the
    # variance critique applies to PLAYER PROPS and SPREAD/TOTAL
    # (still excluded) more than to moneylines. If empirical evidence
    # turns up against moneylines (look at /analyze category=sports
    # breakdown after ~30 settled fills), re-add to this list.
    # "KXNFLGAME",
    # "KXNBAGAME",
    # "KXNHLGAME",
    # "KXMLBGAME",
    # "KXEPLMATCH",
    # "KXMLSMATCH",
    # "KXNCAAFGAME",
    # "KXNCAABGAME",
    # Perpetual / continuous markets. Bürgi's residual model is
    # undefined for non-binary settlement, and KXOPEN-prefix
    # markets typically have rolling close_time that passes the
    # 30-day filter but resolve via rolling cutoffs — bot has no
    # event-end fair-value anchor.
    "KXOPEN",
    # Daily gas + WTI (only the weekly variant was excluded
    # before — daily/intraday news-driven sister markets have the
    # same dynamic).
    "KXAAAGASD",
    "KXWTID",
    # ----------------------------------------------------------------
    # Audit-25 follow-up (2026-05-17): thorough-sweep exclusions
    # discovered after user-flagged KXTRUEV failed-trade analysis.
    # The 272-prefix sweep identified sister-class series that match
    # already-excluded microstructure classes but slipped through
    # because their ticker prefix wasn't on the list. None of these
    # have a profitable fill history; KXTRUEV had 2 live fills
    # (-$24 unrealised), KXNBA1HWINNER had 6 fills with 2 settled
    # losses, KXNBA2HSPREAD had 1 settled loss, the rest had zero
    # fills (universe selector saw them but bot never traded).
    # ----------------------------------------------------------------
    # Spot-price strike-ladder markets (KXBTC / KXSPX / KXWTID class).
    # Continuous intraday price discovery on the underlying means the
    # "favorite" flips on news, not on probability re-rating. Bürgi
    # residual is undefined for this microstructure class.
    # KXTRUEV-26MAY15-T1266.85 was the canonical user-flagged failure:
    # bought favorite YES @ avg $0.82, underlying moved through strike
    # within hours, ~$24 loss at per-event cap. Same dynamic as
    # KXBTC-class markets already excluded since session-23.10.
    "KXTRUEV",         # TruePulse spot-price ladder (intraday)
    "KXGOLDD",         # gold spot daily
    "KXGOLDW",         # gold spot weekly
    "KXSILVERD",       # silver spot daily
    "KXSILVERW",       # silver spot weekly
    "KXCOPPERD",       # copper spot daily
    "KXNATGASD",       # natural gas daily (distinct from KXAAAGAS family)
    "KXNATGASW",       # natural gas weekly
    "KXNGASMIN",       # natural gas minimum-over-period (price tracking)
    "KXINXMAXM",       # index maximum monthly — spot-tracking ladder
    # ----------------------------------------------------------------
    # In-play sports — half-game / partial-game markets that settle
    # mid-game. Same single-play whipsaw class as KXMLBSPREAD /
    # KXNBASPREAD already excluded (audit-23.18 F14).
    # ----------------------------------------------------------------
    "KXMLBF5",         # MLB first-5-innings winner (in-play, ~mid-game)
    "KXMLBF5TOTAL",    # MLB first-5-innings total runs
    "KXMLBTEAMTOTAL",  # MLB team-level total runs (single-play swings)
    "KXNBA1HSPREAD",   # NBA first-half spread (in-play continuous)
    "KXNBA1HWINNER",   # NBA first-half winner (in-play state)
    "KXNBA2HSPREAD",   # NBA second-half spread (in-play continuous)
    "KXWNBA1HSPREAD",  # WNBA first-half spread
    "KXWNBA1HWINNER",  # WNBA first-half winner
    # ----------------------------------------------------------------
    # Player-prop variance class (KXNBAPTS / KXNBAREB / KXNHLGOAL
    # already excluded). Single-player single-stat outcomes whip the
    # favorite on every possession/shift; the $0.86 favorite is a
    # mathematical favorite but microstructurally a lottery counterparty.
    # ----------------------------------------------------------------
    "KXNBA3D",         # NBA player 3-point-related prop
    "KXNBA3PT",        # NBA player 3-pointers made
    "KXNBABLK",        # NBA player blocks
    "KXNBASTL",        # NBA player steals
    "KXNHLAST",        # NHL player assists
    "KXNHLPTS",        # NHL player points (sister of KXNHLGOAL)
    "KXWNBA3PT",       # WNBA player 3-pointers
    "KXWNBAAST",       # WNBA player assists
    "KXWNBAREB",       # WNBA player rebounds
    # ----------------------------------------------------------------
    # PGA single-round variance (KXPGAR1LEAD / R2 / R3 class).
    # ----------------------------------------------------------------
    "KXPGA3BALL",      # PGA 3-ball matchup (single-round)
    "KXPGAROUNDSCORE", # PGA player round score
    # ----------------------------------------------------------------
    # UFC single-fight variance (KXUFCFIGHT class). 5-25 min fights;
    # one punch flips the favorite.
    # ----------------------------------------------------------------
    "KXUFCMOF",        # UFC method-of-finish
    "KXUFCMOV",        # UFC method-of-victory
    "KXUFCROUNDS",     # UFC number of rounds
    "KXUFCVICROUND",   # UFC victory round
    # ----------------------------------------------------------------
    # Audit-25 follow-up (2026-05-18): coherence completion based on
    # empirical-data review. Three additional classes the prior list
    # missed:
    #
    # (a) Yield-curve spreads — continuous spot ladder (same class as
    #     KXBTC / KXSPX): the "favorite" flips on every Fed-speak /
    #     CPI / NFP headline tick, so Bürgi's mean-reversion model is
    #     undefined. Bot has seen KX10Y2Y + KX10Y3M in universe scans.
    # (b) Liga MX in-play (KXLIGAMXSPREAD/TOTAL) — sister of the
    #     already-excluded KXEPL/KXMLS in-play family. Same single-
    #     play whipsaw on a continuous quantity.
    # (c) Weather (KXHIGH/KXLOW/KXRAIN) — CLAUDE.md P3 / Le 2026 cites
    #     opposite-direction bias for weather markets. Currently only
    #     filtered at the signal-aggregator domain layer; if the Le
    #     domain classifier mis-labels (it labelled KXTRUEV as 'macro'
    #     yesterday), defense-in-depth at the series level catches it.
    # ----------------------------------------------------------------
    "KX10Y2Y",         # yield curve 10Y-2Y spread (continuous spot)
    "KX10Y3M",         # yield curve 10Y-3M spread (continuous spot)
    "KXLIGAMXSPREAD",  # Liga MX in-play spread (sister of KXEPLSPREAD)
    "KXLIGAMXTOTAL",   # Liga MX in-play total
    "KXHIGH",          # city daily high temperature (weather; Le 2026 P3)
    "KXLOW",           # city daily low temperature
    "KXRAIN",          # city daily rain markets
    # Audit-30 P10 (2026-05-20): multi-day conjunction markets violate
    # the binary favorite-longshot assumption Bürgi was empirically
    # validated on. KXTRUMPPHOTO-26MAY24 ("Will Trump be photographed
    # every day this week (5/18-5/24)?") resolves YES iff a Getty
    # editorial photo exists for ALL 7 days. As days pass with
    # successful photos, the conditional probability of YES winning
    # RISES (one less risk-day remaining) — our long-NO position has
    # NEGATIVE theta. Pre-fix the bot saw "favorite at $0.77, sell
    # longshot at $0.23" and triggered without modeling the time-
    # varying conjunction probability. The 2026-05-19 entry on
    # KXTRUMPPHOTO-26MAY24 (-7 contracts) is sitting at -$0.88 MTM as
    # YES drifted $0.23 → $0.36 over 36h — the structural negative-
    # theta playing out in real time. Excluded to prevent future
    # entries; the existing position rides to settle. KXTRUMPPHOTOB is
    # the variant for the next week's market.
    "KXTRUMPPHOTO",    # Trump photographed EVERY day in N-day window
    "KXTRUMPPHOTOB",   # sister variant (next week)
    # ----------------------------------------------------------------
    # Audit-48 (2026-05-27): four additions surfaced by a settled-fills
    # P&L review. Each one matches a structural class the existing list
    # already excludes; the prefix was simply missing.
    #
    # The Bürgi/Deng/Whelan 2025 FLB calibration (156,986 observations,
    # BURGI_BUCKET_WR_CEILING in src/core/bayesian_calibration.py) was
    # measured on SINGLE-EVENT BINARY markets — one game, one election,
    # one FOMC outcome. The residual is undefined for (a) continuous-
    # underlying strike ladders, (b) multi-leg conjunctions, (c) single-
    # play gamma-variance markets. All four additions below fall into
    # an already-excluded class:
    # ----------------------------------------------------------------
    # (a) Stock-price strike ladders — sister of KXTRUEV (excluded
    #     audit-25). Price is an option-like distribution on a moving
    #     spot, not a probability re-rating. Bot losses:
    #       KXTRUTHSOCIAL-26MAY23-T220:  -$8.94 settled (5 fills, 56 qty)
    #       KXKLAR-26MAYCONS-122000000:  -$1.46 settled (4 fills, 20 qty)
    "KXTRUTHSOCIAL",   # Truth Social/DJT stock-price strike ladder
    "KXKLAR",          # Klaviyo close-price/consensus strike ladder
    # ----------------------------------------------------------------
    # (b) Multi-game series-score conjunction. KXNBASERIESSCORE-NYK40
    #     resolves YES iff NYK wins the series in exactly 4-0. As each
    #     NYK win lands, P(YES) drifts upward monotonically — the bot's
    #     short-NO position has NEGATIVE theta, same dynamic as already-
    #     excluded KXTRUMPPHOTO (audit-30 P10). Bürgi's binary horse-
    #     race calibration is undefined for multi-leg conjunctions.
    #     Bot loss: KXNBASERIESSCORE-26CLENYKECF-NYK40 -$10.32 settled
    #     (3 fills, 12 qty — repeatedly re-entered as NYK swept).
    "KXNBASERIESSCORE",  # NBA series exact-score conjunction
    # ----------------------------------------------------------------
    # (c) WNBA point spread — gamma-variance sister of KXNBASPREAD /
    #     KXMLBSPREAD / KXNHLSPREAD (already excluded audit-23.18 F14).
    #     Continuous-quantity spread markets are flipped by single
    #     plays; same microstructure failure mode. Currently held one
    #     open position (KXWNBASPREAD-26MAY27PHXNY-PHX10, -7 qty @ 0.11);
    #     no settled fills yet but the structural argument is identical
    #     to the already-excluded sister leagues. Cap-bounded loss, but
    #     no reason to keep adding to the class.
    "KXWNBASPREAD",    # WNBA point spread (sister of KXNBASPREAD)
    # ----------------------------------------------------------------
    # Audit-51 (2026-05-29): three live-money exclusion gaps surfaced
    # by an FLB operational-soundness audit. Each was being filled on
    # KALSHI_MODE=live RIGHT NOW (open positions on 2026-05-29) and
    # each matches a structural class the list already excludes — the
    # prefix was simply missing (same whack-a-mole as audit-48).
    #
    # (a) S&P 500 intraday HOURLY level ladder — sister of the already-
    #     excluded KXSPX (hourly) and KXINXMAXM (monthly max). Continuous-
    #     underlying strike ladder (e.g. KXINXU-26MAY29H1600-T7624.9999):
    #     the "favorite" NO @ ~$0.89 flips on index ticks / macro
    #     headlines, not on probability re-rating. Bürgi residual is
    #     undefined for this microstructure (same reasoning as KXBTC/
    #     KXSPX). Live: 2 fills today, 11 contracts open.
    "KXINXU",          # S&P 500 hourly index level ladder (sister of KXSPX)
    # (b) NBA team-level total points — single-play gamma-variance
    #     sister of the already-excluded KXNBATOTAL / KXMLBTEAMTOTAL.
    #     One basket flips the favorite mid; continuous-quantity whipsaw.
    #     Live: KXNBATEAMTOTAL-26MAY30SASOKC-SAS113, 1 fill today.
    "KXNBATEAMTOTAL",  # NBA team total points (sister of KXNBATOTAL)
    # (c) NBA overtime (will the game go to OT) — single-game in-play
    #     outcome, same lottery-counterparty class as the excluded NBA
    #     in-play family (KXNBA1HWINNER etc). The NO @ $0.93 favorite is
    #     a mathematical favorite but a tail-risk counterparty.
    #     Live: KXNBAOVERTIME-26MAY30SASOKC-OT, 1 fill today.
    "KXNBAOVERTIME",   # NBA overtime occurrence (in-play tail variance)
    # ----------------------------------------------------------------
    # Audit-54 (2026-05-29): POTUS approval-rating strike ladder. Data-
    # driven: a settled-fill PnL-by-series review found KXAPRPOTUS net
    # -$11.72 over 2 markets (incl. KXAPRPOTUS-26MAY29-39.7 settling YES
    # for -$17.52 on 2026-05-29). It is a CONTINUOUS-QUANTITY strike
    # ladder on the approval % (strikes 39.7, 40.0, ...) — the exact
    # structural class as the already-excluded KXTRUEV (spot ladder,
    # audit-25) and KXINXU (index ladder, audit-51): the "favorite"
    # flips on a continuous underlying re-rating, not a binary-event
    # probability, so the Bürgi residual is undefined. The flagged-for-
    # review note in the audit-51 FLB report played out as a real loss.
    "KXAPRPOTUS",      # POTUS approval-rating % strike ladder
)


def is_excluded_series(market_ticker: str) -> bool:
    """True if the market's series is in the excluded set. Uses
    longest-prefix-match semantics (kalshi-flb's `is_excluded`)."""
    return any(market_ticker.startswith(p) for p in EXCLUDED_SERIES_PREFIXES)


# ======================================================================
# AUDIT-77: CONSISTENT CLASS-LEVEL FLB-EDGE FRAMEWORK
# ----------------------------------------------------------------------
# The allowlist/denylist below are NOT ad-hoc — every series follows ONE
# rule applied at the level of a market CLASS (structure × domain), so the
# include/exclude decision is consistent and auditable. A class is INCLUDED
# iff it passes ALL FOUR gates; the EDGE basis can be research, empirical,
# or a strong structural-analogy thesis (we do NOT require a paper to prove
# every class — sports is included on EMPIRICAL profit, not Bürgi/Le, which
# actually find short-horizon sports near-calibrated).
#
#   GATE 1 — STRUCTURE: must be a clean BINARY (1-leg yes/no or 2-leg
#     complementary head-to-head). FAILS: multi-outcome fields/3-way
#     (golf/NASCAR outrights, soccer home/away/TIE), threshold/count
#     LADDERS (ALL of finance/economics/crypto "above X" markets, approval
#     %, EO-count), and in-play/PROP markets (single-play variance — the
#     favourite's true win-prob is noisy, not the stable Bürgi favourite).
#     [Bürgi: FLB is a binary-market phenomenon — direct research.]
#   GATE 2 — DOMAIN: must NOT be a Le OVERCONFIDENT domain. FAILS:
#     Weather, Entertainment/Culture (Le δ ≈ −0.09 → FLB INVERTS).
#     [Le 2026 domain decomposition — direct research.]
#   GATE 3 — TOXICITY (informed adverse selection): must NOT have a strong
#     informed-flow thesis, even with small-sample POSITIVE P&L (the thesis
#     predicts a fat negative tail a small sample can't see). FAILS:
#     match-fixing tiers (ITF/Challenger tennis — ITIA-documented), combat
#     sports (judging integrity + weak single-KO favourite), and the
#     GENERIC OPEN-WINDOW UTTERANCE-MENTION class ("will <person> say
#     <arbitrary word> today" — insider-prone; Mitts-Ofir informed-flow).
#     [Mitts-Ofir + industry data + project P&L — thesis, not FLB-paper.]
#   GATE 4 — EDGE EXISTS (research OR empirical OR structural-analogy):
#     - Politics/elections EVENT binaries ("will X happen by date", D-vs-R
#       races, endorsements, dropouts, approval up/down) — RESEARCH (Le:
#       politics is the most UNDERCONFIDENT domain, δ=+0.151 → buy favourite).
#     - Clean major/clean-integrity sports head-to-head — RESEARCH + EMPIRICAL.
#       (CORRECTED audit-81: sports is NOT merely empirical. The favourite-
#       longshot bias was DISCOVERED in and is the most-documented in SPORTS/
#       RACING betting — the classic FLB literature (Griffith 1949 horse racing
#       onward) is overwhelmingly sports. Bürgi confirms it's a binary-market
#       phenomenon, so a clean 2-leg sports head-to-head is squarely in scope.
#       The ONLY caveat is Le 2026's Kalshi-specific finding that SHORT-horizon
#       sports is near-calibrated (b≈1.0; the edge is thin <48h, larger >1mo) —
#       so the sports edge is real but THIN at the horizons we trade, which the
#       project's own live profit (WNBA/ATP/MLB) bears out. Net: research-backed
#       domain, thin-but-positive, NOT a guess.)
#       SPREADS / TOTALS are EXCLUDED here by GATE 1, not GATE 4: a point spread
#       or over/under is set by the book to be ~50/50, so there is NO heavy
#       favourite to be under-priced — the favourite-longshot structure is
#       absent. FLB needs a moneyline-style heavy favourite (0.75-0.97), which a
#       spread market never has.
#     - audit-84: there is NO "scheduled-mention" inclusion. A hearing /
#       broadcast / MENTIONB mention is STILL a speech act (what a person
#       chooses to say), still informed-flow-prone, and its small-sample +EV
#       (n<=13, 100% win, zero observed tail) fails the significance bar.
#       Per GATE 3, the WHOLE utterance-mention class is excluded.
#
# CLASS DECISIONS (the table the allowlist/denylist implement):
#   INCLUDE  politics/election event binaries ............ research (Le)
#   INCLUDE  clean major/clean-integrity sports H2H ....... empirical
#   EXCLUDE  ALL utterance/mention/speech-act markets ..... GATE 3 informed flow,
#            (open AND "scheduled": TRUMP/PERSON/TIME/         net −$19.39/62ct @ 87%
#             APOLOGY/KENNEDYNAME/HEARING/LASTWORD)           win = toxic neg-skew
#   EXCLUDE  weather / entertainment / culture ............ Le INVERTED
#   EXCLUDE  finance / economics / crypto thresholds ...... GATE 1 (ladder) + Le neutral
#   EXCLUDE  multi-outcome fields / 3-way / count ladders . GATE 1 (not binary)
#   EXCLUDE  in-play / props ............................. GATE 1 (single-play variance)
#   EXCLUDE  match-fixing tennis tiers / combat / esports . GATE 3 (informed flow / variance)
#   PAPER-TEST-FIRST  tech/world deadline-event binaries .. SPECULATIVE structural-analogy to
#       politics events; no research + no data → NOT live on speculation. Route to a paper
#       module (flb_underconfident pattern) or surface via `pmq flb-discover` for review.
#
# COMPLETENESS: `pmq flb-discover` (src/research/flb_universe_scan.py) scans
# the whole live universe every run so no EDGE-class member is silently
# missed — especially the EPISODIC politics-event binaries (0 open most days).
# Auto-admit by live structure is deliberately NOT done: a snapshot can't see
# a TIE leg (KXISLGAME shows 2-leg today) or a future field leg, and can't
# detect informed flow — GATE 3 needs human/empirical judgement. So the
# allowlist stays curated (safe-by-default); the tool is the not-miss net.
# ======================================================================


# ----------------------------------------------------------------------
# Audit-59 (2026-06-01): STRUCTURE-BASED ALLOWLIST — the structural fix
# for FLB's live loss. Plan + research basis:
#   notes/flb_universe_decision_2026-06-01.md
#   notes/archive/flb_forensic_2026-06-01.md
#
# WHY: FLB realised -$40.64 live; 100%+ of it was 6 out-of-scope markets
# on series the Bürgi/Le research NEVER covered (golf outrights, exact-
# score conjunctions, spot-price strike ladders, word-mention markets).
# Ex-outliers FLB is +$63.85 / 83% hit — the EDGE holds; the leak was the
# UNIVERSE. EXCLUDED_SERIES_PREFIXES (a denylist) is a FORWARD filter that
# has lost the whack-a-mole war across audits 25/26/30/48/49/51/54: each
# bad series is only added AFTER it loses money. The structural fix is the
# inverse — an ALLOWLIST of research-backed series families. FLB trades a
# Kalshi series ONLY if its prefix is on this list.
#
# RESEARCH BASIS:
#   - Bürgi 2025: favorite-longshot is a BINARY-market phenomenon (horse-
#     race origin: one favorite vs a field of longshots). A multi-outcome
#     field/ladder priced 0.84 for ONE entrant is the longshot-overpriced
#     side, NOT a binary favorite — the residual is undefined there.
#   - Le 2026: politics = persistent UNDERconfidence → BUY favorites
#     (strongest FLB domain); sports binary MATCH = calibrated/under-
#     confident (thin but present edge); weather/entertainment REVERSE
#     (already blocked via is_le_opposite_direction_bias_category).
#
# WHY SERIES-FAMILY (not category): the discriminator is market STRUCTURE
# (binary head-to-head vs multi-outcome field/ladder/conjunction), which
# Kalshi's `category` does NOT encode — KXWTAMATCH (loser -$24) and
# KXATPMATCH (winner +net) are BOTH "Sports" with opposite outcomes.
#
# CONSERVATIVE BY DESIGN: a NEW unvetted series does NOT trade real money
# until reviewed + added here — this is what eliminates the -$104 tail.
# startswith semantics mirror is_excluded_series; a prefix covers its
# sub-variants (KXTRUMPMENTION also matches KXTRUMPMENTIONB-...).
#
# DENYLIST STILL WINS (defense in depth): a series is traded ONLY if
# is_allowed_series(t) AND NOT is_excluded_series(t). So an allowlisted
# prefix that later sprouts a bad sub-series can still be denylisted.
#
# !! THREE entries from the original decision-doc SEED were DELIBERATELY
# !! OMITTED because flb_config already denylists them as empirical money-
# !! losers whose STRUCTURE is NOT a clean binary (the seed mis-classified
# !! them; verified against the live denylist this session):
# !!   - KXTRUTHSOCIAL  : DJT stock-price STRIKE LADDER. Excluded on
# !!                      STRUCTURE (continuous underlying, not a clean
# !!                      binary) — NOT on P&L. (audit-60 note: the live
# !!                      settled fills actually show +$5.83, contradicting
# !!                      the audit-48 "-$8.94 / +$5.83-was-an-error" claim;
# !!                      either way the structure is wrong for FLB, so a
# !!                      lucky settlement doesn't re-admit it.)
# !!   - KXTRUMPPHOTO    : multi-day CONJUNCTION, negative theta (audit-30 P10)
# !!   - KXNBA1HWINNER   : IN-PLAY first-half state (single-play variance)
# !! The denylist is authoritative on these; do NOT re-admit them.
#
# Entries are tagged [proven] (empirical live winner in the forensic
# review) vs [binary] (research-backed binary structure, not yet proven
# per-series — admitted on structure, bounded by the per-event cap).
#
# ----------------------------------------------------------------------
# AUDIT-77 COMPLETENESS + CAPACITY FINDING (2026-06-13). A full STRUCTURAL
# scan of the live Kalshi universe (12,000 open markets, mve-excluded;
# `pmq flb-discover` / src/research/flb_universe_scan.py) classified every
# event by leg structure and confirmed: this allowlist is NEAR-COMPLETE for
# the clean-binary FLB-edge universe. The only NON-allowlisted clean-binary
# in-band series were all correctly out-of-scope — esports (KXCOD*/KXLOL*/
# KXCS2*/KXR6* — integrity+variance), in-play set/over-time/extra-innings
# PROPS (KXATPSETWINNER/KXWNBAOT/KXMLBEXTRAS), golf field/top-N (KXPGA*),
# entertainment (KXNETFLIX*/KXSEXYMAN — Le opposite-bias), and the toxic
# saying/mention class (KX*MENTION). ZERO clean-binary POLITICS-EVENT series
# were being missed — they are EPISODIC (list briefly around a news event,
# 0 open most days) and the proven ones are already here.
#
# CONSEQUENCE FOR SCALING (the load-bearing fact for capital growth): FLB's
# edge universe is STRUCTURALLY SMALL (~tens of concurrent in-band markets,
# mostly thin-edge sports + a few politics). It cannot be widened materially
# by editing this list, because Kalshi simply does not list more clean
# binaries. So FLB ALONE saturates its per-event caps across those tens of
# markets and cannot absorb large capital. The lucrative-at-scale capacity
# lever is therefore NOT allowlist expansion — it is (a) MARKET MAKING
# (Module 0 lip_mm; LIP rebate income scales with capital, P4) and (b) the
# Le UNDERCONFIDENT politics band [0.55,0.75) (flb_underconfident, paper).
# See notes/flb_universe_recalibration_2026-06-13.md for the full roadmap.
#
# DO NOT auto-admit by a live structural classifier: structure rejects the
# multi-outcome leak but CANNOT detect informed adverse selection (the
# match-fixing tennis tiers + toxic mention markets are structurally
# IDENTICAL to clean ones). The allowlist's safe-by-default posture is the
# project's hard-won lesson (audit-58/59) and must stay. `pmq flb-discover`
# is the SAFE substitute: re-run it to surface new clean-binary candidates
# for OPERATOR review + manual add — so episodic politics binaries are not
# missed, without flipping to permissive-by-default.
# ----------------------------------------------------------------------
ALLOWED_SERIES_PREFIXES: tuple[str, ...] = (
    # --- Politics: genuine real-world EVENT binaries (Le: politics is the
    #     strongest FLB domain; each resolves on a single discrete OUTCOME —
    #     an approval shift, a race, an endorsement, a dropout). The
    #     speech-act / utterance-mention class (KXTRUMPMENTION, KXTRUMPTIME,
    #     KX*APOLOGY, KX*KENNEDYNAME, KXHEARINGMENTION, KXLASTWORDMENTION) was
    #     REMOVED in audit-84 and is now denylisted as a whole class — see the
    #     EXCLUDED_SERIES_PREFIXES "open/scheduled utterance-mention" block for
    #     the thesis + per-series stats. A real-world political event is NOT a
    #     speech act and stays in scope. ---
    "KXVOTEHUBTRUMPUPDOWN",  # [binary] approval up/down event (real-world outcome)
    "KXHOUSERACE",          # [binary-effective] US House district race — Le's
                            # STRONGEST FLB domain (politics). MOST events are
                            # 2-leg D-vs-R, but audit-66j found a few are 3-way
                            # (a third-party/independent leg, e.g. CA06:
                            # D 0.93 / R 0.01 / KKIL 0.05). UNLIKE the removed
                            # soccer GAME series (draw is a STRUCTURAL ~15-28%
                            # outcome that breaks the binary even at a 0.78
                            # favorite), a US third-party is immaterial (~5%) and
                            # — critically — the FLB [0.75, 0.97] favorite band
                            # is SELF-PROTECTING here: a leg only reaches 0.75+
                            # when the race is EFFECTIVELY binary (one dominant
                            # candidate), so a genuinely-contested 3-way never
                            # enters. Kept on that reasoning (not a silent
                            # 2-way assumption). Re-audit if third-party House
                            # wins stop being rare.
    # --- audit-78: the REST of the clean 2-way GENERAL-ELECTION party/race
    #     class. A full-universe structural scan (the audit-77 12k cap was
    #     truncating 80% of the exchange — Kalshi has ~64.7k open markets) found
    #     281 clean-binary Elections series, of which only KXHOUSERACE was
    #     allowlisted. These are the D-vs-R general-election winners — the SAME
    #     class as KXHOUSERACE, Le's STRONGEST FLB domain (politics under-
    #     confident δ=+0.151). VERIFIED 2-leg (a few SENATE/GOVPARTY are 3-way
    #     w/ an independent, e.g. SENATEMT/NE, GOVPARTYRI/MI — IDENTICAL to the
    #     KXHOUSERACE 3-way case above, same band-self-protection: a leg only
    #     enters [0.75,0.97] when the race is effectively binary).
    #     NOTE: these are LONG-horizon (Nov-2026/2028, TTR 500-960d) so the
    #     30-day MAX_TTR cap (P5 capital-lockup) means they do NOT trade until
    #     ~30d before each election — adding them sets up the pipeline; the
    #     annualized-EV gate keeps them out until the lockup is short enough to
    #     pay. PRIMARIES are DELIBERATELY EXCLUDED (multi-candidate FIELDS, up to
    #     24 legs — KX*PRIMARY is not on this list). KXSECSTATE/KXLTGOV bare
    #     prefixes were REJECTED (collide with KXSECSTATEVISIT 9-leg field /
    #     KXLTGOVOKNOMR 6-leg nomination). See notes/flb_universe_recalibration_
    #     2026-06-13.md §9 + decisions.md audit-78.
    #     audit-80 RESOLVED both audit-79 open issues:
    #       (1) DISCOVERY: the runner FLB probe now ENUMERATES real child series
    #           via GET /series (cached) and probes each — so these prefix-
    #           families are discoverable (runner `_flb_discover_series`).
    #       (2) KX-FORM GAP: KX-anchored variants added below (KXSENATE/KXHOUSE/
    #           KXGOVPARTY/KXCONTROLH/KXCONTROLS), made collision-safe by the
    #           audit-80 STRUCTURAL partition guard (a multi-candidate field can
    #           never leak even if a prefix over-matches).
    #     Still TTR-gated: elections are >470 days out, so they do not trade until
    #     ~30 days pre-election (P5 capital-lockup) — the pipeline is now built +
    #     discoverable, awaiting the calendar.
    "SENATE",               # [binary-effective] US Senate race winner (D-vs-R)
    "HOUSE",                # [binary] US House district race (legacy per-district
                            # series, all verified 2-leg; sibling of KXHOUSERACE)
    "GOVPARTY",             # [binary-effective] Governor race party winner
    "CONTROLH",             # [binary] US House chamber control (D-vs-R)
    "CONTROLS",             # [binary] US Senate chamber control (D-vs-R)
    "KXATTYGEN",            # [binary] State Attorney-General race winner
    "KXSTATELEG",           # [binary] State legislature control (D-vs-R)
    "KXPRESPARTY",          # [binary-effective] Presidential race party winner
    "KXPAHOUSE",            # [binary] PA state-house control
    # audit-80: KX-anchored variants — Kalshi lists the SAME election classes
    # under both bare (SENATEMT) and KX-prefixed (KXSENATEALD) series. These
    # cover the KX-form races the bare prefixes miss. Field-collision risk
    # (a KX*NOM*/KX*PRIMARY field matching a broad prefix) is now backstopped by
    # the audit-80 STRUCTURAL ≤-leg partition guard (`partition_event_fn`), so a
    # multi-candidate field can never leak even if a prefix over-matches.
    # `KXGOVPARTY` (not bare `KXGOV`, which collides with KXGOVSHUTLENGTH).
    "KXSENATE",             # [binary-effective] KX-form Senate race winner
    "KXHOUSE",              # [binary] KX-form House district race winner
    "KXGOVPARTY",           # [binary-effective] KX-form Governor party winner
    "KXCONTROLH",           # [binary] KX-form House chamber control
    "KXCONTROLS",           # [binary] KX-form Senate chamber control
    # --- Sports: BINARY head-to-head MATCH / GAME winner ONLY (Bürgi
    #     favorite-longshot is binary). NOT outrights/fields/props/
    #     spreads/totals/in-play (those stay denied). ---
    "KXATPMATCH",           # [proven] ATP MAIN-TOUR match winner (+$17.45/100%,
                            # the clean tennis core — high-scrutiny top tier).
    # --- audit-67-followup-5 REMOVED the integrity-risk LOWER-TIER tennis:
    #     KXITFMATCH, KXITFWMATCH (ITF World Tour) + KXATPCHALLENGERMATCH,
    #     KXWTACHALLENGERMATCH (Challenger). These are the DOCUMENTED match-
    #     fixing tiers (ITIA: the large majority of fixing alerts are ITF/
    #     Challenger, ~rare on main tour). FLB BUYS THE FAVORITE; a fixed match
    #     throws the favorite, so trading these is INFORMED adverse selection
    #     against a favorite-buyer — the fat negative tail a win-often/lose-big
    #     strategy can't absorb and a ~25-market positive sample can't disprove.
    #     STAT-BACKED: on settled live fills the CLEAN universe (ex these) is
    #     +$52.92/96% market-win ($1.96/market) vs the integrity tier
    #     +$17.60/88% ($0.70/market; Challenger weakest at 82%) — the edge is
    #     NOT carried by the toxic tier; removing it RAISES average quality and
    #     makes the prove-or-bury verdict trustworthy. The lost volume is moot
    #     at the current bankroll (the per-module cap binds before market count),
    #     and there is no CLEAN binary head-to-head replacement in the universe
    #     (NBA/NHL/NFL game-winners aren't listed; everything else is props/
    #     multi-outcome/soccer-3-way). Also denylisted below (belt-and-suspenders).
    #     Re-add ONLY with strong evidence the fixing tail is absent (it won't be).
                            # NOTE: main-tour KXWTAMATCH is also NOT allowlisted —
                            # worst upset magnet (-$24/4 markets); revisit later.
    "KXIPLFINALS",          # [binary] IPL cricket final (T20 ties → super-over
                            # decides a winner, so effectively 2-way)
    "KXIPLPLAYOFF",         # [binary] IPL cricket playoff
    # --- audit-61 REMOVED soccer GAME series: KXCONMEBOLLIBGAME,
    #     KXINTLFRIENDLYGAME, KXISLGAME. Verified from market_mids that
    #     they are 3-OUTCOME (home / away / TIE — e.g.
    #     KXCONMEBOLLIBGAME-26MAY27FLUDLG → ['DLG','FLU','TIE']), NOT binary.
    #     A draw settles the "favorite" team-leg to 0, so the Bürgi binary
    #     favorite-longshot residual is undefined — this is the exact
    #     multi-outcome-field leak the allowlist exists to close (an
    #     audit-59 mislabel + my audit-60 KXISLGAME add). Only allowlist a
    #     soccer series after confirming a draw-free (knockout-decided)
    #     2-leg structure. ---
    "KXWNBAGAME",           # [binary] WNBA game winner (NOT KXWNBASPREAD)
    "KXNCAABBGAME",         # [binary] NCAA basketball GAME winner — verified
                            # head-to-head, 2-way, no tie (audit-60: 64/78
                            # live events are 2-outcome; 142 liquid tickers,
                            # the largest research-backed binary-sports series
                            # not previously allowlisted). NOT KXNCAABBREG
                            # (season-win field) / KXNCAABSPREAD / KXNCAABTOTAL
                            # (those stay denied).
    # --- audit-60: complete the binary head-to-head sports universe.
    #     Every entry below verified as 2-leg-per-event team/player-vs-
    #     opponent (no 3+ outcome events) over the live universe — the
    #     same Bürgi-binary structure as the proven tennis/soccer entries,
    #     tagged [binary] (structure-backed, not yet per-series proven;
    #     bounded by the per-event cap). Sport labels confirmed from
    #     sample matchup codes. ---
    "KXMLBGAME",            # [binary] MLB baseball game winner (e.g. COL/LAD)
    # --- audit-67-followup-6: US MAJOR PRO + top-college game winners. These
    #     are the CLEANEST possible head-to-head markets — deepest liquidity,
    #     highest scrutiny, ~zero match-fixing risk (the opposite end of the
    #     spectrum from the just-removed integrity-tennis) — and all VERIFIED
    #     2-leg binary via the authoritative REST series probe (GET /series +
    #     GET /markets?series_ticker=, NOT the subscribed-only market_mids
    #     table). They were INVISIBLE to the generic 4000-market volume-ranked
    #     scan (root cause now fixed by the per-series probe in
    #     runner._build_watchlist). The favorite-longshot bias is well-documented
    #     in these leagues; this is the clean volume that replaces the removed
    #     integrity-tennis. (NFL game-winners are 2-leg; a regular-season tie is
    #     ~0.1% and settles both legs to NO = just a rare favorite loss, NOT a
    #     tradeable 3rd leg → not the soccer-3-way class.) ---
    "KXNBAGAME",            # [binary] NBA game winner (no ties) — major pro
    "KXNHLGAME",            # [binary] NHL game winner (shootout → no ties) — major pro
    "KXNFLGAME",            # [binary] NFL game winner (ties ~0.1%, = favorite loss)
    "KXNCAAFGAME",          # [binary] NCAA FBS football game winner (top college)
    "KXIIHFGAME",           # [binary] IIHF hockey GAME winner (NOT KXIIHF,
                            # the multi-way tournament-outright field)
    "KXNCAASBGAME",         # [binary] NCAA softball game winner
    # audit-85: KXVBAGAME REMOVED from the allowlist AND denylisted below. The
    # old "volleyball" label was WRONG — it is the VIETNAM BASKETBALL ASSOCIATION
    # (team codes are Vietnamese cities: Da Nang/Hanoi/Cantho per live market_mids;
    # Kalshi's intl-basketball list confirms "Vietnam VBA"). A minor Southeast-Asian
    # league = the integrity-risk profile (Sportradar: Asia is the #1 match-fixing
    # region and basketball the #2 targeted sport; nearby cases — Philippines MPBL,
    # Singapore league) + thin/coin-flippy = the same informed-adverse-selection
    # exposure that excludes minor-cricket + integrity-tennis. 0 settled live fills.
    "KXGBLGAME",            # [binary] Greek Basket League game winner (PAN =
                            # Panathinaikos etc. — top-tier European, well-calibrated,
                            # deep liquidity; no draw — OT). Verified clean (audit-85).
    # audit-85: KXT20MATCH (men's DOMESTIC/CLUB T20) REMOVED from the allowlist
    # AND denylisted below. The series is OBSCURE minor/pop-up/club cricket
    # (ECL/ECN/ECS-style 3-letter club codes, many matches/day at one venue) —
    # the #1 ICC-ACU-documented match-fixing tier, with manipulation directed at
    # making favorites underperform/lose = informed adverse selection against a
    # favorite-buyer (same thesis as integrity-tennis + boxing above). 0 settled
    # live fills, so no proven edge is forgone. KXWT20MATCH (women's
    # INTERNATIONALS) STAYS — top-tier ICC-sanctioned 2-leg head-to-head, the
    # "safe and clean" integrity-low tier. ("KXT20MATCH" prefix does NOT match
    # "KXWT20MATCH": KXW... vs KXT...).
    "KXWT20MATCH",          # [binary] audit-80: WOMEN'S T20 cricket match winner.
                            # KEPT (audit-85): women's INTERNATIONALS (e.g. SRI/NZ,
                            # PAK/IND) — clean top-tier head-to-head, integrity-low
                            # per ICC-ACU. T20 ties resolve by super-over → a winner,
                            # so no draw leg (a rain no-result voids both legs = a
                            # rare favorite loss, not a tradeable 3rd outcome). NOT
                            # the multi-day KXCOUNTYCHAMPMATCH (which CAN draw →
                            # stays out), and NOT the denylisted men's club
                            # KXT20MATCH.
    "KXATPDOUBLES",         # [binary] ATP tennis doubles match winner
    "KXWTADOUBLES",         # [binary] WTA tennis doubles match winner
    "KXCHESSMATCH",         # [binary] chess match winner (2-player; structure-
                            # clean binary, niche — watch the band breakdown)
    # --- audit-67-followup-8 REMOVED KXBOXING (combat-sport consistency).
    #     THESIS, not P&L: the FLB favorite-longshot edge requires the
    #     favorite to be genuinely UNDER-priced (win MORE than the implied
    #     prob). Combat sports break that premise — a single punch/KO ends
    #     the bout, so even a dominant favorite has a much lower + noisier
    #     true win prob than a tennis #1 or an MLB team, AND boxing carries
    #     documented judging/integrity issues. That is exactly why UFC/MMA/
    #     Bellator are already denylisted (KXUFCFIGHT, KXMMAFIGHT, KXBELLATOR
    #     + the UFC prop families). Keeping KXBOXING IN was the lone
    #     combat-sport inconsistency. Removed on the thesis (weak/fat-tailed
    #     favorite premise + integrity), consistent with the rest of the
    #     combat-sport exclusions. (Corroborating but NOT the reason: on the
    #     live sample boxing favorites won just 3-of-9 fills / 33% — a
    #     thesis-violation signature, not mere variance — but the decision
    #     rests on structure, not the small sample.) Also denylisted below.
    # --- audit-66: extend the PROVEN maker-NO favorite-longshot harvest into
    #     more BINARY World/Media/politics event markets. These are the
    #     structural siblings of the proven winners (KXTRUMPMENTION +$3.50/16-0,
    #     KXNBAAPOLOGY, KXTRUMPTIME) — discrete "will <event> happen [by date]"
    #     yes/no markets in Le's strongest FLB domain (politics/World), where
    #     retail over-prices the narrative longshot and FLB fades it (BUY the
    #     NO favorite). Each verified binary (single-market or independent
    #     mention/deadline yes/no — NOT a multi-outcome partition) from live
    #     market_mids. Entertainment is DELIBERATELY EXCLUDED (Le 2026
    #     opposite-direction bias — the domain_filter already blocks
    #     category=='Entertainment' as defense in depth), and the multi-outcome
    #     time-bucket ladder KXEVENTTIMES is excluded by construction. ---
    # audit-81: KXPERSONMENTION REMOVED from this allowlist (it lives in
    # EXCLUDED_SERIES_PREFIXES only — toxic open-window utterance-mention class,
    # net -$0.076/ct). Unlike KXTRUMPMENTION (which STAYS allowlisted so its
    # hyphenated denylist `KXTRUMPMENTION-` can spare the positive sibling
    # KXTRUMPMENTIONB), KXPERSONMENTION has NO positive sibling, so listing it in
    # both was a pure contradiction. The `_no_allow_deny_contradiction` invariant
    # test now forbids any exact string in both lists.
    # audit-84b: KXMURKOWSKIENDORSE (endorsement) + KXPLATNERDROPOUT (dropout)
    # ALSO REMOVED — denylisted with the speech-act class. They are SINGLE-AGENT
    # DISCRETIONARY ANNOUNCEMENTS (one person privately decides whether/when to
    # endorse or drop out; insiders know first), so FLB-the-favorite-buyer sits
    # on the wrong side of informed flow — the SAME toxic structure as the
    # utterance class, NOT a multi-agent vote/race outcome. See the EXCLUDED
    # "single-agent discretionary announcement" block for the refined principle.
)


# ---- audit-66c: Le-domain band-EXTENSION (underconfident-domain favorites) --
# Le 2026 (research/papers, already cited): POLITICS is UNDERCONFIDENT — slope
# ~1.48, intercept +0.151 — so favorites are systematically UNDER-priced and the
# effect is LARGEST in the 0.55-0.80 mid-range. FLB's main band is [0.75, 0.97],
# so it SKIPS the under-priced politics favorites in [0.55, 0.75) — exactly where
# Le says the edge is biggest. This config powers a SEPARATE, PAPER-GATED module
# (`flb_underconfident`) that trades that gap on politics/World ONLY (the
# underconfident domain), NON-OVERLAPPING with the live FLB band, reusing all the
# proven FLB machinery. The live calibrator's Le α supplies the per-market edge;
# the existing edge_lo + annualized-EV gates still must clear (a thin 0.65 edge is
# filtered). Sports stays [0.75,0.97] (Le: short-sports well-calibrated, slope
# ~1.0 — no mid-range edge there). Entertainment/weather EXCLUDED (Le: those are
# OVERconfident, opposite sign — the domain_filter already blocks them).
# See notes/edge_hunt_synthesis_2026-06-04.md.
UNDERCONFIDENT_FAVORITE_MIN_PRICE = Decimal("0.55")
UNDERCONFIDENT_FAVORITE_MAX_PRICE = Decimal("0.75")  # live FLB owns [0.75, 0.97]

# Politics/World subset of ALLOWED_SERIES_PREFIXES — the underconfident-domain
# universe for the band-extension. (KXHOUSERACE = D-vs-R; the rest are binary
# mention/deadline/event markets in Le's strongest FLB domain.) Sports prefixes
# are deliberately NOT here (Le: short-sports is well-calibrated).
# audit-81: KXTRUMPMENTION + KXPERSONMENTION REMOVED here too — they are the
# DENYLISTED toxic open-window utterance class (is_excluded wins in on_orderbook,
# so they were already dead in this paper module), and they were the dominant,
# net-negative chunk of the underconfident paper test (CLV -$0.12/ct). Removing
# them lets the band-extension test run on the CLEAN politics-event + structured-
# mention universe it was meant to test.
# audit-84: the speech-act/utterance class (KXLASTWORDMENTION, KXHEARINGMENTION,
# KXTRUMPTIME, KXNBAAPOLOGY, KXTRUMPAPOLOGY, KXTRUMPKENNEDYNAME) REMOVED here too —
# now whole-class denylisted (is_excluded wins, so they were already dead in this
# paper module). Left: genuine politics-EVENT binaries (approval up/down, D-vs-R
# House race, endorsement, dropout) — Le's underconfident domain, the band
# extension's actual target.
UNDERCONFIDENT_ALLOWED_SERIES_PREFIXES: tuple[str, ...] = (
    "KXVOTEHUBTRUMPUPDOWN", "KXHOUSERACE",
    # audit-84b: KXMURKOWSKIENDORSE + KXPLATNERDROPOUT removed (single-agent
    # discretionary announcements — now denylisted with the speech-act class).
)


def is_underconfident_allowed_series(market_ticker: str) -> bool:
    """audit-66c: True if the series is in the politics/World underconfident-
    domain subset (the band-extension universe). Used by the PAPER-gated
    `flb_underconfident` module; the live FLB allowlist is unaffected."""
    return any(
        market_ticker.startswith(p) for p in UNDERCONFIDENT_ALLOWED_SERIES_PREFIXES
    )


# Le 2026 politics calibration slope (logit space): realised_logit = intercept
# + slope * price_logit. Politics is UNDERCONFIDENT (slope>1, intercept>0), so
# the favorite's TRUE probability exceeds its price in the mid-range — the edge
# the band-extension harvests and the GENERIC calibrator under-applies (its
# mid-range politics edge_lo is ~0, disagreeing with Le's headline slope; the
# paper test resolves which is right against settlement). Central Le estimates;
# the HAIRCUT is the one clear discount ("half-believe Le until the forward
# test confirms") — it also covers Le's slope CI (0.93-1.83) + the calibrator's
# skepticism. Politics-only (the only Le underconfident domain worth trading;
# weather/entertainment are OVERconfident = opposite sign, excluded).
LE_POLITICS_SLOPE = 1.48
LE_POLITICS_INTERCEPT = 0.151
LE_EDGE_HAIRCUT = 0.5  # size on HALF the Le-implied edge (paper-test safety)


def le_underconfident_true_prob(fav_price: float) -> float:
    """audit-66c: Le-slope TRUE probability of a politics FAVORITE priced at
    `fav_price`, via the logit calibration line. Returns a probability in
    (0,1). For fav_price <= 0 or >= 1 (degenerate), returns fav_price
    unchanged. This is the band-extension's fair-value model — it encodes
    Le's measured politics underconfidence that the generic Bürgi/Whelan
    calibrator does not. The caller applies LE_EDGE_HAIRCUT for sizing.
    """
    import math
    if fav_price <= 0.0 or fav_price >= 1.0:
        return fav_price
    price_logit = math.log(fav_price / (1.0 - fav_price))
    true_logit = LE_POLITICS_INTERCEPT + LE_POLITICS_SLOPE * price_logit
    return 1.0 / (1.0 + math.exp(-true_logit))


def is_allowed_series(market_ticker: str) -> bool:
    """Audit-59: True if the market's series is on the structural
    allowlist (research-backed binary politics + binary sports MATCH).

    Mirrors is_excluded_series's longest-prefix-match semantics. FLB
    trades a Kalshi series ONLY if this returns True AND
    is_excluded_series returns False (denylist wins — defense in depth).

    Kalshi-only: the allowlist is built from Kalshi `KX...` series
    prefixes. Callers scope this to venue=='kalshi' so FLB-on-Polymarket
    (which has its own ticker namespace) is unaffected.

    See notes/flb_universe_decision_2026-06-01.md.
    """
    return any(market_ticker.startswith(p) for p in ALLOWED_SERIES_PREFIXES)


# ---- Polymarket.US structural allowlist (audit-66) ----------------------
# FLB-on-Polymarket forward testing. The Kalshi allowlist above is built
# from `KX...` series prefixes and is scoped to venue=='kalshi'; PM has its
# own slug namespace (lowercase `prefix-...-leg`), so it needs its OWN
# structural allowlist or FLB would leak into PM's MANY multi-outcome
# championship/primary futures (e.g. `tec-mlb-champ-...-{atl,sd,chc,phi,...}`
# = an 11-leg field, `tec-fifa-wc-...-winner` = 9 legs). The Bürgi
# favorite-longshot residual is BINARY-only; on a multi-outcome field the
# "favorite" leg's complement is a longshot-basket, NOT the binary residual
# — the exact leak the Kalshi allowlist closed (audit-59 −$40.64).
#
# CONSERVATIVE SEED — only prefixes VERIFIED 2-leg-per-event from live
# `market_mids`. Grow this the same disciplined way the Kalshi list grew
# (audit-59→60→61): confirm a draw-free 2-outcome structure before adding.
# PM stays POLYMARKET_MODE=paper; this gate makes the paper forward test
# measure the SAME binary edge as Kalshi, not a multi-outcome confound.
PM_ALLOWED_SERIES_PREFIXES: tuple[str, ...] = (
    # --- Binary politics: D-vs-R chamber control (Le's strongest FLB
    #     domain; structurally identical to the Kalshi KXHOUSERACE entry).
    #     Verified 2-leg from market_mids: → ['dem','rep']. ---
    "paccc-usho-midterms",   # [binary] US House control — Democrat vs Republican
    "paccc-usse-midterms",   # [binary] US Senate control — Democrat vs Republican
    # NOTE: deliberately NOT seeded yet (revisit after 2-leg verification):
    #   - `enwc-usgubp-*` / `enwc-ushrp-*` district races — some are PRIMARIES
    #     with >2 candidates (observed 4- and 10-leg events) → multi-outcome.
    #   - `tec-*-winner` / `tec-*-champ` outrights — multi-team fields.
    #   - 2-finalist award markets (mlb cy/roy/mvp) — finalist count varies.
)


def is_pm_allowed_series(market_ticker: str) -> bool:
    """audit-66: True if a Polymarket.US slug is on the PM structural
    allowlist (research-backed binary head-to-head only).

    The PM analogue of is_allowed_series. Callers scope this to
    venue=='polymarket'. FLB trades a PM market ONLY if this returns True
    — there is no PM denylist yet because the allowlist is already a
    strict positive filter (a PM market not explicitly verified-binary is
    rejected, fail-CLOSED). Keeps FLB-on-PM forward testing measuring the
    binary Bürgi edge, never a multi-outcome leak.
    """
    return any(market_ticker.startswith(p) for p in PM_ALLOWED_SERIES_PREFIXES)


# ---- audit-66: PM runtime STRUCTURAL binary-event classifier --------------
# The PM allowlist above is a static prefix list (always-binary politics). But
# PM's biggest *volume* of clean binaries is dynamic: championship/playoff
# FINALS (e.g. `tec-nba-champ-...` once down to 2 teams: ny/sa) and 2-candidate
# races. Those can't be prefix-allowlisted because the SAME series is a 30-leg
# multi-outcome field early in the season — only the *current leg count*
# distinguishes a tradeable binary from a multi-outcome leak. So we classify at
# runtime from the full PM market pull.
#
# A PM event is a genuine BINARY iff: exactly 2 active legs, NEITHER a draw/tie
# leg (soccer 3-way protection — the audit-61 lesson), AND the two legs' YES
# prices sum to ≈1.0 (the decisive structural test: two mutually-exclusive-and-
# exhaustive outcomes sum to 1; two longshot legs of a partially-observed
# multi-outcome field sum to ≪1, so the sum-to-1 gate is ROBUST to a partial
# market pull that happens to show only 2 of N legs).
PM_DRAW_TOKENS: frozenset[str] = frozenset({"draw", "tie", "tied", "nc", "void"})
PM_BINARY_SUM_LO: float = 0.90   # two-leg YES sum must fall in [lo, hi] to be
PM_BINARY_SUM_HI: float = 1.10   # accepted as a complete binary outcome space


def pm_event_key(ticker: str) -> str:
    """The PM event slug = the ticker minus its final `-leg` token
    (`tec-nba-champ-2026-07-01-ny` → `tec-nba-champ-2026-07-01`). Legs of
    the same event share this key.

    audit-68 FIX: a multi-leg PM event's legs are ALPHABETIC team/candidate
    codes (ny, sa, car, dem, …). A trailing PURE-DIGIT token is a DATE
    component (`aec-nhl-car-veg-2026-06-06`), NOT an outcome leg — such slugs
    are single-market-per-event binaries (both sides already in the slug). The
    old unconditional rsplit merged two different game DATES of the same
    matchup (`…-06-06` + `…-06-09`) into a phantom 2-leg event whose two ~0.50
    mids passed the sum-to-1 gate → a false-binary mis-pairing of unrelated
    dates. Treat a digit-trailing slug as its own (single-leg) event so the
    classifier's 'exactly 2 legs' test correctly rejects it (the real
    finals binary still comes through the proper multi-leg series, e.g.
    `tec-nhl-scw`). See decisions.md."""
    if "-" not in ticker:
        return ticker
    head, last = ticker.rsplit("-", 1)
    if last.isdigit():           # trailing date component, not an outcome leg
        return ticker
    return head


def pm_binary_event_tickers(markets) -> set[str]:
    """audit-66: from a list of PM Market objects, return the set of tickers
    that belong to a genuine 2-outcome BINARY event (per the rule above).

    Pass the FULL PM market pull (`_build_pm_watchlist` already lists ~500
    open PM markets) so the per-event leg count is complete. FLB-on-PM then
    trades a market iff it is on the static PM allowlist OR in this set —
    closing the multi-outcome leak while unlocking the finals/2-way volume.
    """
    from collections import defaultdict

    def _yes(m) -> Optional[float]:
        # Use the MID (spread-removed) so two complementary legs of a true
        # binary sum to ≈1.0 regardless of the per-leg vig; yes_ask alone
        # inflates the sum (e.g. an NBA-champ ny+sa summed to 1.14 on asks),
        # which would either falsely reject a binary or falsely accept an
        # incomplete field. Fall back to ask/last when one side is missing.
        yb, ya = getattr(m, "yes_bid", None), getattr(m, "yes_ask", None)
        try:
            if yb is not None and ya is not None:
                return (float(yb) + float(ya)) / 2.0
        except (TypeError, ValueError):
            pass
        for attr in ("yes_ask", "yes_bid", "last_price"):
            v = getattr(m, attr, None)
            if v is not None:
                try:
                    return float(v)
                except (TypeError, ValueError):
                    continue
        return None

    by_event: dict[str, list] = defaultdict(list)
    for m in markets:
        if getattr(m, "venue", None) != "polymarket":
            continue
        by_event[pm_event_key(m.ticker)].append(m)

    out: set[str] = set()
    for _ev, legs in by_event.items():
        if len(legs) != 2:
            continue  # exactly-two-leg requirement
        if any(
            m.ticker.rsplit("-", 1)[-1].lower() in PM_DRAW_TOKENS for m in legs
        ):
            continue  # soccer / draw-capable → reject the whole event
        ys = [_yes(m) for m in legs]
        if any(y is None for y in ys):
            continue
        s = sum(ys)  # type: ignore[arg-type]
        if PM_BINARY_SUM_LO <= s <= PM_BINARY_SUM_HI:
            out.update(m.ticker for m in legs)
    return out


# ---- Per-band Bürgi targets (kill criterion thresholds) ----
# Used by src/core/kill_criteria.check_flb_residual to decide whether the
# realized weekly hit rate has fallen below the band-specific target. The
# thresholds come from Bürgi/Deng/Whelan 2026 Table 4 col 1 — paper_win_rate
# at each price bucket. Operator may override here without touching the
# kill-criteria source.
BAND_TARGETS: tuple[tuple[float, float, float], ...] = (
    (0.70, 0.80, 0.78),
    (0.80, 0.90, 0.88),
    (0.90, 0.95, 0.95),
    (0.95, 1.00, 0.98),
)
