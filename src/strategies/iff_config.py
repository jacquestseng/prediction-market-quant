"""Tuned retail-flow / sybil-detection thresholds — consumed by
``src/strategies/retail_flow.py`` and Module 8
(``cross_venue_retail_fade``).

Originally the config for Module 6 (informed_flow_fader) which was
removed in audit-49 after its thesis was empirically inverted on the
Kalshi 2024 corpus. The thresholds + Akey/Liu mechanics remain useful
for the deferred cross-venue retail fade so we keep this module as
the single source of truth. The file name (``iff_config.py``) is
preserved for git-blame continuity; future renames are fine if
desired.

References:
- research/papers/akey_gregoire_harvie_martineau_2026_who_wins.pdf
  (informed-flow identification on Kalshi)
- research/papers/liu_2026_wisdom_insider_sybil.pdf (insider/sybil
  signatures — informs the avoid-markets-with-sybil-pattern guard)
- research/kalshi_docs/incentive_programs/kalshi_lip_scoring_formula.md
  (we stay maker-default per LIP score discipline)
"""
from __future__ import annotations

from decimal import Decimal


# Trade-size buckets in dollars (size × price).
# Retail clip: < $20 notional (Kalshi clip distribution is larger than
#                              Akey 2026's original $5 threshold — that
#                              study used .com / Polymarket data where
#                              wallet-funded retail dominates. Session-10
#                              Becker probe showed zero signals at $5;
#                              $20 admits the next-tier retail flow that
#                              dominates Kalshi's volume by count).
# Mid clip:    $20–$100  (active retail / small advisors)
# Informed:    > $100    (institutional / informed)
RETAIL_CLIP_NOTIONAL_MAX = Decimal("20.00")
INFORMED_CLIP_NOTIONAL_MIN = Decimal("100.00")

# Sliding window over which we compute retail pressure
RETAIL_WINDOW_SECONDS = 15 * 60  # 15 min

# Minimum trade count before pressure score is meaningful
MIN_TRADES_FOR_SIGNAL = 8

# Retail-pressure threshold to emit a fade signal. 0.0–1.0 fraction of
# recent notional that was retail-clip-sized in the same direction.
RETAIL_PRESSURE_THRESHOLD = 0.65

# Off-hours weighting. Kalshi is 24/7 but professional flow concentrates
# in US market hours (13:30–20:00 UTC). Weekend / off-hours flow is
# more retail-skewed; we boost the retail score by this multiplier.
OFFHOURS_RETAIL_BOOST = 1.20

# Confidence floor — we only emit if calibrated edge_lower exceeds this
# (in dollars per contract), to avoid sub-fee noise.
EDGE_FLOOR_DOLLARS = Decimal("0.005")

# Minimum mid-deviation that must accompany the retail pressure for us
# to fade. If the retail flow hasn't actually moved the price, there's
# no reversion to capture.
MIN_MID_DEVIATION_DOLLARS = Decimal("0.01")

# Fade fair-value reversion target. We don't aim all the way back to
# pre-pressure mid; we aim ~50% reversion (typical maker-driven
# mean-reversion). Configurable so we can tune.
FADE_REVERSION_FRACTION = 0.5

# Capital allocation default
DEFAULT_CAPITAL_ALLOCATION = 0.15

# Domain filter — Akey's findings concentrate in politics/sports where
# retail flow is identifiable. Crypto retail is harder to fade
# (correlated with off-platform sentiment shocks). Weather has no real
# directional retail flow per Le 2026. We skip these explicitly.
EXCLUDED_DOMAINS = frozenset({"weather", "entertainment"})

# Sybil / coordinated-flow guard (Liu 2026). If recent trades show
# a cluster of N or more identical-clip-size trades within T seconds,
# treat as suspect coordinated flow and SKIP fading (uncertain whether
# it's retail or insider).
SYBIL_CLUSTER_MIN_COUNT = 5
SYBIL_CLUSTER_WINDOW_SECONDS = 30
