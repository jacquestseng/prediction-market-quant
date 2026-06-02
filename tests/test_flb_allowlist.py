"""Audit-59: FLB structural allowlist regression tests.

The fix for FLB's live -$40.64 loss: the universe is now a STRUCTURE-
based allowlist (research-backed binary politics + binary sports MATCH)
instead of a forward-only denylist. See
`notes/flb_universe_decision_2026-06-01.md` +
`notes/archive/flb_forensic_2026-06-01.md`.

These pins guarantee:
  - an allowlisted Kalshi series still trades (edge preserved);
  - a non-allowlisted Kalshi series never emits (the leak is closed);
  - the denylist still WINS over the allowlist (defense in depth);
  - the 6 historical outlier losers all skip;
  - the 3 decision-doc seed entries that are actually denylisted money-
    losers were NOT re-admitted;
  - the Kalshi allowlist does NOT gate Polymarket (separate namespace).
"""
from __future__ import annotations

import sys
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

import pytest

from src.core.domain import Market, OrderBookSnapshot
from src.strategies import flb_config
from src.strategies.flb_config import is_allowed_series, is_excluded_series
from src.strategies.flb_residual import FLBResidualStrategy


# The 6 out-of-scope outlier markets that account for 100%+ of FLB's
# live realised loss (notes/archive/flb_forensic_2026-06-01.md §2).
SIX_HISTORICAL_LOSERS = [
    "KXWTAMATCH-26MAY14SWISVI",       # WTA tennis upset
    "KXTRUEV-26MAY15-T1266.85",       # Truth-Social spot-price ladder
    "KXPGATOUR-CHSC26-RHEN",          # golf outright (longshot field)
    "KXAPRPOTUS-26MAY29-39.7",        # POTUS approval-rating ladder
    "KXNBASERIESSCORE-26CLENYKECF",   # exact-series-score conjunction
    "KXFEDGOVMENTION-26MAY27-BUBB",   # Fed-speak word mention
]

# The 3 entries from the original decision-doc seed that are actually
# denylisted money-losers (wrong structure) — must NOT be allowlisted.
MISCLASSIFIED_SEED_ENTRIES = [
    "KXTRUTHSOCIAL-26MAY23-T220",     # DJT stock-price strike ladder
    "KXTRUMPPHOTO-26MAY24",           # multi-day conjunction
    "KXNBA1HWINNER-26MAY30LACDEN",    # in-play first-half state
]


def _market(
    ticker: str,
    *,
    category: str = "politics",
    venue: str = "kalshi",
    expires_in_seconds: int = 10 * 86400,
) -> Market:
    # Mirrors tests/test_strategies.py::_market — volume + age + horizon
    # all comfortably clear the tier-aware filter chain so the ONLY thing
    # under test is the allowlist gate.
    return Market(
        ticker=ticker, event_ticker="EV", series_ticker="SR", status="active",
        yes_bid=Decimal("0.05"), yes_ask=Decimal("0.06"),
        no_bid=Decimal("0.93"), no_ask=Decimal("0.95"),
        last_price=Decimal("0.05"), volume=50_000, open_interest=500,
        fee_type="quadratic", lip_eligible=False, category=category,
        expiration_time=datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds),
        venue=venue,
        raw={"volume_24h_fp": "200"},
    )


def _favorite_snap(ticker: str) -> OrderBookSnapshot:
    # Favorite on the YES side (yes_bid high) → FLB BUYS YES the favorite.
    return OrderBookSnapshot(
        ticker=ticker,
        ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.93"), Decimal("100")),),
        no_dollars=((Decimal("0.05"), Decimal("100")),),
    )


# ---- helper-level unit tests --------------------------------------------


def test_is_allowed_series_accepts_research_backed():
    assert is_allowed_series("KXTRUMPMENTION-26MAY-FOO") is True
    assert is_allowed_series("KXATPMATCH-26JUN-ABC") is True
    assert is_allowed_series("KXITFMATCH-26JUN-XYZ") is True
    # prefix covers sub-variants (KXTRUMPMENTION matches ...MENTIONB)
    assert is_allowed_series("KXTRUMPMENTIONB-26MAY-FOO") is True
    # audit-60: NCAA basketball GAME winner (binary head-to-head) added.
    assert is_allowed_series("KXNCAABBGAME-26MAY29UICGET-UIC") is True


