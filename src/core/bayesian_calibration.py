"""Hierarchical Bayesian fair-value model for the FLB strategy.

Replaces the OLS Mincer-Zarnowitz regression in kalshi-flb's bias_model
with a Bayesian model that:

- Carries Bürgi/Deng/Whelan (2026) Table 4 col 1 priors (α=-1.736,
  ψ=0.034) as the *prior* on the favorite-longshot bias coefficients.
- Applies domain-specific α intercepts per Le 2026 §3 (politics +0.15,
  sports/macro/crypto 0, weather/entertainment -0.09).
- Returns a posterior MEAN and posterior SE on the true win probability,
  given (price, domain, time_to_resolution, trade_size_bin) inputs.
- Powers Kelly-fractional sizing with the posterior CI lower bound.

DESIGN CHOICE (not from research): we use closed-form Normal-Normal
conjugate updates rather than PyMC / numpyro. The posterior of
(α, ψ) | data under independent Gaussian priors and Gaussian likelihood
is itself Gaussian; the closed form lets us run thousands of evaluations
per tick without sampling overhead. The richer hierarchical model
(domain partial-pooling) is a separate Phase 2.

References:
- research/papers/burgi_deng_whelan_2025_makers_takers_kalshi.pdf  Table 4
- research/papers/le_2026_decomposing_crowd_wisdom.pdf §3 (domain priors)
- research/datasets/becker/data/  (data source for posterior updates)
- CLAUDE.md P3 (domain priors), F3 (Bayesian replacement for MZ)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Literal, Optional

# ---- Le 2026 §3 domain α intercepts ---------------------------------------

Domain = Literal[
    "politics", "sports", "macro", "crypto", "weather", "entertainment", "other"
]

# Audit-67-followup-4 (clarity, NOT a behavior change): these α values are added
# inside the CENTS-SPACE Bürgi regression (y_cents = α + α_domain + (1+ψ)·P_cents),
# so +0.15 here shifts the win-rate by 0.15 CENTS ≈ 0.0015 in probability — it is
# INTENTIONALLY ~3 orders of magnitude smaller than Le's actual +0.151 LOGIT-space
# intercept (which lives, correctly transformed, in flb_config.LE_POLITICS_INTERCEPT
# + the separate flb_underconfident paper module). The sign is what matters on the
# live path: a small upward nudge to politics favorites (buy-the-favorite is +EV),
# kept deliberately de-rated so the live FLB book stays conservative. Do NOT "scale
# this up" to Le's full effect without converting to logit space (a real behavior
# change on the live book).
LE_DOMAIN_ALPHA: dict[Domain, float] = {
    "politics": +0.15,        # favorite compression — buy favorite +EV (cents-space; see note above)
    "sports": 0.0,
    "macro": 0.0,
    "crypto": 0.0,
    "weather": -0.09,         # opposite-direction bias
    "entertainment": -0.09,
    "other": 0.0,
}


# Audit-23.16: minimum settled-fill count per domain before we override
# Le's prior with empirical data. 30 is the standard small-sample
# threshold and matches CLAUDE.md P6.c forward-test gate convention.
# Below this the empirical mean is noise-dominated; Le's published
# value is a better point estimate.
EMPIRICAL_ALPHA_MIN_SAMPLES = 30

# Audit-23.16: cap on how far empirical α can shift from Le's prior.
# A 0.15 unit shift in the regression equals ~15¢ adjustment to win
# rate at p=0.5; larger shifts in our small-sample regime almost
# certainly reflect path-dependence or selection bias, not real
# bias. Bound to [Le - 0.20, Le + 0.20] so empirical updates can
# refine but not flip the sign of the prior.
EMPIRICAL_ALPHA_MAX_SHIFT = 0.20


# ---- Bürgi/Deng/Whelan 2026 Table 4 col 1 priors --------------------------

BURGI_ALPHA_MEAN = -1.736
BURGI_ALPHA_SE = 0.153
BURGI_PSI_MEAN = 0.034
BURGI_PSI_SE = 0.005
BURGI_N = 156_986


# Audit-23.13: Bürgi/Deng/Whelan 2025 Table 4 col 1 EMPIRICAL paper_wr
# per band. Used as a CEILING on the predicted wr to fix two structural
# overconfidence bugs in the MZ regression:
#   1. At p>=0.99, regression predicts y=100.6 → wr_mean clips to 1.0,
#      then CI_lower = 1.0 - 1.96*σ ≈ 0.99 → edge = +0¢ "phantom edge"
#      even though Bürgi data says paper_wr in this band is 98%.
#   2. At p<=0.01 (longshot YES), regression predicts y=-0.7 → wr_mean
#      clips to 0.0, then CI_upper = 0 + 1.96*σ → ~0 → edge_NO = +0¢
#      same artifact mirrored for the longshot side.
# The empirical ceiling clips wr_mean at the band's actual paper_wr,
# which makes edge correctly NEGATIVE when price exceeds the band's
# empirical win rate (e.g. p=0.99 vs band 0.98 → edge -1¢).
#
# Mid-range (0.30 <= p < 0.70) is unaffected — Bürgi shows no FLB bias
# in the middle; the regression's MZ extrapolation is fine there.
BURGI_BUCKET_WR_CEILING: tuple[tuple[float, float, float], ...] = (
    # (price_lo_inclusive, price_hi_exclusive, paper_wr_ceiling)
    # Favorite side (high prices) — paper_wr is the empirical CEILING:
    (0.99, 1.00, 0.985),  # extrapolation past Bürgi top band
    (0.95, 0.99, 0.98),
    (0.90, 0.95, 0.95),
    (0.80, 0.90, 0.88),
    (0.70, 0.80, 0.78),
    # Longshot side (low prices) — paper_wr is the empirical CEILING
    # for predicted YES wr (longshots win LESS than priced; mirror of
    # the favorite compression):
    (0.20, 0.30, 0.18),
    (0.10, 0.20, 0.10),
    (0.05, 0.10, 0.05),
    (0.01, 0.05, 0.02),
    (0.00, 0.01, 0.015),
    # Mid-range omitted — no Bürgi correction.
)


def bucket_paper_wr_ceiling(price: float) -> Optional[float]:
    """Empirical paper_wr ceiling for the Bürgi band containing price.

    Returns None for the mid-range (0.30 <= p < 0.70), where Bürgi
    shows no FLB bias and the MZ regression's prediction is the
    correct unbiased estimate. Outside mid-range, returns the band's
    empirical paper_wr — used by `estimate()` as `min(wr_mean, ceiling)`
    to prevent boundary-extrapolation overconfidence.
    """
    p = float(price)
    for lo, hi, wr in BURGI_BUCKET_WR_CEILING:
        if lo <= p < hi:
            return wr
    return None


@dataclass(frozen=True)
class _Posterior:
    """Closed-form Gaussian posterior for (α, ψ) given prior + observations."""

    alpha_mean: float
    alpha_se: float
    psi_mean: float
    psi_se: float
    n_obs: int
    n_pm_obs: int = 0
    """Audit P0-32: the SE inflator for PM markets reads this field;
    pre-fix it didn't exist (getattr returned 0 forever, inflator
    stayed at 1.5x). Now: explicit field, default 0; updated by
    set_pm_observations() as pm_trades accumulate. Reaches 1.0x at
    n>=1000 (~30+ days of PM volume)."""


def _conjugate_update(
    *,
    prior_mean: float,
    prior_se: float,
    obs_mean: float,
    obs_se: float,
) -> tuple[float, float]:
    """Normal-Normal conjugate update: posterior of mean given Gaussian
    prior and Gaussian observations.

    Posterior precision is the sum of prior + obs precision; mean is
    the precision-weighted average."""
    prior_var = prior_se ** 2 if prior_se > 0 else 1e-9
    obs_var = obs_se ** 2 if obs_se > 0 else 1e9
    post_var = 1.0 / (1.0 / prior_var + 1.0 / obs_var)
    post_mean = (prior_mean / prior_var + obs_mean / obs_var) * post_var
    return post_mean, math.sqrt(post_var)


def _domain_of(category: Optional[str]) -> Domain:
    """Map a venue-native category string to a Le-2026 domain bucket.

    Bucket grouping per Le 2026 §3 Table — same α intercepts apply
    across markets within a bucket, so we want a coarse but defensible
    mapping. Substring matching handles Kalshi's Title-Case 'Sports',
    'Politics', 'Economics', 'Climate' as well as Polymarket's
    'Pop Culture', 'World Affairs' etc.

    Reference for venue category strings:
    - Kalshi: per /v2/events response, event.category is one of
      'Sports', 'Politics', 'Economics', 'Climate', 'Crypto', 'Culture',
      'Tech', 'Worldview', 'Entertainment' (Title Case). Verified
      session-19 against live API.
    - Polymarket: /v1/markets/{slug} returns category + tags. Tags
      include 'Politics', 'Sports', 'Crypto', 'Pop Culture',
      'World Affairs', etc.
    """
    if not category:
        return "other"
    cat = category.lower()
    if "politic" in cat or "election" in cat or "potus" in cat or "senate" in cat:
        return "politics"
    if (
        "sport" in cat
        or "nfl" in cat or "nba" in cat or "mlb" in cat or "nhl" in cat
        or "soccer" in cat or "tennis" in cat or "golf" in cat or "ufc" in cat
    ):
        return "sports"
    if (
        # Kalshi 'Economics' maps here — was missing pre-session-19.
        "macro" in cat or "econom" in cat
        or "fed" in cat or "cpi" in cat or "jobs" in cat
        or "gdp" in cat or "rate" in cat or "inflation" in cat
    ):
        return "macro"
    if "crypto" in cat or "btc" in cat or "eth" in cat or "bitcoin" in cat:
        return "crypto"
    if "weather" in cat or "climate" in cat or "temperature" in cat or "hurricane" in cat:
        return "weather"
    if (
        "entertainment" in cat or "oscar" in cat or "music" in cat
        or "pop culture" in cat or "celeb" in cat or "award" in cat
        or "tv" in cat or "movie" in cat
    ):
        return "entertainment"
    return "other"


# ---- Public API -----------------------------------------------------------


@dataclass
class CalibrationResult:
    """Posterior estimate of true win probability at a given price."""

    price: Decimal
    domain: Domain
    win_rate_mean: float
    win_rate_se: float
    win_rate_ci_lower_95: float
    win_rate_ci_upper_95: float
    edge_mean: float          # win_rate_mean - price
    edge_ci_lower_95: float   # win_rate_ci_lower_95 - price


class BayesianCalibrator:
    """Hierarchical Bayesian calibrator for FLB fair value.

    The base model: linear win rate vs price with a domain-specific
    intercept shift:

        win_rate(P, domain) = (alpha + alpha_domain + (1 + psi) * P_cents) / 100

    where (alpha, psi) carry Bürgi prior + observed posterior, and
    alpha_domain is Le's domain α (a fixed adjustment, treated as
    known-with-zero-uncertainty for v1).

    The 95% CI uses 1.96σ. Edge is mean win rate minus the price; Kelly
    sizing uses the lower bound of the edge (the lower CI of win rate).
    """

    def __init__(
        self,
        *,
        prior_alpha_mean: float = BURGI_ALPHA_MEAN,
        prior_alpha_se: float = BURGI_ALPHA_SE,
        prior_psi_mean: float = BURGI_PSI_MEAN,
        prior_psi_se: float = BURGI_PSI_SE,
        n_prior: int = BURGI_N,
    ) -> None:
        self.posterior = _Posterior(
            alpha_mean=prior_alpha_mean,
            alpha_se=prior_alpha_se,
            psi_mean=prior_psi_mean,
            psi_se=prior_psi_se,
            n_obs=n_prior,
        )

    def update_with_observations(
        self,
        *,
        obs_alpha_mean: float,
        obs_alpha_se: float,
        obs_psi_mean: float,
        obs_psi_se: float,
        n_added: int,
    ) -> None:
        """Update posterior with new (α, ψ) point estimates from our own
        resolved trades (e.g., re-fitting MZ on the last quarter)."""
        a_mean, a_se = _conjugate_update(
            prior_mean=self.posterior.alpha_mean,
            prior_se=self.posterior.alpha_se,
            obs_mean=obs_alpha_mean,
            obs_se=obs_alpha_se,
        )
        p_mean, p_se = _conjugate_update(
            prior_mean=self.posterior.psi_mean,
            prior_se=self.posterior.psi_se,
            obs_mean=obs_psi_mean,
            obs_se=obs_psi_se,
        )
        self.posterior = _Posterior(
            alpha_mean=a_mean, alpha_se=a_se,
            psi_mean=p_mean, psi_se=p_se,
            n_obs=self.posterior.n_obs + n_added,
        )

    def set_pm_observations(self, n: int) -> None:
        """Update the count of PM-specific observations (used by
        _pm_se_multiplier to decay the inflator). Audit P0-32: pre-fix
        no caller updated this; the inflator stayed at 1.5x forever.
        Wired from the runner's _market_mids_persist_loop or a
        periodic /pm_trades count query.
        """
        from dataclasses import replace
        self.posterior = replace(self.posterior, n_pm_obs=max(0, int(n)))

    def _pm_se_multiplier(self) -> float:
        """Posterior SE inflator for PM markets (audit-9.7).

        Starts at 1.5x when no PM data has been observed. Decays
        toward 1.0x as PM observations accumulate, reaching 1.0x at
        ≥1000 observed PM resolutions (= ~30+ days of meaningful
        pm_trades volume). The decay is `1.0 + 0.5 × exp(-n/300)`
        so the inflator drops below 1.1x around n=300, below 1.05x
        around n=900.

        Counts PM-specific observations from the underlying corpus.
        For now the calibrator is single-corpus (Kalshi-trained) so
        n_pm_obs starts at 0. Future enhancement: track PM-specific
        observations and decay automatically as ``update_from_observations``
        records them with venue='polymarket'.
        """
        n_pm_obs = getattr(self.posterior, "n_pm_obs", 0)
        return 1.0 + 0.5 * math.exp(-n_pm_obs / 300.0)

    def estimate(
        self,
        *,
        price: Decimal,
        category: Optional[str] = None,
        domain: Optional[Domain] = None,
        venue: Optional[str] = None,
    ) -> CalibrationResult:
        """Posterior mean + 95% CI on the true win probability.

        Caller may pass either the raw `category` string from Get Market
        or an already-bucketed `domain`. Domain wins if both supplied.

        Audit M8: when ``venue='polymarket'`` is passed, log a one-time
        warning that the prior is calibrated on Kalshi 2024 + Becker's
        polymarket.com data — neither directly applies to .US until ≥30
        days of .US trade data has been ingested. Returning the
        Kalshi-prior estimate is the right BEHAVIOUR (better than no
        calibration) but the operator should know.
        """
        if venue == "polymarket" and not getattr(self, "_pm_caveat_logged", False):
            import logging as _logging
            _logging.getLogger(__name__).warning(
                "bayesian_calibration_pm_caveat",
                extra={
                    "explainer": (
                        "Bürgi prior is calibrated on Kalshi + Becker .com "
                        "data; .US-specific recalibration pending ≥30 days "
                        "of pm_trades ingest. Posterior SE inflated by "
                        f"{self._pm_se_multiplier()}x for PM markets so "
                        "the CI-lower edge is more conservative."
                    ),
                    "venue": "polymarket",
                },
            )
            object.__setattr__(self, "_pm_caveat_logged", True)
        d: Domain = domain if domain is not None else _domain_of(category)
        # Per-cent units in the regression
        P_cents = float(price) * 100.0
        alpha_d = LE_DOMAIN_ALPHA[d]
        # win_rate (as cents value y) = (α + α_domain) + (1+ψ) * P_cents
        # var(y) = var(α) + P_cents² · var(ψ)  (independent priors)
        y_mean = (
            self.posterior.alpha_mean + alpha_d
            + (1.0 + self.posterior.psi_mean) * P_cents
        )
        y_var = (
            self.posterior.alpha_se ** 2
            + (P_cents * self.posterior.psi_se) ** 2
        )
        y_se = math.sqrt(y_var)
        # Audit-9.7: PM uncertainty widener. The Bürgi posterior was
        # fit on Kalshi 2024 + Becker .com data — Polymarket.US has
        # different retail composition (13% retail vs Kalshi's 85%+),
        # different platform incentive structure, and different
        # tick rounding. Until ≥30 days of pm_trades data lets us
        # refit, we INFLATE the posterior SE for PM markets so:
        #   1. The CI-lower edge gate (used by FLB) is more conservative
        #      → fewer false-positive PM signals.
        #   2. The Kelly sizer (which uses CI-lower as the edge) takes
        #      smaller positions on PM until calibration improves.
        # The multiplier is a soft prior — explicit factor avoids the
        # "we're trading PM blind on Kalshi numbers" failure mode.
        if venue == "polymarket":
            y_se = y_se * self._pm_se_multiplier()
        # Convert cents -> dollars probability
        wr_mean = y_mean / 100.0
        wr_se = y_se / 100.0
        # Clamp to [0,1] for the means; CI bounds clamped after offset.
        wr_mean = max(0.0, min(1.0, wr_mean))
        # Audit-23.13: empirical Bürgi-band ceiling. The MZ regression
        # linearly extrapolates past 0.95 / under 0.05; combined with
        # the [0,1] clip on wr_mean this produced "+0¢ phantom edge"
        # at boundary prices where Bürgi data says edge is negative.
        # Capping wr_mean at the band's empirical paper_wr makes edge
        # correctly negative (e.g. at p=0.99 → wr=0.98, edge=-1¢).
        # Mid-range (0.30-0.70) skipped — no FLB bias to correct.
        ceiling = bucket_paper_wr_ceiling(float(price))
        if ceiling is not None and wr_mean > ceiling:
            wr_mean = ceiling
        ci_lo = max(0.0, wr_mean - 1.96 * wr_se)
        ci_hi = min(1.0, wr_mean + 1.96 * wr_se)
        edge_mean = wr_mean - float(price)
        edge_lo = ci_lo - float(price)
        return CalibrationResult(
            price=price,
            domain=d,
            win_rate_mean=wr_mean,
            win_rate_se=wr_se,
            win_rate_ci_lower_95=ci_lo,
            win_rate_ci_upper_95=ci_hi,
            edge_mean=edge_mean,
            edge_ci_lower_95=edge_lo,
        )

    def kelly_size_dollars(
        self,
        *,
        price: Decimal,
        bankroll_usd: Decimal,
        category: Optional[str] = None,
        domain: Optional[Domain] = None,
        kelly_fraction: float = 0.25,
    ) -> Decimal:
        """1/4-Kelly bet sized off the CI-lower edge.

        f* = edge_lo / (1 - price) for a binary contract paying $1.
        Returns 0 when CI-lower edge is non-positive — the strategy
        will not trade through a CI lower bound that crosses zero,
        per CLAUDE.md Section E."""
        if price <= Decimal("0") or price >= Decimal("1"):
            return Decimal("0")
        result = self.estimate(price=price, category=category, domain=domain)
        if result.edge_ci_lower_95 <= 0:
            return Decimal("0")
        f_star = result.edge_ci_lower_95 / (1.0 - float(price))
        f = max(0.0, min(1.0, f_star * kelly_fraction))
        return (bankroll_usd * Decimal(str(f))).quantize(Decimal("0.01"))


# Convenience module-level singleton — the runner can reuse one instance.
_default_calibrator: Optional[BayesianCalibrator] = None


def get_default_calibrator() -> BayesianCalibrator:
    global _default_calibrator
    if _default_calibrator is None:
        _default_calibrator = BayesianCalibrator()
    return _default_calibrator


# Audit-23.16: empirical-alpha recompute from settled fills.
def compute_empirical_alphas_from_fills(
    *,
    mode: Optional[str] = None,
    min_samples: int = EMPIRICAL_ALPHA_MIN_SAMPLES,
    max_shift: float = EMPIRICAL_ALPHA_MAX_SHIFT,
) -> dict[Domain, dict]:
    """Compute per-domain empirical α adjustments from this account's
    settled fills. Returns ``{domain: {alpha, n_obs, le_prior,
    used: bool}}`` — empty values for domains with fewer than
    `min_samples` settled fills.

    Method: for each settled fill, compute the realised y_cents
    (100 if our YES-equivalent side won, 0 otherwise) and the
    Bürgi-predicted y_cents at the fill price. Empirical α adjustment =
    mean(realised − predicted), in regression cents. This is the
    per-domain offset that, added to Le's α, would shift the mean
    prediction to match observed realisation.

    Bounded to ``[Le − max_shift, Le + max_shift]`` so a small sample
    can refine but not flip Le's prior sign. Below `min_samples` the
    domain is reported but `used=False` and Le's value is kept.

    Schema requirement: needs `closing_mid` populated on
    `market_resolutions` (audit-23.16 column add) for any future CLV-
    based extension. The basic alpha computation only needs
    `settlement_value_cents`, which is canonical from REST.
    """
    from src.core import db
    from collections import defaultdict

    # Audit-33 (2026-05-23): always exclude lip_mm fills. LIP MM is a
    # maker-volume strategy that closes round-trips at random outcomes
    # regardless of true_p — its settled fills contaminate the empirical
    # α per Le domain (memory `lip_mm_metric_is_not_clv`). Bounded
    # ±0.20 cap mitigates blow-up but the direction was still biased.
    where_parts = [
        "r.settlement_value_cents IS NOT NULL",
        "f.module_id != 'lip_mm'",
    ]
    params: list = []
    if mode:
        where_parts.append("f.mode = ?")
        params.append(mode)
    where_sql = " AND ".join(where_parts)

    sums: dict[Domain, list[float]] = defaultdict(list)  # domain -> [delta_cents]
    try:
        with db.cursor() as c:
            c.execute(
                f"""SELECT f.fill_price, f.qty, f.action, f.side,
                           r.settlement_value_cents,
                           f.market_ticker, f.event_ticker, f.raw_json
                      FROM fills f
                      JOIN market_resolutions r
                        ON r.market_ticker = f.market_ticker
                     WHERE {where_sql}
                     LIMIT 50000""",
                params,
            )
            rows = list(c.fetchall())
    except Exception:
        return {}
    # Need category to bucket into Le domains. Pull from a markets-side
    # cache via the event_ticker → category mapping kept on raw_json
    # if present. Fall back to "other" when unknown — those fills
    # accumulate in the catch-all bucket.
    # Simpler approach: fall back to "other" when category isn't
    # available on the row. The runner is the source of truth for
    # market.category; here we don't have a direct join, so we use a
    # ticker-prefix heuristic that's good enough for the major
    # Kalshi series (KXPRES/KXSEN/KXPOTUS → politics, etc.).
    def _domain_from_ticker(t: str) -> Domain:
        t = t or ""
        if any(p in t for p in ("PRES", "POTUS", "SEN", "TRUMP", "TRUEV",
                                "ELECT", "CONG", "SCOTUS")):
            return "politics"
        if any(p in t for p in ("NFL", "NBA", "NHL", "MLB", "ATP", "WTA",
                                "PGA", "ITF", "UFC", "DOTA", "LOL", "CSGO",
                                "EPL", "MLS", "SOCCER")):
            return "sports"
        if any(p in t for p in ("FED", "CPI", "GDP", "RATE", "INFL",
                                "JOBS", "WTI", "BRENT", "GAS")):
            return "macro"
        if any(p in t for p in ("BTC", "ETH", "BITCOIN", "CRYPTO")):
            return "crypto"
        if any(p in t for p in ("WEATHER", "TEMP", "HURRICANE", "RAIN",
                                "SNOW", "CLIMATE")):
            return "weather"
        if any(p in t for p in ("OSCAR", "ALBUM", "MUSIC", "CELEB",
                                "EMMY", "GRAMMY", "MOVIE", "TV")):
            return "entertainment"
        return "other"

    import math as _math
    cal = get_default_calibrator()
    for r in rows:
        try:
            fill_px = float(r["fill_price"])
            qty = int(r["qty"])
            action = r["action"]
            side = r["side"]
            payout = float(r["settlement_value_cents"]) / 100.0
            yes_eq_fill = fill_px if side == "yes" else (1.0 - fill_px)
            yes_eq_action = (
                action if side == "yes"
                else ("sell" if action == "buy" else "buy")
            )
            # Realised y_cents from our trade's perspective: 100 if the
            # outcome favored us, 0 otherwise.
            if yes_eq_action == "buy":
                realised_y = 100.0 * payout  # 100 if YES won, 0 if NO won
            else:
                realised_y = 100.0 * (1.0 - payout)
            # Predicted y_cents at the FILL PRICE per Bürgi posterior.
            # We use the YES-equivalent fill price so the math matches
            # the calibrator's input axis.
            P_c = yes_eq_fill * 100.0
            predicted_y = (
                cal.posterior.alpha_mean
                + (1.0 + cal.posterior.psi_mean) * P_c
            )
            delta = realised_y - predicted_y
            # Weight by qty so heavy fills count more.
            domain = _domain_from_ticker(r["market_ticker"])
            sums[domain].extend([delta] * qty)
        except (TypeError, ValueError):
            continue

    out: dict[Domain, dict] = {}
    for d in ("politics", "sports", "macro", "crypto",
              "weather", "entertainment", "other"):
        samples = sums.get(d, [])  # type: ignore[arg-type]
        n = len(samples)
        le_prior = LE_DOMAIN_ALPHA.get(d, 0.0)  # type: ignore[arg-type]
        if n < min_samples:
            out[d] = {  # type: ignore[index]
                "alpha": le_prior, "n_obs": n, "le_prior": le_prior,
                "used": False,
            }
            continue
        empirical_alpha = sum(samples) / n
        # Bound the shift from Le's prior.
        bounded = max(
            le_prior - max_shift,
            min(le_prior + max_shift, empirical_alpha),
        )
        out[d] = {  # type: ignore[index]
            "alpha": bounded, "n_obs": n, "le_prior": le_prior,
            "used": True, "raw": empirical_alpha,
        }
    return out


def apply_empirical_alphas(empirical: dict) -> None:
    """Override LE_DOMAIN_ALPHA in-place with any used empirical
    values from `compute_empirical_alphas_from_fills`. Idempotent —
    callers can re-run to refresh after new settlements land.
    """
    for d, info in empirical.items():
        if info.get("used"):
            LE_DOMAIN_ALPHA[d] = float(info["alpha"])  # type: ignore[index]


__all__ = [
    "Domain",
    "LE_DOMAIN_ALPHA",
    "CalibrationResult",
    "BayesianCalibrator",
    "get_default_calibrator",
    "compute_empirical_alphas_from_fills",
    "apply_empirical_alphas",
    "EMPIRICAL_ALPHA_MIN_SAMPLES",
]
