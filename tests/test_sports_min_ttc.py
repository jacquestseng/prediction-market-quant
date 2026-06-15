"""Audit-30 P15: category-aware MIN_TTR floor for Sports markets.

Live regression: KXITFMATCH-26MAY21MUESUL-MUE (Mueller vs Sultanov)
filled at 09:51:25Z with TTE=4h09m. The 60-min global floor admitted it
into the pre-match info-arrival window where lineup announcements,
scratches, warmup observations, and sharp positioning cross our maker
quote adversely. The 6-hour Sports floor blocks this entry while
admitting:
  (a) tomorrow's match seen overnight (TTC = 12-24h)
  (b) multi-day sports markets (NBA series-score, IPL playoff
      qualification — TTC in days)
  (c) every non-Sports market (Politics, Companies, Climate — keeps
      the 60-min floor).

The right way to trade event-driven markets per CLAUDE.md P1
(execution edge dominates forecasting edge) is to enter BEFORE the
toxic info-arrival window opens, not during it.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.domain import Market
from src.strategies.flb_residual import FLBResidualStrategy


def _mk_market(
    *, close_in_hours: float, category: str,
    expected_in_hours: float | None = None,
):
    now = datetime.now(timezone.utc)
    close = now + timedelta(hours=close_in_hours)
    raw = {}
    if expected_in_hours is not None:
        eet = now + timedelta(hours=expected_in_hours)
        raw["expected_expiration_time"] = eet.isoformat().replace("+00:00", "Z")
    return Market(
        ticker="KXTEST-CATTTR",
        event_ticker="KXTEST-EVENT",
        series_ticker="KXTEST",
        status="active",
        yes_bid=Decimal("0.80"), yes_ask=Decimal("0.82"),
        no_bid=Decimal("0.18"), no_ask=Decimal("0.20"),
        last_price=Decimal("0.81"),
        volume=1000, open_interest=500,
        fee_type="quadratic", category=category, venue="kalshi",
        close_time=close,
        expiration_time=close,
        raw=raw,
    )


def _strategy():
    return FLBResidualStrategy(module_id="flb_residual")


def test_sports_match_4h_out_blocked():
    """The MUESUL regression: tennis match at 4h09m TTE was admitted by
    the 60-min global floor pre-P15. Post-P15 the (audit-34 = 12h)
    Sports floor blocks it."""
    m = _mk_market(close_in_hours=14*24, category="Sports",
                   expected_in_hours=4.15)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is False


def test_sports_match_7h_out_blocked():
    """Audit-34 (2026-05-23): 7h TTE used to clear the 6h Sports floor
    but is now blocked by the 12h floor. Motivation: KXITFWMATCH-
    26MAY23GRAWER-WER filled 5 NO @ $0.79 at exactly the 6h boundary
    on 2026-05-23 — operator-flagged as too close to match start."""
    m = _mk_market(close_in_hours=14*24, category="Sports",
                   expected_in_hours=7.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is False


def test_sports_match_6h_boundary_blocked():
    """Audit-34: the exact-6h fill that triggered the audit. Pre-fix
    `360 < 360` was False so the check passed; the bot filled. With
    12h floor, `360 < 720` is True → blocked."""
    m = _mk_market(close_in_hours=14*24, category="Sports",
                   expected_in_hours=6.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is False


def test_sports_match_13h_out_admitted():
    """Audit-34: 13h TTE clears the new 12h floor. Late-evening US
    scan that catches tomorrow-morning EU/Asia matches."""
    m = _mk_market(close_in_hours=14*24, category="Sports",
                   expected_in_hours=13.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is True


def test_multi_day_sports_unchanged():
    """NBA series-score, IPL playoff, championship outcome — all
    span days, naturally clear the 12h floor."""
    m = _mk_market(close_in_hours=30*24, category="Sports",
                   expected_in_hours=13.6*24)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is True


def test_politics_60min_floor_preserved():
    """Politics deadline markets still use the 60-min floor — they
    resolve via static announcement, not gameplay, so they don't have
    the pre-event info-arrival regime that motivates the Sports floor."""
    m = _mk_market(close_in_hours=2.0, category="Politics",
                   expected_in_hours=2.0)
    s = _strategy()
    # 2h politics market clears the 60-min floor.
    assert s._time_horizon_acceptable(m) is True


def test_politics_under_60min_still_blocked():
    """Defense-in-depth: politics under 60 min is still rejected by
    the global floor."""
    m = _mk_market(close_in_hours=0.5, category="Politics",
                   expected_in_hours=0.5)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is False


def test_unknown_category_falls_back_to_global_floor():
    """If Kalshi serves a category we haven't mapped, fall back to
    the 60-min global floor — fail-OPEN at the gate level since
    category is metadata, not safety."""
    m = _mk_market(close_in_hours=2.0, category="NewWeirdCategory",
                   expected_in_hours=2.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is True


def test_max_with_global_floor_for_extra_safety():
    """If an operator ever sets CATEGORY_MIN_TTR_MINUTES['Sports'] BELOW
    the global 60min floor (misconfiguration), the strategy should still
    enforce the global floor as the absolute minimum."""
    from unittest.mock import patch
    with patch.dict(
        "src.strategies.flb_residual.CATEGORY_MIN_TTR_MINUTES",
        {"Sports": 30},  # 30min — below global 60min
    ):
        m = _mk_market(close_in_hours=2.0, category="Sports",
                       expected_in_hours=0.75)  # 45 min
        s = _strategy()
        # Should be blocked because max(60, 30) = 60 still applies.
        assert s._time_horizon_acceptable(m) is False


def test_companies_category_unaffected():
    """SpaceX launches and similar Company markets keep the 60min floor."""
    m = _mk_market(close_in_hours=2.0, category="Companies",
                   expected_in_hours=2.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is True


# ---- Audit-30 P16: Mentions category (4h floor) -----------------------


def test_mentions_3h_out_blocked():
    """KXHEARINGMENTION class: hearing in 3h. Pre-event info-arrival
    window (transcription services, live listeners). Blocked by 4h
    Mentions floor."""
    m = _mk_market(close_in_hours=24, category="Mentions",
                   expected_in_hours=3.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is False


def test_mentions_5h_out_admitted():
    """5h before scheduled hearing: clears the 4h Mentions floor.
    Day-before overnight entries (12-24h) also admitted."""
    m = _mk_market(close_in_hours=24, category="Mentions",
                   expected_in_hours=5.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is True


def test_mentions_window_market_admitted():
    """KXTRUMPMENTION-style window mentions (24h cumulative window,
    no specific scheduled event): typically have TTC = 6-12h to
    end-of-day midnight. 8h TTC clears the 4h floor."""
    m = _mk_market(close_in_hours=8.0, category="Mentions",
                   expected_in_hours=8.0)
    s = _strategy()
    assert s._time_horizon_acceptable(m) is True


def test_mentions_floor_lower_than_sports():
    """Audit-34: Sports raised 6h→12h after the GRAWER-WER incident;
    Mentions stays at 4h (window-mention markets need all-day
    trading admittance per audit-30 P16). Sanity that they're
    distinct and Sports is the more conservative."""
    from src.strategies.flb_config import CATEGORY_MIN_TTR_MINUTES
    assert CATEGORY_MIN_TTR_MINUTES.get("Sports") == 12 * 60
    assert CATEGORY_MIN_TTR_MINUTES.get("Mentions") == 4 * 60
    assert (
        CATEGORY_MIN_TTR_MINUTES["Sports"]
        > CATEGORY_MIN_TTR_MINUTES["Mentions"]
    )


# ---- Audit-75: fail-CLOSED category fallback (category didn't hydrate) ----
#
# The runner hydrates m.category from Kalshi's event endpoint; that fetch is
# fail-OPEN (transient failure → category=None cached for the process life), and
# the pre-fix lookup `CATEGORY_MIN_TTR_MINUTES.get(m.category or "", 60)` then
# silently dropped a SPORTS market to the 60-min global floor, re-opening the
# toxic pre-event window. The fix infers the category from the allowlisted
# series prefix when (and only when) category is missing.


def _mk_market_ticker(*, ticker: str, close_in_hours: float,
                      category: str | None, expected_in_hours: float):
    now = datetime.now(timezone.utc)
    close = now + timedelta(hours=close_in_hours)
    eet = now + timedelta(hours=expected_in_hours)
    return Market(
        ticker=ticker, event_ticker="KXEVT", series_ticker="KX",
        status="active",
        yes_bid=Decimal("0.80"), yes_ask=Decimal("0.82"),
        no_bid=Decimal("0.18"), no_ask=Decimal("0.20"),
        last_price=Decimal("0.81"), volume=1000, open_interest=500,
        fee_type="quadratic", category=category, venue="kalshi",
        close_time=close, expiration_time=close,
        raw={"expected_expiration_time": eet.isoformat().replace("+00:00", "Z")},
    )


def test_inferred_event_category_unit():
    """Prefix inference: sports GAME/MATCH → Sports; everything else → None.
    audit-84: the entire utterance/mention class (incl. the former 'scheduled'
    KXHEARINGMENTION) is now denylisted, so SCHEDULED_MENTION_SERIES_PREFIXES is
    empty and NOTHING infers 'Mentions' any more."""
    from src.strategies.flb_config import inferred_event_category as ic
    assert ic("KXWNBAGAME-26JUN13INDCONN-CONN") == "Sports"
    assert ic("KXATPMATCH-26JUN12BONDE-BON") == "Sports"
    assert ic("KXMLBGAME-26JUN06-LAA") == "Sports"
    # audit-84: mention class excluded → no Mentions inference for any series.
    assert ic("KXHEARINGMENTION-26JUN11-REGU") is None
    assert ic("KXTRUMPMENTION-26JUN07-TRAN") is None
    assert ic("KXPERSONMENTION-26JUN12-OUTD") is None
    assert ic("KXHOUSERACE-26-CA06") is None
    assert ic("") is None


def test_sports_ticker_blocked_when_category_unhydrated():
    """The core fix: a sports market 4h from match start with category=None
    (hydration failure) must STILL be blocked by the 12h Sports floor via the
    series-prefix fallback — not silently admitted on the 60-min global floor."""
    m = _mk_market_ticker(ticker="KXWNBAGAME-26JUN13INDCONN-CONN",
                          close_in_hours=14*24, category=None,
                          expected_in_hours=4.0)
    assert _strategy()._time_horizon_acceptable(m) is False


def test_sports_ticker_admitted_when_category_unhydrated_and_far():
    """Fallback only RAISES the floor: the same sports series 13h out (clears
    12h) is still admitted with category=None."""
    m = _mk_market_ticker(ticker="KXATPMATCH-26JUN13ABCDEF-ABC",
                          close_in_hours=14*24, category=None,
                          expected_in_hours=13.0)
    assert _strategy()._time_horizon_acceptable(m) is True


def test_hearing_mention_now_excluded_class():
    """audit-84: KXHEARINGMENTION is part of the now-denylisted speech-act
    class, so the audit-75 'Mentions' TTR-floor fallback no longer applies to
    it (inference returns None). The real protection is the allowlist exclusion,
    which blocks it before TTR is ever consulted."""
    from src.strategies.flb_config import (
        inferred_event_category, is_excluded_series, is_allowed_series,
    )
    assert inferred_event_category("KXHEARINGMENTION-26JUN11-REGU") is None
    assert is_excluded_series("KXHEARINGMENTION-26JUN11-REGU") is True
    assert not (is_allowed_series("KXHEARINGMENTION-26JUN11-REGU")
                and not is_excluded_series("KXHEARINGMENTION-26JUN11-REGU"))


def test_window_mention_not_raised_when_category_unhydrated():
    """A WINDOW mention (KXTRUMPMENTION) with category=None must NOT be
    inferred as Mentions — it keeps the 60-min global floor so the all-day
    trading window is preserved (a 2h window market stays admitted)."""
    m = _mk_market_ticker(ticker="KXTRUMPMENTION-26JUN07-TRAN",
                          close_in_hours=2.0, category=None,
                          expected_in_hours=2.0)
    assert _strategy()._time_horizon_acceptable(m) is True


def test_hydrated_category_takes_precedence_over_prefix():
    """When Kalshi DOES hydrate the category, it wins (the prefix fallback is
    only consulted on a falsy category) — byte-identical to pre-fix behaviour
    for the normal live path."""
    # sports ticker but category explicitly 'Sports' — same 12h floor, 4h blocked
    m = _mk_market_ticker(ticker="KXWNBAGAME-X", close_in_hours=14*24,
                          category="Sports", expected_in_hours=4.0)
    assert _strategy()._time_horizon_acceptable(m) is False
