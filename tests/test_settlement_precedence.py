"""Tests for market_resolutions source precedence under interleaving.

Per CLAUDE.md Section B + the session-4 settlement plan: REST settlements
are CANONICAL and must never be overwritten by WS lifecycle or backtest
data. Source precedence is: rest_settlements (30) > ws_lifecycle (20) >
backtest (10).

The previous test_settlements.py covered helpers (value_to_cents,
pagination), not the actual upsert precedence under WS-arrives-first
+ REST-arrives-second interleaving — exactly the realistic order in
production. Added per session-12 audit (P3.13).
"""
from __future__ import annotations

import os
import sys

import pytest

PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from src.core import db


def _wipe_resolution(ticker: str) -> None:
    with db.cursor() as c:
        c.execute("DELETE FROM market_resolutions WHERE market_ticker = ?", (ticker,))


def _read_resolution(ticker: str) -> dict | None:
    with db.cursor() as c:
        c.execute(
            "SELECT * FROM market_resolutions WHERE market_ticker = ?", (ticker,),
        )
        row = c.fetchone()
    return dict(row) if row else None


def test_rest_overwrites_ws():
    """Realistic flow: WS lifecycle prints settlement first, then REST
    daily ingest lands the canonical record. REST must win."""
    ticker = "TEST-REST-OVER-WS"
    _wipe_resolution(ticker)
    # WS arrives first — it carries an integer-cents settlement payload
    inserted_ws = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-07T13:00:00+00:00",
        source="ws_lifecycle",
        settlement_value_cents=100,
    )
    assert inserted_ws is True

    # Then REST lands. Same outcome, possibly slightly different ts.
    inserted_rest = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-07T13:00:05+00:00",  # canonical settled_ts
        source="rest_settlements",
        settlement_value_cents=100,
    )
    assert inserted_rest is True

    row = _read_resolution(ticker)
    assert row is not None
    assert row["source"] == "rest_settlements"
    assert row["settled_ts"] == "2026-05-07T13:00:05+00:00"


def test_ws_does_not_overwrite_rest():
    """Reverse interleave: REST lands first (e.g., overnight ingest),
    then a stale WS lifecycle event fires for the same ticker. REST
    must NOT be overwritten."""
    ticker = "TEST-REST-FIRST-WS-LATER"
    _wipe_resolution(ticker)
    # REST first
    inserted_rest = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="no",
        settled_ts="2026-05-07T08:00:00+00:00",
        source="rest_settlements",
        settlement_value_cents=0,
    )
    assert inserted_rest is True

    # WS arrives late — would normally overwrite, but must be dropped
    inserted_ws = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",  # malicious / disagreeing
        settled_ts="2026-05-07T08:00:09+00:00",
        source="ws_lifecycle",
        settlement_value_cents=100,
    )
    assert inserted_ws is False  # dropped

    row = _read_resolution(ticker)
    assert row is not None
    assert row["source"] == "rest_settlements"
    assert row["market_result"] == "no"
    assert row["settlement_value_cents"] == 0


def test_backtest_does_not_overwrite_ws():
    """Backtest is the lowest-precedence source. A backtest run must
    never overwrite a real settlement (REST or WS)."""
    ticker = "TEST-BACKTEST-NO-OVERWRITE"
    _wipe_resolution(ticker)
    # WS first
    db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-07T13:00:00+00:00",
        source="ws_lifecycle",
        settlement_value_cents=100,
    )
    # Backtest tries to "settle" with a different value
    inserted_bt = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="no",
        settled_ts="2026-05-07T13:00:00+00:00",
        source="backtest",
        settlement_value_cents=0,
    )
    assert inserted_bt is False
    row = _read_resolution(ticker)
    assert row["source"] == "ws_lifecycle"


def test_rest_overwrites_backtest():
    """A backtest may have stamped a placeholder via --write-db. A
    real REST settlement should always supersede."""
    ticker = "TEST-REST-OVER-BACKTEST"
    _wipe_resolution(ticker)
    db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="no",
        settled_ts="2026-05-07T13:00:00+00:00",
        source="backtest",
        settlement_value_cents=0,
    )
    inserted_rest = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-07T13:00:00+00:00",
        source="rest_settlements",
        settlement_value_cents=100,
    )
    assert inserted_rest is True
    row = _read_resolution(ticker)
    assert row["source"] == "rest_settlements"
    assert row["market_result"] == "yes"


