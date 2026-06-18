"""Breeden-Litzenberger digital probabilities (WS-C1 / PLAN_2026-06-17 P1).

The risk-neutral terminal CDF is recoverable from a vanilla call-price curve
(Breeden & Litzenberger 1978):

    F(K) = P(S_T <= K) = 1 + e^{rT} * dC/dK
    => P(S_T  > K)      =   - e^{rT} * dC/dK        (dC/dK < 0)

i.e. a cash-or-nothing digital paying $1 if S_T > K is worth exactly -dC/dK
today, and the risk-neutral probability is that discounted up by e^{rT}.

This is the OPTIONS-IMPLIED probability we compare against a Kalshi index/econ
binary's YES mid (P1). It is purely the EXECUTION/better-PRIOR edge (P1/P3) —
options price a continuously-updated risk-neutral distribution; the binary
reprices slower with retail noise. We do NOT out-forecast the options market;
we use it as a maker anchor.

SETTLEMENT-MATCHING (critical, learned in audit-86): vanilla options price the
TERMINAL level S_T at expiry T. Only compare against Kalshi binaries whose
settlement is the TERMINAL close at a matching date (e.g. "S&P closes >= L on
D"). A period-MAX/MIN market (KXINXMAXMM) is a barrier/lookback payoff and is
NOT comparable to a vanilla digital — do not feed those here.

Pure-Python (stdlib ``math`` only) so it runs anywhere the bot does, no
scipy/numpy. READ-ONLY research; emits no orders.
"""
from __future__ import annotations

import math
from bisect import bisect_left
from dataclasses import dataclass


@dataclass(frozen=True)
class DigitalEstimate:
    threshold: float
    prob_above: float          # risk-neutral P(S_T > threshold), clamped [0,1]
    dC_dK: float               # finite-difference slope used
    method: str                # 'central' | 'forward' | 'backward'


def _interp_call(strikes: list[float], calls: list[float], k: float) -> float:
    """Linear-interpolate the call price at strike k from a sorted curve."""
    if k <= strikes[0]:
        return calls[0]
    if k >= strikes[-1]:
        return calls[-1]
    i = bisect_left(strikes, k)
    if strikes[i] == k:
        return calls[i]
    k0, k1 = strikes[i - 1], strikes[i]
    c0, c1 = calls[i - 1], calls[i]
    w = (k - k0) / (k1 - k0)
    return c0 + w * (c1 - c0)


def digital_prob_above(
    strikes: list[float],
    calls: list[float],
    threshold: float,
    *,
    r: float = 0.0,
    T: float = 0.0,
    h: float | None = None,
) -> DigitalEstimate:
    """Risk-neutral P(S_T > threshold) via Breeden-Litzenberger.

    strikes/calls: a strike-sorted vanilla CALL price curve on the SAME expiry.
    r: risk-free rate (annual, cont. comp). T: time to expiry in YEARS.
    h: finite-difference step in strike space; defaults to the median strike gap.

    Estimates dC/dK by central difference around ``threshold`` (forward/backward
    at the curve edges), then P = -e^{rT} dC/dK, clamped to [0,1].
    """
    if len(strikes) < 2 or len(strikes) != len(calls):
        raise ValueError("need >=2 aligned strikes/calls")
    pairs = sorted(zip(strikes, calls))
    ks = [p[0] for p in pairs]
    cs = [p[1] for p in pairs]
    if h is None:
        gaps = [ks[i + 1] - ks[i] for i in range(len(ks) - 1)]
        gaps = [g for g in gaps if g > 0]
        h = (sorted(gaps)[len(gaps) // 2]) if gaps else 1.0

    lo, hi = ks[0], ks[-1]
    if threshold - h >= lo and threshold + h <= hi:
        method = "central"
        dC = (_interp_call(ks, cs, threshold + h)
              - _interp_call(ks, cs, threshold - h)) / (2 * h)
    elif threshold + h <= hi:
        method = "forward"
        dC = (_interp_call(ks, cs, threshold + h)
              - _interp_call(ks, cs, threshold)) / h
    else:
        method = "backward"
        dC = (_interp_call(ks, cs, threshold)
              - _interp_call(ks, cs, threshold - h)) / h

    prob = -math.exp(r * T) * dC
    prob = min(1.0, max(0.0, prob))
    return DigitalEstimate(threshold=threshold, prob_above=prob, dC_dK=dC, method=method)


def digital_curve(
    strikes: list[float],
    calls: list[float],
    thresholds: list[float],
    *,
    r: float = 0.0,
    T: float = 0.0,
) -> list[DigitalEstimate]:
    """Convenience: digital P(S_T > L) for each L in thresholds."""
    return [digital_prob_above(strikes, calls, L, r=r, T=T) for L in thresholds]


# --- analytic Black-Scholes (for the unit test / sanity checks only) ----------

def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_call(S: float, K: float, r: float, sigma: float, T: float) -> float:
    """European call price (no dividend). T>0, sigma>0."""
    if T <= 0 or sigma <= 0:
        return max(0.0, S - K * math.exp(-r * T))
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return S * norm_cdf(d1) - K * math.exp(-r * T) * norm_cdf(d2)


def bs_digital_prob_above(S: float, K: float, r: float, sigma: float, T: float) -> float:
    """Analytic risk-neutral P(S_T > K) = N(d2). The B-L estimate should match."""
    if T <= 0 or sigma <= 0:
        return 1.0 if S > K else 0.0
    d1 = (math.log(S / K) + (r + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    d2 = d1 - sigma * math.sqrt(T)
    return norm_cdf(d2)
