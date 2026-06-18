"""WS-C2 (P1) — basis_monitor pure-compute checks: no false divergence when the
Kalshi ladder equals the options distribution; real gap when it's shifted."""
from datetime import datetime, timedelta, timezone

from src.research.options_basis import basis_monitor as bm
from src.research.options_basis.breeden_litzenberger import bs_digital_prob_above


def _ladder_from_bs(spot, iv, T_years, strikes, close_dt):
    """Build a synthetic Kalshi ladder whose yes-mids == the BS digital (1c spread)."""
    rows = []
    for K in strikes:
        p = bs_digital_prob_above(spot, K, 0.043, iv, T_years)
        bid = max(0.0, round(p - 0.005, 2))
        ask = min(1.0, round(p + 0.005, 2))
        rows.append((float(K), bid, ask, 100))
    return {"event_ticker": "KXINXU-TEST", "close_time": close_dt.isoformat(),
            "strikes": rows}


def test_no_false_divergence_when_kalshi_equals_options():
    now = datetime(2026, 6, 18, 14, 0, tzinfo=timezone.utc)
    close = now + timedelta(hours=6)
    spot, iv = 7500.0, 0.14
    T = (close - now).total_seconds() / (365.25 * 86400.0)
    strikes = list(range(7300, 7701, 25))
    ladder = _ladder_from_bs(spot, iv, T, strikes, close)

    snap = bm.build_snapshot(ladder, now=now, spot=spot, iv_annual=iv)
    # gaps should all be within the 1c rounding noise -> no edge beyond fees
    assert snap.anchor == "single_vol_bs"
    assert snap.max_edge_after_fee <= 0.01, snap.max_edge_after_fee
    # ATM sanity: spot ~ the Kalshi 50/50 strike
    assert abs(snap.spot_atm_divergence) <= 25


def test_shifted_ladder_shows_gap():
    now = datetime(2026, 6, 18, 14, 0, tzinfo=timezone.utc)
    close = now + timedelta(hours=6)
    spot, iv = 7500.0, 0.14
    T = (close - now).total_seconds() / (365.25 * 86400.0)
    strikes = list(range(7300, 7701, 25))
    # Kalshi ladder priced as if spot were 7560 (60pt richer) -> real divergence
    ladder = _ladder_from_bs(7560.0, iv, T, strikes, close)

    snap = bm.build_snapshot(ladder, now=now, spot=spot, iv_annual=iv)
    assert snap.max_edge_after_fee > 0.05  # a tradeable-looking gap appears
    # ATM strike should sit ~60pt above spot
    assert snap.spot_atm_divergence <= -40


def test_bl_anchor_path_runs():
    # full call-curve anchor branch (Breeden-Litzenberger)
    from src.research.options_basis.breeden_litzenberger import bs_call
    now = datetime(2026, 6, 18, 14, 0, tzinfo=timezone.utc)
    close = now + timedelta(days=2)
    spot, iv = 7500.0, 0.15
    T = (close - now).total_seconds() / (365.25 * 86400.0)
    strikes = list(range(7300, 7701, 25))
    ladder = _ladder_from_bs(spot, iv, T, strikes, close)
    calls = [bs_call(spot, K, 0.043, iv, T) for K in strikes]
    snap = bm.build_snapshot(ladder, now=now, calls=calls)
    assert snap.anchor == "breeden_litzenberger"
    assert snap.max_edge_after_fee <= 0.02  # B-L of the same vol ~ matches
