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
    # audit-84: the speech-act/mention class is no longer allowlisted; the
    # allowlist is genuine political-OUTCOME binaries + clean sports H2H.
    assert is_allowed_series("KXHOUSERACE-26-D") is True  # politics race (Le domain)
    assert is_allowed_series("KXATPMATCH-26JUN-ABC") is True  # ATP MAIN tour stays
    # audit-60: NCAA basketball GAME winner (binary head-to-head) added.
    assert is_allowed_series("KXNCAABBGAME-26MAY29UICGET-UIC") is True


def test_major_league_game_winners_allowlisted():
    """Audit-67-followup-6: US major pro + top-college game winners (verified
    2-leg binary via REST series probe; cleanest possible head-to-head — deep
    liquidity, high scrutiny, ~zero fixing risk) are allowlisted. These were
    invisible to the generic volume-ranked scan (root cause fixed by the
    per-series probe in runner._build_watchlist)."""
    from src.strategies.flb_config import is_excluded_series
    for s in ("KXNBAGAME", "KXNHLGAME", "KXNFLGAME", "KXNCAAFGAME"):
        t = f"{s}-26JUN10SASNYK-SAS"
        assert is_allowed_series(t) is True, f"{s} should be allowlisted"
        assert is_excluded_series(t) is False, f"{s} should not be denylisted"


def test_integrity_risk_tennis_removed_from_allowlist():
    """Audit-67-followup-5: ITF + ATP/WTA Challenger are the documented
    match-fixing tiers; FLB buys the favorite, so a thrown favorite is informed
    adverse selection. Removed from the allowlist AND denylisted (denylist wins).
    Main-tour KXATPMATCH stays. Net-tradeable must be False for all four."""
    from src.strategies.flb_config import is_excluded_series
    for s in ("KXITFMATCH", "KXITFWMATCH",
              "KXATPCHALLENGERMATCH", "KXWTACHALLENGERMATCH"):
        t = f"{s}-26JUN07ABCXYZ-ABC"
        assert is_allowed_series(t) is False, f"{s} must NOT be allowlisted"
        assert is_excluded_series(t) is True, f"{s} must be denylisted"
    # The clean top tier is unaffected.
    assert is_allowed_series("KXATPMATCH-26JUN-ABC") is True
    assert is_excluded_series("KXATPMATCH-26JUN-ABC") is False


def test_audit60_binary_universe_additions_trade():
    """audit-60: the full binary head-to-head sports + binary politics
    additions all trade (research-backed structure, verified 2-leg)."""
    adds = [
        "KXHOUSERACE-26-D",                  # binary politics D-vs-R
        "KXMLBGAME-26MAY27COLLAD-LAD",       # MLB game winner
        "KXIIHFGAME-26MAY31NORCAN-NOR",      # IIHF hockey game winner
        "KXNCAASBGAME-26MAY29TEXMSST-TEX",   # NCAA softball game winner
        # audit-85: KXVBAGAME (Vietnam Basketball Assoc.) is now DENYLISTED
        # (minor SEA league, integrity tier) — see test_cricket_t20_integrity_split.
        "KXGBLGAME-26MAY28PAOPAN-PAO",       # Greek Basket League game winner (no draw)
        # audit-85: KXT20MATCH (men's domestic/club T20) is now DENYLISTED
        # (integrity-risk minor cricket) — see test_cricket_t20_integrity_split.
        "KXATPDOUBLES-26MAY26ABC-FUC",       # ATP doubles match winner
        "KXWTADOUBLES-26MAY26ABC-XYZ",       # WTA doubles match winner
        "KXCHESSMATCH-26JUN02AFIRGDOM-AFIR",  # chess match winner
    ]
    for t in adds:
        assert is_allowed_series(t) is True, f"{t} must be allowlisted"
        assert is_excluded_series(t) is False, f"{t} must not be denylisted"


