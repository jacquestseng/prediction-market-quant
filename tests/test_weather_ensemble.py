"""Tests for Module 12 (weather_ensemble). Audit-50.

Covers:
  - Ticker parser (KXHIGH / KXLOW / KXRAIN, single-strike + band).
  - Ensemble math (P_>, P_<, P_between, bias correction, freshness).
  - Bias loader (file present / absent / corrupt).
  - Strategy filter chain (domain, TTR, parse failure, stale fc).
  - Signal emission (BUY YES on +edge, BUY NO on -edge, both directions).
  - Le-slope correction shrinks edge correctly.
  - Direction-conflict guard mirrors FLB.
  - Refresh dedup + per-ticker rate limit.
  - Registry contains the manifest; kill_criteria has the check.
  - Paper-mode override pre-installed.
"""
from __future__ import annotations

import asyncio
import json
from datetime import date as date_cls, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from src.core.domain import Market, OrderBookSnapshot, Signal
from src.data.ensemble_forecast import (
    EnsembleForecast,
    MockEnsembleProvider,
)
from src.strategies import weather_ensemble as we_mod
from src.strategies.weather_ensemble import (
    MANIFEST,
    WeatherEnsembleStrategy,
    WeatherTicker,
    parse_weather_ticker,
)


# ---- helpers --------------------------------------------------------------

UTC = timezone.utc
NOW = datetime(2026, 5, 28, 16, 0, tzinfo=UTC)
TOMORROW = date_cls(2026, 5, 29)


def _make_market(
    ticker: str = "KXHIGHNY-26MAY29-T75",
    *,
    yes_bid: str = "0.50",
    no_bid: str = "0.45",
    close_in_hours: float = 24.0,
    status: str = "active",
    strike_type: str = "greater",
    floor_strike: float = 75.0,
    cap_strike: float | None = None,
) -> Market:
    # Audit-50.2: include Market.raw fields (strike_type / floor_strike /
    # cap_strike) so the parser can use the authoritative path. Mirrors
    # the real Kalshi /v2/markets response shape.
    raw = {
        "strike_type": strike_type,
        "floor_strike": floor_strike,
    }
    if cap_strike is not None:
        raw["cap_strike"] = cap_strike
    return Market(
        ticker=ticker,
        event_ticker="-".join(ticker.split("-")[:2]),
        series_ticker=ticker.split("-")[0],
        status=status,
        yes_bid=Decimal(yes_bid),
        yes_ask=Decimal("1") - Decimal(no_bid),
        no_bid=Decimal(no_bid),
        no_ask=Decimal("1") - Decimal(yes_bid),
        last_price=Decimal("0.50"),
        volume=500,
        open_interest=200,
        fee_type="quadratic",
        category="climate",
        close_time=NOW + timedelta(hours=close_in_hours),
        expiration_time=NOW + timedelta(hours=close_in_hours + 6),
        raw=raw,
    )


def _make_snap(
    ticker: str = "KXHIGHNY-26MAY29-T75",
    yes_bid: str = "0.50",
    no_bid: str = "0.45",
) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        ticker=ticker,
        ts=NOW,
        yes_dollars=((Decimal("0.49"), Decimal("10")),
                     (Decimal(yes_bid), Decimal("20"))),
        no_dollars=((Decimal("0.44"), Decimal("10")),
                    (Decimal(no_bid), Decimal("20"))),
    )


def _now_fn():
    return NOW


# ---- Ticker parser --------------------------------------------------------


def test_parse_high_single_strike():
    # Real Kalshi format verified live audit-50.2: city is in series.
    wt = parse_weather_ticker("KXHIGHNY-26MAY29-T75")
    assert wt is not None
    assert wt.series_prefix == "KXHIGH"
    assert wt.series_ticker == "KXHIGHNY"
    assert wt.station == "KNYC"
    assert wt.valid_date == date_cls(2026, 5, 29)
    assert wt.strike_kind == "gt"
    assert wt.strike_low == 75.0
    assert wt.strike_high is None
    assert wt.variable == "high_f"


def test_parse_real_kalshi_kxhight_series():
    """Audit-54: the LIVE Kalshi convention is KXHIGHT<CITY> / KXLOWT<CITY>
    (extra T), with KXHIGHLAX as a legacy no-T form. The pre-fix parser
    split KXHIGHTATL -> city 'TATL' -> no station -> SKIP, starving the
    strategy to ~0 emissions. Verify all live forms parse."""
    wt = parse_weather_ticker("KXHIGHTATL-26MAY25-T78")
    assert wt is not None and wt.station == "KATL" and wt.variable == "high_f"
    assert wt.strike_kind == "gt" and wt.strike_low == 78.0
    wt = parse_weather_ticker("KXHIGHTSEA-26MAY25-B65.5")
    assert wt is not None and wt.station == "KSEA" and wt.strike_kind == "between"
    wt = parse_weather_ticker("KXLOWTMIA-26MAY25-T72")
    assert wt is not None and wt.station == "KMIA" and wt.variable == "low_f"
    wt = parse_weather_ticker("KXHIGHLAX-26MAY25-T70")  # legacy no-T
    assert wt is not None and wt.station == "KLAX" and wt.variable == "high_f"
    # The probe-series + station helpers expose the live set.
    from src.strategies.weather_config import (
        weather_probe_series_tickers, stations_for_live_series,
    )
    probe = weather_probe_series_tickers()
    assert "KXHIGHTATL" in probe and "KXHIGHLAX" in probe and "KXLOWTMIA" in probe
    assert "KATL" in stations_for_live_series()


def test_parse_low_lax():
    wt = parse_weather_ticker("KXLOWLAX-26JUN05-T50")
    assert wt is not None
    assert wt.station == "KLAX"
    assert wt.valid_date == date_cls(2026, 6, 5)
    assert wt.strike_kind == "gt"


def test_parse_rain_inches():
    wt = parse_weather_ticker("KXRAINMIA-26MAY30-T0.5")
    assert wt is not None
    assert wt.station == "KMIA"
    assert wt.strike_low == 0.5
    assert wt.variable == "rain_in"


def test_parse_band_midpoint_format():
    # Kalshi uses midpoint format: B72.5 → floor 72, cap 73.
    wt = parse_weather_ticker("KXHIGHLAX-26MAY29-B72.5")
    assert wt is not None
    assert wt.strike_kind == "between"
    assert wt.strike_low == 72.0
    assert wt.strike_high == 73.0


def test_parse_band_explicit_range_format():
    # Legacy / future format support: B<lo>-<hi>.
    wt = parse_weather_ticker("KXHIGHCHI-26MAY29-B70-75")
    assert wt is not None
    assert wt.strike_kind == "between"
    assert wt.strike_low == 70.0
    assert wt.strike_high == 75.0


