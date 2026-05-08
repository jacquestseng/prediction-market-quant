"""Tests for src/core/cross_venue_matcher.py.

Verifies the structural ticker parser + match scorer that replaced
the title-similarity approach in tools/discover_outcome_mappings.py.
"""
from __future__ import annotations

import os
import sys
from datetime import date

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core.cross_venue_matcher import (
    parse_kalshi_ticker,
    parse_pm_ticker,
    structural_score,
)


def test_parse_kalshi_atp_match():
    k = parse_kalshi_ticker("KXATPMATCH-26MAY08RUBKEC-RUB")
    assert k.venue == "kalshi"
    assert k.league == "atp"
    assert k.event_date == date(2026, 5, 8)
    assert "rub" in k.tokens and "kec" in k.tokens
    assert k.outcome_token == "rub"


def test_parse_kalshi_nba_winner():
    k = parse_kalshi_ticker("KXNBA1HWINNER-26MAY08SASMIN-MIN")
    assert k.league == "nba"
    assert k.event_date == date(2026, 5, 8)
    assert k.outcome_token == "min"


def test_parse_kalshi_no_recognizable_format():
    k = parse_kalshi_ticker("X-Y-Z")
    assert k.venue == "kalshi"
    assert k.league is None
    assert k.event_date is None


def test_parse_pm_nba_mvp():
    p = parse_pm_ticker("tec-nba-mvp-2026-06-10-shagil")
    assert p.venue == "polymarket"
    assert p.league == "nba"
    assert p.event_date == date(2026, 6, 10)
    assert "shagil" in p.tokens
    assert p.outcome_token == "shagil"


def test_parse_pm_atp_with_two_players():
    p = parse_pm_ticker("aec-atp-rubrad-keckar-2026-05-08")
    assert p.league == "atp"
    assert p.event_date == date(2026, 5, 8)
    assert "rubrad" in p.tokens and "keckar" in p.tokens


def test_structural_score_high_confidence_match():
    """The original auto-promote case: same league + same date + same
    players (Kalshi 3-char abbrevs are substrings of PM 6-char names)."""
    k = parse_kalshi_ticker("KXATPMATCH-26MAY08RUBKEC-RUB")
    p = parse_pm_ticker("aec-atp-rubrad-keckar-2026-05-08")
    sc = structural_score(k, p)
    assert sc.league_match
    assert sc.date_match
    assert sc.token_overlap_jaccard > 0.5  # 'rub' ⊂ 'rubrad', 'kec' ⊂ 'keckar'
    assert sc.auto_promotable
    assert sc.total_score > 0.7


def test_structural_score_different_dates_not_promotable():
    """NBA MVP (Jun 10) shouldn't match NBA same-game-spread (May 8)."""
    k = parse_kalshi_ticker("KXNBASPREAD-26MAY08NYKPHI-NYK")
    p = parse_pm_ticker("tec-nba-mvp-2026-06-10-shagil")
    sc = structural_score(k, p)
    assert sc.league_match  # both NBA
    assert not sc.date_match  # 33 days apart
    assert not sc.auto_promotable  # date gate fails


def test_structural_score_different_leagues_not_promotable():
    k = parse_kalshi_ticker("KXATPMATCH-26MAY08RUBKEC-RUB")
    p = parse_pm_ticker("tec-nba-mvp-2026-05-08-shagil")
    sc = structural_score(k, p)
    assert not sc.league_match  # ATP vs NBA
    assert not sc.auto_promotable


def test_structural_score_date_within_2_days_still_matches():
    """Some venues round close-time differently. ±2-day window catches these."""
    k = parse_kalshi_ticker("KXNBA1HWINNER-26MAY08SASMIN-MIN")
    p = parse_pm_ticker("aec-nba-sa-min-2026-05-10")  # 2 days off
    sc = structural_score(k, p)
    assert sc.league_match
    assert sc.date_match
    assert sc.date_diff_days == 2


def test_structural_score_empty_input_safe():
    """Don't crash on degenerate inputs."""
    from src.core.cross_venue_matcher import StructuredKey
    k = StructuredKey("kalshi", "?", None, None, frozenset(), None)
    p = StructuredKey("polymarket", "?", None, None, frozenset(), None)
    sc = structural_score(k, p)
    assert sc.total_score == 0.0
    assert not sc.auto_promotable