def test_cricket_t20_integrity_split():
    """audit-85: men's domestic/club T20 (KXT20MATCH) is DENYLISTED as an
    integrity-risk minor-cricket tier (ICC-ACU's #1 fixing tier; fixing aimed
    at favorites losing = informed adverse selection against a favorite-buyer),
    consistent with integrity-tennis + boxing. Women's T20 INTERNATIONALS
    (KXWT20MATCH) STAY allowlisted (clean top tier). The "KXT20MATCH" prefix
    must NOT bleed onto "KXWT20MATCH" (KXW... vs KXT...)."""
    men_club = "KXT20MATCH-26JUN090430AAKSOB-AAK"
    assert is_allowed_series(men_club) is False, "men's club T20 must NOT be allowlisted"
    assert is_excluded_series(men_club) is True, "men's club T20 must be denylisted"
    womens_intl = "KXWT20MATCH-26JUN160930SRINZL-SRI"
    assert is_allowed_series(womens_intl) is True, "women's intl T20 must stay allowlisted"
    assert is_excluded_series(womens_intl) is False, "women's intl T20 must NOT be denylisted"


def test_minor_sea_basketball_excluded_vba():
    """audit-85: KXVBAGAME (Vietnam Basketball Association — minor SEA league,
    integrity-risk tier) is DENYLISTED; top-tier KXGBLGAME (Greek Basket League)
    STAYS allowlisted. Same minor-league informed-adverse-selection logic as
    minor-cricket + integrity-tennis."""
    vba = "KXVBAGAME-26JUN140830HANCHI-HAN"
    assert is_allowed_series(vba) is False, "Vietnam VBA must NOT be allowlisted"
    assert is_excluded_series(vba) is True, "Vietnam VBA must be denylisted"
    gbl = "KXGBLGAME-26JUN131100PANOPI-PAN"
    assert is_allowed_series(gbl) is True, "Greek Basket League must stay allowlisted"
    assert is_excluded_series(gbl) is False, "Greek Basket League must NOT be denylisted"


def test_senate_confirmation_excluded_but_race_kept():
    """audit-85: KXSENATECONFIRM (Senate confirmation votes) is an insider-informed
    legislative process accidentally caught by the broad "KXSENATE" allowlist
    prefix — excluded (informed adverse selection, not Le's retail election
    domain). A real Senate RACE (KXSENATEGAR) must STAY allowlisted; the
    confirmation denylist prefix must NOT bleed onto it."""
    confirm = "KXSENATECONFIRM-26APR29-BMAT"
    assert is_allowed_series(confirm) is False or is_excluded_series(confirm) is True
    assert is_excluded_series(confirm) is True, "Senate confirmation must be denylisted"
    race = "KXSENATEGAR-26-DDOO"
    assert is_allowed_series(race) is True, "Senate race must stay allowlisted"
    assert is_excluded_series(race) is False, "Senate race must NOT be denylisted"


def test_boxing_excluded_combat_sport_consistency():
    """audit-67-followup-8: KXBOXING removed from the allowlist + denylisted
    on the THESIS (combat-sport weak/fat-tailed favorite premise + integrity),
    consistent with the already-excluded UFC/MMA/Bellator. NOT a P&L decision."""
    t = "KXBOXING-26MAY29RAMIREVOKHID-RAMIRE"
    assert is_allowed_series(t) is False, "boxing must NOT be allowlisted"
    assert is_excluded_series(t) is True, "boxing must be denylisted (combat sport)"
    # consistency: the other combat sports are also excluded
    for combat in ("KXUFCFIGHT-26-X", "KXMMAFIGHT-26-X", "KXBELLATOR-26-X"):
        assert is_excluded_series(combat) is True, f"{combat} should be excluded"