def test_parse_market_aware_uses_raw_strike_fields():
    """Audit-50.2: when Market.raw has strike_type / floor_strike /
    cap_strike, those override any ticker-suffix parse."""
    m = _make_market(
        ticker="KXHIGHNY-26MAY29-T80",  # suffix says T80
        strike_type="less", floor_strike=0, cap_strike=78,  # raw says <78
    )
    wt = parse_weather_ticker(m.ticker, market=m)
    assert wt is not None
    assert wt.strike_kind == "lt"
    assert wt.strike_low == 78.0


def test_parse_rejects_unknown_city():
    assert parse_weather_ticker("KXHIGHZZZ-26MAY29-T75") is None


def test_parse_rejects_tropical():
    # KXTROPICAL is categorical — not yet supported.
    assert parse_weather_ticker("KXTROPICALATL-26JUN15-T1") is None


def test_parse_rejects_non_weather():
    assert parse_weather_ticker("KXNHL-FOO") is None
    assert parse_weather_ticker("") is None
    assert parse_weather_ticker("KXHIGH") is None


def test_parse_rejects_bad_strike():
    assert parse_weather_ticker("KXHIGH-26MAY29NY-X75") is None


# ---- Ensemble math --------------------------------------------------------


def test_ensemble_prob_greater():
    members = tuple(float(x) for x in range(60, 80))  # 60..79
    fc = EnsembleForecast(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
        members=members, issued_at=NOW,
    )
    # 75 in 60..79: members > 75 are 76,77,78,79 = 4/20 = 0.20
    assert abs(fc.prob_greater_than(75) - 0.20) < 1e-9
    assert abs(fc.prob_less_than(65) - 0.25) < 1e-9   # 60,61,62,63,64
    assert abs(fc.prob_between(70, 75) - 0.30) < 1e-9   # 70..75 = 6/20


def test_ensemble_bias_correction_shifts_quantiles():
    members = tuple(float(x) for x in range(60, 80))
    fc = EnsembleForecast(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
        members=members, issued_at=NOW, bias_correction=5.0,
    )
    # Corrected members are 65..84; P(>75) = members above 75 = 76..84 = 9/20
    assert abs(fc.prob_greater_than(75) - 0.45) < 1e-9


def test_posterior_integer_settlement_discretization():
    """Audit-51: temperature posteriors discretize to the integer NWS
    settlement value (±0.5°F strike shift), and the boundary semantics
    match the verified Kalshi conventions."""
    from src.strategies.weather_ensemble import _posterior

    # Member grid straddling the strike, deliberately OFF the ½° tie
    # boundary (real continuous forecasts never sit exactly on it):
    # 73.2, 73.7, 74.2, 74.7, 75.2, 75.7, 76.2, 76.7 (8 members).
    members = (73.2, 73.7, 74.2, 74.7, 75.2, 75.7, 76.2, 76.7)
    fc = EnsembleForecast(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
        members=members, issued_at=NOW,
    )

    # "≥75" (greater, floor 75): round(high) ≥ 75 ⟺ member > 74.5.
    # Members > 74.5: 74.7,75.2,75.7,76.2,76.7 = 5/8. (Raw P(member>75)
    # was only 3/8 = 0.375 — discretization recovers the 74.5-75 mass.)
    wt_gt = WeatherTicker(
        series_prefix="KXHIGH", series_ticker="KXHIGHNY", station="KNYC",
        valid_date=TOMORROW, strike_kind="gt", strike_low=75.0,
    )
    assert abs(_posterior(fc, wt_gt) - 5 / 8) < 1e-9

    # "<75" (less, cap 75): round(high) < 75 ⟺ member < 74.5.
    # Members < 74.5: 73.2,73.7,74.2 = 3/8.
    wt_lt = WeatherTicker(
        series_prefix="KXHIGH", series_ticker="KXHIGHNY", station="KNYC",
        valid_date=TOMORROW, strike_kind="lt", strike_low=75.0,
    )
    assert abs(_posterior(fc, wt_lt) - 3 / 8) < 1e-9

    # "74-75" band: 74 ≤ round(high) ≤ 75 ⟺ 73.5 ≤ member ≤ 75.5.
    # Members in [73.5, 75.5]: 73.7,74.2,74.7,75.2 = 4/8.
    wt_bt = WeatherTicker(
        series_prefix="KXHIGH", series_ticker="KXHIGHNY", station="KNYC",
        valid_date=TOMORROW, strike_kind="between", strike_low=74.0,
        strike_high=75.0,
    )
    assert abs(_posterior(fc, wt_bt) - 4 / 8) < 1e-9

    # Non-temperature (rain) does NOT discretize — continuous threshold.
    rain = EnsembleForecast(
        station="KNYC", valid_date=TOMORROW, variable="rain_in",
        members=(0.0, 0.2, 0.4, 0.6), issued_at=NOW,
    )
    wt_rain = WeatherTicker(
        series_prefix="KXRAIN", series_ticker="KXRAINNY", station="KNYC",
        valid_date=TOMORROW, strike_kind="gt", strike_low=0.1,
    )
    # No ½ shift: members > 0.1 = 0.2,0.4,0.6 = 3/4.
    assert abs(_posterior(rain, wt_rain) - 3 / 4) < 1e-9


def test_posterior_humility_clamp():
    """Audit-51: a finite ensemble with ALL members on one side of the
    strike returns the clamped tail floor, never 0.0 / 1.0."""
    from src.strategies.weather_ensemble import _posterior
    from src.strategies.weather_config import POSTERIOR_TAIL_FLOOR
    # Mean 90, strike 75 → every member above → raw P(≥75)=1.0.
    hot = EnsembleForecast(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
        members=tuple(float(x) for x in range(85, 95)), issued_at=NOW,
    )
    wt = WeatherTicker(
        series_prefix="KXHIGH", series_ticker="KXHIGHNY", station="KNYC",
        valid_date=TOMORROW, strike_kind="gt", strike_low=75.0,
    )
    assert _posterior(hot, wt) == 1.0 - POSTERIOR_TAIL_FLOOR
    # Mean 50, strike 75 → none above → raw 0.0 → clamps UP to floor.
    cold = EnsembleForecast(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
        members=tuple(float(x) for x in range(45, 55)), issued_at=NOW,
    )
    assert _posterior(cold, wt) == POSTERIOR_TAIL_FLOOR


