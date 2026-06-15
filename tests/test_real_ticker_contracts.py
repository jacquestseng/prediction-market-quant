"""Real-venue ticker CONTRACT tests (audit-54b).

THE SYSTEMIC GAP this closes: unit tests that assert a parser against the
parser's OWN assumptions pass even when the assumption is wrong. Weather
was non-functional for 4 audits (50→53) because every test used the
assumed `KXHIGH<CITY>` form while Kalshi actually sends `KXHIGHT<CITY>`.
The bug was only caught by eyeballing the `market_mids` table.

These tests pin the REAL ticker/series shapes CAPTURED FROM LIVE KALSHI
(the `market_mids` table, 2026-05-29). When a parser changes, or Kalshi
changes a convention, these fail loudly — instead of the strategy silently
emitting zero. Refresh the captured lists from `market_mids` periodically.

Extend this file for every new strategy's series (see docs/ADD_STRATEGY.md
§7.5).
"""
from __future__ import annotations

from src.strategies.weather_ensemble import parse_weather_ticker
from src.strategies.weather_config import weather_probe_series_tickers
from src.strategies.flb_config import is_excluded_series


# ---- Captured live Kalshi weather series (market_mids, 2026-05-29) --------
# High-temp uses KXHIGHT<CITY> (extra T); LAX is a legacy no-T form.
REAL_HIGH_TEMP_SERIES = [
    "KXHIGHTATL", "KXHIGHTBOS", "KXHIGHTDAL", "KXHIGHTHOU", "KXHIGHTLV",
    "KXHIGHTMIN", "KXHIGHTNOLA", "KXHIGHTOKC", "KXHIGHTPHX", "KXHIGHTSATX",
    "KXHIGHTSEA", "KXHIGHTSFO", "KXHIGHLAX",
]
REAL_LOW_TEMP_SERIES = ["KXLOWTAUS", "KXLOWTLAX", "KXLOWTMIA"]
# These also appear live but are NOT temperature-point markets we trade;
# the parser must SAFELY skip them (return None), never crash.
REAL_NON_TRADED_WEATHER_SERIES = [
    "KXRAINDALM", "KXRAINNYCM", "KXTEMPHELP", "KXTEMPNYCH",
]


def test_weather_parser_handles_all_real_high_temp_series():
    """Every live KXHIGHT/KXHIGHLAX series must parse to a known station +
    high_f. A regression here = the strategy silently stops trading
    those cities (the audit-50→54 failure mode)."""
    for series in REAL_HIGH_TEMP_SERIES:
        t = f"{series}-26MAY30-T80"
        wt = parse_weather_ticker(t)
        assert wt is not None, f"{series} no longer parses (parser regressed)"
        assert wt.variable == "high_f", f"{series} → {wt.variable}, expected high_f"
        assert wt.station.startswith("K") and len(wt.station) == 4


def test_weather_parser_handles_all_real_low_temp_series():
    for series in REAL_LOW_TEMP_SERIES:
        wt = parse_weather_ticker(f"{series}-26MAY30-T55")
        assert wt is not None and wt.variable == "low_f"


def test_weather_parser_safely_skips_non_traded_weather_series():
    """Rain/temp-variant series exist live but aren't point-temp markets;
    the parser must return None (skip), not raise."""
    for series in REAL_NON_TRADED_WEATHER_SERIES:
        # Must not raise; may return None (rain/temp not yet supported).
        wt = parse_weather_ticker(f"{series}-26MAY30-T1")
        assert wt is None or wt.variable in ("rain_in", "snow_in")


def test_probe_series_covers_all_real_live_series():
    """The runner's universe probe must enumerate every real live series
    (Kalshi series_ticker filter is exact-match)."""
    probe = set(weather_probe_series_tickers())
    for series in REAL_HIGH_TEMP_SERIES + REAL_LOW_TEMP_SERIES:
        assert series in probe, f"{series} missing from universe probe set"


# ---- Captured live FLB series + exclusion contract ------------------------
# Series FLB has actually traded/seen live (market_mids/fills, 2026-05-29)
# that MUST be excluded (continuous-quantity ladders / in-play variance).
REAL_FLB_MUST_EXCLUDE = [
    "KXAPRPOTUS-26MAY29-39.7",         # approval-rating ladder (audit-54)
    "KXINXU-26MAY29H1600-T7624.9999",  # S&P hourly index ladder (audit-51)
    "KXNBATEAMTOTAL-26MAY30SASOKC-SAS113",
    "KXNBAOVERTIME-26MAY30SASOKC-OT",
    "KXTRUEV-26MAY15-T1266.85",        # spot ladder (audit-25)
    # audit-67-followup-5: integrity-risk lower-tier tennis (match-fixing
    # tiers; FLB buys the favorite → informed adverse selection). Removed
    # from the allowlist AND denylisted.
    "KXITFMATCH-26MAY27CRAMAR-MAR",
    "KXATPCHALLENGERMATCH-26MAY21MUKGRA-GRA",
    "KXWTACHALLENGERMATCH-26JUN07XY-X",
    # audit-84: the ENTIRE speech-act / utterance-mention class is denylisted
    # (net -$19.39/62ct @ 87% win = toxic negative skew; informed adverse
    # selection on what a person will say/do). Includes the former 'positive
    # sibling' KXTRUMPMENTIONB and the former 'scheduled' KXHEARINGMENTION.
    "KXTRUMPMENTION-26MAY27-CRYP",
    "KXTRUMPMENTIONB-26MAY11-TRAN",
    "KXHEARINGMENTION-26JUN11-REGU",
    "KXLASTWORDMENTION-26-X",
    "KXTRUMPTIME-26JUN20-H3",
    "KXNBAAPOLOGY-26-X",
    "KXTRUMPAPOLOGY-26-JUL01",
    "KXTRUMPKENNEDYNAME-26-26JUL01",
    # audit-84b: single-agent discretionary ANNOUNCEMENTS excluded too
    # (insiders know first → informed adverse selection vs the favorite-buyer).
    "KXMURKOWSKIENDORSE-26NOV03-MPEL",
    "KXPLATNERDROPOUT-26",
]
# Series FLB legitimately trades (must NOT be excluded).
REAL_FLB_MUST_ALLOW = [
    "KXATPMATCH-26MAY27KHATRU-TRU",    # ATP MAIN-tour match (clean tier, allowed)
    # audit-84b: MULTI-AGENT political OUTCOME binaries STAY (Le domain).
    "KXVOTEHUBTRUMPUPDOWN-26-X",        # approval-poll direction (no single insider)
    "KXHOUSERACE-26-CA06",             # D-vs-R House race
]


def test_flb_exclusion_contract_against_real_series():
    for t in REAL_FLB_MUST_EXCLUDE:
        assert is_excluded_series(t), f"{t} should be EXCLUDED but is allowed"
    for t in REAL_FLB_MUST_ALLOW:
        assert not is_excluded_series(t), f"{t} should be ALLOWED but is excluded"