def test_whole_utterance_mention_class_excluded():
    """audit-84: the ENTIRE speech-act / utterance-mention class is denylisted
    (supersedes the audit-68/77 per-series curation that kept the small-n
    winners). Thesis: informed adverse selection on what a person will say/do;
    FLB buys the favorite = wrong side of informed flow. Stats: the whole class
    is net -$19.39/62ct @ 87% win (toxic negative skew); the 'kept' members
    were 100%-win over n<=8 = tail-not-yet-hit, not edge. Including the former
    'positive sibling' KXTRUMPMENTIONB and the former 'scheduled' carve-out
    (KXHEARINGMENTION/KXLASTWORDMENTION)."""
    speech_act = (
        "KXTRUMPMENTION-26JUN07-BARA", "KXTRUMPMENTIONB-26MAY11-TRAN",
        "KXPERSONMENTION-26JUN14B-GEMI", "KXLASTWORDMENTION-26-X",
        "KXHEARINGMENTION-26-X", "KXTRUMPTIME-26JUN20-H3",
        "KXNBAAPOLOGY-26-X", "KXTRUMPAPOLOGY-26-JUL01",
        "KXTRUMPKENNEDYNAME-26-26JUL01",
    )
    # audit-84b: single-agent discretionary ANNOUNCEMENTS (endorse, drop out)
    # are the same informed-flow structure → excluded too.
    speech_act = speech_act + (
        "KXMURKOWSKIENDORSE-26NOV03-MPEL", "KXPLATNERDROPOUT-26",
    )
    for t in speech_act:
        assert is_excluded_series(t) is True, f"{t} must be denylisted (speech-act)"
        assert not (is_allowed_series(t) and not is_excluded_series(t)), \
            f"{t} must NOT trade (whole utterance class excluded)"
    # MULTI-AGENT outcome binaries (vote/race/poll-aggregate) are a DIFFERENT
    # class and STAY — no single insider knows an aggregate outcome first.
    for keep in ("KXVOTEHUBTRUMPUPDOWN-26-X", "KXHOUSERACE-26-D", "KXSENATE-26-X"):
        assert is_allowed_series(keep) and not is_excluded_series(keep), \
            f"{keep} (multi-agent political outcome) must still trade"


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
    t = "KXATPMATCH-26MAY-FAV"  # audit-68: was KXTRUMPMENTION (now denylisted)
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
    """The Kalshi allowlist is scoped to venue=='kalshi'. A PM market is
    NOT subject to the KALSHI allowlist — it has its own PM allowlist
    (audit-66). A non-Kalshi ticker that IS on the PM allowlist must emit
    despite not being on the Kalshi list."""
    s = FLBResidualStrategy()
    t = "paccc-usho-midterms-2026-11-03-rep"  # PM-allowlisted (D-vs-R)
    assert is_allowed_series(t) is False  # not on the KALSHI allowlist
    m = _market(t, category="politics", venue="polymarket")
    sigs = list(await s.on_orderbook(_favorite_snap(t), m))
    assert len(sigs) >= 1, "PM-allowlisted market must emit (Kalshi list N/A)"


# ---- audit-66: Polymarket.US structural allowlist (FLB forward test) -----


def test_pm_allowed_series_accepts_verified_binary():
    from src.strategies.flb_config import is_pm_allowed_series
    assert is_pm_allowed_series("paccc-usho-midterms-2026-11-03-dem") is True
    assert is_pm_allowed_series("paccc-usse-midterms-2026-11-03-rep") is True


def test_pm_allowed_series_rejects_multi_outcome_and_unknown():
    """PM is fail-CLOSED: a PM slug not explicitly verified-binary is
    rejected. The multi-outcome championship/primary/outright futures —
    the exact multi-leg leak the allowlist exists to close — must NOT
    pass."""
    from src.strategies.flb_config import is_pm_allowed_series
    for t in [
        "tec-mlb-champ-2026-09-27-atl",        # 11-leg championship future
        "tec-fifa-wc-2026-07-19-winner-bra",   # 9-leg outright
        "tec-nba-finals-2026-06-21-mvp-vicwem",  # multi-candidate award
        "enwc-ushrp-nj12-2026-06-23-dem",      # multi-candidate primary
        "pm-some-match-winner",                # unknown / unverified
        "KXTRUMPMENTION-26MAY-FOO",            # a Kalshi series is not PM-allowed
    ]:
        assert is_pm_allowed_series(t) is False, f"{t} must NOT be PM-allowlisted"