def test_strategy_skips_pathological_wide_spread(monkeypatch):
    """Audit-51: a book wider than MAX_BOOK_SPREAD has no meaningful mid;
    skip rather than measure edge against a phantom."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    prov = MockEnsembleProvider(
        mean=85.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    # yes_bid 0.30, no_bid 0.45 → yes_ask 0.55 → spread 0.25 > 0.20.
    m = _make_market(yes_bid="0.30", no_bid="0.45")
    snap = _make_snap(yes_bid="0.30", no_bid="0.45")
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_paper_overridden_module_fill_mode_is_paper_under_live():
    """Audit-55 regression: a paper-OVERRIDDEN module's simulated fill
    MUST be stamped with the effective (paper) mode, not the global live
    mode. The runner's on_public_trade paper-fill path used
    self.settings.mode (global 'live'), so weather paper fills were
    recorded mode='live' → reconcile saw phantom live positions (K=0
    bot=-N) → startup_repair refused to start (rc=86) AND the forward-test
    gate (counts mode='paper' fills) couldn't see them. The fix resolves
    the per-module effective mode; this pins the invariant it relies on."""
    import json as _json
    from src.core import module_modes as mm
    import pytest as _pytest
    # Inject an override file so the test is independent of the live
    # logs/module_modes.json.
    with _pytest.MonkeyPatch.context() as mp:
        import tempfile, pathlib
        d = pathlib.Path(tempfile.mkdtemp())
        f = d / "module_modes.json"
        f.write_text(_json.dumps({"weather_ensemble": "paper"}), encoding="utf-8")
        mp.setattr(mm, "MODULE_MODES_PATH", f)
        # Paper-overridden module → paper even when the venue is live.
        assert mm.effective_mode_for_module(
            module_id="weather_ensemble", venue_default_mode="live",
        ) == "paper"
        # A non-overridden module stays at the venue default (live).
        assert mm.effective_mode_for_module(
            module_id="flb_residual", venue_default_mode="live",
        ) == "live"


def test_obs_cache_write_read_roundtrip(monkeypatch, tmp_path):
    """Audit-52: ObservedExtreme write→read roundtrip; stale/old-date
    obs return None."""
    import src.data.nws_observations as no
    from datetime import datetime as _dt, date as _d
    monkeypatch.setattr(no, "DEFAULT_CACHE_ROOT", tmp_path)
    now = _dt(2026, 5, 29, 20, 0, tzinfo=UTC)
    obs = no.ObservedExtreme(
        station="KNYC", local_date=_d(2026, 5, 29), variable="high_f",
        value_f=78.5, n_obs=12, as_of=now,
    )
    no.write_observed_extreme(obs)
    got = no.read_cached_observed(
        station="KNYC", variable="high_f", local_date=_d(2026, 5, 29),
        now=now,
    )
    assert got is not None and got.value_f == 78.5 and got.n_obs == 12
    # Wrong date → miss.
    assert no.read_cached_observed(
        station="KNYC", variable="high_f", local_date=_d(2026, 5, 30),
        now=now,
    ) is None
    # Stale (as_of 12h old, max_age 6h) → None.
    assert no.read_cached_observed(
        station="KNYC", variable="high_f", local_date=_d(2026, 5, 29),
        now=now + timedelta(hours=12), max_age_hours=6.0,
    ) is None


def test_nowcast_fold_off_by_default_on_by_flag(monkeypatch):
    """Audit-65a: the T+0 nowcast FOLD is DISABLED by default — the obs source
    (momentary hourly METAR max) is misaligned with the 2-min-averaged NWS daily
    max that settles, and is noisy both ways vs it (see weather_config). Pins:
    (a) default OFF → the cool ensemble alone → BUY NO (obs ignored); (b)
    explicitly enabled → the observed high (80°F) folds in → posterior clamps
    certain → BUY YES (patient maker; the nowcast TAKER stays off)."""
    import src.strategies.weather_ensemble as we
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    import src.data.nws_observations as no
    now = datetime(2026, 5, 29, 20, 0, tzinfo=UTC)  # 16:00 EDT, local 5/29

    def fake_read(*, station, variable, local_date, now=None, max_age_hours=6.0):
        return no.ObservedExtreme(
            station=station, local_date=local_date, variable=variable,
            value_f=80.0, n_obs=10, as_of=now or datetime.now(UTC),
        )
    monkeypatch.setattr(no, "read_cached_observed", fake_read)
    prov = MockEnsembleProvider(mean=60.0, stdev=3.0, n_members=82, issued_at=now)
    m = _make_market(yes_bid="0.40", no_bid="0.52", close_in_hours=31)
    snap = _make_snap(yes_bid="0.40", no_bid="0.52")

    # (a) default OFF → cool ensemble (mean 60, P(>=75)~0) → BUY NO, obs ignored.
    off = list(asyncio.run(
        we.WeatherEnsembleStrategy(provider=prov, now_fn=lambda: now)
        .on_orderbook(snap, m)))
    assert len(off) == 1 and off[0].side == "no"
    assert "nowcast_obs" not in off[0].rationale

    # (b) enabled → fold applies → BUY YES (patient maker; taker still off).
    monkeypatch.setattr(we, "ENABLE_T0_NOWCAST", True)
    on = list(asyncio.run(
        we.WeatherEnsembleStrategy(provider=prov, now_fn=lambda: now)
        .on_orderbook(snap, m)))
    assert len(on) == 1 and on[0].side == "yes"
    assert on[0].fair_value == Decimal("0.41") and on[0].urgency == "maker_only"
    assert "TAKER" not in on[0].rationale
    assert "post=0.9800" in on[0].rationale
    assert "nowcast_obs=80.0" in on[0].rationale


def test_nowcast_taker_off_by_default_fires_only_when_enabled(monkeypatch):
    """Audit-65a: with the fold ENABLED, the nowcast-certain TAKER is still OFF
    by default (obs/settlement basis risk: 0/178 determined cases settled the
    determined way). Pins (a) taker off → patient maker, (b) taker on → crosses
    to the ask with urgency 'high' (taker IOC) — the mechanism is preserved and
    correct for if a future operator does the basis-risk work and re-enables."""
    import src.strategies.weather_ensemble as we
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    import src.data.nws_observations as no
    now = datetime(2026, 5, 29, 20, 0, tzinfo=UTC)

    def fake_read(*, station, variable, local_date, now=None, max_age_hours=6.0):
        return no.ObservedExtreme(
            station=station, local_date=local_date, variable=variable,
            value_f=80.0, n_obs=10, as_of=now or datetime.now(UTC),
        )
    monkeypatch.setattr(no, "read_cached_observed", fake_read)
    # Fold ON (so nowcast_certain can arise); taker independently gated below.
    monkeypatch.setattr(we, "ENABLE_T0_NOWCAST", True)
    prov = MockEnsembleProvider(mean=60.0, stdev=3.0, n_members=82, issued_at=now)
    m = _make_market(yes_bid="0.40", no_bid="0.52", close_in_hours=31)
    snap = _make_snap(yes_bid="0.40", no_bid="0.52")

    # (a) taker OFF by default → patient maker.
    off = list(asyncio.run(
        we.WeatherEnsembleStrategy(provider=prov, now_fn=lambda: now)
        .on_orderbook(snap, m)))
    assert off[0].urgency == "maker_only" and off[0].fair_value == Decimal("0.41")

    # (b) taker explicitly enabled → mechanism crosses to the ask as a taker IOC.
    monkeypatch.setattr(we, "ENABLE_NOWCAST_TAKER", True)
    on = list(asyncio.run(
        we.WeatherEnsembleStrategy(provider=prov, now_fn=lambda: now)
        .on_orderbook(snap, m)))
    assert on[0].urgency == "high"                 # taker IOC
    assert on[0].fair_value == Decimal("0.48")     # cross to yes_ask
    assert "TAKER" in on[0].rationale


def test_nowcast_ignored_for_future_day_market(monkeypatch):
    """Audit-52: nowcast applies ONLY to the current station-local day.
    A future-day market ignores observations (mean-60 ensemble → BUY NO).
    Audit-65a: fold ENABLED here so this exercises the future-day GUARD, not
    the (now-default-off) ENABLE_T0_NOWCAST flag."""
    import src.strategies.weather_ensemble as we
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    monkeypatch.setattr(we, "ENABLE_T0_NOWCAST", True)
    import src.data.nws_observations as no

    def fake_read(*, station, variable, local_date, now=None,
                  max_age_hours=6.0):  # pragma: no cover - must NOT be hit
        return no.ObservedExtreme(
            station=station, local_date=local_date, variable=variable,
            value_f=99.0, n_obs=10, as_of=now or datetime.now(UTC),
        )
    monkeypatch.setattr(no, "read_cached_observed", fake_read)
    prov = MockEnsembleProvider(mean=60.0, stdev=3.0, n_members=82,
                                issued_at=NOW)
    strat = we.WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    # now=5/28 16:00 (NOW), market valid 5/29 → future day → no nowcast.
    m = _make_market()  # KXHIGHNY-26MAY29-T75, valid 2026-05-29
    snap = _make_snap()
    sigs = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert len(sigs) == 1 and sigs[0].side == "no"  # ensemble, not obs


def test_dispersion_calibration_deflates_overconfident_band_posterior():
    """Audit-60: EMOS variance-inflation deflates a too-tight ensemble's
    over-confident narrow-band posterior; preserves the mean; only widens
    spread; leaves non-temperature variables untouched."""
    from datetime import date
    from src.data.ensemble_forecast import EnsembleForecast
    from src.strategies.weather_ensemble import _calibrated_forecast
    # Under-dispersed ensemble: 40 members tightly around 89.93 (σ ≈ 0.12).
    members = tuple(89.93 + 0.4 * (i / 40 - 0.5) for i in range(40))
    fc = EnsembleForecast(station="KMSY", valid_date=date(2026, 6, 3),
                          variable="high_f", members=members,
                          issued_at=NOW, providers=("test",))
    raw_band = fc.prob_between(90 - 0.5, 91 + 0.5)
    assert raw_band > 0.95, f"raw tight ensemble should be over-confident: {raw_band}"
    cal = _calibrated_forecast(fc, "high_f", lead_days=1.0)
    cal_band = cal.prob_between(90 - 0.5, 91 + 0.5)
    assert cal_band < 0.5, f"calibration must deflate the band posterior: {cal_band}"
    assert abs(cal.mean - fc.mean) < 0.05, "mean must be preserved"
    assert cal.stdev > fc.stdev, "calibration must only WIDEN spread"
    # Non-temperature variable: untouched (returned unchanged).
    assert _calibrated_forecast(fc, "rain_in", 1.0) is fc


def test_dispersion_sigma_floor_monotonic_bounded():
    """Audit-60: the lead-time sigma floor is non-decreasing and bounded
    to the literature-grounded [2.0, 4.5]°F daily-Tmax forecast-error range."""
    from src.strategies.weather_config import dispersion_sigma_floor_f as floor
    vals = [floor(d) for d in (0, 1, 2, 3, 4, 5, 10)]
    assert vals == sorted(vals), "floor must be non-decreasing in lead time"
    assert min(vals) >= 2.0 and max(vals) <= 4.5


def test_preferred_markets_uses_raw_strike(monkeypatch):
    """Audit-51: a market whose strike lives ONLY in Market.raw (ticker
    suffix unparseable) must still be admitted to the universe — it was
    silently dropped pre-fix (lost volume)."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    prov = MockEnsembleProvider(
        mean=85.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    # Ticker suffix is non-standard ("X75") so suffix parse fails, but
    # raw carries strike_type/floor_strike → the market-aware path parses.
    m = _make_market(ticker="KXHIGHNY-26MAY29-X75")
    out = strat.preferred_markets_kalshi(all_markets=[m], lip_tickers=set())
    assert out is not None and m in out
    fc = EnsembleForecast(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
        members=(70.0, 71.0, 72.0),
        issued_at=NOW - timedelta(hours=10),
    )
    assert not fc.is_fresh(max_age_hours=8.0, now=NOW)
    assert fc.is_fresh(max_age_hours=12.0, now=NOW)