def test_audit60_binary_universe_additions_trade():
    """audit-60: the full binary head-to-head sports + binary politics
    additions all trade (research-backed structure, verified 2-leg)."""
    adds = [
        "KXHOUSERACE-26-D",                  # binary politics D-vs-R
        "KXMLBGAME-26MAY27COLLAD-LAD",       # MLB game winner
        "KXIIHFGAME-26MAY31NORCAN-NOR",      # IIHF hockey game winner
        "KXNCAASBGAME-26MAY29TEXMSST-TEX",   # NCAA softball game winner
        "KXVBAGAME-26MAY28CHIDNG-CHI",       # volleyball game winner (no draw)
        "KXGBLGAME-26MAY28PAOPAN-PAO",       # basketball-league game winner (no draw)
        "KXT20MATCH-26MAY30IVOKEN-KEN",      # T20 cricket match winner
        "KXATPDOUBLES-26MAY26ABC-FUC",       # ATP doubles match winner
        "KXWTADOUBLES-26MAY26ABC-XYZ",       # WTA doubles match winner
        "KXCHESSMATCH-26JUN02AFIRGDOM-AFIR",  # chess match winner
        "KXBOXING-26MAY29RAMIREVOKHID-RAMIRE",  # boxing bout winner
    ]
    for t in adds:
        assert is_allowed_series(t) is True, f"{t} must be allowlisted"
        assert is_excluded_series(t) is False, f"{t} must not be denylisted"


def test_audit60_lookalikes_stay_blocked():
    """The structural siblings of the audit-60 adds must NOT leak in:
    outright fields, totals, set-winners, primaries, the deliberate WTA
    main-tour exclusion."""
    for t in [
        "KXIIHF-26-NOR",            # hockey tournament OUTRIGHT field (not GAME)
        "KXWTAMATCH-26JUN01ABC-X",  # deliberate exclusion (upset magnet)
        "KXWTASETWINNER-26-X",      # in-play single-SET winner
        "KXWNBATOTAL-26-X",         # totals prop
        "KXIPLTEAMTOTAL-26-X",      # totals prop
        "KXCAGOVPRIMARYTOP3-26-X",  # primary top-3 (upset-prone, not binary)
    ]:
        assert is_allowed_series(t) is False, f"{t} must NOT be allowlisted"


def test_three_way_soccer_game_series_not_allowlisted():
    """Audit-61: soccer GAME series are 3-OUTCOME (home/away/TIE) — a draw
    settles the favorite team-leg to 0, so the Bürgi binary favorite-longshot
    residual is undefined. They must NOT be allowlisted (this was the
    audit-59 mislabel + an audit-60 KXISLGAME add — removed). Guards against
    re-adding any draw-capable team-sport GAME series."""
    for t in [
        "KXCONMEBOLLIBGAME-26MAY27FLUDLG-FLU",
        "KXINTLFRIENDLYGAME-26MAY31BRAPAN-BRA",
        "KXINTLFRIENDLYGAME-26MAY31NGRJAM-TIE",  # the draw leg itself
        "KXISLGAME-26MAY26HAHIRG-IRG",
    ]:
        assert is_allowed_series(t) is False, (
            f"{t} is a 3-way soccer (draw) market — must NOT be allowlisted"
        )


def test_ncaabb_game_added_but_siblings_stay_blocked():
    """audit-60: KXNCAABBGAME (binary game winner) trades, but its
    non-binary structural siblings (season-win field, spread, total)
    must NOT — a prefix collision or over-broad add would re-open the
    wrong-structure tail the allowlist exists to close."""
    assert is_allowed_series("KXNCAABBGAME-26MAY29UICGET-GET") is True
    assert is_excluded_series("KXNCAABBGAME-26MAY29UICGET-GET") is False
    # season-win-count FIELD — multi-outcome, not binary
    assert is_allowed_series("KXNCAABBREG-26MORG-WV") is False
    # spread / total — denylisted props
    assert is_allowed_series("KXNCAABSPREAD-x") is False
    assert is_excluded_series("KXNCAABSPREAD-x") is True
    assert is_allowed_series("KXNCAABTOTAL-x") is False
    assert is_excluded_series("KXNCAABTOTAL-x") is True