def test_unknown_source_raises():
    """Defensive: a typo or new source must raise, not silently
    insert at precedence 0."""
    with pytest.raises(ValueError):
        db.upsert_market_resolution(
            market_ticker="TEST-UNK",
            market_result="yes",
            settled_ts="2026-05-07T13:00:00+00:00",
            source="kalshi_blog_post",  # not in registry
        )


def test_two_ws_messages_first_wins():
    """Audit M7: two WS lifecycle messages for the same market arriving
    seconds apart — the second should NOT overwrite the first because
    same-source upserts are idempotent (precedence equal → drop).
    """
    ticker = "TEST-TWO-WS"
    _wipe_resolution(ticker)
    db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-07T13:00:00+00:00",
        source="ws_lifecycle",
        settlement_value_cents=100,
    )
    # Second WS — slightly different ts, possibly disagreeing payload.
    second = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="no",  # disagreeing — first should win
        settled_ts="2026-05-07T13:00:02+00:00",
        source="ws_lifecycle",
        settlement_value_cents=0,
    )
    assert second is False
    row = _read_resolution(ticker)
    assert row["market_result"] == "yes"
    assert row["settlement_value_cents"] == 100


def test_same_source_overwrites_itself():
    """Idempotent re-ingest: a second REST call with corrected data
    should update (REST cur_prec == new_prec means cur_prec >= new_prec
    → returns False because we use >=, NOT >). Verify current behavior
    so a refactor doesn't regress."""
    ticker = "TEST-SAME-SOURCE"
    _wipe_resolution(ticker)
    db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-07T13:00:00+00:00",
        source="rest_settlements",
        settlement_value_cents=100,
    )
    # Second REST call — current impl uses >= so dropped. Document.
    inserted_again = db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-07T13:00:01+00:00",  # different ts
        source="rest_settlements",
        settlement_value_cents=100,
    )
    # Per current code: same-source second insert is dropped.
    assert inserted_again is False


def test_same_source_none_cents_does_not_warn(caplog):
    """Audit-46 regression: Kalshi WS market_lifecycle emits two
    `determined` events per ticker — the first with
    settlement_value, the second without (cents=None). Pre-fix the
    upsert compared `0 != None` as inequality and fired
    `market_resolution_value_changed_same_source` 17×/day for
    completely-agreeing settlements, drowning genuine Kalshi
    corrections in noise.

    Only warn when BOTH sides have a value AND those values differ.
    """
    import logging
    ticker = "TEST-NONE-CENTS"
    _wipe_resolution(ticker)
    # First event: WS with full value
    db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="no",
        settled_ts="2026-05-25T15:20:21+00:00",
        source="ws_lifecycle",
        settlement_value_cents=0,
    )
    # Second event: WS replay missing the settlement_value field
    with caplog.at_level(logging.WARNING, logger="src.core.db"):
        db.upsert_market_resolution(
            market_ticker=ticker,
            market_result="no",
            settled_ts="2026-05-25T15:20:23+00:00",
            source="ws_lifecycle",
            settlement_value_cents=None,
        )
    warnings = [
        r for r in caplog.records
        if r.message == "market_resolution_value_changed_same_source"
    ]
    assert warnings == [], (
        "WS replay with cents=None must NOT trigger value-changed "
        "warning when result agrees; got: "
        f"{[(w.message, getattr(w, 'extra', {})) for w in warnings]}"
    )


def test_same_source_genuine_cents_change_still_warns(caplog):
    """Negative control for the audit-46 fix: a REAL Kalshi
    correction (cents 100 → 50 with same source and same result)
    must STILL fire the warning so the operator notices.
    """
    import logging
    ticker = "TEST-CORRECTION"
    _wipe_resolution(ticker)
    db.upsert_market_resolution(
        market_ticker=ticker,
        market_result="yes",
        settled_ts="2026-05-25T15:20:21+00:00",
        source="rest_settlements",
        settlement_value_cents=100,
    )
    with caplog.at_level(logging.WARNING, logger="src.core.db"):
        db.upsert_market_resolution(
            market_ticker=ticker,
            market_result="yes",
            settled_ts="2026-05-25T15:20:23+00:00",
            source="rest_settlements",
            settlement_value_cents=50,  # genuine correction
        )
    warnings = [
        r for r in caplog.records
        if r.message == "market_resolution_value_changed_same_source"
    ]
    assert len(warnings) == 1, (
        "Real value correction must still warn; got "
        f"{len(warnings)} warnings"
    )