@pytest.mark.asyncio
async def test_flb_skips_non_allowlisted_polymarket_market():
    """audit-66 money gate: a PM market NOT on the PM allowlist (a
    multi-outcome championship leg) must emit ZERO signals even in the
    favorite band — closing the PM analogue of the Kalshi −$40 leak."""
    s = FLBResidualStrategy()
    t = "tec-mlb-champ-2026-09-27-atl"  # multi-outcome future, favorite band
    m = _market(t, category="sports", venue="polymarket")
    sigs = list(await s.on_orderbook(_favorite_snap(t), m))
    assert sigs == [], "non-PM-allowlisted PM market must not emit"


# ---- audit-66: PM runtime binary-event classifier ------------------------


def _pm_mkt(ticker: str, yes_ask: float):
    return Market(
        ticker=ticker, event_ticker=ticker, series_ticker=ticker, status="active",
        yes_bid=Decimal(str(yes_ask)) - Decimal("0.01"), yes_ask=Decimal(str(yes_ask)),
        no_bid=Decimal("1") - Decimal(str(yes_ask)), no_ask=Decimal("1") - Decimal(str(yes_ask)) + Decimal("0.01"),
        last_price=Decimal(str(yes_ask)), volume=10_000, open_interest=100,
        fee_type="quadratic", lip_eligible=False, category="sports",
        expiration_time=datetime.now(timezone.utc) + timedelta(days=10),
        venue="polymarket", raw={},
    )


def test_pm_binary_event_classifier():
    from src.strategies.flb_config import pm_binary_event_tickers
    markets = [
        # genuine binary: 2 legs, no draw, sum ≈ 1 (NBA finals down to 2)
        _pm_mkt("tec-nba-champ-2026-07-01-ny", 0.47),
        _pm_mkt("tec-nba-champ-2026-07-01-sa", 0.55),
        # multi-outcome field: many longshot legs, NOT binary
        _pm_mkt("tec-mlb-champ-2026-09-27-atl", 0.13),
        _pm_mkt("tec-mlb-champ-2026-09-27-lad", 0.40),
        _pm_mkt("tec-mlb-champ-2026-09-27-nyy", 0.13),
        # soccer 3-way shown as 2 legs incl a DRAW leg → must be rejected
        _pm_mkt("atc-fifawc-cze-rsa-2026-06-18-rsa", 0.55),
        _pm_mkt("atc-fifawc-cze-rsa-2026-06-18-draw", 0.28),
        # partial multi-outcome that happens to show 2 longshot legs whose
        # YES sum ≪ 1 → the sum-to-1 gate rejects it
        _pm_mkt("tec-fifa-wc-2026-07-19-winner-bra", 0.18),
        _pm_mkt("tec-fifa-wc-2026-07-19-winner-arg", 0.16),
    ]
    binary = pm_binary_event_tickers(markets)
    assert "tec-nba-champ-2026-07-01-ny" in binary
    assert "tec-nba-champ-2026-07-01-sa" in binary
    assert not any(t.startswith("tec-mlb-champ") for t in binary), "multi-outcome field excluded"
    assert not any("draw" in t or t.endswith("-rsa") for t in binary), "soccer/draw excluded"
    assert not any(t.startswith("tec-fifa-wc") for t in binary), "sum≪1 partial field excluded"


