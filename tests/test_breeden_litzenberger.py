"""WS-C1 (P1) — validate the Breeden-Litzenberger digital estimator against the
analytic Black-Scholes terminal probability N(d2), where the true answer is known.
"""
import math

import pytest

from src.research.options_basis import breeden_litzenberger as bl


def _bs_chain(S, r, sigma, T, strikes):
    return [bl.bs_call(S, K, r, sigma, T) for K in strikes]


@pytest.mark.parametrize("L", [90.0, 100.0, 110.0, 120.0])
def test_bl_matches_black_scholes_digital(L):
    S, r, sigma, T = 100.0, 0.04, 0.20, 0.25
    strikes = [float(k) for k in range(60, 141, 2)]  # dense 2-wide chain
    calls = _bs_chain(S, r, sigma, T, strikes)

    est = bl.digital_prob_above(strikes, calls, L, r=r, T=T)
    truth = bl.bs_digital_prob_above(S, L, r, sigma, T)
    # central finite difference on a smooth BS curve: tight tolerance
    assert abs(est.prob_above - truth) < 0.01, (est.prob_above, truth)
    assert 0.0 <= est.prob_above <= 1.0


def test_monotone_decreasing_in_threshold():
    S, r, sigma, T = 100.0, 0.0, 0.25, 0.5
    strikes = [float(k) for k in range(50, 151, 5)]
    calls = _bs_chain(S, r, sigma, T, strikes)
    probs = [bl.digital_prob_above(strikes, calls, L, r=r, T=T).prob_above
             for L in range(70, 131, 10)]
    # P(S_T > L) must fall as L rises (a CDF complement)
    for a, b in zip(probs, probs[1:]):
        assert a >= b - 1e-9


def test_edge_thresholds_use_one_sided_difference():
    S, r, sigma, T = 100.0, 0.0, 0.2, 0.25
    strikes = [float(k) for k in range(80, 121, 5)]
    calls = _bs_chain(S, r, sigma, T, strikes)
    lo = bl.digital_prob_above(strikes, calls, 80.0, r=r, T=T)
    hi = bl.digital_prob_above(strikes, calls, 120.0, r=r, T=T)
    assert lo.method in ("forward", "central")
    assert hi.method in ("backward", "central")
    assert lo.prob_above > hi.prob_above  # deep ITM digital > deep OTM


def test_requires_aligned_inputs():
    with pytest.raises(ValueError):
        bl.digital_prob_above([100.0], [1.0], 100.0)
    with pytest.raises(ValueError):
        bl.digital_prob_above([100.0, 105.0], [1.0], 100.0)


def test_discount_factor_applied():
    # With r>0, prob = -e^{rT} dC/dK should exceed the undiscounted slope magnitude.
    S, r, sigma, T = 100.0, 0.10, 0.2, 1.0
    strikes = [float(k) for k in range(80, 121, 2)]
    calls = _bs_chain(S, r, sigma, T, strikes)
    est = bl.digital_prob_above(strikes, calls, 100.0, r=r, T=T)
    assert est.prob_above == pytest.approx(-math.exp(r * T) * est.dC_dK, rel=1e-9)
    truth = bl.bs_digital_prob_above(S, 100.0, r, sigma, T)
    assert abs(est.prob_above - truth) < 0.02