def test_is_allowed_series_rejects_out_of_scope():
    for t in SIX_HISTORICAL_LOSERS:
        assert is_allowed_series(t) is False, f"{t} must NOT be allowlisted"


def test_misclassified_seed_entries_not_allowlisted():
    """KXTRUTHSOCIAL / KXTRUMPPHOTO / KXNBA1HWINNER were in the original
    seed but are denylisted money-losers with non-binary structure."""
    for t in MISCLASSIFIED_SEED_ENTRIES:
        assert is_allowed_series(t) is False, (
            f"{t} must NOT be allowlisted (denylisted money-loser)"
        )
        # And the denylist still catches them.
        assert is_excluded_series(t) is True, f"{t} must stay denylisted"


# ---- on_orderbook money-gate tests --------------------------------------


@pytest.mark.asyncio
async def test_flb_emits_on_allowlisted_kalshi_series():
    s = FLBResidualStrategy()
    t = "KXTRUMPMENTION-26MAY-FAV"
    sigs = list(await s.on_orderbook(_favorite_snap(t), _market(t)))
    assert len(sigs) >= 1, "allowlisted favorite-band market must still emit"


@pytest.mark.asyncio
async def test_flb_skips_non_allowlisted_kalshi_series():
    s = FLBResidualStrategy()
    # Same favorite-band book as the emitting test, but a non-allowlisted
    # Kalshi series → must produce ZERO signals.
    t = "KXSOMENEWSERIES-26MAY-FAV"
    sigs = list(await s.on_orderbook(_favorite_snap(t), _market(t)))
    assert sigs == [], "non-allowlisted Kalshi series must not emit"


@pytest.mark.asyncio
@pytest.mark.parametrize("ticker", SIX_HISTORICAL_LOSERS)
async def test_flb_skips_six_historical_losers(ticker):
    s = FLBResidualStrategy()
    sigs = list(await s.on_orderbook(_favorite_snap(ticker), _market(ticker)))
    assert sigs == [], f"historical loser {ticker} must skip"


@pytest.mark.asyncio
async def test_denylist_wins_over_allowlist(monkeypatch):
    """Defense in depth: even if a denylisted series were allowlisted,
    the exclusion still blocks it (is_excluded_series is checked first)."""
    # KXTRUEV is a denylisted spot-price ladder. Force-allowlist it.
    monkeypatch.setattr(flb_config, "ALLOWED_SERIES_PREFIXES", ("KXTRUEV",))
    assert is_allowed_series("KXTRUEV-26MAY15-T1266.85") is True
    s = FLBResidualStrategy()
    t = "KXTRUEV-26MAY15-T1266.85"
    sigs = list(await s.on_orderbook(_favorite_snap(t), _market(t)))
    assert sigs == [], "denylisted series must skip even when allowlisted"


@pytest.mark.asyncio
async def test_kalshi_allowlist_does_not_gate_polymarket():
    """The Kalshi allowlist is scoped to venue=='kalshi'. A Polymarket
    market (separate ticker namespace) must NOT be blocked by it."""
    s = FLBResidualStrategy()
    t = "pm-some-match-winner"  # non-KX, would be blocked if gated as Kalshi
    # Sanity: this ticker is not on the Kalshi allowlist.
    assert is_allowed_series(t) is False
    m = _market(t, category="politics", venue="polymarket")
    # Universe stage: PM market is eligible despite not being allowlisted.
    assert s._is_flb_eligible(m) is True
    # Money gate: PM market still emits (allowlist not applied to PM).
    sigs = list(await s.on_orderbook(_favorite_snap(t), m))
    assert len(sigs) >= 1, "PM market must not be gated by the Kalshi allowlist"


# ---- universe-stage tests -----------------------------------------------


def test_is_flb_eligible_requires_allowlist_for_kalshi():
    s = FLBResidualStrategy()
    allowed = _market("KXATPMATCH-26JUN-FAV", category="sports")
    blocked = _market("KXSOMENEWSERIES-26JUN-FAV", category="sports")
    # favorite band on the NO side via yes_bid=0.05 → eligible if allowlisted
    assert s._is_flb_eligible(allowed) is True
    assert s._is_flb_eligible(blocked) is False