def test_pm_event_key_does_not_merge_game_dates():
    """audit-68: two different game DATES of the same matchup must NOT be
    merged into a phantom 2-leg binary. `aec-nhl-car-veg-2026-06-06` and
    `…-06-09` are single-market-per-game binaries ending in a date day; the
    old pm_event_key stripped the trailing `06`/`09` as if it were an outcome
    leg, merging both into `aec-nhl-car-veg-2026-06` (legs ['06','09']) whose
    two ~0.50 mids passed the sum-to-1 gate → a false-binary mis-pairing of
    unrelated dates. They must now be distinct events, neither classified."""
    from src.strategies.flb_config import pm_event_key, pm_binary_event_tickers
    a = "aec-nhl-car-veg-2026-06-06"
    b = "aec-nhl-car-veg-2026-06-09"
    assert pm_event_key(a) != pm_event_key(b), "distinct game dates → distinct events"
    assert pm_event_key(a) == a and pm_event_key(b) == b, "digit-trailing slug = own event"
    # alphabetic leg slugs still split correctly (not over-broad)
    assert pm_event_key("tec-nba-champ-2026-07-01-ny") == "tec-nba-champ-2026-07-01"
    # the two dates must NOT be classified as a phantom binary event
    binary = pm_binary_event_tickers([_pm_mkt(a, 0.50), _pm_mkt(b, 0.51)])
    assert a not in binary and b not in binary, "single-game-date markets must not pair"


@pytest.mark.asyncio
async def test_flb_emits_on_runtime_binary_pm_market():
    """audit-66: a PM market NOT on the static allowlist but classified as a
    runtime binary event (via pm_binary_ticker_fn) reaches the edge gate and
    emits — this is the finals/2-way volume the forward test needs. (Category
    politics isolates the GATE from Le's domain-edge: the point under test is
    that runtime classification opens the PM universe gate, identical to the
    static-allowlist path.)"""
    t = "tec-nba-champ-2026-07-01-sa"
    s = FLBResidualStrategy(pm_binary_ticker_fn=lambda x: x == t)
    from src.strategies.flb_config import is_pm_allowed_series
    assert is_pm_allowed_series(t) is False  # not on the static allowlist
    assert s._pm_eligible(t) is True, "runtime classifier must open the gate"
    m = _market(t, category="politics", venue="polymarket")
    sigs = list(await s.on_orderbook(_favorite_snap(t), m))
    assert len(sigs) >= 1, "runtime-binary PM market must reach the edge gate + emit"


@pytest.mark.asyncio
async def test_flb_skips_runtime_nonbinary_pm_market():
    """A PM market the classifier did NOT mark binary (and not on the static
    allowlist) stays rejected even with the fn wired."""
    s = FLBResidualStrategy(pm_binary_ticker_fn=lambda x: False)
    t = "tec-mlb-champ-2026-09-27-atl"
    m = _market(t, category="sports", venue="polymarket")
    sigs = list(await s.on_orderbook(_favorite_snap(t), m))
    assert sigs == [], "unclassified multi-outcome PM market must not emit"


def test_multi_agent_outcomes_allowed_single_agent_announcements_not():
    """audit-84b: the FLB universe is MULTI-AGENT outcome binaries (vote/race/
    poll-aggregate) — no insider knows an aggregate outcome first, so the
    favourite-longshot edge is clean. SINGLE-AGENT discretionary announcements
    (endorse, drop out, apologise, say <word>) are denylisted — one person
    decides and insiders trade ahead, so FLB-the-favourite-buyer eats informed
    adverse selection."""
    for t in ["KXVOTEHUBTRUMPUPDOWN-26-X", "KXHOUSERACE-26-CA06", "KXSENATE-26-X"]:
        assert is_allowed_series(t) is True, f"{t} (multi-agent) must be allowlisted"
        assert is_excluded_series(t) is False
    for t in ["KXMURKOWSKIENDORSE-26NOV03-MPEL", "KXPLATNERDROPOUT-26",
              "KXTRUMPAPOLOGY-26-JUL01", "KXTRUMPKENNEDYNAME-26-26JUL01"]:
        assert is_excluded_series(t) is True, \
            f"{t} (single-agent announcement) must be denylisted"
    # multi-outcome time-bucket ladder stays OUT
    assert is_allowed_series("KXEVENTTIMES-26-TIM-11") is False


# ---- universe-stage tests -----------------------------------------------


