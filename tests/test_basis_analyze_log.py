"""WS-C2 — analyze_log GO/NO-GO logic on synthetic divergence snapshots."""
from src.research.options_basis import analyze_log as al


def _snap(ts, event, rows, spot_atm_div=0.0):
    return {"ts": ts, "event_ticker": event, "spot_atm_divergence": spot_atm_div,
            "rows": [{"strike": k, "kalshi_mid": km, "options_prob": op,
                      "gap": round(km - op, 4)} for (k, km, op) in rows]}


def test_magnitude_detects_near_atm_gaps():
    # one snapshot, ATM strike has a 0.05 gap (> cost 0.02)
    snaps = [_snap("2026-06-18T14:00:00+00:00", "E1",
                   [(7500, 0.55, 0.50), (7400, 0.92, 0.92)])]
    res = al.analyze(snaps, near=0.15, cost=0.02)
    assert res["magnitude"]["n_near_atm_obs"] == 1  # only 7500 is near-ATM
    assert res["magnitude"]["median_abs_gap"] == 0.05
    assert res["magnitude"]["frac_above_cost"] == 1.0


def test_direction_toward_options_is_mean_reversion():
    # t0: kalshi rich (gap +0.05). t1: kalshi fell toward options => toward
    snaps = [
        _snap("2026-06-18T14:00:00+00:00", "E1", [(7500, 0.55, 0.50)]),
        _snap("2026-06-18T14:05:00+00:00", "E1", [(7500, 0.52, 0.50)]),
    ]
    res = al.analyze(snaps)
    d = res["direction"]
    assert d["n_transitions"] == 1
    assert d["kalshi_moved_toward_options"] == 1
    assert d["toward_frac"] == 1.0


def test_direction_away_is_binary_leading():
    # kalshi rich then gets richer => moved away (binary leading / toxic)
    snaps = [
        _snap("2026-06-18T14:00:00+00:00", "E1", [(7500, 0.55, 0.50)]),
        _snap("2026-06-18T14:05:00+00:00", "E1", [(7500, 0.60, 0.50)]),
    ]
    res = al.analyze(snaps)
    assert res["direction"]["kalshi_moved_away"] == 1
    assert res["direction"]["toward_frac"] == 0.0


def test_stale_spot_snapshots_skipped():
    snaps = [_snap("2026-06-18T14:00:00+00:00", "E1", [(7500, 0.55, 0.01)],
                   spot_atm_div=-80.0)]
    res = al.analyze(snaps)
    assert res["stale_skipped"] == 1
    assert res["usable"] == 0