def test_mock_provider_deterministic():
    prov = MockEnsembleProvider(
        mean=70.0, stdev=3.0, n_members=82, issued_at=NOW,
    )
    fc1 = prov.fetch(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
    )
    fc2 = prov.fetch(
        station="KNYC", valid_date=TOMORROW, variable="high_f",
    )
    assert fc1 is not None and fc2 is not None
    assert fc1.members == fc2.members  # exactly reproducible


# ---- Bias loader ----------------------------------------------------------


def test_station_bias_priors_off_by_default(monkeypatch, tmp_path):
    """Audit-51: with APPLY_LITERATURE_BIAS_PRIORS=False (the forward-test
    default) and no fit file, bias is ZERO — we measure the pure ensemble
    edge, no unvalidated directional shift."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH", tmp_path / "missing_bias.json")
    assert nb.station_bias(station="KNYC", variable="high_f") == 0.0


def test_station_bias_literature_prior_when_enabled(monkeypatch, tmp_path):
    """Audit-51: flipping APPLY_LITERATURE_BIAS_PRIORS=True restores the
    literature-prior fallback. KNYC +0.5 °C → 0.9 °F."""
    from src.data import nws_station_bias as nb
    from src.strategies import weather_config as wc
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH", tmp_path / "missing_bias.json")
    monkeypatch.setattr(wc, "APPLY_LITERATURE_BIAS_PRIORS", True)
    bias = nb.station_bias(station="KNYC", variable="high_f")
    assert abs(bias - 0.9) < 1e-9


def test_station_bias_reads_fit_file(monkeypatch, tmp_path):
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    bias_path = tmp_path / "station_bias.json"
    bias_path.write_text(
        json.dumps({"stations": {"KNYC": {"high_f": 1.7}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(nb, "BIAS_FILE_PATH", bias_path)
    bias = nb.station_bias(station="KNYC", variable="high_f")
    assert bias == 1.7   # fitted value wins over prior


def test_station_bias_unknown_station_returns_zero(monkeypatch, tmp_path):
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(
        nb, "BIAS_FILE_PATH", tmp_path / "missing.json",
    )
    bias = nb.station_bias(station="KZZZ", variable="high_f")
    assert bias == 0.0


# ---- Strategy filter chain ------------------------------------------------


def test_strategy_skips_non_weather_market():
    strat = WeatherEnsembleStrategy(now_fn=_now_fn)
    m = _make_market(ticker="KXNHL-FOO")
    snap = _make_snap(ticker="KXNHL-FOO")
    sigs = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert sigs == []


def test_strategy_skips_unparseable_weather_market():
    strat = WeatherEnsembleStrategy(now_fn=_now_fn)
    m = _make_market(ticker="KXHIGH-INVALID-T99")
    snap = _make_snap(ticker="KXHIGH-INVALID-T99")
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_strategy_skips_settled_market():
    strat = WeatherEnsembleStrategy(now_fn=_now_fn)
    m = _make_market(close_in_hours=-1.0)
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_strategy_skips_far_future_market():
    strat = WeatherEnsembleStrategy(now_fn=_now_fn)
    m = _make_market(close_in_hours=24 * 30)  # 30 days
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_strategy_skips_short_ttr_market():
    strat = WeatherEnsembleStrategy(now_fn=_now_fn)
    m = _make_market(close_in_hours=0.5)  # 30 min < 60 min floor
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_strategy_skips_when_provider_returns_none():
    class _NoneProv:
        def fetch(self, **_):
            return None
    strat = WeatherEnsembleStrategy(provider=_NoneProv(), now_fn=_now_fn)
    m = _make_market()
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_strategy_skips_stale_forecast():
    prov = MockEnsembleProvider(
        mean=80.0, stdev=2.0, n_members=82,
        issued_at=NOW - timedelta(hours=20),
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    m = _make_market()
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


# ---- Signal emission ------------------------------------------------------


def test_strategy_emits_buy_yes_when_ensemble_says_high_probability(monkeypatch):
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    # Ensemble mean = 85 °F, strike at 75 °F → P(>75) ≈ 1.0
    # Market at 0.50 mid → corrected_mid = 0.50, edge ≈ +0.50
    prov = MockEnsembleProvider(
        mean=85.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    m = _make_market()
    snap = _make_snap()
    sigs = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert len(sigs) == 1
    s = sigs[0]
    assert s.module_id == "weather_ensemble"
    assert s.side == "yes"
    assert s.action == "buy"
    assert s.urgency == "maker_only"
    # Audit-54: fair_value is the maker LIMIT (bid+1¢ = 0.50+0.01), NOT
    # the posterior. The posterior (~1.0) lives in the rationale.
    assert s.fair_value == Decimal("0.51")
    assert "post=" in s.rationale


def test_strategy_emits_buy_no_when_ensemble_says_unlikely(monkeypatch):
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    # Ensemble mean = 60, strike at 75 → P(>75) ≈ 0
    # Market mid = 0.50 → corrected_mid = 0.50, edge ≈ -0.50 → BUY NO
    prov = MockEnsembleProvider(
        mean=60.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    m = _make_market()
    snap = _make_snap()
    sigs = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert len(sigs) == 1
    s = sigs[0]
    assert s.side == "no"
    assert s.action == "buy"


# ---- Audit-57: YES-leg directional conservatism ---------------------------


def test_yes_leg_sizing_path_executes_and_sizes(monkeypatch):
    """Regression: a YES emission with a bankroll_fn must run the Kelly
    sizing block to a positive desired_size. This EXERCISES the sizing
    path where WEATHER_YES_KELLY_MULT is referenced — if that import is
    ever dropped (the audit-57 near-miss where 2/3 edits silently failed),
    this raises NameError instead of passing with a silently-wrong size."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    # mean 85, strike 75, mid 0.50 → posterior≈clamp, edge strongly + → BUY YES
    prov = MockEnsembleProvider(mean=85.0, stdev=2.0, n_members=82, issued_at=NOW)
    strat = WeatherEnsembleStrategy(
        provider=prov, now_fn=_now_fn, bankroll_fn=lambda: Decimal("1000"),
    )
    m = _make_market()
    snap = _make_snap()
    sigs = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert len(sigs) == 1
    assert sigs[0].side == "yes"
    assert sigs[0].desired_size is not None and sigs[0].desired_size > 0