def test_is_flb_eligible_requires_allowlist_for_kalshi():
    s = FLBResidualStrategy()
    allowed = _market("KXATPMATCH-26JUN-FAV", category="sports")
    blocked = _market("KXSOMENEWSERIES-26JUN-FAV", category="sports")
    # favorite band on the NO side via yes_bid=0.05 → eligible if allowlisted
    assert s._is_flb_eligible(allowed) is True
    assert s._is_flb_eligible(blocked) is False


def test_is_flb_eligible_requires_pm_allowlist_for_polymarket():
    """audit-66: the universe stage mirrors the PM money gate so PM
    subscription slots aren't spent on markets the money gate rejects."""
    s = FLBResidualStrategy()
    allowed = _market(
        "paccc-usho-midterms-2026-11-03-rep", category="politics",
        venue="polymarket",
    )
    blocked = _market(
        "tec-mlb-champ-2026-09-27-atl", category="sports", venue="polymarket",
    )
    assert s._is_flb_eligible(allowed) is True
    assert s._is_flb_eligible(blocked) is False


# ---- audit-76: maker quote never crosses (tight-spread fill unblock) ------

@pytest.mark.asyncio
async def test_kalshi_tight_spread_quote_does_not_cross():
    """On a 1¢-wide favorite book, fav_bid+1¢ == fav_ask, so the old Kalshi
    quote crossed → post-only preflight rejected it → no trade (the live
    'no trades even with caps free'). audit-76 caps the quote at fav_ask−1¢ on
    Kalshi too, so it rests as a maker (joins the bid)."""
    from src.core.domain import MIN_TICK
    s = FLBResidualStrategy()
    t = "KXATPMATCH-26JUN-TIGHT"
    # YES favorite, 1¢ spread: yes_bid 0.84 / yes_ask 0.85 (no_bid = 1-0.85).
    snap = OrderBookSnapshot(
        ticker=t, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.84"), Decimal("100")),),
        no_dollars=((Decimal("0.15"), Decimal("100")),),
    )
    sigs = list(await s.on_orderbook(snap, _market(t)))
    assert len(sigs) >= 1, "tight-spread allowlisted favorite should still emit"
    q = sigs[0].fair_value
    yes_ask = Decimal("1") - Decimal("0.15")  # 0.85
    assert q <= yes_ask - MIN_TICK, f"quote {q} crosses the ask {yes_ask}"


@pytest.mark.asyncio
async def test_kalshi_wide_spread_quote_unchanged():
    """On a ≥2¢ spread the cap is a no-op: min(bid+1¢, ask−1¢) == bid+1¢, so FLB
    keeps its cheaper bid-improving price (no behaviour change vs pre-audit-76)."""
    from src.core.domain import MIN_TICK
    s = FLBResidualStrategy()
    t = "KXATPMATCH-26JUN-WIDE"
    # YES favorite, 3¢ spread, SAME fav_ask (0.85) as the tight test so it
    # clears the edge gate: yes_bid 0.82 / yes_ask 0.85 (no_bid = 1-0.85 = 0.15).
    # bid+1¢ = 0.83 < ask−1¢ = 0.84 → min() picks bid+1¢ (the cheaper price).
    snap = OrderBookSnapshot(
        ticker=t, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.82"), Decimal("100")),),
        no_dollars=((Decimal("0.15"), Decimal("100")),),
    )
    sigs = list(await s.on_orderbook(snap, _market(t)))
    assert len(sigs) >= 1
    assert sigs[0].fair_value == Decimal("0.82") + MIN_TICK, (
        f"wide-spread quote should be bid+1¢ (0.83), got {sigs[0].fair_value}")


# ---- audit-77: KXPERSONMENTION excluded for saying-class consistency ------

def test_no_allow_deny_contradiction():
    """audit-81/84: no EXACT prefix string may appear in BOTH the allowlist and
    the denylist — a logical contradiction (denylist wins, so the allowlist entry
    is dead + misleading). audit-84 removed the prior KXTRUMPMENTION special case
    (the whole utterance class is now denylisted and absent from the allowlist),
    so this is a clean set-disjointness check."""
    from src.strategies.flb_config import (
        ALLOWED_SERIES_PREFIXES, EXCLUDED_SERIES_PREFIXES,
        UNDERCONFIDENT_ALLOWED_SERIES_PREFIXES,
    )
    both = set(ALLOWED_SERIES_PREFIXES) & set(EXCLUDED_SERIES_PREFIXES)
    assert both == set(), f"prefixes in BOTH allow & deny: {both}"
    both_uc = set(UNDERCONFIDENT_ALLOWED_SERIES_PREFIXES) & set(EXCLUDED_SERIES_PREFIXES)
    assert both_uc == set(), f"underconfident prefixes also denylisted: {both_uc}"


def test_personmention_excluded_propagates_to_eligibility():
    """audit-84: KXPERSONMENTION denylist (toxic speech-act class) propagates
    through is_allowed/is_excluded so it does not trade. (The whole-class policy
    is pinned in test_whole_utterance_mention_class_excluded.)"""
    pm = "KXPERSONMENTION-26JUN14B-GEMI"
    assert is_excluded_series(pm) is True
    assert not (is_allowed_series(pm) and not is_excluded_series(pm)), \
        "KXPERSONMENTION must NOT trade (denylist wins)"


def test_is_flb_eligible_blocks_personmention():
    """The denylist exclusion propagates to the watchlist eligibility gate."""
    s = FLBResidualStrategy()
    assert s._is_flb_eligible(
        _market("KXPERSONMENTION-26JUN14B-GEMI", category="politics")
    ) is False


# ---- audit-78: clean 2-way general-election party/race class allowlisted -----

def test_general_election_party_race_class_allowlisted():
    """audit-78: the D-vs-R general-election winners (the SAME class as the
    already-allowed KXHOUSERACE; Le's strongest FLB domain) are now allowlisted.
    Verified 2-leg via full-universe scan; long-horizon so TTR-gated until ~30d
    pre-election; band-self-protects the rare 3-way (SENATEMT/NE, GOVPARTYRI/MI)."""
    for t in [
        "SENATEMT-26-R", "SENATEAZ-26-D", "HOUSECA13-26-R", "GOVPARTYCA-26-D",
        "CONTROLH-2028-R", "CONTROLS-2028-D", "KXATTYGEN-26TX-R",
        "KXSTATELEG-26-D", "KXPRESPARTY-28-R", "KXPAHOUSE-26-D",
    ]:
        assert is_allowed_series(t) and not is_excluded_series(t), \
            f"{t} (clean general-election binary) must be allowlisted"


@pytest.mark.asyncio
async def test_partition_event_structural_guard_rejects_field():
    """audit-80: the structural GATE-1 backstop refuses an allowlisted market
    whose EVENT is a multi-outcome field (partition_event_fn → True), even though
    the allowlist + price band pass — closing the field-frontrunner leak that the
    prefix allowlist alone can't (a 0.85 frontrunner leg is band-eligible)."""
    t = "KXATPMATCH-26JUN-FAVLEG"  # allowlisted + favorite-priced (yes_ask 0.85)
    snap = OrderBookSnapshot(
        ticker=t, ts=datetime.now(timezone.utc),
        yes_dollars=((Decimal("0.84"), Decimal("100")),),
        no_dollars=((Decimal("0.15"), Decimal("100")),),
    )
    # flagged as a partition event → rejected
    s_block = FLBResidualStrategy(partition_event_fn=lambda et: et == "EV")
    assert list(await s_block.on_orderbook(snap, _market(t))) == []
    # NOT flagged → still emits (fail-open / clean binary path unchanged)
    s_ok = FLBResidualStrategy(partition_event_fn=lambda et: False)
    assert len(list(await s_ok.on_orderbook(snap, _market(t)))) >= 1
    # absent fn (default None) → fail-open, emits
    s_none = FLBResidualStrategy()
    assert len(list(await s_none.on_orderbook(snap, _market(t)))) >= 1