def test_yes_edge_floor_strictly_higher_than_no_floor():
    """YES (narrow-band buy) must clear a strictly higher edge floor than
    NO (fade) at every horizon — the audit-57 directional asymmetry.
    Pure config invariant (no strategy instance)."""
    from src.strategies.weather_config import (
        edge_floor_for_horizon,
        WEATHER_YES_EDGE_FLOOR_MULT,
        WEATHER_YES_KELLY_MULT,
    )
    assert WEATHER_YES_EDGE_FLOOR_MULT > 1.0
    assert 0.0 < WEATHER_YES_KELLY_MULT < 1.0
    for ttr in (0.0, 1.0, 2.0, 4.0):
        base = edge_floor_for_horizon(ttr)
        yes_floor = base * Decimal(str(WEATHER_YES_EDGE_FLOOR_MULT))
        assert yes_floor > base, f"ttr={ttr}: yes_floor {yes_floor} !> base {base}"


def test_strategy_skips_when_edge_below_floor(monkeypatch):
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    # Zero out the literature priors so a Gaussian mean=strike produces
    # exactly P(>strike)=0.5 (otherwise KNYC's +0.9°F prior shifts the
    # tail and the edge is large).
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_C", {}, raising=False)
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_RAIN_MM", {}, raising=False)
    # Mean exactly at strike, N(75, 3). Audit-51 discretization computes
    # P(round(high) ≥ 75) = P(member > 74.5) ≈ 0.566 for this Gaussian.
    prov = MockEnsembleProvider(
        mean=75.0, stdev=3.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    # Mid = (0.50 + 0.55)/2 = 0.525. Posterior ≈ 0.566 → edge ≈ +0.041,
    # which is below the 6¢ day-1 TTR edge floor → no signal.
    m = _make_market(yes_bid="0.50", no_bid="0.45")
    snap = _make_snap(yes_bid="0.50", no_bid="0.45")
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


# ---- Le-slope correction --------------------------------------------------


# ---- Direction-conflict guard --------------------------------------------


def test_strategy_refuses_to_flip_direction(monkeypatch):
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    prov = MockEnsembleProvider(
        mean=60.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    # Existing LONG YES position; new edge says BUY NO → should skip.
    strat = WeatherEnsembleStrategy(
        provider=prov, position_fn=lambda t: 10, now_fn=_now_fn,
    )
    m = _make_market()
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


# ---- Per-ticker dedup + refresh ------------------------------------------


def test_strategy_dedups_repeated_quotes(monkeypatch):
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    prov = MockEnsembleProvider(
        mean=85.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    m = _make_market()
    snap = _make_snap()
    first = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert len(first) == 1
    # Identical snap a second later — dedup or rate-limit blocks.
    second = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert second == []


# ---- Registry + kill criteria + paper override ----------------------------


def test_manifest_fields():
    assert MANIFEST.module_id == "weather_ensemble"
    assert MANIFEST.venue_kind == "kalshi"
    # Audit-66j (audit follow-up #16): default_enabled=False makes the audit-66h
    # CUT durable in code (a lost disabled_modules.json can't re-enable it).
    assert MANIFEST.default_enabled is False
    assert MANIFEST.backtest_supported is True
    assert MANIFEST.kill_criterion_name == "check_weather_ensemble"
    assert MANIFEST.forward_test_gated is True   # required for promotion


def test_registry_contains_weather_ensemble():
    from src.strategies.registry import ALL_MANIFESTS, get_manifest
    assert any(m.module_id == "weather_ensemble" for m in ALL_MANIFESTS)
    m = get_manifest("weather_ensemble")
    assert m is not None
    assert m is MANIFEST


def test_kill_criteria_has_weather_ensemble_check():
    from src.core.kill_criteria import CHECKS, check_weather_ensemble
    assert "weather_ensemble" in CHECKS
    assert CHECKS["weather_ensemble"] is check_weather_ensemble
    # Empty DB → insufficient data, not breached.
    result = check_weather_ensemble()
    assert result.module_id == "weather_ensemble"
    assert result.breached is False


def test_paper_mode_override_present_on_disk():
    """Audit-50: ship the new module pre-installed in paper mode so
    it can't accidentally trade live on first deploy."""
    from pathlib import Path
    proj = Path(__file__).resolve().parents[1]
    overrides_path = proj / "logs" / "module_modes.json"
    if not overrides_path.exists():
        # logs/ is gitignored operator runtime state: this is a check of
        # the deployed machine, not of the code. Absent on a clean clone.
        pytest.skip(
            "logs/module_modes.json is operator runtime state (gitignored); "
            "not present on a clean clone"
        )
    data = json.loads(overrides_path.read_text(encoding="utf-8"))
    assert data.get("weather_ensemble") == "paper", (
        "weather_ensemble must default to paper mode on cold start"
    )


# ---- Universe contribution ------------------------------------------------


def test_preferred_markets_kalshi_returns_only_weather():
    strat = WeatherEnsembleStrategy(now_fn=_now_fn)
    weather_m = _make_market(ticker="KXHIGHNY-26MAY29-T75")
    flb_m = _make_market(ticker="KXNHLGAME-26MAY29-NYI")
    out = strat.preferred_markets_kalshi(
        all_markets=[weather_m, flb_m], lip_tickers=set(),
    )
    assert out is not None
    assert weather_m in out
    assert flb_m not in out


# ---- FLB is untouched -----------------------------------------------------


def test_weather_excluded_for_flb():
    """Sanity guard: weather series remain in FLB's excluded list so
    FLB doesn't accidentally compete with weather_ensemble."""
    from src.strategies.flb_config import is_excluded_series
    # Real Kalshi format (city in series).
    assert is_excluded_series("KXHIGHNY-26MAY29-T75")
    assert is_excluded_series("KXLOWNY-26MAY29-T55")
    assert is_excluded_series("KXRAINMIA-26MAY29-T0.5")


# ---- Audit-50.2: new wiring tests -----------------------------------------


def test_edge_floor_scales_with_ttr():
    """TTR-scaled edge floor: day-0 looser than day-4+."""
    from src.strategies.weather_config import edge_floor_for_horizon
    assert edge_floor_for_horizon(0.2) == Decimal("0.05")
    assert edge_floor_for_horizon(1.0) == Decimal("0.06")
    assert edge_floor_for_horizon(2.0) == Decimal("0.08")
    assert edge_floor_for_horizon(3.0) == Decimal("0.10")
    assert edge_floor_for_horizon(5.0) == Decimal("0.12")


def test_le_confidence_adjustment_boosts_on_agreement():
    """Edge points toward 0.5 from an extreme mid → Le boost."""
    from src.strategies.weather_ensemble import _le_confidence_adjustment
    # mid=0.85 (extreme), edge<0 (BUY NO, toward 0.5) → POSITIVE adj.
    adj = _le_confidence_adjustment(mid=Decimal("0.85"), edge=Decimal("-0.10"))
    assert adj > 0
    # mid=0.15 (extreme other side), edge>0 → POSITIVE adj.
    adj2 = _le_confidence_adjustment(mid=Decimal("0.15"), edge=Decimal("+0.10"))
    assert adj2 > 0


def test_le_confidence_adjustment_penalises_on_disagreement():
    """Edge points AWAY from 0.5 from an extreme mid → Le penalty."""
    from src.strategies.weather_ensemble import _le_confidence_adjustment
    # mid=0.85, edge>0 (BUY YES, AWAY from 0.5) → NEGATIVE adj.
    adj = _le_confidence_adjustment(mid=Decimal("0.85"), edge=Decimal("+0.10"))
    assert adj < 0


def test_le_confidence_adjustment_zero_near_middle():
    """Mid near 0.5 → no directional prior; zero adjustment."""
    from src.strategies.weather_ensemble import _le_confidence_adjustment
    adj = _le_confidence_adjustment(mid=Decimal("0.52"), edge=Decimal("+0.10"))
    assert adj == 0.0


def test_ensemble_spread_min_gate_blocks_degenerate_ensemble(monkeypatch):
    """Ensemble with very tight spread (< MIN) → no signal."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_C", {}, raising=False)
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_RAIN_MM", {}, raising=False)
    # stdev=0.1 → far below POSTERIOR_MIN_ENSEMBLE_SPREAD_F=0.5
    prov = MockEnsembleProvider(
        mean=85.0, stdev=0.1, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    m = _make_market()
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_ensemble_spread_max_gate_blocks_blowout(monkeypatch):
    """Ensemble with very wide spread (> MAX) → no signal."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_C", {}, raising=False)
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_RAIN_MM", {}, raising=False)
    # stdev=15 → above POSTERIOR_MAX_ENSEMBLE_SPREAD_F=12
    prov = MockEnsembleProvider(
        mean=85.0, stdev=15.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(provider=prov, now_fn=_now_fn)
    m = _make_market()
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_forecast_is_logged_on_emission(monkeypatch):
    """Audit-50.2: every Signal emission logs a row to weather_forecasts."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_C", {}, raising=False)
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_RAIN_MM", {}, raising=False)
    captured: list[dict] = []
    def capture(**kwargs):
        captured.append(kwargs)
    prov = MockEnsembleProvider(
        mean=85.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(
        provider=prov, now_fn=_now_fn, forecast_logger=capture, mode="paper",
    )
    m = _make_market()
    snap = _make_snap()
    sigs = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert len(sigs) == 1
    assert len(captured) == 1
    log = captured[0]
    assert log["mode"] == "paper"
    assert log["market_ticker"] == "KXHIGHNY-26MAY29-T75"
    assert log["station"] == "KNYC"
    assert log["variable"] == "high_f"
    assert log["strike_kind"] == "gt"
    assert log["strike_low"] == 75.0
    assert log["side"] == "yes"
    assert log["posterior"] > 0.95
    assert log["edge"] > 0


def test_weather_analytics_forward_test_progress(monkeypatch):
    """analytics.weather_forward_test_progress returns the expected shape
    even on empty DB."""
    from src.core import analytics as _A
    out = _A.weather_forward_test_progress(mode="paper")
    assert "n_settled_fills" in out
    assert "avg_clv_per_contract" in out
    assert "gate_passes" in out
    assert "min_fills_for_promotion" in out
    assert out["gate_passes"] is False  # empty DB → not passing


def _seed_weather_no_fill(idx, *, fill_price, outcome_yes, day):
    """Seed one settled paper BUY-NO weather fill. ~97% of real weather
    fills are buy-NO (fade-the-extreme), so the analytics CLV math MUST get
    the NO conversion right."""
    from datetime import date, datetime, timezone
    from decimal import Decimal
    from src.core import db
    from src.core.domain import Fill
    ts = datetime(2026, 5, day, 12, 0, tzinfo=timezone.utc).isoformat()
    ticker = f"KXHIGHTNY-CLVBUG-{idx}"
    f = Fill(
        market_ticker=ticker, side="no", action="buy", quantity=1,
        fill_price=Decimal(str(fill_price)), fee=Decimal("0"),
        fill_time=datetime.fromisoformat(ts), simulated=True,
        client_order_id=f"clvbug-{idx}", venue="kalshi",
    )
    db.insert_fill(fill=f, mode="paper", module_id="weather_ensemble",
                   trade_id=f"clvbug-tid-{idx}")
    db.upsert_market_resolution(
        market_ticker=ticker,
        market_result=("yes" if outcome_yes else "no"),
        settlement_value_cents=(100 if outcome_yes else 0),
        settled_ts=ts, source="rest_settlements",
    )


def test_weather_clv_sign_matches_realised_pnl_buy_no():
    """Audit-65a regression: the weather forward-test CLV (settlement-based,
    i.e. realised P&L per contract) MUST agree in sign with total realised
    P&L. The prior buggy SQL scored a buy-NO as ``fill - payout`` instead of
    ``(1 - fill) - payout``, INVERTING the winner/loser weighting on cheap
    NO buys and flipping the aggregate sign (reported -$0.097 while realised
    P&L was +$38.93). Two cheap buy-NO fills — one NO-winner, one NO-loser —
    are net profitable; the metric must read positive."""
    from src.core import analytics as _A
    from src.core.pnl import realised_pnl_per_fill
    from decimal import Decimal
    # A: buy NO @ 0.20, settles NO → win, realised +0.80/ct
    _seed_weather_no_fill(1, fill_price=0.20, outcome_yes=False, day=10)
    # B: buy NO @ 0.20, settles YES → loss, realised -0.20/ct
    _seed_weather_no_fill(2, fill_price=0.20, outcome_yes=True, day=11)
    # Canonical realised P&L (the ground truth the metric must track).
    pnl_a = realised_pnl_per_fill(action="buy", side="no", qty=1,
                                  fill_price=Decimal("0.20"), fee=Decimal("0"),
                                  settlement_value_cents=0)
    pnl_b = realised_pnl_per_fill(action="buy", side="no", qty=1,
                                  fill_price=Decimal("0.20"), fee=Decimal("0"),
                                  settlement_value_cents=100)
    assert float(pnl_a) > 0 and float(pnl_b) < 0
    total_realised = float(pnl_a + pnl_b)
    assert total_realised > 0  # net profitable
    out = _A.weather_forward_test_progress(mode="paper")
    assert out["n_settled_fills"] == 2
    # The bug reported this NEGATIVE; correct is +0.30/ct (qty-weighted).
    assert out["avg_clv_per_contract"] > 0
    # Sign agreement with realised P&L is the invariant.
    assert (out["avg_clv_per_contract"] > 0) == (total_realised > 0)


def test_open_meteo_parse_payload():
    """Audit-50.2: Open-Meteo response parser turns realistic JSON into
    an EnsembleForecast with the right member count."""
    from src.data.open_meteo_ensemble import _parse_openmeteo
    # 3 members + control. Audit-62: a FULL 24-hour day on the target date
    # (real Open-Meteo returns 24 hourly points/day; the daily-max guard now
    # requires ≥23) + one hour of the next day. Peak at local noon.
    hours = [f"2026-05-29T{h:02d}:00" for h in range(24)] + ["2026-05-30T00:00"]

    def _day(peak: float, base: float) -> list[float]:
        vals = [base] * 24
        vals[12] = peak          # daily max at noon
        return vals + [base - 20.0]   # next-day hour (lower, different day)

    payload = {
        "hourly": {
            "time": hours,
            "temperature_2m":          _day(80.0, 70.0),
            "temperature_2m_member01": _day(82.0, 72.0),
            "temperature_2m_member02": _day(78.0, 68.0),
            "temperature_2m_member03": _day(81.0, 71.0),
        }
    }
    fc = _parse_openmeteo(
        payload=payload, station="KNYC",
        valid_date=date_cls(2026, 5, 29),
        variable="high_f", models=("gfs025",),
        agg="max", om_param="temperature_2m",
    )
    assert fc is not None
    # max over [70,80] = 80 (control), [72,82]=82, [68,78]=78, [71,81]=81
    assert sorted(fc.members) == [78.0, 80.0, 81.0, 82.0]
    assert fc.station == "KNYC"


def test_dashboard_weather_route_registered():
    """Audit-50.2: /weather route exists in _ROUTES."""
    from src.live.project_dashboard import _ROUTES
    assert "/weather" in _ROUTES


def test_cli_weather_status_command_registered():
    """Audit-50.2: pmq weather-status + weather-prefetch in argparse."""
    from src.cli import build_parser
    parser = build_parser()
    # Parse without crashing.
    args = parser.parse_args(["weather-status"])
    assert hasattr(args, "func")


def test_weather_forecast_table_schema_present():
    """Audit-50.2: weather_forecasts table created."""
    from src.core import db
    with db.cursor() as c:
        c.execute("SELECT name FROM sqlite_master WHERE type='table' "
                  "AND name='weather_forecasts'")
        assert c.fetchone() is not None


def test_weather_prefetcher_active_stations_intersection():
    """The prefetcher only covers stations behind a LIVE series that the
    provider also knows the lat/lon for. Audit-54: KNYC is NOT included —
    NYC has no live KXHIGH/KXLOW series (only KXRAIN/KXTEMP)."""
    from src.live.weather_prefetcher import active_stations
    stations = set(active_stations())
    assert "KLAX" in stations   # KXHIGHLAX + KXLOWTLAX
    assert "KMIA" in stations   # KXLOWTMIA
    assert "KATL" in stations   # KXHIGHTATL
    assert "KNYC" not in stations  # no live high/low-temp NYC series


# ---- Audit-50.3 fixes -----------------------------------------------------


def test_timezone_for_station_returns_iana_names():
    """Audit-50.3: every active station has an IANA timezone."""
    from src.strategies.weather_config import timezone_for_station
    assert timezone_for_station("KNYC") == "America/New_York"
    assert timezone_for_station("KLAX") == "America/Los_Angeles"
    assert timezone_for_station("KORD") == "America/Chicago"
    assert timezone_for_station("KMIA") == "America/New_York"
    assert timezone_for_station("KDEN") == "America/Denver"
    assert timezone_for_station("KAUS") == "America/Chicago"
    # Unknown station falls back to UTC.
    assert timezone_for_station("KZZZ") == "UTC"


def test_prefetcher_restricted_to_active_stations():
    """Audit-54: prefetcher targets the VERIFIED-LIVE station set derived
    from weather_config.stations_for_live_series() (the real KXHIGHT/
    KXLOWT cities). Corrects the audit-50.3 belief that BOS wasn't live —
    KXHIGHTBOS IS a live series."""
    from src.live.weather_prefetcher import active_stations, PREFETCH_VARIABLES
    from src.strategies.weather_config import (
        stations_for_live_series, STATION_LATLON,
    )
    stations = set(active_stations())
    # Equals the live-series stations intersected with provider-known.
    assert stations == set(stations_for_live_series()) & set(STATION_LATLON)
    # The live high-temp cities ARE present (KBOS/KATL/KPHX were wrongly
    # excluded pre-fix).
    assert {"KATL", "KBOS", "KPHX", "KSEA"} <= stations
    # Forward-looking-only stations (no live series) are NOT included.
    assert "KPHL" not in stations and "KPDX" not in stations
    # Audit-60: prefetch covers the two LIVE temperature variables
    # (highs + lows — KXHIGHT and KXLOWT both have live Kalshi series).
    # Still excludes dead variables (rain/snow/wind have no daily series).
    assert PREFETCH_VARIABLES == ("high_f", "low_f")


def test_strategy_best_sibling_edge_defers_to_higher_edge(monkeypatch):
    """Audit-50.3: when a sibling strike has STRICTLY higher |edge|,
    defer emission so per-event cap goes to the highest-alpha strike."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_C", {}, raising=False)
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_RAIN_MM", {}, raising=False)
    prov = MockEnsembleProvider(
        mean=85.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    # Sibling claims edge = 0.50 — way above this market's edge.
    strat = WeatherEnsembleStrategy(
        provider=prov, now_fn=_now_fn,
        best_sibling_edge_fn=lambda evt, t: 0.50,
    )
    m = _make_market()
    snap = _make_snap()
    assert list(asyncio.run(strat.on_orderbook(snap, m))) == []


def test_strategy_emits_when_no_sibling_helper_present(monkeypatch):
    """Without the sibling helper, normal emission proceeds (fail-OPEN)."""
    from src.data import nws_station_bias as nb
    nb.reset_cache_for_tests()
    monkeypatch.setattr(nb, "BIAS_FILE_PATH",
                        nb.BIAS_FILE_PATH.parent / "missing.json")
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_C", {}, raising=False)
    monkeypatch.setattr(nb, "BIAS_DEFAULTS_RAIN_MM", {}, raising=False)
    prov = MockEnsembleProvider(
        mean=85.0, stdev=2.0, n_members=82, issued_at=NOW,
    )
    strat = WeatherEnsembleStrategy(
        provider=prov, now_fn=_now_fn,
        best_sibling_edge_fn=None,  # explicitly absent
    )
    m = _make_market()
    snap = _make_snap()
    sigs = list(asyncio.run(strat.on_orderbook(snap, m)))
    assert len(sigs) == 1


def test_dashboard_weather_removed_from_top_nav():
    """Audit-50.3: /weather no longer in top nav; lives under /strategies."""
    from src.live.project_dashboard import _NAV_ITEMS
    nav_paths = {p for p, _, _ in _NAV_ITEMS}
    assert "/weather" not in nav_paths


def test_dashboard_weather_route_still_works():
    """Even though out of top nav, the /weather route remains
    accessible via deep link."""
    from src.live.project_dashboard import _ROUTES
    assert "/weather" in _ROUTES


def test_strategies_page_has_weather_drilldown_card():
    """Audit-50.3: /strategies surfaces the weather drilldown CTA."""
    from src.live.dashboard.pages.strategies import _MODULE_DRILLDOWNS
    assert "weather_ensemble" in _MODULE_DRILLDOWNS
    cfg = _MODULE_DRILLDOWNS["weather_ensemble"]
    assert cfg["url"] == "/weather"
    assert "icon" in cfg


def test_open_meteo_provider_uses_station_timezone(monkeypatch):
    """Audit-50.3 CRITICAL: provider passes station-local timezone to
    Open-Meteo so daily aggregation matches the NWS climatological day."""
    from src.data.open_meteo_ensemble import OpenMeteoEnsembleProvider
    captured = {}
    # Stub httpx.Client to capture the params.
    class _StubClient:
        def __init__(self, **kw):
            self._kw = kw
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def get(self, url, params=None):
            captured.update(params or {})
            class _Resp:
                status_code = 500
                text = "stub"
            return _Resp()
    import src.data.open_meteo_ensemble as om
    monkeypatch.setattr(om.httpx, "Client", _StubClient)
    prov = OpenMeteoEnsembleProvider()
    prov.prefetch(
        station="KNYC", valid_date=date_cls(2026, 5, 30),
        variable="high_f",
    )
    # KNYC → America/New_York must have been passed.
    assert captured.get("timezone") == "America/New_York"