def test_primaries_and_election_field_collisions_stay_out():
    """PRIMARIES (multi-candidate FIELDS, up to 24 legs) and the multi-outcome
    SecState-VISIT / LtGov-nomination FIELDS that bare prefixes would collide
    with must NOT be allowlisted — only the clean 2-way RACE class is."""
    for t in [
        "KXFLPRIMARY-26-ABC",        # primary field (multi-candidate)
        "KXCAPRIMARY-26-XYZ",        # primary field
        "KXSECSTATEVISIT-26-FRA",    # 9-leg 'which country' field (KXSECSTATE NOT added)
        "KXLTGOVOKNOMR-26-CAND",     # 6-leg nomination field (KXLTGOV NOT added)
    ]:
        assert is_allowed_series(t) is False, f"{t} (field/primary) must stay OUT"


# ---- audit-77: structural binary-event classifier (flb_universe_scan) -----

def test_event_structure_classifier_taxonomy():
    """The discovery-tool classifier must separate the clean-binary structures
    (single / complementary) from the leak classes (multi-outcome partition,
    threshold ladder) and the toxic mention class (independent binaries)."""
    from src.research.flb_universe_scan import classify_event_structure
    leg = lambda t, m=None, strike=False: {"ticker": t, "yes_mid": m, "has_strike": strike}

    # single binary: one "will X happen" yes/no
    assert classify_event_structure([leg("KXTRUMPRESIGN-26JUN-DJT", 0.05)]) == "single_binary"
    # complementary binary: 2-leg head-to-head summing to ~1
    assert classify_event_structure([
        leg("KXMLBGAME-26JUN-COL", 0.07), leg("KXMLBGAME-26JUN-LAD", 0.93),
    ]) == "complementary_binary"
    # multi-outcome FIELD: 3 legs partitioning to ~1 (e.g. home/away/tie soccer)
    assert classify_event_structure([
        leg("KXSOCCER-26-HOME", 0.55), leg("KXSOCCER-26-AWAY", 0.25),
        leg("KXSOCCER-26-TIE", 0.20),
    ]) == "multi_outcome"
    # threshold/count LADDER: a numeric strike suffix => continuous underlying
    assert classify_event_structure([leg("KXTRUTHSOCIAL-26MAY23-T220", 0.40)]) == "ladder"
    assert classify_event_structure([
        leg("KXEOWEEK-26-0", 0.10, strike=True), leg("KXEOWEEK-26-1", 0.30, strike=True),
    ]) == "ladder"
    # independent binaries (mention class): legs do NOT sum to ~1 (sum >> 1)
    assert classify_event_structure([
        leg("KXPERSONMENTION-26-A", 0.9), leg("KXPERSONMENTION-26-B", 0.8),
        leg("KXPERSONMENTION-26-C", 0.7),
    ]) == "independent_binaries"


def test_event_structure_classifier_is_pure_and_total():
    """Empty / mid-less inputs must classify deterministically (no crash)."""
    from src.research.flb_universe_scan import classify_event_structure, allowlist_status
    assert classify_event_structure([]) == "ambiguous"
    # mids missing → structure inferred from leg COUNT (fail toward the safe class).
    # Named legs (no trailing digit) so the ladder heuristic doesn't fire.
    leg = lambda t: {"ticker": t, "yes_mid": None, "has_strike": False}
    assert classify_event_structure([leg("KXX-DJT")]) == "single_binary"
    assert classify_event_structure([leg("KXX-COL"), leg("KXX-LAD")]) == "complementary_binary"
    # a bare trailing-digit leg reads as a count ladder (safe-reject)
    assert classify_event_structure([leg("KXEOWEEK-26-1")]) == "ladder"
    # allowlist_status agrees with the live gate
    assert allowlist_status("KXATPMATCH") == "ALLOW"
    assert allowlist_status("KXPERSONMENTION") == "DENY"
    assert allowlist_status("KXSOMENEWBINARY") == "MISSING"
